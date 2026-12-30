"""長輸入被擋下 → 當場換代、重送同一則（一次、有記錄）；長輸入只看結構化旗標 long_input。

全部在記憶體、假大腦；DshTaskBrain 那段開本機隨機埠的假 /task（不碰 18791／18792、不打模型）。"""
from __future__ import annotations

import http.server
import json
import re
import sys
import threading
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import settings_doc_rows  # noqa: E402
import xl_host  # noqa: E402
import xl_rotate  # noqa: E402
from said import said  # noqa: E402

OWNER = "U-u17fix2-owner"
GUARD = {"ok": False, "aborted": True, "long_input": True, "error": "單次輸入超過 90000 tokens", "usage": {}}
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")  # dsh_service.REQUEST_ID_RE 同一條


class ScriptBrain:
    """假大腦：prompt 結尾是 trip 裡的句子、而且還在第一代會話（ob-xl-main）→ 回長輸入守門；其他回好喔。
    always_trip=True：換代後也照擋（模擬新會話也塞不下）。"""

    def __init__(self, trip=("LONG",), extra=None, always_trip=False, first=None):
        self.trip, self.extra, self.always_trip, self.first = tuple(trip), dict(extra or {}), always_trip, first
        self.calls, self.notes = [], []

    def run(self, turn):
        if xl_host.is_note_turn(turn):  # 換代前請她寫便條那一輪另外記，不算在 calls
            self.notes.append(dict(turn))
            return {"ok": True, "text": "給接手的我：他家的狗叫小黑。", "usage": {}}
        self.calls.append(dict(turn))
        if self.first is not None and len(self.calls) == 1:
            return dict(self.first)
        fresh = turn["session_id"] != xl_host.MAIN_SESSION
        if any(turn["prompt"].endswith(word) for word in self.trip) and (self.always_trip or not fresh):
            return {**GUARD, **self.extra}
        return {"ok": True, "text": "好喔", "usage": {}}


def host_with(brain, **settings):
    host = xl_host.Host(brain, owner_ids=[OWNER], settings={"ob_rotate_hour": "off", **settings})
    host.busy_delay = 0.01
    return host


def say(host, texts):
    for index, text in enumerate(texts):
        host.receive({"channel": "discord", "chat": "c1", "sender": OWNER, "message_id": f"m{len(host.stats)}-{index}-"
                      f"{abs(hash(text)) % 10 ** 6}", "text": text})
        host.process_one()


class ResendTests(unittest.TestCase):
    def setUp(self):
        self.brain = ScriptBrain(trip=("我家的貓叫「麻糬」",))
        self.host = host_with(self.brain)
        self.addCleanup(self.host.stop)

    def test_blocked_message_is_resent_once_in_a_new_session(self):
        with self.assertLogs("line.xl_host", "INFO") as logs:
            say(self.host, ["早安", "我家的狗叫小黑", "我家的貓叫「麻糬」"])
        blocked, resent = self.brain.calls[-2], self.brain.calls[-1]
        self.assertEqual(len(self.brain.calls), 4)  # 3 則＋重送 1 次
        self.assertEqual(blocked["session_id"], xl_host.MAIN_SESSION)
        self.assertNotEqual(resent["session_id"], blocked["session_id"])
        self.assertEqual(resent["rotated"], "long")
        self.assertTrue(said(resent["prompt"]).startswith("【延續】"))
        self.assertIn("我家的狗叫小黑", resent["prompt"])  # 前面聊的原話
        self.assertEqual(self.brain.notes, [])  # 當場重送：他在等，不先請她寫便條
        self.assertTrue(resent["prompt"].endswith("我家的貓叫「麻糬」"))
        self.assertEqual(resent["prompt"].count("麻糬"), 1)  # 被擋的那則不會變成【延續】裡的「他說過」
        self.assertNotIn("沒接到", resent["prompt"])
        self.assertEqual(resent["request_id"], xl_host.resend_id(blocked["request_id"]))
        self.assertEqual(self.host.stats["long_resend"], 1)
        self.assertEqual(self.host.stats["long_resend_failed"], 0)
        self.assertTrue(any("long-input resend" in line for line in logs.output))
        self.assertEqual(self.host.rotation.log[-1]["reason"], "long")

    def test_reply_goes_out_and_next_turn_stays_in_the_new_session(self):
        say(self.host, ["早安", "我家的貓叫「麻糬」", "晚安"])
        last = self.brain.calls[-1]
        self.assertEqual(said(last["prompt"]), "晚安")  # 換代後每輪的提醒已刪
        self.assertNotIn("rotated", last)
        self.assertEqual(last["session_id"], self.brain.calls[-2]["session_id"])
        bubbles = [item["text"] for item in self.host.items.values()]
        self.assertEqual(bubbles.count("好喔"), 3)  # 三則都有回（被擋那則是重送後回的）

    def test_first_turn_of_a_session_is_not_resent(self):
        say(self.host, ["我家的貓叫「麻糬」"])  # 新會話第一輪就塞不下：換了也一樣，不重送
        self.assertEqual(len(self.brain.calls), 1)
        self.assertEqual(self.host.stats["long_resend"], 0)
        say(self.host, ["我回來了"])
        last = self.brain.calls[-1]
        self.assertEqual(last["rotated"], "aborted")
        self.assertIn("剛剛那則訊息：他其實講完了，是你沒接到", last["prompt"])

    def test_resend_that_fails_again_is_counted_and_not_retried(self):
        brain = ScriptBrain(trip=("我家的貓叫「麻糬」",), always_trip=True)
        host = host_with(brain)
        self.addCleanup(host.stop)
        say(host, ["早安", "我家的貓叫「麻糬」"])
        self.assertEqual(len(brain.calls), 3)  # 原本＋重送一次，不會一直重送
        self.assertEqual((host.stats["long_resend"], host.stats["long_resend_failed"]), (1, 1))
        say(host, ["我回來了"])
        self.assertIn("是你沒接到", brain.calls[-1]["prompt"])  # 重送也沒接到：下一代補那一行

    def test_turn_that_used_tools_is_not_resent_by_default(self):
        brain = ScriptBrain(trip=("我家的貓叫「麻糬」",), extra={"tools_called": ["web_search"]})
        host = host_with(brain)
        self.addCleanup(host.stop)
        say(host, ["早安", "我家的貓叫「麻糬」"])
        self.assertEqual(len(brain.calls), 2)
        self.assertEqual(host.stats["long_resend"], 0)

    def test_always_resends_even_after_tools(self):
        brain = ScriptBrain(trip=("我家的貓叫「麻糬」",), extra={"tools_called": ["web_search"]})
        host = host_with(brain, ob_long_resend="always")
        self.addCleanup(host.stop)
        say(host, ["早安", "我家的貓叫「麻糬」"])
        self.assertEqual(len(brain.calls), 3)
        self.assertEqual(host.stats["long_resend"], 1)

    def test_off_keeps_the_old_behaviour(self):
        brain = ScriptBrain(trip=("我家的貓叫「麻糬」",))
        host = host_with(brain, ob_long_resend="off")
        self.addCleanup(host.stop)
        say(host, ["早安", "我家的貓叫「麻糬」", "我回來了"])
        self.assertEqual(len(brain.calls), 3)
        self.assertEqual(brain.calls[-1]["rotated"], "aborted")
        self.assertIn("是你沒接到", brain.calls[-1]["prompt"])

    def test_error_text_without_flag_is_not_long_input(self):
        brain = ScriptBrain(trip=("我家的貓叫「麻糬」",), extra={"long_input": False})
        host = host_with(brain)
        self.addCleanup(host.stop)
        say(host, ["早安", "我家的貓叫「麻糬」", "我回來了"])
        self.assertEqual(host.stats["long_resend"], 0)
        self.assertEqual(brain.calls[-1]["rotated"], "aborted")  # 還是換代（觸發 4），但不補「沒接到」
        self.assertNotIn("沒接到", brain.calls[-1]["prompt"])

    def test_410_retry_still_works(self):
        brain = ScriptBrain(trip=(), first={"ok": False, "rotate": True, "error": "session_aborted"})
        host = host_with(brain)
        self.addCleanup(host.stop)
        say(host, ["早安"])
        self.assertEqual(len(brain.calls), 2)
        self.assertEqual(brain.calls[-1]["rotated"], "aborted")
        self.assertTrue(brain.calls[-1]["prompt"].endswith("早安"))
        self.assertEqual(host.stats["long_resend"], 0)

    def test_test_inbound_never_resends(self):
        brain = ScriptBrain(trip=("LONG",), always_trip=True)
        host = host_with(brain)
        self.addCleanup(host.stop)
        host.test_inbound({"text": "LONG"})
        self.assertEqual(len(brain.calls), 1)


class ResendIdTests(unittest.TestCase):
    def test_new_id_is_valid_and_different(self):
        for rid in ("xlh-discord-123", "x" * 128, "xlh-pet-" + "9" * 120):
            new = xl_host.resend_id(rid)
            self.assertNotEqual(new, rid)
            self.assertRegex(new, REQUEST_ID_RE)
            self.assertTrue(new.endswith("-r1"))
        self.assertEqual(xl_host.resend_id("a"), xl_host.resend_id("a"))  # 同一則重送只會有這一個 id


class RotationResendTests(unittest.TestCase):
    def rotation(self):
        return xl_rotate.Rotation(None, clock=lambda: 1000.0, cfg=lambda name: None, prefix=lambda: "p")

    def test_resend_needs_a_previous_turn(self):
        rot = self.rotation()
        self.assertFalse(rot.resend("b"))  # 沒有這個會話
        rot.session("b")
        rot.record("b", "很長", GUARD)
        self.assertFalse(rot.resend("b"))  # 這一代第一輪
        self.assertIn("b", rot.missed)

    def test_resend_marks_long_and_forgets_the_blocked_message(self):
        rot = self.rotation()
        rot.session("b")
        rot.record("b", "我家的狗叫小黑", {"ok": True, "text": "好"})
        rot.record("b", "我家的貓叫「麻糬」", GUARD)
        self.assertTrue(rot.resend("b"))
        self.assertNotIn("b", rot.missed)
        self.assertEqual(rot.reason("b"), "long")
        said = [text for role, text in rot.transcript("b") if role == "user"]  # 換代前她寫便條時看到的原話
        self.assertIn("我家的狗叫小黑", said)
        self.assertFalse(any("麻糬" in text for text in said))  # 被擋那則會重送，不進便條
        session, why = rot.session("b")
        self.assertEqual((session, why), (xl_rotate.label("b", 1), "long"))
        self.assertNotIn("麻糬", rot.take_handoff("b"))

    def test_long_is_a_known_reason(self):
        self.assertIn("long", xl_rotate.REASONS)


class FlagTests(unittest.TestCase):
    def test_long_input_reads_only_the_flag(self):
        self.assertTrue(xl_rotate.long_input({"long_input": True}))
        self.assertFalse(xl_rotate.long_input({"ok": False, "aborted": True, "error": "單次輸入超過 90000 tokens"}))
        self.assertFalse(xl_rotate.long_input(None))
        self.assertFalse(hasattr(xl_rotate, "LONG_GUARD"))


class FakeTask(http.server.BaseHTTPRequestHandler):
    replies = []

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        code, payload = FakeTask.replies.pop(0)
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class DshTaskBrainFlagTests(unittest.TestCase):
    """/task 回 500＋long_input（dsh_service 把 TaskGuard 的結果展開放進回應）→ DshTaskBrain 原樣往上傳。"""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeTask)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.brain = xl_host.DshTaskBrain(url=f"http://127.0.0.1:{cls.server.server_address[1]}", token="fake",
                                         timeout=5)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def turn(self):
        return {"prompt": "x", "session_id": "ob-xl-main", "request_id": "xlh-discord-1", "author": "owner"}

    def test_flag_passes_through(self):
        FakeTask.replies = [(500, {"ok": False, "aborted": True, "long_input": True, "error": "單次輸入超過",
                                   "tools_called": []})]
        result = self.brain.run(self.turn())
        self.assertEqual((result["ok"], result["aborted"], result["long_input"]), (False, True, True))

    def test_other_abort_has_no_flag(self):
        FakeTask.replies = [(500, {"ok": False, "aborted": True, "error": "超過 5 分鐘"})]
        result = self.brain.run(self.turn())
        self.assertFalse(result["long_input"])
        self.assertFalse(xl_rotate.long_input(result))

    def test_410_is_rotate(self):
        FakeTask.replies = [(410, {"ok": False, "error": "session_aborted"})]
        self.assertTrue(self.brain.run(self.turn())["rotate"])


class SettingTests(unittest.TestCase):
    def test_panel_setting_hint_and_doc_row(self):
        label, choices, default = xl_host.SETTINGS["ob_long_resend"]
        self.assertEqual(tuple(choices), ("off", "no_tools", "always"))
        self.assertEqual(default, "no_tools")
        self.assertTrue(xl_host.HINTS.get("ob_long_resend"))
        row = settings_doc_rows.ROWS["ob_long_resend"]
        self.assertEqual(row[2], "no_tools")
        self.assertLessEqual(len(row[4]), 120)


if __name__ == "__main__":
    unittest.main()

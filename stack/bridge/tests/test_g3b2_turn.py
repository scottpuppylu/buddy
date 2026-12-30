"""大腦每一輪（xl_turn.TurnFlow 掛在 xl_host.Host）——行為規格每輪的缺口：
快速道收到 /new 也換代、不叫大腦；確定性指令不經過模型；
失敗只有 line_deliver.failure_text 那一句，掛上 TurnFlow 也不多一句；取消的一輪不說話；
中途「算了」取消這一輪；每輪記帳、模型是實際的、失敗也記；連發合併、after_answer；
turn=None＝和沒掛一樣、舊路徑不碰新模組。
全部用記憶體 sqlite、假大腦、假 id。"""
from __future__ import annotations

import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import dsh  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_turn  # noqa: E402
import xl_sqlite  # noqa: E402
from said import said  # noqa: E402

OWNER = "U_owner_fake_turn"
OTHER = "U_other_fake_turn"
PLAIN_FINISH = staticmethod(lambda text, **kw: {"bubbles": [text] if text else [], "text": text or ""})


def msg(message_id, text="嗨", *, sender=OWNER, chat="room-t", channel="discord", **extra):
    return {"channel": channel, "chat": chat, "sender": sender, "message_id": message_id, "text": text, **extra}


class TurnCase(unittest.TestCase):
    settings = None

    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.usage = []
        self.answers = []
        self.brain = xl_host.EchoBrain(fn=lambda turn: f"回：{said(turn['prompt'])}")
        self.turn = xl_turn.TurnFlow(db=self.db, settings=self.settings, finish=PLAIN_FINISH,
                                     report_usage=self.usage.append,
                                     runner=lambda item, command, text: f"指令：{text}",
                                     after_answer=lambda item, text, result: self.answers.append((item["text"], text)))
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], turn=self.turn)
        self.host.busy_delay = 0.01
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def sent(self, channel="discord"):
        out = []
        while True:
            batch = self.host.take(channel)
            if not batch:
                return out
            for b in batch:
                out.append(b["text"])
                self.host.ack(b["key"], True)


class Cmd04NewChat(TurnCase):
    def test_new_on_fast_lane_rotates_shared_session_without_brain(self):
        self.host.receive(msg("a1", "早安"))
        self.host.process_one()
        before = self.brain.calls[-1]["session_id"]
        generation = self.host.rotation.generation(xl_host.MAIN_SESSION)
        out = self.host.receive(msg("a2", "/new"))
        self.assertTrue(out.get("fast"))
        self.assertEqual(len(self.brain.calls), 1)  # /new 本身沒叫大腦
        self.host.receive(msg("a3", "繼續聊", channel="pet", chat="pet"))  # 別的入口：同一個主會話，一起換代
        self.host.process_one()
        self.assertEqual(self.host.rotation.generation(xl_host.MAIN_SESSION), generation + 1)
        self.assertNotEqual(self.brain.calls[-1]["session_id"], before)
        self.assertTrue(self.brain.calls[-1]["session_id"].startswith(xl_host.MAIN_SESSION))
        self.assertFalse(hasattr(xl_turn, "NEW_CHAT_KEEPS_SESSION"))
        notes = [c for c in self.brain.calls if xl_host.is_note_turn(c)]
        self.assertEqual(len(self.brain.calls) - len(notes), 2)
        self.assertEqual([c["session_id"] for c in notes], [before])  # 換代前在舊會話請她寫便條一次


class Cmd12NoModel(TurnCase):
    def test_deterministic_commands_zero_brain_calls_and_no_history(self):
        for i, text in enumerate(("/menu", "/help", "/models", "/dsh on", "/deep off", "/memory", "/result")):
            out = self.host.receive(msg(f"c{i}", text))
            self.assertTrue(out.get("fast"), text)
        self.assertFalse(self.host.process_one())
        self.assertEqual(self.brain.calls, [])
        self.assertEqual(self.answers, [])  # 不走 after_answer（不寫主會話歷史、不 followup）
        self.assertEqual(len(self.sent()), 7)


class OneBrainNoRouteJudge(TurnCase):
    """一個大腦自己判斷要不要做事，不再叫 flash、轉述。"""

    def test_turns_never_call_route_judge_flash_or_relay(self):
        import line_authz  # noqa: PLC0415
        import line_inner  # noqa: PLC0415
        boom = mock.Mock(side_effect=AssertionError("one brain must not call this"))
        with mock.patch.object(line_inner, "ask_flash", boom), \
                mock.patch.object(line_authz, "relay_note", boom):
            for i, text in enumerate(("幫我看一下桌面有什麼檔案", "今天好累", "/menu")):
                self.host.receive(msg(f"r{i}", text))
            while self.host.process_one():
                pass
        boom.assert_not_called()
        self.assertEqual(len(self.brain.calls), 1)  # 兩則聊天併成一輪交給大腦（連發合併）；/menu 走快速道
        self.assertIn("幫我看一下桌面", self.brain.calls[0]["prompt"])


class Send14OneLine(TurnCase):
    """失敗只有 line_deliver.failure_text 那一句，TurnFlow 不再加第二句。"""

    def failing(self, error="no_token"):
        self.host.brain = type("Bad", (), {"run": lambda self_, turn: {"ok": False, "error": error,
                                                                        "usage": {"input": 5, "output": 0},
                                                                        "model": "m-real"}})()

    def test_failure_sends_only_the_b1_line(self):
        import line_deliver  # noqa: PLC0415
        self.failing()
        self.host.receive(msg("s2", "在嗎"))
        self.host.process_one()
        self.assertEqual(self.sent(), [line_deliver.failure_text("write", retry_hint=False)])
        self.assertEqual(len(self.usage), 1)  # 失敗也記帳
        self.assertFalse(hasattr(xl_turn, "NOTICE_FAILED"))
        self.assertNotIn("xlt_fail_notice", xl_turn.SETTINGS)

    def test_queue_full_adds_no_second_line(self):
        self.host._settings_override["xlh_queue_max"] = 1
        self.host.receive(msg("q1", "一"))
        with self.assertRaises(xl_host.QueueFull):
            self.host.receive(msg("q2", "二"))
        self.assertEqual(self.sent(), [])  # 「我手上排太多了」由薄轉接層（xl_channel）說，這裡不說

    def test_cancelled_turn_says_nothing(self):
        gate, started = threading.Event(), threading.Event()

        class SlowFail:
            def run(self_, turn):
                started.set()
                gate.wait(5)
                return {"ok": False, "error": "no_token", "usage": {"input": 1}, "model": "m"}

        self.host.brain = SlowFail()
        self.host.receive(msg("sc1", "幫我想想"))
        worker = threading.Thread(target=self.host.process_one)
        worker.start()
        self.assertTrue(started.wait(5))
        self.host.receive(msg("sc2", "算了"))
        gate.set()
        worker.join(5)
        self.assertEqual(self.sent(), [])  # 使用者取消了，失敗那句也不用說

    def test_other_people_get_no_notice(self):
        self.failing()
        self.host.receive(msg("s3", "hi", sender=OTHER))
        self.host.process_one()
        self.assertEqual(self.sent(), [])


class Ses05Cancel(TurnCase):
    def test_cancel_while_thinking_drops_answer_keeps_session(self):
        gate, started = threading.Event(), threading.Event()
        cancelled = []

        class Slow:
            def run(self_, turn):
                started.set()
                gate.wait(5)
                return {"ok": True, "text": "舊答案", "usage": {}, "model": "m"}

            def cancel(self_, rid):
                cancelled.append(rid)

        self.host.brain = Slow()
        rid = self.host.receive(msg("x1", "幫我想一下週末去哪"))["request_id"]
        worker = threading.Thread(target=self.host.process_one)
        worker.start()
        self.assertTrue(started.wait(5))
        out = self.host.receive(msg("x2", "算了，不用了"))
        self.assertEqual(out["cancelled"], [rid])
        self.assertEqual(cancelled, [rid])  # 大腦那邊也叫停
        gate.set()
        worker.join(5)
        self.assertEqual(self.sent(), [])  # 舊答案不送
        self.assertEqual(self.answers, [])
        self.host.brain = self.brain
        self.host.receive(msg("x3", "那去吃拉麵"))
        self.host.process_one()
        self.assertEqual(self.brain.calls[-1]["session_id"], xl_host.MAIN_SESSION)  # 主會話保留
        # 主會話裡還有那段，下一輪最前面先跟她說沒送出去（假大腦把 prompt 原樣回出來）
        prompt = said(self.brain.calls[-1]["prompt"])
        self.assertTrue(prompt.startswith(xl_turn.VOID_NOTE))
        self.assertTrue(prompt.endswith("那去吃拉麵"))
        sent = "".join(self.sent())
        self.assertIn("那去吃拉麵", sent)
        self.assertNotIn("舊答案", sent)

    def test_cancel_drops_queued_owner_messages(self):
        self.turn.inflight[("discord", "room-t")] = "r-running"
        self.host.receive(msg("y1", "還有這個"))
        out = self.host.receive(msg("y2", "取消"))
        self.assertEqual(len(out["cancelled"]), 2)
        self.assertEqual(len(self.host.queue), 0)

    def test_cancel_word_without_running_turn_is_chat(self):
        out = self.host.receive(msg("z1", "算了"))
        self.assertIn("queued", out)


class Cost02Usage(TurnCase):
    def test_success_and_failure_both_recorded_with_real_model(self):
        self.host.brain = type("B", (), {"run": lambda s, t: {"ok": True, "text": "好", "model": "claude-real",
                                                              "usage": {"input": 10, "output": 3}}})()
        self.host.receive(msg("u1", "在嗎"))
        self.host.process_one()
        self.host.brain = type("F", (), {"run": lambda s, t: {"ok": False, "error": "empty_reply",
                                                              "model": "claude-real", "usage": {"input": 8}}})()
        self.host.receive(msg("u2", "還在嗎"))
        self.host.process_one()
        self.assertEqual([u["model"] for u in self.usage], ["claude-real", "claude-real"])

    def test_no_double_record_when_brain_already_recorded(self):
        self.assertFalse(self.turn._record({"usage": {"input": 1}, "model": "m", "recorded": True}))
        self.assertFalse(self.turn._record({"usage": None, "model": "m"}))
        self.assertEqual(self.usage, [])

    def test_default_sink_tags_purpose(self):
        seen = []
        turn = xl_turn.TurnFlow()
        with mock.patch.object(dsh, "_USAGE_SINK", lambda model, usage, purpose, task: seen.append((model, purpose))):
            turn._record({"usage": {"input": 4, "output": 2}, "model": "claude-x"})
            turn._record({"usage": {"input": 4, "output": 2}, "model": "deepseek-y", "backup": True})
        self.assertEqual(seen, [("claude-x", "ob-chat"), ("deepseek-y", "ob-backup")])


class BurstMerge(TurnCase):
    def test_queued_plain_texts_merge_into_one_turn(self):
        for i, text in enumerate(("欸", "我跟你說", "今天好熱")):
            self.host.receive(msg(f"b{i}", text))
        self.host.process_one()
        self.assertEqual(len(self.brain.calls), 1)
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "欸\n我跟你說\n今天好熱")
        self.assertFalse(self.host.process_one())
        self.assertEqual(self.turn.stats["merged_messages"], 2)

    def test_attachment_or_command_stops_the_merge_in_order(self):
        self.host.receive(msg("m1", "看這張"))
        self.host.receive(msg("m2", "", attachments=[{"name": "a.png"}]))
        self.host.receive(msg("m3", "好看嗎"))
        self.host.process_one()
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "看這張")
        self.host.process_one()
        self.assertIn("a.png", self.brain.calls[1]["prompt"])

    def test_other_chat_and_other_sender_not_merged(self):
        self.host.receive(msg("o1", "一"))
        self.host.receive(msg("o2", "二", chat="room-2"))
        self.host.receive(msg("o3", "三", sender=OTHER))
        self.host.process_one()
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "一")

    def test_parts_limit(self):
        xl_turn.set_option(self.db, self.host.sender, "xlt_burst_parts", "3")
        for i in range(5):
            self.host.receive(msg(f"p{i}", f"第{i}則"))
        self.host.process_one()
        self.assertEqual(said(self.brain.calls[0]["prompt"]).count("\n"), 2)

    def test_far_apart_queued_messages_not_merged(self):
        """積壓時隔很久的兩題不併；同一串（相鄰都很近）照併，中間斷開後面的也留給下一輪。"""
        now = [1000.0]
        self.host.clock = lambda: now[0]
        for at, mid, text in ((0, "g1", "欸"), (20, "g2", "我跟你說"), (500, "g3", "另外明天幾點出門"),
                              (510, "g4", "要帶傘嗎")):
            now[0] = 1000.0 + at
            self.host.receive(msg(mid, text))
        self.host.process_one()
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "欸\n我跟你說")
        self.host.process_one()
        self.assertEqual(said(self.brain.calls[1]["prompt"]), "另外明天幾點出門\n要帶傘嗎")
        self.assertFalse(self.host.process_one())

    def test_gap_setting_is_used(self):
        now = [1000.0]
        self.host.clock = lambda: now[0]
        xl_turn.set_option(self.db, self.host.sender, "xlt_burst_gap", "600")
        for at, mid in ((0, "h1"), (500, "h2")):
            now[0] = 1000.0 + at
            self.host.receive(msg(mid, mid))
        self.host.process_one()
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "h1\nh2")

    def test_merge_off(self):
        xl_turn.set_option(self.db, self.host.sender, "xlt_burst_merge", "off")
        self.host.receive(msg("f1", "一"))
        self.host.receive(msg("f2", "二"))
        self.host.process_one()
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "一")

    def test_dsh_work_prefix_removed_for_brain(self):
        self.host.receive(msg("w1", "/dsh 幫我整理桌面"))
        self.host.process_one()
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "幫我整理桌面")


class AfterAnswer(TurnCase):
    def test_after_answer_gets_final_text(self):
        self.host.receive(msg("aa", "晚安"))
        self.host.process_one()
        self.assertEqual(self.answers, [("晚安", "回：晚安")])

    def test_finish_error_never_sends_raw_text(self):
        import line_deliver  # noqa: PLC0415
        self.turn._finish = lambda *a, **k: (_ for _ in ()).throw(ValueError("x"))
        self.host.receive(msg("ab", "晚安"))
        self.host.process_one()
        self.assertEqual(self.sent(), [line_deliver.failure_text("write", retry_hint=False)])  # 只有那一句
        self.assertEqual(self.turn.stats["finish_error"], 1)
        self.assertEqual(self.answers, [])
        self.assertIn("finish_error", self.host.health().get("alert", []))  # 要讓人看得到，不只一行 warning


class SettingsPanel(unittest.TestCase):
    def test_settings_in_the_panel_and_doc(self):
        import settings_doc_rows
        module = "line_control_page.py"
        source = (BRIDGE / module).read_text(encoding="utf-8")
        self.assertIn("drawXlTurn(S.xlturn)", source, module)  # 兩個設定頁都畫大腦每輪的卡
        panel = (BRIDGE / "line_web_panel.py").read_text(encoding="utf-8")
        self.assertIn("xl_turn.panel_state(db, sender)", panel)
        self.assertIn("op in xl_turn.SETTINGS", panel)
        for name in xl_turn.SETTINGS:
            self.assertIn(name, settings_doc_rows.ROWS)
            self.assertTrue(xl_turn.HINTS.get(name))
        db = sqlite3.connect(":memory:")
        self.assertIn("不認得", xl_turn.set_option(db, OWNER, "xlt_burst_parts", "99"))
        state = xl_turn.panel_state(db, OWNER)
        self.assertEqual(state["xlt_burst_merge"], "on")
        self.assertNotIn("xlt_fail_notice", state)
        db.close()


class RouteOffUnchanged(unittest.TestCase):
    """app.py 不建 TurnFlow＝舊路徑完全不碰新模組；Host(turn=None) 和沒掛一樣。"""

    def test_app_does_not_import_new_turn_modules(self):
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        for name in ("xl_turn", "xl_commands", "xl_finish"):
            self.assertNotIn(f"import {name}", source)

    def test_host_without_turn_is_g30(self):
        db = xl_sqlite.connect(":memory:")
        brain = xl_host.EchoBrain()
        host = xl_host.Host(brain, db=db, owner_ids=[OWNER])
        xl_life.set_option(db, host.sender, "life_on", "off")
        try:
            host.receive(msg("g1", "/menu"))
            host.receive(msg("g2", "算了"))
            self.assertEqual(len(host.queue), 2)  # 指令、取消字都照原本的排隊
            host.process_one()
            host.process_one()
            self.assertEqual([said(c["prompt"]) for c in brain.calls], ["/menu", "算了"])
        finally:
            host.stop()
            db.close()


if __name__ == "__main__":
    unittest.main()

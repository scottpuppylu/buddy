"""xl-host 骨架（/receive、/outbox?wait=、/outbox/ack、/heartbeat、/test-inbound）和新測試入口。
全部用記憶體 sqlite（或系統暫存區）、假大腦、假 id；不連 DSH、Discord、LINE。"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_outbox  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_sqlite  # noqa: E402
import xl_test_inbound  # noqa: E402
from said import said  # noqa: E402

OWNER = "U_owner_fake"
OTHER = "U_other_fake"
DSH_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")  # dsh_service.REQUEST_ID_RE（不 import 服務本體）
DSH_SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def xl_host_fail_line():
    import line_deliver  # noqa: PLC0415
    return line_deliver.failure_text("write", retry_hint=False)


def msg(message_id, *, channel="discord", chat="room-1", sender=OWNER, text="嗨", **extra):
    return {"channel": channel, "chat": chat, "sender": sender, "message_id": message_id, "text": text, **extra}


class HostCase(unittest.TestCase):
    reply = "第一句\n\n第二句\n\n第三句"

    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.clock = Clock()
        self.brain = xl_host.EchoBrain(fn=lambda turn: self.reply)
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], clock=self.clock)
        self.host.busy_delay = 0.01
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def ledger(self, request_id):
        return [row[0] for row in self.db.execute("SELECT state FROM ob_outbox WHERE request_id=? ORDER BY seq",
                                                  (request_id,))]

    def receive_and_think(self, message_id, **kw):
        rid = self.host.receive(msg(message_id, **kw))["request_id"]
        self.assertTrue(self.host.process_one())
        return rid


class SettingsTests(unittest.TestCase):
    def test_settings_have_labels_hints_and_legal_defaults(self):
        for name, (label, choices, default) in xl_host.SETTINGS.items():
            self.assertTrue(name.startswith(("xlh_", "xl_", "dc_", "ob_")))  # 多了 dc_interim_after 等
            self.assertIn(default, choices)
            self.assertTrue(label and xl_host.HINTS.get(name))

    def test_panel_state_and_set_option(self):
        db = sqlite3.connect(":memory:")
        state = xl_host.panel_state(db, OWNER)
        self.assertEqual(state["xlh_poll_wait"], "20")
        self.assertEqual(set(state["labels"]), set(xl_host.SETTINGS))
        self.assertIn("：25。", xl_host.set_option(db, OWNER, "xlh_poll_wait", "25"))
        self.assertEqual(xl_host.setting(db, OWNER, "xlh_poll_wait"), "25")
        self.assertEqual(xl_host.set_option(db, OWNER, "xlh_poll_wait", "999"), "不認得這個選項。")
        self.assertEqual(xl_host.set_option(db, OWNER, "nope", "1"), "不認得這個設定。")
        self.assertEqual(xl_host.config(None)["xlh_queue_max"], 20)

    def test_the_panel_shows_and_changes_the_settings(self):
        """兩個設定頁（LINE 面板、Discord 面板）都畫得出 xlh_ 控制項，按下去會改到設定。"""
        import asyncio  # noqa: PLC0415
        import line_control_page  # noqa: PLC0415
        import line_inner  # noqa: PLC0415
        import line_web_panel  # noqa: PLC0415
        self.assertIn("drawXlHost(S.xlhost)", line_control_page.PAGE)
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_inner.init(db)
        msg = asyncio.run(line_web_panel.act(db, None, OWNER, {"op": "xlh_queue_max", "value": "50"}, {}))
        self.assertIn("50", str(msg))
        self.assertEqual(xl_host.config(db, OWNER)["xlh_queue_max"], 50)
        host = xl_host.Host(xl_host.EchoBrain(), db=db, owner_ids=[OWNER], sender=OWNER)
        self.assertEqual(host.cfg("xlh_queue_max"), 50)  # 收發站真的照設定頁的值


class SplitAndCheckTests(unittest.TestCase):
    def test_split_keeps_every_character(self):
        text = "一\n\n二\n\n三\n\n四\n\n五\n\n六\n\n七"
        parts = xl_host.split_bubbles(text, max_parts=5)
        self.assertEqual(len(parts), 5)
        self.assertEqual(re.sub(r"\s", "", "".join(parts)), "一二三四五六七")

    def test_split_hard_cuts_long_part(self):
        parts = xl_host.split_bubbles("字" * 4500, max_chars=2000)
        self.assertEqual([len(p) for p in parts], [2000, 2000, 500])
        self.assertEqual(xl_host.split_bubbles("   "), [])

    def test_long_code_stays_code_in_every_part(self):
        lines = [f"    line_{i} = {i} * 2  # 註解" for i in range(240)]
        for cap in (2000, 900, 400):
            parts = xl_host.split_bubbles("寫好了，給你：\n```python\n" + "\n".join(lines) + "\n```\n改完跟我說。", max_parts=1, max_chars=cap)
            self.assertTrue(all(xl_host.units(part) <= cap for part in parts))
            self.assertEqual([part.count("```") % 2 for part in parts], [0] * len(parts))
            code = [line for part in parts for line in part.splitlines() if line.startswith("    line_")]
            self.assertEqual(code, lines)                     # 一行不多不少，縮排都在
            self.assertTrue(all("```python\n" in part for part in parts if "    line_" in part))
            self.assertTrue(parts[-1].endswith("改完跟我說。"))
        for size in range(1960, 2010):                        # 切點剛好落在收尾附近
            text = "```\n" + "\n".join("x" * 9 for _ in range(size // 10)) + "\n```\n好了"
            parts = xl_host.split_bubbles(text, max_parts=1, max_chars=1970)
            self.assertEqual([part.count("```") % 2 for part in parts], [0] * len(parts))
            self.assertNotIn("```\n```", "|".join(parts))

    def test_code_keeps_its_blank_lines_and_indent(self):
        code = "```python\ndef f(x):\n    a = 1\n\n    b = 2\n    if a:\n\n        return b\n```"
        text = "寫好了\n\n" + code + "\n\n你試試看"
        self.assertEqual(xl_host.split_bubbles(text), ["寫好了", code, "你試試看"])
        self.assertEqual(xl_host.split_bubbles(text, max_parts=1), [text])
        self.assertIn(code, "".join(xl_host.plan_bubbles(text)))
        self.assertEqual(xl_host.split_bubbles("```\n沒關的\n\n  還是一段"), ["```\n沒關的\n\n  還是一段"])

    def test_length_counts_utf16_units_like_discord(self):
        """emoji 算 2 個單位，切出來的每個泡泡都不超過 2000 單位，一個字不丟、不切壞 emoji。"""
        text = "好😀" * 1500  # 1500×3 = 4500 單位
        parts = xl_host.split_bubbles(text, max_chars=2000)
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(xl_host.units(p) <= 2000 for p in parts), [xl_host.units(p) for p in parts])
        self.assertEqual(xl_host.units("😀"), 2)
        self.assertIn("超過 2000 字", " ".join(xl_host.check_bubbles(["😀" * 1001], "discord")))
        self.assertEqual(xl_host.check_bubbles(["😀" * 1000], "discord"), [])

    def test_check_finds_problems(self):
        self.assertEqual(xl_host.check_bubbles(["好喔", "晚點聊"]), [])
        self.assertEqual(xl_host.check_bubbles([]), ["沒有任何泡泡"])
        bad = xl_host.check_bubbles(["【現場】現在 3 點", "我们这样说", "key sk-ant-abcdefghijkl", "字" * 2001, " "])
        joined = "；".join(bad)
        for word in ("內部記號", "簡體字", "金鑰", "超過 2000 字", "空的"):
            self.assertIn(word, joined)


class ReceiveTests(HostCase):
    def test_receive_validates_fields(self):
        for bad in ({}, msg("1", channel="telegram"), msg(""), msg("1", text=""), msg("1", attachments="x"),
                    {**msg("1"), "chat": None}):
            with self.assertRaises(ValueError):
                self.host.receive(bad)
        ok = self.host.receive(msg("1", text="", attachments=[{"name": "a.png"}]))
        self.assertTrue(ok["ok"])

    def test_request_id_and_sessions_fit_dsh_rules(self):
        rid = self.host.receive(msg("1234:abc/../x y"))["request_id"]
        self.assertTrue(rid.startswith("xlh-discord-"))
        self.assertTrue(DSH_REQUEST_ID_RE.fullmatch(rid))
        for item in ({"author": "owner", "channel": "discord", "chat": "x"},
                     {"author": "other", "channel": "line", "chat": "C:12/../34 中文"}):
            sid = self.host.session_for(item)
            self.assertTrue(DSH_SESSION_ID_RE.fullmatch(sid), sid)
            self.assertTrue(sid.startswith("ob-"))
            self.assertNotIn("..", sid)

    def test_author_comes_from_ids_not_from_the_adapter(self):
        self.assertEqual(self.host.receive(msg("1"))["author"], "owner")
        self.assertEqual(self.host.receive(msg("2", sender=OTHER))["author"], "other")
        # 薄轉接層自己說 author=owner 也不算
        self.assertEqual(self.host.receive(msg("3", sender=OTHER, author="owner"))["author"], "other")
        self.assertEqual(self.host.receive(msg("4", context_ids=[OTHER]))["author"], "mixed")
        nobody = xl_host.Host(self.brain, db=None, owner_ids=[])
        self.assertEqual(nobody.receive(msg("5"))["author"], "unknown")

    def test_owner_shares_main_session_others_do_not(self):
        self.receive_and_think("1", channel="discord")
        self.receive_and_think("2", channel="pet", chat="desk")
        self.receive_and_think("3", sender=OTHER, chat="group-9")
        sessions = [call["session_id"] for call in self.brain.calls]
        self.assertEqual(sessions[0], xl_host.MAIN_SESSION)
        self.assertEqual(sessions[1], xl_host.MAIN_SESSION)
        self.assertEqual(sessions[2], "ob-xl-discord-group-9")
        self.assertEqual(self.brain.calls[2]["author"], "other")

    def test_duplicate_message_does_not_call_brain_twice(self):
        first = self.host.receive(msg("1"))
        again = self.host.receive(msg("1"))
        self.assertTrue(again["duplicate"])
        self.assertEqual(first["request_id"], again["request_id"])
        self.assertEqual(len(self.host.queue), 1)

    def test_queue_full_is_refused_not_dropped(self):
        host = xl_host.Host(self.brain, db=None, owner_ids=[OWNER], settings={"xlh_queue_max": 2})
        host.receive(msg("1"))
        host.receive(msg("2"))
        with self.assertRaises(xl_host.QueueFull):
            host.receive(msg("3"))
        self.assertEqual(len(host.queue), 2)

    def test_attachment_note_in_prompt(self):
        self.host.receive(msg("1", text="看", attachments=[{"name": "cat.png"}]))
        self.host.process_one()
        self.assertIn("cat.png", self.brain.calls[0]["prompt"])

    def test_owner_attachment_note_carries_the_local_path(self):
        """使用者的會話帶本機路徑，大腦用檔案工具自己讀；受限會話只看得到檔名。"""
        item = {"name": "notes.md", "mime": "text/markdown", "path": "C:/media/a1.part"}
        self.assertEqual(xl_host._attachment_note(item, True), "notes.md（text/markdown，本機 C:/media/a1.part）")
        self.assertEqual(xl_host._attachment_note(item, False), "notes.md")

    def test_long_text_is_not_cut_silently(self):
        """上限和舊 bridge 一樣 20000 字；超過的話大腦會被告知後面沒收進來。"""
        self.assertEqual(xl_host.TEXT_LIMIT, 20000)
        # 兩則隔很久（不然會被「分段貼上」併成一則）
        self.host.receive(msg("1", text="字" * 12000))
        self.clock.now += 100
        self.host.receive(msg("2", text="長" * (xl_host.TEXT_LIMIT + 345)))
        self.clock.now += 100
        self.host.process_one()
        self.host.process_one()
        short, long_ = self.brain.calls[0]["prompt"], self.brain.calls[1]["prompt"]
        self.assertEqual(said(short), "字" * 12000)  # 12000 字整段進大腦，沒有提示
        self.assertTrue(said(long_).startswith("長" * xl_host.TEXT_LIMIT))
        self.assertIn("後面 345 字沒收進來", long_)


class OutboxTests(HostCase):
    def test_bubbles_go_one_at_a_time_and_only_ok_true_counts(self):
        rid = self.receive_and_think("1")
        self.assertEqual(self.ledger(rid), ["pending"] * 3)
        first = self.host.take("discord")
        self.assertEqual([i["seq"] for i in first], [0])
        self.assertEqual(first[0]["target"], "room-1")
        self.assertEqual(self.ledger(rid)[0], "sending")
        self.assertEqual(self.host.take("discord"), [])  # 第二則要等第一則 ok
        self.assertEqual(self.host.ack(first[0]["key"], True)["state"], "sent")
        second = self.host.take("discord")
        self.assertEqual([i["seq"] for i in second], [1])
        self.assertEqual(self.host.ack(second[0]["key"], "true")["state"], "unknown")  # 字串 "true" 不算
        self.assertEqual(self.ledger(rid), ["sent", "unknown", "not_sent"])  # 第三則取消，不送半句
        self.assertEqual(self.host.take("discord"), [])

    def test_failed_ack_with_result(self):
        rid = self.receive_and_think("1")
        item = self.host.take()[0]
        result = self.host.ack(item["key"], False, "not_sent")
        self.assertEqual(result["state"], "not_sent")
        self.assertEqual(len(result["cancelled"]), 2)
        self.assertEqual(self.ledger(rid), ["not_sent"] * 3)
        rid2 = self.receive_and_think("2")
        item = self.host.take()[0]
        self.assertEqual(self.host.ack(item["key"], False, "refused")["state"], "blocked")
        self.assertEqual(self.ledger(rid2), ["blocked", "not_sent", "not_sent"])

    def test_ack_for_bubble_not_handed_out_is_refused(self):
        rid = self.receive_and_think("1")
        key = line_outbox.key_of(rid, 0)
        self.assertFalse(self.host.ack(key, True)["ok"])
        self.assertEqual(self.ledger(rid)[0], "pending")

    def test_channel_filter(self):
        self.receive_and_think("1", channel="line", chat="U1")
        self.assertEqual(self.host.take("discord"), [])
        self.assertEqual(len(self.host.take("line")), 1)

    def test_ack_timeout_becomes_unknown_and_is_never_resent(self):
        rid = self.receive_and_think("1")
        item = self.host.take()[0]
        self.clock.now += 61
        self.assertEqual(self.host.sweep(), 1)
        self.assertEqual(self.ledger(rid), ["unknown", "pending", "pending"])  # 後面的留著，不丟
        late = self.host.ack(item["key"], True)  # 遲到的回報：帳上更正成 sent
        self.assertTrue(late["late"])
        self.assertEqual(self.ledger(rid)[0], "sent")

    def test_brain_duplicate_does_not_resend(self):
        rid = self.receive_and_think("1")
        for _ in range(3):
            item = self.host.take()[0]
            self.host.ack(item["key"], True)
        self.assertEqual(self.ledger(rid), ["sent"] * 3)
        # 同一個 request_id 又跑一次（例如重開後 DSH 回 duplicate）：已送的不會再放出去
        self.assertEqual(self.host.enqueue_reply(rid, ["第一句", "第二句", "第三句"]), [])
        self.assertEqual(self.host.take(), [])

    def test_brain_failure_makes_no_bubbles(self):
        self.brain.fn = lambda turn: (_ for _ in ()).throw(RuntimeError("boom"))
        rid = self.receive_and_think("1")
        # 使用者那邊多一句失敗說明（不是答案泡泡）；別人那邊仍然什麼都不送
        self.assertEqual(self.ledger(rid), ["pending"])
        self.assertEqual([i["text"] for i in self.host.take()], [xl_host_fail_line()])
        self.assertEqual(self.host.errors[-1]["request_id"], rid)
        self.assertEqual(self.host.stats["brain_error"], 1)
        other = self.receive_and_think("2", sender="U_friend", chat="group-1")
        self.assertEqual(self.ledger(other), [])

    def test_brain_busy_is_retried(self):
        answers = [{"ok": False, "busy": True}, {"ok": False, "busy": True}, {"ok": True, "text": "好"}]

        class BusyBrain:
            calls = 0

            def run(self, turn):
                BusyBrain.calls += 1
                return answers.pop(0)

        host = xl_host.Host(BusyBrain(), db=self.db, owner_ids=[OWNER], clock=self.clock)
        host.busy_delay = 0.01
        rid = host.receive(msg("1"))["request_id"]
        host.process_one()
        self.assertEqual(BusyBrain.calls, 3)
        self.assertEqual(self.ledger(rid), ["pending"])

    def test_long_poll_wakes_up_when_reply_arrives(self):
        self.host.start()
        got = {}

        def poll():
            started = time.monotonic()
            got["items"] = self.host.take("discord", wait=10)
            got["seconds"] = time.monotonic() - started

        thread = threading.Thread(target=poll)
        thread.start()
        time.sleep(0.2)
        self.host.receive(msg("1"))
        thread.join(15)
        self.assertEqual(len(got["items"]), 1)
        self.assertLess(got["seconds"], 5)

    def test_wait_zero_returns_immediately_and_wait_is_capped(self):
        started = time.monotonic()
        self.assertEqual(self.host.take(wait=0), [])
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(xl_host.POLL_CAP, 25)

    def test_ledger_has_no_content(self):
        self.receive_and_think("1")
        columns = [row[1] for row in self.db.execute("PRAGMA table_info(ob_outbox)")]
        dump = json.dumps(self.db.execute("SELECT * FROM ob_outbox").fetchall(), ensure_ascii=False)
        self.assertNotIn("第一句", dump)
        self.assertNotIn("text", columns)


class RecoverTests(unittest.TestCase):
    def test_restart_marks_sending_unknown_and_lost_pending_not_sent(self):
        db = xl_sqlite.connect(":memory:")
        host = xl_host.Host(xl_host.EchoBrain(fn=lambda t: "一\n\n二"), db=db, owner_ids=[OWNER])
        rid = host.receive(msg("1"))["request_id"]
        host.process_one()
        host.take()  # 第一則 sending，第二則 pending
        line_outbox.reserve("line-old-req", "line", OWNER, 1, db=db)  # LINE 舊路徑的帳：不能被動到
        xl_host.Host(xl_host.EchoBrain(), db=db, owner_ids=[OWNER])  # 重開
        states = dict(db.execute("SELECT key, state FROM ob_outbox").fetchall())
        self.assertEqual(states[line_outbox.key_of(rid, 0)], "unknown")
        self.assertEqual(states[line_outbox.key_of(rid, 1)], "not_sent")
        self.assertEqual(states[line_outbox.key_of("line-old-req", 0)], "pending")
        db.close()


class HeartbeatAndTestInboundTests(HostCase):
    def test_heartbeat_clips_and_health_reports_stale(self):
        out = self.host.heartbeat({"adapter": "discord js", "snapshot": {"recent": list(range(100)), "note": "x" * 999}})
        self.assertEqual(out["adapter"], "discord-js")
        self.assertEqual(out["commands"], [])
        snap = self.host.heartbeats["discord-js"]["snapshot"]
        self.assertEqual(len(snap["recent"]), 30)
        self.assertEqual(len(snap["note"]), 300)
        self.assertFalse(self.host.health()["adapters"]["discord-js"]["stale"])
        self.clock.now += 120
        self.assertTrue(self.host.health()["adapters"]["discord-js"]["stale"])

    def test_health_reports_turn_in_progress_and_stuck(self):
        """/health 要看得到「正在想的那一輪」，想太久標 stuck＋alert；想完歸零。"""
        seen = []

        def think(turn):
            seen.append(self.host.health())
            self.clock.now += xl_host.STUCK_AFTER + 1
            seen.append(self.host.health())
            return "好"

        self.brain.fn = think
        idle = self.host.health()
        self.assertEqual((idle["inflight"], idle["inflight_age_s"], idle["stuck"]), (0, None, False))
        self.assertNotIn("alert", idle)
        self.host.receive(msg("k5"))
        self.assertTrue(self.host.process_one())
        self.assertEqual((seen[0]["inflight"], seen[0]["inflight_age_s"], seen[0]["stuck"]), (1, 0.0, False))
        self.assertTrue(seen[1]["stuck"])
        self.assertIn("stuck", seen[1]["alert"])
        after = self.host.health()
        self.assertEqual((after["inflight"], after["stuck"]), (0, False))

    def test_flagged_problem_alerts_for_an_hour(self):
        self.host.flag("finish_error", "rid-x")
        self.assertEqual(self.host.health()["alert"], ["finish_error"])
        self.clock.now += 3601
        self.assertNotIn("alert", self.host.health())

    def test_test_inbound_is_side_effect_free(self):
        out = self.host.test_inbound({"text": "測試一下"})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["bubbles"], ["第一句", "第二句", "第三句"])
        self.assertRegex(self.brain.calls[-1]["session_id"], rf"^{xl_host.TEST_SESSION}-\d{{8}}$")
        self.assertTrue(self.brain.calls[-1]["test"])
        self.assertEqual(len(self.host.queue), 0)
        self.assertEqual(self.host.items, {})
        tables = [r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE name='ob_outbox'")]
        if tables:
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ob_outbox").fetchone()[0], 0)

    def test_test_inbound_reports_format_problems(self):
        self.reply = "【現場】我们走吧"
        out = self.host.test_inbound({"text": "x"})
        self.assertFalse(out["ok"])
        self.assertTrue(any("內部記號" in p for p in out["problems"]))


class HttpTests(unittest.TestCase):
    def setUp(self):
        # 和正式 xl-host 一樣用上鎖的連線（xl_sqlite）。這裡 HTTP 執行緒和 worker 同時用同一條連線，
        # 用沒上鎖的 sqlite3 連線會偶爾丟「cannot commit」「SystemError」，outbox 拿到 0 則（test_full_flow 偶發紅）。
        self.db = xl_sqlite.connect(":memory:")
        self.host = xl_host.Host(xl_host.EchoBrain(fn=lambda t: "好\n\n喔"), db=self.db, owner_ids=[OWNER],
                                 settings={"xlh_queue_max": 10}).start()
        self.token = "t" * 40
        self.server = xl_host.make_server(self.host, self.token, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.host.stop()
        self.db.close()

    def call(self, method, path, body=None, token="default", headers=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {self.token if token == 'default' else token}")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_auth_host_and_content_type(self):
        self.assertEqual(self.call("GET", "/health", token=None)[0], 401)
        self.assertEqual(self.call("GET", "/health", token="wrong")[0], 401)
        self.assertEqual(self.call("GET", "/health", headers={"Host": "evil.example:80"})[0], 403)
        self.assertEqual(self.call("GET", "/health")[0], 200)
        self.assertEqual(self.call("GET", "/nope")[0], 404)
        self.assertEqual(self.call("GET", "/outbox?channel=telegram&wait=0")[0], 400)
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/receive", data=b"{}", method="POST")
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Content-Type", "text/plain")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 415)

    def test_bound_to_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_full_flow_over_http(self):
        code, got = self.call("POST", "/receive", msg("m1"))
        self.assertEqual(code, 200)
        self.assertEqual(self.call("POST", "/receive", msg("m1"))[1]["duplicate"], True)
        texts = []
        for _ in range(2):
            code, out = self.call("GET", "/outbox?channel=discord&wait=10")
            self.assertEqual(code, 200)
            self.assertEqual(out["count"], 1)
            item = out["items"][0]
            texts.append(item["text"])
            code, acked = self.call("POST", "/outbox/ack", {"acks": [{"key": item["key"], "ok": True}]})
            self.assertEqual(acked["results"][0]["state"], "sent")
        self.assertEqual(texts, ["好", "喔"])
        states = [r[0] for r in self.db.execute("SELECT state FROM ob_outbox WHERE request_id=?",
                                                 (got["request_id"],))]
        self.assertEqual(states, ["sent", "sent"])
        self.assertEqual(self.call("POST", "/outbox/ack", {"ok": True})[0], 400)
        code, beat = self.call("POST", "/heartbeat", {"adapter": "discord", "snapshot": {}})
        self.assertEqual(code, 200)
        code, test = self.call("POST", "/test-inbound", {"text": "測試"})
        self.assertTrue(test["ok"])
        self.assertEqual(self.call("POST", "/receive", {"channel": "x"})[0], 400)

    def test_queue_full_answers_429(self):
        host = xl_host.Host(xl_host.EchoBrain(), db=None, owner_ids=[OWNER], settings={"xlh_queue_max": 10})
        server = xl_host.make_server(host, self.token, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        self.port = server.server_address[1]
        codes = [self.call("POST", "/receive", msg(f"q{i}"))[0] for i in range(11)]  # 沒開 worker：一直排隊
        self.assertEqual(codes[:10], [200] * 10)
        self.assertEqual(codes[10], 429)


class DshTaskBrainTests(unittest.TestCase):
    """DshTaskBrain 對一個假的 /task（不是真的 DSH）：送的欄位、409 busy、沒權杖。"""

    def serve(self, code, payload):
        seen = {}

        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):  # noqa: N802
                seen["path"] = self.path
                seen["auth"] = self.headers.get("Authorization")
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return f"http://127.0.0.1:{server.server_address[1]}", seen

    def turn(self):
        return {"prompt": "嗨", "session_id": "ob-xl-main", "request_id": "xlh-discord-1", "author": "owner"}

    def test_sends_onebrain_fields(self):
        url, seen = self.serve(200, {"ok": True, "text": "好", "usage": {"input_tokens": 3}, "model": "m"})
        out = xl_host.DshTaskBrain(url, token="k" * 40).run(self.turn())
        self.assertTrue(out["ok"])
        self.assertEqual(out["text"], "好")
        self.assertEqual(seen["path"], "/task")
        self.assertEqual(seen["body"], {"prompt": "嗨", "session_id": "ob-xl-main", "profile": "main",
                                        "request_id": "xlh-discord-1", "author": "owner"})
        self.assertEqual(seen["auth"], "Bearer " + "k" * 40)

    def test_busy_and_errors(self):
        url, _ = self.serve(409, {"ok": False, "error": "busy", "reason": "busy"})
        self.assertTrue(xl_host.DshTaskBrain(url, token="k" * 40).run(self.turn())["busy"])
        url, _ = self.serve(502, {"ok": False, "error": "upstream"})
        out = xl_host.DshTaskBrain(url, token="k" * 40).run(self.turn())
        self.assertFalse(out["ok"])
        self.assertEqual(out["error"], "upstream")
        down = xl_host.DshTaskBrain("http://127.0.0.1:9", token="k" * 40, timeout=2).run(self.turn())
        self.assertFalse(down["ok"])


class TestEntryTests(unittest.TestCase):
    """新測試入口：一個指令走完整條路（假大腦，離線）。"""

    def test_fake_mode_passes(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = xl_test_inbound.main(["--fake"])
        self.assertEqual(code, 0, out.getvalue())
        result = json.loads(out.getvalue())
        # 預設 discord＋owner 多一步「輸入中」檢查
        self.assertEqual([s["step"] for s in result["steps"]], ["test-inbound", "flow", "typing"])
        self.assertEqual(set(result["steps"][1]["ledger"]), {"sent"})  # 假大腦照念他那句

    def test_fake_mode_other_author_on_pet(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = xl_test_inbound.main(["--author", "other", "--channel", "pet"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["steps"][1]["author"], "other")


if __name__ == "__main__":
    unittest.main()

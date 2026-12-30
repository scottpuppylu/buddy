"""她還沒送出去、他又補一句 → 連同新的那句一起重想；已經動手做事的那一輪不重來。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import guard_events  # noqa: E402
import xl_rethink  # noqa: E402
import xl_turn  # noqa: E402
from test_g3b2_turn import OTHER, TurnCase, msg  # noqa: E402

USAGE = {"input": 1000, "output": 100, "cache_read": 0, "cache_write": 0}
JOBS = ("CREATE TABLE jobs (channel TEXT NOT NULL, event_id TEXT NOT NULL, sender TEXT NOT NULL, prompt TEXT, "
        "reply TEXT, sent_at REAL NOT NULL, received_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued', "
        "PRIMARY KEY(channel, event_id))")


class Rethink(TurnCase):
    """假大腦：每想一輪，他就在她想的時候補 self.later 裡的一句。"""

    def setUp(self):
        super().setUp()
        self.later, self.prompts, self.tools, self.notes = [], [], [], []
        host, test = self.host, self

        class Brain:
            def run(self_, turn):
                test.prompts.append(turn["prompt"])
                text = f"第{len(test.prompts)}版"
                if test.later:
                    nxt = test.later.pop(0)
                    host.receive(nxt) if isinstance(nxt, dict) else nxt()
                return {"ok": True, "text": text, "usage": dict(USAGE), "model": "claude-haiku-4-5",
                        "tools_called": list(test.tools)}

        self.host.brain = Brain()
        patch = mock.patch.object(guard_events, "note", lambda rule, kind, *a, **k: self.notes.append((rule, kind)))
        patch.start()
        self.addCleanup(patch.stop)

    def run_all(self, first, *later):
        self.later = list(later)
        self.host.receive(first)
        while self.host.process_one():
            pass
        return self.sent()

    def rows(self):
        try:
            return self.db.execute("SELECT reason, usd FROM xl_rethink ORDER BY id").fetchall()
        except Exception:  # noqa: BLE001
            return []

    def test_plain_chat_thinks_again_with_both_lines(self):
        out = self.run_all(msg("a1", "我今天好累"), msg("a2", "但是考試過了"))
        self.assertEqual(out, ["第2版"])  # 舊的那段沒送
        self.assertIn("我今天好累\n但是考試過了", self.prompts[1])
        self.assertIn("還沒送出去", self.prompts[1])
        self.assertEqual([r[0] for r in self.rows()], ["rethink"])
        self.assertGreater(self.rows()[0][1], 0)  # 多花的費用有記
        self.assertEqual(self.notes, [])

    def test_his_screenshot_follows_to_the_turn_that_is_sent(self):
        """傳了圖、她還沒回他又補一句 → 圖改記到真的送出去的那一輪。"""
        import line_ownlife  # noqa: PLC0415
        line_ownlife._shots_init(self.db)
        first = dict(msg("a1", "你看這張"), attachments=[{"name": "s.png", "mime": "image/png", "path": "s.png"}])
        rid = self.host.request_id_of(first)
        with self.db:
            self.db.execute("INSERT INTO ownlife_shots (path, turn_at, rid) VALUES ('x', 0, ?)", (rid,))
        self.assertEqual(self.run_all(first, msg("a2", "是不是很好笑")), ["第2版"])
        self.assertEqual(self.db.execute("SELECT rid FROM ownlife_shots").fetchone()[0],
                         self.host.request_id_of(msg("a2", "")))

    def test_only_looked_up_her_diary_still_thinks_again(self):
        self.tools = ["mcp__mylog__my_log", "memory_search", "web_search"]
        self.assertEqual(self.run_all(msg("b1", "你昨天在幹嘛"), msg("b2", "下午那時候")), ["第2版"])

    def test_three_lines_in_a_row(self):
        out = self.run_all(msg("c1", "欸"), msg("c2", "我跟你說"), msg("c3", "我升職了"))
        self.assertEqual(out, ["第3版"])
        self.assertIn("欸\n我跟你說\n我升職了", self.prompts[2])

    def test_photo_added_is_part_of_it(self):
        photo = msg("d2", "", attachments=[{"name": "cat.png", "path": "x/cat.png", "kind": "image"}])
        self.assertEqual(self.run_all(msg("d1", "你看"), photo), ["第2版"])
        self.assertIn("cat.png", self.prompts[1])
        self.assertIn("你看", self.prompts[1])

    def test_turn_that_did_something_is_not_repeated(self):
        for tool in ("remember", "run_command", "some_new_tool"):
            self.prompts.clear()
            self.tools = [tool]
            out = self.run_all(msg(f"e1{tool}", "幫我記一下"), msg(f"e2{tool}", "謝謝"))
            self.assertEqual(out, ["第1版", "第2版"], tool)  # 兩句都回，前一輪不重來
        self.assertEqual({r[0] for r in self.rows()}, {"tools"})
        self.assertIn(("xlt_rethink", "tools"), self.notes)

    def test_authorized_or_task_turn_is_not_repeated(self):
        grant = {"block": "【本輪授權 #ab】他在 Discord 回了「好」，同意你剛剛列的〔待確認動作〕，只准做下面這幾件，其他一律不做：\n- 刪除｜a.txt", "tail": "#ab"}
        self.assertEqual(len(self.run_all(msg("f1", "好", authz=grant), msg("f2", "快點"))), 2)
        self.assertEqual(len(self.run_all(msg("f3", "整理桌面", hint="【交辦】他把這件事交給你"), msg("f4", "快點"))), 2)
        self.assertEqual([r[0] for r in self.rows()], ["authz", "intent"])

    def test_read_only_grant_is_ordinary_chat(self):
        grant = {"block": "【本輪授權 #ab】無：只能讀取、查詢、截圖", "tail": "#ab"}
        self.assertEqual(self.run_all(msg("g1", "嗨", authz=grant), msg("g2", "在嗎", authz=grant)), ["第2版"])

    def test_stops_after_the_cap(self):
        out = self.run_all(msg("h1", "1"), msg("h2", "2"), msg("h3", "3"), msg("h4", "4"))
        self.assertEqual(out, ["第3版", "第4版"])  # 重想 2 次後先送出來，第 4 句自己一輪
        self.assertEqual([r[0] for r in self.rows()], ["rethink", "rethink", "cap"])

    def test_off(self):
        xl_turn.set_option(self.db, self.host.sender, "xlt_rethink", "off")
        self.assertEqual(self.run_all(msg("i1", "一"), msg("i2", "二")), ["第1版", "第2版"])

    def test_other_room_other_person_and_commands_do_not_count(self):
        for later in (msg("j2", "嗨", chat="room-x"), msg("j3", "嗨", sender=OTHER), msg("j4", "/new")):
            self.prompts.clear()
            self.run_all(msg("j1" + later["message_id"], "一"), later)
            self.assertNotIn("還沒送出去", "".join(self.prompts), later)
        self.assertEqual(self.rows(), [])

    def test_waits_for_the_line_the_bridge_is_still_collecting(self):
        """他剛傳、bridge 還在等他講完：等它交過來，一起想。"""
        self.db.execute(JOBS)

        def typed():
            self.db.execute("INSERT INTO jobs VALUES ('discord','k2',?,'還有一件事','room-t',?,?,'xl')",
                            (self.host.sender, time.time(), time.time()))
            threading.Timer(0.6, lambda: self.host.receive(msg("k2", "還有一件事"))).start()
        self.assertEqual(self.run_all(msg("k1", "一", sender=self.host.sender), typed), ["第2版"])

    def test_wait_has_a_limit(self):
        self.db.execute(JOBS)
        stuck = lambda: self.db.execute("INSERT INTO jobs VALUES ('discord','l2',?,'x','room-t',?,?,'xl')",  # noqa: E731
                                        (self.host.sender, time.time(), time.time()))
        started = time.monotonic()
        with mock.patch.object(xl_rethink.wait_for_him, "__kwdefaults__",
                               {**xl_rethink.wait_for_him.__kwdefaults__, "limit": 0.8}):
            self.assertEqual(self.run_all(msg("l1", "一", sender=self.host.sender), stuck), ["第1版"])
        self.assertLess(time.monotonic() - started, 3)

    def test_cancel_while_waiting_to_think_again(self):
        """重想之前他說算了：都不送，下一句她知道那段沒送出去。"""
        self.later = [msg("m2", "還有")]
        self.host.receive(msg("m1", "幫我想"))
        self.host.process_one()
        self.assertTrue(self.host.queue[0]["rethought"])
        self.host.receive(msg("m3", "算了"))
        self.assertFalse(self.host.process_one())
        self.assertEqual(self.sent(), [])
        self.host.receive(msg("m4", "晚安"))
        self.host.process_one()
        self.assertIn("沒有送出去", self.prompts[-1])

    def test_quote_fact_follows(self):
        quote = "他這句是用「回覆」回你剛才說的：「早安」"
        self.later = [msg("n2", "對吧")]
        self.host.receive(msg("n1", "這句", hint=quote))
        self.host.process_one()
        self.assertIn("他說「這句」那句是用「回覆」", self.host.queue[0]["hint"])

    def test_reaction_she_picked_in_the_dropped_one_is_not_used(self):
        import xl_react
        answers = iter(["恭喜[表情:🎉]", "啊，那真可惜"])
        self.host.brain.run = lambda turn: (self.later and self.host.receive(self.later.pop(0)),
                                            {"ok": True, "text": next(answers), "usage": {}, "model": "m"})[1]
        self.assertEqual(self.run_all(msg("o1", "我考上了"), msg("o2", "才怪")), ["啊，那真可惜"])
        for mid in ("o1", "o2"):
            self.assertEqual(xl_react.take_marks(self.db, self.host.request_id_of(msg(mid))), [])


if __name__ == "__main__":
    unittest.main()

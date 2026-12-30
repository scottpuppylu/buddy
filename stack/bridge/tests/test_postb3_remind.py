"""用講的一律是聊天；提醒由她用 reminder 工具設、改、取消、列出，她看得到還沒響的（有編號）。
只用暫存資料庫，不叫模型。她聽不聽得懂那句話，用真模型測（stack/evals/remind_real.py）。"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402
from tests import chat_stub  # noqa: E402

import line_inner  # noqa: E402
import line_schedule as S  # noqa: E402
import mylog_mcp  # noqa: E402
import test_integ_i2_bond as I2  # noqa: E402
import xl_bond  # noqa: E402
import xl_mind  # noqa: E402
import xl_work  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

NOW = datetime(2026, 11, 15, 10, 0, tzinfo=TAIPEI)  # 週日早上


def database(path=":memory:"):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    S.init(db)
    line_inner.set_setting(db, "u1", "notify_channel", "兩邊都送")  # 測 LINE 推送那條路：選兩邊都送、Discord 沒接上就只剩 LINE
    return db


def at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=TAIPEI).timestamp()


class Base(unittest.TestCase):
    def setUp(self):
        self.db = database()
        self.addCleanup(self.db.close)

    def put(self, text, due, repeat="none", created=None):
        with self.db:
            return self.db.execute(
                "INSERT INTO reminders (channel, sender, text, due, repeat, created_at) VALUES ('line','u1',?,?,?,?)",
                (text, due, repeat, NOW.timestamp() - 7200 if created is None else created)).lastrowid

    def use(self, _error=False, **args):
        text, error = S.remind_tool(self.db, "u1", args, now=NOW)
        self.assertEqual(error, _error, text)
        return text

    def rows(self):
        return [(r["id"], r["text"], r["due"], r["done"]) for r in self.db.execute("SELECT * FROM reminders ORDER BY id")]


# 以前會被程式搶走的說法：現在每一句都要原樣到她那裡
CHAT = ("明天早上8點提醒我繳電話費", "把帶證件的提醒改到明晚八點", "取消帶證件的提醒", "那個提醒改成八點", "提醒我喝水",
        "老闆把會議提醒改到下午三點", "怎麼把提醒改成八點", "今天好累\n取消那個提醒\n晚餐吃什麼", "早上八點提醒我吃藥，每天都要",
        "我媽每天早上八點都會提醒我吃藥", "忘掉我學過吉他", "考完再問我")


class EverySentenceIsChat(unittest.TestCase):
    def test_only_fixed_commands_are_taken(self):
        for text in CHAT:
            self.assertFalse(S.is_schedule_command(text), text)
            self.assertIsNone(asyncio.run(S.handle(None, None, "line", "u1", text, now=NOW)), text)
        for text in ("取消提醒 3", "刪除提醒 #3", "我的提醒", "/提醒 明天八點 繳費", "/remind", "/早報 開 07:00"):
            self.assertTrue(S.is_schedule_command(text), text)


class Tool(Base):
    def test_add_says_exactly_what_was_stored(self):
        said = self.use(action="add", text="吃藥", when="2026-11-16 08:00", repeat="daily")
        self.assertIn("#1 2026-11-16（週一）早上 08:00，每天重複：吃藥", said)
        row = self.db.execute("SELECT channel, sender, due, repeat, origin FROM reminders").fetchone()
        self.assertEqual(tuple(row), ("line", "u1", at(16, 8), "daily", ""))

    def test_noon_and_after_midnight_are_said_in_full(self):
        for when, want in (("2026-11-15 12:00", "（週日）中午 12:00"), ("2026-11-15 11:00", "（週日）早上 11:00"), ("2026-11-16 01:00", "（週一）凌晨 01:00"),
                           ("2026-11-16 00:00", "（週一）凌晨 00:00"), ("2026-11-15T21:30:00", "（週日）晚上 21:30")):
            self.assertIn(want, self.use(action="add", text=when, when=when))

    def test_in_minutes(self):
        self.use(action="add", text="關火", in_minutes=30)
        self.assertEqual(self.rows()[0][2], at(15, 10, 30))

    def test_what_cannot_be_stored_is_said_and_nothing_is_written(self):
        for args, word in (({"text": "吃藥", "when": "2026-11-15 08:00"}, "已經過了"), ({"text": "吃藥"}, "時間"),
                           ({"text": " ", "when": "2026-11-16 08:00"}, "text"), ({"text": "x", "when": "明天八點"}, "看不懂"),
                           ({"text": "x", "when": "2026-11-16"}, "看不懂"),
                           ({"text": "x", "when": "2026-11-16 08:00", "repeat": "yearly"}, "repeat")):
            said = self.use(True, action="add", **args)
            self.assertIn(word, said)
            self.assertIn("沒存", said)
        self.assertEqual(self.rows(), [])

    def test_repeat_whose_first_time_passed_starts_next_time(self):
        self.use(action="add", text="吃藥", when="2026-11-15 08:00", repeat="daily")
        self.use(action="add", text="打卡", when="2026-11-15 11:00", repeat="weekdays")  # 週日 → 週一
        self.use(action="add", text="繳房租", when="2026-12-31 09:00", repeat="monthly")
        self.assertEqual([r[2] for r in self.rows()][:2], [at(16, 8), at(16, 11)])
        self.assertEqual(self.db.execute("SELECT anchor_day FROM reminders WHERE id=3").fetchone()[0], 31)

    def test_same_one_twice_is_one(self):
        for _ in range(2):
            said = self.use(action="add", text="吃藥", when="2026-11-16 08:00")
        self.assertIn("本來就有", said)
        self.assertEqual(len(self.rows()), 1)

    def test_change_moves_only_what_was_given(self):
        rid = self.put("帶證件", at(16, 8))
        self.put("吃藥", at(15, 22), repeat="daily")
        self.assertIn("原本是", self.use(action="change", id=rid, when="2026-11-16 20:00"))
        self.assertEqual(self.rows()[0], (rid, "帶證件", at(16, 20), 0))
        self.use(action="change", id=2, when="2026-11-15 23:00")  # 重複的改時間，重複留著
        self.assertEqual(tuple(self.db.execute("SELECT due, repeat FROM reminders WHERE id=2").fetchone()), (at(15, 23), "daily"))
        self.use(action="change", id=rid, repeat="weekly")
        self.use(action="change", id=rid, text="帶護照")
        row = self.db.execute("SELECT text, due, repeat FROM reminders WHERE id=1").fetchone()
        self.assertEqual(tuple(row), ("帶護照", at(16, 20), "weekly"))
        self.use(True, action="change", id=rid)

    def test_cancel_and_unknown_number(self):
        self.put("帶證件", at(16, 8))
        self.put("倒垃圾", at(16, 21))
        for action in ("cancel", "change"):
            self.assertIn("#1 ", self.use(True, action=action, id=9, text="x"))  # 沒這個編號：列出現有的
        self.assertIn("帶證件", self.use(action="cancel", id=1))
        self.assertEqual([r[3] for r in self.rows()], [1, 0])
        self.use(True, action="cancel", id=1)  # 取消過、響過的不能再動
        self.assertIn("倒垃圾", self.use(action="list"))

    def test_someone_elses_reminder_is_not_touched(self):
        self.put("帶證件", at(16, 8))
        with self.db:
            self.db.execute("UPDATE reminders SET sender='u2'")
        self.use(True, action="change", id=1, when="2026-11-16 20:00")
        self.use(True, action="cancel", id=1)
        self.assertNotIn("帶證件", self.use(action="list"))
        self.assertEqual(self.rows()[0][2:], (at(16, 8), 0))

    def test_list_is_bounded_and_says_how_many_more(self):
        for n in range(S.LIST_MAX + 3):
            self.put(f"事{n}", at(16, 8) + n)
        self.assertIn("還有 3 個", self.use(action="list"))

    def test_number_still_works_without_her(self):
        self.put("帶證件", at(16, 8))
        self.assertIn("取消了", asyncio.run(S.handle(self.db, None, "line", "u1", "取消提醒 1", now=NOW)))

    def test_rings_once_at_the_new_time_even_after_reopen(self):
        folder = tempfile.mkdtemp(prefix="postb3_remind_")
        path = os.path.join(folder, "t.sqlite3")
        db = database(path)
        self.db.close()
        self.db = db
        self.put("帶證件", at(16, 8))
        self.use(action="change", id=1, when="2026-11-16 20:00")
        db.close()
        self.db = db = database(path)
        async def run(moments):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(404))) as http:
                scheduler = S.Scheduler(db, http, None, None, lambda *a: None)
                for moment in moments:
                    await scheduler.tick(moment)

        asyncio.run(run([datetime(2026, 11, 16, 8, 1, tzinfo=TAIPEI)]))
        self.assertEqual(chat_stub.waiting(db), [])
        late = datetime(2026, 11, 16, 20, 1, tzinfo=TAIPEI)
        asyncio.run(run([late, late + timedelta(minutes=1)]))
        self.assertEqual(len(chat_stub.waiting(db)), 1)
        db.close()
        os.remove(path)
        os.rmdir(folder)


class Server(unittest.TestCase):
    """真的 MCP 入口：另開連線寫進同一張表。"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="postb3f_")
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "line.sqlite3")
        self.db = database(self.path)
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute("CREATE TABLE owners (sender TEXT)")
            self.db.execute("INSERT INTO owners VALUES ('u1')")
            self.db.execute("CREATE TABLE xl_inbox (request_id TEXT, channel TEXT, target TEXT, sender TEXT, author TEXT, at REAL)")
            self.db.execute("INSERT INTO xl_inbox VALUES ('r1','discord','c','u1','him',1)")

    def call(self, **args):
        got = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": "reminder", "arguments": args}}, self.path)
        return got["result"]["content"][0]["text"], got["result"]["isError"]

    def test_set_from_discord_rings_on_discord(self):
        self.assertFalse(self.call(action="add", text="倒垃圾", when="2099-01-01 08:00")[1])
        row = self.db.execute("SELECT channel, sender, origin FROM reminders").fetchone()
        self.assertEqual(tuple(row), ("line", "u1", "discord"))
        self.assertIn("倒垃圾", S.list_reminders(self.db, "line", "u1"))

    def test_standby_mode_does_nothing(self):
        with mock.patch.object(xl_mind, "_is_standby", lambda _o: True):
            self.assertTrue(self.call(action="add", text="倒垃圾", when="2099-01-01 08:00")[1])
        self.assertEqual(self.db.execute("SELECT count(*) FROM reminders").fetchone()[0], 0)

    def test_listed_with_strict_schema_and_not_redone(self):
        tool = next(t for t in mylog_mcp.TOOLS if t["name"] == "reminder")
        self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertNotIn("reminder", xl_work.LOOK_TOOL_NAMES)  # 會留下後果：他補一句時那一輪不重來


class SheSees(I2.Base):
    def setUp(self):
        super().setUp()
        S.init(self.db)

    def test_waiting_ones_are_in_her_scene(self):
        base = I2.BASE
        with self.db:
            for text, due, done in (("帶證件", base + 3600, 0), ("響過的", base - 60, 1)):
                self.db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at, done) "
                                "VALUES ('line', ?, ?, ?, 'none', ?, ?)", (I2.OWNER, text, due, base - 99, done))
        scene = xl_bond.scene_block(self.db, I2.OWNER, now=base)
        self.assertRegex(scene, r"#1 .*帶證件")
        self.assertIn("reminder 工具", scene)
        self.assertNotIn("響過的", scene)
        I2.STANDBY.add(I2.OWNER)
        self.assertEqual(xl_bond.scene_block(self.db, I2.OWNER, now=base), "")

    def test_long_text_and_many_are_bounded(self):
        with self.db:
            for n in range(8):
                self.db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at) "
                                "VALUES ('line', ?, ?, ?, 'none', 0)", (I2.OWNER, "長" * 900, I2.BASE + 60 + n))
        lines = S.waiting_lines(self.db, [I2.OWNER])
        self.assertEqual(len(lines), S.WAITING_MAX + 1)
        self.assertIn("還有 3 個", lines[-1])
        self.assertLess(len("".join(lines)), 600)

    def test_none_waiting_adds_nothing(self):
        self.assertEqual(xl_bond.scene_block(self.db, I2.OWNER, now=I2.BASE), "")


if __name__ == "__main__":
    unittest.main()

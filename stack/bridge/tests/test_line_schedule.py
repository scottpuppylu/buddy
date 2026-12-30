"""Reminders and the morning report: parsing, repeats, push budget, and hold-on-failure."""
import asyncio
import json
import sqlite3
import unittest
from datetime import datetime

import httpx

import line_inner
from tests import chat_stub  # noqa: E402
import line_schedule
from web_boost import TAIPEI

NOW = datetime(2026, 11, 15, 10, 0, tzinfo=TAIPEI)  # 週日


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    line_inner.set_setting(db, "u1", "notify_channel", "兩邊都送")  # 測 LINE 推送那條路：選兩邊都送、Discord 沒接上就只剩 LINE
    return db


class FakeWebUI:
    model = "deepseek-flash"
    booster = None

    def __init__(self, reply):
        self.reply = reply
        self.http = None

    async def call(self, method, path, **kwargs):
        return {"choices": [{"message": {"content": json.dumps(self.reply, ensure_ascii=False)}}]}


class Channel:
    token = "t"


class DetectionTests(unittest.TestCase):
    def test_only_fixed_commands(self):
        self.assertFalse(line_schedule.is_schedule_command("明天早上8點提醒我繳電話費"))  # 用講的是聊天，她用工具設
        self.assertFalse(line_schedule.is_schedule_command("30分鐘後叫我起床"))
        self.assertTrue(line_schedule.is_schedule_command("我的提醒"))
        self.assertTrue(line_schedule.is_schedule_command("取消提醒 3"))
        self.assertTrue(line_schedule.is_schedule_command("/早報 開 07:00"))
        self.assertFalse(line_schedule.is_schedule_command("你可以叫我小明"))
        self.assertFalse(line_schedule.is_schedule_command("提醒我一下你剛剛說什麼"))

    def test_repeats(self):
        fri = datetime(2026, 11, 20, 9, 0, tzinfo=TAIPEI).timestamp()
        self.assertEqual(datetime.fromtimestamp(line_schedule.next_due(fri, "weekdays"), TAIPEI).day, 23)
        self.assertEqual(datetime.fromtimestamp(line_schedule.next_due(fri, "daily"), TAIPEI).day, 21)
        jan31 = datetime(2027, 1, 31, 9, 0, tzinfo=TAIPEI).timestamp()
        self.assertEqual(datetime.fromtimestamp(line_schedule.next_due(jan31, "monthly"), TAIPEI).day, 28)
        self.assertIsNone(line_schedule.next_due(fri, "none"))


class CommandTests(unittest.TestCase):
    def test_add_list_cancel(self):
        db = database()
        web = FakeWebUI({"ok": True, "when": "2026-11-16 08:00", "repeat": "none", "text": "繳電話費"})
        reply = asyncio.run(line_schedule.handle(db, web, "line", "u1", "/提醒 明天早上8點 繳電話費", now=NOW))
        self.assertIn("#1 11/16（一）08:00：繳電話費", reply)
        self.assertIn("繳電話費", line_schedule.list_reminders(db, "line", "u1"))
        self.assertIn("取消了", asyncio.run(line_schedule.handle(db, web, "line", "u1", "取消提醒 1", now=NOW)))
        self.assertIn("沒有提醒", line_schedule.list_reminders(db, "line", "u1"))

    def test_unclear_request_asks_back(self):
        db = database()
        web = FakeWebUI({"ok": False, "question": "要幾點提醒你？"})
        reply = asyncio.run(line_schedule.handle(db, web, "line", "u1", "/提醒 明天 那件事", now=NOW))
        self.assertEqual(reply, "要幾點提醒你？")

    def test_morning_on_after_time_starts_tomorrow(self):
        db = database()
        reply = asyncio.run(line_schedule.handle(db, FakeWebUI({}), "line", "u1", "/早報 開 07:30", now=NOW))
        self.assertIn("07:30", reply)
        row = line_schedule.morning_row(db, "line", "u1")
        self.assertEqual(row["enabled"], 1)
        self.assertEqual(row["last_sent"], "2026-11-15")


class SchedulerTests(unittest.TestCase):
    def run_tick(self, db, routes, now=NOW):
        held = []

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(404))) as http:
                scheduler = line_schedule.Scheduler(db, http, Channel(), FakeWebUI({}),
                                                    lambda db, c, s, text: held.append(text))
                await scheduler.tick(now)
        asyncio.run(go())
        return chat_stub.waiting(db), held

    def add(self, db, due, repeat="none"):
        with db:
            db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at) VALUES (?,?,?,?,?,?)",
                       ("line", "u1", "倒垃圾", due.timestamp(), repeat, 0))

    def test_due_reminder_is_pushed_and_repeat_reschedules(self):
        db = database()
        self.add(db, datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI), "daily")
        pushed, held = self.run_tick(db, {})
        self.assertEqual(len(pushed), 1)
        self.assertIn("提醒你：倒垃圾", pushed[0])
        row = db.execute("SELECT due, done FROM reminders").fetchone()
        self.assertEqual(row["done"], 0)
        self.assertEqual(datetime.fromtimestamp(row["due"], TAIPEI).day, 16)

    def test_future_reminder_waits(self):
        db = database()
        self.add(db, datetime(2026, 11, 15, 11, 0, tzinfo=TAIPEI))
        pushed, held = self.run_tick(db, {})
        self.assertEqual((pushed, held), ([], []))


if __name__ == "__main__":
    unittest.main()

"""The scheduler must not wait for the nightly memory work (minutes on a first diary
backfill), and one reminder that blows up must not stop the reminders and morning reports after it.

Run (in stack/bridge): python -m unittest discover -s tests -p "test_g13_scheduler_unblocked.py"

Only an in-memory database, fakes and httpx.MockTransport; nothing reaches LINE.
"""

import asyncio
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_memory_backup  # noqa: E402
import line_schedule  # noqa: E402
from tests import chat_stub  # noqa: E402
from test_robust import NOW, FakeWebUI, database, scheduler_run  # noqa: E402
from web_boost import TAIPEI  # noqa: E402


class SlowContext:
    """A nightly run that does not finish until the test lets it."""

    def __init__(self):
        self.started = 0
        self.release = asyncio.Event()

    async def nightly(self, webui):
        self.started += 1
        await self.release.wait()


def add_reminder(db, text, due):
    with db:
        db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at) VALUES (?,?,?,?,?,?)",
                   ("line", "u1", text, due.timestamp(), "none", 0))


class NightlyInBackgroundTest(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(line_memory_backup, "daily", mock.AsyncMock())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_slow_nightly_does_not_hold_up_reminders(self):
        db = database()
        web = FakeWebUI()
        web.standby = None

        async def body(s):
            web.context = SlowContext()
            await asyncio.wait_for(s.tick(NOW), 1)  # returns although the nightly work is still running
            add_reminder(db, "倒垃圾", datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI))
            await asyncio.wait_for(s.tick(NOW), 1)
            started_while_running = web.context.started
            web.context.release.set()
            for _ in range(5):
                await asyncio.sleep(0)
            return started_while_running

        _, _, started = scheduler_run(db, body, web=web)
        kept = chat_stub.waiting(db)
        self.assertEqual(started, 1)  # the second tick did not start a second nightly run
        self.assertEqual(len(kept), 1)
        self.assertIn("倒垃圾", kept[0])


class OneBadReminderTest(unittest.TestCase):
    def test_a_failing_reminder_does_not_stop_the_next_one(self):
        db = database()
        add_reminder(db, "第一則", datetime(2026, 11, 15, 9, 58, tzinfo=TAIPEI))
        add_reminder(db, "第二則", datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI))
        sent = []

        async def route(channel, sender, text, **_):
            if "第一則" in text:
                raise RuntimeError("boom")
            sent.append(text)

        async def body(s):
            s.route = route
            s.care.tick = mock.AsyncMock()
            await s.tick(NOW)
            return s.care.tick.await_count

        _, _, care_ran = scheduler_run(db, body)
        self.assertEqual(len(sent), 1)
        self.assertIn("第二則", sent[0])
        self.assertEqual(care_ran, 1)  # the rest of the tick still ran
        first = db.execute("SELECT done FROM reminders WHERE text='第一則'").fetchone()
        self.assertEqual(first["done"], 0)  # rolled back: the next tick tries it again

    def test_a_failing_morning_report_does_not_stop_care(self):
        db = database()
        with db:
            db.execute("INSERT INTO morning_reports VALUES ('line','u1',1,'09:30','台北','[]','2026-11-14')")

        async def body(s):
            s.care.tick = mock.AsyncMock()
            with mock.patch.object(line_schedule, "build_morning", mock.AsyncMock(side_effect=RuntimeError("x"))):
                await s.tick(NOW)
            return s.care.tick.await_count

        _, _, care_ran = scheduler_run(db, body)
        self.assertEqual(care_ran, 1)
        self.assertEqual(line_schedule.morning_row(db, "line", "u1")["last_sent"], "2026-11-14")

    def test_cancel_still_rolls_back_and_stops(self):
        db = database()
        add_reminder(db, "第一則", datetime(2026, 11, 15, 9, 58, tzinfo=TAIPEI))

        async def body(s):
            s.route = mock.AsyncMock(side_effect=asyncio.CancelledError())
            with self.assertRaises(asyncio.CancelledError):
                await s.tick(NOW)

        scheduler_run(db, body)
        self.assertEqual(db.execute("SELECT done FROM reminders").fetchone()["done"], 0)


if __name__ == "__main__":
    unittest.main()

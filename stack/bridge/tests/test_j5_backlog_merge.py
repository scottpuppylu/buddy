"""A backlog must not merge separate messages into one turn, and a typed "看結果" goes to the fast lane.

Run (in stack/bridge): python -m unittest discover -s tests -p "test_j5_backlog_merge.py"

Only a temp SQLite file; nothing reaches LINE.
"""

import os
import sys
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_deliver  # noqa: E402
import line_menu  # noqa: E402
from test_line_lanes import CHANNEL, make_db  # noqa: E402

LONG = "長" * 900


def queue(db, event_id, prompt, *, sent_ago, received_ago=100):
    now = time.time()
    with db:
        db.execute("INSERT INTO jobs (channel, event_id, sender, prompt, reply, sent_at, received_at, status) "
                   "VALUES ('line', ?, 'owner-1', ?, 'tok', ?, ?, 'queued')",
                   (event_id, prompt, now - sent_ago, now - received_ago))
    return db.execute("SELECT rowid AS rid, * FROM jobs WHERE event_id=?", (event_id,)).fetchone()


class BacklogMergeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    async def test_messages_sent_far_apart_stay_separate(self):
        first = queue(self.db, "paste", "貼一份文件" + LONG, sent_ago=100)
        queue(self.db, "ask", "另外，明天會下雨嗎？", sent_ago=20)  # 80 s later, a different question
        row = await line_deliver.gather_paste(self.db, first, app.is_fast, wait=6)
        self.assertEqual(row["event_id"], "paste")
        self.assertNotIn("明天會下雨", row["prompt"])
        statuses = dict(self.db.execute("SELECT event_id, status FROM jobs").fetchall())
        self.assertEqual(statuses, {"paste": "queued", "ask": "queued"})

    async def test_parts_sent_together_still_merge_in_a_backlog(self):
        first = queue(self.db, "p0", "第一段" + LONG, sent_ago=100)
        queue(self.db, "p1", "第二段" + LONG, sent_ago=98)
        queue(self.db, "p2", "第三段" + LONG, sent_ago=95)
        row = await line_deliver.gather_paste(self.db, first, app.is_fast, wait=6)
        self.assertEqual(row["event_id"], "p2")
        for tag in ("第一段", "第二段", "第三段"):
            self.assertIn(tag, row["prompt"])

    def test_gap_stops_the_chain(self):
        first = queue(self.db, "a", "甲" + LONG, sent_ago=60)
        queue(self.db, "b", "乙", sent_ago=58)
        queue(self.db, "c", "丙", sent_ago=10)
        rows = line_deliver.follow_ups(self.db, first, app.is_fast, gap=12)
        self.assertEqual([row["event_id"] for row in rows], ["a", "b"])


class TypedResultTest(unittest.TestCase):
    def setUp(self):
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def enqueue(self, event_id, text):
        now = time.time()
        app.enqueue(self.db, CHANNEL, [(event_id, "owner-1", text, "tok", now * 1000)], now)
        return self.db.execute("SELECT prompt FROM jobs WHERE event_id=?", (event_id,)).fetchone()["prompt"]

    def test_typed_result_with_a_held_answer_is_fast(self):
        app.hold_answer(self.db, "line", "owner-1", "暫存答案")
        prompt = self.enqueue("r", "看結果")
        self.assertEqual(prompt, line_menu.RESULT_COMMAND)
        self.assertTrue(app.is_fast(prompt))

    def test_typed_result_while_a_job_is_running_is_fast(self):
        queue(self.db, "busy", "長任務", sent_ago=30)
        with self.db:
            self.db.execute("UPDATE jobs SET status='running' WHERE event_id='busy'")
        self.assertEqual(self.enqueue("r", " 看結果 "), line_menu.RESULT_COMMAND)

    def test_typed_result_with_nothing_pending_stays_chat(self):
        self.assertEqual(self.enqueue("r", "看結果"), "看結果")


if __name__ == "__main__":
    unittest.main()

"""A restart must not silently drop the job that was running, and a chart error must not lose the answer.

Run (in stack/bridge): python -m unittest discover -s tests -p "test_j3_restart_note.py"

Only fakes, httpx.MockTransport and a temp SQLite file; nothing reaches LINE, 18791, 18792 or 3000.
"""

import asyncio
import json
import os
import sys
import time
import unittest
from pathlib import Path

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_chart  # noqa: E402
import line_menu  # noqa: E402
from tests import chat_stub  # noqa: E402
from test_line_lanes import CHANNEL, add_job, make_db, status  # noqa: E402


def run_job(db, event_id, prompt, *, sender="owner-1", channel="line"):
    now = time.time()
    with db:
        db.execute("INSERT INTO jobs (channel, event_id, sender, prompt, reply, sent_at, received_at, status) "
                   "VALUES (?, ?, ?, ?, 'tok', ?, ?, 'running')",
                   (channel, event_id, sender, prompt, now, now))


def held_texts(db):
    return [row["text"] for row in db.execute("SELECT text FROM held_parts ORDER BY seq")]


class RestartNoteTest(unittest.TestCase):
    def setUp(self):
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def test_running_owner_job_leaves_a_fixed_note(self):
        run_job(self.db, "a", "幫我寫一份很長的報告，內容是秘密計畫")
        app.mark_interrupted(self.db, {"line": CHANNEL})
        self.assertEqual(status(self.db, "a"), "interrupted")
        row = self.db.execute("SELECT prompt, reply FROM jobs WHERE event_id='a'").fetchone()
        self.assertEqual((row["prompt"], row["reply"]), (None, None))
        self.assertEqual(held_texts(self.db), [app.RESTART_NOTE])
        self.assertNotIn("秘密計畫", app.RESTART_NOTE)  # fixed text, never the question

    def test_one_note_per_restart(self):
        run_job(self.db, "a", "第一題")
        run_job(self.db, "b", "/menu")
        app.mark_interrupted(self.db, {"line": CHANNEL})
        self.assertEqual(held_texts(self.db), [app.RESTART_NOTE])

    def test_other_jobs_leave_nothing(self):
        run_job(self.db, "s", "陌生人", sender="stranger")
        run_job(self.db, "r", line_menu.RESULT_COMMAND, sender="owner-1")
        app.mark_interrupted(self.db, {"line": CHANNEL})
        for event_id in ("s", "r"):
            self.assertEqual(status(self.db, event_id), "interrupted")
        self.assertEqual(held_texts(self.db), [])

    def test_nothing_running_changes_nothing(self):
        add_job(self.db, "q", "排隊中")
        app.mark_interrupted(self.db, {"line": CHANNEL})
        self.assertEqual(status(self.db, "q"), "queued")
        self.assertEqual(held_texts(self.db), [])


class ChartErrorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        chat_stub.install(self)
        self.db, self.path = make_db()
        self.original = line_chart.take
        self.requests = []

    def tearDown(self):
        line_chart.take = self.original
        self.db.close()
        os.unlink(self.path)

    async def test_chart_error_sends_plain_text(self):
        def broken(answer):
            raise RuntimeError("renderer crashed")

        line_chart.take = broken

        def handler(request):
            self.requests.append(json.loads(request.content or b"{}"))
            return httpx.Response(200, json={})

        job = add_job(self.db, "c", "畫個圖")
        answer = "結論如下\n```chart\n{\"type\": \"bar\"}\n```"
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with self.assertLogs("buddy", level="WARNING"):
                result = await app.deliver(self.db, http, CHANNEL, job, answer, "t", False, "done")
        self.assertEqual(result, "done")
        texts = [m.get("text", "") for body in self.requests for m in body.get("messages", [])]
        self.assertTrue(any("結論如下" in t for t in texts), texts)


if __name__ == "__main__":
    unittest.main()

"""A worker step that raises outside the per-job try must not end the lane.

Run (in stack/bridge): python -m unittest discover -s tests -p "test_j2_worker_guard.py"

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
from tests import chat_stub  # noqa: E402
from test_line_lanes import CHANNEL, add_job, make_db, status  # noqa: E402


class WorkerGuardTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        chat_stub.install(self)
        self.db, self.path = make_db()
        self.original = (app.process, app.humane_plan, getattr(app, "worker_pause", 1.0))
        self.requests = []

    def tearDown(self):
        app.process, app.humane_plan, app.worker_pause = self.original
        self.db.close()
        os.unlink(self.path)

    def http(self):
        def handler(request):
            self.requests.append((request.url.path, json.loads(request.content or b"{}")))
            return httpx.Response(200, json={})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def test_step_error_marks_job_failed_and_lane_keeps_running(self):
        async def answer(*args):
            return "第二題的答案"

        def broken_plan(db, channel, job):
            if job["event_id"] == "bad":
                raise RuntimeError("route check broke")
            return None

        app.process, app.humane_plan, app.worker_pause = answer, broken_plan, 0.01
        add_job(self.db, "bad", "第一題")
        add_job(self.db, "good", "第二題")
        async with self.http() as http:
            with self.assertLogs("buddy", level="WARNING") as logs:
                lane = asyncio.create_task(app.worker(self.db, http, {"line": CHANNEL}, None, None))
                deadline = time.time() + 3
                while time.time() < deadline and status(self.db, "good") in ("queued", "running"):
                    await asyncio.sleep(0.02)
                still_running = not lane.done()
                lane.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await lane
        self.assertTrue(still_running)
        self.assertEqual(status(self.db, "bad"), "failed")
        self.assertEqual(status(self.db, "good"), "done")
        row = self.db.execute("SELECT prompt, reply FROM jobs WHERE event_id='bad'").fetchone()
        self.assertEqual((row["prompt"], row["reply"]), (None, None))
        self.assertTrue(any("RuntimeError" in line for line in logs.output))
        self.assertFalse(any("route check broke" in line for line in logs.output))  # type only, no message text

    async def test_select_error_does_not_end_the_lane(self):
        calls = {"n": 0}

        class FlakyDB:
            def __init__(self, real):
                self.real = real

            def execute(self, sql, *args):
                if sql.lstrip().startswith("SELECT rowid AS rid") and calls["n"] == 0:
                    calls["n"] += 1
                    raise app.sqlite3.OperationalError("database is locked")
                return self.real.execute(sql, *args)

            def __getattr__(self, name):
                return getattr(self.real, name)

            def __enter__(self):
                return self.real.__enter__()

            def __exit__(self, *exc):
                return self.real.__exit__(*exc)

        async def answer(*args):
            return "答案"

        app.process, app.worker_pause = answer, 0.01
        add_job(self.db, "j", "一題")
        async with self.http() as http:
            with self.assertLogs("buddy", level="WARNING"):
                lane = asyncio.create_task(app.worker(FlakyDB(self.db), http, {"line": CHANNEL}, None, None))
                deadline = time.time() + 3
                while time.time() < deadline and status(self.db, "j") in ("queued", "running"):
                    await asyncio.sleep(0.02)
                still_running = not lane.done()
                lane.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await lane
        self.assertTrue(still_running)
        self.assertEqual(status(self.db, "j"), "done")


if __name__ == "__main__":
    unittest.main()

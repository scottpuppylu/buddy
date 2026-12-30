"""/health shows how long a job has run (the restart check reads it).

Run (in stack/bridge): python -m unittest discover -s tests -p "test_j6_interim_health.py"

Only fakes and a temp SQLite file.
"""

import os
import sys
import types
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
from test_line_lanes import CHANNEL, add_job, make_db  # noqa: E402


class HealthAgeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def request(self):
        state = types.SimpleNamespace(workers=[], db=self.db, channels={"line": CHANNEL}, dsh=None)
        return types.SimpleNamespace(app=types.SimpleNamespace(state=state))

    async def test_health_reports_the_oldest_running_job(self):
        add_job(self.db, "old", "很久的任務", age=120)
        with self.db:
            self.db.execute("UPDATE jobs SET status='running' WHERE event_id='old'")
        body = await app.health(self.request())
        self.assertEqual(body["status"], "ok")  # a long job is reported, not turned into a 503
        self.assertGreaterEqual(body["running_job_age_s"], 119)

    async def test_health_without_running_jobs_has_no_age(self):
        body = await app.health(self.request())
        self.assertNotIn("running_job_age_s", body)


if __name__ == "__main__":
    unittest.main()

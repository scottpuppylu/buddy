"""When LINE may already have the reply (the response was lost), the held copy says so
instead of being resent silently as if it never went out.

Run (in stack/bridge): python -m unittest discover -s tests -p "test_j4_maybe_sent.py"

Only fakes, httpx.MockTransport and a temp SQLite file; nothing reaches LINE.
"""

import os
import sys
import unittest
from pathlib import Path

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_menu  # noqa: E402
from tests import chat_stub  # noqa: E402
from test_line_lanes import CHANNEL, add_job, make_db  # noqa: E402


def held_texts(db):
    return [row["text"] for row in db.execute("SELECT text FROM held_parts ORDER BY seq")]


class MaybeSentTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        chat_stub.install(self)
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    async def deliver(self, error, answer, prompt="問題"):
        def handler(request):
            raise error("boom", request=request)

        job = add_job(self.db, "j", prompt)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with self.assertRaises(error):
                await app.deliver(self.db, http, CHANNEL, job, answer, "t", False, "done")

    async def test_lost_response_marks_the_held_copy(self):
        await self.deliver(httpx.ReadTimeout, "新的答案")
        self.assertEqual(held_texts(self.db), [app.MAYBE_SENT + "新的答案"])

    async def test_lost_response_marks_claimed_answers_too(self):
        app.hold_answer(self.db, "line", "owner-1", "舊的答案")
        await self.deliver(httpx.RemoteProtocolError, "新的答案")
        texts = held_texts(self.db)
        self.assertEqual(len(texts), 2)
        self.assertTrue(all(text.startswith(app.MAYBE_SENT) for text in texts), texts)
        self.assertEqual(self.db.execute("SELECT count(*) FROM held_parts WHERE claimed IS NOT NULL").fetchone()[0], 0)

    async def test_result_resend_is_marked_once(self):
        app.hold_answer(self.db, "line", "owner-1", "暫存答案")
        for _ in range(2):
            held = app.claim_held(self.db, "line", "owner-1")
            await self.deliver(httpx.ReadTimeout, held, prompt=line_menu.RESULT_COMMAND)
            with self.db:
                self.db.execute("DELETE FROM jobs")
        self.assertEqual(held_texts(self.db), [app.MAYBE_SENT + "暫存答案"])

    async def test_connection_failure_is_not_marked(self):
        await self.deliver(httpx.ConnectError, "新的答案")
        self.assertEqual(held_texts(self.db), ["新的答案"])


if __name__ == "__main__":
    unittest.main()

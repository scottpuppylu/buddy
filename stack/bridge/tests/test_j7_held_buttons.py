"""When an answer with a message button ("重查一次", "再試一次") has to be held,
the held text keeps what the button would have sent, so the owner can still do it by typing.

Run (in stack/bridge): python -m unittest discover -s tests -p "test_j7_held_buttons.py"

Only a temp SQLite file; nothing reaches LINE.
"""

import os
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
from test_line_lanes import CHANNEL, add_job, make_db  # noqa: E402


def held_texts(db):
    return [row["text"] for row in db.execute("SELECT text FROM held_parts ORDER BY seq")]


class HeldButtonTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    async def test_deep_interrupted_button_survives_holding(self):
        with self.db:
            self.db.execute("INSERT INTO deep_jobs VALUES ('line', 'owner-1', '電動車補助', 0, 'interrupted')")
        answer = app.deep_interrupted(self.db, "line", "owner-1")
        job = add_job(self.db, "r", "/result")
        result = await app.deliver(self.db, None, CHANNEL, job, answer, "t", True, "done")
        self.assertEqual(result, "held")
        [text] = held_texts(self.db)
        self.assertIn("深查沒做完", text)
        self.assertIn("/deep 電動車補助", text)

    async def test_answer_without_buttons_is_held_unchanged(self):
        job = add_job(self.db, "a", "問題")
        await app.deliver(self.db, None, CHANNEL, job, "普通答案", "t", True, "done")
        self.assertEqual(held_texts(self.db), ["普通答案"])

    async def test_postback_buttons_are_not_copied(self):
        answer = app.Suggested("答案")
        answer.actions = ({"type": "postback", "label": "🔊 聽語音", "data": "voice:1"},)
        job = add_job(self.db, "b", "問題")
        await app.deliver(self.db, None, CHANNEL, job, answer, "t", True, "done")
        self.assertEqual(held_texts(self.db), ["答案"])


if __name__ == "__main__":
    unittest.main()

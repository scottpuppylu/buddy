"""LINE 不用 push：reply token 過期的答案暫存，用「看結果」/ 下一則訊息取回。

執行（在 stack/bridge）：python -m unittest discover -s tests -p test_no_push.py
"""

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
from tests import chat_stub  # noqa: E402
import line_menu  # noqa: E402


def make_db():
    handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    handle.close()
    os.environ["DB_PATH"] = handle.name
    return app.open_db(), handle.name


def add_job(db, event_id, prompt, *, age=0.0, reply="tok", sender="owner-1"):
    now = time.time()
    with db:
        db.execute("INSERT INTO jobs (channel, event_id, sender, prompt, reply, sent_at, received_at, status) "
                   "VALUES ('line', ?, ?, ?, ?, ?, ?, 'queued')",
                   (event_id, sender, prompt, reply, now - age, now - age))
    return db.execute("SELECT * FROM jobs WHERE event_id=?", (event_id,)).fetchone()


class HoldTest(unittest.TestCase):
    def setUp(self):
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def test_hold_take_and_merge(self):
        app.hold_answer(self.db, "line", "u", "第一題")
        app.hold_answer(self.db, "line", "u", "第二題")
        self.assertEqual(app.take_held(self.db, "line", "u"), "第一題\n\n——\n第二題")
        self.assertIsNone(app.take_held(self.db, "line", "u"))

    def test_result_command_is_control_and_whitelisted(self):
        self.assertIn(line_menu.RESULT_COMMAND, line_menu.CONTROL_COMMANDS)
        self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + "/result"), "/result")


class ResultFlowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db, self.path = make_db()
        self.channel = app.Channel("line", "secret", "token", "owner-1", "pairing-1234567890")

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    async def test_result_returns_held_answer_once(self):
        app.hold_answer(self.db, "line", "owner-1", "答案內容")
        job = add_job(self.db, "r1", "/result")
        self.assertEqual(await app.process(self.db, None, None, None, self.channel, job, "t"), "答案內容")
        self.assertIn("沒有待取", await app.process(self.db, None, None, None, self.channel, job, "t"))

    async def test_result_while_still_running_says_wait(self):
        add_job(self.db, "long", "很長的問題")
        job = add_job(self.db, "r2", "/result")
        reply = await app.process(self.db, None, None, None, self.channel, job, "t")
        self.assertIn("還在查", reply["text"])
        # 按過一次的「看結果」已經用掉，還沒好就要再給一顆
        self.assertEqual(reply["pinnedQuickReply"]["action"]["label"], "看結果")
        self.assertEqual(reply["pinnedQuickReply"]["action"]["data"],
                         app.line_menu.POSTBACK_PREFIX + app.line_menu.RESULT_COMMAND)


if __name__ == "__main__":
    unittest.main()

"""

只有主題，沒有原句，也沒有規則名或內部細節。正常的話不留紀錄。
現在會擋的是金鑰和工具協定。一律假大腦、:memory: sqlite。
"""
from __future__ import annotations

import sqlite3
import types
import unittest
from unittest import mock

import test_self_mem as base  # noqa: E402  # 會把 bridge 加進 sys.path

import line_idle  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_idle  # noqa: E402
import xl_turn  # noqa: E402

OWNER = base.OWNER
LEAKED = "我剛剛呼叫 mcp__line_mylog__my_log 這個工具看了一下。"
KEY = "sk-" + "a1B2" * 8
MASKED = "你的金鑰是 " + KEY + " 收好喔。"
NORMAL = ("書法的工具清單我列好了，紙鎮最重。", "遊戲的技能列表好長，我還沒看完。", "系統提示音好吵，我先關掉。",
          "你那把鑰匙我記得放在玄關。", "我也好想吃甜的。")


def reply(text):
    return {"ok": True, "text": text, "usage": {}}


class Unsent(base.Base):
    def rows(self):
        return [b for b in xl_idle.blocks(self.db, 0, 50) if b["rule"] == "UNSENT"]

    def answer(self, *texts):
        self.brain.results = [reply(t) for t in texts]
        for n, _ in enumerate(texts, 1):
            self.say("你在幹嘛", mid=str(n))

    def test_her_slip_is_sent_and_is_not_a_block(self):
        self.answer("嗨。" + LEAKED)
        self.assertEqual(self.rows(), [])
        self.assertIn("這個工具看了一下", [i["text"] for i in self.host.items.values()][-1])

    def test_one_block_adds_one_topic_without_the_sentence(self):
        self.answer("嗨。" + MASKED)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        topic = rows[0]["topic"]
        self.assertIn("沒送出去", topic)
        for leak in (KEY[:8], "收好", "SECRET", "LEAK"):
            self.assertNotIn(leak, topic)

    def test_whole_reply_blocked_is_also_on_record(self):
        self.answer(KEY)
        self.assertEqual(len(self.rows()), 1)

    def test_masked_key_is_on_record_without_the_key(self):
        self.answer("你的金鑰是 " + KEY + " 收好喔。")
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertNotIn(KEY[:8], rows[0]["topic"])

    def test_normal_sentences_leave_nothing(self):
        self.answer(*NORMAL)
        self.assertEqual(self.rows(), [])

    def test_her_own_silence_is_not_a_block(self):
        self.answer("[SILENT]")
        self.assertEqual(self.rows(), [])

    def test_she_sees_it_next_turn_and_on_waking(self):
        self.answer("嗨。" + MASKED)
        now = self.clock()
        self.assertIn("沒送出去", xl_idle.chat_facts(self.db, OWNER, now + 60))
        self.assertIn("沒送出去", xl_idle.more_facts(self.db, OWNER, now + 60))

    def test_she_can_look_it_up(self):
        self.answer("嗨。" + MASKED)
        for kind in ("all", "said"):
            out = mylog_mcp.search(self.db, {"day": "today", "kind": kind, "limit": 20}, now=self.clock() + 60)
            self.assertIn("沒送出去", out, kind)
        self.assertNotIn("沒送出去", mylog_mcp.search(self.db, {"day": "today", "kind": "feed"}, now=self.clock() + 60))

    def test_record_failure_never_stops_the_reply(self):
        with mock.patch.object(xl_idle, "log_block", side_effect=RuntimeError("boom")):
            self.answer("嗨。" + MASKED)
        self.assertTrue([i["text"] for i in self.host.items.values()][-1].startswith("嗨。"))  # 遮金鑰在送出那一步（line_guard.redact）


class ProactiveUnsent(unittest.IsolatedAsyncioTestCase):
    """她主動傳的（say_to_him）被遮掉金鑰，也要知道。"""

    async def say(self, text):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        sent = []

        async def send_proactive(_owner, body, _kind, allowed=(), **_more):
            sent.append(body)
            return allowed
        sched = types.SimpleNamespace(db=db, send_proactive=send_proactive)
        with mock.patch.object(line_idle, "_standby", lambda o: False), \
                mock.patch.object(line_idle, "_where", lambda s, o: ("discord",)), \
                mock.patch.object(xl_idle, "gaming", lambda: False):
            out = await line_idle._say(sched, db, OWNER, base.datetime.datetime.now(), {"text": text})
        self.assertEqual(out[0], "sent")
        return sent, [b for b in xl_idle.blocks(db, 0, 9) if b["rule"] == "UNSENT"]

    async def test_masked_key(self):
        sent, rows = await self.say("這串給你 " + KEY)
        self.assertNotIn(KEY, sent[0])
        self.assertEqual(len(rows), 1)

    async def test_normal_message(self):
        _sent, rows = await self.say("我剛看完那篇，好好笑。")
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()

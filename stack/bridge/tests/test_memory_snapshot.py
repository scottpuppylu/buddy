"""The core memory block stays byte-identical per chat so the system-prompt cache survives new memories."""
import os
import tempfile
import unittest

import line_context
from line_context import LineContext, SNAPSHOT_COLD


def setUpModule():  # 現在全部放；這裡測的是超過上限時的分塊挑法
    global _SAVED_MODE
    _SAVED_MODE = line_context.CORE_MODE
    line_context.CORE_MODE = "sections"


def tearDownModule():
    line_context.CORE_MODE = _SAVED_MODE


def memory(mid, content, path="line/preferences", created=0):
    return {"id": mid, "content": content, "path": path, "type": "user", "created_at": created}


class PinCoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.ctx = LineContext(os.path.join(self.folder.name, "ctx.sqlite3"))
        self.base = [memory("a", "喜歡簡短回覆", created=1), memory("b", "晚上比較常聊天", created=2)]

    def tearDown(self):
        self.ctx.db.close()
        self.folder.cleanup()

    def test_new_memory_rides_on_the_turn_and_core_stays_identical(self):
        chat = {}
        core1, delta1 = self.ctx.pin_core(chat, self.base, None, now=1000)
        core2, delta2 = self.ctx.pin_core(chat, self.base + [memory("c", "最近在練手沖", created=3)], None, now=1100)
        self.assertEqual(core1, core2)
        self.assertEqual(delta1, "")
        self.assertIn("最近在練手沖", delta2)
        self.assertNotIn("最近在練手沖", core2)

    def test_removed_or_corrected_memory_rebuilds_at_once(self):
        chat = {}
        self.ctx.pin_core(chat, self.base, None, now=1000)
        core, delta = self.ctx.pin_core(chat, self.base[:1], None, now=1100)
        self.assertNotIn("晚上比較常聊天", core)
        self.assertEqual(delta, "")
        corrected = [memory("a", "喜歡詳細回覆", created=1)]
        core, _ = self.ctx.pin_core(chat, corrected, None, now=1200)
        self.assertIn("喜歡詳細回覆", core)

    def test_cold_chat_or_new_summary_folds_additions_in(self):
        chat = {}
        grown = self.base + [memory("c", "最近在練手沖", created=3)]
        self.ctx.pin_core(chat, self.base, None, now=1000)
        core, delta = self.ctx.pin_core(chat, grown, None, now=1000 + SNAPSHOT_COLD + 1)
        self.assertIn("最近在練手沖", core)
        self.assertEqual(delta, "")
        chat = {}
        self.ctx.pin_core(chat, self.base, "m1", now=1000)
        core, delta = self.ctx.pin_core(chat, grown, "m9", now=1100)
        self.assertIn("最近在練手沖", core)
        self.assertEqual(delta, "")

    def test_long_additions_rebuild_once(self):
        chat = {}
        self.ctx.pin_core(chat, self.base, None, now=1000)
        many = self.base + [memory(f"n{i}", f"第{i}件新的事" + "細節" * 60, created=10 + i) for i in range(20)]
        core, delta = self.ctx.pin_core(chat, many, None, now=1100)
        self.assertEqual(delta, "")
        self.assertIn("第19件新的事", core)

    def test_technical_changes_do_not_touch_the_core(self):
        chat = {}
        tech = memory("t", "D:/repo 的 docker 設定檔在 runtime", path="line/technical")
        core1, _ = self.ctx.pin_core(chat, self.base + [tech], None, now=1000)
        core2, delta = self.ctx.pin_core(chat, self.base, None, now=1100)
        self.assertEqual(core1, core2)
        self.assertEqual(delta, "")

    def test_unreachable_store_keeps_the_snapshot(self):
        chat = {}
        core1, _ = self.ctx.pin_core(chat, self.base, None, now=1000)
        core2, delta = self.ctx.pin_core(chat, None, None, now=1100)
        self.assertEqual(core1, core2)
        self.assertEqual(delta, "")


class BuildTests(unittest.TestCase):
    def test_build_puts_additions_in_the_per_turn_part(self):
        folder = tempfile.TemporaryDirectory()
        ctx = LineContext(os.path.join(folder.name, "ctx.sqlite3"))
        ctx.start_sync = lambda webui: None
        store = [memory("a", "喜歡簡短回覆", created=1)]

        class Web:
            async def call(self, method, path, **kwargs):
                return list(store)

        import asyncio
        chat = {}
        core1, tech1, _ = asyncio.run(ctx.build(Web(), "嗨", set(), chat=chat))
        store.append(memory("b", "最近在練手沖", created=2))
        core2, tech2, _ = asyncio.run(ctx.build(Web(), "嗨", set(), chat=chat))
        self.assertEqual(core1, core2)
        self.assertTrue(tech2.startswith(line_context.DELTA_HEADER))
        self.assertIn("最近在練手沖", tech2)
        ctx.db.close()
        folder.cleanup()


class UsageAndColdTests(unittest.TestCase):
    def test_usage_summary_and_cold_by_model(self):
        import tempfile, os, line_context
        with tempfile.TemporaryDirectory() as tmp:
            ctx = LineContext(os.path.join(tmp, "a.sqlite3"))
            ctx.record_usage("deepseek-flash", {"prompt_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 900},
                                                 "completion_tokens": 50}, now=10_000)
            ctx.record_usage("deepseek-flash", {"incomplete": True}, now=10_000)
            ctx.record_usage("x", {"input_tokens": 500, "cache_read_input_tokens": 100, "output_tokens": 5}, now=10_001)
            summary = ctx.usage_summary(now=10_002)
            self.assertEqual((summary["turns"], summary["prompt"], summary["cached"]), (2, 1500, 1000))
            self.assertAlmostEqual(summary["hit_rate"], 0.667, places=3)
            ctx.db.close()
        self.assertEqual(line_context.snapshot_cold("deepseek-flash"), line_context.SNAPSHOT_COLD_LONG)
        self.assertEqual(line_context.snapshot_cold("anthropic.claude-sonnet demo_haiku_effort"), SNAPSHOT_COLD)


if __name__ == "__main__":
    unittest.main()

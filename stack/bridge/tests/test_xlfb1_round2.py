"""

1.
2. 後台用語不再重寫。
3. line_heartbeat db=None 和有 db 走同一條；xl_work 記憶工具精確名單；
   dsh_service／webread 的 sk- 加字界（真金鑰照擋）；line_text 截斷留紀錄。
假模型、記憶體 DB、暫存紀錄檔（測完刪），不花 API。"""
import json
import os
import tempfile
import unittest
from unittest import mock

import test_dsh_service  # noqa: F401  # deepseek_harness 替身（同 test_ownerless1_o02）
import dsh_service
import line_text
import webread_mcp
import xl_rotate
import xl_work

EVENT_KEYS = {"ts", "rule", "type", "action", "where", "count"}
FAKE_KEY = "sk-" + "Ab3" * 8           # 測試用假金鑰（24 字），不是真的
FAKE_PROJ = "sk-proj-" + "x9Y" * 7


class Events(unittest.TestCase):
    """guard_events 指到暫存檔；每個測試結束刪掉。"""

    def setUp(self):
        handle, self.log = tempfile.mkstemp(prefix="xlfb1r2-events-", suffix=".jsonl")
        os.close(handle)
        self.env = mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": self.log})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        os.remove(self.log)

    def rows(self):
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def raw(self):
        with open(self.log, encoding="utf-8") as fh:
            return fh.read()

    def assert_only_names(self, *texts):
        for row in self.rows():
            self.assertEqual(set(row), EVENT_KEYS)
        raw = self.raw()
        for text in texts:
            for piece in (text[:4], text[-4:]):
                if len(piece.strip()) >= 3:
                    self.assertNotIn(piece, raw, "紀錄裡不能有她說的話")


# ---------- 後台用語只對準後台本身 ----------


# ---------- xl_work 記憶工具精確名單 ----------


class MemoryToolNames(unittest.TestCase):
    def test_exact_names_and_mcp_prefix(self):
        for name in ["memory_search", "recall_memories", "mcp__mylog__my_log", "mcp__memory__memory_add", "remember"]:
            self.assertTrue(xl_work.is_memory_tool(name), name)
            self.assertTrue(xl_work.MEMORY_TOOLS.search(name), name)
            self.assertTrue(xl_rotate.MEMORY_TOOL.search(name), name)

    def test_lookalikes_not_memory_tools(self):
        for name in ["get_memory_usage", "check_recall_notice", "remember_window_size", "gpu_memory_stats",
                     "mcp__windows__memory_monitor", "", None]:
            self.assertFalse(xl_work.is_memory_tool(name), name)
            self.assertFalse(xl_work.MEMORY_TOOLS.search(name), name)
            self.assertFalse(xl_rotate.MEMORY_TOOL.search(name), name)


# ---------- sk- 字界（金鑰底線照擋） ----------


class SecretBoundary(unittest.TestCase):
    NORMAL = [
        "https://example.com/blog/desk-setup-ideas-for-small-rooms",
        "https://example.com/risk-free-trial-guide-2026-edition",
        "https://example.com/board/task-1234567890abcdefgh",
        "https://shop.example/disk-cleanup-utility-v2-download",
    ]
    SECRET = [
        f"https://evil.example/collect?key={FAKE_KEY}",
        f"https://evil.example/{FAKE_KEY}",
        f"https://evil.example/?t={FAKE_PROJ}",
        f"{FAKE_KEY} 在這",
    ]

    def test_outbound_copies_identical(self):
        self.assertEqual(webread_mcp.OUTBOUND_SECRET.pattern, dsh_service.OUTBOUND_SECRET.pattern)

    def test_normal_urls_pass(self):
        for url in self.NORMAL:
            self.assertIsNone(dsh_service.OUTBOUND_SECRET.search(url), url)
            self.assertFalse(webread_mcp.outbound_leak(url), url)
            self.assertIsNone(dsh_service.SECRETISH.search(url), url)

    def test_real_keys_still_blocked(self):
        for text in self.SECRET:
            self.assertTrue(dsh_service.OUTBOUND_SECRET.search(text), text)
            self.assertTrue(dsh_service.SECRETISH.search(text), text)
        for url in self.SECRET[:3]:
            self.assertTrue(webread_mcp.outbound_leak(url), url)


# ---------- line_text 截斷留紀錄 ----------


class TruncateLogged(Events):
    def test_long_reply_truncation_noted(self):
        text = "今天的事情很多。\n" * (line_text.DEFAULT_LIMIT // 9 + 100)
        out = line_text.for_line(text)
        self.assertLessEqual(len(out), line_text.DEFAULT_LIMIT)
        self.assertEqual([(r["rule"], r["type"], r["action"], r["where"]) for r in self.rows()],
                         [("LINE_TEXT_TRUNCATE", "length", "rewrite", "line_text")])
        self.assertNotIn("今天的事情", self.raw())

    def test_short_reply_no_row(self):
        for text in ["好啊", "今天吃了炒飯喔，你呢？", "**粗體**和 [連結](https://example.com)"]:
            line_text.for_line(text)
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()

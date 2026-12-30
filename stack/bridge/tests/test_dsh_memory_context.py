"""DSH 路線的記憶上下文：exclude_ids 給 list 也不能讓舊對話片段一取就 TypeError。"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context  # noqa: E402
from line_context import LineContext  # noqa: E402


class Web:
    async def call(self, method, path, **kwargs):
        return [{"id": "m1", "content": "他在織一條圍巾", "created_at": 1, "updated_at": 1}]


class DshContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LineContext(os.path.join(self.tmp.name, "ctx.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.ctx.start_sync = lambda webui: None
        now = time.time()
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", [
                ("u1", "c1", "user", "昨天那個食譜筆記幫我排好了嗎", now - 86400),
                ("a1", "c1", "assistant", "食譜筆記排好了，放在桌面", now - 86390),
            ])
        self.ctx._build_units()

    def test_list_exclude_ids_still_returns_related(self):
        self.addCleanup(setattr, line_context, "CORE_MODE", line_context.CORE_MODE)  # 預設改 layered 後，這題測的是 all 模式專屬行為
        line_context.CORE_MODE = "all"
        core, _, related = asyncio.run(self.ctx.build(Web(), "食譜筆記", []))
        self.assertIn("圍巾", core)
        self.assertIn("食譜筆記", related)

    def test_time_window_with_list_exclude_ids(self):
        _, _, related = asyncio.run(self.ctx.build(Web(), "昨天我們聊了什麼", []))
        self.assertIn("食譜筆記", related)

    def test_excluded_ids_are_still_excluded(self):
        _, _, related = asyncio.run(self.ctx.build(Web(), "食譜筆記", ["u1"]))
        self.assertNotIn("食譜筆記", related)


if __name__ == "__main__":
    unittest.main()

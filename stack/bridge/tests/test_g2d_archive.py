"""訊息改過時舊版留在 archive_versions。假的對話庫，不連線、不用真實對話。
"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import line_context as LC  # noqa: E402
from test_p5_archive_sync import FakeOWUI, chats  # noqa: E402


class OldVersionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def sync(self, web):
        self.ctx._synced_at = 0
        asyncio.run(self.ctx._sync(web))

    def test_edited_message_keeps_old_version(self):
        web = FakeOWUI(chats(1))
        self.sync(web)
        web.chats["c0000"]["text"] = "改過的新內容"
        web.chats["c0000"]["updated_at"] += 10
        self.sync(web)
        now = self.ctx.db.execute("SELECT content FROM archive WHERE msg_id='c0000-u'").fetchone()[0]
        old = self.ctx.db.execute("SELECT content FROM archive_versions WHERE msg_id='c0000-u'").fetchall()
        self.assertEqual(now, "改過的新內容")
        self.assertEqual(old, [("假對話c0000",)])
        # 沒改的那則（夥伴的回覆）不會多存一版
        self.assertEqual(self.ctx.db.execute(
            "SELECT COUNT(*) FROM archive_versions WHERE msg_id='c0000-a'").fetchone()[0], 0)

    def test_same_content_resync_adds_no_version(self):
        web = FakeOWUI(chats(2))
        self.sync(web)
        for c in web.chats.values():
            c["updated_at"] += 1  # 只換時間、內容沒變
        self.sync(web)
        self.assertEqual(self.ctx.db.execute("SELECT COUNT(*) FROM archive_versions").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

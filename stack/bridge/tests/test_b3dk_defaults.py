"""沒作用的開關不留。

舊的 ownlife_seen 表不 DROP（init 不再建、也不動既有的）。
"""
import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))


class OwnlifeGatherGoneTests(unittest.TestCase):
    """舊讀文章管線的殘骸不留，設定頁不留沒作用的開關。"""

    GONE_SWITCHES = ("src_web", "src_youtube", "src_social")

    def setUp(self):
        import line_ownlife  # noqa: PLC0415
        import settings_doc_rows  # noqa: PLC0415
        self.OL, self.rows = line_ownlife, settings_doc_rows.ROWS

    def test_gather_and_its_helpers_are_gone(self):
        for name in ("gather", "_search", "SEARCH", "_is_video_host"):
            self.assertFalse(hasattr(self.OL, name), name)

    def test_settings_page_has_no_dead_switch_or_choice(self):
        switches = {k for k, _label, _hint in self.OL.SWITCHES}
        self.assertNotIn("seen_days", self.OL.CHOICES)
        self.assertNotIn("ownlife_seen_days", self.rows)
        for name in self.GONE_SWITCHES:
            self.assertNotIn(name, switches)
            self.assertNotIn("ownlife_" + name, self.rows)

    def test_still_used_neighbours_stay(self):
        """反例：同一區還有人用的不能一起刪。"""
        switches = {k for k, _label, _hint in self.OL.SWITCHES}
        self.assertIn("src_social_login", switches)  # social_feed.py 登入滑
        self.assertIn("ownlife_src_social_login", self.rows)
        for name in ("_check", "_host", "after_shared"):
            self.assertTrue(callable(getattr(self.OL, name)), name)  # 他傳的截圖、筆記抽查還在用

    def test_init_does_not_create_seen_table_and_keeps_existing_rows(self):
        db = sqlite3.connect(":memory:")
        self.OL.init(db)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("ownlife_seen", tables)
        self.assertIn("ownlife_notes", tables)
        # 舊 DB 可能有這張表：不 DROP、不清，留著當歷史
        old = sqlite3.connect(":memory:")
        old.execute("CREATE TABLE ownlife_seen (url TEXT PRIMARY KEY, at REAL NOT NULL)")
        old.execute("INSERT INTO ownlife_seen VALUES ('https://example.org/a', 1.0)")
        self.OL.init(old)
        self.assertEqual(old.execute("SELECT COUNT(*) FROM ownlife_seen").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()

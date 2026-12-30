"""-wal 檔曾經長到 82 MB 就一直佔著。有人讀很久時它會長，讀完要自己縮回來。"""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import xl_sqlite  # noqa: E402


class WalShrinks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "t.sqlite3")
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x BLOB)")
        db.commit()
        db.close()

    def wal(self):
        return os.path.getsize(self.path + "-wal")

    def test_long_reader_then_back_to_normal(self):
        db = xl_sqlite.connect(self.path)
        self.addCleanup(db.close)
        reader = sqlite3.connect(self.path)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM t").fetchone()
        blob = os.urandom(200_000)
        for _ in range(80):
            with db:
                db.execute("INSERT INTO t (x) VALUES (?)", (blob,))
        grown = self.wal()
        self.assertGreater(grown, xl_sqlite.WAL_KEEP)  # 有人在讀：不能回收，照長
        self.assertEqual(db.execute("SELECT count(*) FROM t").fetchone()[0], 80)
        reader.close()
        for _ in range(3):
            with db:
                db.execute("INSERT INTO t (x) VALUES (?)", (b"x",))
        self.assertLessEqual(self.wal(), xl_sqlite.WAL_KEEP)
        self.assertEqual(db.execute("SELECT count(*) FROM t").fetchone()[0], 83)  # 一筆都不少

    def test_read_only_still_opens(self):
        db = xl_sqlite.connect(Path(self.path).as_uri() + "?mode=ro", uri=True)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT count(*) FROM t").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

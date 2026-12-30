"""她用 my_log 翻日記時，兩份都翻得到——她自己寫的（xl_diary）和舊的夜間整理（封存庫 diary 表），
舊的標明是夜間整理；只讀，不搬不刪。全部假句子、記憶體 DB。"""
from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime

from test_audit1_work import OWNER  # noqa: E402  # 會把 bridge 加進 sys.path

import mylog_mcp  # noqa: E402
import xl_diary  # noqa: E402

NOW = datetime(2026, 12, 6, 15, 0).timestamp()
DAY = "2026-12-05"
MINE = "今天看完一部貓的紀錄片，結尾有點鼻酸"
OLD = "他今天說晚餐吃了牛肉麵"


def line_db():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE owners (sender TEXT)")
    db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
    xl_diary.write(db, DAY, "草稿", session="idle", actor="her")
    xl_diary.write(db, DAY, MINE, session="idle", actor="her")  # 第二版才是現在的
    xl_diary.write(db, "2026-11-20", "很久以前寫的", session="idle", actor="her")
    db.commit()
    return db


def archive_db():
    arch = sqlite3.connect(":memory:")
    arch.execute("CREATE TABLE diary (day TEXT PRIMARY KEY, text TEXT, ts INTEGER, importance TEXT, sources TEXT)")
    arch.execute("INSERT INTO diary VALUES (?, ?, 0, 'mid', '[]')", (DAY, OLD))
    arch.commit()
    return arch


def counts(db, arch):
    return (db.execute("SELECT COUNT(*) FROM xl_diary").fetchone()[0],
            arch.execute("SELECT COUNT(*) FROM diary").fetchone()[0])


class TwoDiaries(unittest.TestCase):
    def setUp(self):
        self.db, self.arch = line_db(), archive_db()

    def tearDown(self):
        self.db.close()
        self.arch.close()

    def find(self, **args):
        return mylog_mcp.search(self.db, args, NOW, archive=self.arch)

    def test_both_show_up_and_the_old_one_is_labelled(self):
        out = self.find(kind="diary", day=DAY)
        self.assertIn(MINE, out)
        self.assertIn(OLD, out)
        old_line = next(x for x in out.splitlines() if OLD in x)
        mine_line = next(x for x in out.splitlines() if MINE in x)
        self.assertIn("夜間整理", old_line)
        self.assertNotIn("夜間整理", mine_line)
        self.assertNotIn("〔", out)  # 紀錄編號是程式的帳，不給她照著唸

    def test_only_the_current_version_of_hers(self):
        out = self.find(kind="diary", day=DAY)
        self.assertNotIn("草稿", out)
        self.assertNotIn("很久以前寫的", out)  # 範圍外

    def test_all_and_query(self):
        self.assertIn(MINE, self.find(day=DAY, limit=20))
        out = self.find(kind="diary", day=DAY, query="紀錄片")
        self.assertIn(MINE, out)
        self.assertNotIn(OLD, out)

    def test_week_kind_does_not_pull_her_diary(self):
        self.assertNotIn(MINE, self.find(kind="week", day=DAY))

    def test_read_only(self):
        before = counts(self.db, self.arch)
        for kind in ("diary", "all"):
            self.find(kind=kind, day=DAY)
        self.assertEqual(counts(self.db, self.arch), before)

    def test_no_diary_table_yet_is_nothing_and_creates_nothing(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE owners (sender TEXT)")
        out = mylog_mcp.search(db, {"kind": "diary"}, NOW, archive=sqlite3.connect(":memory:"))
        self.assertIn("沒想起來", out)
        self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='xl_diary'").fetchone())


if __name__ == "__main__":
    unittest.main()

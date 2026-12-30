"""讀話題、讀桌寵短句的時候，不能留下沒提交的交易（會一直佔著寫鎖）。"""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import line_sqlite  # noqa: E402
import line_topics  # noqa: E402
import pet_lines  # noqa: E402


class ReadLeavesNoLock(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "t.sqlite3")
        self.db = line_sqlite.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode=WAL").fetchone()
        self.db.execute("CREATE TABLE other (n)")

    def other_can_write(self):
        other = sqlite3.connect(self.path, timeout=0)
        try:
            with other:
                other.execute("INSERT INTO other VALUES (1)")
        finally:
            other.close()

    def test_reading_topics(self):
        for _ in range(2):
            line_topics.closed(self.db, "him")
            line_topics.panel_state(self.db, "him")
            self.assertFalse(self.db.in_transaction)
            self.other_can_write()

    def test_reading_pet_lines(self):
        for _ in range(2):
            pet_lines.init(self.db)
            self.assertFalse(self.db.in_transaction)
            self.other_can_write()

    def test_old_rows_are_still_fixed_and_saved(self):
        line_topics.init(self.db)
        with self.db:
            self.db.executemany("INSERT INTO topic_state VALUES (?,?,?,?,?,?)", [
                (line_topics.CHANNEL, "him", "a", "parked", 1, 2), (line_topics.CHANNEL, "him", "b", "cancelled", 1, 2)])
        line_topics.init(self.db)
        self.assertFalse(self.db.in_transaction)
        other = sqlite3.connect(self.path)
        self.addCleanup(other.close)
        rows = dict(other.execute("SELECT topic, state FROM topic_state"))
        until = dict(other.execute("SELECT topic, until FROM topic_state"))
        self.assertEqual(rows, {"a": "parked", "b": "active"})
        self.assertEqual(until["a"], line_topics.FOREVER)

    def test_inside_someone_elses_transaction_nothing_is_committed_for_them(self):
        line_topics.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO topic_state VALUES (?,?,?,?,?,?)", (line_topics.CHANNEL, "him", "b", "cancelled", 1, 2))
        self.db.execute("INSERT INTO other VALUES (9)")
        line_topics.init(self.db)
        pet_lines.init(self.db)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM other").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

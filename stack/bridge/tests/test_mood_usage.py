"""用量記「用途」（mood+self、mood、self…），舊表自動加欄，設定頁加總心情用量。"""
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mood_fixtures import T0  # noqa: E402

import line_context  # noqa: E402

USAGE = {"prompt_tokens": 100, "completion_tokens": 20}


class PurposeColumn(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="mood-usage-")  # 系統暫存區，做完就刪
        self.path = str(Path(self.folder) / "ctx.sqlite3")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_record_and_summarise_by_purpose(self):
        context = line_context.LineContext(self.path)
        for purpose in ("mood+self", "mood+self", "mood", "chat", ""):
            context.record_usage("m", USAGE, now=T0, purpose=purpose)
        context.record_usage("m", USAGE, now=T0 - 3 * 86400, purpose="mood")  # 三天前：不算今天
        summary = context.purpose_summary(now=T0, days=1)
        self.assertEqual(summary["mood+self"], (2, 200, 40))
        self.assertEqual(summary["mood"], (1, 100, 20))
        self.assertEqual(summary[""], (1, 100, 20))
        context.db.close()

    def test_old_table_without_purpose_is_migrated(self):
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE usage (ts INTEGER NOT NULL, model TEXT NOT NULL, prompt INTEGER NOT NULL, "
                   "cached INTEGER NOT NULL, completion INTEGER NOT NULL)")
        db.execute("INSERT INTO usage VALUES (?, 'm', 5, 0, 1)", (int(T0),))
        db.commit()
        db.close()
        context = line_context.LineContext(self.path)
        context.record_usage("m", USAGE, now=T0, purpose="mood")
        self.assertEqual(context.purpose_summary(now=T0), {"": (1, 5, 1), "mood": (1, 100, 20)})
        context.db.close()


if __name__ == "__main__":
    unittest.main()

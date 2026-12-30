"""新會話看得到最近兩天的日記、隔 30 分鐘就知道隔了多久、備份沒跑看得到。"""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_deliver  # noqa: E402
import line_memory_backup as B  # noqa: E402
import xl_diary  # noqa: E402
import xl_host  # noqa: E402
import xl_notes  # noqa: E402

NOW = datetime(2026, 12, 25, 15, 0)


class GapTests(unittest.TestCase):
    def line(self, minutes):
        now = NOW.timestamp()
        said = [SimpleNamespace(role="user", text="我去洗澡", at=now - minutes * 60)]
        said = [type("S", (tuple,), {"at": s.at})((s.role, s.text)) for s in said]
        return xl_notes.clock(now, said=said)

    def test_half_an_hour_counts(self):
        self.assertNotIn("上次跟他講話", self.line(29))
        self.assertIn("隔了大約 45 分鐘", self.line(45))
        self.assertNotIn("上次聊到", self.line(45))  # 同一段對話裡看得到，不重複帶
        self.assertIn("上次聊到：他「我去洗澡」", self.line(180))
        self.assertIn("隔了大約 3 小時", self.line(180))
        self.assertIn("隔了 2 天", self.line(50 * 60))


class DiaryTests(unittest.TestCase):
    def test_two_days_only_clipped_and_not_in_standby(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        now = NOW.timestamp()
        for back, text in ((2, "前天的"), (1, "昨天舊版"), (1, "昨天去看海"), (0, "長" * 2000)):
            xl_diary.write(db, xl_diary.day_of(now - back * 86400), text, now=now - back * 86400)
        rows = xl_host._core_diary(db, "u1", now)
        text = "\n".join(line for _at, line in rows)
        self.assertEqual(len(rows), 2)
        self.assertIn("昨天去看海", text)
        self.assertNotIn("前天的", text)
        self.assertNotIn("昨天舊版", text)
        self.assertLess(len(rows[1][1]), xl_host.CORE_DIARY_CHARS + 40)
        with mock.patch.object(line_deliver, "standby_on", return_value=True):
            self.assertEqual(xl_host._core_diary(db, "u1", now), [])


class BackupAgeTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.dir = Path(box.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE care_marks(name TEXT PRIMARY KEY, value TEXT)")
        patch = mock.patch.object(B, "_expected_databases", return_value=[Path("line.sqlite3"), Path("line_archive.sqlite3")])
        patch.start()
        self.addCleanup(patch.stop)

    def put(self, name, hours):
        path = self.dir / name
        path.write_bytes(b"x")
        at = (NOW - timedelta(hours=hours)).timestamp()
        os.utime(path, (at, at))

    def test_fresh_then_stale_then_missing(self):
        self.put("memories-20261225.json.gz", 11)
        self.put("line-20261225.sqlite3", 11)
        self.put("line_archive-20261225.sqlite3", 11)
        self.assertEqual(B.health(self.db, NOW, self.dir), {"memories_h": 11.0, "snapshot_h": 11.0})
        self.assertIn("資料庫快照33 小時沒做", B.health(self.db, NOW + timedelta(hours=22), self.dir)["alert"])
        (self.dir / "line-20261225.sqlite3").unlink()  # 其中一個庫沒拍到，不能被另一個蓋過去
        self.assertIn("資料庫快照還沒做過", B.health(self.db, NOW, self.dir)["alert"])

    def test_mirror_age_across_new_year(self):
        with mock.patch.object(B, "mirror_settings", return_value={"on": True, "path": r"E:\backup", "last": "12/31 04:00（5 個檔）"}):
            got = B.health(self.db, datetime(2027, 1, 1, 4, 0), self.dir)
        self.assertEqual(got["mirror_h"], 24.0)


if __name__ == "__main__":
    unittest.main()

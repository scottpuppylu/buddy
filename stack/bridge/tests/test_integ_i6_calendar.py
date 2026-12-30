"""台灣假日／補班日讀本機 CSV（假檔），檔案不在就安靜略過。"""
import datetime
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import xl_calendar as C  # noqa: E402

# 照政府資料開放平臺「中華民國政府行政機關辦公日曆表」的欄位（西元日期,星期,是否放假,備註）；內容是假的
GOV = """西元日期,星期,是否放假,備註
20261008,四,0,
20261009,五,0,
20261010,六,2,國慶日
20261011,日,2,
20261012,一,0,
20261214,一,0,
20261219,六,0,補行上班
20261220,日,2,
"""


def ts(y, m, d, h=20):
    return datetime.datetime(y, m, d, h).timestamp()


class Calendar(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="i6_cal_"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        patch = mock.patch.object(C, "CAL_DIR", self.dir)
        patch.start()
        self.addCleanup(patch.stop)
        C.load.cache_clear()

    def write(self, text, name="2026.csv", encoding="utf-8-sig"):
        (self.dir / name).write_text(text, encoding=encoding)
        C.load.cache_clear()

    def test_day_before_national_day(self):
        self.write(GOV)
        self.assertIn("明天國慶日放假", C.note(ts(2026, 10, 9)))

    def test_national_day_itself(self):
        self.write(GOV)
        self.assertIn("今天國慶日放假", C.note(ts(2026, 10, 10)))

    def test_makeup_workday(self):
        self.write(GOV)
        self.assertIn("今天要補班", C.note(ts(2026, 12, 19)))
        self.assertIn("明天要補班", C.note(ts(2026, 12, 18)))

    def test_missing_csv_is_silent(self):
        self.assertEqual(C.note(ts(2026, 10, 9)), "")

    def test_ordinary_days_say_nothing(self):  # 不誤加：平常的週末、平日都不多一行
        self.write(GOV)
        for day in (ts(2026, 10, 11), ts(2026, 10, 12), ts(2026, 12, 14), ts(2026, 12, 20)):
            self.assertEqual(C.note(day), "")

    def test_broken_rows_and_other_encodings_skip_quietly(self):
        self.write("西元日期,星期,是否放假,備註\n壞掉的一列\n20261010,六,2,國慶日\n", encoding="cp950")
        self.assertIn("今天國慶日放假", C.note(ts(2026, 10, 10)))
        self.write("not,a,calendar\n1,2,3\n", name="junk.csv")
        self.assertIn("今天國慶日放假", C.note(ts(2026, 10, 10)))

    def test_english_header_variant(self):  # 新北市版：date,name,isHoliday,holidayCategory,description
        self.write("date,name,isHoliday,holidayCategory,description\n2026/10/10,國慶日,是,放假之紀念日及節日,\n")
        self.assertIn("今天國慶日放假", C.note(ts(2026, 10, 10)))

    def test_wake_facts_and_chat_note_carry_it(self):
        self.write(GOV)
        import line_context  # noqa: PLC0415
        import xl_idle  # noqa: PLC0415
        db = sqlite3.connect(":memory:")
        xl_idle.init(db)
        facts = xl_idle.wake_facts(db, "U-owner", ts(2026, 10, 9))
        self.assertIn("明天國慶日放假", facts)
        self.assertIn("明天國慶日放假", line_context.now_note(ts(2026, 10, 9)))
        C.load.cache_clear()
        shutil.rmtree(self.dir, True)
        self.assertNotIn("國慶", xl_idle.wake_facts(db, "U-owner", ts(2026, 10, 9)))
        self.assertNotIn("國慶", line_context.now_note(ts(2026, 10, 9)))


if __name__ == "__main__":
    unittest.main()

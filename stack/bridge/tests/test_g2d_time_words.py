"""今天、N 個月前、去年今天等時間詞（查詢 time_window 和寫入 absolutize）。"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import line_context as LC  # noqa: E402
import line_memcheck  # noqa: E402

NOW = time.mktime((2026, 12, 5, 20, 0, 0, 0, 0, -1))      # 週六
MAR31 = time.mktime((2026, 3, 31, 20, 0, 0, 0, 0, -1))


def day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class QueryWindow(unittest.TestCase):
    def test_today_only_in_recall_questions(self):
        for text in ("今天我們聊了什麼", "還記得今天的事嗎", "今天我說過什麼"):
            got = LC.time_window(text, NOW)
            self.assertIsNotNone(got, text)
            self.assertEqual((day(got[0]), round((got[1] - got[0]) / 86400)), ("2026-12-05", 1), text)
        for text in ("今天好累", "你今天好可愛", "今天要值班"):
            self.assertIsNone(LC.time_window(text, NOW), text)

    def test_months_years_ago(self):
        # N 週／個月／年前改給範圍（週前後 3 天、月前後 7 天、年前後 15 天），中心日不變
        cases = {"三個月前我說了什麼": ("2026-09-05", 7), "兩年前的事": ("2024-12-05", 15),
                 "一週前聊了什麼": ("2026-11-28", 3), "2個禮拜前": ("2026-11-21", 3)}
        for text, (want, pad) in cases.items():
            got = LC.time_window(text, NOW)
            self.assertIsNotNone(got, text)
            self.assertEqual((day(got[0] + pad * 86400 + 3600), round((got[1] - got[0]) / 86400)), (want, 2 * pad + 1), text)
        for text, want in {"去年今天我們在幹嘛": "2025-12-05", "前年今天": "2024-12-05"}.items():
            got = LC.time_window(text, NOW)
            self.assertEqual((day(got[0]), round((got[1] - got[0]) / 86400)), (want, 1), text)

    def test_month_end_clamps(self):
        start, end, _ = LC.time_window("一個月前", MAR31)
        self.assertEqual(day(start + 7 * 86400 + 3600), "2026-02-28")  # 中心日落在月底（現在前後 7 天）

    def test_two_months_back_whole_month(self):
        start, end, label = LC.time_window("上上個月聊過什麼", NOW)
        self.assertEqual((day(start), day(end - 1), label), ("2026-10-01", "2026-10-31", "上上個月"))
        self.assertEqual(day(LC.time_window("上個月", NOW)[0]), "2026-11-01")

    def test_not_time_words(self):
        for text in ("過年前要回家", "年前很忙", "好幾個月前的事了"):
            self.assertIsNone(LC.time_window(text, NOW), text)


class WriteAbsolutize(unittest.TestCase):
    def test_days_weeks_become_dates(self):
        self.assertEqual(line_memcheck.absolutize("三天前去看牙醫", NOW), ("12/2去看牙醫", None))
        self.assertEqual(line_memcheck.absolutize("兩週後要考試", NOW), ("12/19要考試", "2026-12-19"))

    def test_vague_months_years_keep_words(self):
        self.assertEqual(line_memcheck.absolutize("三年前開始學吉他", NOW)[0], "三年前（約2023/12/5）開始學吉他")
        out, when = line_memcheck.absolutize("兩個月後要搬家", NOW)
        self.assertEqual((out, when), ("兩個月後（約2027/2/5）要搬家", "2027-02-05"))

    def test_last_year_today(self):
        self.assertEqual(line_memcheck.absolutize("去年今天第一次見面", NOW)[0], "2025/12/5第一次見面")

    def test_titles_and_odd_counts_untouched(self):
        self.assertEqual(line_memcheck.absolutize("喜歡聽明天會更好", NOW), ("喜歡聽明天會更好", None))
        self.assertEqual(line_memcheck.absolutize("0天後", NOW), ("0天後", None))

    def test_duplicate_date_in_brackets_collapses(self):
        # 整理器寫「下週六」，換完不要變成「12/12」；括號裡是別的日期就照留
        out, _ = line_memcheck.absolutize("三天後（12/8）回診", NOW)
        self.assertEqual(out, "12/8回診")
        out, _ = line_memcheck.absolutize("明天(12/6)看牙", NOW)
        self.assertEqual(out, "12/6看牙")
        self.assertEqual(line_memcheck.absolutize("12/8（12/9）改期", NOW)[0], "12/8（12/9）改期")


if __name__ == "__main__":
    unittest.main()

"""台灣日期的寫法（寫了年份、2 月 31 日、分數被當成日期），和兩個修過的錯
（add_fact 去重忽略正反極性、occasions 誤推生日）。不連模型。"""
import sqlite3
import sys
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_care  # noqa: E402
import line_context as LC  # noqa: E402
import line_inner as I  # noqa: E402

NOW = time.mktime((2026, 11, 15, 14, 0, 0, 0, 0, -1))


def day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class TaiwanDateTests(unittest.TestCase):
    def test_fractions_and_scores_are_not_dates(self):
        for text in ("蛋糕吃了1/2", "這部電影我給9/10", "剩1/2的預算", "大概1/3左右", "成功率9/10"):
            self.assertIsNone(LC.time_window(text, NOW), text)

    def test_slash_dates_still_work(self):
        self.assertEqual(day(LC.time_window("11/3那天我們聊什麼", NOW)[0]), "2026-11-03")
        self.assertEqual(day(LC.time_window("我 9/10 說過什麼", NOW)[0]), "2026-09-10")
        self.assertEqual(day(LC.time_window("1/2 號那天", NOW)[0]), "2026-01-02")

    def test_impossible_dates_are_ignored(self):
        self.assertIsNone(LC.time_window("2月31日那天", NOW))
        self.assertIsNone(LC.time_window("13月2日", NOW))
        # 不合法的日期不擋後面的時間詞
        self.assertEqual(LC.time_window("2月31日？不對，是昨天", NOW)[2], "昨天")

    def test_explicit_year_is_used(self):
        window = LC.time_window("2025年11月3日我說了什麼", NOW)
        self.assertEqual(day(window[0]), "2025-11-03")
        self.assertIn("2025", window[2])
        self.assertEqual(day(LC.time_window("2024/12/25 那天", NOW)[0]), "2024-12-25")
        # 沒寫年份、日期還沒到：照舊當作去年
        self.assertEqual(day(LC.time_window("12月25日", NOW)[0]), "2025-12-25")


class FactPolarityTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        I.init(self.db)

    def statuses(self):
        return self.db.execute("SELECT text, status, times FROM inner_self ORDER BY id").fetchall()

    def test_negated_statement_does_not_confirm_the_positive_one(self):
        I.add_fact(self.db, "u", "dislike", "小星討厭鳳梨披薩")
        I.add_fact(self.db, "u", "dislike", "小星不討厭鳳梨披薩")
        rows = self.statuses()
        self.assertEqual([r[0] for r in rows], ["小星討厭鳳梨披薩", "小星不討厭鳳梨披薩"])
        self.assertEqual([r[1] for r in rows], ["active", "active"])  # 各算各的，不互相累計
        self.assertEqual([r[2] for r in rows], [1, 1])

    def test_same_polarity_still_merges(self):
        I.add_fact(self.db, "u", "dislike", "小星不喜歡下雨天")
        I.add_fact(self.db, "u", "dislike", "小星不喜歡下雨天！")
        self.assertEqual(len(self.statuses()), 1)


class OccasionTests(unittest.TestCase):
    """今天是什麼日子：只看她標成每年都有的，不從「生日、週年」這些字猜。"""

    def on(self, when, bond=(), memories=()):
        import asyncio
        import datetime
        import types
        from unittest import mock
        import line_facts
        import line_memory
        import xl_bond
        import xl_idle
        db, facts = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
        for one in (db, facts):
            one.row_factory = sqlite3.Row
            self.addCleanup(one.close)
        line_facts.ensure(facts)
        for text, day, yearly in bond:
            xl_bond.add(db, "u", "him", text, day=day, yearly=yearly, check_standby=False)
        for n, (text, day, kind) in enumerate(memories):
            line_facts.set_meta(facts, f"m{n}", fact_kind=kind, event_date=day)
        care = line_care.Care(types.SimpleNamespace(db=db, webui=types.SimpleNamespace(context=types.SimpleNamespace(db=facts))))
        rows = [{"id": f"m{n}", "content": text} for n, (text, *_) in enumerate(memories)]
        now = datetime.datetime(2026, *when, 9)
        with mock.patch.object(line_memory, "read_memories", mock.AsyncMock(return_value=rows)):
            asyncio.run(care.occasions("u", now))
        return [line.split("：", 1)[1] for line in xl_idle.occasions(db, now.timestamp())]

    def test_what_she_marked_yearly_on_that_date(self):
        bond = [("他媽媽的生日", "1960-11-21", True), ("我們認識的那天", "2026-11-21", True), ("他 11/21 要出差", "2026-11-21", False)]
        self.assertEqual(sorted(self.on((11, 21), bond)), sorted(["他媽媽的生日", "我們認識的那天"]))
        self.assertEqual(self.on((11, 22), bond), [])

    def test_from_the_five_turn_review_too(self):
        got = self.on((6, 1), memories=[("結婚紀念日是 6/1", "2020-06-01", "yearly"), ("6/1 要交報告", "2026-06-01", "scheduled")])
        self.assertEqual(got, ["結婚紀念日是 6/1"])

    def test_words_that_look_like_an_occasion_are_not(self):
        """百貨週年慶、記下的日期、生日願望：她沒標每年，就不會跑出「今天是這件事的日子」。"""
        got = self.on((11, 21), [("百貨週年慶 11/21 開始", "2026-11-21", False), ("他說生日想吃火鍋（11/21 說的）", None, False)],
                      [("11/21 記下：他媽媽生日在 3 月 5 日", None, "durable")])
        self.assertEqual(got, [])


if __name__ == "__main__":
    unittest.main()

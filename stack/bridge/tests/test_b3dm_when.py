"""

時間窗是 [開始, 結束)。
"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import line_context as LC  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_ownlife  # noqa: E402
import line_when  # noqa: E402

NOW = time.mktime((2026, 12, 13, 20, 0, 0, 0, 0, -1))
DAY = 86400


def day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def span(window):
    return (day(window[0]), day(window[1] - 1)) if window else None


class NewExpressions(unittest.TestCase):
    def test_each_new_expression_gives_a_range(self):
        cases = {
            "前幾天聊了什麼": ("2026-12-07", "2026-12-11"),
            "前陣子說過什麼嗎": ("2026-11-13", "2026-12-10"),
            "月初我們聊了什麼": ("2026-12-01", "2026-12-10"),
            "上個月底聊了什麼": ("2026-11-21", "2026-11-30"),
            "十一月初說過什麼嗎": ("2026-11-01", "2026-11-10"),
            "11號那天聊了什麼": ("2026-12-11", "2026-12-11"),
            "半個月前我說了什麼": ("2026-11-25", "2026-12-01"),
            "去年夏天我們聊過什麼": ("2025-06-01", "2025-08-31"),
            "中秋節那天我說了什麼": ("2026-09-25", "2026-09-25"),
            "過年的時候聊過什麼嗎": ("2026-02-17", "2026-02-17"),
            "禮拜天我們聊了什麼": ("2026-12-13", "2026-12-13"),
            "上個禮拜說過什麼": ("2026-11-30", "2026-12-06"),
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                got = LC.time_window(text, NOW)
                self.assertIsNotNone(got, text)
                start, end = span(got)
                self.assertLessEqual(start, want[0], text)
                self.assertGreaterEqual(end, want[1], text)
                self.assertLessEqual(round((got[1] - got[0]) / DAY), 92, text)  # 範圍要有限，不是整段歷史

    def test_two_weeks_ago_is_a_range(self):
        got = LC.time_window("兩個禮拜前我們聊了什麼", NOW)
        self.assertEqual(span(got), ("2026-11-26", "2026-12-02"))  # 14 天前前後 3 天

    def test_next_week_is_future(self):
        got = LC.time_window("下個禮拜有什麼安排嗎", NOW)
        self.assertEqual(span(got), ("2026-12-14", "2026-12-20"))

    def test_same_parser_everywhere(self):
        self.assertIs(LC.time_window.__module__, "line_context")
        self.assertEqual(LC.time_window("兩個禮拜前聊了什麼", NOW), line_when.parse("兩個禮拜前聊了什麼", NOW))
        # 她的生活查哪幾天也用同一份：只留過去、最多 31 天
        today = time.localtime(NOW)
        import datetime
        now_dt = datetime.datetime(today.tm_year, today.tm_mon, today.tm_mday, 20)
        days, explicit = line_ownlife._window("你兩個禮拜前看了什麼", now_dt)
        self.assertTrue(explicit)
        self.assertEqual((days[-1], days[0]), ("2026-11-26", "2026-12-02"))


class NoFalseBlock(unittest.TestCase):
    """
    計畫、習慣、步道編號不當回想。不開時記 TIME_VAGUE_NO_ASK（只記筆數）。"""

    def test_plans_and_habits_do_not_open_a_window(self):
        for text in ("過年前要回家", "月底要搬家", "禮拜天去爬山", "每週三要上課", "17號步道好陡",
                     "編號11號是哪條", "我們中秋節要烤肉"):
            with self.subTest(text=text):
                self.assertIsNone(LC.time_window(text, NOW), text)

    def test_unasked_vague_is_logged(self):
        with mock.patch("guard_events.note") as note:
            LC.time_window("月底要搬家", NOW)
        note.assert_called_once_with("TIME_VAGUE_NO_ASK", "time_word", "log", "line_context.time_window", 1)

    def test_plain_text_is_not_logged(self):
        with mock.patch("guard_events.note") as note:
            self.assertIsNone(LC.time_window("今天好累喔", NOW))
        note.assert_not_called()

    def test_past_prefix_counts_without_question(self):
        self.assertIsNotNone(LC.time_window("去年夏天去了沖繩", NOW))
        self.assertIsNotNone(LC.time_window("上個月底換了工作", NOW))


class ReviewFixes(unittest.TestCase):
    """明確的說法（昨天、上週、今天…）先判斷；節日、N 號、月底、季節、單講禮拜X
    只在沒有更明確的時間、而且真的在問過去時才算。解錯會讓她說「查無紀錄」，聖誕和跨年這兩週一定會碰到。
不開時間窗＝查全部，所以拿不準時不開最安全。"""

    NOW = time.mktime((2026, 12, 18, 14, 0, 0, 0, 0, -1))

    def check(self, cases):
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(span(LC.time_window(text, self.NOW)), want, text)

    def test_explicit_word_wins(self):
        self.check({
            "你昨天看到的那部聖誕節影片在講什麼": ("2026-12-17", "2026-12-17"),
            "上週講的過年計畫是什麼": ("2026-12-07", "2026-12-13"),
            "你昨天有看到什麼聖誕節的東西嗎？": ("2026-12-17", "2026-12-17"),
            "前天說的跨年活動是哪一個": ("2026-12-16", "2026-12-16"),
            "大前天你看的冬天穿搭是哪篇": ("2026-12-15", "2026-12-15"),
            "昨晚說的 5 號電池買了嗎": ("2026-12-17", "2026-12-17"),
            "上個月聊過的聖誕節禮物是什麼": ("2026-11-01", "2026-11-30"),
            "今天我們聊了什麼聖誕節的事": ("2026-12-18", "2026-12-18"),
            "上週五說的過年行程是什麼": ("2026-12-11", "2026-12-11"),
        })

    def test_not_a_date(self):
        self.check({text: None for text in (
            "iPhone 12 號稱防水嗎", "一號餐多少錢", "5 號電池哪裡買", "一號餐你吃過嗎", "5 號電池買了嗎",
            "3 號線你搭過嗎", "聖誕樹買了嗎", "聖誕節禮物買了嗎", "過年紅包你收過最多是多少",
            "冬天的外套洗了嗎", "雙週一次的會開了嗎", "目前天氣如何", "你以前天天看什麼")})

    def test_future_question_opens_nothing(self):
        self.check({text: None for text in (
            "聖誕節你要幹嘛？", "跨年你想做什麼？", "禮拜天你要幹嘛？", "過年你想看什麼電影？", "聖誕節怎麼過？",
            "跨年有什麼打算嗎", "月底要交什麼嗎？", "25 號你有空嗎？", "聖誕節那天有空嗎？", "寒假會去哪裡玩嗎？",
            "你想過聖誕節要幹嘛嗎", "你說過年要去哪？", "聖誕節適合聊什麼", "聖誕節快到了，你想要什麼？",
            "12月25日你想做什麼？", "12/31 要去哪跨年？")})

    def test_real_past_question_still_works(self):
        self.check({
            "去年聖誕節你看了什麼": ("2025-12-24", "2025-12-26"),
            "12 號那天我們聊什麼": ("2026-12-12", "2026-12-12"),
            "12 號那天呢": ("2026-12-12", "2026-12-12"),
            "月底那次你說什麼": ("2026-11-21", "2026-11-30"),  # 這個月底還沒到：上個月底
            "聖誕節我們聊了什麼": ("2025-12-24", "2025-12-26"),
            "聖誕節的時候你說過什麼嗎": ("2025-12-24", "2025-12-26"),
            "禮拜天你看了什麼": ("2026-12-13", "2026-12-13"),
            "中秋節怎麼過的？": ("2026-09-24", "2026-09-26"),
            "還記得中秋節的事嗎": ("2026-09-24", "2026-09-26"),
            "想問一下中秋節那天我說了什麼": ("2026-09-24", "2026-09-26"),
            "暑假去了哪裡": ("2026-07-01", "2026-08-31"),
            "上個月 12 號聊了什麼": ("2026-11-12", "2026-11-12"),
            "這個月12號聊了什麼": ("2026-12-12", "2026-12-12"),
            "禮拜天你看到什麼": ("2026-12-13", "2026-12-13"),
            "想問一下12/25我們聊了什麼": ("2025-12-25", "2025-12-25"),
            "上個月底說要買什麼": ("2026-11-21", "2026-11-30"),
            "聖誕節前幾天你看了什麼": ("2025-12-24", "2025-12-26"),
            "12月25日": ("2025-12-25", "2025-12-25"),
        })

    def test_long_text_is_fast(self):
        started = time.perf_counter()
        for text in ("聖誕節" * 8000, "要" * 24000, "1號" * 12000, "禮拜天" * 8000):
            LC.time_window(text, self.NOW)
        self.assertLess(time.perf_counter() - started, 3.0)

    def test_unopened_question_is_logged(self):
        with mock.patch("guard_events.note") as note:
            LC.time_window("聖誕節你要幹嘛？", self.NOW)
        note.assert_called_once_with("TIME_VAGUE_NO_ASK", "time_word", "log", "line_context.time_window", 1)


class AbsolutizeVague(unittest.TestCase):
    def test_vague_past_keeps_word_and_adds_range(self):
        text, _ = line_memcheck.absolutize("前幾天去看牙醫", NOW)
        self.assertEqual(text, "前幾天（約12/7～12/11）去看牙醫")

    def test_quoted_title_untouched(self):
        self.assertEqual(line_memcheck.absolutize("他說「前幾天」這首歌很好聽", NOW)[0], "他說「前幾天」這首歌很好聽")

    def test_not_annotated_twice(self):
        once, _ = line_memcheck.absolutize("前幾天去看牙醫", NOW)
        self.assertEqual(line_memcheck.absolutize(once, NOW)[0], once)


def _mem(mid, content, created=None):
    return {"id": mid, "content": content, "created_at": int(created or NOW - 400 * DAY)}


def _said(text):
    return [{"role": "user", "content": text}]


class HybridWritePick(unittest.TestCase):
    def setUp(self):
        self.pool = [_mem(f"f{i}", text) for i, text in enumerate((
            "他喜歡吃拉麵", "他養了一隻貓叫小白", "他在台北上班", "他週末會去爬山", "他討厭香菜",
            "他最近在看海賊王", "他每天早上喝咖啡", "他有一台機車", "他的生日是三月", "他喜歡下雨天"))]

    def test_guitar_picks_instrument_with_vectors(self):
        pool = self.pool + [_mem("music", "他想學樂器")]
        sims = {m["id"]: 0.1 for m in pool}
        sims["music"] = 2.4  # 向量：「在學吉他」和「想學樂器」很近
        with mock.patch.object(line_memory, "RELEVANT_MAX", 3):
            picked = [m["id"] for m in line_memory.relevant_memories(pool, _said("我最近在學吉他"), sims, NOW)]
        self.assertIn("music", picked)

    def test_instrument_picks_guitar_with_vectors(self):
        pool = self.pool + [_mem("guitar", "他在學吉他")]
        sims = {m["id"]: -0.2 for m in pool}
        sims["guitar"] = 2.1
        with mock.patch.object(line_memory, "RELEVANT_MAX", 3):
            picked = [m["id"] for m in line_memory.relevant_memories(pool, _said("我想學一種樂器"), sims, NOW)]
        self.assertEqual(picked[0], "guitar")

    def test_low_vector_score_gives_no_boost(self):
        pool = self.pool + [_mem("music", "他想學樂器")]
        sims = {m["id"]: 0.1 for m in pool}
        sims["f4"] = 1.2  # 低於 HYBRID_Z_MIN：不加分
        plain = line_memory.relevant_memories(pool, _said("我今天吃了拉麵"))
        mixed = line_memory.relevant_memories(pool, _said("我今天吃了拉麵"), sims, NOW)
        self.assertEqual([m["id"] for m in plain], [m["id"] for m in mixed])

    def test_no_sims_no_time_is_old_behaviour(self):
        said = _said("我今天吃了拉麵")
        self.assertEqual(line_memory.relevant_memories(self.pool, said),
                         line_memory.relevant_memories(self.pool, said, None, NOW))

    def test_time_word_moves_that_period_forward(self):
        pool = self.pool + [_mem("trip", "他去了一趟花蓮", NOW - 14 * DAY)]
        with mock.patch.object(line_memory, "RELEVANT_MAX", 2):
            picked = [m["id"] for m in line_memory.relevant_memories(pool, _said("兩個禮拜前那件事還記得嗎"), None, NOW)]
        self.assertIn("trip", picked)

    def test_lexical_hit_still_first_when_no_vector(self):
        pool = self.pool + [_mem("trip", "他去了一趟花蓮", NOW - 14 * DAY)]
        picked = line_memory.relevant_memories(pool, _said("兩個禮拜前吃的拉麵很好吃嗎"), None, NOW)
        self.assertEqual(picked[0]["id"], "f0")

    def test_write_sims_errors_fall_back(self):
        class Broken:
            def write_similarity(self, memories, text):
                raise RuntimeError("model gone")

        webui = type("W", (), {"context": Broken()})()
        self.assertIsNone(line_memory._write_sims(webui, self.pool, _said("在學吉他")))
        self.assertIsNone(line_memory._write_sims(object(), self.pool, _said("在學吉他")))


if __name__ == "__main__":
    unittest.main()

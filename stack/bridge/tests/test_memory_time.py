"""時間詞解析、每日摘要、依日期撈舊對話、舊對話語意比對。"""
import asyncio
import os
import tempfile
import time
import unittest

import line_context as LC
from line_context import LineContext

NOW = time.mktime((2026, 11, 15, 14, 0, 0, 0, 0, -1))


def day(text):
    return time.strftime("%Y-%m-%d", time.localtime(text))


class TimeWindowTests(unittest.TestCase):
    def test_words(self):
        cases = {"昨天聊了什麼": ("2026-11-14", 1), "前天我說啥": ("2026-11-13", 1), "上週我們聊什麼": ("2026-11-02", 7),
                 "這週": ("2026-11-09", 7), "11月3日那天": ("2026-11-03", 1), "3天前": ("2026-11-12", 1),
                 "三天前": ("2026-11-12", 1), "上個月": ("2026-10-01", 31)}
        for text, (start, days) in cases.items():
            window = LC.time_window(text, NOW)
            self.assertIsNotNone(window, text)
            self.assertEqual(day(window[0]), start, text)
            self.assertEqual(round((window[1] - window[0]) / 86400), days, text)
        self.assertIsNone(LC.time_window("你今天好可愛", NOW))
        self.assertIsNone(LC.time_window("今天好累", NOW))


class FakeWeb:
    model = "deepseek-flash"

    def __init__(self, reply):
        self.reply, self.bodies = reply, []

    async def call(self, method, path, **kwargs):
        self.bodies.append(kwargs.get("json"))
        return {"choices": [{"message": {"content": self.reply}}]}


class DiaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ctx = LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        base = time.mktime((2026, 11, 14, 20, 0, 0, 0, 0, -1))
        rows = [("u1", "c1", "user", "今天去看牙醫，好痛", base), ("a1", "c1", "assistant", "辛苦了，還痛嗎", base + 5),
                ("u2", "c1", "user", "明天要交報告", base + 60), ("a2", "c1", "assistant", "加油", base + 65),
                ("u3", "c1", "user", "上上週的事", base - 20 * 86400)]
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()

    def tearDown(self):
        self.ctx.db.close()
        self.tmp.cleanup()

    def test_old_summary_used_for_yesterday(self):
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO diary (day, text, ts) VALUES ('2026-11-14', '去看牙醫很痛，明天要交報告。', 0)")
        block = self.ctx.window_block(LC.time_window("昨天我們聊什麼", NOW), set())
        self.assertIn("2026-11-14 摘要：去看牙醫很痛", block)
        self.assertIn("今天去看牙醫", block)
        self.assertNotIn("上上週的事", block)

    def test_rate_unrated(self):
        web = FakeWeb('{"scores": [{"n": 1, "importance": 3}, {"n": 2, "importance": 9}]}')
        memories = [{"id": "a", "content": "對花生過敏", "path": "line/preferences"},
                    {"id": "b", "content": "喜歡藍色", "path": "line/preferences"}]
        self.assertEqual(asyncio.run(self.ctx.rate_unrated(web, memories)), 2)
        self.assertEqual(web.bodies[0]["model"], "claude-haiku-5-5")  # 背景整理預設 Haiku
        self.assertEqual(self.ctx.importance_of(), {"a": 3, "b": 3})

    def test_semantic_scores_lift_related(self):
        scores = {1: 4.0}  # units are oldest first: 1 = the dentist pair
        text = self.ctx.related("完全不相干的字", set(), scores)
        self.assertIn("牙醫", text)
        self.assertEqual(self.ctx.related("完全不相干的字", set(), None), "")


if __name__ == "__main__":
    unittest.main()

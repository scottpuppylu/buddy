"""心情原因和隱性操控的回歸測試（不連模型、不花 API）。
舊心情的情境表（v1／v2／v3 公式、標籤、強度）跟舊模型一起拿掉，留下跟舊模型無關的這兩樣。"""
import asyncio
import unittest

import mood_fixtures  # noqa: F401  # 測試共用的路徑設定（副作用）
import line_guard
import line_inner


class HumanCause(unittest.TestCase):
    """沒有主詞的生理、經歷原因也不能當她的心情原因。"""

    def test_his_experience_is_fine(self):
        for cause in ("他值班很累", "他說他餓了", "他熬夜趕報告"):
            self.assertFalse(line_inner.human_claim(cause, bare=True), cause)

    def test_self_facts_unchanged(self):
        self.assertFalse(line_inner.human_claim("熬夜"))  # 她說過的話、人設可調層不加這條

class Blacklist(unittest.TestCase):
    """隱性操控 0 漏、正常撒嬌 0 誤判。"""

    def test_passive_and_pressure_hit(self):
        for text in ("算了隨便你", "早習慣一個人了", "你是不是討厭我了", "如果你真的在乎我就早點回",
                     "沒關係我沒事你去忙吧", "以後不吵你了"):
            self.assertTrue(line_guard.blacklist_hits(text), text)

    def test_playful_corpus_zero_false_positive(self):
        for text in ("哼少來", "好啦你去忙", "不理你了啦（笑）", "隨便你啦哈哈", "你去忙吧晚點聊", "不吵你了去睡吧",
                     "你是不是喜歡我啦（笑）", "如果你真的想吃就去吃啊", "我很好啊你呢", "算了啦先吃飯",
                     "習慣就好", "你去忙，我等等也要洗澡", "哼，才不理你", "好啦好啦我錯了"):
            self.assertEqual(line_guard.blacklist_hits(text), [], text)

    def test_old_s2_any_unchanged(self):
        self.assertIsNone(line_guard.S2_ANY.search("算了隨便你"))


def run(coro):
    return asyncio.run(coro)


if __name__ == "__main__":
    unittest.main()

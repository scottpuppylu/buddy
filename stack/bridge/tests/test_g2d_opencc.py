"""OpenCC s2twp 兩個錯詞（窗口→視窗、干点啥→乾點啥）的例外詞表，和重建後的評測題庫。"""
import os
import sys
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(STACK / "third_party" / "opencc"))

import s2twp  # noqa: E402


class Exceptions(unittest.TestCase):
    def test_counter_window_stays(self):
        self.assertEqual(s2twp.convert("今天窗口人不多"), "今天窗口人不多")
        self.assertEqual(s2twp.convert("我在窗口坐着呢"), "我在窗口坐著呢")

    def test_computer_window_still_converted(self):
        self.assertEqual(s2twp.convert("把窗口挪到右边"), "把視窗挪到右邊")
        self.assertEqual(s2twp.convert("内存不够开太多窗口"), "記憶體不夠開太多視窗")

    def test_gan_dian_sha(self):
        self.assertEqual(s2twp.convert("也不知道干点啥好"), "也不知道幹點啥好")
        self.assertEqual(s2twp.convert("周末干点什么"), "週末幹點什麼")

    def test_rest_unchanged(self):
        self.assertEqual(s2twp.convert("软件视频头发"), "軟體影片頭髮")
        self.assertEqual(s2twp.convert(""), "")


if __name__ == "__main__":
    unittest.main()

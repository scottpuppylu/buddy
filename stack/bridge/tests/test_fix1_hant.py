"""

查證：xl 路徑（xl_turn → xl_finish.finish_reply → webui.finish_core）本來就有轉繁（line_style.to_traditional）。
轉換用專案自己的一對一字表（line_style.HANT），不用 OpenCC 詞表。
「窗口」那題改對送出的話。
"""
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_finish  # noqa: E402


class XlReplyHant(unittest.TestCase):
    def test_new_brain_reply_is_converted_before_sending(self):
        out = str(xl_finish.finish_reply("今天天气很好，我们去散步吧", channel="discord", prompt="要出門嗎", db=None))
        self.assertIn("天氣", out)
        self.assertIn("我們", out)
        self.assertNotIn("们", out)

    def test_window_word_is_not_rewritten(self):  # 一對一字表，不是 s2twp 詞表
        out = str(xl_finish.finish_reply("你在银行窗口排了很久的队喔", channel="discord", prompt="好累", db=None))
        self.assertIn("窗口", out)
        self.assertNotIn("視窗", out)


if __name__ == "__main__":
    unittest.main()

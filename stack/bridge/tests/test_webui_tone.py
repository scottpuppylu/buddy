"""送出前的檢查（xl_base.finish_core）：她的話照送，只標沒核對過的網址、剪被切斷的尾巴。不連網路。"""
import asyncio
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import xl_base  # noqa: E402

FARES = "標準車廂全票 1,490 元，商務艙 2,440 元左右。今天的末班車已經過了啦。"


def line_answer(reply, prompt="高鐵台北到左營全票多少錢", lookup=True, finish="completed"):
    """模型這一輪寫的 reply 送出前的樣子：finish_core（送出前檢查，她的話只記錄不改）。"""
    _, text = asyncio.run(xl_base.finish_core(
        reply, guard_evidence=(prompt,), guard_kw={"lookup": lookup, "finish": finish}, prompt=prompt))
    return text


class HerNumbersTests(unittest.TestCase):
    """她講的數字、編號、開頭怎麼說都照送：送出前不補提醒、不換字。"""

    def test_numbers_and_marks_are_sent_as_she_said_them(self):
        for text, lookup in ((FARES, True), (FARES, False), ("早餐吃了 85 元的蛋餅", False),
                             ("23:10 之後沒車了，票價要看高鐵官網喔", True), ("我排第 [3] 個耶", True), ("先講結論：今天沒車了。", False)):
            self.assertEqual(line_answer(text, lookup=lookup), text)

    def test_link_nobody_gave_her_is_still_marked(self):
        self.assertIn("（網址未核對）", line_answer("看這個 https://example.com/made-up"))
        link = "https://example.com/a"
        self.assertNotIn("未核對", line_answer(f"看這個 {link}", prompt=f"{link} 這篇在講什麼"))


class SendGuardTests(unittest.TestCase):
    """送出前的口吻檢查接在 finish_core 上：沒根據的共同過去（只記錄）→ 截斷保護。"""
    # 「去忙你的」這種不打句號的結尾在閒聊回合算說完了；真的斷掉的是停在連接詞、介詞上的（「記得先把」）
    REPLY = "（歪頭）翻你上次說的那個 App。好啦，搞定就好。記得先把"

    def test_only_the_cut_tail_is_trimmed(self):
        text = line_answer(self.REPLY, prompt="我搞定了", lookup=False, finish="max-tokens")
        self.assertEqual(text, "（歪頭）翻你上次說的那個 App。好啦，搞定就好。")

    def test_casual_ending_without_period_is_kept(self):
        # 台灣聊天最後一句常不打句號，閒聊回合不剪
        text = line_answer("好啦，搞定就好。去忙你的", prompt="我搞定了", lookup=False)
        self.assertEqual(text, "好啦，搞定就好。去忙你的")

    def test_shared_past_is_sent_as_is(self):
        with mock.patch.object(xl_base, "_note_event") as note:
            text = line_answer("上次我們去墾丁看夕陽超美。今天早點睡。", prompt="好累", lookup=False)
        self.assertEqual(text, "上次我們去墾丁看夕陽超美。今天早點睡。")
        note.assert_not_called()


    def test_lookup_turn_keeps_past_sentences_and_cut_guard_switch_works(self):
        text = line_answer("翻你上次說的那個 App。好啦")
        self.assertEqual(text, "翻你上次說的那個 App。好啦")
        import line_guard
        old = (line_guard.PAST_MODE, line_guard.CUT_GUARD)
        line_guard.PAST_MODE, line_guard.CUT_GUARD = "log", False
        try:
            self.assertEqual(line_answer(self.REPLY, prompt="我搞定了", lookup=False, finish="max-tokens"), self.REPLY)
        finally:
            line_guard.PAST_MODE, line_guard.CUT_GUARD = old


if __name__ == "__main__":
    unittest.main()

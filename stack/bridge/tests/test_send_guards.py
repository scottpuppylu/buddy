"""送 LINE 前的口吻檢查（line_guard）：沒根據的共同過去（只記錄）。只用規則，不連網路。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import line_guard as G  # noqa: E402


def found(text, *evidence):
    return [sentence for _, sentence in G.past_report(text, *evidence)]


class PastClaimTests(unittest.TestCase):
    """只記錄，不刪不改。該記的記得到、正常的話不記。"""

    def test_grounded_past_is_not_recorded(self):
        self.assertEqual(found("翻你上次說的那個 App。等等喔", "記憶：他最近在找記帳 App"), [])
        self.assertEqual(found("他是不是又在挑毛病？我幫你罵他", "主管一直挑毛病"), [])

    def test_ungrounded_past_is_recorded(self):
        for text, said, want in (
                ("翻你上次說的那個 App。等等喔", "", "翻你上次說的那個 App。"),
                ("早安。平常不是都被鬧鐘追著跑", "他說：早安", "平常不是都被鬧鐘追著跑"),
                ("他是不是又在挑毛病？我幫你罵他", "主管今天又找我麻煩", "他是不是又在挑毛病？"),
                ("恭喜！你最近在練，我都記著。今天吃好一點。", "我比賽得獎了", "你最近在練，我都記著。"),
                ("你不是一直說那間很難進嗎。超厲害。", "我錄取了", "你不是一直說那間很難進嗎。"),
                ("好啦。\n\n你上次說的那件事。\n\n最後一句。", "", "你上次說的那件事。")):
            self.assertEqual(found(text, said), [want], text)

    def test_her_own_life_is_not_a_shared_past(self):
        for text in ("我昨天騎車去海邊。你呢？", "我剛下班也好累，你呢？", "再來一杯熱的，我就能窩一整晚。"):
            self.assertEqual(found(text, "好累"), [], text)

    def test_honest_denial_and_ordinary_sentences_are_left_alone(self):
        self.assertEqual(found("那部片喔，這個我真的沒印象欸，你上次說的是哪一部？你講給我聽。", "你記得我上次說的電影嗎"), [])
        for text in ("出門之前記得帶傘。", "好啦，去睡吧", "我去了解一下再跟你說。", "你就窩在被子裡休息吧。"):
            self.assertEqual(found(text), [], text)


if __name__ == "__main__":
    unittest.main()

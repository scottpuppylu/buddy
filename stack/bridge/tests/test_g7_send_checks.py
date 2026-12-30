"""送出前檢查的三個洞。

1. 剪尾巴：台灣聊天最後一句常不打句號，引擎沒說被輸出上限切斷就一個字都不剪。
2. 補漏（晚回檢查）改寫過的那版要再過一次送出前檢查。
3. 數字照她說的送；沒出現過的網址標「未核對」，他自己貼過的不標。
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import line_guard as G  # noqa: E402
import xl_base  # noqa: E402
import xl_finish  # noqa: E402
import xl_turn  # noqa: E402


def sent(text, finish="", prompt="今天過得怎樣", **kw):
    return xl_finish.finish_reply(text, channel="discord", prompt=prompt, finish=finish, **kw)["text"]


class CutByEngineTests(unittest.TestCase):
    """剪不剪只看引擎的停止原因，不看句尾像不像講完，也不看他在聊天還是在問事情。"""

    WHOLE = ("在看脆啊。剛剛滑到一隻貓超胖", "還好耶，有點懶。你呢，吃了沒", "《小偷家族》。我看完哭超慘", "好喔！晚點見",
             "我剛醒。你吃了沒", "真的假的！我也想去", "查到了，今天 28 度。帶把傘比較好", "好啦，搞定就好。去忙你的",
             "嗯嗯我懂你的意思\n\n超可愛", "我覺得你應該先跟", "好喔。" + "這是很長的一段說明。" * 40 + "接下來你要打開設定頁")

    def test_finished_reply_is_never_trimmed(self):
        for text in self.WHOLE:
            for finish in ("completed", "", None, "end_turn", "gave_way"):
                self.assertEqual(sent(text, finish), text, (text, finish))
            self.assertEqual(sent(text, "completed", prompt="台積電股價多少", tools_called=("web_search",)), text)

    def test_reply_cut_by_the_output_limit_goes_back_to_a_whole_sentence(self):
        for text, want in (("我先寫第一段給你。第二段我想從你小時候開始，因為", "我先寫第一段給你。"),
                           ("今天天氣很好。我們去公園走走，然後", "今天天氣很好。"),
                           ("股價跌了 3%。原因主要是因為", "股價跌了 3%。"),
                           ("清單：\n1. 牛奶\n2. 雞蛋\n3. 麵", "清單：\n1. 牛奶\n2. 雞蛋")):
            for finish in ("max-tokens", "max_tokens", "length"):
                self.assertEqual(sent(text, finish), want, (text, finish))

    def test_nothing_whole_to_go_back_to_is_kept(self):
        self.assertEqual(sent("可以考慮刪", "max-tokens"), "可以考慮刪")
        self.assertEqual(G.trim_cut("看 https://x.com/a?b=1 這個可以考慮刪"), "看 https://x.com/a?b=1 這個可以考慮刪")

    def test_whole_sentence_at_the_limit_is_kept(self):
        self.assertEqual(sent("第一句。剛好講完。", "max-tokens"), "第一句。剛好講完。")

    def test_trim_leaves_a_record_and_finished_reply_does_not(self):
        with mock.patch.object(xl_base, "_note_event") as note:
            sent("在看脆啊。剛剛滑到一隻貓超胖", "completed")
            self.assertNotIn("CUT_TAIL", [c.args[0] for c in note.call_args_list])
            sent("今天天氣很好。我們去公園走走，然後", "max-tokens")
        self.assertIn(mock.call("CUT_TAIL", "format", "rewrite", "send_guards"), note.call_args_list)


class FinishReachesTheGuardTests(unittest.TestCase):
    """引擎的停止原因真的從 xl_turn 一路傳到送出前清理；中途的話沒有停止原因，不剪。"""

    def flow(self):
        seen = []

        def finish(text, **kw):
            seen.append(kw)
            return {"text": text, "bubbles": [text], "refused": None}
        return xl_turn.TurnFlow(finish=finish), seen

    def test_result_finish_is_passed_on(self):
        flow, seen = self.flow()
        item = {"channel": "discord", "chat": "1", "sender": "U", "author": "owner", "request_id": "r1", "text": "嗨"}
        flow._cleaned(object(), item, {"finish": "max-tokens"}, "嗨", {"kw": {}})  # noqa: SLF001
        flow._cleaned(object(), item, {"tools_called": ("working",)}, "嗨", {"kw": {}})  # noqa: SLF001
        self.assertEqual([kw["finish"] for kw in seen], ["max-tokens", ""])


class EvidenceTests(unittest.TestCase):
    def test_numbers_he_said_are_sent_as_she_wrote_them(self):
        text = "你說的 1,490 元跟 2,440 元我記下了。"
        self.assertEqual(sent(text, "completed", prompt="我查到全票 1,490 元，商務 2,440 元"), text)

    def test_url_nobody_gave_is_marked(self):
        text = "票價看這裡 https://example.com/fare"
        self.assertIn("未核對", sent(text, "completed", prompt="高鐵票價"))
        self.assertNotIn("未核對", sent(text, "completed", prompt="這個 https://example.com/fare 對嗎"))


if __name__ == "__main__":
    unittest.main()

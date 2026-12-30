"""偵測器（正反例，只拿來評測計數，不改她的話）、下一輪不多帶提醒。

全部在記憶體、假大腦；不打模型、不碰 DB。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_aitone  # noqa: E402
import xl_host  # noqa: E402
from said import said  # noqa: E402

OWNER = "U-l2-owner"


class DetectTests(unittest.TestCase):
    def kinds(self, text, **kw):
        return set(xl_aitone.detect(text, **kw))

    def test_not_but_positive_and_spoken_negatives(self):
        self.assertIn("not_but", self.kinds("這不是你的錯，而是他太過分了"))
        self.assertIn("not_but", self.kinds("與其說是累，不如說是煩"))
        for spoken in ("不是吧哈哈", "你是不是又熬夜", "也不是不行啦", "這樣不是很好嗎"):
            self.assertNotIn("not_but", self.kinds(spoken), spoken)

    def test_quoted_and_url_text_not_counted(self):
        self.assertNotIn("not_but", self.kinds("他說「這不是錯，而是選擇」我笑死"))
        self.assertNotIn("written", self.kinds("看這個 https://example.com/進行/此外"))
        self.assertNotIn("written", self.kinds("```\n此外 = 1\n```"))

    def test_period_end_counts_bubbles(self):
        self.assertEqual(xl_aitone.period_end("好啊。\n那你先睡。😌\n明天見"), 2)
        self.assertEqual(xl_aitone.period_end("好啊\n明天見！"), 0)

    def test_overcatch_and_its_negatives(self):
        for text in ("想說的時候我都在", "我在這裡，慢慢說", "我隨時都在喔", "我有在聽", "你不是想太多"):
            self.assertIn("overcatch", self.kinds(text), text)
        for text in ("我都在家耍廢", "我一直在想那部劇", "我在捷運上"):
            self.assertNotIn("overcatch", self.kinds(text), text)

    def test_recap_needs_three_earlier_things(self):
        earlier = ["今天捷運擠到爆", "簡報老闆說很好", "同事把工作丟給我", "房東要漲房租", "上一句"]
        self.assertIn("recap", self.kinds("你今天從捷運、簡報、同事到房東一路撐", earlier=earlier))
        self.assertNotIn("recap", self.kinds("房東真的很煩欸", earlier=earlier))
        # 上一輪（earlier 最後一則）接著講是正常的，不算重講
        self.assertNotIn("recap", self.kinds("簡報跟同事", earlier=["簡報很好", "同事很煩"]))

    def test_self_repeat_skips_user_words(self):
        recent = ["好，去睡吧，手機放遠一點"]
        self.assertIn("self_repeat", self.kinds("那就手機放遠一點，晚安", recent=recent))
        self.assertNotIn("self_repeat", self.kinds("手機放遠一點啦", recent=recent, prompt="我手機放遠一點了"))

    def test_self_repeat_skips_his_topic_words(self):
        # 接同一個話題（他講過「捷運」）不算口頭禪；跟話題無關的叮嚀重複才算
        recent = ["擠完捷運一定很累吧，回家洗個熱水澡"]
        self.assertNotIn("self_repeat", self.kinds("擠完捷運還要值班喔", recent=recent, prompt="今天捷運好擠"))
        self.assertIn("self_repeat", self.kinds("那就先洗個熱水澡", recent=recent, prompt="今天捷運好擠"))

    def test_offer_only_counts_doing_things_for_him(self):
        # 陪伴句不算「提議幫忙」，幫他查／做才算
        for text in ("要不要我幫你查一下", "需要我幫你整理嗎", "有什麼需要再跟我說", "希望對你有幫助"):
            self.assertIn("offer", self.kinds(text), text)
        for text in ("要不要我陪你聊一下", "想聊再丟一句就好", "需要我陪你嗎"):
            self.assertNotIn("offer", self.kinds(text), text)

    def test_cn_terms_and_taiwan_words(self):
        self.assertIn("cn_terms", self.kinds("這個視頻質量很高"))
        self.assertNotIn("cn_terms", self.kinds("這部影片畫質很好"))

    def test_tally_numbers(self):
        table = xl_aitone.tally(["好", "我能理解你的感受。", "要不要我幫你查？"], prompts=["a", "b", "c"])
        self.assertEqual(table["whole"]["replies"], 3)
        self.assertEqual(table["kinds"]["empathy"]["replies"], 1)
        self.assertEqual(table["kinds"]["offer"]["replies"], 1)
        self.assertAlmostEqual(table["whole"]["short_rate"], round(1 / 3, 3))


LISTY = "可以這樣：\n1. 先睡飽\n2. 明天再想"


class Brain:
    def __init__(self, replies=("好喔",)):
        self.prompts = []
        self.replies = list(replies)

    def run(self, turn):
        self.prompts.append(turn["prompt"])
        text = self.replies[min(len(self.prompts), len(self.replies)) - 1]
        return {"ok": True, "text": text, "usage": {}}


def say(settings, texts, replies=("好喔",)):
    brain = Brain(replies)
    host = xl_host.Host(brain, owner_ids=[OWNER], settings={"ob_rotate_hour": "off", **settings})
    host.busy_delay = 0.01
    for index, text in enumerate(texts):
        host.receive({"channel": "discord", "chat": "c1", "sender": OWNER, "message_id": f"l2-{index}", "text": text})
        host.process_one()
    return [said(p) for p in brain.prompts]


class NoPerTurnNote(unittest.TestCase):
    def test_hit_reply_adds_nothing_to_the_next_turn(self):
        """說話提醒（每輪的「不要…」）刪掉；上一則再怎麼條列，下一輪也只有他的話。"""
        self.assertEqual(say({}, ["我今天看了電影", "嗯"], replies=(LISTY,)), ["我今天看了電影", "嗯"])
        for name in ("turn_note", "NOTE_HEAD", "REACT"):
            self.assertFalse(hasattr(xl_aitone, name), name)
        self.assertNotIn("ob_style_note", xl_host.SETTINGS)


if __name__ == "__main__":
    unittest.main()

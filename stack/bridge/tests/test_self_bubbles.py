"""夥伴自己決定閒聊要不要分泡泡、分幾則（空行＝新泡泡）。"""
import asyncio
import json
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app  # noqa: E402
import line_deliver  # noqa: E402
import line_text  # noqa: E402
import test_deliver as TD  # noqa: E402
import xl_base as webui_module  # noqa: E402
from mood_fixtures import memdb  # noqa: E402
from xl_base import Suggested  # noqa: E402


SELF = "欸真的假的\n\n你也太扯了吧\n\n那你現在還好嗎？"


class SelfSplit(unittest.TestCase):
    def test_settings(self):
        self.assertEqual(line_deliver.SETTINGS["chat_split_mode"][1:], (("self", "sentence"), "self"))
        self.assertEqual(line_deliver.SETTINGS["chat_parts"][1:], (("2", "3", "4", "5"), "5"))
        self.assertNotIn("chat_split_examples", line_deliver.SETTINGS)  # 範例庫跟舊聊天一起刪了
        state = line_deliver.panel_state(memdb(), "u")
        self.assertEqual(state["chat_split_mode"], "self")

    def test_split_on_blank_lines_without_changing_text(self):
        self.assertEqual(line_deliver.self_bubbles(SELF, 5), ["欸真的假的", "你也太扯了吧", "那你現在還好嗎？"])
        self.assertEqual(line_deliver.self_bubbles("嗯嗯\n \n好喔", 5), ["嗯嗯", "好喔"])  # 空白的空行也算
        self.assertEqual(line_deliver.self_bubbles("好\n\n\n\n喔", 5), ["好", "喔"])

    def test_single_line_breaks_stay_in_one_bubble(self):
        text = "第一行\n第二行"
        self.assertEqual(line_deliver.self_bubbles(text, 5), [text])
        self.assertEqual(line_deliver.self_bubbles("好喔", 5), ["好喔"])

    def test_cap_joins_overflow_onto_last(self):
        text = "一\n\n二\n\n三\n\n四"
        self.assertEqual(line_deliver.self_bubbles(text, 2), ["一", "二\n三\n四"])
        self.assertEqual(line_deliver.self_bubbles(text, 3), ["一", "二", "三\n四"])
        self.assertEqual(line_deliver.self_bubbles(text, 1), [text])
        self.assertEqual(len(line_deliver.self_bubbles("\n\n".join("abcdefg"), 9)), 5)  # LINE 一次最多 5 則

    def test_punctuation_only_piece_glues_back(self):
        self.assertEqual(line_deliver.self_bubbles("好啦\n\n。。。\n\n😂", 5), ["好啦。。。", "😂"])

    def test_not_split(self):
        for text in ("看這個\n\nhttps://example.com", "這樣寫：\n\n```\nprint(1)\n```", "收 1450 元 [1]\n\n外資買超"):
            self.assertEqual(line_deliver.self_bubbles(text, 5), [text])
            self.assertFalse(line_deliver.has_breaks(text))


class DeliverSelf(TD.DbCase):
    def texts(self):
        body = json.loads(self.bodies[-1][1])
        return body, [m["text"] for m in body["messages"] if m["type"] == "text"]

    async def send(self, answer, event="s1"):
        job = TD.add_job(self.db, event, "今天好累喔")
        async with self.client(200) as http:
            await app.deliver(self.db, http, self.channel, job, answer, "t", False, "done")
        return self.texts()

    async def test_blank_lines_become_bubbles(self):
        answer = Suggested(SELF)
        answer.bubbles = True
        answer.suggestions = ("好",)
        body, texts = await self.send(answer)
        self.assertEqual(texts, ["欸真的假的", "你也太扯了吧", "那你現在還好嗎？"])
        self.assertIn("quickReply", body["messages"][-1])  # 按鈕在最後一則

    async def test_no_blank_line_is_one_message(self):
        answer = Suggested("欸你今天也太晚睡了吧。明天不是還要早起？快去睡啦。")
        answer.bubbles = True
        _, texts = await self.send(answer)
        self.assertEqual(len(texts), 1)

    async def test_cap_setting(self):
        line_deliver.set_option(self.db, "owner-1", "chat_parts", "2")
        answer = Suggested(SELF)
        answer.bubbles = True
        _, texts = await self.send(answer)
        self.assertEqual(texts, ["欸真的假的", "你也太扯了吧\n那你現在還好嗎？"])

    async def test_voice_and_charts_fit_in_five(self):
        answer = Suggested("一\n\n二\n\n三\n\n四\n\n五")
        answer.bubbles = True
        answer.voice = ("https://x/a.m4a", 1000)
        answer.charts = ("https://x/1.png", "https://x/2.png")
        body, texts = await self.send(answer)
        self.assertLessEqual(len(body["messages"]), 5)
        self.assertEqual(texts, ["一", "二\n三\n四\n五"])  # 語音 1＋圖 2，文字剩 2 則；放不下的接回最後一則
        self.assertEqual(len([m for m in body["messages"] if m["type"] == "image"]), 2)
        self.assertEqual(len([m for m in body["messages"] if m["type"] == "audio"]), 1)

    async def test_sentence_mode_keeps_old_split(self):
        line_deliver.set_option(self.db, "owner-1", "chat_split_mode", "sentence")
        text = "欸你今天也太晚睡了吧。明天不是還要早起？我先跟你說，我不會叫你起床的喔～快去睡啦。"
        answer = Suggested(text)
        answer.bubbles = True
        _, texts = await self.send(answer)
        self.assertEqual(texts, line_deliver.chat_bubbles(text, 5))
        self.assertEqual("".join(texts), text)


class BlankLinesSurvive(unittest.TestCase):
    """空行一路留到 deliver：送出前的整理都不能吃掉她留的空行。"""

    def test_guards_keep_blank_lines(self):
        self.assertEqual(webui_module.send_guards(SELF), SELF)
        self.assertEqual(line_text.for_line(SELF), SELF)


if __name__ == "__main__":
    unittest.main()

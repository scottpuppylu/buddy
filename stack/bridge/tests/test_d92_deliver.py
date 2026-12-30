"""通知模板輪換、主動訊息帶最近生活、短訊息連發合併、閒聊拆泡泡。不連模型、不推播。"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_context  # noqa: E402
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_phrases  # noqa: E402
import line_reachout  # noqa: E402
import test_deliver as TD  # noqa: E402
from web_boost import TAIPEI  # noqa: E402
from xl_base import Suggested  # noqa: E402

NOW = datetime(2026, 11, 21, 15, 0, tzinfo=TAIPEI)


def memdb():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_inner.init(db)
    return db


class Phrases(unittest.TestCase):
    def test_rotation_starts_with_original_and_keeps_numbers(self):
        db = memdb()
        first = line_phrases.phrase(db, "u", "reminder", text="倒垃圾", note="")
        self.assertEqual(first, "⏰ 提醒你：倒垃圾")
        seen = {first}
        for _ in range(len(line_phrases.TEMPLATES["reminder"]) - 1):
            seen.add(line_phrases.phrase(db, "u", "reminder", text="倒垃圾", note=""))
        self.assertEqual(len(seen), len(line_phrases.TEMPLATES["reminder"]))  # 每組都輪到
        self.assertEqual(line_phrases.phrase(db, "u", "reminder", text="倒垃圾", note=""), first)  # 繞回第一組
        price = line_phrases.phrase(db, "u", "price", label="台積電", verb="漲到", target="1400", price="1450.5",
                                    currency="TWD", when="11/21 13:30")
        for value in ("台積電", "漲到", "1400", "1450.5", "TWD", "11/21 13:30", "到價通知"):
            self.assertIn(value, price)

    def test_every_template_uses_every_value(self):
        for kind, options in line_phrases.TEMPLATES.items():
            fields = line_phrases.fields(options[0])
            for template in options:
                self.assertEqual(line_phrases.fields(template), fields, (kind, template))  # 數字一個都不能漏

    def test_switch_off_keeps_original(self):
        db = memdb()
        line_deliver.set_option(db, "u", "notice_vary", "off")
        for _ in range(3):
            self.assertEqual(line_phrases.phrase(db, "u", "reminder", text="吃藥", note=""), "⏰ 提醒你：吃藥")

    def test_broken_db_still_sends(self):
        class Broken:
            def execute(self, *a, **k):
                raise sqlite3.OperationalError("down")
        self.assertEqual(line_phrases.phrase(Broken(), "u", "reminder", text="吃藥", note=""), "⏰ 提醒你：吃藥")


class Burst(TD.WorkerCase):
    """短訊息連發合併（burst_merge／burst_wait）已刪；LINE 由擬人節奏（reply_pacing）等他講完。"""

    async def fake(self, db, http, webui, dsh, channel, job, title):
        self.seen.append(job["prompt"])
        return "收到"

    async def test_short_messages_answer_each_without_old_burst(self):
        self.assertNotIn("burst_merge", line_deliver.SETTINGS)
        self.assertNotIn("burst_wait", line_deliver.SETTINGS)
        self.assertFalse(hasattr(line_deliver, "should_burst"))
        app.process = self.fake
        TD.add_job(self.db, "b0", "欸")
        TD.add_job(self.db, "b1", "我跟你說")
        await self.run_worker(lambda: self.statuses().get("b1") == "done")
        self.assertEqual(self.seen, ["欸", "我跟你說"])

    def test_settings_on_panel(self):
        for name in ("chat_split", "chat_split_mode", "chat_parts", "notice_vary"):
            self.assertIn(f'"dlv_{name}"', app.line_control_page.PAGE if hasattr(app, "line_control_page")
                          else __import__("line_control_page").PAGE)
        for name in ("burst_merge", "burst_wait"):  # 刪掉的開關不留在設定頁
            self.assertNotIn(f'"dlv_{name}"', __import__("line_control_page").PAGE)


CHAT = "欸你今天也太晚睡了吧。明天不是還要早起？我先跟你說，我不會叫你起床的喔～快去睡啦。"


class Bubbles(unittest.TestCase):
    def test_split_on_sentence_boundaries_without_changing_text(self):
        parts = line_deliver.chat_bubbles(CHAT, 3)
        self.assertEqual(len(parts), 2)  # 短的只拆兩則
        self.assertEqual("".join(parts), CHAT)
        long = CHAT + "你上次熬夜隔天整個人都壞掉，還跟我說再也不要了。結果咧？今天又來了，我真的會念你喔。"
        parts = line_deliver.chat_bubbles(long, 3)
        self.assertEqual(len(parts), 3)
        self.assertEqual("".join(parts), long)
        self.assertTrue(all(p[-1] in "。！？～" for p in parts))
        self.assertEqual(len(line_deliver.chat_bubbles(long, 2)), 2)

    def test_not_split(self):
        for text in ("好喔", "哈哈真的假的！你也太扯了吧，我笑到不行。",
                     "台積電今天收 1450 元 [1]。外資買超。法人看好後市。",
                     "你看這個 https://example.com 很好笑。真的超好笑！我笑翻。",
                     "這樣寫：\n```\nprint(1)\n```\n就好了。你試試看。"):
            self.assertEqual(line_deliver.chat_bubbles(text, 3), [text])


class BubbleDeliver(TD.DbCase):
    """照句子切（sentence）的舊做法不變；她自己分（self，預設）見 test_self_bubbles。"""

    def setUp(self):
        super().setUp()
        line_deliver.set_option(self.db, "owner-1", "chat_split_mode", "sentence")
        line_deliver.set_option(self.db, "owner-1", "chat_parts", "3")  # 舊預設

    async def test_deliver_sends_bubbles_as_separate_messages(self):
        job = TD.add_job(self.db, "d1", "今天好累喔")
        answer = Suggested(CHAT)
        answer.bubbles = True
        async with self.client(200) as http:
            await app.deliver(self.db, http, self.channel, job, answer, "t", False, "done")
        body = json.loads(self.bodies[-1][1])
        texts = [m["text"] for m in body["messages"] if m["type"] == "text"]
        self.assertEqual(len(texts), 2)
        self.assertEqual("".join(texts), CHAT)

    async def test_plain_answer_stays_one_message(self):
        job = TD.add_job(self.db, "d2", "今天好累喔")
        async with self.client(200) as http:
            await app.deliver(self.db, http, self.channel, job, CHAT, "t", False, "done")
        body = json.loads(self.bodies[-1][1])
        self.assertEqual([m["text"] for m in body["messages"]], [CHAT])

    async def test_room_for_voice_and_charts(self):
        job = TD.add_job(self.db, "d3", "今天好累喔")
        answer = Suggested(CHAT + "你上次熬夜隔天整個人都壞掉，還跟我說再也不要了。結果咧？今天又來了，我真的會念你喔。")
        answer.bubbles = True
        answer.voice = ("https://x/a.m4a", 1000)
        answer.charts = ("https://x/1.png", "https://x/2.png")
        async with self.client(200) as http:
            await app.deliver(self.db, http, self.channel, job, answer, "t", False, "done")
        body = json.loads(self.bodies[-1][1])
        self.assertLessEqual(len(body["messages"]), 5)
        self.assertEqual(len([m for m in body["messages"] if m["type"] == "text"]), 1)  # 放不下就照舊一則


if __name__ == "__main__":
    unittest.main()

"""夥伴語音回覆：要念的文字、/語音 設定、音檔網址、LINE 訊息格式。不連 TTS 服務、不連 LINE。"""
import json
import sqlite3
import sys
import time
import unittest
from pathlib import Path

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
from tests import chat_stub  # noqa: E402
import line_menu  # noqa: E402
import line_voice  # noqa: E402
from xl_base import Suggested  # noqa: E402


class SpeakableTests(unittest.TestCase):
    def test_drops_links_sources_markdown_and_emoji(self):
        text = ("**台積電**今天收 1450 元 📈\n・漲了 2%\n來源：Yahoo Finance https://finance.yahoo.com/x\n[1] https://a.b")
        self.assertEqual(line_voice.speakable(text), "台積電今天收 1450 元，漲了 百分之2")  # % 念成百分之

    def test_prepare_for_tts_strips_markup_and_stage_actions(self):
        # 念之前先拿掉 Markdown、條列、舞台動作、引號；(AI) 這種原文括號留著
        text = ("## 今天\n- **晴天**（笑）\n1. 溫度 [28 度](https://x.y) 😎\n「記得帶傘」*眨眼*\n"
                "AI (AI) 也會說話\n來源：https://a.b")
        self.assertEqual(line_voice.prepare_for_tts(text), "今天 晴天 溫度 28 度 記得帶傘 AI (AI) 也會說話")
        self.assertEqual(line_voice.prepare_for_tts("溫度（約 30 度）"), "溫度（約 30 度）")
        self.assertEqual(line_voice.prepare_for_tts("（揮手）"), "")

    def test_long_answer_cut_at_sentence(self):
        text = "第一句很重要。" * 40
        spoken = line_voice.speakable(text)
        self.assertLessEqual(len(spoken), line_voice.SPEAK_CHARS)
        self.assertTrue(spoken.endswith("。"))


class SettingTests(unittest.TestCase):
    def test_modes(self):
        db = sqlite3.connect(":memory:")
        line_voice.init(db)
        self.assertEqual(line_voice.mode(db, "line", "u1"), "auto")  # 沒設過＝可以用，由她決定
        self.assertTrue(line_voice.is_command("/語音 開"))
        self.assertFalse(line_voice.is_command("語音好好聽"))
        self.assertIn("由她決定", line_voice.command(db, "line", "u1", "/語音 開"))
        self.assertEqual(line_voice.mode(db, "line", "u1"), "on")
        self.assertIn("現在是：可以用，由她決定", line_voice.command(db, "line", "u1", "/語音"))

    def test_file_lookup(self):
        self.assertIsNone(line_voice.file_for("../../secret"))


class SendTests(unittest.IsolatedAsyncioTestCase):
    async def test_voice_turn_offers_listen_button(self):
        class Engine:
            async def speak(self, text):
                return ("https://x/voice/b.m4a", 900)

        class Channel:
            name = "line"

        db = sqlite3.connect(":memory:")
        line_voice.init(db)
        old_turn, old_engine = app.process_turn, app.VOICE["engine"]

        async def fake_turn(*args):
            answer = Suggested("好喔～")
            answer.suggestions = ("那明天呢",)
            return answer
        app.process_turn, app.VOICE["engine"] = fake_turn, Engine()
        try:
            job = {"sender": "u1", "prompt": app.MEDIA_PREFIX + json.dumps({"id": "1", "type": "audio"})}
            line_voice.command(db, "line", "u1", "/語音 關")  # 關著：傳語音也只回文字
            self.assertFalse(app.voice_wanted(db, Channel(), job))
            self.assertFalse(getattr(await app.process(db, None, None, None, Channel(), job, "t"), "actions", ()))
            line_voice.command(db, "line", "u1", "/語音 自動")
            answer = await app.process(db, None, None, None, Channel(), job, "t")
            self.assertEqual(answer.suggestions, ("那明天呢",))
            tapped = line_menu.postback_prompt(answer.actions[0]["data"])
            self.assertTrue(tapped.startswith(line_menu.VOICE_COMMAND + " n-"))  # 按鈕帶這則的編號
            self.assertEqual(line_menu.voice_token(tapped), app.VOICE_PENDING["u1"]["id"])
            job = {"sender": "u1", "prompt": "你好"}  # 平常打字、語音設定是自動：不附
            self.assertFalse(getattr(await app.process(db, None, None, None, Channel(), job, "t"), "actions", ()))
            app.VOICE_PENDING.clear()
            second = await app.process(db, None, None, None, Channel(),
                                       {"sender": "u1", "prompt": app.MEDIA_PREFIX + json.dumps({"id": "2", "type": "audio"})}, "t")
            app.process_turn = old_turn
            old_tap = {"sender": "u1", "prompt": tapped}  # 前一則的按鈕不會播到這一則
            self.assertIn("換成新的", await app.process(db, None, None, None, Channel(), old_tap, "t"))
            tap = {"sender": "u1", "prompt": line_menu.postback_prompt(second.actions[0]["data"])}
            heard = await app.process(db, None, None, None, Channel(), tap, "t")
            self.assertEqual(heard.voice, ("https://x/voice/b.m4a", 900))
        finally:
            app.process_turn, app.VOICE["engine"] = old_turn, old_engine
            app.VOICE_PENDING.clear()

    async def test_listen_button_is_sent_first(self):
        chat_stub.install(self)
        sent = []

        def handler(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={})

        channel = app.Channel("line", "secret", "token", "owner-1", "pairing-1234567890")
        job = {"sender": "u1", "reply": "r", "received_at": time.time(), "sent_at": time.time()}
        action = line_menu.postback(app.VOICE_LABEL, line_menu.VOICE_COMMAND)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await app.send(http, channel, job, ["哈囉"], "t", suggestions=("🔄 重寫",), actions=(action,))
        items = sent[0]["messages"][-1]["quickReply"]["items"]
        self.assertEqual(items[0]["action"]["label"], app.VOICE_LABEL)
        self.assertEqual(items[1]["action"]["label"], "🔄 重寫")


if __name__ == "__main__":
    unittest.main()

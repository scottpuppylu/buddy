"""bridge 端接線。LINE 聽寫先 Fish 再本機、dsh-pet 收音 /pet/v1/asr、dsh-pet 對話框的圖、
LINE 回話帶「他在電腦上做什麼」、查看餘額加 Fish、設定頁語音用量、圖片只加在送出的那一則。
不連 Fish、不連模型、不連 dsh-pet。"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_fish  # noqa: E402
import line_inner  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_pet_worker as W  # noqa: E402
import line_reachout  # noqa: E402
import line_web_panel as panel  # noqa: E402
import xl_base  # noqa: E402

from fastapi import HTTPException  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class FakeFish:
    def __init__(self, heard="你好", ready=True, credit=4.5):
        self.heard, self.ready_flag, self.credit_value = heard, ready, credit
        self.calls = []

    def ready(self):
        return self.ready_flag

    async def asr(self, audio, **kw):
        self.calls.append((audio, kw))
        return {"text": self.heard, "tags": [], "seconds": 1.0} if self.heard else None

    async def credit(self):
        return self.credit_value


def multipart_request(token, body, ctype):
    from starlette.requests import Request

    headers = [(b"content-type", ctype.encode())] + (
        [(b"authorization", ("Bearer " + token).encode())] if token else [])

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request({"type": "http", "method": "POST", "path": "/pet/v1/asr", "headers": headers, "query_string": b"",
                    "server": ("127.0.0.1", 18791), "scheme": "http", "root_path": ""}, receive)


class PetAsrTests(unittest.TestCase):
    def setUp(self):
        self.fish = FakeFish()
        patches = [mock.patch.dict(app.PET, {"runtime": SimpleNamespace(chat_token="right"), "chats": set()}),
                   mock.patch.dict(app.FISH, {"client": self.fish, "plan": lambda: {"asr_on": "on"}})]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.body, self.ctype = line_fish.multipart((), (("file", "a.webm", "audio/webm", b"voice-bytes"),))

    def test_needs_token(self):
        for token in ("", "wrong"):
            with self.assertRaises(HTTPException) as caught:
                run(app.pet_asr(multipart_request(token, self.body, self.ctype)))
            self.assertEqual(caught.exception.status_code, 401)
        self.assertEqual(self.fish.calls, [])

    def test_transcribes_with_fish(self):
        out = run(app.pet_asr(multipart_request("right", self.body, self.ctype)))
        self.assertEqual(out, {"text": "你好"})
        audio, kw = self.fish.calls[0]
        self.assertEqual(audio, b"voice-bytes")
        self.assertEqual((kw["filename"], kw["mime"], kw["purpose"]), ("a.webm", "audio/webm", "pet"))

    def test_errors(self):
        empty, ctype = line_fish.multipart((("x", "y"),), ())
        with self.assertRaises(HTTPException) as caught:
            run(app.pet_asr(multipart_request("right", empty, ctype)))
        self.assertEqual(caught.exception.status_code, 400)
        self.fish.ready_flag = False
        with self.assertRaises(HTTPException) as caught:
            run(app.pet_asr(multipart_request("right", self.body, self.ctype)))
        self.assertEqual(caught.exception.status_code, 503)
        self.fish.ready_flag, self.fish.heard = True, ""
        with self.assertRaises(HTTPException) as caught:
            run(app.pet_asr(multipart_request("right", self.body, self.ctype)))
        self.assertEqual(caught.exception.status_code, 502)
        with mock.patch.dict(app.FISH, {"plan": lambda: {"asr_on": "off"}}):
            with self.assertRaises(HTTPException) as caught:
                run(app.pet_asr(multipart_request("right", self.body, self.ctype)))
        self.assertEqual(caught.exception.status_code, 503)


class TranscribeTests(unittest.TestCase):
    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".m4a")
        os.write(handle, b"m4a-bytes")
        os.close(handle)
        self.addCleanup(os.remove, self.path)

    def test_fish_first(self):
        fish = FakeFish(heard="Fish 聽寫")
        with mock.patch.dict(app.FISH, {"client": fish, "plan": lambda: {"asr_on": "on"}}):
            self.assertEqual(run(app.transcribe(None, self.path, "audio/m4a")), "Fish 聽寫")
        self.assertEqual(fish.calls[0][1]["purpose"], "line")
        self.assertEqual(fish.calls[0][1]["model"], line_fish.ASR_MODELS[0])


def owner_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
    db.execute("INSERT INTO owners VALUES ('line', 'owner')")
    line_inner.init(db)
    line_fish.init(db)
    return db


class VoicePlanTests(unittest.TestCase):
    def test_defaults_and_daily_limit(self):
        db = owner_db()
        with mock.patch.object(app, "line_owner", lambda db, channel: "owner"):
            plan = app.voice_plan(db, SimpleNamespace(name="line"))
            self.assertEqual((plan["model"], plan["voice"], plan["allowed"]),
                             ("s2.1-pro", line_fish.VOICE_ID, True))
            P.set_option(db, "owner", "voice_daily", "50")
            P.set_option(db, "owner", "tts_model", "drama-3")
            for _ in range(49):
                line_fish.record(db, "tts", "s2.1-pro", 5, "line")
            self.assertTrue(app.voice_plan(db, SimpleNamespace(name="line"))["allowed"])
            line_fish.record(db, "tts", "s2.1-pro", 5, "pet")  # LINE 和桌寵合計
            plan = app.voice_plan(db, SimpleNamespace(name="line"))
        self.assertFalse(plan["allowed"])
        self.assertEqual(plan["model"], "drama-3")


class PetImagesTests(unittest.TestCase):
    def test_last_images(self):
        body = {"messages": [
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}]},
            {"role": "assistant", "content": "好"},
            {"role": "user", "content": [{"type": "text", "text": "看這個"},
                                         {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,BBB"}},
                                         {"type": "image_url", "image_url": "https://x.test/a.png"},
                                         {"type": "image_url", "image_url": {"url": "file:///C:/secret.png"}}]}]}
        # 只收 data:image/，外部網址和 file:// 都不收
        self.assertEqual(app.pet_last_images(body), ["data:image/jpeg;base64,BBB"])
        self.assertEqual(app.pet_last_images({"messages": [{"role": "user", "content": "嗨"}]}), [])
        self.assertEqual(app.pet_last_images(None), [])

    def test_image_only_message_reaches_buddy(self):
        from test_pet_app import bearer

        rt = SimpleNamespace(chat_token="right", reply=mock.AsyncMock(return_value="好可愛"))
        body = {"messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}]}]}
        with mock.patch.dict(app.PET, {"runtime": rt, "chats": set()}):
            out = run(app.pet_completions(bearer("/pet/v1/chat/completions", "right", body)))
        self.assertEqual(out["choices"][0]["message"]["content"], "好可愛")
        args, kwargs = rt.reply.await_args
        self.assertEqual(args[0], "（他傳了一張圖給你）")
        self.assertEqual(kwargs["images"], ["data:image/png;base64,AAA"])

    def test_images_never_trigger_murmur(self):
        rt = SimpleNamespace(reply=mock.AsyncMock(return_value="嗯"), murmur=mock.AsyncMock(return_value="zz"))
        key = next(iter(app.PET_AUTO))
        with mock.patch.dict(app.PET, {"runtime": rt, "chats": set()}):
            run(app.pet_answer(rt, key + "x", ["data:image/png;base64,AAA"]))
        rt.murmur.assert_not_awaited()
        rt.reply.assert_awaited_once()


class WithImagesTests(unittest.TestCase):
    def test_openai_parts(self):
        parts = xl_base.with_images("看圖", ["data:image/png;base64,AAA", "", None])
        self.assertEqual(parts, [{"type": "text", "text": "看圖"},
                                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}])


class PetRuntimeImageTests(unittest.TestCase):
    def runtime(self, answer):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_inner.init(db)
        client = SimpleNamespace(status={"version": None})
        return W.PetRuntime(db, lambda: "owner", client=client, probe=lambda titles: None, write=None,
                            answer=answer, usage=lambda: {}, starter=lambda: None, opener=lambda: True,
                            clock=lambda: 1_800_000_000.0)

    def test_reply_passes_images_and_note(self):
        seen = []

        async def answer(sender, text, cfg, line, images=(), sent=False):
            seen.append({"line": line, "images": images})
            return "嗯"

        rt = self.runtime(answer)
        self.assertEqual(run(rt.reply("看", images=("data:image/png;base64,A",), note="附了截圖")), "嗯")
        self.assertEqual(seen[0]["images"], ["data:image/png;base64,A"])
        self.assertIn("附了截圖", seen[0]["line"])

    def test_reply_without_images_keeps_old_signature(self):
        async def answer(sender, text, cfg, line):  # 舊的 answer 不收 images
            return "好"

        self.assertEqual(run(self.runtime(answer).reply("嗨")), "好")

    def test_desk_line_is_safe(self):
        rt = self.runtime(None)
        self.assertEqual(rt.desk_line({}), "")
        rt.desk = SimpleNamespace(activity_text=lambda cfg: 1 / 0)
        self.assertEqual(rt.desk_line({}), "")
        rt.desk = SimpleNamespace(activity_text=lambda cfg: "（本機讀字）螢幕1：code.exe")
        self.assertEqual(rt.desk_line({}), "（本機讀字）螢幕1：code.exe")


class BalanceAndPanelTests(unittest.TestCase):
    def test_balance_adds_fish(self):
        db = owner_db()
        line_fish.record(db, "tts", "s2.1-pro", 1000, "line")
        web = SimpleNamespace(booster=SimpleNamespace(http=None), context=None)
        with mock.patch.dict(app.FISH, {"client": FakeFish(credit=4.5)}), \
                mock.patch.object(app.line_care, "deepseek_balance", mock.AsyncMock(return_value="12.3 CNY")):
            rt = app.pet_runtime(db, web, SimpleNamespace(name="line"))
            text = run(rt.tools["balance"]("owner"))
        self.assertIn("DeepSeek 餘額：12.3 CNY", text)
        self.assertIn("Fish 餘額：US$4.50", text)
        self.assertIn("語音 1 次", text)

    def test_voice_state(self):
        db = owner_db()
        line_fish.record(db, "asr", "transcribe-1-pro", 60, "pet")
        desk = SimpleNamespace(stats=lambda: {"shots": 3, "reads": 7, "hotkey": "Ctrl+Shift+P"})
        with mock.patch.dict(os.environ, {"FISH_AUDIO_KEY": "k"}):
            state = panel.voice_state(db, {"desk": lambda: desk})
        self.assertEqual((state["shots"], state["reads"], state["hotkey"], state["today_asr"]),
                         (3, 7, "Ctrl+Shift+P", 1))
        self.assertTrue(state["key"])
        self.assertTrue(state["desk"])
        with mock.patch.dict(os.environ, {"FISH_AUDIO_KEY": ""}):
            state = panel.voice_state(db, {"desk": lambda: None})
        self.assertFalse(state["key"])
        self.assertFalse(state["desk"])


if __name__ == "__main__":
    unittest.main()

"""雜項的修正。

不連網路、不呼叫模型、不碰 runtime 資料庫；暫存檔都在系統暫存區，做完就刪。
"""
import asyncio
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for folder in (BRIDGE, TESTS):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import httpx  # noqa: E402

import test_dsh_service as TD  # noqa: E402  # (裝好 deepseek_harness 假模組、指到暫存設定)
import deep_dsh  # noqa: E402
import dsh  # noqa: E402
import dsh_service  # noqa: E402
import line_reachout as R  # noqa: E402
import line_voice  # noqa: E402
import web_boost  # noqa: E402
from web_boost import TAIPEI  # noqa: E402


NOW = datetime(2026, 11, 16, 15, 0, tzinfo=TAIPEI)
ALWAYS = type("Always", (), {"random": lambda self: 0.0})()


class SpeakableTests(unittest.TestCase):
    def test_pictographs_are_not_read(self):
        spoken = line_voice.speakable("⏰ 提醒你⭐吃藥⌛ ⬆")
        self.assertEqual(spoken, "提醒你吃藥")


# ---------- 主動訊息 ----------
def memdb():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE jobs (channel TEXT, event_id TEXT, sender TEXT, prompt TEXT, reply TEXT, "
               "sent_at REAL, received_at REAL, status TEXT)")
    db.execute("CREATE TABLE chats (channel TEXT, sender TEXT, chat_id TEXT, PRIMARY KEY(channel, sender))")
    db.execute("CREATE TABLE model_preferences (channel TEXT, sender TEXT, model TEXT)")
    db.execute("CREATE TABLE push_usage (month TEXT PRIMARY KEY, count INTEGER)")
    return db


class FakeWebUI:
    model = "deepseek-flash"
    context = None

    def __init__(self, reply, during=None):
        self.reply, self.during, self.recorded = reply, during, []

    def persona_text(self):
        return "你是小星。"

    async def call(self, method, path, **kwargs):
        if path.startswith("/api/v1/chats/"):
            return {"chat": {"history": {"currentId": None, "messages": {}}}}
        if path == "/api/chat/completions":
            if self.during:
                self.during()
            return {"choices": [{"message": {"content": self.reply}}]}
        raise AssertionError(path)

    async def record_exchange(self, chat_id, title, prompt, answer, *, model, save_chat):
        self.recorded.append(answer)
        return chat_id


class DshLimitTests(unittest.TestCase):
    LIMIT = {"ok": False, "sessionId": "s", "text": "這個工作工具呼叫超過 40 次，我先停下來了。做到一半的部分可能已經改了。",
             "finishReason": "limit", "error": "工具呼叫超過 40 次"}

    def test_client_keeps_partial_text_on_limit(self):
        async def go():
            transport = httpx.MockTransport(lambda request: httpx.Response(500, json=self.LIMIT))
            async with httpx.AsyncClient(transport=transport) as http:
                return await dsh.Dsh(http, "http://dsh.test", token="t").task("p", "line-1")
        result = asyncio.run(go())
        self.assertIn("先停下來了", result)
        self.assertTrue(result.partial)
        self.assertEqual(result.limit, "工具呼叫超過 40 次")

    def test_deep_researcher_still_hands_in_after_limit(self):
        calls = []
        partial = dsh.DshResult(self.LIMIT["text"])
        partial.finish_reason, partial.limit = "limit", self.LIMIT["error"]

        class Fake:
            async def task(self, prompt, session, **kwargs):
                calls.append(prompt)
                if len(calls) == 1:
                    return partial
                raise dsh.DshError("stop here")
        with mock.patch.object(deep_dsh, "client", lambda http: Fake()):
            with self.assertRaises(dsh.DshError):
                asyncio.run(deep_dsh.run(None, None, "m", "題目"))
        self.assertEqual(calls[1], deep_dsh.WRAP_UP)


class DshHandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dsh-robust-http-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_busy_409_leaves_no_orphan_attachments(self):
        import base64
        helper = TD.RemoteListenerTests("test_token_created_once_and_reused")
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        token = dsh_service.load_or_create_token(self.tmp / "t.txt")
        inbox = helper.ob.group_dir("main") / "inbox"
        files = [{"name": "a.txt", "data_b64": base64.b64encode(b"hello").decode()}]
        with mock.patch.object(dsh_service, "_pipe_token", return_value=token), \
                mock.patch.object(helper.runtime, "run", side_effect=dsh_service.BusyError("busy")):
            port = helper._serve(dsh_service.Handler)
            code, _ = helper._call(port, "POST", "/task", token=token,
                                   body={"prompt": "p", "session_id": "ob-1", "profile": "main", "files": files})
        self.assertEqual(code, 409)
        self.assertEqual([p for p in inbox.rglob("*") if p.is_file()], [])


# ---------- 搜尋抓頁 ----------
class FetchCapTests(unittest.TestCase):
    def test_page_body_is_read_with_a_cap(self):
        pulled = []
        chunk = b"<p>" + "台積電股價收在 1,050 元。".encode() * 4000 + b"</p>"

        async def body():
            for _ in range(200):
                pulled.append(len(chunk))
                yield chunk

        def handler(request):
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=body())

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                boost = web_boost.WebBoost(http, "http://search.test/search")
                with mock.patch.object(web_boost, "public_target", lambda url: True):
                    return await boost.fetch("https://news.example.com/a", web_boost.terms("台積電 股價"))

        text, _ = asyncio.run(go())
        self.assertIn("1,050", text)
        self.assertLess(sum(pulled), web_boost.MAX_PAGE_BYTES + 2 * len(chunk))  # 沒有整頁讀進記憶體


if __name__ == "__main__":
    unittest.main()

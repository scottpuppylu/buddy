"""快速道、深度研究背景執行、卡片／長答案暫存、DSH 模型擋選的測試。

執行（在 stack/bridge）：python -m unittest discover -s tests -p "test_line_lanes.py"

只用假物件、httpx.MockTransport 與暫存 SQLite；不連 LINE、不連 18791／18792／3000。
"""

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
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
from test_task_flow import FakeDB, FakeDsh, FakeWebUI  # noqa: E402

CHANNEL = app.Channel("line", "secret", "token", "owner-1", "pairing-1234567890")


def make_db():
    handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    handle.close()
    os.environ["DB_PATH"] = handle.name
    return app.open_db(), handle.name


def add_job(db, event_id, prompt, *, age=0.0, reply="tok", sender="owner-1"):
    now = time.time()
    with db:
        db.execute("INSERT INTO jobs (channel, event_id, sender, prompt, reply, sent_at, received_at, status) "
                   "VALUES ('line', ?, ?, ?, ?, ?, ?, 'queued')",
                   (event_id, sender, prompt, reply, now - age, now - age))
    return db.execute("SELECT * FROM jobs WHERE event_id=?", (event_id,)).fetchone()


def status(db, event_id):
    return db.execute("SELECT status FROM jobs WHERE event_id=?", (event_id,)).fetchone()["status"]


CARD = {"type": "flex", "altText": "選單", "contents": {
    "type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": [
        {"type": "text", "text": "小星選單"},
        {"type": "button", "action": {"type": "postback", "label": "選擇模型", "data": "x"}}]}}}


class FastLaneClassifyTest(unittest.TestCase):
    def test_card_and_toggle_commands_are_fast(self):
        for prompt in ("/menu", "/more", "/help", "/models", "/models claude 2", "/model gpt-5", "/model -",
                       "/memory", "/memory search 咖啡", "/deep", "/deep on", "/deep off", "/deep ask",
                       "/深查 開", "/dsh", "/dsh on", "/dsh off", "/dsh new", "/dsh reload", "/dsh-model x",
                       "/dsh-effort high", "/reasoning high m", "/new", "/task", "/result", "/pc"):
            self.assertTrue(app.is_fast(prompt), prompt)

    def test_generation_commands_stay_on_main_lane(self):
        for prompt in ("/dsh 幫我整理桌面", "/deep 台灣電動車補助", "今天天氣如何", "深入研究 電動車補助",
                       "/unknown https://github.com/a/b", app.MEDIA_PREFIX + '{"id": "1"}', "/menu 你好", None, ""):
            self.assertFalse(app.is_fast(prompt), prompt)


class FastLaneWorkerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        chat_stub.install(self)
        self.db, self.path = make_db()
        self.requests, self.accept = [], 200
        self.original = app.process

    def tearDown(self):
        app.process = self.original
        self.db.close()
        os.unlink(self.path)

    def http(self):
        def handler(request):
            self.requests.append((request.url.path, json.loads(request.content or b"{}")))
            return httpx.Response(self.accept, json={})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def run_workers(self, done, timeout=5.0):
        async with self.http() as http:
            tasks = [asyncio.create_task(app.worker(self.db, http, {"line": CHANNEL}, None, None)),
                     asyncio.create_task(app.worker(self.db, http, {"line": CHANNEL}, None, None, controls=True))]
            deadline = time.time() + timeout
            while time.time() < deadline and not done():
                await asyncio.sleep(0.02)
            for task in tasks:
                task.cancel()
            for task in tasks:
                with self.assertRaises(asyncio.CancelledError):
                    await task

    async def test_menu_answers_while_long_generation_runs(self):
        release = asyncio.Event()

        async def fake_process(db, http, webui, dsh, channel, job, title):
            if job["prompt"] == "/menu":
                return CARD
            await release.wait()
            return "長答案"

        app.process = fake_process
        add_job(self.db, "long", "幫我寫一份很長的報告")
        add_job(self.db, "menu", "/menu")
        await self.run_workers(lambda: status(self.db, "menu") == "done", timeout=2)
        self.assertEqual(status(self.db, "menu"), "done")
        self.assertEqual(status(self.db, "long"), "running")  # still generating; /menu did not wait
        replies = [body for path, body in self.requests if path.endswith("/reply")]
        self.assertEqual(replies[0]["messages"][0]["altText"], "選單")
        release.set()

    async def test_unsent_card_is_held_not_lost(self):
        async def card(*args):
            return CARD

        app.process = card
        self.accept = 400
        add_job(self.db, "old", "/menu")
        await self.run_workers(lambda: status(self.db, "old") not in ("queued", "running"))
        self.assertEqual(status(self.db, "old"), "held")
        self.assertIn("選單", app.take_held(self.db, "line", "owner-1"))

    def test_queue_full_still_accepts_fast_commands(self):
        now = time.time()
        for index in range(10):
            add_job(self.db, f"busy{index}", f"問題 {index}")

        def event(event_id, text):
            return (event_id, "owner-1", text, "tok", now * 1000)

        app.enqueue(self.db, CHANNEL, [event("menu-1", "/menu")], now)
        self.assertEqual(status(self.db, "menu-1"), "queued")
        with self.assertRaises(app.HTTPException):
            app.enqueue(self.db, CHANNEL, [event("chat-1", "再一題")], now)


class HeldAnswerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        chat_stub.install(self)
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def test_answers_are_kept_separately_and_overflow_waits(self):
        app.hold_answer(self.db, "line", "u", "甲" * 3000)
        app.hold_answer(self.db, "line", "u", "乙" * 3000)
        self.assertEqual(self.db.execute("SELECT count(*) FROM held_parts").fetchone()[0], 2)
        self.assertEqual(app.take_held(self.db, "line", "u", budget=4000), "甲" * 3000)
        self.assertTrue(app.has_held(self.db, "line", "u"))
        self.assertEqual(app.take_held(self.db, "line", "u", budget=4000), "乙" * 3000)
        self.assertIsNone(app.take_held(self.db, "line", "u"))

    def test_front_goes_first(self):
        app.hold_answer(self.db, "line", "u", "後來的答案")
        app.hold_answer(self.db, "line", "u", "上一個答案的後半段", front=True)
        self.assertTrue(app.take_held(self.db, "line", "u").startswith("上一個答案的後半段"))

    def test_legacy_held_answers_are_migrated(self):
        self.db.close()
        os.unlink(self.path)
        handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        handle.close()
        self.path = handle.name
        legacy = sqlite3.connect(self.path)
        legacy.execute("CREATE TABLE held_answers (channel TEXT NOT NULL, sender TEXT NOT NULL, "
                       "text TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(channel, sender))")
        legacy.execute("INSERT INTO held_answers VALUES ('line', 'u', '舊的暫存答案', ?)", (time.time(),))
        legacy.execute("CREATE TABLE line_pc_access (sender TEXT PRIMARY KEY, changed_at REAL NOT NULL, "
                       "enabled INTEGER NOT NULL)")
        legacy.commit()
        legacy.close()
        os.environ["DB_PATH"] = self.path
        self.db = app.open_db()
        self.assertEqual(app.take_held(self.db, "line", "u"), "舊的暫存答案")
        self.assertFalse(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='held_answers'").fetchone())
        self.assertFalse(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='line_pc_access'").fetchone())

    async def test_long_answer_remainder_is_delivered_on_next_result(self):
        long_text = "\n\n".join(f"第 {i} 段：" + "內容" * 1500 for i in range(10))  # ~30k chars: > 4 bubbles, > 1 reply
        requests = []

        def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={})

        job = add_job(self.db, "big", "長問題")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            result = await app.deliver(self.db, http, CHANNEL, job, long_text, "t", False, "done")
            self.assertEqual(result, "done")
            messages = requests[0]["messages"]
            self.assertLessEqual(len(messages), app.LINE_PARTS)
            self.assertTrue(messages[-1]["text"].endswith(app.MORE_NOTE))
            self.assertEqual(messages[-1]["quickReply"]["items"][0]["action"]["label"], "看結果")
            self.assertNotIn("Open WebUI", messages[-1]["text"])
            self.assertTrue(app.has_held(self.db, "line", "owner-1"))
            sent = "".join(m["text"].removesuffix(app.MORE_NOTE) for m in messages)
            # 後續用「看結果」取回，直到取完為止，內容不遺失。
            for round_ in range(5):
                if not app.has_held(self.db, "line", "owner-1"):
                    break
                result_job = add_job(self.db, f"r{round_}", line_menu.RESULT_COMMAND)
                held = await app.process(self.db, http, None, None, CHANNEL, result_job, "t")
                await app.deliver(self.db, http, CHANNEL, result_job, held, "t", False, "done")
                sent += "".join(m["text"].removesuffix(app.MORE_NOTE) for m in requests[-1]["messages"])
        self.assertFalse(app.has_held(self.db, "line", "owner-1"))
        self.assertEqual("".join(sent.split()), "".join(long_text.split()))

    def test_message_parts_cut_note_only_with_a_title(self):
        long_text = "內容" * 20000
        note = "後面先省略"
        self.assertFalse(note in app.message_parts(long_text, 4900, None, "utf16")[-1])
        last = app.message_parts(long_text, 4900, "對話", "utf16")[-1]
        self.assertTrue(note in last and "Open WebUI" not in last)

    def test_card_text_renders_flex(self):
        text = app.card_text(CARD)
        self.assertIn("小星選單", text)
        self.assertIn("選擇模型", text)


class DeepBackgroundTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db, self.path = make_db()
        app.set_research(self.db, "line", "owner-1", "on")
        self.original = app.answer_research
        self.release = asyncio.Event()

        async def fake_research(webui, model, question, *args):
            await self.release.wait()
            return app.DeepAnswer("研究報告：" + question)

        app.answer_research = fake_research

    async def asyncTearDown(self):
        task = app.DEEP_JOB["task"]
        if task and not task.done():
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        app.DEEP_JOB["task"] = None
        app.answer_research = self.original
        self.db.close()
        os.unlink(self.path)

    async def test_deep_runs_outside_worker_and_is_bounded(self):
        webui = FakeWebUI()
        first = await asyncio.wait_for(app.process(
            self.db, None, webui, None, CHANNEL, add_job(self.db, "d1", "/deep 電動車補助"), "t"), 1)
        self.assertIsInstance(first, dict)
        self.assertIn("深度研究開始了", first["text"])
        self.assertTrue(app.deep_running())
        second = await app.process(self.db, None, webui, None, CHANNEL,
                                   add_job(self.db, "d2", "/deep 另一題"), "t")
        self.assertEqual(second, app.DEEP_BUSY)
        result_job = add_job(self.db, "r", line_menu.RESULT_COMMAND)
        waiting = await app.process(self.db, None, webui, None, CHANNEL, result_job, "t")
        self.assertIn("還在查", waiting["text"])
        self.assertEqual(waiting["pinnedQuickReply"]["action"]["label"], "看結果")
        self.release.set()
        await app.DEEP_JOB["task"]
        self.assertEqual(app.take_held(self.db, "line", "owner-1"), "研究報告：電動車補助")


class DshModelPickerTest(unittest.IsolatedAsyncioTestCase):
    class Catalog(FakeDsh):  # 模型清單照 DSH 目錄，Open WebUI 的 dsh.* pipe 不會在裡面
        async def config(self):
            return {"ready": True, "models": [{"id": "deepseek-flash", "name": "DeepSeek"},
                                              {"id": "claude-x", "name": "Claude"}]}

    def setUp(self):
        line_menu.reset_pending()
        self.db, self.webui = FakeDB(), FakeWebUI()

    async def run_process(self, prompt):
        now = time.time()
        job = {"sender": "u1", "prompt": prompt, "sent_at": now, "received_at": now, "reply": "r"}
        return await app.process(self.db, None, self.webui, self.Catalog(), CHANNEL, job, "t")

    async def test_model_commands_draw_the_brain_card(self):
        """/model、/models、/reasoning 都是「她的大腦」卡；不認得的模型不換、說原因；舊的偏好表不寫。"""
        for prompt, expect in (("/models", "思考程度高"), ("/model dsh.pipe", "不在可以選的模型裡"),
                               ("/model claude-haiku-5-5", "背景開好就換過去"), ("/model -", "背景開好就換過去"),
                               ("/reasoning medium", "背景開好就換過去"), ("/reasoning high claude-haiku-5-5", "背景開好就換過去")):
            answer = await self.run_process(prompt)
            self.assertIn("她的大腦", answer["altText"], prompt)
            self.assertIn(expect, json.dumps(answer, ensure_ascii=False), prompt)
        self.assertEqual(self.db.models, {})

    async def test_dsh_model_changes_the_same_brain(self):
        answer = json.dumps(await self.run_process("/dsh-model claude-sonnet-5-6"), ensure_ascii=False)
        self.assertIn("她的大腦：Claude Sonnet 5.6", answer)
        self.assertNotIn("工作模式：Claude", answer)


if __name__ == "__main__":
    unittest.main()

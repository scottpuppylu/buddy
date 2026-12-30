"""先存後送、控制道、語音按鈕、分段貼上合併、長任務回報、after_answer 一次、主動訊息節流。"""
import asyncio
import os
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


def make_db():
    handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    handle.close()
    os.environ["DB_PATH"] = handle.name
    db = app.open_db()
    return db, handle.name


def add_job(db, event_id, prompt, *, age=0.0, reply="tok", sender="owner-1", status="queued"):
    now = time.time()
    with db:
        db.execute("INSERT INTO jobs (channel, event_id, sender, prompt, reply, sent_at, received_at, status) "
                   "VALUES ('line', ?, ?, ?, ?, ?, ?, ?)",
                   (event_id, sender, prompt, reply, now - age, now - age, status))
    return db.execute("SELECT rowid AS rid, * FROM jobs WHERE event_id=?", (event_id,)).fetchone()


def held_texts(db, sender="owner-1"):
    return [r[0] for r in db.execute("SELECT text FROM held_parts WHERE sender=? ORDER BY seq, id", (sender,))]


class DbCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        chat_stub.install(self)
        self.db, self.path = make_db()
        self.channel = app.Channel("line", "secret", "token", "owner-1", "pairing-1234567890")
        self.bodies = []

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def client(self, status=200):
        def handler(request):
            self.bodies.append((request.url.path, request.content.decode("utf-8", "replace")))
            return httpx.Response(status, json={})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class StoreThenSend(DbCase):
    """送失敗新舊答案都留著；下次成功一起送，送完才刪。"""

    async def test_503_keeps_old_and_new_then_next_success_sends_both(self):
        app.hold_answer(self.db, "line", "owner-1", "舊答案")
        job = add_job(self.db, "a1", "新問題")
        async with self.client(503) as http:
            with self.assertRaises(httpx.HTTPStatusError):
                await app.deliver(self.db, http, self.channel, job, "新答案", "t", False, "done")
        self.assertEqual(held_texts(self.db), ["舊答案", "新答案"])  # 順序不變、都還在
        self.assertTrue(app.has_held(self.db, "line", "owner-1"))
        job = add_job(self.db, "a2", "/result")
        answer = await app.process(self.db, None, None, None, self.channel, job, "t")
        async with self.client(200) as http:
            self.assertEqual(await app.deliver(self.db, http, self.channel, job, answer, "t", False, "done"), "done")
        sent = self.bodies[-1][1]
        self.assertIn("舊答案", sent)
        self.assertIn("新答案", sent)
        self.assertEqual(held_texts(self.db), [])  # 送成功才刪

    async def test_not_accepted_keeps_leftover_and_new(self):
        app.hold_answer(self.db, "line", "owner-1", "舊答案")
        job = add_job(self.db, "a3", "問題")
        async with self.client(400) as http:
            self.assertEqual(await app.deliver(self.db, http, self.channel, job, "新答案", "t", False, "done"), "held")
        self.assertEqual(held_texts(self.db), ["舊答案", "新答案"])

    async def test_result_send_failure_keeps_answer(self):
        app.hold_answer(self.db, "line", "owner-1", "等你來拿的答案")
        job = add_job(self.db, "r1", "/result")
        answer = await app.process(self.db, None, None, None, self.channel, job, "t")
        self.assertEqual(answer, "等你來拿的答案")
        async with self.client(500) as http:
            with self.assertRaises(httpx.HTTPStatusError):
                await app.deliver(self.db, http, self.channel, job, answer, "t", False, "done")
        self.assertEqual(held_texts(self.db), ["等你來拿的答案"])  # 只有一份，沒有重複存
        self.assertTrue(app.has_held(self.db, "line", "owner-1"))

    async def test_claimed_rows_not_handed_out_twice(self):
        app.hold_answer(self.db, "line", "owner-1", "一份")
        first = app.claim_held(self.db, "line", "owner-1")
        self.assertEqual(first, "一份")
        self.assertIsNone(app.claim_held(self.db, "line", "owner-1"))
        self.assertFalse(app.has_held(self.db, "line", "owner-1"))
        app.release_held(self.db, first.ids)
        self.assertEqual(app.take_held(self.db, "line", "owner-1"), "一份")

    async def test_stale_claim_is_free_again_and_restart_clears(self):
        app.hold_answer(self.db, "line", "owner-1", "卡住的")
        app.claim_held(self.db, "line", "owner-1")
        with self.db:
            self.db.execute("UPDATE held_parts SET claimed=?", (time.time() - app.CLAIM_STALE - 5,))
        self.assertTrue(app.has_held(self.db, "line", "owner-1"))

    async def test_worker_records_delivery_failed_but_answer_survives(self):
        async def quick(*args):
            return "做好的答案"

        add_job(self.db, "w1", "/ping")  # 快速道指令不走 interim
        original = app.process
        app.process = quick
        try:
            async with self.client(503) as http:
                task = asyncio.create_task(app.worker(self.db, http, {"line": self.channel}, None, None,
                                                      controls=app.is_fast("/ping")))
                for _ in range(100):
                    await asyncio.sleep(0.03)
                    if self.db.execute("SELECT status FROM jobs WHERE event_id='w1'").fetchone()["status"] \
                            not in ("queued", "running"):
                        break
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        finally:
            app.process = original
        self.assertEqual(self.db.execute("SELECT status FROM jobs WHERE event_id='w1'").fetchone()["status"],
                         "delivery_failed")
        self.assertEqual(held_texts(self.db), ["做好的答案"])


class ControlLane(DbCase):
    """控制指令在一般道滿時仍立即生效，也不吃一般訊息容量。"""

    def events(self, *prompts):
        now = time.time()
        return [(f"e{i}-{p}", "owner-1", p, "tok", now * 1000) for i, p in enumerate(prompts)]

    def test_control_goes_through_when_full(self):
        for i in range(10):
            add_job(self.db, f"busy{i}", f"一般問題{i}")
        with self.assertRaises(app.HTTPException) as caught:
            app.enqueue(self.db, self.channel, self.events(line_menu.MENU_PANEL, "再一題"), time.time())
        self.assertEqual(caught.exception.status_code, 503)
        prompts = [r[0] for r in self.db.execute("SELECT prompt FROM jobs WHERE event_id LIKE 'e%'")]
        self.assertEqual(prompts, [line_menu.MENU_PANEL])  # 控制指令進來了，一般的被擋

    def test_controls_do_not_eat_normal_capacity(self):
        for i in range(9):
            add_job(self.db, f"busy{i}", f"一般問題{i}")
        app.enqueue(self.db, self.channel,
                    self.events(line_menu.MENU_PANEL, line_menu.HELP_PANEL, "第十題"), time.time())
        prompts = {r[0] for r in self.db.execute("SELECT prompt FROM jobs WHERE event_id LIKE 'e%'")}
        self.assertEqual(prompts, {line_menu.MENU_PANEL, line_menu.HELP_PANEL, "第十題"})


class VoiceButton(unittest.IsolatedAsyncioTestCase):
    """舊回覆的語音按鈕不會播到新回覆；音檔過期會說明。（其餘在 test_line_voice）"""

    def tearDown(self):
        app.VOICE_PENDING.clear()

    async def test_bare_old_style_button_is_treated_as_replaced(self):
        async def made():
            return ("https://x/voice/a.m4a", 900)
        task = asyncio.create_task(made())
        await task
        app.VOICE_PENDING["u"] = {"task": task, "at": time.time(), "id": "n-0011aabb"}
        self.assertIn("換成新的", await app.fetch_voice(None, {"sender": "u", "prompt": line_menu.VOICE_COMMAND}))
        heard = await app.fetch_voice(None, {"sender": "u", "prompt": line_menu.voice_command("n-0011aabb")})
        self.assertEqual(heard.voice, ("https://x/voice/a.m4a", 900))

    async def test_expired_file_is_explained(self):
        import line_voice
        folder = tempfile.mkdtemp()
        old_dir = line_voice.out_dir
        line_voice.out_dir = lambda: folder
        token = "ab" * 16
        path = os.path.join(folder, token + ".m4a")
        try:
            with open(path, "wb") as sink:
                sink.write(b"x")
            old = time.time() - line_voice.KEEP - 10
            os.utime(path, (old, old))
            self.assertIsNone(line_voice.file_for(token))

            async def made():
                return (f"https://x/voice/{token}.m4a", 900)
            task = asyncio.create_task(made())
            await task
            app.VOICE_PENDING["u"] = {"task": task, "at": time.time(), "id": "n-00000001"}
            text = await app.fetch_voice(None, {"sender": "u", "prompt": line_menu.voice_command("n-00000001")})
            self.assertIn("過期", text)
        finally:
            line_voice.out_dir = old_dir
            os.unlink(path)
            os.rmdir(folder)

    def test_postback_whitelist(self):
        prefix = line_menu.POSTBACK_PREFIX
        self.assertIsNone(line_menu.postback_prompt(prefix + "/voice-get rm -rf"))
        self.assertTrue(app.is_fast("/voice-get n-12345678"))


import json  # noqa: E402

import line_care  # noqa: E402
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_reachout  # noqa: E402
import line_control_page  # noqa: E402
import line_web_panel  # noqa: E402
from unittest import mock  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

LONG = "這是一段很長的貼上內容。" * 80  # 960 字，超過預設 800 字門檻


class WorkerCase(DbCase):
    """跑真的 worker（假的 process），收集送出去的訊息。"""

    def setUp(self):
        super().setUp()
        self.saved = (app.process, line_deliver.paste_wait, line_inner.ask_flash)
        self.seen = []

    def tearDown(self):
        (app.process, line_deliver.paste_wait, line_inner.ask_flash) = self.saved
        line_deliver.STAGE.clear()
        super().tearDown()

    async def run_worker(self, until, webui=None, timeout=8):
        async with self.client(200) as http:
            task = asyncio.create_task(app.worker(self.db, http, {"line": self.channel}, webui, None))
            deadline = time.time() + timeout
            while time.time() < deadline and not until():
                await asyncio.sleep(0.05)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    def statuses(self):
        return {r["event_id"]: r["status"] for r in self.db.execute("SELECT event_id, status FROM jobs")}

    def sent_texts(self):
        out = []
        for path, body in self.bodies:
            if path.endswith("/reply"):
                out += [m.get("text", "") for m in json.loads(body)["messages"]]
        return out


class PasteMerge(WorkerCase):
    """分三段貼上的長文只回一次、內容涵蓋三段；短訊息不延遲。"""

    async def test_three_long_parts_get_one_reply(self):
        line_deliver.paste_wait = lambda db, sender: 0.4

        async def fake(db, http, webui, dsh, channel, job, title):
            self.seen.append(job["prompt"])
            return "看完了，三段都讀到了"
        app.process = fake
        for i, tag in enumerate(("第一段", "第二段", "第三段")):
            add_job(self.db, f"p{i}", tag + LONG)
        await self.run_worker(lambda: self.statuses().get("p2") == "done")
        self.assertEqual(len(self.seen), 1)
        for tag in ("第一段", "第二段", "第三段"):
            self.assertIn(tag, self.seen[0])
        self.assertEqual(self.statuses(), {"p0": "merged", "p1": "merged", "p2": "done"})
        self.assertEqual(self.sent_texts(), ["看完了，三段都讀到了"])

    async def test_short_message_has_no_wait(self):
        self.assertFalse(line_deliver.should_wait(self.db, "owner-1", "嗨"))
        self.assertFalse(line_deliver.should_wait(self.db, "owner-1", "/menu " + LONG))
        self.assertTrue(line_deliver.should_wait(self.db, "owner-1", LONG))
        line_deliver.set_option(self.db, "owner-1", "paste_merge", "off")
        self.assertFalse(line_deliver.should_wait(self.db, "owner-1", LONG))

    async def test_paste_stops_at_command(self):
        first = add_job(self.db, "q0", "甲" + LONG)
        add_job(self.db, "q1", "/menu")
        add_job(self.db, "q2", "乙" + LONG)
        row = await line_deliver.gather_paste(self.db, first, app.is_fast, wait=0.05)
        self.assertEqual(row["event_id"], "q0")  # 遇到指令就停，不跨過去合併
        self.assertTrue(row["prompt"].startswith("甲"))


class LongTaskNotice(WorkerCase):
    """失敗說卡在哪一步；深查重啟後可接回。"""

    async def test_failure_says_where_it_stopped(self):
        async def broken(db, http, webui, dsh, channel, job, title):
            line_deliver.set_stage(job["sender"], "dsh")
            raise RuntimeError("boom")
        app.process = broken
        add_job(self.db, "f1", "幫我整理桌面的檔案")
        await self.run_worker(lambda: self.statuses().get("f1") == "failed")
        text = self.sent_texts()[0]
        self.assertIn("電腦那邊做到一半卡住了", text)
        self.assertIn("繼續", text)
        self.assertNotIn("這次工作未完成", text)
        self.assertNotIn("再試一次", self.bodies[-1][1])  # DSH 做到一半用「繼續」，不是重來

    async def test_failure_while_writing_offers_retry_button(self):
        async def broken(db, http, webui, dsh, channel, job, title):
            raise RuntimeError("boom")
        app.process = broken
        add_job(self.db, "f2", "今天晚餐吃什麼好")
        await self.run_worker(lambda: self.statuses().get("f2") == "failed")
        self.assertIn("我想到一半卡住了", self.sent_texts()[0])
        body = self.bodies[-1][1]
        self.assertIn("再試一次", body)
        self.assertIn("今天晚餐吃什麼好", body)  # 按鈕會把原句再送一次
        self.assertEqual(line_deliver.STAGE, {})  # 做完就清掉階段

    async def test_deep_job_recoverable_after_restart(self):
        gate = asyncio.Event()

        async def research():
            await gate.wait()
            return "報告"
        job = add_job(self.db, "d1", "/deep 電動車補助")
        app.start_deep(self.db, None, self.channel, job, "t", research(), question="電動車補助")
        row = self.db.execute("SELECT status, question FROM deep_jobs").fetchone()
        self.assertEqual((row["status"], row["question"]), ("running", "電動車補助"))
        task = app.DEEP_JOB["task"]
        await asyncio.sleep(0)  # 讓深查真的開始跑
        task.cancel()  # 模擬重啟：工作沒了，lifespan 把 running 改成 interrupted
        with self.assertRaises(asyncio.CancelledError):
            await task
        app.DEEP_JOB["task"] = None
        with self.db:
            self.db.execute("UPDATE deep_jobs SET status='interrupted' WHERE status='running'")
        result = add_job(self.db, "r1", line_menu.RESULT_COMMAND)
        answer = await app.process(self.db, None, None, None, self.channel, result, "t")
        self.assertIn("深查沒做完", answer)
        self.assertEqual(answer.actions[0]["text"], "/deep 電動車補助")
        again = await app.process(self.db, None, None, None, self.channel,
                                  add_job(self.db, "r2", line_menu.RESULT_COMMAND), "t")
        self.assertNotIn("深查沒做完", str(again))  # 說過一次就不再說

    async def test_deep_answer_is_held_and_marked_done(self):
        async def research():
            return "深查報告"
        job = add_job(self.db, "d2", "/deep 題目")
        app.start_deep(self.db, None, self.channel, job, "t", research(), question="題目")
        await app.DEEP_JOB["task"]
        app.DEEP_JOB["task"] = None
        self.assertEqual(held_texts(self.db), ["深查報告"])
        self.assertEqual(self.db.execute("SELECT status FROM deep_jobs").fetchone()[0], "done")


class ProactiveThrottle(unittest.IsolatedAsyncioTestCase):
    """主動找你、紀念日、記憶回顧共用冷卻和每日上限；超過時祝賀改存起來，不會消失。"""

    def setUp(self):
        chat_stub.install(self)
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def test_no_limit_by_default(self):
        """傳幾則、隔多久由她自己決定；他選了數字才擋，選回 0 又不擋。"""
        now = 1_800_000_000.0
        self.assertEqual([line_deliver.setting(self.db, "u", k) for k in ("proactive_gap", "proactive_daily")], ["0", "0"])
        for i in range(30):
            line_deliver.record_proactive(self.db, "u", "reachout", now + i)
        self.assertEqual(line_deliver.allow_proactive(self.db, "u", now + 30), (True, ""))
        line_deliver.set_option(self.db, "u", "proactive_daily", "5")  # 只設一個，另一個仍不限
        self.assertIn("則主動訊息", line_deliver.allow_proactive(self.db, "u", now + 30)[1])
        line_deliver.set_option(self.db, "u", "proactive_daily", "0")
        line_deliver.set_option(self.db, "u", "proactive_gap", "30")
        self.assertIn("30 分鐘", line_deliver.allow_proactive(self.db, "u", now + 30)[1])
        self.assertTrue(line_deliver.allow_proactive(self.db, "u", now + 29 + 1800)[0])
        line_deliver.set_option(self.db, "u", "proactive_gap", "0")
        self.assertEqual(line_deliver.allow_proactive(self.db, "u", now + 30), (True, ""))

    def test_gap_and_daily_cap(self):
        now = 1_800_000_000.0
        self.assertEqual(line_deliver.allow_proactive(self.db, "u", now), (True, ""))
        line_deliver.set_option(self.db, "u", "proactive_gap", "120")
        line_deliver.record_proactive(self.db, "u", "reachout", now)
        ok, why = line_deliver.allow_proactive(self.db, "u", now + 60)
        self.assertFalse(ok)
        self.assertIn("120 分鐘", why)
        line_deliver.set_option(self.db, "u", "proactive_daily", "2")
        line_deliver.record_proactive(self.db, "u", "occasion", now + 3 * 3600)
        ok, why = line_deliver.allow_proactive(self.db, "u", now + 6 * 3600)
        self.assertFalse(ok)
        self.assertIn("2 則", why)
        self.assertTrue(line_deliver.allow_proactive(self.db, "u", now + 25 * 3600 + 3 * 3600)[0])

    async def test_care_holds_greeting_when_throttled(self):
        delivered, held = [], []
        db = self.db

        class Scheduler:
            def __init__(self):
                self.db = db

            async def deliver(self, channel, sender, text):
                delivered.append(text)

            def hold(self, db, channel, sender, text):
                held.append(text)
        line_deliver.set_option(db, "u", "proactive_gap", "120")
        care = line_care.Care(Scheduler())
        await care.proactive("u", "🎉 生日快樂", "occasion")
        await care.proactive("u", "🗂 記憶回顧", "review")
        self.assertEqual(delivered, ["🎉 生日快樂"])
        self.assertEqual(held, ["🗂 記憶回顧"])


class DeliverPanel(unittest.TestCase):
    def test_every_setting_is_on_the_panel(self):
        for name in line_deliver.SETTINGS:
            self.assertIn(f'"dlv_{name}"', line_control_page.PAGE)

    def test_panel_op_saves(self):
        db, path = make_db()
        try:
            msg = asyncio.run(line_web_panel.act(db, None, "u", {"op": "dlv_paste_wait", "value": "10"}, {}))
            self.assertIn("10", msg)
            self.assertEqual(line_deliver.setting(db, "u", "paste_wait"), "10")
            self.assertEqual(line_deliver.set_option(db, "u", "paste_wait", "99"), "不認得這個選項。")
        finally:
            db.close()
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()

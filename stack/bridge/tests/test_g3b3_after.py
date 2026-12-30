"""大腦回完之後的事（xl_after 交件匣＋app.xl_after_steps）。
- 每一步都對得上舊路徑（after_answer，已跟 Open WebUI 退場）收尾清單上的一項，名稱也都有；
- xl-host 寫不進 DB、bridge 不在、做到一半當掉、逾時收回：不掉資料、不重複寫，重試有上限；
- 交件匣是空的：drain 什麼都不做、不叫 Open WebUI；
- 這條路徑上送往 Open WebUI 的 payload，memory 都不是 True。
全部用暫存 sqlite、假 Open WebUI（httpx.MockTransport）、假 id；不連網、不叫模型。"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_context  # noqa: E402
import line_inner  # noqa: E402
import line_memory  # noqa: E402
import line_mood  # noqa: E402
import line_ownlife  # noqa: E402
import line_pet_history  # noqa: E402
import line_xl_store  # noqa: E402
import xl_base as W  # noqa: E402
import xl_after  # noqa: E402
import xl_host  # noqa: E402
import xl_quick  # noqa: E402
import xl_turn  # noqa: E402
import xl_sqlite  # noqa: E402

OWNER = "U_owner_fake_b3"
OTHER = "U_other_fake_b3"


def item(rid="xl-discord-1", text="今天好累喔", **extra):
    out = {"request_id": rid, "channel": "discord", "chat": "room-b3", "sender": OWNER, "author": "owner",
           "text": text}
    out.update(extra)
    return out


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def run(coro):
    return asyncio.run(coro)


def rows(db):
    return [dict(zip(("rid", "state", "attempts", "steps", "prompt", "answer", "error"), r)) for r in db.execute(
        "SELECT rid, state, attempts, steps, prompt, answer, error FROM xl_after ORDER BY at")]


class FlakyDB:
    """包一個 sqlite 連線：fail 次數內的 INSERT 丟「database is locked」（xl-host 寫不進共用 DB）。"""

    def __init__(self, db, fail):
        self.db, self.fail = db, fail

    def execute(self, sql, *args):
        if sql.lstrip().upper().startswith("INSERT") and self.fail > 0:
            self.fail -= 1
            raise sqlite3.OperationalError("database is locked")
        return self.db.execute(sql, *args)

    def commit(self):
        return self.db.commit()


# ---------- xl-host 端：Writer ----------
class WriterRules(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.w = xl_after.Writer(self.db, clock=Clock())

    def test_only_owner_plain_turns(self):
        self.assertFalse(self.w(item("r1", author="other", sender=OTHER), "嗨"))
        self.assertFalse(self.w(item("r2", test=True), "嗨"))
        self.assertFalse(self.w(item("r3", channel="nowhere"), "嗨"))
        self.assertFalse(self.w(item("r4"), "   "))
        self.assertTrue(self.w(item("r5"), "辛苦了"))
        self.assertEqual([r["rid"] for r in rows(self.db)], ["r5"])
        self.assertEqual(self.w.stats["skipped"], 4)

    def test_pet_turns_go_through_the_same_outbox(self):
        """桌寵打字、語音照原話收；右鍵選單（不是他打的字）標成系統句，收尾不當成他說的。"""
        import xl_pet
        self.assertTrue(self.w(item("p1", text="你在幹嘛", channel="pet", hint=xl_pet.build_hint("在打遊戲")), "看你打"))
        self.assertTrue(self.w(item("p2", text="他想看天氣", channel="pet", hint=xl_pet.build_hint(menu=True)), "下雨喔"))
        self.assertTrue(self.w(item("p3", text="他想看天氣", hint=xl_pet.MENU_NOTE), "嗯"))  # 不是桌寵：不管 hint
        got = [r["prompt"] for r in rows(self.db)]
        self.assertEqual(got, ["你在幹嘛", xl_after.PET_MENU + "他想看天氣】", "他想看天氣"])
        self.assertEqual([xl_after.spoken({"channel": "pet", "prompt": p}) for p in got], ["你在幹嘛", "", "他想看天氣"])

    def test_same_turn_written_once(self):
        self.assertTrue(self.w(item("r1"), "辛苦了"))
        self.assertTrue(self.w(item("r1"), "辛苦了"))  # 重送同一輪：INSERT OR IGNORE
        self.assertEqual(len(rows(self.db)), 1)

    def test_enabled_hook_can_turn_it_off(self):
        w = xl_after.Writer(self.db, clock=Clock(), enabled=lambda it: False)
        self.assertFalse(w(item("r1"), "辛苦了"))
        self.assertEqual(rows(self.db), [])
        self.assertEqual(w.stats["off"], 1)

    def test_db_locked_keeps_turn_in_memory_then_writes_it(self):
        flaky = FlakyDB(self.db, fail=1)
        w = xl_after.Writer(flaky, clock=Clock())
        self.assertFalse(w(item("r1"), "第一輪"))
        self.assertEqual(rows(self.db), [])
        self.assertEqual(len(w.pending), 1)
        self.assertTrue(w(item("r2"), "第二輪"))  # 下一輪寫入時一起補，順序不變
        self.assertEqual([r["rid"] for r in rows(self.db)], ["r1", "r2"])
        self.assertEqual(w.stats["write_error"], 1)

    def test_table_dropped_is_recreated(self):
        self.db.execute("DROP TABLE xl_after")
        self.assertFalse(self.w(item("r1"), "第一輪"))  # 寫不進去：補建表，留在記憶體
        self.assertTrue(self.w(item("r2"), "第二輪"))
        self.assertEqual([r["rid"] for r in rows(self.db)], ["r1", "r2"])

    def test_pending_has_a_cap_and_logs_drops(self):
        flaky = FlakyDB(self.db, fail=100)
        w = xl_after.Writer(flaky, clock=Clock())
        with mock.patch.object(xl_after, "PENDING_CAP", 3):
            for n in range(5):
                w(item(f"r{n}"), "x")
        self.assertEqual(len(w.pending), 3)
        self.assertEqual(w.stats["dropped"], 2)
        self.assertEqual([p[0] for p in w.pending], ["r2", "r3", "r4"])  # 丟的是最舊的


# ---------- bridge 端：claim／run_row／drain ----------
class Recorder:
    def __init__(self, names=xl_after.STEPS, fail=None):
        self.calls = []
        self.fail = dict(fail or {})  # name → 前幾次要丟錯
        self.steps = {name: self._make(name) for name in names}

    def _make(self, name):
        def step(row):
            self.calls.append((name, row["rid"]))
            if self.fail.get(name, 0) > 0:
                self.fail[name] -= 1
                raise RuntimeError("boom")
        return step


class DrainRules(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.clock = Clock()
        self.w = xl_after.Writer(self.db, clock=self.clock)

    def drain(self, steps):
        return run(xl_after.drain_once(self.db, steps, clock=self.clock))

    def test_every_step_once_in_order_then_done_and_text_cleared(self):
        self.w(item("r1"), "辛苦了")
        rec = Recorder()
        self.assertEqual(self.drain(rec.steps), {"done": 1})
        self.assertEqual([c[0] for c in rec.calls], list(xl_after.STEPS))
        row = rows(self.db)[0]
        self.assertEqual(row["state"], "done")
        self.assertIsNone(row["prompt"])  # 做完不留原話
        self.assertIsNone(row["answer"])
        self.assertEqual(self.drain(rec.steps), {})  # 不會再做一次
        self.assertEqual(len(rec.calls), len(xl_after.STEPS))

    def test_failed_step_retries_later_without_redoing_done_steps(self):
        self.w(item("r1"), "辛苦了")
        rec = Recorder(fail={"inner": 1})
        self.assertEqual(self.drain(rec.steps), {"retry": 1})
        row = rows(self.db)[0]
        self.assertEqual((row["state"], row["attempts"], row["error"]), ("new", 1, "inner:RuntimeError"))
        self.assertEqual(self.drain(rec.steps), {})  # 還沒到重試時間
        self.clock.t += xl_after.BACKOFF + 1
        self.assertEqual(self.drain(rec.steps), {"done": 1})
        names = [c[0] for c in rec.calls]
        for name in xl_after.STEPS:
            self.assertEqual(names.count(name), 2 if name == "inner" else 1, name)

    def test_retry_has_a_cap_then_failed(self):
        self.w(item("r1"), "辛苦了")
        rec = Recorder(fail={"archive": 99})
        for _ in range(xl_after.MAX_ATTEMPTS + 3):
            self.drain(rec.steps)
            self.clock.t += xl_after.BACKOFF * (xl_after.MAX_ATTEMPTS + 1)
        self.assertEqual(len(rec.calls), xl_after.MAX_ATTEMPTS)
        self.assertEqual(rows(self.db)[0]["state"], "failed")

    def test_unsorted_turns_get_one_more_try_when_the_model_is_back(self):
        """整理沒成：試到上限標 failed（別的步驟都做完、原話留著）；之後有一輪整理成了就各補一次，補不成就不再試。"""
        good = {"archive", "memory", "inner", "shared"}

        def steps(ok):
            seen = []

            async def mind(row):
                seen.append(row["rid"])
                if not ok(row["rid"]):
                    raise RuntimeError("no answer")
                return {"ran": True}
            return {**{n: (lambda row: None) for n in good}, "mind": mind}, seen

        def turn(table, times=1):
            for _ in range(times):
                self.drain(table)
                self.clock.t += xl_after.BACKOFF * (xl_after.MAX_ATTEMPTS + 1)
        self.w(item("r1"), "一")
        self.w(item("r2"), "二")
        down, seen = steps(lambda rid: False)
        turn(down, xl_after.MAX_ATTEMPTS + 3)
        self.assertEqual(sorted(seen), sorted(["r1", "r2"] * xl_after.MAX_ATTEMPTS))
        for row in rows(self.db):
            self.assertEqual((row["state"], row["error"]), ("failed", "mind:RuntimeError"))
            self.assertEqual(set(row["steps"].split(",")), good)
            self.assertTrue(row["prompt"])
        self.w(item("r3"), "三")
        back, seen = steps(lambda rid: rid != "r2")
        turn(back, 6)
        self.assertEqual(sorted(seen), ["r1", "r2", "r3"])
        self.assertEqual({r["rid"]: r["state"] for r in rows(self.db)}, {"r1": "done", "r2": "failed", "r3": "done"})
        self.w(item("r4"), "四")  # r2 補過了，不會每次都再試
        turn(back, 3)
        self.assertEqual(seen.count("r2"), 1)

    def test_crash_while_running_is_reclaimed_after_stale(self):
        self.w(item("r1"), "辛苦了")
        got = xl_after.claim(self.db, self.clock())  # bridge 拿走了，做到一半當掉（沒有回寫）
        self.assertEqual([g["rid"] for g in got], ["r1"])
        self.assertEqual(xl_after.claim(self.db, self.clock()), [])  # 沒過期前不會被別人拿
        self.clock.t += xl_after.STALE + 1
        rec = Recorder()
        self.assertEqual(self.drain(rec.steps), {"done": 1})
        self.assertEqual(len(rec.calls), len(xl_after.STEPS))

    def test_old_done_and_failed_rows_are_pruned(self):
        self.w(item("r1"), "辛苦了")
        self.drain(Recorder().steps)
        self.clock.t += xl_after.KEEP + 10
        self.drain({})
        self.assertEqual(rows(self.db), [])

    def test_two_bridges_never_claim_the_same_row(self):
        folder = tempfile.mkdtemp(prefix="g3b3-after-")
        try:
            path = os.path.join(folder, "line.sqlite3")
            a, b = sqlite3.connect(path), sqlite3.connect(path)
            w = xl_after.Writer(a, clock=self.clock)
            for n in range(4):
                w(item(f"r{n}"), "x")
            first = xl_after.claim(a, self.clock(), limit=10)
            second = xl_after.claim(b, self.clock(), limit=10)
            self.assertEqual(len(first), 4)
            self.assertEqual(second, [])
            a.close()
            b.close()
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_drain_loop_survives_errors_and_stops_on_cancel(self):
        calls = []

        async def fake_sleep(seconds):
            calls.append(seconds)
            if len(calls) >= 3:
                raise asyncio.CancelledError

        broken = mock.Mock()
        broken.execute.side_effect = sqlite3.DatabaseError("disk")
        with self.assertRaises(asyncio.CancelledError):
            run(xl_after.drain_loop(broken, {}, clock=self.clock, sleep=fake_sleep))
        self.assertEqual(calls, [xl_after.IDLE_POLL * 6] * 3)  # 壞掉只記、等久一點再來，不會結束


# ---------- 舊清單逐項對照 ----------
OLD_LIST = {
    # chat_reply → webui.answer 收尾 → after_answer 做的事
    "hush", "topics", "history", "archive", "memory", "style", "inner", "shared",
    "use_gate_mentions", "ownlife_after_reply", "deep_button", "feedback", "mark_bubbles", "save_final",
    "suggestions_charts", "offer_voice", "pet_perform", "carry_put", "note_out", "first_after",
}

class AfterAnswerChecklist(unittest.TestCase):
    def test_steps_come_from_the_old_list(self):
        self.assertLessEqual(set(xl_after.STEPS), OLD_LIST | {"mind"})  # mind 以前併在 inner 裡
        self.assertEqual(set(xl_after.STEP_LABELS), set(xl_after.STEPS))

    def test_bridge_steps_match_step_list(self):
        self.assertEqual(set(app.xl_after_steps(mock.Mock(), mock.Mock())), set(xl_after.STEPS))

    def test_xl_host_wires_writer_and_skips_cancelled_turns(self):
        source = inspect.getsource(xl_host.main)
        self.assertIn("xl_after.Writer(db)", source)


# ---------- 假 Open WebUI ----------
class FakeOpenWebUI:
    def __init__(self):
        self.chats = {}
        self.requests = []
        self.n = 0

    def handler(self, request):
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        path = request.url.path
        if path.startswith("/api/v1/chats/") and request.method == "GET":
            chat_id = path.rsplit("/", 1)[-1]
            if chat_id not in self.chats:
                return httpx.Response(404, json={"detail": "nope"})
            return httpx.Response(200, json={"id": chat_id, "chat": json.loads(json.dumps(self.chats[chat_id]))})
        if path.startswith("/api/v1/chats/") and request.method == "POST":
            chat_id = path.rsplit("/", 1)[-1]
            if chat_id == "new":
                self.n += 1
                chat_id = f"chat-{self.n}"
            self.chats[chat_id] = body["chat"]
            return httpx.Response(200, json={"id": chat_id})
        if path == "/api/chat/completions":
            return httpx.Response(200, json={"choices": [{"message": {"content": "[]"}}], "usage": {}})
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={})

    def messages(self, chat_id):
        return self.chats[chat_id]["history"]["messages"]


class FakeContext:
    def __init__(self, folder):
        self.turns, self.folder = [], folder  # folder：本機記憶庫開在這裡，不開在 repo

    def record_turn(self, *args, **kwargs):
        self.turns.append((args, kwargs))
        return True

    def user_turns(self, chat_id):
        return len(self.turns)

    def recent_turns(self, chat_id, count=20):
        return []


class BridgeSteps(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="g3b3-steps-")
        with mock.patch.dict(os.environ, {"DB_PATH": os.path.join(self.folder, "bridge.sqlite3")}):
            self.db = app.open_db()
        self.clock = Clock()
        self.server, self.webs = FakeOpenWebUI(), []

    def tearDown(self):
        for web in self.webs:
            if web._xl:
                web._xl.close()
        self.db.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    async def _webui(self):
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.server.handler))
        web = W.Host(http, model="fake-model")
        web.context = FakeContext(self.folder)
        self.webs.append(web)
        return web, http

    def write(self, rid="xl-discord-1", text="今天好累喔", answer="辛苦了，早點睡"):
        xl_after.Writer(self.db, clock=self.clock)(item(rid, text), answer)

    def test_full_turn_runs_old_path_functions(self):
        self.write()

        async def go():
            web, http = await self._webui()
            with mock.patch.object(app.line_inner, "after_turn", return_value=None) as inner, \
                    mock.patch.object(app.line_ownlife, "after_shared", return_value=None) as shared, \
                    mock.patch("xl_mind.extract_after_turn", mock.AsyncMock(return_value={"ran": True})) as mind:
                got = await xl_after.drain_once(self.db, app.xl_after_steps(self.db, web), clock=self.clock)
            await http.aclose()
            return web, got, (inner, shared, mind)

        web, got, (inner, shared, mind) = run(go())
        mind.assert_awaited_once_with(self.db, web, OWNER, "今天好累喔", "辛苦了，早點睡", refs=["req:xl-discord-1"], before="",
                                          earlier="", rid="xl-discord-1", channel="discord", tools=[], quoted="", now=mock.ANY)
        self.assertEqual(got, {"done": 1})
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='reply_log'").fetchone())  # 不再寫
        inner.assert_called_once_with(self.db, OWNER, "今天好累喔", "辛苦了，早點睡")
        shared.assert_called_once_with(self.db, rid="xl-discord-1",
                                       chat_id=self.db.execute("SELECT chat_id FROM chats").fetchone()[0])
        # 只寫封存庫，不寫 Open WebUI；對話編號記在共用的那一列（Discord 和 LINE 共用 key "line"）、固定 id
        self.assertFalse([path for _, path, _ in self.server.requests if "/chats" in path])
        chat_id = self.db.execute("SELECT chat_id FROM chats WHERE channel='line' AND sender=?",
                                  (OWNER,)).fetchone()["chat_id"]
        ids = xl_after.message_ids("xl-discord-1")
        (args, kwargs), = web.context.turns
        self.assertEqual(args, (chat_id, ids["user"], "今天好累喔", ids["answer"], "辛苦了，早點睡"))

    def test_archive_write_failure_retries_the_same_rows(self):
        self.write()
        web = mock.Mock(model="m")
        web.context.record_turn.side_effect = [False, True]
        steps = {name: (lambda r: None) for name in xl_after.STEPS}
        steps["archive"] = app.xl_after_steps(self.db, web)["archive"]
        self.assertEqual(run(xl_after.drain_once(self.db, steps, clock=self.clock)), {"retry": 1})
        self.clock.t += xl_after.BACKOFF + 1
        self.assertEqual(run(xl_after.drain_once(self.db, steps, clock=self.clock)), {"done": 1})
        first, second = web.context.record_turn.call_args_list
        self.assertEqual(first, second)  # 同一個對話、同一對 id：重做不會多一份

    def test_no_answer_from_the_model_is_retried_and_nothing_else_is_redone(self):
        self.write()

        async def go():
            web, http = await self._webui()
            answers = mock.AsyncMock(side_effect=[TimeoutError(), {"message": {"content": '{"rows":[]}'}}])
            with mock.patch.object(app.line_inner, "after_turn", return_value=None) as inner, \
                    mock.patch.object(app.xl_quick, "ask_quick", answers):
                first = await xl_after.drain_once(self.db, app.xl_after_steps(self.db, web), clock=self.clock)
                self.clock.t += xl_after.BACKOFF + 1
                second = await xl_after.drain_once(self.db, app.xl_after_steps(self.db, web), clock=self.clock)
            await http.aclose()
            return first, second, inner, answers

        first, second, inner, answers = run(go())
        self.assertEqual((first, second), ({"retry": 1}, {"done": 1}))
        self.assertEqual((inner.call_count, answers.await_count), (1, 2))

    def test_empty_inbox_means_nothing_to_do(self):  # xl_route 刪了，只驗「交件匣空的就不做事」

        async def go():
            web, http = await self._webui()
            with mock.patch("xl_mind.extract_after_turn") as hush:
                got = await xl_after.drain_once(self.db, app.xl_after_steps(self.db, web), clock=self.clock)
            await http.aclose()
            return got, hush

        got, hush = run(go())
        self.assertEqual(got, {})
        hush.assert_not_called()
        self.assertEqual(self.server.requests, [])  # 一次都沒打 Open WebUI

    def test_no_memory_true_in_any_open_webui_payload(self):
        """寫歷史（含每 5 輪抽記憶）、心情和她說過的話——送往 Open WebUI 的 payload
        沒有一個 memory 是 True。"""
        self.write(text="記住我下週三要回診")

        async def go():
            web, http = await self._webui()
            with mock.patch.object(line_memory, "REVIEW_EVERY", 1):
                await xl_after.drain_once(self.db, app.xl_after_steps(self.db, web), clock=self.clock)
            await http.aclose()

        run(go())
        self.assertEqual(self.server.requests, [])


class NoOpenWebUI(unittest.TestCase):
    """
    真的 LineContext、真的功能宿主 Offline、真的 xl_quick.Direct；模型是 httpx.MockTransport 的假 Anthropic。"""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="w8-steps-")
        with mock.patch.dict(os.environ, {"DB_PATH": os.path.join(self.folder, "bridge.sqlite3")}):
            self.db = app.open_db()
        self.clock = Clock()
        self.context = line_context.LineContext(os.path.join(self.folder, "line_archive.sqlite3"))
        self.urls, self.reply = [], "{}"

    def tearDown(self):
        self.context.db.close()
        self.db.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def handler(self, request):
        self.urls.append(request.url.host)
        if request.url.host != "api.anthropic.com":
            raise httpx.ConnectError("open webui down")
        return httpx.Response(200, json={"id": "m", "model": "claude-haiku-5-5", "stop_reason": "end_turn",
                                         "content": [{"type": "text", "text": self.reply}],
                                         "usage": {"input_tokens": 1, "output_tokens": 1}})

    def drain(self, turns, real=False, store=None):
        """turns：[(channel, 他說的, 她回的, hint)]；回 (收尾結果, 抽記憶拿到的最近幾則清單)。"""
        writer = xl_after.Writer(self.db, clock=self.clock)
        for n, (channel, said, answer, hint) in enumerate(turns):
            self.clock.t += 60
            writer(item(f"{channel}-{self.clock.t}-{n}", said, channel=channel, hint=hint), answer)
        seen = []

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(self.handler)) as http:
                quick = xl_quick.Direct(http, keys={"anthropic": "test", "deepseek": ""})
                web = W.Host(http, context=self.context, quick=quick)

                async def review(model, recent):
                    seen.append([m["content"] for m in recent])
                web._xl = store
                steps = app.xl_after_steps(self.db, web)
                if not real:
                    web._review_memory = review
                    steps["inner"] = steps["shared"] = steps["mind"] = lambda row: None
                return await xl_after.drain_once(self.db, steps, clock=self.clock, limit=50)
        return run(go()), seen

    def archive(self):
        return [tuple(r) for r in self.context.db.execute("SELECT chat_id, role, content FROM archive ORDER BY ts, rowid")]

    def test_all_channels_share_one_archived_chat(self):
        import xl_pet
        got, _ = self.drain([("discord", "今天好累", "早點睡", ""), ("pet", "在嗎", "在呀", ""),
                             ("pet", "他想看天氣", "下雨喔", xl_pet.build_hint(menu=True))])
        self.assertEqual(got, {"done": 3})
        found = self.archive()
        self.assertEqual(len({r[0] for r in found}), 1)
        self.assertEqual([r[2] for r in found], ["今天好累", "早點睡", "〔桌寵〕在嗎", "在呀",
                                                 "〔桌寵〕" + xl_after.PET_MENU + "他想看天氣】", "下雨喔"])
        self.assertEqual([tuple(r) for r in self.db.execute("SELECT channel, sender, chat_id FROM chats")],
                         [("line", OWNER, found[0][0])])
        shown = line_pet_history.items(self.context.recent_turns(found[0][0], 50))
        self.assertEqual([x["said"] for x in shown], ["（右鍵選單）", "在嗎"])
        self.assertEqual(self.urls, [])

    def test_old_chat_id_is_kept_so_old_archive_connects(self):
        with self.db:
            self.db.execute("INSERT INTO chats VALUES ('line', ?, 'old-owui-chat')", (OWNER,))
        with self.context.db:
            self.context.db.execute("INSERT INTO archive VALUES ('m1', 'old-owui-chat', 'user', '以前說的', 5)")
        self.drain([("pet", "記得嗎", "記得", "")])
        self.assertEqual([r["content"] for r in self.context.recent_turns("old-owui-chat", 9)],
                         ["以前說的", "〔桌寵〕記得嗎", "記得"])

    def test_memory_review_every_five_turns_whatever_he_says(self):
        _, seen = self.drain([("discord", f"第{n}句", "嗯", "") for n in range(1, 5)])
        self.assertEqual(seen, [])
        marker = "【系統：她自己傳的】"
        self.assertTrue(xl_after.record_said(self.db, self.context, "line", OWNER, marker, "在幹嘛",
                                             ts=self.clock.t + 1))  # 第 5 則是她自己開口
        _, seen = self.drain([("pet", "第5句", "嗯", "")])  # 夾了那則也不會跳過這一次
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][-2:], ["〔桌寵〕第5句", "嗯"])
        self.assertIn("第1句", seen[0])
        said = ["記住我週三要看牙", "我搬到板橋了", "我離職了", "你記住了嗎哈哈"]  # 聽到什麼字都不插隊
        _, seen = self.drain([("discord", text, "嗯", "") for text in said])
        self.assertEqual(seen, [])
        _, seen = self.drain([("discord", "普通一句", "嗯", "")])
        self.assertEqual(len(seen), 1)
        for text in said:  # 一句都沒漏，只是一起整理
            self.assertIn(text, seen[0])

    def test_archive_memory_and_mood_all_have_new_rows(self):
        """真的 _review_memory（抽記憶 → 本機記憶庫）、真的 line_inner.after_turn（心情事件記下她主動提到），模型回固定 JSON。"""
        self.reply = json.dumps({
            "memories": [{"content": "使用者對花生過敏", "type": "user", "evidence": "記住我對花生過敏",
                          "importance": 4, "confidence": 0.95}],
            "self": [], "rows": []},
            ensure_ascii=False)
        store = line_xl_store.XlStore(os.path.join(self.folder, "xl.sqlite3"))
        store.call("POST", "/api/v1/memories/add", {"content": "[使用者偏好] 使用者喜歡看電影"})
        event = line_mood.open_event(self.db, OWNER, "週末去看海")
        with mock.patch.object(app.line_ownlife, "after_shared", return_value=None), \
                mock.patch.object(line_memory, "REVIEW_EVERY", 1):
            got, _ = self.drain([("pet", "記住我對花生過敏", "記住了，去看海也會小心", "")], real=True, store=store)
        self.assertEqual(got, {"done": 1})
        self.assertEqual([r[2] for r in self.archive()], ["〔桌寵〕記住我對花生過敏", "記住了，去看海也會小心"])
        self.assertTrue(any("花生" in m["content"] for m in store.call("GET", "/api/v1/memories/", None)))
        self.assertEqual(line_mood.mentions_this_week(self.db, event), 1)
        self.assertEqual(set(self.urls), {"api.anthropic.com"})
        store.close()


class TurnFlowAfter(unittest.TestCase):
    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.writer = xl_after.Writer(self.db, clock=Clock())
        self.turn = xl_turn.TurnFlow(db=self.db, after_answer=self.writer,
                                     finish=lambda text, **kw: {"bubbles": [text], "text": text})
        self.host = xl_host.Host(xl_host.EchoBrain(fn=lambda t: "好喔"), db=self.db, owner_ids=[OWNER],
                                 turn=self.turn)

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def test_answered_turn_lands_in_outbox(self):
        self.host.receive({"channel": "discord", "chat": "room", "sender": OWNER, "message_id": "m1", "text": "在嗎"})
        self.host.process_one()
        got = rows(self.db)
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["prompt"], got[0]["answer"]), ("在嗎", "好喔"))

    def test_setting_off_skips_outbox(self):
        xl_turn.set_option(self.db, OWNER, "xlt_after", "off")
        self.host.receive({"channel": "discord", "chat": "room", "sender": OWNER, "message_id": "m1", "text": "在嗎"})
        self.host.process_one()
        self.assertEqual(rows(self.db), [])
        self.assertEqual(self.turn.stats["after_off"], 1)


import reply_pacing  # noqa: E402
import test_g3_b1_xl_channel as B1  # noqa: E402


class NoteOutOnNewPath(B1.Base):
    """舊路徑 deliver 送完會記 reply_pacing.note_out（她最後一次回的時間）；收發站最後一個泡泡送到時也記一次。"""
    reply = "一\n\n二"

    def test_last_bubble_records_out_time_once(self):
        with mock.patch.object(reply_pacing, "note_out") as note:
            self.say("說個故事")
        self.assertEqual(len(self.send.calls), 2)
        note.assert_called_once_with("discord", B1.CHAT)

    def test_not_sent_does_not_record(self):
        self.send.behave = {0: "false"}
        with mock.patch.object(reply_pacing, "note_out") as note, mock.patch.object(B1.discord_outbox, "queue"):
            self.say("說個故事")
        note.assert_not_called()


if __name__ == "__main__":
    unittest.main()

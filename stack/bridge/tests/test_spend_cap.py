"""本月花費面板＋每月上限。

這裡驗的是：
- 計價：Claude Haiku 5.5 快取讀取＝輸入的 10%、單次輸入 >100k 整次 ×5；DeepSeek Flash 的 cache miss／hit／輸出。
未分類照列、不算上限；評測（purpose=eval、評測用量檔）照記、分開、不算上限；上個月不算。
- 80% 提醒每個帳戶每個月只發一次，換月重來；開關關掉不發。
- 100%：夜間整理、主動訊息、深度研究擋下記 skipped:spend_cap；聊天不擋；「這個月先放行」解除；換月自動恢復；
只停到上限的那個帳戶。
- 改價錢、改上限後馬上照新設定重算。
- 評測用量檔只有數字（不存題目、回覆）；replay.live_model 會寫進去。
- 兩個面板都有「💰 本月花費」卡和動作路由。
只用假資料，資料庫和評測用量檔都放系統暫存區。"""
import asyncio
import datetime
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock


BRIDGE = Path(__file__).resolve().parents[1]
EVALS = BRIDGE.parent / "evals"
for path in (str(BRIDGE), str(EVALS)):
    if path not in sys.path:
        sys.path.insert(0, path)

import line_context as LC  # noqa: E402
import line_memcheck  # noqa: E402
import line_spend as SP  # noqa: E402
from test_memfix_k1 import FakeLLM, NOW  # noqa: E402

DEC = time.mktime((2026, 12, 2, 5, 40, 0, 0, 0, -1))   # 下個月（05:40，整理時間預設 05:30 之後）
OCT = time.mktime((2026, 10, 20, 12, 0, 0, 0, 0, -1))  # 上個月


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.eval_file = os.path.join(self.tmp.name, "eval_usage.jsonl")
        env = mock.patch.dict(os.environ, {"LINE_EVAL_USAGE": self.eval_file})
        env.start()
        self.addCleanup(env.stop)
        peak = mock.patch.object(SP, "deepseek_peak", return_value=True)  # 這裡的金額都照尖峰算；分時段另外測
        peak.start()
        self.addCleanup(peak.stop)

    def use(self, model, prompt, cached, completion, purpose="chat", ts=NOW, n=1):
        with self.ctx.db:
            for _ in range(n):
                self.ctx.db.execute(
                    "INSERT INTO usage (ts, model, prompt, cached, completion, purpose, cached_known) "
                    "VALUES (?, ?, ?, ?, ?, ?, 1)", (int(ts), model, prompt, cached, completion, purpose))

    def spend(self, now=NOW):
        return SP.month_spend(self.ctx.db, now)

    def usd(self, acct, now=NOW):
        return self.spend(now)["accounts"][acct]["usd"]


class ByTheHourTests(Base):
    """每月上限的帳照每一筆發生的時間分尖峰／離峰，不是照現在、也不是一律照尖峰。"""

    def at(self, hour):  # 只有這個小時算尖峰，其他離峰（真的時段表另外測，test_brain_cost）
        return NOW - NOW % 86400 + hour * 3600

    def setUp(self):
        super().setUp()
        SP.deepseek_peak.side_effect = lambda ts=None: ts is None or int(ts) % 86400 // 3600 == 10

    def test_each_deepseek_row_uses_its_own_hour(self):
        self.use("deepseek-flash", 1_000_000, 0, 0, ts=self.at(10))
        peak = self.usd("deepseek", self.at(23))
        self.use("deepseek-flash", 1_000_000, 0, 0, ts=self.at(3))
        self.assertGreater(peak, 0)
        self.assertAlmostEqual(self.usd("deepseek", self.at(23)), peak * 1.5)

    def test_claude_is_the_same_all_day(self):
        self.use("claude-haiku-5-5", 1_000_000, 0, 0, ts=self.at(10))
        one = self.usd("claude", self.at(23))
        self.use("claude-haiku-5-5", 1_000_000, 0, 0, ts=self.at(3))
        self.assertAlmostEqual(self.usd("claude", self.at(23)), one * 2)


class PricingTests(Base):
    def test_claude_cache_is_ten_percent_of_input(self):
        self.use("claude-haiku-5-5", 1_000_000 // 10, 20_000, 10_000)  # 10 萬輸入（2 萬快取）＋1 萬輸出
        # (80000*0.10 + 20000*0.01 + 10000*0.50) / 1e6
        self.assertAlmostEqual(self.usd("claude"), 0.0132, places=6)

    def test_claude_long_input_whole_call_times_five(self):
        self.use("anthropic.claude-haiku-5-5", 150_000, 0, 1_000)
        self.assertAlmostEqual(self.usd("claude"), (150_000 * 0.10 + 1_000 * 0.50) / 1e6 * 5, places=6)
        self.assertEqual(self.spend()["accounts"]["claude"]["long_calls"], 1)

    def test_exactly_100k_is_not_long(self):
        self.use("buddy_haiku_effort", 100_000, 0, 0)
        self.assertAlmostEqual(self.usd("claude"), 0.01, places=6)

    def test_long_rule_is_per_call_not_per_month(self):
        self.use("claude-haiku-5-5", 60_000, 0, 0, n=2)  # 兩次各 6 萬：合計 12 萬也不套 ×5
        self.assertAlmostEqual(self.usd("claude"), 0.012, places=6)

    def test_deepseek_flash_miss_hit_output(self):
        self.use("deepseek-flash", 1_000_000, 500_000, 1_000_000)
        self.assertAlmostEqual(self.usd("deepseek"), 0.15 + 0.003 + 1.2, places=6)

    def test_deepseek_has_no_long_multiplier(self):
        self.use("deepseek-v4-pro", 200_000, 0, 0)
        self.assertAlmostEqual(self.usd("deepseek"), 0.06, places=6)

    def test_purpose_breakdown_uses_labels(self):
        self.use("deepseek-flash", 1_000_000, 0, 0, purpose="nightly")
        self.use("deepseek-flash", 1_000_000, 0, 0, purpose="reachout", n=2)
        rows = {label: (count, usd) for label, count, usd in self.spend()["accounts"]["deepseek"]["purposes"]}
        self.assertEqual(rows["夜間整理"][0], 1)
        self.assertEqual(rows["主動訊息"][0], 2)
        self.assertAlmostEqual(rows["主動訊息"][1], 0.6, places=6)


class ExcludeTests(Base):
    def test_unclassified_listed_not_capped(self):
        self.use("mystery-model", 1_000, 0, 500, n=3)
        out = self.spend()
        self.assertEqual(out["other"], [["mystery-model", 3, 4500]])
        self.assertEqual(out["accounts"]["claude"]["usd"], 0)
        self.assertEqual(out["accounts"]["deepseek"]["usd"], 0)
        # 面板可以把它歸到 DeepSeek，之後就算進去
        self.assertIn("DeepSeek", SP.panel_act(self.ctx.db, "model", {"model": "mystery-model", "account": "deepseek"}))
        self.assertGreater(self.usd("deepseek"), 0)
        self.assertEqual(self.spend()["other"], [])

    def test_eval_recorded_separately_not_capped(self):
        self.use("claude-haiku-5-5", 1_000_000, 0, 0, purpose="eval")
        SP.record_eval("claude-haiku-5-5", {"prompt_tokens": 1_000_000, "completion_tokens": 0}, "replay", now=NOW)
        SP.record_eval("deepseek-flash", {"prompt_tokens": 1_000_000, "completion_tokens": 0}, "replay", now=OCT)
        info = self.spend()["accounts"]["claude"]
        self.assertEqual(info["usd"], 0)
        self.assertAlmostEqual(info["eval_usd"], 1.0, places=6)  # 單次 100 萬輸入 ×5：每次 0.5
        self.assertEqual(info["eval_calls"], 2)
        self.assertEqual(info["pct"], 0)
        self.assertEqual(self.spend()["accounts"]["deepseek"]["eval_calls"], 0)  # 上個月的評測不算
        SP.panel_act(self.ctx.db, "cap_claude", "0.1")
        self.assertFalse(SP.stopped(self.ctx.db, "claude-haiku-5-5", NOW))  # 評測再多也不會停背景

    def test_previous_month_not_counted(self):
        self.use("deepseek-flash", 1_000_000, 0, 0, ts=OCT)
        self.assertEqual(self.usd("deepseek"), 0)
        self.assertAlmostEqual(self.usd("deepseek", OCT), 0.3, places=6)


class WarnTests(Base):
    def test_eighty_percent_once_per_month_then_resets(self):
        SP.panel_act(self.ctx.db, "cap_deepseek", "1")
        self.use("deepseek-flash", 0, 0, 700_000)  # $0.84 = 84%
        texts = SP.warn_due(self.ctx.db, NOW)
        self.assertEqual(len(texts), 1)
        self.assertIn("DeepSeek", texts[0])
        self.assertIn("84%", texts[0])
        self.assertIn("US$0.84／US$1", texts[0])
        self.assertEqual(SP.warn_due(self.ctx.db, NOW), [])  # 同一個月不再發
        self.use("deepseek-flash", 0, 0, 100_000)  # 再多也不再發
        self.assertEqual(SP.warn_due(self.ctx.db, NOW), [])
        self.use("deepseek-flash", 0, 0, 700_000, ts=DEC)  # 換月重來
        self.assertEqual(len(SP.warn_due(self.ctx.db, DEC)), 1)

    def test_under_eighty_no_warning_and_switch_off(self):
        SP.panel_act(self.ctx.db, "cap_claude", "1")
        self.use("claude-haiku-5-5", 0, 0, 1_400_000)  # $0.70
        self.assertEqual(SP.warn_due(self.ctx.db, NOW), [])
        self.use("claude-haiku-5-5", 0, 0, 400_000)  # $0.90
        SP.panel_act(self.ctx.db, "warn", False)
        self.assertEqual(SP.warn_due(self.ctx.db, NOW), [])
        SP.panel_act(self.ctx.db, "warn", True)
        self.assertEqual(len(SP.warn_due(self.ctx.db, NOW)), 1)

    def test_care_sends_through_notice_once(self):
        import line_care
        SP.panel_act(self.ctx.db, "cap_deepseek", "1")
        self.use("deepseek-flash", 0, 0, 800_000)
        sent = []

        async def deliver(channel, sender, text):
            sent.append((channel, sender, text))
        scheduler = types.SimpleNamespace(db=sqlite3.connect(":memory:"), webui=types.SimpleNamespace(context=self.ctx),
                                          deliver=deliver, hold=lambda *a: sent.append(("held",) + a[1:]))
        care = line_care.Care(scheduler)
        now = datetime.datetime.fromtimestamp(NOW)
        with mock.patch("line_deliver.standby_on", return_value=False):
            asyncio.run(care.spend_warn("owner-1", now))
            asyncio.run(care.spend_warn("owner-1", now))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][:2], ("line", "owner-1"))
        self.assertRegex(sent[0][2], r"^💰 本月 DeepSeek 花費到上限的 96%")


class StopTests(Base):
    def over_deepseek(self, ts=NOW):
        SP.panel_act(self.ctx.db, "cap_deepseek", "1")
        self.use("deepseek-flash", 0, 0, 1_000_000, ts=ts)  # $1.20 = 120%

    def add_day(self):
        start = LC._day_start(NOW) - 86400 + 12 * 3600
        with self.ctx.db:
            for i in range(2):
                self.ctx.db.execute("INSERT INTO archive VALUES (?, ?, 'user', ?, ?)",
                                    (f"m-{i}", "c1", f"今天去爬山第 {i} 段", int(start + i * 60)))

    def nightly(self, web, now=NOW, **kw):
        self.ctx._set_meta("nightly_day", "")
        self.ctx._set_meta("nightly_try", "0")
        with mock.patch.dict(line_memcheck._numbers, {"night_tokens": 150000, "night_llm_calls": 30}):
            return asyncio.run(self.ctx.nightly(web, now, **kw))

    def over_claude(self, ts=NOW):
        SP.panel_act(self.ctx.db, "cap_claude", "1")
        self.use("claude-haiku-5-5", 0, 0, 3_000_000, ts=ts)  # $1.50 = 150%

    def test_nightly_skipped_spend_cap(self):
        """背景整理走 Claude；Claude 到月上限就停，不改走 DeepSeek（DeepSeek 還有額度也一樣）。"""
        self.add_day()
        self.over_claude()
        web = FakeLLM()
        report = self.nightly(web)
        self.assertEqual(web.llm, [])  # 一次模型都沒叫（也沒改叫 DeepSeek）
        self.assertEqual(report["contradictions"], "skipped:spend_cap")
        self.assertEqual(report["night_budget"]["skipped"].get("contradictions"), "spend_cap")
        self.assertFalse(any(isinstance(v, str) and v.startswith("failed:") for v in report.values()))
        self.assertEqual(self.ctx._meta("nightly_day"), "2026-11-18")  # 確定性步驟照跑、今天算做過
        self.assertEqual(SP.skips(self.ctx.db, NOW).get("nightly"), 1)
        state = SP.panel_state(self.ctx.db, NOW)
        self.assertTrue(state["stopped"])
        self.assertIn(["夜間整理", 1], state["skips"])

    def test_month_cap_still_stops_her_wake_before_it_is_sent(self):
        """每天的額度改成提醒之後，每月上限照舊擋醒來那一輪；沒到就照常送。"""
        import dsh  # noqa: PLC0415
        import xl_host  # noqa: PLC0415
        turn = {"prompt": "醒來", "session_id": "s", "request_id": "r", "round": "wake", "author": "owner"}
        sent = []

        def urlopen(request, timeout=0):
            sent.append(timeout)
            raise OSError("stop here")
        brain = xl_host.DshTaskBrain(token="t")
        self.addCleanup(dsh.set_spend_target, None)
        dsh.set_spend_target(self.ctx.db)
        SP.panel_act(self.ctx.db, "cap_claude", "80")
        now = int(time.time())
        with mock.patch.object(xl_host.urllib.request, "urlopen", urlopen), \
                mock.patch.object(dsh, "gate_model", lambda *_a: "claude-haiku-5-5"):
            self.use("claude-haiku-5-5", 0, 0, 1_000_000, ts=now, n=100)  # US$50：每天的額度早就超過了
            brain.run(turn)
            self.assertEqual(sent, [xl_host.WAKE_TIMEOUT])
            self.use("claude-haiku-5-5", 0, 0, 1_000_000, ts=now, n=60)  # US$80
            got = brain.run(turn)
        self.assertTrue(got["capped"])
        self.assertEqual(len(sent), 1)

    def test_only_the_capped_account_stops(self):
        self.add_day()
        self.over_deepseek()  # DeepSeek 120%，Claude 0
        web = FakeLLM()  # 夜間整理用 Claude
        report = self.nightly(web)
        self.assertIn("contradict", web.llm)
        self.assertNotEqual(report.get("contradictions"), "skipped:spend_cap")
        self.assertFalse(SP.stopped(self.ctx.db, "claude-haiku-5-5", NOW))
        self.assertTrue(SP.stopped(self.ctx.db, "deepseek-flash", NOW))
        self.assertTrue(SP.stopped(self.ctx.db, None, NOW))  # 不知道模型：任一帳戶到上限就停

    def test_release_and_new_month(self):
        self.add_day()
        self.over_deepseek()
        self.assertTrue(SP.stopped(self.ctx.db, "deepseek-flash", NOW))
        self.assertIn("先放行", SP.panel_act(self.ctx.db, "release", "all", NOW))
        self.assertFalse(SP.stopped(self.ctx.db, "deepseek-flash", NOW))
        web = FakeLLM()
        report = self.nightly(web)
        self.assertIn("contradict", web.llm)
        self.assertNotEqual(report.get("contradictions"), "skipped:spend_cap")
        self.assertFalse(SP.panel_state(self.ctx.db, NOW)["stopped"])
        # 下個月：放行旗標不帶過去，但上個月的花費也不算 → 不停；這個月再超過才停
        self.assertFalse(SP.stopped(self.ctx.db, "deepseek-flash", DEC))
        self.use("deepseek-flash", 0, 0, 1_000_000, ts=DEC)
        self.assertTrue(SP.stopped(self.ctx.db, "deepseek-flash", DEC))
        self.assertFalse(SP.released(self.ctx.db, "deepseek", DEC))

    def test_background_work_still_stopped_occasion_is_hers(self):
        """夜間整理這類背景工作到上限照舊擋；今天是什麼日子只放進她的事實，不叫模型、不代她開口。"""
        import line_care
        import line_memory
        import xl_idle
        import xl_quick
        self.over_deepseek()
        webui = types.SimpleNamespace(context=self.ctx, model="deepseek-flash")
        care = line_care.Care(types.SimpleNamespace(db=sqlite3.connect(":memory:"), webui=webui))
        self.assertTrue(care.spend_stopped("nightly", "deepseek-flash", NOW))
        self.assertFalse(care.spend_stopped("nightly", "claude-haiku-5-5", NOW))
        self.assertEqual(SP.skips(self.ctx.db, NOW).get("nightly"), 1)
        self.assertIn("nightly", SP.STOPPED_WORK)
        now = datetime.datetime.fromtimestamp(NOW)
        sent = []

        async def proactive(owner, text, kind):
            sent.append((owner, text, kind))
        care.proactive = proactive
        ask = mock.AsyncMock(return_value="生日快樂！今天要開心喔")
        import line_facts
        line_facts.set_meta(self.ctx.db, "m1", fact_kind="yearly", event_date=now.strftime("%Y-%m-%d"))
        memories = mock.AsyncMock(return_value=[{"id": "m1", "content": f"他的生日是 {now.year}/{now.month}/{now.day}"}])
        with mock.patch.object(line_memory, "read_memories", memories), \
                mock.patch.object(xl_quick, "ask_text", ask):
            asyncio.run(care.occasions("owner-1", now))
        ask.assert_not_called()
        self.assertEqual(sent, [])
        self.assertEqual(xl_idle.occasions(care.db, NOW), [f"今天是這件事的日子：他的生日是 {now.year}/{now.month}/{now.day}"])
        self.assertEqual(xl_idle.occasions(care.db, NOW + 86400), [])  # 過了那天就沒有
        self.assertNotIn("occasion", SP.skips(self.ctx.db, NOW))


class DeepAndChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import app
        from test_line_lanes import CHANNEL, add_job, make_db
        from test_task_flow import FakeWebUI
        self.app, self.CHANNEL, self.add_job = app, CHANNEL, add_job
        self.db, self.path = make_db()
        app.set_research(self.db, "line", "owner-1", "on")
        self.archive = sqlite3.connect(":memory:")
        self.archive.executescript(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "CREATE TABLE usage (ts INTEGER NOT NULL, model TEXT NOT NULL, prompt INTEGER NOT NULL, cached INTEGER NOT NULL,"
            " completion INTEGER NOT NULL, purpose TEXT NOT NULL DEFAULT '', cached_known INTEGER NOT NULL DEFAULT 1);")
        SP.panel_act(self.archive, "cap_claude", "1")  # 深查用她現在的模型（Claude），看的是那一家的上限
        self.archive.execute("INSERT INTO usage VALUES (?, 'claude-haiku-5-5', 0, 0, 3000000, 'chat', 1)", (int(time.time()),))
        self.webui = FakeWebUI()
        self.webui.context = types.SimpleNamespace(db=self.archive)
        self.started = []
        self.original = app.answer_research

        async def fake_research(webui, model, question, *args):
            self.started.append(question)
            return app.DeepAnswer("研究報告")
        app.answer_research = fake_research

    async def asyncTearDown(self):
        task = self.app.DEEP_JOB["task"]
        if task and not task.done():
            await task
        self.app.DEEP_JOB["task"] = None
        self.app.answer_research = self.original
        self.db.close()
        os.unlink(self.path)

    async def test_deep_blocked_chat_not(self):
        app = self.app
        answer = await app.process(self.db, None, self.webui, None, self.CHANNEL,
                                   self.add_job(self.db, "d1", "/deep 電動車補助"), "t")
        self.assertEqual(answer, SP.DEEP_STOPPED)
        self.assertEqual(self.started, [])
        self.assertEqual(SP.skips(self.archive).get("research"), 1)
        chat = await app.process(self.db, None, self.webui, None, self.CHANNEL,
                                 self.add_job(self.db, "c1", "今天好冷喔"), "t")
        self.assertEqual(chat, app.LINE_CHAT_OFF)  # 聊天不受花費上限影響（LINE 一般聊天只回這句）
        SP.panel_act(self.archive, "release", "all")
        answer = await app.process(self.db, None, self.webui, None, self.CHANNEL,
                                   self.add_job(self.db, "d2", "/deep 電動車補助"), "t")
        self.assertNotEqual(answer, SP.DEEP_STOPPED)


class RecomputeTests(Base):
    def test_price_change_recomputes(self):
        self.use("deepseek-flash", 1_000_000, 0, 0)
        self.assertAlmostEqual(self.usd("deepseek"), 0.3, places=6)
        self.assertIn("存好", SP.panel_act(self.ctx.db, "price_deepseek", "0.6 0.01 2"))
        self.assertAlmostEqual(self.usd("deepseek"), 0.6, places=6)
        self.assertEqual(SP.prices(self.ctx.db)["deepseek"], [0.6, 0.01, 2.0, 0, 1])
        SP.panel_act(self.ctx.db, "price_deepseek", "default")
        self.assertAlmostEqual(self.usd("deepseek"), 0.3, places=6)

    def test_long_rule_editable(self):
        self.use("claude-haiku-5-5", 150_000, 0, 0)
        SP.panel_act(self.ctx.db, "price_claude", "0.10 0.01 0.50 200000 5")
        self.assertAlmostEqual(self.usd("claude"), 0.015, places=6)
        SP.panel_act(self.ctx.db, "price_claude", "0.10 0.01 0.50 100000 2")
        self.assertAlmostEqual(self.usd("claude"), 0.03, places=6)

    def test_per_model_price_row(self):
        self.use("claude-opus-5-5", 100_000, 0, 0)
        # Opus 有自己的預設價（$4／百萬輸入），以前沒有這列、被當 Haiku 算成 0.01（少算 40 倍）
        self.assertAlmostEqual(self.usd("claude"), 0.4, places=6)
        SP.panel_act(self.ctx.db, "price_claude-opus-5-5", "5 0.5 25 0 1")
        self.assertAlmostEqual(self.usd("claude"), 0.5, places=6)
        rows = SP.panel_state(self.ctx.db, NOW)["prices"]
        self.assertIn("claude-opus-5-5", [r[0] for r in rows])

    def test_opus_56_and_55_each_keep_their_own_price(self):
        """5.6 自己一列、5.5 那列留著；改 5.6 的價不會動到 5.5 的舊帳（帶前綴、日期的名稱也一樣）。"""
        self.assertEqual(SP.DEFAULT_PRICES["claude-opus-5-6"], [4.00, 0.20, 20.00, 0, 1])
        self.assertEqual(SP.DEFAULT_PRICES["claude-opus-5-5"], [4.00, 0.20, 20.00, 0, 1])
        self.use("claude-opus-5-6", 1_000_000, 500_000, 100_000)  # 0.5M×4 + 0.5M×0.2 + 0.1M×20
        self.assertAlmostEqual(self.usd("claude"), 4.1, places=6)
        SP.panel_act(self.ctx.db, "price_claude-opus-5-6", "7 0.7 70 0 1")
        table = SP.prices(self.ctx.db)
        for name in ("claude-opus-5-6", "global.anthropic.claude-opus-5-6", "claude-opus-5-7"):
            self.assertEqual(SP.price_of(table, name, "claude")[0], 7, name)
        for name in ("claude-opus-5-5", "anthropic.claude-opus-5-5", "claude-opus-5-5-20260901"):
            self.assertEqual(SP.price_of(table, name, "claude")[0], 4.0, name)
        self.assertEqual(SP.price_of(table, "anthropic.claude-sonnet-5-5", "claude")[0], 2.0)
        self.assertEqual(SP.price_of(table, "claude-haiku-5-5", "claude")[0], 0.10)

    def test_bad_prices_rejected(self):
        for bad in ("a b c", "1 2", "-1 0 0", "1 1 1 0 0", "nan 0 0"):
            self.assertRegex(SP.panel_act(self.ctx.db, "price_claude", bad), "格式|數字")
        self.assertEqual(SP.prices(self.ctx.db)["claude"], SP.DEFAULT_PRICES["claude"])

    def test_cap_change_recomputes_pct_and_stop(self):
        self.use("deepseek-flash", 0, 0, 5_000_000)  # $6
        self.assertEqual(self.spend()["accounts"]["deepseek"]["pct"], 60.0)
        self.assertFalse(SP.stopped(self.ctx.db, "deepseek-flash", NOW))
        SP.panel_act(self.ctx.db, "cap_deepseek", "5")
        self.assertEqual(self.spend()["accounts"]["deepseek"]["pct"], 120.0)
        self.assertTrue(SP.stopped(self.ctx.db, "deepseek-flash", NOW))
        SP.panel_act(self.ctx.db, "cap_deepseek", "0")  # 0＝不設上限
        self.assertFalse(SP.stopped(self.ctx.db, "deepseek-flash", NOW))
        self.assertRegex(SP.panel_act(self.ctx.db, "cap_deepseek", "abc"), "數字")
        self.assertRegex(SP.panel_act(self.ctx.db, "cap_deepseek", "5000"), "之間")

    def test_defaults(self):
        self.assertEqual(SP.cap(self.ctx.db, "claude"), SP.CAPS["claude"][1])  # 預設每月上限
        self.assertEqual(SP.cap(self.ctx.db, "deepseek"), 10)
        self.assertTrue(SP.warn_on(self.ctx.db))
        self.assertEqual(SP.DEFAULT_PRICES["claude"], [0.10, 0.01, 0.50, 100000, 5])
        self.assertEqual(SP.DEFAULT_PRICES["deepseek"], [0.30, 0.006, 1.2, 0, 1])


SAFE = re.compile(r"^[A-Za-z0-9_.:/\-]*$")


class EvalFileTests(Base):
    def check_numbers_only(self):
        lines = Path(self.eval_file).read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines)
        for line in lines:
            row = json.loads(line)
            self.assertEqual(set(row), {"ts", "model", "prompt_tokens", "completion_tokens", "cached_tokens", "label"})
            for key in ("ts", "prompt_tokens", "completion_tokens", "cached_tokens"):
                self.assertIsInstance(row[key], int)
            self.assertRegex(row["model"], SAFE)
            self.assertRegex(row["label"], SAFE)
        return lines

    def test_record_eval_numbers_only(self):
        usage = {"prompt_tokens": 1200, "completion_tokens": 80, "prompt_tokens_details": {"cached_tokens": 1000},
                 "content": "他的秘密", "messages": ["題目"]}
        self.assertTrue(SP.record_eval("claude-haiku-5-5", usage, "題目：秘密 replay", now=NOW))
        self.assertFalse(SP.record_eval("x", None, "y"))
        self.assertFalse(SP.record_eval("x", {"prompt_tokens": 0}, "y"))
        text = Path(self.eval_file).read_text(encoding="utf-8")
        self.assertNotIn("秘密", text)
        self.assertNotIn("題目", text)
        self.assertEqual(json.loads(self.check_numbers_only()[0])["cached_tokens"], 1000)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "archive.sqlite3-eval")))


class ByModelTests(Base):
    """每月上限跟著模型：Sonnet 180、150 提醒；Haiku 80；月中換回 Haiku 不會一換就停。"""

    def setUp(self):
        super().setUp()
        brain = mock.patch("ob_brain.model", return_value="claude-haiku-5-5")
        self.brain = brain.start()
        self.addCleanup(brain.stop)
        SP.panel_act(self.ctx.db, "cap_claude", "80")
        SP.panel_act(self.ctx.db, "cap_claude_sonnet", "180")
        SP.panel_act(self.ctx.db, "warn_claude_sonnet", "150")

    def gate(self, model):
        return SP.turn_gate(self.ctx.db, model, 0, NOW)[1]

    def spent(self, usd, model="claude-sonnet-5-6"):
        """讓這個月剛好花到 usd。"""
        self.ctx.db.execute("DELETE FROM usage")
        self.use(model, 0, 0, 1_000_000)
        one = self.usd("claude")
        self.ctx.db.execute("DELETE FROM usage")
        self.use(model, 0, 0, int(round(1_000_000 * usd / one)))
        self.assertAlmostEqual(self.usd("claude"), usd, places=2)

    def test_haiku_month_keeps_its_own_limit(self):
        self.spent(79, "claude-haiku-5-5")
        self.assertEqual(self.gate("claude-haiku-5-5"), "pass")
        self.spent(81, "claude-haiku-5-5")
        self.assertEqual(self.gate("claude-haiku-5-5"), "block")
        self.assertEqual(self.gate("claude-sonnet-5-6"), "pass")   # 這一次要用 Sonnet：看 180

    def test_sonnet_month_reminds_at_150_and_stops_at_180(self):
        self.brain.return_value = "claude-sonnet-5-6"
        self.spent(149)
        self.assertEqual(SP.warn_due(self.ctx.db, NOW), [])
        self.spent(151)
        self.assertIn("US$180", SP.warn_due(self.ctx.db, NOW)[0])
        self.assertEqual(SP.warn_due(self.ctx.db, NOW), [])
        self.assertEqual(self.gate("claude-sonnet-5-6"), "pass")
        self.spent(181)
        self.assertEqual(self.gate("claude-sonnet-5-6"), "block")
        self.assertEqual(SP.stopped_accounts(self.ctx.db, NOW), ["claude"])

    def test_back_to_haiku_in_the_same_month_does_not_stop_her(self):
        self.spent(120)
        self.assertEqual(self.gate("claude-haiku-5-5"), "pass")
        self.assertEqual(SP.cap(self.ctx.db, "claude", NOW + 40 * 86400), 80)   # 下個月就看 Haiku 的

    def test_evals_on_sonnet_do_not_change_the_limit(self):
        self.use("claude-sonnet-5-6", 0, 0, 1000, purpose="eval")
        self.assertEqual(SP.cap(self.ctx.db, "claude", NOW), 80)

    def test_deepseek_has_nothing_to_do_with_it(self):
        self.brain.return_value = "claude-sonnet-5-6"
        self.assertEqual(SP.cap(self.ctx.db, "deepseek", NOW), 10)

    def test_the_page_shows_all_three_numbers_and_which_one_counts(self):
        row = SP.panel_state(self.ctx.db, NOW)["accounts"][0]
        self.assertEqual((row["cap_key"], row["cap"], [c[4] for c in row["caps"]]), ("claude", 80, [80, 180, 150]))
        self.brain.return_value = "claude-sonnet-5-6"
        row = SP.panel_state(self.ctx.db, NOW)["accounts"][0]
        self.assertEqual((row["cap_key"], row["cap"]), ("claude_sonnet", 180))


class PanelTests(Base):
    def test_the_panel_has_card_and_routes(self):
        import line_control_page
        source = line_control_page.PAGE
        self.assertIn("💰 本月花費", source)
        self.assertIn("drawSpend(S.spend)", source)
        for op in ("spend_release", "spend_warn", 'save("spend_"+k' if source is line_control_page.PAGE
                   else "spend_cap_${a.key}", "spend_price_", "spend_model", "這個月先放行", "到上限，先停了"):
            self.assertIn(op, source)

    def test_web_panel_state_and_act_route(self):
        import line_web_panel
        web = types.SimpleNamespace(context=self.ctx)
        msg = asyncio.run(line_web_panel.act(None, web, "u", {"op": "spend_cap_claude", "value": "5"}, {}))
        self.assertIn("5", msg)
        self.assertEqual(SP.cap(self.ctx.db, "claude"), 5)
        asyncio.run(line_web_panel.act(None, web, "u", {"op": "spend_price_claude", "value": "1 0.1 5"}, {}))
        self.assertEqual(SP.prices(self.ctx.db)["claude"][:3], [1, 0.1, 5])
        msg = asyncio.run(line_web_panel.act(None, web, "u", {"op": "spend_release", "value": "all"}, {}))
        self.assertIn("先放行", msg)
        self.assertIn('"spend": line_spend.panel_state(', Path(line_web_panel.__file__).read_text(encoding="utf-8"))
        state = SP.panel_state(self.ctx.db, NOW)
        self.assertEqual([a["key"] for a in state["accounts"]], ["claude", "deepseek"])
        self.assertEqual(state["accounts"][0]["cap"], 5)
        self.assertIsNone(SP.panel_state(None))


if __name__ == "__main__":
    unittest.main()

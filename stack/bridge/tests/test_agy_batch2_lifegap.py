"""修過的幾個洞，不能再退回去：
- xl-host ArchiveUsageSink、dsh.set_usage_sink 雙向接通用量記錄與 $80 花費上限
- line_ownlife／line_heartbeat 改傳 "off"
- app.xl_after_steps["inner"] 走大腦回完一樣更新心情
- 同日自動重試共用 NightBudget、關窗重試不洗掉當日真實用量
全部在暫存 SQLite／假身執行，不碰線上資料庫或真實網路。"""

import asyncio
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
BRIDGE = TESTS.parent
STACK = BRIDGE.parent
for _p in (TESTS, BRIDGE, STACK):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app  # noqa: E402
import dsh  # noqa: E402
import line_context as LC  # noqa: E402
import line_heartbeat as HB  # noqa: E402
import line_inner  # noqa: E402
import line_mood  # noqa: E402
import line_nightly as N  # noqa: E402
import line_spend  # noqa: E402
import xl_host  # noqa: E402
import xl_mind  # noqa: E402
import xl_turn  # noqa: E402
from test_line_lanes import make_db  # noqa: E402
from test_memfix_k1 import FakeLLM, NOW, numbers  # noqa: E402


class XlHostUsageSinkAndCapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.arch_path = Path(self.tmp.name) / "line_archive.sqlite3"
        self.sink = xl_host.ArchiveUsageSink(self.arch_path)
        self.addCleanup(self.sink.close)
        dsh.set_usage_sink(self.sink.record_usage)
        self.addCleanup(dsh.set_usage_sink, None)
        dsh._LAST_MODEL.clear()

    def test_sink_records_ob_chat_and_backup_to_archive_and_month_spend(self):
        self.assertIs(dsh._SPEND_TARGET, self.sink)
        turn = xl_turn.TurnFlow()
        turn._record({"model": "claude-haiku-5-5",
                      "usage": {"input": 100, "output": 50, "cache_read": 2000, "cache_write": 300}})
        turn._record({"model": "deepseek-flash", "backup": True,
                      "usage": {"input": 80, "output": 20}})
        rows = self.sink.db.execute(
            "SELECT purpose, task, model, prompt, cached, cache_write, completion FROM usage ORDER BY rowid"
        ).fetchall()
        self.assertEqual(rows, [
            ("ob-chat", "dsh", "claude-haiku-5-5", 2400, 2000, 300, 50),
            ("ob-backup", "dsh", "deepseek-flash", 80, 0, 0, 20),
        ])
        spend = line_spend.month_spend(self.sink.db, include_eval=False)["accounts"]
        # 原本只看 >0；改成照價目表算出來的金額（含快取寫入多收 25%），算錯欄位就會對不上
        table = line_spend.prices(self.sink.db)
        hk = line_spend.price_of(table, "claude-haiku-5-5", "claude")
        ds = line_spend.price_of(table, "deepseek-flash", "deepseek")
        want_claude = ((2400 - 2000) * hk[0] + 2000 * hk[1] + 50 * hk[2]
                       + 300 * hk[0] * line_spend.CACHE_WRITE_EXTRA) / 1e6
        want_deepseek = (80 * ds[0] + 20 * ds[2]) / 1e6 * line_spend.time_rate("deepseek", time.time())  # 離峰半價
        self.assertAlmostEqual(spend["claude"]["usd"], want_claude, delta=6e-7)  # month_spend 只留 6 位小數
        self.assertEqual((spend["claude"]["calls"], spend["claude"]["tokens"]), (1, 2450))
        self.assertAlmostEqual(spend["deepseek"]["usd"], want_deepseek, delta=6e-7)
        self.assertEqual((spend["deepseek"]["calls"], spend["deepseek"]["tokens"]), (1, 100))

    def test_dsh_task_brain_enforces_cap_without_http(self):
        # 塞入遠超用 Sonnet 的月份上限（$180）的用量
        now = time.time()
        with self.sink.db:
            self.sink.db.execute(
                "INSERT INTO usage (ts, model, prompt, cached, completion, purpose, cached_known, cache_write, task) "
                "VALUES (?, 'claude-sonnet-5-5', 500000000, 0, 1000000, 'chat', 1, 0, '')",
                (int(now),),
            )
        calls = []

        def fake_urlopen(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("capped main brain must not hit HTTP")

        turn = {"prompt": "哈囉", "session_id": "ob-xl-main", "request_id": "xlh-discord-cap1", "author": "owner"}
        with mock.patch("xl_host.urllib.request.urlopen", side_effect=fake_urlopen):
            out = xl_host.DshTaskBrain("http://127.0.0.1:9", profile="main", token="k" * 40).run(turn)
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_class"], "cap")
        self.assertTrue(out["capped"])
        self.assertEqual(calls, [])

        # Host._fail_line 應直接送出上限說明給使用者
        class CapBrain:
            def run(self, _turn):
                return xl_host.DshTaskBrain("http://127.0.0.1:9", profile="main", token="k" * 40).run(_turn)

        host = xl_host.Host(CapBrain(), owner_ids=["U1"])
        host.receive({"channel": "discord", "chat": "room-1", "sender": "U1",
                      "message_id": "cap1", "text": "哈囉"})
        host.process_one()
        outbox = host.take("discord", wait=0)
        self.assertEqual(len(outbox), 1)
        self.assertIn("上限", outbox[0]["text"])


class XlAfterMoodTests(unittest.TestCase):
    """大腦 xl_after step 'inner' 會跑 line_inner.after_turn。
    收尾那步不再花一次模型錢算心情、程式也不替她寫心情。"""

    def setUp(self):
        self.db, self.path = make_db()
        self.addCleanup(lambda: (self.db.close(), os.path.exists(self.path) and os.unlink(self.path)))

    def test_xl_after_inner_no_mood_model_call_and_no_program_mood(self):
        line_inner.set_setting(self.db, "owner-1", "selfmem", "off")
        calls = []

        class FakeWeb:
            context = None

            async def call(self, _method, path, **kwargs):
                if path == "/api/chat/completions":
                    calls.append(kwargs["json"])
                    content = json.dumps({
                        "dv": 0.15, "da": 0.15, "label": "開心",
                        "user_state": "平常", "evidence": "順利收工",
                        "cause": "聽到好消息", "self": [], "rows": [],
                    }, ensure_ascii=False)
                    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 50, "completion_tokens": 20}}
                return {}

        steps = app.xl_after_steps(self.db, FakeWeb())
        row = {"rid": "xlh-discord-mood1", "channel": "discord", "chat": "c1",
               "sender": "owner-1", "prompt": "我今天順利收工了！", "answer": "太讚了吧，辛苦你囉。", "at": time.time()}
        steps["inner"](row)
        asyncio.run(steps["mind"](row))
        # 每輪叫一次整理員（她的事／他的事／我們的事）；心情不再另外叫模型
        extract = [c for c in calls if c["messages"][0]["content"] == __import__("xl_sort").SYSTEM]
        self.assertEqual(len(extract), 1)
        self.assertEqual(len(calls) - len(extract), 0)
        self.assertEqual(line_mood.events(self.db, "owner-1"), [])  # 收尾不能自己開、自己判斷


class NightlyRetryBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_same_day_retry_shares_budget_and_post_window_keeps_stats(self):
        # 1. 模擬今日 05:30 已經記過 6 次、128,000 tokens 的 nightly usage，且上次報告已存在
        with self.ctx.db:
            self.ctx.db.execute(
                "INSERT INTO usage (ts, model, prompt, cached, completion, purpose, cached_known, cache_write, task) "
                "VALUES (?, 'claude-haiku-5-5', 120000, 0, 8000, 'nightly', 1, 0, 'contradict')",
                (int(NOW) - 600,),
            )
            self.ctx.db.execute(
                "INSERT INTO nightly_runs VALUES (?, ?, ?)",
                (time.strftime("%Y-%m-%d", time.localtime(NOW)), int(NOW) - 600,
                 json.dumps({"night_budget": {"calls": 6, "tokens": 128000, "limit_calls": 30,
                                              "limit_tokens": 150000, "estimated": 0, "window": "open",
                                              "skipped": {"contradictions": "budget"}}})),
            )
        # 一輪高用量的 retry（還剩 22,000 tokens，剛好夠送一次矛盾掃描）：只允許至多 1 次即停，絕不再重開 15 萬
        with self.ctx.db:  # 上週有日記：夜間不代寫，第一個模型步驟是矛盾掃描
            self.ctx.db.execute("INSERT INTO diary (day, text, ts) VALUES (?, '測試', 0)", (N.last_week(NOW)[1],))
        web = FakeLLM(usage={"prompt_tokens": 17500, "completion_tokens": 5500})
        with numbers(night_tokens=150000, night_llm_calls=30, k_window_end=10):
            report = asyncio.run(N.run(self.ctx, web, NOW))
        self.assertEqual(web.llm, ["contradict"])  # 第 1 次即把今日累計推到 151,000 >= 150,000，後續全 skipped:budget
        self.assertGreaterEqual(report["night_budget"]["tokens"], 150000)

        # 2. 過了補跑時段（10:30，k_window_end=10）重跑：保留今天早上既有 calls/tokens，不能洗成 0/0
        after_window = time.mktime((2026, 11, 18, 10, 30, 0, 0, 0, -1))
        with numbers(night_tokens=150000, night_llm_calls=30, k_window_end=10):
            report_closed = asyncio.run(N.run(self.ctx, FakeLLM(), after_window))
        self.assertGreater(report_closed["night_budget"]["calls"], 0)
        self.assertGreaterEqual(report_closed["night_budget"]["tokens"], 150000)
        self.assertEqual(report_closed["night_budget"]["window"], "closed")


if __name__ == "__main__":
    unittest.main()

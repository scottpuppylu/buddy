"""用量記帳補漏。

以前漏掉的（不能再發生）：
- 夜間整理 N 次模型呼叫，usage 表只記到掛了 @tagged 的那幾次（整併判斷、情節小卡、稱呼候選都沒記）。
- usage 沒有 task 欄，分不出是夜間的哪個工作；換備案的那次記不出實際模型。
- 補重要度記成「記憶整理」（memory），其實只有夜間會跑。
- DSH 的 /task 回應帶了 usage 和 model，bridge 沒記。
- 背景花費沒記，每月上限就不會因為背景工作生效。
用真的 xl_quick.Direct（httpx MockTransport 當供應商）和真的 LineContext；資料庫放系統暫存區。"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import dsh as dsh_client  # noqa: E402
import line_aliases  # noqa: E402
import line_context as LC  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_memreuse  # noqa: E402
import line_nightly as N  # noqa: E402
import line_spend  # noqa: E402
import line_usage  # noqa: E402
import xl_base as W  # noqa: E402
import xl_errors  # noqa: E402
import xl_quick  # noqa: E402

DAY = 86400
# 用量紀錄的時間是真的現在（record_usage 沒帶 now），月花費照月份算：測試時間也用現在；夜間用 force（手動跑）不受時段影響
NOW = float(int(time.time()))
USAGE = {"prompt_tokens": 1000, "completion_tokens": 100}


def memory(mid, content, path="line/shared/episodes", days_ago=3):
    at = int(NOW) - days_ago * DAY
    return {"id": mid, "content": content, "path": path, "type": "context", "created_at": at, "updated_at": at}


MEMS = [memory("e1", "一起去爬山，走到山頂看夕陽"), memory("e2", "爬山回來一起吃了牛肉麵"),
        memory("p1", "喜歡爬山", "line/preferences"), memory("p2", "住在台中", "line/preferences")]


class Providers:
    """假的模型供應商（Anthropic Messages／DeepSeek 相容端點）：照系統提示詞回 JSON，帶固定 usage。
    fail＝前幾次呼叫回 HTTP 529。"""

    def __init__(self, fail=0):
        self.fail = fail
        self.sent = []  # (kind, model)

    def handler(self, request):
        body = json.loads(request.content)
        native = request.url.path.endswith("/messages")
        system = body.get("system") if native else body["messages"][0]["content"]
        if isinstance(system, list):
            system = "".join(part.get("text") or "" for part in system)
        kinds = ((N.CONTRADICT_PROMPT, "contradict", {"pairs": []}), (LC.RATE_PROMPT, "rate", {"scores": []}),
                 (line_aliases.PROMPT, "aliases", {"groups": []}))
        kind, reply = next(((k, r) for p, k, r in kinds if system.startswith(p[:10])), ("other", {}))
        self.sent.append((kind, body["model"]))
        if self.fail:
            self.fail -= 1
            return httpx.Response(529, text="overloaded")
        text = json.dumps(reply, ensure_ascii=False)
        if native:
            return httpx.Response(200, json={"content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                                             "usage": {"input_tokens": 1000, "output_tokens": 100}})
        return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                                         "usage": dict(USAGE)})


class Host(W.Host):
    """記憶清單固定給這四條；其他照真的。"""

    async def call(self, method, path, **kwargs):
        if method == "GET" and path.startswith("/api/v1/memories"):
            return [dict(m) for m in MEMS]
        return await super().call(method, path, **kwargs)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.owui = Providers()
        self.switches = mock.patch.dict(line_memreuse._on, {"alias_suggest": True})
        self.switches.start()
        self.addCleanup(self.switches.stop)
        self.numbers = mock.patch.dict(line_memcheck._numbers, {"night_tokens": 150000, "night_llm_calls": 30})
        self.numbers.start()
        self.addCleanup(self.numbers.stop)

    def add_day(self, day_ago=1, n=2):
        start = LC._day_start(NOW) - day_ago * DAY + 12 * 3600
        with self.ctx.db:
            for i in range(n):
                self.ctx.db.execute("INSERT INTO archive VALUES (?, ?, 'user', ?, ?)",
                                    (f"m{day_ago}-{i}", "c1", f"今天去爬山第 {i} 段", int(start + i * 60)))

    async def _with_webui(self, work):
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.owui.handler)) as http:
            web = Host(http, context=self.ctx, model="buddy_haiku_effort",
                       quick=xl_quick.Direct(http, keys={"anthropic": "test", "deepseek": "test"}))
            self.addCleanup(lambda: web._xl and web._xl.close())  # 本機記憶庫也在這個暫存資料夾
            return await work(web)

    def run_nightly(self, now=NOW):
        self.ctx._set_meta("nightly_day", "")
        self.ctx._set_meta("nightly_try", "0")
        return asyncio.run(self._with_webui(lambda web: self.ctx.nightly(web, now, force=True)))

    def rows(self):
        return self.ctx.db.execute("SELECT model, purpose, task, prompt, completion FROM usage ORDER BY rowid").fetchall()


class NightlyTests(Base):
    def test_every_nightly_call_is_recorded(self):
        """修前：只有掛 @tagged 的步驟記得到（稱呼候選漏記）。修後：usage 筆數＝夜間上限記的呼叫次數。"""
        self.add_day(1)
        report = self.run_nightly()
        calls = report["night_budget"]["calls"]
        kinds = [k for k, _ in self.owui.sent]
        self.assertIn("aliases", kinds)
        rows = self.rows()
        self.assertEqual(len(rows), calls)
        self.assertEqual(len(rows), len(self.owui.sent))
        self.assertEqual({r[1] for r in rows}, {"nightly"})  # 補重要度也記成夜間整理，不是 memory
        tasks = [r[2] for r in rows]
        for task in ("contradict", "rate", "aliases"):
            self.assertIn(task, tasks)

    def test_model_column_is_the_model_actually_sent(self):
        """夜間整理的每一步都用她現在的模型；usage 的 model 欄要對得上真的送出的模型。"""
        self.add_day(1)
        self.run_nightly()
        self.assertEqual([(r[0], r[2]) for r in self.rows() if r[2] == "aliases"],
                         [(m, "aliases") for k, m in self.owui.sent if k == "aliases"])
        self.assertIn("aliases", [k for k, _m in self.owui.sent])
        self.assertEqual({m for _k, m in self.owui.sent}, {xl_quick.ob_brain.model()})

    def test_backup_attempt_recorded_with_backup_model(self):
        """主要模型 529 → 換備案：成功的備案那次記一筆，model 是備案模型、task 照原工作。"""
        self.owui.fail = 1 + xl_errors.MAX_RETRIES  # 同一個模型先重試，都忙才換備案

        async def work(web):
            with line_usage.purpose("nightly"):
                return await xl_quick.ask_json(web, None, line_aliases.PROMPT, {"items": []},
                                                  300, cheap=True, need={"groups": list}, task="aliases")
        with mock.patch.object(xl_errors, "backoff", lambda *a, **k: 0.0):
            asyncio.run(self._with_webui(work))
        self.assertEqual(len(self.owui.sent), 2 + xl_errors.MAX_RETRIES)
        backup = self.owui.sent[-1][1]
        self.assertNotEqual(self.owui.sent[0][1], backup)
        self.assertEqual(self.rows(), [(backup, "nightly", "aliases", 1000, 100)])


    def test_new_nightly_steps_are_tagged(self):
        for fn in (line_aliases.nightly, LC.LineContext.rate_unrated):
            self.assertTrue(hasattr(fn, "__wrapped__"), fn.__qualname__)


class SpendTests(Base):
    def test_month_spend_reads_background_rows_with_task_label(self):
        self.add_day(1)
        self.run_nightly()
        spend = line_spend.month_spend(self.ctx, NOW)
        labels = {label for label, _, _ in spend["accounts"]["claude"]["purposes"]}
        self.assertIn("夜間整理・稱呼候選", labels)
        self.assertIn("夜間整理・重要度評分", labels)
        self.assertGreater(spend["accounts"]["claude"]["usd"], 0)
        self.assertEqual(spend["accounts"]["claude"]["calls"], len(self.rows()))

    def test_background_spend_trips_the_monthly_cap(self):
        """背景花費記進帳以後會讓上限生效：上限設很低，第一晚的花費就到頂，第二晚的模型步驟記 skipped:spend_cap。"""
        self.ctx._set_meta("spend_cap_claude", "0.0001")
        self.add_day(2)
        first = self.run_nightly()
        self.assertGreater(first["night_budget"]["calls"], 0)
        self.assertTrue(line_spend.stopped(self.ctx.db, "claude-haiku-5-5", NOW))
        sent = len(self.owui.sent)
        self.add_day(1)
        second = self.run_nightly(NOW + 60)
        self.assertEqual(len(self.owui.sent), sent)  # 第二晚一次模型都沒叫
        self.assertIn("spend_cap", set(second["night_budget"]["skipped"].values()))

    def test_old_table_without_task_column_still_records(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE usage (ts INTEGER NOT NULL, model TEXT NOT NULL, prompt INTEGER NOT NULL, "
                   "cached INTEGER NOT NULL, completion INTEGER NOT NULL, purpose TEXT NOT NULL DEFAULT '', "
                   "cached_known INTEGER NOT NULL DEFAULT 1, cache_write INTEGER NOT NULL DEFAULT 0)")
        LC.LineContext.record_usage(types.SimpleNamespace(db=db), "claude-haiku-5-5", USAGE, NOW,
                                    purpose="nightly", task="episodes")
        self.assertEqual(db.execute("SELECT model, purpose, prompt FROM usage").fetchall(),
                         [("claude-haiku-5-5", "nightly", 1000)])
        self.assertEqual(len(line_spend._usage(db, NOW - 10, NOW + 10)[0]), 7)

    def test_status_groups_dsh(self):
        import line_control_status
        self.assertIn("dsh", dict(line_control_status.GROUPS)["電腦工作"])


DSH_OK = {"ok": True, "text": "做好了", "finishReason": "stop", "model": "deepseek-flash",
          "usage": {"input": 300, "output": 50, "cache_read": 1200, "cache_write": 0, "reasoning": 0, "steps": 2,
                    "estimated": False}}


class DshTests(Base):
    def setUp(self):
        super().setUp()
        dsh_client.set_usage_sink(self.ctx.record_usage)
        self.addCleanup(dsh_client.set_usage_sink, None)

    def task(self, payload, status=200, purpose=None):
        async def go():
            transport = httpx.MockTransport(lambda request: httpx.Response(status, json=payload))
            async with httpx.AsyncClient(transport=transport) as http:
                client = dsh_client.Dsh(http, "http://dsh", token="t" * 40)
                if purpose is None:
                    return await client.task("幫我查", "s1")
                with line_usage.purpose(purpose):
                    return await client.task("幫我查", "s1")
        return asyncio.run(go())

    def test_reply_usage_recorded(self):
        """修前：DSH 回覆的用量完全沒記。修後：記一筆 purpose=dsh、model=實際模型、輸入含快取。"""
        self.assertEqual(self.task(DSH_OK), "做好了")
        self.assertEqual(self.rows(), [("deepseek-flash", "dsh", "dsh", 1500, 50)])
        cached = self.ctx.db.execute("SELECT cached, cached_known FROM usage").fetchone()
        self.assertEqual(cached, (1200, 1))
        labels = {label for label, _, _ in line_spend.month_spend(self.ctx)["accounts"]["deepseek"]["purposes"]}
        self.assertIn("電腦工作（DSH）", labels)

    def test_deep_research_keeps_its_purpose(self):
        self.task(DSH_OK, purpose="deep")
        self.assertEqual(self.rows(), [("deepseek-flash", "deep", "dsh", 1500, 50)])

    def test_duplicate_and_empty_not_recorded(self):
        self.task({**DSH_OK, "duplicate": True})
        self.task({**DSH_OK, "usage": {"input": 0, "output": 0, "steps": 0}})
        self.assertEqual(self.rows(), [])

    def test_failed_task_with_usage_still_recorded(self):
        payload = {"ok": False, "error": "boom", "model": "deepseek-flash",
                   "usage": {"input": 10, "output": 5, "cache_read": 0, "cache_write": 0, "estimated": True}}
        with self.assertRaises(dsh_client.DshError):
            self.task(payload, status=500)
        self.assertEqual(self.rows(), [("deepseek-flash", "dsh", "dsh_estimated", 10, 5)])

    def test_no_sink_no_record(self):
        dsh_client.set_usage_sink(None)
        self.task(DSH_OK)
        self.assertEqual(self.rows(), [])

    def test_app_wires_sink(self):
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        self.assertIn("dsh_client.set_usage_sink(context.record_usage)", source)  # 不看有沒有 Open WebUI


if __name__ == "__main__":
    unittest.main()

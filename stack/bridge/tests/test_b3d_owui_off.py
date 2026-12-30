"""沒有 WEBUI_*、18300 不通時，排程照樣動，她照樣能主動開口、
桌寵照樣聊、記憶照樣長、健康警示不亂叫。

真的 Scheduler、真的功能宿主 xl_base.Host、真的 LineContext 和本機記憶庫；LINE／Discord／模型是 MockTransport。
任何一次打到 18300 都記下來，最後要是 0。
"""
import asyncio
import contextlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import app  # noqa: E402
import her_name  # noqa: E402
import line_care  # noqa: E402
import line_context as LC  # noqa: E402
import line_deliver  # noqa: E402
import line_evals  # noqa: E402
import line_idle  # noqa: E402
import line_memory_backup as B  # noqa: E402
import line_nightly  # noqa: E402
import social_feed  # noqa: E402
import xl_host  # noqa: E402
import xl_idle  # noqa: E402
import xl_base  # noqa: E402
import xl_quick  # noqa: E402
from test_g3a1_schedule_host import (CHAT, NOW, OWNER, SETTINGS, Wire, add_reminder, database, due_now,  # noqa: E402
                                     run)
from test_line_care import FakeBooster  # noqa: E402
from web_boost import TAIPEI  # noqa: E402


class OffWire(Wire):
    """18300 不通；Anthropic 回固定一句；其他（Discord、健康檢查）照 Wire。"""

    def __init__(self):
        super().__init__()
        self.owui, self.model_calls, self.reply = [], 0, "生日快樂啦，今天你最大"

    def handler(self, request):
        if request.url.port == 18300:
            self.owui.append(str(request.url.path))
            raise httpx.ConnectError("18300 down", request=request)
        if request.url.path.endswith(("/health", "/healthz")):
            return httpx.Response(200, json={"ok": True})
        if request.url.host == "api.anthropic.com":
            self.model_calls += 1
            return httpx.Response(200, json={
                "id": "m", "model": "claude-haiku-5-5", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": self.reply}], "usage": {"input_tokens": 1, "output_tokens": 1}})
        return super().handler(request)


class Off(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith("WEBUI_") and k not in ("XL_MEM_DB", "LINE_ARCHIVE")}
        self.enterContext(mock.patch.dict(os.environ, {**clean, "DB_PATH": str(self.dir / "line.sqlite3")}, clear=True))
        self.enterContext(mock.patch.object(line_deliver, "STANDBY_ON", None))
        self.enterContext(mock.patch.object(line_care, "WATCHDOG_LOG", os.devnull))
        self.enterContext(mock.patch.object(B, "FOLDER", self.dir / "backups"))
        self.ctx = LC.LineContext(str(self.dir / "line_archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.wire = OffWire()
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.wire.handler))
        self.host = xl_base.Host(self.http, context=self.ctx, quick=xl_quick.Direct(self.http, keys={"anthropic": "test", "deepseek": ""}))
        self.addCleanup(lambda: asyncio.run(self.host.close()))
        self.db = database(line_owner=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS chats (channel TEXT NOT NULL, sender TEXT NOT NULL, "
                        "chat_id TEXT NOT NULL, PRIMARY KEY(channel, sender))")  # 正式的在 app.open_db
        self.addCleanup(self.db.close)
        self.assertFalse(self.host.online)

    def tearDown(self):
        self.assertEqual(self.wire.owui, [], "打到 18300 了")

    def go(self, body):
        return run(self.db, body, web=self.host, wire=self.wire, quiet=False)

    def remember(self, *texts):
        async def add():
            for text in texts:
                await self.host.add_memory(text)
        asyncio.run(add())

    def tick(self, now, **care):
        """跑一輪完整的 tick；care 裡列的才照真的做，其他背景工作換成不動。"""
        async def body(s):
            s.care._last_health = s.care._last_spend = time.time()
            s.care._last_alert = 0 if care.get("alerts") else time.time()
            s.care.start_daily = lambda *a: None
            with mock.patch.object(line_evals, "maybe_run", lambda *a: None), \
                    mock.patch.object(line_idle, "kick", lambda *a: None), \
                    mock.patch.object(social_feed, "kick", lambda *a: None):
                await s.tick(now)
                for _ in range(100):  # 生日、月回顧在自己的 task（Lanes）
                    if not any(s.lanes.busy(name) for name in ("care:occasions", "care:review")):
                        break
                    await asyncio.sleep(0.02)
            return s
        return self.go(body)[2]


class Schedules(Off):
    """逐項看有沒有照樣動。"""

    def test_01_reminders_and_weekly(self):
        monday = datetime(2026, 12, 14, 9, 0, tzinfo=TAIPEI)
        add_reminder(self.db, "倒垃圾", monday.timestamp(), repeat="weekly", origin="discord")
        add_reminder(self.db, "繳電話費", due_now(monday))
        self.tick(monday + timedelta(seconds=30))
        sent = " ".join(self.wire.texts(CHAT))
        self.assertIn("倒垃圾", sent)
        self.assertIn("繳電話費", sent)
        due = self.db.execute("SELECT due FROM reminders WHERE repeat='weekly'").fetchone()[0]
        self.assertEqual(datetime.fromtimestamp(due, TAIPEI), monday + timedelta(days=7))

    def test_02_weekly_report(self):
        self.tick(datetime(2026, 12, 20, 20, 5, tzinfo=TAIPEI))
        report = [t for t in self.wire.texts() if her_name.HER + "週報" in t]
        self.assertEqual(len(report), 1)

    def test_03_price_alert(self):
        self.host.booster = FakeBooster(1450)
        with self.db:
            self.db.execute("INSERT INTO price_alerts (channel, sender, symbol, label, op, target, created_at) "
                            "VALUES ('line',?,'2330.TW','台積電','above',1400,0)", (OWNER,))
        self.tick(NOW, alerts=True)
        self.assertEqual(len([t for t in self.wire.texts(CHAT) if "台積電" in t]), 1)

    def test_04_birthday(self):
        import xl_bond  # noqa: PLC0415
        xl_bond.add(self.db, OWNER, "him", "使用者的生日是 11 月 15 日", day="2026-11-15", yearly=True, check_standby=False)
        self.tick(NOW)
        self.assertEqual(self.wire.texts(CHAT), [])  # 不代她祝賀：只讓她知道今天是什麼日子
        self.assertEqual(self.wire.model_calls, 0)
        self.assertIn("使用者的生日是 11 月 15 日", self.db.execute(
            "SELECT value FROM xl_idle_state WHERE key='occasions'").fetchone()[0])

    def test_05_month_review(self):
        self.remember("他喜歡拉麵")
        self.tick(datetime(2026, 12, 1, 20, 5, tzinfo=TAIPEI))
        self.assertEqual(self.wire.texts(CHAT), [])  # 不用她的名義傳，只讓她知道
        self.assertIn("拉麵", xl_idle.left_facts(self.db).get("month_kept", ""))

    def test_06_health_is_quiet_with_18300_down_and_watchdog_still_speaks(self):
        token = self.dir / "host-token.txt"
        token.write_text("t" * 40, encoding="utf-8")
        log = self.dir / "watchdog.log"
        now = datetime.now(TAIPEI)

        async def body(s):
            with mock.patch.object(xl_host, "TOKEN_PATH", token):
                for _ in range(4):
                    await s.care.health(NOW)
                quiet = list(self.wire.texts())
                log.write_text("".join(
                    f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now.timestamp() - m * 60))} "
                    "bridge=down action=restart(bridge)\n" for m in (40, 25, 5)), encoding="utf-8")
                with mock.patch.object(line_care, "WATCHDOG_LOG", str(log)):
                    await s.care.health(now)
            return quiet
        _, _, quiet = self.go(body)
        self.assertEqual(quiet, [])
        self.assertTrue(any("看門狗重新啟動了 3 次" in t for t in self.wire.texts(SETTINGS)))

    def test_07_weekly_eval_starts(self):
        started = []

        async def body(s):
            s.care._last_health = s.care._last_alert = s.care._last_spend = time.time()
            s.care.start_daily = lambda *a: None
            day = line_evals.settings(self.db)["day"]
            now = datetime(2026, 12, 14, line_evals.HOUR, 5, tzinfo=TAIPEI) + timedelta(days=day)
            with mock.patch.object(line_evals, "ENABLED", True), mock.patch.object(line_evals, "SUITES", {"search": ("a.py", "搜尋查證")}), \
                    mock.patch.object(line_evals, "start", lambda db, **kw: started.append(kw["owner"]) or True):
                await s.care.tick(now)
        self.go(body)
        self.assertEqual(started, [OWNER])

    def test_08_daily_backup(self):
        self.remember("他養了一隻貓", "他喜歡拉麵")

        async def body(s):
            return await B.run_item(self.db, self.host, "memories", datetime(2026, 12, 18))
        _, _, (ok, counts) = self.go(body)
        self.assertEqual((ok, counts[1]), (True, 2))
        self.assertEqual(len(list((self.dir / "backups").glob("memories-*.json.gz"))), 1)

    def test_08_09_daily_calls_backup_and_nightly_with_the_offline_host(self):
        seen = {}

        async def daily(s, owner, now):
            seen["backup"] = s.webui

        async def nightly(ctx, webui, *a, **k):
            seen["nightly"] = webui
            return {"memories_before": 0}

        async def body(s):
            with mock.patch.object(B, "daily", daily), mock.patch.object(line_nightly, "run", nightly), \
                    mock.patch.object(line_nightly, "due", lambda now: True):
                s.care.start_daily(s.care.owner(), NOW.replace(hour=10))
                await s.care._daily
        self.go(body)
        self.assertEqual(list(seen), ["backup", "nightly"])
        for name, web in seen.items():
            self.assertIs(web, self.host, name)

    def test_09_nightly_really_runs(self):
        self.remember("他喜歡拉麵")
        self.wire.reply = "{}"

        async def body(s):
            return await self.ctx.nightly(self.host, force=True)
        _, _, report = self.go(body)
        self.assertEqual(report["memories_before"], 1)
        self.assertEqual([v for v in report.values() if isinstance(v, str) and v.startswith("failed:")], [])

    def test_11_12_her_idle_wake_says_something_and_it_is_archived(self):
        """心跳和她的生活現在都在閒時會話裡：醒來、她決定開口、送到 Discord、寫進封存。"""
        xl_idle.init(self.db)

        async def wake(body):
            return {"ok": True, "tools_called": [], "text": "滑了一下"}

        async def body(s):
            s.idle_host = types.SimpleNamespace(wake=wake)
            xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
            woke = await line_idle.run_once(s, NOW)
            said = await line_idle._say(s, self.db, OWNER, NOW, {"text": "欸我剛剛看到一隻超胖的貓"})
            return woke, said
        with mock.patch.object(xl_idle, "gaming", lambda: False), \
                mock.patch.object(xl_idle, "spend_check", lambda *a, **k: (True, "")), \
                mock.patch.object(xl_idle, "interest_lifecycle", lambda *a, **k: []), \
                mock.patch("dsh_service.XL_WORKSPACE", None):
            _, _, (woke, said) = self.go(body)
        self.assertTrue(woke.startswith("woke:"), woke)
        self.assertEqual(said[0], "sent")
        self.assertTrue(any("超胖的貓" in t for t in self.wire.texts(CHAT)))
        rows = self.ctx.db.execute("SELECT COUNT(*) FROM archive WHERE content LIKE '%超胖的貓%'").fetchone()[0]
        self.assertEqual(rows, 1)

    def test_13_undo_cleaner(self):
        seen = []

        async def body(s):
            with mock.patch.object(app.line_authz, "clean_undo_daily", lambda days: seen.append(days) or 0):
                task = asyncio.create_task(app.undo_cleaner(self.db, lambda: OWNER, every=3600))
                for _ in range(100):
                    if seen:
                        break
                    await asyncio.sleep(0.01)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self.go(body)
        self.assertEqual(len(seen), 1)

    def test_full_tick_twice_logs_no_open_webui_failure(self):
        """每分鐘一輪：不為了同步去敲 18300，也不每輪留一行失敗。"""
        with self.assertNoLogs("buddy.line-context", "WARNING"):
            self.tick(NOW)
            self.tick(NOW + timedelta(minutes=1))
        self.assertEqual(dict(self.host.skips), {})


if __name__ == "__main__":
    unittest.main()

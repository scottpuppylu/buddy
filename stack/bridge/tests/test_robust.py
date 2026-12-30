"""重現測試：排程、到價通知、健康檢查、測試檔結構。

只用記憶體資料庫、假物件與 httpx.MockTransport；不連 LINE、不讀真的資料庫。
"""
import ast
import asyncio
import json
import os
import sqlite3
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_care  # noqa: E402
import line_guard  # noqa: E402
import line_inner  # noqa: E402
import line_schedule  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

NOW = datetime(2026, 11, 15, 10, 0, tzinfo=TAIPEI)  # 週日


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
    db.execute("INSERT INTO owners VALUES ('line', 'u1')")
    line_inner.set_setting(db, "u1", "notify_channel", "兩邊都送")  # 測 LINE 推送那條路：選兩邊都送、Discord 沒接上就只剩 LINE
    return db


class Channel:
    token = "t"


class FakeWebUI:
    model = "deepseek-flash"
    booster = None
    url = "http://owui"

    def __init__(self, reply=None):
        self.reply = reply or {}
        self.http = None

    async def call(self, method, path, **kwargs):
        return {"choices": [{"message": {"content": json.dumps(self.reply, ensure_ascii=False)}}]}


def scheduler_run(db, body, handler=None, web=None):
    """在假 LINE 上跑 body(scheduler)；回傳 (pushed requests, held texts)。"""
    pushed, held = [], []

    def default(request):
        if request.url.path.endswith("/push"):
            pushed.append(request)
            return httpx.Response(200, json={})
        if request.url.path.endswith(("/quota", "/consumption")):
            return httpx.Response(200, json={"type": "none", "totalUsage": 1})
        return httpx.Response(200)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler or default)) as http:
            scheduler = line_schedule.Scheduler(db, http, Channel(), web or FakeWebUI(),
                                                lambda db, c, s, text: held.append(text))
            return await body(scheduler)
    result = asyncio.run(go())
    return pushed, held, result


class MorningTimeTests(unittest.TestCase):
    def test_minutes_over_59_are_rejected(self):
        db = database()
        reply = asyncio.run(line_schedule.handle(db, FakeWebUI(), "line", "u1", "/早報 開 07:99", now=NOW))
        self.assertIn("時間格式", reply)
        self.assertEqual(line_schedule.morning_row(db, "line", "u1")["enabled"], 0)

    def test_bad_stored_time_does_not_break_the_tick(self):
        db = database()
        with db:
            db.execute("INSERT INTO morning_reports VALUES ('line','u1',1,'07:99','台北','[]','')")
        called = []

        async def body(s):
            s.care.tick = mock.AsyncMock(side_effect=lambda now: called.append("care"))
            await s.tick(NOW)
        scheduler_run(db, body)
        self.assertEqual(called, ["care"])  # 舊「主動找你」寫手已刪，改由閒時會話（line_idle.kick）

    def test_time_only_change_keeps_the_report_off(self):  # 52-2
        db = database()
        reply = asyncio.run(line_schedule.handle(db, FakeWebUI(), "line", "u1", "/早報 時間 08:15", now=NOW))
        row = line_schedule.morning_row(db, "line", "u1")
        self.assertEqual((row["enabled"], row["at"]), (0, "08:15"))
        self.assertIn("08:15", reply)


class MarkThenSendTests(unittest.TestCase):
    def add(self, db, due, repeat="none"):
        with db:
            db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at) VALUES (?,?,?,?,?,?)",
                       ("line", "u1", "倒垃圾", due.timestamp(), repeat, 0))

    def test_reminder_rolls_back_when_delivery_crashes(self):
        db = database()
        due = datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI)
        self.add(db, due, "daily")

        async def body(s):
            s.route = mock.AsyncMock(side_effect=RuntimeError("boom"))
            await s.tick(NOW)  # the error is logged and the rest of the tick goes on
        scheduler_run(db, body)
        row = db.execute("SELECT due, done FROM reminders").fetchone()
        self.assertEqual((row["due"], row["done"]), (due.timestamp(), 0))

    def test_reminder_cancelled_while_sending_stays_cancelled(self):
        db = database()
        due = datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI)
        self.add(db, due, "daily")

        async def cancel_then_fail(*args, **kwargs):
            with db:
                db.execute("UPDATE reminders SET done=1")  # 送的途中他傳了「取消提醒」
            raise RuntimeError("boom")

        async def body(s):
            s.route = mock.AsyncMock(side_effect=cancel_then_fail)
            await s.tick(NOW)
        scheduler_run(db, body)
        self.assertEqual(db.execute("SELECT done FROM reminders").fetchone()["done"], 1)

    def test_one_time_reminder_rolls_back_when_delivery_crashes(self):
        db = database()
        due = datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI)
        self.add(db, due)

        async def body(s):
            s.route = mock.AsyncMock(side_effect=RuntimeError("boom"))
            await s.tick(NOW)
        scheduler_run(db, body)
        row = db.execute("SELECT due, done FROM reminders").fetchone()
        self.assertEqual((row["due"], row["done"]), (due.timestamp(), 0))

    def test_cancelled_reminder_is_not_sent(self):
        db = database()
        self.add(db, datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI))
        rows = db.execute("SELECT * FROM reminders").fetchall()
        with db:
            db.execute("UPDATE reminders SET done=1")  # 撈出來之後、標記之前被取消

        async def body(s):
            s.db = mock.Mock(wraps=db)
            s.db.execute = mock.Mock(side_effect=lambda sql, *a: (
                mock.Mock(fetchall=lambda: rows) if sql.startswith("SELECT * FROM reminders") else db.execute(sql, *a)))
            s.db.__enter__ = lambda self_: db.__enter__()
            s.db.__exit__ = lambda self_, *a: db.__exit__(*a)
            s.route = mock.AsyncMock()
            s.care.tick = mock.AsyncMock()
            await s.tick(NOW)
            return s.route.await_count
        _, _, count = scheduler_run(db, body)
        self.assertEqual(count, 0)

    def test_morning_rolls_back_when_build_fails(self):
        db = database()
        with db:
            db.execute("INSERT INTO morning_reports VALUES ('line','u1',1,'09:30','台北','[]','2026-11-14')")

        async def body(s):
            s.care.tick = mock.AsyncMock()
            with mock.patch.object(line_schedule, "build_morning", mock.AsyncMock(side_effect=RuntimeError("x"))):
                await s.tick(NOW)  # logged, not raised
        scheduler_run(db, body)
        self.assertEqual(line_schedule.morning_row(db, "line", "u1")["last_sent"], "2026-11-14")

    def test_price_alert_cancelled_during_quote_is_not_sent(self):  # 52-4
        db = database()
        with db:
            db.execute("INSERT INTO price_alerts (channel, sender, symbol, label, op, target, created_at) "
                       "VALUES ('line','u1','2330.TW','台積電','above',1400,0)")

        class Booster:
            async def quote(self, symbol, label=None):
                with db:
                    db.execute("UPDATE price_alerts SET done=1")  # 他在查價的這幾秒取消了
                return {"price": 1450, "currency": "TWD", "when": NOW}
        web = FakeWebUI()
        web.booster = Booster()

        async def body(s):
            s.route = mock.AsyncMock()
            await s.care.price_alerts()
            return s.route.await_count
        _, _, count = scheduler_run(db, body, web=web)
        self.assertEqual(count, 0)

    def test_price_alert_rolls_back_when_delivery_crashes(self):
        db = database()
        with db:
            db.execute("INSERT INTO price_alerts (channel, sender, symbol, label, op, target, created_at) "
                       "VALUES ('line','u1','2330.TW','台積電','above',1400,0)")

        class Booster:
            async def quote(self, symbol, label=None):
                return {"price": 1450, "currency": "TWD", "when": NOW}
        web = FakeWebUI()
        web.booster = Booster()

        async def body(s):
            s.route = mock.AsyncMock(side_effect=RuntimeError("boom"))
            with self.assertRaises(RuntimeError):
                await s.care.price_alerts()
        scheduler_run(db, body, web=web)
        self.assertEqual(db.execute("SELECT done FROM price_alerts").fetchone()[0], 0)


class RedactTests(unittest.TestCase):  # 送 Discord 的那一份在 test_p7_notify
    def test_flex_card_is_redacted(self):
        secret = "ghp_" + "b" * 36
        card = {"type": "flex", "altText": f"x {secret}", "contents": {"body": [{"text": secret}]}}
        out = line_guard.redact_outgoing(card)
        self.assertNotIn(secret, json.dumps(out, ensure_ascii=False))
        self.assertIn(secret, card["altText"])  # 原本的卡片不被改到


class ReminderRuleTests(unittest.TestCase):  # 49、52-3
    def test_monthly_keeps_the_original_day(self):
        jan31 = datetime(2027, 1, 31, 9, 0, tzinfo=TAIPEI).timestamp()
        feb = line_schedule.next_due(jan31, "monthly", 31)
        mar = line_schedule.next_due(feb, "monthly", 31)
        self.assertEqual(datetime.fromtimestamp(feb, TAIPEI).day, 28)
        self.assertEqual(datetime.fromtimestamp(mar, TAIPEI).day, 31)

    def test_repeating_reminder_in_the_past_starts_next_time(self):
        db = database()
        web = FakeWebUI({"ok": True, "when": "2026-11-15 08:00", "repeat": "daily", "text": "吃藥"})
        reply = asyncio.run(line_schedule.handle(db, web, "line", "u1", "/提醒 每天早上8點 吃藥", now=NOW))
        due = db.execute("SELECT due FROM reminders").fetchone()[0]
        self.assertEqual(datetime.fromtimestamp(due, TAIPEI).day, 16)
        self.assertIn("11/16", reply)

    def test_monthly_reminder_stores_its_day(self):
        db = database()
        web = FakeWebUI({"ok": True, "when": "2026-12-31 09:00", "repeat": "monthly", "text": "繳房租"})
        asyncio.run(line_schedule.handle(db, web, "line", "u1", "/提醒 每個月31號 繳房租", now=NOW))
        self.assertEqual(db.execute("SELECT anchor_day FROM reminders").fetchone()[0], 31)


class HealthCheckTests(unittest.TestCase):  # 52-7
    def test_404_is_not_healthy(self):
        db = database()

        def handler(request):
            if request.url.path.endswith(("/quota", "/consumption")):
                return httpx.Response(200, json={"type": "none", "totalUsage": 1})
            return httpx.Response(404)

        async def body(s):
            await s.care.health(NOW)
            return dict(s.care._health_bad)
        _, _, bad = scheduler_run(db, body, handler=handler)
        self.assertTrue(bad and all(count >= 1 for count in bad.values()), bad)


class SharedConnectionTests(unittest.TestCase):
    def test_threads_share_one_connection_safely(self):
        import tempfile
        import threading
        import line_sqlite
        folder = tempfile.mkdtemp()
        try:
            db = line_sqlite.connect(os.path.join(folder, "t.sqlite3"))
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER)")
            errors = []

            def work(k):
                try:
                    for i in range(150):
                        with db:
                            cursor = db.execute("INSERT INTO t (n) VALUES (?)", (k * 1000 + i,))
                            assert cursor.lastrowid
                        rows = db.execute("SELECT id, n FROM t ORDER BY id DESC LIMIT 5").fetchall()
                        assert rows and rows[0]["n"] is not None
                        for row in db.execute("SELECT COUNT(*) AS c FROM t"):
                            assert row["c"] >= 1
                except Exception as exc:  # noqa: BLE001
                    errors.append(repr(exc))
            threads = [threading.Thread(target=work, args=(k,)) for k in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM t").fetchone()[0], 900)
            db.close()
        finally:
            import shutil
            shutil.rmtree(folder, ignore_errors=True)

    def test_other_threads_write_does_not_leak_into_a_rolled_back_transaction(self):
        import tempfile
        import shutil
        import threading
        import line_sqlite

        def scenario(db):
            db.execute("CREATE TABLE t (n INTEGER)")
            inside = threading.Event()

            def other():
                inside.wait()
                with db:
                    db.execute("INSERT INTO t VALUES (2)")
            thread = threading.Thread(target=other)
            thread.start()
            try:
                with db:
                    db.execute("INSERT INTO t VALUES (1)")
                    inside.set()
                    thread.join(0.3)  # 另一個執行緒的寫入在這段交易中間進來
                    raise RuntimeError("rollback")
            except RuntimeError:
                pass
            thread.join()
            return sorted(n for (n,) in db.execute("SELECT n FROM t").fetchall())
        folder = tempfile.mkdtemp()
        try:
            raw = sqlite3.connect(os.path.join(folder, "raw.sqlite3"), check_same_thread=False)
            self.assertNotEqual(scenario(raw), [2])  # 沒有鎖：被回復的 1 被別人的 commit 一起存進去
            raw.close()
            locked = line_sqlite.connect(os.path.join(folder, "locked.sqlite3"))
            self.assertEqual(scenario(locked), [2])
            locked.close()
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class ArchiveVectorCacheTests(unittest.TestCase):
    def test_second_lookup_does_not_rehash_or_reread(self):
        import tempfile
        import shutil
        import array
        import hashlib
        from line_context import LineContext

        class Embedder:
            def available(self):
                return True

            def embed(self, texts, kind="passage"):
                return [[1.0, float(len(t) % 7)] for t in texts]
        folder = tempfile.mkdtemp()
        try:
            ctx = LineContext(os.path.join(folder, "ctx.sqlite3"), embedder=Embedder())
            with ctx.db:
                for i in range(30):
                    ctx.db.execute("INSERT INTO archive VALUES (?, 'c', 'user', ?, ?)", (f"u{i}", f"問題{i}" * (i % 5 + 1), i * 2))
                    ctx.db.execute("INSERT INTO archive VALUES (?, 'c', 'assistant', ?, ?)", (f"a{i}", f"回答{i}", i * 2 + 1))
            ctx._build_units()
            while ctx.backfill_unit_vectors():
                pass
            self.assertIsNotNone(ctx.unit_similarity("問題"))
            real = hashlib.sha256
            calls = {"hash": 0, "select": 0}

            def counting(*a, **k):
                calls["hash"] += 1
                return real(*a, **k)
            original = ctx.db.execute

            def execute(sql, *a):
                if "FROM mem_vec" in sql:
                    calls["select"] += 1
                return original(sql, *a)
            with mock.patch("line_context.hashlib.sha256", counting), \
                    mock.patch.object(type(ctx.db), "execute", lambda self_, sql, *a: execute(sql, *a)):
                scores = ctx.unit_similarity("問題")
                self.assertEqual(ctx.backfill_unit_vectors(), 0)
            self.assertEqual(len(scores), 30)
            self.assertEqual(calls, {"hash": 0, "select": 0})
            ctx.db.close()
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class ChartThreadTests(unittest.TestCase):
    def test_expired_chart_file_is_not_served(self):
        import tempfile
        import shutil
        import time
        import line_chart
        folder = tempfile.mkdtemp()
        try:
            token = "a" * 24
            path = Path(folder) / f"{token}.png"
            path.write_bytes(b"png")
            self.assertTrue(line_chart.file_for(token, folder))
            old = time.time() - line_chart.KEEP - 60
            os.utime(path, (old, old))
            self.assertIsNone(line_chart.file_for(token, folder))
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class BackupMirrorTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.folder = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_mirror_cleanup_keeps_each_kind(self):
        import line_memory_backup as B
        source, mirror = self.folder / "src", self.folder / "mirror"
        source.mkdir()
        mirror.mkdir()
        for day in range(1, 11):  # 鏡像裡已經有 10 天的主庫和封存
            for kind in ("bridge", "line_archive"):
                (mirror / f"{kind}-202611{day:02d}.sqlite3").write_bytes(b"x")
        new = source / "bridge-20261111.sqlite3"
        new.write_bytes(b"new")
        B.mirror([new], mirror)
        bridge = sorted(p.name for p in mirror.glob("bridge-*.sqlite3"))
        archive = sorted(p.name for p in mirror.glob("line_archive-*.sqlite3"))
        self.assertEqual(len(bridge), B.DB_DAYS)
        self.assertEqual(len(archive), B.DB_DAYS)
        self.assertIn("bridge-20261111.sqlite3", bridge)
        self.assertEqual(list(mirror.glob("*.tmp")), [])

    def test_corrupt_previous_backup_does_not_block_new_ones(self):
        import line_memory_backup as B
        B.write([{"id": "1", "content": "a"}, {"id": "2", "content": "b"}], self.folder, datetime(2026, 11, 13))
        (self.folder / "memories-20261114.json.gz").write_bytes(b"not gzip")
        path, before = B.write([{"id": "1", "content": "a"}], self.folder, datetime(2026, 11, 15))
        self.assertTrue(path.is_file())
        self.assertEqual(before, 2)

    def test_network_mirror_path_is_refused(self):
        import line_memory_backup as B
        db = database()
        for target in (r"\\nas\share\mirror", "//nas/share/mirror"):
            reply = B.mirror_act(db, "path", target)
            self.assertIn("網路路徑", reply)
        self.assertEqual(line_care.mark(db, "mirror_path"), "")

    def test_snapshot_is_written_through_a_temp_file(self):
        import line_memory_backup as B
        source = self.folder / "bridge.sqlite3"
        conn = sqlite3.connect(str(source))
        conn.execute("CREATE TABLE t (n INTEGER)")
        conn.commit()
        conn.close()
        opened = []
        real = sqlite3.connect

        def spy(path, *a, **k):
            opened.append(str(path))
            return real(path, *a, **k)
        with mock.patch.dict(os.environ, {"DB_PATH": str(source)}), mock.patch.object(B.sqlite3, "connect", spy):
            out = B.snapshot_databases(self.folder / "snap", datetime(2026, 11, 15))
        self.assertEqual([p.name for p in out], ["bridge-20261115.sqlite3"])
        self.assertTrue(any(path.endswith(".tmp") for path in opened))
        self.assertEqual(list((self.folder / "snap").glob("*.tmp")), [])


class LoggerWiringTests(unittest.TestCase):
    def test_every_bridge_logger_name_is_wired(self):
        import re
        import app
        bridge = Path(__file__).resolve().parents[1]
        names = set()
        for path in bridge.glob("*.py"):
            names.update(re.findall(r'getLogger\("([^"]+)"\)', path.read_text(encoding="utf-8")))
        self.assertGreater(len(names), 20)
        for name in names:
            self.assertTrue(app.bridge_logger(name), name)
        for name in ("httpx", "uvicorn.access", "urllib3"):
            self.assertFalse(app.bridge_logger(name), name)

    def test_handler_goes_on_parents_once_and_levels_open_to_info(self):
        import logging
        import app
        handler = logging.NullHandler()
        names = ["line_g9probe", "line_g9probe.child", "deep_g9probe", "httpx_g9probe"]
        loggers = [logging.getLogger(n) for n in names]
        shared = [logging.getLogger("buddy"), logging.getLogger("asyncio")]
        levels = [logger.level for logger in shared]
        try:
            wired = app.wire_loggers(handler, names)
            self.assertIn("line_g9probe", wired)
            self.assertIn("deep_g9probe", wired)
            self.assertNotIn("line_g9probe.child", wired)
            self.assertIn(handler, loggers[0].handlers)
            self.assertNotIn(handler, loggers[1].handlers)
            self.assertNotIn(handler, loggers[3].handlers)
            self.assertEqual(loggers[1].getEffectiveLevel(), logging.INFO)
            app.wire_loggers(handler, names)
            self.assertEqual(loggers[0].handlers.count(handler), 1)
        finally:
            for logger in loggers + shared:
                if handler in logger.handlers:
                    logger.removeHandler(handler)
            for logger, level in zip(shared, levels):
                logger.setLevel(level)


class UrlSplitTests(unittest.TestCase):  # 52-9
    def test_long_reply_never_cuts_a_url_in_half(self):
        import app
        url = "https://example.com/path?x=1&y=" + "z" * 40
        cases = ["字" * 60 + "。看這裡 " + url + " 後面還有" + "字" * 80,  # 網址裡的 ? 被當成句末
                 "字" * 70 + url + "字" * 80]  # 沒有自然斷點，硬切會切在網址中間
        for text in cases:
            parts, rest = app.split_parts(text, 100, "utf16")
            self.assertEqual(rest, "")
            self.assertTrue(any(url in part for part in parts), parts)
            self.assertEqual("".join(parts).replace(" ", ""), text.replace(" ", ""))

    def test_url_longer_than_a_part_still_splits(self):
        import app
        parts, rest = app.split_parts("https://example.com/" + "a" * 300, 100, "utf16")
        self.assertEqual(rest, "")
        self.assertTrue(all(len(p) <= 100 for p in parts))


class StartupScriptTests(unittest.TestCase):  # 腳本（不能在測試裡真的跑，只檢查寫法）
    ROOT = Path(__file__).resolve().parents[3]

    def test_autostart_takes_over_an_abandoned_mutex(self):
        text = (self.ROOT / "Line.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("catch [System.Threading.AbandonedMutexException] { $owned = $true }", text)
        self.assertNotIn("if (-not $lock.WaitOne(0)) { return }", text)

    def test_watchdog_stops_only_the_hung_autostart_pid(self):
        text = (self.ROOT / "LineWatchdog.ps1").read_text(encoding="utf-8-sig")
        body = text[text.index("function Start-AutoStartAndWait"):]
        body = body[:body.index("\n}\n") if "\n}\n" in body else body.index("\r\n}\r\n")]
        self.assertIn("Stop-Process -Id $process.Id -Force", body)
        self.assertNotIn("taskkill", body.lower())
        self.assertLess(body.index("Stop-Process"), body.index("return 'timeout'"))


class TestFileLayoutTests(unittest.TestCase):
    def test_unittest_main_is_the_last_statement(self):
        for path in sorted(Path(__file__).parent.glob("test_*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            mains = [i for i, node in enumerate(tree.body)
                     if isinstance(node, ast.If) and "__main__" in ast.dump(node.test)]
            if mains:
                self.assertEqual(mains[-1], len(tree.body) - 1, f"{path.name}: unittest.main() 後面還有測試")


if __name__ == "__main__":
    unittest.main()

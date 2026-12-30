"""記憶每日備份：寫檔、保留天數、驟減提醒、只加回缺少的還原。不連 Open WebUI、不連 LINE。"""
import asyncio
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_care  # noqa: E402
import line_memory_backup as B  # noqa: E402


def mem(i, text=None):
    return {"id": f"m{i}", "content": text or f"記憶第 {i} 條", "type": "user", "path": "line/preferences",
            "updated_at": i}


class FakeWebui:
    def __init__(self, items):
        self.items = list(items)
        self.added = []

    async def memories(self):
        return list(self.items)

    async def add_memory(self, content, *, type="context", path="line/preferences"):
        self.added.append(content)
        self.items.append({"id": f"n{len(self.added)}", "content": content})


class FakeScheduler:
    def __init__(self, webui):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        line_care.init(self.db)
        self.webui = webui
        self.sent = []

    async def deliver(self, channel, sender, text):
        self.sent.append(text)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        patcher = mock.patch.object(B, "FOLDER", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_write_is_small_and_readable(self):
        path, before = B.write([mem(i) for i in range(100)], now=datetime(2026, 11, 15))
        self.assertIsNone(before)
        self.assertEqual(path.name, "memories-20261115.json.gz")
        self.assertEqual(len(B.read(path)), 100)
        self.assertLess(path.stat().st_size, 10_000)
        self.assertEqual(B.latest()["count"], 100)

    def test_keeps_only_recent_days(self):
        start = datetime(2026, 10, 1)
        for day in range(B.BACKUP_DAYS + 5):
            B.write([mem(1)], now=start + timedelta(days=day))
        files = sorted(self.folder.glob("memories-*.json.gz"))
        self.assertEqual(len(files), B.BACKUP_DAYS)
        self.assertEqual(files[0].name, "memories-20261006.json.gz")

    def test_drop_rule(self):
        self.assertFalse(B.dropped(None, 10))
        self.assertFalse(B.dropped(86, 84))   # 少 2 條：太少，不吵
        self.assertFalse(B.dropped(86, 80))   # 少 6 條但不到 10%
        self.assertTrue(B.dropped(86, 70))

    def test_daily_runs_once_and_warns_on_big_drop(self):
        web = FakeWebui([mem(i) for i in range(20)])
        sched = FakeScheduler(web)
        early = datetime(2026, 11, 15, 3, 0)
        self.assertIsNone(asyncio.run(B.daily(sched, "owner", early)))
        self.assertIsNotNone(asyncio.run(B.daily(sched, "owner", early.replace(hour=5))))
        self.assertIsNone(asyncio.run(B.daily(sched, "owner", early.replace(hour=9))))  # 一天一次
        web.items = web.items[:10]
        asyncio.run(B.daily(sched, "owner", datetime(2026, 11, 16, 5, 0)))
        self.assertEqual(len(sched.sent), 1)
        self.assertIn("20 條變成 10 條", sched.sent[0])

    def test_db_snapshots_mirror_and_verify(self):
        src = self.folder / "phone"
        src.mkdir()
        for name in ("line.sqlite3", "line_archive.sqlite3"):
            db = sqlite3.connect(str(src / name))
            db.execute("CREATE TABLE t (x)")
            db.execute("INSERT INTO t VALUES (1)")
            db.commit()
            db.close()
        with mock.patch.dict("os.environ", {"DB_PATH": str(src / "line.sqlite3")}):
            shots = B.snapshot_databases(now=datetime(2026, 11, 15))
        self.assertEqual(sorted(p.name for p in shots), ["line-20261115.sqlite3", "line_archive-20261115.sqlite3"])
        copy = sqlite3.connect(str(shots[0]))
        self.assertEqual(copy.execute("SELECT x FROM t").fetchone(), (1,))
        copy.close()
        path, _ = B.write([mem(1)], now=datetime(2026, 11, 15))
        self.assertTrue(B.verify(path, 1))
        self.assertFalse(B.verify(path, 2))
        mirror = self.folder / "mirror"
        self.assertEqual(B.mirror([path, *shots], str(mirror)), 3)
        self.assertEqual(len(list(mirror.iterdir())), 3)
        self.assertEqual(B.mirror([path], ""), 0)

    def test_restore_adds_only_missing(self):
        path, _ = B.write([mem(1, "他對花生過敏"), mem(2, "他住青嵐")], now=datetime(2026, 11, 15))
        web = FakeWebui([mem(1, "他對花生過敏。")])  # 標點不同視為同一條
        self.assertEqual(asyncio.run(B.restore(web, path, dry_run=True)), [{"id": "m2", "action": "would-add"}])
        self.assertEqual(web.added, [])
        self.assertEqual(asyncio.run(B.restore(web, path)), [{"id": "m2", "action": "add"}])
        self.assertEqual(web.added, ["他住青嵐"])
        self.assertEqual(asyncio.run(B.restore(web, path)), [])  # 再跑一次不會重複加


class RestoreIdempotentTests(unittest.TestCase):
    """同一份還原兩次結果一樣；備份裡重複的只加一次；CLI 不印記憶原文。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_twice_same_result_and_duplicates_once(self):
        path, _ = B.write([mem(1, "他養了一隻貓"), mem(2, "他養了一隻貓！"), mem(3, "他喜歡拉麵")],
                          folder=self.folder, now=datetime(2026, 11, 15))
        web = FakeWebui([])
        first = asyncio.run(B.restore(web, path))
        self.assertEqual([row["id"] for row in first], ["m1", "m3"])
        snapshot = list(web.items)
        self.assertEqual(asyncio.run(B.restore(web, path)), [])
        self.assertEqual(web.items, snapshot)

    def test_cli_prints_ids_not_text(self):
        path, _ = B.write([mem(7, "很私人的一句話")], folder=self.folder, now=datetime(2026, 11, 15))
        out = io.StringIO()

        real = B.restore

        async def fake_restore(webui, p, *, dry_run=False):
            return await real(FakeWebui([]), p, dry_run=dry_run)

        with mock.patch.object(B, "restore", fake_restore), mock.patch.dict("os.environ", {"WEBUI_KEY": "x"}), \
                contextlib.redirect_stdout(out):
            B.main(["--restore", str(path), "--dry-run"])
        self.assertIn("m7", out.getvalue())
        self.assertNotIn("很私人", out.getvalue())


class DailyRetryTests(unittest.TestCase):
    """三項各自記完成；失敗的當天退避補做，最多 3 次；手動和排程共用一把鎖。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(B, "FOLDER", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        # 這台測試機沒有資料庫：別的測試留下的 DB_PATH 指到真的檔時，快照回空清單會被（正確地）當成失敗
        env = mock.patch.dict("os.environ", {"DB_PATH": str(Path(self.tmp.name) / "none.sqlite3")})
        env.start()
        self.addCleanup(env.stop)
        self.web = FakeWebui([mem(i) for i in range(5)])
        self.sched = FakeScheduler(self.web)

    def run_at(self, hour, minute=0):
        return asyncio.run(B.daily(self.sched, "owner", datetime(2026, 11, 20, hour, minute)))

    def test_failed_snapshot_is_retried_same_day_with_backoff(self):
        calls = []

        def broken(*_a):
            calls.append(1)
            if len(calls) < 2:
                raise OSError("disk busy")
            return []

        with mock.patch.object(B, "snapshot_databases", broken):
            self.assertIsNotNone(self.run_at(5))          # 記憶成功、快照失敗
            self.assertTrue(B.item_state(self.sched.db, "memories", "2026-11-20")[0])
            self.assertFalse(B.item_state(self.sched.db, "snapshot", "2026-11-20")[0])
            self.assertFalse(B.item_state(self.sched.db, "mirror", "2026-11-20")[0])  # 鏡像等快照
            self.run_at(5, 5)                             # 還在退避時間內：不試
            self.assertEqual(len(calls), 1)
            self.run_at(5, 11)                            # 隔 10 分鐘：補做成功
        self.assertEqual(len(calls), 2)
        for item in B.ITEMS:
            self.assertTrue(B.item_state(self.sched.db, item, "2026-11-20")[0], item)
        self.assertEqual(self.sched.sent, [])

    def test_gives_up_after_three_and_tells_owner_once(self):
        def broken(*_a):
            raise OSError("disk gone")

        with mock.patch.object(B, "snapshot_databases", broken):
            for hour, minute in ((5, 0), (5, 11), (5, 42), (6, 30), (9, 0)):
                self.run_at(hour, minute)
        done, tries, _ = B.item_state(self.sched.db, "snapshot", "2026-11-20")
        self.assertEqual((done, tries), (False, 3))
        self.assertEqual(len(self.sched.sent), 1)
        self.assertIn("資料庫快照", self.sched.sent[0])
        self.assertTrue(B.item_state(self.sched.db, "mirror", "2026-11-20")[0])  # 用完次數後鏡像照做
        with mock.patch.object(B, "snapshot_databases", lambda *_a: []):  # 隔天重新算
            asyncio.run(B.daily(self.sched, "owner", datetime(2026, 11, 21, 5, 0)))
        self.assertTrue(B.item_state(self.sched.db, "snapshot", "2026-11-21")[0])

    def test_schedule_skips_while_manual_backup_holds_lock(self):
        async def scenario():
            async with B.LOCK:
                return await B.daily(self.sched, "owner", datetime(2026, 11, 20, 5, 0))

        self.assertIsNone(asyncio.run(scenario()))
        self.assertFalse(B.item_state(self.sched.db, "memories", "2026-11-20")[0])
        self.assertIsNotNone(self.run_at(5, 1))  # 鎖放開後下一輪照做


def _fake_db(path, rows=3, *, wal=False):
    """假的資料庫（內容全是編的）：一張一般表、一張帶 BLOB 的表、一張 FTS5 表。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path))
    if wal:
        db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE memories (id TEXT PRIMARY KEY, memory TEXT, vec BLOB);
        CREATE TABLE inner_self (k TEXT, v TEXT);
        CREATE VIRTUAL TABLE memories_fts USING fts5(tokens, id UNINDEXED);
    """)
    for i in range(rows):
        db.execute("INSERT INTO memories VALUES (?, ?, ?)", (f"x{i}", f"假記憶 {i}", bytes([i % 256]) * 8))
        db.execute("INSERT INTO inner_self VALUES (?, ?)", (f"k{i}", f"假自我 {i}"))
        db.execute("INSERT INTO memories_fts VALUES (?, ?)", (f"假 記憶 {i}", f"x{i}"))
    db.commit()
    return db


def _dump(path):
    db = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        return {t: db.execute(f'SELECT * FROM "{t}" ORDER BY rowid').fetchall()
                for t in ("memories", "inner_self", "memories_fts")}
    finally:
        db.close()


class NewBrainSnapshotTests(unittest.TestCase):
    """
    還原演練：假 DB → 備份 → 刪掉 → 還原 → 內容一樣。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "runtime"
        self.phone = self.root / "phone"
        self.backups = self.root / "memory-backups"
        env = mock.patch.dict(os.environ, {"DB_PATH": str(self.phone / "line.sqlite3")})
        env.start()
        self.addCleanup(env.stop)  # patch.dict 結束時整個環境變數還原，下面 pop 掉的也會回來
        os.environ.pop("XL_MEM_DB", None)
        folder = mock.patch.object(B, "FOLDER", self.backups)
        folder.start()
        self.addCleanup(folder.stop)
        for name in ("line.sqlite3", "line_archive.sqlite3"):
            _fake_db(self.phone / name, 1).close()

    def test_xl_memory_only_when_present(self):
        names = [p.name for p in B._expected_databases()]
        self.assertEqual(names, ["line.sqlite3", "line_archive.sqlite3"])
        _fake_db(self.phone / "xl_memory.sqlite3").close()
        shots = B.snapshot_databases(now=datetime(2026, 12, 11))
        self.assertEqual(sorted(p.name for p in shots),
                         ["line-20261211.sqlite3", "line_archive-20261211.sqlite3", "xl_memory-20261211.sqlite3"])
        self.assertEqual(len(B.today_files(None, datetime(2026, 12, 11))), 3)  # 鏡像清單帶得到

    def test_restore_drill_xl_memory_wal_live_writer(self):
        """正在寫（WAL、連線開著、有沒 checkpoint 的交易）的庫也拍得到一致快照；刪掉後還原內容一樣。"""
        source = self.phone / "xl_memory.sqlite3"
        live = _fake_db(source, 50, wal=True)  # 連線不關：模擬服務還開著
        live.execute("INSERT INTO memories VALUES ('late', '還在 WAL 裡的一筆', NULL)")
        live.commit()
        before = _dump(source)
        mtime = source.stat().st_mtime_ns
        shot = [p for p in B.snapshot_databases(now=datetime(2026, 12, 11)) if p.name.startswith("xl_memory-")][0]
        self.assertEqual(source.stat().st_mtime_ns, mtime)  # 來源唯讀開，沒被寫
        self.assertFalse(Path(str(shot) + "-wal").exists())
        with contextlib.closing(sqlite3.connect(str(shot))) as check:
            self.assertEqual(check.execute("PRAGMA journal_mode").fetchone()[0], "delete")  # 單檔快照
        live.close()
        source.unlink()
        for side in ("-wal", "-shm"):
            Path(str(source) + side).unlink(missing_ok=True)
        self.assertFalse(source.exists())
        counts = B.restore_snapshot(shot, source)
        self.assertEqual(_dump(source), before)
        self.assertEqual(counts["memories"], 51)
        self.assertEqual(counts["inner_self"], 50)

    def test_restore_gives_the_phone_app_a_new_box(self):
        """還原後手機 App 的收件匣換編號，其他欄和訊息都在；沒有 App 表的庫照舊。"""
        import app_inbox
        source = self.phone / "line.sqlite3"
        with contextlib.closing(sqlite3.connect(str(source))) as db:
            box = app_inbox.Inbox(db)
            old, seq = box.box, box.put("k1", "舊的一則")
            box.set_address("https://one.trycloudflare.com")
        shot = [p for p in B.snapshot_databases(now=datetime(2026, 12, 25)) if p.name.startswith("line-")][0]
        source.unlink()
        self.assertEqual(B.restore_snapshot(shot, source)["app_inbox"], 1)
        self.assertEqual([p.name for p in self.phone.glob("line.sqlite3*")], ["line.sqlite3"])
        with contextlib.closing(sqlite3.connect(str(source))) as db:
            box = app_inbox.Inbox(db)
            self.assertNotEqual(box.box, old)
            self.assertEqual(box.address()["url"], "https://one.trycloudflare.com")
            self.assertEqual(box.put("k1", "舊的一則"), seq)
        with contextlib.closing(sqlite3.connect(str(shot))) as db:  # 快照本身不動
            self.assertEqual(db.execute("SELECT value FROM app_meta WHERE name='box'").fetchone()[0], old)

    def test_restore_rejects_corrupt_snapshot(self):
        bad = self.backups / "xl_memory-20261211.sqlite3"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_bytes(b"SQLite format 3\x00" + b"\x00" * 200)
        target = self.phone / "restored.sqlite3"
        with self.assertRaises(sqlite3.DatabaseError):
            B.restore_snapshot(bad, target)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()

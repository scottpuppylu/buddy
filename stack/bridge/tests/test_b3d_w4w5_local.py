"""沒有 Open WebUI（18300 不通、沒有 WEBUI_*）時，召回的即時表、每日備份、手動還原、
設定頁記憶分頁都讀寫本機記憶庫；夜間整理不再把記憶庫當「網頁副本」照帳本蓋回去（那段程式拿掉了）。
"""
import asyncio
import contextlib
import importlib.util
import io
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_context as LC  # noqa: E402
import line_desk_hotkey  # noqa: E402
import line_memory_backup as B  # noqa: E402
import line_memory_live  # noqa: E402
import line_memview  # noqa: E402
import line_nightly as N  # noqa: E402
import line_pet  # noqa: E402
import xl_base  # noqa: E402

NOW = int(time.mktime((2026, 12, 18, 5, 0, 0, 0, 0, -1)))
DAY = 86400


class NoNetwork:
    """任何一次連外都算失敗。"""

    async def request(self, *args, **kwargs):
        raise AssertionError(f"network used: {args[:2]}")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("WEBUI_") and k not in ("XL_MEM_DB", "LINE_ARCHIVE")}
        env = mock.patch.dict(os.environ, {**clean, "DB_PATH": str(self.dir / "line.sqlite3")}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.archive = self.dir / "line_archive.sqlite3"

    def open(self):
        ctx = LC.LineContext(str(self.archive))
        self.addCleanup(ctx.db.close)
        host = xl_base.Host(NoNetwork(), context=ctx)
        self.addCleanup(lambda: host._xl and host._xl.close())
        return ctx, host

    def add(self, host, *texts):
        async def go():
            return [(await host.add_memory(t))["id"] for t in texts]
        return asyncio.run(go())


class Nightly(Base):
    def nightly(self, ctx, host):
        with mock.patch.object(N, "version_core", mock.AsyncMock(return_value=None)), \
                mock.patch.object(N, "SCAN", "off"), mock.patch.object(ctx, "_sync", None, create=True):
            return asyncio.run(N.run(ctx, host, NOW))

    def test_her_own_change_and_archive_stay(self):
        """舊資料庫的 webcopy_push 可能是開著的：搬家後不能把她改過的蓋回去，也不能把她收起來的算成「他刪的」。"""
        ctx, host = self.open()
        blue, taichung = self.add(host, "喜歡藍色", "住在台中")
        for mid, text in ((blue, "喜歡藍色"), (taichung, "住在台中")):
            ctx.log_memory_event("add", mid, None, text, now=NOW - 3 * DAY,
                                 evidence={"evidence": text, "said_at": NOW - 3 * DAY, "speaker": "user"})
        with ctx.db:
            ctx.db.executemany("INSERT OR REPLACE INTO meta VALUES (?, '1')", [("webcopy_push",), ("webcopy_shadow",)])
        self.nightly(ctx, host)

        async def her_change():
            await host.update_memory(blue, content="現在比較喜歡綠色")
            await host.call("DELETE", f"/api/v1/memories/{taichung}?reason=deleted%3Aconsolidate")
        asyncio.run(her_change())
        report = self.nightly(ctx, host)
        self.assertEqual([m["content"] for m in asyncio.run(host.memories())], ["現在比較喜歡綠色"])
        self.assertEqual(report["external"], {"edited": 1, "deleted": 1})  # 出處表跟著記憶庫走
        rows = dict(ctx.db.execute("SELECT content, reason FROM memory_validity").fetchall())
        self.assertIsNone(rows["現在比較喜歡綠色"])
        self.assertNotIn("deleted:web", rows.values())
        self.assertNotIn("webcopy", report)

    def test_old_web_delete_rows_are_not_hard_purged(self):
        self.assertNotIn("deleted:web", N.USER_DELETES)  # 以前網頁上不見的不一定是他要刪的，照舊留著可還原

    def test_module_is_gone(self):
        self.assertIsNone(importlib.util.find_spec("line_webcopy"))


class Recall(Base):
    def test_live_table_has_new_memory_without_open_webui(self):
        _ctx, host = self.open()
        self.add(host, "下週三他要去高雄")

        async def once():
            task = asyncio.create_task(line_memory_live.loop(host, self.archive, every=60, backups=None))
            for _ in range(100):
                await asyncio.sleep(0.02)
                with contextlib.closing(sqlite3.connect(self.archive)) as conn:
                    if conn.execute("SELECT COUNT(*) FROM xl_memory_live").fetchone()[0]:
                        break
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        asyncio.run(once())
        with contextlib.closing(sqlite3.connect(self.archive)) as conn:
            self.assertIn("下週三他要去高雄", str(line_memory_live.read(conn)))


class Closing(Base):
    def test_store_opened_while_shutting_down_is_still_closed(self):
        _ctx, host = self.open()

        async def go():
            first = asyncio.create_task(host.memories())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            first.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await first
            await host.close()
        asyncio.run(go())
        (self.dir / "xl_memory.sqlite3").unlink()  # 還有人開著的話 Windows 會擋


class Sync(Base):
    def test_archive_is_ready_without_asking_open_webui(self):
        """對話本來就直接寫進封存：排程每輪的同步不連網頁、不記失敗，舊對話的索引備好，10 分鐘內不重做。"""
        ctx, host = self.open()

        async def go():
            ctx.start_sync(host)
            await ctx._sync_task
            first = ctx._sync_task
            ctx.start_sync(host)
            return first is ctx._sync_task
        with self.assertNoLogs("buddy", "WARNING"):
            self.assertTrue(asyncio.run(go()))
        self.assertIsNotNone(ctx._units)
        self.assertEqual(dict(host.skips), {})

    def test_nothing_counts_as_just_done_right_after_the_computer_starts(self):
        """monotonic 從開機算起：開機才 5 秒，沒做過的事不能當成剛做過。"""
        booted = mock.Mock(wraps=time, monotonic=lambda: 5.0)
        ctx, host = self.open()

        async def go():
            ctx.start_sync(host)
            await ctx._sync_task
        with mock.patch.object(LC, "time", booted):
            asyncio.run(go())
        self.assertIsNotNone(ctx._units)
        key = line_desk_hotkey.Hotkey(lambda: None)
        with mock.patch.object(line_desk_hotkey, "time", booted), mock.patch.object(key, "_fail") as why:
            self.assertFalse(key.set("這不是快捷鍵"))
        why.assert_called_once()
        pet = line_pet.Pet(home=self.dir)
        with mock.patch.object(line_pet, "time", booted), mock.patch.object(pet, "_read_file", return_value=None) as read:
            self.assertFalse(pet.check())
        read.assert_called_once()


class Backup(Base):
    def test_daily_backup_reads_the_local_store(self):
        _ctx, host = self.open()
        self.add(host, "他養了一隻貓", "他喜歡拉麵")
        folder = self.dir / "backups"
        with mock.patch.object(B, "FOLDER", folder):
            ok, counts = asyncio.run(B.run_memories(None, host, datetime(2026, 12, 18)))
        self.assertEqual((ok, counts[1]), (True, 2))
        self.assertEqual(len(list(folder.glob("memories-*.json.gz"))), 1)

    def test_restore_cli_needs_no_key_and_writes_the_local_store(self):
        path, _ = B.write([{"id": "m1", "content": "他養了一隻貓", "type": "context", "path": "line/preferences",
                            "created_at": NOW, "updated_at": NOW}], folder=self.dir / "b", now=datetime(2026, 12, 17))
        for expect in ("已加回 1 條", "已加回 0 條"):  # 可以重跑
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(B.main(["--restore", str(path)]), 0)
            self.assertIn(expect, out.getvalue())
            self.assertNotIn("貓", out.getvalue())
        with contextlib.closing(sqlite3.connect(self.dir / "xl_memory.sqlite3")) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0], 1)


class Page(Base):
    def test_memory_page_lists_edits_and_drops_without_open_webui(self):  # 記憶分頁
        ctx, host = self.open()
        mid, = self.add(host, "喜歡藍色")
        ctx.log_memory_event("add", mid, None, "喜歡藍色", now=NOW)
        view = asyncio.run(line_memview.state(host))
        self.assertEqual(([i["text"] for i in view["items"]], view["counts"]["stored"]), (["喜歡藍色"], 1))
        asyncio.run(line_memview.edit(host, mid, "喜歡綠色"))
        self.assertEqual([m["content"] for m in asyncio.run(host.memories())], ["喜歡綠色"])
        asyncio.run(line_memview.invalidate(host, mid))
        self.assertEqual(asyncio.run(host.memories()), [])


if __name__ == "__main__":
    unittest.main()

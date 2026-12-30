"""

全部假資料；暫存檔放系統暫存區（TemporaryDirectory），做完就刪。
"""
from __future__ import annotations

import asyncio
import gzip
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_self_mem import OWNER, Base  # noqa: E402  # 會把 bridge 加進 sys.path

import guard_events  # noqa: E402
import line_deliver  # noqa: E402
import line_memory  # noqa: E402
import line_memory_live  # noqa: E402
import xl_bond  # noqa: E402
import xl_host  # noqa: E402
import xl_recall_rank  # noqa: E402

BRIDGE = Path(__file__).resolve().parents[1]


def mem(mid, content, path="line/preferences", at=100.0):
    return {"id": mid, "content": content, "path": path, "created_at": at, "updated_at": at}


def live_rows(conn):
    return {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, content, gone_at FROM xl_memory_live")}


def mark_wrong(conn, memory_id):
    """line_recall.wrong_ids 讀的 memory_validity：reason＝wrong:*、已失效、之後沒有現行版本。"""
    conn.execute("CREATE TABLE IF NOT EXISTS memory_validity (version INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "memory_id TEXT NOT NULL, content TEXT, valid_from INTEGER NOT NULL, invalid_at INTEGER, "
                 "superseded_by INTEGER, reason TEXT)")  # 同 line_facts 的表
    conn.execute("INSERT INTO memory_validity (memory_id, content, valid_from, invalid_at, reason) "
                 "VALUES (?, 'x', 1, 2, 'wrong:him')", (memory_id,))
    conn.commit()


class Sync(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        line_memory_live.init(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_add_change_gone_revive(self):
        got = line_memory_live.sync(self.conn, [mem("a", "他喜歡青瓷坊"), mem("b", "他住台中")], now=10)
        self.assertEqual(got["added"], 2)
        got = line_memory_live.sync(self.conn, [mem("a", "他喜歡青瓷坊和白瓷坊", at=200)], now=20)
        self.assertEqual((got["changed"], got["gone"]), (1, 1))
        rows = live_rows(self.conn)
        self.assertEqual(rows["a"], ("他喜歡青瓷坊和白瓷坊", None))
        self.assertEqual(rows["b"], ("他住台中", 20))  # 不硬刪，只標 gone_at
        got = line_memory_live.sync(self.conn, [mem("a", "他喜歡青瓷坊和白瓷坊", at=200), mem("b", "他住台中")], now=30)
        self.assertEqual(got["revived"], 1)  # 還原回來的（Open WebUI 還原、xl 封存取回）照樣回到召回
        self.assertIsNone(live_rows(self.conn)["b"][1])

    def test_failed_fetch_is_not_empty_store(self):
        line_memory_live.sync(self.conn, [mem("a", "他喜歡青瓷坊")], now=10)
        self.assertIsNone(line_memory_live.sync(self.conn, None, now=20))  # webui.memories() 失敗回 None
        self.assertIsNone(live_rows(self.conn)["a"][1])

    def test_blank_rows_skipped(self):
        line_memory_live.sync(self.conn, [mem("a", "  "), {"content": "沒有 id"}, "壞的", mem("b", "他住台中")], now=10)
        self.assertEqual(set(live_rows(self.conn)), {"b"})

    def test_seed_from_newest_backup_only_when_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            for day, rows in (("20261209", [mem("old", "舊的一份")]), ("20261210", [mem("a", "他喜歡青瓷坊")])):
                with gzip.open(os.path.join(tmp, f"memories-{day}.json.gz"), "wt", encoding="utf-8") as fh:
                    json.dump({"memories": rows}, fh, ensure_ascii=False)
            self.assertEqual(line_memory_live.seed(self.conn, tmp), 1)
            self.assertEqual(set(live_rows(self.conn)), {"a"})
            self.assertEqual(line_memory_live.seed(self.conn, tmp), 0)  # 已經有資料就不再種

    def test_pool_hides_gone(self):
        line_memory_live.sync(self.conn, [mem("a", "他喜歡青瓷坊"), mem("b", "他住台中")], now=10)
        line_memory_live.sync(self.conn, [mem("a", "他喜歡青瓷坊")], now=20)
        rows, gone = line_memory_live.read(self.conn)
        self.assertEqual([r["id"] for r in rows], ["a"])
        self.assertEqual(gone, 1)
        self.assertEqual(set(rows[0]), {"id", "content", "path", "created_at", "updated_at"})

    def test_read_without_table(self):
        self.assertEqual(line_memory_live.read(sqlite3.connect(":memory:")), ([], 0))


class FakeWebUI:
    """line_memory._write 用到的那一點點：call、context（None＝不記事件）。"""

    context = None

    def __init__(self):
        self.store = {}
        self.next = 0

    async def call(self, method, path, **kwargs):
        body = kwargs.get("json") or {}
        if method == "POST" and path.endswith("/add"):
            self.next += 1
            row = mem(f"n{self.next}", body["content"], body.get("path") or "")
            self.store[row["id"]] = row
            return row
        if method == "POST" and path.endswith("/update"):
            mid = path.split("/")[-2]
            self.store[mid] = dict(self.store[mid], **{k: v for k, v in body.items() if v is not None})
            return self.store[mid]
        if method == "DELETE":
            return bool(self.store.pop(path.split("/")[-1].split("?")[0], None))
        raise AssertionError(path)

    async def memories(self):
        return list(self.store.values())


class AfterWrite(unittest.TestCase):
    """記憶寫入（line_memory._write）成功後，那一筆立刻進即時表，不等排程。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = Path(self.tmp.name) / "line_archive.sqlite3"
        self.webui = FakeWebUI()
        line_memory_live.attach(self.webui, self.archive)
        self.addCleanup(line_memory_live.detach)

    def rows(self):
        conn = sqlite3.connect(self.archive)
        try:
            return live_rows(conn)
        finally:
            conn.close()

    def write(self, webui, op, fields, target=None):
        return asyncio.run(line_memory._write(webui, None, op, fields, target, label="review"))

    def test_add_update_delete_land_now(self):
        saved = self.write(self.webui, "add", {"content": "他今天說下週要去高雄", "path": "line/preferences"})
        self.assertEqual(self.rows()[saved["id"]], ("他今天說下週要去高雄", None))
        self.write(self.webui, "update", {"content": "他今天說下週要去台南"}, saved["id"])
        self.assertEqual(self.rows()[saved["id"]][0], "他今天說下週要去台南")
        self.write(self.webui, "delete", {}, saved["id"])
        self.assertIsNotNone(self.rows()[saved["id"]][1])

    def test_other_webui_not_written(self):
        """另一個 WebUI（自己的記憶庫）：它的記憶不進這張即時表。"""
        other = FakeWebUI()
        self.write(other, "add", {"content": "別的檔裡的一條", "path": "line/preferences"})
        self.assertEqual(self.rows(), {})

    async def until(self, done, seconds=20):
        """等到資料表真的變成那樣；電腦很忙時慢一點沒關係，太久就往下走，讓後面的斷言失敗。"""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await asyncio.sleep(0.01)
            if done(self.rows()):
                return

    def test_loop_syncs_and_marks_gone(self):
        self.webui.store = {"a": mem("a", "他喜歡青瓷坊"), "b": mem("b", "他住台中")}

        async def run():
            task = asyncio.create_task(line_memory_live.loop(self.webui, self.archive, every=0.01, backups=None))
            await self.until(lambda rows: {"a", "b"} <= rows.keys())
            self.webui.store.pop("b")
            await self.until(lambda rows: rows["b"][1] is not None)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(run())
        rows = self.rows()
        self.assertIsNone(rows["a"][1])
        self.assertIsNotNone(rows["b"][1])

    def test_app_wires_loop(self):
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        self.assertIn("line_memory_live.loop(", source)


class BondRecall(Base):
    """她記在【我們】【他】、這輪沒列出來的，也進同一個候選池（同一套排序和名額）。"""

    def setUp(self):
        super().setUp()
        line_memory_live.init(self.archive)

    def note(self, text, zone="him", days=0.0, **kw):
        return xl_bond.add(self.db, OWNER, zone, text, now=self.now - days * 86400, **kw)

    def fill(self, zone="him"):
        """把舊的擠到清單外：補滿最新幾筆。"""
        for i in range(xl_bond.SCENE_LIMIT):
            self.note(f"第{i}件不相干的小事", zone)

    def lead(self, text, seen=()):
        return xl_host._recall_lead(self.host, text, seen)

    def test_unlisted_note_comes_to_mind(self):
        old = self.note("備用鑰匙放在鞋櫃第二層的藍色雨鞋裡", days=3, mutual=True)
        self.fill()
        self.assertNotIn("藍色雨鞋", xl_bond.scene_block(self.db, OWNER, now=self.now))
        text, ids = self.lead("我備用鑰匙放哪")
        self.assertEqual(ids, [f"bond:{old}"])
        self.assertEqual(text.split("\n"), [xl_host.RECALL_HEAD, xl_host.RECALL_HIM,
                                            "・[兩人確認過｜3 天沒動靜] 備用鑰匙放在鞋櫃第二層的藍色雨鞋裡"])
        self.assertEqual(self.lead("我備用鑰匙放哪", ids), ("", []))  # 同一個會話帶過的不重帶
        self.assertIn("藍色雨鞋", self.say("我備用鑰匙放哪"))

    def test_listed_note_not_repeated(self):
        self.note("備用鑰匙放在鞋櫃第二層的藍色雨鞋裡")
        self.assertEqual(self.lead("我備用鑰匙放哪"), ("", []))
        self.assertNotIn(xl_host.RECALL_HEAD, self.say("我備用鑰匙放哪"))

    def test_ours_kept_apart_from_his(self):
        self.note("說好下雪要一起去合歡山看雪", "us", days=2)
        self.fill("us")
        text, _ids = self.lead("合歡山下雪了")
        self.assertIn(xl_host.RECALL_US + "\n・[我單方面｜2 天沒動靜] 說好下雪要一起去合歡山看雪", text)
        self.assertNotIn(xl_host.RECALL_HIM, text)

    def test_only_current_version(self):
        old = self.note("他的車位在地下二樓 53 號", days=5)
        gone = self.note("他的車位旁邊有柱子", days=5)
        xl_bond.fix(self.db, OWNER, old, "他的車位改到地下三樓 18 號", now=self.now - 4 * 86400)
        xl_bond.retract(self.db, OWNER, gone, now=self.now - 4 * 86400)
        self.fill()
        text, ids = self.lead("他的車位在哪")
        self.assertEqual(len(ids), 1)
        self.assertIn("地下三樓 18", text)
        self.assertNotIn("地下二樓", text)
        self.assertNotIn("柱子", text)

    def test_standby_and_other_owner_stay_out(self):
        self.note("備用鑰匙放在鞋櫃裡", days=3)
        self.fill()
        with mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: True):
            self.assertEqual(self.lead("我備用鑰匙放哪"), ("", []))
        self.assertEqual(xl_bond.unlisted(self.db, "別人", now=self.now), [])

    def test_same_quota_and_no_id_clash(self):
        """名額照樣是 3 條；記憶庫剛好也有 1 號，兩條都算得到、不互相蓋掉。"""
        rows = [mem(str(i), f"使用者看青瓷坊展覽第{i}次") for i in range(1, 9)]
        line_memory_live.sync(self.archive, rows, now=10)
        first = self.note("青瓷坊開窯那天他請我吃冰", days=3)
        self.fill()
        ids = [m["id"] for m in xl_host._recall_pool(self.host)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn(str(first), ids)
        self.assertIn(f"bond:{first}", ids)
        self.assertEqual(len(self.lead("青瓷坊今天會開窯嗎")[1]), xl_recall_rank.TOP)

    def test_everyday_words_bring_nothing(self):
        for text in ("備用鑰匙放在鞋櫃第二層的藍色雨鞋裡", "車位是地下二樓 53", "對鳳梨會過敏，嘴巴會腫"):
            self.note(text, days=3)
        self.fill()
        for text in ("好累", "早安", "我到公司了", "晚安", "哈哈哈", "今天好冷"):
            self.assertEqual(self.lead(text), ("", []), text)

    def test_one_side_unreadable_keeps_the_other(self):
        self.note("備用鑰匙放在鞋櫃第二層的藍色雨鞋裡", days=3)
        self.fill()
        line_memory_live.sync(self.archive, [mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=10)
        with mock.patch.object(xl_host, "_archive_source", return_value=None):
            self.assertIn("藍色雨鞋", self.lead("我備用鑰匙放哪")[0])
        with mock.patch.object(xl_bond, "unlisted", side_effect=RuntimeError("x")):
            self.assertEqual(self.lead("青瓷坊今天會開窯嗎")[1], ["h1"])


class RecallPool(Base):
    """xl_host._recall_pool：讀即時表；來源已不在（gone_at）的不帶，他更正過的照帶、附上現在是什麼。"""

    def setUp(self):
        super().setUp()
        line_memory_live.init(self.archive)

    def sync(self, rows, now):
        line_memory_live.sync(self.archive, rows, now=now)

    def pool_ids(self):
        return [m["id"] for m in xl_host._recall_pool(self.host)]

    def test_same_day_memory_recalled(self):
        """今天才記的，不用等明天 04:00 備份就召回得到。"""
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=10)
        prompt = self.say("青瓷坊今天會開窯嗎")
        self.assertIn("使用者最喜歡的工坊是青瓷坊", prompt)

    def test_gone_is_filtered_and_corrected_is_marked(self):
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊"), mem("h2", "使用者討厭青瓷坊")], now=10)
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=20)  # h2 在來源裡被刪了
        mark_wrong(self.archive, "h1")
        self.assertEqual(self.pool_ids(), ["h1"])
        self.assertIn("使用者最喜歡的工坊是青瓷坊（後來查過，這條記錯了）", self.say("青瓷坊今天會開窯嗎"))

    def test_corrected_shows_what_it_is_now(self):
        """接手的那一版在，就把現在的說法附上去。"""
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=10)
        mark_wrong(self.archive, "h1")
        new = self.archive.execute("INSERT INTO memory_validity (memory_id, content, valid_from) VALUES ('h7', '使用者最喜歡的工坊是白瓷坊', 3)")
        self.archive.execute("UPDATE memory_validity SET superseded_by=? WHERE memory_id='h1'", (new.lastrowid,))
        self.archive.commit()
        self.assertIn("使用者最喜歡的工坊是青瓷坊（他後來更正過，現在是：使用者最喜歡的工坊是白瓷坊）", self.say("青瓷坊今天會開窯嗎"))

    def test_no_false_block_readded_same_content(self):
        """反例 1：同內容被刪後又重新記一次（新 id），新的照樣召回。"""
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=10)
        self.sync([], now=20)
        self.sync([mem("h9", "使用者最喜歡的工坊是青瓷坊")], now=30)
        self.assertEqual(self.pool_ids(), ["h9"])
        self.assertIn("使用者最喜歡的工坊是青瓷坊", self.say("青瓷坊今天會開窯嗎"))

    def test_no_false_block_edited_new_version(self):
        """反例 2：改字後（同 id 新內容）召回的是新版本；舊字不再出現。"""
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=10)
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊，最近也看白瓷坊", at=300)], now=20)
        prompt = self.say("青瓷坊今天會開窯嗎")
        self.assertIn("最近也看白瓷坊", prompt)

    def test_no_false_block_same_topic_others(self):
        """反例 3：同話題一條被刪、一條被標錯，其他同話題的照樣召回，沒有更正的標記。"""
        rows = [mem("h1", "使用者最喜歡的工坊是青瓷坊"), mem("h2", "使用者每週六看青瓷坊直播"),
                mem("h3", "使用者小時候去過青瓷坊本館")]
        self.sync(rows, now=10)
        self.sync(rows[1:], now=20)
        mark_wrong(self.archive, "h3")
        self.assertEqual(self.pool_ids(), ["h2", "h3"])
        said = self.say("青瓷坊今天會開窯嗎")
        self.assertIn("使用者每週六看青瓷坊直播", said)
        self.assertNotIn("使用者每週六看青瓷坊直播（", said)

    def test_no_false_block_revived(self):
        """反例 4：被刪後又還原（同 id 回到來源），照樣召回。"""
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=10)
        self.sync([], now=20)
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=30)
        self.assertEqual(self.pool_ids(), ["h1"])

    def test_filtered_logged_without_content(self):
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊"), mem("h2", "使用者討厭青瓷坊")], now=10)
        self.sync([mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=20)
        mark_wrong(self.archive, "h1")
        with mock.patch.object(guard_events, "note") as note:
            self.pool_ids()
            self.pool_ids()  # 次數沒變就不重記
        calls = sorted(c.args for c in note.call_args_list)
        self.assertEqual(calls, [("RECALL_GONE", "memory_live", "block", "xl_host.recall_pool", 1)])
        self.assertNotIn("青瓷坊", repr(note.call_args_list))

    def test_no_table_yet(self):
        self.archive.execute("DROP TABLE xl_memory_live")
        self.assertEqual(xl_host._recall_pool(self.host), [])
        self.assertEqual(xl_host._recall_lead(self.host, "青瓷坊今天會開窯嗎"), ("", []))

    def test_file_archive_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "line_archive.sqlite3"
            conn = sqlite3.connect(path)
            line_memory_live.init(conn)
            line_memory_live.sync(conn, [mem("h1", "使用者最喜歡的工坊是青瓷坊")], now=10)
            conn.close()
            self.host.archive = path
            self.assertEqual(self.pool_ids(), ["h1"])
            self.host.archive = Path(tmp) / "missing.sqlite3"
            self.assertEqual(self.pool_ids(), [])

    def test_backup_folder_no_longer_read(self):
        """不留讀 gz 的回退。"""
        self.assertFalse(hasattr(xl_host, "MEMORY_BACKUPS"))
        self.assertFalse(hasattr(self.host, "memory_backups"))


if __name__ == "__main__":
    unittest.main()

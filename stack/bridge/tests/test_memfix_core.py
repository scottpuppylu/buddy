"""只用假資料與暫存資料庫。"""
import asyncio
import datetime
import gzip
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_care  # noqa: E402
import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_inner  # noqa: E402
import line_memory  # noqa: E402
import line_memory_backup as B  # noqa: E402
import line_memreuse  # noqa: E402
import line_nightly as N  # noqa: E402
import line_sqlite  # noqa: E402

DAY = 86400
NOW = int(time.mktime((2026, 11, 20, 5, 0, 0, 0, 0, -1)))


def mem(mid, content, path="line/preferences", created=None, updated=None):
    at = NOW - DAY if created is None else created
    return {"id": mid, "content": content, "path": path, "type": "user" if path == "line/preferences" else "context",
            "created_at": at, "updated_at": at if updated is None else updated}


class FakeWeb:
    model = "deepseek-flash"

    def __init__(self, memories=(), replies=None):
        self.memories_list = [dict(m) for m in memories]
        self.replies = replies or {}
        self.deleted = []
        self.added = []
        self.calls = []
        self.next_id = 100
        self.context = None

    async def memories(self):
        return [dict(m) for m in self.memories_list]

    async def add_memory(self, content, *, type="context", path="line/preferences"):
        self.next_id += 1
        rec = {"id": f"r-{self.next_id}", "content": content, "type": type, "path": path,
               "created_at": NOW, "updated_at": NOW}
        self.memories_list.append(rec)
        self.added.append(rec)
        return dict(rec)

    async def call(self, method, path, json=None, **kwargs):
        self.calls.append((method, path, json))
        if method == "GET" and path == "/api/v1/memories/":
            return [dict(m) for m in self.memories_list]
        if method == "DELETE":
            mid = path.rsplit("/", 1)[-1]
            self.deleted.append(mid)
            self.memories_list = [m for m in self.memories_list if m["id"] != mid]
            return True
        if path == "/api/v1/memories/add":
            return await self.add_memory(json["content"], type=json.get("type", "user"),
                                         path=json.get("path", "line/preferences"))
        if path == "/api/chat/completions":
            sys_prompt = (json.get("messages") or [{}])[0].get("content", "")
            for prefix, reply in self.replies.items():
                if sys_prompt.startswith(prefix):
                    return {"choices": [{"message": {"content": reply}}]}
            return {"choices": [{"message": {"content": "{}"}}]}
        if path.startswith("/api/v1/chats/list"):
            return []
        raise AssertionError((method, path))


class PurgeTrashA3Tests(unittest.TestCase):
    """核心版本：存、換、退回，使用中的那版不被刪。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_purge_clears_outbox_source_and_keeps_active_core_version(self):
        db = self.ctx.db
        secret = "秘密刪除的原話（測試用）"
        self.ctx.log_memory_event("add", "del1", None, secret, now=NOW - 30 * DAY,
                                  evidence={"evidence": secret, "said_at": NOW - 30 * DAY, "speaker": "user"})
        self.ctx.log_memory_event("delete", "del1", secret, None, source="panel", now=NOW - 20 * DAY)
        op1 = line_facts.outbox_begin(db, "add", secret, "user", "line/preferences",
                                      source={"evidence": secret, "said_at": NOW - 30 * DAY}, now=NOW - 30 * DAY)
        line_facts.outbox_mark(db, op1, "committed", "del1", now=NOW - 30 * DAY)
        # 模擬已經先清過 content/before、只剩 source 殘留的舊列
        op2 = line_facts.outbox_begin(db, "add", None, "user", "line/preferences",
                                      source={"evidence": secret, "said_at": NOW - 30 * DAY}, now=NOW - 30 * DAY)
        line_facts.outbox_mark(db, op2, "committed", "del1", now=NOW - 30 * DAY)
        # active=1 的 core_versions 也包含 del1（以及留下的 keep1）
        vid = N.save_core(db, f"## 偏好\n- {secret}\n- 喜歡藍色", ["del1", "keep1"], "rules", NOW - 5 * DAY)
        self.assertIsNotNone(vid)

        self.assertEqual(N.purge_trash(db, NOW), 1)

        sources = [r[0] for r in db.execute("SELECT source FROM memory_outbox WHERE op_id IN (?, ?)", (op1, op2))]
        self.assertEqual(sources, [None, None])
        row = db.execute("SELECT active, ids, text FROM core_versions WHERE id=?", (vid,)).fetchone()
        self.assertIsNotNone(row)  # 使用中的版本不該整列刪掉
        self.assertEqual(row[0], 1)
        self.assertNotIn("del1", json.loads(row[1]))
        self.assertIn("keep1", json.loads(row[1]))
        self.assertNotIn(secret, row[2])
        self.assertIn("喜歡藍色", row[2])


class BackupA4Tests(unittest.TestCase):
    """備份和還原。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "backups"
        patcher = mock.patch.object(B, "FOLDER", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_run_item_catches_httpx_and_notifies_after_three_v17(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_care.init(db)
        self.addCleanup(db.close)

        class DownWeb:
            async def memories(self):
                raise httpx.ConnectError("down")

        sent = []

        class Sched:
            def __init__(self):
                self.db = db
                self.webui = DownWeb()

            async def deliver(self, ch, owner, text):
                sent.append(text)

        sched = Sched()
        with mock.patch.object(B, "snapshot_databases", return_value=[]):
            for minute in (0, 11, 42):
                out = asyncio.run(B.daily(sched, "owner", datetime.datetime(2026, 11, 20, 5, minute)))
                self.assertIsNone(out)  # memories 沒成功不應回傳不存在的路徑
        done, tries, _ = B.item_state(db, "memories", "2026-11-20")
        self.assertEqual((done, tries), (False, 3))
        self.assertEqual(len(sent), 1)
        self.assertIn("記憶備份", sent[0])

    def test_write_verifies_before_replace_and_verify_checks_sha256_t22(self):
        old_dt = datetime.datetime(2026, 10, 1, 4, 0)
        for d in range(B.BACKUP_DAYS):
            B.write([mem("m1", "舊的好備份")], now=old_dt + datetime.timedelta(days=d))
        self.assertEqual(len(list(self.folder.glob("memories-*.json.gz"))), B.BACKUP_DAYS)

        # verify 要偵測內容被竄改（sha256 不合）
        latest_path = sorted(self.folder.glob("memories-*.json.gz"))[-1]
        self.assertTrue(B.verify(latest_path, 1))
        with gzip.open(latest_path, "rt", encoding="utf-8") as f:
            payload = json.load(f)
        self.assertIn("sha256", payload)
        payload["memories"][0]["content"] = "被竄改"
        with gzip.open(latest_path, "wt", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        self.assertFalse(B.verify(latest_path, 1))

        # 寫入階段若驗證失敗，絕不能輪替刪掉舊備份
        with mock.patch.object(B, "verify", return_value=False):
            with self.assertRaises(ValueError):
                B.write([mem("m2", "壞掉的新備份")], now=old_dt + datetime.timedelta(days=B.BACKUP_DAYS + 1))
        self.assertEqual(len(list(self.folder.glob("memories-*.json.gz"))), B.BACKUP_DAYS)

    def test_mirror_and_snapshot_failure_checks_t22(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_care.init(db)
        self.addCleanup(db.close)
        day = datetime.datetime(2026, 11, 20, 5, 0)
        self.folder.mkdir(parents=True, exist_ok=True)
        B.write([mem("m1", "要複製的")], now=day)
        line_care.mark(db, "mirror_on", "1")
        line_care.mark(db, "mirror_path", str(Path(self.tmp.name) / "mirror"))
        with mock.patch.object(B, "mirror_all", mock.AsyncMock(return_value=0)):
            ok, _ = asyncio.run(B.run_item(db, None, "mirror", day))
            self.assertFalse(ok)
        # DB 存在但 snapshot_databases 回空時也算失敗
        fake_db = Path(self.tmp.name) / "bridge.sqlite3"
        sqlite3.connect(str(fake_db)).close()
        with mock.patch.dict(os.environ, {"DB_PATH": str(fake_db)}), \
                mock.patch.object(B, "snapshot_databases", return_value=[]):
            ok, _ = asyncio.run(B.run_item(db, None, "snapshot", day))
            self.assertFalse(ok)

    def test_restore_refuses_none_and_preserves_provenance_in_empty_dir_t23_v22(self):
        # 1) webui.memories() 回傳 None 不得當成空庫重寫
        class NoneWeb:
            async def memories(self):
                return None

        path, _ = B.write([mem("orig-1", "他對花生過敏")], now=datetime.datetime(2026, 11, 20, 4, 0))
        with self.assertRaises(RuntimeError):
            asyncio.run(B.restore(NoneWeb(), path))

        # 2) 從來源環境寫入備份（含原話出處、重要度、event_date），再到全新空資料夾還原並驗證
        src_dir = Path(self.tmp.name) / "src"
        src_dir.mkdir()
        src_ctx = LC.LineContext(str(src_dir / "archive.sqlite3"))
        self.addCleanup(src_ctx.db.close)
        src_ctx.log_memory_event("add", "orig-1", None, "媽媽 11/25 看牙", "context", "line/agreements", "review",
                                 importance=3, now=NOW,
                                 evidence={"evidence": "我媽下週三看牙", "said_at": NOW - 60, "speaker": "user"})
        line_facts.set_meta(src_ctx.db, "orig-1", "scheduled", "2026-11-25", now=NOW)
        mems = [{"id": "orig-1", "content": "媽媽 11/25 看牙", "type": "context", "path": "line/agreements",
                 "created_at": NOW, "updated_at": NOW}]
        bak_path, _ = B.write(mems, folder=self.folder, now=datetime.datetime(2026, 11, 20, 4, 5), context=src_ctx)

        empty_dir = Path(self.tmp.name) / "empty_restore"
        empty_dir.mkdir()
        dst_ctx = LC.LineContext(str(empty_dir / "archive.sqlite3"))
        self.addCleanup(dst_ctx.db.close)
        dst_web = FakeWeb([])
        dst_web.context = dst_ctx
        res = asyncio.run(B.restore(dst_web, bak_path, context=dst_ctx))
        self.assertEqual(len(res), 1)
        new_id = dst_web.memories_list[0]["id"]
        self.assertEqual(line_facts.evidence_of(dst_ctx.db, new_id), "我媽下週三看牙")
        self.assertEqual(dst_ctx.importance_of().get(new_id), 3)
        self.assertEqual(line_facts.meta(dst_ctx.db).get(new_id), {"fact_kind": "scheduled", "event_date": "2026-11-25"})


class CoreSnapshotA5Tests(unittest.TestCase):
    """核心區快照什麼時候失效、什麼時候重建。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.saved = (LC.CORE_MODE, LC.CORE_TOTAL, LC.CORE_ITEMS, LC.CORE_TOKENS, LC.CERTAINTY,
                      LC.CORE_CHARS)

    def tearDown(self):
        (LC.CORE_MODE, LC.CORE_TOTAL, LC.CORE_ITEMS, LC.CORE_TOKENS, LC.CERTAINTY,
         LC.CORE_CHARS) = self.saved

    def test_pin_core_invalidates_on_settings_rollback_and_new_year_v7_t6_t39_v10(self):
        # 這題測「改設定要讓快照失效」；critical_keep（預設開）會讓過敏一定留在核心，
        # small/1 筆時兩版內容剛好一樣，所以這題關掉它，只看快照失效本身。
        self.enterContext(mock.patch.dict(line_memreuse._on, {"critical_keep": False}))
        mems = [mem("a", "喜歡喝烏龍茶"), mem("b", "對花生過敏", path="profile/health")]
        self.ctx.log_memory_event("add", "a", None, "喜歡喝烏龍茶", now=NOW)
        self.ctx.refresh_levels()
        chat = {}
        LC.CORE_MODE, LC.CERTAINTY = "all", True
        core1, _ = self.ctx.pin_core(chat, mems, "t1", now=NOW)
        # 改設定（CORE_ITEMS / CERTAINTY / CORE_MODE）必須馬上重建快照
        LC.CERTAINTY = False
        self.ctx.refresh_levels()
        core2, _ = self.ctx.pin_core(chat, mems, "t1", now=NOW + 10)
        self.assertNotEqual(core1, core2)

        LC.CORE_MODE, LC.CORE_ITEMS = "small", 1
        core3, _ = self.ctx.pin_core(chat, mems, "t1", now=NOW + 20)
        self.assertNotEqual(core2, core3)

        # 回滾核心版本也要立即失效快照
        N.save_core(self.ctx.db, "第一版核心", ["a", "b"], "rules", NOW)
        N.save_core(self.ctx.db, "第二版核心", ["a", "b"], "rules", NOW + 60)
        LC.CORE_MODE = "all"
        self.ctx.pin_core(chat, mems, "t1", now=NOW + 30)
        old_cfg = chat[LC.SNAPSHOT_KEY].get("cfg")
        N.rollback_core(self.ctx.db)
        self.ctx.pin_core(chat, mems, "t1", now=NOW + 40)
        self.assertNotEqual(chat[LC.SNAPSHOT_KEY].get("cfg"), old_cfg)
        # 下一晚 save_core 不應再用同一份被退回的「第二版核心」蓋過回滾
        self.assertIsNone(N.save_core(self.ctx.db, "第二版核心", ["a", "b"], "rules", NOW + DAY))
        active = self.ctx.db.execute("SELECT text FROM core_versions WHERE active=1").fetchone()[0]
        self.assertEqual(active, "第一版核心")

        # 跨年後年份格式改變，快照重建且 _outside_core 不重複撈出
        dec31 = time.mktime((2026, 12, 31, 23, 50, 0, 0, 0, -1))
        jan01 = time.mktime((2027, 1, 1, 0, 10, 0, 0, 0, -1))
        core_dec, _ = self.ctx.pin_core(chat, mems, "t1", now=dec31)
        self.assertIn("11/19", core_dec)
        core_jan, _ = self.ctx.pin_core(chat, mems, "t1", now=jan01)
        self.assertIn("2026/11/19", core_jan)
        self.assertEqual(list(self.ctx._outside_core(mems, core_jan)), [])

    def test_active_compressed_rejects_edited_content_and_batches_large_v9_t34(self):
        mems = [mem(f"m{i}", f"第{i}條長期記憶內容在這裡") for i in range(65)]
        # 超過 60 條時 compress_core 應分批呼叫，不單次塞爆
        calls = []

        class BatchWeb(FakeWeb):
            async def call(self, method, path, json=None, **kwargs):
                if path == "/api/chat/completions":
                    calls.append(json)
                    payload = __import__("json").loads(json["messages"][1]["content"])
                    items = payload["memories"]
                    lines = [{"section": items[0]["section"], "text": f"批次摘要{len(calls)}",
                              "items": [item["n"] for item in items]}]
                    return {"choices": [{"message": {"content": __import__("json").dumps({"lines": lines}, ensure_ascii=False)}}]}
                return await super().call(method, path, json=json, **kwargs)

        LC.CORE_MODE, LC.CORE_TOTAL = "all", 100
        asyncio.run(N.version_core(self.ctx, BatchWeb(mems), mems, NOW))
        self.assertGreaterEqual(len(calls), 2)
        self.assertIsNotNone(N.active_compressed(self.ctx.db, mems))
        # 修改其中一條的內容（ID 覆蓋率仍 > 90%），必須判定失效回傳 None
        edited = list(mems)
        edited[0] = mem("m0", "第0條完全改口成新的內容")
        self.assertIsNone(N.active_compressed(self.ctx.db, edited))

        # 刪除一條 covered ID（即便仍 >= 90%）也要失效
        removed = mems[1:]
        self.assertIsNone(N.active_compressed(self.ctx.db, removed))

    def test_compressed_core_not_duplicated_by_outside_core_v9(self):
        mems = [mem("a", "他非常喜歡去京都旅行看楓葉"), mem("b", "他每天早上都喝黑咖啡")]
        digests = N._content_digests(mems)
        N.save_core(self.ctx.db, "## 約定與背景\n- 愛去京都看楓葉，常喝黑咖啡", ["a", "b"], "compressed", NOW,
                    source_digests=digests)
        compressed = N.active_compressed(self.ctx.db, mems)
        self.assertIsNotNone(compressed)
        self.assertEqual(list(self.ctx._outside_core(mems, compressed)), [])

    def test_small_mode_always_prioritizes_profile_memories_v8(self):
        LC.CORE_MODE, LC.CORE_ITEMS, LC.CORE_TOKENS = "small", 12, 5000
        mems = [mem(f"imp{i}", f"重要度三的一般事項第{i}條", "line/preferences", created=NOW + i) for i in range(15)]
        prof = mem("prof1", "使用者對花生嚴重過敏", "profile/health", created=NOW - 5000)
        for m in mems:
            self.ctx.log_memory_event("add", m["id"], None, m["content"], importance=3, now=NOW)
        self.ctx.log_memory_event("add", "prof1", None, prof["content"], importance=1, now=NOW)
        block = self.ctx.small_block(mems + [prof])
        self.assertIn("花生嚴重過敏", block)


class TimeAndMsA7Tests(unittest.TestCase):
    """時間詞（含 >=40 句 time_window 測試與毫秒時間戳）。"""

    NOW_TW = time.mktime((2026, 11, 22, 19, 0, 0, 0, 0, -1))  # 週日

    @staticmethod
    def d(ts):
        return time.strftime("%Y-%m-%d", time.localtime(ts))

    def test_forty_plus_time_window_cases_v48_t36(self):
        valid_cases = [
            ("民國113年11月18日我們聊過什麼", "2024-11-18", 1),
            ("民國113/11/18那天", "2024-11-18", 1),
            ("民國115年1月2日", "2026-01-02", 1),
            ("上禮拜二去了哪", "2026-11-10", 1),
            ("上週五我說了什麼", "2026-11-13", 1),
            ("上星期一的對話", "2026-11-09", 1),
            ("這週三聊了什麼", "2026-11-18", 1),
            ("本禮拜四", "2026-11-19", 1),
            ("上上週二那天", "2026-11-03", 1),
            ("上禮拜六在做啥", "2026-11-14", 2),  # 上週末
            ("上週我們聊什麼", "2026-11-09", 7),
            ("這週聊了什麼", "2026-11-16", 7),
            ("一天前", "2026-11-21", 1),
            ("兩天前", "2026-11-20", 1),
            ("十天前", "2026-11-12", 1),
            ("十二天前", "2026-11-10", 1),
            ("十四天前", "2026-11-08", 1),
            ("二十天前", "2026-11-02", 1),
            ("二十五天前", "2026-10-28", 1),
            ("三十天前", "2026-10-23", 1),
            ("六十天前", "2026-09-23", 1),
            ("14天前", "2026-11-08", 1),
            ("昨天聊了什麼", "2026-11-21", 1),
            ("前天說的事", "2026-11-20", 1),
            ("大前天", "2026-11-19", 1),
            ("上個月聊了啥", "2026-10-01", 31),
            ("2025年11月3日", "2025-11-03", 1),
            ("2024/12/25那天", "2024-12-25", 1),
            ("11月3日那天", "2026-11-03", 1),
            ("12月25日", "2025-12-25", 1),
        ]
        invalid_cases = [
            "12月3次了",
            "1月2個禮拜",
            "3月5個小時都在開會",
            "12月300元而已",
            "6月8個人一起去",
            "2月31日那天",
            "13月2日",
            "今天好累",
            "你今天好可愛",
            "蛋糕吃了1/2",
            "這部電影我給9/10",
            "4月10分鐘就好",
        ]
        self.assertGreaterEqual(len(valid_cases) + len(invalid_cases), 40)
        for text, want_day, want_days in valid_cases:
            with self.subTest(valid=text):
                win = LC.time_window(text, self.NOW_TW)
                self.assertIsNotNone(win, text)
                self.assertEqual(self.d(win[0]), want_day)
                self.assertEqual(round((win[1] - win[0]) / DAY), want_days)
        for text in invalid_cases:
            with self.subTest(invalid=text):
                self.assertIsNone(LC.time_window(text, self.NOW_TW), text)


class NightlyAndBTests(unittest.TestCase):
    """記憶事件紀錄和每晚整理的步驟。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_log_memory_event_propagates_track_error_and_outbox_stays_sent_t42(self):
        with mock.patch.object(line_facts, "track", side_effect=sqlite3.OperationalError("boom")):
            with self.assertRaises(sqlite3.OperationalError):
                self.ctx.log_memory_event("add", "m1", None, "喜歡咖啡")
        self.assertEqual(self.ctx.memory_events(10), [])
        web = FakeWeb([])
        web.context = self.ctx
        with mock.patch.object(line_facts, "track", side_effect=sqlite3.OperationalError("boom")):
            asyncio.run(line_memory._write(web, self.ctx.db, "add",
                                           {"content": "喜歡咖啡", "type": "user", "path": "line/preferences"},
                                           None, source={"evidence": "喜歡咖啡", "speaker": "user"}))
        self.assertEqual(line_facts.outbox_counts(self.ctx.db).get("sent"), 1)
        self.assertEqual(line_facts.outbox_counts(self.ctx.db).get("committed", 0), 0)

    def test_memory_panel_reports_failure_t26(self):
        web = FakeWeb([])
        with mock.patch.object(line_memory, "remember", mock.AsyncMock(return_value=None)):
            reply = asyncio.run(app.memory_panel(web, "remember 我喜歡看海", card=False))
            self.assertNotIn("已記住", reply)
        with mock.patch.object(line_memory, "remember", mock.AsyncMock(return_value={"id": "m1"})):
            self.assertIn("已記住", asyncio.run(app.memory_panel(web, "remember 我對花生不過敏", card=False)))

    def test_nightly_scan_beyond_200_refresh_levels_newest_merge_and_fail_flag_a10(self):
        self.addCleanup(setattr, LC, "CORE_MODE", LC.CORE_MODE)  # 預設改 layered 後，這題測的是 all 模式專屬行為
        LC.CORE_MODE = "all"
        # 1) >200 條仍掃到第 205、206 條矛盾
        mems = [mem(f"m{i}", f"第{i}件普通日常小事") for i in range(210)]

        class ContradictWeb(FakeWeb):
            async def call(self, method, path, json=None, **kwargs):
                if path == "/api/chat/completions":
                    items = __import__("json").loads(json["messages"][1]["content"])["memories"]
                    contents = [it["content"] for it in items]
                    pairs = []
                    if any("第205件" in c for c in contents) and any("第206件" in c for c in contents):
                        a = next(it["n"] for it in items if "第205件" in it["content"])
                        b = next(it["n"] for it in items if "第206件" in it["content"])
                        pairs = [{"a": a, "b": b, "why": "測試第205與206"}]
                    return {"choices": [{"message": {"content": __import__("json").dumps({"pairs": pairs})}}]}
                return await super().call(method, path, json=json, **kwargs)

        found = asyncio.run(N.scan_contradictions(ContradictWeb(mems), mems))
        self.assertTrue(any(set(ids) == {"m205", "m206"} for _, ids, _ in found))

        # 2) merge_same 留最新、run 後續用新清單、version_core 更新 levels、步驟失敗不標完成
        dup_old = mem("d_old", "他不吃辣", created=NOW - 10 * DAY, updated=NOW - 10 * DAY)
        dup_new = mem("d_new", "他不吃辣！", created=NOW - 1 * DAY, updated=NOW - 1 * DAY)
        pool = [mem(f"k{i}", f"獨立條目編號{i}之生活細節") for i in range(20)] + [dup_old, dup_new]
        web = FakeWeb(pool)
        saved_dup = N.DUP_MERGE
        N.DUP_MERGE = "on"
        self.addCleanup(setattr, N, "DUP_MERGE", saved_dup)
        seen_version_ids = []

        async def spy_version(ctx, w, memories, now):
            seen_version_ids.extend(m["id"] for m in memories)
            return None

        with mock.patch.object(N, "version_core", spy_version):
            report = asyncio.run(N.run(self.ctx, web, NOW))
        self.assertEqual(web.deleted, ["d_old"])  # 保留最新 d_new，刪除並失效最舊 d_old
        self.assertNotIn("d_old", seen_version_ids)  # 後續拿合併後的新清單

        # version_core 會先刷新 _levels
        self.ctx.log_memory_event("add", "s1", None, "她喜歡貓", now=NOW,
                                  evidence={"evidence": "我喜歡貓", "said_at": NOW, "speaker": "user"})
        self.ctx._levels = None
        asyncio.run(N.version_core(self.ctx, FakeWeb([mem("s1", "她喜歡貓")]), [mem("s1", "她喜歡貓")], NOW))
        self.assertIsNotNone(self.ctx._levels)

        # 任一步回傳 failed: 時，nightly_day 不得標記為今天完成
        today = time.strftime("%Y-%m-%d", time.localtime(NOW))
        self.ctx._set_meta("nightly_day", "")
        with mock.patch.object(N, "due", return_value=True), \
                mock.patch.object(N, "run", mock.AsyncMock(return_value={"memories_before": 5, "diaries": "failed:Timeout"})):
            asyncio.run(self.ctx.nightly(web, now=NOW))
        self.assertNotEqual(self.ctx._meta("nightly_day"), today)


class CoreMiscGTests(unittest.TestCase):
    """核心區和用量的其他情形。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_focus_compacts_in_core_and_week_note_receives_now_v32_v55(self):
        long_text = "表姊在青嵐車站準備下週三搬家要帶的二十幾個箱子而且要借車跑三趟"
        m = mem("f1", long_text)
        line_facts.set_meta(self.ctx.db, "f1", "scheduled", "2026-11-25")
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO diary_week VALUES ('2026-W46', '那週的回顧', '中', '[]', ?)", (NOW,))
        core = f"- {long_text}"
        # 50 天後的 now，傳給 life_block 應該因超過 21 天而回傳 None（不再讀真實 time.time()）
        life = self.ctx.life_block([m], now=NOW + 50 * DAY, core=core)
        self.assertNotIn("那週的回顧", life)
        # 在核心區裡已有的長記憶，focus_block 應只給短指標而不重複全文
        focus = self.ctx.focus_block([m], now=NOW, core=core)
        self.assertIn("青嵐車站", focus)
        self.assertNotIn("借車跑三趟", focus)

    def test_window_and_related_dedup_and_fts_when_units_empty_v33_t48(self):
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO archive VALUES ('u1', 'c1', 'user', '昨天去大安森林公園散步看到松鼠', ?)",
                                (NOW - DAY,))
            self.ctx.db.execute("INSERT INTO archive VALUES ('a1', 'c1', 'assistant', '松鼠很可愛耶', ?)",
                                (NOW - DAY + 5,))
        self.ctx._build_units()
        web = FakeWeb([])
        _, _, related = asyncio.run(self.ctx.build(web, "昨天大安森林公園松鼠", set()))
        self.assertEqual(related.count("昨天去大安森林公園散步看到松鼠"), 1)

        # _units 為空時 related 仍回傳 FTS 命中（先加至少 3 字詞驗證非 FTS 改造路徑）
        self.ctx._units = []
        self.ctx._postings = {}
        out = self.ctx.related("大安森林公園", set())
        self.assertIn("松鼠", out)

    def test_sections_budget_includes_certainty_tags_v34(self):
        saved = LC.CORE_MODE, LC.SECTIONS, LC.CORE_CHARS, LC.CERTAINTY
        try:
            LC.CORE_MODE = "sections"
            LC.CERTAINTY = True
            LC.SECTIONS = (("你的偏好與相處方式", "preference", 35),)
            LC.CORE_CHARS = 35
            m1 = mem("m1", "他非常喜歡去京都看紅葉", created=NOW)
            m2 = mem("m2", "他很喜歡去大阪吃章魚燒", created=NOW + 1)
            self.ctx.refresh_levels()  # 兩條都是 bare -> 加上 " [只記得有這回事]"（10 字）
            block = self.ctx.memory_block([m1, m2])
            lines = [ln for ln in block.splitlines() if ln.startswith("- ")]
            self.assertEqual(sum(len(ln) + 1 for ln in lines) <= 35, True, block)
        finally:
            LC.CORE_MODE, LC.SECTIONS, LC.CORE_CHARS, LC.CERTAINTY = saved

    def test_dead_constants_removed_and_app_sources_and_locked_db_v54_t46_v56_v57(self):
        self.assertFalse(hasattr(LC, "MEMORY_CHARS"))
        self.assertFalse(hasattr(LC, "EPISODE_ITEMS"))

        tmp_db = os.path.join(self.tmp.name, "bridge.sqlite3")
        with mock.patch.dict(os.environ, {"DB_PATH": tmp_db}):
            bdb = app.open_db()
            self.addCleanup(bdb.close)
        self.assertIsInstance(bdb, line_sqlite.LockedConnection)

        # SOURCES 應含 "manual" 中文標籤
        web = FakeWeb([])
        web.context = self.ctx
        self.ctx.log_memory_event("add", "m1", None, "固定週五游泳", source="manual", now=NOW)
        hooks = app.panel_hooks(bdb, web, None)
        ev_list = asyncio.run(hooks["memory_events"]())
        self.assertEqual(ev_list[0]["label"], "新增・手動記住")

    def test_unit_similarity_negative_cache_v58(self):
        class SpyEmbed:
            def available(self):
                return True

            def embed(self, texts, prefix):
                return [[1.0, 0.0] for _ in texts]

        self.ctx.embedder = SpyEmbed()
        with self.ctx.db:
            for i in range(25):
                self.ctx.db.execute("INSERT INTO archive VALUES (?, 'c1', 'user', ?, ?)", (f"u{i}", f"第{i}句話測試", NOW + i))
        self.ctx._build_units()
        digests = self.ctx.unit_digests()
        with self.ctx.db:
            for d in digests[:20]:
                self.ctx.db.execute("INSERT INTO mem_vec VALUES (?, ?)", (d, b"\x00\x00\x80?\x00\x00\x00\x00"))
        # 追蹤真實 DB 查詢次數
        queries = []
        orig_exec = line_sqlite.LockedConnection.execute

        def spy_exec(conn_self, sql, params=()):
            if conn_self is self.ctx.db and "FROM mem_vec WHERE digest IN" in sql:
                queries.append(sql)
            return orig_exec(conn_self, sql, params)

        with mock.patch.object(line_sqlite.LockedConnection, "execute", spy_exec):
            self.ctx.unit_similarity("測試查詢一")
            self.ctx.unit_similarity("測試查詢二")
        # 第二輪針對同樣 5 條還沒算向量的，不應重查 SQLite mem_vec
        self.assertEqual(len(queries), 1)
        # backfill 之後應清除負快取並寫入快取
        self.assertEqual(self.ctx.backfill_unit_vectors(limit=5), 5)
        for d in digests[20:]:
            self.assertNotIn(d, self.ctx.__dict__.get("_unit_vec_miss", set()))

    def test_usage_unknown_cache_and_core_line_sources_t7_t47(self):
        self.addCleanup(setattr, LC, "CORE_MODE", LC.CORE_MODE)  # 預設改 layered 後，這題測的是 all 模式專屬行為
        LC.CORE_MODE = "all"
        # 缺 cache 欄位時記錄為未知，不算入 hit_rate 分母
        self.ctx.record_usage("m", {"prompt_tokens": 1000, "completion_tokens": 50}, now=NOW)
        self.ctx.record_usage("m", {"prompt_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 500},
                                    "completion_tokens": 50}, now=NOW + 1)
        s = self.ctx.usage_summary(now=NOW + 2)
        self.assertEqual(s["turns"], 2)
        self.assertEqual(s["cached_unknown_turns"], 1)
        self.assertAlmostEqual(s["hit_rate"], 0.5, places=3)

        # 全部都未知時 hit_rate 為 None
        tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(tmp2.cleanup)
        ctx2 = LC.LineContext(os.path.join(tmp2.name, "u.sqlite3"))
        self.addCleanup(ctx2.db.close)
        ctx2.record_usage("m", {"prompt_tokens": 500, "completion_tokens": 10}, now=NOW)
        self.assertIsNone(ctx2.usage_summary(now=NOW + 1)["hit_rate"])

        # core_versions 儲存逐行來源 id
        mems = [mem("a1", "喜歡烏龍茶"), mem("a2", "養柴犬麻糬")]
        asyncio.run(N.version_core(self.ctx, FakeWeb(mems), mems, NOW))
        line_src = N.core_line_sources(self.ctx.db)
        self.assertTrue(line_src)
        all_ids = {i for row in line_src for i in row["ids"]}
        self.assertEqual(all_ids, {"a1", "a2"})


if __name__ == "__main__":
    unittest.main()

"""每晚整理。
假資料裡的矛盾和重複只列清單不刪；缺的日記補上並附原話 id；核心區有版本可退回；
使用者刪掉的記憶 14 天內救得回來、之後才清原文；standby 開著時不寫週記；記憶數不會掉超過 10%。"""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import her_name  # noqa: E402
import line_context as LC  # noqa: E402
import line_nightly as N  # noqa: E402

DAY = 86400
NOW = time.mktime((2026, 11, 18, 5, 40, 0, 0, 0, -1))  # 週三 05:40


def memory(mid, content, days_ago=5):
    at = int(NOW) - days_ago * DAY
    return {"id": mid, "content": content, "path": "line/preferences", "type": "context",
            "created_at": at, "updated_at": at}


class FakeWeb:
    """Open WebUI 假身：記憶清單、刪除紀錄、照系統提示詞回不同的 JSON。"""
    model = "deepseek-flash"

    def __init__(self, memories=(), replies=None):
        self.memories = [dict(m) for m in memories]
        self.replies = replies or {}
        self.deleted, self.prompts, self.added = [], [], []

    async def call(self, method, path, json=None, **kwargs):  # noqa: A002  # 跟 webui.call 一樣的參數名
        if method == "GET" and path == "/api/v1/memories/":
            return [dict(m) for m in self.memories]
        if method == "DELETE":
            mid = path.rsplit("/", 1)[-1]
            self.deleted.append(mid)
            self.memories = [m for m in self.memories if m["id"] != mid]
            return True
        if path == "/api/v1/memories/add":
            self.added.append(json["content"])
            return {"id": f"new{len(self.added)}"}
        system = json["messages"][0]["content"]
        self.prompts.append(system[:12])
        for head, reply in self.replies.items():
            if system.startswith(head):
                return {"choices": [{"message": {"content": reply}}]}
        return {"choices": [{"message": {"content": "{}"}}]}


class Settings:
    def __init__(self, **values):
        self.values = values

    def __enter__(self):
        self.saved = {k: getattr(N, k) for k in self.values}
        for k, v in self.values.items():
            setattr(N, k, v)

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            setattr(N, k, v)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def run_night(self, web, **kw):
        return asyncio.run(N.run(self.ctx, web, NOW, **kw))


class HealthScan(Base):
    MEMS = [memory("a", "他住在台中，騎車上班"), memory("b", "他已經搬到台北住了"),
            memory("c", "他喜歡貓。"), memory("d", "他喜歡貓"), memory("e", "他做的一件很長的事" * 40),
            memory("f", "他的密碼是 abc123456789"), memory("g", "他週末常去爬山"), memory("h", "他週末常去爬山喔")]

    def test_listed_not_deleted(self):
        web = FakeWeb(self.MEMS, {f"你幫{her_name.HER}檢查長期記憶": '{"pairs":[{"a":1,"b":2,"why":"住的地方對不上"}]}'})
        with Settings(DUP_MERGE="log"):
            report = self.run_night(web)
        self.assertEqual(web.deleted, [])  # 不自動刪
        counts = N.review_counts(self.ctx.db)
        for kind in ("contradiction", "same", "too_long", "secret", "duplicate"):
            self.assertGreaterEqual(counts.get(kind, 0), 1, kind)
        self.assertEqual(report["memories_before"], report["memories_after"])
        again = self.run_night(web)  # 同一組只記一次
        self.assertEqual(again["review_added"], 0)
        row = self.ctx.db.execute("SELECT report FROM nightly_runs").fetchone()
        self.assertNotIn("台中", row[0])  # 紀錄只有數字，不寫原文

    def test_review_marks_gone_when_memory_removed(self):
        web = FakeWeb(self.MEMS)
        self.run_night(web)
        web.memories = [m for m in web.memories if m["id"] != "e"]
        self.ctx.db.execute("DELETE FROM nightly_runs")
        self.run_night(web)
        self.assertNotIn("too_long", N.review_counts(self.ctx.db))

    def test_exact_duplicate_merge_keeps_text_and_small_drop(self):
        mems = [memory(f"m{i}", f"第{i}件生活小事，跟別的都不一樣{i * 7}") for i in range(20)]
        mems += [memory("x1", "他對花生過敏", days_ago=9), memory("x2", "他對花生過敏！", days_ago=2)]
        web = FakeWeb(mems)
        with Settings(DUP_MERGE="on"):
            report = self.run_night(web)
        self.assertEqual(web.deleted, ["x1"])  # 留最新的那條
        self.assertEqual(report["merged"], 1)
        self.assertLess(1 - report["memories_after"] / report["memories_before"], 0.10)
        old = self.ctx.db.execute("SELECT content, superseded_by FROM memory_validity WHERE memory_id='x1'").fetchone()
        self.assertEqual(old[0], "他對花生過敏")  # 原文還在
        self.assertIsNotNone(old[1])


class Weekly(Base):
    def setUp(self):
        super().setUp()
        key, start, end = N.last_week(NOW)
        self.key = key
        with self.ctx.db:
            for n in range(3):
                day = time.strftime("%Y-%m-%d", time.localtime(time.mktime(time.strptime(start, "%Y-%m-%d")) + n * DAY))
                self.ctx.db.execute("INSERT INTO diary (day, text, ts, sources) VALUES (?, ?, 0, '[]')",
                                    (day, f"第{n}天聊了工作"))

    def test_night_writes_no_week_note(self):
        """週記是她自己寫的，夜間不代寫，也沒有代寫的提示。"""
        web = FakeWeb()
        report = self.run_night(web)
        self.assertNotIn("weekly", report)
        self.assertEqual(self.ctx.db.execute("SELECT COUNT(*) FROM diary_week").fetchone()[0], 0)
        self.assertFalse(hasattr(N, "WEEK_PROMPT") or hasattr(N, "write_week"))

    def test_her_week_note_is_carried(self):
        _, start, end = N.last_week(NOW)
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO diary_week VALUES (?, ?, '中', ?, ?)",
                                (self.key, "我在想他很累。" + "長" * 2000, '["%s"]' % start, int(NOW)))
        note = N.week_note(self.ctx.db, NOW)
        self.assertEqual(note[0], self.key)
        self.assertTrue(note[1].startswith("我在想他很累。"))
        self.assertLess(len(note[1]), 1000)  # 她寫多長都整份存著，每輪聊天只先帶一段
        self.assertEqual([w for w, _ in N.weeks_between(self.ctx.db, start, end)], [self.key])
        self.assertIsNone(N.week_note(self.ctx.db, NOW + 30 * DAY))  # 太舊就不帶


class CoreVersions(Base):
    def test_versions_and_rollback(self):
        self.assertIsNotNone(N.save_core(self.ctx.db, "第一版", ["a"], "rules", NOW))
        self.assertIsNone(N.save_core(self.ctx.db, "第一版", ["a"], "rules", NOW))  # 一樣就不存
        N.save_core(self.ctx.db, "第二版", ["a", "b"], "rules", NOW + 60)
        self.assertIn("退回", N.rollback_core(self.ctx.db))
        active = self.ctx.db.execute("SELECT text FROM core_versions WHERE active=1").fetchone()[0]
        self.assertEqual(active, "第一版")
        self.assertEqual(self.ctx.db.execute("SELECT COUNT(*) FROM core_versions").fetchone()[0], 2)  # 新版沒刪
        self.assertIn("最早", N.rollback_core(self.ctx.db))

    def test_compressed_used_when_over_limit(self):
        mems = [memory(f"m{i}", f"第{i}件事：" + "很長的描述" * 20) for i in range(10)]
        reply = json.dumps({"lines": [{"section": "偏好與習慣", "text": "十件長長的事（壓縮）", "items": list(range(1, 11))}]},
                           ensure_ascii=False)
        web = FakeWeb(mems, {f"你幫{her_name.HER}把長期記憶壓縮成核心區": reply})
        saved = LC.CORE_MODE, LC.CORE_TOTAL
        LC.CORE_MODE, LC.CORE_TOTAL = "all", 500
        try:
            asyncio.run(N.version_core(self.ctx, web, mems, NOW))
            block = self.ctx.memory_block(mems)
            self.assertIn("十件長長的事（壓縮）", block)
            self.assertIsNone(N.active_compressed(self.ctx.db, {"other1", "other2"}))  # 涵蓋不夠就不用
        finally:
            LC.CORE_MODE, LC.CORE_TOTAL = saved

    def test_compression_rejected_if_items_missing(self):
        mems = [memory(f"m{i}", f"第{i}件事") for i in range(10)]
        web = FakeWeb(mems, {f"你幫{her_name.HER}把長期記憶壓縮成核心區": '{"lines":[{"section":"偏好與習慣","text":"只有一條","items":[1]}]}'})
        text, ids, _ = asyncio.run(N._compress_core_with_sources(web, mems, 5000))  # compress_core 已刪
        self.assertIsNone(text)


class Trash(Base):
    def test_recover_within_14_days_then_purged(self):
        self.ctx.log_memory_event("add", "old", None, "他以前很怕打雷", now=NOW - 30 * DAY)
        self.ctx.log_memory_event("delete", "old", "他以前很怕打雷", None, source="panel", now=NOW - 15 * DAY)
        self.ctx.log_memory_event("add", "new", None, "他最近開始學吉他", now=NOW - 10 * DAY)
        self.ctx.log_memory_event("delete", "new", "他最近開始學吉他", None, source="forget", now=NOW - 3 * DAY)
        self.ctx.log_memory_event("add", "keep", None, "他喜歡藍色", now=NOW - 30 * DAY)
        self.ctx.log_memory_event("delete", "keep", "他喜歡藍色", None, source="consolidate", now=NOW - 20 * DAY)
        self.assertEqual(N.purge_trash(self.ctx.db, NOW), 1)
        text = {mid: c for mid, c in self.ctx.db.execute("SELECT memory_id, content FROM memory_validity")}
        self.assertIsNone(text["old"])            # 超過 14 天：原文清掉
        self.assertEqual(text["new"], "他最近開始學吉他")  # 14 天內還在
        self.assertEqual(text["keep"], "他喜歡藍色")      # 整理合掉的不是使用者刪的，不清
        events = {e["memory_id"]: e for e in self.ctx.memory_events(50) if e["op"] == "delete"}
        web = FakeWeb()
        self.assertEqual(asyncio.run(self.ctx.undo_memory_event(web, events["new"]["id"])), "還原好了。")
        self.assertEqual(web.added, ["他最近開始學吉他"])
        self.assertIn("沒辦法", asyncio.run(self.ctx.undo_memory_event(web, events["old"]["id"])))


class Schedule(Base):
    def test_runs_once_after_set_time(self):
        web = FakeWeb([memory("a", "他喜歡貓")])
        early = time.mktime((2026, 11, 18, 4, 10, 0, 0, 0, -1))
        self.assertIsNone(asyncio.run(self.ctx.nightly(web, early)))  # 05:30 前不跑
        self.assertIsNotNone(asyncio.run(self.ctx.nightly(web, NOW)))
        self.assertIsNone(asyncio.run(self.ctx.nightly(web, NOW + 3600)))  # 一天一次
        with Settings(NIGHT_AT="03:30"):
            self.assertTrue(N.due(early))

    def test_default_is_0530_g2d(self):
        """程式預設 05:30（模組常數和設定頁預設一致）。"""
        import line_style
        import settings_doc_rows
        self.assertEqual(N.NIGHT_AT, "05:30")
        self.assertEqual(line_style.SETTINGS["night_at"][2], "05:30")
        self.assertEqual(settings_doc_rows.ROWS["style_night_at"][2], "05:30")

    def test_settings_page(self):
        import sqlite3
        import line_diary
        import line_inner
        import line_style
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_inner.init(db)
        with Settings(NIGHT_AT="04:30", DUP_MERGE="log", SCAN="on"):
            self.assertIn("05:30", line_style.set_option(db, "u", "night_at", "05:30"))
            self.assertEqual(N.NIGHT_AT, "05:30")
            line_style.set_option(db, "u", "dup_merge", "on")
            self.assertEqual(N.DUP_MERGE, "on")
            line_style.set_option(db, "u", "weekly_note", "off")
            self.assertEqual(line_diary.WEEKLY, "off")
            self.assertEqual(line_style.set_option(db, "u", "night_at", "12:00"), "不認得這個設定。")
            line_style.set_option(db, "u", "night_at", "04:30")
            line_style.set_option(db, "u", "dup_merge", "log")
            line_style.set_option(db, "u", "weekly_note", "on")
        # 預設改 layered 後，「核心區 N 版」數的是 all 模式的規則版；set_option 會照設定重設 CORE_MODE，所以在這裡才釘
        self.addCleanup(setattr, LC, "CORE_MODE", LC.CORE_MODE)
        LC.CORE_MODE = "all"
        web = FakeWeb(HealthScan.MEMS)
        self.run_night(web)
        state = N.panel_state(self.ctx)
        self.assertGreaterEqual(state["review"]["same"], 1)
        self.assertEqual(state["versions"], 1)
        self.assertEqual(state["last_day"], time.strftime("%Y-%m-%d", time.localtime(NOW)))
        self.assertNotIn("台中", json.dumps(state, ensure_ascii=False))  # 只有數量
        self.assertIsNone(N.panel_state(None))


if __name__ == "__main__":
    unittest.main()

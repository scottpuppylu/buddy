"""完全重複的記憶「加出處合併」、k_runs 稽核、整晚一鍵反轉。

- 預設 DUP_MERGE=source；log／on 舊行為不變。
- 保留出處最早的那條、內容逐字不改、出處數＝兩條相加、原話時間取兩條裡最新的；較新那條 superseded、理由 dup、
  不刪（Open WebUI 也不動）、past_block 照樣找得到（標「也說過一樣的話」）。
- 反轉一晚：帳本、出處、待確認逐欄恢復成合併前；反轉過的那對隔晚不再併回去。
狀態槽目前的值不併。全部假資料。"""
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

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_kmerge  # noqa: E402
import line_layered  # noqa: E402
import line_nightly as N  # noqa: E402
import line_style  # noqa: E402

DAY = 86400
NOW = time.mktime((2026, 11, 18, 4, 40, 0, 0, 0, -1))
NIGHT = time.strftime("%Y-%m-%d", time.localtime(NOW))
OLD_SAID = int(NOW) - 9 * DAY
NEW_SAID = int(NOW) - 2 * DAY
MARK = "整理產物標記ZQX"


def memory(mid, content, days_ago=5, path="line/preferences"):
    at = int(NOW) - days_ago * DAY
    return {"id": mid, "content": content, "path": path, "type": "context", "created_at": at, "updated_at": at}


class FakeWeb:
    model = "deepseek-flash"

    def __init__(self, memories=()):
        self.memories = [dict(m) for m in memories]
        self.deleted, self.added, self.payloads = [], [], []

    async def call(self, method, path, json=None, **kwargs):  # noqa: A002
        if json is not None and "messages" not in json:
            self.payloads.append((method, path, json))
        if method == "GET" and path == "/api/v1/memories/":
            return [dict(m) for m in self.memories]
        if method == "DELETE":
            mid = path.rsplit("/", 1)[-1]
            self.deleted.append(mid)
            self.memories = [m for m in self.memories if m["id"] != mid]
            return True
        if path == "/api/v1/memories/add":
            self.added.append(json["content"])
            new = {"id": f"new{len(self.added)}", "content": json["content"], "path": json.get("path"),
                   "type": json.get("type"), "created_at": int(NOW), "updated_at": int(NOW)}
            self.memories.append(new)
            return new
        if path.endswith("/update"):
            mid = path.split("/")[-2]
            for m in self.memories:
                if m["id"] == mid:
                    m["content"] = json["content"]
            return {"id": mid}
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


def dump(db, table, order):
    return [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.db = self.ctx.db
        # x1：早說的（9 天前，一筆原話）；x2：一樣的話、後來又說（2 天前、1 天前各一筆原話）
        # 網頁上的時間故意反過來（x1 比較新），確定挑「出處最早」而不是 Open WebUI 的更新時間
        self.mems = [memory("x1", "他對花生過敏", days_ago=1), memory("x2", "他對花生過敏！", days_ago=8),
                     memory("g", "他週末常去爬山", days_ago=4)]
        with self.db:
            line_facts.track(self.db, "add", "x1", None, "他對花生過敏", label="review", now=OLD_SAID,
                             source={"evidence": "我對花生過敏", "said_at": OLD_SAID, "speaker": "user", "msg_id": "m1"})
            line_facts.track(self.db, "add", "x2", None, "他對花生過敏！", label="review", now=NEW_SAID,
                             source={"evidence": "我真的對花生過敏", "said_at": NEW_SAID, "speaker": "user", "msg_id": "m2"})
            v2 = line_facts._current(self.db, "x2")
            self.db.execute("INSERT INTO memory_source (memory_id, version, evidence, said_at, speaker, ts) "
                            "VALUES ('x2', ?, '花生不能吃', ?, 'user', ?)", (v2, NEW_SAID + DAY, NEW_SAID + DAY))
            line_facts.track(self.db, "add", "g", None, "他週末常去爬山", label="review", now=OLD_SAID,
                             source={"evidence": "週末去爬山", "said_at": OLD_SAID, "speaker": "user"})

    def night(self, web=None, now=NOW, **kw):
        web = web or FakeWeb(self.mems)
        return web, asyncio.run(N.run(self.ctx, web, now, **kw))

    def sources(self, mid):
        version = line_facts._current(self.db, mid)
        return self.db.execute("SELECT COUNT(*) FROM memory_source WHERE version=?", (version,)).fetchone()[0]

    def seed_review(self):
        """先用 log 跑一晚：體檢把 x1、x2 記成 same（不合併）。"""
        with Settings(DUP_MERGE="log"):
            self.night()
        row = self.db.execute("SELECT id, ids, status FROM memory_review WHERE kind='same'").fetchone()
        self.assertEqual(json.loads(row[1]), ["x1", "x2"])
        self.assertEqual(row[2], "open")


class Default(unittest.TestCase):
    def test_default_is_source_and_old_options_kept(self):
        self.assertEqual(N.DUP_MERGE, "source")
        label, options, default = line_style.SETTINGS["dup_merge"]
        self.assertEqual(default, "source")
        self.assertEqual(set(options), {"source", "log", "on"})
        self.assertIn("source", line_style.DUP_LABELS)

    def test_panel_setting_round_trip(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_style.init(db) if hasattr(line_style, "init") else None
        saved = N.DUP_MERGE
        self.addCleanup(setattr, N, "DUP_MERGE", saved)
        try:
            line_style.set_option(db, "u", "dup_merge", "log")
            line_style.apply_guards(db, "u")
            self.assertEqual(N.DUP_MERGE, "log")
            line_style.set_option(db, "u", "dup_merge", "source")
            line_style.apply_guards(db, "u")
            self.assertEqual(N.DUP_MERGE, "source")
            self.assertIn(["source", line_style.DUP_LABELS["source"]],
                          [list(x) for x in line_style.panel_state(db, "u")["dup_merges"]])
        finally:
            db.close()


class SourceMerge(Base):
    def test_merged_one_is_superseded_with_reason_dup_not_deleted(self):
        web, report = self.night()
        self.assertEqual(web.deleted, [])  # 不叫 Open WebUI 刪
        self.assertEqual(report["merged"], 1)
        self.assertEqual(report["dup_merge"]["merged"], 1)
        self.assertIsNone(line_facts._current(self.db, "x2"))
        row = self.db.execute("SELECT content, invalid_at, superseded_by, reason FROM memory_validity "
                              "WHERE memory_id='x2'").fetchone()
        self.assertEqual(row[0], "他對花生過敏！")  # 原文留著
        self.assertEqual(row[3], "dup")
        self.assertEqual(row[2], line_facts._current(self.db, "x1"))
        self.assertIsNotNone(row[1])
        status = self.db.execute("SELECT status FROM memory_review WHERE kind='same'").fetchone()[0]
        self.assertEqual(status, "open")  # 待確認那列留著（設定頁照樣數得到）；隔晚不會重複併

    def test_kept_has_both_sources_and_same_text(self):
        before_x1, before_x2 = self.sources("x1"), self.sources("x2")
        kept_text = self.db.execute("SELECT content FROM memory_validity WHERE memory_id='x1'").fetchone()[0]
        self.night()
        self.assertEqual(self.sources("x1"), before_x1 + before_x2)
        rows = self.db.execute("SELECT content FROM memory_validity WHERE memory_id='x1'").fetchall()
        self.assertEqual(len(rows), 1)  # 沒有新版本：內容逐字不改
        self.assertEqual(rows[0][0], kept_text)
        evidence = {r[0] for r in self.db.execute(
            "SELECT evidence FROM memory_source WHERE version=?", (line_facts._current(self.db, "x1"),))}
        self.assertEqual(evidence, {"我對花生過敏", "我真的對花生過敏", "花生不能吃"})

    def test_kept_time_is_latest_of_both(self):
        self.night()
        kept = line_facts._current(self.db, "x1")
        self.assertEqual(line_facts._said_of(self.db, kept), NEW_SAID + DAY)
        self.assertTrue(line_facts.newer_than(self.db, "x1", NEW_SAID))  # 用比較舊的原話去改它會倒退

    def test_k_runs_row_has_ids_and_no_text(self):
        self.night()
        rows = self.db.execute("SELECT ts, night, kind, kept_id, merged_id, source_ids, before, reverted_at "
                               "FROM k_runs").fetchall()
        self.assertEqual(len(rows), 1)
        ts, night, kind, kept, merged, source_ids, before, reverted = rows[0]
        self.assertEqual((night, kind, kept, merged, reverted), (NIGHT, "dup_merge", "x1", "x2", None))
        added = json.loads(source_ids)
        self.assertEqual(len(added), 2)
        for sid in added:
            self.assertEqual(self.db.execute("SELECT memory_id FROM memory_source WHERE id=?", (sid,)).fetchone()[0],
                             "x1")
        self.assertNotIn("花生", before)
        snap = json.loads(before)
        self.assertEqual(snap["validity"][0]["reason"], None)
        self.assertEqual(set(snap), {"kept_version", "validity"})

    def test_second_night_does_not_merge_again(self):
        self.night()
        self.db.execute("DELETE FROM nightly_runs")
        _, report = self.night(now=NOW + DAY)
        self.assertEqual(report["dup_merge"]["merged"], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM k_runs").fetchone()[0], 1)
        self.assertEqual(self.sources("x1"), 3)

    def test_past_block_still_finds_it(self):
        self.night()
        text = self.ctx.past_block("我以前對花生怎樣")
        self.assertIn("他對花生過敏！", text)
        self.assertIn("也說過一樣的話", text)
        self.assertNotIn("現在已經不是這樣", text)

    def test_budget_and_status_and_slot_guards(self):
        with self.db:
            self.db.execute("INSERT INTO memory_slot (slot_key, memory_id, value, state, ts) "
                            "VALUES ('allergy', 'x2', '花生', 'current', ?)", (int(NOW),))
        _, report = self.night()
        self.assertEqual(report["dup_merge"]["merged"], 0)
        self.assertEqual(report["dup_merge"]["skipped"].get("slot"), 1)
        self.assertIsNotNone(line_facts._current(self.db, "x2"))

    def test_changed_ledger_text_not_merged(self):
        self.seed_review()
        with self.db:
            line_facts.track(self.db, "update", "x2", "他對花生過敏！", "他對花生和蝦子過敏", label="panel", now=NOW)
        report = line_kmerge.merge(self.ctx, self.mems, NOW)
        self.assertEqual(report["merged"], 0)
        self.assertEqual(report["skipped"].get("changed"), 1)


class Revert(Base):
    TABLES = (("memory_validity", "version"), ("memory_source", "id"), ("memory_review", "id"))

    def test_revert_restores_every_column(self):
        self.seed_review()
        before = {t: dump(self.db, t, o) for t, o in self.TABLES}
        report = line_kmerge.merge(self.ctx, self.mems, NOW)
        self.assertEqual(report["merged"], 1)
        self.assertNotEqual({t: dump(self.db, t, o) for t, o in self.TABLES}, before)
        done, conflict = line_kmerge.revert(self.db, NIGHT, NOW + 60)
        self.assertEqual((done, conflict), (1, 0))
        for table, order in self.TABLES:
            self.assertEqual(dump(self.db, table, order), before[table], table)
        self.assertIsNotNone(self.db.execute("SELECT reverted_at FROM k_runs").fetchone()[0])

    def test_reverted_pair_not_merged_again(self):
        self.night()
        self.assertEqual(line_kmerge.panel_act(self.ctx, "revert", NIGHT).count("1 對"), 1)
        self.assertIsNotNone(line_facts._current(self.db, "x2"))
        self.db.execute("DELETE FROM nightly_runs")
        _, report = self.night(now=NOW + DAY)
        self.assertEqual(report["dup_merge"]["merged"], 0)
        self.assertEqual(report["dup_merge"]["skipped"].get("reverted"), 1)
        self.assertIsNotNone(line_facts._current(self.db, "x2"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM k_runs").fetchone()[0], 1)

    def test_revert_twice_is_noop(self):
        self.night()
        line_kmerge.revert(self.db, NIGHT)
        self.assertEqual(line_kmerge.revert(self.db, NIGHT), (0, 0))
        self.assertIn("沒有可以回滾", line_kmerge.panel_act(self.ctx, "revert", NIGHT))
        self.assertIn("哪一晚", line_kmerge.panel_act(self.ctx, "revert", "x"))

    def test_panel_groups_by_night(self):
        self.night()
        state = line_kmerge.panel_state(self.ctx)
        self.assertTrue(state["enabled"])
        self.assertEqual([n["night"] for n in state["nights"]], [NIGHT])
        item = state["nights"][0]["items"][0]
        self.assertEqual((item["kept"], item["merged"], item["sources"], item["reverted"]), ("x1", "x2", 2, False))
        self.assertEqual(item["text"], "他對花生過敏")


class OldModes(Base):
    def test_log_lists_only(self):
        with Settings(DUP_MERGE="log"):
            web, report = self.night()
        self.assertEqual(report["merged"], 0)
        self.assertNotIn("dup_merge", report)
        self.assertEqual(web.deleted, [])
        self.assertIsNotNone(line_facts._current(self.db, "x2"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM k_runs").fetchone()[0], 0)
        self.assertEqual(N.review_counts(self.db).get("same"), 1)

    def test_on_deletes_older_copy_like_before(self):
        with Settings(DUP_MERGE="on"):
            web, report = self.night()
        self.assertEqual(report["merged"], 1)
        self.assertNotIn("dup_merge", report)
        self.assertEqual(web.deleted, ["x2"])  # on：留網頁上最新的那條（x1 的 updated_at 比較新）
        row = self.db.execute("SELECT reason, superseded_by FROM memory_validity WHERE memory_id='x2'").fetchone()
        self.assertEqual(row[0], "deleted:consolidate")
        self.assertIsNotNone(row[1])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM k_runs").fetchone()[0], 0)


class Panels(unittest.TestCase):
    def test_the_panel_has_block_and_revert_button(self):
        import line_control_page
        page = line_control_page.PAGE
        self.assertIn("合併了哪些重複的記憶", page)
        self.assertIn("kmerge_revert", page)
        self.assertIn("回滾這次", page)


if __name__ == "__main__":
    unittest.main()

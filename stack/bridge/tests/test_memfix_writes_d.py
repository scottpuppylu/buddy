"""繞道寫入改走 outbox＋出處、唯讀 view/state、單步作廢、設定頁引導。"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_care  # noqa: E402
import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_memory  # noqa: E402
import line_memview as V  # noqa: E402
import line_nightly as N  # noqa: E402

DAY = 86400
NOW = 1_800_000_000.0


class FakeWeb:
    def __init__(self, ctx, memories=()):
        self.context = ctx
        self.memories_list = [dict(m) for m in memories]
        self.next_id = 1

    async def memories(self):
        return [dict(m) for m in self.memories_list]

    async def delete_memory(self, ident):
        self.memories_list = [m for m in self.memories_list if m["id"] != ident]
        return True

    async def add_memory(self, content, *, type="context", path="line/preferences"):
        raise AssertionError("繞道直寫 add_memory 不應再被 desk_runtime 呼叫")

    async def call(self, method, path, json=None, **kwargs):
        if method == "GET" and path == "/api/v1/memories/":
            return [dict(m) for m in self.memories_list]
        if path == "/api/v1/memories/add" and method == "POST":
            self.next_id += 1
            rec = {"id": f"m-{self.next_id}", "content": json["content"], "type": json.get("type", "user"),
                   "path": json.get("path", "line/preferences"), "created_at": int(NOW), "updated_at": int(NOW)}
            self.memories_list.append(rec)
            return dict(rec)
        if path.endswith("/update") and method == "POST":
            mid = path.split("/")[-2]
            for m in self.memories_list:
                if m["id"] == mid:
                    m["content"] = json["content"]
                    return dict(m)
            return None
        if method == "DELETE":
            mid = path.rsplit("/", 1)[-1]
            self.memories_list = [m for m in self.memories_list if m["id"] != mid]
            return True
        if path.startswith("/api/v1/chats/list"):
            return []
        raise AssertionError((method, path))


class BypassOutboxTests(unittest.TestCase):
    """繞道寫入：都走 outbox、有出處。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_desk_runtime_remember_uses_outbox_and_keeps_source_without_strict_block_t4_v19(self):
        web = FakeWeb(self.ctx, [])

        class DummyRuntime:
            def owner(self):
                return "u1"

        with mock.patch.dict(app.STANDBY, {"store": None}):
            desk = app.desk_runtime(None, web, DummyRuntime())
        # 不加嚴格檢查：帶假設字眼的也照記，並走 outbox＋出處
        asyncio.run(desk.remember("今天看他可能考慮下週買新螢幕"))
        self.assertEqual(len(web.memories_list), 1)
        mid = web.memories_list[0]["id"]
        counts = line_facts.outbox_counts(self.ctx.db)
        self.assertEqual(counts.get("committed"), 1)
        hist = line_facts.history(self.ctx.db, mid)
        self.assertEqual(hist[-1]["sources"][0]["channel"], "desk")
        self.assertEqual(self.ctx.memory_events(5)[0]["source"], "desk")

    def test_memview_edit_and_invalidate_use_outbox_single_step_v19_v20(self):
        web = FakeWeb(self.ctx, [{"id": "m1", "content": "喜歡黑咖啡", "type": "user", "path": "line/preferences",
                                  "created_at": int(NOW) - DAY, "updated_at": int(NOW) - DAY}])
        self.ctx.log_memory_event("add", "m1", None, "喜歡黑咖啡", "user", "line/preferences", "review",
                                  now=NOW - DAY, evidence={"evidence": "我愛黑咖啡", "said_at": int(NOW) - DAY, "speaker": "user"})
        # 1) edit 走 outbox
        msg = asyncio.run(V.edit(web, "m1", "喜歡拿鐵"))
        self.assertIn("改好了", msg)
        outbox_ops = [r[0] for r in self.ctx.db.execute("SELECT op FROM memory_outbox WHERE state='committed' ORDER BY rowid")]
        self.assertEqual(outbox_ops, ["update"])

        # 2) invalidate 走 outbox 且一次就記 invalid:panel（中間不能先記 deleted:panel）
        reasons_written = []
        orig_track = line_facts.track

        def spy_track(db, op, memory_id, before, after, **kw):
            res = orig_track(db, op, memory_id, before, after, **kw)
            row = db.execute("SELECT reason FROM memory_validity WHERE memory_id=? ORDER BY version DESC LIMIT 1",
                             (memory_id,)).fetchone()
            reasons_written.append(row[0] if row else None)
            return res

        with mock.patch.object(line_facts, "track", side_effect=spy_track):
            msg2 = asyncio.run(V.invalidate(web, "m1"))
        self.assertIn("標成失效", msg2)
        self.assertEqual(reasons_written, [V.INVALID_REASON])
        outbox_ops2 = [r[0] for r in self.ctx.db.execute("SELECT op FROM memory_outbox WHERE state='committed' ORDER BY rowid")]
        self.assertEqual(outbox_ops2, ["update", "delete"])

    def test_memview_view_and_state_are_strictly_readonly_t21(self):
        web = FakeWeb(self.ctx, [{"id": "u1", "content": "外部來的未標記憶", "type": "user",
                                  "path": "line/preferences", "created_at": int(NOW) - DAY}])
        # 放一筆已過期的 held
        line_facts.hold(self.ctx.db, "過期暫存", "user", "line/preferences", "negation", now=NOW - 30 * DAY)
        before_pending = self.ctx.db.execute("SELECT COUNT(*) FROM memory_pending WHERE state='held'").fetchone()[0]
        before_valid = self.ctx.db.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0]
        with mock.patch("time.time", return_value=NOW):
            view = asyncio.run(V.state(web))
        after_pending = self.ctx.db.execute("SELECT COUNT(*) FROM memory_pending WHERE state='held'").fetchone()[0]
        after_valid = self.ctx.db.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0]
        self.assertEqual(before_pending, after_pending)
        self.assertEqual(before_valid, after_valid)
        self.assertEqual(view["held"], [])  # 讀取時已過濾掉過期項目
        self.assertTrue(view["items"][0]["unsourced"])

    def test_undo_delete_uses_outbox_and_restores_provenance_importance_meta_t20_v19(self):
        web = FakeWeb(self.ctx, [])
        self.ctx.log_memory_event("add", "orig", None, "媽媽 11/25 看牙", "context", "line/agreements", "review",
                                  importance=3, now=NOW - 5 * DAY,
                                  evidence={"evidence": "我媽下週三看牙", "said_at": int(NOW) - 5 * DAY, "speaker": "user"})
        line_facts.set_meta(self.ctx.db, "orig", "scheduled", "2026-11-25", now=NOW - 5 * DAY)
        self.ctx.log_memory_event("delete", "orig", "媽媽 11/25 看牙", None, "context", "line/agreements", "panel", now=NOW - DAY)
        del_ev = next(e for e in self.ctx.memory_events(5) if e["op"] == "delete")

        res = asyncio.run(self.ctx.undo_memory_event(web, del_ev["id"]))
        self.assertEqual(res, "還原好了。")
        new_id = web.memories_list[0]["id"]
        self.assertEqual(line_facts.evidence_of(self.ctx.db, new_id), "我媽下週三看牙")
        self.assertEqual(self.ctx.importance_of().get(new_id), 3)
        self.assertEqual(line_facts.meta(self.ctx.db).get(new_id), {"fact_kind": "scheduled", "event_date": "2026-11-25"})
        self.assertEqual(line_facts.outbox_counts(self.ctx.db).get("committed"), 1)

    def test_merge_same_and_panel_forget_use_outbox_and_guidance_avoids_owui_v19_v23(self):
        mems = [{"id": f"k{i}", "content": f"第{i}條不重複內容", "type": "user", "path": "line/preferences",
                 "created_at": int(NOW) - 10 * DAY, "updated_at": int(NOW) - 10 * DAY} for i in range(20)]
        mems += [
            {"id": "dup1", "content": "喜歡喝熱美式", "type": "user", "path": "line/preferences",
             "created_at": int(NOW) - 9 * DAY, "updated_at": int(NOW) - 9 * DAY},
            {"id": "dup2", "content": "喜歡喝熱美式！", "type": "user", "path": "line/preferences",
             "created_at": int(NOW) - 1 * DAY, "updated_at": int(NOW) - 1 * DAY},
        ]
        web = FakeWeb(self.ctx, mems)
        N.record_review(self.ctx.db, [("same", ["dup1", "dup2"], "重複")], {m["id"] for m in mems}, NOW)
        saved_dup = N.DUP_MERGE
        N.DUP_MERGE = "on"
        self.addCleanup(setattr, N, "DUP_MERGE", saved_dup)
        asyncio.run(N.merge_same(self.ctx, web, mems, NOW))
        self.assertTrue(any(r[0] == "delete" and r[1] == "dup1" for r in
                            self.ctx.db.execute("SELECT op, memory_id FROM memory_outbox WHERE state='committed'")))

        hooks = app.panel_hooks(None, web, None)
        self.assertEqual(asyncio.run(hooks["forget"]("k0")), "這條記憶刪掉了。")
        self.assertTrue(any(r[0] == "delete" and r[1] == "k0" for r in
                            self.ctx.db.execute("SELECT op, memory_id FROM memory_outbox WHERE state='committed'")))

        # 不再引導使用者去 Open WebUI 記憶頁
        self.assertNotIn("Open WebUI 的記憶頁", app.MEMORY_USAGE)
        self.assertNotIn("Open WebUI 的記憶頁", asyncio.run(app.memory_panel(web, "forget k1", card=False)))
        sent = []

        class Sched:
            def __init__(self, w):
                self.db = self_db
                self.webui = w

            async def deliver(self, ch, owner, text):
                sent.append(text)

        self_db = self.ctx.db
        line_care.init(self_db)
        with mock.patch.object(line_memory, "read_memories", mock.AsyncMock(return_value=[mems[0]])):
            asyncio.run(line_care.Care(Sched(web)).memory_review("owner"))
        self.assertEqual(sent, [])  # 每月記了什麼只讓她知道，不替她傳


if __name__ == "__main__":
    unittest.main()

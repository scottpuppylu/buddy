"""設定頁記憶檢視，加上備份含新表、只有明說的刪除才拿掉記憶。
數量和出處表一致；編輯＝舊版本標失效；刪除可以還原；別的資料庫檔裡的記憶不會混進來。"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_memory_backup  # noqa: E402
import line_memview as V  # noqa: E402
import line_nightly  # noqa: E402

NOW = time.time()


def memory(mid, content, path="line/preferences", days_ago=3):
    at = int(NOW) - days_ago * 86400
    return {"id": mid, "content": content, "path": path, "type": "context", "created_at": at, "updated_at": at}


class FakeWeb:
    def __init__(self, context, memories=()):
        self.context = context
        self.memories = [dict(m) for m in memories]
        self.added = 0

    async def call(self, method, path, json=None, **kwargs):  # noqa: A002
        if method == "GET" and path == "/api/v1/memories/":
            return [dict(m) for m in self.memories]
        if method == "DELETE":
            mid = path.rsplit("/", 1)[-1]
            self.memories = [m for m in self.memories if m["id"] != mid]
            return True
        if path.endswith("/update"):
            mid = path.split("/")[-2]
            for m in self.memories:
                if m["id"] == mid:
                    m["content"] = json["content"]
            return {"id": mid}
        if path == "/api/v1/memories/add":
            self.added += 1
            item = {"id": f"new{self.added}", "content": json["content"], "path": json.get("path", ""),
                    "type": json.get("type", "user"), "created_at": int(NOW), "updated_at": int(NOW)}
            self.memories.append(item)
            return item
        return []  # 其他（聊天同步等）：沒有資料


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "line_archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.web = FakeWeb(self.ctx, [memory("a", "他喜歡拉麵"), memory("b", "他住青嵐", "profile/home"),
                                      memory("c", "他對花生過敏", "profile/health")])
        self.ctx.mark_unsourced(self.web.memories)
        with self.ctx.db:
            line_facts.track(self.ctx.db, "add", "d", None, "他養了一隻貓", label="review", now=NOW,
                             source={"evidence": "我家的貓叫麻糬", "said_at": int(NOW) - 86400, "speaker": "user"})
        self.web.memories.append(memory("d", "他養了一隻貓"))

    def state(self):
        return asyncio.run(V.state(self.web))


class ViewTests(Base):
    def test_counts_match_db_and_show_source(self):
        view = self.state()
        valid_db = self.ctx.db.execute("SELECT COUNT(DISTINCT memory_id) FROM memory_validity "
                                       "WHERE invalid_at IS NULL").fetchone()[0]
        self.assertEqual(view["counts"]["stored"], len(self.web.memories))
        self.assertEqual(view["counts"]["valid_db"], valid_db)
        self.assertEqual(view["counts"]["stored"], view["counts"]["valid_db"])
        by_id = {item["id"]: item for item in view["items"]}
        self.assertEqual(by_id["d"]["quote"], "我家的貓叫麻糬")
        self.assertFalse(by_id["d"]["unsourced"])
        self.assertTrue(by_id["a"]["unsourced"])
        self.assertEqual(by_id["b"]["kind"], "關於你（固定資料）")
        self.assertEqual(by_id["a"]["kind"], "你的偏好與相處方式")

    def test_edit_marks_old_version_invalid(self):
        message = asyncio.run(V.edit(self.web, "a", "他最近改喜歡沾麵"))
        self.assertIn("改好了", message)
        rows = self.ctx.db.execute("SELECT content, invalid_at, superseded_by FROM memory_validity "
                                   "WHERE memory_id='a' ORDER BY version").fetchall()
        self.assertEqual(rows[0][0], "他喜歡拉麵")
        self.assertIsNotNone(rows[0][1])
        self.assertEqual(rows[-1][0], "他最近改喜歡沾麵")
        self.assertIsNone(rows[-1][1])
        view = self.state()
        self.assertIn("他喜歡拉麵", [x["text"] for x in view["invalid"]])
        edited = {x["id"]: x for x in view["items"]}["a"]
        self.assertEqual((edited["origin"], edited["unsourced"]), ("在設定頁寫的", False))
        self.assertEqual(view["counts"]["stored"], view["counts"]["valid_db"])
        self.assertIn("內容沒有改變", asyncio.run(V.edit(self.web, "a", "他最近改喜歡沾麵")))
        self.assertIn("不能是空的", asyncio.run(V.edit(self.web, "a", "  ")))

    def test_delete_is_recoverable(self):
        self.ctx.log_memory_event("delete", "c", "他對花生過敏", None, "context", "profile/health", "panel")
        self.web.memories = [m for m in self.web.memories if m["id"] != "c"]
        event = self.ctx.memory_events(1)[0]
        self.assertEqual(asyncio.run(self.ctx.undo_memory_event(self.web, event["id"])), "還原好了。")
        self.assertIn("他對花生過敏", [m["content"] for m in self.web.memories])

    def test_invalidate_keeps_past_version_and_undo(self):
        message = asyncio.run(V.invalidate(self.web, "b"))
        self.assertIn("標成失效", message)
        self.assertNotIn("b", [m["id"] for m in self.web.memories])
        reason = self.ctx.db.execute("SELECT reason FROM memory_validity WHERE memory_id='b' "
                                     "ORDER BY version DESC LIMIT 1").fetchone()[0]
        self.assertEqual(reason, V.INVALID_REASON)
        self.assertIn("他住青嵐", [row[0] for row in line_facts.past_versions(self.ctx.db)])
        # 手動標失效不算使用者刪除：14 天後清原文不會清到它
        later = NOW + 30 * 86400
        line_nightly.purge_trash(self.ctx.db, later)
        self.assertEqual(self.ctx.db.execute("SELECT content FROM memory_validity WHERE memory_id='b' "
                                             "ORDER BY version DESC LIMIT 1").fetchone()[0], "他住青嵐")
        event = self.ctx.memory_events(1)[0]
        asyncio.run(self.ctx.undo_memory_event(self.web, event["id"]))
        self.assertIn("他住青嵐", [m["content"] for m in self.web.memories])

    def test_injected_text_after_build(self):
        self.addCleanup(setattr, LC, "CORE_MODE", LC.CORE_MODE)  # 預設改 layered 後，這題測的是 all 模式專屬行為
        LC.CORE_MODE = "all"
        self.assertIsNone(self.state()["injected"])
        asyncio.run(self.ctx.build(self.web, "晚餐吃什麼", set()))
        view = self.state()
        self.assertIsNotNone(view["injected"])
        text = "\n".join(t for _, t in view["injected"]["parts"])
        self.assertIn("他喜歡拉麵", text)

    def test_only_this_database_is_shown(self):
        other = LC.LineContext(os.path.join(self.tmp.name, "other.sqlite3"))
        self.addCleanup(other.db.close)
        with other.db:
            line_facts.track(other.db, "add", "p1", None, "別的檔的那條", label="review", now=NOW,
                             source={"evidence": "別的檔的原話", "speaker": "user"})
        view = self.state()
        self.assertNotIn("p1", [x["id"] for x in view["items"]])
        self.assertNotIn("別的檔", repr(view))
        self.assertIsNone(asyncio.run(V.state(None)))

    def test_panel_wiring(self):
        import line_control_page
        for part in ("memory_edit", "memory_invalid", "上一輪實際送給模型的記憶"):
            self.assertIn(part, line_control_page.PAGE)


class SafetyTests(Base):
    def test_backup_snapshot_has_new_tables(self):
        """每日快照整份複製封存庫，新的表都在。"""
        line_nightly.save_core(self.ctx.db, "核心", ["a"], "all", NOW)
        self.ctx.db.commit()
        folder = Path(self.tmp.name) / "snap"
        with mock.patch.dict("os.environ", {"DB_PATH": os.path.join(self.tmp.name, "line.sqlite3")}):
            shots = line_memory_backup.snapshot_databases(folder=folder)
        copy = sqlite3.connect(str(next(p for p in shots if p.name.startswith("line_archive"))))
        self.addCleanup(copy.close)
        tables = {row[0] for row in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in ("memory_validity", "memory_source", "errors_log", "guard_log", "diary_week",
                     "memory_review", "core_versions", "nightly_runs", "memory_events"):
            self.assertIn(name, tables)
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0],
                         self.ctx.db.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0])
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM core_versions").fetchone()[0], 1)

    def test_view_failure_does_not_raise(self):
        """出處表壞了，設定頁照樣打得開（只是少了出處）。"""
        broken = mock.Mock()
        broken.db.execute.side_effect = sqlite3.OperationalError("boom")
        self.assertIsNone(V.view(broken, self.web.memories))

    def test_unmarked_memories_get_marked_on_open(self):
        before_valid = self.ctx.db.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0]
        self.web.memories.append(memory("e", "他喜歡下雨天"))
        view = self.state()
        after_valid = self.ctx.db.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0]
        self.assertEqual(before_valid, after_valid)  # 打開設定頁不再改寫本地記憶表
        self.assertTrue({x["id"]: x for x in view["items"]}["e"]["unsourced"])

    def test_view_never_deletes(self):
        """只看不會動到任何記憶或封存。"""
        before = len(self.web.memories), self.ctx.db.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0]
        self.state()
        self.state()
        after = len(self.web.memories), self.ctx.db.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0]
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()

"""舊訊息晚到。只用假資料與暫存資料庫（不碰 runtime、不連真的 Open WebUI）。

情境：他 20 天前說「我每天要喝三杯咖啡」，那句話這次才被整理到；記憶裡現在是 2 天前說的「11/18 開始戒咖啡」。
整理器把舊話指向那條（replace_id），但新舊字不像（保留不到一半），以前會被當成一條新的、現在式的記憶存進去。
做法（對標 Graphiti 的 expire-on-arrival）：原話比那條記憶現行版本的原話還早、又不是 KEEP，就只記成「已失效的舊說法」。
"""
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

import line_consolidate  # noqa: E402
import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_kmerge  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_memview  # noqa: E402
import line_slots  # noqa: E402

NOW = int(time.mktime((2026, 11, 20, 20, 0, 0, 0, 0, -1)))
DAY = 86400


def dump(obj):
    return json.dumps(obj, ensure_ascii=False)


class FakeWeb:
    def __init__(self, ctx):
        self.context = ctx
        self.reply = None
        self.items = {}
        self.next = 1

    async def call(self, method, path, json=None, **_):
        if path == "/api/chat/completions":
            return {"choices": [{"message": {"content": dump(self.reply)}}]}
        if path == "/api/v1/memories/" and method == "GET":
            return [dict(m) for m in self.items.values()]
        if path == "/api/v1/memories/add":
            ident = f"n{self.next}"
            self.next += 1
            self.items[ident] = {"id": ident, **json, "created_at": NOW, "updated_at": NOW}
            return dict(self.items[ident])
        if path.endswith("/update"):
            ident = path.split("/")[-2]
            self.items[ident] = {**self.items.get(ident, {"id": ident}), **json, "updated_at": NOW}
            return dict(self.items[ident])
        raise AssertionError((method, path))


class LateArrivalTests(unittest.TestCase):
    SLOTS = True

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(tmp.name, "archive.sqlite3"))
        self.ctx.start_sync = lambda webui: None
        self.addCleanup(self.ctx.db.close)
        saved = dict(line_slots._on)
        self.addCleanup(lambda: line_slots._on.update(saved))
        for name in line_slots.SWITCHES:
            line_slots._on[name] = self.SLOTS
        before = line_memcheck.number("late_guard") if "late_guard" in line_memcheck.NUMBERS else None
        if before is not None:
            self.addCleanup(lambda: line_memcheck._numbers.__setitem__("late_guard", before))
        self.web = FakeWeb(self.ctx)

    def seed(self, ident, content, said_at):
        self.web.items[ident] = {"id": ident, "content": content, "type": "user", "path": "line/preferences",
                                 "created_at": said_at, "updated_at": said_at}
        self.ctx.log_memory_event("add", ident, None, content, now=said_at,
                                  evidence={"said_at": said_at, "speaker": "user", "evidence": content})

    def review(self, text, ts, items):
        self.web.reply = {"memories": items, "corrections": []}
        existing = list(self.web.items.values())
        batch = [{"id": "c0", "role": "user", "content": text, "timestamp": ts}]
        _, proposed = asyncio.run(line_memory.review(self.web, "eval", batch, "", existing, summarise=False))
        return asyncio.run(line_memory.save_memories(self.web, proposed, existing))

    def active(self):
        return sorted(m["content"] for m in self.web.items.values())

    def late_rows(self, memory_id):
        return self.ctx.db.execute("SELECT content, valid_from, invalid_at, superseded_by FROM memory_validity "
                                   "WHERE memory_id=? AND reason='late'", (memory_id,)).fetchall()

    def s17(self):
        self.seed("m1", "11/18 開始戒咖啡", NOW - 2 * DAY)
        return self.review("我每天要喝三杯咖啡才活得下去", NOW - 20 * DAY,
                           [{"type": "user", "content": "每天喝三杯咖啡", "evidence": "我每天要喝三杯咖啡",
                             "replace_id": "m1"}])

    def test_number_is_in_both_panels_and_on_by_default(self):
        self.assertIn("late_guard", line_memcheck.NUMBERS)
        label, default, low, high = line_memcheck.NUMBERS["late_guard"]
        self.assertEqual((default, low, high), (1, 0, 1))
        names = [row[0] for row in line_memcheck.panel_state(self.ctx.db, "U1")["numbers"]]
        self.assertIn("late_guard", names)
        self.assertIn("late", line_memview.REASON_LABELS)

    def test_s17_old_message_does_not_become_current(self):
        _, written = self.s17()
        self.assertEqual(written, 0)
        self.assertEqual(self.active(), ["11/18 開始戒咖啡"])
        rows = self.late_rows("m1")
        self.assertEqual(len(rows), 1)
        content, start, end, newer = rows[0]
        self.assertEqual(content, "每天喝三杯咖啡")
        self.assertEqual(start, NOW - 20 * DAY)
        self.assertEqual(end, NOW - 2 * DAY)  # 失效在「戒咖啡」那句原話的時間
        self.assertEqual(newer, line_facts._current(self.ctx.db, "m1"))
        # 出處（原話）跟著那個舊版本留著
        hist = line_facts.history(self.ctx.db, "m1")
        late = [h for h in hist if h["reason"] == "late"][0]
        self.assertEqual(late["sources"][0]["evidence"], "我每天要喝三杯咖啡")
        # 當成「以前的說法」，不是現在
        self.assertIn("每天喝三杯咖啡", [row[0] for row in line_facts.past_versions(self.ctx.db)])
        # 同一句再晚到一次也不會復活
        self.assertTrue(line_facts.resurrects(self.ctx.db, "每天喝三杯咖啡", NOW - 19 * DAY))

    def test_s17_twice_records_once(self):
        self.s17()
        self.review("我每天要喝三杯咖啡才活得下去", NOW - 20 * DAY,
                    [{"type": "user", "content": "每天喝三杯咖啡", "evidence": "我每天要喝三杯咖啡", "replace_id": "m1"}])
        self.assertEqual(self.active(), ["11/18 開始戒咖啡"])
        self.assertEqual(len(self.late_rows("m1")), 1)

    def test_current_version_helpers_ignore_late_row(self):
        self.s17()
        self.assertEqual(line_consolidate._text(self.ctx.db, "m1"), "11/18 開始戒咖啡")
        self.assertEqual(line_kmerge._text(self.ctx.db, "m1"), "11/18 開始戒咖啡")
        self.assertFalse(line_facts.newer_than(self.ctx.db, "m1", NOW))

    def test_supersede_points_the_real_old_version(self):
        self.s17()
        self.seed("m2", "最近在戒咖啡", NOW - DAY)
        with self.ctx.db:
            line_facts.track(self.ctx.db, "delete", "m1", "11/18 開始戒咖啡", None, label="consolidate")
            line_facts.supersede(self.ctx.db, "m1", "m2")
        row = self.ctx.db.execute("SELECT superseded_by FROM memory_validity WHERE memory_id='m1' "
                                  "AND reason='deleted:consolidate'").fetchone()
        self.assertEqual(row[0], line_facts._current(self.ctx.db, "m2"))

    def test_keep_relation_still_adds(self):
        self.seed("m1", "最愛吃拉麵", NOW - 2 * DAY)
        self.review("最近也很愛吃咖哩", NOW - 20 * DAY,
                    [{"type": "user", "content": "最近也很愛吃咖哩", "evidence": "最近也很愛吃咖哩",
                      "replace_id": "m1", "relation": "KEEP"}])
        self.assertIn("最近也很愛吃咖哩", self.active())
        self.assertEqual(self.late_rows("m1"), [])

    def test_new_message_still_adds(self):
        """原話比記憶新（平常的情況）：照舊當新的一條。"""
        self.seed("m1", "11/18 開始戒咖啡", NOW - 2 * DAY)
        self.review("我每天要喝三杯咖啡才活得下去", NOW - 600,
                    [{"type": "user", "content": "每天喝三杯咖啡", "evidence": "我每天要喝三杯咖啡", "replace_id": "m1"}])
        self.assertIn("每天喝三杯咖啡", self.active())
        self.assertEqual(self.late_rows("m1"), [])

    def test_replace_path_late_message_kept_as_history(self):
        """新舊字很像（會走原地更新），但那條在這句之後又改過：以前直接丟掉，現在留成舊說法。"""
        self.seed("m1", "每天喝兩杯咖啡", NOW - 2 * DAY)
        _, written = self.review("我每天喝三杯咖啡", NOW - 20 * DAY,
                                 [{"type": "user", "content": "每天喝三杯咖啡", "evidence": "我每天喝三杯咖啡",
                                   "replace_id": "m1"}])
        self.assertEqual(written, 0)
        self.assertEqual(self.active(), ["每天喝兩杯咖啡"])
        self.assertEqual([r[0] for r in self.late_rows("m1")], ["每天喝三杯咖啡"])

    def test_switch_off_is_old_behaviour(self):
        line_memcheck._numbers["late_guard"] = 0
        self.s17()
        self.assertIn("每天喝三杯咖啡", self.active())
        self.assertEqual(self.late_rows("m1"), [])


class LateArrivalSlotsOffTests(LateArrivalTests):
    """分類槽（line_slots）的開關都關（整理器不給 relation）：晚到檢查照樣有效。"""
    SLOTS = False

    def test_keep_relation_still_adds(self):  # 槽關著時沒有 relation 欄位，KEEP 不適用
        self.skipTest("relation 只在分類槽開著時才有")


if __name__ == "__main__":
    unittest.main()

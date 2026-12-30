"""記得清不標、週記／近期焦點／最近日記搬到每輪附註，快取前綴逐字不變。"""
import asyncio
import os
import sqlite3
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
import line_memcheck  # noqa: E402

DAY = 86400


def memory(mid, content, days_ago=1):
    at = int(time.time()) - days_ago * DAY
    return {"id": mid, "content": content, "path": "line/preferences", "type": "context",
            "created_at": at, "updated_at": at}


class Web:
    def __init__(self, memories):
        self.memories = memories

    async def call(self, method, path, **kwargs):
        return list(self.memories)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.ctx.start_sync = lambda webui: None
        self.saved = (LC.CERTAINTY, LC.CORE_MODE)
        LC.CORE_MODE = "all"
        self.addCleanup(self.restore)

    def restore(self):
        LC.CERTAINTY, LC.CORE_MODE = self.saved
        line_memcheck.apply(sqlite3.connect(":memory:"), "u-default")

    def diary(self, days_ago, text):
        day = time.strftime("%Y-%m-%d", time.localtime(time.time() - days_ago * DAY))
        with self.ctx.db:
            self.ctx.db.execute("INSERT OR REPLACE INTO diary (day, text, ts) VALUES (?, ?, 0)", (day, text))
        return day

    def build(self, web, query="今天好累", chat=None):
        return asyncio.run(self.ctx.build(web, query, [], chat=chat))


class SureUntagged(Base):
    def test_sure_has_no_tag_but_vague_keeps_tag(self):
        LC.CERTAINTY = True
        sure = memory("cat", "他養了一隻叫麻糬的橘貓", days_ago=3)
        self.ctx.log_memory_event("add", "cat", None, sure["content"], source="review",
                                  evidence={"evidence": "我家麻糬今天又打翻水杯"}, now=sure["created_at"])
        bare = memory("ramen", "他喜歡吃拉麵", days_ago=5)
        self.ctx.mark_unsourced([sure, bare])
        self.ctx.refresh_levels()
        block = self.ctx.memory_block([sure, bare])
        self.assertNotIn("[記得清]", block)
        self.assertIn("[只記得有這回事]", block)
        self.assertNotIn("[記得清]", LC.CERTAINTY_NOTE)
        self.assertIn("沒有標註", LC.CERTAINTY_NOTE)
        self.assertEqual(LC.TAGS["sure"], "")


class PrefixStable(Base):
    def test_week_focus_diary_ride_on_turn_not_core(self):
        web = Web([memory("m1", "媽媽要看牙", days_ago=2), memory("m2", "他喜歡藍色", days_ago=3)])
        chat = {}
        core1, _, related1 = self.build(web, chat=chat)
        # 隔天：週記寫好、日記多一天、近期焦點出現 → 核心區（快取前綴）一個字都不能變
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO diary_week VALUES (?, ?, ?, ?, ?)",
                                ("2026-W47", "這週他很累", "中", "[]", int(time.time())))
        self.diary(1, "昨天聊了工作很累")
        line_facts.set_meta(self.ctx.db, "m1", "scheduled",
                            time.strftime("%Y-%m-%d", time.localtime(time.time() + 2 * DAY)))
        core2, _, related2 = self.build(web, chat=chat)
        self.assertEqual(core1, core2)
        for text in ("這週他很累", "昨天聊了工作很累", "近期生活焦點", "最近的日記"):
            self.assertNotIn(text, core2)
            self.assertIn(text, related2)
        self.assertNotIn("最近的日記", related1)
        # 不用 chat（無快照）也一樣：核心區只有記憶
        core3, _, _ = self.build(web)
        self.assertNotIn("這週他很累", core3)
        self.assertNotIn("近期生活焦點", core3)

    def test_diary_window_and_settings(self):
        recent = self.diary(1, "昨天去看醫生")
        self.diary(5, "五天前的事")
        block = self.ctx.diary_block()
        self.assertIn(recent, block)
        self.assertNotIn("五天前的事", block)
        # 時間詞已經帶了那天：不重複
        start = time.mktime(time.strptime(recent, "%Y-%m-%d"))
        self.assertNotIn("昨天去看醫生", self.ctx.life_block([], (start, start + DAY, "昨天")))
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.assertIn("存好了", line_memcheck.set_option(db, "u1", "diary_hours", "0"))
        self.assertEqual(self.ctx.diary_block(), "")
        self.assertIn("0～168", line_memcheck.set_option(db, "u1", "diary_hours", "500"))
        line_memcheck.set_option(db, "u1", "diary_hours", "168")
        self.assertIn("五天前的事", self.ctx.diary_block())
        names = [row[0] for row in line_memcheck.panel_state(db, "u1")["numbers"]]
        self.assertIn("diary_hours", names)
        self.assertIn("diary_chars", names)


if __name__ == "__main__":
    unittest.main()

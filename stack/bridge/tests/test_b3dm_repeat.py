"""舊路 small 核心模式，快照還熱時新記下的記憶走「附加」那段，以前重要度 1 的被藏起來
（記憶不該被藏、被降權）。改成新記下的照樣附上；重要度只影響核心區怎麼挑（那是長度預算，不是藏）。
只用假資料與暫存資料庫。"""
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

NOW = int(time.mktime((2026, 12, 13, 12, 0, 0, 0, 0, -1)))


def mem(mid, content, created):
    return {"id": mid, "content": content, "path": "line/preferences", "type": "user",
            "created_at": created, "updated_at": created}


class SmallDeltaNotHidden(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.saved = LC.CORE_MODE
        self.addCleanup(setattr, LC, "CORE_MODE", self.saved)
        LC.CORE_MODE = "small"

    def test_new_low_importance_memory_still_rides_on_the_delta(self):
        old = [mem("a", "喜歡喝烏龍茶", NOW - 86400)]
        chat = {}
        self.ctx.pin_core(chat, old, "t1", now=NOW)
        low, high = mem("b", "今天午餐吃了滷肉飯", NOW + 5), mem("c", "下週三要回診", NOW + 6)
        with self.ctx.db:
            self.ctx.db.execute("INSERT OR REPLACE INTO mem_importance VALUES (?, ?)", ("b", 1))
            self.ctx.db.execute("INSERT OR REPLACE INTO mem_importance VALUES (?, ?)", ("c", 3))
        _core, delta = self.ctx.pin_core(chat, old + [low, high], "t1", now=NOW + 10)
        self.assertIn("滷肉飯", delta)  # 以前重要度 1 的被藏起來
        self.assertIn("回診", delta)

    def test_unscored_and_normal_still_ride(self):
        old = [mem("a", "喜歡喝烏龍茶", NOW - 86400)]
        chat = {}
        self.ctx.pin_core(chat, old, "t1", now=NOW)
        _core, delta = self.ctx.pin_core(chat, old + [mem("d", "養了一隻貓叫麻糬", NOW + 5)], "t1", now=NOW + 10)
        self.assertIn("麻糬", delta)


if __name__ == "__main__":
    unittest.main()

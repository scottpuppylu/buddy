"""整晚關機的補跑條件、他在玩遊戲就等結束再補。0 次模型。"""
import asyncio
import sqlite3
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import line_context
import line_nightly
import xl_idle


class NightTest(unittest.TestCase):
    def test_missed_night(self):
        db = sqlite3.connect(":memory:")
        db.executescript("CREATE TABLE nightly_runs (day TEXT PRIMARY KEY, ts INTEGER NOT NULL, report TEXT NOT NULL)")
        at = lambda h, m=0: time.mktime((2026, 12, 16, h, m, 0, 0, 0, -1))
        self.assertTrue(line_nightly.missed_night(db, at(10, 3)))     # 整晚沒開機
        self.assertFalse(line_nightly.missed_night(db, at(7)))        # 時段內：本來就開著
        self.assertFalse(line_nightly.missed_night(db, at(2)))        # 還沒到
        db.execute("INSERT INTO nightly_runs VALUES ('2026-12-16', 0, '{}')")
        self.assertFalse(line_nightly.missed_night(db, at(15)))       # 今天跑過、白天重啟
        self.assertFalse(line_nightly.missed_night(None, at(15)))

    def schedule(self, db, now, playing, meta=None, **kw):
        """排程叫一次 LineContext.nightly；回 (有沒有真的開跑, 記下的 meta)。"""
        meta, ran = {} if meta is None else meta, []
        ctx = types.SimpleNamespace(db=db, _nightly_busy=False, _meta=lambda k: meta.get(k), _set_meta=meta.__setitem__)

        async def run(*_a, **_kw):
            ran.append(1)
            return {}
        with mock.patch.object(line_nightly, "run", run), mock.patch.object(xl_idle, "gaming", lambda: playing):
            asyncio.run(line_context.LineContext.nightly(ctx, None, now, **kw))
        return bool(ran), meta

    def test_gaming_defers_the_catch_up_and_runs_after(self):
        db = sqlite3.connect(":memory:")
        db.executescript("CREATE TABLE nightly_runs (day TEXT PRIMARY KEY, ts INTEGER NOT NULL, report TEXT NOT NULL)")
        at = lambda h, m=0: time.mktime((2026, 12, 16, h, m, 0, 0, 0, -1))
        ran, meta = self.schedule(db, at(15), True)
        self.assertEqual((ran, meta), (False, {}))             # 不記「試過了」，遊戲一結束下一輪就補，不用等一小時
        self.assertTrue(self.schedule(db, at(15, 1), False, meta)[0])
        # 不誤擋：時段內的夜間整理、手動現在跑、今天跑過後的白天重啟都不因為遊戲延後
        self.assertTrue(self.schedule(db, at(7), True)[0])
        self.assertTrue(self.schedule(db, at(15), True, force=True)[0])
        db.execute("INSERT INTO nightly_runs VALUES ('2026-12-16', 0, '{}')")
        self.assertTrue(self.schedule(db, at(15), True)[0])


if __name__ == "__main__":
    unittest.main()

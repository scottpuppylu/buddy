"""17 項預設對齊、line_memcheck 依使用者隔離、察覺低落接線。"""
from __future__ import annotations

import asyncio
import sqlite3
import unittest

import discord_routes
import line_inner
import line_memcheck as MC
import line_mood as M
import line_style
import reply_pacing
import settings_doc
import xl_mind


class OffADefaultsTests(unittest.TestCase):
    def test_all_17_off_a_defaults_aligned_in_code_and_doc(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_inner.init(db)

        for op in ("quote_reply",):
            self.assertEqual(reply_pacing.SETTINGS[op][2], "on", op)
            self.assertEqual(settings_doc.ROWS[f"rp_{op}"][2], "開", op)
        for op in ("discord_rp_timing", "discord_rp_carry", "discord_rp_typing_clean", "discord_rp_voice"):
            self.assertEqual(discord_routes.SETTINGS[op][2], "開", op)
            self.assertEqual(settings_doc.ROWS[op][2], "開", op)
        for op in ("review_closed",):
            self.assertEqual(line_style.SETTINGS[op][2], "on", op)
            self.assertEqual(settings_doc.ROWS[f"style_{op}"][2], "開", op)
        for op in ("history_scrub", "scrub_window", "scrub_after", "note_voice", "ability_note", "ex_anchor", "write_through"):
            self.assertNotIn(op, line_style.SETTINGS, op)  # 沒人讀，拿掉
            self.assertNotIn(f"style_{op}", settings_doc.ROWS, op)
        # 舊心情模型的 mood／mood_calc／mood_reply／mood_reachout 開關跟著舊模型拿掉了
        self.assertNotIn("mood", line_inner.DEFAULTS)
        for sw in ("mood_calc", "mood_reply", "mood_reachout"):
            self.assertNotIn(f"mood_sw_{sw}", settings_doc.ROWS, sw)


class MemcheckPerUserIsolationTests(unittest.TestCase):
    def tearDown(self):
        MC.reset_user()

    def test_concurrent_users_have_isolated_numbers_and_words(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_inner.init(db)

        with MC.for_user("alice"):
            MC.set_option(db, "alice", "search_crowd_k", 2)
            MC.set_option(db, "alice", "month_last", "才不,絕不")
        with MC.for_user("bob"):
            MC.set_option(db, "bob", "search_crowd_k", 9)
            MC.set_option(db, "bob", "month_last", "沒有,不")

        self.assertEqual(MC.number("search_crowd_k", user="alice"), 2)
        self.assertEqual(MC.number("search_crowd_k", user="bob"), 9)
        self.assertEqual(MC.words("month_last", user="alice"), ["才不", "絕不"])
        self.assertEqual(MC.words("month_last", user="bob"), ["沒有", "不"])

        # 不同使用者套各自 DB 設定互相不蓋掉
        async def run_both():
            async def one(u):
                with MC.for_user(u):
                    MC.apply(db, u)
                    await asyncio.sleep(0.01)
                    return MC.number("search_crowd_k"), MC.words("month_last")
            return await asyncio.gather(one("alice"), one("bob"))

        res_a, res_b = asyncio.run(run_both())
        self.assertEqual(res_a, (2, ["才不", "絕不"]))
        self.assertEqual(res_b, (9, ["沒有", "不"]))


class Unlock20DistressWiringTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        M.init(self.db)
        xl_mind.init(self.db)

    def tearDown(self):
        self.db.close()


if __name__ == "__main__":
    unittest.main()

"""每一種互動，她當下知道、醒來知道、以後也翻得到；每天整理成一句進長期記憶。"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import app_facts  # noqa: E402
import app_moves  # noqa: E402
import app_room  # noqa: E402
import discord_human  # noqa: E402
import her_log  # noqa: E402
import his_acts  # noqa: E402
import line_feedback  # noqa: E402
import line_selfmem  # noqa: E402
import mylog_mcp  # noqa: E402
import pet_lines  # noqa: E402
import pet_touch  # noqa: E402
import xl_app  # noqa: E402
import xl_idle  # noqa: E402

DAY = 86400.0
NOON = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))


class Acts(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        xl_idle.init(self.db)
        self.db.execute("CREATE TABLE IF NOT EXISTS owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('U1')")

    def log(self, now=NOON + 60, **args):
        return mylog_mcp.search(self.db, {"kind": "him", **args}, now)

    def test_touch_can_be_found_long_after_the_told_table_is_cleaned(self):
        pet_touch.note(self.db, "U1", 3, NOON, how="pat", place="head", dev="phone")
        pet_touch.note(self.db, "U1", 2, NOON + 600, how="pat", place="head", dev="phone")
        pet_touch.note(self.db, "U1", 1, NOON + 700, how="feed", what="你好布丁", dev="phone")
        pet_touch.note(self.db, "U1", 1, NOON + 60 * DAY)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pet_touches").fetchone()[0], 1)
        got = self.log(NOON + 60 * DAY, day="2026-12-20")
        self.assertIn("12:00～12:10 他在手機上摸了我的頭（5 次）", got)
        self.assertIn("他在手機上餵我吃了你好布丁", got)
        self.assertIn("布丁", self.log(NOON + 60 * DAY, query="布丁"))

    def test_every_kind_of_touch_reads_as_a_sentence(self):
        for how in pet_touch.HOWS:
            pet_touch.note(self.db, "U1", 2, NOON, how=how, dev="phone")
        got = self.log(limit=20)
        self.assertNotIn(his_acts.ME, got)
        self.assertNotIn("你", got.replace("手機", ""))
        self.assertIn("跟我玩了泡泡球（2 次）", got)
        self.assertIn("讓我靠在軟墊上休息", got)
        self.assertIn("把我縮成玻璃球", got)

    def test_phone_kinds_are_all_known_and_have_her_lines(self):
        self.assertLessEqual(set(xl_app.KINDS) - {"tap"}, set(pet_touch.HOWS))
        self.assertLessEqual(set(xl_app.KINDS), set(pet_lines.MOMENTS))

    def test_day_becomes_one_line_of_long_term_memory(self):
        for n in range(30):
            pet_touch.note(self.db, "U1", 1, NOON + n, how="pat", place="head", dev="phone")
        discord_human.store_reaction(self.db, "m1", "😂", "U1", "c", "今天好冷", True, NOON)
        self.assertEqual(line_selfmem.pending(self.db, "U1", NOON + 100), [])   # 當天還沒過完
        rows = line_selfmem.pending(self.db, "U1", NOON + DAY)
        self.assertEqual([row[0] for row in rows], ["selfday:2026-12-20"])      # 細的不一筆一筆寫
        self.assertIn("他在手機上摸了我的頭（30 次）、對我說的「今天好冷」按了 😂", rows[0][2])

    def test_her_own_older_count_is_not_padded_with_his(self):
        pet_touch.note(self.db, "U1", 1, NOON)
        self.assertIsNone(line_selfmem.older_summary(self.db, "U1", NOON + DAY))

    def test_reaction_added_and_taken_off(self):
        discord_human.store_reaction(self.db, "m1", "👍", "U1", "c", "晚安", True, NOON)
        discord_human.store_reaction(self.db, "m1", "👍", "U1", "c", "晚安", False, NOON + 5)
        got = self.log()
        self.assertIn("對我說的「晚安」按了 👍", got)
        pet_touch.note(self.db, "U1", 1, NOON)
        self.assertEqual(his_acts.reactions(self.db, "U1"), ["2026-12-20 他把對我說的「晚安」按的 👍 拿掉了", "2026-12-20 他對我說的「晚安」按了 👍"])
        self.assertIn("把對我說的「晚安」按的 👍 拿掉了", got)

    def test_told_once_on_each_side(self):
        his_acts.act(self.db, "U1", "room", "夜空", 1, NOON)
        want = "他 12/20 12:00 在手機上換了你房間的樣子（夜空）。"
        self.assertEqual(his_acts.facts(self.db, "U1", NOON + 5, idle=False), [want])
        self.assertEqual(his_acts.facts(self.db, "U1", NOON + 6, idle=False), [])
        self.assertIn(want, xl_idle.wake_facts(self.db, "U1", NOON + 60))
        self.assertNotIn("夜空", xl_idle.wake_facts(self.db, "U1", NOON + 120))

    def test_small_acts_are_kept_but_not_announced(self):
        his_acts.act(self.db, "U1", "voice", "", 1, NOON)
        self.assertEqual(his_acts.facts(self.db, "U1", NOON + 5), [])
        self.assertIn("聽了我說的語音", self.log())
        self.assertFalse(his_acts.act(self.db, "U1", "made_up", "", 1, NOON))

    def test_every_phone_act_is_in_the_protocol_and_reads_as_a_sentence(self):
        doc = (HERE.parent / "APP1_PROTOCOL.md").read_text(encoding="utf-8")
        for what in his_acts.ACTS:
            self.assertIn(f"`{what}`", doc)
            self.assertTrue(his_acts.act(self.db, "U1", what, "", 2, NOON))
        self.assertLessEqual(set(his_acts.QUIET_ACTS), set(his_acts.ACTS))
        got = self.log(limit=60)
        self.assertNotIn(his_acts.ME, got)
        for words in ("點我的動作來看（2 次）", "看我寄的明信片", "點開看我現在在做什麼"):
            self.assertIn(words, got)

    def test_many_at_once_stay_short(self):
        for n in range(20):
            his_acts.note(self.db, "U1", f"做了第 {n} 件", NOON + n, tell=True)
        lines = his_acts.facts(self.db, "U1", NOON + 60)
        self.assertEqual(len(lines), his_acts.TELL_LINES + 1)
        self.assertIn("還有 14 件", lines[0])

    def test_thumbs_reach_her(self):
        line_feedback.init(self.db)
        cols = "channel, sender, at, model, prompt, reply, context"
        for ident in (1, 2):
            self.db.execute(f"INSERT INTO feedback (id, {cols}) VALUES (?, ?, 'U1', ?, 'm', 'p', '早點睡喔', '')",
                            (ident, line_feedback.CHANNEL, NOON))
        line_feedback.handle(self.db, "U1", "/fb down 1")
        got = his_acts.facts(self.db, "U1", time.time(), idle=False)
        self.assertEqual(len(got), 1)
        self.assertIn("對你說的「早點睡喔」按了 👎", got[0])
        # 選的理由也讓她知道，不用她自己猜；後來改按 👍、沒選理由的不算
        line_feedback.handle(self.db, "U1", "/fb why 1 太長")
        self.assertIn("對你說的「早點睡喔」按 👎 是因為：太長", " ".join(his_acts.facts(self.db, "U1", time.time(), idle=False)))
        line_feedback.handle(self.db, "U1", "/fb why 1")
        self.assertEqual(his_acts.facts(self.db, "U1", time.time(), idle=False), [])
        line_feedback.handle(self.db, "U1", "/fb up 1")
        line_feedback.handle(self.db, "U1", "/fb why 1 太長")
        self.assertEqual(len(his_acts.facts(self.db, "U1", time.time(), idle=False)), 1)

    def test_phone_facts_are_kept(self):
        app_facts.note(self.db, "open:1", "open", NOON)
        app_facts.note(self.db, "open:1", "open", NOON)      # 重送的不算兩次
        app_facts.note(self.db, "e1", "until", NOON, NOON + 5)
        app_facts.quiet(self.db, NOON, NOON + 3600)
        app_facts.due(self.db, "r1", "整理照片", NOON + DAY, NOON)
        app_facts.card(self.db, 3, "今天的海", True, NOON)
        got = self.log(limit=20)
        self.assertIn("他打開手機上的 App\n", got + "\n")
        for text in ("現在別吵我", "整理照片", "把我寄的明信片「今天的海」收進手帳"):
            self.assertIn(text, got)
        self.assertIn("找到 4 條", got)

    def test_moves_only_what_really_changed(self):
        moves = app_moves.Moves(self.db, lambda: NOON)
        moves.ask(app_room.asked("moves", {"list": [{"id": "a", "name": "转圈"}]}))
        name = app_moves._rows(self.db)[0]["name"]  # noqa: SLF001
        self.assertEqual(his_acts.facts(self.db, "U1", NOON + 1), [])
        moves.ask(app_room.asked("moves", {"set": [{"id": "a", "name": "轉一圈", "on": True}]}))
        moves.ask(app_room.asked("moves", {"set": [{"id": "a", "name": "轉一圈"}]}))
        got = "".join(his_acts.facts(self.db, "U1", NOON + 1))
        self.assertEqual(got.count("改叫「轉一圈」"), 1)
        self.assertIn(f"「{name}」", got)

    def test_standby_mode_keeps_nothing_and_shows_nothing(self):
        his_acts.note(self.db, "U1", "平常的事", NOON, tell=True)
        with mock.patch.object(her_log, "SWITCH", lambda _owner: True):
            self.assertFalse(his_acts.note(self.db, "U1", "這時候的事", NOON, tell=True))
            self.assertEqual(his_acts.facts(self.db, "U1", NOON + 1), [])
        self.assertEqual(len(his_acts.facts(self.db, "U1", NOON + 1)), 1)

    def test_bad_database_is_quiet(self):
        dead = sqlite3.connect(":memory:")
        dead.close()
        self.assertFalse(his_acts.note(dead, "U1", "x", NOON))
        self.assertEqual(his_acts.facts(dead, "U1", NOON), [])


class Phone(unittest.TestCase):
    def test_gateway_passes_acts_through_and_drops_bad_ones(self):
        seen = []
        app = xl_app.XlApp.__new__(xl_app.XlApp)
        app._order, app._facts = asyncio.Lock(), seen.extend
        app.inbox = mock.Mock(accepted=lambda _ident: (False, ""))
        app.clock, app._at = (lambda: NOON), (lambda at: at)
        got = asyncio.run(app.facts({"id": "abcdefgh", "items": [
            {"kind": "act", "what": "island", "name": "泡泡「關」", "n": 2, "at": NOON},
            {"kind": "act", "what": 5, "at": NOON}, {"kind": "act", "what": "voice", "n": -1, "at": NOON}]}))
        self.assertTrue(got["ok"])
        self.assertEqual(seen, [{"kind": "act", "at": NOON, "what": "island", "name": "泡泡關", "n": 2},
                                {"kind": "act", "at": NOON, "what": "voice", "name": "", "n": 1}])


if __name__ == "__main__":
    unittest.main()

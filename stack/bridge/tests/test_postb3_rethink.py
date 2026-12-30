"""重記的蓋掉前一筆，不留兩筆。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import line_mood  # noqa: E402
import xl_bond  # noqa: E402
from test_dchuman1_rethink import Rethink as _Base  # noqa: E402
from test_g3b2_turn import msg  # noqa: E402

ME = "U-owner"


class NotesOnce(_Base):
    """每一輪她都真的記一筆（假大腦在想的時候呼叫帳本，和 MCP 工具同一支函式）。"""

    def setUp(self):
        super().setUp()
        line_mood.init(self.db)
        xl_bond.init(self.db)
        self.writes = []
        brain, inner = self.host.brain, self.host.brain.run

        def run(turn):
            if self.writes:
                self.writes.pop(0)()
            return inner(turn)
        brain.run = run

    def mood(self, what, view=""):
        return lambda: line_mood.open_event(self.db, ME, what, view=view)

    def bond(self, zone, text):
        return lambda: xl_bond.add(self.db, ME, zone, text, src="tool", check_standby=False)

    def moods(self):
        return [e["what"] for e in line_mood.events(self.db, ME, include_closed=True)]

    def bonds(self):
        return sorted(r["text"] for r in xl_bond.rows(self.db, ME))

    def test_mood_note_does_not_stop_it_and_only_the_last_stays(self):
        self.tools = ["mcp__mylog__mood_note"]
        self.writes = [self.mood("他說他好累"), self.mood("他好累，可是考試過了")]
        self.assertEqual(self.run_all(msg("a1", "我今天好累"), msg("a2", "但是考試過了")), ["第2版"])
        self.assertEqual(self.moods(), ["他好累，可是考試過了"])

    def test_three_lines_leave_one(self):
        self.tools = ["mood_note"]
        self.writes = [self.mood("他說他好累"), self.mood("他被主管唸"), self.mood("他升職了")]
        self.assertEqual(self.run_all(msg("b1", "好累"), msg("b2", "被唸"), msg("b3", "結果升職")), ["第3版"])
        self.assertEqual(self.moods(), ["他升職了"])

    def test_bond_note_said_again_replaces(self):
        self.tools = ["mcp__mylog__bond_note"]
        self.writes = [self.bond("him", "他下週三要考駕照"), self.bond("him", "他下週三要考駕照，有點緊張")]
        self.assertEqual(self.run_all(msg("c1", "我下週三考駕照"), msg("c2", "有點緊張")), ["第2版"])
        self.assertEqual(self.bonds(), ["他下週三要考駕照，有點緊張"])

    def test_other_facts_are_not_lost(self):
        """反例：第二輪記的是另一件事、只記了一邊、或什麼都沒再記，前一輪記的都還在。"""
        self.tools = ["bond_note"]
        self.writes = [self.bond("him", "他很怕冷"), self.bond("him", "他養了一隻叫麻糬的貓")]
        self.run_all(msg("d1", "好冷"), msg("d2", "麻糬窩在我腿上"))
        self.assertEqual(self.bonds(), sorted(["他很怕冷", "他養了一隻叫麻糬的貓"]))
        self.writes = [self.mood("他說想我")]
        self.run_all(msg("d3", "想你"), msg("d4", "真的"))
        self.assertEqual(self.moods(), ["他說想我"])

    def test_earlier_notes_untouched(self):
        """反例：更早以前記的、和沒有重想的平常兩輪，各自留著。"""
        self.mood("昨天他忘了回我")()
        self.writes = [self.mood("他說他好累")]
        self.run_all(msg("e1", "好累"))
        self.writes = [self.mood("他買了布丁給我")]
        self.run_all(msg("e2", "買了布丁"))
        self.assertEqual(sorted(self.moods()), sorted(["昨天他忘了回我", "他說他好累", "他買了布丁給我"]))

    def test_corrected_bond_is_not_taken_back(self):
        """反例：兩輪都用 bond_fix 改同一筆，最後那筆不會被誤收回。"""
        first = self.bond("him", "他喜歡喝茶")()
        self.tools = ["bond_fix"]
        self.writes = [lambda: xl_bond.fix(self.db, ME, first, "他喜歡喝咖啡", src="tool", check_standby=False),
                       lambda: xl_bond.fix(self.db, ME, first, "他喜歡喝咖啡，不加糖", src="tool", check_standby=False)]
        self.run_all(msg("f1", "我是喝咖啡啦"), msg("f2", "不加糖"))
        self.assertEqual(self.bonds(), ["他喜歡喝咖啡，不加糖"])

    def test_after_note_once(self):
        eid = self.mood("他忘了回我")()
        self.tools = ["mood_note"]
        self.writes = [lambda: line_mood.add_after(self.db, ME, eid, "他道歉了"),
                       lambda: line_mood.add_after(self.db, ME, eid, "他道歉了，說在考試")]
        self.run_all(msg("g1", "對不起"), msg("g2", "我在考試"))
        self.assertEqual(line_mood._afters(self.db, eid), ["他道歉了，說在考試"])
        self.assertNotIn("他道歉了", [h["text"] for h in line_mood.history(self.db, ME, eid)])

    def test_reminder_is_not_set_again(self):
        """設過提醒後補一句：那一輪不重來，提醒只有一個。"""
        self.tools = ["mcp__mylog__mood_note", "mcp__line_schedule__add_reminder"]
        out = self.run_all(msg("h1", "貓咪晚上的飯交給妳囉"), msg("h2", "謝啦"))
        self.assertEqual(out, ["第1版", "第2版"])
        self.assertEqual([r[0] for r in self.rows()], ["tools"])

    def test_ledger_still_replays(self):
        self.tools = ["mood_note"]
        self.writes = [self.mood("他說他好累"), self.mood("他升職了")]
        self.run_all(msg("i1", "好累"), msg("i2", "升職"))
        rows = []
        for (after,) in self.db.execute("SELECT after FROM self_change_log WHERE system='mood' ORDER BY id"):
            rows = line_mood.replay(rows, json.loads(after))
        self.assertEqual(rows, line_mood.state(self.db))


del _Base

if __name__ == "__main__":
    unittest.main()

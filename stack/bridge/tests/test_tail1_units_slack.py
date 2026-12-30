"""

假資料、系統暫存區的資料庫；把上限調小來測，不連線、不花錢。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import line_context as LC  # noqa: E402

NOW = 1_760_000_000


class UnitsSlack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="tail1_")
        self.addCleanup(tmp.cleanup)
        for name, value in (("MAX_UNITS", 40), ("UNITS_SLACK", 10)):
            patch = mock.patch.object(LC, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.ctx = LC.LineContext(os.path.join(tmp.name, "ctx.sqlite3"), embedder=None)
        self.addCleanup(self.ctx.db.close)
        rows = []
        for i in range(60):
            rows += [(f"u{i}", "old", "user", f"以前第{i}件雜事", NOW + i * 10),
                     (f"a{i}", "old", "assistant", f"好喔第{i}個", NOW + i * 10 + 1)]
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()
        self.builds = 0
        build = self.ctx._build_units

        def counted():
            self.builds += 1
            build()
        self.ctx._build_units = counted

    def turn(self, n, text="今天的事"):
        self.assertTrue(self.ctx.record_turn("now", f"nu{n}", f"{text}{n}", f"na{n}", f"嗯嗯{n}", ts=NOW + 10_000 + n * 10))

    def test_full_index_takes_new_turns_without_rebuilding(self):
        self.assertEqual(len(self.ctx._units), 40)
        for n in range(10):
            self.turn(n)
        self.assertEqual(self.builds, 0)
        self.assertEqual(len(self.ctx._units), 50)

    def test_one_rebuild_after_the_slack_then_quiet_again(self):
        for n in range(11):
            self.turn(n)
        self.assertEqual((self.builds, len(self.ctx._units)), (1, 40))
        for n in range(11, 21):
            self.turn(n)
        self.assertEqual(self.builds, 1)

    def test_what_he_just_said_is_found_past_the_limit_and_after_the_rebuild(self):
        self.turn(0, "我家的貓叫小橘")
        self.assertIn("小橘", self.ctx.related("小橘", set()))
        for n in range(1, 11):
            self.turn(n)
        self.assertEqual(self.builds, 1)
        self.assertIn("小橘", self.ctx.related("小橘", set()))

    def test_index_numbers_always_point_at_the_right_pair(self):
        for n in range(35):
            self.turn(n)
            for gram, hits in self.ctx._postings.items():
                self.assertLess(max(hits), len(self.ctx._units))
            last = len(self.ctx._units) - 1
            for gram in LC.line_facts.bigram_tokens(self.ctx.unit_text(self.ctx._units[last])):
                if gram in self.ctx._postings:
                    self.assertIn(last, self.ctx._postings[gram])


if __name__ == "__main__":
    unittest.main()

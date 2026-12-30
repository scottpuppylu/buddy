"""The archive's semantic scores are computed in a thread on one list of units.
If a chat sync rebuilds the units meanwhile, related() must not apply those indexes to the new list
(that recalls the wrong old conversation, or raises IndexError when the list got shorter).

Run (in stack/bridge): python -m unittest discover -s tests -p "test_g8_units_snapshot.py"

Only a temp SQLite file and a fake embedder; no model, no network.
"""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_memcheck  # noqa: E402
from line_context import LineContext  # noqa: E402

QUERY = "那隻橘色的動物最近怎樣"  # no keyword overlap with the cat line: only the vectors find it


class Embedder:
    """Passages about the cat point one way, everything else another; the query points at the cat."""

    def available(self):
        return True

    def embed(self, texts, kind="passage"):
        if kind == "query":
            return [[1.0, 0.0] for _ in texts]
        return [[1.0 if "貓" in text else 0.0, 1.0] for text in texts]


class Web:
    async def call(self, method, path, **kwargs):
        return []


class UnitsSnapshotTest(unittest.TestCase):
    def setUp(self):
        # hub suppression (search_hub_norm, default on) compares each line with the casual cohort.
        # This fake embedder maps every query - including all 360 cohort sentences - to the same vector, so the
        # query looks exactly like casual chat and hub suppression rightly drops the cat. This test is about
        # index snapshots, not hub suppression, so switch it off here (test_memfix_casualscale2 covers hub).
        old_hub = line_memcheck.number("search_hub_norm")
        line_memcheck.set_number("search_hub_norm", 0)
        self.addCleanup(line_memcheck.set_number, "search_hub_norm", old_hub)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LineContext(os.path.join(self.tmp.name, "ctx.sqlite3"), embedder=Embedder())
        self.addCleanup(self.ctx.db.close)
        self.ctx.start_sync = lambda webui: None
        self.ctx._schedule_backfill = lambda: None
        rows = []
        for i in range(30):
            user = "我家的貓叫小橘，很愛睡覺" if i == 10 else f"今天第{i}件雜事要處理"
            rows += [(f"u{i}", "c", "user", user, 1000 + i * 10), (f"a{i}", "c", "assistant", f"好喔第{i}個", 1001 + i * 10)]
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()
        while self.ctx.backfill_unit_vectors():
            pass

    def rebuild_during_scoring(self, older_pairs):
        """Wrap unit_similarity so that, right after it scores, a sync adds older chats and rebuilds."""
        original = self.ctx.unit_similarity

        def scoring_then_sync(*args, **kwargs):
            scores = original(*args, **kwargs)
            with self.ctx.db:
                for i in range(older_pairs):
                    self.ctx.db.execute("INSERT INTO archive VALUES (?, 'old', 'user', ?, ?)",
                                        (f"o{i}", f"很久以前的第{i}件事", 10 + i))
            self.ctx._build_units()
            return scores
        self.ctx.unit_similarity = scoring_then_sync

    def test_baseline_semantic_recall_finds_the_cat(self):
        _, _, related = asyncio.run(self.ctx.build(Web(), QUERY, []))
        self.assertIn("小橘", related)

    def test_rebuild_while_scoring_still_recalls_the_right_line(self):
        self.rebuild_during_scoring(5)  # every index shifts by 5
        _, _, related = asyncio.run(self.ctx.build(Web(), QUERY, []))
        self.assertIn("小橘", related)
        self.assertNotIn("雜事", related)

    def test_shorter_rebuild_does_not_raise(self):
        original = self.ctx.unit_similarity

        def scoring_then_shrink(*args, **kwargs):
            scores = original(*args, **kwargs)
            with self.ctx.db:
                self.ctx.db.execute("DELETE FROM archive WHERE msg_id NOT IN ('u0', 'a0')")
            self.ctx._build_units()
            return scores
        self.ctx.unit_similarity = scoring_then_shrink
        _, _, related = asyncio.run(self.ctx.build(Web(), QUERY, []))  # pre-fix: IndexError
        self.assertNotIn("小橘", related)


if __name__ == "__main__":
    unittest.main()

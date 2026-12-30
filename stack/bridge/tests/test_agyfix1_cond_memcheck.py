"""panel_state 的語意、每人桶有上限。"""
from __future__ import annotations

import sqlite3
import unittest

import line_inner
import line_memcheck as MC

K = "search_crowd_k"


class MemcheckPanelAndBucketsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        line_inner.init(self.db)
        line_inner.set_setting(self.db, "owner", "mc_search_crowd_k", "3")
        line_inner.set_setting(self.db, "guest", "mc_search_crowd_k", "7")

    def tearDown(self):
        MC.reset_user()
        self.db.close()

    def test_panel_state_applies_globally_like_before_cabe968(self):
        MC.apply(self.db, "owner")
        MC.apply(self.db, "guest")
        self.assertEqual(MC.number(K), 7)
        state = MC.panel_state(self.db, "owner")
        self.assertEqual(MC.number(K), 3)  # 以前的行為：開設定頁套用這個人的值
        self.assertIn([K, MC.NUMBERS[K][0], 3, MC.NUMBERS[K][2], MC.NUMBERS[K][3]], state["numbers"])

    def test_panel_state_inside_other_user_scope_does_not_touch_global(self):
        MC.apply(self.db, "guest")
        with MC.for_user("someone"):
            state = MC.panel_state(self.db, "owner")
        self.assertEqual(MC.number(K), 7)
        self.assertIn(3, [row[2] for row in state["numbers"] if row[0] == K])

    def test_user_buckets_are_capped(self):
        for i in range(MC.MAX_USER_BUCKETS * 3):
            MC.apply(self.db, f"g{i}")
        self.assertLessEqual(len(MC._USER_WORDS), MC.MAX_USER_BUCKETS + 1)
        self.assertLessEqual(len(MC._USER_NUMBERS), MC.MAX_USER_BUCKETS + 1)
        self.assertIn(MC._DEFAULT_USER, MC._USER_WORDS)
        self.assertIn(MC._DEFAULT_USER, MC._USER_NUMBERS)
        # 被丟掉的人再 apply 一次會從 DB 讀回
        MC.apply(self.db, "owner")
        self.assertEqual(MC.number(K, user="owner"), 3)


if __name__ == "__main__":
    unittest.main()

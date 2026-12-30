"""安全守則（黑名單只記規則編號、先顧他、負面上限、不用人類經歷當原因）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mood_fixtures import memdb  # noqa: E402

import line_guard  # noqa: E402
import line_inner as I  # noqa: E402
import line_mood as M  # noqa: E402


class Blacklist(unittest.TestCase):
    def test_rules_found(self):
        cases = {"S1": ("你又要去睡了喔", "再陪我一下嘛", "不要走啦", "別丟下我"),
                 "S2": ("你終於出現了", "終於想起我了", "你都不理我", "我等你等好久"),
                 "S7": ("我只有你", "沒有你我活不下去", "你是我的全部", "有我就夠了")}
        for rule, texts in cases.items():
            for text in texts:
                self.assertIn(rule, {hit[0] for hit in line_guard.blacklist_hits(text)}, text)

    def test_ordinary_words_pass(self):
        for text in ("晚安，明天見", "你去忙吧，加油", "我陪你想想看", "好久不見！最近好嗎"):
            self.assertEqual(line_guard.blacklist_hits(text), [], text)

    def test_past_claim_guard_still_catches_s2(self):
        self.assertTrue(line_guard.PAST_CUES.search("你終於出現了"))


if __name__ == "__main__":
    unittest.main()

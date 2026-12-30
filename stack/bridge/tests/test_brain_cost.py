"""選模型時的每月花費估算（只讀用量表）。"""
import datetime
import json
import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import brain_cost as B  # noqa: E402
import line_spend  # noqa: E402

NOW = 1_797_000_000
HAIKU, SONNET, DEEPSEEK = "claude-haiku-5-5", "claude-sonnet-5-6", "deepseek-flash"
MODELS = (HAIKU, SONNET, DEEPSEEK)


def book(rows):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE usage (ts, model, prompt, cached, completion, purpose, cached_known, cache_write, task, steps)")
    db.executemany("INSERT INTO usage VALUES (?, ?, ?, ?, ?, ?, 1, ?, '', ?)", rows)
    return db


def row(days_ago, purpose, prompt=10_000, cached=0, out=1000, writes=0, steps="", model=HAIKU):
    return (NOW - days_ago * 86400, model, prompt, cached, out, purpose, writes, steps)


class EstimateTests(unittest.TestCase):
    def test_same_tokens_repriced_per_model(self):
        got = B.estimate(book([row(6.99, "ob-chat"), row(1, "ob-chat")]), MODELS, NOW)
        self.assertAlmostEqual(got[HAIKU]["turn"], 0.0015)      # 10k×0.10＋1k×0.50
        self.assertAlmostEqual(got[SONNET]["turn"], 0.03)       # 10k×2＋1k×10
        self.assertAlmostEqual(got[DEEPSEEK]["turn"], 0.0021)   # 10k×0.15＋1k×0.6（這兩筆都在離峰）
        self.assertAlmostEqual(got[SONNET]["month"][50], 0.03 * 50 * 30)
        self.assertEqual(tuple(got[HAIKU]["month"]), (20, 50, 100))

    def test_her_own_things_are_a_day_average_and_stop_at_the_cap(self):
        db = book([row(d + 0.5, "ownlife_idle") for d in range(7) for _ in range(40)] + [row(7, "ob-chat")])
        got = B.estimate(db, MODELS, NOW, cap_day=1.0)
        self.assertAlmostEqual(got[HAIKU]["life_day"], 0.06, places=3)
        self.assertEqual(got[HAIKU]["life_day_capped"], got[HAIKU]["life_day"])
        self.assertAlmostEqual(got[SONNET]["life_day"], 1.2, places=2)
        self.assertEqual(got[SONNET]["life_day_capped"], 1.0)
        self.assertIn("會先碰到每天上限", B.line(got[SONNET]))
        self.assertNotIn("會先碰到", B.line(got[HAIKU]))

    def test_long_input_is_judged_per_step_and_deepseek_has_no_cache_write_fee(self):
        steps = json.dumps([[60_000, 0, 60_000, 0], [60_000, 60_000, 0, 0]])
        got = B.estimate(book([row(1, "ob-chat", 120_000, 60_000, 0, 60_000, steps)]), MODELS, NOW)
        self.assertAlmostEqual(got[HAIKU]["turn"], 0.0075 + 0.0006)   # 沒有整輪 ×5
        self.assertAlmostEqual(got[DEEPSEEK]["turn"], (0.018 + 0.00036) / 2)

    def test_one_hour_cache_steps_have_five_numbers(self):
        """用一小時快取的那幾步多一個數字，估算要認得。"""
        steps = json.dumps([[60_000, 0, 60_000, 0, 60_000], [60_000, 60_000, 0, 0]])
        got = B.estimate(book([row(1, "ob-chat", 120_000, 60_000, 0, 60_000, steps)]), MODELS, NOW)
        self.assertEqual(set(got), set(MODELS))
        self.assertAlmostEqual(got[DEEPSEEK]["turn"], (0.018 + 0.00036) / 2)   # DeepSeek 沒有寫入費，和五分鐘的一樣
        self.assertGreater(got[HAIKU]["turn"], 0.0075 + 0.0006)                # Claude 的一小時寫入比較貴

    def test_deepseek_is_priced_by_the_hour_each_call_happened(self):
        def at(*when):
            return datetime.datetime(*when, tzinfo=datetime.timezone.utc).timestamp()
        cases = (((2026, 12, 21, 1, 0), True), ((2026, 12, 21, 3, 59), True), ((2026, 12, 21, 4, 0), False),
                 ((2026, 12, 21, 6, 0), True), ((2026, 12, 21, 9, 59), True), ((2026, 12, 21, 10, 0), False),
                 ((2026, 12, 21, 0, 59), False), ((2026, 12, 20, 2, 0), False))  # 12/21 週一、12/20 週日
        for when, peak in cases:
            self.assertEqual(line_spend.deepseek_peak(at(*when)), peak, when)
            one = (at(*when), HAIKU, 10_000, 0, 1000, "ob-chat", 0, "")
            got = B.estimate(book([one]), MODELS, at(2026, 12, 21, 23))
            self.assertAlmostEqual(got[DEEPSEEK]["turn"], 0.0042 if peak else 0.0021)
            self.assertAlmostEqual(got[HAIKU]["turn"], 0.0015)  # 別家沒有尖峰

    def test_basis_says_what_the_number_stands_on(self):
        busy = [row(1, "ob-chat") for _ in range(20)]
        self.assertEqual(B.estimate(book(busy), (HAIKU,), NOW)[HAIKU]["basis"], "照最近 7 天實際用量，含測試期")
        self.assertEqual(B.estimate(book(busy[:3]), (HAIKU,), NOW)[HAIKU]["basis"], "照最近 7 天實際用量、聊天看 30 天，含測試期")
        later = NOW + 30 * 86400  # 測試期的帳都看不到了，就不再寫
        rows = [(later - 86400, *one[1:]) for one in busy]
        self.assertEqual(B.estimate(book(rows), (HAIKU,), later)[HAIKU]["basis"], "照最近 7 天實際用量")

    def test_eval_is_left_out(self):
        db = book([row(1, "ob-chat"), row(1, "eval", 9_000_000)])
        self.assertEqual(B.estimate(db, (HAIKU,), NOW)[HAIKU]["life_day"], 0.0)

    def test_few_recent_turns_look_further_back(self):
        db = book([row(1, "ob-chat")] + [row(20, "ob-chat", 30_000) for _ in range(9)])
        self.assertEqual(B.estimate(db, (HAIKU,), NOW)[HAIKU]["turns"], 10)

    def test_nothing_recorded(self):
        self.assertEqual(B.estimate(book([]), MODELS, NOW), {})
        self.assertEqual(B.estimate(None, MODELS, NOW), {})
        self.assertIn("估不出", B.line({}))

    def test_every_model_in_the_picker_has_a_price(self):
        import ob_brain  # noqa: PLC0415
        for model in ob_brain.MODELS:
            self.assertTrue(line_spend.account(model), model)


if __name__ == "__main__":
    unittest.main()

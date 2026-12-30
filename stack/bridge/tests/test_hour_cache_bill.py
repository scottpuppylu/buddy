"""一小時快取的寫入價是輸入價 ×2，帳本要分得出來。"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
os.environ.setdefault("DSH_LINE_AUDIT_DIR", tempfile.mkdtemp(prefix="dsh-audit-"))
for folder in (BRIDGE, BRIDGE / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import dsh_service  # noqa: E402
import line_context as LC  # noqa: E402
import line_spend  # noqa: E402
import line_usage  # noqa: E402

HAIKU = [0.10, 0.01, 0.50, 100000, 5]
STEP = {"input": 4, "cache_read": 0, "cache_write": 21161, "output": 263, "reasoning": 0}
REAL = (4 * 0.10 + 21161 * 0.10 * 2 + 263 * 0.50) / 1e6  # 官方價：一小時寫入 ×2


def note(usage):
    class Note:
        payload = {"sessionId": "s", "event": {"type": "assistant/message", "data": {"turn": 1, "step": 1, "usage": {
            "inputTokens": usage["input"], "cacheReadTokens": usage["cache_read"], "cacheWriteTokens": usage["cache_write"], "outputTokens": usage["output"]}}}}
    return Note()


class HourCacheBill(unittest.TestCase):
    def totals(self, hour):
        meter = dsh_service.UsageMeter(hour_cache=hour)
        meter.observe(note(STEP))
        return meter.totals()

    def test_engine_marks_hour_writes(self):
        self.assertEqual(self.totals(True)["per_step"], [[4, 0, 21161, 263, 21161]])
        self.assertEqual(self.totals(False)["per_step"], [[4, 0, 21161, 263]])  # 五分鐘的格式一個字不變

    def test_daily_and_monthly_books_match_the_real_price(self):
        usage = line_usage.dsh_usage(self.totals(True))
        self.assertAlmostEqual(line_spend.call_usd(None, "claude-haiku-5-5", usage), REAL, places=12)
        with tempfile.TemporaryDirectory(prefix="hourcache-") as tmp:
            ctx = LC.LineContext(Path(tmp) / "t.sqlite3") if hasattr(LC, "LineContext") else None
            if ctx is None:
                self.skipTest("LineContext renamed")
            try:
                now = time.time()
                ctx.record_usage("claude-haiku-5-5", usage, now, purpose="dsh", task="dsh")
                got = line_spend.month_spend(ctx.db, now, include_eval=False)["accounts"]["claude"]["usd"]
                self.assertAlmostEqual(got, round(REAL, 6), places=6)
            finally:
                ctx.db.close()

    def test_five_minute_and_old_rows_unchanged(self):
        five = (4 * 0.10 + 21161 * 0.10 * 1.25 + 263 * 0.50) / 1e6
        self.assertAlmostEqual(line_spend.call_usd(None, "claude-haiku-5-5", line_usage.dsh_usage(self.totals(False))), five, places=12)
        self.assertAlmostEqual(line_spend.row_usd(HAIKU, 21165, 0, 263, 21161, "[[21165,0,21161,263]]"), five, places=12)
        self.assertAlmostEqual(line_spend.row_usd(HAIKU, 21165, 0, 263, 21161), five, places=12)

    def test_long_input_multiplies_hour_writes_too(self):
        usd = line_spend.builtin_step_usd(HAIKU, [120000, 0, 120000, 0, 120000])
        self.assertAlmostEqual(usd, 5 * 120000 * 0.10 * 2 / 1e6, places=12)

    def test_only_anthropic_profiles_with_long_retention(self):
        base = dsh_service.ProfileSpec(name="main")
        self.assertFalse(dsh_service.hour_cache(base))
        self.assertTrue(dsh_service.hour_cache(replace(base, provider_extra={"cacheRetention": "long"})))
        self.assertFalse(dsh_service.hour_cache(replace(base, api="openai-completions", provider_extra={"cacheRetention": "long"})))


if __name__ == "__main__":
    unittest.main()

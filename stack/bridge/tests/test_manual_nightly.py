"""手動「現在跑一次夜間整理」。

- force：不管今天跑過沒、時間到了沒（凌晨 3 點、下午），也不管上次失敗多久，照樣跑；LLM 步驟不被補跑時段擋。
- 正在跑時不重開一份。
- 跑完照寫 nightly_day，凌晨那次就不再重跑。
- 觸發：面板 op nightly_now 記 meta；或 archive 資料夾放 nightly_now.flag。拿到就清掉，只跑一次。
- line_care.daily：凌晨 4 點前有手動要求也會跑；沒有要求時行為不變。
- 兩個面板都有按鈕和動作路由。
只用假資料，資料庫放系統暫存區。"""
import asyncio
import os
import sys
import time
import types
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import line_care  # noqa: E402
import line_context as LC  # noqa: E402
import line_web_panel  # noqa: E402
from test_memfix_k1 import Base, FakeLLM, numbers  # noqa: E402

EARLY = time.mktime((2026, 11, 18, 3, 5, 0, 0, 0, -1))       # 凌晨 03:05：還沒到 04:30
AFTERNOON = time.mktime((2026, 11, 18, 14, 0, 0, 0, 0, -1))


class ForceTests(Base):
    def test_not_due_without_force(self):
        self.add_week()
        web = FakeLLM()
        self.assertIsNone(self.nightly(web, EARLY))
        self.assertEqual(web.llm, [])

    def test_force_runs_before_night_at_with_llm_steps(self):
        self.add_week()
        web = FakeLLM()
        with numbers(night_tokens=150000, night_llm_calls=30, k_window_end=10):
            report = self.nightly(web, EARLY, force=True)
        self.assertEqual(web.llm, ["contradict", "rate"])
        self.assertEqual(report["night_budget"]["window"], "open")
        self.assertEqual(self.ctx._meta("nightly_day"), "2026-11-18")
        # 凌晨那次（同一天）不再重跑
        self.assertIsNone(asyncio.run(self.ctx.nightly(web, EARLY + 6000)))

    def test_force_afternoon_ignores_done_today_and_retry(self):
        self.add_week()
        self.ctx._set_meta("nightly_day", "2026-11-18")
        self.ctx._set_meta("nightly_try", str(AFTERNOON - 10))
        web = FakeLLM()
        with numbers(night_tokens=150000, night_llm_calls=30, k_window_end=10):
            report = asyncio.run(self.ctx.nightly(web, AFTERNOON, force=True))
        self.assertIsInstance(report, dict)
        self.assertIn("contradict", web.llm)

    def test_force_still_respects_budget(self):
        self.add_week()
        web = FakeLLM()
        with numbers(night_tokens=150000, night_llm_calls=1, k_window_end=10):
            report = self.nightly(web, EARLY, force=True)
        self.assertEqual(web.llm, ["contradict"])  # 額度只夠一次；週記是她自己寫的，不在這裡
        self.assertEqual(report["rated"], "skipped:budget")

    def test_busy_not_restarted(self):
        self.ctx._nightly_busy = True
        self.assertIsNone(asyncio.run(self.ctx.nightly(FakeLLM(), EARLY, force=True)))


class TriggerTests(Base):
    def test_meta_request_taken_once(self):
        self.assertFalse(self.ctx.take_manual_nightly())
        self.ctx.ask_manual_nightly()
        self.assertTrue(self.ctx.take_manual_nightly())
        self.assertFalse(self.ctx.take_manual_nightly())

    def test_flag_file_taken_once_and_removed(self):
        flag = os.path.join(self.ctx.folder, LC.MANUAL_FLAG)
        Path(flag).write_text("", encoding="utf-8")
        self.assertTrue(self.ctx.take_manual_nightly())
        self.assertFalse(os.path.exists(flag))
        self.assertFalse(self.ctx.take_manual_nightly())

    def test_panel_op_sets_request(self):
        webui = types.SimpleNamespace(context=self.ctx)
        msg = asyncio.run(line_web_panel.act(None, webui, "u1", {"op": "nightly_now", "value": 1}, {}))
        self.assertIn("夜間整理", msg)
        self.assertTrue(self.ctx.take_manual_nightly())

    def test_panel_op_without_context(self):
        webui = types.SimpleNamespace(context=None)
        msg = asyncio.run(line_web_panel.act(None, webui, "u1", {"op": "nightly_now", "value": 1}, {}))
        self.assertIn("還沒準備好", msg)


class FakeCtx:
    def __init__(self, asked):
        self.asked = asked
        self.calls = []

    def take_manual_nightly(self):
        asked, self.asked = self.asked, False
        return asked

    async def nightly(self, webui, force=False):
        self.calls.append(force)


class CareDailyTests(unittest.TestCase):
    def run_daily(self, ctx, hour):
        care = line_care.Care.__new__(line_care.Care)
        care.s = types.SimpleNamespace(webui=types.SimpleNamespace(context=ctx, standby=None))
        care.db = None
        import datetime
        now = datetime.datetime(2026, 11, 18, hour, 5)
        import line_memory_backup
        orig = line_memory_backup.daily

        async def nobackup(*a, **k):
            return None
        line_memory_backup.daily = nobackup
        try:
            asyncio.run(care.daily(None, now))
        finally:
            line_memory_backup.daily = orig

    def test_before_4am_without_request_not_called(self):
        ctx = FakeCtx(False)
        self.run_daily(ctx, 3)
        self.assertEqual(ctx.calls, [])

    def test_before_4am_with_request_forced(self):
        ctx = FakeCtx(True)
        self.run_daily(ctx, 3)
        self.assertEqual(ctx.calls, [True])

    def test_after_4am_normal_call_unchanged(self):
        ctx = FakeCtx(False)
        self.run_daily(ctx, 5)
        self.assertEqual(ctx.calls, [False])


class PanelTests(unittest.TestCase):
    def test_the_panel_has_button(self):
        name = "line_control_page.py"
        text = (BRIDGE / name).read_text(encoding="utf-8")
        self.assertIn("nightly_now", text, name)
        self.assertIn("現在跑一次夜間整理", text, name)


if __name__ == "__main__":
    unittest.main()

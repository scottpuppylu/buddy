"""每晚 LLM 次數／token 上限、補跑時段、maybe_consolidate 退場。

這裡驗的是：
- 累計超過 night_tokens 後，矛盾掃描和補重要度不再呼叫，記 skipped:budget；nightly_day 照寫。
- 次數上限擋到一半的矛盾掃描，游標存在擋下的那組，下一晚接著掃。
- 不在補跑時段（05:30～k_window_end）時 LLM 步驟一次都不叫，確定性步驟照跑，nightly_day 照寫。
- maybe_consolidate 一呼叫就丟錯，程式裡也沒有呼叫點。
所有 scope 共用一份。
只用假資料，資料庫放系統暫存區。"""
import asyncio
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_memcheck  # noqa: E402
import line_nightly as N  # noqa: E402
import line_usage  # noqa: E402

DAY = 86400
NOW = time.mktime((2026, 11, 18, 5, 40, 0, 0, 0, -1))        # 週三 05:40：在補跑時段內
AFTERNOON = time.mktime((2026, 11, 18, 14, 0, 0, 0, 0, -1))  # 週三 14:00：白天重啟 bridge


def memory(mid, content, days_ago=5):
    at = int(NOW) - days_ago * DAY
    return {"id": mid, "content": content, "path": "line/preferences", "type": "context",
            "created_at": at, "updated_at": at}


MEMS = [memory("a", "喜歡爬山"), memory("b", "住在台中"), memory("c", "養了一隻貓"), memory("d", "不吃香菜")]


class FakeLLM:
    """Open WebUI 假身：記憶清單照給，模型呼叫照系統提示詞回 JSON、帶固定的 usage，並記下每次叫了什麼。"""
    model = "deepseek-flash"

    def __init__(self, memories=MEMS, usage=None):
        self.memories = [dict(m) for m in memories]
        self.usage = usage if usage is not None else {"prompt_tokens": 100, "completion_tokens": 20}
        self.llm = []

    async def call(self, method, path, json=None, **kwargs):  # noqa: A002  # 跟 webui.call 一樣的參數名
        if method == "GET" and path.startswith("/api/v1/memories"):
            return [dict(m) for m in self.memories]
        if method == "GET":
            return []
        if path != "/api/chat/completions":
            return {}
        system = json["messages"][0]["content"]
        if system.startswith(N.CONTRADICT_PROMPT[:10]):
            kind, content = "contradict", '{"pairs":[]}'
        elif system.startswith(LC.RATE_PROMPT[:10]):
            kind, content = "rate", '{"scores":[]}'
        else:
            kind, content = "other", "{}"
        self.llm.append(kind)
        return {"choices": [{"message": {"content": content}}], "usage": dict(self.usage)}


def numbers(**values):
    return mock.patch.dict(line_memcheck._numbers, values)


class Base(unittest.TestCase):
    def setUp(self):
        # alias_suggest 預設改開會多一次 LLM；這組測預算計數，明確關掉
        import line_memreuse
        patcher = mock.patch.dict(line_memreuse._on, {"alias_suggest": False})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def add_day(self, day_ago=1, n=2):
        start = LC._day_start(NOW) - day_ago * DAY + 12 * 3600
        with self.ctx.db:
            for i in range(n):
                self.ctx.db.execute("INSERT INTO archive VALUES (?, ?, 'user', ?, ?)",
                                    (f"m{day_ago}-{i}", "c1", f"今天去爬山第 {i} 段", int(start + i * 60)))

    def add_week(self):
        """上週有日記；夜間不再代寫日記和週記。"""
        with self.ctx.db:
            self.ctx.db.execute("INSERT OR REPLACE INTO diary (day, text, ts) VALUES (?, '上週去爬山', 0)",
                                (N.last_week(NOW)[1],))

    def nightly(self, web, now=NOW, **kw):
        self.ctx._set_meta("nightly_day", "")
        self.ctx._set_meta("nightly_try", "0")
        return asyncio.run(self.ctx.nightly(web, now, **kw))


class TokenBudgetTests(Base):
    def test_tokens_over_limit_stop_contradictions_but_day_written(self):
        """矛盾掃描一次就用掉 16 萬 tokens（超過預設 15 萬）：後面都不叫，補重要度記 skipped:budget。"""
        self.add_week()
        web = FakeLLM(usage={"prompt_tokens": 140000, "completion_tokens": 20000})
        with numbers(night_tokens=150000, night_llm_calls=30):
            report = self.nightly(web)
        self.assertEqual(web.llm, ["contradict"])  # 只叫了一次模型
        self.assertEqual(report["rated"], "skipped:budget")
        self.assertIn("rated", report["night_budget"]["skipped"])
        self.assertEqual(report["night_budget"]["tokens"], 160000)
        self.assertEqual(report["night_budget"]["calls"], 1)
        self.assertFalse(any(isinstance(v, str) and v.startswith("failed:") for v in report.values()))
        self.assertEqual(self.ctx._meta("nightly_day"), "2026-11-18")  # 跳過不擋「今天做過了」
        self.assertIsInstance(report["review_added"], int)  # 規則層體檢（0 次 LLM）照跑

    def test_under_limit_everything_runs(self):
        self.add_week()
        web = FakeLLM()
        with numbers(night_tokens=150000, night_llm_calls=30):
            report = self.nightly(web)
        self.assertEqual(web.llm, ["contradict", "rate"])
        self.assertEqual(report["night_budget"]["skipped"], {})
        self.assertEqual(report["night_budget"]["calls"], 2)

    def test_estimates_tokens_when_usage_missing(self):
        """回應沒有 usage 時用字數估，不會當成 0 tokens 一直叫下去。
        送出前先算「已用＋這次預估」，上限 50 時連第一次都不送（以前會先送一次、送完才擋，
        會超過上限）。所以這裡分兩段：上限夠大時每次都用字數記帳；上限 50 時一次都不叫。"""
        self.add_week()
        web = FakeLLM(usage={})
        with numbers(night_tokens=150000, night_llm_calls=30):
            report = self.nightly(web)
        self.assertEqual(web.llm, ["contradict", "rate"])
        self.assertEqual(report["night_budget"]["estimated"], 2)
        self.assertGreater(report["night_budget"]["tokens"], 0)
        self.add_day(0)  # 隔天的「昨天」
        web = FakeLLM(usage={})
        with numbers(night_tokens=50, night_llm_calls=30):
            report = self.nightly(web, now=NOW + DAY)
        self.assertEqual(web.llm, [])
        self.assertEqual(report["night_budget"]["skipped"].get("contradictions"), "budget")
        self.assertLessEqual(report["night_budget"]["tokens"], 50)


class ProjectedBudgetTests(unittest.TestCase):
    """曾經超過上限：已用 148,999（上限 150,000）時 check() 只看
    「已用 < 上限」就放行補重要度（rate），這次 13,562 tokens 送完才記帳。現在送出前先估這次會用多少，
    已用＋預估超過上限就不送、記 skipped:budget。"""

    @staticmethod
    def body(chars, max_tokens):
        return {"model": "claude-haiku-5-5", "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": "評分"}, {"role": "user", "content": "記" * chars}]}

    def test_estimate_call_counts_wide_chars_ascii_and_output(self):
        self.assertEqual(line_usage.estimate_call(None), 0)
        body = {"max_tokens": 2000, "messages": [{"content": "陶藝ab"}, {"content": "abcd"}, "壞掉的訊息"]}
        self.assertEqual(line_usage.estimate_call(body), 2 + 2 + 2000)  # 兩個中文字＋6 個英文字÷3＋輸出上限
        self.assertEqual(line_usage.estimate_call({"messages": [{"content": "x"}]}), 1 + line_usage.OUTPUT_GUESS)

    def test_replay_1210_last_call_not_sent(self):
        sent = []

        class Web:
            async def call(self, method, path, **kwargs):
                sent.append(kwargs.get("json"))
                return {"choices": [{"message": {"content": "{}"}}],
                        "usage": {"prompt_tokens": 11562, "completion_tokens": 2000}}

        web = line_usage.metered(Web())
        with line_usage.night_budget(30, 150000, window_open=True, label="line") as meter:
            meter.calls, meter.tokens = 10, 148999
            with line_usage.night_step("rated"), self.assertRaises(line_usage.NightSkip) as caught:
                asyncio.run(web.call("POST", line_usage.LLM_PATH, json=self.body(9000, 2000)))
            self.assertEqual(caught.exception.reason, "budget")
            self.assertEqual(sent, [])  # 沒送出
            self.assertEqual((meter.calls, meter.tokens), (10, 148999))
            self.assertEqual(meter.skipped.get("rated"), "budget")

    def test_call_that_fits_is_sent_and_total_stays_under_limit(self):
        sent = []

        class Web:
            async def call(self, method, path, **kwargs):
                sent.append(1)
                return {"choices": [{"message": {"content": "{}"}}],
                        "usage": {"prompt_tokens": 300, "completion_tokens": 200}}

        web = line_usage.metered(Web())
        with line_usage.night_budget(30, 150000, window_open=True, label="line") as meter:
            meter.tokens = 140000
            asyncio.run(web.call("POST", line_usage.LLM_PATH, json=self.body(500, 1000)))
            self.assertEqual(sent, [1])
            self.assertEqual(meter.tokens, 140500)
            self.assertLessEqual(meter.tokens, meter.limit_tokens)
            self.assertIsNone(line_usage.blocked(None))
            self.assertEqual(line_usage.blocked(None, 9501), "budget")
            self.assertIsNone(line_usage.blocked(None, 9500))  # 剛好到上限可以


class CallBudgetTests(Base):
    def test_call_limit_cuts_contradictions_and_cursor_resumes(self):
        """一晚只准叫 3 次：矛盾掃描 6 組只掃 3 組，游標停在第 3 組，下一晚從那裡接著掃。"""
        with numbers(night_llm_calls=3, night_tokens=150000, contradict_batch=2, contradict_calls=10):
            report = self.nightly(FakeLLM())
            self.assertEqual(report["night_budget"]["calls"], 3)
            # 掃到一半停下記實際進度，不再寫成 skipped（一組都沒掃才是 skipped）
            progress = report["contradictions"]
            self.assertEqual((progress["pairs_done"], progress["pairs_total"], progress["next_cursor"]), (3, 6, 3))
            self.assertEqual(self.ctx._meta("nightly_day"), "2026-11-18")
            self.assertEqual(N._contradict_cursor(self.ctx.db), 3)
            web = FakeLLM()
            asyncio.run(N.run(self.ctx, web, NOW + DAY))
        self.assertEqual(web.llm, ["contradict"] * 3)
        self.assertEqual(N._contradict_cursor(self.ctx.db), 0)  # 6 組在兩晚輪完一圈

    def test_zero_calls_means_no_llm_at_all(self):
        self.add_week()
        web = FakeLLM()
        with numbers(night_llm_calls=0):
            report = self.nightly(web)
        self.assertEqual(web.llm, [])
        self.assertEqual(report["contradictions"], "skipped:budget")
        self.assertEqual(self.ctx._meta("nightly_day"), "2026-11-18")


class WindowTests(Base):
    def test_daytime_restart_runs_only_deterministic_steps(self):
        self.addCleanup(setattr, LC, "CORE_MODE", LC.CORE_MODE)  # 預設改 layered 後，這題測的是 all 模式專屬行為
        LC.CORE_MODE = "all"
        self.add_week()
        web = FakeLLM()
        self.ctx.db.execute("INSERT INTO nightly_runs VALUES ('2026-11-18', 0, '{}')")  # 清晨跑過了：白天只是重啟
        with numbers(k_window_end=10, night_llm_calls=30, night_tokens=150000):
            report = self.nightly(web, now=AFTERNOON)
        self.assertEqual(web.llm, [])  # 一次模型都沒叫
        self.assertEqual(report["contradictions"], "skipped:window")
        self.assertEqual(report["rated"], "skipped:window")
        self.assertIsInstance(report["core_version"], int)  # 核心區版本（規則版，0 次 LLM）照存
        self.assertIsInstance(report["trash_purged"], int)
        self.assertEqual(report["night_budget"]["window"], "closed")
        self.assertEqual(self.ctx._meta("nightly_day"), "2026-11-18")  # 等下一晚，不在白天一口氣補
        self.assertEqual(self.ctx.db.execute("SELECT COUNT(*) FROM diary_week").fetchone()[0], 0)

    def test_window_bounds(self):
        with numbers(k_window_end=10):
            self.assertTrue(N.window_open(NOW))
            self.assertTrue(N.window_open(time.mktime((2026, 11, 18, 9, 59, 0, 0, 0, -1))))
            self.assertFalse(N.window_open(time.mktime((2026, 11, 18, 10, 0, 0, 0, 0, -1))))
            self.assertFalse(N.window_open(time.mktime((2026, 11, 18, 4, 0, 0, 0, 0, -1))))
        with numbers(k_window_end=24):
            self.assertTrue(N.window_open(time.mktime((2026, 11, 18, 23, 30, 0, 0, 0, -1))))

    def test_daytime_chat_calls_are_not_metered(self):
        """白天聊天、記憶整理不掛夜間上限：沒有 NightBudget 時 check 什麼都不做。"""
        self.assertIsNone(line_usage.night())
        line_usage.check()
        line_usage.charge({"prompt_tokens": 10 ** 9})
        self.assertIsNone(line_usage.night())


class ConsolidateRetiredTests(unittest.TestCase):
    def test_maybe_consolidate_raises(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ctx = LC.LineContext(os.path.join(tmp.name, "archive.sqlite3"))
        self.addCleanup(ctx.db.close)
        with self.assertRaises(RuntimeError):
            asyncio.run(ctx.maybe_consolidate(FakeLLM(), "deepseek-flash"))

    def test_no_call_sites(self):
        call = re.compile(r"maybe_consolidate\s*\(")
        hits = []
        for path in BRIDGE.glob("*.py"):
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if call.search(line) and "def maybe_consolidate" not in line:
                    hits.append(f"{path.name}:{n}")
        self.assertEqual(hits, [])


class PanelTests(Base):
    def test_numbers_in_both_panels_and_last_night_shown(self):
        for name in ("night_llm_calls", "night_tokens", "k_window_end"):
            self.assertIn(name, line_memcheck.NUMBERS)
        self.assertEqual(line_memcheck.NUMBERS["night_llm_calls"][1], 30)
        self.assertEqual(line_memcheck.NUMBERS["night_tokens"][1], 150000)
        self.assertEqual(line_memcheck.NUMBERS["k_window_end"][1], 10)
        self.add_week()
        with numbers(night_llm_calls=1, night_tokens=150000):
            self.nightly(FakeLLM())
        view = N.panel_state(self.ctx)["budget"]
        self.assertEqual(view["calls"], 1)
        self.assertEqual(view["limit_calls"], 1)
        self.assertIn("補重要度（超過上限）", view["skipped"])
        import line_control_page
        self.assertIn("N.budget", line_control_page.PAGE)
        self.assertIn("上一晚叫模型", line_control_page.PAGE)


if __name__ == "__main__":
    unittest.main()

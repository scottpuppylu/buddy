"""

只調她自己的生活額度。聊天、提醒、他傳連結叫她看都不受影響；月初 5 天不推估；他本來就設更低的不動。
"""
import asyncio
import datetime
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))

import line_ownlife as OL  # noqa: E402
import line_spend  # noqa: E402
import settings_doc  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
from test_integ_i1a_idle import FakeHost, Sched  # noqa: E402

OWNER = "U-owner"
MODEL = "claude-haiku-5-5"


def day(n, hour=12):
    return datetime.datetime(2026, 12, n, hour)


class Base(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for init in (xl_idle.init, OL.init, xl_mind.init):
            init(self.db)
        for key, value in (("day_cap", "2.0"), ("day_min", "1.0"), ("month_slow", "70")):
            OL.line_inner.set_setting(self.db, OWNER, OL.PREFIX + key, value, source="test", session="test", reason="test")
        self.db.execute("CREATE TABLE usage (ts INTEGER, model TEXT, purpose TEXT, prompt INTEGER, cached INTEGER, "
                        "completion INTEGER, cache_write INTEGER, task TEXT, steps TEXT)")

    def spend(self, usd, purpose="chat", at=None):
        """這個月到目前花了 usd（Haiku 輸出價 US$0.50／百萬）。"""
        self.db.execute("INSERT INTO usage VALUES (?, ?, ?, 0, 0, ?, 0, '', '')",
                        (int((at or day(1)).timestamp()), MODEL, purpose, int(usd * 2_000_000)))
        self.db.commit()

    def cap(self, now):
        return OL.life_cap(self.db, OWNER, self.db, now)


class Projection(Base):
    def test_spent_over_days_gone_times_days_in_month(self):
        self.spend(30)
        self.assertAlmostEqual(line_spend.month_projection(self.db, day(11, 0)), 30 / 10 * 31, places=2)

    def test_first_five_days_are_not_projected(self):
        self.spend(60)
        for n in (1, 3, 5):
            self.assertIsNone(line_spend.month_projection(self.db, day(n, 23)))
        self.assertIsNotNone(line_spend.month_projection(self.db, day(6)))

    def test_no_ledger_is_no_projection(self):
        self.assertIsNone(line_spend.month_projection(None, day(20)))


class LifeCap(Base):
    def test_lowered_only_when_the_month_runs_high(self):
        self.spend(20)
        self.assertEqual(self.cap(day(11, 0)), (2.0, None))  # 約 62
        self.spend(5)
        cap, projected = self.cap(day(11, 0))  # 約 77
        self.assertEqual(cap, 1.0)
        self.assertAlmostEqual(projected, 77.5, places=1)

    def test_goes_back_by_itself(self):
        self.spend(25)
        self.assertEqual(self.cap(day(11, 0))[0], 1.0)
        self.assertEqual(self.cap(day(20, 0))[0], 2.0)

    def test_not_lowered_when_it_should_not_be(self):
        self.spend(40)
        self.assertEqual(self.cap(day(5, 23)), (2.0, None))  # 月初 5 天
        for lower in ("0", "0.5", "0.8", "1.0"):  # 他自己設更低或一樣
            OL.panel_act(self.db, OWNER, "ownlife_day_cap", lower)
            self.assertEqual(self.cap(day(11)), (float(lower), None))
        OL.panel_act(self.db, OWNER, "ownlife_day_cap", "3.0")
        self.assertEqual(self.cap(day(11))[0], 1.0)
        OL.panel_act(self.db, OWNER, "ownlife_month_slow", "none")  # 他關掉
        self.assertEqual(self.cap(day(11)), (3.0, None))

    def test_eval_spend_is_not_hers(self):
        self.spend(60, purpose="eval")
        self.assertEqual(self.cap(day(11)), (2.0, None))

    def test_unreadable_ledger_leaves_it_alone(self):
        with mock.patch.object(line_spend, "month_spend", side_effect=sqlite3.OperationalError("x")):
            self.assertEqual(self.cap(day(11)), (2.0, None))

    def test_chat_reminders_and_his_links_are_untouched(self):
        self.spend(40)
        now = day(11)
        line_spend.panel_act(self.db, "cap_claude", "80", now)
        self.assertTrue(line_spend.turn_gate(self.db, MODEL, 0.1, now)[0])  # 聊天、他叫她做的事：只看月上限
        self.assertFalse(line_spend.stopped(self.db, MODEL, now))
        self.assertEqual(OL.cap_of(self.db, OWNER), 2.0)  # 他傳連結叫她看：照他設的額度
        for text in ("我妹妹今年高中畢業旅行去哪好", "提醒我八點餵貓", "你以前小時候的日記呢"):
            with self.subTest(text=text):
                self.assertEqual(line_spend.turn_gate(self.db, MODEL, len(text) / 1e6, now), (True, "pass", ""))
        self.assertEqual(self.db.execute("SELECT count(*) FROM xl_block_log").fetchone()[0], 0)

    def test_setting_is_on_the_page_and_explained(self):
        self.assertEqual(OL.CHOICES["month_slow"][1], "none")
        self.assertIn("ownlife_month_slow", settings_doc.page_js())


class TellHim(Base):
    def wake(self, now, spent=0.2):
        host = FakeHost()
        with mock.patch.object(xl_idle, "asleep", lambda *a, **k: False), \
                mock.patch.object(xl_idle, "gaming", lambda: False), \
                mock.patch.object(xl_idle, "model_known", lambda *a: True), \
                mock.patch.object(line_spend, "day_spent", lambda *a, **k: {"total": spent}):
            import line_idle  # noqa: PLC0415
            xl_idle.state_set(self.db, "next_at", 1.0)
            out = asyncio.run(line_idle.run_once(Sched(self.db, host=host), now))
        return out, host

    def told(self, now, **kw):
        """這次醒來的事實裡，關於額度降下來的那一行。"""
        host = self.wake(now, **kw)[1]
        return [x for c in host.calls for x in str(c.get("facts")).splitlines() if "大約會到" in x]

    def test_one_record_and_she_is_told_once(self):
        """以前往她的心事放一件「跟他說」；現在是醒來的一行事實，要不要說由她。"""
        self.spend(40)
        lines = [x for hour in (12, 14, 16) for x in self.told(day(11, hour))]
        self.assertEqual(self.db.execute("SELECT rule, mode FROM xl_block_log").fetchall(), [("MONTH_SLOW", "lower")])
        self.assertEqual(len(lines), 1)
        self.assertIn("US$1.0", lines[0])
        self.assertEqual(xl_mind.active(self.db, OWNER, limit=99), [])
        self.assertEqual(self.told(day(12)), [])

    def test_next_month_is_a_new_one(self):
        self.spend(40)
        self.assertEqual(len(self.told(day(11))), 1)
        self.db.execute("INSERT INTO usage VALUES (?, ?, 'chat', 0, 0, 80000000, 0, '', '')",
                        (int(datetime.datetime(2027, 1, 2).timestamp()), MODEL))
        self.assertEqual(len(self.told(datetime.datetime(2027, 1, 11, 12))), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM xl_block_log WHERE rule='MONTH_SLOW'").fetchone()[0], 2)

    def test_lowered_amount_is_what_she_is_told_when_it_is_over(self):  # 每天的額度只提醒、不擋
        self.spend(40)
        out, host = self.wake(day(11), spent=1.2)
        self.assertTrue(out.startswith("woke"), out)
        self.assertRegex(host.calls[0]["facts"], r"一天 US\$1\.\d+ 用完了")  # 調低後的數字，不是原本的 2.00
        out, host = self.wake(day(12), spent=0.4)
        self.assertTrue(out.startswith("woke"), out)
        self.assertNotIn("還有 US$", str(host.calls))  # 花費不塞進每次醒來，她想看用 my_log 的 life
        life = xl_idle.more_facts(self.db, OWNER, day(12).timestamp())
        self.assertIn("還有 US$0.60", life)
        self.assertIn("本來 US$2.00", life)

    def test_ordinary_month_says_nothing(self):
        self.spend(10)
        self.assertEqual(self.told(day(11)), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM xl_block_log").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

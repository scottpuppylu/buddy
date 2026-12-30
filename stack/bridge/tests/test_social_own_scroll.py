"""login_runs 是排程的底標，她自己去滑（scroll）是另外的；文章影片沒有任何程式路徑自動讀。0 次模型、0 次連網。"""
import asyncio
import datetime
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))

import line_idle
import line_ownlife
import mylog_mcp
import social_feed as SF
import xl_idle
import xl_mind

OWNER = "o"
DAY = datetime.date(2026, 12, 18)
MIN = datetime.timedelta(minutes=1)


def at(hour, minute=0):
    return datetime.datetime.combine(DAY, datetime.time(hour, minute))


def cfg(runs=6):
    return {"on": True, "platforms": ("ig", "threads"), "search": False, "runs": runs, "posts": {"ig": 50, "threads": 100},
            "start": 10, "end": 23}


class Base(unittest.TestCase):
    RUNS = 6

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for mod in (xl_idle, xl_mind, line_ownlife, SF):
            mod.init(self.db)
        self.game = False
        self.on = True
        for p in (mock.patch.object(SF, "settings", lambda *_a: {**cfg(self.RUNS), "on": self.on}),
                  mock.patch.object(SF, "ENABLED", True),
                  mock.patch.object(SF, "gaming", lambda: self.game),
                  mock.patch.object(SF, "report_status", lambda *_a: None),
                  mock.patch.object(SF, "take_lock", lambda _k: self.free),
                  mock.patch.object(SF, "drop_lock", lambda: None),
                  mock.patch.object(line_ownlife, "is_on", lambda _d, _o, k: self.on if k == "src_social_login" else True),
                  mock.patch("line_deliver.standby_on", lambda *_a: False),
                  mock.patch.object(xl_idle, "gaming", lambda: self.game)):
            p.start()
            self.addCleanup(p.stop)
        self.free = True
        self.opened = []
        self.state = "ok"
        self.addCleanup(SF.stop)
        self.sched = types.SimpleNamespace(db=self.db, webui=object(), care=types.SimpleNamespace(owner=lambda: OWNER))

    def scrolled(self, start, minutes=10, who="sched", state="ok"):
        SF.record(self.db, start, {"state": state, "posts": [], "counts": {"ig": 50, "threads": 100}},
                  who=who, ended=start + minutes * MIN)

    def asks(self, when):
        xl_idle.queue_act(self.db, "social", {"why": ""}, now=when.timestamp())

    def acts(self, when):
        """bridge 那一輪：做她排著的動作。browse 換成假的。"""
        async def browse(*_a, **_k):
            self.opened.append(when)
            return {"state": self.state, "reason": "", "posts": [], "blocked": [], "counts": {"ig": 1, "threads": 1}}

        async def go():
            return await line_idle.do_acts(self.sched, self.db, OWNER, when)
        with mock.patch.object(SF, "browse", browse):
            return asyncio.run(go())

    def rows(self, cols="who, state"):
        return self.db.execute(f"SELECT {cols} FROM social_feed_runs ORDER BY id").fetchall()


class HerOwnScrollTest(Base):
    """她自己滑：跟排程的次數、時段、間隔都沒關係。"""

    def test_her_scrolls_do_not_use_up_the_schedule(self):
        for when in (at(11), at(12)):
            self.scrolled(when, who="her")
        self.assertEqual(SF.runs_today(self.db, at(13)), 0)
        self.assertEqual(SF.scrolled_today(self.db, at(13)), {"sched": 0, "her": 2})

    def test_schedule_is_full_even_if_she_scrolls_all_day(self):
        done, hers, now = 0, 0, at(0, 5)
        while now.date() == DAY:
            if SF.pace(self.db, cfg(6), now)["ok"]:
                self.scrolled(now)
                done += 1
            elif hers < 8 and now.hour >= 9 and now.minute == 0:
                self.scrolled(now, who="her")
                hers += 1
            now += 5 * MIN
        self.assertEqual((done, hers), (6, 8))

    def test_she_can_go_right_after_any_scroll(self):
        self.scrolled(at(14), minutes=18)
        self.scrolled(at(14, 18), minutes=1, who="her")
        self.assertIn("現在可以滑", "".join(xl_idle.social_now(self.db, OWNER, at(14, 19).timestamp())["lines"]))

    def test_an_old_queued_scroll_does_not_open_anything(self):
        self.asks(at(14))
        self.assertEqual(self.acts(at(14)), [("social", "done")])
        self.assertEqual((self.opened, self.rows()), ([], []))


class ScheduleTest(Base):
    def test_fixed_count_choices(self):
        import line_inner  # noqa: PLC0415
        for value, want in (("0", "0"), ("10", "10"), ("12", "12"), ("13", "3")):  # 超出選項照舊回預設
            with mock.patch.object(line_inner, "setting", lambda _db, _o, _k, _d=None, v=value: v):
                self.assertEqual(line_ownlife.get(self.db, "o", "login_runs"), want)

    def test_gap_is_counted_from_the_end(self):
        slots = SF.slots(DAY, 10, 10, 23)
        near = slots[1] - 45 * MIN
        self.scrolled(near, minutes=20)                # 開始到現在 45 分，結束到現在 25 分
        self.assertFalse(SF.pace(self.db, cfg(10), slots[1])["ok"])
        self.assertTrue(SF.pace(self.db, cfg(10), slots[1] + 15 * MIN)["ok"])

    def test_schedule_waits_a_little_after_hers(self):
        slot = SF.slots(DAY, 3, 10, 23)[1]
        self.scrolled(slot - 15 * MIN, minutes=10, who="her")
        self.assertFalse(SF.pace(self.db, cfg(3), slot)["ok"])
        self.assertTrue(SF.pace(self.db, cfg(3), slot + 15 * MIN)["ok"])

    def test_after_a_restart_only_one_scroll_not_a_burst(self):
        """關機到晚上才開：錯過好幾個時段、她之前也排了一次。第一輪只滑一次，20 分鐘內不會再滑。"""
        now = at(21, 30)
        self.asks(now - 30 * MIN)

        async def browse(*_a, **_k):
            self.opened.append(now)
            return {"state": "ok", "reason": "", "posts": [], "blocked": [], "counts": {"ig": 1, "threads": 1}}

        async def tick():
            SF.kick(self.sched, now)
            if SF._TASK is not None:
                await SF._TASK
            await line_idle.do_acts(self.sched, self.db, OWNER, now)
        with mock.patch.object(SF, "browse", browse):
            for _ in range(4):
                asyncio.run(tick())
                now += 5 * MIN
        self.assertEqual(len(self.opened), 1)

    def test_restart_in_the_middle_of_a_scroll_does_not_scroll_again_right_away(self):
        async def browse(*_a, **_k):
            raise asyncio.CancelledError
        with mock.patch.object(SF, "browse", browse), self.assertRaises(asyncio.CancelledError):
            asyncio.run(SF.run_once(self.db, object(), OWNER, at(15)))
        self.assertEqual(self.rows("who, state"), [("sched", "running")])
        self.assertFalse(SF.pace(self.db, cfg(6), at(15, 5))["ok"])
        self.assertEqual(SF.stall_alert(self.db, ("ig",)), "")

    def test_schedule_does_not_start_while_she_is_scrolling(self):
        async def browse(*_a, **_k):
            self.opened.append(SF.kick(self.sched, at(22, 50)))
            return {"state": "ok", "reason": "", "posts": [], "blocked": [], "counts": {}}

        with mock.patch.object(SF, "browse", browse):
            asyncio.run(SF.run_once(self.db, object(), OWNER, at(22, 50), who="her"))
        self.assertEqual(self.opened, [None])

    def test_old_rows_are_the_schedule(self):
        old = sqlite3.connect(":memory:")
        old.execute("CREATE TABLE social_feed_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, at REAL NOT NULL, "
                    "state TEXT NOT NULL, reason TEXT, ig INTEGER NOT NULL DEFAULT 0, threads INTEGER NOT NULL DEFAULT 0, "
                    "blocked INTEGER NOT NULL DEFAULT 0, notes INTEGER NOT NULL DEFAULT 0, detail TEXT)")
        old.execute("INSERT INTO social_feed_runs (day, at, state) VALUES (?, ?, 'ok')", (DAY.isoformat(), at(14).timestamp()))
        self.assertEqual(SF.runs_today(old, at(15)), 1)
        self.assertEqual(old.execute("SELECT who, ended FROM social_feed_runs").fetchone(), ("sched", None))
        old.close()

    def test_alerts_watch_the_schedule(self):
        """她自己滑的當場就知道有沒有成；她滑成了幾次，也不能把排程一直壞的蓋掉。"""
        for n in range(3):
            self.scrolled(at(11 + n), state="error")
            self.scrolled(at(11 + n, 30), who="her")
        self.assertIn("連續 3 次沒滑成", SF.stall_alert(self.db, ("ig",)))


class SheKnowsTest(Base):
    def line(self, when):
        return "\n".join(xl_idle.social_now(self.db, OWNER, when.timestamp())["lines"])

    def test_counts_and_whether_she_can_scroll_now(self):
        self.scrolled(at(11))
        self.scrolled(at(13), who="her")
        self.scrolled(at(14), who="her", state="launch")   # 沒滑成的不算滑過
        text = self.line(at(15))
        self.assertIn("今天固定的滑了 1 次（一天 6 次）", text)
        self.assertIn("自己滑了 1 輪", text)
        self.assertIn("現在可以滑", text)
        self.scrolled(at(15), minutes=12, who="her")
        text = self.line(at(15, 20))
        self.assertIn("現在可以滑", text)
        for word in ("應該", "記得", "不要", "還能滑", "次數滑完", "先滑", "必須"):
            self.assertNotIn(word, text)

    def test_base_count_used_up_still_says_she_can(self):
        for hour in range(10, 16):
            self.scrolled(at(hour))
        self.assertIn("現在可以滑", self.line(at(17)))

    def test_stopped_is_a_fact(self):
        """滑過、後來關了：照實說停著。從來沒開過就不提。"""
        self.on = False
        self.assertEqual(xl_idle.social_now(self.db, OWNER, at(15).timestamp()), {"open": False, "lines": []})
        self.db.execute("INSERT INTO social_feed_runs (day, at, state, ig, threads, who) VALUES ('2026-12-28', 1, 'ok', 3, 0, 'her')")
        now = xl_idle.social_now(self.db, OWNER, at(15).timestamp())
        self.assertFalse(now["open"])
        self.assertIn("停著", "".join(now["lines"]))


class NoAutomaticReadingTest(Base):
    """文章／影片只有她自己想上網才看：醒來和排程不搜、不抓、不擺標題。"""

    def test_wake_reads_and_lists_nothing(self):
        calls = []

        class Host:
            async def wake(self, payload):
                if not payload["facts"].startswith(xl_idle.ASK_HEAD):  # 收尾問下次幾點的不算醒來
                    calls.append(payload["facts"])
                return {"ok": True, "tools_called": [], "text": ""}
        self.sched.idle_host = Host()
        boom = mock.Mock(side_effect=AssertionError("程式自己去找文章"))
        for on, hour in ((True, 15), (False, 16)):
            self.on = on
            xl_idle.state_set(self.db, "next_at", 1.0)
            with mock.patch("claude_search.find", boom), mock.patch("webread_mcp.fetch", boom, create=True), mock.patch.object(line_ownlife, "FETCH", boom), \
                    mock.patch.dict(os.environ, {"DSH_LINE_WEBREAD_VISITS": "no-such-file"}), \
                    mock.patch.object(line_idle, "_due_promises", lambda *_a: []), \
                    mock.patch.object(xl_idle, "spend_check", lambda *_a: (True, "")), \
                    mock.patch.object(line_idle, "_daily", lambda *_a: None), \
                    mock.patch.object(xl_idle, "asleep", lambda *_a: False):
                asyncio.run(line_idle.run_once(self.sched, at(hour)))
        boom.assert_not_called()
        self.assertEqual(len(calls), 2)
        for facts in calls:
            self.assertNotIn("還沒看的", facts)
            self.assertNotIn("想看別的", facts)

    def test_no_code_is_left_that_could(self):
        import xl_shelf  # noqa: PLC0415
        for mod, names in ((xl_shelf, ("find", "put", "due", "pick_topics", "lines", "unread")),
                           (line_ownlife, ("gather", "_search", "SEARCH", "read_round"))):
            for name in names:
                self.assertFalse(hasattr(mod, name), f"{mod.__name__}.{name}")
        for key in ("max_reads", "topup_reads", "topup_hour", "topics_per_day"):
            self.assertNotIn(key, line_ownlife.CHOICES)
        for path in BRIDGE.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for word in ("max_reads", "topup_reads", "補讀那輪"):
                self.assertNotIn(word, text, path.name)


if __name__ == "__main__":
    unittest.main()

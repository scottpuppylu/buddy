"""

- 慢的主動關心（心跳、TTS、生日祝福）、她的生活、早報不拖延到期的提醒；
- 同一個工作上一次還沒做完，下一輪不另開一份（coalesce）；太晚的早報跳過（misfire grace）；
- 關機取消（CancelledError）：提醒照舊改回未送、往外拋；重送用同一把 X-Line-Retry-Key（LINE 收過回 409，不重複）。

Run (in stack/bridge): python -X utf8 -m unittest tests.test_b3d_schedule -v
只用記憶體資料庫、假物件與 httpx.MockTransport；不連 LINE。
"""

import asyncio
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_care  # noqa: E402
import line_schedule  # noqa: E402
from tests import chat_stub  # noqa: E402
from test_robust import NOW, database, scheduler_run  # noqa: E402
from web_boost import TAIPEI  # noqa: E402


def add_reminder(db, text, due):
    with db:
        db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at) VALUES (?,?,?,?,?,?)",
                   ("line", "u1", text, due.timestamp(), "none", 0))


def old_morning_on():
    """固定早報打開（她的生活沒開時的舊早報）。"""
    return mock.patch.object(line_schedule, "_old_morning_ok", lambda db, sender: True)


async def settle():
    for _ in range(10):
        await asyncio.sleep(0)


class SlowJobsDoNotDelayRemindersTest(unittest.TestCase):
    def test_slow_care_does_not_hold_up_the_next_reminder(self):
        db = database()
        calls = {"care": 0}

        async def body(s):
            release = asyncio.Event()

            async def slow_care(now):  # 心跳／TTS 卡住
                calls["care"] += 1
                await release.wait()

            s.background = True  # 跟 run() 一樣放背景
            s.care.tick = slow_care
            await asyncio.wait_for(s.tick(NOW), 1)  # 慢工作還在跑，這一輪照樣結束
            add_reminder(db, "吃藥", datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI))
            await asyncio.wait_for(s.tick(NOW), 1)  # 第二輪：提醒準時送出
            busy = (s.lanes.busy("care"), dict(s.lanes.counts))
            release.set()
            await settle()
            return busy

        _, _, (care_busy, counts) = scheduler_run(db, body)
        (sent,) = chat_stub.waiting(db)
        self.assertIn("吃藥", sent)
        self.assertTrue(care_busy)
        self.assertEqual(calls, {"care": 1})  # coalesce：第二輪沒有再開一份
        self.assertEqual(counts["coalesced"], 1)

    def test_slow_morning_report_does_not_hold_up_reminders(self):
        db = database()
        with db:
            db.execute("INSERT INTO morning_reports VALUES ('line','u1',1,'09:30','台北','[]','2026-11-14')")
        built = []

        async def body(s):
            release = asyncio.Event()

            async def slow_build(webui, db_, record, now):
                built.append(record["sender"])
                await release.wait()
                return "早安報告"

            s.background = True
            s.care.tick = mock.AsyncMock()
            with mock.patch.object(line_schedule, "build_morning", slow_build), old_morning_on():
                await asyncio.wait_for(s.tick(NOW), 1)
                add_reminder(db, "倒垃圾", datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI))
                await asyncio.wait_for(s.tick(NOW), 1)
                first = chat_stub.waiting(db)
                release.set()
                await settle()
            return first

        _, _, first = scheduler_run(db, body)
        self.assertEqual(len(first), 1)  # 早報還在做，提醒先送到
        self.assertIn("倒垃圾", first[0])
        self.assertEqual(built, ["u1"])  # 第二輪沒有再做一份早報
        self.assertEqual(len(chat_stub.waiting(db)), 2)  # 早報做完也送出
        self.assertIn("早安報告", chat_stub.waiting(db)[1])

    def test_a_failing_background_job_is_logged_and_does_not_stop_ticks(self):
        db = database()

        async def body(s):
            s.background = True
            s.care.tick = mock.AsyncMock(side_effect=RuntimeError("boom"))
            with self.assertLogs("line_schedule", "WARNING") as logs:
                await s.tick(NOW)
                await settle()
            add_reminder(db, "繳費", datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI))
            await s.tick(NOW)
            await settle()
            return logs.output, s.care.tick.await_count

        _, _, (output, care_runs) = scheduler_run(db, body)
        self.assertTrue(any("schedule job care failed (RuntimeError)" in line for line in output))
        self.assertEqual(care_runs, 2)  # 上一次失敗結束了，下一輪照常再做
        self.assertEqual(len(chat_stub.waiting(db)), 1)


class MisfireGraceTest(unittest.TestCase):
    """抄 APScheduler misfire_grace_time：早報過了 MORNING_WINDOW（3 小時）就跳過今天，記 INFO。"""

    def run_morning(self, at, bg):
        db = database()
        with db:
            db.execute("INSERT INTO morning_reports VALUES ('line','u1',1,?,'台北','[]','2026-11-14')", (at,))
        build = mock.AsyncMock(return_value="早安")

        async def body(s):
            s.background = bg
            s.care.tick = mock.AsyncMock()
            with mock.patch.object(line_schedule, "build_morning", build), old_morning_on():
                with self.assertLogs("line_schedule", "INFO") as logs:
                    line_schedule.LOG.info("start")
                    await s.tick(NOW)
                    await settle()
            return logs.output

        _, _, output = scheduler_run(db, body)
        return chat_stub.waiting(db), output, build, line_schedule.morning_row(db, "line", "u1")["last_sent"]

    def test_too_late_is_skipped_with_an_info_line(self):
        for bg in (False, True):
            with self.subTest(background=bg):
                pushed, output, build, last = self.run_morning("06:30", bg)  # 10:00 已晚 3.5 小時
                self.assertEqual(pushed, [])
                build.assert_not_awaited()
                self.assertEqual(last, "2026-11-15")  # 今天算過了，不會一直重試
                self.assertTrue(any("misfired" in line for line in output))

    def test_within_grace_is_sent(self):  # 邊界反例：剛好在寬限內照送
        for at in ("07:00", "09:59"):
            for bg in (False, True):
                with self.subTest(at=at, background=bg):
                    pushed, output, build, last = self.run_morning(at, bg)
                    self.assertEqual(len(pushed), 1)
                    self.assertFalse(any("misfired" in line for line in output))


class CancelTest(unittest.TestCase):
    """關機取消時 CancelledError 往外拋；提醒改回未送（不漏），重送用同一把 key（App 收件匣不會多一則）。"""

    def test_cancel_rolls_back_and_raises_and_retry_key_is_stable(self):
        db = database()
        add_reminder(db, "第一則", datetime(2026, 11, 15, 9, 58, tzinfo=TAIPEI))
        add_reminder(db, "第二則", datetime(2026, 11, 15, 9, 59, tzinfo=TAIPEI))
        keys, state = [], {"cancel": True}

        async def body(s):
            real = s.route

            async def route(*args, **kwargs):
                keys.append(line_schedule.PUSH_KEY.get())
                if state["cancel"]:
                    raise asyncio.CancelledError()  # 關機剛好卡在送的途中
                return await real(*args, **kwargs)
            s.route, s.care.tick = route, mock.AsyncMock()
            with self.assertRaises(asyncio.CancelledError):
                await s.tick(NOW)
            self.assertEqual(db.execute("SELECT count(*) FROM reminders WHERE done=1").fetchone()[0], 0)  # 不漏
            state["cancel"] = False
            await s.tick(NOW)  # 重開機後再送
            return line_schedule.PUSH_KEY.get()

        _, _, leftover = scheduler_run(db, body)
        self.assertEqual(len(keys), 3)
        self.assertEqual(keys[0], keys[1])     # 同一則、同一次 → 同一把
        self.assertNotEqual(keys[1], keys[2])  # 反例：別的提醒不共用（不然會被當成重複）
        self.assertEqual(leftover, "")  # 固定 key 不會漏到別的主動訊息
        self.assertEqual(db.execute("SELECT count(*) FROM reminders WHERE done=1").fetchone()[0], 2)
        self.assertEqual(len(chat_stub.waiting(db)), 2)

    def test_background_lanes_are_cancelled_on_shutdown(self):
        db = database()

        async def body(s):
            started = asyncio.Event()

            async def forever(now):
                started.set()
                await asyncio.Event().wait()

            s.background = True
            s.care.tick = forever
            await s.tick(NOW)
            await asyncio.wait_for(started.wait(), 1)
            task = s.lanes.tasks["care"]
            s.lanes.stop()
            with self.assertRaises(asyncio.CancelledError):
                await task
            return task.cancelled()

        _, _, cancelled = scheduler_run(db, body)
        self.assertTrue(cancelled)  # Lanes.run 不吞 CancelledError

    def test_morning_cancel_rolls_back_and_raises(self):
        db = database()
        with db:
            db.execute("INSERT INTO morning_reports VALUES ('line','u1',1,'09:30','台北','[]','2026-11-14')")

        async def body(s):
            s.care.tick = mock.AsyncMock()
            with mock.patch.object(line_schedule, "build_morning", mock.AsyncMock(side_effect=asyncio.CancelledError())), old_morning_on():
                with self.assertRaises(asyncio.CancelledError):
                    await s.tick(NOW)

        scheduler_run(db, body)
        self.assertEqual(line_schedule.morning_row(db, "line", "u1")["last_sent"], "2026-11-14")


class CareSubJobsTest(unittest.TestCase):
    def test_slow_birthday_greeting_does_not_hold_up_price_alerts(self):
        db = database()
        order = []

        async def body(s):
            release = asyncio.Event()

            async def slow_occasions(owner, now):
                order.append("occasions")
                await release.wait()

            async def fake_alerts(now):
                order.append("alerts")

            s.background = True
            care = s.care
            with mock.patch.object(care, "occasions", slow_occasions), \
                    mock.patch.object(care, "price_alerts", fake_alerts, create=True), \
                    mock.patch.object(line_care, "enabled", lambda *a: True):
                await care._job("care:occasions", lambda: care.occasions("u1", NOW))
                await asyncio.wait_for(fake_alerts(NOW), 1)
                busy = s.lanes.busy("care:occasions")
                release.set()
                await settle()
            return busy

        _, _, busy = scheduler_run(db, body)
        self.assertTrue(busy)
        self.assertEqual(order, ["occasions", "alerts"])

    def test_fake_scheduler_without_lanes_runs_inline(self):  # 反例：舊測試用的假排程照舊直接做完
        class Sched:
            db = None
            webui = None
        care = line_care.Care.__new__(line_care.Care)
        care.s = Sched()
        ran = []

        async def job():
            ran.append(1)
            return "ok"

        self.assertEqual(asyncio.run(care._job("x", job)), "ok")
        self.assertEqual(ran, [1])


if __name__ == "__main__":
    unittest.main()

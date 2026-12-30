"""她主動說話的次數上限拿掉。

拿掉：同時記幾件答應的事（life_plan_max_*）、一晚提幾次被吵醒（life_wake_tease_max）。
留著：他自己的設定（主動找你、幾則、隔多久、早上怎麼找他）、花費、遊戲中、出錯重試、他說別再提的話題、LINE 官方推播額度。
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

import line_deliver  # noqa: E402
import line_idle  # noqa: E402
import line_reachout  # noqa: E402
import settings_doc  # noqa: E402
import xl_idle  # noqa: E402
import xl_life  # noqa: E402
import xl_reach  # noqa: E402
import xl_want  # noqa: E402

OWNER = "U-owner"
GONE = ("life_wake_tease_max", "life_plan_max_promise", "life_plan_max_own")
NIGHT = datetime.datetime(2026, 12, 18, 3, 0)


def memdb():
    db = sqlite3.connect(":memory:")
    xl_life.set_option(db, OWNER, "life_on", "on")
    xl_reach.init(db)
    with db:  # 她自己說 00:30 去睡、睡到 09:00
        db.execute("INSERT INTO life_sched (sender, kind, due, text, status, source, created_at) VALUES (?, 'wake', ?, '', "
                   "'planned', 'plan_sleep', ?)", (OWNER, NIGHT.replace(hour=9).timestamp(),
                                                   NIGHT.replace(hour=0, minute=30).timestamp()))
    return db


class NoCountCaps(unittest.TestCase):
    def test_every_promise_is_kept(self):
        db = memdb()
        for n in range(12):
            for kind in ("promise", "own"):
                self.assertTrue(xl_reach.add_sched(db, OWNER, 1000.0 + n, f"第 {n} 件", kind, now=1.0))
        self.assertEqual(db.execute("SELECT count(*) FROM life_sched WHERE status='open'").fetchone()[0], 24)

    def test_the_caps_are_gone_everywhere(self):
        for key in GONE:
            with self.subTest(key=key):
                self.assertNotIn(key, xl_life.SETTINGS)
                self.assertNotIn(key, xl_life.HINTS)
                self.assertNotIn(key, xl_reach.SETTINGS)
                self.assertNotIn(key, xl_reach.HINTS)
                self.assertNotIn(key, xl_want.WHITELIST)
                self.assertNotIn(key, settings_doc.page_js())

    def test_woken_again_later_the_same_night_is_a_new_fact(self):
        db = memdb()
        say = [xl_life.scene_block(db, OWNER, NIGHT + datetime.timedelta(minutes=m), tease=True)
               for m in (0, 5, 60, 65, 110)]
        self.assertIn("被他的訊息吵醒", say[0])
        for still in (say[1], say[3]):  # 還在聊的那幾則：沒有又睡著，不重複帶同一句
            self.assertNotIn("吵醒", still)
            self.assertIn("醒著跟他聊", still)
        self.assertIn("第 2 次", say[2])
        self.assertIn("第 3 次", say[4])
        for text in say:
            self.assertNotIn("已經提過", text)  # 不暗示她不能再提

    def test_chatting_across_the_day_line_is_not_a_new_wake(self):
        db = memdb()
        line = NIGHT.replace(hour=xl_life.ROLL_HOUR, minute=0)
        xl_life.scene_block(db, OWNER, line - datetime.timedelta(minutes=5), tease=True)
        self.assertNotIn("吵醒", xl_life.scene_block(db, OWNER, line + datetime.timedelta(minutes=5), tease=True))

    def test_looking_without_a_message_does_not_count(self):
        db = memdb()
        xl_life.scene_block(db, OWNER, NIGHT)
        self.assertNotIn("第 2 次", xl_life.scene_block(db, OWNER, NIGHT + datetime.timedelta(minutes=50), tease=True))

    def test_a_want_reads_and_a_retired_setting_is_not_tuned(self):
        db = memdb()
        wid = xl_want.ask(db, OWNER, "想多提幾次被吵醒")["id"]
        self.assertIn(f"#{wid} 想多提幾次被吵醒", xl_want.lines(db, OWNER))
        self.assertFalse(xl_want.tune(db, OWNER, "life_wake_tease_max", "2")["ok"])


class HisLimitsStay(unittest.TestCase):
    """他自己的設定、額度、遊戲中照舊擋；平常說幾句都送得出去。"""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        for init in (xl_idle.init, line_reachout.init):
            init(self.db)
        self.sent = []
        gate = mock.patch.object(line_idle, "_standby", return_value=False)
        gate.start()
        self.addCleanup(gate.stop)

    def say(self, text, room=True, gaming=False, where=("discord",)):
        test = self

        class Reach:
            async def room(self):
                return room

        class Sched:
            db = test.db
            reachout = Reach()

            def targets(self, owner, kind):
                return where

            async def send_proactive(self, owner, body, kind, allowed=(), **kw):
                test.sent.append(body)
                return allowed

        with mock.patch.object(xl_idle, "gaming", return_value=gaming), \
                mock.patch("proactive_voice.attach", new=mock.AsyncMock(return_value=None)), \
                mock.patch("proactive_voice.sent"), mock.patch("line_heartbeat.log"), \
                mock.patch.object(line_idle, "_record_history", new=mock.AsyncMock()):
            return asyncio.run(line_idle._say(Sched(), self.db, OWNER, datetime.datetime.now(), {"text": text}))

    def test_ordinary_lines_are_never_counted_out(self):
        said = ["你妹妹今年高中畢業旅行想去哪呀", "八點記得餵貓", "我找到你以前小時候的日記了", "剛看到一隻好胖的橘貓"] * 6
        for text in said:
            self.assertEqual(self.say(text)[0], "sent")
        self.assertEqual(self.sent, said)

    def test_his_switch_and_game_still_hold(self):
        line_reachout.set_option(self.db, OWNER, "reachout", "off")
        self.assertEqual(self.say("嗨"), ("blocked", "REACHOUT_OFF"))
        line_reachout.set_option(self.db, OWNER, "reachout", "heartbeat")
        self.assertEqual(self.say("嗨", gaming=True)[0], "queued")
        self.assertEqual(self.sent, [])

    def test_his_own_numbers_still_work(self):
        self.assertTrue(line_deliver.allow_proactive(self.db, OWNER, 1000.0)[0])
        line_deliver.record_proactive(self.db, OWNER, "idle", 1000.0, channel="discord")
        self.assertTrue(line_deliver.allow_proactive(self.db, OWNER, 1001.0)[0])  # 他沒設就不限
        line_deliver.set_option(self.db, OWNER, "proactive_daily", "1")
        self.assertFalse(line_deliver.allow_proactive(self.db, OWNER, 1001.0)[0])


if __name__ == "__main__":
    unittest.main()

"""她主動說的話送 App。收件匣、排程是真的，Discord 是假的。"""
import sqlite3
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app_inbox
import discord_outbox
import line_deliver
import line_schedule
import notify_route
import xl_app
import xl_app_run
import xl_app_say
from test_p7_notify import (CHAT, NOW, OWNER, SETTINGS, Wire, add_reminder, database, discord_ready,
                                     prefer, run)

T = NOW.timestamp()


class Case(unittest.TestCase):
    def setUp(self):
        self.db = database()
        self.addCleanup(self.db.close)
        discord_ready(self.db)
        self.standby, self.up = False, True
        self.inbox = app_inbox.Inbox(self.db, clock=lambda: T)
        app = xl_app.XlApp(self.inbox, lambda: OWNER, None, typing=None, status=None, known=None,
                           standby_on=lambda _who: self.standby)
        self.hung = []  # 交給背景畫圖、收檔的（真的那一段在 test_app2b3_live）
        self.live(types.SimpleNamespace(app=app, healthy=lambda: self.up, hang=lambda *work: self.hung.append(work),
                                        unfurl=lambda *_: None))
        self.app = app
        for patch in (mock.patch.object(line_deliver, "standby_on", lambda *_a, **_k: self.standby),
                      mock.patch.object(xl_app_say, "time", types.SimpleNamespace(time=lambda: T))):
            patch.start()
            self.addCleanup(patch.stop)

    def live(self, value):
        patch = mock.patch.dict(xl_app_run.RUN, {"live": value})
        patch.start()
        self.addCleanup(patch.stop)

    def texts(self):
        return [row[0] for row in self.db.execute("SELECT text FROM app_inbox ORDER BY seq")]

    def rooms(self):
        return [tuple(row) for row in self.db.execute("SELECT room, text FROM app_inbox ORDER BY seq")]

    def waiting(self):
        xl_app_say.init(self.db)
        return self.db.execute("SELECT count(*) FROM app_backup").fetchone()[0]

    def ack(self, upto=None):
        self.inbox.join("d.phone")
        self.inbox.ack("d.phone", self.inbox.box, self.inbox.newest() if upto is None else upto)

    def say(self, text="剛剛看到一隻貓", role="chat", kind="", **kw):
        return run(self.db, lambda s: s.route("line", OWNER, text, role=role, kind=kind), **kw)

    def later(self, minutes, **kw):
        return run(self.db, lambda s: xl_app_say.tick(s, T + minutes * 60), **kw)


class BothTests(Case):
    def test_default_writes_both_and_counts_one(self):
        self.assertEqual(notify_route.preference(self.db, OWNER), notify_route.WITH_APP)
        wire, held, where = self.say()
        self.assertEqual((wire.channels(), self.texts(), where, held), ([CHAT], ["剛剛看到一隻貓"], ("discord",), []))
        self.assertEqual(self.waiting(), 0)

    def test_send_proactive_writes_both_and_returns_one_channel(self):
        wire, _, sent = run(self.db, lambda s: s.send_proactive(OWNER, "嗨", "reachout", allowed=("discord",)))
        self.assertEqual((wire.channels(), self.texts(), tuple(sent)), ([CHAT], ["嗨"], ("discord",)))

    def test_app_trouble_does_not_stop_discord(self):
        with mock.patch.object(self.app, "proactive", side_effect=sqlite3.OperationalError("disk")):
            wire, _, where = self.say()
        self.assertEqual((wire.channels(), where), ([CHAT], ("discord",)))

    def test_reminder_tried_twice_is_one_in_the_app(self):
        add_reminder(self.db, "倒垃圾")
        token = line_schedule.PUSH_KEY.set("k1")
        self.addCleanup(line_schedule.PUSH_KEY.reset, token)
        self.say("倒垃圾")
        self.say("倒垃圾")
        self.assertEqual(self.texts(), ["倒垃圾"])


class FirstTests(Case):
    def setUp(self):
        super().setUp()
        prefer(self.db, notify_route.APP)

    def test_received_is_not_sent_again(self):
        wire, _, where = self.say()
        self.assertEqual((wire.channels(), self.texts(), where), ([], ["剛剛看到一隻貓"], ("app",)))
        self.ack()
        wire, _, sent = self.later(1)
        self.assertEqual((sent, wire.channels(), self.waiting()), (0, [], 0))
        self.assertEqual(self.later(60)[0].channels(), [])

    def test_not_received_is_sent_once_by_discord(self):
        self.say()
        self.assertEqual(self.later(4)[0].channels(), [])  # 預設 5 分鐘
        wire, _, sent = self.later(6)
        self.assertEqual((sent, wire.channels(), wire.discord[0][1]), (1, [CHAT], "剛剛看到一隻貓"))
        self.ack()  # 補送完手機才連上：收件匣還是那一則，不再送
        self.assertEqual(self.later(20)[0].channels(), [])
        self.assertEqual(self.texts(), ["剛剛看到一隻貓"])

    def test_minutes_come_from_the_settings_page(self):
        self.assertEqual(xl_app_run.set_option(self.db, OWNER, "xl_app_backup", "30"),
                         "App 沒收到時，幾分鐘後改由 Discord 補送：30。")
        self.say()
        self.assertEqual(self.later(29)[0].channels(), [])
        self.assertEqual(self.later(30)[0].channels(), [CHAT])
        self.assertEqual(xl_app_run.set_option(self.db, OWNER, "xl_app_backup", "7"), "不認得這個選項。")

    def test_half_received_bubbles_are_not_received(self):
        with mock.patch.object(notify_route, "bubbles", return_value=notify_route.transport.Bubbles(["一", "二"])):
            self.say("一\n\n二", kind="reachout")
        self.assertEqual(self.texts(), ["一", "二"])
        self.ack(1)
        self.later(1)
        self.assertEqual(self.waiting(), 1)
        self.ack(2)
        self.later(1)
        self.assertEqual(self.waiting(), 0)

    def test_door_or_tunnel_down_goes_straight_to_discord(self):
        self.up = False
        wire, _, where = self.say()
        self.assertEqual((wire.channels(), where, self.texts(), self.waiting()), ([CHAT], ("discord",), [], 0))

    def test_goes_down_while_waiting_does_not_wait_the_minutes(self):
        self.say()
        self.up = False
        self.assertEqual(self.later(0.5)[0].channels(), [CHAT])

    def test_app_switched_off_same_as_discord_and_leftovers_still_go(self):
        self.say("還沒收到的")
        self.live(None)
        wire, _, where = self.say("新的")
        self.assertEqual((wire.channels(), where), ([CHAT], ("discord",)))
        self.assertEqual(self.later(0.5)[0].discord[0][1], "還沒收到的")

    def test_not_written_goes_to_discord(self):
        with mock.patch.object(self.app, "proactive", side_effect=sqlite3.OperationalError("disk")):
            wire, _, where = self.say()
        self.assertEqual((wire.channels(), where, self.waiting()), ([CHAT], ("discord",), 0))

    def test_backup_that_fails_is_queued_like_any_discord_message(self):
        self.say()
        self.later(6, wire=Wire(discord_status=500))
        self.assertEqual((discord_outbox.pending(self.db, OWNER), self.waiting()), (1, 0))

    def test_system_notices_still_go_to_discord_settings(self):
        """「App」的設定也一樣：#設定 照送，App 只是多一份，不會等手機。"""
        wire, _, where = self.say("備份失敗", role="settings")
        self.assertEqual((wire.channels(), where, self.waiting()), ([SETTINGS], ("discord",), 0))
        self.assertEqual(self.rooms(), [("system", "備份失敗")])

    def test_app_goes_down_between_asking_and_sending(self):
        self.up = False
        wire, _, sent = run(self.db, lambda s: s.send_proactive(OWNER, "嗨", "reachout", allowed=("app",)))
        self.assertEqual((wire.channels(), tuple(sent)), ([CHAT], ("discord",)))

    def test_send_proactive_counts_only_the_app(self):
        _, _, sent = run(self.db, lambda s: s.send_proactive(OWNER, "嗨", "reachout", allowed=("app",)))
        self.assertEqual((tuple(sent), self.texts()), (("app",), ["嗨"]))

    def test_pictures_are_not_dropped_silently(self):
        self.say("你看\n[[圖片:cat.png]]")
        self.assertEqual((self.texts(), len(self.hung), self.hung[0][2]), (["你看"], 1, 1))
        self.assertEqual(self.db.execute("SELECT last_key FROM app_backup").fetchone()[0], self.hung[0][0] + ":files")


class RoomTests(Case):
    """系統通知進「系統」、日常貼文進「日常」，都是多一份。"""

    def notice(self, text="備份失敗", **kw):
        return self.say(text, role="settings", **kw)

    def test_a_retried_notice_is_one_in_the_app(self):
        mark = line_schedule.PUSH_KEY.set("n1")
        self.addCleanup(line_schedule.PUSH_KEY.reset, mark)
        self.notice()
        self.notice()
        self.assertEqual(self.rooms(), [("system", "備份失敗")])

    def test_off_or_discord_only_changes_nothing(self):
        prefer(self.db, notify_route.DISCORD)
        self.notice()
        prefer(self.db, notify_route.WITH_APP)
        self.live(None)
        wire, _, where = self.notice()
        self.assertEqual((wire.channels(), where, self.rooms()), ([SETTINGS], ("discord",), []))

    def test_app_trouble_does_not_stop_discord(self):
        with mock.patch.object(self.app, "proactive", side_effect=sqlite3.OperationalError("disk")):
            wire, _, where = self.notice()
        self.assertEqual((wire.channels(), where), ([SETTINGS], ("discord",)))

    def test_words_on_the_phone_have_no_addresses_paths_or_codes(self):
        said = xl_app_say.notice_text(
            "⚠️ 她的搜尋連不上，聊天不受影響。電腦重開或在電腦上跑 Manage.ps1 -Action Start 通常會好。\n"
            "看 https://example.com/a 或 D:\\Demo\\x.log\n提醒 3 個。")
        self.assertEqual(said, "⚠️ 她的搜尋連不上，聊天不受影響。\n提醒 3 個。\n" + xl_app_say.ELSEWHERE)
        for plain in ("備援帳戶餘額（DeepSeek）：US$1.20。", "9:30～10:00 前後重開過 2 次。", "版本 GPT-5.5、Node.js 都好。",
                      "A/B 兩種都可以，80% 的時候沒事。"):  # 不誤刪
            self.assertEqual(xl_app_say.notice_text(plain), plain)

    def test_weekly_and_watchdog_notices(self):
        """line_care.notice：Discord 那份要先存的時候，App 那份也先等。"""
        import line_care
        held = []
        for self.standby in (False, True):
            run(self.db, lambda s: types.MethodType(line_care.Care.notice, types.SimpleNamespace(
                db=self.db, s=types.SimpleNamespace(hold=lambda *a: held.append(a[-1])), hold_channel=lambda: "discord",
                send=lambda *a, **k: s.route(*a, **k)))(OWNER, f"週報 {self.standby}"))
        self.assertEqual((held, self.rooms()), (["週報 True"], [("system", "週報 False")]))
        self.standby = False
        self.app.flush()
        self.assertEqual(self.rooms()[-1], ("system", "週報 True"))

    def daily(self, text, answer=True):
        import asyncio

        import line_ownlife

        async def poster(_channel, body):
            self.posted.append(body)
            return answer
        self.posted = []
        line_ownlife.init(self.db)
        with mock.patch.object(line_ownlife, "POSTER", poster), \
                mock.patch.object(line_ownlife, "get", lambda *_a: "900000000000000777"):
            return asyncio.run(line_ownlife.post_daily(self.db, OWNER, text, NOW))

    def test_daily_post_is_also_in_the_app(self):
        self.assertEqual(self.daily("今天畫了一張圖"), "posted")
        self.assertEqual((self.posted, self.rooms()), (["今天畫了一張圖"], [("daily", "今天畫了一張圖")]))

    def test_daily_post_not_sent_or_standby_is_not_in_the_app(self):
        self.assertEqual(self.daily("沒送出去", answer=False), "failed")
        self.standby = True
        self.assertEqual(self.daily("現在先別說"), "standby")
        self.assertEqual((self.posted, self.rooms()), ([], []))


if __name__ == "__main__":
    unittest.main()

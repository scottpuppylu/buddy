"""閒時會話排程端（line_idle）＋事實／帳本（xl_idle）。

不叫模型：xl-host 用假的；送出用假的 send_proactive／pet_say。每個硬擋都有「被擋留紀錄」和
至少 3 個貼近邊界、不該擋的正常反例。
"""
import asyncio
import datetime
import sqlite3
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身（和 test_dsh_onebrain 同一做法）
import line_idle  # noqa: E402
import line_ownlife  # noqa: E402
import line_reachout  # noqa: E402
import line_spend  # noqa: E402
import xl_idle  # noqa: E402

OWNER = "U-owner"
NOW = datetime.datetime(2026, 12, 12, 15, 30)


def run(coro):
    return asyncio.run(coro)


def memdb():
    db = sqlite3.connect(":memory:")
    xl_idle.init(db)
    line_reachout.init(db)
    line_ownlife.init(db)
    return db


class FakeHost:
    def __init__(self, result=None):
        self.calls = []
        self.result = result if result is not None else {"ok": True, "tools_called": [], "text": "滑了一下"}

    async def wake(self, body):
        self.calls.append(body)
        return self.result


class FakeCare:
    def owner(self):
        return OWNER


class FakeReach:
    def __init__(self, room=True):
        self._room = room

    async def room(self):
        return self._room


class Sched:
    def __init__(self, db, *, host=None, pet=None, where=("discord",), room=True):
        self.db = db
        self.care = FakeCare()
        self.idle_host = host or FakeHost()
        self.webui = None
        self.reachout = FakeReach(room)
        self.sent = []
        self._where = where
        if pet is not None:
            self.pet_say = pet

    def targets(self, owner, kind):
        return self._where

    async def send_proactive(self, owner, text, kind, allowed=(), **kw):
        self.sent.append((owner, text, kind, tuple(allowed)))
        return tuple(allowed)


def quiet_world():
    """外界都安靜：沒在玩遊戲、興趣生命週期不動、工作資料夾不掃。"""
    return [mock.patch.object(xl_idle, "gaming", lambda: False),
            mock.patch("line_deliver.standby_on", lambda owner: False),
            mock.patch.object(xl_idle, "interest_lifecycle", lambda *a, **k: []),
            mock.patch("dsh_service.XL_WORKSPACE", None)]


class World(unittest.TestCase):
    def setUp(self):
        self.db = memdb()
        self.patches = quiet_world()
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def blocks(self, rule=None):
        rows = self.db.execute("SELECT rule, kind FROM xl_block_log").fetchall()
        return [r for r in rows if rule is None or r[0] == rule]


class WakeTests(World):
    def test_first_tick_only_schedules_a_wake_in_1_to_10_minutes(self):
        host = FakeHost()
        self.assertEqual(run(line_idle.run_once(Sched(self.db, host=host), NOW)), "not_due")
        due = float(xl_idle.state_get(self.db, "next_at")) - NOW.timestamp()
        self.assertTrue(60 <= due <= 600, due)
        self.assertEqual(host.calls, [])

    def test_due_wakes_once_per_minute_with_facts_not_options(self):
        host = FakeHost()
        xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
        with mock.patch.object(xl_idle, "spend_check", lambda *a, **k: (True, "")):
            got = run(line_idle.run_once(Sched(self.db, host=host), NOW))
            self.assertEqual(got, "woke:nothing")
            self.assertGreater(float(xl_idle.state_get(self.db, "next_at")), NOW.timestamp())  # 下次醒來排好了
            xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
            again = run(line_idle.run_once(Sched(self.db, host=host), NOW))
        self.assertEqual(again, "dup")  # 同一分鐘同一個 wake_id，不會醒兩次
        self.assertEqual(len(host.calls), 2)  # 醒來一次＋收尾問一次下次什麼時候醒
        body = host.calls[0]
        self.assertEqual(body["wake_id"], xl_idle.wake_id_for(NOW.timestamp()))
        self.assertIsInstance(body["facts"], str)
        for word in ("選項", "請選", "1)", "A)"):  # 給事實，不給選單
            self.assertNotIn(word, body["facts"])
        runs = xl_idle.recent_runs(self.db)
        self.assertEqual((runs[0]["outcome"], runs[0]["reason"]), ("nothing", "滑了一下"))

    def test_tools_and_acts_classify_as_did(self):
        host = FakeHost({"ok": True, "tools_called": ["scroll"], "text": ""})
        xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
        with mock.patch.object(xl_idle, "spend_check", lambda *a, **k: (True, "")):
            self.assertEqual(run(line_idle.run_once(Sched(self.db, host=host), NOW)), "woke:did")
        self.assertIn("滑 IG／Threads", xl_idle.repetition(self.db)[0][0])

    def test_standby_gaming_and_sleep_do_not_wake(self):
        host = FakeHost()
        xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
        with mock.patch("line_deliver.standby_on", lambda owner: True):
            self.assertEqual(run(line_idle.run_once(Sched(self.db, host=host), NOW)), "standby")
        with mock.patch.object(xl_idle, "gaming", lambda: True):
            self.assertEqual(run(line_idle.run_once(Sched(self.db, host=host), NOW)), "quiet")
        with mock.patch.object(xl_idle, "asleep", lambda *a: True):
            self.assertEqual(run(line_idle.run_once(Sched(self.db, host=host), NOW)), "quiet")
        self.assertEqual(host.calls, [])

    def test_over_the_day_still_wakes_and_is_told(self):  # 每天的額度是提醒，不擋
        host = FakeHost()
        xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
        with mock.patch.object(xl_idle, "model_known", lambda db, model: True), \
                mock.patch.object(line_spend, "day_spent", lambda *a, **k: {"total": 2.0}), \
                mock.patch.object(line_spend, "_db", lambda target: self.db), \
                mock.patch.object(line_ownlife, "num", lambda db, owner, key: 1.5 if key == "day_cap" else 0.0):
            self.assertEqual(run(line_idle.run_once(Sched(self.db, host=host), NOW)), "woke:nothing")
            xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
            self.assertEqual(run(line_idle.run_once(Sched(self.db, host=host), NOW.replace(minute=59))), "woke:nothing")
        self.assertEqual(len([c for c in host.calls if not c["wake_id"].endswith("q")]), 2)  # q＝同一次醒來事後問一句
        self.assertIn("一天 US$1.50 用完了", host.calls[0]["facts"])
        self.assertIn("我自己決定", host.calls[0]["facts"])
        notes = self.db.execute("SELECT what FROM life_log WHERE what=?", (xl_idle.CAP_NOTE,)).fetchall()
        self.assertEqual(len(notes), 1)

    def test_zero_is_him_saying_not_now(self):
        host = FakeHost()
        xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
        with mock.patch.object(xl_idle, "model_known", lambda db, model: True), \
                mock.patch.object(line_spend, "day_spent", lambda *a, **k: {"total": 0.0}), \
                mock.patch.object(line_spend, "_db", lambda target: self.db), \
                mock.patch.object(line_ownlife, "num", lambda db, owner, key: 0.0):
            self.assertEqual(run(line_idle.run_once(Sched(self.db, host=host), NOW)), "spend:cap")
        self.assertEqual(host.calls, [])

    def test_under_cap_is_not_blocked(self):  # 反例：花到上限前一點點、沒設上限、上限 0 以外都照醒
        for spent, cap in ((1.49, 1.5), (0.0, None), (5.0, None)):
            with mock.patch.object(xl_idle, "model_known", lambda db, model: True), \
                    mock.patch.object(line_spend, "day_spent", lambda *a, **k: {"total": spent}), \
                    mock.patch.object(line_spend, "_db", lambda target: self.db):
                self.assertEqual(xl_idle.spend_check(self.db, self.db, OWNER, "m", cap, NOW.timestamp()), (True, ""))

    def test_unmapped_model_is_blocked_and_logged(self):
        with mock.patch.object(xl_idle, "model_known", lambda db, model: False):
            self.assertEqual(xl_idle.spend_check(self.db, self.db, OWNER, "mystery", None, NOW.timestamp()),
                             (False, "model_unmapped"))
        self.assertEqual(self.blocks("IDLE_SPEND"), [("IDLE_SPEND", "model")])

    def test_fail_open_more_than_3_a_day_stops(self):
        with mock.patch.object(xl_idle, "model_known", lambda db, model: True), \
                mock.patch.object(line_spend, "day_spent", mock.Mock(side_effect=sqlite3.OperationalError("x"))):
            got = [xl_idle.spend_check(self.db, None, OWNER, "m", None, NOW.timestamp())[1] for _ in range(5)]
        self.assertEqual(got, ["fail_open"] * 3 + ["fail_open_limit"] * 2)

    def test_wake_reasons(self):
        stamp = NOW.timestamp()
        xl_idle.state_set(self.db, "next_at", stamp + 3600)
        self.assertEqual(line_idle.wake_reason(self.db, stamp), "")
        xl_idle.add_wait(self.db, "看完這集", 40, stamp - 16 * 60)  # 估 40 分，15 分鐘先到
        self.assertEqual(line_idle.wake_reason(self.db, stamp), "wait")
        xl_idle.close_waits(self.db, stamp)
        xl_idle.note_pet_event(self.db, "他剛回到電腦前", stamp - 30)
        self.assertEqual(line_idle.wake_reason(self.db, stamp), "pet")
        xl_idle.state_set(self.db, "pet_event_seen", stamp - 30)
        self.assertEqual(line_idle.wake_reason(self.db, stamp), "")

    def test_wait_uses_her_own_estimate_when_shorter(self):
        stamp = NOW.timestamp()
        xl_idle.add_wait(self.db, "喝杯水", 5, stamp)
        self.assertEqual(xl_idle.due_waits(self.db, stamp + 4 * 60), [])
        self.assertEqual(len(xl_idle.due_waits(self.db, stamp + 5 * 60)), 1)

    def test_stall_alarm_only_counts_open_time(self):
        stamp = NOW.timestamp()
        xl_idle.state_set(self.db, "tick_at", stamp)
        for i in range(1, 8):  # 7 小時都在睡／打電動：不告警
            _, alarm = xl_idle.note_open_time(self.db, stamp + i * 3600, True)
        self.assertFalse(alarm)
        for i in range(8, 15):
            _, alarm = xl_idle.note_open_time(self.db, stamp + i * 3600, False)
        self.assertTrue(alarm)
        xl_idle.woke(self.db)
        self.assertFalse(xl_idle.note_open_time(self.db, stamp + 15 * 3600, False)[1])


class ActTests(World):
    def act(self, kind, payload, at=None):
        return xl_idle.queue_act(self.db, kind, payload, wake_id="w1", now=at or NOW.timestamp())

    def do(self, sched):
        return run(line_idle.do_acts(sched, self.db, OWNER, NOW))

    def result(self, act_id):
        return self.db.execute("SELECT state, result FROM xl_idle_acts WHERE id=?", (act_id,)).fetchone()

    def test_say_goes_out_on_his_chosen_channel_and_is_logged(self):
        sched = Sched(self.db, where=("discord",))
        self.act("say", {"text": "我剛看到一隻貓在窗台上", "invite": True})
        self.assertEqual(self.do(sched), [("say", "sent")])
        self.assertEqual(sched.sent[0][1:], ("我剛看到一隻貓在窗台上", "reachout", ("discord",)))
        self.assertEqual(self.db.execute("SELECT text FROM reachout_log").fetchone()[0], "我剛看到一隻貓在窗台上")
        self.assertEqual(xl_idle.invites(self.db)[0]["direction"], "her")
        self.assertEqual(self.blocks(), [])

    def test_say_content_is_never_gated(self):
        sched = Sched(self.db)
        texts = ["你都不回我，有點想你欸", "今天新聞說要變冷了", "我想跟你講一件小事", "長" * 600]
        for text in texts:
            self.act("say", {"text": text})
        self.assertEqual(self.do(sched), [("say", "sent")] * 4)
        self.assertEqual(self.blocks(), [])

    def test_gaming_keeps_it_queued_not_dropped(self):
        sched = Sched(self.db)
        aid = self.act("say", {"text": "等你打完再說"})
        with mock.patch.object(xl_idle, "gaming", lambda: True):
            self.assertEqual(self.do(sched), [("say", "queued")])
        self.assertEqual(self.result(aid)[0], "queued")
        self.assertEqual(self.do(sched), [("say", "sent")])
        self.assertEqual(self.blocks(), [])

    def test_held_too_long_expires_and_is_logged(self):
        self.act("say", {"text": "太久了"}, at=NOW.timestamp() - line_idle.ACT_HOLD_S - 1)
        self.assertEqual(self.do(Sched(self.db)), [("say", "expired")])
        self.assertEqual(self.blocks("HOLD_EXPIRED"), [("HOLD_EXPIRED", "say")])

    def test_held_too_long_is_told_once_with_the_words(self):
        """不補送也不默默丟：附原文跟她說一次；太舊的、她沒寫字的（滑社群）、送出去的都不說。"""
        late = NOW.timestamp() - line_idle.ACT_HOLD_S - 3600
        self.act("say", {"text": "你打完了嗎？我想到一件好笑的事"}, at=late)
        self.act("social", {"site": "ig"}, at=late)
        self.act("say", {"text": "四天前的"}, at=NOW.timestamp() - 4 * 86400)
        self.act("say", {"text": "剛剛的"})
        sched = Sched(self.db)
        self.do(sched)
        self.assertEqual([s[1] for s in sched.sent], ["剛剛的"])
        rows = xl_idle.held_back(self.db, NOW.timestamp())
        facts = xl_idle.wake_facts(self.db, OWNER, NOW.timestamp(), held_acts=rows)
        self.assertIn("沒送出去，過了 3 小時：「你打完了嗎？我想到一件好笑的事」", facts)
        self.assertNotIn("四天前", facts)
        self.assertNotIn("HOLD_EXPIRED", xl_idle.more_facts(self.db, OWNER, NOW.timestamp()))
        xl_idle.held_told(self.db, rows)
        self.assertEqual(xl_idle.held_back(self.db, NOW.timestamp()), [])

    def test_pet_shown_held_and_off(self):
        answers = iter(["shown", "held", "off"])

        async def pet_say(owner, text):
            return next(answers)
        sched = Sched(self.db, pet=pet_say)
        ids = [self.act("pet", {"text": t}) for t in ("嗨", "你回來啦", "睡了")]
        self.assertEqual(self.do(sched), [("pet", "sent"), ("pet", "sent"), ("pet", "off")])
        self.assertEqual(self.result(ids[1]), ("sent", "pet held"))  # 桌寵自己收著，不重送
        self.act("pet", {"text": "沒開"})
        self.assertEqual(self.do(Sched(self.db)), [("pet", "off")])

    # ---- 傳幾則她自己決定：沒有每小時、每天的則數上限 ----
    def test_eight_different_messages_in_an_hour_all_go_out(self):
        sched = Sched(self.db)
        for i in range(8):
            self.act("say", {"text": f"第 {i + 1} 件想跟你說的事"}, at=NOW.timestamp() - 60 * i)
        self.assertEqual(self.do(sched), [("say", "sent")] * 8)
        self.assertEqual([s[1] for s in sched.sent], [f"第 {i + 1} 件想跟你說的事" for i in range(8)])
        self.assertEqual(self.blocks(), [])

    def test_the_41st_of_the_day_still_goes_out(self):
        stamp = NOW.timestamp()
        for i in range(40):
            aid = self.act("say" if i % 2 else "pet", {"text": "x"})
            xl_idle.finish_act(self.db, aid, "sent", "discord", stamp - 300 * i)
        sched = Sched(self.db)
        self.act("say", {"text": "第四十一則"})
        self.assertEqual(self.do(sched), [("say", "sent")])
        self.assertEqual(self.blocks(), [])
        self.assertGreaterEqual(xl_idle.sent_counts(self.db, stamp)[1], 40)  # 則數留著當事實，她自己看

    def test_pet_and_post_have_no_count_limit_either(self):
        async def pet_say(owner, text):
            return "shown"
        posted = mock.AsyncMock(return_value="posted")
        with mock.patch.object(line_ownlife, "post_daily", posted), \
                mock.patch.object(line_ownlife, "is_on", lambda db, owner, key: True):
            for i in range(8):
                self.act("pet", {"text": f"泡泡 {i}"})
                self.act("post", {"text": f"日常 {i}"})
            self.assertEqual(sorted(self.do(Sched(self.db, pet=pet_say))), [("pet", "sent")] * 8 + [("post", "sent")] * 8)
        self.assertEqual(posted.await_count, 8)

    def test_saying_the_same_thing_twice_is_hers_to_decide(self):
        sched = Sched(self.db)
        for _ in range(2):  # 兩個動作、內容一樣：都送，不比對文字
            self.act("say", {"text": "你回來了嗎"})
        self.assertEqual(self.do(sched), [("say", "sent")] * 2)
        self.assertEqual([s[1] for s in sched.sent], ["你回來了嗎"] * 2)

    # ---- 同一個動作最多送一次：程式當在半路、重跑都不會重複 ----
    def crash_then_restart(self, kind, sent, sched):
        """送出去之後、記狀態之前整個程式斷掉（CancelledError 和當機一樣，後面的程式都沒跑到），再重新起來跑一輪。"""
        with mock.patch.object(xl_idle, "finish_act", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                self.do(sched)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.do(sched), [])
        self.assertEqual(self.do(sched), [])
        self.assertEqual(len(sent), 1)
        rows = self.blocks("SEND_UNSURE")
        self.assertEqual(rows, [("SEND_UNSURE", kind)])  # 她知道有一則不確定有沒有送到

    def test_crash_after_sending_does_not_send_again(self):
        sched = Sched(self.db)
        aid = self.act("say", {"text": "只該收到一次"})
        self.crash_then_restart("say", sched.sent, sched)
        self.assertEqual(self.result(aid)[0], "unsure")
        topic = xl_idle.blocks(self.db, 0, 1)[0]["topic"]
        self.assertNotIn("只該收到一次", topic)
        import mylog_mcp  # noqa: PLC0415
        lines = [line for _at, _ref, line in mylog_mcp.block_lines(self.db, 0, 9e12)]
        self.assertEqual(lines, [topic])  # 不確定的不寫成「沒做成」

    def test_crash_in_the_middle_of_sending_does_not_send_again(self):
        sched = Sched(self.db)
        self.act("say", {"text": "送到一半"})
        real = sched.send_proactive

        async def dies(*args, **kw):
            await real(*args, **kw)
            raise asyncio.CancelledError
        sched.send_proactive = dies
        with self.assertRaises(asyncio.CancelledError):
            self.do(sched)
        sched.send_proactive = real
        self.assertEqual(self.do(sched), [])
        self.assertEqual(len(sched.sent), 1)

    def test_crash_after_a_bubble_or_a_post_does_not_repeat_it(self):
        bubbles, posts = [], []

        async def pet_say(owner, text):
            bubbles.append(text)
            return "shown"

        async def post_daily(db, owner, text, now):
            posts.append(text)
            return "posted"
        sched = Sched(self.db, pet=pet_say)
        self.act("pet", {"text": "嗨"})
        self.crash_then_restart("pet", bubbles, sched)
        self.db.execute("DELETE FROM xl_block_log")
        with mock.patch.object(line_ownlife, "post_daily", post_daily), \
                mock.patch.object(line_ownlife, "is_on", lambda db, owner, key: True):
            self.act("post", {"text": "今天的雲"})
            self.crash_then_restart("post", posts, sched)

    def test_running_again_after_it_was_sent_sends_nothing(self):
        sched = Sched(self.db)
        self.act("say", {"text": "一次"})
        for want in ([("say", "sent")], [], []):
            self.assertEqual(self.do(sched), want)
        self.assertEqual(len(sched.sent), 1)
        self.assertEqual(self.blocks(), [])

    def test_crash_before_sending_starts_still_sends_once_later(self):  # 還沒開始送就斷：照樣送得出去
        sched = Sched(self.db)
        self.act("say", {"text": "晚點也要送到"})
        with mock.patch.object(line_idle, "_where", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                self.do(sched)
        self.assertEqual(self.do(sched), [("say", "sent")])
        self.assertEqual(len(sched.sent), 1)
        self.assertEqual(self.blocks(), [])

    def test_not_delivered_follows_the_old_rule(self):  # 兩個通道都沒接：記 failed；重試是 discord_outbox／LINE Retry-Key 的事
        sched = Sched(self.db)

        async def nobody(*args, **kw):
            return ()
        sched.send_proactive = nobody
        aid = self.act("say", {"text": "沒送到"})
        self.assertEqual(self.do(sched), [("say", "failed")])
        self.assertEqual(self.result(aid), ("failed", "送不出去"))
        self.assertEqual(self.blocks("SEND_UNSURE"), [])

    def test_discord_down_is_retried_by_the_outbox_once_per_act(self):
        import discord_outbox  # noqa: PLC0415
        import line_schedule  # noqa: PLC0415
        discord_outbox.init(self.db)
        sched = Sched(self.db)
        sched._discord = mock.AsyncMock(return_value=False)
        sched._note_unsent = lambda *a, **k: None
        sched.send_proactive = types.MethodType(line_schedule.Scheduler.send_proactive, sched)
        self.act("say", {"text": "等等再送"})
        self.assertEqual(self.do(sched), [("say", "sent")])
        self.assertEqual(self.do(sched), [])
        self.assertEqual(self.db.execute("SELECT text FROM discord_outbox").fetchall(), [("等等再送",)])

    def test_post_counter_examples_go_through(self):  # 反例：短的、長的、提到私事的，開著就照貼
        posted = mock.AsyncMock(return_value="posted")
        with mock.patch.object(line_ownlife, "post_daily", posted), \
                mock.patch.object(line_ownlife, "is_on", lambda db, owner, key: True):
            for text in ("嗯", "寫了一大段" * 50, "今天他都沒理我哼"):
                self.act("post", {"text": text})
            self.assertEqual(self.do(Sched(self.db)), [("post", "sent")] * 3)
        self.assertEqual(posted.await_count, 3)
        self.assertEqual(self.blocks(), [])

    def test_post_daily_without_channel_stays_local(self):
        got = run(line_ownlife.post_daily(self.db, OWNER, "今天畫了一張圖", NOW))
        self.assertEqual(got, "local")

    def test_unknown_act_kind_refused(self):
        with self.assertRaises(ValueError):
            xl_idle.queue_act(self.db, "call", {})  # 不打電話


class LedgerTests(World):
    def test_invites_both_directions(self):
        stamp = NOW.timestamp()
        self.db.execute("CREATE TABLE jobs (channel TEXT, event_id TEXT, sender TEXT, prompt TEXT, reply TEXT, "
                        "sent_at REAL, received_at REAL, status TEXT)")
        self.db.execute("INSERT INTO jobs VALUES ('discord','e1',?,'這部你看過嗎 https://example.com/a','',0,?,'done')",
                        (OWNER, stamp - 8 * 3600))
        self.assertEqual(xl_idle.scan_his_links(self.db, OWNER, stamp), 1)
        self.assertEqual(xl_idle.unread_links(self.db, now=stamp), ["https://example.com/a"])
        xl_idle.record_invite(self.db, "him", "discord", at=stamp - 8 * 3600)  # 她聊完自己認出來的；她 7 小時前找他之後他就沒再傳
        xl_idle.record_invite(self.db, "her", "line", at=stamp - 7 * 3600)
        xl_idle.settle_invites(self.db, OWNER, stamp)
        got = {i["direction"]: i for i in xl_idle.invites(self.db)}
        self.assertEqual(got["her"]["accepted"], 0)  # 6 小時沒回算沒接
        self.assertIn("他約我", xl_idle.invite_line(got["him"], stamp))

    def test_recent_runs_labels_diary(self):
        stamp = NOW.timestamp()
        xl_idle.claim_wake(self.db, "w1", stamp, "diary")
        xl_idle.finish_wake(self.db, "w1", outcome="view", now=stamp + 5)
        self.assertEqual(xl_idle.recent_runs(self.db)[0]["label"], "整理日記")

    def test_current_doing_single_reader(self):
        stamp = NOW.timestamp()
        xl_idle.set_doing(self.db, "在看書", now=stamp)
        xl_idle.set_doing(self.db, "等他看完", session="chat", now=stamp + 10)
        self.assertEqual(xl_idle.current_doing(self.db)["text"], "等他看完")
        self.assertEqual(xl_idle.presence_text(self.db, now=stamp + 20), "等他看完（下午 3 點半開始）")

    def test_wake_facts_on_empty_db(self):
        xl_idle.state_set(self.db, "spend_line", "今天我自己的生活花了 US$0.10")
        facts = xl_idle.wake_facts(self.db, OWNER, NOW.timestamp())
        self.assertNotIn("US$", facts)  # 花費想看才看
        self.assertIn("US$0.10", xl_idle.more_facts(self.db, OWNER, NOW.timestamp()))
        self.assertLessEqual(len(facts), xl_idle.FACT_BUDGET + 200)


class MonthCapAndQuotaTests(World):
    """月上限不擋閒時的她（只有生活日上限會擋）。"""

    def test_month_cap_does_not_stop_wakes_or_say_and_spend_is_recorded(self):
        host = FakeHost({"ok": True, "tools_called": [], "text": "", "usage": {"prompt_tokens": 10}, "model": "m"})
        xl_idle.state_set(self.db, "next_at", NOW.timestamp() - 1)
        record = mock.Mock(return_value=0.01)
        sched = Sched(self.db, host=host)
        with mock.patch.object(xl_idle, "model_known", lambda db, model: True), \
                mock.patch.object(line_spend, "stopped", lambda *a, **k: True), \
                mock.patch.object(line_spend, "stopped_accounts", lambda *a, **k: ["claude", "deepseek"]), \
                mock.patch.object(line_spend, "day_spent", lambda *a, **k: {"total": 0.2}), \
                mock.patch.object(line_spend, "day_record", record), \
                mock.patch.object(line_spend, "_db", lambda target: self.db), \
                mock.patch.object(line_ownlife, "num", lambda db, owner, key: 1.5 if key == "day_cap" else 0.0):
            self.assertEqual(run(line_idle.run_once(sched, NOW)), "woke:nothing")
            xl_idle.queue_act(self.db, "say", {"text": "月底了還是想跟你說"}, wake_id="w2", now=NOW.timestamp())
            self.assertEqual(run(line_idle.do_acts(sched, self.db, OWNER, NOW)), [("say", "sent")])
        self.assertEqual(len(host.calls), 2)  # 醒來＋收尾問一次
        self.assertEqual(record.call_count, 2)  # 兩次的花費都照記進生活日帳
        self.assertEqual(self.db.execute("SELECT usd FROM xl_wake_runs").fetchall(), [(0.02,)])
        self.assertEqual(self.blocks(), [])


class CrossChannelTests(unittest.TestCase):
    """跨通道一致性（程式那一側）：桌寵狀態、Discord 狀態列、醒來事實、聊天開頭都來自 current_doing()。"""

    def views(self, db, rt, stamp):
        import discord_gateway as gw
        import line_gpu_flag as G
        with mock.patch.object(G, "label", return_value=G.LABEL_FREE):
            line = gw.presence_line(db)
        return {"pet": rt.health()["doing"], "discord": line,
                "wake": xl_idle.wake_facts(db, OWNER, stamp), "chat": xl_idle.chat_facts(db, OWNER, stamp)}

    def test_all_views_agree_both_directions(self):
        import test_pet_worker as TW
        db = TW.database()
        rt, *_ = TW.runtime(db)
        stamp = NOW.timestamp()
        contradictions = 0
        xl_idle.set_doing(db, "在滑 IG", now=stamp - 600)  # 閒時的她換去滑 IG
        xl_idle.set_doing(db, "在看你傳的那篇", session="chat", now=stamp - 30)  # 聊天裡她說的（比較新）
        for when, want, stale in ((stamp, "在看你傳的那篇", "在滑 IG"), (stamp + 120, "在滑 IG", "在看你傳的那篇")):
            if want == "在滑 IG":
                xl_idle.set_doing(db, "在滑 IG", now=stamp + 60)  # 反過來：閒時又換回滑 IG，聊天開頭也要跟上
            got = self.views(db, rt, when)
            for name, text in got.items():
                contradictions += (want not in text) + (stale in text)
        self.assertEqual(contradictions, 0)

    def test_nobody_reads_the_doing_tables_directly(self):
        bridge = Path(__file__).resolve().parents[1]
        readers = [path.name for path in bridge.glob("*.py") if path.name != "xl_idle.py"
                   and ("FROM xl_doing" in path.read_text(encoding="utf-8"))]
        self.assertEqual(readers, [])


if __name__ == "__main__":
    unittest.main()

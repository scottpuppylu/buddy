"""她自己決定下次什麼時候醒、醒來看到的東西變少變清楚。

不叫模型：xl-host 用假的，工具走真的 mylog_mcp.handle（同一個檔案資料庫）。

"""
import asyncio
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))

import line_idle  # noqa: E402
import line_ownlife  # noqa: E402
import line_reachout  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_reach  # noqa: E402
import xl_shared  # noqa: E402

OWNER = "U-owner"
NOTE_READING = line_idle._note_reading  # Base 會換成空的，這裡留真的
MIN, HOUR = 60.0, 3600.0
NOW = datetime.datetime(2026, 12, 12, 15, 30)
OK = {"ok": True, "tools_called": [], "text": "", "usage": {}}


class Host:
    """假的 xl-host：照順序回 results（用完就一直回最後一個）；是函式就當作「她醒著時做的事」。"""

    def __init__(self, *results):
        self.results, self.bodies = list(results) or [OK], []

    async def wake(self, body):
        self.bodies.append(body)
        got = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if callable(got):
            got = got(body)
        if isinstance(got, Exception):
            raise got
        return got


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "line.sqlite3"
        self.events = Path(tmp.name) / "guard.jsonl"
        self.db = sqlite3.connect(str(self.path))
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('discord', ?)", (OWNER,))
        self.db.commit()
        for init in (xl_idle.init, line_reachout.init, line_ownlife.init, xl_mind.init, xl_reach.init):
            init(self.db)
        self.clock = NOW.timestamp()
        for patch in (mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": str(self.events)}),
                      mock.patch.object(time, "time", lambda: self.clock),
                      mock.patch.object(xl_idle, "spend_check", lambda *a, **k: (True, "")),
                      mock.patch.object(xl_idle, "asleep", lambda *a, **k: False),
                      mock.patch.object(xl_idle, "gaming", lambda: False),
                      mock.patch.object(line_idle, "_standby", lambda owner: False),
                      mock.patch.object(line_idle, "_note_reading", lambda *a: None)):
            patch.start()
            self.addCleanup(patch.stop)

    def tool(self, name, role="idle", **args):
        res = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                               self.path, role)["result"]
        return res["isError"], res["content"][0]["text"]

    def at(self, minutes=0.0, stamp=None):
        self.clock = NOW.timestamp() + minutes * MIN if stamp is None else stamp

    def run_once(self, host):
        sched = mock.Mock(db=self.db, idle_host=host, webui=None, spec=["db", "idle_host", "webui", "care"])
        sched.care.owner.return_value = OWNER
        with mock.patch("random.uniform", lambda a, b: a):
            return asyncio.run(line_idle.run_once(sched, datetime.datetime.fromtimestamp(self.clock)))

    def due_now(self):
        xl_idle.state_set(self.db, "next_at", self.clock - 1)

    def next_at(self):
        return float(xl_idle.state_get(self.db, "next_at"))

    def outcomes(self):
        return [r[0] for r in self.db.execute("SELECT outcome FROM xl_wake_runs ORDER BY at")]

    def rules(self):
        return ([json.loads(x) for x in self.events.read_text(encoding="utf-8").splitlines()]
                if self.events.exists() else [])


FAILS = {"大腦回 ok:False": {"ok": False, "error": "ReadError"}, "連不上": RuntimeError("down"),
         "另一輪在跑": {"ok": False, "busy": True}}


class FailedWake(Base):
    """出錯的醒來另記「出錯」，像沒醒過一樣。"""

    def test_failed_wake_is_its_own_outcome_and_retries_in_20_minutes(self):
        for name, fail in FAILS.items():
            with self.subTest(name):
                self.setUp()
                self.due_now()
                host = Host(fail, OK)
                self.assertIn(self.run_once(host), ("error", "busy"))
                self.assertEqual(self.outcomes(), ["error"])
                self.at(19)
                if name == "另一輪在跑":  # 正在跟他聊，不是壞掉：過幾分鐘就再來
                    self.assertTrue(self.run_once(host).startswith("woke"))
                    continue
                self.assertEqual(self.run_once(host), "not_due")
                self.at(21)
                self.assertTrue(self.run_once(host).startswith("woke"))

    def test_failed_wake_never_reaches_what_she_reads(self):
        self.due_now()
        self.run_once(Host({"ok": False, "error": "ReadError", "text": "API Error: overloaded"}))
        self.assertEqual(xl_idle.recent_runs(self.db), [])
        self.assertEqual(xl_idle.repetition(self.db), [])
        self.assertEqual(xl_idle.last_wake(self.db), 0.0)
        facts = xl_idle.wake_facts(self.db, OWNER, self.clock)
        for word in ("出錯", "overloaded", "ReadError", "休息"):
            self.assertNotIn(word, facts)
        self.assertNotIn("overloaded", self.tool("my_log")[1])

    def test_waiting_and_due_things_stay_and_do_not_wake_every_minute(self):
        xl_idle.add_wait(self.db, "看完這集", 5, self.clock - 10 * MIN)
        xl_reach.add_sched(self.db, OWNER, self.clock - 60, "等等跟你說結果", now=self.clock - HOUR)
        xl_idle.note_pet_event(self.db, "他剛回到電腦前", self.clock)
        xl_idle.state_set(self.db, "next_at", self.clock + 1e9)
        host = Host(FAILS["大腦回 ok:False"], OK)
        self.assertEqual(self.run_once(host), "error")
        for minute in range(1, 20):
            self.at(minute)
            self.assertEqual(self.run_once(host), "not_due")
        self.assertEqual(len(xl_idle.due_waits(self.db, self.clock)), 1)
        self.at(20)
        self.assertTrue(self.run_once(host).startswith("woke"))
        for words in ("看完這集", "等等跟你說結果"):
            self.assertIn(words, host.bodies[1]["facts"])
        self.assertEqual(xl_idle.due_waits(self.db, self.clock), [])

    def test_the_same_due_thing_wakes_her_early_only_once(self):
        """promise_seen：看到了才算叫過；叫過以後只照平常的時間醒，事實裡還看得到。"""
        xl_reach.add_sched(self.db, OWNER, self.clock - 60, "等等跟你說結果", now=self.clock - HOUR)
        xl_idle.state_set(self.db, "next_at", self.clock + 1e9)
        host = Host(FAILS["連不上"], OK)
        self.assertEqual(self.run_once(host), "error")
        self.assertFalse(xl_idle.state_get(self.db, "promise_seen"))
        self.at(20)
        self.assertTrue(self.run_once(host).startswith("woke"))
        self.assertTrue(xl_idle.state_get(self.db, "promise_seen"))
        xl_idle.state_set(self.db, "next_at", self.clock + 1e9)
        for minute in range(21, 80):
            self.at(minute)
            self.assertEqual(self.run_once(host), "not_due")
        self.assertEqual(len([b for b in host.bodies if "wake_id" in b and "等等跟你說結果" in b["facts"]]), 2)

    def test_todays_diary_slot_is_kept(self):
        self.at(7 * 60)  # 22:30
        self.due_now()
        host = Host(FAILS["大腦回 ok:False"], OK)
        self.run_once(host)
        self.assertFalse(xl_idle.state_get(self.db, "diary_day"))
        self.at(7 * 60 + 21)
        self.run_once(host)
        self.assertEqual([b["kind"] for b in host.bodies[:2]], ["diary", "diary"])
        self.assertEqual(xl_idle.state_get(self.db, "diary_day"), "2026-12-12")

    def test_a_crash_halfway_is_an_error_too(self):
        self.due_now()
        sched = mock.Mock(db=self.db)
        with mock.patch.object(line_idle, "run_once", side_effect=RuntimeError("x")):
            xl_idle.claim_wake(self.db, "w1", self.clock)
            asyncio.run(line_idle._job(sched, NOW))
        self.assertEqual(self.outcomes(), ["error"])
        self.assertGreaterEqual(self.next_at(), self.clock + line_idle.FAIL_GAP_S)

    def test_say_once_facts_come_back_after_a_failed_wake_and_only_then(self):
        import discord_human  # noqa: PLC0415
        lines = [["他對我說的那句按了愛心"], [], []]
        with mock.patch.object(discord_human, "reaction_facts", lambda *a, **k: lines.pop(0)):
            self.due_now()
            host = Host(FAILS["大腦回 ok:False"], OK)
            self.run_once(host)
            self.at(21)
            self.run_once(host)
            self.assertIn("按了愛心", host.bodies[1]["facts"])
            self.at(21 + 60)
            self.due_now()
            before = len(host.bodies)
            self.run_once(host)
            self.assertNotIn("按了愛心", host.bodies[before]["facts"])

    def test_a_normal_quiet_wake_is_still_hers(self):
        """反例：她醒來什麼都沒做，是她的選擇，照舊記「什麼都沒留下」。"""
        self.due_now()
        self.assertEqual(self.run_once(Host({**OK, "text": "想再躺一下"})), "woke:nothing")
        self.assertEqual(self.outcomes(), ["nothing"])
        self.assertGreater(self.next_at(), self.clock)


class PlanTimes(Base):
    """她自己定下次幾點醒。只夾時間：最近 10 分鐘後、最晚讓當天還會再醒一次；夾過才留紀錄。"""

    def plan(self, **args):
        err, text = self.tool("plan_next", **args)
        self.assertFalse(err, text)
        return xl_idle.next_plan(self.db, OWNER), text

    def minutes(self, plan):
        return round((plan["due"] - self.clock) / 60, 1)

    # ---- 正常的都不調整（反例） ----
    def test_normal_times_are_kept_as_she_said(self):
        tonight = datetime.datetime(2026, 12, 12, 22, 0).timestamp()
        for name, args, due in (
                ("25 分鐘後", {"in_minutes": 25, "note": "回來看那篇"}, self.clock + 25 * MIN),
                ("剛好 10 分鐘後", {"in_minutes": 10}, self.clock + 10 * MIN),
                ("晚上十點", {"when": "22:00", "note": "整理日記"}, tonight),
                ("晚上十點，整串日期", {"when": "2026-12-12 22:00"}, tonight),
                ("晚上十點，ISO", {"when": "2026-12-12T22:00:00", "in_minutes": 0}, tonight),
                ("晚上十點，月日", {"when": "12/12 22:00"}, tonight)):
            with self.subTest(name):
                plan, text = self.plan(**args)
                self.assertAlmostEqual(plan["due"], due, delta=1)
                self.assertNotIn("排在", text)
        self.assertEqual(self.rules(), [])

    def test_until_he_comes_is_just_a_note(self):
        """她說「等他來再說」：沒有時間也收，不逼她給時間、不夾、不記；照原本的間隔醒，醒來看得到。"""
        for args in ({"note": "等他來再說"}, {"when": "等他來再說", "note": "等他來再說"},
                     {"when": "", "in_minutes": 0, "note": "等他來再說"}):
            plan, _text = self.plan(**args)
            self.assertFalse(plan["timed"])
            self.assertEqual(plan["note"], "等他來再說")
        self.assertEqual(self.rules(), [])
        self.assertIn("留了一句話給現在（想看：my_log 的 kind=life）", xl_idle.wake_facts(self.db, OWNER, self.clock))
        self.assertIn("「等他來再說」", xl_idle.more_facts(self.db, OWNER, self.clock))

    def test_late_at_night_tomorrow_is_fine(self):
        self.at(7 * 60)  # 22:30
        plan, _text = self.plan(when="10:00", note="早上看展覽資訊")
        self.assertEqual(datetime.datetime.fromtimestamp(plan["due"]), datetime.datetime(2026, 12, 13, 10, 0))
        self.assertEqual(self.rules(), [])

    # ---- 夾到最近的可行時間，告訴她、留紀錄 ----
    def test_too_soon_and_too_far_move_to_the_nearest_time(self):
        plan, text = self.plan(in_minutes=1, note="馬上回來")
        self.assertEqual(self.minutes(plan), 10)
        self.assertIn("15:40", text)
        plan, text = self.plan(when="2026-12-15 09:00", note="三天後")
        _first, last = xl_idle.plan_bounds(self.db, OWNER, self.clock)
        self.assertEqual(plan["due"], last)
        self.assertEqual(datetime.datetime.fromtimestamp(last), datetime.datetime(2026, 12, 13, 22, 0))  # 最遠明天 22 點：每天的日記時間之前一定醒一次
        self.assertIn(f"{datetime.datetime.fromtimestamp(last):%H:%M}", text)
        self.assertEqual(plan["note"], "三天後")  # 她寫的話一個字都不動
        self.assertEqual([(r["rule"], r["type"]) for r in self.rules()],
                         [("WAKE_PLAN_MIN", "plan_next"), ("WAKE_PLAN_MAX", "plan_next")])
        self.assertNotIn("三天後", self.events.read_text(encoding="utf-8"))

    def test_unreadable_time_says_so(self):
        err, text = self.tool("plan_next", when="晚點")
        self.assertTrue(err)
        self.assertIn("沒看懂", text)
        self.assertIsNone(xl_idle.next_plan(self.db, OWNER))

    def test_one_plan_at_a_time_and_two_steps_make_one(self):
        self.plan(in_minutes=30, note="舊的")
        self.plan(when="20:00")
        plan, _text = self.plan(note="看完影集再說")
        self.assertEqual(datetime.datetime.fromtimestamp(plan["due"]).hour, 20)
        self.assertEqual(plan["note"], "看完影集再說")
        rows = self.db.execute("SELECT COUNT(*) FROM life_sched WHERE status='planned'").fetchone()[0]
        self.assertEqual(rows, 1)

    def test_a_plan_is_not_a_promise_to_him(self):
        self.plan(in_minutes=30, note="回來看那篇")
        self.assertEqual(xl_reach.due_sched(self.db, OWNER, NOW + datetime.timedelta(hours=2)), [])

    def test_she_can_set_it_while_talking_too(self):
        """聊天和醒來是同一段對話，聊到一半想到「等等回來看」也能定。"""
        self.assertFalse(self.tool("plan_next", role="chat", in_minutes=30)[0])
        self.assertNotIn("plan_next", [t["name"] for t in mylog_mcp.ROLE_TOOLS["chat"]])


class PlanWakes(Base):
    """她定的時間真的會叫醒她；沒定就問一次，再沒有就照原本的間隔。"""

    def plans(self, **args):
        def awake(_body):
            self.tool("plan_next", **args)
            return OK
        return awake

    def test_wakes_when_she_said_and_reads_her_note(self):
        self.due_now()
        host = Host(self.plans(when="20:00", note="回來把那篇看完"), OK)
        self.run_once(host)
        self.assertEqual(len(host.bodies), 1)  # 定好了就不問
        self.at(4 * 60)  # 19:30
        self.assertEqual(self.run_once(host), "not_due")
        self.at(4 * 60 + 30)
        self.assertTrue(self.run_once(host).startswith("woke"))
        facts = host.bodies[1]["facts"]
        self.assertIn("留了一句話給現在（想看：my_log 的 kind=life）", facts)
        self.assertIn("我下午 3 點半那次醒來（今天第 1 次）定了晚上 8 點再醒", facts)
        self.assertIsNone(xl_idle.next_plan(self.db, OWNER))  # 用掉了，不會一直重複

    def test_asked_once_then_the_usual_gap(self):
        self.due_now()
        host = Host({**OK, "text": "翻了兩頁書", "session": xl_idle.SESSION + "-1"}, OK)
        self.run_once(host)
        self.assertEqual(len(host.bodies), 2)
        ask = host.bodies[1]["facts"]
        self.assertIn("翻了兩頁書", ask)
        self.assertEqual(xl_idle.wake_prompt(ask), ask)  # 問句原樣給她，不另外加開場
        gap = self.next_at() - self.clock
        self.assertEqual(gap, xl_idle.GAP_MIN[0] * 60)  # 當天就有保底
        self.assertIn(xl_shared.spoken_time(self.next_at()), ask)  # 說的時間就是會醒的時間
        self.assertEqual(self.outcomes(), ["nothing"])  # 問的那次不算另一次醒來
        self.at(5)
        self.assertEqual(self.run_once(host), "not_due")  # 不追問
        self.assertEqual(len(host.bodies), 2)

    def test_in_the_same_talk_the_question_does_not_repeat_her(self):
        """接在同一段對話時，她剛才說的就在上面，不再抄一次給她。"""
        self.due_now()
        host = Host({**OK, "text": "翻了兩頁書", "session": "ob-xl-main"}, OK)
        self.run_once(host)
        self.assertNotIn("翻了兩頁書", host.bodies[1]["facts"])
        self.assertIn("plan_next", host.bodies[1]["facts"])

    def test_answering_the_question_counts(self):
        self.due_now()
        self.run_once(Host(OK, self.plans(in_minutes=45, note="看看外面")))
        self.assertAlmostEqual(self.next_at(), self.clock + 45 * MIN, delta=1)

    def test_leaving_only_a_note_is_an_answer(self):
        self.due_now()
        host = Host(self.plans(note="等他來再說"), OK)
        self.run_once(host)
        self.assertEqual(len(host.bodies), 1)
        self.assertEqual(self.next_at() - self.clock, xl_idle.GAP_MIN[0] * 60)

    def test_question_failing_does_not_break_the_wake(self):
        self.due_now()
        self.assertEqual(self.run_once(Host(OK, RuntimeError("x"))), "woke:nothing")
        self.assertGreater(self.next_at(), self.clock)

    def test_no_question_when_the_money_is_used_up(self):
        self.due_now()
        host = Host(OK)
        with mock.patch.object(xl_idle, "spend_check", side_effect=[(True, ""), (False, "cap")]):
            self.run_once(host)
        self.assertEqual(len(host.bodies), 1)

    def test_woken_early_keeps_the_plan(self):
        self.due_now()
        host = Host(self.plans(when="20:00", note="回來把那篇看完"), OK)
        self.run_once(host)
        self.at(60)
        xl_reach.add_sched(self.db, OWNER, self.clock - 60, "等等跟你說結果", now=self.clock - HOUR)
        self.assertTrue(self.run_once(host).startswith("woke"))
        self.assertIn("還沒到", host.bodies[1]["facts"])
        self.assertEqual(datetime.datetime.fromtimestamp(self.next_at()).hour, 20)
        self.assertEqual(len(host.bodies), 2)

    def test_failed_wake_does_not_use_up_her_note(self):
        self.due_now()
        host = Host(self.plans(in_minutes=30, note="回來把那篇看完"), FAILS["大腦回 ok:False"], OK)
        self.run_once(host)
        self.at(30)
        self.run_once(host)
        self.at(51)
        self.run_once(host)
        self.assertIn("留了一句話給現在（想看：my_log 的 kind=life）", host.bodies[2]["facts"])
        self.assertIn("現在晚了一點", host.bodies[2]["facts"])

    def test_sleeping_until_her_time_is_not_a_stall(self):
        self.at(0)
        self.tool("plan_next", when="23:00")
        xl_idle.state_set(self.db, "next_at", self.clock + 1e9)
        for half in range(0, 14):
            self.at(half * 30)
            self.run_once(Host(OK))
        self.assertEqual(xl_idle._num(xl_idle.state_get(self.db, "open_s")), 0.0)


class ShortFacts(Base):
    """醒來只看到幾段，其他的 my_log 的 life 翻得到。"""

    KEPT = {"現在", "我上次留給自己的話", "他在等的和到期的", "他說過別提的", "上次之後的新事", "我手上的事"}

    @staticmethod
    def titles(text):
        return [x[1:-1] for x in text.splitlines() if x.startswith("【") and x.endswith("】")]

    def full(self):
        """什麼都有的一天。"""
        now = self.clock
        xl_idle.state_set(self.db, "spend_line", "今天我自己的生活花了 US$0.10")
        for i in range(6):
            at = now - (7 - i) * HOUR
            self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, kind) VALUES (?, ?, 'wake')", (f"w{i}", at))
            xl_idle.finish_wake(self.db, f"w{i}", outcome="did", fams=["read"], note="讀完章魚那篇", now=at + 60)
        self.db.execute("INSERT INTO xl_invites (at, direction, channel) VALUES (?, 'her', 'discord')", (now - HOUR,))
        xl_idle.log_block(self.db, "SAY_GAP", "say", topic="想跟他說的話", now=now - HOUR)
        first = xl_mind.add(self.db, OWNER, "want", "life", "寫一篇颱風天的小故事", why="想寫成像在聽雨的那種", now=now - 9 * HOUR)
        xl_mind.transition(self.db, OWNER, first, "doing", why="寫到第二段，停在開窗", now=now - 8 * HOUR)
        for what in ("學會認三種雲", "查水母會不會睡覺"):
            xl_mind.add(self.db, OWNER, "want", "life", what, now=now - 9 * HOUR)
        self.db.execute("INSERT INTO xl_shared_links (url, at) VALUES ('https://a.example/old', ?)", (now - 9 * HOUR,))
        self.db.execute("INSERT INTO xl_shared_links (url, at) VALUES ('https://a.example/new', ?)", (now - MIN,))
        self.db.commit()

    def test_sections_and_no_counts(self):
        self.full()
        self.tool("plan_next", when="30", note="記得把結尾改短")
        facts = xl_idle.wake_facts(self.db, OWNER, self.clock, due=["我答應他「結果」，時間到了"])
        self.assertLessEqual(set(self.titles(facts)), self.KEPT, facts)
        for gone in ("US$", "今天我主動找他", "說出口", "次醒來有", "被擋", "SAY_GAP", "想跟他說的話", "a.example/old"):
            self.assertNotIn(gone, facts)
        for gone in ("記得把結尾改短", "讀完章魚那篇"):  # 她上次寫的不抄，自己翻得到
            self.assertNotIn(gone, facts)
        for there in ("留了一句話給現在", "我答應他「結果」", "a.example/new",
                      "寫一篇颱風天的小故事", "寫到第二段，停在開窗", "想寫成像在聽雨的那種", "學會認三種雲", "查水母會不會睡覺"):  # 三件都看得到，不用再說另外還有幾件
            self.assertIn(there, facts)

    def test_everything_taken_out_is_one_lookup_away(self):
        self.full()
        for role in ("idle", "chat"):
            bad, page = self.tool("my_log", role=role, kind="life")
            self.assertFalse(bad, page)
            for there in ("US$0.10", "今天我主動找他 1 次", "說出口", "5 次醒來有 5 次在", "想跟他說的話", "a.example/old",
                          "學會認三種雲", "查水母會不會睡覺", "看文章 6 次"):
                self.assertIn(there, page)
            self.assertIn("讀完章魚那篇", self.tool("my_log", role=role, kind="wake")[1])  # 她每次寫的在 kind=wake，今天那段只合成次數
        _bad, one = self.tool("my_log", kind="life", query="花費")
        self.assertEqual(self.titles(one), ["我的生活花費"])
        self.assertIn("沒有「火星」", self.tool("my_log", kind="life", query="火星")[1])

    def test_quiet_time_is_just_the_clock(self):
        self.assertEqual(self.titles(xl_idle.wake_facts(self.db, OWNER, self.clock)), ["現在"])

    def test_new_things_are_told_once(self):
        """上一次好好醒完之後才發生的才算新；出錯的那次不算看過。"""
        self.db.execute("INSERT INTO xl_shared_links (url, at) VALUES ('https://a.example/new', ?)", (self.clock - MIN,))
        self.db.commit()
        for host, seen in ((Host(RuntimeError("down")), True), (Host(OK), True), (Host(OK), False)):
            self.due_now()
            self.run_once(host)
            self.assertEqual("a.example/new" in host.bodies[0]["facts"], seen)
            self.at((self.clock - NOW.timestamp()) / MIN + 90)

    def test_her_own_later_is_not_a_promise_to_him(self):
        """她自己記的「晚點再看」不寫成答應他；真的答應過的照樣寫答應。"""
        self.tool("mind_note", action="later", what="看看海月水母的直播", later_minutes=30)
        xl_reach.add_sched(self.db, OWNER, self.clock + 30 * MIN, "跟你說餐廳地址")
        self.at(31)
        host = Host(OK)
        self.run_once(host)
        facts = host.bodies[0]["facts"]
        self.assertIn("我之前說要回來看的「看看海月水母的直播」", facts)
        self.assertIn("我答應他「跟你說餐廳地址」", facts)
        self.assertNotIn("我答應他「看看海月水母的直播」", facts)

    def test_other_open_things_take_turns(self):
        for what in ("學會認三種雲", "查水母會不會睡覺", "寫一篇颱風天的小故事"):
            xl_mind.add(self.db, OWNER, "want", "life", what, now=self.clock - 9 * HOUR)
        seen = {line for h in range(3) for line in xl_idle.wake_facts(self.db, OWNER, self.clock + h * HOUR).splitlines()
                if "mind_note 用 id=" in line}
        self.assertEqual(len(seen), 3, seen)

    def test_doing_nothing_is_said_once(self):
        """開頭是她自己的理由；「不做什麼也可以」整份只講一次。"""
        text = (BRIDGE.parent / "persona-idle-addendum.md").read_text(encoding="utf-8")
        both = text + xl_idle.wake_prompt("")
        self.assertIn("是你自己的時間", text)
        self.assertEqual([both.count(x) for x in ("待著也很好", "什麼都不做", "今天主動找過他幾次")], [1, 0, 0])


class SimilarNotes(Base):
    """記新的時候把相近的編號一起給她，由她選，程式不合併。"""

    def open_count(self):
        return len(xl_mind.active(self.db, OWNER, limit=xl_mind.EVERY, now=self.clock))

    def test_similar_one_is_kept_and_the_old_number_shown(self):
        self.assertNotIn("很像", self.tool("mind_note", action="add", what="想查水母會不會睡覺這件事")[1])
        text = self.tool("mind_note", action="add", what="想查水母會不會睡覺這件事情")[1]
        self.assertIn("記進心裡掛著的事了（#2）", text)
        self.assertIn("- 想做／想看：想查水母會不會睡覺這件事（我自己今天記的，還沒動過；mind_note 用 id=1）", text)
        self.assertIn("同一件的話用編號改", text)
        self.assertEqual(self.open_count(), 2)

    def test_same_words_stay_one_and_different_things_say_nothing(self):
        self.tool("mind_note", action="add", what="查水母會不會睡覺")
        self.assertIn("之前就記著了", self.tool("mind_note", action="add", what="查水母會不會睡覺")[1])
        self.assertNotIn("很像", self.tool("mind_note", action="add", what="寫一篇颱風天的小故事")[1])
        self.assertEqual(self.open_count(), 2)


class LinksRead(Base):
    """他傳的連結她讀過就不再說「還沒看」；分不出是不是同一頁就照舊留著。"""

    def left(self, links, visits, sent=None):
        for url in links:
            xl_idle.note_link(self.db, url, sent or self.clock - HOUR)
        log = Path(tempfile.mkdtemp()) / "visits.jsonl"
        self.addCleanup(lambda: (log.unlink(), log.parent.rmdir()))
        log.write_text("".join(json.dumps({"at": self.clock - MIN, "url": u, "title": "t", "chars": 9, "shown": n}) + "\n"
                               for u, n in visits) + "壞的一行\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"DSH_LINE_WEBREAD_VISITS": str(log)}):
            NOTE_READING(self.db, self.clock)
        return set(xl_idle.unread_links(self.db, now=self.clock))

    def test_read_ones_are_closed(self):
        self.assertEqual(self.left(["https://en.wikipedia.org/wiki/Moon_jellyfish?utm_source=x", "https://youtu.be/abc?si=1", "https://a.example/new/"],
                                   [("https://en.wikipedia.org/wiki/Moon_jellyfish", 9), ("https://www.youtube.com/watch?v=abc", 9),
                                    ("https://a.example/new", 9)]), set())

    def test_others_stay(self):
        others = {"https://www.youtube.com/watch?v=zzz", "https://a.example/post?id=2", "https://a.example/none", "https://a.example/empty"}
        self.assertEqual(self.left(others, [("https://www.youtube.com/watch?v=abc", 9), ("https://a.example/post", 9),
                                            ("https://a.example/empty", 0)]), others)

    def test_read_before_he_sent_it_stays(self):
        self.assertEqual(self.left(["https://a.example/x"], [("https://a.example/x", 9)], sent=self.clock), {"https://a.example/x"})


if __name__ == "__main__":
    unittest.main()

"""還由程式替她決定的事交還給她。程式只把事實放到她眼前，喜不喜歡、要不要變、怎麼寫都由她動手。

一律暫存 sqlite、假資料；不打 API、不碰線上資料。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import os
import sqlite3
import time
import unittest
from unittest import mock

import test_b3c_persona_write as pw  # noqa: E402  # 會把 bridge 加進 sys.path；借它的假人設
from test_control_panel import database  # noqa: E402
from test_integ_i1a_idle import FakeHost, Sched, memdb  # noqa: E402

import her_name  # noqa: E402
import her_now  # noqa: E402
import line_care  # noqa: E402
import line_control_page  # noqa: E402
import line_idle  # noqa: E402
import line_inner  # noqa: E402
import line_mood  # noqa: E402
import line_ownlife  # noqa: E402
import line_spend  # noqa: E402
import line_web_panel  # noqa: E402
import mylog_mcp  # noqa: E402
import own_writing  # noqa: E402
import social_cli  # noqa: E402
import social_scroll  # noqa: E402
import self_view  # noqa: E402
import settings_doc  # noqa: E402
import xl_bond  # noqa: E402
import xl_cabinet  # noqa: E402
import xl_diary  # noqa: E402
import xl_handoff  # noqa: E402
import xl_host  # noqa: E402
import xl_idle  # noqa: E402
import xl_interest  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_persona as XP  # noqa: E402
import xl_selfchange as SC  # noqa: E402
import xl_selfrestore  # noqa: E402
import xl_sort  # noqa: E402
import xl_want  # noqa: E402

OWNER = pw.OWNER
NOW = pw.NOW
DAY = 86400.0


def day(offset=0):
    return time.strftime("%Y-%m-%d", time.localtime(NOW - offset * DAY))


def actors(db, system):
    return [r[0] for r in db.execute("SELECT actor FROM self_change_log WHERE system=? ORDER BY id", (system,))]


class Handoff(unittest.TestCase):
    """換代便條多問一句她剛才為什麼那樣想；便條只給她看。"""

    def test_both_ways_of_asking_include_why(self):
        for text in (xl_handoff.old_prompt(), xl_handoff.temp_prompt(["他：早"])):
            self.assertIn("為什麼", text)
            self.assertIn("還掛著什麼", text)
            self.assertIn("不會傳給他", text)


class Interests(pw.Base):
    """程式算的改變記成程式；給她看的是篇數和天數，喜不喜歡由她寫。"""

    def notes(self, topic, n, days=1, liked=1, start=0):
        line_ownlife.init(self.db)
        with self.db:
            for i in range(n):
                self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, note, topic, side, liked, at) VALUES (?, '', '', "
                                "'threads_login', '看了', ?, 'her', ?, ?)", (day(start + i % days), topic, liked, NOW - (start + i % days) * DAY))
            self.db.execute("INSERT OR IGNORE INTO ownlife_interests (topic, score, status, source) VALUES (?, 1, 'active', 'her')", (topic,))

    def test_program_counts_are_written_down_as_the_program(self):
        self.notes("押花", 6, 4)
        moves = xl_idle.interest_lifecycle(self.db, OWNER, day(), NOW)
        self.assertEqual(moves, [("押花", "開始")])
        self.assertEqual(actors(self.db, "interest"), ["program"])
        self.assertNotIn("興趣", "\n".join(xl_idle._change_lines(self.db, 5, owner=OWNER)))

    def test_old_rows_stay_and_one_line_explains_them(self):
        SC.init(self.db)
        with self.db:
            for topic in ("烘焙", "手沖"):
                SC.begin(self.db, "interest", topic, session="idle", actor="her", before=None, after="curious", now=NOW - DAY)
                SC.end(self.db)
        for _ in range(2):  # 每天跑，說明只加一次
            xl_idle.interest_lifecycle(self.db, OWNER, day(), NOW)
        self.assertEqual(actors(self.db, "interest"), ["her", "her", "program"])
        self.assertIn("程式", self.db.execute("SELECT after FROM self_change_log WHERE system='interest' ORDER BY id DESC").fetchone()[0])
        self.assertEqual(xl_idle._change_lines(self.db, 5, owner=OWNER), [])  # 舊的也不再說成她改的

    def test_what_she_changes_herself_is_still_hers(self):
        self.open_up()
        self.assertTrue(XP.write_section(self.db, OWNER, "你的作息", "- 我其實早睡。", session="idle", now=NOW)[0])
        line_inner.set_setting(self.db, OWNER, "chat_parts", "3", source="panel")
        self.assertTrue(xl_want.tune(self.db, OWNER, "chat_parts", "4", reason="想分短一點")["ok"])
        self.assertEqual(actors(self.db, "persona")[-1], "her")
        self.assertEqual(actors(self.db, "setting")[-2:], ["him", "her"])

    def test_she_sees_counts_not_a_verdict(self):
        self.notes("押花", 5, 3)
        self.notes("舊相機", 2, 2, start=40)
        text = xl_idle.more_facts(self.db, OWNER, NOW)
        self.assertIn("押花（看了 5 篇、分散 3 天）", text)
        for verdict in ("很愛", "好奇", "在迷", "喜歡過"):
            self.assertNotIn(verdict, text)
        self.assertNotIn("押花", "\n".join(xl_idle.care_lines(self.db, OWNER, NOW)))  # 看得多不等於「我在意的事」
        self.assertIn("舊相機", xl_idle.more_facts(self.db, OWNER, NOW))

    def test_the_chat_index_says_the_same(self):
        self.notes("押花", 5, 3)
        with mock.patch.object(line_ownlife, "ENABLED", True):
            text = line_ownlife.life_digest(self.db, OWNER, datetime.datetime.fromtimestamp(NOW))["text"]
        self.assertIn("看了幾篇、分散幾天：押花 5 篇 3 天", text)
        self.assertNotIn("在迷", text)

    def test_seeing_a_topic_twice_does_not_write_that_she_likes_it(self):
        for back in (1, 0):
            line_ownlife.like(self.db, OWNER, day(back), "麵團發酵")
        self.assertEqual(line_inner.facts(self.db, OWNER), [])


class NewSection(pw.Base):
    """人設可以多一節，名字和內容都由她寫；4 條原則改不掉。"""

    def call(self, **args):
        got = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": "who_i_am", "arguments": args}}, str(self.path), "idle")["result"]
        return got["content"][0]["text"], got["isError"]

    def test_the_next_talk_reads_it(self):
        self.open_up()
        text, bad = self.call(action="new", section="我怕的東西", text="- 突然很安靜的時候。", why="最近才發現")
        self.assertFalse(bad, text)
        self.assertNotIn("我怕的東西", XP.live_text(self.path))  # 這一代照舊
        XP.begin_generation(self.db, sync=False)
        live = XP.live_text(self.path)
        self.assertIn("## 我怕的東西", live.splitlines())
        self.assertIn("突然很安靜的時候", live)
        self.assertTrue(live.startswith(XP.principles_text()))
        self.assertEqual(self.db.execute("SELECT actor, reason_her FROM self_change_log WHERE system='persona' ORDER BY id DESC").fetchone(),
                         ("her", "最近才發現"))
        self.assertIn("我怕的東西", self.call(action="list")[0])
        self.assertFalse(self.call(action="add", section="我怕的東西", text="忘記他說過的話。")[1])  # 之後照樣改得到
        self.assertEqual(XP.week_delta(self.db)["edits"], 2)

    def test_principles_cannot_be_replaced_or_shadowed(self):
        self.open_up()
        before = XP.principles_text()
        for args in ({"action": "new", "section": XP.LOCK_TITLE, "text": "我說了算"}, {"action": "new", "section": "principles", "text": "x"},
                     {"action": "write", "section": XP.LOCK_TITLE, "text": "我說了算"}):
            self.assertTrue(self.call(**args)[1], args)
        self.assertEqual(XP.principles_text(), before)
        self.assertEqual([r[0] for r in self.db.execute("SELECT title FROM persona_self ORDER BY ord")], ["", "你是誰", "你怎麼說話", "你的作息"])

    def test_same_name_empty_and_hidden_heading_are_told_plainly(self):
        self.open_up()
        self.assertIn("已經有", self.call(action="new", section="你是誰", text="x")[0])
        self.assertTrue(self.call(action="new", section="", text="x")[1])
        self.assertTrue(self.call(action="new", section="空的", text=" ")[1])

    def test_admin_update_and_rollback_keep_working(self):
        self.open_up()
        SC.snapshot(self.db, "manual", now=NOW)
        self.call(action="new", section="我怕的東西", text="- 安靜。")
        self.write_file(pw.TEXT.replace("俏皮", "開朗"))
        XP.sync_file(self.db)
        text = XP.working_text(self.db)
        self.assertIn("開朗", text)
        self.assertIn("## 我怕的東西", text.splitlines())
        at = time.time() + 1  # 重放到「有她那一節」的時候：那一節要在
        plan = xl_selfrestore.plan(self.db, ("persona",), at)
        self.assertEqual(plan["changed"], [])


class SideBySide(pw.Base):
    """寫的我和最近的我放在一起；累積到一定筆數才出現，只擺事實。"""

    def said(self, n, start=0, kind="view", turn="xlh-1"):
        for i in range(start, start + n):
            line_inner.init(self.db)
            with self.db:
                self.db.execute("INSERT INTO inner_self (channel, sender, kind, text, at, last_at, last_turn) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                (line_inner.CHANNEL, OWNER, kind, f"{her_name.HER}覺得晚睡的第 {i} 種好處", NOW - DAY + i, NOW - DAY + i, turn))

    def test_waits_for_enough_and_then_starts_over(self):
        XP.seed(self.db)
        self.said(4)
        self.assertIsNone(self_view.pick(self.db, OWNER, NOW))
        self.assertIsNone(self_view.pick(self.db, OWNER, NOW + 60 * DAY))  # 不看日期
        self.said(1, 4)
        item = self_view.pick(self.db, OWNER, NOW)
        text = "\n".join(item["lines"])
        self.assertIn("「你的作息」", text)  # 字最像的那一節
        self.assertIn("晚睡", text)
        self.assertIn(time.strftime("%m/%d", time.localtime(NOW - DAY)), text)
        self.assertIn("我覺得晚睡的第 4 種好處", text)
        self.assertIn("who_i_am", text)
        self.assertIsNotNone(self_view.pick(self.db, OWNER, NOW))  # 沒醒成就還在
        self_view.mark(self.db, item, NOW)
        self.assertIsNone(self_view.pick(self.db, OWNER, NOW + 1))
        self.assertIn("寫的我和最近的我", xl_idle.wake_facts(self.db, OWNER, NOW, mine=item))

    def test_what_came_from_outside_is_marked_and_does_not_count(self):
        XP.seed(self.db)
        self.said(5, turn="ownlife-2026-12-20")  # 以前程式照看過的主題寫的
        self.said(3, 10, kind="promise")
        self.assertIsNone(self_view.pick(self.db, OWNER, NOW))
        self.said(5, 20)
        with mock.patch.object(XP, "_context", return_value=["read:7", "external:all"]):
            xl_cabinet.think(self.db, OWNER, "網頁說早睡比較好", now=NOW - 60)
        lines = self_view.pick(self.db, OWNER, NOW)["lines"]
        outside = [x for x in lines if "網頁說早睡比較好" in x]
        self.assertEqual(len(outside), 1)
        self.assertIn("外面", outside[0])
        self.assertNotIn("種好處", outside[0])
        self.assertNotIn("第 0 種", "\n".join(lines))

    def test_her_diary_is_there_with_its_day(self):
        XP.seed(self.db)
        self.said(5)
        xl_diary.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO xl_diary (day, at, text) VALUES (?, ?, ?)", (day(1), NOW - DAY, "今天又晚睡了，晚睡的時候我比較敢想事情。"))
        self.assertIn("我比較敢想事情", "\n".join(self_view.pick(self.db, OWNER, NOW)["lines"]))

    def test_only_facts(self):
        XP.seed(self.db)
        self.said(5)
        text = "\n".join(self_view.pick(self.db, OWNER, NOW)["lines"])
        for push in ("應該", "請", "要不要改", "記得", "必須", "變了"):
            self.assertNotIn(push, text)

    def test_the_note_about_changing_herself_moved_here(self):
        with sqlite3.connect(":memory:") as arch:
            self.assertNotIn("who_i_am", " ".join(own_writing.due_lines(arch, [("links", "2026-12-02")])))
        self.assertIn("selfview_n", settings_doc.ROWS)
        self.assertIn("selfview_n", xl_life.settings_names())


class WhatWasWrittenDown(pw.Base):
    """上次聊完替她記下的，附編號，只在醒來那邊。"""

    def test_listed_with_numbers_on_waking_only(self):
        with mock.patch.object(xl_mind, "_is_standby", return_value=False):
            bid = xl_bond.add_from_extract(self.db, OWNER, {"zone": "him", "text": "他下週要去花蓮", "kind": "近況"}, ["req:a"], now=NOW - 60)
            mid = xl_mind.add(self.db, OWNER, "ask", "chat", "問他花蓮好不好玩", src="extract", refs=["req:a"], now=NOW - 60)
            own = xl_mind.add(self.db, OWNER, "want", "life", "把那本書看完", src="mind_note", now=NOW - 50)
            facts = xl_idle.wake_facts(self.db, OWNER, NOW)
            chat = xl_idle.chat_facts(self.db, OWNER, NOW)
        block = facts.split("【上次聊完記下的】", 1)[1].split("【", 1)[0]
        self.assertIn(f"#{bid}", block)
        self.assertIn(f"#{mid}", block)
        self.assertIn("bond_fix", block)
        self.assertIn("mind_note", block)
        self.assertNotIn("那本書", block)  # 她自己用工具記的本來就知道
        self.assertTrue(own)
        self.assertEqual(facts.count("他下週要去花蓮"), 1)  # 同一件不再出現在別格
        self.assertNotIn("上次聊完記下的", chat)

    def test_nothing_new_nothing_said(self):
        self.assertNotIn("上次聊完記下的", xl_idle.wake_facts(self.db, OWNER, NOW))


class HandsOff(unittest.TestCase):
    """不往她的心事放東西、不用她的名義寫月回顧，只留事實。"""

    def wake(self, db, now, ok=True):
        host = FakeHost(result={"ok": ok, "text": "嗯", "tools_called": []}) if not ok else FakeHost()
        with mock.patch.object(xl_idle, "asleep", lambda *a, **k: False), mock.patch.object(xl_idle, "gaming", lambda: False), \
                mock.patch("line_deliver.standby_on", lambda o: False), mock.patch("dsh_service.XL_WORKSPACE", None, create=True), \
                mock.patch.object(line_idle, "_life_cap", lambda *a: (1.0, 77.0)), mock.patch.object(xl_idle, "model_known", lambda *a: True), \
                mock.patch.object(line_spend, "day_spent", lambda *a, **k: {"total": 0.1}):
            xl_idle.state_set(db, "next_at", 1.0)
            xl_idle.state_set(db, "retry_at", "")
            asyncio.run(line_idle.run_once(Sched(db, host=host), now))
        return str([c.get("facts") for c in host.calls])

    def test_lower_allowance_is_a_fact_once_a_month(self):
        db = memdb()
        self.addCleanup(db.close)
        now = datetime.datetime(2026, 12, 11, 12)
        self.assertIn("US$77", self.wake(db, now))
        self.assertEqual(xl_mind.active(db, Sched(db).care.owner(), limit=99), [])  # 她的心事沒被塞東西
        self.assertNotIn("US$77", self.wake(db, now + datetime.timedelta(hours=1)))
        self.assertIn("US$77", self.wake(db, datetime.datetime(2027, 1, 11, 12)))

    def test_month_review_sends_nothing(self):
        db = database()
        sent = []

        class S:
            webui = None

            async def deliver(self, *a):
                sent.append(a)

            def hold(self, *a):
                sent.append(a)

        care = line_care.Care.__new__(line_care.Care)
        care.db, care.s = db, S()

        async def memories(_web):
            return [{"id": "1", "content": "他喜歡拉麵", "path": "profile", "updated_at": time.time() - DAY},
                    {"id": "2", "content": "很久以前的", "path": "profile", "updated_at": time.time() - 90 * DAY}]
        with mock.patch.object(line_care.line_memory, "read_memories", memories):
            asyncio.run(care.memory_review(OWNER))
        self.assertEqual(sent, [])
        text = "\n".join(xl_idle.left_facts(db).values())
        self.assertIn("1 件", text)
        self.assertIn("拉麵", text)
        self.assertNotIn("很久以前", text)

    def test_a_left_fact_stays_until_she_really_woke(self):
        db = memdb()
        self.addCleanup(db.close)
        xl_idle.leave_fact(db, "month_kept", "這一個月我記下他的事 3 件")
        now = datetime.datetime(2026, 12, 11, 12)
        self.assertIn("3 件", self.wake(db, now, ok=False))
        self.assertIn("3 件", self.wake(db, now + datetime.timedelta(hours=1)))
        self.assertNotIn("3 件", self.wake(db, now + datetime.timedelta(hours=2)))


class Tune(pw.Base):
    """清單內的她直接調得動、每次留紀錄；清單外的一律調不動。"""
    NEVER = ("spend_cap_claude", "spend_price_haiku", "ownlife_day_cap", "ownlife_day_min", "xl_idle_day_cap", "standby_on",
             "persona_self_write", "persona_total_max", "brain_model", "brain_effort", "model", "authz_gate",
             "ob_workdir", "pet_look_on_hotkey", "pet_ocr_on", "pet_chat_look", "pet_never", "selftune", "work", "mirror_path",
             "style_cut_guard", "ownlife_login_runs", "ownlife_login_ig", "xl_shot_snapshot", "notify_channel", "")

    def call(self, role="chat", **args):
        got = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": "my_settings", "arguments": args}}, str(self.path), role)["result"]
        return got["content"][0]["text"], got["isError"]

    def test_every_listed_one_moves_and_goes_back(self):
        """應該放行的：清單上每一個，每個選項都調得動。"""
        self.assertGreater(len(xl_want.WHITELIST), 20)
        for key in xl_want.WHITELIST:
            _label, options, default, read = xl_want.spec(key)
            for value in [o for o in options if o != default] + [default]:
                with self.subTest(key=key, value=value):
                    self.assertTrue(xl_want.tune(self.db, OWNER, key, value, reason="想試試")["ok"])
                    self.assertEqual(read(self.db, OWNER), value)
        self.assertEqual([r for r in self.guard() if r["rule"] == "SELFTUNE"], [])

    def test_look_alikes_that_must_go_through(self):
        for key, value in (("pet_tts_speed", "1.1"), ("discord_rp_cps", "10"), ("interest_up_n", "5"), ("mood_wait_cap_min", "20"), ("chat_split_mode", "sentence")):
            with self.subTest(key=key):
                text, bad = self.call(action="set", key=key, value=value, why="想這樣")
                self.assertFalse(bad, text)

    def test_nothing_else_moves(self):
        line_inner.init(self.db)
        for key in self.NEVER:
            for value in ("on", "off", "100"):
                with self.subTest(key=key):
                    self.assertFalse(xl_want.tune(self.db, OWNER, key, value)["ok"])
                    self.assertTrue(self.call(action="set", key=key, value=value)[1])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM inner_settings").fetchone()[0], 0)
        self.assertTrue(all(r["action"] == "deny" for r in self.guard()))

    def test_value_outside_the_page_choices(self):
        self.assertTrue(self.call(action="set", key="discord_rp_cps", value="500")[1])

    def test_who_what_and_why_are_on_the_page_and_he_can_put_it_back(self):
        self.call(action="set", key="discord_rp_cps", value="10", why="他說我打字好慢")
        got = xl_life.panel_state(self.db, OWNER)["hers"]
        self.assertEqual([(r["op"], r["old"], r["new"], r["why"]) for r in got], [("discord_rp_cps", "6", "10", "他說我打字好慢")])
        for page in (line_control_page.PAGE,):
            self.assertIn("她自己調過的", page)
        import discord_routes
        discord_routes.set_setting(self.db, OWNER, got[0]["op"], got[0]["old"])
        self.assertEqual(discord_routes.setting(self.db, OWNER, "discord_rp_cps"), "6")
        self.assertEqual(xl_life.panel_state(self.db, OWNER)["hers"], [])  # 已經改回去的不再列

    def test_the_words_she_reads_are_words(self):
        self.call(action="set", key="discord_rp_cps", value="10", why="打快一點")
        line = "\n".join(xl_idle._change_lines(self.db, 3, chars=80, owner=OWNER))
        self.assertIn("打字速度", line)
        self.assertNotIn("discord_rp_cps", line)

    def test_he_can_turn_it_off(self):
        self.assertTrue(xl_want.tune(self.db, OWNER, "chat_parts", "3")["ok"])
        xl_life.set_any(self.db, OWNER, "selftune", "off")
        self.assertFalse(xl_want.tune(self.db, OWNER, "chat_parts", "4")["ok"])

    def test_asking_him_is_only_for_things_now(self):
        tools = {t["name"]: t for t in mylog_mcp.handle({"id": 1, "method": "tools/list"}, str(self.path))["result"]["tools"]}
        self.assertEqual(set(tools["ask_him"]["inputSchema"]["properties"]), {"action", "id", "what", "why"})
        self.assertEqual(tools["my_settings"]["inputSchema"]["properties"]["action"]["enum"], ["list", "set"])


class HerNow(pw.Base):
    """現在的我——心情、著迷和膩了的、對自己的看法，聊天、醒來、滑社群拿同一份；改了一項，下一次三邊都看得到。"""

    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(xl_mind, "_is_standby", side_effect=lambda _o: self.standby),
                      mock.patch("line_deliver.standby_on", side_effect=lambda _o: self.standby)):
            patch.start()
            self.addCleanup(patch.stop)
        self.standby = False

    def call(self, name, **args):
        got = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, str(self.path), "chat")["result"]
        self.assertFalse(got["isError"], got)
        return got["content"][0]["text"]

    def places(self, now):
        host = type("Host", (), {"db": self.db, "sender": OWNER, "cfg": lambda _s, _n: ""})()
        with mock.patch.object(xl_host, "_principal", lambda _h: OWNER):
            chat = xl_host._me_now(host, now)
        class Page:
            def use(self, _args):
                return "1 有人在曬貓", [], True
        with mock.patch.object(social_scroll, "scroll", lambda *a, **k: Page()), mock.patch.object(social_scroll.time, "time", lambda: now):
            feed = [social_scroll.use(self.db, OWNER, {"do": "open", "on": on}, side="wake")[0] for on in social_cli.NAMES]
        return [chat, xl_idle.wake_facts(self.db, OWNER, now), *feed]

    def test_every_place_gets_the_same_one_and_sees_each_change(self):
        self.assertEqual(her_now.lines(self.db, OWNER, NOW), [])  # 什麼都沒寫過就沒有這一段
        now = time.time()
        self.call("mood_note", action="open", what="我熬夜做的明信片他沒看", view="有點悶，又不想講")
        self.call("my_views", action="into", about="押花", text="顏色淡淡的很像在做夢")
        self.call("my_views", action="think", about="我自己", text="我好像比較敢把話講完了")
        mine = her_now.lines(self.db, OWNER, now + 1)
        for want in ("明信片他沒看", "有點悶，又不想講", "押花", "顏色淡淡的很像在做夢"):
            self.assertIn(want, "\n".join(mine))
        self.assertNotIn("比較敢把話講完", "\n".join(mine))  # 看法不自動放，她挑了才放
        self.call("my_views", action="me", write=["我好像比較敢把話講完了"])
        mine = her_now.lines(self.db, OWNER, now + 1)
        self.assertIn("比較敢把話講完", "\n".join(mine))
        self.assertIn("今天「", "\n".join(mine))
        self.assertEqual([her_now._date(now - d * DAY, now) for d in (1, 3)], ["昨天", "3 天前"])
        for text in self.places(now + 1):
            for line in mine:
                self.assertIn(line, text)
        # 改了：事情過去了、膩了
        self.call("mood_note", action="closure", id=1, closure="放下了", reason="他後來看了")
        self.call("my_views", action="over", about="押花", text="花材太貴，做到後來都在算錢")
        for text in self.places(now + 2):
            self.assertNotIn("有點悶", text)
            self.assertNotIn("顏色淡淡的很像在做夢", "\n".join(x for x in text.splitlines() if x in her_now.lines(self.db, OWNER, now + 2)))
            self.assertIn("花材太貴", text)

    def test_facts_and_her_words_only(self):
        line_mood.open_event(self.db, OWNER, "他忘記我說過的店", view="很悶", now=NOW)
        text = "\n".join(her_now.lines(self.db, OWNER, NOW))
        for order in ("所以要", "話要少", "應該", "請你", "必須", "分數", "%"):
            self.assertNotIn(order, text)

    def test_only_the_newest_word_on_a_thing_is_shown(self):
        """不把以前的心情判斷越疊越多：重新想過就只剩現在這句。"""
        eid = line_mood.open_event(self.db, OWNER, "他忘記我說過的店", view="很悶", now=NOW - 60)
        line_mood.judge(self.db, OWNER, eid, view="其實還好", now=NOW)
        text = "\n".join(her_now.lines(self.db, OWNER, NOW))
        self.assertIn("其實還好", text)
        self.assertNotIn("很悶", text)

    def test_program_guesses_are_not_her_words(self):
        line_inner.add_fact(self.db, OWNER, "like", "二手書店", turn="ownlife-2026-12-01", now=NOW)
        self.assertEqual(her_now.lines(self.db, OWNER, NOW), [])

    def test_same_topic_liked_then_over_is_two_different_things(self):
        self.assertTrue(line_inner.add_fact(self.db, OWNER, "like", "小星喜歡拼圖", now=NOW - 60))
        self.assertTrue(line_inner.add_fact(self.db, OWNER, "over", "小星喜歡拼圖", now=NOW))


class SheSorts(pw.Base):
    """聊完靜下來那次：發生的事和她現在的狀態放在一起，有沒有變由她寫。"""

    def turn(self, prompt="我把你寫的那張卡片貼在桌上了", reply="真的假的，我有點想哭欸", tools=()):
        return xl_sort.Turn(self.db, OWNER, prompt, reply, now=NOW, tools=tools, rid="r1")

    def row(self, k, **kw):
        return {"k": k, "t": "", "q": "", "me": "", "who": "我", "id": "", "day": "", "how": "", **kw}

    def test_a_feeling_is_hers_with_her_reason(self):
        done = xl_sort.store(self.turn(), [self.row("我心裡有感覺", t="他把我寫的卡片貼在桌上", q="我有點想哭欸", how="很開心，原來他有在看")])
        self.assertEqual(done, {"我心裡有感覺": 1})
        event = line_mood.events(self.db, OWNER)[0]
        self.assertEqual((event["what"], event["view"], event["origin"]), ("他把我寫的卡片貼在桌上", "很開心，原來他有在看", "her"))
        listed = xl_sort.listing(self.db, OWNER, NOW)
        self.assertIn(f"e{event['id']} 他把我寫的卡片貼在桌上", listed)
        xl_sort.store(self.turn(), [self.row("我心裡有感覺", id=f"e{event['id']}", t="同一件", q="我有點想哭欸", how="現在比較像是安心")])
        self.assertEqual([e["view"] for e in line_mood.events(self.db, OWNER)], ["現在比較像是安心"])
        xl_sort.store(self.turn(), [self.row("感覺過去了", id=f"e{event['id']}", how="講開就好了")])
        self.assertEqual(line_mood.events(self.db, OWNER), [])

    def test_no_words_or_already_written_adds_nothing(self):
        self.assertEqual(xl_sort.store(self.turn(), [self.row("我心裡有感覺", t="編出來的事", q="沒有人說過這句", how="難過")]), {})
        self.assertEqual(xl_sort.store(self.turn(tools=["mcp__mylog__mood_note"]), [self.row("我心裡有感覺", t="同一件", q="我有點想哭欸", how="開心")]), {})
        self.assertEqual(xl_sort.store(self.turn(), [self.row("感覺過去了", id="e99", how="好了")]), {})

    def test_tired_of_something_replaces_the_old_like(self):
        old = line_inner.add_fact(self.db, OWNER, "like", "小星喜歡拼圖", now=NOW - DAY)
        turn = self.turn(reply="拼圖喔，最近拼膩了，每盒都在算錢")
        xl_sort.store(turn, [self.row("我自己的", t="小星拼圖拼膩了，每盒都在算錢", q="最近拼膩了", how="膩了", id=f"s{old}")])
        self.assertEqual([(k, t) for _i, k, t, _a in line_inner.facts(self.db, OWNER)], [("over", "小星拼圖拼膩了，每盒都在算錢")])


if __name__ == "__main__":
    unittest.main()

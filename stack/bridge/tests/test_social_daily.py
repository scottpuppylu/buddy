"""每天自己滑 IG 和脆，設定裡有每天的最低則數（這裡用 IG 150、脆 450），做到哪看得到；一步要幾則就給幾則。

0 次模型、0 次連網。假手機、假頁面沿用 test_social_hand。
"""
from __future__ import annotations

import asyncio
import datetime
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import line_inner  # noqa: E402
import line_ownlife  # noqa: E402
import mylog_mcp as MM  # noqa: E402
import social_feed as SF  # noqa: E402
import social_hand as SH  # noqa: E402
import social_look as SL  # noqa: E402
import social_scroll as SS  # noqa: E402
import test_social_hand as H  # noqa: E402
import xl_idle  # noqa: E402

OWNER, DAY = H.OWNER, 86400
NOON = datetime.datetime.combine(datetime.date.today(), datetime.time(12)).timestamp()


class Case(H.Case):
    IG, THREADS = 20, 20

    def setUp(self):
        super().setUp()
        xl_idle.init(self.db)
        self.set("want_ig", 150)
        self.set("want_threads", 450)
        self.site.__init__({"ig": H.rows("igcat", self.IG), "threads": H.rows("thcat", self.THREADS, "山")})

    def set(self, key, value):
        line_inner.set_setting(self.db, OWNER, f"ownlife_{key}", str(value))

    def ran(self, at, ig=0, threads=0, wake=""):
        """帳上一次滑動，像她那時候真的滑過。"""
        SS.Seen(self.db, lambda: at, round=wake or f"wake:{at}").add(
            [f"https://www.instagram.com/p/I{int(at)}x{i:04d}/" for i in range(ig)]
            + [f"https://www.threads.com/@a/post/T{int(at)}x{i:04d}" for i in range(threads)])

    def lines(self, at=NOON, **more):
        return "\n".join(SS.lines(self.db, at, OWNER, **more))

    def wake(self, name):
        """她醒著的那一次（xl_wake_runs 還沒收尾的那列）。"""
        with self.db:
            self.db.execute("UPDATE xl_wake_runs SET finished=at WHERE finished IS NULL")
            self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, kind) VALUES (?, ?, 'wake')", (name, time.time()))

    def today(self):
        return next(iter(SS.days(self.db, time.time(), 1)), {})


class CountTest(Case):
    THREADS = 60

    def test_three_days_of_records(self):
        self.ran(NOON - 2 * DAY, 10, 20)
        self.ran(NOON - DAY - 7200, 100, 200)
        self.ran(NOON - DAY, 20, 60)
        for n in range(4):
            self.ran(NOON - 3600 * n - 10, *((30, 0), (0, 100), (0, 60), (8, 0))[n])
        text = self.lines()
        self.assertIn("今天滑了 4 輪：IG 38 則（離最低標準還差 112）、脆 160 則（離最低標準還差 290）", text)
        self.assertIn("昨天滑了 2 輪：IG 120 則（離最低標準差 30）、脆 260 則（離最低標準差 190）", text)
        self.assertNotIn("230", text)

    def test_nothing_yet_and_a_new_day_starts_at_zero(self):
        self.ran(NOON, 150, 450)
        self.assertIn("今天還沒滑：IG 0 則（離最低標準還差 150）、脆 0 則（離最低標準還差 450）", self.lines(NOON + DAY))

    def test_past_midnight_is_the_new_day(self):
        night = datetime.datetime.fromtimestamp(NOON + DAY / 2).timestamp()
        self.ran(night - 60, 10, wake="wake:w1")
        self.ran(night + 60, 5, wake="wake:w1")
        got = {d["day"]: (d["times"], d["ig"]) for d in SS.days(self.db, night + 120)}
        self.assertEqual(sorted(got.values()), [(1, 5), (1, 10)])

    def test_the_same_post_counts_once(self):
        self.use("open", on="ig")
        first = self.today()["ig"]
        self.use("person", n=1)  # 他的頁面裡有剛剛看過的那幾則
        self.use("person", n=1)
        self.use("comments", n=1)
        urls = {p["url"] for p in SS.load(self.db)["posts"].values() if p["url"]}
        self.assertEqual(self.today()["ig"], len(urls))
        self.assertLess(self.today()["ig"], first + 8)

    def test_comments_are_not_posts(self):
        self.use("open", on="threads")
        before = self.today()["threads"]
        self.use("comments", n=1)  # 脆的留言自己也有網址
        self.assertEqual(self.today()["threads"], before)
        self.assertIn(f"這次看了 脆 {before} 則", self.use("leave")[0])

    def test_a_round_is_one_wake_or_one_stretch_of_chat(self):
        self.wake("w1")
        self.use("open", on="ig")
        self.use("leave")
        self.use("open", on="threads")
        self.assertEqual(self.today()["times"], 1)
        self.use("more", side="chat")
        self.use("leave", side="chat")
        self.use("open", on="ig", side="chat")
        self.assertEqual(self.today()["times"], 2)
        self.wake("w2")  # 離上一次才幾秒，還是另一次醒來
        self.use("open", on="threads")
        self.assertEqual(self.today()["times"], 3)

    def test_pressing_like_while_chatting_belongs_to_the_scroll_before_it(self):
        self.wake("w1")
        self.use("open", on="ig")
        self.use("like", n=1, side="chat")
        self.use("leave")
        got = self.today()
        self.assertEqual((got["times"], got["ig"], got["did"]), (1, 10, {"like": 1}))

    def test_only_her_own_count(self):
        SF.record(self.db, datetime.datetime.fromtimestamp(NOON), {"state": "ok", "posts": [], "counts": {"ig": 50, "threads": 100}})
        self.assertIn("今天還沒滑", self.lines(NOON + 60))


class WordsTest(Case):
    def test_it_is_his_floor_not_a_goal(self):
        text = self.lines()
        for word in ("他交給我的每天的事", "最低標準", "16 輪", "IG 至少 150 則", "脆至少 450 則", "想多看當然可以", "我自己決定"):
            self.assertIn(word, text)
        for word in ("目標", "還剩", "完成", "達標", "用完", "記得去", "該滑", "先滑"):
            self.assertNotIn(word, text)

    def test_past_the_floor_does_not_read_as_done(self):
        self.ran(NOON - 60, 152, 200)
        text = self.lines()
        self.assertIn("IG 152 則（過了他期待的最低標準，想看可以繼續看）", text)
        self.assertIn("脆 200 則（離最低標準還差 250）", text)

    def test_seventeen_rounds_is_just_a_number(self):
        for n in range(17):
            self.ran(NOON - 60 * n, 1)
        self.assertIn("今天滑了 17 輪：IG 17 則", self.lines())

    def test_numbers_are_his_and_zero_takes_it_away(self):
        self.set("want_ig", 0)
        text = self.lines()
        self.assertNotIn("IG 至少", text)
        self.assertNotIn("IG 0 則（", text)
        self.assertIn("脆至少 450 則", text)
        self.set("want_threads", 600)
        self.set("want_rounds", 20)
        self.assertIn("一天 20 輪內脆至少 600 則", self.lines())
        self.set("want_rounds", 0)
        self.assertIn("一天脆至少 600 則", self.lines())
        self.set("want_threads", 0)
        text = self.lines()
        for word in ("他交給我", "最低標準", "差"):
            self.assertNotIn(word, text)

    def test_a_platform_he_switched_off_is_not_asked_for(self):
        self.set("login_ig", "off")
        self.assertNotIn("IG", self.lines())

    def test_yesterday_is_said_once_a_day(self):
        self.ran(NOON - DAY, 30)
        now = datetime.datetime.fromtimestamp(NOON)
        self.assertIn("昨天滑了 1 輪：IG 30 則", xl_idle.wake_facts(self.db, OWNER, NOON))
        xl_idle.state_set(self.db, "day_told", f"{now:%Y-%m-%d}")  # 那次醒來成功了（line_idle 記的）
        later = xl_idle.wake_facts(self.db, OWNER, NOON + 60)
        self.assertNotIn("昨天滑了", later)
        self.assertIn("今天還沒滑", later)
        self.assertNotIn("最低標準", later)  # 每次都報還差幾則，她整段都在算數字
        self.assertIn("最低標準", xl_idle.chat_facts(self.db, OWNER, NOON + 60))  # 他問起來還是知道

    def test_awake_and_chatting_see_the_same(self):
        self.ran(time.time() - 60, 12, 30)
        for text in (xl_idle.wake_facts(self.db, OWNER), xl_idle.chat_facts(self.db, OWNER)):
            self.assertEqual(text.count("他交給我的每天的事"), 1)
            self.assertIn("IG 12 則", text)
            self.assertNotIn("希望我多看", text)

    def test_the_other_processes_say_it_too(self):
        """真模型抓到的：總開關只有 bridge 行程會打開，聊天（xl_host）和工具（mylog）是別的行程，那兩句就不見了。"""
        with mock.patch.object(SF, "ENABLED", False):
            self.assertIn("最低標準", xl_idle.chat_facts(self.db, OWNER))
            self.assertIn("最低標準", self.plan())
            self.assertIn("自己滑了 0 輪", xl_idle.more_facts(self.db, OWNER))

    def test_every_batch_says_todays_two_numbers(self):
        """真模型抓到的：貼文編號兩邊連著編，她自己分著加，跟他講錯數字。"""
        self.use("open", on="threads", size=8)
        self.assertIn("今天到現在：IG 5 則、脆 8 則", self.use("open", on="ig", size=5)[0])
        self.assertIn("這次看了 IG 5 則、脆 8 則", SS.place(self.db))

    def test_nothing_is_said_while_the_source_is_off(self):
        self.set("src_social_login", "off")
        for text in (xl_idle.wake_facts(self.db, OWNER), xl_idle.chat_facts(self.db, OWNER), self.plan()):
            self.assertNotIn("最低標準", text)

    def plan(self, **args):
        return MM._plan_next(self.db, OWNER, args or {"in_minutes": 90})["content"][0]["text"]  # noqa: SLF001

    def test_planning_the_next_wake_shows_where_she_is(self):
        self.ran(time.time() - 60, 12, 30)
        text = self.plan()
        self.assertIn("醒", text)
        self.assertIn("IG 12 則（離最低標準還差 138）、脆 30 則（離最低標準還差 420）", text)
        self.set("want_ig", 0)
        self.set("want_threads", 0)
        self.assertNotIn("最低標準", self.plan())


class StepTest(Case):
    IG, THREADS = 52, 360

    def shown(self, text):
        return len(re.findall(r"^\d+\. @", text, re.M))

    def test_forty_is_forty_then_the_twelve_left(self):
        text, images, ok = self.use("open", on="ig", size=40)
        self.assertTrue(ok, text)
        self.assertEqual(self.shown(text), 40)
        self.assertEqual(len(images), SL.IMAGES_ONCE)
        self.assertIn(f"這 40 則裡有 40 則有圖，這次附了 {SL.IMAGES_ONCE} 則的，其他的用 look 點開看", text)
        text = self.use("more", size=40)[0]
        self.assertEqual(self.shown(text), 12)
        self.assertIn("想看 40 則，這裡只剩 12 則", text)
        self.assertIn("到底", text)

    def test_about_ten_when_she_does_not_say(self):
        self.assertEqual(self.shown(self.use("open", on="ig", size=3)[0]), 3)
        self.assertEqual(self.shown(self.use("more")[0]), 10)  # 「這次」想看幾則，不會一直留著

    def test_coming_back_from_the_other_app_goes_on_from_there(self):
        """真模型抓到的：瀏覽器只有一個，換去 IG 再回來，脆的頁面從頭重開；前面拿過的捲不出新的，被當成到底了（還有四百多則）。"""
        wait = SS.WAIT_S["wake"]  # 真 Chrome 捲 250 則要一分多鐘，照正式的醒來那樣等
        self.assertEqual(self.shown(self.use("open", on="threads", size=250, wait=wait)[0]), 250)
        self.use("open", on="ig", size=5)
        text = self.use("open", on="threads", size=60, wait=wait)[0]
        self.assertEqual(self.shown(text), 60, text[-200:])
        self.assertNotIn("到底", text)
        self.assertEqual(self.today()["threads"], 310)
        self.assertIn("這裡只剩 50 則", self.use("more", size=60, wait=wait)[0])  # 真的到底還是說到底

    def test_no_ceiling_on_rounds_or_posts(self):
        for n in range(17):
            self.wake(f"w{n}")
            text, _i, ok = self.use("open", on="threads", size=20)
            self.assertTrue(ok, text)
            self.assertEqual(self.shown(text), 20, n)
        self.assertEqual((self.today()["times"], self.today()["threads"]), (17, 340))

    def test_chatting_gets_what_is_there_already(self):
        """他在等：載到多少先給多少，說清楚還能接著看。"""
        self.use("open", on="ig", size=1)

        async def slow(_s):
            await asyncio.sleep(0.4)
        with mock.patch.object(SF, "SLEEP", slow):
            began = time.monotonic()
            text, _i, ok = self.use("more", side="chat", wait=1.5, size=40)
        self.assertTrue(ok, text)
        self.assertLess(time.monotonic() - began, 5)
        got = self.shown(text)
        self.assertTrue(0 < got < 40, got)
        self.assertIn(f"想看 40 則，先拿到 {got} 則，後面還在載入，more 接著看", text)
        self.assertEqual(self.shown(self.use("more", size=5)[0]), 5)

    def test_he_writes_while_a_long_step_is_loading(self):
        async def slow(_s):
            await asyncio.sleep(0.4)
        self.use("open", on="ig", size=1)
        with mock.patch.object(SF, "SLEEP", slow):
            began = time.monotonic()
            tool = SS.scroll(self.db, OWNER, "wake", wait=60, hurry=lambda: time.monotonic() - began > 1)
            text, _i, ok = tool.use({"do": "more", "size": 45})
        self.assertTrue(ok, text)
        self.assertLess(time.monotonic() - began, 6)
        self.assertTrue(0 < self.shown(text) < 45)

    def test_the_tool_sees_him_writing(self):
        folder = Path(self.stage.folder)
        with mock.patch.object(MM, "ROUND", str(folder / "round.json")):
            self.assertFalse(MM._he_wrote())  # noqa: SLF001
            (folder / "give_way.json").write_text("{}", encoding="utf-8")
            self.assertTrue(MM._he_wrote())  # noqa: SLF001

    def test_the_engine_waits_longer_than_the_step(self):
        text = (HERE.parent / "dsh_service.py").read_text(encoding="utf-8")
        self.assertGreater(int(re.search(r'"toolCallTimeoutMs": (\d+), "failOnStartupError": False}}]}', text).group(1)), (SS.WAIT_S["wake"] + 10) * 1000)


class PlacesTest(Case):
    IG = 9

    def test_when_the_front_page_is_dry_she_hears_where_else(self):
        text = self.use("open", on="ig", size=40)[0]
        self.assertIn("到底", text)
        for word in ("探索", "追蹤的人", "搜尋", "主題", "某個人的頁面", "脆"):
            self.assertIn(word, text)
        text = self.use("more")[0]
        self.assertIn("首頁沒有新的了", text)
        self.assertIn("探索", text)

    def test_explore_and_following_open(self):
        self.use("open", on="ig")
        self.site.posts["ig"] += [{**p, "code": f"IGnew{i:03d}", "pk": str(9900 + i)} for i, p in enumerate(self.site.posts["ig"][:5])]
        text, _i, ok = self.use("open", on="ig", at="explore")
        self.assertTrue(ok, text)
        self.assertIn("IG探索", text)
        self.assertIn("/explore/", self.site.opened)
        self.assertEqual(self.today()["ig"], 14)  # 首頁看過的 9 則不重算
        text, _i, ok = self.use("open", on="threads", at="following")
        self.assertTrue(ok, text)
        self.assertIn("脆追蹤的人", text)
        self.assertIn("/following", self.site.opened)
        self.assertIn("探索", self.use("open", on="threads", at="explore")[0])

    def test_opening_a_dry_front_page_again_reloads_it(self):
        self.use("open", on="ig", size=40)
        self.assertIn("沒有新的", self.use("more")[0])
        self.site.posts["ig"].insert(0, {**self.site.posts["ig"][0], "code": "IGfresh01", "pk": "9999", "text": "剛剛才發的"})
        text, _i, ok = self.use("open", on="ig")
        self.assertTrue(ok, text)
        self.assertIn("剛剛才發的", text)
        self.assertNotIn("第 1 天", text)

    def test_addresses(self):
        for url in ("https://www.threads.com/following", "https://www.instagram.com/?variant=following"):
            self.assertTrue(SF.allowed_url(url), url)
        for url in ("https://www.threads.com/followers", "https://www.threads.com/following/x", "https://evil.example/following"):
            self.assertFalse(SF.allowed_url(url), url)


class ScheduleOffTest(Case):
    def setUp(self):
        super().setUp()
        self.set("login_runs", 0)

    def test_schedule_stays_home_and_she_still_goes(self):
        day = datetime.datetime.now().replace(minute=0)
        for hour in range(24):
            self.assertFalse(SF.due(self.db, OWNER, day.replace(hour=hour)), hour)
        self.assertTrue(self.use("open", on="ig")[2])
        self.assertTrue(self.use("person", who="igcat2", on="ig")[2])  # 看朋友動態
        self.assertTrue(self.use("open", on="threads", at="following")[2])

    def test_no_word_about_the_fixed_ones(self):
        self.use("open", on="ig")
        said = xl_idle.wake_facts(self.db, OWNER) + xl_idle.chat_facts(self.db, OWNER) + xl_idle.more_facts(self.db, OWNER)
        self.assertNotIn("固定", said)
        self.assertIn("今天自己滑了 1 輪", said)
        self.site.fault = "notice"
        self.use("open", on="threads")
        self.assertTrue(SF.held())
        self.assertNotIn("固定", "".join(xl_idle.social_now(self.db, OWNER)["lines"]))

    def test_with_the_schedule_on_it_is_still_told(self):
        self.set("login_runs", 3)
        self.assertIn("今天固定的滑了 0 次（一天 3 次）", "".join(xl_idle.social_now(self.db, OWNER)["lines"]))


class PanelTest(Case):
    def test_the_defaults_start_small_and_can_be_picked(self):
        for key, small in (("want_ig", "20"), ("want_threads", "60")):
            self.assertEqual(line_ownlife.CHOICES[key][1], small)
            self.assertIn(small, line_ownlife.CHOICES[key][2])

    def test_three_numbers_he_can_change(self):
        rows = {c[0]: c for c in line_ownlife.panel_state(self.db, OWNER, self.db, datetime.datetime.now())["choices"]}
        self.assertEqual([rows[k][2] for k in ("want_ig", "want_threads", "want_rounds")], ["150", "450", "16"])
        self.assertEqual(rows["want_ig"][3][0], ["0", "0 則"])
        self.assertIn("150 則", line_ownlife.panel_act(self.db, OWNER, "ownlife_want_threads", "150"))
        self.assertIn("脆至少 150 則", self.lines())


@unittest.skipUnless(H.LIVE, "設 SOCIAL_LIVE_CHROME=1 才跑")
class ChromeStepTest(StepTest):
    LIVE = True
    test_no_ceiling_on_rounds_or_posts = test_the_tool_sees_him_writing = test_the_engine_waits_longer_than_the_step = None


@unittest.skipUnless(H.LIVE, "設 SOCIAL_LIVE_CHROME=1 才跑")
class ChromePlacesTest(PlacesTest):
    LIVE = True


if __name__ == "__main__":
    unittest.main()

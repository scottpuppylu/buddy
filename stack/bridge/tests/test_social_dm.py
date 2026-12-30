"""她在 IG 和他往來：只送得到他、進同一段主對話、不收兩次不送兩次。

假頁面跑兩種：平常不開瀏覽器（PlainPrivate），SOCIAL_LIVE_CHROME=1 時同一批再用真的 Chrome（headless、不連網）跑一次。
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import guard_events  # noqa: E402
import her_log  # noqa: E402
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_ownlife  # noqa: E402
import social_dm as DM  # noqa: E402
import social_feed as SF  # noqa: E402
import social_hand as SH  # noqa: E402
import social_look as SL  # noqa: E402
import social_pass as SP  # noqa: E402
import social_self as ME  # noqa: E402
from fake_social_private import CAT, FBID, HOST, MINE, HIM, HIS_2, HIS_NAME_2, HIS_NAME, PlainPrivate, PrivateSite, said  # noqa: E402
from fake_social_site import Browser  # noqa: E402

OWNER = "U_owner"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class Case(unittest.IsolatedAsyncioTestCase):
    LIVE = False
    SHAPE = "rest"
    SWITCHES = ME.SWITCHES

    async def asyncSetUp(self):
        box = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(box.cleanup)
        self.folder, self.private = Path(box.name), False
        patches = [mock.patch.dict(os.environ, {"SOCIAL_DIR": str(self.folder / "social"), "BUDDY_GAMING_FLAG": str(self.folder / "gaming.flag")}),
                   mock.patch.object(SF, "ENABLED", True), mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: self.private),
                   mock.patch.object(her_log, "SWITCH", lambda _o: self.private), mock.patch.object(SL, "FETCH", lambda _u: ("image/png", PNG)),
                   mock.patch.object(SH, "SETTLE", 0.4 if self.LIVE else 0), mock.patch.object(SH, "PRESS_S", 3 if self.LIVE else 0.3),
                   mock.patch.object(guard_events, "note", side_effect=lambda rule, *_a, **_k: self.guards.append(rule)),
                   mock.patch.object(SH, "LAUNCHER", self.launch), mock.patch.dict(DM.HOOKS, clear=True)]
        if self.LIVE:
            patches.append(mock.patch.object(SF, "ALLOWED_METHODS", SF.ALLOWED_METHODS | {"Fetch.fulfillRequest"}))
        self.guards = []
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.db = sqlite3.connect(self.folder / "bot.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (channel TEXT, sender TEXT)")
        for key in ("src_social_login", *self.SWITCHES):
            line_inner.set_setting(self.db, OWNER, f"ownlife_{key}", "on")
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_name", HIS_NAME)
        her_log.init(self.db)
        DM.know(self.db, "ig", HIS_NAME, HIM, HIS_NAME)
        self.site, self.browsers = PrivateSite(shape=self.SHAPE), []
        self.phone = SH.Phone()
        self.phone.loop = asyncio.get_running_loop()
        self.addAsyncCleanup(self.phone.close)

    async def launch(self):
        browser = Browser(self.site, tempfile.mkdtemp(dir=self.folder)) if self.LIVE else PlainPrivate(self.site)
        self.browsers.append(browser)
        if self.LIVE:
            await browser.start()
        return browser

    async def say(self, text="晚安", thread="600", key="k1", **job):
        return await DM.push(self.db, OWNER, self.phone, {"reply": thread, "key": key, **job}, text)

    def kept(self, key="k1"):
        return tuple(self.db.execute("SELECT state, why FROM ig_dm_sent WHERE key=?", (key,)).fetchone())

    def two(self):
        """可以填兩個帳號，各有自己的一串。"""
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_name", f"{HIS_NAME} {HIS_NAME_2}")
        DM.know(self.db, "ig", HIS_NAME_2, HIS_2, HIS_NAME_2)
        self.site.threads["603"] = {"users": [(HIS_2, HIS_NAME_2)], "items": []}

    async def look(self):
        return await SH.do(self.db, OWNER, self.phone, "ig", "messages", {})


class SendTest(Case):
    """不會傳錯人。"""

    async def test_to_him_goes_out(self):
        sent = await self.say("晚安，早點睡")
        self.assertTrue(sent)
        self.assertEqual(self.site.sent, [("600", "晚安，早點睡")])
        self.assertEqual(self.kept(), ("sent", ""))
        self.assertEqual(self.guards, [])

    async def test_his_display_name_changed_still_goes(self):
        self.site.threads["600"]["users"] = [(HIM, "a_new_name")]
        self.assertTrue(await self.say())

    async def test_a_picture_without_words_from_him_can_be_answered(self):
        self.site.threads["600"]["items"] = [said(5, HIM, "", item_type="media", media={"image_versions2": {"candidates": [{"url": "https://x.cdninstagram.com/a.jpg"}]}})]
        self.assertTrue(await self.say("好可愛"))

    async def test_a_shared_post_by_someone_else_can_be_answered(self):
        self.site.threads["600"]["items"] = [said(6, HIM, "", item_type="media_share", media_share={
            "code": "ABC12", "user": {"pk": CAT, "username": "igcat"}, "caption": {"text": "貓咪日常"}})]
        self.assertTrue(await self.say("哈哈這隻好像你"))

    async def test_words_about_other_people_and_passwords_go(self):
        self.assertTrue(await self.say("igcat 說帳號被限制、要輸入驗證碼，請稍後再試"))
        self.assertTrue(await self.say("好", key="k2"))  # 上一句留在畫面上，不會被當成網站在要驗證
        self.assertEqual(SF.read_status().get("state"), "ok")

    async def test_someone_else_group_and_unknown_thread_are_stopped(self):
        for i, thread in enumerate(("601", "602", "999")):
            with self.subTest(thread=thread):
                self.assertFalse(await self.say(thread=thread, key=f"n{i}"))
                self.assertEqual(self.kept(f"n{i}")[0], "failed")
        self.assertEqual(self.site.sent, [])
        self.assertEqual(self.guards, ["SOCIAL_HIS_ONLY"] * 3)

    async def test_both_of_his_accounts_go_out_and_others_still_do_not(self):
        """他有兩個帳號：在哪一串就回那一串；別人、群組照樣不送。"""
        self.two()
        for i, thread in enumerate(("600", "603")):
            self.assertTrue(await self.say(f"回{thread}", thread=thread, key=f"t{i}"))
        self.assertEqual(self.site.sent, [("600", "回600"), ("603", "回603")])
        for i, thread in enumerate(("601", "602")):
            self.assertFalse(await self.say(thread=thread, key=f"n{i}"))
        self.assertEqual((len(self.site.sent), self.guards), (2, ["SOCIAL_HIS_ONLY"] * 2))

    async def test_two_of_his_accounts_in_one_group_is_still_a_group(self):
        self.two()
        self.site.threads["604"] = {"users": [(HIM, HIS_NAME), (HIS_2, HIS_NAME_2)], "items": [], "group": True}
        self.assertFalse(await self.say(thread="604"))
        self.assertEqual(self.site.sent, [])

    async def test_a_request_not_accepted_yet_says_why_and_accepts_nothing(self):
        self.site.requests.add("600")
        self.assertFalse(await self.say())
        self.assertIn("訊息要求", self.kept()[1])
        self.assertEqual((self.site.sent, self.site.seen), ([], self.site.seen))

    async def test_no_group_flag_counts_as_a_group(self):
        real = self.site.thread
        self.site.thread = lambda n: {k: v for k, v in real(n).items() if k != "is_group"}
        self.assertFalse(await self.say())
        self.assertEqual(self.site.sent, [])

    async def test_public_or_unknown_account_is_stopped(self):
        for i, state in enumerate((False, None)):
            with self.subTest(state=state):
                self.site.private["ig"] = state
                self.phone.trusted.clear()
                self.assertFalse(await self.say(key=f"p{i}"))
        self.assertEqual(self.site.sent, [])
        self.assertEqual(self.guards, ["SOCIAL_PRIVATE"] * 2)

    async def test_the_page_aiming_at_another_thread_is_stopped(self):
        self.site.aim = "601"
        self.assertFalse(await self.say())
        self.assertEqual(self.site.sent, [])
        self.assertIn("擋下", self.kept()[1])

    async def test_sent_but_not_on_the_page_is_unsure_and_never_sent_again(self):
        self.site.quiet = True
        for _ in range(2):  # xl-host 又交同一個泡泡來也一樣
            with self.assertRaises(Exception):
                await self.say()
        self.assertEqual(len(self.site.sent), 1)
        self.assertEqual(self.kept()[0], "unsure")
        self.assertIn("不確定", DM.facts(self.db)[0])

    async def test_the_same_bubble_is_not_sent_twice(self):
        self.assertTrue(await self.say())
        self.assertTrue(await self.say())
        self.assertEqual(len(self.site.sent), 1)

    async def test_several_bubbles_check_him_every_time(self):
        for i in range(3):
            self.assertTrue(await self.say(f"第{i}句", key=f"b{i}"))
        self.assertEqual([t for _n, t in self.site.sent], ["第0句", "第1句", "第2句"])
        self.assertEqual(self.site.gets.count("/direct/t/600/"), 3 if not self.LIVE else self.site.gets.count("/direct/t/600/"))

    async def test_a_login_page_stops_and_tells_him(self):
        self.site.fault = "login"
        self.assertFalse(await self.say())
        self.assertTrue(SF.read_status()["need_owner"])


class PassTest(unittest.TestCase):
    """放行只看編號和她寫的那段字。"""

    def send(self, variables, name="IGDirectTextSendMutation", text="嗨"):
        one = SP.Send("ig", "message", (HIM, "600"), text, me=MINE)
        body = f"fb_api_req_friendly_name={name}&variables={json.dumps(variables)}"
        return one.take("POST", HOST + "/graphql/query", body, {}), one

    def test_right_ones(self):
        for variables in ({"thread_id": "600", "text": "嗨"}, {"recipient_users": [HIM], "text": "嗨", "offline_threading_id": "123456"},
                          {"input": {"ig_thread_igid": "600", "actor_user_id": MINE, "text": {"sensitive_string_value": "嗨"}}}):
            with self.subTest(variables=variables):
                self.assertTrue(self.send(variables)[0])

    def test_wrong_ones(self):
        for variables in ({"thread_id": "601", "text": "嗨"}, {"recipient_users": [HIM, CAT], "text": "嗨"}, {"text": "嗨"}, {"thread_id": MINE, "text": "嗨"},
                          {"thread_id": "600", "text": "別的話"}, {"thread_id": "600"}):
            with self.subTest(variables=variables):
                self.assertFalse(self.send(variables)[0])
        for name in ("IGDirectDeleteThreadMutation", "IGDirectSendAndFollowMutation", "InboxQuery"):
            self.assertFalse(self.send({"thread_id": "600", "text": "嗨"}, name)[0], name)

    def test_used_once(self):
        ok, one = self.send({"thread_id": "600", "text": "嗨"})
        self.assertTrue(ok)
        self.assertFalse(one.take("POST", HOST + "/graphql/query", 'fb_api_req_friendly_name=IGDirectTextSendMutation&variables={"thread_id":"600","text":"嗨"}', {}))

    def test_pages(self):
        dm = SP.Pass("ig", "dm", ("600",))
        self.assertTrue(dm.allows(HOST + "/direct/inbox/") and dm.allows(HOST + "/direct/t/600/"))
        self.assertTrue(dm.allows(HOST + "/direct/requests/"))
        for url in ("/direct/t/601/", "/direct/requests/hidden/", "/accounts/edit/", "/stories/x/", "/direct/new/"):
            self.assertFalse(dm.allows(HOST + url), url)
        self.assertFalse(dm.allows("https://evil.example/direct/inbox/"))
        seen = 'fb_api_req_friendly_name=IGDirectMarkThreadSeenMutation&variables={"thread_id":"%s"}'
        self.assertTrue(dm.take("POST", HOST + "/graphql/query", seen % 600))
        self.assertFalse(dm.take("POST", HOST + "/graphql/query", seen % 601))  # 別人那串不會變成已讀
        self.assertFalse(dm.take("POST", HOST + "/api/v1/direct_v2/threads/broadcast/text/", "thread_ids=[600]&text=x"))  # 進得去不等於送得出去

    def test_nothing_private_without_a_pass(self):
        for method, path in (("GET", "/direct/inbox/"), ("GET", "/stories/x/"), ("POST", "/api/v1/web/accounts/edit/"),
                             ("POST", "/api/v1/web/accounts/web_change_profile_picture/"), ("POST", "/api/v1/media/configure/")):
            self.assertFalse(SF.check_request(method, HOST + path)[0], path)


class ReadTest(Case):
    async def test_only_his_thread_is_opened(self):
        self.site.threads["600"]["items"] = [said(10, MINE, "你在幹嘛", 1798400000), said(11, HIM, "剛下班", 1798400060)]
        got = await self.look()
        self.assertEqual([(t["thread"], [m["text"] for m in t["messages"]]) for t in got["talks"]], [("600", ["你在幹嘛", "剛下班"])])
        self.assertEqual(got["others"], 2)
        self.assertEqual([p for p in self.site.gets if "/direct/t/" in p], ["/direct/t/600/"])
        self.assertEqual({str(s["thread_id"]) for s in self.site.seen}, {"600"})
        self.assertNotIn("別人的私訊", json.dumps(got, ensure_ascii=False))

    async def test_nothing_new_does_not_open_the_thread(self):
        self.site.threads["600"]["items"] = [said(11, HIM, "剛下班")]
        self.phone.known = {"11"}
        self.assertEqual((await self.look())["talks"], [{"thread": "600", "messages": []}])
        self.assertEqual([p for p in self.site.gets if "/direct/t/" in p], [])

    async def test_both_of_his_accounts_come_in_each_with_its_own_thread(self):
        self.two()
        now = time.time()
        self.site.threads["600"]["items"], self.site.threads["603"]["items"] = [said(11, HIM, "第一個說的", now - 50)], [said(12, HIS_2, "第二個說的", now - 40)]
        self.assertEqual(await DM.check(self.db, OWNER, self.phone), 2)
        rows = self.db.execute("SELECT thread, batch FROM ig_dm WHERE state='new' ORDER BY at").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("600", "ig:11"), ("603", "ig:12")])
        self.site.threads["603"]["items"].append(said(13, HIS_2, "還在嗎", now - 10))
        self.assertEqual(await DM.check(self.db, OWNER, self.phone), 1)  # 收過的不再收
        line = DM.IgChannel(self.db, None, None, owner=lambda: OWNER).human_lines({"event_id": "ig:13", "sender": OWNER, "reply": "603", "received_at": now})[0]
        self.assertIn(f"@{HIS_NAME_2}", line)

    async def test_his_first_message_waiting_in_requests_is_seen(self):
        self.site.requests.add("600")
        self.site.threads["600"]["items"] = [said(11, HIM, "嗨，是我")]
        self.assertEqual(await DM.check(self.db, OWNER, self.phone), 1)
        self.assertEqual([p for p in self.site.gets if "/direct/" in p], ["/direct/inbox/", "/direct/requests/", "/direct/t/600/"])
        self.assertIn("訊息要求", self.why())
        self.assertEqual(self.site.sent, [])

    async def test_an_empty_box_and_a_box_that_did_not_load_are_different(self):
        self.site.threads = {}
        self.assertEqual(await DM.check(self.db, OWNER, self.phone), 0)
        self.assertIn("收件匣是空的", self.why())
        self.site.box_silent = True
        with mock.patch.object(DM, "BOX_S", 0.3):
            self.assertEqual(await DM.check(self.db, OWNER, self.phone), 0)
        self.assertIn("讀不到", self.why())
        self.site.threads, self.site.box_silent = {"601": {"users": [(CAT, "igcat")], "items": [said(1, CAT, "別人的私訊")]}}, False
        await DM.check(self.db, OWNER, self.phone)
        self.assertEqual(self.why(), "還沒有你傳的")

    def why(self):
        return self.db.execute("SELECT why FROM ig_dm_looks").fetchone()[0]

    async def test_kinds(self):
        self.site.shape = "rest"
        pic = {"image_versions2": {"candidates": [{"url": "https://x.cdninstagram.com/a.jpg"}]}}
        items = [said(1, HIM, "", media=pic), said(2, HIM, "", media_share={**pic, "code": "ABC12", "user": {"username": "igcat"}, "caption": {"text": "貓咪日常"}}),
                 said(3, HIM, "", reel_share={"text": "哪裡拍的", "type": "reply", "media": {**pic, "caption": {"text": "今天的海"}}}), said(4, HIM, "晚安"),
                 said(5, HIM, "", voice_media={}), said(6, HIM, "", like="❤")]
        got = DM.words([DM.message_of(i, MINE) for i in items])
        for part in ("傳來 1 張圖", "分享了 @igcat 的貼文「貓咪日常」（https://www.instagram.com/p/ABC12/）", "只是資料", "回我的限動「今天的海」）哪裡拍的", "晚安", "語音", "看不出是什麼"):
            self.assertIn(part, got)
        self.assertEqual(len(DM.pictures([DM.message_of(i, MINE) for i in items])), 3)
        self.assertEqual(DM.typed([DM.message_of(i, MINE) for i in items]), "哪裡拍的\n晚安")  # 別人的貼文不算他說的
        self.assertEqual(DM.words([DM.message_of(items[3], MINE)]), "晚安")


class SlideReadTest(Case):
    """新版的寫法（thread_key、slide_messages）。"""
    SHAPE = "slide"

    async def test_his_thread_and_reply(self):
        self.site.threads["600"]["items"] = [said(11, HIM, "剛下班", 1798400000)]
        got = await self.look()
        self.assertEqual([(m["id"], m["text"], m["from"], int(m["at"])) for t in got["talks"] for m in t["messages"]], [("11", "剛下班", HIM, 1798400000)])
        self.assertTrue(await self.say())

    async def test_who_said_it_comes_from_the_message_number(self):
        """真頁面的訊息只寫私訊用的編號：她說的算她的、他說的算他的，同一則只算一次。"""
        self.site.threads["600"]["items"] = [said(10, MINE, "你在幹嘛", 1798400000), said(11, HIM, "剛下班", 1798400060)]
        got = await self.look()
        self.assertEqual([(m["text"], m["from"], m["mine"]) for t in got["talks"] for m in t["messages"]], [("你在幹嘛", MINE, True), ("剛下班", HIM, False)])

    def test_a_send_may_name_him_by_either_number(self):
        one = lambda: SP.Send("ig", "message", (HIM, "600", FBID + HIM), "嗨", me=(MINE, FBID + MINE))  # noqa: E731
        body = "fb_api_req_friendly_name=IGDirectTextSendMutation&variables="
        for variables, ok in (({"recipient_users": [FBID + HIM], "actor_user_id": FBID + MINE, "text": "嗨"}, True), ({"recipient_users": [HIM], "text": "嗨"}, True),
                              ({"thread_id": "600", "actor_user_id": MINE, "text": "嗨"}, True), ({"recipient_users": [FBID + CAT], "text": "嗨"}, False),
                              ({"actor_user_id": FBID + MINE, "text": "嗨"}, False)):
            with self.subTest(variables=variables):
                self.assertEqual(one().take("POST", HOST + "/graphql/query", body + json.dumps(variables), {}), ok)


class TakeInTest(Case):
    async def test_first_time_only_what_is_waiting(self):
        now = time.time()
        rows = [DM.message_of(i, MINE) for i in (said(1, HIM, "很久以前", now - 9 * 86400), said(2, MINE, "我回過了", now - 8 * 86400),
                                                 said(3, HIM, "三天前", now - 3 * 86400), said(4, HIM, "在嗎", now - 600))]
        batch = DM.take_in(self.db, "ig", "600", rows, now)
        self.assertEqual([m["text"] for m in DM.batch_of(self.db, batch)], ["在嗎"])
        self.assertEqual(DM.take_in(self.db, "ig", "600", rows, now), "")  # 同一批再讀到一次

    async def test_later_ones_come_once(self):
        now = time.time()
        old = [DM.message_of(said(1, HIM, "嗨", now - 60), MINE)]
        DM.take_in(self.db, "ig", "600", old, now)
        new = [*old, DM.message_of(said(2, MINE, "嗨嗨"), MINE), DM.message_of(said(3, HIM, "吃飯沒"), MINE), DM.message_of(said(4, HIM, "我吃了"), MINE)]
        batch = DM.take_in(self.db, "ig", "600", new, now)
        self.assertEqual([m["text"] for m in DM.batch_of(self.db, batch)], ["吃飯沒", "我吃了"])
        self.assertEqual(batch, "ig:4")

    async def test_when_to_look(self):
        now = time.time()
        DM.HOOKS["enqueue"] = object()
        room = mock.patch.object(DM, "free_gb", lambda: 8.0)
        room.start()
        self.addCleanup(room.stop)
        self.assertTrue(DM.due(self.db, OWNER, self.phone, now))
        with mock.patch.object(DM, "free_gb", lambda: 2.9):  # 電腦快沒記憶體：先不開瀏覽器；已經開著就照看
            self.assertFalse(DM.due(self.db, OWNER, self.phone, now))
            self.phone.browser = PlainPrivate(self.site)
            self.assertTrue(DM.due(self.db, OWNER, self.phone, now))
            self.phone.browser = None
        self.db.execute("INSERT INTO ig_dm_looks (platform, at) VALUES ('ig', ?)", (now,))
        due = lambda s: DM.due(self.db, OWNER, self.phone, now + s)  # noqa: E731
        self.assertEqual([due(s) for s in (60, 1199, 1201)], [False, False, True])
        self.phone.browser = PlainPrivate(self.site)  # 正在滑：順便看
        self.assertEqual([due(s) for s in (200, 301)], [False, True])
        self.phone.browser = None
        self.db.execute("UPDATE ig_dm_looks SET replied=?", (now,))  # 剛回過他：多看兩次
        self.assertEqual([due(s) for s in (60, 121)], [False, True])
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_dm_every", "0")
        self.assertFalse(due(9999))
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_dm_every", "20")
        self.private = True
        self.assertFalse(due(9999))
        self.private = False
        self.db.execute("DELETE FROM social_his")
        self.assertFalse(due(9999))

    async def test_he_changes_the_name_in_settings(self):
        self.assertEqual(DM.unknown(self.db, OWNER, "ig"), "")
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_name", "igcat")
        self.assertEqual(DM.unknown(self.db, OWNER, "ig"), "igcat")
        self.assertEqual(DM.his(self.db, "ig"), {})  # 還沒查到新的編號之前誰都不送
        self.assertTrue(await ME.meet(self.db, OWNER, self.phone))
        self.assertEqual(DM.his(self.db, "ig"), {CAT: "igcat"})

    async def test_he_adds_a_second_account_in_settings(self):
        said = line_ownlife.panel_act(self.db, OWNER, "ownlife_ig_name", f"@{HIS_NAME}、@{HIS_NAME_2.upper()}")
        self.assertIn(f"@{HIS_NAME}、@{HIS_NAME_2}", said)
        self.assertEqual(DM.unknown(self.db, OWNER, "ig"), HIS_NAME_2)  # 認過的那個不用重查
        self.assertTrue(await ME.meet(self.db, OWNER, self.phone))
        self.assertEqual(DM.his(self.db, "ig"), {HIM: HIS_NAME, HIS_2: HIS_NAME_2})
        self.assertIn("不用貼整個網址", line_ownlife.panel_act(self.db, OWNER, "ownlife_ig_name", "https://www.instagram.com/x/"))

    async def test_accounts_kept_on_this_computer_are_used_once(self):
        """他沒在設定頁填過、本機檔案有：直接用，也看得到；他清掉之後不會自己跑回來。"""
        self.db.execute("DELETE FROM social_his")
        self.db.execute("DELETE FROM inner_settings WHERE name='ownlife_ig_name'")
        SF.base_dir().mkdir(parents=True, exist_ok=True)
        (SF.base_dir() / "owner_accounts.json").write_text(json.dumps({"ig": [{"id": HIM, "name": HIS_NAME}, {"id": HIS_2, "name": HIS_NAME_2}]}), encoding="utf-8")
        self.assertIn("認得你了", ME.panel(self.db, OWNER)["who"][0])
        self.assertEqual(DM.his(self.db, "ig"), {HIM: HIS_NAME, HIS_2: HIS_NAME_2})
        self.assertEqual(self.site.opened, [])
        line_ownlife.panel_act(self.db, OWNER, "ownlife_ig_name", "")
        self.assertEqual((ME.panel(self.db, OWNER)["who"], DM.unknown(self.db, OWNER, "ig"), DM.his(self.db, "ig")), ([], "", {}))

    async def test_nothing_filled_lists_who_follows_her_for_one_press(self):
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_name", "")
        self.assertEqual(DM.unknown(self.db, OWNER, "ig"), "")
        self.site.fans.append((CAT, "igcat"))
        self.assertTrue(await ME.meet(self.db, OWNER, self.phone))
        self.assertFalse(await ME.meet(self.db, OWNER, self.phone))  # 看過一次就等他按，不一直開
        self.assertEqual([f["name"] for f in ME.panel(self.db, OWNER)["fans"]], [HIS_NAME, "igcat"])
        self.assertIn("是你", DM.that_is_me(self.db, OWNER, HIM))
        self.assertEqual((DM.his(self.db, "ig"), DM.unknown(self.db, OWNER, "ig")), ({HIM: HIS_NAME}, ""))
        self.assertEqual([f["name"] for f in ME.panel(self.db, OWNER)["fans"]], ["igcat"])
        self.assertIn("找不到", DM.that_is_me(self.db, OWNER, "123"))


@unittest.skipUnless(os.getenv("SOCIAL_LIVE_CHROME") == "1", "要開真的 Chrome")
class ChromeSendTest(SendTest):
    LIVE = True


@unittest.skipUnless(os.getenv("SOCIAL_LIVE_CHROME") == "1", "要開真的 Chrome")
class ChromeReadTest(ReadTest):
    LIVE = True


if __name__ == "__main__":
    unittest.main()

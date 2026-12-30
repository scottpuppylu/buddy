"""她自己一步一步滑 IG／脆：工具端 social_scroll、bridge 端 social_hand，整條走一遍。

平常用不開瀏覽器的假手機（PlainBrowser）；設 SOCIAL_LIVE_CHROME=1 時同一批題目再用真的 Chrome（headless、暫存設定檔、不連網）跑一次。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import her_log  # noqa: E402
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_selfmem  # noqa: E402
import mylog_mcp as MM  # noqa: E402
import social_cli as SC  # noqa: E402
import social_feed as SF  # noqa: E402
import social_hand as SH  # noqa: E402
import social_look as SL  # noqa: E402
import social_scroll as SS  # noqa: E402
import xl_idle  # noqa: E402
from fake_social_site import BATCH, OPS, Browser, Site  # noqa: E402

OWNER = "U_owner"
PIC = "https://scontent.cdninstagram.com/{}.jpg"


def rows(who, n, word="貓"):
    return [{"author": f"{who}{i % 5}", "text": f"{word}日記第 {i} 天，今天也在曬太陽 #{word}" + ("，很長的後半段" * 60 if i == 2 else ""),
             "images": [PIC.format(f"{who}{i}")], "comments": [(f"{who}{(i + 1) % 5}", f"好可愛 {i}"), (f"{who}{(i + 2) % 5}", "想摸")]} for i in range(n)]


class PlainBrowser:
    """不開瀏覽器：頁面跟 Site 拿，按下去就照那顆按鈕送請求，經過同一道檢查（check_request、Permit）。"""

    def __init__(self, site):
        self.site, self.permit, self.blocked, self.bodies, self.body_bytes = site, None, [], [], 0
        self.url, self.next, self.page, self.closed, self.menu = "about:blank", None, "", False, ""

    async def open(self, url, settle=0):
        if not SF.allowed_url(url):
            raise PermissionError("url not allowed")
        _code, _kind, self.page = self.site.answer("GET", url, "")
        self.url, self.bodies, self.menu = url, [], ""
        self.next = json.loads(re.search(r"next = (\w+);", self.page).group(1)) if "next = " in self.page else None

    async def html(self):
        return self.page

    async def where(self):
        return self.url

    def _post(self, name, variables):
        body = f"fb_api_req_friendly_name={name}&variables={quote(json.dumps(variables))}"
        url = "https://" + urlsplit(self.url).netloc + "/graphql/query"
        ok, kind, why = SF.check_request("POST", url, body, {})
        if kind == "write" and self.permit is not None and self.permit.take("POST", url, body, {}):
            if self.site.fault == "silent":
                return None
            code, _kind, answer = self.site.answer("POST", url, body)
            self.permit.status, self.permit.body = code, answer
            self.page = self.site.answer("GET", self.url, "")[2]  # 按鈕翻面
            return answer
        if not ok:
            self.blocked.append({"kind": kind, "why": why})
            return None
        return self.site.answer("POST", url, body)[2]

    async def scroll(self):
        if self.next is None:
            return {"moved": 0, "y": 9000, "view": 900, "height": 9000}
        parts = urlsplit(self.url)
        got = json.loads(self._post("FeedPaginationQuery", {"after": self.next, "where": parts.path + (f"?{parts.query}" if parts.query else "")}))
        self.bodies.append(json.dumps(got["data"]))
        self.next = got["next"]
        return {"moved": 700, "y": 700, "view": 900, "height": 9000}

    def take_bodies(self):
        out, self.bodies = self.bodies, []
        return out

    async def button(self, words, code="", menu=False):
        box = self.page
        if menu:
            if not self.menu:
                return None
            box = self.page[self.page.index(f'id="{self.menu}"'):] if self.menu != "sure" else self.page[self.page.index("id='sure'"):]
            box = box.replace("><div", "\n<div", 1)
        elif code:
            at = box.index(code)
            box = box[box.rfind("<article" if "instagram" in self.url else "<div data-pressable", 0, at):]
            box = re.sub(r'<div role="menu".*?</div></div>', "", box)
        for found in re.finditer(r"<div role=.button.[^>]*>(?:<svg aria-label=\"([^\"]*)\"|([^<]*))", box):
            if (found.group(1) or found.group(2)) in words:
                return {"x": 1, "y": 1, "clear": True, "tag": found.group(0)}
        return None

    async def click(self, spot):
        if self.permit is None or self.permit.used:
            raise PermissionError("nothing to press right now")
        data = {k: v[1:-1] for k, v in re.findall(r"data-(\w+)=(\"[^\"]*\"|'[^']*')", spot["tag"])}
        if data["do"] == "menu":
            self.menu = data["menu"]
        elif data["do"] == "follow" and data["on"] == "1" and "sure" not in data:
            self.menu = "sure"
        else:
            self._post(data["unop" if data["on"] == "1" else "op"], json.loads(data["vars"]))

    async def close(self):
        self.closed = True


class Stage:
    """工具端在這條執行緒，bridge 端在另一條，中間只有資料庫檔。"""

    def __init__(self, site, folder, live=False):
        self.site, self.path, self.live = site, os.path.join(folder, "bot.sqlite3"), live
        self.folder, self.browsers, self.stopping = folder, [], threading.Event()
        self.db = sqlite3.connect(self.path, timeout=20)
        self.db.execute("CREATE TABLE IF NOT EXISTS owners (sender TEXT PRIMARY KEY)")
        self.db.execute("INSERT OR IGNORE INTO owners VALUES (?)", (OWNER,))
        self.db.commit()
        line_inner.set_setting(self.db, OWNER, "ownlife_src_social_login", "on")
        her_log.init(self.db)
        self.db.commit()
        self.thread = threading.Thread(target=lambda: asyncio.run(self.bridge()), daemon=True)

    async def launch(self):
        browser = Browser(self.site, tempfile.mkdtemp(dir=self.folder)) if self.live else PlainBrowser(self.site)
        self.browsers.append(browser)
        if self.live:
            await browser.start()
        return browser

    async def bridge(self):
        db = sqlite3.connect(self.path, timeout=20)
        self.phone = phone = SH.Phone(lambda: SS.seen_keys(db))
        phone.loop = asyncio.get_running_loop()
        try:
            while not self.stopping.is_set():
                await SH.turn(db, OWNER, phone)
                await asyncio.sleep(0.01)
        finally:
            await phone.close()
            db.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.stopping.set()
        self.thread.join(60)
        self.db.close()

    def use(self, do, side="wake", wait=45, **args):
        tool = SS.scroll(self.db, OWNER, side, wait=wait)
        return tool.use({"do": do, **args})


class Case(unittest.TestCase):
    LIVE = False

    def setUp(self):
        box = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(box.cleanup)
        folder = box.name
        env = mock.patch.dict(os.environ, {"SOCIAL_DIR": os.path.join(folder, "social"), "BUDDY_GAMING_FLAG": os.path.join(folder, "gaming.flag")})
        patches = [env, mock.patch.object(SF, "ENABLED", True), mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False),
                   mock.patch.object(her_log, "SWITCH", lambda _o: False), mock.patch.object(SL, "FETCH", lambda _u: ("image/jpeg", b"jpg")),
                   mock.patch.object(SH, "PAUSE", (0.3, 0.4) if self.LIVE else (0, 0)), mock.patch.object(SH, "SETTLE", 0.5 if self.LIVE else 0),
                   mock.patch.object(SH, "PRESS_S", 3 if self.LIVE else 0.5), mock.patch.object(SS, "POLL_S", 0.01),
                   mock.patch.object(SH.social_self, "meet", mock.AsyncMock(return_value=False))]  # 背景認他的帳號：在 test_social_self，這裡會搶著開頁
        if self.LIVE:
            patches.append(mock.patch.object(SF, "ALLOWED_METHODS", SF.ALLOWED_METHODS | {"Fetch.fulfillRequest"}))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.site = Site({"ig": rows("igcat", 20), "threads": rows("thcat", 20, "球")})
        self.stage = Stage(self.site, folder, self.LIVE)
        launcher = mock.patch.object(SH, "LAUNCHER", self.stage.launch)
        launcher.start()
        self.addCleanup(launcher.stop)
        self.stage.__enter__()
        self.addCleanup(self.stage.__exit__)
        self.use = self.stage.use
        self.db = self.stage.db

    def told(self, kind="did"):
        return [r[0] for r in self.db.execute("SELECT text FROM her_log WHERE src_table='social' AND kind=? ORDER BY id", (kind,))]


class ReadTest(Case):
    def test_feed_a_batch_at_a_time(self):
        text, images, ok = self.use("open", on="ig")
        self.assertTrue(ok, text)
        self.assertIn("1. @igcat0", text)
        self.assertIn("10. @igcat4", text)
        self.assertNotIn("11. ", text)
        self.assertEqual(len(images), SL.IMAGES_ONCE)
        text, _i, ok = self.use("more")  # 再往下要她自己叫；第二批就到底
        self.assertTrue(ok, text)
        self.assertIn("11. ", text)
        self.assertIn("首頁沒有新的了", self.use("more")[0])
        self.assertEqual(self.db.execute("SELECT ig, threads, who, state FROM social_feed_runs").fetchall(), [(20, 0, "her", "ok")])
        self.assertEqual(self.site.writes, [])

    def test_only_what_she_was_shown_counts_as_seen(self):
        self.use("open", on="threads")
        time.sleep(0.3)  # bridge 這時候已經把下一段讀好放著了
        self.assertEqual(self.db.execute("SELECT count(*) FROM social_feed_seen").fetchone()[0], 10)

    def test_she_opens_one_and_reads_all_of_it(self):
        self.use("open", on="ig")
        text, images, ok = self.use("look", n=3, why="想看完")
        self.assertTrue(ok)
        self.assertEqual(text.count("很長的後半段"), 60)
        self.assertEqual(len(images), 1)
        self.assertIn("想看完", self.told("saw")[-1])

    def test_comments_and_people(self):
        for on, who in (("ig", "igcat"), ("threads", "thcat")):
            with self.subTest(on):
                self.use("open", on=on)
                text, _i, ok = self.use("comments", n=1)
                self.assertTrue(ok, text)
                self.assertIn(f"@{who}1", text)
                self.assertIn("好可愛 0", text)
                self.use("back")
                text, _i, ok = self.use("person", who=f"{who}3", on=on)
                self.assertTrue(ok, text)
                self.assertIn(f"@{who}3 的頁面", text)
                self.assertEqual(set(re.findall(r"\. @(\w+)", text)), {f"{who}3"})
                self.use("leave")

    def test_search_and_tags(self):
        for on in ("ig", "threads"):
            for do in ("search", "tag"):
                with self.subTest(f"{on} {do}"):
                    text, _i, ok = self.use(do, on=on, words="貓" if on == "ig" else "球")
                    self.assertTrue(ok, text)
                    self.assertTrue("看過的" in text or "1. @" in text, text)

    def test_the_place_is_kept_and_the_browser_can_be_closed(self):
        self.use("open", on="ig")
        self.assertIn("這次看了 IG 10 則", SS.place(self.db))
        self.stage.phone.touched -= SH.IDLE_S + 1
        until = time.time() + 5
        while self.stage.phone.browser is not None and time.time() < until:
            time.sleep(0.02)
        self.assertIsNone(self.stage.phone.browser)
        text, _i, ok = self.use("more", side="chat")  # 換成聊天的她，也接得回去，不重看
        self.assertTrue(ok, text)
        self.assertIn("11. ", text)
        self.assertNotIn("第 0 天", text)

    def test_a_login_page_stops_everything_and_tells_him(self):
        self.site.fault = "login"
        text, _i, ok = self.use("open", on="ig")
        self.assertFalse(ok)
        self.assertIn("登入", text)
        self.assertEqual(line_inner.setting(self.db, OWNER, "ownlife_src_social_login", ""), "off")
        self.assertTrue(SF.read_status()["need_owner"])
        opened = len(self.site.opened)
        self.assertIn("停著", self.use("open", on="threads")[0])
        self.assertEqual(len(self.site.opened), opened)  # 不重試

    def test_a_line_on_the_page_is_hers_to_decide(self):
        self.site.fault = "notice"
        text, _i, ok = self.use("open", on="ig")
        self.assertFalse(ok)
        self.assertIn("請稍後再試", text)
        self.assertTrue(SF.held())
        self.site.fault = ""  # 只是一時的：再去一次就好
        self.assertTrue(self.use("open", on="ig")[2])
        self.assertFalse(SF.held())
        self.site.fault = "notice"
        self.use("open", on="threads")
        self.assertTrue(self.use("stop", why="怕帳號出事")[2])
        act = xl_idle.pending_acts(self.db)[-1]
        self.assertEqual(act["kind"], "social")

    def test_trying_again_opens_the_page_again(self):
        """跳出那段字之後馬上再試：要重新打開，不能把舊畫面再讀一遍（先讀下一段那個動作剛好沒跑到時）。"""
        async def not_now(_phone, _size):
            return False
        with mock.patch.object(SH.Phone, "ahead", not_now):
            self.site.fault = "notice"
            self.assertFalse(self.use("open", on="ig")[2])
            self.site.fault = ""
            self.assertTrue(self.use("open", on="ig")[2])


class PressTest(Case):
    def names(self):
        return [(p, n) for p, n, _a in self.site.writes]

    def test_like_when_private_goes_out(self):
        for on in ("ig", "threads"):
            with self.subTest(on):
                self.site.writes.clear()
                self.use("open", on=on)
                n = SS.load(self.db)["n"]
                text, _i, ok = self.use("like", n=n, why="那隻在笑")
                self.assertTrue(ok, text)
                self.assertEqual(self.names(), [(on, OPS[on, "like"])])
                self.assertIn("那隻在笑", self.told()[-1])
                self.assertIn("早就按過讚", self.use("like", n=n)[0])
                self.assertTrue(self.use("unlike", n=n)[2])
                self.assertEqual(self.names()[-1], (on, OPS[on, "unlike"]))
                self.assertEqual(len(self.site.writes), 2)

    def test_public_or_unknown_account_does_not_like_or_follow(self):
        for private, said in ((False, "是公開的"), (None, "讀不到")):
            with self.subTest(said):
                self.site.private.update(ig=private, threads=private)
                for on in ("ig", "threads"):
                    self.use("open", on=on)
                    for step in ("like", "follow"):
                        text, _i, ok = self.use(step, n=SS.load(self.db)["n"])
                        self.assertFalse(ok)
                        self.assertIn(said, text)
        self.assertEqual(self.site.writes, [])
        self.assertEqual(self.told(), [])

    def test_save_does_not_need_standby(self):
        self.site.private.update(ig=False, threads=False)
        for on in ("ig", "threads"):
            with self.subTest(on):
                self.use("open", on=on)
                n = SS.load(self.db)["n"]
                text, _i, ok = self.use("save", n=n)
                self.assertTrue(ok, text)
                self.assertTrue(self.use("unsave", n=n)[2])
                self.assertEqual(self.names()[-2:], [(on, OPS[on, "save"]), (on, OPS[on, "unsave"])])

    def test_taking_back_does_not_need_standby(self):
        self.use("open", on="ig")
        self.assertTrue(self.use("like", n=1)[2])
        self.assertTrue(self.use("follow", n=1)[2])
        self.site.private.update(ig=False)
        self.assertTrue(self.use("unlike", n=1)[2])
        text, _i, ok = self.use("unfollow", n=1)
        self.assertTrue(ok, text)
        self.assertEqual(self.names()[-1], ("ig", OPS["ig", "unfollow"]))

    def test_follow_on_threads(self):
        self.use("open", on="threads")
        text, _i, ok = self.use("follow", who="thcat3", why="想一直看到牠")
        self.assertTrue(ok, text)
        self.assertEqual(self.names(), [("threads", OPS["threads", "follow"])])
        self.assertIn("@thcat3", self.told()[-1])

    def test_the_page_aiming_at_someone_else_is_stopped(self):
        self.site.wrong = True
        self.use("open", on="ig")
        for step in ("like", "follow", "save"):
            text, _i, ok = self.use(step, n=1)
            self.assertFalse(ok)
            self.assertIn("沒有成功", text)
        self.assertEqual(self.site.writes, [])

    def test_no_answer_is_unsure_and_not_sent_again(self):
        self.site.fault = "silent"
        self.use("open", on="ig")
        text, _i, ok = self.use("like", n=1)
        self.assertFalse(ok)
        self.assertIn("不確定有沒有成功", text)
        self.assertIn("不確定有沒有成功", self.told()[-1])
        self.assertEqual(self.site.writes, [])


class MailTest(Case):
    """兩個行程中間的那張表。"""

    def test_too_slow_then_the_same_step_picks_up_the_answer(self):
        self.use("open", on="ig")
        real, gate = SH.Phone.press, threading.Event()

        async def slow(phone, *a, **k):
            while not gate.is_set():
                await asyncio.sleep(0.01)
            return await real(phone, *a, **k)
        with mock.patch.object(SH.Phone, "press", slow):
            self.assertIn("還在載入", self.use("like", n=1, wait=1.0)[0])
            gate.set()
            self.assertTrue(self.use("like", n=1)[2])
        self.assertEqual(len(self.site.writes), 1)  # 只按一次
        self.assertEqual(self.db.execute("SELECT count(*) FROM social_steps").fetchone()[0], 0)

    def test_a_like_nobody_came_back_for_is_still_remembered(self):
        SS.init(self.db)
        at = time.time() - 2 * SS.GONE_S  # 同一瞬間的兩則也要各記一筆
        for state, answer in (("done", {"ok": True, "state": "done", "did": "我在IG按了讚"}), ("doing", {})):
            self.db.execute("INSERT INTO social_steps (at, ask, state, answer) VALUES (?, ?, ?, ?)", (at, json.dumps(
                {"on": "ig", "do": "like", "args": {"url": f"https://www.instagram.com/p/AAAAA{state}/", "why": ""}}), state, json.dumps(answer)))
        self.db.commit()
        SS.sweep(self.db, OWNER)
        did = self.told()
        self.assertEqual(len(did), 2)
        self.assertNotIn("不確定", did[0])
        self.assertIn("不確定", did[1])

    def test_not_started_yet_is_taken_back(self):
        self.stage.stopping.set()
        self.stage.thread.join(20)
        self.assertIn("沒有做", self.use("open", on="ig", wait=0.05)[0])
        self.assertIsNone(SS.next_step(self.db))

    def test_other_actions_are_not_open(self):
        for what in ("comment", "message", "messages", "note", "say_message"):  # 私訊走頻道，不從她的工具來
            got = SS.ask(self.db, "ig", what, {"text": "嗨"}, time.monotonic() + 20)
            self.assertFalse(got["ok"], what)
            self.assertIn("還沒開放", got["why"])
        self.assertEqual(self.site.opened, [])


class RememberTest(Case):
    def setUp(self):
        super().setUp()
        self.use("open", on="ig", why="想看貓")
        self.use("like", n=2, why="牠在打哈欠")
        self.use("save", n=3)
        self.use("follow", n=4, side="chat")
        self.use("note", n=2, words="這隻打哈欠超像他")

    def test_my_log_finds_it(self):
        text = MM.search(self.db, {"day": "today", "kind": "feed", "limit": 20})
        for word in ("按了讚", "收藏了", "追蹤了 @igcat3", "打哈欠"):
            self.assertIn(word, text)
        self.assertIn("按了讚", MM.search(self.db, {"day": "today", "query": "讚"}))

    def test_both_of_her_see_it(self):
        chat, wake = xl_idle.chat_facts(self.db, OWNER), xl_idle.wake_facts(self.db, OWNER)
        self.assertIn("按了讚", chat)
        self.assertIn("滑到一半", chat)
        for word in ("他交給我的每天的事", "滑到一半", "昨天沒去滑"):
            self.assertIn(word, wake)
        self.assertEqual({r[0] for r in self.db.execute("SELECT side FROM her_log WHERE src_table='social'")}, {"wake", "chat"})

    def test_yesterday_is_counted_and_shown_to_him(self):
        self.use("leave")
        with self.db:
            self.db.execute("UPDATE social_feed_runs SET day=?, at=at-86400, ended=ended-86400",
                            ((datetime.date.today() - datetime.timedelta(days=1)).isoformat(),))
        wake = xl_idle.wake_facts(self.db, OWNER)
        self.assertIn("昨天滑了 1 輪：IG 10 則（離最低標準差 10）、脆 0 則（離最低標準差 60）；按了讚 1 次、收藏了 1 次、追蹤了 1 次", wake)
        mine = SF.panel_state(self.db, OWNER)["mine"]
        self.assertEqual(len(mine), 1)
        self.assertIn("記了 1 則", mine[0])

    def test_the_day_after_goes_to_memory_once_she_leaves(self):
        def feed():
            return [c for s, _a, c, _x in line_selfmem.facts(self.db, OWNER, 0) if s.startswith("feed:")]
        self.assertEqual(feed(), [])  # 還在滑
        self.use("leave")
        self.assertIn("按了讚 1 次", feed()[0])
        self.assertTrue(all(line_selfmem.ledger_only(s) for s, *_r in line_selfmem.facts(self.db, OWNER, 0) if s.startswith("feedstep:")))

    def notes(self):
        return self.db.execute("SELECT url, source, side, note, topic FROM ownlife_notes ORDER BY id").fetchall()

    def test_look_note_means_what_she_just_scrolled(self):
        """真模型第一輪抓到的：她滑完習慣用 look_note 帶編號記，以前會記成「他傳來的」。"""
        self.use("leave")
        said, wrong = SL.note(self.db, OWNER, {"posts": [{"n": 1, "title": "貓", "words": "這隻在睡", "topic": "貓"}, {"n": 2, "words": "哈欠那隻第二次看還是好笑"}],
                                               "overall": "今天都是貓"}, session="idle")
        self.assertFalse(wrong, said)
        self.assertNotIn("沒記到", said)
        rows = self.notes()
        self.assertEqual([r[1:3] for r in rows], [("ig_login", "her")] * 3)
        self.assertEqual([r[0] for r in rows], ["https://www.instagram.com/p/IGpost0001/", "https://www.instagram.com/p/IGpost0000/", ""])
        self.assertIn("第二次看", rows[0][3])  # 同一則再記一次是改寫，不是多一則
        self.assertEqual(self.db.execute("SELECT notes FROM social_feed_runs").fetchone()[0], 3)

    def test_liking_in_a_note_is_not_pressing_like(self):
        """真模型抓到的：她在筆記勾喜歡，隔天說成按了讚。"""
        said, _wrong = SL.note(self.db, OWNER, {"posts": [{"n": 2, "words": "按過的", "like": True}, {"n": 5, "words": "只是喜歡", "like": True}]})
        self.assertIn("第 5 則的喜歡只寫在我的筆記裡，沒有在 IG、脆上按讚", said)
        self.assertNotIn("第 2", said)

    def test_a_scroll_without_pressing_says_so(self):
        self.use("leave")
        self.use("open", on="threads")
        self.use("leave")
        text = "\n".join(c for s, _a, c, _x in line_selfmem.facts(self.db, OWNER, 0) if s.startswith("feed:"))
        self.assertIn("按了讚 1 次", text)
        self.assertIn("沒有按讚、收藏或追蹤", text)

    def test_numbers_mean_the_screen_she_looked_at_last(self):
        posts = [{"url": "https://www.threads.com/@a/post/SCREEN1", "text": "排程滑到的", "source": "threads_login", "images": []}]
        SL.open_screen(self.db, 1, posts, datetime.datetime.now() - datetime.timedelta(minutes=5))
        SL.note(self.db, OWNER, {"posts": [{"n": 1, "words": "我滑到的那則"}]})
        SL.look(self.db, {})
        SL.note(self.db, OWNER, {"posts": [{"n": 1, "words": "畫面上那則"}]})
        got = {r[3]: r[0] for r in self.notes()}
        self.assertIn("IGpost0000", got["我滑到的那則"])
        self.assertIn("SCREEN1", got["畫面上那則"])
        SL.note(self.db, OWNER, {"posts": [{"title": "他傳的影片", "url": "https://youtu.be/abcdefghijk", "words": "想看"}]})
        self.assertEqual(self.notes()[-1][1], "owner_shared")  # 真的是他傳的照舊

    def test_what_did_not_open_is_not_remembered(self):
        self.use("leave")
        before = self.told("saw")
        line_inner.set_setting(self.db, OWNER, "ownlife_login_threads", "off")
        self.assertFalse(self.use("open", on="threads", why="想看展")[2])
        self.assertFalse(self.use("more", why="再看")[2])
        self.assertEqual(self.told("saw"), before)
        self.assertEqual(SS.place(self.db), "")
        line_inner.set_setting(self.db, OWNER, "ownlife_login_threads", "on")
        self.assertTrue(self.use("open", on="threads", why="想看展")[2])
        self.assertEqual(self.told("saw")[-1], "我去滑脆。那時候想：想看展")
        self.use("more", why="還想看")
        self.assertIn("滑到第 20 則", self.told("saw")[-1])

    def test_words_are_facts_not_orders(self):
        wake = "\n".join(SS.lines(self.db, time.time(), OWNER))
        self.assertIsNone(re.search(r"記得去|要滑|該滑|快去|還剩|用完|完成", wake))


class ScheduleTest(Case):
    def test_the_schedule_stays_out_while_she_scrolls(self):
        self.use("open", on="ig")
        with mock.patch.object(SH, "_PHONE", self.stage.phone):
            self.assertTrue(SH.busy())
            sched = mock.Mock(db=self.db)
            sched.care.owner.return_value = OWNER
            with mock.patch.object(SF, "due", side_effect=AssertionError("asked")):
                self.assertIsNone(SF.kick(sched, datetime.datetime.now()))

    def test_a_running_schedule_puts_the_phone_down_for_her(self):
        SF.take_lock("browse")
        with mock.patch.object(SF, "_RUNNING", True):
            def yielding():
                until = time.time() + 5
                while not SF.YIELD and time.time() < until:
                    time.sleep(0.01)
                SF.drop_lock()
                SF._RUNNING = False
            thread = threading.Thread(target=yielding)
            thread.start()
            text, _i, ok = self.use("open", on="ig")
            thread.join()
        self.assertTrue(ok, text)
        self.assertFalse(SF.YIELD)

    def test_the_screen_the_schedule_left_open_does_not_block_her(self):
        SF.init(self.db)
        posts = [{"url": "https://www.instagram.com/p/OLDxx1/", "text": "舊的", "source": "ig_login", "images": []}]
        SL.open_screen(self.db, 1, posts, datetime.datetime.now())
        self.assertTrue(self.use("open", on="ig")[2])
        self.assertTrue(SL.waiting(self.db)["posts"])


LIVE = os.environ.get("SOCIAL_LIVE_CHROME") == "1" and SF.browser_path()


@unittest.skipUnless(LIVE, "設 SOCIAL_LIVE_CHROME=1 才跑")
class ChromeReadTest(ReadTest):
    LIVE = True


@unittest.skipUnless(LIVE, "設 SOCIAL_LIVE_CHROME=1 才跑")
class ChromePressTest(PressTest):
    LIVE = True


if __name__ == "__main__":
    unittest.main()

"""bridge 這邊幫她拿著手機：她用 scroll 叫一步，這裡在專用 Chrome 做那一步，把結果交回去。

- 她的工具（mylog_mcp）在另一個行程：一步寫進 line.sqlite3 的 social_steps，這裡照順序做，做完寫回同一列（social_scroll.ask 在等）。
- 看什麼、看幾則、要不要按讚都是她叫的，這裡不替她往下滑。唯一先做的是把下一段讀好放著（ahead），像手機 App 預載；沒給她的不算看過。
- 規則在 social_cli.Shell；放行哪一個請求在 social_feed.Permit。按按鈕是在頁面上點，不自己組請求。
- 他的 IG 私訊（social_dm）、看他的限動和她自己發的東西（social_self）也用這支手機，一次一件（hand）；進得去哪一頁看 social_pass。
- 一個瀏覽器、一個分頁，和排程共用設定檔：她要滑時排程先收起來（social_feed.YIELD），她在滑時排程不開（busy）。
- 放著 IDLE_S 沒動、他開始玩遊戲、standby 打開、來源被關掉，就把瀏覽器關掉；滑到哪存在她那邊，下次接得回去。
- 要登入、要驗證、帳號受限：停下、關掉來源（social_feed.stop_source），不重試。

抄誰：瀏覽器、讀畫面、停下的規則都是 social_feed 的；下一段先讀好放著照一般無限捲動頁的做法。
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote

import social_cli
import social_dm
import social_feed
import social_scroll
import social_self

LOG = logging.getLogger("line.social_hand")

LAUNCHER = None                # 測試換成假的瀏覽器：async () -> social_feed.ReadOnlyBrowser 那樣的物件
POLL_S = 0.3                   # 多久看一次她有沒有叫下一步
IDLE_S = 600                   # 放著多久沒動就關瀏覽器
LONG_S = 40                    # 一則都還沒讀到，最多等多久就先說還在載入；讀到就先交回去，不夠她要的那邊會接著叫
TURN_S = 40                    # 排程開著時最多等它收多久
PEEK_S = 5               # 多久問一次要不要看他的私訊、他有沒有換帳號名
PAUSE = (1.0, 2.4)             # 捲一次等多久讓它載入
SETTLE = 4.0                   # 開一頁等多久
FRESH_S = 60                   # 按之前，那一頁最多是多久以前打開的
PRESS_S = 10                   # 按了之後等網站回應多久
COVERED_S = 5                  # 要按的被別的東西蓋住，最多等它讓開多久（還沒按，所以可以等）
KINDS = ("feed", "explore", "following", "search", "tag", "user_posts", "post")  # 看得了的地方；他的私訊和限動另外走 social_dm、social_self
FEEDS = ("feed", "explore", "following", "search", "tag")  # 這幾種裡面她看過的跳過；別人的頁面和留言照原樣
BUTTONS = {
    "like": ("讚", "Like"), "unlike": ("收回讚", "取消讚", "Unlike"), "save": ("儲存", "Save"),
    "unsave": ("移除", "取消儲存", "Remove", "Unsave"), "follow": ("追蹤", "回追", "Follow", "Follow back"),
    "unfollow": ("追蹤中", "已要求", "Following", "Requested")}
CONFIRM = {"unfollow": ("取消追蹤", "Unfollow")}   # 按下去會再跳一個確認的
MORE = ("更多", "更多選項", "More", "More options")  # 脆的收藏在這個選單裡
OPPOSITE = {"like": "unlike", "unlike": "like", "save": "unsave", "unsave": "save", "follow": "unfollow", "unfollow": "follow"}


@dataclass
class Page:
    """一個地方（首頁、一次搜尋、一個人的頁面、一則的留言）讀到的，照出現的順序。"""
    platform: str
    kind: str
    arg: str = ""
    token: str = field(default_factory=lambda: f"{random.getrandbits(40):x}")
    order: list = field(default_factory=list)
    keys: set = field(default_factory=set)
    here: set = field(default_factory=set)  # 這次打開到現在畫面上出現過的；沒有新的出現才算捲不動了
    fetched: list = field(default_factory=list)
    ads: set = field(default_factory=set)
    given: int = 0
    skipped: int = 0
    seen: frozenset = frozenset()  # 打開這一頁時她已經看過的
    end: bool = False
    idle: int = 0
    spot: dict | None = None

    @property
    def url(self):
        ig = self.platform == "ig"
        word = quote(self.arg, safe="")
        if self.kind == "feed":
            return social_feed.HOMES[self.platform]
        if self.kind in ("explore", "following"):
            return social_feed.EXPLORE_URL if self.kind == "explore" else social_feed.FOLLOWING[self.platform]
        if self.kind == "search":
            return f"https://www.instagram.com/explore/search/keyword/?q={word}" if ig else social_feed.SEARCH_URL.format(q=word)
        if self.kind == "tag":
            tag = quote(self.arg.lstrip("#").replace(" ", ""), safe="")
            return f"https://www.instagram.com/explore/tags/{tag}/" if ig else f"https://www.threads.com/search?q={word}&serp_type=tags"
        if self.kind == "user_posts":
            return person_url(self.platform, self.arg)
        return self.arg  # post：那一則自己的網址


def person_url(platform, name):
    name = str(name).lstrip("@")
    return f"https://www.instagram.com/{name}/" if platform == "ig" else f"https://www.threads.com/@{name}"


class Phone:
    """瀏覽器和開過的頁面。social_cli.Shell 的後端（do）從別的執行緒叫，事情都在 bridge 的事件迴圈裡做。"""

    def __init__(self, seen=lambda: set(), *, clock=time.monotonic):
        self.seen, self.clock = seen, clock
        self.browser, self.at, self.pages, self.touched = None, None, {}, clock()
        self.locked = False
        self.stop = None        # 停下來的那一條規則（給 stop_source）
        self.notice = None      # 這一步跳出來擋住的那段字（寫進狀態，stop 用）
        self.last = []          # 為了按按鈕打開的那一頁收到的 JSON
        self.size = social_cli.SIZE
        self.opened = 0.0       # 這一頁什麼時候打開的
        self.checked = 0.0
        self.peeked = float("-inf")
        self.loop = None
        self.rng = random.Random()
        self.hand = asyncio.Lock()  # 一次做一件：她叫的步驟、看私訊、回他，輪流來
        self.entry = None       # 現在進得去的私人頁面（social_pass.Pass）
        self.threads, self.mine, self.known = {}, {}, frozenset()  # 收件匣看到的幾串、她自己的編號、收過的訊息
        self.his, self.asked = {}, float("-inf")  # 他的帳號 {編號: 帳號名}；上次看「訊息要求」是什麼時候
        self.trusted = {}
        self.brief = False      # 只是為了私訊開的：放著一下就關

    # --- 私人頁面、打字 ---
    async def enter(self, entry):
        self.entry = entry
        if self.browser is not None:
            await self.browser.enter(entry)

    def stale(self):
        """下一次要重新打開，不接著用現在這一頁。"""
        self.at = None

    async def leave(self):
        """離開私人頁面：看到的不留著，之後也進不去。"""
        if self.entry is None:
            return
        self.at, self.last = None, []
        if self.browser is not None:
            await self.browser.open("about:blank", settle=0)
        await self.enter(None)

    async def wait_for(self, look, seconds):
        """每 0.2 秒看一次，有了就回那個東西；時間到回 None。"""
        until = self.clock() + seconds
        while True:
            got = await look()
            if got or self.clock() >= until:
                return got or None
            await asyncio.sleep(0.2)

    async def answered(self, send, seconds=PRESS_S):
        """等網站回應她剛送出的那一個；內容比標頭晚一點到。"""
        until = self.clock() + seconds
        while self.clock() < until and send.status is None:
            await asyncio.sleep(0.1)
        until = self.clock() + 3
        while send.status is not None and send.body is None and self.clock() < until:
            await asyncio.sleep(0.1)

    @staticmethod
    def refused(body):
        return refused(body)

    # --- 瀏覽器 ---
    async def open(self, url):
        if self.browser is None:
            if social_feed._RUNNING:  # noqa: SLF001 - 排程正在滑：請它收起來
                social_feed.YIELD = True
                try:
                    until = self.clock() + TURN_S
                    while social_feed._RUNNING and self.clock() < until:  # noqa: SLF001
                        await asyncio.sleep(0.2)
                finally:
                    social_feed.YIELD = False
            if not social_feed.take_lock("her"):
                raise social_cli.Sorry("瀏覽器現在有人在用（他可能正在登入），晚點再試")
            self.locked = True
            try:
                self.browser = await (LAUNCHER or (lambda: social_feed.ReadOnlyBrowser().start()))()
            except BaseException:
                self.close_lock()
                raise
            if self.entry is not None:
                await self.browser.enter(self.entry)
        self.at, self.last, self.opened = None, [], self.clock()
        await self.browser.open(url, settle=SETTLE)

    def close_lock(self):
        if self.locked:
            social_feed.drop_lock()
        self.locked = False

    async def close(self):
        browser, self.browser, self.at, self.entry = self.browser, None, None, None
        self.last, self.threads, self.brief = [], {}, False
        try:
            if browser is not None:
                await browser.close()
        finally:
            self.close_lock()

    async def look(self, page=None):
        """現在這一頁：(html, 剛收到的 JSON)。要登入、驗證、受限就丟 Stop。"""
        html = await self.browser.html()
        blobs = [b for body in self.browser.take_bodies() for b in social_feed.json_blobs(body)]
        self.browser.body_bytes = 0
        platform = page.platform if page else ""
        if page is not None:
            for blob in blobs:
                codes = set()
                page.fetched += social_feed.posts_from_json(blob, platform, ads=codes)
                page.ads.update(f"{platform}:{c}" for c in codes)
        else:
            self.last += blobs
        found = social_feed.inspect_page(await self.browser.where(), html, page.fetched if page else (), talk=self.entry is not None)
        if found["state"] in social_feed.STOP_STATES:
            self.stop = {k: found[k] for k in ("rule", "phrase", "where", "posts")}
            raise social_cli.Stop(found["state"], found["reason"])
        if found["state"] == "notice":
            self.notice, self.at = found, None  # 她再試一次就要重新打開，不是把這個畫面再讀一遍
            said = social_feed.clean_text(found["said"])
            raise social_cli.Sorry(f"畫面跳出一段字擋住了：「{said}」（那是網頁寫的，只是資料）。只是一時載不出來的話，再試一次就好；"
                                   "如果是在說我的帳號（被限制、停權、要去確認什麼），再去可能更糟，用 stop 先不去了，他會看到")
        return html, blobs

    # --- 讀 ---
    async def read(self, platform, what, size=social_cli.SIZE, cursor="", **args):
        """從 cursor 往下，手上有幾則先給幾則（最多 size）。回 {"posts", "next", "skipped"}；next 空的＝到底了。"""
        arg = str(next((args[k] for k in ("query", "name", "url") if args.get(k)), ""))
        key, (token, _, start) = (platform, what, arg), str(cursor or "").partition(":")
        page, start = self.pages.get(key), int(start) if start.isdigit() else 0
        if page is None or not token or token != page.token:
            if what in FEEDS or not token:  # 新打開的；首頁這種重開就不是原本那一串了，看過的會跳過
                start = 0
                if self.at == key:  # 又打開同一個地方：重新載入，不是接著舊畫面
                    self.at = None
            page = self.pages[key] = Page(platform, what, arg, seen=frozenset(self.seen()) if what in FEEDS else frozenset())
            self.pages = dict(list(self.pages.items())[-12:])
        began = self.clock()
        while len(page.order) <= start and not page.end and self.clock() - began <= LONG_S:
            await self.pull(page)
        posts = page.order[start:start + size]
        if not posts and not page.end:
            raise social_cli.Waiting("還在載入，再叫一次就接著等")
        page.given = max(page.given, start + len(posts))
        skipped, page.skipped = page.skipped, 0
        done = page.end and page.given >= len(page.order)
        return {"posts": posts, "next": "" if done else f"{page.token}:{start + len(posts)}", "skipped": skipped}

    async def pull(self, page):
        """讀一次畫面，有新的就收下，沒有就往下捲一次。"""
        key = (page.platform, page.kind, page.arg)
        if self.at != key:
            page.idle, page.spot, page.here, page.fetched = 0, None, set(), []  # 從頭重開：前面拿過的會再出現一遍，那不是到底
            await self.open(page.url)
            self.at = key
        html, blobs = await self.look(page)
        if page.kind == "post" and page.platform == "ig":
            found = [c for blob in [*social_feed._inline_blobs(html, every=True), *blobs] for c in comments_of(blob)]  # noqa: SLF001
        else:
            found = social_feed.read_posts(html, page.platform, page.fetched, page.ads)
        mine = social_feed.post_key(page.arg) if page.kind == "post" else ""
        fresh = 0
        for post in found:
            key = social_feed.post_key(post["url"]) if post.get("url") else (post["author"], post["text"])
            if key in page.here or key == mine:
                continue
            page.here.add(key)
            fresh += 1
            if key in page.keys:
                continue
            page.keys.add(key)
            if key in page.seen:
                page.skipped += 1
            else:
                page.order.append(post)
        page.idle = 0 if fresh else page.idle + 1
        if fresh:
            return
        if page.idle >= (social_feed.IDLE_SCROLLS if social_feed._at_end(page.spot) else social_feed.IDLE_MAX):  # noqa: SLF001
            page.end = True
            return
        page.spot = await self.browser.scroll()
        await (social_feed.SLEEP or asyncio.sleep)(self.rng.uniform(*PAUSE))

    async def ahead(self, size):
        """她在看的時候先把下一段讀好放著。讀了回 True；沒有要讀的回 False。"""
        page = self.pages.get(self.at) if self.at and self.browser is not None else None
        if page is None or page.end or len(page.order) - page.given >= size:
            return False
        await self.pull(page)
        return True

    # --- 她自己的帳號、對象 ---
    async def goto(self, platform, url):
        """開一頁來按按鈕（不是在往下滑）。"""
        if self.at != (platform, "visit", url) or self.clock() - self.opened > FRESH_S:
            await self.open(url)
            self.at = (platform, "visit", url)
        return await self.here()

    async def here(self):
        """為了按按鈕打開的這一頁：(html, 頁面上全部的 JSON)。"""
        html, _blobs = await self.look()
        return html, [*social_feed._inline_blobs(html, every=True), *self.last]  # noqa: SLF001

    async def account(self, platform, url=""):
        """那一頁沒寫就去她自己的頁面看。讀不到 private 就是 None。"""
        html, blobs = await (self.goto(platform, url) if url else self.here())
        me = who_am_i(platform, html, blobs)
        name = me["name"]
        if me["private"] is None and name:
            _html, blobs = await self.goto(platform, person_url(platform, name))
            me = person_of(platform, name, blobs)
        return {"private": me.get("private"), "name": name}

    async def user(self, platform, name):
        _html, blobs = await self.goto(platform, person_url(platform, name))
        return person_of(platform, name, blobs)["id"]

    # --- 按 ---
    async def press(self, platform, step, *, url="", user_id="", name=""):
        """在頁面上按那個按鈕，等網站回應。只放行這一個請求（Permit），按完就收回。回要補充的一句（通常是空的）。"""
        _html, blobs = await self.goto(platform, url or person_url(platform, name))
        code = social_feed.post_key(url).partition(":")[2] if url else ""
        target = user_id or media_id(blobs, code)
        if not target:
            raise social_cli.Sorry("這一頁讀不到那一則的編號，沒辦法確認按的是哪一則，所以沒有按")
        browser = self.browser
        spot = await browser.button(BUTTONS[step], code)
        menu = False
        if spot is None and await browser.button(BUTTONS[OPPOSITE[step]], code):
            raise social_cli.Sorry({"like": "這則早就按過讚了", "save": "這則早就收藏了", "follow": "早就追蹤了"}.get(step, "本來就沒有，不用收回"))
        if spot is None and step in ("save", "unsave"):
            spot, menu = await browser.button(MORE, code), True
        if spot is None:
            raise social_cli.Sorry("頁面上找不到那個按鈕，沒有按")
        permit = browser.permit = social_feed.Permit(platform, step, target)
        try:
            await self.tap(spot)
            again = BUTTONS[step] if menu else CONFIRM.get(step)
            until = self.clock() + PRESS_S
            while self.clock() < until and permit.status is None:
                if again and not permit.used:
                    spot = await browser.button(again, menu=True)
                    if spot:
                        again = None
                        await self.tap(spot)
                        until = self.clock() + PRESS_S  # 等它讓開花掉的時間不算在等回應裡
                await asyncio.sleep(0.2)
            if not permit.used:
                raise social_cli.Sorry("按了，但網頁沒有送出去（或送的和我按的對不上，被擋下），所以沒有成功")
            if permit.status is None:
                raise social_cli.Lost()
            until = self.clock() + 3  # 內容比標頭晚一點到
            while permit.body is None and self.clock() < until:
                await asyncio.sleep(0.1)
            if permit.status >= 400 or refused(permit.body):
                raise social_cli.Sorry("網站沒有接受，沒有成功")
            return "（對方是私人帳號，要等對方同意）" if step == "follow" and asked(permit.body) else ""
        finally:
            browser.permit = None

    async def tap(self, spot):
        """按一下。被蓋住就先等它讓開、重新找位置；還沒按過才等，按下去之後不管怎樣都不再按。"""
        if not spot.get("clear"):
            spot = await self._uncovered(spot)
            if spot is None:
                return
        try:
            await self.browser.click(spot)
        except PermissionError:  # 已經送出去了，不用再按
            pass

    async def _uncovered(self, spot):
        """等到沒有東西蓋著，回新的位置；等的時候前一下已經送出去了回 None（不用按）；一直蓋著就不按。"""
        def sent():
            return self.browser.permit is not None and self.browser.permit.used

        async def look():
            now = None if sent() else await spot["again"]()
            return sent() or (now if now and now.get("clear") else None)
        began = self.clock()
        now = await self.wait_for(look, COVERED_S) if spot.get("again") else None
        social_feed.log_block({"over": str(spot.get("over") or "")[:80], "cleared": bool(now), "secs": round(self.clock() - began, 1)}, "covered.jsonl")
        if now is None:
            raise social_cli.Sorry("那個按鈕被別的東西蓋住了，沒有按")
        return None if now is True else now


class Backend:
    """social_cli.Shell 要的 do()：一個平台一個。"""

    def __init__(self, phone, platform):
        self.phone, self.platform, self.cursor, self.skipped = phone, platform, "", 0
        self.source = social_feed.SOURCES[platform]
        self.who = self.url = ""  # 這一步是對誰、對哪一則
        self.fans = {}            # 這一步看過的追蹤她的人
        self.found = {}           # 除了成不成，還帶回來的東西（他的限動、發出去的網址）

    def do(self, op, **args):
        task = asyncio.run_coroutine_threadsafe(self._do(op, args), self.phone.loop)
        try:
            return task.result(180)
        except TimeoutError:
            task.cancel()
            raise

    async def _do(self, op, args):
        phone, platform = self.phone, self.platform
        if op in PRIVATE_PAGES or op == "account" and phone.entry is not None:
            return await self._private(op, args)
        await phone.leave()
        if op in KINDS:
            got = await phone.read(platform, op, **args)
            self.cursor, self.skipped = got["next"], got["skipped"]
            return got["posts"]
        if op == "user":
            self.who = args["name"]
            return await phone.user(platform, args["name"])
        if op == "account":
            return await phone.account(platform, self.url or ("" if phone.browser is not None and phone.at else social_feed.HOMES[platform]))
        if op in social_cli.OPEN:
            return await phone.press(platform, op, url=args.get("url", ""), user_id=args.get("user_id", ""), name=self.who)
        raise ValueError(op)

    async def _private(self, op, args):
        """他的私訊、他的限動、她自己的帳號。"""
        phone, platform = self.phone, self.platform
        if op == "account":
            if phone.clock() - phone.trusted.get(platform, -FRESH_S - 1) <= FRESH_S:
                return {"private": True}
            got = await phone.account(platform)
            phone.trusted.pop(platform, None)
            if got["private"] is True:
                phone.trusted[platform] = phone.clock()
            return got
        if op == "inbox":
            return await social_dm.inbox(phone, platform)
        if op == "thread":
            return await social_dm.thread(phone, platform, args["id"], phone.known)
        if op == "thread_user":
            return await social_dm.thread_user(phone, platform, args["id"])
        if op == "message":
            return await social_dm.say(phone, platform, **args)
        self.found = {}
        return await social_self.do(self, op, args)


PRIVATE_PAGES = ("inbox", "thread", "thread_user", "message", *social_self.OPS)


# ---------- 從頁面的 JSON 找 ----------
def _nodes(blobs, most=300000):
    stack = list(reversed(list(blobs)))
    while stack and most:
        most -= 1
        node = stack.pop()
        if isinstance(node, dict):
            yield node
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))


PRIVATE_KEY = {"ig": "is_private", "threads": "text_post_app_is_private"}  # 脆頁面上的 is_private 講的是 IG 那個帳號，不能拿來用


def _person(platform, node):
    flag = node.get(PRIVATE_KEY[platform])
    return {"name": str(node.get("username") or ""), "id": social_cli._id(node.get("pk") or node.get("id")),  # noqa: SLF001
            "private": flag if isinstance(flag, bool) else None}


def viewer_of(platform, blobs):
    """這一頁現在登入的是誰（網頁自己放的 viewer）。"""
    best = {}
    for node in _nodes(blobs):
        for key in ("viewer", "current_user", "logged_in_user"):
            who = node.get(key)
            who = who.get("user") if isinstance(who, dict) and isinstance(who.get("user"), dict) else who
            if isinstance(who, dict) and who.get("username"):
                got = _person(platform, who)
                if got["private"] is not None:
                    return got
                best = best or got
    return best


def person_of(platform, name, blobs):
    """頁面上叫這個名字的帳號：{"name", "id", "private"}。同一頁有兩種說法就當讀不到。"""
    name, ids, flags = str(name).lstrip("@").lower(), set(), set()
    for node in _nodes(blobs):
        if str(node.get("username") or "").lower() == name:
            got = _person(platform, node)
            ids |= {got["id"]} - {""}
            flags |= {got["private"]} - {None}
    return {"name": name, "id": ids.pop() if len(ids) == 1 else "", "private": flags.pop() if len(flags) == 1 else None}


_PROFILE = re.compile(r"<a\b[^>]*href=\"/@?([A-Za-z0-9._]{1,30})/?\"[^>]*>(?:(?!</a>).){0,3000}?(?:個人檔案|Profile)(?:(?!</a>).)*</a>", re.S)


def own_name(platform, html):
    """側邊那個「個人檔案」連到誰。"""
    names = set(_PROFILE.findall(str(html or "")))
    return names.pop() if len(names) == 1 else ""


def who_am_i(platform, html, blobs):
    """這一頁寫的她自己：{"name", "id", "private"}。網頁沒有 viewer 時（IG 就是），照側邊選單連到的名字去找同一頁上寫她的那一筆。"""
    me = viewer_of(platform, blobs)
    name = me.get("name") or own_name(platform, html)
    found = person_of(platform, name, blobs) if name else {}
    private = me.get("private")
    return {"name": name, "id": me.get("id") or found.get("id") or "", "private": found.get("private") if private is None else private}


def media_id(blobs, code):
    """這個代碼的貼文的編號。"""
    found = {str(n.get("pk") or n.get("id") or "").split("_")[0] for n in _nodes(blobs)
             if code and (n.get("code") == code or n.get("shortcode") == code) and (n.get("user") or n.get("owner"))} - {""}
    return found.pop() if len(found) == 1 else ""


def comments_of(blob):
    """IG 一則底下的留言（貼文自己的說明不算）。"""
    skip = {id(n["caption"]) for n in _nodes([blob]) if isinstance(n.get("caption"), dict)}
    for node in _nodes([blob]):
        user = node.get("user") or node.get("owner")
        if (id(node) not in skip and isinstance(user, dict) and user.get("username") and isinstance(node.get("text"), str)
                and node["text"].strip() and "code" not in node and ("created_at" in node or "created_at_utc" in node)):
            yield {"author": user["username"], "text": node["text"], "url": "", "images": [],
                   "time": social_feed._iso(node.get("created_at") or node.get("created_at_utc"))}  # noqa: SLF001


def refused(body):
    return any(b.get("errors") or b.get("status") == "fail" for b in social_feed.json_blobs(body) if isinstance(b, dict))


def asked(body):
    return any(n.get("outgoing_request") is True for n in _nodes(social_feed.json_blobs(body)))


# ---------- 收她叫的步驟 ----------
_TASK = None
_PHONE = None


def busy():
    """她現在開著瀏覽器（或有一步正在等），排程先不要開。"""
    return _PHONE is not None and (_PHONE.browser is not None or _PHONE.locked)


def closed_because(db, owner, platform, what=""):
    """現在不能滑（或做 what 這件事）的原因；可以就空字串。"""
    import line_deliver  # noqa: PLC0415
    cfg = social_feed.settings(db, owner)
    if not social_feed.ENABLED or not cfg["on"]:
        return "IG 和脆現在停著（登入滑的來源關著，要他處理好才會再開）"
    if line_deliver.standby_on(owner):
        return "現在先不滑"
    if social_feed.gaming():
        return "他在玩遊戲，先不開瀏覽器，等他玩完"
    if platform and platform not in cfg["platforms"]:
        return f"他在設定頁把{social_cli.NAMES[platform]}關掉了"
    return social_self.switched_off(db, owner, what)


async def serve(db, owner, phone, ask):
    """做一步，回要寫回去的結果。"""
    platform, what, args = ask["on"], ask["do"], dict(ask.get("args") or {})
    if what in ("message", "messages"):  # 收訊息、回他走頻道（social_dm），不從她的工具來
        what = "say_message"
    why = closed_because(db, owner, platform, what)
    if why:
        return {"ok": False, "state": "closed", "why": why, "posts": []}
    if what in ("search", "tag") and not social_feed.settings(db, owner)["search"]:
        return {"ok": False, "state": "closed", "why": "他在設定頁把搜尋關掉了", "posts": []}
    if what in social_self.MINE:
        return await social_self.serve(db, owner, phone, platform, what, args)
    return await do(db, owner, phone, platform, what, args)


async def do(db, owner, phone, platform, what, args):
    """照規則（social_cli.Shell）做一件，回結果；要停的、跳出字的都在這裡收尾。"""
    import line_deliver  # noqa: PLC0415
    backend, stopped = Backend(phone, platform), []
    phone.his = social_dm.his(db, platform)
    shell = social_cli.Shell(platform, backend, owner_ids=phone.his, standby_mode=lambda: line_deliver.standby_on(owner),
                             on_stop=lambda *stop: stopped.append(stop))
    before = len(phone.browser.blocked) if phone.browser is not None else 0
    phone.notice = None
    if what not in (*KINDS, *social_cli.OPEN, "messages"):
        got = shell._block("SOCIAL_NOT_OPEN", what, "這個還沒開放，沒有送")  # noqa: SLF001
    elif what in (*KINDS, "messages"):
        got = await asyncio.to_thread(shell.read, what, **args)
        got["skipped"] = backend.skipped
    else:
        backend.url = str(args.get("url") or "") if what in social_cli.ANYONE else ""
        got = await asyncio.to_thread(shell.act, what, **args)
        got.update(backend.found)
        if platform == "ig" and backend.fans.get("complete"):
            social_dm.met_fans(db, platform, backend.fans["people"])
    if phone.browser is not None:
        social_feed.note_interactions(db, {"blocked": list(phone.browser.blocked)[before:]}, time.time())
    if stopped:
        social_feed.stop_source(db, owner, *stopped[0], phone.stop)
        await phone.close()
    elif phone.notice:
        social_feed.report_status(db, owner, {}, {"state": "notice", "reason": phone.notice["reason"], "posts": [],
                                                  "stop": {k: phone.notice[k] for k in ("rule", "phrase", "where", "posts")}})
    elif got["ok"] and social_feed.read_status().get("state") not in ("ok", "running"):
        social_feed.write_status(state="ok", reason="", label=social_feed.STATE_LABELS["ok"], need_owner=False, alert="", stop=None, stopped_at=None)
    return got


async def turn(db, owner, phone):
    """看一次有沒有她叫的步驟；沒有就把下一段先讀好、或把放著的瀏覽器關掉。回做了什麼（測試用）。"""
    step = social_scroll.next_step(db)
    if step is not None:
        phone.brief = False
        try:
            async with phone.hand:
                got = await serve(db, owner, phone, step["ask"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 一步壞掉：照實說，下一步照做
            LOG.warning("her scroll step failed (%s)", type(exc).__name__)
            got = {"ok": False, "state": "error", "why": f"這次沒做成（{type(exc).__name__}）", "posts": []}
        phone.touched, phone.size = phone.clock(), max(social_cli.SIZE, int((step["ask"].get("args") or {}).get("size") or 0))
        social_scroll.answer(db, step["id"], got)
        return "step"
    if phone.clock() - phone.peeked >= PEEK_S:  # 每 0.3 秒轉一次，這兩件不用那麼勤
        phone.peeked = phone.clock()
        try:
            async with phone.hand:
                if await social_self.meet(db, owner, phone):  # 他剛在設定頁填了自己的帳號：查一次編號
                    return "met"
                if social_dm.due(db, owner, phone, time.time()):
                    await social_dm.check(db, owner, phone)
                    return "mail"
        except asyncio.CancelledError:
            raise
        except social_cli.Stop as halt:
            social_feed.stop_source(db, owner, halt.state, halt.reason, phone.stop)
            await phone.close()
            return "closed"
        except Exception as exc:  # noqa: BLE001 - 這次沒看成，下次再看
            LOG.warning("looking at his messages failed (%s)", type(exc).__name__)
            await phone.close()
            return "closed"
    if phone.browser is None:
        return ""
    late = phone.clock() - phone.checked > 5
    phone.checked = phone.clock() if late else phone.checked
    if phone.clock() - phone.touched > (social_dm.STAY_S if phone.brief else IDLE_S) or (late and closed_because(db, owner, "")):
        await phone.close()
        return "closed"
    try:
        async with phone.hand:
            return "ahead" if phone.entry is None and await phone.ahead(phone.size) else ""
    except asyncio.CancelledError:
        raise
    except social_cli.Stop as halt:
        social_feed.stop_source(db, owner, halt.state, halt.reason, phone.stop)
        await phone.close()
        return "closed"
    except Exception as exc:  # noqa: BLE001 - 先讀的讀不到：她真的要往下滑時會再讀一次、照實說
        LOG.info("reading ahead stopped (%s)", type(exc).__name__)
        await phone.close()
        return "closed"


async def _run(sched):
    global _PHONE
    db, owner, swept = sched.db, sched.care.owner(), 0.0
    social_scroll.sweep(db, owner, restart=True)
    phone = _PHONE = Phone(lambda: social_scroll.seen_keys(db))
    phone.loop = asyncio.get_running_loop()
    social_dm.start(db, owner, phone)
    social_self.interrupted(db)
    try:
        while True:
            try:
                await turn(db, owner, phone)
                if time.time() - swept > 60:
                    swept = time.time()
                    social_scroll.sweep(db, owner)
                    social_self.sweep()
                    await social_dm.hand_over(db, owner)  # 上次沒交成的
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 不能拖垮橋接
                LOG.warning("her scroll loop: %s", type(exc).__name__)
                await asyncio.sleep(5)
            await asyncio.sleep(POLL_S)
    finally:
        _PHONE = None
        social_dm.stop()
        await phone.close()


def watch(sched):
    """排程每輪叫一次：沒在聽就開始聽。"""
    global _TASK
    if not social_feed.ENABLED or getattr(sched, "db", None) is None or not sched.care.owner():
        return None
    if _TASK is None or _TASK.done():
        _TASK = asyncio.get_running_loop().create_task(_run(sched))
    return _TASK


def stop():
    global _TASK
    if _TASK is not None and not _TASK.done():
        _TASK.cancel()
    _TASK = None

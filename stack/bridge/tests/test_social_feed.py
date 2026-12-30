"""她用專用帳號滑 IG／Threads（只看不互動）。

這裡驗的是：
- 只讀鎖：讚、留言、追蹤、私訊、發文、轉發、儲存、檢舉、刪除的請求一律攔；graphql 的寫入（Mutation）攔；
  PUT／PATCH／DELETE 攔；私訊頁、通知頁、限動攔；IG 讀首頁用的 POST 不攔。攔到寫紀錄，互動類整次結束。
- 程式沒有互動動作：CDP 指令白名單沒有 Input／DOM；執行 JS 只能挑固定的三段（拿 HTML、看網址、捲動），
  裡面沒有點擊、送出、輸入、發請求；開網址只准兩個首頁和 Threads 搜尋頁。
- 不偽裝：啟動參數沒有改 UA、沒有關自動化旗標、預設不是 headless；視窗開在畫面外。
- 頁面狀態：登入頁、checkpoint、challenge、確認你是真人、帳號受限都認得；認得就停、來源關掉、寫狀態要使用者處理。
- 讀貼文：內嵌 JSON（IG／Threads 同一種媒體格式，廣告跳過）、讀取回應（for (;;); 開頭、一行一個）、HTML 結構後備。
- 一次滑：IG 首頁＋Threads 首頁＋Threads 搜尋合計不超過每次則數（預設 50）；看過的不收；玩遊戲旗標在就不開瀏覽器。
- IG 捲動後的貼文讀得到、IG 和 Threads 各約一半、IG 沒新的就看探索頁、診斷只有數字。
- 接進她的生活：貼文留在開著的畫面給她自己看（social_look，見 test_social_look.py），資料庫只有她自己寫的話；
  網址 30 天清；排程照每天次數和時段；設定頁預設關（使用者登入完才開）。
只用假資料（假 HTML、假瀏覽器）；不連真的 IG／Threads。資料庫、狀態檔放系統暫存區，測完刪掉。
真的開 Chrome 的那一組（本機假網站）要設 SOCIAL_LIVE_CHROME=1 才跑。"""
import asyncio
import datetime
import json
import os
import random
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

BRIDGE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for p in (BRIDGE, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_ownlife as OL  # noqa: E402
import social_feed as SF  # noqa: E402
import social_look as SL  # noqa: E402
from test_ownlife import Base, FakeWebUI, OWNER  # noqa: E402

NOW = datetime.datetime(2026, 12, 5, 15, 0)


# ---- 假資料 --------------------------------------------------------------------------------
def media(code, user, text, ts=1764900000, **extra):
    node = {"code": code, "user": {"username": user, "pk": "1"}, "taken_at": ts, "caption": {"text": text},
            "media_type": 1, "image_versions2": {"candidates": [{"url": "https://cdn.example/x.jpg"}]}}
    node.update(extra)
    return node


def threads_page(posts, ad=False):
    """像 Threads 的頁面：貼文放在 <script type="application/json" data-sjs> 的深層。"""
    items = [{"thread_items": [{"post": p}]} for p in posts]
    if ad:
        items.insert(0, {"thread_items": [{"post": media("ADxxxxx1", "brand", "買一送一", ad_id="9")}]})
    blob = {"require": [["ScheduledServerJS", "handle", None, [{"__bbox": {"result": {"data": {
        "feedData": {"edges": [{"node": {"text_post_app_thread": i}} for i in items]}}}}}]]]}
    return ("<html><head><title>Threads</title></head><body><div id='root'>…</div>"
            f"<script type=\"application/json\" data-sjs>{json.dumps(blob, ensure_ascii=False)}</script></body></html>")


def threads_posts(n, start=0, word="陶藝"):
    return [{**media(f"TH{start + i:05d}x", f"user{start + i}", f"今天看{word}第 {start + i} 爐，窯裡好熱 @friend{i} https://t.co/x"),
             "text_post_app_info": {"text_fragments": {"fragments": [{"plaintext": "片段"}]}}}
            for i in range(n)]


def ig_page(posts):
    blob = {"data": {"xdt_api__v1__feed__timeline__connection": {"edges": [{"node": {"media": p}} for p in posts]}}}
    return ("<html><body><main role='main'></main>"
            f"<script type=\"application/json\" data-content-len=\"1\">{json.dumps(blob, ensure_ascii=False)}</script>"
            "</body></html>")


def ig_posts(n, start=0):
    return [media(f"IG{start + i:05d}y", f"igcat{start + i}", f"貓咪第 {start + i} 天在曬太陽，好可愛 #貓") for i in range(n)]


LOGIN_HTML = "<html><body><form><input name='username'><input type='password' name='password'></form></body></html>"
CHALLENGE_HTML = "<html><body><h1>確認你是真人</h1><p>請完成以下步驟</p></body></html>"
RESTRICT_HTML = "<html><body><h2>We restrict certain activity to protect our community</h2></body></html>"


def threads_dom(texts, side="", dialog=""):
    """像瀏覽器排好的 Threads 頁：每則貼文一個 data-pressable-container，旁邊有側欄，最上面可能蓋一個對話框。"""
    boxes = "".join(
        f"<div data-pressable-container='true'><a href='/@dom{i}'>dom{i}</a><a href='/@dom{i}/post/DOMlf{i:03d}'>"
        f"<time datetime='2026-12-14T05:00:00.000Z'>1小時</time></a><span>{t}</span><span>回覆</span></div>"
        for i, t in enumerate(texts))
    shown = f"<div role='dialog' aria-modal='true'>{dialog}</div>" if dialog else ""
    return f"<html><body><nav>{side}</nav><main>{boxes}</main>{shown}</body></html>"


def ig_dom(texts, side="", dialog=""):
    boxes = "".join(
        f"<article><a href='/igdom{i}/'>igdom{i}</a><a href='/p/DOMig{i:03d}/'><time datetime='2026-12-14T05:00:00.000Z'>"
        f"1天</time></a><img alt='相片' src='b'><span>{t}</span></article>" for i, t in enumerate(texts))
    shown = f"<div role='dialog'>{dialog}</div>" if dialog else ""
    return f"<html><body><aside>{side}</aside><main>{boxes}</main>{shown}</body></html>"


class FakeBrowser:
    """假的瀏覽器：每個網址一串 HTML（第 n 次讀＝捲 n 次之後），記下開過的網址。"""

    def __init__(self, pages, where=None, abort_after=None):
        self.pages = pages
        self.where_map = where or {}
        self.opened = []
        self.reads = 0
        self.scrolls = 0
        self.url = "about:blank"
        self.index = 0
        self.aborted = ""
        self.abort_after = abort_after
        self.blocked = []
        self.closed = False
        self.bodies = []

    async def open(self, url):
        if not SF.allowed_url(url):
            raise PermissionError("url not allowed")
        self.opened.append(url)
        self.url, self.index = url, 0

    async def html(self):
        self.reads += 1
        if self.abort_after is not None and self.reads > self.abort_after:
            self.aborted = "互動端點"
            self.blocked.append({"method": "POST", "host": "www.instagram.com", "path": "/api/v1/web/likes/1/like/",
                                 "kind": "write", "why": "互動端點"})
        seq = self.pages.get(self.url) or ["<html></html>"]
        return seq[min(self.index, len(seq) - 1)]

    async def where(self):
        return self.where_map.get(self.url, self.url)

    async def scroll(self):
        self.scrolls += 1
        self.index += 1

    def take_bodies(self):
        out, self.bodies = self.bodies, []
        return out

    async def close(self):
        self.closed = True


def run(coro):
    return asyncio.run(coro)


async def no_sleep(_seconds):
    return None


class Sandbox(unittest.TestCase):
    """狀態檔、攔截紀錄放系統暫存區；玩遊戲旗標指到不存在的暫存路徑；等待改成不等。"""

    def setUp(self):
        self.box = tempfile.TemporaryDirectory()
        self.addCleanup(self.box.cleanup)
        self.flag = os.path.join(self.box.name, "buddy_gaming.flag")
        env = mock.patch.dict(os.environ, {"SOCIAL_DIR": os.path.join(self.box.name, "social"),
                                           "BUDDY_GAMING_FLAG": self.flag})
        env.start()
        self.addCleanup(env.stop)
        for p in (mock.patch.object(SF, "SLEEP", no_sleep), mock.patch.object(SF, "LAUNCHER", None),
                  mock.patch.object(SF, "ENABLED", False)):
            p.start()
            self.addCleanup(p.stop)

    def browse(self, pages, platforms=("ig", "threads"), posts=30, keywords=(), seen=frozenset(), **kw):
        browser = FakeBrowser(pages, **kw)

        async def launcher():
            return browser
        result = run(SF.browse(platforms, posts, keywords, seen, rng=random.Random(1), launcher=launcher))
        return result, browser


# ---- 第 2 層：請求檢查 ----------------------------------------------------------------------
class GuardTest(unittest.TestCase):
    def check(self, method, url, body="", headers=None):
        return SF.check_request(method, url, body, headers)

    def test_interaction_endpoints_blocked(self):
        for method, url in [
            ("POST", "https://www.instagram.com/api/v1/web/likes/3456/like/"),
            ("POST", "https://www.instagram.com/api/v1/web/likes/3456/unlike/"),
            ("POST", "https://www.instagram.com/api/v1/web/comments/3456/add/"),
            ("POST", "https://www.instagram.com/api/v1/friendships/create/789/"),
            ("POST", "https://www.instagram.com/api/v1/web/friendships/789/follow/"),
            ("POST", "https://i.instagram.com/api/v1/media/configure/"),
            ("POST", "https://www.instagram.com/rupload_igphoto/fb_uploader_1"),
            ("POST", "https://www.instagram.com/api/v1/web/save/3456/save/"),
            ("POST", "https://www.threads.com/api/v1/repost/create_repost/"),
            ("POST", "https://www.threads.com/api/v1/media/3456/delete/"),
            ("POST", "https://www.instagram.com/api/v1/direct_v2/threads/broadcast/text/"),
        ]:
            ok, kind, _ = self.check(method, url)
            self.assertFalse(ok, url)
            self.assertEqual(kind, "write", url)

    def test_other_write_methods_always_blocked(self):
        for method in ("PUT", "PATCH", "DELETE"):
            ok, kind, _ = self.check(method, "https://www.threads.com/api/v1/anything")
            self.assertEqual((ok, kind), (False, "write"))

    def test_graphql_mutations_blocked_queries_allowed(self):
        gql = "https://www.instagram.com/graphql/query"
        self.assertEqual(self.check("POST", gql, "av=1&fb_api_req_friendly_name=usePolarisLikeMediaLikeMutation&doc_id=1")[:2],
                         (False, "write"))
        self.assertEqual(self.check("POST", "https://www.threads.com/api/graphql", "doc_id=2",
                                    {"X-FB-Friendly-Name": "useBarcelonaRepostMutation"})[:2], (False, "write"))
        self.assertEqual(self.check("POST", gql, "fb_api_req_friendly_name=BarcelonaFollowButton&doc_id=3")[:2],
                         (False, "write"))
        self.assertEqual(self.check("POST", gql, '{"query":"mutation { like(id: 1) }"}')[:2], (False, "write"))
        for name in ("PolarisFeedTimelineRootQuery", "BarcelonaFeedPaginationDirectQuery",
                     "BarcelonaSearchResultsQuery", "PolarisPostActionLoadPostQueryQuery"):
            self.assertEqual(self.check("POST", gql, f"fb_api_req_friendly_name={name}&doc_id=4")[:2], (True, ""), name)

    def test_background_sync_blocked_but_not_interaction(self):
        """IG 網頁自己送的螢幕使用時間同步，照樣不送，但歸「背景同步」、不算互動。"""
        gql = "https://www.instagram.com/graphql/query"
        name = "IGScreenTimeService3SyncCallback_syncMutation"
        body = f"av=1&fb_api_caller_class=RelayModern&fb_api_req_friendly_name={name}&variables=%7B%7D&doc_id=9"
        for headers in (None, {"X-FB-Friendly-Name": name}, {"x-fb-friendly-name": name}):
            ok, kind, why = self.check("POST", gql, body, headers)
            self.assertEqual((ok, kind), (False, "background"), headers)
            self.assertIn(name, why)
        self.assertEqual(self.check("POST", "https://www.instagram.com/api/graphql", f"fb_api_req_friendly_name="
                                    "IGScreenTimeService4SyncCallback_syncMutation&doc_id=9")[:2], (False, "background"))
        self.assertEqual(self.check("POST", gql, f'{{"operationName":"{name}","variables":{{}}}}')[:2],
                         (False, "background"))

    THREADS_GQL = "https://www.threads.com/graphql/query"
    SCREEN = "useBarcelonaUpdateScreenTimeMutation"

    def test_site_own_requests_do_not_end_session(self):
        """螢幕使用時間、曝光統計不送也不結束；載入下一頁照樣放行。"""
        for name in (self.SCREEN, "useBarcelonaUpdateScreenTime2Mutation",
                     "useBarcelonaLogPostImpressionMutation", "BarcelonaPostImpressionsLoggerMutation",
                     "useCometAISupportConversationLoggerMutation", "CometTS2BitArrayLoggerMutation",
                     "useBarcelonaShareLinkOpenLoggerMutation"):
            body = f"av=1&fb_api_req_friendly_name={name}&variables=%7B%7D&doc_id=9"
            for headers in (None, {"X-FB-Friendly-Name": name}):
                ok, kind, why = self.check("POST", self.THREADS_GQL, body, headers)
                self.assertEqual((ok, kind), (False, "background"), name)
                self.assertIn(name, why)
        for url in ("https://www.threads.com/ajax/bz?__a=1", "https://www.instagram.com/ajax/qm/?__a=1",
                    "https://www.instagram.com/logging_client_events", "https://www.threads.com/csp/reporting/?m=c"):
            self.assertEqual(self.check("POST", url)[1], "", url)  # 統計用的 REST 位址本來就不算互動
        for name in ("BarcelonaFeedPaginationDirectQuery", "BarcelonaSearchResultsRefetchableQuery",
                     "PolarisFeedTimelineRootV2Query"):
            self.assertEqual(self.check("POST", self.THREADS_GQL, f"fb_api_req_friendly_name={name}&doc_id=4")[:2],
                             (True, ""), name)

    def test_threads_interactions_cannot_borrow_the_names(self):
        """會留下動作的照樣是互動；名字裡同時有統計字和動作字，算互動；夾帶別的 mutation 也算互動。"""
        for name in ("useBarcelonaLikeMutation", "useBarcelonaFollowMutation", "useBarcelonaCreateReplyMutation",
                     "useBarcelonaRepostMutation", "BarcelonaCreatePostMutation", "usePolarisStoriesV3SeenMutation",
                     "useBarcelonaDraftDeleteMutationMutation", "useTHHushMutationHushMutation",
                     "useBarcelonaLikeImpressionMutation", "BarcelonaFollowLoggerMutation",
                     "PolarisStorySeenImpressionMutation", "BarcelonaCreatePostLoggerMutation",
                     "useBarcelonaSetScreenTimeLimitMutation", "Fake" + self.SCREEN, self.SCREEN + "X",
                     "useBarcelonaCloggerMutation", "useBarcelonaShareLinkLoggerMutation",
                     "useBarcelonaRemoveViewerFromCustomFeedMutation"):
            self.assertEqual(self.check("POST", self.THREADS_GQL, f"fb_api_req_friendly_name={name}&doc_id=1")[:2],
                             (False, "write"), name)
        like = "useBarcelonaLikeMutation"
        for own in (self.SCREEN, "useBarcelonaLogPostImpressionMutation"):
            for body, headers in ((f"fb_api_req_friendly_name={own}", {"X-FB-Friendly-Name": like}),
                                  (f"fb_api_req_friendly_name={like}", {"X-FB-Friendly-Name": own}),
                                  (f"fb_api_req_friendly_name={own}&query=mutation%20%7B%20like%20%7D", None)):
                self.assertEqual(self.check("POST", self.THREADS_GQL, body, headers)[:2], (False, "write"), (own, body))

    def test_real_interactions_still_end_session(self):
        """白名單不能被借道：只要有一個名字不在白名單、或夾帶 mutation 文字、或打的是互動端點，照樣是互動。"""
        gql = "https://www.instagram.com/graphql/query"
        name = "IGScreenTimeService3SyncCallback_syncMutation"
        cases = [
            ("fb_api_req_friendly_name=usePolarisLikeMediaLikeMutation&doc_id=1", None),  # 按讚
            ("fb_api_req_friendly_name=PolarisPostCommentInputMutation&doc_id=1", None),  # 留言
            ("fb_api_req_friendly_name=usePolarisFollowMutation&doc_id=1", None),  # 追蹤
            ("fb_api_req_friendly_name=IGDirectTextSendMutation&doc_id=1", None),  # 私訊
            ("fb_api_req_friendly_name=PolarisCreationMutation&doc_id=1", None),  # 發文
            (f"fb_api_req_friendly_name={name}&doc_id=1", {"X-FB-Friendly-Name": "usePolarisLikeMediaLikeMutation"}),
            ("fb_api_req_friendly_name=usePolarisLikeMediaLikeMutation&doc_id=1", {"X-FB-Friendly-Name": name}),
            (f"fb_api_req_friendly_name={name}&fb_api_req_friendly_name=usePolarisFollowMutation", None),
            (f"fb_api_req_friendly_name={name}&query=mutation%20%7B%20like%20%7D", None),
            (f'{{"operationName":"{name}","query":"mutation {{ like(id: 1) }}"}}', None),
            (f"fb_api_req_friendly_name={name}X&doc_id=1", None),
            (f"fb_api_req_friendly_name=Fake{name}&doc_id=1", None),
            ("fb_api_req_friendly_name=IGScreenTimeServiceSetLimitMutation&doc_id=1", None),
        ]
        for body, headers in cases:
            ok, kind, _ = self.check("POST", gql, body, headers)
            self.assertEqual((ok, kind), (False, "write"), (body, headers))
        # 互動端點、其他方法：名字是白名單也一樣擋成互動
        for method, url in (("POST", "https://www.instagram.com/api/v1/web/likes/1/like/"),
                            ("PUT", gql), ("DELETE", gql)):
            ok, kind, _ = self.check(method, url, f"fb_api_req_friendly_name={name}", {"X-FB-Friendly-Name": name})
            self.assertEqual((ok, kind), (False, "write"), (method, url))

    def test_feed_reads_allowed(self):
        self.assertTrue(self.check("POST", "https://www.instagram.com/api/v1/feed/timeline/")[0])
        self.assertTrue(self.check("GET", "https://www.instagram.com/")[0])
        self.assertTrue(self.check("GET", "https://www.threads.com/search?q=%E9%99%B6%E8%97%9D&serp_type=default")[0])
        self.assertTrue(self.check("GET", "https://scontent.cdninstagram.com/v/t51/x.jpg")[0])

    def test_private_pages_blocked(self):
        for url in ("https://www.instagram.com/direct/inbox/", "https://www.instagram.com/direct/t/123/",
                    "https://www.instagram.com/accounts/activity/", "https://www.threads.com/activity",
                    "https://www.threads.com/notifications", "https://www.instagram.com/stories/someone/123/",
                    "https://www.instagram.com/api/v1/direct_v2/inbox/", "https://i.instagram.com/api/v1/news/inbox/"):
            ok, kind, _ = self.check("GET", url)
            self.assertEqual((ok, kind), (False, "private"), url)

    def test_block_log_keeps_no_body(self):
        with tempfile.TemporaryDirectory() as box, mock.patch.dict(os.environ, {"SOCIAL_DIR": box}):
            for i in range(505):
                SF.log_block({"method": "POST", "host": "www.instagram.com", "path": f"/x/{i}", "kind": "write", "why": "互動端點"})
            lines = (Path(box) / "blocked.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 500)
            self.assertEqual(set(json.loads(lines[-1])), {"at", "method", "host", "path", "kind", "why"})


class PermitTest(unittest.TestCase):
    """放行一次：只放她剛按的那一個。"""
    IG = "https://www.instagram.com/graphql/query"
    TH = "https://www.threads.com/graphql/query"

    @staticmethod
    def body(name, **variables):
        return f"av=1&fb_api_req_friendly_name={name}&variables={quote(json.dumps(variables))}&doc_id=1"

    def test_her_own_press_goes_through(self):
        for platform, step, target, method, url, body in (
                ("ig", "like", "77", "POST", self.IG, self.body("usePolarisLikeMediaLikeMutation", media_id="77")),
                ("ig", "unlike", "77", "POST", self.IG, self.body("usePolarisLikeMediaUnlikeMutation", input={"media_id": "77"})),
                ("ig", "save", "77", "POST", self.IG, self.body("usePolarisSaveMediaSaveMutation", media_id="77_5")),
                ("ig", "follow", "5", "POST", self.IG, self.body("usePolarisFollowMutation", target_user_id="5", container_module="feed")),
                ("ig", "like", "77", "POST", "https://www.instagram.com/api/v1/web/likes/77/like/", ""),
                ("ig", "follow", "5", "POST", "https://www.instagram.com/api/v1/friendships/create/5/", ""),
                ("threads", "like", "77", "POST", self.TH, self.body("useBarcelonaLikeMutationLikeMutation", mediaID="77_5", requestData={})),
                ("threads", "unlike", "77", "POST", self.TH, self.body("useBarcelonaLikeMutationUnlikeMutation", mediaID="77"))):
            with self.subTest(url + body[:70]):
                self.assertFalse(SF.check_request(method, url, body, {})[0])  # 平常擋
                permit = SF.Permit(platform, step, target)
                self.assertTrue(permit.take(method, url, body, {}))
                self.assertFalse(permit.take(method, url, body, {}))  # 只有一次

    def test_anything_else_does_not(self):
        like = self.body("usePolarisLikeMediaLikeMutation", media_id="77")
        for why, method, url, body in (
                ("別則", "POST", self.IG, self.body("usePolarisLikeMediaLikeMutation", media_id="78")),
                ("兩則", "POST", self.IG, self.body("usePolarisLikeMediaLikeMutation", media_id="77", other={"media_id": "78"})),
                ("沒寫對象", "POST", self.IG, self.body("usePolarisLikeMediaLikeMutation")),
                ("別的動作", "POST", self.IG, self.body("usePolarisFollowMutation", target_user_id="77")),
                ("相反的動作", "POST", self.IG, self.body("usePolarisLikeMediaUnlikeMutation", media_id="77")),
                ("留言的讚", "POST", self.IG, self.body("usePolarisCommentLikeMutation", media_id="77")),
                ("留言", "POST", self.IG, self.body("usePolarisCommentCreateMutation", media_id="77")),
                ("名字兩個不一樣", "POST", self.IG, like + "&fb_api_req_friendly_name=usePolarisCommentCreateMutation"),
                ("別的平台", "POST", self.TH, like), ("別的網站", "POST", "https://evil.example/graphql/query", like),
                ("別的編號", "POST", "https://www.instagram.com/api/v1/web/likes/78/like/", ""),
                ("發文", "POST", "https://www.instagram.com/api/v1/media/configure/", "media_id=77"),
                ("不是送出", "GET", self.IG, like)):
            with self.subTest(why):
                self.assertFalse(SF.Permit("ig", "like", "77").take(method, url, body, {}))

    def test_the_mouse_is_dead_without_a_permit(self):
        browser = SF.ReadOnlyBrowser(exe="x", profile=tempfile.gettempdir())
        sent = []

        async def send(raw):
            sent.append(raw)
        browser.ws = mock.Mock(send=send)
        with self.assertRaises(PermissionError):
            run(browser.click({"x": 1, "y": 1}))
        browser.permit = SF.Permit("ig", "like", "77")
        browser.permit.used = True
        with self.assertRaises(PermissionError):
            run(browser.click({"x": 1, "y": 1}))
        self.assertEqual(sent, [])


# ---- 第 1 層：程式沒有互動動作、不偽裝 ------------------------------------------------------
class ReadOnlyBrowserTest(unittest.TestCase):
    def test_scripts_have_no_interaction(self):
        bad = re.compile(r"click|submit|dispatchEvent|fetch|XMLHttpRequest|sendBeacon|focus|\.value\s*=|form|"
                         r"keydown|keypress|input|execCommand|open\(|location\s*=|href\s*=|postMessage", re.I)
        self.assertEqual(set(SF.SCRIPTS), {"html", "where", "scroll"})
        for name, script in SF.SCRIPTS.items():
            self.assertIsNone(bad.search(script), name)

    def test_cdp_whitelist_has_no_input(self):
        for method in SF.ALLOWED_METHODS - {"Input.dispatchMouseEvent", "Input.insertText", "Input.dispatchKeyEvent", "DOM.setFileInputFiles"}:  # 這四個只有手上有放行時才動得了（下面、PermitTest）
            self.assertFalse(method.startswith(("Input.", "DOM.", "Emulation.", "Storage.")), method)
            self.assertNotIn(method, ("Runtime.callFunctionOn", "Network.getCookies", "Network.getAllCookies",
                                      "Network.setUserAgentOverride", "Page.addScriptToEvaluateOnNewDocument"))
        browser = SF.ReadOnlyBrowser(exe="x", profile=tempfile.gettempdir())
        for method in ("Input.dispatchMouseEvent", "Input.insertText", "Input.dispatchKeyEvent", "DOM.setFileInputFiles", "Network.getAllCookies", "Runtime.callFunctionOn"):
            with self.assertRaises(PermissionError):
                run(browser.call(method, {}))

    def test_only_feed_urls_can_be_opened(self):
        ok = ["https://www.instagram.com/", "https://www.threads.com/",
              "https://www.threads.com/search?q=%E8%B2%93&serp_type=default", "about:blank",
              "https://www.instagram.com/explore/",
              # 她點開一則、去看一個人、搜尋、看主題
              "https://www.instagram.com/p/ABCDEF/", "https://www.instagram.com/reel/ABCDEF/", "https://www.instagram.com/igcat1/",
              "https://www.instagram.com/explore/tags/%E8%B2%93/", "https://www.instagram.com/explore/search/keyword/?q=cat",
              "https://www.threads.com/@someone", "https://www.threads.com/@someone/post/ABCDEF"]
        bad = ["https://www.instagram.com/direct/inbox/", "https://www.instagram.com/accounts/activity/",
               "https://www.threads.com/activity", "http://www.threads.com/search",
               "https://evil.example/search", "https://evil.example/explore/",
               "https://www.instagram.com/explore/people/", "http://www.instagram.com/explore/",
               "https://www.instagram.com/stories/someone/1/", "https://www.instagram.com/accounts/edit/", "https://www.instagram.com/direct/",
               "https://www.instagram.com/notifications/", "https://www.instagram.com/someone/saved/", "https://www.threads.com/settings",
               "https://www.threads.com/@someone/post/ABCDEF/media", "https://user:pw@www.instagram.com/", "https://www.instagram.com:8443/",
               "https://www.instagram.com.evil.example/p/ABCDEF/", "javascript:alert(1)"]
        for url in ok:
            self.assertTrue(SF.allowed_url(url), url)
        for url in bad:
            self.assertFalse(SF.allowed_url(url), url)
        browser = SF.ReadOnlyBrowser(exe="x", profile=tempfile.gettempdir())
        with self.assertRaises(PermissionError):
            run(browser.open("https://www.instagram.com/direct/inbox/"))

    def test_launch_args_no_disguise(self):
        args = SF.browser_args("chrome.exe", "C:/p")
        joined = " ".join(args)
        for word in ("--user-agent", "AutomationControlled", "disable-blink-features", "--headless", "--proxy",
                     "--disable-web-security", "excludeSwitches", "--load-extension"):
            self.assertNotIn(word, joined)
        self.assertIn("--window-position=-32000,-32000", args)
        self.assertIn("--user-data-dir=C:/p", args)
        login = SF.login_args("chrome.exe", "C:/p")
        self.assertFalse(any("remote-debugging" in a or "window-position" in a for a in login))

    def test_paused_request_blocked_and_logged(self):
        logged = []
        browser = SF.ReadOnlyBrowser(exe="x", profile=tempfile.gettempdir(), on_block=logged.append)
        sent = []

        async def call(method, params=None, browser=False, timeout=30.0):
            sent.append((method, params))
            return {}
        browser.call = call
        run(browser.on_event("Fetch.requestPaused", {"requestId": "1", "resourceType": "XHR", "request": {
            "method": "POST", "url": "https://www.instagram.com/api/v1/web/likes/9/like/", "postData": "secret=1",
            "headers": {}}}))
        run(browser.on_event("Fetch.requestPaused", {"requestId": "2", "resourceType": "Document", "request": {
            "method": "GET", "url": "https://www.instagram.com/", "headers": {}}}))
        self.assertEqual(sent[0], ("Fetch.failRequest", {"requestId": "1", "errorReason": "BlockedByClient"}))
        self.assertEqual(sent[1], ("Fetch.continueRequest", {"requestId": "2"}))
        self.assertTrue(browser.aborted)
        self.assertEqual(len(logged), 1)
        self.assertNotIn("secret", json.dumps(logged, ensure_ascii=False))

    def test_background_sync_failed_but_session_goes_on(self):
        """背景同步照樣 failRequest（沒送出），但不設 aborted；同一個名字只記一行；之後的按讚照樣結束。"""
        logged = []
        browser = SF.ReadOnlyBrowser(exe="x", profile=tempfile.gettempdir(), on_block=logged.append)
        sent = []

        async def call(method, params=None, browser=False, timeout=30.0):
            sent.append((method, params))
            return {}
        browser.call = call
        name = "IGScreenTimeService3SyncCallback_syncMutation"
        for rid in ("1", "2", "3"):
            run(browser.on_event("Fetch.requestPaused", {"requestId": rid, "resourceType": "XHR", "request": {
                "method": "POST", "url": "https://www.instagram.com/graphql/query",
                "postData": f"fb_api_req_friendly_name={name}&variables=%7B%22secs%22%3A12%7D&doc_id=9",
                "headers": {"X-FB-Friendly-Name": name}}}))
        self.assertEqual(sent, [("Fetch.failRequest", {"requestId": r, "errorReason": "BlockedByClient"})
                                for r in ("1", "2", "3")])
        self.assertEqual(browser.aborted, "")
        self.assertEqual(browser.blocked, [])
        self.assertEqual(len(browser.background), 3)
        self.assertEqual([b["kind"] for b in logged], ["background"])
        self.assertNotIn("secs", json.dumps(logged, ensure_ascii=False))
        run(browser.on_event("Fetch.requestPaused", {"requestId": "4", "resourceType": "XHR", "request": {
            "method": "POST", "url": "https://www.instagram.com/graphql/query",
            "postData": "fb_api_req_friendly_name=usePolarisLikeMediaLikeMutation&doc_id=1", "headers": {}}}))
        self.assertEqual(sent[-1], ("Fetch.failRequest", {"requestId": "4", "errorReason": "BlockedByClient"}))
        self.assertTrue(browser.aborted)
        self.assertEqual([b["kind"] for b in browser.blocked], ["write"])


# ---- 頁面狀態 ------------------------------------------------------------------------------
@unittest.skipUnless(os.name == "nt", "Windows only")
class SpawnPriorityTest(unittest.TestCase):
    """電腦滿載時，低優先的瀏覽器幾乎分不到 CPU，頁面整段沒回應。"""

    def test_the_hidden_browser_runs_at_normal_priority(self):
        import proc_priority  # noqa: PLC0415
        proc = SF._spawn([sys.executable, "-c", "import time; time.sleep(30)"], False)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        got = proc_priority._kernel32().GetPriorityClass(int(proc._handle))
        self.assertEqual(proc_priority.CLASSES.get(got), "normal")


class LaunchCleanupTest(unittest.TestCase):
    """瀏覽器太慢開 → 逾時後沒人關，遲到的瀏覽器占著設定檔，之後每次都「profile in use」。"""

    def _start(self, timeout, lines=None, ws_error=None):
        import aiohttp  # noqa: F401,PLC0415  # 先載入：它載入時自己會叫 subprocess，不能被下面的假 run 攔到
        class Proc:
            pid, dead = 4242, False

            def poll(self):
                return 0 if self.dead else None
        proc, killed = Proc(), []

        def kill(cmd, **_kw):
            killed.append(cmd)
            proc.dead = True
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        def spawn(*_a, **_k):
            if lines:
                (Path(tmp.name) / "DevToolsActivePort").write_text(lines, encoding="utf-8")
            return proc

        async def go():
            browser = SF.ReadOnlyBrowser(exe="x.exe", profile=tmp.name)
            real = asyncio.sleep
            with mock.patch.object(SF, "_spawn", spawn), mock.patch.object(SF.subprocess, "run", kill), \
                    mock.patch.object(SF.asyncio, "sleep", lambda s: real(0)):
                await browser.start(timeout=timeout)
        with self.assertRaises(ws_error or RuntimeError) as got:
            asyncio.run(go())
        return got.exception, killed

    def test_timeout_closes_the_browser_it_started(self):
        exc, killed = self._start(0.05)
        self.assertEqual(str(exc), "no devtools port")
        self.assertEqual(len(killed), 1)
        self.assertIn("4242", killed[0])

    def test_failed_connection_closes_the_browser_too(self):
        _exc, killed = self._start(5, lines="1\n/devtools/browser/x", ws_error=Exception)
        self.assertEqual(len(killed), 1)

    def test_waits_long_enough_on_a_busy_pc(self):
        import inspect
        self.assertGreaterEqual(inspect.signature(SF.ReadOnlyBrowser.start).parameters["timeout"].default, 90)


class ClassifyTest(unittest.TestCase):
    def test_states(self):
        cases = [
            ("https://www.instagram.com/accounts/login/?next=/", "<html></html>", "login"),
            ("https://www.instagram.com/", LOGIN_HTML, "login"),
            ("https://www.threads.com/", "<html><body><a>使用 Instagram 繼續</a></body></html>", "login"),
            ("https://www.threads.com/login", "<html></html>", "login"),
            ("https://www.instagram.com/challenge/action/", "<html></html>", "challenge"),
            ("https://www.instagram.com/auth_platform/codeentry/", "<html></html>", "challenge"),
            ("https://www.instagram.com/", CHALLENGE_HTML, "challenge"),
            ("https://www.instagram.com/", "<html><body>Help us confirm it's you</body></html>", "challenge"),
            ("https://www.instagram.com/checkpoint/1234/", "<html></html>", "checkpoint"),
            ("https://www.instagram.com/accounts/suspended/", "<html></html>", "restricted"),
            ("https://www.instagram.com/", RESTRICT_HTML, "notice"),  # 只有頁面文字：給她看，由她決定
            ("https://www.instagram.com/", "<html><body>帳號已被停用</body></html>", "notice"),
            ("https://www.instagram.com/", "<html><body>發生錯誤，請稍後再試</body></html>", "notice"),
            ("https://www.instagram.com/", "<html><body>Something went wrong. Please try again later.</body></html>", "notice"),
            ("https://www.instagram.com/", "<html><body>目前沒有貼文</body></html>", "ok"),
            ("https://www.instagram.com/", ig_page(ig_posts(2)), "ok"),
            ("https://www.threads.com/", threads_page(threads_posts(2)), "ok"),
        ]
        for url, html, want in cases:
            self.assertEqual(SF.classify(url, html)[0], want, (url, html[:60]))

    def test_words_inside_scripts_do_not_count(self):
        html = "<html><body><p>今天的貓</p><script>var s='確認你是真人 password';</script></body></html>"
        self.assertEqual(SF.classify("https://www.instagram.com/", html)[0], "ok")

    TH, IG = "https://www.threads.com/", "https://www.instagram.com/"

    def test_posts_that_mention_the_words_do_not_stop(self):
        cases = [
            ("貼文寫請稍後再試", self.TH, threads_dom(["搶票系統一直叫我請稍後再試，笑死", "今天的貓"])),
            ("貼文討論 captcha", self.TH, threads_dom(["這個 captcha 叫我選紅綠燈選了五次", "security check 排了兩小時"])),
            ("貼文說自己帳號受限", self.IG, ig_dom(["我帳號受限三天了，大家先別傳訊息", "午餐"])),
            ("側欄有登入字樣", self.TH, threads_dom(["今天看陶藝", "手沖咖啡"], side="<a>使用 Instagram 繼續</a> 登入以查看更多")),
            ("側欄有密碼欄、貼文正常", self.TH, threads_dom(["今天看陶藝"], side="<form><input type='password'></form>")),
            ("貼文彈窗裡的字", self.IG, ig_dom(["午餐"], dialog="<article><a href='/p/DOMpop01/'>x</a>請稍後再試是什麼意思</article>")),
            ("不相干的對話框", self.IG, ig_dom(["帳號受限了怎麼辦"], dialog="<h2>開啟通知</h2><button>稍後再說</button>")),
            ("貼文只在內嵌 JSON、畫面看得到字", self.TH, threads_page([media("THvis0001", "vis", "我們限制了小孩看平板的時間，結果")])
             .replace("…", "<span>vis</span><p>我們限制了小孩看平板的時間，</p><p>結果</p>")),
        ]
        for name, url, html in cases:
            self.assertEqual(SF.classify(url, html), ("ok", ""), name)

    def test_real_stop_pages_still_stop_with_rule_and_place(self):
        feed = threads_dom(["今天的貓", "帳號受限怎麼辦"], dialog="<h2>Try again later</h2><p>We restrict certain activity</p>")
        stale = threads_page(threads_posts(2)).replace("…", "<h1>確認你是真人</h1>")  # 貼文 JSON 還在原始碼、畫面已換成驗證
        cases = [  # 網址、頁面、狀態、規則、片語、位置、貼文數
            (self.IG, RESTRICT_HTML, "notice", "RESTRICT_TEXT", "We restrict certain activity", "page", 0),
            (self.IG, CHALLENGE_HTML, "challenge", "CHALLENGE_TEXT", "確認你是真人", "page", 0),
            (self.IG, LOGIN_HTML, "login", "LOGIN_FORM", "password", "page", 0),
            (self.IG, "<html><body><article><form><input type='password'></form></article></body></html>",
             "login", "LOGIN_FORM", "password", "page", 0),  # IG 登入頁自己就包在 <article> 裡，不是貼文
            (self.IG + "accounts/suspended/", "<html></html>", "restricted", "URL", "/accounts/suspended", "url", 0),
            (self.IG + "accounts/disabled/", "<html></html>", "restricted", "URL", "/accounts/disabled", "url", 0),
            (self.TH, feed, "notice", "RESTRICT_TEXT", "Try again later", "dialog", 2),
            (self.TH, stale, "challenge", "CHALLENGE_TEXT", "確認你是真人", "page", 0),
        ]
        for url, html, state, rule, phrase, where, posts in cases:
            hit = SF.inspect_page(url, html)
            self.assertEqual((hit["state"], hit["rule"], hit["phrase"], hit["where"], hit["posts"]),
                             (state, rule, phrase, where, posts), (url, html[:80]))
            self.assertEqual(SF.classify(url, html)[0], state)

    def test_ignored_hits_in_posts_are_counted_without_content(self):
        hit = SF.inspect_page(self.TH, threads_dom(["我帳號受限三天了 秘密內容", "今天的貓"]))
        self.assertEqual((hit["state"], hit["posts"]), ("ok", 2))
        self.assertEqual(hit["ignored"], [{"rule": "RESTRICT_TEXT", "phrase": "帳號受限", "where": "post"}])
        self.assertNotIn("秘密內容", json.dumps(hit, ensure_ascii=False))


# ---- 讀貼文 --------------------------------------------------------------------------------
class ParseTest(unittest.TestCase):
    def test_threads_embedded_json(self):
        posts = SF.posts_from_html(threads_page(threads_posts(3), ad=True), "threads")
        self.assertEqual([p["author"] for p in posts], ["user0", "user1", "user2"])  # 廣告跳過
        first = posts[0]
        self.assertEqual(first["url"], "https://www.threads.com/@user0/post/TH00000x")
        self.assertIn("今天看陶藝第 0 爐", first["text"])
        self.assertTrue(first["has_image"])
        self.assertTrue(first["time"].startswith("2025-"))

    def test_threads_text_fragments_when_no_caption(self):
        node = media("THfrag01", "frag", "")
        node["caption"] = None
        node["text_post_app_info"] = {"text_fragments": {"fragments": [{"plaintext": "第一段"}, {"plaintext": "第二段"}]}}
        self.assertEqual(SF.posts_from_json({"x": [node]}, "threads")[0]["text"], "第一段第二段")

    def test_ig_json_reel_and_carousel(self):
        reel = media("IGreel001", "mover", "跳舞", product_type="clips", media_type=2, video_versions=[{}])
        car = media("IGcar0001", "album", "九宮格", media_type=8, carousel_media=[media("IGsub0001", "album", "子")])
        posts = SF.posts_from_html(ig_page([reel, car]), "ig")
        self.assertEqual([p["url"] for p in posts], ["https://www.instagram.com/reel/IGreel001/",
                                                     "https://www.instagram.com/p/IGcar0001/"])
        self.assertTrue(posts[0]["has_video"])
        self.assertTrue(posts[1]["has_image"])

    def test_fetch_bodies(self):
        body = "for (;;);" + json.dumps({"data": {"items": [media("IGbody001", "net", "從讀取回應來的")]}})
        stream = "\n".join(json.dumps({"payload": {"m": media(f"THline{i:02d}", "s", f"第{i}行")}}) for i in range(2))
        self.assertEqual(SF.posts_from_json(SF.json_blobs(body)[0], "ig")[0]["text"], "從讀取回應來的")
        self.assertEqual(len([p for b in SF.json_blobs(stream) for p in SF.posts_from_json(b, "threads")]), 2)
        self.assertEqual(SF.json_blobs("<html>not json</html>"), [])

    def test_dom_fallback(self):
        ig = ("<html><body><article><a href='/igdom01/'>igdom01</a><a href='/p/DOMpost1/'><time datetime='2026-12-04T10:00:00.000Z'>1天</time></a>"
              "<img alt='igdom01的大頭貼照' src='a'><img alt='相片' src='b'><span>讚</span><span>窗外下雪了，好安靜。</span>"
              "<span>12 個讚</span></article></body></html>")
        posts = SF.posts_from_html(ig, "ig")
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["url"], "https://www.instagram.com/p/DOMpost1/")
        self.assertEqual(posts[0]["author"], "igdom01")
        self.assertEqual(posts[0]["text"], "窗外下雪了，好安靜。")
        self.assertTrue(posts[0]["has_image"])
        th = ("<html><body><div data-pressable-container='true'><a href='/@thdom'>thdom</a>"
              "<a href='/@thdom/post/DOMth001'><time datetime='2026-12-04T11:00:00.000Z'>3小時</time></a>"
              "<span>手沖咖啡水溫 92 度剛好。</span><span>回覆</span></div></body></html>")
        posts = SF.posts_from_html(th, "threads")
        self.assertEqual((posts[0]["author"], posts[0]["text"]), ("thdom", "手沖咖啡水溫 92 度剛好。"))

    def test_clean_text_drops_handles_and_contacts(self):
        text = SF.clean_text("找我 @someone.tw 或 a.b@example.com，電話 0912-345-678，網址 https://x.co/abc 今天好熱")
        for bad in ("@someone", "mail.com", "0912", "https://"):
            self.assertNotIn(bad, text)
        self.assertIn("今天好熱", text)


# ---- 一次滑 --------------------------------------------------------------------------------
SEARCH_1 = SF.SEARCH_URL.format(q="%E9%99%B6%E8%97%9D")  # 陶藝
SEARCH_2 = SF.SEARCH_URL.format(q="%E8%B2%93")  # 貓


def big_pages():
    return {
        SF.HOMES["ig"]: [ig_page(ig_posts(6, 0)), ig_page(ig_posts(6, 6)), ig_page(ig_posts(6, 12)), ig_page(ig_posts(6, 18))],
        SF.HOMES["threads"]: [threads_page(threads_posts(6, 0)), threads_page(threads_posts(6, 6)),
                              threads_page(threads_posts(6, 12))],
        SEARCH_1: [threads_page(threads_posts(6, 100, "陶藝")), threads_page(threads_posts(6, 106, "陶藝")),
                   threads_page(threads_posts(6, 112, "陶藝"))],
        SEARCH_2: [threads_page(threads_posts(6, 200, "貓")), threads_page(threads_posts(6, 206, "貓")),
                   threads_page(threads_posts(6, 212, "貓"))],
    }


class BrowseTest(Sandbox):
    def test_quota_shared_by_home_and_search(self):
        result, browser = self.browse(big_pages(), keywords=["陶藝", "貓", "第三個不用"])
        self.assertEqual(result["state"], "ok")
        self.assertEqual(len(result["posts"]), 30)
        self.assertEqual(browser.opened, [SF.HOMES["ig"], SF.HOMES["threads"], SEARCH_1, SEARCH_2])
        counts = result["counts"]
        self.assertEqual(counts["ig"] + counts["threads"], 30)
        self.assertGreater(counts["search"], 0)
        self.assertGreater(counts["ig"], 0)
        self.assertEqual(len({p["url"] for p in result["posts"]}), 30)
        sources = {p["source"] for p in result["posts"]}
        self.assertEqual(sources, {"ig_login", "threads_login"})
        searched = [p for p in result["posts"] if p["keyword"]]
        self.assertTrue(searched and all(p["source"] == "threads_login" for p in searched))
        self.assertTrue(browser.closed)

    def test_seen_urls_skipped_and_small_quota(self):
        seen = {p["url"] for p in SF.posts_from_html(ig_page(ig_posts(6, 0)), "ig")}
        result, _ = self.browse(big_pages(), platforms=("ig",), posts=5, seen=seen)
        self.assertEqual(len(result["posts"]), 5)
        self.assertFalse({p["url"] for p in result["posts"]} & seen)

    def test_search_only_when_threads_on(self):
        _, browser = self.browse(big_pages(), platforms=("ig",), posts=10, keywords=["陶藝"])
        self.assertEqual(browser.opened, [SF.HOMES["ig"]])

    def test_posts_fetched_later_count_as_readable(self):
        """貼文是捲動時抓回來的（不在原始碼 JSON、也沒有認得的貼文框）：畫面上看得到就算讀得到，貼文裡的字不停。"""
        shown = "<html><body><nav>登入以查看更多</nav><div>net</div><p>搶票網站叫我請稍後再試三十次</p></body></html>"
        browser = FakeBrowser({SF.HOMES["threads"]: [shown]})
        body = json.dumps({"d": [media("THnet0001", "net", "搶票網站叫我請稍後再試三十次")]})
        batches = [[body], []]  # 第二次讀時沒有新的回應，畫面還是同一則
        browser.take_bodies = lambda: batches.pop(0) if batches else []

        async def launcher():
            return browser
        result = run(SF.browse(("threads",), 10, rng=random.Random(1), launcher=launcher))
        self.assertEqual((result["state"], len(result["posts"]), result["stop"]), ("ok", 1, None))

    def test_stops_on_login_and_challenge(self):
        for html, state in ((LOGIN_HTML, "login"), (CHALLENGE_HTML, "challenge"), (RESTRICT_HTML, "notice")):
            pages = {SF.HOMES["ig"]: [html], SF.HOMES["threads"]: [threads_page(threads_posts(5))]}
            result, browser = self.browse(pages)
            self.assertEqual(result["state"], state)
            self.assertEqual(browser.opened, [SF.HOMES["ig"]])  # 沒有再去 Threads
            self.assertTrue(browser.closed)
        result, _ = self.browse({SF.HOMES["ig"]: [ig_page(ig_posts(2))]},
                                where={SF.HOMES["ig"]: "https://www.instagram.com/checkpoint/99/"})
        self.assertEqual(result["state"], "checkpoint")

    def test_write_block_ends_session(self):
        result, browser = self.browse(big_pages(), abort_after=1)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(len(result["blocked"]), 1)
        self.assertEqual(browser.opened, [SF.HOMES["ig"]])

    def test_background_sync_does_not_end_session(self):
        """IG 一開就送螢幕使用時間同步：攔下但照樣滑完 IG，再去 Threads。"""
        pages = big_pages()
        browser = FakeBrowser(pages)
        browser.background = []
        real_html = browser.html

        async def html():
            browser.background.append("背景同步：IGScreenTimeService3SyncCallback_syncMutation")
            return await real_html()
        browser.html = html

        async def launcher():
            return browser
        result = run(SF.browse(("ig", "threads"), 30, (), frozenset(), rng=random.Random(1), launcher=launcher))
        self.assertEqual(result["state"], "ok")
        self.assertEqual(browser.opened, [SF.HOMES["ig"], SF.HOMES["threads"]])
        self.assertGreater(result["counts"]["ig"], 0)
        self.assertGreater(result["counts"]["threads"], 0)
        self.assertEqual(result["blocked"], [])
        self.assertGreater(result["background"], 0)
        self.assertGreater(result["found"]["ig"], 0)
        self.assertGreater(result["found"]["threads"], 0)

    # ---- 脆自己送的螢幕使用時間。用真的 ReadOnlyBrowser 攔截邏輯，只把頁面和 CDP 換成假的 ----
    def threads_round(self, events):
        """滑一輪脆（額度 100，頁面共 120 則）。events：{第幾次讀畫面: 操作名}；回 (結果, 送出的 CDP, 攔截紀錄, 瀏覽器)。"""
        logged, sent = [], []
        real = SF.ReadOnlyBrowser(exe="x", profile=tempfile.gettempdir(), on_block=logged.append)
        fake = FakeBrowser({SF.HOMES["threads"]: [threads_page(threads_posts(6, i)) for i in range(0, 120, 6)]})

        async def call(method, params=None, browser=False, timeout=30.0):
            sent.append(method)
            return {}

        async def html():
            name = events(fake.reads + 1)
            if name:
                await real.on_event("Fetch.requestPaused", {"requestId": str(fake.reads), "resourceType": "XHR",
                    "request": {"method": "POST", "url": "https://www.threads.com/graphql/query", "headers": {},
                                "postData": f"fb_api_req_friendly_name={name}&doc_id=1"}})
            return await FakeBrowser.html(fake)

        async def close():
            fake.closed = True
        real.call, real.html, real.close = call, html, close
        real.open, real.where, real.scroll = fake.open, fake.where, fake.scroll

        async def launcher():
            return real
        result = run(SF.browse(("threads",), {"threads": 100}, (), frozenset(), rng=random.Random(1), launcher=launcher))
        return result, sent, logged, fake

    def test_threads_screen_time_every_scroll_still_reaches_100(self):
        name = "useBarcelonaUpdateScreenTimeMutation"
        result, sent, logged, fake = self.threads_round(lambda n: name)
        self.assertEqual((result["state"], result["counts"]["threads"], len(result["posts"])), ("ok", 100, 100))
        self.assertGreaterEqual(result["background"], 10)  # 連續很多次
        self.assertEqual(result["background_names"], {name: result["background"]})  # 名稱和次數都有留
        self.assertEqual(set(sent), {"Fetch.failRequest"})  # 一次都沒送出去
        self.assertEqual(len(sent), result["background"])
        self.assertEqual((result["blocked"], [b["kind"] for b in logged]), ([], ["background"]))
        self.assertTrue(fake.closed)

    def test_threads_interaction_after_screen_time_still_ends_round(self):
        screen = "useBarcelonaUpdateScreenTimeMutation"
        for name in ("useBarcelonaLikeMutation", "useBarcelonaFollowMutation", "useBarcelonaCreateReplyMutation"):
            result, sent, logged, _ = self.threads_round(lambda n, name=name: name if n == 5 else screen)
            self.assertEqual(result["state"], "blocked", name)
            self.assertLess(len(result["posts"]), 100)
            self.assertIn(name, result["reason"])
            self.assertEqual([b["why"] for b in result["blocked"]], [f"graphql 寫入：{name}"])
            self.assertEqual([b["kind"] for b in logged], ["background", "write"])
            self.assertEqual(set(sent), {"Fetch.failRequest"})

    def test_found_counts_seen_posts_too(self):
        """detail.found 連看過的也算：分得出「頁面上有、但都看過了」和「頁面上根本沒有」。"""
        seen = {p["url"] for p in SF.posts_from_html(ig_page(ig_posts(6, 0)), "ig")}
        pages = {SF.HOMES["ig"]: [ig_page(ig_posts(6, 0))]}
        result, _ = self.browse(pages, platforms=("ig",), posts=10, seen=seen)
        self.assertEqual(result["counts"].get("ig", 0), 0)
        self.assertEqual(result["found"]["ig"], 6)
        self.assertTrue(result["ends"]["ig"])
        result, _ = self.browse({SF.HOMES["ig"]: ["<html></html>"]}, platforms=("ig",), posts=10)
        self.assertEqual(result["found"]["ig"], 0)

    def test_gaming_flag_means_no_browser(self):
        Path(self.flag).write_text("gaming", encoding="utf-8")
        launched = []

        async def launcher():
            launched.append(1)
            return FakeBrowser(big_pages())
        result = run(SF.browse(("ig", "threads"), 30, launcher=launcher))
        self.assertEqual(result["state"], "gaming")
        self.assertEqual(launched, [])

    def test_gaming_flag_mid_session_stops(self):
        pages = big_pages()
        browser = FakeBrowser(pages)
        flag = self.flag

        async def scroll():
            browser.scrolls += 1
            browser.index += 1
            Path(flag).write_text("gaming", encoding="utf-8")
        browser.scroll = scroll

        async def launcher():
            return browser
        result = run(SF.browse(("ig", "threads"), 30, launcher=launcher))
        self.assertEqual(result["state"], "gaming")
        self.assertEqual(browser.scrolls, 1)
        self.assertTrue(browser.closed)

    def test_launcher_failure_is_quiet(self):
        async def launcher():
            raise RuntimeError("no devtools port")
        result = run(SF.browse(("ig",), 10, launcher=launcher))
        self.assertEqual((result["state"], result["reason"]), ("launch", "no devtools port"))
        self.assertEqual(result["posts"], [])

    def _stuck(self, stuck_urls, aborted=""):
        """這些頁的 html 讀到第 3 次就一直沒回應。"""
        browser = FakeBrowser(big_pages())
        real_html = browser.html

        async def html():
            if browser.url in stuck_urls and browser.index >= 2:
                browser.aborted = aborted
                raise asyncio.TimeoutError
            return await real_html()
        browser.html = html

        async def launcher():
            return browser
        return browser, run(SF.browse(("ig", "threads"), {"ig": 30, "threads": 30}, launcher=launcher,
                                      rng=random.Random(1)))

    def test_stuck_page_keeps_posts_and_goes_on(self):
        """一頁卡住不收整輪：看到的留著，換下一頁。"""
        browser, result = self._stuck({SF.HOMES["ig"]})
        self.assertEqual(result["state"], "short")
        self.assertIn(SF.HOMES["threads"], browser.opened)
        self.assertGreater(result["counts"]["ig"], 0)
        self.assertGreater(result["counts"]["threads"], 0)
        self.assertEqual(result["steps"][0]["end"], SF.NO_ANSWER)

    def test_one_side_never_answers_is_partial_and_retried(self):
        """IG 整個沒回應、只滑到脆，不能記成正常；不占次數、20 分鐘後再試。"""
        browser = FakeBrowser(big_pages())
        real_html = browser.html

        async def html():
            if browser.url == SF.HOMES["ig"]:
                raise asyncio.TimeoutError
            return await real_html()
        browser.html = html

        async def launcher():
            return browser
        result = run(SF.browse(("ig", "threads"), {"ig": 30, "threads": 30}, launcher=launcher, rng=random.Random(1)))
        self.assertEqual((result["state"], result["reason"]), ("partial", "IG 沒回應"))
        self.assertGreater(result["counts"]["threads"], 0)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        now = datetime.datetime(2026, 12, 25, 15, 0)
        SF.record(db, now, result, ended=now)
        self.assertEqual(SF.runs_today(db, now), 0)
        self.assertEqual(SF.scrolled_today(db, now)["sched"], 1)
        cfg = {"runs": 10, "start": 9, "end": 24}
        self.assertFalse(SF.pace(db, cfg, now + datetime.timedelta(minutes=10))["ok"])
        self.assertTrue(SF.pace(db, cfg, now + datetime.timedelta(minutes=21))["ok"])

    def test_two_stuck_pages_in_a_row_is_an_error(self):
        _, result = self._stuck({SF.HOMES["ig"], SF.HOMES["threads"]})
        self.assertEqual((result["state"], result["reason"]), ("error", "TimeoutError"))
        self.assertTrue(result["posts"])

    def test_stuck_page_after_an_interaction_still_ends_the_run(self):
        browser, result = self._stuck({SF.HOMES["ig"]}, aborted="互動端點")
        self.assertEqual((result["state"], result["reason"]), ("blocked", "互動端點"))
        self.assertEqual(browser.opened, [SF.HOMES["ig"]])

    def test_only_page_never_answers_is_an_error(self):
        browser = FakeBrowser(big_pages())

        async def html():
            raise asyncio.TimeoutError
        browser.html = html

        async def launcher():
            return browser
        result = run(SF.browse(("ig",), 10, launcher=launcher))
        self.assertEqual((result["state"], result["reason"]), ("error", "TimeoutError"))

    def test_page_script_is_tried_twice(self):
        browser, calls = SF.ReadOnlyBrowser(exe="x", profile=tempfile.gettempdir()), []

        async def call(method, params=None, browser=False, timeout=30.0):
            calls.append(method)
            if len(calls) == 1:
                raise asyncio.TimeoutError
            return {"result": {"value": "<html></html>"}}
        browser.call = call
        self.assertEqual(run(browser.html()), "<html></html>")
        self.assertEqual(calls, ["Runtime.evaluate"] * 2)

    def test_error_after_the_browser_opened_still_counts(self):
        browser = FakeBrowser(big_pages())

        async def broken(*_a, **_k):
            raise RuntimeError("target closed")
        browser.open = broken

        async def launcher():
            return browser
        self.assertEqual(run(SF.browse(("ig",), 10, launcher=launcher))["state"], "error")  # 開起來之後才出錯：照舊


# ---- IG 每次剛好 3 則、額度對半、探索頁 ----------------------------------------
EXPLORE = "https://www.instagram.com/explore/"


def ig_article(code, text, label="", kind="p"):
    mark = f"<span>{label}</span>" if label else ""
    return (f"<article><a href='/catdom/'>catdom</a>{mark}<a href='/{kind}/{code}/'><time datetime='2026-12-14T05:00:00.000Z'>"
            f"1天</time></a><img alt='相片' src='b'><span>{text}</span></article>")


def ig_scrolled(inline, articles):
    """IG 捲動後的樣子：內嵌 JSON 還是開頁那幾則，新貼文只出現在畫面的 <article>。"""
    return ig_page(inline).replace("<main role='main'></main>", f"<main role='main'>{''.join(articles)}</main>")


def spot(y, height, view=1000, moved=850, inner=0):
    return {"moved": moved, "inner": inner, "y": y, "view": view, "height": height}


class IgReadTest(Sandbox):
    def visit(self, browser, platforms=("ig",), posts=30, keywords=(), seen=frozenset()):
        async def launcher():
            return browser
        return run(SF.browse(platforms, posts, keywords, seen, rng=random.Random(1), launcher=launcher))

    def test_posts_scrolled_into_view_are_read(self):
        """內嵌 JSON 固定 3 則，捲出來的只在畫面上 → 以前 found 永遠是 3。"""
        arts = [ig_article(f"DOMnew{i:02d}", f"捲出來的第 {i} 則，河邊的貓在睡覺") for i in range(6)]
        pages = {SF.HOMES["ig"]: [ig_scrolled(ig_posts(3), arts[:n]) for n in (0, 2, 4, 6)]}
        result, _ = self.browse(pages, platforms=("ig",))
        self.assertEqual(result["found"]["ig"], 9)
        self.assertEqual(len(result["posts"]), 9)
        self.assertIn("捲出來的第 5 則", " ".join(p["text"] for p in result["posts"]))

    def test_same_post_in_json_and_on_screen_counts_once(self):
        inline = [media("SAMEreel1", "igcat", "JSON 裡的完整文字，很長很長", product_type="clips"), *ig_posts(1)]
        arts = [ig_article("SAMEreel1", "JSON 裡的…"), ig_article("IG00000y", "貓咪")]
        result, _ = self.browse({SF.HOMES["ig"]: [ig_scrolled(inline, arts)]}, platforms=("ig",))
        self.assertEqual(len(result["posts"]), 2)
        self.assertIn("JSON 裡的完整文字，很長很長", [p["text"] for p in result["posts"]])
        # 上次記的是 /p/，這次讀到 /reel/：同一則，不再收
        result, _ = self.browse({SF.HOMES["ig"]: [ig_scrolled(inline, arts)]}, platforms=("ig",),
                                seen={"https://www.instagram.com/p/SAMEreel1/"})
        self.assertEqual(len(result["posts"]), 1)

    def test_ads_stay_out_but_posts_about_ads_stay(self):
        inline = [media("ADjson001", "brand", "買一送一", ad_id="9"), *ig_posts(1)]
        arts = [ig_article("ADjson001", "買一送一"), ig_article("ADdom0001", "限時特價", label="贊助"),
                ig_article("ADdom0002", "限時特價", label="Sponsored"),
                ig_article("OKdom0001", "今天的展覽贊助商送了貼紙"), ig_article("OKdom0002", "這支廣告的配樂好好聽"),
                ig_article("OKdom0003", "ad 這個字也可以是活動的縮寫")]
        result, _ = self.browse({SF.HOMES["ig"]: [ig_scrolled(inline, arts)]}, platforms=("ig",))
        urls = " ".join(p["url"] for p in result["posts"])
        self.assertNotIn("ADjson", urls)
        self.assertNotIn("ADdom", urls)
        for code in ("OKdom0001", "OKdom0002", "OKdom0003"):
            self.assertIn(code, urls)

    def test_seen_posts_loading_in_do_not_end_the_page(self):
        """前面一整段都看過了、還在往下載入：不能 4 次就說沒有新貼文。"""
        old = ig_posts(12)
        seen = {f"https://www.instagram.com/p/{p['code']}/" for p in old}
        pages = {SF.HOMES["ig"]: [ig_page(old[:2 * n]) for n in range(1, 7)] + [ig_page(ig_posts(4, 50))]}
        result, _ = self.browse(pages, platforms=("ig",), seen=seen)
        self.assertEqual(len(result["posts"]), 4)

    def test_keeps_scrolling_until_the_bottom(self):
        """3 則很高的貼文要捲超過 4 次才到底、到底才載入下一批。"""
        pages = {SF.HOMES["ig"]: [ig_page(ig_posts(3))] * 7 + [ig_page(ig_posts(5, 20))]}
        browser = FakeBrowser(pages)
        step = browser.scroll

        async def scroll():
            await step()
            return spot(browser.index * 850, 9000)
        browser.scroll = scroll
        result = self.visit(browser)
        self.assertEqual(result["counts"]["ig"], 8)

    def test_long_page_is_scrolled_to_the_bottom_before_giving_up(self):
        """脆的搜尋頁高 18951、每次捲 778，捲到 7784 就當成沒有新貼文。"""
        browser = FakeBrowser({SF.HOMES["ig"]: [ig_page(ig_posts(3))] * 24 + [ig_page(ig_posts(5, 20))]})
        step = browser.scroll

        async def scroll():
            await step()
            return spot(browser.index * 778, 18951, view=915)
        browser.scroll = scroll
        self.assertEqual(self.visit(browser)["counts"]["ig"], 8)

    def test_gives_up_at_the_bottom_and_after_too_many_tries(self):
        for height, scrolls in ((900, SF.IDLE_SCROLLS), (10 ** 6, SF.IDLE_MAX)):
            browser = FakeBrowser({SF.HOMES["ig"]: [ig_page(ig_posts(3))]})
            step = browser.scroll

            async def scroll():
                await step()
                return spot(browser.index * 850 % 5000, height)
            browser.scroll = scroll
            result = self.visit(browser)
            self.assertEqual(result["steps"][0]["scrolls"], scrolls)
            self.assertEqual(result["ends"]["ig"], "沒有新貼文了")

    def test_base64_body_is_read(self):
        import base64
        browser = SF.ReadOnlyBrowser(exe="x", profile=tempfile.gettempdir())
        text = json.dumps({"d": [media("B64post01", "net", "編碼過的回應")]}, ensure_ascii=False)
        replies = [{"body": base64.b64encode(text.encode("utf-8")).decode(), "base64Encoded": True}, RuntimeError("gone")]

        async def call(method, params=None, browser=False, timeout=30.0):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        browser.call = call
        for rid, status in (("1", 200), ("2", 429)):
            run(browser.on_event("Network.responseReceived", {"requestId": rid, "response": {
                "url": "https://www.instagram.com/graphql/query", "status": status}}))
            run(browser.on_event("Network.loadingFinished", {"requestId": rid}))
        self.assertEqual(browser.take_bodies(), [text])
        self.assertEqual(browser.net, {"resp": 2, "bad": 1, "b64": 1, "fail": 1})

    def test_steps_are_numbers_only(self):
        arts = [ig_article("DOMsecret1", "祕密內文不可以出現")]
        browser = FakeBrowser({SF.HOMES["ig"]: [ig_scrolled(ig_posts(3), arts)]})
        body = json.dumps({"data": {"feed": {"edges": [{"node": media("NETpost01", "net", "讀取回應")}],
                                             "page_info": {"has_next_page": False}}}})
        batches = [[body, "{}"]]
        browser.take_bodies = lambda: batches.pop(0) if batches else []
        browser.net = {"resp": 2, "bad": 0, "b64": 0, "fail": 0}
        result = self.visit(browser)
        step = result["steps"][0]
        self.assertEqual({k: step[k] for k in ("p", "page", "new", "found", "json", "net", "dom", "bodies", "hits", "more",
                                               "resp", "end")},
                         {"p": "ig", "page": "home", "new": 5, "found": 5, "json": 3, "net": 1, "dom": 1, "bodies": 2,
                          "hits": 1, "more": 0, "resp": 2, "end": "沒有新貼文了"})
        dump = json.dumps(result["steps"], ensure_ascii=False)
        for word in ("http", "祕密", "DOMsecret1", "NETpost01", "catdom", "貓咪"):
            self.assertNotIn(word, dump)

    def test_comment_list_is_not_the_feed(self):
        """貼文底下的留言清單也有「還有下一頁」，不能當成動態還有。"""
        post = media("HASmore01", "cat", "有很多留言")
        post["comments"] = {"page_info": {"has_next_page": True}}
        self.assertEqual(SF.has_more({"edges": [{"node": {"media": post}}]}), -1)
        self.assertEqual(SF.has_more({"feed_items": [{"media_or_ad": post}], "more_available": True}), 1)


class ShareTest(Sandbox):
    """IG 和 Threads 各約一半；一邊看完了讓給另一邊；IG 首頁沒新的才開探索頁。"""

    def pages(self, ig=0, explore=0, threads=0, search=0):
        def seq(make, n, start):
            return [make(n, start)] if n else ["<html></html>"]
        return {SF.HOMES["ig"]: seq(lambda n, s: ig_page(ig_posts(n, s)), ig, 0),
                EXPLORE: seq(lambda n, s: ig_page(ig_posts(n, s)), explore, 1000),
                SF.HOMES["threads"]: seq(lambda n, s: threads_page(threads_posts(n, s)), threads, 0),
                SEARCH_1: seq(lambda n, s: threads_page(threads_posts(n, s)), search, 1000),
                SEARCH_2: seq(lambda n, s: threads_page(threads_posts(n, s)), search, 2000)}

    def share(self, posts=50, keywords=("陶藝", "貓"), **have):
        result, browser = self.browse(self.pages(**have), posts=posts, keywords=keywords)
        return result["counts"].get("ig", 0), result["counts"].get("threads", 0), browser.opened, result

    def test_half_each(self):
        ig, threads, opened, _ = self.share(ig=80, threads=80, search=80)
        self.assertEqual((ig, threads), (25, 25))
        self.assertNotIn(EXPLORE, opened)  # 首頁夠看就不開探索頁

    def test_explore_fills_ig_half_when_home_is_dry(self):
        ig, threads, opened, result = self.share(ig=3, explore=80, threads=80, search=80)
        self.assertEqual((ig, threads), (25, 25))
        self.assertEqual(opened, [SF.HOMES["ig"], SF.HOMES["threads"], SEARCH_1, SEARCH_2, EXPLORE])
        self.assertEqual({p["source"] for p in result["posts"] if "/p/" in p["url"]}, {"ig_login"})

    def test_leftover_goes_to_the_other_side(self):
        ig, threads, _, _ = self.share(ig=3, explore=2, threads=80, search=80)
        self.assertEqual((ig, threads), (5, 45))
        ig, threads, _, _ = self.share(ig=80, threads=4, search=0)
        self.assertEqual((ig, threads), (46, 4))
        ig, threads, _, _ = self.share(ig=30, explore=80, threads=4, search=0)
        self.assertEqual((ig, threads), (46, 4))
        ig, threads, _, _ = self.share(ig=3, explore=2, threads=4, search=1)  # 兩邊都沒了：不會一直繞
        self.assertEqual((ig, threads), (5, 6))

    def test_one_platform_gets_everything(self):
        result, browser = self.browse(self.pages(ig=3, explore=80), platforms=("ig",), posts=20)
        self.assertEqual((result["counts"]["ig"], browser.opened), (20, [SF.HOMES["ig"], EXPLORE]))
        result, browser = self.browse(self.pages(ig=80, threads=80), platforms=("threads",), posts=20)
        self.assertEqual((result["counts"]["threads"], browser.opened), (20, [SF.HOMES["threads"]]))

    def test_explore_obeys_the_same_stop_rules(self):
        for html, state in ((LOGIN_HTML, "login"), (CHALLENGE_HTML, "challenge"), (RESTRICT_HTML, "notice")):
            pages = self.pages(ig=3, threads=80)
            pages[EXPLORE] = [html]
            result, browser = self.browse(pages, posts=20)
            self.assertEqual(result["state"], state)
            self.assertEqual(browser.opened[-1], EXPLORE)
            self.assertEqual(result["counts"]["threads"], 10)  # Threads 先看完了，沒有被拖累
            self.assertEqual(result["stop"]["where"], "page")

    def test_slow_ig_leaves_time_for_threads(self):
        now = [0.0]

        async def slow(seconds):
            now[0] += seconds
        n = [0]
        pages = self.pages(threads=80)
        browser = FakeBrowser(pages)
        real = browser.html

        async def html():
            if browser.url != SF.HOMES["ig"]:
                return await real()
            n[0] += 1
            return ig_page(ig_posts(1, n[0] // 3))  # 一直有新的，但很慢
        browser.html = html

        async def launcher():
            return browser
        with mock.patch.object(SF, "SLEEP", slow), mock.patch.object(SF, "CLOCK", lambda: now[0], create=True):
            result = run(SF.browse(("ig", "threads"), 200, rng=random.Random(1), launcher=launcher))
        self.assertGreater(result["counts"].get("threads", 0), 0)
        self.assertEqual(result["ends"]["ig"], "這一頁時間到")
        self.assertLess(now[0], SF.SESSION_MAX_S + 30)

    # 兩邊各有自己的則數，不是對半分
    def test_each_platform_has_its_own_quota(self):
        browser = FakeBrowser(self.pages(ig=200, threads=300))

        async def launcher():
            return browser
        with mock.patch.object(SF, "SLEEP", no_sleep):
            result = run(SF.browse(("ig", "threads"), {"ig": 50, "threads": 100}, rng=random.Random(1), launcher=launcher))
            self.assertEqual((result["counts"]["ig"], result["counts"]["threads"]), (50, 100))
            only = run(SF.browse(("threads",), {"ig": 50, "threads": 100}, rng=random.Random(1), launcher=launcher))
            self.assertEqual(only["counts"], {"threads": 100})

    def quota_run(self, **have):
        result, browser = self.browse(self.pages(**have), posts={"ig": 50, "threads": 100}, keywords=("陶藝", "貓"))
        return result["counts"].get("ig", 0), result["counts"].get("threads", 0), browser.opened

    def test_threads_fills_its_own_quota_before_anything_else(self):
        """脆的搜尋頁看完了，剩下的額度不能被 IG 探索頁拿走。"""
        ig, threads, opened = self.quota_run(ig=18, explore=200, threads=300, search=6)
        self.assertEqual((ig, threads), (50, 100))
        self.assertEqual(opened[-2:], [SF.HOMES["threads"], EXPLORE])  # 探索頁最後開：被攔也不拖累脆

    def test_one_side_running_dry_does_not_inflate_the_other(self):
        self.assertEqual(self.quota_run(ig=200, explore=200, threads=20, search=5)[:2], (50, 30))
        self.assertEqual(self.quota_run(ig=10, explore=5, threads=300, search=80)[:2], (15, 100))

    def test_time_and_memory_limits_fit_150_posts(self):
        # 50 則約 2 分半；150 則要 8 分鐘左右，忙的時候兩倍也要夠
        self.assertGreaterEqual(SF.SESSION_MAX_S, 1000)
        self.assertGreaterEqual(SF.BODY_BUDGET, 64 * 1024 * 1024)


# ---- 接進她的生活、排程、設定頁 ------------------------------------------------------------
class LifeTest(Base):
    def setUp(self):
        super().setUp()
        self.box = tempfile.TemporaryDirectory()
        self.addCleanup(self.box.cleanup)
        self.flag = os.path.join(self.box.name, "buddy_gaming.flag")
        env = mock.patch.dict(os.environ, {"SOCIAL_DIR": os.path.join(self.box.name, "social"),
                                           "BUDDY_GAMING_FLAG": self.flag})
        env.start()
        self.addCleanup(env.stop)
        self.browser = FakeBrowser(big_pages())

        async def launcher():
            return self.browser
        for p in (mock.patch.object(SF, "SLEEP", no_sleep), mock.patch.object(SF, "LAUNCHER", launcher)):
            p.start()
            self.addCleanup(p.stop)

    def looked(self, words=()):
        """她那次醒來看了、記了幾則，畫面關掉。"""
        screen = SL.waiting(self.db, NOW)
        if words:
            SL.note(self.db, OWNER, {"posts": [{"n": n, "words": w} for n, w in words]}, NOW)
        return SL.close_screen(self.db, {"ok": True, "text": ""}, screen["at"]) if screen else None

    def test_defaults(self):
        self.assertFalse(OL.is_on(self.db, OWNER, "src_social_login"))  # 使用者登入完才開
        for key in ("login_ig", "login_threads", "login_search", "on"):
            self.assertTrue(OL.is_on(self.db, OWNER, key), key)
        cfg = SF.settings(self.db, OWNER)
        self.assertEqual((cfg["runs"], cfg["posts"], cfg["on"]), (3, {"ig": 50, "threads": 100}, False))
        self.set("src_social_login", "on")
        self.assertTrue(SF.settings(self.db, OWNER)["on"])
        for key, value in (("login_ig_posts", "50"), ("login_threads_posts", "100")):  # IG 50、脆 100
            self.assertNotEqual(OL.panel_act(self.db, OWNER, f"ownlife_{key}", "999"), "")
            self.assertEqual(OL.get(self.db, OWNER, key), value)
        self.set("login_ig_posts", "30")
        self.assertEqual(SF.settings(self.db, OWNER)["posts"], {"ig": 30, "threads": 100})

    def test_run_once_leaves_everything_open_for_her(self):
        """滑完不叫別的模型挑；60 則全留在開著的畫面給她自己看，資料庫裡沒有別人的貼文。"""
        self.set("src_social_login", "on")
        SL.set_search(self.db, ["陶藝"])
        webui = FakeWebUI(self.ctx)
        result = run(SF.run_once(self.db, webui, OWNER, NOW))
        self.assertEqual((result["state"], len(result["posts"])), ("short", 60))  # 假頁面只有 IG 24＋脆 36，都在底標內所以全看
        self.assertEqual(webui.bodies, [])  # 沒有另外叫模型
        self.assertTrue(all(p["text"] == "" for p in result["posts"]))
        self.assertIn(SF.SEARCH_URL.format(q="%E9%99%B6%E8%97%9D"), self.browser.opened)
        self.assertEqual(SL.search_words(self.db), [])  # 搜過了
        screen = SL.waiting(self.db, NOW)
        self.assertEqual(len(screen["posts"]), 60)
        texts = " ".join(p["text"] for p in screen["posts"])
        self.assertNotIn("@friend", texts)
        self.assertNotIn("https://t.co", texts)
        dump = "\n".join(self.db.iterdump())
        self.assertNotIn("窯裡好熱", dump)
        self.assertNotIn("曬太陽", dump)
        row = self.db.execute("SELECT state, ig, threads, notes, detail FROM social_feed_runs").fetchone()
        self.assertEqual(row[:4], ("short", 24, 36, 0))
        self.assertEqual(json.loads(row[4])["look"], {"end": "waiting"})
        self.assertEqual((SF.read_status()["state"], SF.read_status()["need_owner"]), ("short", False))
        # 她還沒看：不再滑，也不算一次
        self.assertEqual(run(SF.run_once(self.db, webui, OWNER, NOW))["state"], "waiting")
        self.assertEqual(self.db.execute("SELECT count(*) FROM social_feed_runs").fetchone()[0], 1)
        self.assertEqual(self.looked([(1, "這隻貓好懶")]), "did")
        self.assertEqual(self.db.execute("SELECT count(*) FROM social_feed_seen").fetchone()[0], 60)
        self.assertEqual(self.db.execute("SELECT notes FROM social_feed_runs").fetchone()[0], 1)
        # 第二次滑：看過的不再收
        self.browser = FakeBrowser(big_pages())
        result2 = run(SF.run_once(self.db, webui, OWNER, NOW + datetime.timedelta(hours=4)))
        self.assertFalse({p["url"] for p in result2["posts"]} & {p["url"] for p in screen["posts"]})

    def test_no_search_when_she_did_not_ask(self):
        self.set("src_social_login", "on")
        OL.like(self.db, OWNER, "2026-12-04", "陶藝", "her", True)
        run(SF.run_once(self.db, FakeWebUI(self.ctx), OWNER, NOW))
        self.assertFalse([u for u in self.browser.opened if "search" in u])  # 以前會擲骰子從興趣裡挑

    def test_unseen_posts_come_back_when_the_program_failed(self):
        self.set("src_social_login", "on")
        run(SF.run_once(self.db, FakeWebUI(self.ctx), OWNER, NOW))
        late = NOW + datetime.timedelta(seconds=SL.KEEP_S + 60)
        self.assertIsNone(SL.waiting(self.db, late))  # 一直沒醒來看
        look = json.loads(self.db.execute("SELECT detail FROM social_feed_runs").fetchone()[0])["look"]
        self.assertEqual(look["end"], "error")
        self.assertEqual(SF.seen_urls(self.db, late), set())

    def test_login_page_turns_source_off(self):
        self.set("src_social_login", "on")
        self.browser = FakeBrowser({SF.HOMES["ig"]: [LOGIN_HTML]})
        webui = FakeWebUI(self.ctx)
        result = run(SF.run_once(self.db, webui, OWNER, NOW))
        self.assertEqual(result["state"], "login")
        self.assertFalse(OL.is_on(self.db, OWNER, "src_social_login"))
        status = SF.read_status()
        self.assertTrue(status["need_owner"])
        self.assertEqual(status["state"], "login")
        health = SF.health(self.db, OWNER)
        self.assertEqual((health["on"], health["state"], health["need_owner"]), (False, "login", True))
        self.assertEqual(webui.bodies, [])  # 沒叫模型
        state = OL.panel_state(self.db, OWNER, self.ctx, NOW)["social"]
        self.assertTrue(state["need_owner"])
        self.assertIn("重新登入", state["label"])

    def stop_at(self, when, html):
        self.set("src_social_login", "on")
        self.browser = FakeBrowser({SF.HOMES["ig"]: [html]})
        with mock.patch.object(SF.time, "time", return_value=when.timestamp()):
            return run(SF.run_once(self.db, FakeWebUI(self.ctx), OWNER, when))

    def test_stop_records_rule_phrase_place_and_post_count(self):
        """停下時狀態檔、滑動紀錄、被擋紀錄都看得出是哪條規則、哪個片語、在哪裡、頁面幾則貼文；不存貼文內容。"""
        with mock.patch("guard_events.note") as noted:
            result = self.stop_at(NOW, ig_dom(["秘密貼文內容"], dialog="<h2>請稍後再試</h2>"))
        self.assertEqual(result["state"], "notice")
        want = {"rule": "RESTRICT_TEXT", "phrase": "請稍後再試", "where": "dialog", "posts": 1}
        status = SF.read_status()
        self.assertEqual(status["stop"], want)
        self.assertEqual(status["stopped_at"], NOW.timestamp())
        detail = json.loads(self.db.execute("SELECT detail FROM social_feed_runs").fetchone()[0])
        self.assertEqual(detail["stop"], want)
        self.assertNotIn("秘密貼文", json.dumps([status, detail], ensure_ascii=False))
        self.assertEqual((noted.call_args.args[:3], noted.call_args.kwargs.get("where")),
                         (("SOCIAL_NOTICE", "RESTRICT_TEXT", "log"), "dialog"))
        self.assertTrue(OL.is_on(self.db, OWNER, "src_social_login"))  # 來源沒關，等她看了再說

    def test_a_line_on_the_page_waits_for_her(self):
        """只靠頁面文字的不直接當成帳號受限：那段字給她看，她決定之前固定的也不去。"""
        self.stop_at(NOW, "<html><body>發生錯誤，請稍後再試</body></html>")
        screen = SL.waiting(self.db, NOW)
        told = SL.screen_lines(screen)
        self.assertEqual(len(told), 1)
        self.assertIn("發生錯誤，請稍後再試", told[0])
        self.assertEqual((SF.held(), SF.read_status()["need_owner"]), ("請稍後再試", False))
        import xl_idle
        with mock.patch.object(SF, "ENABLED", True):
            self.assertIn("等我決定", "\n".join(xl_idle.social_now(self.db, OWNER, NOW.timestamp())["lines"]))
        self.assertEqual(SL.chat_line(self.db, NOW), "")
        SL.close_screen(self.db, {"ok": True}, screen["at"])
        self.assertEqual((SL.waiting(self.db, NOW), SL.looks(self.db, 0)), (None, []))  # 不記成「滑了，沒看」
        self.assertEqual(SF.held(), "請稍後再試")  # 她沒決定：維持停著

    def test_she_goes_again_and_it_was_only_a_glitch(self):
        self.stop_at(NOW, "<html><body>發生錯誤，請稍後再試</body></html>")
        self.browser = FakeBrowser(big_pages())  # 她沒先看畫面也能直接再去：只有一段字，她在事實裡已經看到了
        result = run(SF.run_once(self.db, FakeWebUI(self.ctx), OWNER, NOW + datetime.timedelta(minutes=30), who="her"))
        self.assertEqual((result["state"], SF.held(), SF.read_status()["stop"]), ("short", "", None))

    def test_she_decides_to_stop(self):
        self.stop_at(NOW, RESTRICT_HTML)
        with mock.patch("guard_events.note") as noted:
            self.assertTrue(SF.leave(self.db, OWNER, "看起來帳號被限制了"))
        self.assertEqual(noted.call_args.args[:3], ("SOCIAL_STOP", "RESTRICT_TEXT", "block"))
        status = SF.read_status()
        self.assertEqual((status["state"], status["need_owner"], SF.held()), ("restricted", True, ""))
        self.assertFalse(OL.is_on(self.db, OWNER, "src_social_login"))
        self.assertFalse(SF.leave(self.db, OWNER))  # 沒有在等她的就不動

    def test_posts_seen_before_the_line_are_kept_for_her(self):
        self.stop_at(NOW, ig_dom(["今天的貓", "午餐吃麵"], dialog="<h2>Try again later</h2>"))
        told = "\n".join(SL.screen_lines(SL.waiting(self.db, NOW)))
        self.assertIn("Try again later", told)
        self.assertNotIn("Try again later", "\n".join(self.db.iterdump()).replace('"phrase": "Try again later"', ""))

    def test_words_in_posts_do_not_turn_source_off(self):
        self.set("src_social_login", "on")
        self.browser = FakeBrowser({SF.HOMES["ig"]: [ig_dom(["我帳號受限三天了，先別傳訊息給我", "午餐吃麵"])],
                                    SF.HOMES["threads"]: [threads_dom(["系統叫我請稍後再試，等到現在", "貓"])]})
        result = run(SF.run_once(self.db, FakeWebUI(self.ctx), OWNER, NOW))
        self.assertEqual((result["state"], len(result["posts"])), ("short", 4))
        self.assertTrue(OL.is_on(self.db, OWNER, "src_social_login"))
        detail = json.loads(self.db.execute("SELECT detail FROM social_feed_runs").fetchone()[0])
        self.assertEqual({(i["rule"], i["phrase"]) for i in detail["ignored"]},
                         {("RESTRICT_TEXT", "帳號受限"), ("RESTRICT_TEXT", "請稍後再試")})

    def test_stopped_over_a_day_alerts_admin(self):
        self.stop_at(NOW, RESTRICT_HTML)  # 她一直沒決定，也算停著
        day = NOW.timestamp()
        self.assertNotIn("alert", SF.health(self.db, OWNER, now=day + 23 * 3600))
        health = SF.health(self.db, OWNER, now=day + 25 * 3600)
        self.assertIn("社群停了 25 小時", health["alert"])
        self.assertIn("要看一下", health["alert"])
        self.assertIn("RESTRICT_TEXT", health["alert"])
        self.assertEqual(health["stop"]["where"], "page")
        self.assertIn("社群停了 25 小時", SF.panel_state(self.db, OWNER, now=day + 25 * 3600)["label"])
        with mock.patch.object(SF.time, "time", return_value=day):
            SF.leave(self.db, OWNER)
        self.assertIn("社群停了 25 小時", SF.health(self.db, OWNER, now=day + 25 * 3600)["alert"])
        self.set("src_social_login", "on")
        self.assertNotIn("alert", SF.health(self.db, OWNER, now=day + 25 * 3600))

    def test_old_status_file_without_stop_time_still_alerts(self):
        """以前停的那筆可能是舊格式（只有 at）： /health 要直接看得到，不用等下一次停。"""
        SF.write_status(state="restricted", reason="畫面說帳號受限", need_owner=True, label="x")
        data = SF.read_status()
        data["at"] = "2026-12-14 13:28:30"
        (SF.base_dir() / "status.json").write_text(json.dumps(data), encoding="utf-8")
        now = datetime.datetime(2026, 12, 18, 13, 30).timestamp()
        self.assertIn("社群停了 96 小時", SF.health(self.db, OWNER, now=now)["alert"])
        SF.write_status(state="login_done", reason="", label="x", need_owner=False)
        self.assertNotIn("alert", SF.health(self.db, OWNER, now=now))

    def test_next_good_run_clears_stop_record(self):
        self.stop_at(NOW, RESTRICT_HTML)
        self.set("src_social_login", "on")
        self.browser = FakeBrowser(big_pages())
        run(SF.run_once(self.db, FakeWebUI(self.ctx), OWNER, NOW + datetime.timedelta(hours=30)))
        status = SF.read_status()
        self.assertEqual((status["state"], status["stop"], status["stopped_at"]), ("short", None, None))

    def test_repeated_block_alerts_admin_then_clears(self):
        """連 3 次沒滑成就 need_owner=true＋alert，滑成功就清掉。"""
        self.set("src_social_login", "on")
        webui = FakeWebUI(self.ctx)
        for i in range(SF.STALL_RUNS):
            self.browser = FakeBrowser(big_pages(), abort_after=0)
            result = run(SF.run_once(self.db, webui, OWNER, NOW + datetime.timedelta(hours=i)))
            self.assertEqual(result["state"], "blocked")
            self.looked()
            status = SF.read_status()
            self.assertEqual(status["need_owner"], i == SF.STALL_RUNS - 1, i)
        self.assertIn("連續 3 次沒滑成", status["alert"])
        self.assertIn("互動端點", status["alert"])
        health = SF.health(self.db, OWNER)
        self.assertTrue(health["need_owner"])
        self.assertIn("要看一下", health["alert"])
        self.assertTrue(OL.is_on(self.db, OWNER, "src_social_login"))  # 不是登入問題：來源不關
        self.assertIn("要看一下", OL.panel_state(self.db, OWNER, self.ctx, NOW)["social"]["label"])
        self.browser = FakeBrowser(big_pages())
        result = run(SF.run_once(self.db, webui, OWNER, NOW + datetime.timedelta(hours=5)))
        self.assertEqual(result["state"], "short")
        status = SF.read_status()
        self.assertEqual((status["state"], status["need_owner"], status["alert"]), ("short", False, ""))
        self.assertNotIn("alert", SF.health(self.db, OWNER))

    def test_gaming_and_busy_do_not_break_or_count_as_stall(self):
        for state in ("blocked", "gaming", "blocked", "busy", "blocked"):
            SF.record(self.db, NOW, {"state": state, "reason": "graphql 寫入：X", "posts": [], "counts": {}})
        self.assertIn("連續 3 次沒滑成", SF.stall_alert(self.db, ("ig", "threads")))
        SF.record(self.db, NOW, {"state": "ok", "posts": [], "counts": {"ig": 5, "threads": 5}})
        self.assertEqual(SF.stall_alert(self.db, ("ig", "threads")), "")

    def test_low_post_count_alerts(self):
        """IG 依序 1,0,0,0,1,0（Threads 正常）：最近 4 次 IG 合計不到 4 則就通報；11,4,9,7,9,2 不通報。"""
        for ig in (11, 4, 9, 7, 9, 2):
            SF.record(self.db, NOW, {"state": "ok", "posts": [], "counts": {"ig": ig, "threads": 30}})
        self.assertEqual(SF.stall_alert(self.db, ("ig", "threads")), "")
        for ig in (1, 0, 0, 0):
            SF.record(self.db, NOW, {"state": "ok", "posts": [], "counts": {"ig": ig, "threads": 30}})
        self.assertEqual(SF.stall_alert(self.db, ("ig", "threads")), "IG 最近 4 次只讀到 1 則，要看一下")
        self.assertEqual(SF.stall_alert(self.db, ("threads",)), "")  # IG 沒勾就不管
        for ig in (1, 0):
            SF.record(self.db, NOW, {"state": "ok", "posts": [], "counts": {"ig": ig, "threads": 30}})
        self.assertIn("IG 最近 4 次只讀到 1 則", SF.stall_alert(self.db, ("ig", "threads")))
        SF.record(self.db, NOW, {"state": "ok", "posts": [], "counts": {"ig": 8, "threads": 30}})
        self.assertEqual(SF.stall_alert(self.db, ("ig", "threads")), "")

    def test_detail_column_written_and_migrated(self):
        self.set("src_social_login", "on")
        run(SF.run_once(self.db, FakeWebUI(self.ctx), OWNER, NOW))
        detail = json.loads(self.db.execute("SELECT detail FROM social_feed_runs").fetchone()[0])
        self.assertGreater(detail["found"]["ig"], 0)
        self.assertGreater(detail["found"]["threads"], 0)
        self.assertNotIn("http", json.dumps(detail))  # 只有數字和原因字，沒有網址或內容
        old = sqlite3.connect(":memory:")
        self.addCleanup(old.close)
        old.execute("CREATE TABLE social_feed_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, "
                    "at REAL NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', ig INTEGER NOT NULL "
                    "DEFAULT 0, threads INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0, notes "
                    "INTEGER NOT NULL DEFAULT 0)")
        old.execute("INSERT INTO social_feed_runs (day, at, state) VALUES ('2026-12-10', 1, 'ok')")
        SF.init(old)
        SF.init(old)  # 跑兩次也不出錯
        cols = [r[1] for r in old.execute("PRAGMA table_info(social_feed_runs)")]
        self.assertIn("detail", cols)
        self.assertEqual(old.execute("SELECT count(*), max(detail) FROM social_feed_runs").fetchone(), (1, None))

    def test_schedule(self):
        self.assertFalse(SF.due(self.db, OWNER, NOW))  # 預設關
        self.set("src_social_login", "on")
        day = NOW.date()
        slots = SF.slots(day, 3, 10, 23)
        self.assertEqual(slots, SF.slots(day, 3, 10, 23))  # 同一天算幾次都一樣
        self.assertTrue(all(datetime.datetime.combine(day, datetime.time(10)) <= t < datetime.datetime.combine(day, datetime.time(23))
                            for t in slots))
        self.assertFalse(SF.due(self.db, OWNER, datetime.datetime.combine(day, datetime.time(9, 59))))
        late = datetime.datetime.combine(day, datetime.time(22, 59))
        self.assertTrue(SF.due(self.db, OWNER, late))
        for _ in range(3):
            SF.record(self.db, late, {"state": "ok", "posts": [], "counts": {}})
        self.assertFalse(SF.due(self.db, OWNER, late))
        self.set("login_runs", "0")
        self.assertFalse(SF.due(self.db, OWNER, late))

    def test_gaming_runs_do_not_count(self):
        self.set("src_social_login", "on")
        late = datetime.datetime.combine(NOW.date(), datetime.time(22, 59))
        SF.record(self.db, late, {"state": "gaming", "posts": [], "counts": {}})
        self.assertEqual(SF.runs_today(self.db, late), 0)

    def simulate(self, start, runs, outcome=lambda n: "ok", minutes=5):
        """排程每 5 分鐘問一次 due，從 start 跑到半夜；回每次真的去開瀏覽器的時間。"""
        self.set("src_social_login", "on")
        self.set("login_runs", str(runs))
        now, opened = datetime.datetime.combine(NOW.date(), start), []
        while now.date() == NOW.date():
            if SF.due(self.db, OWNER, now):
                opened.append(now)
                SF.record(self.db, now, {"state": outcome(len(opened)), "posts": [], "counts": {}})
            now += datetime.timedelta(minutes=minutes)
        return opened

    def test_launch_failure_does_not_use_up_a_run_and_is_retried(self):
        opened = self.simulate(datetime.time(0, 0), 6, lambda n: "launch" if n == 1 else "ok")
        self.assertEqual(len(opened), 7)  # 開不起來那次以外，6 次都還在
        wait = (opened[1] - opened[0]).total_seconds()
        self.assertTrue(SF.LAUNCH_RETRY_S <= wait <= SF.LAUNCH_RETRY_S + 300, wait)

    def test_launch_retries_are_capped(self):
        for state in SF.LAUNCH_STATES:
            with self.subTest(state=state):
                SF.init(self.db)
                self.db.execute("DELETE FROM social_feed_runs")
                opened = self.simulate(datetime.time(0, 0), 3, lambda _n, s=state: s)
                self.assertEqual(len(opened), 3 + SF.LAUNCH_FREE)

    def test_stopped_source_is_not_retried(self):
        self.set("src_social_login", "on")
        late = datetime.datetime.combine(NOW.date(), datetime.time(22, 0))
        for state in SF.STOP_STATES:
            with self.subTest(state=state):
                self.set("src_social_login", "on")
                SF.report_status(self.db, OWNER, SF.settings(self.db, OWNER), {"state": state, "reason": "x", "posts": []})
                self.assertFalse(OL.is_on(self.db, OWNER, "src_social_login"))
                self.assertFalse(SF.due(self.db, OWNER, late))

    def test_turned_on_at_night_does_not_catch_up(self):
        opened = self.simulate(datetime.time(21, 30), 6)
        self.assertLessEqual(len(opened), 3)  # 以前會馬上連滑 4～5 次
        self.assertEqual(opened[0].time(), datetime.time(21, 30))
        for a, b in zip(opened, opened[1:]):
            self.assertGreaterEqual((b - a).total_seconds(), SF.GAP_S)

    def test_normal_days_keep_every_run(self):  # 反例：不誤擋
        for runs in (1, 3, 6, 10, 12):
            with self.subTest(runs=runs):
                SF.init(self.db)
                self.db.execute("DELETE FROM social_feed_runs")
                opened = self.simulate(datetime.time(0, 0), runs)
                self.assertEqual(len(opened), runs)

    def test_exactly_forty_minutes_is_enough(self):
        slot = SF.slots(NOW.date(), 3, 10, 23)[0]
        cfg = {"runs": 3, "start": 10, "end": 23}
        SF.record(self.db, slot - datetime.timedelta(seconds=SF.GAP_S), {"state": "ok", "posts": [], "counts": {}})
        self.assertTrue(SF.pace(self.db, cfg, slot)["ok"])

    def test_old_data_cleaned(self):
        SF.record(self.db, NOW, {"state": "ok", "posts": [], "counts": {}})
        self.db.execute("INSERT INTO social_feed_seen VALUES ('https://www.threads.com/@a/post/OLDxx1', ?)", (NOW.timestamp(),))
        later = NOW + datetime.timedelta(days=SF.SEEN_DAYS + 1)
        SF.record(self.db, later, {"state": "ok", "posts": [], "counts": {}})
        self.assertEqual(SF.seen_urls(self.db, later), set())
        self.assertEqual(self.db.execute("SELECT count(*) FROM social_feed_runs").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM social_feed_seen").fetchone()[0], 0)

    def test_kick_gates(self):
        class Care:
            def owner(self):
                return OWNER

        class Sched:
            care, webui = Care(), object()

        sched = Sched()
        sched.db = self.db
        late = datetime.datetime.combine(NOW.date(), datetime.time(22, 59))

        async def go():
            return SF.kick(sched, late)
        with mock.patch.object(SF, "ENABLED", False):
            self.assertIsNone(run(go()))
        with mock.patch.object(SF, "ENABLED", True), mock.patch.object(SF, "run_once", mock.AsyncMock()) as fake:
            self.assertIsNone(run(go()))  # 設定頁還沒開
            self.set("src_social_login", "on")
            Path(self.flag).write_text("gaming", encoding="utf-8")
            self.assertIsNone(run(go()))  # 在玩遊戲
            os.remove(self.flag)
            with mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: True):
                self.assertIsNone(run(go()))
            self.set("on", "off")
            self.assertIsNone(run(go()))  # 她的生活整個關掉
            self.set("on", "on")
            with mock.patch.object(SF, "can_look", lambda *_a: False):
                self.assertIsNone(run(go()))  # 今天的生活額度用完，她不會醒來看
            SL.open_screen(self.db, 1, [{"url": "https://www.threads.com/@a/post/ABCDE", "source": "threads_login", "text": "貓"}], late)
            self.assertIsNone(run(go()))  # 上次滑的她還沒看
            SL._drop(self.db)
            SF.write_status(state="notice", stop={"phrase": "請稍後再試"})
            self.assertIsNone(run(go()))  # 上次跳出一段字，她還沒決定要不要再去
            SF.write_status(state="ok", stop=None)

            async def go_and_wait():
                step = SF.kick(sched, late)
                await SF._TASK
                return step
            self.assertEqual(run(go_and_wait()), "browse")
            fake.assert_awaited_once()
        SF.stop()

    def test_busy_lock_and_health_hidden_by_default(self):
        self.assertIsNone(SF.health(self.db, OWNER))  # 沒登入過又沒開：/health 沒這欄
        self.assertTrue(SF.take_lock("login"))
        try:
            self.set("src_social_login", "on")
            result = run(SF.run_once(self.db, FakeWebUI(self.ctx), OWNER, NOW))
            self.assertEqual(result["state"], "busy")
            self.assertEqual(self.browser.opened, [])
        finally:
            SF.drop_lock()
        self.assertTrue(SF.take_lock("browse"))
        SF.drop_lock()

    def test_panels_render_new_settings(self):
        state = OL.panel_state(self.db, OWNER, self.ctx, NOW)
        keys = {row[0] for row in state["switches"]} | {row[0] for row in state["choices"]}
        self.assertTrue({"src_social_login", "login_ig", "login_threads", "login_search", "login_runs", "login_ig_posts",
                         "login_threads_posts",
                         "login_start", "login_end"} <= keys)
        self.assertEqual(state["social"]["state"], "never")
        name = "line_control_page.py"
        text = (BRIDGE / name).read_text(encoding="utf-8")
        self.assertIn("L.social", text, name)


# ---- 真的開 Chrome（本機假網站；預設跳過） --------------------------------------------------
@unittest.skipUnless(os.environ.get("SOCIAL_LIVE_CHROME") == "1" and SF.browser_path(), "設 SOCIAL_LIVE_CHROME=1 才跑")
class LiveChromeTest(unittest.TestCase):
    """本機假網站：頁面一載入就自己發「按讚」和「追蹤」的 POST、還有一個讀取的 GET；
    確認瀏覽器真的把寫入攔在送出之前（假網站沒收到），讀取照常、內嵌 JSON 讀得到。headless、暫存設定檔。"""

    def test_real_chrome_blocks_writes(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        hits = []
        page = ig_page(ig_posts(3)).replace("</body>", """<script>
            fetch('/api/v1/web/likes/1/like/', {method: 'POST', body: 'a=1'});
            fetch('/graphql/query', {method: 'POST', headers: {'content-type': 'application/x-www-form-urlencoded'},
                  body: 'fb_api_req_friendly_name=usePolarisFollowMutation&doc_id=1'});
            fetch('/api/v1/feed/read/?x=1');
            </script></body>""")

        class Handler(BaseHTTPRequestHandler):
            def _ok(self, body):
                data = body.encode("utf-8")
                self.send_response(200)
                self.send_header("content-type", "text/html; charset=utf-8")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                hits.append(("GET", self.path))
                self._ok(page if self.path == "/" else "{}")

            def do_POST(self):  # noqa: N802
                hits.append(("POST", self.path))
                self._ok("{}")

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}/"
        blocked = []
        with tempfile.TemporaryDirectory() as profile:
            async def go():
                browser = SF.ReadOnlyBrowser(profile=profile, headless=True, allow=lambda u: True,
                                             on_block=blocked.append)
                await browser.start()
                try:
                    await browser.open(base, settle=2.0)
                    html = await browser.html()
                    where = await browser.where()
                    await browser.scroll()
                    return html, where, browser.aborted
                finally:
                    await browser.close()
            html, where, aborted = asyncio.run(go())
        server.shutdown()
        server.server_close()
        self.assertEqual(where, base)
        self.assertEqual(len(SF.posts_from_html(html, "ig")), 3)
        self.assertIn(("GET", "/api/v1/feed/read/?x=1"), hits)
        self.assertNotIn("POST", [m for m, _ in hits])  # 寫入一個都沒送到
        self.assertEqual(sorted(b["kind"] for b in blocked), ["write", "write"])
        self.assertTrue(aborted)

    def test_real_chrome_reads_posts_loaded_by_scrolling(self):
        """像 IG 的本機頁（內嵌 JSON 3 則、捲到底才載入下一批）。三種版面都要讀到 9 則：
        整頁捲動／內容包在自己會捲的框裡；新貼文只出現在畫面上／只在 base64 的讀取回應裡。"""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        def page(inner, net):
            css = "#box{height:100vh;overflow-y:auto}body{margin:0;overflow:hidden}" if inner else ""
            return ig_page(ig_posts(3)).replace("<main role='main'></main>", f"""
                <style>html{{scroll-behavior:smooth}} article{{height:1100px;display:block}} {css}</style><div id='box'><main>
                {''.join(ig_article(f'IG{i:05d}y', '開頁的') for i in range(3))}</main><div id='end'>.</div></div>
                <script>let n = 0; const main = document.querySelector('main');
                new IntersectionObserver(async (seen) => {{
                  if (!seen[0].isIntersecting || n >= 3) return;
                  const k = n++; {f"await fetch('/api/v1/feed/timeline/?k=' + k);" if net else ""}
                  for (let i = 0; i < 2; i++) {{ const a = document.createElement('article');
                    a.innerHTML = {"'<span>還沒讀到</span>'" if net else
                    "`<a href='/p/LIVEdom${k}${i}/'>x</a><span>捲出來的貼文</span>`"}; main.append(a); }}
                }}).observe(document.getElementById('end'));</script>""")

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                kind, body = "text/html; charset=utf-8", "{}"
                if self.path in ("/window", "/inner", "/net"):
                    body = page(self.path == "/inner", self.path == "/net")
                elif self.path.startswith("/api/v1/feed/"):
                    k = self.path[-1]
                    kind = "application/octet-stream"  # Chrome 對這種回應給 base64
                    body = json.dumps({"feed_items": [{"media_or_ad": media(f"LIVEnet{k}{i}", "net", "讀取回應")}
                                                      for i in range(2)], "more_available": k != "2"})
                data = body.encode("utf-8")
                self.send_response(200)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        for name in ("window", "inner", "net"):
            with self.subTest(name), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
                async def launcher(profile=profile):
                    browser = SF.ReadOnlyBrowser(profile=profile, headless=True, allow=lambda u: True, on_block=None)
                    real = browser.open
                    browser.open = lambda url: real(url, settle=1.0)
                    return await browser.start()
                with mock.patch.dict(SF.HOMES, {"ig": f"{base}/{name}"}), mock.patch.object(
                        SF, "EXPLORE_URL", f"{base}/empty", create=True), mock.patch.object(
                        SF, "SCROLL_PAUSE", (0.4, 0.5)), mock.patch.object(SF, "PAGE_PAUSE", (0.1, 0.2)), mock.patch.object(
                        SF, "gaming", lambda: False):
                    result = asyncio.run(SF.browse(("ig",), 30, launcher=launcher))
                self.assertEqual((result["state"], result["counts"].get("ig")), ("ok", 9), result.get("steps"))
                step = result["steps"][0]
                self.assertEqual(bool(step["inner"]), name == "inner", step)
                self.assertGreater(step["grew"], 0, step)
                if name == "net":
                    self.assertEqual((step["b64"], step["more"]), (3, 0), step)


if __name__ == "__main__":
    unittest.main()

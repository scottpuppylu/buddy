"""她用自己的專用帳號滑 IG／Threads：滑的時候只看；讚、收藏、追蹤、傳訊息、發文這些，只有她自己按的那一個送得出去（social_hand、social_dm、social_self）。

怎麼做：
- 用本機現成的 Chrome（或 Edge），專用設定檔放 runtime/social/profile/（裡面有登入 cookie，視同金鑰：
  這個程式不讀、不印、不複製設定檔裡的任何檔案，只讀 Chrome 自己寫的 DevToolsActivePort 拿連接埠）。
- 透過 Chrome DevTools Protocol（CDP，用 bridge 現有的 aiohttp 連 websocket，不裝任何套件）開網址、捲動、讀畫面。
- 讀畫面：頁面裡內嵌的 JSON（Threads／IG 都把貼文資料放在 <script type="application/json">）、
  頁面自己載入的讀取請求回應（graphql 查詢結果），找不到才退回讀 HTML 結構。只拿作者、文字、時間、網址、圖的網址。
  IG 例外：開頁內嵌的 JSON 固定只有前幾則，捲動後的貼文要從讀取回應和畫面（HTML 結構）一起補（見 read_posts）。
- 份量：IG 和 Threads 各約一半；IG 首頁沒有新貼文就改看探索頁，一邊看完了剩下的額度給另一邊（見 browse）。

只有她按的送得出去（四層）：
1. CDP 指令只有白名單裡的（ALLOWED_METHODS）。滑鼠、打字、放檔案（HANDS）只有手上有一個還沒用掉的 Permit 時才動得了；
   滑和讀的時候沒有。讀畫面的 JS 只能從 SCRIPTS 這張固定表挑（拿 HTML、捲動、看網址），能開的網址見 allowed_url。
   LLM 拿不到瀏覽器，只拿整理後的文字和圖。
2. 請求層：每個請求（XHR／fetch／頁面導覽／ping）先停下來過 check_request()：
   已知的互動端點（讚、留言、追蹤、私訊、發文、分享、轉發、儲存、檢舉、刪除）和所有 PUT／PATCH／DELETE 一律攔掉；
   私訊頁、通知頁、限動頁也攔掉。例外只有 Permit：她剛按的那一個（平台、動作、對象編號都一樣）放行一次，用過就收回。攔到就寫紀錄（runtime/social/blocked.jsonl，只記時間、方法、網站、路徑、操作名，
   不記內容）；攔到的是「互動」就立刻結束這次滑動。
   網頁自己在背景送的統計（is_background_name：螢幕使用時間、曝光統計、紀錄器）也一樣不送，但不算互動、
   不結束這次滑動（例如 IG 的 IGScreenTimeService3SyncCallback_syncMutation、脆的 useBarcelonaUpdateScreenTimeMutation：
   當成互動的話，滑到一半就被收掉）。
3. Service worker 一律繞過（Network.setBypassServiceWorker），請求都會經過第 2 層；私訊用的 websocket 直接封鎖。
4. 視窗開在畫面外、不搶前景；buddy_gaming.flag 在就完全不跑。

不做：改 UA、偽造指紋、解驗證碼、自己重試登入。

存的東西：只存看過的網址（social_feed_seen，30 天清）和每次滑的筆數紀錄（social_feed_runs，30 天清）。
貼文留在「開著的畫面」（暫存檔）給她自己看，她那次醒來結束就刪掉，只留她自己寫的話（social_look）。

"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import datetime
import html as html_lib
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from her_name import HER
from her_word import say
import social_look
import winjob

LOG = logging.getLogger("line.social_feed")

ROOT = Path(__file__).resolve().parents[2]
ENABLED = False      # app 啟動時照 LINE_SOCIAL_FEED 打開；測試預設關。真正的開關是設定頁「來源：登入滑」（預設關）
LAUNCHER = None      # 測試換成假的瀏覽器：async () -> 有 open/html/scroll/where/bodies/close 的物件
SLEEP = None         # 測試換掉等待（預設 asyncio.sleep）
CLOCK = None         # 測試換掉計時（預設 time.monotonic）

SOURCES = {"ig": "ig_login", "threads": "threads_login"}
HOMES = {"ig": "https://www.instagram.com/", "threads": "https://www.threads.com/"}
HOSTS = {"ig": ("instagram.com",), "threads": ("threads.com", "threads.net")}
EXPLORE_URL = "https://www.instagram.com/explore/"  # IG 探索頁（只看）：首頁沒有新貼文時用
SEARCH_URL = "https://www.threads.com/search?q={q}&serp_type=default"
FOLLOWING = {"ig": "https://www.instagram.com/?variant=following", "threads": "https://www.threads.com/following"}  # 只看追蹤的人
SEARCH_KEYWORDS = 2      # 每次最多搜幾個（搜什麼由她定，沒搜到的留到下次）
SEEN_DAYS = 30           # 看過的網址、滑動紀錄留幾天
TEXT_MAX = 10000         # 一則貼文最多留幾字（點開要看得到全文；脆的長文上限就是一萬字）
NOTICE_MAX = 300         # 畫面跳出來的那段字最多給她看幾字
TEXT_MIN = 8             # 少於這個字數（純圖片、只有表情）不給她寫筆記
SESSION_MAX_S = 1200     # 一次滑最多幾秒（含所有平台）；150 則約 8 分鐘，電腦忙時留餘裕
SCROLL_PAUSE = (2.5, 6.0)  # 每次捲動之間等幾秒（照真人）
PAGE_PAUSE = (4.0, 8.0)    # 開完網址等幾秒
IDLE_SCROLLS = 4         # 已經捲到底、又連續幾次都沒有新東西，就換下一個
IDLE_MAX = 30            # 還沒到底，但連續這麼多次都沒有新東西，也換下一個（脆的搜尋頁要捲 24 次才到底）
BODY_BUDGET = 72 * 1024 * 1024  # 一次滑最多留多少讀取回應（位元組）

BROWSERS = (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")


# ---- 路徑和狀態檔 --------------------------------------------------------------------------
def base_dir():
    return Path(os.environ.get("SOCIAL_DIR") or str(ROOT / "runtime" / "social"))


def profile_dir():
    return base_dir() / "profile"


def browser_path():
    override = os.environ.get("SOCIAL_BROWSER", "").strip()
    if override:
        return override if Path(override).exists() else ""
    return next((p for p in BROWSERS if Path(p).exists()), "")


def gaming():
    try:
        import line_gpu_flag  # noqa: PLC0415
        return line_gpu_flag.gaming(kind="quiet")  # 自動讓路偵測到在玩也算（gpu_auto_quiet）
    except Exception:  # noqa: BLE001 - 讀不到旗標當作沒在玩
        return False


STOP_STATES = ("login", "checkpoint", "challenge", "restricted")
STATE_LABELS = {  # 只在設定頁和 /health 給他看，所以叫他「你」
    "never": "還沒登入過，要先在電腦上登入一次", "login_done": "登入過了，打開設定頁的開關就開始", "ok": "正常",
    "login": "被登出了：要你重新登入", "checkpoint": "Meta 要求確認帳號（checkpoint）：要你處理",
    "challenge": "Meta 要求驗證（確認你是真人）：要你處理", "restricted": "帳號受限或停用：要你處理",
    "blocked": "攔到互動請求，這次提早結束", "gaming": "你在玩遊戲，這次沒滑", "error": "瀏覽器出錯",
    "launch": "瀏覽器開不起來（電腦太忙？），晚點再試", "no_browser": "找不到 Chrome／Edge", "busy": "設定檔正在用（你可能正在登入）",
    "notice": f"畫面跳出一段字，固定的先停著，等{HER}自己看要不要繼續",
    "partial": "IG 或脆有一邊沒回應、沒滑到，晚點再試", "running": "正在滑（或滑到一半程式重開了）", "short": "滑完了，但沒滿原本的則數", "cut": "滑到一半程式重開了", "waiting": "上次滑的她還沒看，先不再滑",
}


def read_status():
    try:
        data = json.loads((base_dir() / "status.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_status(**fields):
    data = read_status()
    data.update(fields)
    data["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    path = base_dir() / "status.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, path)
    except OSError as exc:
        LOG.warning("social status write failed (%s)", type(exc).__name__)
    return data


def log_block(entry, name="blocked.jsonl"):
    """攔到的請求寫一行（只有時間、方法、網站、路徑、操作名、原因；不記請求內容）。只留最後 500 行。
    covered.jsonl：她要按的按鈕被什麼蓋住（OVER 那幾個字），等一下讓開了沒。"""
    path = base_dir() / name
    line = json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}, ensure_ascii=False)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        old = path.read_text(encoding="utf-8").splitlines()[-499:] if path.exists() else []
        path.write_text("\n".join(old + [line]) + "\n", encoding="utf-8")
    except OSError as exc:
        LOG.warning("social block log failed (%s)", type(exc).__name__)


def _pid_alive(pid):
    """Windows：只查、不動對方（不用 os.kill，那在 Windows 會結束行程）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


def take_lock(kind):
    """設定檔同時只給一個人用（背景滑動或他登入）。拿到回 True。"""
    path = base_dir() / "session.lock"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            parts = path.read_text(encoding="utf-8").split()
            if parts and _pid_alive(parts[0]):
                return False
        path.write_text(f"{os.getpid()} {kind} {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
        return True
    except OSError:
        return False


def drop_lock():
    path = base_dir() / "session.lock"
    try:
        parts = path.read_text(encoding="utf-8").split()
        if parts and parts[0] == str(os.getpid()):
            path.unlink()
    except OSError:
        pass


# ---- 第 2 層：請求檢查 ----------------------------------------------------------------------
READ_METHODS = ("GET", "HEAD", "OPTIONS")
# 寫入類 REST 路徑（IG 網頁、私有 API、Threads 都用這些字）
WRITE_PATH = re.compile(
    r"/(?:likes?|unlike|comments?/(?:[\w-]+/)?(?:add|create|delete)|comment_like|comment_unlike|friendships|follow|unfollow|"
    r"create|configure\w*|rupload\w*|upload\w*|save|unsave|delete|report|flag|share|repost|unrepost|quote|"
    r"block|unblock|mute|unmute|restrict|bookmark|direct_v2|direct|reel/seen|seen|mark_seen|vote|"
    r"accounts/(?:edit|web_change_profile_picture|set_\w+|update_\w+))(?:/|$|\?)", re.I)
# 私人頁面（導覽或讀取都攔）：私訊、通知、動態消息、限動
PRIVATE_PATH = re.compile(r"^/(?:direct|accounts/activity|notifications|activity|stories|inbox)(?:/|$)|"
                          r"/api/v1/(?:direct_v2|news/inbox|feed/reels_media|stories)/", re.I)
GRAPHQL_PATH = re.compile(r"/(?:api/)?graphql(?:/query)?/?$", re.I)
WRITE_NAME = re.compile(r"like|comment|follow|share|repost|quote|create|delete|report|publish|send|message|save|"
                        r"block|mute|restrict|vote|react|seen|bookmark|upload|edit|update|remove|post", re.I)
# 純 GraphQL 文字查詢（不是 doc_id）：query 欄位以 mutation 開頭
_GQL_MUTATION = re.compile(r"(?:^|[&?])query=\s*mutation\b|\"query\"\s*:\s*\"\s*mutation\b", re.I)
# 網頁自己在背景送的同步／遙測：不是我們觸發的（程式沒有任何點擊、輸入），也不改任何公開內容
# （別人看不到：不是讚、留言、追蹤、發文、私訊、已讀）。照樣不送出（只看不互動，不放寬），但只攔這一個請求、
# 不結束這次滑動。只有三類算，其他名字一律先當互動擋：
#   1. 螢幕使用時間：名字拆成單字後只有 _SCREEN_WORDS 這些字，例如 IGScreenTimeService3SyncCallback_syncMutation（IG）、
#      useBarcelonaUpdateScreenTimeMutation（脆）。多一個字（例如 Limit、Set）就不算。
#   2. 曝光統計、紀錄器：有 _STATS_WORDS 其中一個字，而且沒有任何動作字（_ACTION_WORDS）。
#   3. _STATS_NAMES：名字剛好帶動作字的紀錄器，一個一個列（從 Threads／IG 公開網頁的 JS 找到）。
# 判斷錯了也不會送出去：兩邊都攔，差別只在要不要收掉這一輪。
_SITE_NAME = re.compile(r"^(?:use)?(?:IG|Polaris|Barcelona|Comet)[A-Z][A-Za-z\d_]*Mutation$")
_NAME_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_SCREEN_WORDS = frozenset("use ig polaris barcelona comet screen time service sync callback update log mutation".split())
_STATS_WORDS = frozenset("impression impressions logger logging telemetry analytics".split())
_STATS_NAMES = frozenset({"useBarcelonaShareLinkOpenLoggerMutation"})  # 記「從分享連結打開」，不是按分享
_ACTION_WORDS = frozenset(
    "like likes unlike follow unfollow comment comments reply replies create share repost unrepost quote send message "
    "save unsave delete remove report publish block unblock mute unmute restrict unrestrict vote react reaction seen "
    "bookmark upload edit hide hush pin unpin set settings setting preference preferences limit accept approve deny "
    "invite join leave subscribe unsubscribe request tag draft archive dismiss".split())


def is_background_name(name):
    """這個操作名是不是網頁自己送的統計（螢幕使用時間、曝光、紀錄器）。"""
    name = str(name or "")
    if name in _STATS_NAMES:
        return True
    if not _SITE_NAME.match(name):
        return False
    words = [w.lower() for w in _NAME_WORDS.findall(name)]
    if ("screen", "time") in zip(words, words[1:]):
        return set(words) <= _SCREEN_WORDS
    return bool(_STATS_WORDS & set(words)) and not _ACTION_WORDS & set(words)


BLOCKED_URLS = ["*://edge-chat.instagram.com/*", "*://edge-chat.threads.com/*", "*://edge-chat.threads.net/*",
                "*://*.instagram.com/direct/*", "*://*.threads.com/direct*", "*://*.threads.net/direct*"]


def _friendly_name(headers, post_data):
    for key, value in (headers or {}).items():
        if str(key).lower() == "x-fb-friendly-name":
            return str(value)
    if post_data:
        try:
            form = parse_qs(str(post_data), keep_blank_values=True)
        except ValueError:
            form = {}
        for key in ("fb_api_req_friendly_name", "operationName"):
            if form.get(key):
                return form[key][0]
        found = re.search(r'"(?:fb_api_req_friendly_name|operationName)"\s*:\s*"([^"]{1,120})"', str(post_data))
        if found:
            return found.group(1)
    return ""


def _all_names(headers, post_data):
    """標頭和內容裡出現的所有操作名（friendly name／operationName）。背景統計要每一個都是（is_background_name）才算。"""
    names = [str(v) for k, v in (headers or {}).items() if str(k).lower() == "x-fb-friendly-name"]
    if post_data:
        try:
            form = parse_qs(str(post_data), keep_blank_values=True)
        except ValueError:
            form = {}
        for key in ("fb_api_req_friendly_name", "operationName"):
            names += [str(v) for v in form.get(key) or []]
        names += re.findall(r'"(?:fb_api_req_friendly_name|operationName)"\s*:\s*"([^"]{1,120})"', str(post_data))
    return [n for n in names if n]


def check_request(method, url, post_data="", headers=None):
    """(放行, 類別, 原因)。類別：""（放行）、"write"（互動，整次結束）、"private"（私人頁面，只攔這個）、
    "background"（網頁自己背景同步，只攔這個、不結束）。"""
    method = str(method or "GET").upper()
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return False, "private", "網址看不懂"
    if parts.scheme in ("data", "blob", "about", "chrome", "chrome-extension", "devtools"):
        return True, "", ""
    path = parts.path or "/"
    if PRIVATE_PATH.search(path):  # 私訊、通知、限動：讀也攔；往那裡送東西算互動
        return False, ("private" if method in READ_METHODS else "write"), "私人頁面"
    if method in READ_METHODS:
        return True, "", ""
    if method != "POST":
        return False, "write", f"{method} 一律不送"
    if GRAPHQL_PATH.search(path):
        name = _friendly_name(headers, post_data)
        names = _all_names(headers, post_data)
        # 每個操作名都是網頁自己的統計、內容也沒有夾帶別的 GraphQL mutation 文字，才算背景同步
        if names and all(is_background_name(n) for n in names) and not _GQL_MUTATION.search(
                str(post_data or "")[:4000]):
            return False, "background", f"背景同步：{name}"
        if "mutation" in name.lower() or _GQL_MUTATION.search(str(post_data or "")[:4000]):
            return False, "write", f"graphql 寫入：{name or '（沒有名字）'}"
        if name and "query" not in name.lower() and WRITE_NAME.search(name):
            return False, "write", f"graphql 寫入：{name}"
        return True, "", ""
    if WRITE_PATH.search(path):
        return False, "write", "互動端點"
    return True, "", ""


_REST_STEP = re.compile(r"^/(?:api/v1/)?web/(?:likes|save|friendships)/(\d+)/(like|unlike|save|unsave|follow|unfollow)/?$|"
                        r"^/api/v1/friendships/(create|destroy)/(\d+)/?$")
_TARGET_KEYS = frozenset(("mediaid", "mediapk", "postid", "targetuserid", "userid"))


class Permit:
    """只放行她剛叫的那一個讚、收藏、追蹤（和收回）：平台、動作、對象編號都要一樣，用過就收回。
    其他寫入照舊由 check_request 擋。網頁換了操作名就是不送、留紀錄，不會送錯。"""

    def __init__(self, platform, step, target):
        self.platform, self.step, self.target = platform, step, str(target)
        self.used = False
        self.request = ""   # 放行的那個請求（Network 的編號），用來等它的回應
        self.status = None  # 網站回的 HTTP 狀態；None＝還沒回
        self.body = None

    def take(self, method, url, post_data="", headers=None):
        """這個請求就是她剛按的那一下嗎；是就用掉。"""
        if self.used or str(method).upper() != "POST" or not self.target:
            return False
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        if not any(host == h or host.endswith("." + h) for h in HOSTS[self.platform]):
            return False
        self.used = self._rest(parts.path or "") or bool(GRAPHQL_PATH.search(parts.path or "")) and self._graphql(post_data, headers)
        return self.used

    def _rest(self, path):
        found = _REST_STEP.match(path)
        if not found:
            return False
        step = found.group(2) or {"create": "follow", "destroy": "unfollow"}[found.group(3)]
        return (step, found.group(1) or found.group(4)) == (self.step, self.target)

    def _graphql(self, post_data, headers):
        text = str(post_data or "")
        names = set(_all_names(headers, text))
        if len(names) != 1 or _GQL_MUTATION.search(text[:4000]):
            return False
        words = [w.lower() for w in _NAME_WORDS.findall(names.pop())]
        acts = [w for w in words if w in _ACTION_WORDS]  # useBarcelonaLikeMutationUnlikeMutation：前面是檔名，最後一個才是動作
        base = self.step.removeprefix("un")
        if "mutation" not in words or not acts or acts[-1] != self.step or not set(acts) <= {base, "un" + base}:
            return False
        try:
            variables = json.loads(parse_qs(text).get("variables", [""])[0])
        except ValueError:
            return False
        found, stack = set(), [variables]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                for key, value in node.items():
                    if re.sub(r"[^a-z]", "", str(key).lower()) in _TARGET_KEYS and isinstance(value, (str, int)):
                        found.add(str(value).split("_")[0])  # 貼文編號有時寫成「貼文_作者」
                    stack.append(value)
            elif isinstance(node, list):
                stack += node
        return found == {self.target}


# ---- 讀畫面：頁面狀態 ------------------------------------------------------------------------
_SCRIPT = re.compile(r"<(script|style|noscript|template)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_TAGS = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")
CHALLENGE_TEXT = re.compile(r"確認你是真人|確認你(?:是)?本人|確認是你|confirm (?:that )?(?:it'?s|you'?re) (?:you|a human|human)|"
                            r"help us confirm|security check|安全性檢查|verify (?:it'?s|that it'?s) you|captcha|"
                            r"驗證你的身分|輸入驗證碼|enter (?:the )?(?:security )?code", re.I)
RESTRICT_TEXT = re.compile(r"我們限制了|限制某些活動|we restrict certain activity|帳號已(?:被)?停用|帳號(?:已)?(?:被)?停權|"
                           r"your account (?:has been )?(?:disabled|suspended)|we suspended your account|"
                           r"try again later|請稍後再試|account (?:is )?restricted|帳號受限", re.I)
LOGIN_TEXT = re.compile(r"使用 ?Instagram ?(?:帳號)?繼續|continue with instagram|log in or sign up for threads|"
                        r"登入或註冊 ?Threads|log in to see|登入以查看", re.I)


def page_text(html):
    text = _SCRIPT.sub(" ", str(html or ""))
    return _SPACE.sub(" ", html_lib.unescape(_TAGS.sub(" ", text))).strip()


# 規則名 → (字樣, 狀態, 給人看的原因)。目的：只有 Meta 真的要她登入、驗證，或限制了帳號時停下來，
# 免得硬闖害帳號被鎖；別人貼文裡寫到同樣的字不算。
# notice：「請稍後再試」可能只是一時出錯，也可能是帳號受限，字詞分不出來。這一次先不再捲，
# 那段字放進開著的畫面，她醒來看了自己決定再去一次還是停下來（leave）；她還沒決定之前，固定的也先不去。
TEXT_RULES = (("CHALLENGE_TEXT", CHALLENGE_TEXT, "challenge", "畫面要求驗證"),
              ("RESTRICT_TEXT", RESTRICT_TEXT, "notice", "畫面跳出一段字"),
              ("LOGIN_TEXT", LOGIN_TEXT, "login", "畫面是登入表單"))
URL_RULES = (("/challenge", "challenge", "網址是驗證頁"), ("/auth_platform", "challenge", "網址是驗證頁"),
             ("/checkpoint", "checkpoint", "網址是 checkpoint"),
             ("/accounts/suspended", "restricted", "網址是帳號停用頁"),
             ("/accounts/disabled", "restricted", "網址是帳號停用頁"))
LOGIN_PATHS = ("/accounts/login", "/login")
_POST_HREF = re.compile(r"^/@[A-Za-z0-9._]{1,30}/post/[A-Za-z0-9_-]{5,40}|^(?:/[A-Za-z0-9._]{1,30})?/(?:p|reel)/[A-Za-z0-9_-]{5,40}")
_VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
_UNSEEN = frozenset(("script", "style", "noscript", "template", "svg", "head"))


class _Zones(HTMLParser):
    """把畫面上的字分三區：post（貼文框，裡面要有貼文連結才算）、dialog（蓋在上面的對話框）、page（其他）。
    貼文框沒有貼文連結就併回外面那一區（IG 登入頁自己也包在 <article> 裡）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []  # (標籤, 這個標籤開的區；沒開就 None)
        self.text = {"post": [], "dialog": [], "page": []}
        self.password = {"dialog": False, "page": False}
        self.open = [{"kind": "page", "text": self.text["page"], "link": False, "password": False}]
        self.posts = 0
        self.unseen = 0

    def handle_starttag(self, tag, attrs):
        attrs = {k: (v or "") for k, v in attrs}
        if tag == "input" and "password" in (attrs.get("type", "").lower(), attrs.get("name", "").lower()):
            self.open[-1]["password"] = True
        if tag == "a" and _POST_HREF.match(urlsplit(attrs.get("href", "")).path):
            self.open[-1]["link"] = True
        if tag in _VOID:
            return
        zone = None
        if tag == "article" or attrs.get("data-pressable-container") == "true":
            if self.open[-1]["kind"] != "post":
                zone = "post"
        elif tag == "dialog" or attrs.get("role") in ("dialog", "alertdialog") or attrs.get("aria-modal") == "true":
            zone = "dialog"
        if zone:
            self.open.append({"kind": zone, "text": [], "link": False, "password": False})
        self.unseen += tag in _UNSEEN
        self.stack.append((tag, zone))

    def handle_endtag(self, tag):
        if tag in _VOID or tag not in (t for t, _zone in self.stack):
            return
        while self.stack:
            name, zone = self.stack.pop()
            self.unseen -= name in _UNSEEN
            if zone:
                self._leave()
            if name == tag:
                return

    def handle_data(self, data):
        if not self.unseen and data.strip():
            self.open[-1]["text"].append(data.strip())

    def _leave(self):
        box = self.open.pop()
        if box["kind"] == "post" and box["link"]:
            self.posts += 1
            self.text["post"] += box["text"]
        elif box["kind"] == "dialog":
            self.text["dialog"] += box["text"]
            self.password["dialog"] |= box["password"]
        else:  # 不是貼文的 <article>：字還給外面那一區
            self.open[-1]["text"] += box["text"]
            self.open[-1]["password"] |= box["password"]

    def read(self, html):
        self.feed(str(html or ""))
        self.close()
        while len(self.open) > 1:
            self._leave()
        self.password["page"] |= self.open[0]["password"]
        return {k: _SPACE.sub(" ", " ".join(v))[:60000] for k, v in self.text.items()}


def _shown(posts, text):
    """內嵌 JSON 的貼文有幾則真的出現在畫面上（頁面換成驗證畫面後，JSON 還會留在原始碼裡，那不算讀得到）。"""
    flat = re.sub(r"\s+", "", text)
    count = 0
    for post in posts:
        head = re.sub(r"\s+", "", str(post.get("text") or ""))[:10]
        count += bool(head) and len(head) >= 6 and head in flat
    return count


def inspect_page(url, html, fetched=(), talk=False):
    """這頁是不是要停下來。回 {"state", "reason", "rule", "phrase", "where", "posts", "ignored"}：
    where＝url／dialog（對話框）／page（整頁提示）；posts＝畫面上看得到幾則貼文；phrase 只會是上面規則裡的固定字樣，
    絕不放貼文內容。看得到貼文時只看對話框；一則都看不到時才看整頁。said＝那個對話框（或整頁）寫了什麼，只給她看、不進紀錄。ignored＝出現過但沒拿來停的字樣。
    fetched＝這一頁捲動時抓回來的貼文（不在原始碼裡，要一起對畫面）。talk＝私訊、限動、個人檔案這種整頁都是人寫的字的頁面：
    頁面上的字不拿來停（他在私訊裡講到驗證碼不是網站在要驗證），只看網址、對話框和登入表單。"""
    out = {"state": "ok", "reason": "", "rule": "", "phrase": "", "where": "", "posts": 0, "ignored": [], "said": ""}

    def stop(state, reason, rule, phrase, where):
        return {**out, "state": state, "reason": reason, "rule": rule, "phrase": phrase[:60], "where": where}
    try:
        parts = urlsplit(str(url))
    except ValueError:
        parts = urlsplit("")
    path = (parts.path or "/").lower()
    for key, state, reason in URL_RULES:
        if key in path:
            return stop(state, reason, "URL", key, "url")
    for key in LOGIN_PATHS:
        if path.startswith(key):
            return stop("login", "被導到登入頁", "URL", key, "url")
    zones = _Zones()
    try:
        text = zones.read(html)
    except Exception:  # noqa: BLE001 - HTML 太亂：當成整頁提示看，寧可停
        zones, text = _Zones(), {"post": "", "dialog": "", "page": page_text(html)[:60000]}
        zones.password["page"] = bool(re.search(r"<input[^>]+(?:name|type)=[\"']?password", str(html or ""), re.I))
    platform = "threads" if "threads." in (parts.hostname or "") else "ig"
    out["posts"] = zones.posts or _shown([*posts_from_html(html, platform), *fetched], text["page"])
    look = ("dialog",) if out["posts"] or talk else ("dialog", "page")
    if talk and zones.password["page"]:
        return stop("login", "畫面是登入表單", "LOGIN_FORM", "password", "page")
    for where in look:
        for rule, pattern, state, reason in TEXT_RULES:
            hit = pattern.search(text[where])
            if hit:
                out["said"] = text[where][:NOTICE_MAX]
                return stop(state, reason, rule, hit.group(0), where)
        if zones.password[where]:
            return stop("login", "畫面是登入表單", "LOGIN_FORM", "password", where)
    for where in ("post", "page"):
        for rule, pattern, _state, _reason in TEXT_RULES:
            for phrase in sorted({m.group(0) for m in pattern.finditer(text[where])})[:3]:
                out["ignored"].append({"rule": rule, "phrase": phrase[:60], "where": where})
    return out


def classify(url, html):
    """(狀態, 原因)：ok／login／checkpoint／challenge／restricted。細節（哪條規則、哪個字、在哪裡）看 inspect_page。"""
    hit = inspect_page(url, html)
    return hit["state"], hit["reason"]


# ---- 讀畫面：貼文 ---------------------------------------------------------------------------
_CODE = re.compile(r"^[A-Za-z0-9_-]{5,40}$")
_USER = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_JSON_SCRIPT = re.compile(r"<script\b[^>]*type=[\"']application/json[\"'][^>]*>(.*?)</script\s*>", re.I | re.S)


def _caption(node):
    cap = node.get("caption")
    if isinstance(cap, dict) and isinstance(cap.get("text"), str):
        return cap["text"]
    if isinstance(cap, str):
        return cap
    info = node.get("text_post_app_info")
    frags = (((info or {}).get("text_fragments") or {}).get("fragments") or []) if isinstance(info, dict) else []
    return "".join(str(f.get("plaintext") or "") for f in frags if isinstance(f, dict))


def _iso(ts):
    try:
        return datetime.datetime.fromtimestamp(int(ts), datetime.timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _post_url(platform, user, code, node):
    if platform == "threads":
        return f"https://www.threads.com/@{user}/post/{code}"
    if node.get("product_type") == "clips":
        return f"https://www.instagram.com/reel/{code}/"
    return f"https://www.instagram.com/p/{code}/"


IMAGE_WIDTH = 640  # 圖拿寬度夠看清楚的最小一張：一張約 1,000 token


def _image(node):
    """這個媒體的圖（影片是封面）網址；沒有就空字串。"""
    versions = node.get("image_versions2")
    items = versions.get("candidates") if isinstance(versions, dict) else None
    items = [c for c in items or [] if isinstance(c, dict) and isinstance(c.get("url"), str)]
    if not items:
        return node["display_url"] if isinstance(node.get("display_url"), str) else ""
    items.sort(key=lambda c: c["width"] if isinstance(c.get("width"), (int, float)) else 0)
    return next((c["url"] for c in items if (c.get("width") or 0) >= IMAGE_WIDTH), items[-1]["url"])


def _images(node):
    """一則貼文的圖：輪播每張一個，影片只有封面。"""
    children = node.get("carousel_media")
    found = [_image(c) for c in children if isinstance(c, dict)] if isinstance(children, list) and children else [_image(node)]
    return [url for url in found if url]


def _media(node, platform):
    """一個 JSON 物件是不是一則貼文（IG 和 Threads 共用同一種媒體格式）；是就回 dict。"""
    code = node.get("code") or node.get("shortcode")
    user = node.get("user") or node.get("owner")
    if not isinstance(code, str) or not _CODE.match(code) or not isinstance(user, dict):
        return None
    name = user.get("username")
    if not isinstance(name, str) or not _USER.match(name):
        return None
    if "taken_at" not in node and "caption" not in node and "taken_at_timestamp" not in node:
        return None
    if node.get("ad_id") or node.get("is_ad") or node.get("ad_action") or node.get("is_sponsored"):
        return {"ad": True, "code": code}
    mtype = node.get("media_type")
    has_image = bool(node.get("image_versions2") or node.get("carousel_media") or node.get("display_url")
                     or mtype in (1, 8))
    return {"platform": platform, "author": name, "text": _SPACE.sub(" ", _caption(node)).strip()[:TEXT_MAX],
            "time": _iso(node.get("taken_at") or node.get("taken_at_timestamp")),
            "url": _post_url(platform, name, code, node), "has_image": has_image, "images": _images(node),
            "has_video": bool(node.get("video_versions") or mtype == 2)}


def posts_from_json(data, platform, limit=500, ads=None):
    """在任意 JSON 裡找貼文（不管包了幾層）。廣告跳過；ads（集合）有給就把廣告的代碼放進去。"""
    out, stack, seen_nodes = [], [data], 0
    while stack and len(out) < limit and seen_nodes < 200000:
        node = stack.pop()
        seen_nodes += 1
        if isinstance(node, dict):
            post = _media(node, platform)
            if post is not None:
                if not post.get("ad"):
                    out.append(post)
                elif ads is not None:
                    ads.add(post["code"])
                continue  # 貼文底下（輪播子項、留言預覽）不再找
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))
    return out


def has_more(data):
    """貼文清單自己說後面還有沒有：1＝有、0＝沒有、-1＝沒寫。只看包著貼文的清單，不看貼文底下的留言清單。"""
    stack, seen_nodes = [data], 0
    while stack and seen_nodes < 200000:
        node = stack.pop()
        seen_nodes += 1
        if isinstance(node, dict):
            if _media(node, "ig") is not None:
                continue
            page = node.get("page_info")
            flag = page.get("has_next_page") if isinstance(page, dict) else node.get("more_available")
            if isinstance(flag, bool) and posts_from_json(list(node.values()), "ig", limit=1, ads=set()):
                return int(flag)
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))
    return -1


def json_blobs(text):
    """一段文字裡的 JSON：整段、"for (;;);" 開頭、一行一個（串流回應）。讀不出來就跳過。"""
    text = str(text or "").strip()
    if text.startswith("for (;;);"):
        text = text[len("for (;;);"):]
    try:
        return [json.loads(text)]
    except ValueError:
        pass
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{") or line.startswith("["):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


class _DomPosts(HTMLParser):
    """後備：JSON 讀不到時，從 HTML 結構找貼文（IG 的 <article>、Threads 的 data-pressable-container）。"""

    def __init__(self, platform):
        super().__init__(convert_charrefs=True)
        self.platform = platform
        self.depth = 0
        self.box = None  # {"depth", "tag", "hrefs", "time", "text", "imgs"}
        self.skip = 0
        self.posts = []
        self.ads = set()  # 標頭寫著「贊助」的貼文框（網址代碼）

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style", "svg"):
            self.skip += 1
        if tag in ("br", "img", "input", "meta", "link", "hr", "source"):
            if self.box is not None and tag == "img":
                alt = (attrs.get("alt") or "").lower()
                if "大頭貼" not in alt and "profile picture" not in alt:
                    self.box["imgs"].append(attrs.get("src") or "")
            return
        self.depth += 1
        if self.box is None and (tag == "article" or attrs.get("data-pressable-container") == "true"):
            self.box = {"depth": self.depth, "hrefs": [], "time": "", "text": [], "imgs": [], "video": False}
        elif self.box is not None:
            if tag == "a" and attrs.get("href"):
                self.box["hrefs"].append(attrs["href"])
            if tag == "time" and attrs.get("datetime"):
                self.box["time"] = self.box["time"] or attrs["datetime"]
            if tag == "video":
                self.box["video"] = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "svg"):
            self.skip = max(0, self.skip - 1)
        if tag in ("br", "img", "input", "meta", "link", "hr", "source"):
            return
        if self.box is not None and self.depth == self.box["depth"]:
            self._close()
        self.depth = max(0, self.depth - 1)

    def handle_data(self, data):
        if self.box is not None and not self.skip and data.strip():
            self.box["text"].append(data.strip())

    def _close(self):
        box, self.box = self.box, None
        url, author = "", ""
        for href in box["hrefs"]:
            path = urlsplit(href).path
            m = re.match(r"^/@([A-Za-z0-9._]{1,30})/post/([A-Za-z0-9_-]{5,40})", path)
            if m and self.platform == "threads":
                author, url = m.group(1), f"https://www.threads.com/@{m.group(1)}/post/{m.group(2)}"
                break
            m = re.match(r"^(?:/[A-Za-z0-9._]{1,30})?/(p|reel)/([A-Za-z0-9_-]{5,40})/?", path)
            if m and self.platform == "ig":
                url = f"https://www.instagram.com/{m.group(1)}/{m.group(2)}/"
                break
        if not url:
            return
        if not author:
            for href in box["hrefs"]:
                m = re.match(r"^/@?([A-Za-z0-9._]{1,30})/?$", urlsplit(href).path)
                if m and m.group(1) not in ("explore", "reels", "direct", "accounts", "stories", "search"):
                    author = m.group(1)
                    break
        if any(AD_LABEL.match(w) for w in box["text"][:AD_HEAD]):
            self.ads.add(post_key(url))
        words = [w for w in box["text"] if w != author and not UI_WORD.match(w)]
        text = _SPACE.sub(" ", " ".join(words)).strip()[:TEXT_MAX]
        self.posts.append({"platform": self.platform, "author": author, "text": text, "time": box["time"],
                           "url": url, "has_image": bool(box["imgs"]), "images": [u for u in box["imgs"] if u.startswith("https://")],
                           "has_video": box["video"]})


# 廣告標籤：整段字就是這個詞、而且在貼文框最前面（作者、時間那一排）才算；貼文內文提到「贊助」「廣告」不算。
AD_LABEL = re.compile(r"^(?:贊助|廣告|sponsored|ad)$", re.I)
AD_HEAD = 6
_KEY = re.compile(r"/(?:p|reel|post)/([A-Za-z0-9_-]{5,40})")


def post_key(url):
    """同一則貼文的代碼（IG 的 /p/ 和 /reel/ 是同一則）；認不出來就用整個網址。"""
    found = _KEY.search(str(url or ""))
    return ("threads:" if "threads." in str(url) else "ig:") + found.group(1) if found else str(url or "")


UI_WORD = re.compile(r"^(?:讚|留言|分享|儲存|轉發|回覆|翻譯|更多|…更多|\.\.\. ?more|more|like|likes|comment|share|save|"
                     r"repost|reply|translate|追蹤|follow|贊助|sponsored|·|•|\d+(?:[.,]\d+)?\s*(?:萬|千|k|m)?|"
                     r"\d+\s*(?:秒|分鐘|小時|天|週|周)|\d+\s*[smhdw]|查看全部 ?\d* ?則留言|view all \d+ comments|新增留言.*|"
                     r"add a comment.*|.*個讚|.*likes?)$", re.I)


def _inline_blobs(html, every=False):
    """頁面內嵌、可能有貼文的 JSON；every＝全部都要（找帳號、留言時用）。"""
    for raw in _JSON_SCRIPT.findall(str(html or "")):
        if not every and '"code"' not in raw and '"shortcode"' not in raw:
            continue
        yield from json_blobs(html_lib.unescape(raw) if "&quot;" in raw else raw)


def _dom_posts(html, platform):
    parser = _DomPosts(platform)
    try:
        parser.feed(str(html or ""))
        parser.close()
    except Exception:  # noqa: BLE001 - HTML 太亂就算了
        return [], set()
    return parser.posts, parser.ads


def posts_from_html(html, platform):
    """一頁 HTML → 貼文（先讀內嵌 JSON，讀不到才讀 HTML 結構）。頁面狀態檢查用這個；滑的時候用 read_posts。"""
    out = [p for blob in _inline_blobs(html) for p in posts_from_json(blob, platform)]
    return out or _dom_posts(html, platform)[0]


def read_posts(html, platform, fetched=(), ads=None, stats=None):
    """這一刻讀得到的所有貼文：內嵌 JSON ＋ 讀取回應（fetched）＋ 畫面上的貼文框。
    IG 開頁內嵌的 JSON 只有前幾則，之後捲出來的不會加進去；所以 IG 一定也讀畫面，JSON 已經有的不重複（JSON 的文字比較完整）。
    Threads 的 JSON 和讀取回應夠用，照舊只在兩邊都沒有內嵌 JSON 時才讀畫面。廣告（JSON 標記或畫面標籤）都不收。"""
    ads = set() if ads is None else ads
    stats = {} if stats is None else stats
    codes, inline = set(), []
    for blob in _inline_blobs(html):
        inline += posts_from_json(blob, platform, ads=codes)
        stats["more"] = max(stats.get("more", -1), has_more(blob)) if not fetched else stats.get("more", -1)
    ads.update(f"{platform}:{c}" for c in codes)
    out = inline + list(fetched)
    dom = []
    if platform == "ig" or not inline:
        dom, marked = _dom_posts(html, platform)
        ads.update(marked)
        have = {post_key(p["url"]) for p in out}
        out += [p for p in dom if post_key(p["url"]) not in have]
    stats["json"] = max(stats.get("json", 0), len({post_key(p["url"]) for p in inline}))
    stats["dom"] = max(stats.get("dom", 0), len(dom))
    return [p for p in out if post_key(p["url"]) not in ads]


def merge(posts, found, seen, limit):
    """found 裡的新貼文併進 posts（同一則去重、看過的不收、到上限停）。seen＝看過的網址或 post_key。回傳這次新增幾則。"""
    have = {post_key(p["url"]) for p in posts}
    added = 0
    for post in found:
        url = post.get("url")
        key = post_key(url)
        if not url or key in have or url in seen or key in seen or len(posts) >= limit:
            continue
        have.add(key)
        posts.append(post)
        added += 1
    return added


_HANDLE = re.compile(r"(?<![\w.])@[\w.]{2,30}")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?886[-\s]?|0)9\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)")
_LINK = re.compile(r"https?://\S+")


def clean_text(text):
    """給她讀之前：拿掉 @帳號、email、電話、網址（別人的帳號和聯絡方式不進她的筆記）。"""
    text = str(text or "")
    for pattern in (_EMAIL, _HANDLE, _PHONE, _LINK):
        text = pattern.sub("", text)
    return _SPACE.sub(" ", text).strip()[:TEXT_MAX]


# ---- 第 1 層：瀏覽器（CDP） ----------------------------------------------------------------
# 只准用這些 CDP 指令。沒有 Runtime.callFunctionOn、不改網頁；滑鼠、打字、放檔案（HANDS）只有手上有還沒用掉的放行時才動得了（見 call）。
HANDS = ("Input.", "DOM.")
ALLOWED_METHODS = frozenset({
    "Target.getTargets", "Target.createTarget", "Target.attachToTarget", "Browser.close",
    "Browser.getWindowForTarget", "Browser.setWindowBounds",
    "Page.enable", "Page.navigate", "Runtime.evaluate",
    "Network.enable", "Network.setBypassServiceWorker", "Network.setBlockedURLs", "Network.getResponseBody",
    "Fetch.enable", "Fetch.continueRequest", "Fetch.failRequest", "Input.dispatchMouseEvent",
    "Input.insertText", "Input.dispatchKeyEvent", "DOM.setFileInputFiles",
})
# 執行 JS 只能從這張表挑：拿 HTML、捲動、看網址。測試會檢查這裡沒有點擊、送出、輸入、發請求。
SCRIPTS = {
    "html": "document.documentElement ? document.documentElement.outerHTML : ''",
    "where": "location.href",
    # 往下捲 0.85 個畫面，回報捲動前後的位置。整頁捲不動時（已到底，或內容包在自己會捲的框裡）改捲最大的那個框。
    "scroll": """(() => {
      const view = window.innerHeight, step = Math.round(view * 0.85);
      const page = document.scrollingElement || document.documentElement;
      const go = (box) => {
        const from = box.scrollTop;
        box.scrollBy({top: step, behavior: 'instant'});
        return Math.round(box.scrollTop - from);
      };
      const tell = (box, moved, inner) => ({moved, inner, y: Math.round(box.scrollTop),
        view: box === page ? view : box.clientHeight, height: box.scrollHeight});
      const moved = go(page);
      if (moved > 0) return tell(page, moved, 0);
      let best = null, size = 0;
      for (const box of document.querySelectorAll('main, section, div')) {
        if (box.scrollHeight - box.clientHeight < 40 || box.clientHeight < view * 0.5
            || box.clientWidth < window.innerWidth * 0.3) continue;
        if (!/auto|scroll/.test(getComputedStyle(box).overflowY)) continue;
        const area = box.clientWidth * box.clientHeight;
        if (area > size) { best = box; size = area; }
      }
      return best ? tell(best, go(best), 1) : tell(page, 0, 0);
    })()""",
}
# 蓋在 spot 上面的 top 是什麼：標籤、role、外面那個框（對話框、選單）的 aria-label。不拿畫面上的字；在訊息、貼文、打字的地方裡面就連
# aria-label 也不拿（那裡的 aria-label 會是訊息內容或別人的名字）。
OVER = """const over = (top, spot) => {
    if (!top) return 'off screen';
    const role = (el) => (/^[a-z]{1,16}$/.exec(el.getAttribute('role') || '') || [''])[0];
    let chain = [];
    for (let el = top; el && !el.contains(spot); el = el.parentElement) chain = [...chain, el];
    const frames = ['dialog', 'alertdialog', 'menu', 'banner', 'navigation', 'tooltip', 'progressbar', 'toolbar'];
    const first = chain.find(role), frame = chain.find((el) => frames.includes(role(el)));
    const talk = top.closest('[role="row"], [role="listitem"], [role="gridcell"], [role="log"], article, textarea, [contenteditable="true"]');
    const label = frame && !talk ? (frame.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim() : '';
    return (top.tagName.toLowerCase() + (first ? ' role=' + role(first) : '') + (frame && frame !== first ? ' in ' + role(frame) : '')
            + (label ? ' aria-label=' + label : '')).slice(0, 80);
  };
"""
# 找她要按的那個按鈕在哪（只回位置，不按）。words＝按鈕上的字，like＝字的樣子（「2位粉絲」這種夾著數字的），links＝連結也算，
# code＝哪一則貼文，menu＝剛跳出來的選單裡。同樣的字有好幾個時：開著對話框就挑裡面的，圖示挑最大的（貼文自己的讚比留言的大），
# 文字按鈕挑最前面的，被蓋住的不挑。挑錯了也送不出去：編號不對 Permit 不放行。
BUTTON = """((want) => {
  """ + OVER + """
  const said = (el) => (el.getAttribute('aria-label') || (el.tagName === 'svg' ? '' : el.textContent) || '').trim();
  const like = want.like ? new RegExp(want.like, 'i') : null;
  const menus = [...document.querySelectorAll('[role="dialog"], [role="menu"]')].filter((el) => el.getBoundingClientRect().height > 0);
  let root = document;
  if (want.menu) {
    root = menus[menus.length - 1];
    if (!root) return null;
  } else if (want.code) {
    const has = (box) => [...box.querySelectorAll('a[href]')].some((a) => a.getAttribute('href').split(/[?#]/)[0].split('/').includes(want.code));
    root = [...document.querySelectorAll('article, [data-pressable-container="true"]')].find(has) || document;
  }
  const press = 'button, [role="button"], [role="menuitem"]' + (want.links ? ', a[href], a[role="link"]' : '');
  const hits = [...root.querySelectorAll('svg[aria-label], ' + press)].filter((el) => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && (like ? like.test(said(el).replace(/\\s+/g, ' ')) : want.words.includes(said(el)));
  });
  if (!hits.length) return null;
  const size = (el) => el.tagName === 'svg' ? Math.round(el.getBoundingClientRect().height) : 0;
  const inside = (el) => menus.length && menus[menus.length - 1].contains(el) ? 1 : 0;
  hits.sort((a, b) => inside(b) - inside(a) || size(b) - size(a));
  let first = null;
  for (const hit of hits.slice(0, 8)) {
    const spot = hit.closest(press) || hit;
    spot.scrollIntoView({block: 'center', behavior: 'instant'});
    const box = spot.getBoundingClientRect(), x = box.left + box.width / 2, y = box.top + box.height / 2;
    const top = document.elementFromPoint(x, y);
    const got = {x, y, clear: Boolean(top && (spot.contains(top) || top.contains(spot))), said: said(hit).slice(0, 60)};
    if (got.clear) return got;
    got.over = over(top, spot);
    first = first || got;
  }
  return first;
})"""
# 打字的那一格在哪、裡面現在寫了什麼（只讀）。words＝那一格的名字或提示字；空的就是畫面上最後一格。
# 那一格自己沒有名字時（IG 的自介只有會變的 id）看標題：往外找到還只包著它一格的那個框，框裡有一段字剛好是 words 其中一個。
FIELD = """((want) => {
  """ + OVER + """
  const kinds = 'textarea, input[type="text"], [contenteditable="true"]';
  const name = (el) => [el.getAttribute('aria-label'), el.getAttribute('placeholder'), el.getAttribute('aria-placeholder'), el.id, el.name]
    .map((x) => (x || '').trim());
  const titled = (el) => {
    if (name(el).slice(0, 3).some(Boolean)) return false;
    let box = el;
    while (box.parentElement && box.parentElement.querySelectorAll(kinds).length === 1) box = box.parentElement;
    return [...box.querySelectorAll('*')].some((one) => !one.children.length && one !== el && !el.contains(one) && want.words.includes((one.textContent || '').trim()));
  };
  const all = [...document.querySelectorAll(kinds)].filter((el) => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && (!want.words.length || name(el).some((n) => n && want.words.some((w) => n === w || n.startsWith(w))) || titled(el));
  });
  const el = all[all.length - 1];
  if (!el) return null;
  el.scrollIntoView({block: 'center', behavior: 'instant'});
  const box = el.getBoundingClientRect(), x = box.left + box.width / 2, y = box.top + box.height / 2;
  const top = document.elementFromPoint(x, y);
  const clear = Boolean(top && (el.contains(top) || top.contains(el)));
  return {x, y, clear, text: el.value !== undefined ? el.value : (el.innerText || ''), ...(clear ? {} : {over: over(top, el)})};
})"""
# 對話裡有幾則剛好就是這句話（不算打字的那一格）。
SAID = """((want) => {
  const flat = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const hits = [...document.querySelectorAll('[dir="auto"], [role="row"], [role="listitem"]')].filter((el) =>
    !el.closest('[contenteditable="true"], textarea') && el.getBoundingClientRect().height > 0 && flat(el.textContent) === want);
  return hits.filter((el) => !hits.some((other) => other !== el && el.contains(other))).length;
})"""
FILE_BOX = "[...document.querySelectorAll('%s input[type=\"file\"]')].pop()"  # %s：空的，或只找對話框裡的
# 只攔可能寫入的請求種類（圖片、影片、字型不攔，省事也比較快）
FETCH_PATTERNS = [{"urlPattern": "*", "resourceType": t, "requestStage": "Request"}
                  for t in ("Document", "XHR", "Fetch", "Ping", "EventSource", "Other", "Script")]
BODY_URL = re.compile(r"/(?:api/)?graphql|/api/v1/(?:feed|discover|text_feed|search|tags|fbsearch|clips|media/\d+/comments|"
                      r"users/web_profile_info|direct_v2/|friendships/\d+/followers)", re.I)

# 開得了的頁面：首頁、追蹤的人、探索、搜尋、主題標籤、短影片、一則貼文、一個人的頁面。其他（帳號設定、私訊、通知、限動…）都不開。
_IG_PAGES = re.compile(r"/(?:explore/(?:tags/[^/]+/|search/keyword/)?|reels/|(?:[A-Za-z0-9._]{1,30}/)?(?:p|reel)/[A-Za-z0-9_-]{5,40}/?)?")
_THREADS_PAGES = re.compile(r"/(?:search|following/?|@[A-Za-z0-9._]{1,30}(?:/post/[A-Za-z0-9_-]{5,40})?/?)?")
_IG_PERSON = re.compile(r"/([A-Za-z0-9._]{1,30})/")
_IG_NOT_PEOPLE = frozenset("accounts about activity ads api archive auth_platform challenge checkpoint cdn developer direct directory "
                           "emails explore graphql inbox legal lite location locations logout n notifications oauth p press "
                           "privacy qr reel reels sessions settings static stories terms tv web your_activity".split())


def allowed_url(url):
    """開網址只准 IG 和脆的那幾種頁面（about:blank 除外）。"""
    if url == "about:blank":
        return True
    try:
        parts = urlsplit(str(url))
        plain = parts.scheme == "https" and not parts.username and parts.port in (None, 443)
    except ValueError:
        return False
    if not plain:
        return False
    if parts.hostname in ("www.threads.com", "www.threads.net"):
        return bool(_THREADS_PAGES.fullmatch(parts.path or "/"))
    if parts.hostname != "www.instagram.com":
        return False
    person = _IG_PERSON.fullmatch(parts.path or "")
    return bool(_IG_PAGES.fullmatch(parts.path or "/")) or bool(person and person.group(1).lower() not in _IG_NOT_PEOPLE)


def browser_args(exe, profile, port_arg="--remote-debugging-port=0", headless=False):
    """背景滑動的啟動參數。沒有改 UA、沒有關掉自動化旗標、沒有偽造任何東西。"""
    args = [exe, f"--user-data-dir={profile}", port_arg, "--no-first-run", "--no-default-browser-check",
            "--window-position=-32000,-32000", "--window-size=1280,1000",
            "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
            "--disable-background-timer-throttling", "--mute-audio"]
    if headless:
        args.append("--headless=new")
    return args + ["about:blank"]


def login_args(exe, profile):
    """他登入用：看得到的一般視窗，不開遠端除錯。"""
    return [exe, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "https://www.instagram.com/accounts/login/", "https://www.threads.com/login"]


def _spawn(args, visible):
    """開瀏覽器行程。背景：不搶前景（SW_SHOWNOACTIVATE）；登入：一般視窗。
    優先權用一般：低優先在電腦滿載時幾乎分不到 CPU，頁面會整段沒回應；他玩遊戲時本來就不滑。"""
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        info = subprocess.STARTUPINFO()
        if not visible:
            info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            info.wShowWindow = 4  # SW_SHOWNOACTIVATE
            kwargs["creationflags"] = 0x00000020  # NORMAL_PRIORITY_CLASS
        kwargs["startupinfo"] = info
    return subprocess.Popen(args, **kwargs)  # noqa: S603  # 參數是固定清單


# 讀取回應的計數（只有數字）：resp＝看到幾個動態讀取回應、bad＝其中 HTTP 錯誤、b64＝base64 編碼的、fail＝沒拿到內容的
NET_ZERO = {"resp": 0, "bad": 0, "b64": 0, "fail": 0}


class ReadOnlyBrowser:
    """用 CDP 開一個只讀的分頁。對外只有 open／html／where／scroll／bodies／close。"""

    def __init__(self, exe=None, profile=None, allow=allowed_url, headless=False, on_block=log_block):
        self.exe = exe or browser_path()
        self.profile = Path(profile or profile_dir())
        self.allow = allow
        self.headless = headless
        self.on_block = on_block
        self.proc = None
        self.job = None
        self.http = None
        self.ws = None
        self.session = None
        self.reader = None
        self.next_id = 0
        self.waiting = {}
        self.bodies = []
        self.body_bytes = 0
        self.want_body = {}
        self.net = dict(NET_ZERO)
        self.blocked = []
        self.background = []  # 網頁自己送的背景同步（攔下、不結束）：只記原因字（操作名）
        self.aborted = ""
        self.permit = None  # 她正在按的那一下（Permit、social_pass.Send）；平常沒有，所有寫入都擋
        self.entry = None   # 現在進得去的私人頁面（social_pass.Pass）：他的那串私訊、他的限動、她自己的個人檔案；平常沒有
        self.loaded = asyncio.Event()
        self.tasks = set()

    async def start(self, timeout=90.0):
        """開瀏覽器。中途失敗（逾時、連不上）一定把自己開的那個關掉：留著會占住設定檔，之後每次都開不起來。"""
        try:
            return await self._start(timeout)
        except BaseException:
            await self.close()
            raise

    async def _start(self, timeout):
        import aiohttp  # noqa: PLC0415 - bridge venv 現成的
        if not self.exe:
            raise RuntimeError("no_browser")
        self.profile.mkdir(parents=True, exist_ok=True)
        port_file = self.profile / "DevToolsActivePort"
        try:
            port_file.unlink()
        except OSError:
            pass
        self.proc = _spawn(browser_args(self.exe, self.profile, headless=self.headless), visible=False)
        try:  # 橋接重啟或被強制停時一起關：留著會占住設定檔，之後每次都開不起來
            self.job = winjob.tie(self.proc)
        except Exception as exc:  # noqa: BLE001 - 綁不上照樣滑，只是重啟時可能留下來
            LOG.warning("social browser not tied to the bridge (%s)", type(exc).__name__)
        deadline = time.monotonic() + timeout
        lines = []
        while time.monotonic() < deadline:
            try:
                lines = port_file.read_text(encoding="utf-8").split()
            except OSError:
                lines = []
            if len(lines) >= 2:
                break
            if self.proc.poll() is not None:
                raise RuntimeError("browser exited: profile in use? close the login window")
            await asyncio.sleep(0.2)
        if len(lines) < 2:
            raise RuntimeError("no devtools port")
        self.http = aiohttp.ClientSession(trust_env=False)
        self.ws = await self.http.ws_connect(f"ws://127.0.0.1:{int(lines[0])}{lines[1]}", max_msg_size=0)
        self.reader = asyncio.get_running_loop().create_task(self._read())
        target = await self.call("Target.createTarget", {"url": "about:blank"}, browser=True)
        attached = await self.call("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True},
                                   browser=True)
        self.session = attached["sessionId"]
        if not self.headless:  # 開在畫面外（Chrome 若把視窗拉回畫面內，這裡再推出去一次）
            try:
                win = await self.call("Browser.getWindowForTarget", {"targetId": target["targetId"]}, browser=True)
                await self.call("Browser.setWindowBounds", {"windowId": win["windowId"],
                                                            "bounds": {"left": -32000, "top": -32000}}, browser=True)
            except Exception:  # noqa: BLE001 - 推不出去不影響只讀
                pass
        await self.call("Network.enable", {"maxTotalBufferSize": 64 * 1024 * 1024})
        await self.call("Network.setBypassServiceWorker", {"bypass": True})
        await self.call("Network.setBlockedURLs", {"urls": BLOCKED_URLS})
        await self.call("Fetch.enable", {"patterns": FETCH_PATTERNS})
        await self.call("Page.enable", {})
        return self

    async def call(self, method, params=None, browser=False, timeout=30.0):
        if method not in ALLOWED_METHODS:
            raise PermissionError(f"CDP method not allowed: {method}")
        if method.startswith(HANDS) and (self.permit is None or self.permit.used):
            raise PermissionError("nothing to press right now")
        self.next_id += 1
        msg = {"id": self.next_id, "method": method, "params": params or {}}
        if not browser:
            msg["sessionId"] = self.session
        future = asyncio.get_running_loop().create_future()
        self.waiting[self.next_id] = future
        await self.ws.send_str(json.dumps(msg))
        return await asyncio.wait_for(future, timeout)

    async def _read(self):
        import aiohttp  # noqa: PLC0415
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(msg.data)
                if "id" in data:
                    future = self.waiting.pop(data["id"], None)
                    if future is not None and not future.done():
                        if "error" in data:
                            future.set_exception(RuntimeError(str(data["error"].get("message", ""))[:200]))
                        else:
                            future.set_result(data.get("result") or {})
                    continue
                self._spawn_task(self.on_event(data.get("method"), data.get("params") or {}))
        except Exception as exc:  # noqa: BLE001
            LOG.warning("social cdp reader stopped (%s)", type(exc).__name__)
        finally:
            for future in self.waiting.values():
                if not future.done():
                    future.set_exception(RuntimeError("cdp closed"))

    def _spawn_task(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def on_event(self, method, params):
        try:
            if method == "Fetch.requestPaused":
                await self._paused(params)
            elif method == "Page.loadEventFired":
                self.loaded.set()
            elif method == "Network.responseReceived":
                response = params.get("response") or {}
                if self.permit is not None and self.permit.request and params.get("requestId") == self.permit.request:
                    self.permit.status = int(response.get("status") or 0)
                mine = self.permit is not None and params.get("requestId") == self.permit.request
                if mine or BODY_URL.search(urlsplit(str(response.get("url") or "")).path or ""):
                    self.want_body[params.get("requestId")] = True
                    self.net["resp"] += 1
                    self.net["bad"] += int(response.get("status") or 0) >= 400
            elif method == "Network.loadingFailed":
                self.net["fail"] += bool(self.want_body.pop(params.get("requestId"), False))
            elif method == "Network.loadingFinished":
                rid = params.get("requestId")
                if self.want_body.pop(rid, False) and self.body_bytes < BODY_BUDGET:
                    net = self.net
                    try:
                        body = await self.call("Network.getResponseBody", {"requestId": rid})
                    except Exception:
                        net["fail"] += 1
                        raise
                    if net is not self.net:  # 等的時候已經換頁：上一頁的回應不算到這一頁
                        return
                    text = body.get("body") or ""
                    if body.get("base64Encoded") and text:
                        net["b64"] += 1
                        text = base64.b64decode(text).decode("utf-8", "replace")
                    if self.permit is not None and rid == self.permit.request:
                        self.permit.body = text
                    if text:
                        self.body_bytes += len(text)
                        self.bodies.append(text)
        except Exception as exc:  # noqa: BLE001 - 單一事件出錯不影響整次
            LOG.debug("social cdp event %s failed (%s)", method, type(exc).__name__)

    async def _paused(self, params):
        request = params.get("request") or {}
        rid = params.get("requestId")
        method, url = request.get("method", "GET"), request.get("url", "")
        sent = request.get("postData") or ""
        ok, kind, why = check_request(method, url, sent, request.get("headers") or {})
        if self.permit is not None and self.permit.take(method, url, sent, request.get("headers") or {}):
            ok = True
            if self.permit.used and not self.permit.request:  # 上傳圖片那幾個不是最後送出的那一個
                self.permit.request = str(params.get("networkId") or "")
        elif not ok and self.entry is not None:
            ok = self.entry.take(method, url, sent, request.get("headers") or {})
        if ok:
            await self.call("Fetch.continueRequest", {"requestId": rid})
            return
        await self.call("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"})
        parts = urlsplit(str(url))
        entry = {"method": method, "host": parts.hostname or "", "path": (parts.path or "")[:120], "kind": kind,
                 "why": why, "resource": params.get("resourceType", "")}
        if kind == "background":  # 不送、不結束；同一個名字一次滑動只記一行，免得洗掉真正的攔截紀錄
            first = why not in self.background
            self.background.append(why)
            if first and self.on_block:
                self.on_block(entry)
            return
        self.blocked.append(entry)
        if self.on_block:
            self.on_block(entry)
        if kind == "write" and not self.aborted:
            self.aborted = why

    async def open(self, url, settle=8.0):
        if not self.allow(url) and not (self.entry is not None and self.entry.allows(url)):
            raise PermissionError("url not allowed")
        self.loaded.clear()
        self.bodies, self.want_body, self.net = [], {}, dict(NET_ZERO)  # 上一頁的讀取回應不算到這一頁
        await self.call("Page.navigate", {"url": url})
        try:
            await asyncio.wait_for(self.loaded.wait(), 30)
        except asyncio.TimeoutError:
            pass
        await asyncio.sleep(settle)

    async def run(self, name):
        script = SCRIPTS[name]  # 只能挑固定的
        params = {"expression": script, "returnByValue": True}
        try:
            result = await self.call("Runtime.evaluate", params)
        except asyncio.TimeoutError:  # 電腦很忙時頁面會卡住：同一步再試一次
            result = await self.call("Runtime.evaluate", params)
        return ((result or {}).get("result") or {}).get("value")

    async def html(self):
        return str(await self.run("html") or "")

    async def where(self):
        return str(await self.run("where") or "")

    async def scroll(self):
        return await self.run("scroll")

    async def button(self, words, code="", menu=False, *, like="", links=False):
        """寫著這幾個字（或 like 那個樣子）的按鈕在哪：{"x", "y", "clear", "said"}（clear＝沒有被別的東西蓋住）；沒有回 None。
        again＝照同樣的條件再找一次；被蓋住時多一個 over（蓋住的是什麼，OVER）。"""
        want = json.dumps({"words": list(words), "code": str(code), "menu": bool(menu), "like": like, "links": bool(links)}, ensure_ascii=False)
        got = await self.call("Runtime.evaluate", {"expression": f"{BUTTON}({want})", "returnByValue": True})
        got = ((got or {}).get("result") or {}).get("value")
        return got and {**got, "again": lambda: self.button(words, code, menu, like=like, links=links)}

    async def click(self, spot):
        """按一下。手上沒有還沒用掉的 Permit 就按不下去（call 擋）。"""
        at = {"x": float(spot["x"]), "y": float(spot["y"])}
        await self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **at})
        for kind in ("mousePressed", "mouseReleased"):
            await self.call("Input.dispatchMouseEvent", {"type": kind, "button": "left", "clickCount": 1, **at})

    async def enter(self, entry):
        """進得去哪個私人頁面（social_pass.Pass），None＝都不行。即時連線（edge-chat）一直封鎖：那裡面看不到對象是誰。"""
        self.entry = entry
        direct = entry is not None and entry.kind == "dm"
        await self.call("Network.setBlockedURLs", {"urls": [u for u in BLOCKED_URLS if not (direct and "/direct" in u)]})

    async def _ask(self, script, want):
        got = await self.call("Runtime.evaluate", {"expression": f"{script}({json.dumps(want, ensure_ascii=False)})", "returnByValue": True})
        return ((got or {}).get("result") or {}).get("value")

    async def field(self, words=()):
        """打字的那一格：{"x", "y", "clear", "text"}（again、over 同 button）；沒有回 None。"""
        got = await self._ask(FIELD, {"words": list(words)})
        return got and {**got, "again": lambda: self.field(words)}

    async def said(self, text):
        """對話裡看得到幾則這句話。"""
        return int(await self._ask(SAID, " ".join(str(text).split())) or 0)

    async def type(self, text, *, replace=False):
        """在剛剛點的那一格打字。手上沒有放行就打不了（call 擋）。"""
        if replace:
            key = {"key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65, "modifiers": 2}
            await self.call("Input.dispatchKeyEvent", {"type": "keyDown", "commands": ["selectAll"], **key})
            await self.call("Input.dispatchKeyEvent", {"type": "keyUp", **key})
            if not text:
                key = {"key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8}
                await self.call("Input.dispatchKeyEvent", {"type": "keyDown", **key})
                await self.call("Input.dispatchKeyEvent", {"type": "keyUp", **key})
        if text:
            await self.call("Input.insertText", {"text": text})

    async def attach(self, path, *, dialog=False):
        """把一個檔放進網頁的上傳格（dialog：只找打開的對話框裡的，頁面上別的上傳格不算）。沒有那一格回 False。"""
        got = await self.call("Runtime.evaluate", {"expression": FILE_BOX % ('[role="dialog"]' if dialog else ""), "returnByValue": False})
        box = ((got or {}).get("result") or {}).get("objectId")
        if not box:
            return False
        await self.call("DOM.setFileInputFiles", {"files": [str(path)], "objectId": box})
        return True

    def take_bodies(self):
        bodies, self.bodies = self.bodies, []
        return bodies

    async def close(self):
        try:
            if self.ws is not None and not self.ws.closed:
                await asyncio.wait_for(self.call("Browser.close", {}, browser=True), 5)
        except Exception:  # noqa: BLE001
            pass
        for task in list(self.tasks):
            task.cancel()
        if self.reader is not None:
            self.reader.cancel()
        try:
            if self.ws is not None:
                await self.ws.close()
            if self.http is not None:
                await self.http.close()
        except Exception:  # noqa: BLE001
            pass
        if self.proc is not None:
            for _ in range(50):
                if self.proc.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            if self.proc.poll() is None:  # 只結束自己開的這棵行程樹
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True,  # noqa: S603,S607
                               creationflags=0x08000000 if os.name == "nt" else 0, check=False)


# ---- 一次滑動 -------------------------------------------------------------------------------
async def _pause(rng, span):
    fn = SLEEP or asyncio.sleep
    await fn(rng.uniform(*span))


def _clock():
    return (CLOCK or time.monotonic)()


YIELD = False            # 她自己要滑（social_hand）：排程開到一半的先收起來，已經滑到的照樣留給她
GAVE = "她自己要滑，先讓開"
STEP_TIME = "這一頁時間到"  # 這一頁的時間用完（換下一頁）；「時間到」是整次的時間用完
NO_NEW = "沒有新貼文了"
NO_ANSWER = "這一頁沒回應"  # 頁面卡住：留著已經看到的，換下一頁；連續兩頁都這樣才算出錯


def _at_end(spot):
    """捲動後是不是已經到底。瀏覽器沒回報位置（假的瀏覽器）就當到底，照舊只數次數。"""
    if not isinstance(spot, dict):
        return True
    return not spot.get("moved") or spot.get("y", 0) + spot.get("view", 0) >= spot.get("height", 0) - 80


async def _collect(browser, platform, posts, seen, limit, rng, ends_at, until, result, stats):
    """在目前這頁一直捲到：額度滿、看完了、時間到、玩遊戲旗標出現、攔到互動。回 (狀態, 原因)；額度滿的原因是空字串。
    看完了＝已經到底又連續 IDLE_SCROLLS 次沒有新東西，或連續 IDLE_MAX 次沒有新東西；頁面上多出看過的貼文也算有新東西
    （還在往下載入，後面可能有沒看過的）。result：把停下的規則（stop）和沒拿來停的字樣（ignored）記進去。
    stats：這一頁的診斷數字（見 browse 的 steps），keys 是讀到的貼文代碼（含看過的，只在記憶體）。"""
    idle, spot = 0, None
    fetched, ads, keys = [], set(), stats["keys"]
    while len(posts) < limit:
        if gaming():
            return "gaming", "你開始玩遊戲"
        if browser.aborted:
            return "blocked", browser.aborted
        if YIELD:
            return "ok", GAVE
        if _clock() > ends_at:
            return "ok", "時間到"
        if _clock() > until:
            return "ok", STEP_TIME
        html = await browser.html()
        for body in browser.take_bodies():
            stats["bodies"] += 1
            codes, got = set(), []
            for blob in json_blobs(body):
                got += posts_from_json(blob, platform, ads=codes)
                more = has_more(blob)
                stats["more"] = more if more >= 0 else stats["more"]
            stats["hits"] += bool(got)
            fetched += got
            ads.update(f"{platform}:{c}" for c in codes)
        page = inspect_page(await browser.where(), html, fetched)
        result["ignored"] += [i for i in page["ignored"] if i not in result["ignored"]][:20 - len(result["ignored"])]
        if page["state"] != "ok":
            result["stop"] = {k: page[k] for k in ("rule", "phrase", "where", "posts")}
            if page["state"] == "notice":
                result["notice"] = {"platform": platform, "said": page["said"]}
            return page["state"], page["reason"]
        found = read_posts(html, platform, fetched, ads, stats)
        stats["net"], stats["ads"] = len({post_key(p["url"]) for p in fetched}), len(ads)
        known = len(keys)
        keys.update(post_key(p["url"]) for p in found if p.get("url"))
        added = merge(posts, found, seen, limit)
        idle = 0 if added or len(keys) > known else idle + 1
        if len(posts) >= limit:
            break
        if idle >= (IDLE_SCROLLS if _at_end(spot) else IDLE_MAX):
            return "ok", NO_NEW
        last, spot = spot, await browser.scroll()
        stats["scrolls"] += 1
        if isinstance(spot, dict):
            stats["moved"] += bool(spot.get("moved"))
            stats["inner"] += bool(spot.get("inner"))
            stats["grew"] += isinstance(last, dict) and spot.get("height", 0) > last.get("height", 0)
            stats.update({k: int(spot.get(k) or 0) for k in ("y", "view", "height")})
        await _pause(rng, SCROLL_PAUSE)
    return "ok", ""


async def browse(platforms, max_posts, keywords=(), seen=frozenset(), rng=None, launcher=None):
    """滑一次。max_posts＝{"ig": 幾則, "threads": 幾則}（IG 50、脆 100）；給一個數字就是合計、兩邊各約一半：
    1. IG 首頁（最多 IG 的份）。2. Threads 首頁和搜尋（她自己定的字）平分 Threads 的份。
    3. IG 首頁看完了還不到 IG 的份：看 IG 探索頁補滿。4. 還有剩（某一邊看完了）：回到還有新貼文的頁繼續。
    給兩個數字時各補各的份、不拿去補另一邊：先回脆還有新貼文的頁補滿，再補 IG（首頁、探索頁）。
    探索頁排在 Threads 後面：它是新加的頁，萬一被攔下來整次結束，不會害 Threads 也沒得看。
    首頁的時間用完也一樣去補（以前只有「看完了」才補，整次剩 4 分鐘沒用）：先去探索頁（多半沒看過、很快），剩下的時間再回時間用完的頁。
    時間都用完還不夠：state＝short、reason 寫差多少和為什麼，不記 ok。
    回 {"state", "reason", "posts":[...], "blocked":[...], "counts":{平台: 則數}, "found":{平台: 頁面上讀到幾則（含看過的）},
    "ends":{平台: 首頁怎麼結束}, "background": 背景同步攔了幾次, "background_names": {操作名: 次數}, "stop": 停下的規則（rule／phrase／where／posts）或 None,
    "notice": 跳出來的那段字 {platform, said}（只給她看，不進紀錄）或 None, "ignored": 出現在貼文或側欄、沒拿來停的字樣, "steps": 每一頁的診斷數字}。不碰資料庫。
    steps 每項只有數字和我們自己的字：new 新貼文、found 讀到（含看過的）、json／net／dom 各從內嵌 JSON／讀取回應／畫面讀到幾則、
    ads 廣告、bodies 收到幾個讀取回應、hits 其中有貼文的、more 清單說後面還有沒有（1／0／-1 沒寫）、resp／bad／b64／fail 見 NET_ZERO、
    scrolls 捲幾次、moved 真的有動的、inner 捲的是內框的、grew 頁面變長幾次、y／view／height 最後位置、end 怎麼結束。"""
    rng = rng or random.Random()
    result = {"state": "ok", "reason": "", "posts": [], "blocked": [], "counts": {}, "found": {}, "ends": {},
              "background": 0, "background_names": {}, "stop": None, "ignored": [], "steps": [], "notice": None}
    plan = [p for p in ("ig", "threads") if p in platforms]
    split = isinstance(max_posts, dict)
    if split:
        quota = {p: max(0, int(max_posts.get(p) or 0)) for p in plan}
        plan = [p for p in plan if quota[p]]
        max_posts = sum(quota.values())
    else:
        quota = {"ig": -(-max_posts // 2) if len(plan) == 2 else max_posts}
    if not plan or max_posts <= 0:
        result["reason"] = "沒有勾平台或則數是 0"
        return result
    if gaming():
        result.update(state="gaming", reason="你在玩遊戲")
        return result
    launcher = launcher or LAUNCHER or (lambda: ReadOnlyBrowser().start())
    browser = None
    started = _clock()
    ends_at = started + SESSION_MAX_S
    posts = result["posts"]
    seen = {post_key(u) for u in seen}
    keys = {p: set() for p in plan}

    def page(platform, name, url, word=""):
        return {"platform": platform, "name": name, "url": url, "word": word, "end": None}  # end：None 沒去過、"" 還有得看

    async def visit(p, limit, until):
        """開一頁、收到總數 limit 為止。回要不要繼續下一頁。"""
        platform, before = p["platform"], len(posts)
        stats = {"p": platform, "page": p["name"], "new": 0, "found": 0, "keys": set(), "more": -1, "end": "",
                 **{k: 0 for k in ("json", "net", "dom", "ads", "bodies", "hits", "scrolls", "moved", "inner", "grew",
                                   "y", "view", "height")}}
        try:
            await browser.open(p["url"])
            state, why = await _collect(browser, platform, posts, seen, limit, rng, ends_at, until, result, stats)
        except asyncio.TimeoutError:
            if browser.aborted:
                state, why = "blocked", browser.aborted
            elif result["steps"] and result["steps"][-1]["end"] == NO_ANSWER:
                raise
            else:
                state, why = "ok", NO_ANSWER
        finally:  # 中途出錯也留下這一頁走到哪
            got, read = len(posts) - before, stats.pop("keys")
            stats.update(new=got, found=len(read), **(getattr(browser, "net", None) or {}))
            result["steps"].append(stats)
            keys[platform] |= read
            result["found"][platform] = len(keys[platform])
            for post in posts[before:]:
                post["keyword"] = p["word"]
            result["counts"][platform] = result["counts"].get(platform, 0) + got
            if p["word"]:
                result["counts"]["search"] = result["counts"].get("search", 0) + got
        p["end"] = why if state == "ok" else state
        stats["end"] = p["end"] or "額度滿"
        if p["name"] == "home":
            result["ends"].setdefault(platform, why or state)
        if state != "ok":
            result.update(state=state, reason=why)
            return False
        if why in ("時間到", GAVE):
            result["reason"] = why
            return False
        await _pause(rng, PAGE_PAUSE)
        return True

    async def tour():
        both = len(plan) == 2
        ig = [page("ig", "home", HOMES["ig"]), page("ig", "explore", EXPLORE_URL)] if "ig" in plan else []
        threads = [page("threads", "home", HOMES["threads"])] if "threads" in plan else []
        if threads:
            words = [str(k).strip()[:40] for k in keywords if str(k).strip()][:SEARCH_KEYWORDS]
            threads += [page("threads", "search", SEARCH_URL.format(q=quote(w)), w) for w in words]

        def short(platform):
            """這個平台離自己的份還差幾則；只給合計時是總共還差幾則。"""
            return quota[platform] - result["counts"].get(platform, 0) if split else max_posts - len(posts)
        goal = quota["ig"] if ig else 0  # IG 這次的份
        saved = 0  # IG 首頁看完了、留給探索頁的額度
        if ig:
            if not await visit(ig[0], goal, started + SESSION_MAX_S * (0.4 if both else 0.6)):
                return
            saved = goal - len(posts) if ig[0]["end"] == NO_NEW else 0
        for i, p in enumerate(threads):  # 首頁和搜尋平分 Threads 的份：每一頁最多拿「剩下的 ÷ 剩下的頁數」
            room, left = short("threads") - (0 if split else saved), len(threads) - i
            if room <= 0:
                break
            now = _clock()
            stop_at = started + SESSION_MAX_S * (0.8 if both else 1.0)
            if not await visit(p, len(posts) + -(-room // left), now + max(0.0, stop_at - now) / left):
                return
        if saved and not split and not await visit(ig[1], len(posts) + saved, ends_at):
            return
        # 還有剩：回到上次停在「額度滿」的頁；探索頁要首頁看完了、或首頁的時間用完了才去
        later = threads + ig if split else ig + threads
        for p in later:
            more = short(p["platform"])
            if more <= 0:
                continue
            if p["end"] == "" or (p["end"] is None and (p["name"] != "explore" or ig[0]["end"] in (NO_NEW, STEP_TIME))):
                if not await visit(p, len(posts) + more, ends_at):
                    return
        for p in later:  # 最後才回到「這一頁的時間用完」的頁：它們本來就慢，放前面會把剩下的時間吃光
            if p["end"] == STEP_TIME and short(p["platform"]) > 0 and not await visit(p, len(posts) + short(p["platform"]), ends_at):
                return

    try:
        try:
            browser = await launcher()
        except PermissionError:
            raise
        except Exception as exc:  # noqa: BLE001  # 一則都還沒滑就開不起來：不算當天次數
            result.update(state="no_browser" if str(exc) == "no_browser" else "launch",
                          reason=str(exc)[:80] if isinstance(exc, RuntimeError) else type(exc).__name__)
            return result
        await tour()
        if not posts and any(s["end"] == NO_ANSWER for s in result["steps"]):
            result.update(state="error", reason="TimeoutError")
        elif result["state"] == "ok":  # 一邊整個沒回應、一則都沒滑到：不能當成滑完了
            stuck = {s["p"] for s in result["steps"] if s["end"] == NO_ANSWER}
            missed = [{"ig": "IG", "threads": "脆"}[p] for p in plan if p in stuck and not result["counts"].get(p)]
            if missed:
                result.update(state="partial", reason="、".join(missed) + " 沒回應")
            elif split and _shortfall(result, quota):
                result.update(state="short", reason=_shortfall(result, quota))
    except PermissionError as exc:
        result.update(state="blocked", reason=str(exc)[:80])
    except Exception as exc:  # noqa: BLE001 - 瀏覽器出錯：這次就算了
        result.update(state="no_browser" if str(exc) == "no_browser" else "error",
                      reason=str(exc)[:80] if isinstance(exc, RuntimeError) else type(exc).__name__)
    finally:
        if browser is not None:
            result["blocked"] = list(getattr(browser, "blocked", []))
            held = [str(w).split("：", 1)[-1] for w in getattr(browser, "background", None) or []]
            result["background"] = len(held)
            result["background_names"] = {n: held.count(n) for n in dict.fromkeys(held)}
            try:
                await browser.close()
            except Exception:  # noqa: BLE001
                pass
    for post in result["posts"]:
        post["source"] = SOURCES[post["platform"]]
    return result


def _shortfall(result, quota):
    """哪一邊沒滿、差多少、最後一次停在哪：「IG 36/50（探索頁沒有新貼文了）、脆 84/100（時間到）」；都滿了回空字串。"""
    pages, out = {"home": "首頁", "explore": "探索頁", "search": "搜尋"}, []
    for platform, want in quota.items():
        got = result["counts"].get(platform, 0)
        if got >= want:
            continue
        last = next((s for s in reversed(result["steps"]) if s["p"] == platform), None)
        why = "時間到，還沒去" if last is None else last["end"] if last["end"] in ("時間到", GAVE) else f"{pages[last['page']]}{last['end']}"
        out.append(f"{'IG' if platform == 'ig' else '脆'} {got}/{want}（{why}）")
    return "、".join(out)


# ---- 資料表、排程 ---------------------------------------------------------------------------
def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS social_feed_seen (url TEXT PRIMARY KEY, at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS social_feed_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL,
            at REAL NOT NULL, state TEXT NOT NULL, reason TEXT, ig INTEGER NOT NULL DEFAULT 0,
            threads INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0, notes INTEGER NOT NULL DEFAULT 0);
    """)
    # detail（JSON，只有數字和我們自己的原因字）：每個平台頁面上讀到幾則（含看過的）、首頁怎麼結束、
    # 背景同步攔了幾次、每一頁的診斷數字（steps）。只讀到兩三則時，看這欄才分得出是頁面沒東西還是都看過了。
    # who：sched＝排程的底標、her＝她自己一步一步滑（social_scroll）；舊資料都是排程。ended＝滑完的時間（舊資料沒有就用 at）
    have = {r[1] for r in db.execute("PRAGMA table_info(social_feed_runs)").fetchall()}
    for name, spec in (("detail", "TEXT"), ("who", "TEXT NOT NULL DEFAULT 'sched'"), ("ended", "REAL")):
        if name not in have:
            try:
                db.execute(f"ALTER TABLE social_feed_runs ADD COLUMN {name} {spec}")
            except Exception:  # noqa: BLE001 - 兩個連線同時加欄位：另一個已經加了
                pass


def seen_urls(db, now):
    init(db)
    since = now.timestamp() - SEEN_DAYS * 86400
    return {r[0] for r in db.execute("SELECT url FROM social_feed_seen WHERE at>=?", (since,)).fetchall()}


def record(db, now, result, *, who="sched", ended=None, row=None, look=None):
    """記一次滑動（只有筆數）、清 30 天前的舊資料，回這一列的 id。now＝開始、ended＝滑完；row＝開始時先記的那一列，換成結果。
    看過的網址等她真的看了才記（social_look._finish）；look＝這次她怎麼看的，剛滑完是 {"end": "waiting"}。"""
    init(db)
    ts = now.timestamp()
    counts = result.get("counts") or {}
    with db:
        if row is not None:
            db.execute("DELETE FROM social_feed_runs WHERE id=?", (row,))
        detail = {k: result[k] for k in ("found", "ends", "background", "background_names", "stop", "ignored", "steps") if result.get(k)}
        if look:
            detail["look"] = look
        new = db.execute("INSERT INTO social_feed_runs (day, at, state, reason, ig, threads, blocked, detail, who, ended) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (now.date().isoformat(), ts, result.get("state") or "", (result.get("reason") or "")[:80],
                    int(counts.get("ig", 0)), int(counts.get("threads", 0)), len(result.get("blocked") or []),
                    json.dumps(detail, ensure_ascii=False) if detail else None, who, (ended or now).timestamp())).lastrowid
        old = ts - SEEN_DAYS * 86400
        db.execute("DELETE FROM social_feed_seen WHERE at<?", (old,))
        db.execute("DELETE FROM social_feed_runs WHERE at<?", (old,))
    return new


DONE_STATES = ("ok", "short")  # 滑完了（short＝沒滿）：都算一次、都不是壞掉
# 真的滑到的那幾次。跳出一段字（notice）那次，只要滑到了貼文就算一次滑動；一則都沒有的才算沒滑成
SCROLLED = "(state IN ('ok', 'short', 'blocked', 'partial') OR (state='notice' AND ig+threads>0))"


def went(state, posts):
    """這一次算滑成了嗎。posts＝滑到幾則。"""
    return state in DONE_STATES or (state == "notice" and posts > 0)


LAUNCH_STATES = ("launch", "no_browser")  # 瀏覽器沒開起來，一則都沒滑到
FREE_STATES = (*LAUNCH_STATES, "partial")  # 沒滑到或只滑到一邊：前 LAUNCH_FREE 次不占次數，隔 LAUNCH_RETRY_S 再試
LAUNCH_FREE = 3             # 一天最多幾次開不起來不算次數；再多就照算，當天總次數才有上限
LAUNCH_RETRY_S = 20 * 60    # 開不起來（或設定檔有人在用），至少隔這麼久再試
GAP_S = 40 * 60             # 排程兩次滑動至少隔這麼久，從上一次滑完算
# 排程離她自己滑完至少隔這麼久。只管排程：她自己什麼時候滑、滑多久都不限
OWN_GAP_S = 20 * 60
NOT_COUNTED = ("gaming", "busy", "waiting")  # 沒有開瀏覽器，不算一次


def runs_today(db, now):
    """今天排程用掉幾次底標：她自己滑的、遊戲中和設定檔有人在用沒滑的不算，瀏覽器開不起來的前 LAUNCH_FREE 次不算。"""
    init(db)
    rows = dict(db.execute("SELECT state, count(*) FROM social_feed_runs WHERE day=? AND who='sched' GROUP BY state",
                           (now.date().isoformat(),)).fetchall())
    for state in NOT_COUNTED:
        rows.pop(state, None)
    return sum(rows.values()) - min(LAUNCH_FREE, sum(rows.get(s, 0) for s in FREE_STATES))


def scrolled_today(db, now):
    """今天真的滑到的次數 {"sched": 排程, "her": 她自己}。"""
    init(db)
    got = dict(db.execute(f"SELECT who, count(*) FROM social_feed_runs WHERE day=? AND {SCROLLED} GROUP BY who",
                          (now.date().isoformat(),)).fetchall())
    return {"sched": got.get("sched", 0), "her": got.get("her", 0)}


CUT_REASON = "滑到一半程式重開"


def close_cut(db, now):
    """滑到一半程式重開的那一列沒有人收尾，會一直停在 running：超過一次最長的時間就記成 cut、寫原因。回收了幾列。"""
    if _RUNNING:
        return 0
    init(db)
    with db:
        return db.execute("UPDATE social_feed_runs SET state='cut', reason=?, ended=at+? WHERE state='running' AND at<?",
                          (CUT_REASON, SESSION_MAX_S, now.timestamp() - SESSION_MAX_S - 300)).rowcount


def _recent(db, naive):
    """最近一天的滑動 [(day, 開始, 滑完, state, who)]，遊戲中沒滑的不列。還在滑（或滑到一半程式重開）的不知道何時滑完，
    當作滑滿 SESSION_MAX_S。"""
    init(db)
    out = []
    for day, at, ended, state, who in db.execute(
            "SELECT day, at, ended, state, who FROM social_feed_runs WHERE at>=? AND state<>'gaming' ORDER BY at, id",
            (naive.timestamp() - 86400,)).fetchall():
        end = float(at) + SESSION_MAX_S if state == "running" else float(ended or at)
        out.append((day, datetime.datetime.fromtimestamp(float(at)), datetime.datetime.fromtimestamp(end), state, who))
    return out


def pace(db, cfg, now):
    """排程（kick）現在該不該滑。一天 runs 個分散時段，一個時段最多滑一次；錯過的時段不補（開關剛打開、關機很久以後
    只滑一次），離上一次排程滑完至少 GAP_S、離她自己滑完至少 OWN_GAP_S；開不起來的前 LAUNCH_FREE 次和設定檔有人在用的
    不占時段，隔 LAUNCH_RETRY_S 再試，之後跟一般的一樣一個時段一次（所以一天最多開 runs＋LAUNCH_FREE 次）。
    回 {"ok", "done": 今天用掉幾次, "next": 現在不行時最早幾點（datetime 或 None）}。"""
    naive = now.replace(tzinfo=None)
    today = naive.date().isoformat()
    done = runs_today(db, naive)
    last, free, waits = datetime.datetime.min, LAUNCH_FREE, []
    for day, start, end, state, who in _recent(db, naive):
        if who == "her":
            waits.append(end + datetime.timedelta(seconds=OWN_GAP_S))
        elif state == "busy" or (state in FREE_STATES and (free > 0 or day != today)):
            waits.append(end + datetime.timedelta(seconds=LAUNCH_RETRY_S))
            free -= state != "busy" and day == today
        else:
            last = start
            waits.append(end + datetime.timedelta(seconds=GAP_S))
    times = sorted(t for t in slots(naive.date(), cfg["runs"], cfg["start"], cfg["end"]) if t > last)
    ready = max([times[0], *waits]) if times and done < int(cfg["runs"]) else None
    if ready and ready.date() != naive.date():  # 今天來不及了
        ready = None
    ok = ready is not None and ready <= naive
    return {"ok": ok, "done": done, "next": None if ok else ready}


def slots(day, runs, start, end):
    """一天的滑動時間（datetime 清單）：start～end 平均分，每格加 ±20 分鐘的固定亂數（同一天每次算都一樣）。"""
    if runs <= 0 or end <= start:
        return []
    rng = random.Random(f"social-{day.isoformat()}")
    span = (end - start) * 60
    out = []
    for i in range(runs):
        minute = start * 60 + span * (i + 0.5) / runs + rng.uniform(-20, 20)
        minute = min(max(minute, start * 60), end * 60 - 1)
        out.append(datetime.datetime.combine(day, datetime.time(0)) + datetime.timedelta(minutes=minute))
    return out


def settings(db, owner):
    import line_ownlife  # noqa: PLC0415 - 設定都在「她自己的生活」那張卡
    get = line_ownlife.get
    return {"on": line_ownlife.is_on(db, owner, "src_social_login"),
            "platforms": tuple(p for p in ("ig", "threads") if line_ownlife.is_on(db, owner, f"login_{p}")),
            "search": line_ownlife.is_on(db, owner, "login_search"),
            "runs": int(get(db, owner, "login_runs")), "posts": {p: int(get(db, owner, f"login_{p}_posts")) for p in ("ig", "threads")},
            "start": int(get(db, owner, "login_start")), "end": int(get(db, owner, "login_end"))}


def due(db, owner, now):
    """現在該不該滑一次。"""
    cfg = settings(db, owner)
    if not cfg["on"] or not cfg["platforms"] or cfg["runs"] <= 0:
        return False
    return pace(db, cfg, now)["ok"]


def stop_source(db, owner, state, reason, stop=None):
    """遇到登入、checkpoint、驗證、受限：關掉來源、寫狀態，通知他。不重試。
    stop＝哪條規則、哪個固定片語、在哪裡、頁面幾則貼文（狀態檔＋閘門事件都記，事後分得出真停還是誤停）。"""
    import guard_events  # noqa: PLC0415
    import line_inner  # noqa: PLC0415
    import line_ownlife  # noqa: PLC0415
    line_inner.set_setting(db, owner, line_ownlife.PREFIX + "src_social_login", "off")
    write_status(state=state, reason=reason, label=STATE_LABELS.get(state, state), need_owner=True,
                 alert="", stop=stop, stopped_at=time.time())
    stop = stop or {}
    guard_events.note("SOCIAL_STOP", stop.get("rule") or state, "block", where=stop.get("where", ""))
    LOG.warning("social feed stopped: %s (%s) rule=%s where=%s posts=%s", state, reason, stop.get("rule"),
                stop.get("where"), stop.get("posts"))


# 通報：「攔到互動」當成偶發的話，連著好幾次都被同一個請求擋、整天沒滑也沒人知道。
STALL_RUNS = 3   # 連續幾次沒滑成（blocked／error／launch／no_browser）就通報
EMPTY_RUNS = 4   # 有勾的平台最近幾次都滑成了、合計卻不到這個數（平均每次不到 1 則）就通報
QUIET_STATES = ("gaming", "busy", "running", "waiting")  # 這幾種不是壞掉，不算進連續次數


def stall_alert(db, platforms):
    """看最近幾次滑動：連續 STALL_RUNS 次沒滑成，或某平台最近 EMPTY_RUNS 次合計不到 EMPTY_RUNS 則，
    回通報文字；沒事回 ""。"""
    init(db)
    rows = db.execute("SELECT state, reason, ig, threads FROM social_feed_runs WHERE who='sched' AND state NOT IN (?, ?, ?, ?) "
                      "ORDER BY id DESC LIMIT ?", (*QUIET_STATES, max(STALL_RUNS, EMPTY_RUNS))).fetchall()
    head = rows[:STALL_RUNS]
    if len(head) == STALL_RUNS and not any(went(r[0], r[2] + r[3]) for r in head):
        reasons = {r[1] or r[0] for r in head}
        why = reasons.pop() if len(reasons) == 1 else "原因不同"
        return f"連續 {STALL_RUNS} 次沒滑成（{why}），要看一下"[:160]
    head = rows[:EMPTY_RUNS]
    if len(head) == EMPTY_RUNS and all(went(r[0], r[2] + r[3]) for r in head):
        for key, name, col in (("ig", "IG", 2), ("threads", "Threads", 3)):
            total = sum(int(r[col] or 0) for r in head)
            if key in platforms and total < EMPTY_RUNS:
                return f"{name} 最近 {EMPTY_RUNS} 次只讀到 {total} 則，要看一下"
    return ""


_TASK = None
_RUNNING = False  # 這個程式正在滑（不分誰叫的）：排程那輪先不動


def note_interactions(db, result, now=None):
    """SOCIAL_INTERACT 的目的：追蹤的帳號只看，不按讚、不留言、不追蹤。check_request 攔到的
    「互動」（kind=write）每次滑動記一筆規則名＋類型（guard_events＋她的被擋紀錄），事後查得到、她醒來也知道。
    看貼文、看留言、私人頁只攔不讀（kind=private）、網頁背景同步（background）都不算互動，不記這條。"""
    writes = [b for b in (result.get("blocked") or []) if b.get("kind") == "write"]
    if not writes:
        return 0
    import guard_events  # noqa: PLC0415
    import xl_idle  # noqa: PLC0415
    guard_events.note("SOCIAL_INTERACT", "social", "block", where="social_feed", count=len(writes))
    stamp = now.timestamp() if hasattr(now, "timestamp") else now
    xl_idle.log_block(db, "SOCIAL_INTERACT", "social", topic=f"滑社群時擋下 {len(writes)} 個互動請求",
                      now=stamp or None)
    return len(writes)


async def run_once(db, webui, owner, now, *, who="sched"):
    """滑一次 → 記紀錄 → 畫面留給她自己看（social_look）。who＝sched（排程）或 her（她自己）。回 browse() 的結果。"""
    global _RUNNING
    if social_look.unread(db, now):  # 上次滑的還開著：先讓她看，不蓋掉
        return {"state": "waiting", "reason": "上次滑的還沒看", "posts": [], "blocked": [], "counts": {}}
    if not take_lock("browse"):
        result = {"state": "busy", "reason": "設定檔正在用", "posts": [], "blocked": [], "counts": {}}
        record(db, now, result, who=who)
        return result
    _RUNNING = True
    try:
        return await _scroll(db, owner, now, who)
    finally:
        _RUNNING = False


async def _scroll(db, owner, now, who):
    cfg = settings(db, owner)
    began = time.monotonic()
    try:
        init(db)
        with db:  # 先記一列：一次要 8～20 分鐘，滑到一半程式重開時，下一次才知道剛剛在滑，不會馬上又滑一次
            row = db.execute("INSERT INTO social_feed_runs (day, at, state, who) VALUES (?, ?, 'running', ?)",
                             (now.date().isoformat(), now.timestamp(), who)).lastrowid
        # 搜什麼由她定（look_note 的 search_next）；她沒說就不搜
        keywords = social_look.search_words(db) if cfg["search"] and "threads" in cfg["platforms"] else []
        result = await browse(cfg["platforms"], cfg["posts"], keywords, seen_urls(db, now))
    finally:
        drop_lock()
    ended = now + datetime.timedelta(seconds=time.monotonic() - began)
    note_interactions(db, result, now)
    if any(step.get("page") == "search" for step in result.get("steps") or []):  # 搜過的拿掉
        social_look.set_search(db, keywords[SEARCH_KEYWORDS:])
    run_id = record(db, now, result, who=who, ended=ended, row=row, look={"end": "waiting"} if result["posts"] else None)
    notice = result.pop("notice", None)
    if result["posts"] or notice:
        cut = {"ok": "", "short": "", "partial": result["reason"], "notice": ""}.get(result["state"], result["state"])
        try:
            why = "" if social_look.open_screen(db, run_id, result["posts"], ended, cut=cut, notice=notice) else "SCREEN_EMPTY"
        except Exception as exc:  # noqa: BLE001 - 畫面存不起來也要把這一次記完，不然永遠停在 waiting
            why = f"SCREEN_NOT_SAVED:{type(exc).__name__}"
        if why:
            social_look.open_failed(db, run_id, why)
    report_status(db, owner, cfg, result)
    for post in result["posts"]:  # 別人的貼文文字不留
        post["text"] = ""
    return result


def report_status(db, owner, cfg, result):
    """寫 status.json（/health 和設定頁看這個）。登入頁之類：關來源、要他處理。之後滑成功又正常就自動清掉。"""
    state = result["state"]
    if state in STOP_STATES:
        stop_source(db, owner, state, result["reason"], result.get("stop"))
        return
    if state == "notice":
        import guard_events  # noqa: PLC0415
        stop = result.get("stop") or {}
        guard_events.note("SOCIAL_NOTICE", stop.get("rule") or state, "log", where=stop.get("where", ""))
        write_status(state=state, reason=result["reason"], label=STATE_LABELS[state], need_owner=False, alert="", stop=stop,
                     stopped_at=time.time(), last_posts=len(result["posts"]))
        return
    alert = "" if state in QUIET_STATES else stall_alert(db, cfg.get("platforms") or ())
    if alert:
        LOG.warning("social feed stalled: %s", alert)
    fields = {"state": state, "reason": result["reason"], "label": alert or STATE_LABELS.get(state, ""),
              "need_owner": bool(alert), "alert": alert, "stop": None, "stopped_at": None}
    if state in (*DONE_STATES, "blocked", "partial"):
        fields["last_posts"] = len(result["posts"])
    write_status(**fields)


def held():
    """上次滑到一半跳出一段字、她還沒決定要不要再去：回那個固定字樣；沒有就空字串。她再去滑一次就換成那一次的結果。"""
    status = read_status()
    return str((status.get("stop") or {}).get("phrase") or "") if status.get("state") == "notice" else ""


def leave(db, owner, why=""):
    """她看了那段字，決定先不要再去：關掉來源，請他看（和程式自己停下來同一套）。回有沒有做成。"""
    status = read_status()
    if status.get("state") != "notice":
        return False
    stop_source(db, owner, "restricted", f"{HER}看了畫面，決定先停" + (f"：{why}" if why else ""), status.get("stop"))
    return True


def can_look(db, webui, owner, now):
    """今天的生活額度還有沒有：用完了她不會醒來看，滑了也是白滑。"""
    import line_ownlife  # noqa: PLC0415
    import ob_brain  # noqa: PLC0415
    import xl_idle  # noqa: PLC0415
    target = getattr(webui, "context", None) or db
    cap = line_ownlife.life_cap(db, owner, target, now)[0]
    return xl_idle.spend_check(db, target, owner, ob_brain.model(), cap, now)[0]


def kick(sched, now):
    """排程每輪叫一次：該滑就開背景工作（同時只跑一個）。"""
    global _TASK
    if not ENABLED or _RUNNING or (_TASK is not None and not _TASK.done()):
        return None
    owner = sched.care.owner()
    db = sched.db
    if not owner or db is None or sched.webui is None:
        return None
    import social_hand  # noqa: PLC0415
    if social_hand.busy():  # 她自己正在滑：排程讓開
        return None
    close_cut(db, now)
    import line_deliver  # noqa: PLC0415
    import line_ownlife  # noqa: PLC0415
    if line_deliver.standby_on(owner) or not line_ownlife.is_on(db, owner, "on") or gaming():
        return None
    import xl_idle  # noqa: PLC0415
    if xl_idle.asleep(db, owner, now):  # 她在睡：滑了也沒人看
        return None
    if held() or not due(db, owner, now) or social_look.waiting(db, now) or not can_look(db, sched.webui, owner, now):
        return None
    webui = sched.webui

    async def job():
        try:
            await run_once(db, webui, owner, now)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 不能拖垮橋接
            LOG.warning("social feed run failed (%s)", type(exc).__name__)
    _TASK = asyncio.get_running_loop().create_task(job())
    return "browse"


def stop():
    global _TASK
    if _TASK is not None and not _TASK.done():
        _TASK.cancel()
    _TASK = None


STOP_ALERT_S = 24 * 3600


def stopped_alert(status, on, now=None):
    """停機（登入／驗證／受限）超過 24 小時、來源還關著：回通報文字；沒事回 ""。舊狀態檔沒有 stopped_at 就用 at。"""
    waits = status.get("state") == "notice"  # 等她決定：來源還開著，但固定的也沒去
    if not waits and (on or status.get("state") not in STOP_STATES or not status.get("need_owner")):
        return ""
    since = status.get("stopped_at")
    try:
        since = float(since) if since else time.mktime(time.strptime(str(status.get("at")), "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError, OverflowError):
        return ""
    passed = (time.time() if now is None else float(now)) - since
    if passed < STOP_ALERT_S:
        return ""
    stop = status.get("stop") or {}
    why = (f"規則 {stop.get('rule')}「{stop.get('phrase')}」，位置 {stop.get('where')}，當時頁面 {stop.get('posts')} 則貼文"
           if stop else status.get("reason") or "沒有記到是哪條規則")
    return f"社群停了 {int(passed // 3600)} 小時（{STATE_LABELS.get(status['state'])}；{why}），要看一下"[:240]


def health(db=None, owner=None, now=None):
    """給 /health：開關、狀態、要不要他處理、上次滑的時間和筆數。從沒登入過又沒開時回 None（欄位不出現）。"""
    status = read_status()
    on = False
    if db is not None and owner:
        try:
            on = settings(db, owner)["on"]
        except Exception:  # noqa: BLE001
            on = False
    if not on and not status:
        return None
    state = status.get("state") or "never"
    out = {"on": on, "state": state, "need_owner": bool(status.get("need_owner")), "at": status.get("at", ""),
           "last_posts": status.get("last_posts", 0)}
    alert = status.get("alert") or stopped_alert(status, on, now)
    if alert:
        out["alert"] = alert
    if status.get("stop"):
        out["stop"] = status["stop"]
    return out


def panel_state(db, owner, now=None):
    status = read_status()
    state = status.get("state") or "never"
    on = bool(db is not None and owner and settings(db, owner)["on"])
    out = {"state": state, "label": status.get("alert") or stopped_alert(status, on, now) or STATE_LABELS.get(state, state),
           "reason": status.get("reason", ""), "at": status.get("at", ""), "need_owner": bool(status.get("need_owner")), "runs": [], "mine": []}
    if db is not None:
        import social_scroll  # noqa: PLC0415
        import social_self  # noqa: PLC0415
        out["own"] = social_self.panel(db, owner)
        out["mine"] = social_scroll.panel(db, now.timestamp() if hasattr(now, "timestamp") else now or time.time())
        init(db)
        rows = db.execute("SELECT at, state, reason, ig, threads, blocked, notes, who FROM social_feed_runs "
                          "ORDER BY id DESC LIMIT 6").fetchall()
        out["runs"] = [{"at": time.strftime("%m-%d %H:%M", time.localtime(r[0])),
                        "state": STATE_LABELS.get(r[1], r[1]), "reason": r[2] or "", "ig": r[3], "threads": r[4],
                        "blocked": r[5], "notes": r[6], "who": r[7]} for r in rows]
    return out


def login():
    """他登入：打開看得到的視窗（專用設定檔），他自己登入 IG，再到 Threads 分頁用 IG 帳號登入，關掉視窗就結束。"""
    exe = browser_path()
    if not exe:
        print("找不到 Chrome 或 Edge。")
        return 2
    if not take_lock("login"):
        print(f"{HER}正在背景滑動，等幾分鐘再跑一次。")
        return 3
    try:
        profile_dir().mkdir(parents=True, exist_ok=True)
        print("瀏覽器開好了：")
        print(f"  1. 第一個分頁登入{HER}專用的 IG 帳號（帳號、密碼、驗證碼都你自己來）。")
        print(say("  2. 第二個分頁（Threads）登入她的 Threads 帳號；IG 和 Threads 是不同帳號時，不要按「使用 Instagram 帳號繼續」，改用 Threads 帳號自己登入。"))
        print("  3. 兩邊都看得到首頁動態後，關掉整個瀏覽器視窗就好。")
        proc = _spawn(login_args(exe, profile_dir()), visible=True)
        proc.wait()
    finally:
        drop_lock()
    write_status(state="login_done", reason="", label=STATE_LABELS["login_done"], need_owner=False, alert="", stop=None,
                 stopped_at=None)
    print("好了。要不要開始滑，在設定頁打開「來源：登入滑 IG／Threads」。")
    return 0


async def _probe(posts, platforms, headless):
    async def launcher():
        return await ReadOnlyBrowser(headless=headless).start()
    if not take_lock("probe"):
        print("設定檔正在用。")
        return 3
    try:
        result = await browse(platforms, posts, launcher=launcher)
    finally:
        drop_lock()
    items = result["posts"]
    print(json.dumps({
        "state": result["state"], "reason": result["reason"], "counts": result["counts"],
        "with_author": sum(1 for p in items if p.get("author")), "with_text": sum(1 for p in items if p.get("text")),
        "with_time": sum(1 for p in items if p.get("time")), "with_image": sum(1 for p in items if p.get("has_image")),
        "blocked": [{k: b[k] for k in ("method", "host", "path", "kind", "why")} for b in result["blocked"]],
        "background": result.get("background", 0), "background_names": result.get("background_names", {}),
        "found": result.get("found", {}), "ends": result.get("ends", {}),
        "steps": result.get("steps", []),
    }, ensure_ascii=False, indent=1))
    return 0 if result["state"] == "ok" else 1


def main(argv=None):
    import argparse  # noqa: PLC0415
    parser = argparse.ArgumentParser(description=f"{HER}專用帳號滑 IG／Threads（只讀）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="登入（看得到的視窗，帳號密碼自己打）")
    probe = sub.add_parser("probe", help="實測一次，只印筆數（不印內容、不寫資料庫）")
    probe.add_argument("--posts", type=int, default=5)
    probe.add_argument("--platform", choices=("ig", "threads", "both"), default="both")
    probe.add_argument("--headless", action="store_true")
    sub.add_parser("status", help="看狀態")
    args = parser.parse_args(argv)
    if args.cmd == "login":
        return login()
    if args.cmd == "status":
        print(json.dumps(read_status(), ensure_ascii=False, indent=1))
        return 0
    platforms = ("ig", "threads") if args.platform == "both" else (args.platform,)
    return asyncio.run(_probe(max(1, min(args.posts, 50)), platforms, args.headless))


if __name__ == "__main__":
    sys.exit(main())

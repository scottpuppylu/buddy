"""她在 IG／脆進得去哪些私人頁面、送得出哪一個寫入。平常兩個都沒有，social_feed.check_request 全擋。

- Pass：讀的時候用。kind="dm" 只開收件匣、訊息要求的清單和他那幾串；"story" 只開他的限動；"edit" 只開她自己的個人檔案設定頁；"fans" 只看她自己的追蹤者。
  他那一串的「已讀」、他的限動的「看過」也放行：對象編號只能是那一串、那個人。
- Send：她剛決定的那一個寫入。私訊比對編號（那一串或他本人），內容要和她寫的一字不差；最後送出的那一個用過就收回。
- Look：只為了把畫面點開（選單、下一步），什麼寫入都不放行。

目的（硬擋）：不會傳錯人、不會發出不是她寫的東西。只比對編號和她寫的那段字，不看字的意思，也不看顯示名稱。
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

import social_feed

_SEEN = frozenset(("mark", "seen", "read", "thread", "message", "item"))
_UPLOAD = re.compile(r"^/rupload_ig(?:photo|video)/", re.I)
_FINAL = {  # 最後送出的那一個請求（REST）
    ("ig", "message"): r"/api/v1/direct_v2/threads/broadcast/(?:text|link)/?",
    ("ig", "post_own"): r"/api/v1/media/configure(?:_sidecar)?/?",
    ("ig", "story"): r"/api/v1/(?:media|web/create)/configure_to_story/?",
    ("ig", "bio"): r"/api/v1/web/accounts/edit/?",
    ("ig", "avatar"): r"/api/v1/web/accounts/web_change_profile_picture/?",
    ("threads", "post_own"): r"/api/v1/media/configure_text_(?:only_post|post_app_feed)/?"}
_NAMED = {  # 走 graphql 時，操作名裡的動作字：一定要有的、最多只能有的
    "message": ({"send"}, {"send", "message", "reply", "create"}),
    "post_own": ({"create"}, {"create", "message", "tag"}),
    "bio": ({"edit"}, {"edit", "update", "set"}), "avatar": ({"upload"}, {"edit", "update", "upload", "set"})}


def flat(text):
    return " ".join(str(text or "").split())


def _host(platform, url):
    parts = urlsplit(str(url))
    host = parts.hostname or ""
    ok = parts.scheme == "https" and any(host == h or host.endswith("." + h) for h in social_feed.HOSTS[platform])
    return parts.path or "/" if ok else ""


def _form(body):
    """表單的每一格；值是 JSON 的就拆開。"""
    out = {}
    try:
        got = parse_qs(str(body or ""), keep_blank_values=True)
    except ValueError:
        return out
    for key, values in got.items():
        value = values[0]
        if value[:1] in "[{":
            try:
                value = json.loads(value)
            except ValueError:
                pass
        out[key] = value
    return out


def _walk(value, key=""):
    """每一個 (欄位名, 值)；清單裡的值算那個欄位的。"""
    if isinstance(value, dict):
        for name, inner in value.items():
            yield from _walk(inner, str(name))
    elif isinstance(value, list):
        for inner in value:
            yield from _walk(inner, key)
    else:
        yield key, value


def aimed_at(value):
    """這個請求講的是哪幾個人、哪幾串：欄位名帶 thread、recipient、user、owner 的編號（訊息自己的流水號不算）。"""
    out = set()
    for key, one in _walk(value):
        name = re.sub(r"[^a-z]", "", key.lower())
        if (any(w in name for w in ("thread", "recipient", "user", "owner")) and "threading" not in name
                and isinstance(one, (str, int)) and str(one).isascii() and str(one).isdigit()):
            out.add(str(one))
    return out


def _acts(headers, body):
    """graphql 的操作名拆成字；不是剛好一個名字、或夾帶別的 mutation 文字就回空的。"""
    names = set(social_feed._all_names(headers, body))  # noqa: SLF001
    if len(names) != 1 or social_feed._GQL_MUTATION.search(str(body or "")[:4000]):  # noqa: SLF001
        return [], ""
    name = names.pop()
    return [w.lower() for w in social_feed._NAME_WORDS.findall(name)], name  # noqa: SLF001


class Pass:
    """現在進得去的那一種私人頁面。ids：那一串的編號、他的編號；name：他的帳號名（只用來組網址，看到的人對不對另外用編號比）。"""

    def __init__(self, platform, kind, ids=(), name=""):
        self.platform, self.kind, self.ids, self.name = platform, kind, {str(i) for i in ids if i}, str(name).lower()

    def allows(self, url):
        path = _host(self.platform, url)
        if self.kind == "dm":
            found = re.fullmatch(r"/direct/t/(\d+)/?", path)
            return path.rstrip("/") in ("/direct/inbox", "/direct/requests") or bool(found and found.group(1) in self.ids)
        if self.kind == "story":
            found = re.fullmatch(r"/stories/([A-Za-z0-9._]{1,30})/(?:\d+/?)?", path)
            return bool(self.name and found and found.group(1).lower() == self.name)
        if self.kind == "fans":
            return bool(self.name) and path.rstrip("/").lower() == f"/{self.name}/followers"
        return self.kind == "edit" and path.rstrip("/") == "/accounts/edit"

    def take(self, method, url, body="", headers=None):
        path = _host(self.platform, url)
        if not path:
            return False
        if str(method).upper() in social_feed.READ_METHODS:
            if self.kind == "dm":
                found = re.match(r"/api/v1/direct_v2/threads/(\d+)/?$", path)
                return self.allows(url) or bool(re.match(r"/api/v1/direct_v2/(?:inbox|pending_inbox|web|get_presence|threads/get)", path)
                                                or found and found.group(1) in self.ids)
            if self.kind == "story":
                asked = set(parse_qs(urlsplit(str(url)).query).get("reel_ids") or [])
                return self.allows(url) or (path.startswith("/api/v1/feed/reels_media") and bool(asked) and asked <= self.ids)
            return False
        return str(method).upper() == "POST" and self._seen(path, body, headers)

    def _seen(self, path, body, headers):
        """他那一串的已讀、他的限動的看過。"""
        if self.kind == "dm":
            found = re.match(r"/api/v1/direct_v2/threads/(\d+)/items/[\w-]+/seen/?$", path)
            if found:
                return found.group(1) in self.ids
        elif self.kind != "story":
            return False
        form = _form(body)
        if self.kind == "story" and re.match(r"/api/v1/stories/reel/seen/?$", path):
            who = aimed_at(form)
            return bool(who) and who <= self.ids
        if not social_feed.GRAPHQL_PATH.search(path):
            return False
        words, _name = _acts(headers, body)
        acts = {w for w in words if w in social_feed._ACTION_WORDS}  # noqa: SLF001
        who = aimed_at(form.get("variables"))
        return "mutation" in words and bool(acts & {"seen"} or {"mark", "read"} <= set(words)) and acts <= _SEEN and bool(who) and who <= self.ids


class Look:
    """點開選單、按下一步用的：手動得了，寫入一個都不放。"""
    used, request, status, body = False, "", None, None

    def take(self, *_args, **_more):
        return False


class Send:
    """她剛決定的那一個寫入。ids：只能是這些對象（私訊：那一串、他本人）；me：她自己的編號，出現了不算傳錯；text：她寫的字。"""

    def __init__(self, platform, step, ids=(), text="", me=""):
        self.platform, self.step, self.text = platform, step, flat(text)
        self.me = {str(i) for i in ([me] if isinstance(me, str) else me) if i}
        self.ids = {str(i) for i in ids if i}
        self.used, self.request, self.status, self.body = False, "", None, None

    def take(self, method, url, body="", headers=None):
        if self.used or str(method).upper() != "POST":
            return False
        path = _host(self.platform, url)
        if not path:
            return False
        if self.step in ("story", "post_own", "avatar") and _UPLOAD.match(path):
            return True  # 先傳圖，還沒發出去
        form = _form(body)
        final = _FINAL.get((self.platform, self.step))
        if final and re.fullmatch(final, path):
            self.used = self._right(form)
        elif social_feed.GRAPHQL_PATH.search(path) and self.step in _NAMED:
            words, _name = _acts(headers, body)
            must, most = _NAMED[self.step]
            acts = {w for w in words if w in social_feed._ACTION_WORDS or w in must}  # noqa: SLF001
            self.used = "mutation" in words and bool(acts & must) and acts <= most and self._right(form.get("variables"))
        return self.used

    def _right(self, said):
        """對象和內容都對得上。大頭貼、限動的圖在上傳那一步，這裡沒有字可以比。"""
        if self.step == "message":
            who = aimed_at(said) - self.me
            if not who or not who <= self.ids:
                return False
        if self.step in ("avatar", "story") and not self.text:
            return True
        if self.step == "bio":
            return any(key.lower() == "biography" and flat(one) == self.text for key, one in _walk(said))
        return any(isinstance(one, str) and flat(one) == self.text for _key, one in _walk(said))

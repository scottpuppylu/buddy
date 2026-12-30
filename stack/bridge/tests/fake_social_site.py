"""假的 IG 和脆：給真的 Chrome（headless）和真的模型演練用。不連網：瀏覽器的每個請求都由這裡回。

頁面照真頁面的樣子放：貼文在內嵌 JSON、往下捲才載入下一批、讚和收藏是有 aria-label 的圖示、按了網頁自己送 graphql。
真頁面的字和操作名是照公開看得到的樣子寫的，沒有用真帳號對過。
"""
from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, unquote, urlsplit

import social_feed as SF

ME = "luo_test"
HOST = {"ig": "https://www.instagram.com", "threads": "https://www.threads.com"}
BATCH = 6
WORDS = {"like": ("讚", "收回讚"), "save": ("儲存", "移除"), "follow": ("追蹤", "追蹤中")}
OPS = {("ig", "like"): "usePolarisLikeMediaLikeMutation", ("ig", "unlike"): "usePolarisLikeMediaUnlikeMutation",
       ("ig", "save"): "usePolarisSaveMediaSaveMutation", ("ig", "unsave"): "usePolarisSaveMediaUnsaveMutation",
       ("ig", "follow"): "usePolarisFollowMutation", ("ig", "unfollow"): "usePolarisUnfollowMutation",
       ("threads", "like"): "useBarcelonaLikeMutationLikeMutation", ("threads", "unlike"): "useBarcelonaLikeMutationUnlikeMutation",
       ("threads", "save"): "useBarcelonaSaveMutationSaveMutation", ("threads", "unsave"): "useBarcelonaSaveMutationUnsaveMutation",
       ("threads", "follow"): "useBarcelonaFollowMutationFollowMutation", ("threads", "unfollow"): "useBarcelonaFollowMutationUnfollowMutation"}

SCRIPT = """
let busy = false, next = %(next)s;
window.addEventListener('scroll', async () => {
  if (busy || next === null || innerHeight + scrollY < document.documentElement.scrollHeight - 300) return;
  busy = true;
  const got = await (await fetch('/graphql/query', {method: 'POST', headers: {'content-type': 'application/x-www-form-urlencoded'},
    body: 'fb_api_req_friendly_name=FeedPaginationQuery&variables=' + encodeURIComponent(JSON.stringify({after: next, where: location.pathname + location.search}))})).json();
  for (const html of got.html) document.querySelector('main').insertAdjacentHTML('beforeend', html);
  next = got.next; busy = false;
}, {passive: true});
document.addEventListener('click', async (event) => {
  const spot = event.target.closest('[data-do]');
  if (!spot) return;
  if (spot.dataset.do === 'menu') { document.getElementById(spot.dataset.menu).hidden = false; return; }
  const undo = spot.dataset.on === '1', step = (undo ? 'un' : '') + spot.dataset.do;
  if (undo && spot.dataset.do === 'follow' && !spot.dataset.sure) { document.getElementById('sure').hidden = false; return; }
  await fetch('/graphql/query', {method: 'POST', headers: {'content-type': 'application/x-www-form-urlencoded'},
    body: 'fb_api_req_friendly_name=' + spot.dataset[undo ? 'unop' : 'op'] + '&variables=' + encodeURIComponent(spot.dataset.vars)});
  spot.dataset.on = undo ? '0' : '1';
  const label = spot.querySelector('svg');
  if (label) label.setAttribute('aria-label', undo ? spot.dataset.word : spot.dataset.done); else spot.textContent = undo ? spot.dataset.word : spot.dataset.done;
});
"""


class Site:
    """兩個平台的假資料和帳號狀態。posts：{"ig": [...], "threads": [...]}，每則 {author, text, images, comments}。"""

    def __init__(self, posts, *, private=True):
        self.private, self.writes, self.opened = {"ig": private, "threads": private}, [], []
        self.posts, self.done, self.fault = {}, set(), ""  # fault：notice／login／silent（按了不回應）
        self.wrong = False  # True＝網頁按下去送的是別人的編號
        for platform, rows in posts.items():
            self.posts[platform] = [{**p, "code": f"{'IG' if platform == 'ig' else 'TH'}post{i:04d}", "pk": str(7000 + i + (500 if platform == "threads" else 0)),
                                     "time": 1798400000 - i * 600} for i, p in enumerate(rows)]
        names = sorted({p["author"] for rows in self.posts.values() for p in rows} | {c[0] for rows in self.posts.values() for p in rows for c in p.get("comments", ())})
        self.ids = {name: str(9000 + i) for i, name in enumerate(names)}

    # --- 資料 ---
    def media(self, platform, p):
        node = {"code": p["code"], "pk": p["pk"], "id": f"{p['pk']}_{self.ids[p['author']]}", "taken_at": p["time"],
                "user": {"username": p["author"], "pk": self.ids[p["author"]]}, "caption": {"text": p["text"], "created_at": p["time"], "user": {"username": p["author"]}},
                "media_type": 2 if p.get("video") else 1,
                "image_versions2": {"candidates": [{"url": u} for u in p.get("images", ())[:1]]}}
        if len(p.get("images", ())) > 1:
            node["carousel_media"] = [{"image_versions2": {"candidates": [{"url": u}]}} for u in p["images"]]
        if platform == "threads":
            node["text_post_app_info"] = {"text_fragments": {"fragments": [{"plaintext": p["text"]}]}}
        return node

    def me(self, platform):
        return {"username": ME, "pk": "8888", "is_private": self.private["ig"],
                **({"text_post_app_is_private": self.private["threads"]} if platform == "threads" else {})}

    def rows(self, platform, path, query):
        """這一頁有哪些貼文（全部）。"""
        rows = self.posts[platform]
        word = (query.get("q") or [""])[0]
        if path.startswith("/explore/tags/") or word:
            word = word or path.split("/")[3]
            return [p for p in rows if any(w in p["text"] for w in word.lstrip("#").split())]
        name = path.strip("/").lstrip("@")
        return [p for p in rows if p["author"] == name] if name in self.ids else rows if path in ("/", "/explore/") else []

    # --- 畫面 ---
    def button(self, platform, step, p, user=""):
        on = (platform, step, p["pk"] if p else user) in self.done
        target = p["pk"] if p else self.ids[user]
        target = "1" if self.wrong else target
        names = ({"media_id": target} if platform == "ig" else {"mediaID": f"{target}_1"}) if p else {"target_user_id" if platform == "ig" else "userID": target}
        word, done = WORDS[step]
        attrs = (f'data-do="{step}" data-on="{int(on)}" data-op="{OPS[platform, step]}" data-unop="{OPS[platform, "un" + step]}" '
                 f"data-word='{word}' data-done='{done}' data-vars='{json.dumps(names)}'")
        now = done if on else word
        inside = f'<svg aria-label="{now}" height="24" width="24"><rect width="24" height="24"/></svg>' if p and not (platform == "threads" and step == "save") else now
        return f'<div role="button" tabindex="0" {attrs} style="display:inline-block;min-width:30px;min-height:30px">{inside}</div>'

    def card(self, platform, p):
        link = f"/p/{p['code']}/" if platform == "ig" else f"/@{p['author']}/post/{p['code']}"
        who = f"/{p['author']}/" if platform == "ig" else f"/@{p['author']}"
        tag, attrs = ("article", "") if platform == "ig" else ("div", 'data-pressable-container="true"')
        text = p["text"].replace("&", "&amp;").replace("<", "&lt;")
        if platform == "ig":
            save = self.button(platform, "save", p)
        else:
            save = (f'<div role="button" data-do="menu" data-menu="m{p["code"]}" style="display:inline-block"><svg aria-label="更多" height="20" width="20"><rect width="20" height="20"/></svg></div>'
                    f'<div role="menu" id="m{p["code"]}" hidden>{self.button(platform, "save", p)}</div>')
        return (f'<{tag} {attrs} style="min-height:420px;display:block"><a href="{who}">{p["author"]}</a> <a href="{link}"><time datetime="2026-12-28T05:00:00.000Z">1天</time></a>'
                f"<p>{text}</p>{self.button(platform, 'like', p)}{save}</{tag}>")

    def page(self, platform, path, query):
        if self.fault == "login":
            return "<html><body><form><input name='username'><input type='password' name='password'></form></body></html>"
        if self.fault == "notice":
            return "<html><body><h2>請稍後再試</h2><p>我們限制了某些活動</p></body></html>"
        one = next((p for p in self.posts[platform] if p["code"] in path.split("/")), None)
        rows, more, head = self.rows(platform, path, query), [], ""
        blob = {"viewer": {"user": self.me(platform)}}
        if one:
            blob["items"] = [self.media(platform, one)]
            rows = [one]
            if platform == "ig":
                more = [{"node": {"pk": str(i), "text": text, "created_at": 1798400000, "user": {"username": who, "pk": self.ids[who]}}}
                        for i, (who, text) in enumerate(one.get("comments", ()))]
            else:
                more = [{"node": {"thread_items": [{"post": self.media(platform, {"code": f"{one['code']}r{i}", "pk": f"{one['pk']}{i}", "author": who, "text": text, "time": 1798400000})}]}}
                        for i, (who, text) in enumerate(one.get("comments", ()))]
            blob["comments"] = {"edges": more}
        else:
            name = path.strip("/").lstrip("@")
            if name in self.ids or name == ME:
                user = self.me(platform) if name == ME else {"username": name, "pk": self.ids[name], "is_private": False, "text_post_app_is_private": False}
                blob["user"] = user
                head = "" if name == ME else self.button(platform, "follow", None, name)
                head += "<div role='dialog' id='sure' hidden><div role='button' data-do='follow' data-on='1' data-sure='1' data-unop='{}' data-vars='{}'>取消追蹤</div></div>".format(
                    OPS[platform, "unfollow"], json.dumps({"target_user_id": self.ids.get(name, "")}))
            blob["feed"] = {"edges": [{"node": self.media(platform, p)} for p in rows[:BATCH]]}
        cards = "".join(self.card(platform, p) for p in rows[:BATCH])
        nav = f'<a href="/{"" if platform == "ig" else "@"}{ME}{"/" if platform == "ig" else ""}"><span>個人檔案</span></a>'
        after = "null" if one or len(rows) <= BATCH else str(BATCH)
        return (f"<!doctype html><html><head><meta charset='utf-8'></head><body><nav>{nav}</nav><main>{head}{cards}</main>"
                f'<script type="application/json">{json.dumps(blob, ensure_ascii=False)}</script><script>{SCRIPT % {"next": after}}</script></body></html>')

    # --- 請求 ---
    def answer(self, method, url, body):
        """(狀態碼, 型態, 內容)。"""
        parts = urlsplit(url)
        platform, path = "ig" if "instagram" in parts.netloc else "threads", unquote(parts.path)
        if method == "GET":
            if parts.path == "/favicon.ico":
                return 404, "text/plain", ""
            self.opened.append(parts.path + (f"?{parts.query}" if parts.query else ""))
            return 200, "text/html; charset=utf-8", self.page(platform, path, parse_qs(parts.query))
        form = parse_qs(body or "")
        name, args = (form.get("fb_api_req_friendly_name") or [""])[0], json.loads((form.get("variables") or ["{}"])[0])
        if name.endswith("Query"):
            where = urlsplit(args["where"])
            rows, start = self.rows(platform, unquote(where.path), parse_qs(where.query)), args["after"]
            got = rows[start:start + BATCH]
            after = start + BATCH if len(rows) > start + BATCH else None
            return 200, "application/json", json.dumps({"data": {"feed": {"edges": [{"node": self.media(platform, p)} for p in got]}},
                                                        "html": [self.card(platform, p) for p in got], "next": after}, ensure_ascii=False)
        self.writes.append((platform, name, args))
        step = next(s for (on, s), op in OPS.items() if op == name)
        target = str(next(iter(args.values()))).split("_")[0]
        key = (platform, step.removeprefix("un"), target if "follow" not in step else next(n for n, i in self.ids.items() if i == target))
        (self.done.discard if step.startswith("un") else self.done.add)(key)
        return 200, "application/json", '{"data": {"ok": true}, "status": "ok"}'


class Browser(SF.ReadOnlyBrowser):
    """真的 Chrome（headless、暫存設定檔），放行的請求由 Site 回，一個都不出去。"""

    def __init__(self, site, profile):
        super().__init__(profile=profile, headless=True, on_block=None)
        self.site, self.held = site, {}

    async def _paused(self, params):
        self.held[params["requestId"]] = params["request"]
        await super()._paused(params)

    async def call(self, method, params=None, browser=False, timeout=30.0):
        if method != "Fetch.continueRequest":
            return await super().call(method, params, browser, timeout)
        request = self.held.pop(params["requestId"])
        if request["method"] == "POST" and self.site.fault == "silent" and "Mutation" in request.get("postData", ""):
            return {}
        if not request["url"].startswith(("https://www.instagram.com/", "https://www.threads.com/")):
            return await super().call("Fetch.failRequest", {"requestId": params["requestId"], "errorReason": "BlockedByClient"})
        code, kind, body = self.site.answer(request["method"], request["url"], request.get("postData"))
        return await super().call("Fetch.fulfillRequest", {
            "requestId": params["requestId"], "responseCode": code, "responseHeaders": [{"name": "content-type", "value": kind}],
            "body": base64.b64encode(body.encode()).decode()})

"""假的 IG 私人頁面：私訊、限動、發文、個人檔案、追蹤者。接在 fake_social_site.Site 上，不連網。

照真的頁面長相寫：左邊選單「貼文」是 href="#" 的連結、按了直接開「建立新貼文」對話框，
沒有發限動；粉絲人數的連結也是 #；自介那一格沒有名字，只有標題和會變的 id；收件匣的清單在 threads_by_folder；她是誰寫在 data、不在 viewer；
限動頁先問「查看限時動態」，內容已經在頁面上；脆的寫字格「文字欄位空白…」點開對話框才打得了字，「發佈」有兩個。
沒看過、還是照公開看得到的樣子寫的：一串私訊裡面、放圖以後那幾頁、每個送出的操作名。
同一批題目有兩種跑法：PlainPrivate（不開瀏覽器，請求一樣經過 check_request、Permit、Pass、Send）和真的 Chrome（fake_social_site.Browser）。
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit

import social_feed as SF
from fake_social_site import ME, Site

HIM, HIS_NAME, CAT, MINE = "4242", "pal_his", "9000", "8888"
HIS_2, HIS_NAME_2 = "4343", "pal_two"  # 設定裡填的另一個帳號
HOST = "https://www.instagram.com"
FORM = {"content-type": "application/x-www-form-urlencoded"}

CHAT = """
const box = document.getElementById('box'), send = document.getElementById('send'), log = document.getElementById('log');
const post = (name, vars) => fetch('/graphql/query', {method: 'POST', headers: {'content-type': 'application/x-www-form-urlencoded'},
  body: 'fb_api_req_friendly_name=' + name + '&variables=' + encodeURIComponent(JSON.stringify(vars))});
post('IGDirectMarkThreadSeenMutation', {thread_id: T.id}).catch(() => 0);
box.addEventListener('input', () => { send.hidden = !box.innerText.trim(); });
send.addEventListener('click', async () => {
  const text = box.innerText.trim();
  box.innerText = ''; send.hidden = true;
  const got = await post('IGDirectTextSendMutation', {thread_id: T.to, recipient_users: [T.user], text, offline_threading_id: '77' + Date.now()}).catch(() => null);
  if (!got || !got.ok || T.hide) return;
  const row = document.createElement('div'); row.setAttribute('role', 'row');
  const say = document.createElement('div'); say.dir = 'auto'; say.textContent = text; row.append(say); log.append(row);
});
"""
MAKE = """
const byId = (x) => document.getElementById(x);
const show = (...ids) => { for (const x of document.querySelectorAll('.step')) x.hidden = !ids.includes(x.id); };
byId('new').addEventListener('click', (e) => { e.preventDefault(); window.kind = 'post'; byId('make').hidden = false; show('pick', 'kinds'); });
for (const x of document.querySelectorAll('[data-kind]')) x.addEventListener('click', () => { window.kind = x.dataset.kind; show('pick'); });
let nexts = 0;
byId('file').addEventListener('change', async () => {
  await fetch('/rupload_igphoto/fb_uploader_1', {method: 'POST', body: byId('file').files[0]});
  if (window.kind === 'story') show('share'); else show('next');
});
byId('nextb').addEventListener('click', () => { nexts += 1; if (nexts === 2) show('cap', 'share'); });
byId('shareb').addEventListener('click', () => {
  const story = window.kind === 'story';
  fetch(story ? '/api/v1/web/create/configure_to_story/' : '/api/v1/media/configure/', {method: 'POST',
    headers: {'content-type': 'application/x-www-form-urlencoded'}, body: 'upload_id=1&caption=' + encodeURIComponent(byId('caption').innerText.trim())});
});
"""
EDIT = """
document.getElementById('save').addEventListener('click', () => fetch('/api/v1/web/accounts/edit/', {method: 'POST',
  headers: {'content-type': 'application/x-www-form-urlencoded'}, body: 'username=%s&first_name=x&biography=' + encodeURIComponent(document.querySelector('textarea').value)}));
document.getElementById('pic').addEventListener('change', () => {
  const form = new FormData(); form.append('profile_pic', document.getElementById('pic').files[0]);
  fetch('/api/v1/web/accounts/web_change_profile_picture/', {method: 'POST', body: form}); });
"""
THREADS = """
const byId = (x) => document.getElementById(x), box = byId('tbox');
for (const x of document.querySelectorAll('[data-write]')) x.addEventListener('click', () => { byId('make').hidden = false; });
byId('tpost').addEventListener('click', () => fetch('/api/v1/media/configure_text_only_post/', {method: 'POST',
  headers: {'content-type': 'application/x-www-form-urlencoded'}, body: 'caption=' + encodeURIComponent(box.innerText.trim())}));
"""
FANS = """
document.getElementById('fans').addEventListener('click', async (e) => { e.preventDefault();
  await (await fetch('/api/v1/friendships/8888/followers/?count=12')).json(); });
"""


FBID = "17000"  # 私訊用的編號＝這個加上帳號編號


def said(number, who, text, at=None, **more):
    return {"item_id": str(number), "user_id": who, "timestamp": int((at or time.time() - 60) * 1e6), "item_type": "text", "text": text, **more}


class PrivateSite(Site):
    """threads：{編號: {"users": [(編號, 名字)], "items": [...], "group": 是不是群組}}。"""

    def __init__(self, *, private=True, shape="rest"):
        super().__init__({"ig": [], "threads": []}, private=private)
        self.shape, self.sent, self.seen, self.gets = shape, [], [], []
        self.threads = {"600": {"users": [(HIM, HIS_NAME)], "items": []}, "601": {"users": [(CAT, "igcat")], "items": [said(1, CAT, "別人的私訊")]},
                        "602": {"users": [(HIM, HIS_NAME), (CAT, "igcat")], "items": [said(2, HIM, "群組裡的話")], "group": True}}
        self.fans, self.fans_count, self.stories, self.bio, self.pictures = [(HIM, HIS_NAME)], None, [], "舊的自介", 0
        self.names = {HIS_NAME: HIM, "igcat": CAT, ME: MINE, HIS_NAME_2: HIS_2}
        self.requests = set()     # 還在「訊息要求」裡的那幾串
        self.box_silent = False   # 收件匣開了，清單沒有來
        self.aim = ""        # 網頁送出時換成別串（擋不擋得下）
        self.quiet = False   # 送了但畫面上看不到
        self.no_answer = False
        self.story_entry = False   # 真的電腦網頁沒有發限動的入口
        self.fans_threads = 0

    # --- 資料 ---
    def thread(self, number):
        one = self.threads[number]
        users = [{"pk": i, "username": n} for i, n in one["users"]]
        if self.shape == "slide":
            users = [{"id": u["pk"], "username": u["username"], "interop_messaging_user_fbid": FBID + u["pk"]} for u in users]
            edges = []
            for i in one["items"]:
                few = {"id": i["item_id"], "sender_fbid": FBID + i["user_id"], "timestamp_ms": str(i["timestamp"] // 1000),
                       "content": {"__typename": "SlideMessageText", "text_body": i.get("text", "")}}
                edges += [{"node": {**few, "message_id": i["item_id"], "sender": {"id": FBID + i["user_id"], "igid": i["user_id"], "name": "某人"}, "reactions": []}},
                          {"node": few}]
            return {"thread_key": number, "id": f"34{number}", "is_group": bool(one.get("group")), "users": users, "slide_messages": {"edges": edges}}
        return {"thread_id": number, "is_group": bool(one.get("group")), "users": users, "items": list(reversed(one["items"]))}

    def blob(self, path):
        me = {"username": ME, "id": MINE, "is_private": self.private["ig"]}
        out = {"viewerDefinition": {"data": me}, "nav": {"user": {"username": ME, "id": MINE, **({"interop_messaging_user_fbid": FBID + MINE} if self.shape == "slide" else {})}}}
        if path in ("/direct/inbox/", "/direct/requests/") and not self.box_silent:
            rows = [self.thread(n) for n in self.threads if (n in self.requests) == (path == "/direct/requests/")]
            for row in rows:  # 收件匣只看得到最後一則
                if "items" in row:
                    row["items"] = row["items"][:1]
                else:
                    row["slide_messages"]["edges"] = row["slide_messages"]["edges"][-1:]  # 收件匣那頁只有寫得少的那一個
            out["get_slide_mailbox_for_iris_subscription"] = {"threads_by_folder": {"edges": [{"node": row} for row in rows], "page_info": {"has_next_page": False}}}
        elif path.startswith("/direct/t/"):
            number = path.split("/")[3]
            out["thread"] = self.thread(number) if number in self.threads else None
        elif path.startswith("/stories/"):
            name = path.split("/")[2]
            out["reels_media"] = [{"id": self.names.get(name, ""), "user": {"pk": self.names.get(name, ""), "username": name}, "items": self.stories}]
        else:
            name = path.strip("/")
            if name in self.names:
                out["user"] = {"username": name, "pk": self.names[name], "is_private": self.private["ig"] if name == ME else True,
                               "profile_pic_url_hd": "https://scontent.cdninstagram.com/old.jpg",
                               "follower_count": len(self.fans) if self.fans_count is None else self.fans_count} if name == ME else {
                                   "username": name, "pk": self.names[name], "is_private": True}
        return out

    def page(self, platform, path, query):
        if not self.fault and platform == "threads" and path in ("/", f"/@{ME}"):
            return self.threads_page(path)
        if self.fault or platform != "ig":
            return super().page(platform, path, query)
        blob, nav = self.blob(path), f'<nav><a href="/{ME}/"><span>個人檔案</span></a></nav>'
        body, script = "", ""
        if path.startswith("/direct/t/") and path.split("/")[3] in self.requests:  # 還沒接受：看得到，沒有打字的地方
            body = '<div role="button" style="height:30px">封鎖</div><div role="button" style="height:30px">刪除</div><div role="button" style="height:30px">接受</div>'
        elif path.startswith("/direct/t/") and blob.get("thread"):
            number = path.split("/")[3]
            rows = "".join(f'<div role="row"><div dir="auto">{i.get("text", "")}</div></div>' for i in self.threads[number]["items"])
            body = (f'<div id="log">{rows}</div><div id="box" contenteditable="true" role="textbox" aria-label="訊息" style="min-height:30px;width:300px;border:1px solid"></div>'
                    '<div role="button" id="send" hidden style="width:60px;height:30px">傳送</div>')
            script = f"const T = {json.dumps({'id': number, 'to': self.aim or number, 'user': self.threads[number]['users'][0][0], 'hide': self.quiet})};" + CHAT
        elif path == "/accounts/edit/":
            body = ('<div><div><span>網站</span></div><input type="text" aria-label="網站" placeholder="網站"></div>'  # 自介那一格沒有名字，只有會變的 id
                    f'<div><div><span>個人簡介</span></div><div><textarea id="_r_e_" style="width:300px;height:80px">{self.bio}</textarea><div>12 / 150</div></div></div>'
                    '<div role="button" id="save" style="width:60px;height:30px">提交</div>'
                    '<div role="button" style="width:90px;height:30px">變更相片</div><input type="file" id="pic" accept="image/*" style="display:none">')
            script = EDIT % ME
        elif path.startswith("/stories/"):
            body = '<div role="button" id="see" style="width:126px;height:44px">查看限時動態</div>'
            script = ("document.getElementById('see').onclick = (e) => { e.target.remove(); fetch('/graphql/query', {method: 'POST', headers: {'content-type': 'application/x-www-form-urlencoded'}, body: "
                      f"'fb_api_req_friendly_name=PolarisStoriesV3SeenMutation&variables=' + encodeURIComponent(JSON.stringify({{reelMediaOwnerId: '{self.names[path.split('/')[2]]}'}}))}}).catch(() => 0); }};")
        elif path == f"/{ME}/":
            shown = len(self.fans) if self.fans_count is None else self.fans_count
            body, script = f'<a id="fans" href="#" role="link"><span>{shown}</span>位粉絲</a> <a href="#" role="link">7追蹤中</a>', FANS
        elif path == "/":
            kinds = '<div role="button" data-kind="story" style="height:30px">限時動態</div>' if self.story_entry else ""
            icon = '<svg aria-label="貼文" width="24" height="24"><title>貼文</title><rect width="24" height="24"/></svg>'
            body = (f'<a role="link" href="#" id="new" style="display:block;width:48px;height:56px">{icon}<span>貼文</span></a>'
                    '<div role="button" aria-label="igcat的限時動態，未查看" style="width:90px;height:102px">igcat</div>'
                    f'<div role="dialog" id="make" hidden><h1>建立新貼文</h1><div class="step" id="kinds" hidden>{kinds}</div>'
                    '<div class="step" id="pick" hidden><button>從電腦選擇</button><input type="file" id="file" accept="image/jpeg,image/png" style="display:none"></div><div class="step" id="next" hidden><div role="button" id="nextb" style="width:60px;height:30px">下一步</div></div>'
                    '<div class="step" id="cap" hidden><div id="caption" contenteditable="true" aria-label="撰寫說明文字……" style="min-height:40px;width:300px"></div></div>'
                    '<div class="step" id="share" hidden><div role="button" id="shareb" style="width:60px;height:30px">分享</div></div></div>')
            script = MAKE
        return (f"<!doctype html><html><head><meta charset='utf-8'></head><body>{nav}<main>{body}</main>"
                f'<script type="application/json">{json.dumps(blob, ensure_ascii=False)}</script><script>{script}</script></body></html>')

    def threads_page(self, path):
        """脆：首頁和她自己的頁面。寫字的地方點了才開對話框；背後那一個「發佈」一直在。"""
        shown = f'<div role="button" style="width:90px;height:20px"><span title="{self.fans_threads}">{self.fans_threads}</span>位粉絲</div>' if path != "/" else ""
        blob = {"viewer": {"id": MINE, "username": ME}}
        if path != "/":
            blob["user"] = {"username": ME, "id": MINE, "pk": MINE, "text_post_app_is_private": self.private["threads"], "follower_count": self.fans_threads}
        body = (f'{shown}<div role="button" data-write="1" aria-label="文字欄位空白。請輸入內容以撰寫新貼文。" style="width:475px;height:36px">有什麼新鮮事？</div>'
                '<div role="button" style="width:62px;height:36px">發佈</div>'
                '<div role="button" data-write="1" aria-label="新串文" style="width:40px;height:40px"></div>'
                '<div role="dialog" id="make" hidden style="position:fixed;inset:0;background:#fff"><div role="textbox" contenteditable="true" id="tbox" '
                'aria-label="文字欄位空白。請輸入內容以撰寫新貼文。" aria-placeholder="有什麼新鮮事？" style="width:522px;height:45px"></div>'
                '<input type="file" style="display:none"><div role="button" id="tpost" style="width:62px;height:36px">發佈</div></div>')
        return (f"<!doctype html><html><head><meta charset='utf-8'></head><body><nav><a href=\"/@{ME}\"><span>個人檔案</span></a></nav><main>{body}</main>"
                f'<script type="application/json">{json.dumps(blob, ensure_ascii=False)}</script><script>{THREADS}</script></body></html>')

    # --- 請求 ---
    def answer(self, method, url, body):
        path = unquote(urlsplit(url).path)
        if method == "GET":
            self.gets.append(path)
            if path.endswith("/followers/") and path.startswith("/api/"):
                return 200, "application/json", json.dumps({"users": [{"pk": i, "username": n} for i, n in self.fans], "status": "ok"})
            return super().answer(method, url, body)
        form = {k: v[0] for k, v in parse_qs(body or "", keep_blank_values=True).items()}
        name, args = form.get("fb_api_req_friendly_name", ""), json.loads(form.get("variables") or "{}")
        if self.no_answer and "Seen" not in name:
            return 0, "", ""
        if "Seen" in name:
            self.seen.append(args)
        elif name == "IGDirectTextSendMutation":
            self.sent.append((args["thread_id"], args["text"]))
            self.threads.setdefault(args["thread_id"], {"users": [], "items": []})["items"].append(said(9000 + len(self.sent), MINE, args["text"], time.time()))
        elif "rupload" in path:
            self.pictures += 1
        elif path.endswith("/accounts/edit/"):
            self.bio = form["biography"]
        elif "configure" in path or "profile_picture" in path:
            self.sent.append((path, form.get("caption", "")))
            return 200, "application/json", json.dumps({"media": {"pk": "77", "code": "NEWCODE1"}, "status": "ok"})
        return 200, "application/json", '{"status": "ok"}'


class PlainPrivate:
    """不開瀏覽器。畫面上的動作用幾行 Python 演，每個請求照 ReadOnlyBrowser._paused 那一關走。"""

    def __init__(self, site):
        self.site, self.permit, self.entry, self.blocked, self.bodies, self.body_bytes = site, None, None, [], [], 0
        self.url, self.html_now, self.text, self.step, self.kind, self.focus, self.shown = "about:blank", "", "", "", "", "", []

    async def enter(self, entry):
        self.entry = entry

    def ask(self, method, path, body=""):
        url = (HOST if "instagram" in self.url else "https://www.threads.com") + path
        ok, kind, why = SF.check_request(method, url, body, {})
        if self.permit is not None and self.permit.take(method, url, body, {}):
            ok = True
            if self.permit.used:
                self.permit.request = "1"
        elif not ok and self.entry is not None:
            ok = self.entry.take(method, url, body, {})
        if not ok:
            self.blocked.append({"kind": kind, "why": why})
            return None
        code, _kind, got = self.site.answer(method, url, body)
        if not code:
            return None
        if self.permit is not None and self.permit.used and self.permit.status is None:
            self.permit.status, self.permit.body = code, got
        return got

    def gql(self, name, **args):
        return self.ask("POST", "/graphql/query", f"fb_api_req_friendly_name={name}&variables={quote(json.dumps(args))}")

    async def open(self, url, settle=0):
        if not SF.allowed_url(url) and not (self.entry is not None and self.entry.allows(url)):
            raise PermissionError("url not allowed")
        self.url, self.text, self.step, self.bodies, self.focus, self.shown = url, "", "", [], "", []
        self.html_now = "" if url == "about:blank" else self.site.answer("GET", url, "")[2]
        path = urlsplit(url).path
        if path.startswith("/direct/t/"):
            self.gql("IGDirectMarkThreadSeenMutation", thread_id=path.split("/")[3])
            self.shown = [i.get("text", "") for i in self.site.threads.get(path.split("/")[3], {"items": []})["items"]]
        elif path.startswith("/stories/"):
            self.step = "ask"
        elif path == "/accounts/edit/":
            self.text = self.site.bio

    async def html(self):
        return self.html_now

    async def where(self):
        return self.url

    async def scroll(self):
        return {"moved": 0}

    def take_bodies(self):
        out, self.bodies = self.bodies, []
        return out

    def path(self):
        return urlsplit(self.url).path

    async def button(self, words, code="", menu=False, *, like="", links=False):
        if like:
            many = self.site.fans_threads if self.path().startswith("/@") else len(self.site.fans) if self.site.fans_count is None else self.site.fans_count
            shown = f"{many}位粉絲"
            return {"x": 1, "y": 1, "clear": True, "does": "fans", "said": shown} if self.path() in (f"/{ME}/", f"/@{ME}") and re.search(like, shown) else None
        here = ["發佈"] if self.step == "write" else ["新串文", "發佈"] if "threads" in self.url else \
            {"": ["貼文"] if links else [], "pick": ["限時動態"] if self.site.story_entry else [], "next": ["下一步"], "cap": ["分享"], "share": ["分享"]}.get(self.step, []) \
            if self.path() == "/" else ["查看限時動態"] if self.step == "ask" else ["接受"] if self.asking() else ["傳送"] if self.path().startswith("/direct/t/") and self.text else ["提交", "變更相片"] if self.path() == "/accounts/edit/" else []
        got = next((w for w in here if w in words), None)
        return got and {"x": 1, "y": 1, "clear": True, "does": got, "said": got}

    def asking(self):
        return self.path().startswith("/direct/t/") and self.path().split("/")[3] in self.site.requests

    async def field(self, words=()):
        if self.asking():
            return None
        name = "訊息" if self.path().startswith("/direct/t/") else "個人簡介" if self.path() == "/accounts/edit/" else "撰寫說明文字……" if self.step == "cap" else "文字欄位空白。請輸入內容以撰寫新貼文。" if self.step == "write" else ""
        if not name or words and not any(name.startswith(w) for w in words):
            return None
        return {"x": 1, "y": 1, "clear": True, "text": self.text, "does": "focus"}

    async def said(self, text):
        return self.shown.count(text)

    def hands(self):
        if self.permit is None or self.permit.used:
            raise PermissionError("nothing to press right now")

    async def type(self, text, *, replace=False):
        self.hands()
        self.text = text if replace else self.text + text

    async def attach(self, path, *, dialog=False):
        self.hands()
        if self.path() == "/accounts/edit/":
            self.ask("POST", "/api/v1/web/accounts/web_change_profile_picture/", "")
        elif self.step == "pick":
            self.ask("POST", "/rupload_igphoto/fb_uploader_1", "")
            self.step = "share" if self.kind == "限時動態" else "next"
            self.kind += "·"
        else:
            return False
        return True

    async def click(self, spot):
        self.hands()
        does = spot["does"]
        if does == "fans":
            self.bodies.append(self.ask("GET", "/api/v1/friendships/8888/followers/"))
        elif does == "查看限時動態":
            self.step = ""
            self.gql("PolarisStoriesV3SeenMutation", reelMediaOwnerId=self.site.names[self.path().split("/")[2]])
        elif does == "新串文":
            self.step = "write"
        elif does == "發佈":
            self.ask("POST", "/api/v1/media/configure_text_only_post/", f"caption={quote(self.text)}")
        elif does in ("貼文", "限時動態"):
            self.kind, self.step = does, "pick"
        elif does == "下一步":
            self.kind += "·"
            self.step = "cap" if self.kind.count("·") >= 3 else "next"
        elif does == "分享":
            path = "/api/v1/web/create/configure_to_story/" if self.step == "share" else "/api/v1/media/configure/"
            self.ask("POST", path, f"upload_id=1&caption={quote(self.text)}")
        elif does == "提交":
            self.ask("POST", "/api/v1/web/accounts/edit/", f"username={ME}&biography={quote(self.text)}")
        elif does == "傳送":
            number, text = self.path().split("/")[3], self.text
            self.text = ""
            got = self.gql("IGDirectTextSendMutation", thread_id=self.site.aim or number, recipient_users=[self.site.threads[number]["users"][0][0]],
                           text=text, offline_threading_id="7712345")
            if got and not self.site.quiet:
                self.shown.append(text)

    async def close(self):
        self.closed = True

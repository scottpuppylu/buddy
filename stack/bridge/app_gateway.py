"""夥伴 App 的門口。獨立一個 ASGI app、獨立的埠，只有 /app/v1/*，其他一律 404。

抄誰：
- 等訊息和補收：Matrix `/sync`（since／next_batch／limited／timeout 的語意，
  https://spec.matrix.org/latest/client-server-api/#syncing ）。不用 SSE：Cloudflare 臨時通道不支援。
- 加密、配對：app_crypto（JWE、DSH Go 的配對連結）。QR：segno（BSD-3，https://github.com/heuer/segno ）。
- HTTP：bridge 已經在用的 Starlette＋uvicorn。

兩個 app，兩個埠，都只聽 127.0.0.1：
- public_app（PORT）：臨時通道只接這個。
- local_app（LOCAL_PORT）：配對頁。通道進來的連線來源也是 127.0.0.1，光看來源分不出來，所以放在通道碰不到的埠。
"""
import asyncio
import base64
import contextlib
import hashlib
import html
import logging
import re
import secrets
import socket
import time
import uuid
from pathlib import Path

import segno
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import ClientDisconnect
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

import app_crypto
import guard_events
from her_name import HER_HTML

LOG = logging.getLogger("xl_app")
HOST, PORT, LOCAL_PORT = "127.0.0.1", 15954, 15955
PREFIX = "/app/v1/"
BODY_MAX = 1_000_000
MORE = ("action", "react", "view_get", "blob_get", "touch", "facts", "blob_begin", "blob_put", "blob_end", "phone_answer")
CAN_MAX = 50              # 手機一次最多說幾種「我會處理」
WAIT_MAX = 25
TICK = 0.25
APK_SECONDS = 600
NUMBER_MAX = 2 ** 53
JOSE = "application/jose"
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}


PHONE_KINDS = ("bad_response", "bad_pair_link", "bad_addr_link", "bad_item")  # 手機端擋下的四種，名字寫死在協定
WANTS_EVERY = 1.0         # 她想看手機的什麼：多久看一次有沒有
PHONE_MAX = 100_000


class Bad(Exception):
    """解得開但內容不對。"""


def _int(body, name, default=None, high=NUMBER_MAX):
    value = body.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= high:
        raise Bad(name)
    return value


def _error(status, name):
    return JSONResponse({"error": name}, status, headers=HEADERS)


def _sha(text):
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


def _page(title, body, script="", again=0):
    style = ("body{font:16px/1.7 system-ui,sans-serif;max-width:34rem;margin:2rem auto;padding:0 1rem;color:#222;"
             "background:#faf7f2}h1{font-size:1.4rem}button,.go{display:inline-block;font:inherit;padding:.6rem 1.2rem;"
             "border:0;border-radius:.6rem;background:#2b5d4b;color:#fff;text-decoration:none;cursor:pointer}"
             "textarea{width:100%;box-sizing:border-box;font:12px monospace}svg{width:min(18rem,100%);height:auto}"
             "li{margin:.4rem 0}small{color:#555}")
    csp = f"default-src 'none'; style-src {_sha(style)}; script-src {_sha(script) if script else chr(39) + 'none' + chr(39)}; " \
          "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    text = (f'<!doctype html><html lang="zh-Hant-TW"><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1">'
            + (f'<meta http-equiv="refresh" content="{again};url=/">' if again else "")
            + f'<title>{title}</title><style>{style}</style><body>{body}'
            + (f"<script>{script}</script>" if script else "") + "</body></html>")
    return HTMLResponse(text, headers={**HEADERS, "Content-Security-Policy": csp})


OPEN_SCRIPT = ("var t=location.hash.slice(1),a=document.getElementById('go');"
               "if(/^[A-Za-z0-9_.-]+$/.test(t)){a.href='buddy://addr?t='+t}"
               "else{a.remove();document.getElementById('bad').hidden=false}")


WAITING = ('<p><b>對外的網址還沒準備好，QR 先不能產生。</b>電腦剛開或剛換網址時會這樣，通常幾分鐘，最久可能二十幾分鐘。'
           '這一頁每 10 秒自己看一次，好了就會出現「產生新的 QR」。</p>')


class Gateway:
    """xl：xl_app.XlApp。devices：app_crypto.Devices。inbox：app_inbox.Inbox。"""

    new_ops = True      # 只有測試用的假伺服器會關（裝成舊電腦）
    allow_http = False  # 只有測試用的假伺服器打開（本機 http）；正式的網址一律 https

    def __init__(self, devices, inbox, xl, *, clock=time.time, wait_max=WAIT_MAX, tick=TICK):
        self.devices, self.inbox, self.xl, self.clock = devices, inbox, xl, clock
        self.wait_max, self.tick = wait_max, tick
        self.closing = False
        self._bad_address = None
        self._apk = None      # (一次發的碼, 檔案, 到期)
        self._noted = {}      # 擋下的紀錄：同一種一分鐘合成一筆，網路上亂掃的不會灌爆紀錄
        self.public_app = Starlette(routes=[
            Route(PREFIX + "open", self._open, methods=["GET"]),
            Route(PREFIX + "apk/{code}", self._download, methods=["GET"]),
            Route(PREFIX + "{op}", self._api, methods=["POST"]),
        ], exception_handlers={404: self._missing, 405: self._missing})
        self.public_app.router.redirect_slashes = False
        self.local_app = Starlette(routes=[
            Route("/", self._pair_page, methods=["GET"]),
            Route("/pair", self._pair_start, methods=["POST"]),
            Route("/remove", self._remove, methods=["POST"]),
        ], middleware=[Middleware(LocalOnly)])

    # ---------- 對外 ----------
    @staticmethod
    async def _missing(_request, _exc=None):
        return _error(404, "not_found")

    def _blocked(self, rule, kind, where):
        since, count = self._noted.get((rule, kind, where), (0, 0))
        self._noted[rule, kind, where] = (since, count + 1)
        self._write_notes()

    def _write_notes(self, every=60):
        now = self.clock()
        for (rule, kind, where), (since, count) in list(self._noted.items()):
            if count and now - since >= every:
                guard_events.note(rule, kind, "block", where, count)
                self._noted[rule, kind, where] = (now, 0)

    async def _api(self, request):
        op = request.path_params["op"]
        work = {"pair": self._pair, "messages": self._messages, "events": self._events, "ack": self._ack,
                "approve": self._approve, "status": self._status}.get(op)
        if work is None and op in getattr(self.xl, "ASKS", ()) and self.new_ops:  # 歷史、搜尋、設定頁……
            async def work(_kid, body, _request):
                return await self.xl.ask(op, body)
        elif work is None and op in MORE and self.new_ops:
            async def work(_kid, body, _request, handle=getattr(self.xl, op)):
                return await handle(body)
        if work is None:
            return _error(404, "not_found")
        raw = bytearray()
        try:
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > BODY_MAX:
                    self._blocked("app_too_large", "body", "app." + op)
                    return _error(413, "too_large")
        except ClientDisconnect:
            return Response(status_code=400)
        find = self.devices.pairing_key if op == "pair" else self._device_key
        try:
            token = raw.decode("ascii", "replace")
            kid = app_crypto.peek(token)["kid"]
            key = find(kid)
            if key is None:
                raise app_crypto.Refused("unknown")
            body, header = app_crypto.open_sealed(key, token, app_crypto.REQUEST, PREFIX + op, kid=kid)
        except app_crypto.Refused as exc:
            self._blocked("app_unpaired", exc.why, "app." + op)
            return _error(401, "unpaired")
        try:
            if not isinstance(body, dict):
                raise Bad("body")
            answer = await work(kid, body, request)
        except Bad:
            answer = {"ok": False, "why": "bad_request", "say": "這個送不過去。"}
        if answer is None or find(kid) is None:  # 配對碼被別支手機用掉了，或等的時候手機被移除
            self._blocked("app_unpaired", "used" if op == "pair" else "removed", "app." + op)
            return _error(401, "unpaired")
        return Response(app_crypto.seal(key, kid, app_crypto.RESPONSE, PREFIX + op, answer, jti=header["jti"]),
                        media_type=JOSE, headers=HEADERS)

    def _device_key(self, kid):
        return (self.devices.get(kid) or {}).get("key")

    async def _pair(self, _kid, body, _request):
        install, name = body.get("install"), body.get("device")
        if not isinstance(install, str) or not 8 <= len(install) <= 64 or not isinstance(name, str):
            raise Bad("install")
        row = self.devices.finish_pairing(install, name)
        if row is None:
            return None
        self.inbox.keep_only(self.devices.ids())
        return {"device_id": row["id"], "key": app_crypto.b64(row["key"]), "box": self.inbox.box,
                "last_seq": self.inbox.join(row["id"])}

    async def _messages(self, _kid, body, _request):
        return await self.xl.message(body)

    async def _approve(self, _kid, body, _request):
        return await self.xl.approve(body)

    async def _status(self, _kid, _body, _request):
        return await self.xl.status()

    async def _ack(self, kid, body, _request):
        if not self.inbox.ack(kid, body.get("box"), _int(body, "upto"), _int(body, "read", 0)):
            return {"ok": False, "why": "box"}
        self.inbox.prune()
        return {"ok": True}

    def address(self):
        """現在給手機用的網址。不是 https 的不給：手機會拒收，還會一直重問。同一個壞網址只記一筆。"""
        address = self.inbox.address()
        if address and not (app_crypto.valid_address(address["url"])
                            and (self.allow_http or address["url"].startswith("https://"))):
            if self._bad_address != address["n"]:
                self._bad_address = address["n"]
                guard_events.note("app_address", "not_https", "block", "app.address")
            return None
        return address

    def _phone_guard(self, kid, guard):
        """手機端擋下了幾次（只有種類和次數）→ guard_events。回 (要回給手機的 id, 是不是新的一批)。
        格式不對、不認得的那一項略過，絕不讓 events 失敗。"""
        try:
            ident = str(uuid.UUID(guard["id"]))
            if ident != guard["id"].lower():
                return None, False
            if not self.inbox.first_time(kid, ident):
                return guard["id"], False
        except Exception:  # noqa: BLE001 - 沒帶、格式不對、寫不進去：不回 guard_ok，手機留著下次再帶
            return None, False
        counts, at, now = guard.get("counts"), guard.get("last_at"), self.clock()
        if type(at) not in (int, float) or not now - 30 * 86400 < at <= now:
            at = now
        for kind in PHONE_KINDS if isinstance(counts, dict) else ():
            count = counts.get(kind)
            if type(count) is int and 0 < count <= PHONE_MAX:
                guard_events.note("app_phone", kind, "block", "phone", count, at)
        count = counts.get("notice_code") if isinstance(counts, dict) else None
        if type(count) is int and 0 < count <= PHONE_MAX:   # 通知裡遮掉幾串驗證碼，不含內容
            guard_events.note("app_notice_code", "code", "mask", "phone", count, at)
        return guard["id"], True

    def _wants(self, can):
        """她想看的（相簿、行事曆），只給說會做的手機。讀不到就當沒有，收信照常。"""
        if "wants" not in can:
            return []
        try:
            return self.xl.wants()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("app wants unreadable (%s)", type(exc).__name__)
            return []

    async def _events(self, kid, body, request):
        after = _int(body, "after")
        wait = min(_int(body, "wait", 0), self.wait_max)
        known = _int(body, "addr_n", 0)
        words = body.get("can")
        can = self.inbox.can(kid, {word for word in words[:CAN_MAX] if isinstance(word, str) and word.isidentifier()
                                   and len(word) <= 20} if isinstance(words, list) else ())
        guard_ok, fresh = self._phone_guard(kid, body.get("guard"))
        self.inbox.heard(kid, known)
        self._write_notes()
        self.xl.flush()
        start = self.inbox.start(kid, body.get("box"), after)
        loop = asyncio.get_running_loop()
        until = loop.time() + wait
        wants, looked = [], 0.0
        while True:
            version = self.inbox.version
            items, more, last = self.inbox.page(start, can)
            wants, looked = self._wants(can), loop.time()
            address, typing = self.address(), bool(self.xl.typing())
            newer = address if address and address["n"] > known else None
            if (items or wants or newer or fresh or start != after or body.get("box") != self.inbox.box
                    or isinstance(body.get("typing"), bool) and typing != body["typing"]
                    or loop.time() >= until or self.closing):
                return {"box": self.inbox.box, "items": items, "more": more, "last_seq": last, "typing": typing,
                        "addr": newer, **({"guard_ok": guard_ok} if guard_ok else {}), **({"wants": wants} if wants else {})}
            while (loop.time() < until and self.inbox.version == version and bool(self.xl.typing()) == typing
                   and not self.closing and self._device_key(kid)):
                if await request.is_disconnected():
                    return {}  # 手機走了，沒人收
                await asyncio.sleep(self.tick)
                if "wants" in can and loop.time() - looked >= WANTS_EVERY:
                    break   # 回到上面再看一次
            if not self._device_key(kid):
                return None

    async def _open(self, _request):
        return _page(f"{HER_HTML}換了新網址", f"<h1>{HER_HTML}換了新網址</h1><p>按下面這顆，App 會自己換過去，對話不會不見。</p>"
                     f'<p><a class="go" id="go">打開{HER_HTML}</a></p>'
                     '<p id="bad" hidden>這個連結不完整，回 Discord 點最新的那一則。</p>', OPEN_SCRIPT)

    async def _download(self, request):
        code, path, until = self._apk or ("", None, 0)
        if not code or self.clock() >= until or not secrets.compare_digest(
                request.path_params["code"].encode("utf-8"), code.encode("ascii")):
            return _error(404, "not_found")
        return FileResponse(path, media_type="application/vnd.android.package-archive", filename="buddy.apk",
                            headers=HEADERS)

    def share_apk(self, path):
        """安裝檔下載連結，10 分鐘有效。回路徑（接在現在的網址後面）。"""
        self._apk = (secrets.token_urlsafe(24), Path(path), self.clock() + APK_SECONDS)
        return PREFIX + "apk/" + self._apk[0]

    # ---------- 只有本機開得到 ----------
    reached = staticmethod(lambda: True)   # 現在的網址從外面打得開了沒（Live 接上 app_tunnel 的 seen）
    apk_path = None  # 部署時指到做好的安裝檔；沒有就不顯示下載 QR

    async def _pair_page(self, _request, made=""):
        rows = "".join(
            f'<li>{html.escape(row["name"] or "手機")}<small>（{time.strftime("%Y/%m/%d", time.localtime(row["paired_at"]))} 配對）'
            f'</small> <form method="post" action="/remove"><input type="hidden" name="id" value="{html.escape(row["id"])}">'
            f"<button>移除</button></form></li>" for row in self.devices.list())
        ready = bool(self.address()) and self.reached()
        return _page(f"{HER_HTML} App 配對", f"<h1>{HER_HTML} App 配對</h1>{made}"
                     + ('<form method="post" action="/pair"><button>產生新的 QR</button></form>' if ready else WAITING)
                     + f"<h2>配對過的手機</h2><ul>{rows or '<li>還沒有</li>'}</ul>", again=0 if ready else 10)

    async def _pair_start(self, request):
        address = self.address()
        if not address or not self.reached():
            return await self._pair_page(request)
        link, until = self.devices.start_pairing([address["url"]])
        made = (f"<h2>配對</h2><p>手機打開{HER_HTML}，用裡面的相機掃這個（{time.strftime('%H:%M', time.localtime(until))} 前有效，只能給一支手機用；"
                "過了就再按一次「產生新的 QR」）：</p>"
                f"{_qr(link)}<p>或複製這一串貼進 App：</p><textarea readonly rows=4>{html.escape(link)}</textarea>")
        if self.apk_path and Path(self.apk_path).is_file():
            made = (f"<h2>還沒裝 App</h2><p>先用手機的相機掃這個下載安裝檔（10 分鐘內有效）。裝好了就跳過，掃下面那個。</p>"
                    f"{_qr(address['url'] + self.share_apk(self.apk_path))}") + made
        return await self._pair_page(request, made)

    async def _remove(self, request):
        form = await request.body()
        found = re.fullmatch(rb"id=([A-Za-z0-9_.-]{1,80})", form)
        if found:
            self.unpair(found[1].decode("ascii"))
        return RedirectResponse("/", 303)

    def unpair(self, ident):
        """解除一支手機：它的金鑰立刻失效。配對頁和 Discord 的「配對的手機」都走這裡。"""
        gone = self.devices.remove(ident)
        if gone:
            self.inbox.keep_only(self.devices.ids())
        return gone


def _qr(text):
    return segno.make(text, error="m").svg_inline(scale=4, border=4, light="#fff", omitsize=True)


class LocalOnly:
    """配對頁：只收本機名字（擋 DNS rebinding），POST 只收自己頁面送的，通道轉進來的不收。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {key.decode("latin-1"): value.decode("latin-1") for key, value in scope["headers"]}
            host = headers.get("host", "").lower()
            if host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost") or "cf-ray" in headers or (
                    scope["method"] != "GET" and headers.get("origin", "").lower() != "http://" + host):
                return await _error(404, "not_found")(scope, receive, send)
        return await self.app(scope, receive, send)


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):  # Ctrl+C 歸 bridge 自己的 uvicorn 管
        yield


def listen(port):
    """自己先佔住埠：uvicorn 自己佔不到會直接結束整個行程。別的程式也不能再搶同一個埠。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((HOST, port))
    except OSError:
        sock.close()
        raise
    return sock


async def serve(gateway, port=PORT, local_port=LOCAL_PORT, stop=None):
    """跑到被取消或 stop（asyncio.Event）設起來為止。任何一個埠被佔走就丟 OSError，bridge 照跑。"""
    socks = []
    try:
        for number in (port, local_port):
            socks.append(listen(number))
        servers = [_Server(uvicorn.Config(app, log_config=None, access_log=False, lifespan="off", server_header=False,
                                          timeout_graceful_shutdown=3))
                   for app in (gateway.public_app, gateway.local_app)]
        tasks = [asyncio.create_task(server.serve(sockets=[sock])) for server, sock in zip(servers, socks)]
        try:
            await (stop or asyncio.Event()).wait()
        finally:
            gateway.closing = True
            for server in servers:
                server.should_exit = True
            await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))
    finally:
        for sock in socks:
            sock.close()

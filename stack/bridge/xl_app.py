"""夥伴 App 這條通道。把 App 傳來的話交進聊天，把她的泡泡寫進收件匣（app_inbox）。

抄誰：結構照 xl_pet.py；掛鉤的形狀照 app.py 組 Discord 那份（discord_xl_send）。App 沒有自己的腦：
記憶、規則、她是誰都在原本那條路，這裡只有進和出。

submit、typing、status 由外面給（真的在 xl_app_run，測試給假的）。standby 開著時這裡的聊天照常。
- submit(event_id, text, at_ms) → "ok"／"busy"。同一個 event_id 交兩次要當一次，第二次也回 "ok"。
  at_ms 是這台電腦的時間，不是手機的：app.enqueue 會丟掉時間差太多的，手機時鐘不準不能變成漏訊息。
event_id 的開頭分得出來源：
  沒有開頭＝他打的字；tap:＝按了建議追問或選項（等於他說那句，不算授權）；act:＝按了其他按鈕；view:＝打開一張卡。
  按鈕和卡片都走同一個 submit（指令層原本那條路），結果從 answer() 回來；這裡不另外做一份功能。
- 成功寫進收件匣才算送出；寫不進去就丟例外，xl_channel 會當成「不確定」而不是「送到了」。
"""
import asyncio
import inspect
import json
import logging
import math
import os
import time
import uuid

import app_buttons
import app_cards
import app_files
import app_inbox
import app_phone
import app_room
import app_stage
import app_store
import app_work
import app_workshop
import discord_media
import guard_events
import line_authz
import line_deliver
import transport
import ui_discord
from app_inbox import FILES_LINE

LOG = logging.getLogger("xl_app")
CHANNEL = "app"
MAX_CHARS = 20_000
ID_MAX = 64
KEY_MAX = 200
NOTE_CHARS = 300        # 按鈕的結果比這長就放進聊天，卡片下面只說一聲
VIEW_WAIT = 25          # 拿一張卡最多等幾秒（手機那邊逾時 30 秒）
TAP, ACT, VIEW = "tap:", "act:", "view:"
CAPS = ("action", "react", "view_get", "quote", "edit", "card", "presence", "system", "daily", "expires_at", "touch",
        "facts", "blob_get", "update", "again", "facts_guard", "play", "acts")
PANEL = ("panel_page", "panel_state", "panel_status", "panel_act", "panel_diary", "panel_pet_chats")
# 手機來問的。介面 → caps 裡的字；同一個字的介面全部接好了才報
ASKS = {"history": "history", "search": "search", **dict.fromkeys(PANEL, "panel"), "bond": "bond", "calendar": "calendar",
        "phone_muted": "phone_muted", **app_room.ASKS, **app_work.ASKS, **app_workshop.ASKS}
LIMITS = {"history": 50, "search": 20, "bond": 50}   # 沒說要幾筆時給幾筆；最多都是 50
WORDS_MAX = 100         # 搜尋最多幾個字
KEPT = 20               # 設定頁最近幾次按下去的結果留著，斷線重送給一樣的
UNLOCK_WHY = ("cancel", "lockout", "error")
STATES = ("idle", "thinking", "working", "asleep", "out")
PARTS, KINDS = ("head", "face", "body", "leg", "tail", "hug"), ("tap", "pat", "tease", "hug", "shake", "feed", "play", "rest", "drag", "orb")
QUIET_MAX = 24 * 3600     # 「現在別吵我」一次最久
SAY = {"busy": "她手上有點多，等一下再試。", "too_long": "字太多了，分幾次傳。", "bad_request": "這個送不過去。",
       "expired": "過了你設的時間，沒有送給她。", "standby": "現在先不看這個，等一下再試。", "not_found": "找不到了，重新整理看看。",
       "unsupported": "電腦那邊還沒有這個功能。",
       "too_big": "這個檔案太大了，一個最多 20 MB。", "missing": "還沒傳完，缺的補上就好。", "bad_sum": "傳到一半壞掉了，再傳一次。"}
TOO_MANY = f"一次最多 {app_store.MAX_FILES} 個檔案，分幾次傳。"
LOST_LINE = "有 {n} 個檔案沒附上。"


def fail(why, say=""):
    return {"ok": False, "why": why, "say": say or SAY[why]}


def _whole(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _words(body, name, most=KEY_MAX):
    """選填的一串字；沒帶當空的，不是字或太長就丟 ValueError。"""
    value = body.get(name)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > most:
        raise ValueError(name)
    return value.strip()


def asked(op, body):
    """手機來問的 → 掛鉤拿到的樣子（只有認得的欄位）；格式不對丟 ValueError。"""
    want = {}
    if op in LIMITS:
        limit = body.get("limit", LIMITS[op])
        if not _whole(limit, 1, 1000):
            raise ValueError("limit")
        want = {"limit": min(limit, 50), "before": _words(body, "before")}
    if op == "history":
        want.update(after=_words(body, "after"), around=_words(body, "around"))
        if sum(bool(want[name]) for name in ("before", "after", "around")) > 1:
            raise ValueError("one of")
    elif op == "search":
        want["q"] = _words(body, "q", WORDS_MAX)
        if not want["q"]:
            raise ValueError("q")
    elif op == "panel_page":
        want = {"name": _words(body, "name") or "panel", "have": _words(body, "have")}
        if want["name"] not in ("panel", "diary"):
            raise ValueError("name")
    elif op == "panel_act":
        want = {"id": _words(body, "id", ID_MAX), "op": _words(body, "op"), "value": body.get("value")}
        if not want["id"] or not want["op"]:
            raise ValueError("op")
    elif op == "panel_diary":
        want = {"day": _words(body, "day"), "version": body.get("version")}
        if want["version"] is not None and not _whole(want["version"], 0, 2**62):
            raise ValueError("version")
    elif op == "panel_pet_chats":
        want = {"n": body.get("n", 30), "bubbles": body.get("bubbles") is True}
        if not _whole(want["n"], 1, 1000):
            raise ValueError("n")
    elif op == "calendar":
        want = {"month": _words(body, "month"), "day": _words(body, "day")}
        if len(want["day"]) not in (0, 10) or len(want["month"]) not in (0, 7) or bool(want["day"]) == bool(want["month"]):
            raise ValueError("month or day")
        time.strptime(want["day"] or want["month"], "%Y-%m-%d" if want["day"] else "%Y-%m")
    elif op == "phone_muted":
        want = {"back": _words(body, "back")}
    elif op in app_room.ASKS:
        want = app_room.asked(op, body)
    elif op in app_work.ASKS:
        want = app_work.asked(op, body)
    elif op in app_workshop.ASKS:
        want = app_workshop.asked(op, body)
    return want


async def _maybe(value):
    return await value if inspect.isawaitable(value) else value


class Kept(transport.Delivered):
    """last＝那一則的 key：之後要改、要引用用的（Discord 是訊息編號）。"""

    def __init__(self, address, ids, key):
        super().__init__(address, ids)
        self.key = key

    @property
    def last(self):
        return self.key


class XlApp:
    ASKS = ASKS

    def __init__(self, inbox, owner, submit, *, typing=lambda: False, status=lambda: {}, known=lambda event_id: False,
                 standby_on=None, clock=time.time, view=None, direct=None,
                 react=None, touch=None, facts=None, her=lambda: {}, apk=lambda: None,
                 asks=None, store=None, extras=()):
        """direct(do) 不進聊天的按鈕
        （con:…），回一句結果；react(key, 那一則, emoji, on)；touch(part, kind, n, at, what) 回她這時說的一句；
        facts(items)；her() 她現在的樣子 {"state","mood","doing","text","face"}；apk() 安裝檔的位置；
        asks：介面名 → 掛鉤(asked() 整理過的內容)，回手機要的整包（ok 不用寫），做不到就回 fail()；
        store：app_store.Store，沒給就不能傳檔、她送的檔只說一聲；extras：另外接好了的 caps（voice、link_preview、map、feed、face、stay、act、steps、helpers、quiet）。"""
        self.inbox, self.owner, self.submit = inbox, owner, submit
        self.typing, self._status, self.known = typing, status, known
        self.standby_on = standby_on or line_deliver.standby_on
        self.clock = clock
        self.view, self.direct, self._react, self._touch, self._facts, self._her = view, direct, react, touch, facts, her
        self.buttons = app_buttons.Buttons(inbox.db, clock)
        self.files, self._apk = app_files.Files(), apk
        self.store, self.extras = store, extras
        if store:
            self.files.other = store.file
        self._views, self._tasks, self._shown, self._covered = {}, set(), None, False
        self.asks, self._acted, self._acting = asks or {}, {}, asyncio.Lock()  # 設定頁做很久（備份）時聊天不用等
        self._doing = asyncio.Lock()
        self._spoken = {}  # 最近幾次摸她時她說的話，重送給一樣的
        self._order = asyncio.Lock()  # 一句一句交，順序不亂，同一個 id 同時來兩次也只做一次

    def standby_now(self):
        try:
            return bool(self.standby_on(self.owner()))
        except Exception:  # noqa: BLE001  # 判斷不出來就當開著
            return True

    # --- 他說 ---
    async def message(self, body):
        ident, text = body.get("id"), body.get("text")
        if not isinstance(ident, str) or not 0 < len(ident) <= ID_MAX or not isinstance(text, str):
            return fail("bad_request")
        quote, until = body.get("quote"), body.get("expires_at")
        if until is not None and (type(until) not in (int, float) or not math.isfinite(until)):
            return fail("bad_request")
        files = body.get("files") or []
        if not isinstance(files, list) or not all(isinstance(file, str) for file in files):
            return fail("bad_request")
        text = text.replace("\x01", "").strip()  # \x01 開頭的是按鈕專用（line_authz），打字打不出授權
        if not text and not files:
            return fail("bad_request")
        if len(text) > MAX_CHARS:
            guard_events.note("app_too_large", "text", "block", "app.messages")
            return fail("too_long")
        async with self._order:
            seen, seq = self.inbox.accepted(ident)
            if seen:
                return {"ok": True, "duplicate": True, "seq": seq}
            if until is not None and self.clock() > until:
                return fail("expired")
            more, extra, prompt = {}, {} if until is None else {"until": int(until)}, text
            if files:
                more["files"], refused = await self._attached(ident, files)
                if refused:
                    return refused
                prompt = discord_media.MEDIA_PREFIX + json.dumps({"src": CHANNEL, "caption": text, "items": [
                    {"file": file["id"], **{name: file[name] for name in ("name", "mime", "size")}}
                    for file in more["files"]]}, ensure_ascii=False)
                if len(prompt) > MAX_CHARS:
                    return fail("too_long")
            if await _maybe(self.submit(ident, prompt, self.clock() * 1000)) != "ok":
                return fail("busy")
            if quote:  # 只信 key，原文從收件匣查；查不到這句照收，她會知道抓不到是哪一句
                key = quote.get("key") if isinstance(quote, dict) else None
                more["quote"] = self.inbox.quote(str(key)[:KEY_MAX]) if key else None
                if not more["quote"]:
                    extra["quote_lost"] = True
            seq = self.inbox.accept(ident, text, extra=extra, **more)
            return {"ok": True, "duplicate": False, "seq": seq}

    async def _attached(self, ident, files):
        """這一句帶的檔 → (給手機的樣子, 不收的回覆)。"""
        if self.store is None:
            return [], fail("unsupported")
        if len(files) > app_store.MAX_FILES:
            guard_events.note("app_too_large", "files", "block", "app.messages")
            return [], fail("too_big", TOO_MANY)
        try:
            found = await asyncio.to_thread(self.store.take, files)
        except Exception as exc:  # noqa: BLE001 - 資料庫忙：手機等一下再送
            LOG.warning("app files lookup failed (%s)", type(exc).__name__)
            return [], fail("busy")
        if not found:
            guard_events.note("app_file", "not_found", "block", "app.messages")
            return [], fail("not_found", "檔案不在電腦上了，再傳一次。")
        return found, None

    async def approve(self, body):
        """同一顆重送幾次都只做一次、答案一樣。在 Discord 先按過的，碼已經用掉，這裡回 expired。"""
        seq, token = body.get("seq"), body.get("token")
        if not isinstance(seq, int) or isinstance(seq, bool) or not isinstance(token, str) or not 0 < len(token) <= 200:
            return fail("bad_request")
        ident = "approve:" + token
        async with self._order:
            if self.inbox.accepted(ident)[0]:
                return {"ok": True}
            if not self.known(ident) and not (self.inbox.has_token(seq, token)
                                              and line_authz.token_button(self.owner(), token)):
                guard_events.note("app_approve", "expired", "block", "app.approve")
                return fail("expired", app_buttons.SAY["expired"])
            if await _maybe(self.submit(ident, line_authz.APPROVE_PREFIX + token, self.clock() * 1000)) != "ok":
                return fail("busy")
            self.inbox.accept(ident)
            return {"ok": True}

    async def action(self, body):
        """按了一顆按鈕。同一個 id 重送只做一次；真的交出去了才算按過，忙的時候可以再按。"""
        ident, token = body.get("id"), body.get("token")
        if not self._id(ident) or not isinstance(token, str) or not 0 < len(token) <= 200:
            return fail("bad_request")
        async with self._order:
            if self.inbox.accepted(ident)[0]:
                return {"ok": True, "say": "收到。"}
            try:
                press = self.buttons.press(token, ident, body.get("value"))
            except app_buttons.Refused as exc:
                return fail(exc.why, app_buttons.SAY[exc.why])
            kind, do = press["type"], press["do"]
            if kind in ("say", "choice"):  # 等於他自己說這句
                if await _maybe(self.submit(TAP + ident, do, self.clock() * 1000)) != "ok":
                    return fail("busy")
                self.buttons.used(token, ident)
                self.inbox.accept(ident, do)
                return {"ok": True, "say": ""}
            if do.startswith(app_cards.DIRECT):
                if self.direct is None:
                    return fail("unsupported")
                self.buttons.used(token, ident)
                self.inbox.accept(ident)
                self._later(self._do(ident, do))
                return {"ok": True, "say": "收到。"}
            if await _maybe(self.submit(ACT + ident, do, self.clock() * 1000)) != "ok":
                return fail("busy")
            self.buttons.used(token, ident)
            asked, words = ui_discord.parse_modal_job(do)  # 交辦、深度研究是跟她說的話：聊天裡看得到他問了什麼
            self.inbox.accept(ident, words if asked in ("task", "deep") else None)
            return {"ok": True, "say": "收到。"}

    async def react(self, body):
        ident, key, emoji, on = body.get("id"), body.get("key"), body.get("emoji"), body.get("on", True)
        if (not self._id(ident) or not isinstance(key, str) or not isinstance(emoji, str) or not isinstance(on, bool)
                or not 0 < len(emoji) <= 16 or emoji.isascii() or any(c.isspace() for c in emoji)):
            return fail("bad_request")
        async with self._order:
            if self.inbox.accepted(ident)[0]:
                return {"ok": True}
            found = self.inbox.find(key[:KEY_MAX])
            if not found:
                return fail("not_found")
            if self._react is not None:
                await _maybe(self._react(key, found, emoji, on))
            self.inbox.put("react:" + ident, "", role="me", kind="self", type="react", ref=key,
                           extra={"emoji": emoji, "on": on})
            self.inbox.accept(ident)
            return {"ok": True}

    async def touch(self, body):
        """他摸她：只把部位、怎麼摸、幾下交給她，反應是她自己的事。"""
        ident, part, kind, n = body.get("id"), body.get("part"), body.get("kind"), body.get("n", 1)
        if not self._id(ident) or part not in PARTS or not _whole(n, 1, 99):
            return fail("bad_request")
        async with self._order:
            if not self.inbox.accepted(ident)[0]:
                if self._touch is None:
                    return fail("unsupported")
                said = await _maybe(self._touch(part, kind if kind in KINDS else "tap", n, self._at(body.get("at")),
                                                app_room.clean(body.get("what"), app_room.WHAT_MAX) if kind == "feed" else ""))
                self.inbox.accept(ident)
                self._spoken[ident] = str(said or "")
                while len(self._spoken) > KEPT:
                    del self._spoken[next(iter(self._spoken))]
            return {"ok": True, "say": self._spoken.get(ident, "")}

    async def facts(self, body):
        """手機給她知道的事（打開 App、還在 App 裡）。解鎖沒過的只記紀錄，不進她的脈絡。不認得的略過。"""
        ident, items = body.get("id"), body.get("items")
        if not self._id(ident) or not isinstance(items, list) or len(items) > 50:
            return fail("bad_request")
        async with self._order:
            if not self.inbox.accepted(ident)[0]:
                known = [{"kind": item["kind"], "at": self._at(item.get("at")),
                          **({"until": self._at(item.get("until"))} if item["kind"] == "app_stay" else
                             {"until": self._quiet(item.get("until"))} if item["kind"] == "quiet" else {})} for item in items
                         if isinstance(item, dict) and item.get("kind") in ("app_open", "app_stay", "quiet")]
                known += [{"kind": "act", "at": self._at(item.get("at")), "what": item["what"],
                           "name": app_room.clean(item.get("name"), app_room.WHAT_MAX),
                           "n": item["n"] if _whole(item.get("n"), 1, 99) else 1} for item in items
                          if isinstance(item, dict) and item.get("kind") == "act" and isinstance(item.get("what"), str)]
                known += [one for item in items if isinstance(item, dict) and item.get("kind") in ("notice", "using")
                          and (one := app_phone.item(item, self._at(item.get("at"))))]
                for item in items:
                    if (isinstance(item, dict) and item.get("kind") == "guard" and item.get("what") == "unlock"
                            and item.get("why") in UNLOCK_WHY):
                        guard_events.note("app_unlock", "phone_" + item["why"], "block", "app.facts")
                if known and self._facts is not None:
                    await _maybe(self._facts(known))
                self.inbox.accept(ident)
            return {"ok": True}

    def wants(self):
        """要手機做的（她想看相簿、行事曆）；events 帶過去，手機做完回 phone_answer。"""
        return app_phone.wants(self.inbox.db, self.clock())

    async def phone_answer(self, body):
        """手機把她要看的拿來了。沒有人在等的就算了，不報錯，手機不用再送。"""
        ident, answer = body.get("id"), body.get("answer")
        if not isinstance(ident, str) or not 0 < len(ident) <= 64 or not isinstance(answer, dict):
            return fail("bad_request")
        app_phone.answered(self.inbox.db, ident, answer)
        return {"ok": True}

    async def view_get(self, body):
        """打開一張卡：電腦端直接組的，或照指令那條路拿。不存進收件匣。"""
        name = body.get("name")
        if name not in app_cards.VIEWS:
            return fail("not_found")
        card = await self._view(name)
        if card is None:
            return fail("busy")
        return {"ok": True, "key": VIEW + name, "card": self.buttons.card(VIEW + name, app_cards.own(card, name))}

    async def _view(self, name):
        """還沒有代號的卡；太忙回 None。"""
        if self.view is not None:
            card = await _maybe(self.view(name))
            if card:
                return card
        command = app_cards.VIEWS[name][1]
        if not command:
            return None
        ident = VIEW + uuid.uuid4().hex
        done = self._views[ident] = asyncio.get_running_loop().create_future()
        try:
            if await _maybe(self.submit(ident, command, self.clock() * 1000)) != "ok":
                return None
            return await asyncio.wait_for(done, VIEW_WAIT)
        except asyncio.TimeoutError:
            return None
        finally:
            self._views.pop(ident, None)

    # --- 手機來問的：歷史、搜尋、設定頁、我們的事、月曆 ---
    def caps(self):
        """有掛鉤的才報。"""
        return [*CAPS, *(("upload", "files") if self.store else ()), *self.extras, *(cap for cap in dict.fromkeys(ASKS.values())
                         if all(op in self.asks for op, its in ASKS.items() if its == cap))]

    async def ask(self, op, body):
        try:
            want = asked(op, body)
        except ValueError:
            return fail("bad_request")
        if op not in self.asks:
            return fail("unsupported")
        if op in app_work.ONCE:
            return await self._once(op, want)
        return await self._act(want) if op == "panel_act" else await self._ask(op, want)

    async def _once(self, op, want):
        """取消、重試、收藏這些：同一個 id 只做一次，重送給一樣的；沒做成的不算。掛鉤回的 said＝等於他又說了這句，存進聊天（more：附的檔）。"""
        ident = want["id"]
        async with self._doing:
            if ident in self._acted:
                return self._acted[ident]
            if self.inbox.accepted(ident)[0]:  # 電腦重開過，當時的那句話沒了
                return {"ok": True, "say": "", "duplicate": True}
            answer = await self._ask(op, want)
            if answer["ok"]:
                self.inbox.accept(ident, answer.pop("said", None), **answer.pop("more", {}))
                self._keep(ident, answer)
            return answer

    def _keep(self, ident, answer):
        self._acted[ident] = answer
        while len(self._acted) > KEPT:
            del self._acted[next(iter(self._acted))]

    async def _ask(self, op, want):
        try:
            return {"ok": True, **await _maybe(self.asks[op](want))}
        except Exception as exc:  # noqa: BLE001 - 查不到就說一聲，手機等一下再問；只記型別，不記內容
            LOG.warning("app %s failed (%s)", op, type(exc).__name__)
            return fail("busy", "電腦那邊現在查不到，等一下再試。")

    async def _act(self, want):
        """設定頁按一下。同一個 id 只做一次；沒做成的不算，可以用同一個 id 再送。"""
        ident = want["id"]
        async with self._acting:
            if ident in self._acted:
                return self._acted[ident]
            if self.inbox.accepted(ident)[0]:  # 電腦重開過，當時的那句話沒了：給現在的樣子
                now = await self._ask("panel_state", {})
                return {**now, "data": {"state": now.get("data"), "notice": ""}, "duplicate": True} if now["ok"] else now
            answer = await self._ask("panel_act", want)
            if answer["ok"]:
                self.inbox.accept(ident)
                self._keep(ident, answer)
            return answer

    async def blob_get(self, body):
        ident, part = body.get("id"), body.get("part", 0)
        if not isinstance(ident, str) or not _whole(part, 0, 100_000):
            return fail("bad_request")
        self.files.apk = self._apk()
        try:
            found = await asyncio.to_thread(self.files.get, ident, part)
        except Exception as exc:  # noqa: BLE001 - 檔案剛好在換、資料庫忙
            LOG.warning("app blob_get failed (%s)", type(exc).__name__)
            return fail("busy")
        if not found:
            guard_events.note("app_file", "not_found", "block", "app.blob_get")
        return found or fail("not_found")

    async def blob_begin(self, body):
        return await self._upload("begin", body)

    async def blob_put(self, body):
        return await self._upload("put", body)

    async def blob_end(self, body):
        return await self._upload("end", body)

    async def _upload(self, step, body):
        if self.store is None:
            return fail("unsupported")
        try:
            return {"ok": True, **await asyncio.to_thread(getattr(self.store, step), body)}
        except app_store.Refused as exc:
            if exc.why == "too_big":
                guard_events.note("app_too_large", "file", "block", "app.blob_begin")
            elif exc.why == "not_found":
                guard_events.note("app_file", "not_found", "block", "app.blob_" + step)
            return {**fail(exc.why), **exc.more}
        except Exception as exc:  # noqa: BLE001 - 硬碟滿了、資料庫忙：手機留著等一下再傳
            LOG.warning("app upload failed (%s)", type(exc).__name__)
            return fail("busy", "電腦那邊現在存不了，等一下再傳。")

    async def status(self):
        self.files.apk = self._apk()
        app = await asyncio.to_thread(self.files.update)
        return {**await _maybe(self._status()), "caps": self.caps(),
                "views": [{"name": name, "label": label} for name, (label, _) in app_cards.VIEWS.items()],
                "her": self.her()[0], "app": app}

    @staticmethod
    def _id(ident):
        return isinstance(ident, str) and 0 < len(ident) <= ID_MAX

    def _at(self, at):
        """手機的時間只當參考：不合理就用這台電腦的。"""
        now = self.clock()
        return float(at) if type(at) in (int, float) and now - 7 * 86400 < at <= now else now

    def _quiet(self, until):
        """「現在別吵我」到幾點；已經過了、不是數字就是 0（取消）。"""
        now = self.clock()
        return min(float(until), now + QUIET_MAX) if type(until) in (int, float) and until > now else 0.0

    def _later(self, work):
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- 她現在的樣子 ---
    def her(self):
        """({"state","mood","doing"}, 顯示用的一句)。standby 開著、或讀不到，就什麼都不說。"""
        blank = {"state": "idle", "mood": "", "doing": "", "face": ""}, ""
        if self.standby_now():
            return blank
        try:
            now = self._her() or {}
        except Exception as exc:  # noqa: BLE001 - 只是顯示，不能讓 status 失敗
            LOG.warning("app presence failed (%s)", type(exc).__name__)
            return blank
        return {"state": now["state"] if now.get("state") in STATES else "idle", "mood": str(now.get("mood") or "")[:60],
                "doing": str(now.get("doing") or "")[:60],
                "face": now["face"] if now.get("face") in app_room.FACES else ""}, str(now.get("text") or "")[:120]

    def widget(self, _want):
        """桌面小工具。standby 開著就是空的（桌面誰都看得到）；每次打開 standby 只記一次。"""
        if self.standby_now():
            if not self._covered:
                self._covered = True
                guard_events.note("app_standby", "widget", "block", "app.widget")
            return dict(app_room.BLANK)
        self._covered = False
        return app_stage.widget(self.inbox, self.her()[0])

    def presence(self):
        """變了才告訴手機。standby 開著不送。"""
        if self.standby_now():
            return False
        now = self.her()
        if now == self._shown:
            return False
        self._shown = now
        self.inbox.put("presence:" + uuid.uuid4().hex, now[1], kind="notice", type="presence", extra=now[0])
        return True

    # --- 她說 ---
    async def send(self, job, text, actions=(), files=(), edit=None, humane=None, card=None, quote=None, kind="reply",
                   place=None):
        """XlChannel 的 send 掛鉤：寫進收件匣才回 Delivered。edit：要改掉的那一則的 key（先送的「處理中…」）。
        card：還沒有代號的卡；quote：她引用的那一則的 key；place：她附的地圖 {"q", "label"}。
        files：本機的檔 {"name", "mime", "data" 或 "path"，可帶 "kind", "secs"}，或一個圖檔路徑（xl-host 畫的圖）；None＝少了一個。
        job["key"]＝xl-host 那個泡泡的唯一鍵；有它，重開後重交同一個泡泡也只有一筆。
        job["act"]：她這輪帶的動作 {"id", "name"}；job["steps"]：她做事的步驟（白話，一行一個）。"""
        key = str(job.get("key") or uuid.uuid4())
        request_id = str(job.get("event_id") or "")
        seqs = []
        if text or card:
            where = edit or key
            more = {"card": self.buttons.card(where, card)} if card else {}
            if not card and kind == "reply":
                more["format"] = app_inbox.written(text)
            if edit:
                more["ref"] = edit
            if place:
                more["map"] = place
            if job.get("act"):
                more["act"] = job["act"]
            if job.get("steps"):
                more["extra"] = {"steps": job["steps"]}
            seqs.append(self.inbox.put(key, text, kind=kind, request_id=request_id, part=int(job.get("part") or 0),
                                       total=int(job.get("total") or 1), actions=self._actions(where, actions),
                                       type="edit" if edit else "message", quote=self.inbox.quote(quote), **more))
        if files and self.store is None:  # 沒有地方放：照實說，不當成送到了
            seqs.append(self.inbox.put(key + ":files", FILES_LINE.format(n=len(files)), kind="notice",
                                       request_id=request_id))
        elif files:
            seqs.append(await self.attach(key, files, self.inbox.put, kind=kind, request_id=request_id))
        if seqs and request_id.startswith(ACT):  # 按鈕交給她做的（交辦、記住…）：她在聊天裡回了
            self._done(request_id[len(ACT):], "她在聊天裡回你了。")
        return Kept(job.get("reply") or CHANNEL, seqs, edit or key) if seqs else False

    async def attach(self, key, files, put, kind="reply", **more):
        """檔案另外一則，排在那句話後面；少了幾個照實說。put：inbox.put 或 proactive（standby 開著就跟著等）。"""
        shown = await self.keep(key, files)
        lost = len(files) - len(shown)
        return put(key + ":files", LOST_LINE.format(n=lost) if lost else "", files=shown,
                   kind=kind if shown else "notice", **more)

    async def keep(self, key, files):
        """她送的檔放進檔案倉，回給手機的樣子（讀不到的少一個）。同一個 key 再來一次還是同一批。"""
        def work():
            shown = []
            for n, file in enumerate(files):
                try:
                    if isinstance(file, (str, os.PathLike)):
                        file = {"name": os.path.basename(file), "mime": "image/png", "path": file, "kind": "chart"}
                    shown.append(self.store.add(f"{key}:{n}", file["name"], file["mime"], file.get("data") or file["path"],
                                                file.get("kind"), file.get("secs")))
                except Exception as exc:  # noqa: BLE001 - 少一個檔要說，其他的照送
                    LOG.warning("app file not kept (%s)", type(exc).__name__)
            return shown
        return await asyncio.to_thread(work)

    def link_card(self, ref, url, title, site="", about="", image=None):
        """網址卡：補在那一則的字下面。image 是檔案倉裡的編號。那一則不在了就不補。"""
        if not self.inbox.find(ref):
            return False
        kept = self.store.file(image) if image and self.store else None
        card = {"kind": "link", "title": title, "footer": site, "image": image if kept else None,
                "image_size": kept and kept[1], "image_sha256": kept and kept[2], "sections": [
            {"title": "", "lines": [about] if about else [], "actions": [{"type": "link", "label": "打開", "url": url}]}]}
        self.inbox.put("link:" + ref, app_cards.text_of(card), kind="notice", type="card_update", ref=ref,
                       card=self.buttons.card(ref, card))
        return True

    async def answer(self, job, body, text):
        """指令層的結果（transport.AppTransport）：body 原樣，text 是它的純文字。
        他打的字→聊天裡一則；按按鈕→換卡或一句結果；打開一張卡→交回 view_get。"""
        request_id = str(job.get("event_id") or "")
        message = body if isinstance(body, dict) else {}
        card = app_cards.from_line(message) if message and message.get("type") != "text" else None
        actions = [] if card else [
            (item or {}).get("action") for item in [message.get("pinnedQuickReply")]
            + list((message.get("quickReply") or {}).get("items") or ())]
        if not request_id.startswith((ACT, VIEW)):
            return await self.send(job, text, actions=actions, card=card)
        if request_id.startswith(VIEW):
            waiting = self._views.get(request_id)
            if waiting and not waiting.done():
                waiting.set_result(card or app_cards.fit(
                    {"title": "", "sections": [{"title": "", "lines": [text], "actions": []}], "footer": ""}))
            return transport.Delivered(CHANNEL, [])
        ident = request_id[len(ACT):]
        if card:
            self._card(ident, card)
        elif len(text) > NOTE_CHARS:
            self.inbox.put(str(job.get("key") or uuid.uuid4()), text, request_id=request_id,
                           actions=self._actions(request_id, actions))
            self._done(ident, "結果在聊天裡。")
        elif job.get("status") == "xl" or not self._said(ident, text):
            # 深查的報告放進聊天：交給她開的（xl；按鈕那句由她的回覆寫，報告比她先到也不會被蓋掉），或已經說過「開始查了」
            self.inbox.put(str(job.get("key") or uuid.uuid4()), text, request_id=request_id,
                           actions=self._actions(request_id, actions))
        else:
            self._done(ident, text, actions)
        return transport.Delivered(CHANNEL, [self.inbox.newest()])

    async def _do(self, ident, do):
        """不進聊天的按鈕（顯卡、桌寵）：做完說一句，卡片重畫。"""
        try:
            said = await _maybe(self.direct(do))
        except Exception as exc:  # noqa: BLE001 - 沒做成要說，不能一直轉
            LOG.warning("app direct action failed (%s)", type(exc).__name__)
            said = ""
        if isinstance(said, dict) and not self.standby_now():
            return self._card(ident, said)
        if isinstance(said, dict):
            guard_events.note("app_standby", "card", "block", "app.action")
            said = SAY["standby"]
        self._done(ident, said or "這次沒做成，等一下再按一次。")

    def _owner(self, ident):
        return self.buttons.owner(ident) or ("", "")

    def _said(self, ident, text):
        """這次按下去還沒有結果，或結果就是這一句（重送）。"""
        row = self.inbox.db.execute("SELECT text FROM app_inbox WHERE key=?", ("done:" + ident,)).fetchone()
        return row is None or row[0] == text

    def _card(self, ident, card, again=""):
        ref = self._owner(ident)[0]
        if ref.startswith(VIEW):
            card = app_cards.own(card, ref[len(VIEW):])
        key = f"card:{ident}{again}"
        self.inbox.put(key, app_cards.text_of(card), kind="notice", type="card_update", ref=ref,
                       card=self.buttons.card(ref, card))

    def _done(self, ident, text, actions=()):
        """一句結果。按鈕在一張固定的卡上，就順便把那張卡重畫一次（開關、清單變了）。"""
        ref, kind = self._owner(ident)
        self.inbox.put("done:" + ident, text, kind="notice", type="action_done", ref=ref,
                       actions=self._actions(ref, actions), extra={"id": ident, "state": "done"})
        if ref.startswith(VIEW) and kind != "feedback":
            self._later(self._again(ident, ref[len(VIEW):]))

    async def _again(self, ident, name):
        card = await self._view(name)
        if card:
            self._card(ident, card, ":again")

    def _actions(self, key, actions):
        """按鈕 → 手機的樣子。「照這樣做」永遠第一顆，走原本的授權；其他換成一次性代號。"""
        approve, rest = [], []
        for action in actions or ():
            if not action:
                continue
            token = line_authz.action_token(action)
            if token:
                approve.append({"type": "approve", "label": str(action.get("displayText") or action["label"]),
                                "token": token})
            else:
                rest.append(action if "do" in action else app_cards.action(action))
        return approve + self.buttons.mint(key, [action for action in rest if action])

    def her_react(self, key, emoji, on=True):
        """她在某一則按（或收回）表情。那一則不在收件匣就不寫。"""
        if not self.inbox.find(key):
            return False
        self.inbox.put("react:" + uuid.uuid4().hex, "", kind="notice", type="react", ref=key, extra={"emoji": emoji, "on": on})
        return True

    def retract(self, key):
        self.inbox.put("retract:" + key, "", kind="notice", type="retract", ref=key)

    def proactive(self, key, text, kind="proactive", room="chat", **more):
        """她主動傳的、系統通知（room=system）、日常貼文（daily）。standby 開著就等著（照 discord_outbox），關掉以後照順序送。回 "sent" 或 "waiting"。"""
        if kind == "proactive":
            more.setdefault("format", app_inbox.written(text))
        if self.standby_now():
            guard_events.note("app_standby", "waiting", "log", "app.proactive")
            self.inbox.wait(key, kind, text, room, **more)
            return "waiting"
        self.flush()
        self.inbox.put(key, text, kind=kind, room=room, **more)
        return "sent"

    def flush(self):
        """standby 關掉了就把等著的送出去。門口每次等訊息時會叫。"""
        return self.inbox.release() if self.inbox.waiting() and not self.standby_now() else 0

"""手機 App 開著時的全部東西——門口、臨時通道、App 自己的 XlChannel。只有開關打開才 import。

抄誰：
- AppChannel 就是 discord_human.HumanChannel（Discord 在用的那一條）；只換掉訊息編號那幾步，沒有另一份聊天流程。
- submit 照 discord_gateway.accept；送出的節奏照 transport.pace_gap、DiscordTransport.send（自己的 repo）。
- 看管（一件掛了只重開那一件，越等越久）照 Erlang/OTP supervisor 的 one_for_one
  （https://www.erlang.org/doc/system/sup_princ.html ），幾行就夠，沒有另裝套件。
"""
import asyncio
import hashlib
import json
import logging
import sqlite3
import time
import uuid

import app_crypto
import app_facts
import app_gateway
import app_home
import app_inbox
import app_links
import app_moves
import app_ours
import app_pages
import app_past
import app_phone
import app_stage
import app_store
import app_tasks
import app_tunnel
import app_workshop
import build_info
import discord_human
import line_guard
import line_menu
import notify_route
import his_acts
import pet_touch
import reply_pacing
import transport
import xl_app
import xl_app_run
import xl_app_say
import xl_channel
import xl_postcard
import xl_react
import xl_work

LOG = logging.getLogger("xl_app")
CHANNEL = xl_app_run.CHANNEL
APPROVE = "approve:"          # xl_app.approve 給按鈕用的 event_id 開頭
WRITE_TRIES = (0.2, 1, 3)     # 收件匣寫不進去（資料庫剛好被鎖）再試幾次；同一個 key 重寫也只有一筆
RETRY = (10, 300)             # 門口或收送停掉：10 秒後重開，一直不行就越等越久，最多 5 分鐘
PRESENCE_EVERY = 3            # 幾秒看一次她的樣子變了沒（變了才送）
CLEAN_EVERY = 3600            # 幾秒清一次過期的檔
NOTIFY_RETRY = 60             # Discord 送不出更新連結時，多久再試一次


class AppChannel(discord_human.HumanChannel):
    """App 只有一個聊天室。引用、表情、選項、👍👎、「處理中…」都和 Discord 同一份；這裡只換成收件匣的 key。
    app（xl_app.XlApp）由 Live 建好後放進來。"""

    def __init__(self, db, host, inbox, **hooks):
        self.box, self.app, self.moves = inbox, None, None
        super().__init__(db, host, channel=CHANNEL, react=True, delete=self._retract, **hooks)

    async def _retract(self, _address, key):
        self.app.retract(key)

    def _typed(self, state):
        return not str(state.get("event_id") or "").startswith((APPROVE, xl_app.TAP, xl_app.ACT, xl_app.VIEW))

    def _authz(self, state, raw, source, approved, assent=None):
        """「再說一次」送的是舊話，不是他當場打的：照建議按鈕那一級，要動東西就先問他。"""
        if approved is None and app_tasks.repeated(self.db, xl_channel.rid_of(state["event_id"], CHANNEL)):
            source = "suggestion"
        return super()._authz(state, raw, source, approved, assent=assent)

    def _mark(self, address):
        """她最後放進收件匣的是哪一則。清單之後她又說了別的，他回「好」就不算。"""
        return self.db.execute("SELECT max(seq) FROM app_inbox WHERE role='her' AND type='message' AND room='chat'").fetchone()[0]

    def _job_extra(self, item, state):
        return {"key": item["key"], "part": item["seq"], "total": item["total"],
                "map": item.get("map"), "act": self._move(item, state),
                "steps": app_stage.steps(self.db, item)}

    def _whole(self, item):
        """一般聊天的長回答：xl-host 先拆好才一則一則交過來，所以照沒拆的那份看夠不夠長。"""
        if not item.get("whole"):
            return []
        text = line_guard.redact_outgoing(item["whole"])
        return [{"name": each.name, "mime": each.mime, "data": each.data} for each in transport.AppTransport.whole(text)]

    def _move(self, item, state):
        """她這句挑的房間動作（手機報過清單才有）。拿走以後就不會再叫桌寵做。"""
        anim = str((item.get("act") or {}).get("anim") or "")
        if not anim.startswith(app_moves.MARK):
            return None
        del item["act"]
        return self.moves.take(item.get("sender") or (state or {}).get("sender"), anim)

    async def forward(self, job):
        try:
            self._remember(job)
        except sqlite3.Error as exc:  # 少帶事實也要照常回話
            LOG.warning("app message facts not saved (%s)", type(exc).__name__)
        return await super().forward(job)

    def _remember(self, job):
        """這則帶來的引用和「過了幾點就不用」：存成事實，輪到這則（或併進的那則）時說一次。"""
        ident = str(job["event_id"])
        row = self.db.execute("SELECT more FROM app_inbox WHERE key=?", ("self:" + ident,)).fetchone()
        more = json.loads(row[0]) if row else {}
        extra, now = more.get("extra") or {}, self.clock()
        if more.get("quote") or extra.get("quote_lost"):
            found = self.box.find((more.get("quote") or {}).get("key") or "")
            who = {"system": "系統通知"}.get(found["room"], "你" if found["role"] == "her" else "他自己") if found else ""
            discord_human.save_quote(self.db, ident, job["reply"], job["sender"], {
                "state": "ok" if found else "gone", "who": who,
                "text": discord_human.clip(found["text"], discord_human.QUOTE_CAP) if found else ""}, now)
        if extra.get("until"):
            app_facts.note(self.db, ident, "until", now, extra["until"])

    def human_lines(self, state):
        return [*super().human_lines(state), *app_facts.facts(self.db, self.clock(), str(state["event_id"]))]

    def _quote(self, state, text):
        """要不要引用他那一則：和 Discord 同一個算法，換成收件匣的 key。"""
        ident = str(state.get("event_id") or "")
        if not self._typed(state) or not self._chat(state, text):
            return ""
        row = self._row(ident)
        return "self:" + ident if row is not None and reply_pacing.should_quote(self.db, row) else ""

    async def _maybe_react(self, state, reply_ch):
        """她選的表情按在他那一則上（標記裡是 xl-host 的 request_id，換回收件匣的 key）。"""
        marks = xl_react.take_marks(self.db, state["rid"]) if state else []
        if not marks or not self.react_on(state["sender"]):
            return
        recent = {xl_channel.rid_of(ident, CHANNEL): ident for (ident,) in self.db.execute(
            "SELECT event_id FROM jobs WHERE channel=? ORDER BY rowid DESC LIMIT 100", (CHANNEL,)).fetchall()}
        for target, emoji in marks:
            ident = recent.get(target, "").removeprefix(xl_app.TAP)
            self.stats["reacted" if ident and self.app.her_react("self:" + ident, emoji) else "react_failed"] += 1

    async def interim_due(self, now=None):
        """「處理中…」之後要能改掉、收掉；有一支舊手機還不會，就不先送。"""
        return await super().interim_due(now) if self.box.all_can("edit") and self.box.all_can("retract") else 0

    def _choices(self, text, sender):
        text, choices = super()._choices(text, sender)
        return text, tuple({"type": "choice", "label": each["label"], "do": each["text"]} for each in choices)

    async def _send(self, job, text, **kwargs):
        return await xl_channel.XlChannel._send(self, job, text, **kwargs)  # 送沒送到看收件匣，不用去 Discord 查

    def _retry(self, sender, texts, request_id=""):
        xl_work.on_retry(self.db, xl_work.kind_for(request_id) if request_id else "", lost=True)

    def typing(self):
        now = self.monotonic()
        return any(not state.get("held") and now - state["opened"] < xl_channel.OPEN_CAP for state in self.jobs.values())

    def working(self):
        return any(state.get("intent") == "task" for state in self.jobs.values())


def clean(node):
    """卡片裡的每一段字都遮金鑰（和純文字同一道）。"""
    if isinstance(node, dict):
        return {name: line_guard.redact_outgoing(value) if name in ("text", "altText") and isinstance(value, str)
                else clean(value) for name, value in node.items()}
    return [clean(item) for item in node] if isinstance(node, list) else node


async def gap(address, text, pace, budget, since, state):
    """泡泡之間照字數等一下（transport.pace_gap 同一套，只是不用打「輸入中」）；他又傳了就不等。"""
    if budget <= 0 or transport.hurried(address, since):
        return 0.0
    delay = min(pace.delay(text), budget)
    if delay > 0:
        await transport.DiscordTransport.pause(None, address, delay)
    return max(0.0, delay)


async def first(address, job, text, humane):
    """第一則：讀完、打完才送；他又傳了就不等。電腦上的聊天頁也用這一份。"""
    turn = getattr(humane, "turn", None)
    if turn is None or transport.interrupted(address, job.get("received_at")):
        return
    started = time.monotonic()
    await transport.DiscordTransport.pause(None, address, reply_pacing.floor_wait(reply_pacing.first_at(turn, text)))
    reply_pacing.held(job.get("event_id"), time.monotonic() - started)


class Live:
    """hooks（app.py 給）：owner()、channels、channel(owner)、enqueue、notify(text)、host，和 XlChannel 的那些。"""

    def __init__(self, db, http, hooks, *, devices=None, ports=(app_gateway.PORT, app_gateway.LOCAL_PORT), tunnel=None,
                 clock=time.monotonic):
        self.db, self.http, self.hooks, self.ports, self.clock = db, http, hooks, ports, clock
        self.inbox = app_inbox.Inbox(db)
        self.devices = devices or app_crypto.Devices()
        self.channel = AppChannel(db, hooks.get("host") or xl_channel.HttpHost(http), self.inbox, send=self.send, gap=gap,
                                  owner=hooks["owner"], fast=hooks.get("fast"), deep=self._deep if hooks.get("deep") else None,
                                  act_note=self.act_note, perform=hooks.get("perform"), pet_ask=hooks.get("pet_ask"),
                                  media=self._media if hooks.get("media") else None, pending=hooks.get("pending"),
                                  shots=hooks.get("shots"), outbox=hooks.get("outbox"),
                                  voice=self.aloud if hooks.get("voice") else None)
        self.moves = self.channel.moves = app_moves.Moves(db, time.time)
        self.store = app_store.Store(db, app_store.folder())
        self.cards = xl_postcard.Album(self)
        self.looks = app_workshop.Workshop(app_store.folder().parent / "app-looks")
        self.ours = app_ours.Ours(db, lambda: hooks["owner"]() or "")
        self.home = app_home.Home(db, hooks, typing=self.channel.typing, working=self.channel.working,
                                  pages=self.pages)
        self.app = xl_app.XlApp(self.inbox, hooks["owner"], self.submit, typing=self.channel.typing, status=self.status,
                                known=self.known,
                                view=self.home.view, direct=self.home.direct, her=self.home.her, react=self.react,
                                touch=self.touch, facts=self.facts, apk=lambda: self.gateway.apk_path, asks=self.asks(), store=self.store,
                                extras=["map", "feed", "face", "act", "stay", "steps", "quiet", "helpers", "phone", *(cap for cap in ("voice", "link_preview") if hooks.get(cap))])
        self.app.files.other = lambda ident: self.store.file(ident) or self.ours.file(ident) or self.cards.file(ident) or self.looks.file(ident)
        self.channel.app = self.app
        self.gateway = app_gateway.Gateway(self.devices, self.inbox, self.app)
        self.gateway.apk_path = app_tunnel.LOGS / "buddy.apk"
        self.tunnel = (tunnel or app_tunnel.Tunnel)(self.inbox, self.devices, self._notify, port=ports[0])
        self.gateway.reached = lambda: getattr(self.tunnel, "seen", True)
        self.jobs = {"gateway": self._serve, "tunnel": self.tunnel.run, "pump": self.channel.pump, "watch": self.channel.watch,
                     "presence": self._presence}
        self.tasks, self.again, self.wait, self.error = {}, {}, {}, ""
        self.background, self._notify_after, self.touch_last = set(), 0.0, ""

    def asks(self):
        """手機來問的那些（xl_app.ASKS）。app.py 沒給封存或設定頁就不接，caps 也就沒有那個字。"""
        def off_loop(look):
            async def run(want):
                return await asyncio.to_thread(look, want)
            return run
        looks = {"bond": self.ours.bond, "calendar": self.ours.calendar, "moves": self.moves.ask,
                 "openers": lambda _want: app_stage.openers(self.db),
                 "widget": lambda want: self.app.widget(want), **self.looks.asks()}
        if "archive" in self.hooks:
            past = app_past.Past(self.db, self.hooks["archive"], self.inbox)
            looks.update(history=past.history, search=past.search)
        return {"phone_muted": lambda want: app_phone.muted_page(self.db, self.hooks["owner"]() or "", want),
                **{name: off_loop(look) for name, look in looks.items()}, **app_tasks.Tasks(self).asks(), **self.cards.asks(),
                **(app_pages.Pages(self.hooks["panel"]).asks() if "panel" in self.hooks else {})}

    def act_note(self, sender):
        """回話前：她在手機房間裡能做哪些動作。手機沒報過清單就照舊（桌寵那份附註）。"""
        line = self.moves.note(sender)
        return line if line is not None else self.hooks["act_note"](sender) if self.hooks.get("act_note") else ""

    def pages(self):
        """控制台放不放「設定頁」那幾顆：手機說它開得了，電腦這邊也接上了才放。"""
        return self.inbox.all_can("page") and "panel" in self.app.caps() and "calendar" in self.app.caps()

    # ---------- 開、看、關 ----------
    def start(self):
        self._channel()
        transport.APP_SINK["send"] = self.sink
        xl_app_run.RUN["live"] = self
        self.tend()
        LOG.info("app channel on")

    async def _serve(self):
        self.gateway.closing = False
        await app_gateway.serve(self.gateway, *self.ports)

    async def _presence(self):
        cleaned = None
        while True:
            if cleaned is None or self.clock() - cleaned >= CLEAN_EVERY:
                cleaned = self.clock()
                self.spawn(self._clean())
            self.app.flush()
            self.app.presence()
            await asyncio.sleep(PRESENCE_EVERY)

    async def _clean(self):
        """他傳的放一天、她送的放 30 天（app_store.KEEP）；只刪檔案倉自己的檔，一次一個。"""
        try:
            gone = await asyncio.to_thread(self.store.purge)
        except Exception as exc:  # noqa: BLE001 - 這次沒清成，下次再清
            LOG.warning("app files not cleaned (%s)", type(exc).__name__)
            return
        if gone:
            LOG.info("app files cleaned: %d", gone)

    def tend(self):
        """停掉的那一件重開；別的照跑。"""
        now = self.clock()
        for name, work in self.jobs.items():
            task = self.tasks.get(name)
            if task is not None and not task.done():
                if now - self.again.get(name, 0) > RETRY[1]:
                    self.wait.pop(name, None)  # 穩定跑一陣子了，下次又從 10 秒算起
                continue
            if task is not None:
                exc = None if task.cancelled() else task.exception()
                self.error = f"{name}: {type(exc).__name__ if exc else 'stopped'}"
                LOG.warning("app %s stopped (%s)", name, self.error)
                wait = self.wait[name] = min(self.wait.get(name, RETRY[0] / 2) * 2, RETRY[1])
                self.again[name], self.tasks[name] = now + wait, None
            if now >= self.again.get(name, now):
                self.again[name] = now
                self.tasks[name] = asyncio.get_running_loop().create_task(work())

    async def stop(self, keep_tunnel=False):
        """keep_tunnel：bridge 重開時通道留著，下次接手同一條、網址不變。設定關掉時連通道一起關。"""
        xl_app_run.RUN["live"] = None
        transport.APP_SINK["send"] = None
        tasks = [task for task in (*self.tasks.values(), *self.background) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if not keep_tunnel:
            await self.tunnel.stop()
        LOG.info("app channel off")

    def _up(self, name):
        task = self.tasks.get(name)
        return task is not None and not task.done()

    def tunnel_ok(self):
        return self._up("tunnel") and self.tunnel.now is not None and self.tunnel.bad_since is None and getattr(self.tunnel, "seen", True)

    def healthy(self):
        """現在傳到 App 送得到嗎：門口在跑、通道通、有配對過的手機。"""
        return self._up("gateway") and self.tunnel_ok() and bool(self.devices.ids())

    def health(self):
        """/health 用：只有開關、數字和錯誤代號，不含網址、手機名字。"""
        error = "" if all(map(self._up, self.jobs)) else self.error
        return {"enabled": True, "gateway": self._up("gateway"), "tunnel": self.tunnel_ok(),
                "phones": len(self.devices.ids()), "last_error": error}

    # ---------- 他說 ----------
    def _channel(self):
        owner = self.hooks["owner"]() or ""
        channel = self.hooks["channels"].get(CHANNEL)
        if channel is None or channel.owner != owner:
            channel = self.hooks["channels"][CHANNEL] = self.hooks["channel"](owner)
        return channel

    def spawn(self, work):
        task = asyncio.get_running_loop().create_task(work)
        self.background.add(task)
        task.add_done_callback(self.background.discard)

    def known(self, ident):
        return bool(self.db.execute("SELECT 1 FROM jobs WHERE channel=? AND event_id=?", (CHANNEL, ident)).fetchone())

    def submit(self, ident, text, at_ms):
        """交給聊天。真的存進 jobs 了才回 "ok"；存不進去（排滿、還沒有主人）回 "busy"，手機留著等一下再送。"""
        if self.known(ident):
            return "ok"
        channel, now = self._channel(), at_ms / 1000
        if text.startswith("/pair "):  # enqueue 會靜靜丟掉配對碼；手機早就配對好了，回一句就好
            self.inbox.put("pair:" + ident, "這支手機已經配對好了，不用再打配對碼。", kind="notice", request_id=ident)
            return "ok"
        try:
            routed = self.hooks["enqueue"](self.db, channel, [(ident, channel.owner, text, CHANNEL, at_ms)], now,
                                           route=self.channel.route)
        except Exception as exc:  # noqa: BLE001 - 例如排隊滿了（503）；只記型別，不記內容
            LOG.warning("app enqueue failed (%s)", type(exc).__name__)
            return "busy"
        if not self.known(ident):
            return "busy"
        if ident in (routed or ()):
            self.forward({"event_id": ident, "sender": channel.owner, "prompt": text, "reply": CHANNEL, "received_at": now})
        elif text == line_menu.NEW_CHAT:
            self.spawn(self._rotate())  # /new 舊路徑照樣處理，大腦的主會話也換新的
        if not ident.startswith((xl_app.ACT, xl_app.VIEW)):  # 打開一張卡、按開關不是他又說了話
            transport.note_incoming(CHANNEL, now)  # 正在分段送的舊回覆不再等
        return "ok"

    def forward(self, job):
        self.spawn(self.channel.forward({name: job[name] for name in ("event_id", "sender", "prompt", "reply", "received_at")}))

    async def _rotate(self):
        try:
            await self.channel.host.rotate()
        except Exception as exc:  # noqa: BLE001 - xl-host 沒開：下次開了第一句照規則判斷
            LOG.info("xl-host rotate skipped (%s)", type(exc).__name__)

    async def _media(self, job, prompt):
        """他傳的檔：和 Discord 的附件同一條，只是檔案已經在這台電腦上。"""
        return await self.hooks["media"](self.http, self._channel(), job, prompt, self.store.file)

    async def _deep(self, job, question):
        return await self.hooks["deep"](self.http, self._channel(), job, question)

    # ---------- 他按的表情、摸她、打開 App ----------
    def react(self, key, found, emoji, on):
        """按在她說的話上才告訴她；自己的話、系統通知上的只留在畫面。"""
        if found["role"] == "her" and found["room"] != "system":
            discord_human.store_reaction(self.db, key, emoji.replace("\uFE0F", ""), self.hooks["owner"](), CHANNEL,
                                         found["text"], on, time.time())

    def touch(self, part, kind, n, at, what=""):
        """怎麼摸、摸哪裡照實記。回她當下說的一句：她自己先寫好的，沒有就不說話。"""
        owner, how = self.hooks["owner"](), "hug" if part == "hug" else kind
        place = "" if how not in ("tap", "pat", "tease") else {"leg": "legs"}.get(part, part)
        said = app_stage.line(self.db, owner, how, place, n, last=self.touch_last, age=time.time() - at)
        self.touch_last = said or self.touch_last
        pet_touch.note(self.db, owner, n, at, how=how, dev="phone", what=what, place=place, said=said)
        return said

    def facts(self, items):
        phone = [item for item in items if item["kind"] in ("notice", "using")]
        if phone:
            app_phone.note(self.db, phone, time.time(), int(xl_app_run.setting(self.db, self.hooks["owner"](), "xl_phone_days")))
        for item in items:
            if item["kind"] == "app_stay":
                app_facts.stay(self.db, item["at"], item["until"])
            elif item["kind"] == "app_open":
                app_facts.note(self.db, f"open:{item['at']:.0f}", "open", item["at"])
            elif item["kind"] == "quiet":
                app_facts.quiet(self.db, item["at"], item["until"])
            elif item["kind"] == "act":
                his_acts.act(self.db, self.hooks["owner"](), item["what"], item["name"], item["n"], item["at"])

    def status(self):
        return {"brain": "down" if self.channel.held else "ok", "queue": len(self.channel.jobs),
                "version": build_info.fields().get("commit", "")}

    # ---------- 她說 ----------
    async def send(self, job, text, *, actions=(), files=(), edit=None, humane=None):
        """XlChannel 的 send：遮金鑰（和 Discord 同一道）→ 第一則等讀完、打完 → 寫進收件匣。很長的那則多附一份全文檔。"""
        text = line_guard.redact_outgoing(text)
        files = [*(files or ()), *(self._file(each) for each in transport.AppTransport.whole(text))]
        await first(CHANNEL, job, text, humane)
        sent = await self._write(lambda: self.app.send(job, text, actions=actions, files=files, edit=edit,
                                                       quote=getattr(humane, "quote", None), place=job.get("map")))
        if sent:
            self.unfurl(sent.last, text)
        return sent

    def unfurl(self, key, text):
        """話裡有網址：字已經到了，在背景抓標題和縮圖，補一張卡在那一則下面（第一個網址）。抓不到就沒有。"""
        url = app_links.first(text)
        if url and self.hooks.get("link_preview"):
            self.spawn(self._unfurl(key, url))

    async def _unfurl(self, key, url):
        try:
            if not self.inbox.any_can("link_card") or self.inbox.has("link:" + key):
                return
            page = await asyncio.to_thread(self.hooks["link_preview"], url)
            if not page:
                return
            mime, data = page["image"] or ("", b"")
            kept = await self.app.keep("link:" + key, [{"name": "link", "mime": mime, "data": data}]) if data else []
            self.app.link_card(key, url, page["title"], page["site"], page["about"], kept[0]["id"] if kept else None)
        except Exception as exc:  # noqa: BLE001 - 沒有卡就好，字已經到了
            LOG.warning("app link card not made (%s)", type(exc).__name__)

    async def aloud(self, job, text):
        """她這一輪用說的（XlChannel 的 voice）：念好了自己一則，排在字後面。同一輪再來一次不重念。
        做不出來、沒有一支手機會放，都回 False：她下一輪會知道語音沒送成。"""
        key = f"voice:{job.get('event_id') or uuid.uuid4().hex}"
        if self.inbox.find(key + ":files"):
            return transport.Delivered(CHANNEL, [key])
        if not self.inbox.any_can("voice"):
            return False
        made = await self.hooks["voice"](text)
        file = made and self._file(made)
        return bool(file) and await self._write(lambda: self.app.send({**job, "key": key}, "", files=[file]))

    @staticmethod
    async def _write(write):
        for wait in (*WRITE_TRIES, None):
            try:
                return await write()
            except sqlite3.Error as exc:
                LOG.warning("app inbox write failed (%s)", type(exc).__name__)
                if wait is None:
                    raise
                await asyncio.sleep(wait)

    @staticmethod
    def _file(attachment):
        """transport.Attachment → 檔案倉要的樣子。這台電腦上找不到那個檔就回 None（少一個，會照實說）。"""
        if attachment.kind == "file":
            return {"name": attachment.name, "mime": attachment.mime, "data": attachment.data}
        path, (stem, ext, mime) = transport.DiscordTransport.local_file(attachment), transport.DISCORD_FILES[attachment.kind]
        voice = attachment.kind == "audio"
        return path and {"name": stem + ext, "mime": mime, "path": path, "kind": "voice" if voice else "chart",
                         "secs": attachment.duration / 1000 if voice else None}

    async def files(self, text, marks=0, attachments=()):
        """字裡的圖表、圖片標記（在這裡畫）和另外帶的附件 → 要送的檔。畫不出來的是 None。"""
        drawn = (await notify_route.media(text))[1] if marks else []
        ready = [(each.kind, self._file(each)) for each in (*drawn, *attachments)]
        return ([file for kind, file in ready if file or kind != "audio"]  # 語音只是同一句話的聲音，沒有就算了，不算少一個檔
                + [None] * max(0, marks - len(drawn)))

    def hang(self, key, text, marks, attachments, kind):
        """她主動說的話帶的圖、語音：字先到，檔案在背景準備好再補一則。"""
        async def work():
            files = await self.files(text, marks, attachments)
            if files:
                await self.app.attach(key, files, self.app.proactive, kind=kind)
        self.spawn(work())

    async def sink(self, job, body, text=None, attachments=()):
        """指令層的答案、深查報告（transport.AppTransport）。text＝純文字版。同一筆工作的同一段字重送也只有一筆。"""
        job = {name: job[name] for name in job.keys()}
        ident = str(job.get("event_id") or "")
        said = line_guard.redact_outgoing(body if text is None else text)
        text, marks = xl_app_say.plain(said)
        job["key"] = f"cmd:{ident}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}" if ident else None
        sent = await self._write(lambda: self.app.answer(job, clean(body), text)) if text or not marks else False
        if (marks or attachments) and not ident.startswith(xl_app.VIEW):
            files, key = await self.files(said, marks, attachments), job["key"] or uuid.uuid4().hex
            if files:
                await self._write(lambda: self.app.attach(key, files, self.inbox.put, request_id=ident))
            return sent or transport.Delivered(CHANNEL, [self.inbox.newest()])
        if sent and not ident.startswith((xl_app.ACT, xl_app.VIEW)) and (not isinstance(body, dict) or body.get("type") == "text"):
            self.unfurl(sent.last, text)  # 整張卡、按按鈕的結果不補
        return sent

    async def _notify(self, text):
        """更新連結走 Discord。送不出去就等一下再試，不每 5 秒敲一次。"""
        if self.clock() < self._notify_after:
            return False
        self._notify_after = self.clock() + NOTIFY_RETRY
        return bool(await self.hooks["notify"](text))

"""電腦上的聊天網頁：沒有 Discord、沒有手機 App 也能跟她說話。

抄誰：
- 收送照 social_dm.IgChannel：同一條 XlChannel、同一個 app.enqueue、同一個 xl-host 主會話，所以記憶和封存都是同一份。
- 先存再送、同一個編號只收一次、記「交給她了沒」：照 social_dm 的 ig_dm 和 app_inbox.Inbox。
- 等新訊息用長輪詢，帶上次看到第幾則：照 app_gateway._events（Matrix /sync 的做法）。
- 更早的對話直接用 app_past.Past（手機 App 往上捲的那一份）。
- 回覆某一句、表情：事實寫進 discord_human 的 dc_quotes、dc_reactions，她的表情從 xl_react 的 dc_marks 拿，和 xl_app_live.AppChannel 同一份。
- 她主動說的話、提醒、早報：先存一份、打開再補，照 xl_app_say；檔案放同一個檔案倉 app_store，他傳的走 App 收檔案那條。
畫面沒有用 deep-chat（MIT）：它一包 387 KB、裡面有十幾家模型網站的網址和 30 處 innerHTML，也沒有斷線補收和同編號重送。
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

import app_inbox
import app_past
import app_store
import discord_human
import discord_media
import discord_routes
import guard_events
import his_acts
import line_authz
import line_guard
import line_menu
import notify_route
import reply_pacing
import transport
import xl_app
import xl_app_live
import xl_app_run
import xl_app_say
import xl_channel
import xl_idle
import xl_postcard
import xl_react
import xl_scene

LOG = logging.getLogger("web_chat")
CHANNEL = "web"
TEXT_MAX = 8000
LIVE_MAX, PAST_MAX = 60, 40   # 打開時：這一頁傳過的最近幾則、其他地方說過的最近幾則
NEW_MAX = 300                 # 打開時：還沒看到的比 LIVE_MAX 多，就多給到這麼多則
KEEP = 30 * 86400             # 之後看封存那一份
CLEAN_EVERY = 3600            # 幾秒清一次過期的檔
FILE_MAX, FILES_MAX = app_store.MAX_BYTES, app_store.MAX_FILES
HIS = "web-me:"               # 他從這一頁傳的檔，在檔案倉裡的 key 開頭
# 一則是哪一種：""＝在回他；first＝她先說的，只送到這一頁；copy＝她先說的，Discord 或 App 也有；note＝系統通知
FIRST, COPY, NOTE = "first", "copy", "note"
UNSEEN = "web_unseen"         # xl_idle.leave_fact 的名字
UNSEEN_SHOW = 5
SAW = f"在電腦上的聊天頁看到{his_acts.ME}主動說的話"
WAIT_MAX, TICK = 20, 0.2
WRITE_TRIES = (0.2, 1, 3)     # 資料庫剛好被鎖住再試；同一個 key 重寫也只有一則
IDENT = re.compile(r"[A-Za-z0-9-]{8,64}")
KEY_MAX = 200
WHO = {"her": "你", "me": "他自己", NOTE: "系統通知"}   # 引用的那句是誰說的，和 App 同一種寫法
RUN = {"live": None}


def init(db):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS web_talk (seq INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, "
                   "role TEXT NOT NULL, rid TEXT NOT NULL, text TEXT NOT NULL, say TEXT NOT NULL DEFAULT '', at REAL NOT NULL, "
                   "buttons TEXT NOT NULL DEFAULT '[]', given INTEGER NOT NULL DEFAULT 1)")
        have = {row[1] for row in db.execute("PRAGMA table_info(web_talk)").fetchall()}
        for name, kind in (("kind", "TEXT NOT NULL DEFAULT ''"), ("files", "TEXT NOT NULL DEFAULT '[]'"), ("seen", "REAL DEFAULT 0"),
                           ("quote", "TEXT NOT NULL DEFAULT 'null'")):   # quote：這一則是在回覆哪一句 {key, who, text}
            if name not in have:   # seen：他什麼時候看到的；空的＝還沒看到，0＝不用記（他自己說的、以前的）
                db.execute(f"ALTER TABLE web_talk ADD COLUMN {name} {kind}")
        # 按在哪一則、誰按的（me／her）；gone＝拿掉了。每次按或拿掉都換新的 seq，頁面靠它知道哪幾則變了
        db.execute("CREATE TABLE IF NOT EXISTS web_marks (seq INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, who TEXT NOT NULL, "
                   "emoji TEXT NOT NULL, gone INTEGER NOT NULL, at REAL NOT NULL, UNIQUE(key, who, emoji))")


def shown(text, files):
    """給她看的那一句：沒有字、只有檔的，照 Discord 的寫法（discord_human.excerpt）。"""
    return text or (f"（沒有文字，只有附件：{'、'.join(file['name'] for file in files[:4])}）" if files else "")


class WebChannel(discord_human.HumanChannel):
    """和 Discord、App 同一條；引用和表情換成這一頁的 key，沒有「處理中…」。"""

    def __init__(self, db, host, live, **hooks):
        super().__init__(db, host, channel=CHANNEL, send=live.show, gap=xl_app_live.gap, react=True, **hooks)
        self.live = live

    async def forward(self, job):
        """他這則用「回覆」指著哪一句：存成事實，輪到這則（或併進的那則）時說一次。"""
        row = self.db.execute("SELECT quote FROM web_talk WHERE key=?", (str(job["event_id"]),)).fetchone()
        quote = json.loads(row[0]) if row else None
        if quote:
            discord_human.save_quote(self.db, job["event_id"], job["reply"], job["sender"], {
                "state": "ok" if quote["who"] else "gone", "who": WHO.get(quote["who"], ""),
                "text": discord_human.clip(quote["text"], discord_human.QUOTE_CAP)}, self.clock())
        return await super().forward(job)

    async def _gather(self, state):
        final = await super()._gather(state)
        if final is not None:
            self.live.joined(str(final["event_id"]), str(final["prompt"] or ""))
        return final

    async def _submit(self, state):
        got = await super()._submit(state)
        if got in ("forwarded", "duplicate"):  # xl-host 收下了，重開也不會不見
            self.live.given(state["event_id"])
        return got

    async def _direct(self, state, text):
        """排滿、出錯：那一句會顯示在頁面上，這一則就結束。"""
        self.live.given(state["event_id"])
        return await super()._direct(state, text)

    def _mark(self, address):
        return self.db.execute("SELECT max(seq) FROM web_talk WHERE role='her' AND text<>'' AND kind<>?", (NOTE,)).fetchone()[0]

    def _quote(self, state, text):
        """要不要引用他那一則：和 Discord 同一個算法。"""
        row = self._row(state["event_id"]) if self._typed(state) and self._chat(state, text) else None
        return str(state["event_id"]) if row is not None and reply_pacing.should_quote(self.db, row) else ""

    def _job_extra(self, item, state):
        return {"key": item["key"], "rid": item["request_id"]}

    def _retry(self, sender, texts, request_id=""):
        """寫不進這一頁的那則不改送 Discord。"""

    async def _maybe_react(self, state, reply_ch):
        """她選的表情按在他那一則上（標記裡是 xl-host 的 request_id）。"""
        marks = xl_react.take_marks(self.db, state["rid"]) if state else []
        if not marks or not self.react_on(state["sender"]):
            return
        for target, emoji in marks:
            row = self.db.execute("SELECT key FROM web_talk WHERE rid=? AND role='me'", (target,)).fetchone()
            self.stats["reacted" if row and self.live.mark(row[0], "her", emoji) else "react_failed"] += 1

    async def interim_due(self, now=None):
        return 0

    def typing(self):
        now = self.monotonic()
        return any(not state.get("held") and now - state["opened"] < xl_channel.OPEN_CAP for state in self.jobs.values())


def button(action):
    """她給的選項、「照這樣做」、選單和卡片上的 → {label, say, shown}。別種的不放。"""
    if action.get("type") == "message":
        return {"label": action["label"], "say": action["text"], "shown": action["text"]}
    command = line_menu.postback_prompt(action.get("data"))
    if command:
        return {"label": action["label"], "say": command, "shown": action.get("displayText") or action["label"]}
    say = line_authz.approval_prompt(action.get("data"))
    return {"label": action["label"], "say": say, "shown": action.get("displayText") or action["label"]} if say else None


def _open(file):
    """她送的一個檔（xl-host 畫的圖是路徑、回傳檔資料夾是 dict、主動說的話帶的是 transport.Attachment）→ (檔名, 種類, 內容或路徑, 秒數)。"""
    if isinstance(file, (str, os.PathLike)):
        return os.path.basename(file), "image/png", file, None
    if isinstance(file, dict):
        return file["name"], file["mime"], file.get("data") or file["path"], file.get("secs")
    if file.kind == "file":
        return file.name, file.mime, file.data, None
    stem, ext, mime = transport.DISCORD_FILES[file.kind]
    return stem + ext, mime, transport.DiscordTransport.local_file(file), file.duration / 1000 if file.kind == "audio" else None


class Live:
    """hooks（app 給）：enqueue、channel(owner)、owner()、host、archive()（封存庫的連線）、收檔案的 media、pending、shots、outbox。"""

    def __init__(self, db, hooks):
        init(db)
        self.db, self.hooks, self.version = db, hooks, 0
        self.flying, self.tasks = set(), set()
        self.store = app_store.Store(db, app_store.folder())
        media, given = hooks.get("media"), {name: hooks.get(name) for name in ("fast", "deep", "act_note", "perform")}
        self.channel = WebChannel(db, hooks["host"], self, owner=hooks["owner"], pending=hooks.get("pending"), shots=hooks.get("shots"),
                                  outbox=hooks.get("outbox"), voice=self.aloud if hooks.get("voice") else None, **given,
                                  media=media and (lambda job, prompt: media(None, hooks["channel"](hooks["owner"]() or ""), job, prompt, self.store.file)))
        self.past = app_past.Past(db, hooks["archive"], app_inbox.Inbox(db))
        with db:
            db.execute("DELETE FROM web_talk WHERE at<? AND given=1 AND seen IS NOT NULL", (time.time() - KEEP,))
            db.execute("DELETE FROM web_marks WHERE at<?", (time.time() - KEEP,))

    def start(self):
        RUN["live"], transport.WEB_SINK["send"] = self, self.sink
        self.tasks.update(map(asyncio.create_task, (self.channel.pump(), self.channel.watch(), self._again())))
        self.hand_over()

    async def _again(self):
        cleaned = 0.0
        while True:  # 剛才排不進去的（排滿、資料庫鎖著）再交一次
            await asyncio.sleep(3)
            self.hand_over()
            if time.monotonic() - cleaned > CLEAN_EVERY or not cleaned:
                cleaned = time.monotonic()
                try:
                    await asyncio.to_thread(self.store.purge)
                except Exception as exc:  # noqa: BLE001 - 清不掉下次再清
                    LOG.warning("web files not cleaned (%s)", type(exc).__name__)

    def _spawn(self, work):
        task = asyncio.get_running_loop().create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # ---------- 他說 ----------
    def say(self, ident, text, shown=None, key="", files=(), quote=None):
        """存好就算收到；同一個編號再來一次也只有一則。"""
        with self.db:
            new = self.db.execute("INSERT OR IGNORE INTO web_talk (key, role, rid, text, say, at, given, files, quote) VALUES (?, 'me', ?, ?, ?, ?, 0, ?, ?)",
                                  (ident, xl_channel.rid_of(ident, CHANNEL), text if shown is None else shown, text, time.time(),
                                   json.dumps(list(files), ensure_ascii=False), json.dumps(quote, ensure_ascii=False))).rowcount
            if new and key:  # 按過的那一排按鈕收起來
                self.db.execute("UPDATE web_talk SET buttons='[]' WHERE key=?", (key,))
        if new:
            self.version += 1
            transport.note_incoming(CHANNEL)   # 正在一則一則送的舊回覆不再慢慢等
        self.hand_over()
        return bool(new)

    def given(self, ident):
        self.flying.discard(ident)
        with self.db:
            self.db.execute("UPDATE web_talk SET given=1, say='' WHERE key=?", (ident,))

    def joined(self, ident, text):
        """前面幾則併進這一則了：整段字記在這一則，重開時不會只剩最後一句，也不會再交一次。"""
        with self.db:
            if self.db.execute("UPDATE web_talk SET given=1, say='' WHERE given=0 AND seq<(SELECT seq FROM web_talk WHERE key=?) AND key IN "
                               "(SELECT event_id FROM jobs WHERE channel=? AND status='merged')", (ident, CHANNEL)).rowcount:
                self.db.execute("UPDATE web_talk SET say=? WHERE key=? AND given=0", (text, ident))

    def handoff(self, job):
        """指令層沒接住的那一列交給她（和 xl_app_run.handoff 一樣）。她收下以前先記成還沒交，重開不會不見。"""
        ident, text = job["event_id"], job["prompt"]
        with self.db:
            if not self.db.execute("UPDATE jobs SET status='xl' WHERE channel=? AND event_id=? AND status='running'", (CHANNEL, ident)).rowcount:
                return False
            self.db.execute("UPDATE web_talk SET given=0, say=? WHERE key=?", (text, ident))
        self.flying.add(ident)
        self._spawn(self.channel.forward({name: job[name] for name in ("event_id", "sender", "prompt", "reply", "received_at")}))
        return True

    async def _rotate(self):
        try:
            await self.channel.host.rotate()
        except Exception as exc:  # noqa: BLE001 - xl-host 沒開：下次開了第一句照規則判斷
            LOG.info("xl-host rotate skipped (%s)", type(exc).__name__)

    def hand_over(self):
        """還沒交給她的照順序交出去；交不進去的留著，下次再交。"""
        owner = self.hooks["owner"]() or ""
        for ident, text in self.db.execute("SELECT key, say FROM web_talk WHERE given=0 ORDER BY seq").fetchall():
            if ident in self.flying:
                continue
            now, have = time.time(), "SELECT status FROM jobs WHERE channel=? AND event_id=?"
            row = self.db.execute(have, (CHANNEL, ident)).fetchone()
            if row is None:
                try:
                    self.hooks["enqueue"](self.db, self.hooks["channel"](owner), [(ident, owner, text, CHANNEL, now * 1000)], now,
                                          route=self.channel.route)
                except Exception as exc:  # noqa: BLE001 - 只記型別，不記內容
                    LOG.warning("web message not queued (%s)", type(exc).__name__)
                    return
                row = self.db.execute(have, (CHANNEL, ident)).fetchone()
                if row is None:
                    return
            if row[0] == "queued":   # 指令：收件的 worker 會做，答案從 sink 回到這一頁
                self.given(ident)
                if text == line_menu.NEW_CHAT:
                    self._spawn(self._rotate())
                continue
            self.flying.add(ident)
            self._spawn(self.channel.forward({"event_id": ident, "sender": owner, "prompt": text, "reply": CHANNEL, "received_at": now}))

    # ---------- 回覆哪一句、表情 ----------
    def find(self, key):
        """頁面上的一則 → {key, who, text}；who：her／me／note。找不到（刪掉、過期）who 和 text 是空的。"""
        row = self.db.execute("SELECT role, kind, text, files FROM web_talk WHERE key=?", (key,)).fetchone()
        if row:
            return {"key": key, "who": NOTE if row[1] == NOTE else row[0], "text": shown(row[2], json.loads(row[3]))}
        try:  # 封存裡的
            items = self.past.history({"around": key, "limit": 1, "before": "", "after": ""}).get("items", ())
        except (LookupError, sqlite3.Error):
            items = ()
        found = next((item for item in items if item["key"] == key), None)
        return {"key": key, "who": found["role"] if found else "", "text": shown(found["text"], self._files_of(found)) if found else ""}

    def mark(self, key, who, emoji, on=True):
        """按上去或拿掉。沒變就回 False。"""
        with self.db:
            have = self.db.execute("SELECT 1 FROM web_marks WHERE key=? AND who=? AND emoji=? AND gone=0", (key, who, emoji)).fetchone()
            if bool(have) == on:
                return False
            self.db.execute("INSERT OR REPLACE INTO web_marks (key, who, emoji, gone, at) VALUES (?, ?, ?, ?, ?)", (key, who, emoji, not on, time.time()))
        self.version += 1
        return True

    def marks(self, keys):
        """這幾個 key 上現在有的表情 → {me: […], her: […]}。"""
        out = {"me": [], "her": []}
        for who, emoji in self.db.execute(f"SELECT who, emoji FROM web_marks WHERE gone=0 AND key IN ({','.join('?' * len(keys))}) ORDER BY seq", keys):
            if emoji not in out[who]:
                out[who].append(emoji)
        return out

    def react(self, key, emoji, on):
        """他對她說的一句按或拿掉表情 → 那一則現在的表情；不是她說的回 None。"""
        found = self.find(key)
        if found["who"] != "her":
            return None
        keys = [key, *self._keys_of(key)]
        for each in keys if not on else keys[:1]:
            if self.mark(each, "me", emoji, on):
                discord_human.store_reaction(self.db, each, emoji.replace("\uFE0F", ""), self.hooks["owner"]() or "", CHANNEL, found["text"], on, time.time())
        return self.marks(keys)

    def _keys_of(self, key):
        """封存裡的一則，在這一頁是哪幾則（一次回話可能分好幾個泡泡）。"""
        row = self.db.execute("SELECT request_id FROM app_past WHERE msg_id=?", (key.partition(":")[2],)).fetchone() if key.startswith("past:") else None
        return self._same(row[0], "her") if row and row[0] else []

    def _same(self, rid, role):
        return [key for (key,) in self.db.execute("SELECT key FROM web_talk WHERE rid=? AND role=?", (rid, role)).fetchall()] if rid else []

    # ---------- 檔案 ----------
    def keep(self, key, name, mime, data, secs=None):
        """存進檔案倉（和 App 同一個，30 天後清掉）→ 給頁面的樣子。是不是圖看內容，不看副檔名和對方說的種類。會等硬碟。"""
        if not isinstance(data, (bytes, bytearray)):
            with open(data, "rb") as file:
                data = file.read(FILE_MAX + 1)
        picture, mime = xl_postcard._mime(data), discord_media.clean_mime(mime)  # noqa: SLF001
        kind = "image" if picture else "voice" if mime.startswith("audio/") and secs else "file"
        row = self.store.add(key, name, picture or ("" if mime.startswith("image/") else mime), data, kind, secs)
        return {name: row[name] for name in ("id", "name", "mime", "size", "w", "h")} | {
            "kind": "file" if kind == "image" and not row["w"] else kind}

    def take(self, idents):
        """他這一句附的檔：要是從這一頁傳上來、還在的；少一個就回 None。"""
        found = []
        for ident in idents:
            row = self.db.execute("SELECT id, name, mime, size, w, h, kind FROM app_blobs WHERE id=? AND key LIKE ?",
                                  (ident, f"out:{HIS}%")).fetchone() if isinstance(ident, str) else None
            if not row or not self.store.file(ident):
                return None
            found.append(dict(zip(("id", "name", "mime", "size", "w", "h", "kind"), row)))
        return found

    async def _hang(self, key, rid, files, kind=""):
        """檔案自己一則，排在那句話後面；放不進來的照實說少了幾個。"""
        def work():
            made = []
            for n, file in enumerate(files):
                try:
                    name, mime, data, secs = _open(file)
                    made.append(self.keep(f"web:{key}:{n}", name, mime, data, secs))
                except Exception as exc:  # noqa: BLE001 - 少一個檔要說，其他的照送
                    LOG.warning("web file not kept (%s)", type(exc).__name__)
            return made
        made = await asyncio.to_thread(work)
        lost = len(files) - len(made)
        await self._write([(key + ":files", rid, xl_app.LOST_LINE.format(n=lost) if lost else "")], kind=kind, files=made)

    # ---------- 她說 ----------
    async def _write(self, rows, *, kind="", buttons=(), files=(), quote=None):
        """rows：[(key, rid, 字)]，一起寫進這一頁。同一個 key 再寫一次也只有一則；一直寫不進去就丟例外。"""
        more = json.dumps(list(buttons), ensure_ascii=False), kind, json.dumps(list(files), ensure_ascii=False), json.dumps(quote, ensure_ascii=False)
        for wait in (*WRITE_TRIES, None):
            try:
                with self.db:
                    for row in rows:
                        self.db.execute("INSERT OR IGNORE INTO web_talk (key, role, rid, text, at, buttons, kind, files, quote, seen) "
                                        "VALUES (?, 'her', ?, ?, ?, ?, ?, ?, ?, NULL)", (*row, time.time(), *more))
                self.version += 1
                return
            except sqlite3.Error as exc:
                LOG.warning("web message not written (%s)", type(exc).__name__)
                if wait is None:
                    raise
                await asyncio.sleep(wait)

    async def show(self, job, text, *, actions=(), files=(), edit=None, humane=None):
        """XlChannel 的 send：一個泡泡寫進這一頁，寫成功才算送到。"""
        text, files = line_guard.redact_outgoing(text), list(files or ())
        await xl_app_live.first(CHANNEL, job, text, humane)
        key, rid = str(job.get("key") or uuid.uuid4().hex), str(job.get("rid") or "")
        buttons = [each for each in map(button, actions) if each]
        if text or buttons or not files:
            quote = getattr(humane, "quote", "")
            await self._write([(key, rid, text)], buttons=buttons, quote=self.find(quote) if quote else None)
        if files:
            await self._hang(key, rid, files)
        return transport.Delivered(CHANNEL, [key])

    async def aloud(self, job, text):
        """她這一輪用說的（XlChannel 的 voice）：念好了自己一則，排在字後面。同一輪再來一次不重念。"""
        ident = str(job.get("event_id") or uuid.uuid4().hex)
        if self.db.execute("SELECT 1 FROM web_talk WHERE key=?", (f"voice:{ident}:files",)).fetchone():
            return transport.Delivered(CHANNEL, [ident])
        made = await self.hooks["voice"](text)
        if not made:
            return False
        await self._hang(f"voice:{ident}", xl_channel.rid_of(ident, CHANNEL), [made])
        return transport.Delivered(CHANNEL, [ident])

    async def sink(self, job, body, text=None, attachments=()):
        """指令的答案、卡片、深查報告（transport.WebTransport）。同一筆工作的同一段字重送也只有一份。"""
        ident, said = str(job["event_id"] or ""), line_guard.redact_outgoing(str(text or ""))
        buttons = [each for each in map(button, (one.native or {"type": "message", "label": one.label, "text": one.value}
                                                 for one in transport.card_parts(body)[1])) if each] if isinstance(body, dict) else []
        text, marks = xl_app_say.plain(said)
        if dict(job).get("prompt") in (line_menu.MENU_PANEL, line_menu.MORE_PANEL):   # 按鈕排在字下面，中間的分類標題底下是空的
            text = "\n".join(text.split("\n")[:2])
        key = f"cmd:{ident}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}"
        if text or buttons:
            await self._write([(key, xl_channel.rid_of(ident, CHANNEL), text)], buttons=buttons)
        if marks or attachments:
            await self._draw(key, said, marks, attachments, "")
        return transport.Delivered(CHANNEL, [key])

    async def tell(self, owner, text, kind="", key="", attachments=(), how=FIRST):
        """她主動說的話、提醒、早報（how＝FIRST 或 COPY）和系統通知（NOTE）。先存字，圖和檔案接在後面；同一個 key 再來一次也只有一份。
        字寫不進去就丟例外（FIRST 的呼叫端會再試）。"""
        key, text = key or uuid.uuid4().hex, line_guard.redact_outgoing(str(text or ""))
        pieces, marks = xl_app_say._pieces(self.db, owner, text, kind)  # noqa: SLF001 - 分段、拿掉圖的標記，和 App 同一份
        if how == NOTE:
            pieces = [discord_routes.copy(each).replace("#設定 的「她的大腦」", "「選單」裡的「她的大腦」").replace("#設定 的按鈕", "「選單」的按鈕") for each in pieces]
        if pieces:
            await self._write([(f"{key}:{n}", "", each) for n, each in enumerate(pieces)], kind=how)
        # 語音只是同一句話的聲音，拿不到就算了，不算少一個檔
        attachments = [each for each in attachments if each.kind != "audio" or transport.DiscordTransport.local_file(each)]
        if marks or attachments:
            work = self._draw(key, text, marks, attachments, COPY if pieces and how == FIRST else how)  # 有字的那則才算一則
            if how == COPY:   # 別的地方在等著送，不等圖
                self._spawn(work)
            else:
                await work
        if how == FIRST:
            self._unseen()

    async def _draw(self, key, text, marks, attachments, how):
        """圖和檔案。字已經在頁面上了，這裡壞掉不能讓呼叫端以為整句沒送到。"""
        try:
            drawn = (await notify_route.media(text))[1] if marks else []
        except Exception as exc:  # noqa: BLE001
            LOG.warning("web chart not drawn (%s)", type(exc).__name__)
            drawn = []
        try:
            await self._hang(key, "", [*drawn, *[None] * max(0, marks - len(drawn)), *attachments], how)
        except sqlite3.Error:   # _write 已經記過 log
            if how == FIRST:    # 只有圖或檔案、沒有字的那種：真的沒送到
                raise

    # ---------- 他看到了沒 ----------
    def saw(self, upto):
        """頁面在他眼前，到第幾則都顯示出來了。只送到這一頁的那幾則，讓她知道他看到了（他做過的事，聊天和醒來各說一次）。"""
        now = time.time()
        with self.db:
            first = self.db.execute("SELECT count(*) FROM web_talk WHERE role='her' AND seen IS NULL AND seq<=? AND kind=?",
                                    (upto, FIRST)).fetchone()[0]
            self.db.execute("UPDATE web_talk SET seen=? WHERE role='her' AND seen IS NULL AND seq<=?", (now, upto))
        if first:
            his_acts.note(self.db, self.hooks["owner"]() or "", SAW, now, n=first, tell=True, kind="web_seen")
            self._unseen()

    def _unseen(self):
        """還沒看到的：她下次醒來知道一次（xl_idle 的 left_facts）；他看到了就收掉。寫不進去不影響送出。"""
        try:
            rows = self.db.execute("SELECT at, text FROM web_talk WHERE kind=? AND seen IS NULL ORDER BY seq", (FIRST,)).fetchall()
            old = xl_idle.left_facts(self.db).get(UNSEEN)
            if rows:
                said = "、".join(f"{time.strftime('%m/%d %H:%M', time.localtime(at))}「{his_acts.clip(text) or '圖或檔案'}」" for at, text in rows[-UNSEEN_SHOW:])
                xl_idle.leave_fact(self.db, UNSEEN, f"我主動說的話有 {len(rows)} 則放在電腦上的聊天頁，他還沒看到："
                                                    f"{'最近的是 ' if len(rows) > UNSEEN_SHOW else ''}{said}")
            elif old:
                xl_idle.facts_told(self.db, {UNSEEN: old})
        except sqlite3.Error as exc:
            LOG.warning("web unseen fact not written (%s)", type(exc).__name__)

    # ---------- 頁面來拿 ----------
    def _rows(self, more, args):
        return [{"seq": seq, "key": key, "role": role, "rid": rid, "text": text, "at": at, "from": "", "kind": kind, "files": json.loads(files),
                 "seen": seen is not None, "buttons": [each["label"] for each in json.loads(buttons)], "quote": json.loads(quote), "marks": self.marks([key])}
                for seq, key, role, rid, text, at, buttons, kind, files, quote, seen in self.db.execute(
                    f"SELECT seq, key, role, rid, text, at, buttons, kind, files, quote, seen FROM web_talk {more}", args).fetchall()]

    def last(self):
        return self.db.execute("SELECT coalesce(max(seq), 0) FROM web_talk").fetchone()[0]

    def new(self, after):
        return self._rows("WHERE seq>? ORDER BY seq LIMIT 200", (after if after <= self.last() else 0,))

    def marked(self):
        return self.db.execute("SELECT coalesce(max(seq), 0) FROM web_marks").fetchone()[0]

    def pause(self):
        """「這段先不要記」現在開著沒（pause_notes）；她還沒準備好就沒有。"""
        store = self.hooks["pause"]() if self.hooks.get("pause") else None
        return store.state() if store else None

    def status(self):
        return {"typing": self.channel.typing(), "waiting": bool(self.channel.held), "pause": self.pause()}

    def older(self, before=""):
        """封存裡更早的（Discord、App、桌寵說的也在裡面），加上這段時間她主動說的（提醒、早報不在封存裡）。封存還沒開好就當沒有。"""
        try:
            page = self.past.history({"limit": PAST_MAX, "before": before, "after": "", "around": ""})
        except (LookupError, sqlite3.Error):
            page = {"items": [], "next": "", "more": False}
        low = app_past._spot(page["next"])[0] if page["more"] else 0  # noqa: SLF001
        high = (app_past._spot(before) or (2 ** 40,))[0]  # noqa: SLF001
        first = self._rows("WHERE role='her' AND rid='' AND kind<>'' AND at>=? AND at<? ORDER BY seq", (low, high))
        items = [{"seq": 0, "key": item["key"], "role": item["role"], "rid": item["request_id"], "text": item["text"], "at": item["at"],
                  "from": "" if item["from"] == CHANNEL else xl_scene.CHANNELS.get(item["from"], ""), "buttons": [], "kind": "", "seen": True,
                  "files": self._files_of(item), "quote": self._quote_of(item),
                  "marks": self.marks([item["key"], *self._same(item["request_id"], item["role"])])}
                 for item in page["items"] if not self._told_here(item)]
        return {"next": page["next"], "more": page["more"], "items": sorted([*items, *first], key=lambda item: item["at"])}

    def _files_of(self, item):
        if not item["request_id"]:
            return []
        return [file for (files,) in self.db.execute("SELECT files FROM web_talk WHERE rid=? AND role=? AND files<>'[]' ORDER BY seq",
                                                     (item["request_id"], item["role"])).fetchall() for file in json.loads(files)]

    def _quote_of(self, item):
        row = self.db.execute("SELECT quote FROM web_talk WHERE rid=? AND role=? AND quote<>'null' ORDER BY seq",
                              (item["request_id"], item["role"])).fetchone() if item["request_id"] else None
        return json.loads(row[0]) if row else None

    def _told_here(self, item):
        """封存裡她自己開口的那則，這一頁也存了一份（照 app_past.Past._key：差幾秒內、字一樣）。"""
        return item["kind"] == "proactive" and any(text and item["text"].startswith(text.strip()) for (text,) in self.db.execute(
            "SELECT text FROM web_talk WHERE role='her' AND rid='' AND kind IN (?, ?) AND at BETWEEN ? AND ?",
            (FIRST, COPY, item["at"] - app_past.SAME, item["at"] + app_past.SAME)).fetchall())

    def open(self):
        """打開頁面：這一頁最近的（還沒看到的都在裡面），加上別的地方說過的，照時間排；同一輪兩邊都有的只留這一頁的。"""
        new = self.db.execute("SELECT count(*) FROM web_talk WHERE seq>=(SELECT min(seq) FROM web_talk WHERE role='her' AND seen IS NULL)").fetchone()[0]
        live, past = self._rows("ORDER BY seq DESC LIMIT ?", (max(LIVE_MAX, min(new, NEW_MAX)),))[::-1], self.older()
        rids, keys = {row["rid"] for row in live if row["rid"]}, {row["key"] for row in live}
        items = sorted([*(item for item in past["items"] if item["rid"] not in rids and item["key"] not in keys), *live],
                       key=lambda item: item["at"])
        return {"items": items, "next": past["next"], "more": past["more"], "last": self.last(), "mark": self.marked(), **self.status()}

    async def wait_new(self, after, typing, wait, gone, mark=None, pause=None):
        """有新的、哪一則的表情變了（mark：頁面知道到第幾個）、她開始／停下來打字、或「這段先不要記」開關了就回；都沒有就等到時間到。
        pause：頁面知道的那個樣子（沒給就不比）。"""
        turned = lambda: pause is not None and self.pause() != pause  # noqa: E731
        mark = self.marked() if mark is None else mark
        until = time.monotonic() + min(max(0.0, wait), WAIT_MAX)
        while True:
            version, items, status, last = self.version, self.new(after), self.status(), self.marked()
            if items or last != mark or status["typing"] != typing or turned() or time.monotonic() >= until:
                changed = self.db.execute("SELECT DISTINCT key FROM web_marks WHERE seq>? AND seq<=?", (mark, last)).fetchall()
                return {"items": items, "last": items[-1]["seq"] if items else self.last(), "mark": last,
                        "marks": {key: self.marks([key]) for (key,) in changed}, **status}
            while self.version == version and self.status()["typing"] == typing and not turned() and time.monotonic() < until:
                if await gone():
                    return {}
                await asyncio.sleep(TICK)

    def tap(self, ident, key, number):
        """按她給的按鈕：真正要送的字在這裡查，不收頁面傳來的。"""
        row = self.db.execute("SELECT buttons FROM web_talk WHERE key=? AND role='her'", (key,)).fetchone()
        buttons = json.loads(row[0]) if row else []
        if self.db.execute("SELECT 1 FROM web_talk WHERE key=?", ("t" + ident,)).fetchone():
            return True
        if not 0 <= number < len(buttons):
            return False
        return self.say("t" + ident, buttons[number]["say"], buttons[number]["shown"], key)


def _from_app():
    """收檔案的那幾步和 Discord、手機 App 同一份，都在 app 裡；開始時才載入（app 也會載入這支）。"""
    import app  # noqa: PLC0415
    return {"media": app.discord_xl_media, "pending": app.discord_xl_pending, "shots": app.discord_xl_shots, "outbox": discord_media.outbox_root}


def start(db, hooks):
    Live(db, {**_from_app(), **hooks}).start()


def handoff(db, job):
    live = RUN["live"]
    return bool(live) and live.handoff(job)


def restart_note(db, text):
    """重開時他有一則指令沒做完：直接寫進這一頁（app.mark_interrupted，那時 Live 還沒起來）。"""
    init(db)
    with db:
        db.execute("INSERT INTO web_talk (key, role, rid, text, at, kind, seen) VALUES (?, 'her', '', ?, ?, ?, NULL)",
                   ("restart:" + uuid.uuid4().hex, text, time.time(), NOTE))


def help_text():
    """/help：同一份說明，只把「按哪裡」換成這一頁有的。"""
    return line_menu.help_text().replace(xl_app_run.HELP_FROM, "平常不用打指令：直接用講的就好；訊息框旁邊的「選單」點得到全部功能，右上角有設定。").replace(
        "回答下面的按鈕是建議追問，點一下就問。", "")


def stop():
    """關服務時：回還在跑的工作，由 app 一起取消。"""
    live, RUN["live"], transport.WEB_SINK["send"] = RUN["live"], None, None
    return list(live.tasks) if live else []


# ---------- 給頁面用的動作：回 (狀態碼, 內容) ----------
def _whole(value, low=0, high=2 ** 53):
    return value if type(value) is int and low <= value <= high else None


async def act(name, body, gone):
    live = RUN["live"]
    if live is None:
        return 503, {"say": "還沒準備好，等一下再試。"}
    if name == "open":
        return 200, live.open()
    if name == "older":
        return 200, live.older(str(body.get("before") or "")[:40])
    if name == "new":
        after, wait = _whole(body.get("after")), _whole(body.get("wait", 0), 0, WAIT_MAX)
        return (400, {}) if after is None or wait is None else (200, await live.wait_new(after, bool(body.get("typing")), wait, gone, _whole(body.get("mark")),
                                                                                                    body["pause"] if isinstance(body.get("pause"), dict) else None))
    if name == "pause":
        store, on = live.hooks["pause"]() if live.hooks.get("pause") else None, body.get("on")
        if store is None or not isinstance(on, bool):
            return (400, {}) if store else (503, {"say": "還沒準備好，等一下再試。"})
        return 200, {"pause": store.set(on)}
    if name == "seen":
        upto = _whole(body.get("upto"))
        return (400, {}) if upto is None else (200, live.saw(upto) or {})
    if name == "react":
        key, emoji, on = body.get("key"), body.get("emoji"), body.get("on")
        if not isinstance(key, str) or not isinstance(emoji, str) or not isinstance(on, bool) or not xl_react.EMOJI.fullmatch(emoji):
            return 400, {}
        marks = live.react(key[:KEY_MAX], emoji, on)
        return (200, {"marks": marks}) if marks else (400, {"say": "這一句按不了表情。"})
    ident = str(body.get("id") or "")
    if not IDENT.fullmatch(ident):
        return 400, {}
    if name == "menu":
        return 200, {"ok": live.say("t" + ident, line_menu.MENU_PANEL, "選單")}
    if name == "tap":
        number = _whole(body.get("n"))
        ok = number is not None and live.tap(ident, str(body.get("key") or ""), number)
        return 200, {"ok": bool(ok), **({} if ok else {"say": "這顆按鈕已經按過了。"})}
    text, files = body.get("text"), body.get("files") or []
    quote = body.get("quote")
    if not isinstance(text, str) or not isinstance(files, list) or not isinstance(quote, (str, type(None))):
        return 400, {}
    text = text.replace("\x01", "").strip()  # \x01 開頭的是按鈕和附件專用，打字打不出來
    if not text and not files:
        return 400, {"say": "沒有字。"}
    if len(text) > TEXT_MAX:
        return 400, {"say": f"太長了，一次最多 {TEXT_MAX} 個字。"}
    if len(files) > FILES_MAX:
        return 400, {"say": xl_app.TOO_MANY}
    kept = live.take(files)
    if kept is None:
        return 400, {"say": "檔案不在電腦上了，要重新附一次。"}
    say = discord_media.MEDIA_PREFIX + json.dumps({"src": CHANNEL, "caption": text, "items": [
        {"file": file["id"], **{name: file[name] for name in ("name", "mime", "size")}} for file in kept]}, ensure_ascii=False) if kept else text
    live.say("m" + ident, say, text, files=kept, quote=live.find(quote[:KEY_MAX]) if quote else None)  # m 開頭＝他自己打的（XlChannel._typed）
    return 200, {"ok": True}


# ---------- 檔案（內容不是 JSON，另外兩個網址） ----------
async def put(ident, name, mime, data):
    """他選的一個檔。data 是 None＝太大。同一個編號再傳一次還是同一個檔。"""
    live = RUN["live"]
    if live is None:
        return 503, {"say": "還沒準備好，等一下再試。"}
    if not IDENT.fullmatch(ident):
        return 400, {}
    name = discord_media.safe_name(name)
    if data is None:
        guard_events.note("app_too_large", "file", "block", "web_chat")
        return 400, {"say": f"「{name}」太大了，一個最多 {FILE_MAX // 1024 // 1024} MB。"}
    if not data:
        return 400, {"say": f"「{name}」是空的，沒有收。"}
    try:
        return 200, await asyncio.to_thread(live.keep, HIS + ident, name, mime, data)
    except (OSError, sqlite3.Error) as exc:
        LOG.warning("web upload not kept (%s)", type(exc).__name__)
        return 503, {"say": "電腦存不進去，等一下再試。"}


async def get(ident):
    """一個檔的內容和種類；沒有回 None。只拿得到檔案倉裡有編號的，圖以外的一律當成要下載的資料。"""
    live = RUN["live"]
    found = live and await asyncio.to_thread(live.store.file, ident)
    if not found:
        return None
    data = await asyncio.to_thread(Path(found[0]).read_bytes)
    return data, xl_postcard._mime(data) or "application/octet-stream"  # noqa: SLF001

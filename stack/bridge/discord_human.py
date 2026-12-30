"""Discord 上更像真人——他回覆哪一句、他按了什麼表情、她自己選的表情。

這裡只放「事實」的收與帶：
- 他用「回覆」指某一句（message.reference）→ 下一輪的【現場】帶那句原文和誰說的；抓不到就寫抓不到。
- 他對她的話按（或拿掉）表情 → 記下來，下一輪和閒時醒來各帶一次；按表情本身不叫大腦。
- 她在回覆裡寫的表情標記 → 由 xl_turn.finish 抽出來存這裡，送完那則再按到他的訊息上。
她要不要用表情、要不要提這些事，這裡沒有任何次數、冷卻或格式要求。

Discord 標了年齡限制的頻道一律不收，引用指到那裡也不抓：只看頻道的標記，不看文字。擋下記 guard_events（規則名＋類型，不記內容）。

來源：
- 讀 message.reference：改寫自 llmcord（https://github.com/jakobdylanc/llmcord，MIT，Copyright (c) 2024 jakobdylanc，
  commit 706d217ebc7e670889705ec648990989ed1516b7，llmcord.py）。
- 表情比對（去掉 U+FE0F）、加 +1／拿掉 −1、忽略自己按的、隱藏標記：改寫自 dsh-discord-cyberfriend
  （https://github.com/puffdog-git/dsh-discord-cyberfriend，MIT，Copyright (c) 2026 puffdog-git，commit 8c452aff，
  src/reactions.js、src/persona.js）。
- 送出後沒有結論：discord_confirm.py。
授權全文見 stack/third_party/NOTICES.md。
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import types

import discord_confirm
import discord_outbox
import discord_routes
import guard_events
import app_phone
import his_acts
import pet_touch
import xl_channel
import xl_react
import xl_work
from xl_react import take_marks  # noqa: F401  # 測試從這裡拿

LOG = logging.getLogger("line_bridge")

QUOTE_CAP = 300        # 引用的那句最多帶這麼多字（【現場】總共 2000 字，還要放別的）
SAID_CAP = 30          # 一口氣傳好幾則時，指出「他說哪句的時候」引用的
FETCH_TIMEOUT = 3.0    # 被引用的訊息不在手上、要問 Discord 時最多等幾秒
DESK_AGAIN = 1800.0    # 他在電腦上做的事沒變時，隔多久再提一次
KEEP = 7 * 86400.0     # 兩張小表留幾天
QUOTE_HEAD = "他這句是用「回覆」"  # xl_turn.FACT_HEADS 認這個開頭，併訊息時把引用一起帶過去
REACT_CAP = 60         # 他按在哪句上：那句最多帶這麼多字
REACT_LINES = 6        # 一次最多講幾句話上的表情（最近的）
# 怎麼按表情：每則都附，xl-host 一段對話只說一次（xl_notes.take_ways）。只說做法，不規定什麼時候用、用哪個。
REACT_GUIDE = "[表情:emoji] 寫在回覆裡，會變成按在他這則訊息上的表情，不會出現在文字裡；整則只寫這個，就是只按表情、不打字。"
REACT_DISCORD = ("想在他這則訊息上按 Discord 表情，就在回覆裡寫 [表情:你選的 emoji]，它會變成按上去的表情，不會出現在文字裡；"
                 "只按表情不打字也可以。")  # Discord 和 line_pet_act.NOTE 一起量的那一句


def _id(item):
    value = getattr(item, "id", None)
    return str(value) if value is not None else ""


def clip(text, cap):
    text = " ".join(str(text or "").split())
    return text if len(text) <= cap else text[:cap].rstrip() + "…（後面還有，太長截掉了）"


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS dc_quotes (event_id TEXT PRIMARY KEY, chat TEXT NOT NULL, "
               "sender TEXT NOT NULL, who TEXT NOT NULL, text TEXT NOT NULL, state TEXT NOT NULL, "
               "at REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0)")


# ---------- 引用 ----------
def excerpt(message):
    """一則 Discord 訊息的文字：內文，沒有內文就看嵌入卡片；只有附件就說只有附件。"""
    text = getattr(message, "content", "") or ""
    if not isinstance(text, str) or not text.strip():
        text = ""
        for embed in getattr(message, "embeds", None) or ():
            text = str(getattr(embed, "title", None) or "") + " " + str(getattr(embed, "description", None) or "")
            if text.strip():
                break
    if not text.strip():
        files = [str(getattr(a, "filename", "") or "檔案") for a in getattr(message, "attachments", None) or ()]
        text = f"（沒有文字，只有附件：{'、'.join(files[:4])}）" if files else ""
    return clip(text, QUOTE_CAP)


def speaker(message, bot_id, is_owner):
    author = getattr(message, "author", None)
    author_id = _id(author)
    if author_id and bot_id and author_id == str(bot_id):
        return "你"
    if author_id and is_owner(author_id):
        return "他自己"
    name = clip(getattr(author, "display_name", None) or getattr(author, "name", None) or "", 20)
    return f"別人（{name}）" if name else "別人"


async def read_quote(message, *, bot_id=None, is_owner=lambda _id: False, skip=lambda _cid, _channel: False,
                     timeout=FETCH_TIMEOUT):
    """他這則用「回覆」指著哪一句：回 {"state","who","text"}；不是回覆就回 None。永遠不丟例外。
    state：ok／gone（被刪、沒權限、逾時）／skipped（標了年齡限制的頻道，不抓）。"""
    ref = getattr(message, "reference", None)
    target = str(getattr(ref, "message_id", None) or "")
    if ref is None or not target:
        return None
    here = _id(getattr(message, "channel", None))
    there = str(getattr(ref, "channel_id", None) or here)
    if there != here:
        if skip(there, None):  # 先看頻道，內容不去抓
            guard_events.note("dc_quote_age_limited", "age_limited_channel", action="block", where="discord_human.read_quote")
            return {"state": "skipped", "who": "", "text": ""}
    source = getattr(ref, "resolved", None)
    if source is None or not hasattr(source, "author"):  # 沒帶、或是 DeletedReferencedMessage
        source = getattr(ref, "cached_message", None)
    if source is None:
        fetch = getattr(getattr(message, "channel", None), "fetch_message", None)
        if there != here or not callable(fetch):
            return {"state": "gone", "who": "", "text": ""}
        try:
            source = await asyncio.wait_for(fetch(int(target)), timeout)
        except Exception as exc:  # noqa: BLE001 - NotFound／Forbidden／HTTPException／逾時：都是抓不到
            LOG.info("discord quoted message not readable (%s)", type(exc).__name__)
            return {"state": "gone", "who": "", "text": ""}
    text = excerpt(source)
    who = speaker(source, bot_id, is_owner)
    return {"state": "ok", "who": who, "text": text} if text else {"state": "gone", "who": who, "text": ""}


def save_quote(db, event_id, chat, sender, quote, now):
    try:
        with db:
            init(db)
            db.execute("DELETE FROM dc_quotes WHERE at<?", (now - KEEP,))
            db.execute("INSERT OR REPLACE INTO dc_quotes (event_id, chat, sender, who, text, state, at, used) "
                       "VALUES (?,?,?,?,?,?,?,0)", (str(event_id), str(chat), str(sender), quote["who"], quote["text"],
                                                    quote["state"], now))
    except sqlite3.Error as exc:
        LOG.warning("discord quote not saved (%s)", type(exc).__name__)


def quote_line(row, said=""):
    """一行事實。said：一口氣好幾則時，是講哪句的時候引用的。"""
    head = (f"他說「{said}」那句是用「回覆」" if said else QUOTE_HEAD)
    if row["state"] == "skipped":
        return head + "指著另一個頻道的一句話，那個頻道標了年齡限制、這裡不收，所以看不到是哪一句。"
    if row["state"] != "ok":
        return head + "指著先前的一句話，但那句抓不到（可能刪掉了），所以不知道是哪一句。"
    return head + f"指著{row['who']}說過的這句：「{row['text']}」"


def is_quote(line):
    """這一行是不是 quote_line 寫的（他用「回覆」指著哪一句）。"""
    return "是用「回覆」指著" in str(line or "")


def _quoted(db, event_id, chat, sender):
    init(db)
    rows = db.execute(
        "SELECT q.event_id, q.who, q.text, q.state, j.status, j.prompt FROM dc_quotes q LEFT JOIN jobs j "
        "ON j.channel=? AND j.event_id=q.event_id WHERE q.used=0 AND q.chat=? AND q.sender=? "
        "ORDER BY q.at", (chat if chat in ("app", "web") else "discord", str(chat), str(sender))).fetchall()
    return [r for r in rows if r[0] == event_id or (r[4] == "merged" and (chat in ("app", "web") or _older(r[0], event_id)))]


def quotes_other(db, event_id, chat, sender, text) -> bool:
    """他這則用「回覆」指著的，是不是 text（她那張待確認清單的泡泡）以外的訊息。沒有用「回覆」就不是；讀不到當成是。"""
    def flat(value):
        return "".join(str(value or "").split())
    try:
        return any(r[1] != "你" or r[3] != "ok" or flat(r[2]).split("…（後面還有")[0] not in flat(text)
                   for r in _quoted(db, str(event_id), chat, sender))
    except sqlite3.Error as exc:
        LOG.warning("discord quotes not read (%s)", type(exc).__name__)
        return True


def take_quotes(db, event_id, chat, sender):
    """這一輪要帶的引用：這則的，加上已經併進這則的前幾則（jobs.status='merged'）。帶過就標記，不再帶第二次。"""
    event_id = str(event_id)
    try:
        picked = _quoted(db, event_id, chat, sender)
        if picked:
            with db:
                db.executemany("UPDATE dc_quotes SET used=1 WHERE event_id=?", [(r[0],) for r in picked])
    except sqlite3.Error as exc:
        LOG.warning("discord quotes not read (%s)", type(exc).__name__)
        return []
    many = len(picked) > 1 or any(r[0] != event_id for r in picked)
    lines = []
    for r in picked:
        said = clip(r[5], SAID_CAP).replace("…（後面還有，太長截掉了）", "…") if many and r[0] != event_id else ""
        lines.append(quote_line({"who": r[1], "text": r[2], "state": r[3]}, said))
    return lines


def _older(a, b):
    """Discord ID 是雪花：數字小＝比較早。"""
    a, b = str(a)[1:], str(b)[1:]
    return a.isdecimal() and b.isdecimal() and int(a) <= int(b)


# ---------- 他按的表情 ----------
def init_reactions(db):
    """told／told_idle：聊天會話、閒時會話各說一次。op：add＝按著；back＝按了又拿掉（她沒看到按）；off＝拿掉先前那個。"""
    db.execute("CREATE TABLE IF NOT EXISTS dc_reactions (message_id TEXT NOT NULL, emoji TEXT NOT NULL, "
               "sender TEXT NOT NULL, chat TEXT NOT NULL, said TEXT NOT NULL, op TEXT NOT NULL, at REAL NOT NULL, "
               "told INTEGER NOT NULL DEFAULT 0, told_idle INTEGER NOT NULL DEFAULT 0, "
               "PRIMARY KEY (message_id, emoji, sender))")


def emoji_name(emoji):
    """PartialEmoji → 字：一般 emoji 去掉 U+FE0F；伺服器自訂的用 :名字:。"""
    name = str(getattr(emoji, "name", None) or "").replace("\uFE0F", "").strip()
    return f":{name}:" if name and getattr(emoji, "id", None) else name


async def note_reaction(db, payload, added, *, client, bot_id, sender, now, timeout=FETCH_TIMEOUT):
    """他在她的話上按／拿掉表情 → 記一列。按在別人的話上不記；回記了沒有。永遠不丟例外。"""
    emoji, message_id = emoji_name(getattr(payload, "emoji", None)), str(payload.message_id)
    author = getattr(payload, "message_author_id", None)
    if not emoji or (author is not None and str(author) != str(bot_id)):
        return False
    try:
        init_reactions(db)
        row = db.execute("SELECT said, op, told, told_idle FROM dc_reactions WHERE message_id=? AND emoji=? AND sender=?",
                         (message_id, emoji, sender)).fetchone()
        known = row or db.execute("SELECT said FROM dc_reactions WHERE message_id=? LIMIT 1", (message_id,)).fetchone()
        said = known[0] if known else None
        text = ""
        if said is None:
            source = next((m for m in getattr(client, "cached_messages", None) or () if _id(m) == message_id), None)
            channel = client.get_channel(int(payload.channel_id)) if source is None and client is not None else None
            if source is None and callable(getattr(channel, "fetch_message", None)):
                try:
                    source = await asyncio.wait_for(channel.fetch_message(int(message_id)), timeout)
                except Exception as exc:  # noqa: BLE001 - 被刪、沒權限、逾時：照記，只是不知道是哪句
                    LOG.info("discord reacted message not readable (%s)", type(exc).__name__)
            if source is not None and _id(getattr(source, "author", None)) != str(bot_id):
                return False
            if source is None and author is None:
                return False  # 拿掉、又查不到那則：不知道是不是她的話，不亂記
            text = excerpt(source) if source is not None else ""
        store_reaction(db, message_id, emoji, sender, str(payload.channel_id), text, added, now)
        return True
    except (sqlite3.Error, ValueError, TypeError) as exc:
        LOG.warning("discord reaction not noted (%s)", type(exc).__name__)
        return False


def store_reaction(db, message_id, emoji, sender, chat, text, added, now):
    """記一列，兩邊都還沒說過。text：那則說了什麼（只留前面一點；這則以前記過就用記過的）。App 的也記在這裡，message_id 是它的 key。"""
    init_reactions(db)
    row = db.execute("SELECT op, told FROM dc_reactions WHERE message_id=? AND emoji=? AND sender=?",
                     (message_id, emoji, sender)).fetchone()
    known = db.execute("SELECT said FROM dc_reactions WHERE message_id=? LIMIT 1", (message_id,)).fetchone()
    said = known[0] if known else clip(text, REACT_CAP).replace("…（後面還有，太長截掉了）", "…")
    # 沒看過「按了」的那邊，說成按了又拿掉
    op = "add" if added else "back" if row and row[0] == "add" and not row[1] else "off"
    with db:
        db.execute("DELETE FROM dc_reactions WHERE at<?", (now - KEEP,))
        db.execute("INSERT OR REPLACE INTO dc_reactions VALUES (?,?,?,?,?,?,?,0,0)",
                   (message_id, emoji, sender, chat, said, op, now))
    mine = f"{his_acts.ME}說的「{his_acts.clip(said)}」" if said else f"{his_acts.ME}的一則訊息"
    his_acts.note(db, sender, f"對{mine}按了 {emoji}" if added else f"把對{mine}按的 {emoji} 拿掉了", now, kind="react")


def reaction_facts(db, sender, now, *, idle=True):
    """還沒說過的表情，一句話一行。idle=True 給閒時醒來（xl_idle.wake_facts）；聊天那邊用 idle=False。"""
    col = "told_idle" if idle else "told"
    try:
        init_reactions(db)
        rows = db.execute(f"SELECT message_id, emoji, said, op FROM dc_reactions WHERE sender=? AND {col}=0 "
                          "AND at>? ORDER BY at", (sender, now - KEEP)).fetchall()
        if rows:
            with db:
                db.execute(f"UPDATE dc_reactions SET {col}=1 WHERE sender=? AND {col}=0", (sender,))
    except sqlite3.Error as exc:
        LOG.warning("discord reactions not read (%s)", type(exc).__name__)
        return []
    groups = {}
    for message_id, emoji, said, op in rows:
        groups.setdefault((message_id, op), [said, []])[1].append(emoji)
    lines = []
    for (_mid, op), (said, emojis) in list(groups.items())[-REACT_LINES:]:
        what, tail = (f"說的「{said}」", "。") if said else ("的一則訊息", "（那則抓不到內容）。")
        picked = " ".join(emojis)
        if op == "off":
            lines.append(f"他把對你{what}按的 {picked} 拿掉了{tail}")
        else:
            lines.append(f"他對你{what}按了 {picked}{' 又拿掉' if op == 'back' else ''}{tail}")
    return lines


# ---------- 通道 ----------
class HumanChannel(xl_channel.XlChannel):
    """xl_channel 加上「他回覆哪一句」這些事實。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stats.setdefault("reacted", 0)  # 少了這兩格，按成功也會被記成「略過」
        self.stats.setdefault("react_failed", 0)
        self._desk_told = {}  # sender → (上次帶的那句, 時間)
        self._lost = None  # 這個泡泡送出後沒有結論：{lost, text, rest}
        self._key = ""  # 正在送的泡泡在 ob_outbox 的鍵

    def _hint(self, state, text, note="") -> str:
        base = super()._hint(state, text, note)
        if not self.scene:
            return base
        try:
            lines = self.human_lines(state)
        except Exception as exc:  # noqa: BLE001 - 少帶事實也要照常回話
            LOG.warning("discord human facts skipped (%s)", type(exc).__name__)
            lines = []
        return "\n".join(part for part in (*lines, base) if part)

    def _points_elsewhere(self, state) -> bool:
        return quotes_other(self.db, state["event_id"], state["reply"], state["sender"],
                            self._listed.get(state["sender"]))

    def human_lines(self, state):
        return [*take_quotes(self.db, state["event_id"], state["reply"], state["sender"]),
                *reaction_facts(self.db, state["sender"], self.clock(), idle=False),
                *pet_touch.facts(self.db, state["sender"], self.clock(), idle=False),
                *his_acts.facts(self.db, state["sender"], self.clock(), idle=False),
                *app_phone.facts(self.db, self.clock(), state["sender"]),
                self.desk_line(state["sender"]), self.act_hint(state["sender"]),
                self.react_guide(state["sender"])]

    def desk_line(self, sender):
        """他在電腦上做什麼。同一句不每輪重複：變了、或隔了半小時才再帶。"""
        import line_pet_worker  # noqa: PLC0415 - 桌寵那條沒載入時不必先付這個成本
        line = line_pet_worker.desk_fact(sender)
        told, at = self._desk_told.get(sender, ("", 0.0))
        now = self.clock()
        if not line or (line == told and now - at < DESK_AGAIN):
            return ""
        self._desk_told[sender] = (line, now)
        return line


    # --- 送出後沒有結論（discord_confirm） ---
    async def _send(self, job, text, **kwargs):
        """查過、確定沒送到 → not_sent（照原本交給重試）；查不到結果 → 還是 unknown，但排著等下次再查。"""
        self._lost = None
        ok, result = await super()._send(job, text, **kwargs)
        lost = None if ok else discord_confirm.take_lost()
        if lost is not None:
            left, rest = discord_confirm.remaining(text, lost)
            self._lost = {"lost": lost, "text": left, "rest": rest}
            result = "not_sent" if lost["verdict"] == discord_confirm.MISSING else "unknown"
        return ok, result

    async def deliver(self, item):
        self._key = item["key"]
        result = await super().deliver(item)
        if self._lost is not None:  # xl-host 沒把字交回來（unknown、或回報太晚）：自己排，下次先查再決定
            self._retry(item.get("sender"), [], item.get("request_id") or "")
        return result

    def _retry(self, sender, texts, request_id=""):
        held, self._lost = self._lost, None
        if held is None or self.hold is None:
            return super()._retry(sender, texts, request_id)
        tail = list(texts) if held["lost"]["verdict"] == discord_confirm.UNSURE else list(texts[1:])

        def join(head):
            return "\n\n".join(part for part in (head, *tail) if part)
        if not join(held["text"]):  # 只有附件、沒有字：重試佇列只存字，沒東西可排
            return None
        try:
            discord_outbox.queue(types.SimpleNamespace(db=self.db, hold=self.hold), sender, "chat", join(held["text"]),
                                 xl_work.kind_for(request_id) if request_id else "", lost=held["lost"],
                                 rest=join(held["rest"]), ob_key=self._key)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("discord unsure message not queued (%s)", type(exc).__name__)
        return None

    # --- 她按的表情 ---
    def react_on(self, sender):
        return self.react is not None and discord_routes.setting(self.db, sender, "discord_react") == "開"

    def act_hint(self, sender):
        """他看得到她的身體（桌寵、手機房間）→ 記號怎麼寫、挑得到什麼（xl-host 一段對話說一次）。"""
        if self.act_note is None:
            return ""
        try:
            return self.act_note(sender) or ""
        except Exception as exc:  # noqa: BLE001 - 只是加分，少這一行照樣回話
            LOG.info("pet act note skipped (%s)", type(exc).__name__)
            return ""

    def react_guide(self, sender):
        return "" if not self.react_on(sender) else REACT_DISCORD if self.channel == "discord" else REACT_GUIDE

    async def _maybe_react(self, state, reply_ch):
        """送完最後一個泡泡（或這輪只按表情沒打字）：把她選的表情按上去。"""
        marks = xl_react.take_marks(self.db, state["rid"]) if state else []
        if not marks:
            return
        sender, room = state.get("sender"), str(reply_ch or state.get("reply") or "")
        if not self.react_on(sender) or self._settings_room(state) \
                or discord_routes.is_excluded_reaction_room(self.db, sender, room):
            return
        for event_id, emoji in marks:
            if event_id.startswith("m") and event_id[1:].isdecimal():
                try:
                    self.stats["reacted" if await self.react(room, event_id[1:], emoji) else "react_failed"] += 1
                except Exception as exc:  # noqa: BLE001 - 按不上去不影響回覆
                    LOG.info("her reaction skipped (%s)", type(exc).__name__)

    async def close(self, rid):
        await self._maybe_react(self.jobs.get(rid), None)
        await super().close(rid)

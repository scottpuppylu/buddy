"""一則訊息送出去、Discord 卻沒回應時，先看頻道裡有沒有那一則，再決定要不要重送。

以前「不知道送到沒」有兩種下場：她回他的話記成 unknown、後面不再管；她主動說的被當成沒送到，
幾分鐘後用新的 nonce 再送一次（其實送到了就變成兩次）。現在包住送 Discord 用的 http（wrap）：
- 沒回應（讀取逾時、連線中途斷）→ 查頻道最近的訊息：
  present：有 → 補上那則的 id，當成送到，後面的照常接著送；
  missing：查得到清單、裡面沒有 → 同一個 nonce 再送一次；還是沒有就交給 discord_outbox；
  unsure ：查詢本身失敗（或看不到歷史訊息）→ 不重送，記 log，下次重試的時候再查。
- 交給 discord_outbox 的每一則都帶著「當時送的是什麼、什麼時候」（discord_unsure 表），重試前先查一次，確定沒有才送。

「是不是那一則」只看四件事：她自己（bot）發的、內容一樣、在這次開始送之後、沒有被前面別則認領過。
所以他剛好打一樣的字不算，她真的想說兩次也不會被當成同一則。

唯一的硬擋：unsure 的那一則不重送。目的＝同一句不送兩次；只擋「沒回應、而且查不到結果」的那一則，
Discord 明白拒絕、根本沒連上的照原本的重試，不經過這裡。擋下時記 guard_events（discord_unsure，不記內容）。

來源：addozhang/dsh-discord（https://github.com/addozhang/dsh-discord，MIT）src/application/reconcile-deliveries.ts：
對 unknown 的送出做一次有上限的查詢，present／missing／unknown 三種結果，查不到就留到下一輪。它手上有訊息 id；
我們逾時那一刻沒有 id，改成查最近訊息比對；「確定沒有才重送」是我們加的。授權全文見 stack/third_party/NOTICES.md。
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import sqlite3
import time
from collections import deque
from email.utils import parsedate_to_datetime

import httpx

import guard_events

LOG = logging.getLogger("buddy.discord_confirm")

PRESENT, MISSING, UNSURE = "present", "missing", "unsure"
SETTLE = 2.0         # 沒回應之後等幾秒再查（Discord 可能還在處理）
LOOK_TIMEOUT = 8.0
AGAIN_TIMEOUT = 12.0  # 再送一次時最多等幾秒：整段要趕在 xlh_ack_timeout（60 秒）之前有結果
SLACK = 3.0          # 時間比對留幾秒（Date 標頭只到秒）
LOOK_LIMIT = 100     # 一次查幾則（Discord 上限）
KEEP = 86400.0       # 查了一天還是不知道：記 log，不再追，也不送
EPOCH_MS = 1420070400000

ME = None            # bot 自己的使用者 ID（discord_gateway.on_ready 填）；還不知道就認「機器人發的」
CLAIMED = {}         # 頻道 → 已經對上的訊息 id（別則不能再拿來當自己的）
LOST = contextvars.ContextVar("discord_confirm_lost", default=None)  # 這一次送出沒有結論的那一則

sleep = asyncio.sleep  # 測試換成假的

# 沒有寫出去就失敗的（連不上、連線池滿）不在這裡：那種確定沒送到，照原本的重試。
NO_ANSWER = (httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError, httpx.CloseError,
             httpx.RemoteProtocolError)


class Unconfirmed(Exception):
    """送出後沒有結論。不繼承 httpx.HTTPError：transport 改「處理中…」失敗時會接住它另發一則，那就變兩則了。"""

    def __init__(self, lost):
        super().__init__(lost["verdict"])
        self.lost = lost


def fingerprint(message) -> str:
    """同一則訊息送出去和查回來要一樣：有字就比字（Discord 會去掉頭尾空白）；沒字比附件數和卡片內容。"""
    content = str(message.get("content") or "").strip()
    if content:
        raw = "t:" + content
    else:
        cards = [str(card.get("title") or "") + "\n" + str(card.get("description") or "")
                 for card in message.get("embeds") or () if isinstance(card, dict)]
        raw = f"f:{len(message.get('attachments') or ())}:" + "\n".join(card.strip() for card in cards)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def claim(address, message_id):
    if message_id:
        CLAIMED.setdefault(str(address), deque(maxlen=300)).append(str(message_id))


def _ahead(response) -> float:
    """Discord 的鐘比這台快幾秒（看回應的 Date 標頭）；沒有標頭當作一樣。"""
    try:
        return parsedate_to_datetime(response.headers["date"]).timestamp() - time.time()
    except (KeyError, TypeError, ValueError):
        return 0.0


def _snowflake(seconds) -> int:
    return max(0, int(seconds * 1000) - EPOCH_MS) << 22


def _hers(message) -> bool:
    author = message.get("author") or {}
    if message.get("webhook_id"):
        return False
    return str(author.get("id")) == str(ME) if ME else bool(author.get("bot"))


async def look(http, url, headers, lost):
    """查一次。回 (present／missing／unsure, 訊息 id)。url＝…/channels/<id>/messages。"""
    async def get(path="", **params):
        return await http.request("GET", url + path, headers=headers, params=params, timeout=LOOK_TIMEOUT)
    try:
        if lost.get("message_id"):  # 改的是已經在的那一則（「處理中…」）：直接看那一則現在寫什麼
            response = await get("/" + lost["message_id"])
            if response.status_code == 404:
                return MISSING, ""
            if response.status_code != 200:
                return UNSURE, ""
            return (PRESENT, lost["message_id"]) if fingerprint(response.json()) == lost["key"] else (MISSING, "")
        response = await get(limit=LOOK_LIMIT)
        rows = response.json() if response.status_code == 200 else None
        if not rows:  # 整個頻道是空的＝沒有「讀取訊息歷史」權限（Discord 回空清單）：不知道，不是沒有
            return UNSURE, ""
        first = _snowflake(lost["since"] + _ahead(response) - SLACK)
        if len(rows) >= LOOK_LIMIT and min(int(r["id"]) for r in rows) > first:  # 隔很久才查：從那時候開始看
            response = await get(limit=LOOK_LIMIT, after=str(first))
            if response.status_code != 200:
                return UNSURE, ""
            rows = response.json()
        taken = CLAIMED.get(str(lost["address"]), ())
        for row in sorted(rows, key=lambda r: int(r["id"])):
            if (int(row["id"]) > first and _hers(row) and fingerprint(row) == lost["key"]
                    and str(row["id"]) not in taken):
                return PRESENT, str(row["id"])
        return MISSING, ""
    except Exception as exc:  # noqa: BLE001 - 查不到結果就是不知道，不能猜成沒送到
        LOG.info("discord lookup failed (%s)", type(exc).__name__)
        return UNSURE, ""


class Http:
    """包住送 Discord 的 http：一次送出（可能好幾則）用一個。只管「發訊息」和「改訊息的字」，其他原樣交過去。"""

    def __init__(self, http):
        self._http = http
        self.posted = []  # 這次已經確定送到的內容（長文切好幾則時，知道送到哪裡）

    def __getattr__(self, name):
        return getattr(self._http, name)

    async def request(self, method, url, **kwargs):
        base, _, message_id = str(url).partition("/messages")
        message_id = message_id.strip("/")
        payload = self._payload(method, message_id, kwargs)
        if payload is None:
            return await self._http.request(method, url, **kwargs)
        address, url_list = base.rsplit("/", 1)[-1], base + "/messages"
        lost = {"address": address, "since": time.time(), "key": fingerprint(payload), "message_id": message_id,
                "content": str(payload.get("content") or ""), "posted": self.posted, "verdict": UNSURE}
        for again in (False, True):
            if again:
                kwargs["timeout"] = min(AGAIN_TIMEOUT, kwargs.get("timeout") or AGAIN_TIMEOUT)
            try:
                response = await self._http.request(method, url, **kwargs)
            except NO_ANSWER as exc:
                reason = type(exc).__name__
            except httpx.HTTPError:
                if not again:
                    raise  # 根本沒送出去：照 transport 原本的重試
                reason = "second_try"
            else:
                self._sent(address, lost, response)
                return response
            await sleep(SETTLE)
            verdict, found = await look(self._http, url_list, kwargs.get("headers"), lost)
            LOG.info("discord %s no answer (%s); looked: %s", method, reason, verdict)
            if verdict == PRESENT:
                response = httpx.Response(200, json={"id": found, "channel_id": address},
                                          request=httpx.Request(method, url))
                self._sent(address, lost, response)
                return response
            lost["verdict"] = verdict
            if verdict == UNSURE:
                break
        if lost["verdict"] == UNSURE:
            LOG.warning("discord message unsure: no answer and the lookup failed; not sent again until a lookup works")
            guard_events.note("discord_unsure", "held", action="block", where="discord_confirm")
        LOST.set(lost)
        raise Unconfirmed(lost)

    @staticmethod
    def _payload(method, message_id, kwargs):
        """要確認的才回 payload：發一則（POST …/messages），或改某一則的字（PATCH，只改按鈕的不算）。"""
        if not ((method == "POST" and not message_id) or (method == "PATCH" and message_id.isdecimal())):
            return None
        payload = kwargs.get("json")
        if payload is None:
            try:
                payload = json.loads((kwargs.get("data") or {}).get("payload_json") or "null")
            except (AttributeError, TypeError, ValueError):
                payload = None
        if not isinstance(payload, dict) or (method == "PATCH" and "content" not in payload):
            return None
        return payload

    def _sent(self, address, lost, response):
        if not 200 <= response.status_code < 300:
            return
        self.posted.append(lost["content"])
        try:
            claim(address, response.json().get("id"))
        except (AttributeError, ValueError):
            pass


def wrap(http):
    """送一次訊息前叫：清掉上一次的結果，回包好的 http（None 就 None）。"""
    LOST.set(None)
    return None if http is None else Http(http)


def take_lost():
    """剛剛那次送出沒有結論的那一則（只拿一次）；有結論、或根本不是這種失敗就是 None。"""
    lost = LOST.get()
    LOST.set(None)
    return lost


# ---------- 長文只送剩下的 ----------
def remaining(text, lost):
    """原文裡還沒確定送到的部分：(從沒結論的那一則開始, 那一則之後)。
    送出去的字可能先遮過金鑰、或改過系統通知的說法，所以三種寫法都試；都對不上就整份算同一則。"""
    import discord_routes  # noqa: PLC0415
    import line_guard  # noqa: PLC0415
    text, content = str(text or ""), lost["content"].strip()
    for version in (lambda t: t, line_guard.redact_outgoing, lambda t: discord_routes.copy(line_guard.redact_outgoing(t))):
        whole, at = version(text), 0
        for piece in (*lost["posted"], content):
            start = whole.find(piece.strip(), at)
            if start < 0:
                break
            at = start + len(piece.strip())
        else:
            if content:
                return whole[start:].strip(), whole[at:].strip()
    return text, ""


# ---------- 重試前先查（discord_outbox 用） ----------
def init(db):
    """沒有結論、等著再查的那幾則（outbox_id＝discord_outbox 的列）。只存指紋，不存內容；rest 是後面還沒送的字。"""
    db.execute("CREATE TABLE IF NOT EXISTS discord_unsure (outbox_id INTEGER PRIMARY KEY, address TEXT NOT NULL, "
               "key TEXT NOT NULL, message_id TEXT NOT NULL DEFAULT '', since REAL NOT NULL, rest TEXT NOT NULL DEFAULT '', "
               "ob_key TEXT NOT NULL DEFAULT '')")


def mark(db, outbox_id, lost, rest="", ob_key=""):
    init(db)
    db.execute("INSERT OR REPLACE INTO discord_unsure (outbox_id, address, key, message_id, since, rest, ob_key) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)", (outbox_id, str(lost["address"]), lost["key"], lost["message_id"],
                                                lost["since"], rest, ob_key))


def unmark(db, outbox_id):
    try:
        db.execute("DELETE FROM discord_unsure WHERE outbox_id=?", (outbox_id,))
    except sqlite3.OperationalError:  # 還沒有這張表
        pass


def marked(db, outbox_id):
    try:
        row = db.execute("SELECT address, key, message_id, since, rest, ob_key FROM discord_unsure WHERE outbox_id=?",
                         (outbox_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(zip(("address", "key", "message_id", "since", "rest", "ob_key"), row)) if row else None


async def look_again(http, channel, lost):
    """排程重試時再查一次。"""
    import transport  # noqa: PLC0415
    if http is None or channel is None or not getattr(channel, "token", ""):
        return UNSURE
    verdict, found = await look(http, f"{transport.DISCORD_API}/channels/{lost['address']}/messages",
                                transport.DiscordTransport(channel).headers(), lost)
    if verdict == PRESENT:
        claim(lost["address"], found)
    return verdict

"""她主動說的話怎麼送到手機 App（設定「主動訊息和通知送哪邊」）。

- 「Discord＋App」（試用期預設）：兩邊都寫；記帳只記 Discord 那一筆。
- 「App」：先送 App；手機在「App 沒收到時，幾分鐘後改由 Discord 補送」那麼久沒說收到（ack），同一則才由 Discord 補送一次。
  App 沒開、門口或通道掛掉、還沒配對、standby 開著：不等，直接走 Discord 原本那條路。
- 系統通知（花費、備份、工作做完…）照舊送 Discord 的 #設定，App 的「系統」多寫一份；她的日常貼文 App 的「日常」多寫一份。
  這兩種不補送、不記帳：Discord 那份本來就會到。standby 開著時 App 那份先等（XlApp.proactive）。

抄誰：自己的 discord_outbox.py（先存再送、排程每 30 秒看一次、standby 開著先等、送出去才刪那一列）。
沒有現成套件：要和收件匣同一個資料庫、認的是手機的 ack。
"""
import logging
import re
import time
import uuid

import discord_outbox
import discord_routes
import line_chart
import line_deliver
import line_guard
import notify_route
import transport
import xl_app_run
import xl_postcard

LOG = logging.getLogger("xl_app_say")
BATCH = 20
# 系統通知裡手機上看了沒用的東西：網址、電腦路徑、腳本和紀錄檔名。只看系統通知，不碰她說的話。
_INSIDE = re.compile(r"https?://|[A-Za-z]:[\\/]|\\\\\w|~[\\/]|\b[\w-]+\.(?:ps1|py|log|jsonl?|sqlite3?|db|bat|cmd|md|clixml)\b"
                     r"|\b(?:runtime|stack)[\\/]")
_SENTENCE = re.compile(r"[^。！？\n]+[。！？]?")
ELSEWHERE = "（細節在 Discord 的 #設定。）"


def init(db):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS app_backup (key TEXT PRIMARY KEY, last_key TEXT NOT NULL, "
                   "sender TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL)")


def way(db, owner, role="chat"):
    """這則要不要進 App："both"（Discord 照送）、"first"（先 App，沒收到才 Discord）、""（不進）。"""
    if role != "chat" or xl_app_run.RUN["live"] is None:
        return ""
    return {notify_route.WITH_APP: "both", notify_route.APP: "first"}.get(notify_route.preference(db, owner), "")


def paired():
    """App 開著，而且有配對過的手機。"""
    live = xl_app_run.RUN["live"]
    return live is not None and bool(live.health()["phones"])


def reachable(owner):
    """現在走 App 送得到嗎。standby 開著算不行：主動訊息在 App 那邊會先等，不能讓提醒跟著晚到。"""
    live = xl_app_run.RUN["live"]
    return live is not None and live.healthy() and not live.app.standby_now()


def plain(text):
    """App 只收字：圖表和圖片的標記拿掉。回 (字, 拿掉幾個)。"""
    marks = len(line_chart.BLOCK_RE.findall(text)) + len(line_chart.IMAGE_RE.findall(text))
    return (line_chart.IMAGE_RE.sub("", line_chart.extract(text)[0]).strip() if marks else text), marks


def _pieces(db, owner, text, kind):
    """閒聊照聊天分段；圖表和圖片另外算。"""
    text, marks = plain(text)
    body = notify_route.bubbles(db, owner, text) if kind in notify_route.SPLIT_KINDS else text
    return [each for each in (body if isinstance(body, transport.Bubbles) else [body]) if each], marks


def put(db, owner, text, kind, key, attachments=()):
    """寫進收件匣；同一個 key 再來一次也只有一份。回最後一則的 key，沒有東西可寫回 ""。寫不進去就丟例外。
    圖和語音在背景準備好再補上（Live.hang）；圖沒補上就不算送到，語音只是同一句話的聲音，不為它重送。"""
    live, last = xl_app_run.RUN["live"], ""
    app, text = live.app, line_guard.redact_outgoing(str(text or ""))  # 和 notify_route.send_discord 同一道：不外流金鑰
    card = xl_postcard.of(db, kind)
    if card:  # 明信片：字、圖、哪一張，同一則
        app.proactive(f"{key}:0", text, **xl_postcard.message(db, card))
        return f"{key}:0"
    pieces, marks = _pieces(db, owner, text, kind)
    for index, piece in enumerate(pieces):
        last = f"{key}:{index}"
        if app.proactive(last, piece) == "sent":
            live.unfurl(last, piece)
    if marks or attachments:
        live.hang(key, text, marks, tuple(attachments), "proactive")
    return f"{key}:files" if marks else last


def notice_text(text):
    """系統通知在手機上的字：帶網址、路徑、代號的那幾句拿掉，照實說細節在哪裡看。"""
    text = discord_routes.copy(line_guard.redact_outgoing(str(text or "")))
    text = text.replace("在原本的頻道", "在 Discord").replace("在原頻道", "在 Discord")
    kept, cut = [], False
    for line in text.split("\n"):
        if _INSIDE.search(line):
            line, cut = "".join(part for part in _SENTENCE.findall(line) if not _INSIDE.search(part)).strip(), True
            if not line:
                continue
        kept.append(line)
    said = "\n".join(kept).strip()
    return f"{said}\n{ELSEWHERE}".strip() if cut else said


def _extra(db, owner, room, kind, text, key):
    """App 的「系統」「日常」多寫一份。設定沒有選 App、App 沒開就不寫。寫不進去只記 log。"""
    try:
        if not text or not way(db, owner):
            return False
        xl_app_run.RUN["live"].app.proactive(f"{room}:{key or uuid.uuid4().hex}", text, kind=kind, room=room)
        return True
    except Exception as exc:  # noqa: BLE001
        LOG.warning("app %s copy not written (%s)", room, type(exc).__name__)
        return False


def system(db, owner, text, key=""):
    """系統通知。key 一樣的（重試、同一種錯誤一小時內）只有一則。"""
    return _extra(db, owner, "system", "notice", notice_text(text), key)


def daily(db, owner, text, key):
    """她的日常貼文，字和 Discord 那篇一樣。"""
    return _extra(db, owner, "daily", "proactive", plain(line_guard.redact_outgoing(str(text or "")))[0], key)


def also(db, owner, text, kind="", key="", attachments=()):
    """「Discord＋App」：App 也寫一份。寫不進去只記 log，Discord 那份照送。"""
    try:
        return bool(put(db, owner, text, kind, key or uuid.uuid4().hex, attachments))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("app copy not written (%s)", type(exc).__name__)
        return False


def first(db, owner, text, kind="", key="", now=None, attachments=()):
    """「App」：寫進收件匣，並記下「沒收到就補送」（補送的只有字，語音不重做，和 discord_outbox 一樣）。回 False＝沒接手，呼叫的人照原本走 Discord。"""
    if not reachable(owner):
        return False
    key, now = key or uuid.uuid4().hex, time.time() if now is None else now
    init(db)
    with db:  # 先記再寫：中間斷掉的話，時間到還是會由 Discord 送
        db.execute("INSERT OR IGNORE INTO app_backup VALUES (?, '', ?, ?, ?, ?)", (key, owner, kind or "", text, now))
    try:
        last = put(db, owner, text, kind, key, attachments)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("app message not written (%s); going to Discord", type(exc).__name__)
        last = ""
    with db:
        if last:
            db.execute("UPDATE app_backup SET last_key=? WHERE key=?", (last, key))
        else:
            db.execute("DELETE FROM app_backup WHERE key=?", (key,))
    return bool(last)


def _acked(db, last_key):
    """有一支手機說收到這則（含）以前的了。"""
    return bool(db.execute("SELECT 1 FROM app_inbox WHERE key=? AND seq<=(SELECT coalesce(max(acked), 0) FROM app_cursor)",
                           (last_key,)).fetchone()) if last_key else False


async def tick(sched, now=None):
    """排程每輪叫一次：收到的劃掉；等太久、或 App 掛掉的，由 Discord 補送一次。不再記帳。回補送幾則。"""
    now, db = time.time() if now is None else now, sched.db
    init(db)
    sent = 0
    for key, last_key, owner, kind, text, at in db.execute(
            "SELECT key, last_key, sender, kind, text, at FROM app_backup ORDER BY at LIMIT ?", (BATCH,)).fetchall():
        if not _acked(db, last_key):
            minutes = int(xl_app_run.setting(db, owner, "xl_app_backup"))
            live = xl_app_run.RUN["live"]
            if live is not None and live.healthy() and now - at < minutes * 60:
                continue
            if kind and line_deliver.standby_on(owner):  # 和 discord_outbox 一樣：關掉 standby 再送
                continue
            if not await sched._discord(owner, "chat", text, kind):  # noqa: SLF001 - 排程自己的送出點
                discord_outbox.queue(sched, owner, "chat", text, kind)
            sent += 1
        with db:
            db.execute("DELETE FROM app_backup WHERE key=?", (key,))
    return sent

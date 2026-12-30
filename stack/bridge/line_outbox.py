"""送出帳 ob_outbox：每個泡泡送到了沒。

每個泡泡一列，鍵 `ob:{request_id}:{泡泡序號}`（序號從 0 起）。鍵只由 request_id 算出來，同一則重試永遠是同一把鍵，
所以「已經送過的不再送」查得出來（superagent delivery.ts 的做法）。

狀態：
  pending → sending → sent（平台回成功）
                    → not_sent（確定沒送出：4xx、被限流、沒連線；可以走退路再送一次）
                    → unknown（逾時、連線斷、程序當掉；**不自動重送**）
  pending／sending → blocked（送出前被護欄或工具門擋下）
  unknown → sent／not_sent（之後確定了結果才改）
重啟時 sending 一律改 unknown（dsh-qq-direct ARCHITECTURE）。unknown 的列給下一輪【現場】說一次
「上一則可能沒送到」，由她看情況補一句或不提（fish-sessionless routing.md `im_send` 四種結果；取過就不再給）。
舊名字 notsent／refused 也收，存成 not_sent／blocked。

帳只記鍵、狀態、通道、對象 id、長度、時間，不記內容。帳本出錯只寫 log，不能讓這一輪的回覆送不出去：
沒有資料庫或寫入失敗時 mark(key, "sending") 回 True（照送），其他回 False。

照抄（MIT，出處見 stack/third_party/NOTICES.md）：deepseek-ai/dsh-superagent-prototype `src/app/delivery.ts`
（requestId 決定的訊息鍵、送前先查）、jiunian920/dsh-qq-direct `docs/ARCHITECTURE.md` §4.2（outgoing 狀態機、
INSERT OR IGNORE、重啟 sending→unknown 不重放）、mochi-fish/fish-sessionless `docs/zh/bridge/routing.md`
（sent／notsent／unknown／refused、橋不自動重發）。改寫成 Python、接 bridge 的 sqlite。
"""
import logging
import sqlite3
import time

LOG = logging.getLogger("line_outbox")

STATES = ("pending", "sending", "sent", "not_sent", "unknown", "blocked")
ALIASES = {"notsent": "not_sent", "refused": "blocked", "failed": "not_sent"}
# 目標狀態 → 可以從哪些狀態改過去
ALLOWED_FROM = {
    "sending": ("pending", "not_sent"),
    "sent": ("pending", "sending", "unknown"),
    "not_sent": ("pending", "sending", "unknown"),
    "unknown": ("pending", "sending"),
    "blocked": ("pending", "sending"),
}
KEEP_DAYS = 30
NOTE_CHARS = 40
ID_MAX = 200

_BOUND = {"db": None}


def bind(db):
    """bridge 啟動時把 sqlite 連線綁進來（之後呼叫 recover_on_start()）；bind(None) 解除（測試用）。"""
    _BOUND["db"] = db


def _db(db):
    return db if db is not None else _BOUND["db"]


def _init(db):
    db.execute("CREATE TABLE IF NOT EXISTS ob_outbox (key TEXT PRIMARY KEY, request_id TEXT NOT NULL, "
               "seq INTEGER NOT NULL, total INTEGER NOT NULL, channel TEXT NOT NULL, target TEXT NOT NULL, "
               "sender TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', length INTEGER, "
               "told INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS ob_outbox_unknown ON ob_outbox (sender, state, told)")
    db.execute("CREATE INDEX IF NOT EXISTS ob_outbox_updated ON ob_outbox (updated)")


def key_of(request_id, seq) -> str:
    return f"ob:{str(request_id)[:ID_MAX]}:{int(seq)}"


def reserve(request_id, channel, target, n, *, sender=None, db=None, now=None) -> list:
    """一則回覆要送 n 個泡泡：先記成 pending，回傳鍵（順序＝泡泡順序）。同一個 request_id 再叫一次回同一組鍵，
    已有的列不動（已經 sent 的不會變回 pending）。sender＝這一輪是誰的（給 pending_unknown 找），省略＝target。"""
    keys = [key_of(request_id, seq) for seq in range(max(0, int(n)))]
    db = _db(db)
    if db is None or not keys:
        return keys
    at = time.time() if now is None else now
    who = str(sender if sender is not None else target)[:ID_MAX]
    try:
        with db:
            _init(db)
            db.execute("DELETE FROM ob_outbox WHERE updated < ?", (at - KEEP_DAYS * 86400,))
            db.executemany("INSERT OR IGNORE INTO ob_outbox (key, request_id, seq, total, channel, target, sender, "
                           "state, created, updated) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                           [(key, str(request_id)[:ID_MAX], seq, len(keys), str(channel)[:40],
                             str(target)[:ID_MAX], who, at, at) for seq, key in enumerate(keys)])
    except sqlite3.Error:
        LOG.warning("ob_outbox reserve failed", exc_info=True)
    return keys


def mark(key, state, *, length=None, db=None, now=None) -> bool:
    """改狀態；回 True＝改成功。要送之前先 mark(key, "sending")：回 False 就不要送（已送過、不知道送沒送到、
    被擋下、或別人正在送）。state 不認得就丟 ValueError。length（字數）可以順便記。"""
    state = ALIASES.get(state, state)
    if state not in ALLOWED_FROM:
        raise ValueError(f"unknown outbox state: {state!r}")
    db = _db(db)
    if db is None:
        LOG.warning("ob_outbox: no database bound; %s not recorded", state)
        return state == "sending"
    at = time.time() if now is None else now
    sources = ALLOWED_FROM[state]
    try:
        with db:
            _init(db)
            changed = db.execute(
                f"UPDATE ob_outbox SET state=?, updated=?, length=COALESCE(?, length), told=0 "
                f"WHERE key=? AND state IN ({','.join('?' * len(sources))})",
                (state, at, None if length is None else int(length), str(key), *sources)).rowcount
    except sqlite3.Error:
        LOG.warning("ob_outbox mark failed", exc_info=True)
        return state == "sending"
    return changed == 1


def state(key, *, db=None):
    """這把鍵現在的狀態；沒有這把鍵（或沒有資料庫）回 None。"""
    db = _db(db)
    if db is None:
        return None
    try:
        _init(db)
        row = db.execute("SELECT state FROM ob_outbox WHERE key=?", (str(key),)).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def recover_on_start(*, db=None, now=None) -> int:
    """bridge 啟動時叫一次：上次卡在 sending 的全部改 unknown（不重送）。回傳改了幾列。"""
    db = _db(db)
    if db is None:
        return 0
    at = time.time() if now is None else now
    try:
        with db:
            _init(db)
            changed = db.execute("UPDATE ob_outbox SET state='unknown', updated=?, told=0 WHERE state='sending'",
                                 (at,)).rowcount
    except sqlite3.Error:
        LOG.warning("ob_outbox recover failed", exc_info=True)
        return 0
    if changed:
        LOG.info("ob_outbox: %d bubble(s) left in sending are now unknown (not resent)", changed)
    return changed


def pending_unknown(sender, *, db=None) -> list:
    """這個人還沒告知過的 unknown 泡泡（舊到新），給下一輪【現場】用。她真的聽到了（那一輪成功）再叫 mark_told。
    每筆：key、request_id、seq、total、channel、length、at。沒有內容，原文由呼叫端自己用 key／request_id 找。"""
    db = _db(db)
    if db is None:
        return []
    try:
        with db:
            _init(db)
            rows = db.execute("SELECT key, request_id, seq, total, channel, length, updated FROM ob_outbox "
                              "WHERE sender=? AND state='unknown' AND told=0 ORDER BY updated, key",
                              (str(sender),)).fetchall()
    except sqlite3.Error:
        LOG.warning("ob_outbox pending_unknown failed", exc_info=True)
        return []
    return [{"key": row[0], "request_id": row[1], "seq": row[2], "total": row[3], "channel": row[4],
             "length": row[5], "at": row[6]} for row in rows]


def mark_told(keys, *, db=None):
    """這幾則不確定送到沒，已經跟她說過了，之後不再說。"""
    db = _db(db)
    if db is None or not keys:
        return
    try:
        with db:
            db.executemany("UPDATE ob_outbox SET told=1 WHERE key=?", [(key,) for key in keys])
    except sqlite3.Error:
        LOG.warning("ob_outbox mark_told failed", exc_info=True)


def unknown_note(rows, previews=None) -> str:
    """把 pending_unknown 的結果寫成【現場】的一句。previews＝{key: 原文}（呼叫端自己留的），每則只帶前 40 字。
    沒有就回空字串。"""
    if not rows:
        return ""
    previews = previews or {}
    parts = []
    for row in rows:
        text = " ".join(str(previews.get(row["key"], "")).split())
        if text:
            cut = text[:NOTE_CHARS] + ("…" if len(text) > NOTE_CHARS else "")
            parts.append(f"「{cut}」")
    where = "、".join(parts) if parts else f"{len(rows)} 則泡泡"
    return f"你傳給他的這幾則可能沒送到（送出後沒有收到回報）：{where}。"

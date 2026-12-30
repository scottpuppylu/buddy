"""她想好了、還沒送出去，他又補了一句 → 連同新的那句一起重想，舊的那段不送。

改寫自 puffdog-git/dsh-discord-cyberfriend（MIT，(c) 2026 puffdog-git，commit 8c452aff）的 turn-coordinator.js
（「還沒開始輸出就合進同一輪；已經動手就排到下一輪」），見 stack/third_party/NOTICES.md。
DSH 現在沒有取消一輪的 API，所以等那一輪想完、在送出前檢查；能中途叫停的話可以再省一點。

不重想的情形：
- tools：這一輪動用過會改東西的工具。目的：不重複執行有後果的動作。只查東西、記自己的筆記、
  記心情、記我們／他的帳都不算；
  重想那一輪又記了一次，前一輪那筆就換掉，不留兩筆。
- authz：他這一句授權了動作。目的：那次授權跟著這一輪，重想會弄丟或重做。
- intent：交辦／深查。目的：工作已經在做了。
- pending：她正在請他核准一件事。目的：核准按鈕要對得到送出去的那段。
- cap：同一段已經重想了 xlt_rethink_max 次。目的：他一直接著打字時，她不會永遠不回。
"""
from __future__ import annotations

import contextlib
import logging
import re
import sqlite3
import time

import guard_events
import line_authz
import xl_commands
import xl_work

LOG = logging.getLogger("line.xl_rethink")

NOTE = "（系統：你剛想好的那段還沒送出去，他就又補了一句，所以那段他沒看到。下面是他到現在說的全部，重新回他一次。）"
WAIT = 12.0   # 他剛傳、bridge 還在等他講完的那則，最多等幾秒（必有逾時；逾時就照原本想好的送）
FRESH = 90.0  # 只等這麼近傳來的；重開後卡在表裡的舊列不算
POLL = 0.25
WAITABLE = ("\x01media ",)  # 內部標記裡只有照片／檔案算他說的話，按鈕和輸入框不算
WORK_HINTS = ("【交辦】", "【深查】")


def working(item):
    """交辦、深查，或他剛同意了一張清單：她在做事，不只是想。用講的要等她動手才知道（xl_work.acted）。"""
    authz = item.get("authz") if isinstance(item.get("authz"), dict) else {}
    return _granted(authz) or _work_hint(item)


def asks_for_work(item):
    """程式知道他是在交代事情的：按了交辦、按了「照這樣做」、回了「好」。用講的由她自己聽懂，動手了工具紀錄看得到。"""
    authz = item.get("authz") if isinstance(item.get("authz"), dict) else {}
    return _granted(authz) or any(line.startswith("【交辦】") for line in str(item.get("hint") or "").split("\n"))


def _granted(authz):
    return line_authz.ONLY_THESE in str(authz.get("block") or "")  # 他按了「照這樣做」或回了「好」


def _work_hint(item):
    return any(line.startswith(WORK_HINTS) for line in str(item.get("hint") or "").split("\n"))


def blocked(item, result, cap):
    """這一輪為什麼不能重想；可以就回空字串。"""
    if xl_work.acted(result):
        return "tools"
    if _granted(item["authz"] if isinstance(item.get("authz"), dict) else {}):
        return "authz"
    if _work_hint(item):
        return "intent"
    if line_authz.parse_pending(str((result or {}).get("text") or "")):
        return "pending"
    if int(item.get("rethought") or 0) >= cap:
        return "cap"
    return ""


def _made(db, since):
    """她從那之後用工具記的心情、後來發生的事、我們／他的帳 → {"mood": [id], "after": [id], "bond": [id]}。"""
    out = {}
    for key, sql in (("mood", "SELECT id FROM mood_events WHERE id>? AND origin='her' AND invalid_at IS NULL ORDER BY id"),
                     ("after", "SELECT id FROM mood_event_log WHERE id>? AND kind='after' AND actor='her' ORDER BY id"),
                     ("bond", "SELECT id FROM xl_bond WHERE id>? AND src='tool' AND invalid_at IS NULL ORDER BY id")):
        try:
            out[key] = [r[0] for r in db.execute(sql, (since.get(key, 0),))]
        except sqlite3.Error:  # 還沒有這本帳
            out[key] = []
    return out


def mark(db):
    """開始想之前三本帳各記到第幾筆（用編號不用時間：不受兩個程序的時鐘影響）。"""
    out = {}
    for key, table in (("mood", "mood_events"), ("after", "mood_event_log"), ("bond", "xl_bond")):
        try:
            out[key] = db.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]
        except sqlite3.Error:
            out[key] = 0
    return out


def settle(db, item, now=None):
    """這一輪想完：和上一次沒送出去的那輪比，重記的蓋掉前一筆。回這一段到現在留著的（再被補一句時接著用）。
    心情一輪就是一件，照順序換；後來發生的事看同一件；我們／他的帳要是同一區、講同一件事才換，別的事實不會不見。"""
    import line_mood  # noqa: PLC0415
    import xl_bond  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    made, before = _made(db, item.get("note_mark") or {}), item.get("noted") or {}
    keep = {}
    for key in made:
        old = list(before.get(key) or ())
        for new in made[key]:
            for prev in old:
                if key == "mood":
                    hit = line_mood.drop_redone(db, prev, now=now)
                elif key == "after":
                    pair = [db.execute("SELECT event_id FROM mood_event_log WHERE id=?", (x,)).fetchone() for x in (prev, new)]
                    hit = pair[0] == pair[1] and line_mood.drop_redone_after(db, prev)
                else:
                    a, b = xl_bond.get(db, prev), xl_bond.get(db, new)
                    hit = bool(a and b and a["invalid_at"] is None and a["zone"] == b["zone"]  # 已經被改正的不再收
                               and xl_mind._similar(a["text"], b["text"], strict=True)  # noqa: SLF001
                               and xl_bond.retract(db, a["owner"], prev, now=now, check_standby=False))
                if hit:
                    old.remove(prev)
                    break
        keep[key] = old + made[key]
    return keep


def same(item, other):
    return all(item.get(k) == other.get(k) for k in ("channel", "chat", "sender"))


def _joinable(other):
    """他補的那句算不算「接著說」：指令、按鈕、交辦不算，照舊自己一輪。"""
    text = str(other.get("text") or "").strip()
    if text.startswith("/") or (text and xl_commands.match(text) is not None):
        return False
    if _work_hint(other):
        return False
    return bool(text or other.get("attachments"))


def _follows(item, at, gap):
    """隔太久才傳的是新的一題，不是補一句。"""
    last = item.get("last_at") or item.get("at")
    return last is None or at is None or at - last <= gap


def queued(host, item, gap=120.0):
    """佇列裡他接著傳的第一則（呼叫時拿著 host._cond）。"""
    for other in host.queue:
        if same(item, other) and not other.get("resumed"):  # 做到一半先停下來的那件不是「他補一句」
            if other.get("request_id") in (item.get("left_queued") or ()):
                return None
            return other if _joinable(other) and _follows(item, other.get("at"), gap) else None
    return None


def coming(host, db, item, now, gap=120.0):
    """bridge 已經收到、還沒交過來的那一則（jobs 表；等他講完那幾秒）。"""
    if db is None:
        return False
    try:
        with getattr(host, "_lock", None) or contextlib.nullcontext():
            rows = db.execute("SELECT event_id, prompt, received_at FROM jobs WHERE channel=? AND reply=? AND sender=? AND "
                              "status='xl' AND received_at>?",
                              (item["channel"], str(item["chat"]), item["sender"], now - FRESH)).fetchall()
    except sqlite3.Error:  # 沒有 bridge 的表（測試、獨立跑）
        return False
    for event_id, prompt, at in rows:
        prompt = str(prompt or "")
        if prompt.startswith("\x01") and not prompt.startswith(WAITABLE):
            continue
        if not _follows(item, at, gap):
            continue
        if host.request_id_of({"channel": item["channel"], "message_id": str(event_id)}) not in host.seen:
            return True
    return False


def wait_for_him(host, db, item, *, gap=120.0, clock=time.time, limit=WAIT):
    """他那句還在路上就等它交過來；回等了幾秒。"""
    started = time.monotonic()
    while time.monotonic() - started < limit:
        with host._cond:
            if queued(host, item, gap) is not None:
                break
        if host._stop.is_set() or not coming(host, db, item, clock(), gap):
            break
        with host._cond:
            host._cond.wait(POLL)
    return time.monotonic() - started


def join(item, other, carry):
    """把還沒送出去的那一輪併進他後來那則（佇列裡那一列）。"""
    said = [str(x.get("text") or "").strip() for x in (item, other)]
    hint = carry(other, [item])
    out = dict(other, text="\n".join(t for t in said if t), note=NOTE, rethought=int(item.get("rethought") or 0) + 1,
               attachments=[*(item.get("attachments") or ()), *(other.get("attachments") or ())])
    if item.get("noted"):
        out["noted"] = item["noted"]
    if item.get("paused"):  # 「這段先不要記」開著時傳的
        out["paused"] = True
    if hint:
        out["hint"] = hint
    first, last = (((x.get("authz") or {}).get("scope") if isinstance(x.get("authz"), dict) else None) or {} for x in (item, other))
    if last and not last.get("why") and first.get("text") and not first.get("why"):
        # 兩則都是他打的：動手時兩則的原話都算（trash、hands 比對用）。授權區塊、清單照後來那則
        out["authz"] = {**other["authz"], "scope": {**last, "text": f"{first['text']}\n{last['text']}"[:500]}}
    if item.get("cut_chars"):
        out["cut_chars"] = item["cut_chars"]
    return out


def cost(db, result):
    """丟掉的那一輪花了多少美元（重想多花的）。"""
    import line_spend  # noqa: PLC0415
    import line_usage  # noqa: PLC0415
    try:
        usage = line_usage.dsh_usage((result or {}).get("usage"))
        return float(line_spend.call_usd(db, str((result or {}).get("model") or ""), usage)) if usage else 0.0
    except Exception as exc:  # noqa: BLE001 - 統計壞掉不影響回話
        LOG.info("rethink cost skipped (%s)", type(exc).__name__)
        return 0.0


def record(host, db, item, next_id, reason, *, usd=0.0, waited=0.0, now=None):
    """每一次「他補了一句」都記：重想了沒有、原因代碼、多花多少。不記內容。"""
    if reason != "rethink":
        guard_events.note("xlt_rethink", reason, "block", where="xl_turn")
    if db is None:
        return
    try:
        with getattr(host, "_lock", None) or contextlib.nullcontext(), db:
            db.execute("CREATE TABLE IF NOT EXISTS xl_rethink (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
                       "request_id TEXT NOT NULL, next_id TEXT NOT NULL, reason TEXT NOT NULL, "
                       "usd REAL NOT NULL DEFAULT 0, waited REAL NOT NULL DEFAULT 0)")
            db.execute("INSERT INTO xl_rethink (at, request_id, next_id, reason, usd, waited) VALUES (?,?,?,?,?,?)",
                       (time.time() if now is None else now, str(item.get("request_id")), str(next_id), reason,
                        float(usd), round(float(waited), 2)))
    except sqlite3.Error as exc:
        LOG.warning("rethink not recorded (%s)", type(exc).__name__)

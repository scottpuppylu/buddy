"""她的小日記。

- 長短、格式、內容都是她自己決定。
- 每次寫或改都是新的一版（append-only），同時記一列改變帳（xl_selfchange，system=diary），所以每一版都退得回去。
- 程式不推日記給他（DIARY_PUSH）：讀日記只有三條路——他問「給我看你的日記」時她自己拿給他看（她的 diary 工具）、
  設定頁、網頁連結（line_control_page 的 /panel/diary）。她自己想分享哪一段，用 say_to_him 照常說，不算推送。

只用標準庫；DB 一律是呼叫端給的連線。

抄誰：Day One／Journey 這類日記 app 的「一天一篇、可以一直改、保留歷史版本」；
dafeiyu-life的每日日記整理；版本表＋改變帳的退回做法照同 repo xl_selfchange。
"""
from __future__ import annotations

import datetime
import json
import sqlite3
import time

MAX_CHARS = 20000  # 只是防止一次塞進整個檔案把 DB 撐爆的技術上限（不是字數規定；一般日記遠低於這個）


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_diary (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, "
               "at REAL NOT NULL, text TEXT NOT NULL, session TEXT NOT NULL DEFAULT 'idle', "
               "actor TEXT NOT NULL DEFAULT 'her', change_id INTEGER, rollback_of INTEGER)")
    db.execute("CREATE INDEX IF NOT EXISTS xl_diary_day ON xl_diary (day, id)")
    for op in ("UPDATE", "DELETE"):  # 每一版都留著（退回要用）
        db.execute(f"CREATE TRIGGER IF NOT EXISTS xl_diary_no_{op.lower()} BEFORE {op} ON xl_diary "
                   f"BEGIN SELECT RAISE(ABORT, 'xl_diary is append-only'); END")


def day_of(stamp=None):
    return datetime.datetime.fromtimestamp(time.time() if stamp is None else float(stamp)).strftime("%Y-%m-%d")


def norm_day(text, now=None):
    text = str(text or "").strip().lower()
    stamp = time.time() if now is None else float(now)
    if text in ("", "today", "今天"):
        return day_of(stamp)
    if text in ("yesterday", "昨天"):
        return day_of(stamp - 86400)
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def current(db, day):
    """那一天現在的版本：{id, day, at, text}；沒有回 None。"""
    init(db)
    row = db.execute("SELECT id, day, at, text FROM xl_diary WHERE day=? ORDER BY id DESC LIMIT 1", (day,)).fetchone()
    return None if row is None else dict(zip(("id", "day", "at", "text"), row))


def versions(db, day):
    init(db)
    return [dict(zip(("id", "at", "actor", "rollback_of"), r)) for r in db.execute(
        "SELECT id, at, actor, rollback_of FROM xl_diary WHERE day=? ORDER BY id", (day,))]


def between(db, first, last):
    """[(day, text)]：first～last（含）每天現在的版本，舊到新。只讀：表還沒有就回 []，不建表（my_log 翻日記用）。"""
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='xl_diary'").fetchone():
            return []
        return db.execute("SELECT day, text FROM xl_diary WHERE id IN (SELECT MAX(id) FROM xl_diary "
                          "WHERE day>=? AND day<=? GROUP BY day) ORDER BY day", (first, last)).fetchall()
    except sqlite3.Error:
        return []


def recent_days(db, limit=7):
    init(db)
    return [r[0] for r in db.execute("SELECT day FROM xl_diary GROUP BY day ORDER BY day DESC LIMIT ?", (limit,))]


# ---------- 這篇日記的來源：寫進去當下由程式從帳上算，她不用自己附 ----------
# 她單方面做的（她的生活、她說出口的、她讀的網頁、她在做的事、她的心事、這次醒來）和兩個人之間的
# （他傳來的訊息、兩個人的邀約）分開。只是記下「那天帳上有什麼」，不比對日記內容、不擋她寫。
REF_SIDES = {"life": "her", "said": "her", "visit": "her", "doing": "her", "mind": "her", "wake": "her",
             "req": "us", "invite": "us"}
REF_PER_KIND = 8   # 每一類最多記最新幾筆
REF_CAP = 48       # 一篇最多記幾筆來源（改變帳一格放得下；超過的照時間留最新的）


def _rows(db, sql, args):
    try:
        return db.execute(sql, args).fetchall()
    except sqlite3.Error:  # 表還沒建（新庫、測試庫）：這一類就沒有來源
        return []


def _visit_refs(path, start, end):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):  # 行號和 my_log 的 web:n 同一個編號
                try:
                    at = float(json.loads(line).get("at") or 0)
                except (ValueError, TypeError, AttributeError):
                    continue
                if start <= at < end:
                    out.append((at, f"visit:{n}"))
    except (OSError, TypeError):
        return []
    return out


def context_refs(db, day, *, now=None, visits=""):
    """那一天到現在帳上有的事 → ["life:3", "req:r9", …]（每類最新 REF_PER_KIND 筆，合計最多 REF_CAP 筆）。
    查不到的表就略過，永遠不丟例外。"""
    stamp = time.time() if now is None else float(now)
    start = datetime.datetime.combine(datetime.date.fromisoformat(day), datetime.time()).timestamp()
    end = min(start + 86400, stamp + 1)
    per = REF_PER_KIND
    found = []
    queries = (
        ("life", "SELECT at, id FROM life_log WHERE at>=? AND at<? AND kind IN ('done','said') ORDER BY at DESC LIMIT ?"),
        ("said", "SELECT at, id FROM xl_idle_acts WHERE at>=? AND at<? AND kind IN ('say','card') AND state='sent' "
                 "ORDER BY at DESC LIMIT ?"),
        ("mind", "SELECT at, id FROM xl_mind WHERE at>=? AND at<? ORDER BY at DESC LIMIT ?"),
        ("req", "SELECT at, request_id FROM xl_inbox WHERE at>=? AND at<? ORDER BY at DESC LIMIT ?"),
        ("invite", "SELECT at, id FROM xl_invites WHERE at>=? AND at<? ORDER BY at DESC LIMIT ?"),
    )
    for kind, sql in queries:
        found += [(float(at), f"{kind}:{key}") for at, key in _rows(db, sql, (start, end, per))]
    try:  # 在做的事只准經 xl_idle 讀（單一來源）
        import xl_idle  # noqa: PLC0415
        found += [(float(at), f"doing:{key}") for at, key in xl_idle.doing_times(db, start, end, per)]
    except Exception:  # noqa: BLE001  # 記來源失敗不擋寫日記
        pass
    if visits:
        found += _visit_refs(visits, start, end)[-per:]
    wake = _rows(db, "SELECT at, wake_id FROM xl_wake_runs WHERE finished IS NULL AND at<? ORDER BY at DESC LIMIT 1",
                 (end,))
    found.sort(key=lambda item: item[0], reverse=True)
    refs = [f"wake:{wake[0][1]}"] if wake else []
    for _at, ref in found:
        if ref not in refs and len(refs) < REF_CAP:
            refs.append(ref)
    return refs


def ref_sides(refs):
    """{"her": [...], "us": [...], "other": [...]}：抽查、她翻帳時分得出哪些是她自己的、哪些是兩個人的。"""
    out = {"her": [], "us": [], "other": []}
    for ref in refs or ():
        out[REF_SIDES.get(str(ref).split(":", 1)[0], "other")].append(str(ref))
    return out


def write(db, day, text, *, mode="write", session="idle", actor="her", reason="", now=None, visits="",
          trigger_refs=None):
    """mode＝write（整篇換成這段）／append（接在後面）。回新版本 id。內容原樣存，不檢查不改寫。
    trigger_refs 沒給就由 context_refs 從帳上算（visits＝她讀過的網頁紀錄檔，my_log 的 --visits）。"""
    import xl_selfchange  # noqa: PLC0415
    init(db)
    text = str(text or "")
    old = current(db, day)
    before = old["text"] if old else None
    after = (before + "\n" + text) if (mode == "append" and before) else text
    after = after[:MAX_CHARS]
    stamp = time.time() if now is None else float(now)
    if trigger_refs is None:
        try:
            trigger_refs = context_refs(db, day, now=stamp, visits=visits)
        except Exception:  # noqa: BLE001  # 算不出來源也照寫
            trigger_refs = []
    with db:
        cid = xl_selfchange.begin(db, "diary", day, session=session, actor=actor, before=before, after=after,
                                  reason_her=reason, trigger_refs=trigger_refs, now=stamp)
        try:
            cur = db.execute("INSERT INTO xl_diary (day, at, text, session, actor, change_id) VALUES (?, ?, ?, ?, ?, ?)",
                             (day, stamp, after, session, actor, cid))
        finally:
            xl_selfchange.end(db)
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "xl_diary", session=session)
    return int(cur.lastrowid)


def rollback(db, day, to_id, *, session="admin", actor="admin", now=None):
    """把那一天退回到某一版（寫一個新版本，內容＝那一版；改變帳記 rollback_of）。回新版本 id；找不到回 None。"""
    import xl_selfchange  # noqa: PLC0415
    init(db)
    row = db.execute("SELECT text, change_id FROM xl_diary WHERE id=? AND day=?", (int(to_id), day)).fetchone()
    old = current(db, day)
    if row is None or old is None:
        return None
    stamp = time.time() if now is None else float(now)
    undone = db.execute("SELECT change_id FROM xl_diary WHERE day=? AND id>? AND change_id IS NOT NULL",
                        (day, int(to_id))).fetchall()
    with db:
        cid = xl_selfchange.begin(db, "diary", day, session=session, actor=actor, before=old["text"], after=row[0],
                                  rollback_of=[r[0] for r in undone], now=stamp)
        try:
            cur = db.execute("INSERT INTO xl_diary (day, at, text, session, actor, change_id, rollback_of) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?)", (day, stamp, row[0], session, actor, cid, int(to_id)))
        finally:
            xl_selfchange.end(db)
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "xl_diary")
    return int(cur.lastrowid)


def panel_view(db, day=None, version=None, limit_days=30):
    """設定頁和網頁連結用（只讀）：{days:[{day, versions, at}], day, entry:{id, day, at, text}|None, versions:[...]}。
    沒指定日期就看最近寫的那天；版本號不是那天的、日期看不懂都回 entry=None（不報錯）。"""
    init(db)
    days = [{"day": d, "versions": int(n), "at": float(at)} for d, n, at in db.execute(
        "SELECT day, COUNT(*), MAX(at) FROM xl_diary GROUP BY day ORDER BY day DESC LIMIT ?", (int(limit_days),))]
    if day:
        day = norm_day(day)
    else:
        day = days[0]["day"] if days else ""
    entry = None
    if day and version not in (None, ""):
        try:
            row = db.execute("SELECT id, day, at, text FROM xl_diary WHERE id=? AND day=?",
                             (int(version), day)).fetchone()
        except (TypeError, ValueError):
            row = None
        entry = None if row is None else dict(zip(("id", "day", "at", "text"), row))
    elif day:
        entry = current(db, day)
    return {"days": days, "day": day, "entry": entry, "versions": versions(db, day) if day else []}


def restore_plan(db, to):
    """退回到某個時間點會動到哪幾天：[{day, to_id（那時的版本；那時還沒寫＝None）, current_id}]。"""
    init(db)
    out = []
    for (day,) in db.execute("SELECT DISTINCT day FROM xl_diary WHERE at > ? ORDER BY day", (float(to),)).fetchall():
        row = db.execute("SELECT id FROM xl_diary WHERE day=? AND at<=? ORDER BY id DESC LIMIT 1",
                         (day, float(to))).fetchone()
        out.append({"day": day, "to_id": row[0] if row else None, "current_id": current(db, day)["id"]})
    return out


def restore_to(db, to, *, actor, reason="", now=None):
    """把整本日記退回到某個時間點（xl_selfrestore --system diary）。
    那時還沒寫的日子退成空的一版。每一天都是追加新版本＋改變帳一列，舊版一律留著。回 [{day, to_id, new_id}]。"""
    if actor not in ("him", "admin"):
        raise PermissionError("只有你可以退回（她自己改日記用 diary 工具）")
    if actor == "admin" and not str(reason or "").strip():
        raise PermissionError("退回要寫原因")
    done = []
    for item in restore_plan(db, to):
        if item["to_id"] is None:
            new = write(db, item["day"], "", session=actor, actor=actor, reason=reason, now=now)
        else:
            new = rollback(db, item["day"], item["to_id"], session=actor, actor=actor, now=now)
        done.append({"day": item["day"], "to_id": item["to_id"], "new_id": new})
    return done


def wrote_since(db, since):
    try:
        init(db)
        return int(db.execute("SELECT COUNT(*) FROM xl_diary WHERE at>=? AND actor='her'", (since,)).fetchone()[0])
    except sqlite3.Error:
        return 0

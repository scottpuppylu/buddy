"""睡前回想：她把最近有關係的事連起來。

- 她看的東西（gather）：她心裡掛著的事（xl_mind）、「我們」／「他」區（xl_bond）、她自己寫的日記（mydiary）、以前夜間整理的摘要（diary）、
  那天的小卡（episodes）。
- 她想到什麼連什麼都可以：不限幾條、不規定格式。讀得出編號
  就記成 a_ref／b_ref；讀不出來就只存她的原話（a_ref、b_ref 留空）。
- 存在 xl_links（和改變帳同一個 app DB），一次記一列改變帳（system＝links，actor＝her）。

抄誰：A-MEM（MIT）的「新記憶進來時讓 LLM 自己找相關的舊記憶並寫連結理由」（link generation）；
Graphiti（Apache-2.0）邊上帶 fact 文字＋兩端節點 id；Letta（Apache-2.0）sleep-time agent 在閒時整理記憶。
都照做法自己寫：A-MEM 要向量庫＋固定 JSON 格式、Graphiti 要圖資料庫、Letta 要另開一個 agent，這裡都用不上。
"""
from __future__ import annotations

import datetime
import json
import logging
import re
import sqlite3
import time
import unicodedata

import xl_diary
import xl_selfchange as SC

LOG = logging.getLogger("line.xl_links")
LOOK_DAYS = 7          # 往回看幾天的事
PER_SOURCE = 40        # 每個來源最多帶幾筆給她看（控制一晚的花費；她連幾條不限）
ITEM_CHARS = 240
REF = re.compile(r"\b(?:mind|bond|mydiary|diary|episode):[0-9A-Za-z_\-]+")


def _now(now=None):
    return float(time.time() if now is None else now)


def _nfc(text):
    return unicodedata.normalize("NFC", str(text or "")).strip()


def _has(db, table):
    if db is None:
        return False
    try:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None
    except sqlite3.Error:
        return False


def move_old_table(db):
    """xl_idle 的「他傳的連結」（url, at, read_at）先前也叫 xl_links，先建的那個把這張表卡死：想通的連結寫不進去、
    全狀態快照（xl_selfchange.snapshot）每次都失敗、沒有快照就退不回去。把舊表的列搬到 xl_shared_links，表名還給這裡。"""
    if "url" not in {r[1] for r in db.execute("PRAGMA table_info(xl_links)")}:
        return
    db.execute("CREATE TABLE IF NOT EXISTS xl_shared_links (url TEXT PRIMARY KEY, at REAL NOT NULL, read_at REAL)")
    db.execute("INSERT OR IGNORE INTO xl_shared_links (url, at, read_at) SELECT url, at, read_at FROM xl_links")
    db.execute("DROP TABLE xl_links")  # 列都搬走了；掛在舊表上的 shadow trigger 一起拿掉，init 會掛到新表
    db.commit()


def init(db):
    move_old_table(db)
    db.execute("CREATE TABLE IF NOT EXISTS xl_links (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, "
               "a_ref TEXT NOT NULL DEFAULT '', b_ref TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '', "
               "at REAL NOT NULL, src TEXT NOT NULL DEFAULT '', invalid_at REAL)")
    db.execute("CREATE INDEX IF NOT EXISTS xl_links_owner ON xl_links (owner, invalid_at, at)")
    SC.attach(db)


def recent(db, owner, limit=10):
    """她最近想通的連結，新的在前：[{id, a_ref, b_ref, why, at, src}]。"""
    if not _has(db, "xl_links") or not owner:
        return []
    out = db.execute("SELECT id, a_ref, b_ref, why, at, src FROM xl_links WHERE owner=? AND invalid_at IS NULL "
                     "ORDER BY at DESC, id DESC LIMIT ?", (owner, int(limit))).fetchall()
    return [dict(zip(("id", "a_ref", "b_ref", "why", "at", "src"), r)) for r in out]


# ---------- 收集最近的事 ----------
def _clip(text):
    return " ".join(str(text or "").split())[:ITEM_CHARS]


def gather(app_db, owner, *, archive_db=None, now=None, days=LOOK_DAYS):
    """[(ref, 文字)]：最近 days 天的 xl_mind、xl_bond、日記（新舊兩種）、小卡。表不在就跳過。"""
    stamp = _now(now)
    since = stamp - days * 86400
    since_day = datetime.datetime.fromtimestamp(since).strftime("%Y-%m-%d")
    items = []
    if _has(app_db, "xl_mind"):
        for mid, kind, what, why in app_db.execute(
                "SELECT id, kind, what, why FROM xl_mind m WHERE owner=? AND at>=? AND NOT EXISTS "
                "(SELECT 1 FROM xl_mind n WHERE n.supersedes=m.id) ORDER BY at DESC LIMIT ?",
                (owner, since, PER_SOURCE)).fetchall():
            items.append((f"mind:{mid}", _clip(f"[{kind}] {what}" + (f"（{why}）" if why else ""))))
    if _has(app_db, "xl_bond"):
        for bid, zone, text, mutual in app_db.execute(
                "SELECT id, zone, text, mutual FROM xl_bond WHERE owner=? AND at>=? AND invalid_at IS NULL "
                "ORDER BY at DESC LIMIT ?", (owner, since, PER_SOURCE)).fetchall():
            tag = ("我們" if zone == "us" else "他") + ("・兩人確認過" if mutual else "・我單方面")
            items.append((f"bond:{bid}", _clip(f"[{tag}] {text}")))
    items += [(f"mydiary:{day}", _clip(text)) for day, text in reversed(
        xl_diary.between(app_db, since_day, xl_diary.day_of(stamp))[-PER_SOURCE:])]
    db = archive_db if archive_db is not None else app_db  # 以前的摘要和小卡在封存 DB（line_archive.sqlite3）
    if db is not None:
        if _has(db, "diary"):
            for day, text in db.execute("SELECT day, text FROM diary WHERE day>=? ORDER BY day DESC LIMIT ?",
                                        (since_day, PER_SOURCE)).fetchall():
                items.append((f"diary:{day}", _clip(text)))
        if _has(db, "episodes"):
            try:
                rows = db.execute("SELECT id, day, title, card FROM episodes WHERE day>=? "
                                  "ORDER BY day DESC, id DESC LIMIT ?", (since_day, PER_SOURCE)).fetchall()
            except sqlite3.Error:
                rows = []
            for eid, day, title, card in rows:
                items.append((f"episode:{eid}", _clip(f"{day} {title}：{card}")))
    seen, out = set(), []
    for ref, text in items:
        if ref not in seen and text:
            seen.add(ref)
            out.append((ref, text))
    return out


# ---------- 讀她的回答 ----------
def _json_links(text):
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except ValueError:
        return None
    links = obj.get("links") if isinstance(obj, dict) else None
    return links if isinstance(links, list) else None


def parse(text, known):
    """她的回答 → [(a_ref, b_ref, why)]。讀得出兩個編號就記編號；讀不出就只存原話。"""
    text = _nfc(text)
    if not text:
        return []
    links = _json_links(text)
    out = []
    if links is not None:
        for link in links:
            if not isinstance(link, dict):
                if str(link or "").strip():
                    out.append(("", "", _nfc(link)))
                continue
            a = str(link.get("a") or link.get("from") or "").strip()
            b = str(link.get("b") or link.get("to") or "").strip()
            why = _nfc(link.get("why") or link.get("reason") or "")
            if a in known and b in known and a != b:
                out.append((a, b, why))
            else:
                out.append(("", "", why or json.dumps(link, ensure_ascii=False)))
        return out
    for line in [p for p in re.split(r"\n+", text) if p.strip()]:
        refs = [r for r in REF.findall(line) if r in known]
        refs = list(dict.fromkeys(refs))
        if len(refs) >= 2:
            out.append((refs[0], refs[1], line.strip()))
    return out or [("", "", text)]


def save(db, owner, found, *, now=None, src="her", actor="her", session="idle"):
    init(db)
    stamp = _now(now)
    rows = [{"a": a, "b": b, "why": _nfc(why)} for a, b, why in found]
    refs = sorted({r for a, b, _ in found for r in (a, b) if r})
    with db:
        SC.begin(db, "links", "links:her", session=session, actor=actor, after={"op": "add", "rows": rows},
                 trigger_refs=refs, now=stamp)
        try:
            for row in rows:
                db.execute("INSERT INTO xl_links (owner, a_ref, b_ref, why, at, src) VALUES (?, ?, ?, ?, ?, ?)",
                           (owner, row["a"], row["b"], row["why"], stamp, src))
        finally:
            SC.end(db)
    return len(rows)


# ---------- 退回（xl_selfrestore 用） ----------
def _sort(rows):
    return sorted(rows, key=lambda r: (r["a"], r["b"], r["why"]))


def state(db):
    """比對用的樣子：[{a, b, why(NFC)}]，照 (a, b, why) 排，不含 id、時間、owner。"""
    if "a_ref" not in {r[1] for r in db.execute("PRAGMA table_info(xl_links)")}:
        return []
    return _sort([{"a": a, "b": b, "why": _nfc(w)} for a, b, w in db.execute(
        "SELECT a_ref, b_ref, why FROM xl_links WHERE invalid_at IS NULL")])


def replay(rows, after):
    out = [dict(r) for r in rows or ()]
    if isinstance(after, dict):
        if after.get("op") == "restore":
            out = [dict(r) for r in after.get("rows") or ()]
        elif after.get("op") == "add":
            out += [{"a": r.get("a", ""), "b": r.get("b", ""), "why": _nfc(r.get("why"))} for r in after.get("rows") or ()]
    return _sort(out)


def restore(db, target, *, actor, session, rolled, now=None):
    """退回：現在有、目標沒有的標 invalid_at；目標有、現在沒有的追加（owner 從舊列找，src＝restore）。不刪。"""
    init(db)
    stamp = _now(now)
    target = _sort([dict(r) for r in target or ()])
    remaining = [dict(r) for r in target]
    drop = []
    for rid, a, b, w in db.execute("SELECT id, a_ref, b_ref, why FROM xl_links WHERE invalid_at IS NULL ORDER BY id"):
        key = {"a": a, "b": b, "why": _nfc(w)}
        if key in remaining:
            remaining.remove(key)
        else:
            drop.append(rid)
    with db:
        SC.begin(db, "links", "restore", session=session, actor=actor, before=state(db),
                 after={"op": "restore", "rows": target}, rollback_of=rolled, now=stamp)
        try:
            for rid in drop:
                db.execute("UPDATE xl_links SET invalid_at=? WHERE id=?", (stamp, rid))
            for want in remaining:
                hit = db.execute("SELECT owner FROM xl_links WHERE a_ref=? AND b_ref=? ORDER BY id DESC LIMIT 1",
                                 (want["a"], want["b"])).fetchone()
                if hit is None:
                    try:
                        hit = db.execute("SELECT sender FROM owners LIMIT 1").fetchone()
                    except sqlite3.Error:
                        hit = None
                db.execute("INSERT INTO xl_links (owner, a_ref, b_ref, why, at, src) VALUES (?, ?, ?, ?, ?, 'restore')",
                           (hit[0] if hit else "", want["a"], want["b"], want["why"], stamp))
        finally:
            SC.end(db)
    return {"dropped": drop, "added": len(remaining)}


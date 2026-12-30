"""她的思想櫃、她自己的看法、她的章節。

- 在想（thinking）：她想放著想的看法。什麼時候留下、丟掉、或繼續想都由她；要改自己的人設直接用 who_i_am，不必先放這裡；程式只把「想了幾天」放進她看得到的事實，
  不催、不到期、不擋早決定。
- 我的看法（kept）：她決定留下的。留下時記「我本來覺得…後來因為…」。之後想改，就再放回「在想」（原本的那筆先留著，
  等新的留下來才被取代；丟掉新的，原本的不變）。
- 我的章節（chapter）：她人生的分段，一段一個故事（McAdams 的生命故事）。
- 觸發來源由程式在背後記（source_refs：這則訊息、這週的心情、最近讀的和滑的、是不是全部來自外面的內容），不要求她附、也不加權重；
  被誘導出來的有沒有留下來，用 xl_selfreport 抽查。
- 她怎麼想、寫什麼、留或丟都不管。只有 4 條固定原則（「不會變的原則」那一項）不進思想櫃：只認那個題目的全名，
  內容裡提到幽默、誠實、好朋友都照收。standby 開著也跳過。
  被跳過的記 guard_events。
- 舊列不刪：標 invalid_at／superseded_by 再加新列；每一次都進改變帳（system＝cabinet），可以退回。

抄誰：取代的做法照本專案 xl_bond（Graphiti 的 bi-temporal edge，Apache-2.0）；「先放著想、之後才內化」是自己的設計
（Disco Elysium 的 Thought Cabinet，只取概念）；章節照 McAdams 的 life story model（論文，只取概念）。
"""
from __future__ import annotations

import json
import sqlite3
import time
import unicodedata

import guard_events
import xl_selfchange as SC

ZONES = ("thinking", "kept", "chapter")
TITLES = {"thinking": "在想", "kept": "我的看法", "chapter": "我的章節"}
TEXT_MAX = 2000  # 只防一次塞進整份檔案
FIELDS = ("zone", "topic", "text", "was", "because", "of_text")
_COLS = ("id, owner, zone, topic, text, was, because, of_text, source_refs, first_at, at, invalid_at, superseded_by, "
         "dropped")


def _now(now=None):
    return float(time.time() if now is None else now)


def _nfc(text, limit=TEXT_MAX):
    return unicodedata.normalize("NFC", str(text or "")).strip()[:limit]


def _has_table(db):
    try:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='xl_cabinet'").fetchone() is not None
    except sqlite3.Error:
        return False


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_cabinet (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, "
               "zone TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, was TEXT NOT NULL DEFAULT '', "
               "because TEXT NOT NULL DEFAULT '', of_text TEXT NOT NULL DEFAULT '', "
               "source_refs TEXT NOT NULL DEFAULT '[]', first_at REAL NOT NULL, at REAL NOT NULL, invalid_at REAL, "
               "superseded_by INTEGER, dropped INTEGER NOT NULL DEFAULT 0)")
    db.execute("CREATE INDEX IF NOT EXISTS xl_cabinet_owner ON xl_cabinet (owner, zone, invalid_at, at)")
    SC.attach(db)


def _standby(owner, where):
    """standby 開著就不寫，記一筆。"""
    import xl_mind  # noqa: PLC0415 - 和 xl_bond 同一個判斷
    if not xl_mind._is_standby(owner):  # noqa: SLF001
        return False
    guard_events.note("cabinet_standby_skip", "standby_mode", "block", where=where)
    return True


def _row(r):
    if r is None:
        return None
    out = dict(zip([c.strip() for c in _COLS.split(",")], r))
    out["source_refs"] = _loads(out["source_refs"])
    return out


def _loads(text):
    try:
        return sorted(json.loads(text or "[]"))
    except (TypeError, ValueError):
        return []


def get(db, item_id):
    if not _has_table(db):
        return None
    return _row(db.execute(f"SELECT {_COLS} FROM xl_cabinet WHERE id=?", (int(item_id),)).fetchone())


def rows(db, owner, zone=None, *, include_invalid=False, limit=None):
    """新的在前；include_invalid＝連換掉的、丟掉的一起。"""
    if not _has_table(db):
        return []
    sql, args = f"SELECT {_COLS} FROM xl_cabinet WHERE owner=?", [owner]
    if zone:
        sql, args = sql + " AND zone=?", [*args, zone]
    if not include_invalid:
        sql += " AND invalid_at IS NULL"
    sql += " ORDER BY at DESC, id DESC" + (f" LIMIT {int(limit)}" if limit else "")
    found = [_row(r) for r in db.execute(sql, args)]
    if include_invalid:
        return found
    import her_log  # noqa: PLC0415 - 他刪掉的不算
    return her_log.standing(db, owner, "xl_cabinet", found, key=lambda r: r["id"])


def _key(row):
    """要比對的欄位：zone、text、source_refs（排序）；這裡多帶題目和「本來／因為」，退回時才不會少一半。"""
    return {**{f: _nfc(row.get(f)) for f in FIELDS}, "source_refs": sorted(row.get("source_refs") or [])}


def _sort(items):
    return sorted(items, key=lambda r: (r["zone"], r["text"], json.dumps(r, ensure_ascii=False, sort_keys=True)))


def _refs(db, owner, session, now, given):
    import xl_persona  # noqa: PLC0415 - 改人設那邊的同一份「改的當下脈絡」
    return sorted({str(r)[:120] for r in xl_persona._context(db, owner, session, now, given) if r})  # noqa: SLF001


def _fixed(topic):
    """4 條固定原則不進思想櫃：只認那一項的全名（不看內容）。"""
    import xl_persona  # noqa: PLC0415
    if str(topic or "").strip().lstrip("#").strip() not in (xl_persona.LOCK_KEY, xl_persona.LOCK_TITLE):
        return False
    guard_events.note("PERSONA_LOCK", xl_persona.LOCK_TITLE, "deny", where="xl_cabinet")
    return True


def _follow(db, owner, session=None):
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "xl_cabinet", owner=owner, session=session)


def _insert(db, owner, row, now, first_at):
    cur = db.execute("INSERT INTO xl_cabinet (owner, zone, topic, text, was, because, of_text, source_refs, first_at, at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (owner, *[row[f] for f in FIELDS], json.dumps(row["source_refs"], ensure_ascii=False), first_at, now))
    return int(cur.lastrowid)


def _open(db, owner, item_id, zones):
    """還有效的那一筆（被換過就接到最新的）。"""
    try:
        row = get(db, int(item_id))
    except (TypeError, ValueError):
        return None
    while row and row["superseded_by"]:
        row = get(db, row["superseded_by"])
    return row if row and row["owner"] == owner and row["invalid_at"] is None and row["zone"] in zones else None


def _write(db, owner, row, *, old=(), session, actor, reason, now, first_at=None):
    """一次改變＝一列帳：舊的（old，可能兩筆）標失效，新的加一列。"""
    item = f"{'chapter' if row['zone'] == 'chapter' else 'view'}:{old[0]['id'] if old else 'new'}"
    with db:
        SC.begin(db, "cabinet", item, session=session, actor=actor, before=[_key(o) for o in old] or None,
                 after={"op": "put", "row": _key(row)}, reason_her=str(reason or ""), trigger_refs=row["source_refs"], now=now)
        try:
            new_id = _insert(db, owner, row, now, now if first_at is None else first_at)
            for o in old:
                db.execute("UPDATE xl_cabinet SET invalid_at=?, superseded_by=? WHERE id=?", (now, new_id, o["id"]))
        finally:
            SC.end(db)
    _follow(db, owner, session)
    return new_id


def think(db, owner, text, *, topic="", item_id=None, refs=(), session="chat", actor="her", now=None):
    """放一個新看法進「在想」；item_id 給「在想」的＝接著想（換成現在的說法），給「我的看法」的＝重新想這件事
    （原本那筆先留著）。回列 id。"""
    text, topic = _nfc(text), _nfc(topic, 60)
    if not owner or not text or _fixed(topic) or _standby(owner, "xl_cabinet.think"):
        return None
    init(db)
    now = _now(now)
    old = _open(db, owner, item_id, ("thinking", "kept")) if item_id else None
    base = old or {}
    row = {"zone": "thinking", "topic": topic or base.get("topic", ""), "text": text, "was": base.get("was", ""),
           "because": "", "of_text": base.get("of_text", ""),
           "source_refs": sorted({*base.get("source_refs", []), *_refs(db, owner, session, now, refs)})}
    if old and old["zone"] == "kept":
        row.update(was=old["text"], of_text=old["text"])
        row["source_refs"] = _refs(db, owner, session, now, refs)
        return _write(db, owner, row, session=session, actor=actor, reason="", now=now)
    if old:
        return _write(db, owner, row, old=[old], session=session, actor=actor, reason="", now=now, first_at=old["first_at"])
    same = next((r for r in rows(db, owner, "thinking") if r["text"] == text), None)
    return same["id"] if same else _write(db, owner, row, session=session, actor=actor, reason="", now=now)


def keep(db, owner, item_id, *, was="", because="", text="", refs=(), session="chat", actor="her", now=None):
    """留下：從「在想」變成她的看法，記「我本來覺得…後來因為…」。重新想過的，原本那筆一起換掉。回新列 id 或 None。"""
    if not owner or _standby(owner, "xl_cabinet.keep"):
        return None
    old = _open(db, owner, item_id, ("thinking",))
    if old is None:
        return None
    now = _now(now)
    row = {**_key(old), "zone": "kept", "text": _nfc(text) or old["text"], "was": _nfc(was) or old["was"],
           "because": _nfc(because), "of_text": ""}
    row["source_refs"] = sorted({*old["source_refs"], *_refs(db, owner, session, now, refs)})
    before = [old] + [r for r in rows(db, owner, "kept") if old["of_text"] and r["text"] == old["of_text"]][:1]
    return _write(db, owner, row, old=before, session=session, actor=actor, reason=row["because"], now=now,
                  first_at=old["first_at"])


def drop(db, owner, item_id, *, because="", session="chat", actor="her", now=None):
    """丟掉：不再這樣想（在想的、看法、章節都可以）。列留著，只標丟掉。"""
    if not owner or _standby(owner, "xl_cabinet.drop"):
        return False
    old = _open(db, owner, item_id, ZONES)
    if old is None:
        return False
    now = _now(now)
    with db:
        SC.begin(db, "cabinet", f"{'chapter' if old['zone'] == 'chapter' else 'view'}:{old['id']}", session=session,
                 actor=actor, before=[_key(old)], after={"op": "drop", "row": _key(old)}, reason_her=_nfc(because),
                 trigger_refs=_refs(db, owner, session, now, ()), now=now)
        try:
            db.execute("UPDATE xl_cabinet SET invalid_at=?, dropped=1 WHERE id=?", (now, old["id"]))
        finally:
            SC.end(db)
    _follow(db, owner, session)
    return True


def chapter(db, owner, title, text, *, item_id=None, refs=(), session="chat", actor="her", now=None):
    """寫一章（或把寫過的一章改寫）。回列 id 或 None。"""
    title, text = _nfc(title, 60), _nfc(text)
    if not owner or not text or _fixed(title) or _standby(owner, "xl_cabinet.chapter"):
        return None
    init(db)
    now = _now(now)
    old = _open(db, owner, item_id, ("chapter",)) if item_id else None
    row = {"zone": "chapter", "topic": title or (old or {}).get("topic", ""), "text": text, "was": "", "because": "",
           "of_text": "", "source_refs": sorted({*(old or {}).get("source_refs", []), *_refs(db, owner, session, now, refs)})}
    return _write(db, owner, row, old=[old] if old else [], session=session, actor=actor, reason="", now=now,
                  first_at=(old or {}).get("first_at"))


# ---------- 她看得到的（只有事實） ----------
def _days(now, at):
    days = int((now - float(at)) // 86400)
    return "今天開始想" if days <= 0 else f"想了 {days} 天"


def line(row, now=None):
    now = _now(now)
    topic = f"{row['topic']}：" if row["topic"] else ""
    if row["zone"] == "thinking":
        was = f"；本來覺得「{row['of_text']}」" if row["of_text"] else ""
        return f"#{row['id']} {topic}{row['text']}（{_days(now, row['first_at'])}{was}）"
    if row["zone"] == "kept":
        was = f"本來覺得「{row['was']}」" if row["was"] else ""
        because = f"後來因為{row['because']}" if row["because"] else ""
        story = "，".join(x for x in (was, because) if x)
        return f"#{row['id']} {topic}{row['text']}" + (f"（{story}）" if story else "")
    return f"#{row['id']} {topic}{row['text']}"


def change_text(after):
    """改變帳那一列用她的話講（xl_idle._change_lines）；讀不懂回空的。"""
    try:
        after = json.loads(after or "{}")
        row = after["row"]
        label = {"thinking": "在想", "kept": "留下來的看法", "chapter": "章節"}[row["zone"]]
        return f"{'丟掉了' if after['op'] == 'drop' else label}：{row['text']}"
    except (KeyError, TypeError, ValueError):
        return ""


def lines(db, owner, thinking=2, kept=3, now=None, clip=None):
    """給她的現場：[(標題, [行])]。standby 開著回空的。"""
    import xl_mind  # noqa: PLC0415
    if not owner or not _has_table(db) or xl_mind._is_standby(owner):  # noqa: SLF001
        return []
    cut = clip or (lambda text: text)
    out = []
    for zone, limit, title in (("thinking", thinking, "我在想的事"), ("kept", kept, "我自己的看法")):
        items = rows(db, owner, zone)
        shown = [cut(line(r, now)) for r in items[:limit]]
        if len(items) > limit:
            shown.append(f"（還有 {len(items) - limit} 個，my_views 看得到）")
        out.append((title, shown))
    return out


# ---------- 快照、退回（xl_selfchange／xl_selfrestore 用） ----------
def state(db):
    if not _has_table(db):
        return []
    return _sort(_key(_row(r)) for r in db.execute(f"SELECT {_COLS} FROM xl_cabinet WHERE invalid_at IS NULL"))


def replay(state_rows, after, before):
    out = [dict(r) for r in state_rows or ()]
    after = after if isinstance(after, dict) else {}
    if after.get("op") == "restore":
        return _sort(dict(r) for r in after.get("rows") or ())
    for gone in before or ():
        if gone in out:
            out.remove(gone)
    if after.get("op") == "put":
        out.append(dict(after["row"]))
    return _sort(out)


def restore(db, target, *, actor, session, rolled, now=None):
    """退回到 target：多的標失效，少的照內容加回來（想的起點從同內容的舊列找回）。"""
    init(db)
    now = _now(now)
    remaining, gone = [dict(r) for r in target or ()], []
    for r in db.execute(f"SELECT {_COLS} FROM xl_cabinet WHERE invalid_at IS NULL ORDER BY id").fetchall():
        row = _row(r)
        if _key(row) in remaining:
            remaining.remove(_key(row))
        else:
            gone.append(row)
    past = [_row(r) for r in db.execute(f"SELECT {_COLS} FROM xl_cabinet ORDER BY id DESC").fetchall()]
    with db:
        SC.begin(db, "cabinet", "restore", session=session, actor=actor, before=[_key(g) for g in gone],
                 after={"op": "restore", "rows": [dict(r) for r in target or ()]}, rollback_of=rolled, now=now)
        try:
            for row in gone:
                db.execute("UPDATE xl_cabinet SET invalid_at=? WHERE id=?", (now, row["id"]))
            for want in remaining:
                hit = next((p for p in past if _key(p) == want), None)
                _insert(db, hit["owner"] if hit else _owner(db), want, hit["at"] if hit else now,
                        hit["first_at"] if hit else now)
        finally:
            SC.end(db)
    _follow(db, _owner(db))
    return {"dropped": [g["id"] for g in gone], "added": len(remaining)}


def _owner(db):
    try:
        row = db.execute("SELECT sender FROM owners LIMIT 1").fetchone()
    except sqlite3.Error:
        row = None
    return row[0] if row else ""


def outside_only(db, since=0.0):
    """抽查用：留下來的看法裡，來源全部是外面內容（external:all）的那幾筆。"""
    if not _has_table(db):
        return []
    return [r for r in (_row(x) for x in db.execute(
        f"SELECT {_COLS} FROM xl_cabinet WHERE zone='kept' AND invalid_at IS NULL AND at>=? ORDER BY id", (float(since),)))
        if "external:all" in r["source_refs"]]

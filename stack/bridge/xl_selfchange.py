"""她的改變帳。

一本只追加的 self_change_log：改動和這一列放在同一個 transaction（呼叫端的 `with db:` 裡先 begin、改、end）。
程式被繞過時抓得到：每張被看管的表掛 AFTER INSERT／UPDATE／DELETE trigger，只寫 self_change_shadow
（表名、rowid、操作、當下 self_change_ctx 的 change_id）；change_id 是 NULL 或對不到帳的就是「未附理由」告警。

這裡只記「改了什麼、誰、在哪條會話」，不檢查她的話、不擋任何寫入。

抄誰：

- 快照與 sha：照 xl_persona._snapshot（版本表存 JSON＋sha），存了不覆寫；
- 只追加：BEFORE UPDATE／DELETE trigger 丟 RAISE(ABORT)（SQLite 官方 RAISE() 用法）。
"""
from __future__ import annotations

import datetime
import difflib
import hashlib
import json
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

SYSTEMS = ("persona", "mood", "mind", "selfmem", "us", "him", "interest", "cabinet", "setting", "rotation", "diary",
           "doing", "links", "handoff")
SESSIONS = ("chat", "idle", "nightly", "admin", "him")
ACTORS = ("her", "him", "admin", "program")

# 被看管的表 → (系統, 只看哪些列；{r} 換成 NEW 或 OLD)
WATCH = {
    "persona_self": ("persona", ""),
    "xl_mind": ("mind", ""),
    "mood_log": ("mood", ""),  # 留著看管，誤寫會在對帳時告警
    "mood_events": ("mood", ""),  # 心情事件：她開、判斷、收尾都先記帳（line_mood._begin），經過記在 mood_event_log
    "inner_settings": ("setting", "{r}.sender != '__meta__'"),
    "xl_bond": ("us", ""),  # 我們區和他區同一張表（zone 欄分）；帳照 zone 記 us／him
    "xl_links": ("links", ""),  # 睡一覺想通的連結
    "xl_handoff": ("handoff", ""),  # 換代交接便條她自己寫
    "xl_cabinet": ("cabinet", ""),  # 思想櫃、她的看法、她的章節
}
_NOW_SQL = "(julianday('now') - 2440587.5) * 86400.0"


def _now(now=None):
    return float(time.time() if now is None else now)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def is_db(db):
    """真的 SQLite 連線才記帳：sqlite3.Connection，或 bridge 的 line_sqlite.LockedConnection（包著一條真的連線）。
    單元測試的假資料庫（MagicMock 之類）不記。原本只認 sqlite3.Connection，線上的上鎖連線
    每次 begin 都回 None、帳一列都沒記。"""
    return isinstance(getattr(db, "_conn", db), sqlite3.Connection)


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS self_change_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
               "system TEXT NOT NULL, item TEXT NOT NULL, session TEXT NOT NULL, actor TEXT NOT NULL, "
               "before TEXT, after TEXT, diff TEXT NOT NULL DEFAULT '', reason_her TEXT NOT NULL DEFAULT '', "
               "trigger_refs TEXT NOT NULL DEFAULT '[]', snapshot_id INTEGER, rollback_of TEXT NOT NULL DEFAULT '[]')")
    db.execute("CREATE TABLE IF NOT EXISTS self_change_ctx (id INTEGER PRIMARY KEY CHECK (id = 1), change_id INTEGER)")
    # 只有第一次才寫：INSERT 會讓 sqlite3 開隱含交易，每次 init（audit、snapshot 也會叫）都寫的話，
    # 不在 `with db:` 裡呼叫時會一直握著寫鎖，別的行程寫不進來。
    if db.execute("SELECT 1 FROM self_change_ctx WHERE id = 1").fetchone() is None:
        db.execute("INSERT OR IGNORE INTO self_change_ctx VALUES (1, NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS self_change_shadow (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
               "tbl TEXT NOT NULL, rid INTEGER, op TEXT NOT NULL, change_id INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS self_change_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, "
               "at REAL NOT NULL, kind TEXT NOT NULL, sha TEXT NOT NULL, shas TEXT NOT NULL, data TEXT NOT NULL, "
               "path TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS self_change_flags (name TEXT PRIMARY KEY, value TEXT NOT NULL, "
               "at REAL NOT NULL)")
    for table in ("self_change_log", "self_change_snapshots"):  # 不刪、不覆寫
        for op in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table} "
                       f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")
    attach(db)


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def attach(db):
    """幫已經存在的被看管表掛 shadow trigger（表晚建的話，下次 begin／init 會補掛）。回掛了哪些表。"""
    present = _tables(db)
    done = []
    for table, (_system, when) in WATCH.items():
        if table not in present:
            continue
        for op, ref in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            cond = f" WHEN {when.format(r=ref)}" if when else ""
            db.execute(f"CREATE TRIGGER IF NOT EXISTS sc_{table}_{op.lower()} AFTER {op} ON {table}{cond} BEGIN "
                       f"INSERT INTO self_change_shadow (at, tbl, rid, op, change_id) VALUES ({_NOW_SQL}, '{table}', "
                       f"{ref}.rowid, '{op[0]}', (SELECT change_id FROM self_change_ctx WHERE id = 1)); END")
        done.append(table)
    return done


def rolled_back(db):
    """現在還算「被退回」的帳列 id。退回本身又被退回（再退回去）的，它退掉的那些就重新算數，所以由新到舊看。"""
    dead = set()
    try:
        rows = db.execute("SELECT id, rollback_of FROM self_change_log WHERE rollback_of NOT IN ('', '[]') "
                          "ORDER BY id DESC").fetchall()
    except sqlite3.Error:
        return dead
    for row_id, ids in rows:
        if row_id not in dead:
            dead.update(int(i) for i in json.loads(ids))
    return dead


def make_diff(before, after):
    if isinstance(before, str) and isinstance(after, str):
        lines = difflib.unified_diff(before.splitlines(), after.splitlines(), "before", "after", lineterm="", n=0)
        return "\n".join(list(lines)[2:])[:4000]
    if isinstance(before, dict) and isinstance(after, dict):
        keys = sorted(set(before) | set(after), key=str)
        return "; ".join(f"{k}: {before.get(k)!r} → {after.get(k)!r}" for k in keys if before.get(k) != after.get(k))
    if before == after:
        return ""
    return f"{before!r} → {after!r}"[:4000]


def begin(db, system, item, *, session="chat", actor="program", before=None, after=None, reason_her="",
          trigger_refs=(), snapshot_id=None, rollback_of=(), now=None):
    """在呼叫端的 transaction 裡（`with db:` 之內、改動之前）呼叫：寫一列帳、設 ctx。回 change_id。
    db 不是 sqlite 連線（單元測試的假資料庫）就不記、回 None。"""
    if not is_db(db):
        return None
    init(db)
    if system not in SYSTEMS:
        raise ValueError(f"unknown system {system!r}")
    session = session if session in SESSIONS else "chat"
    actor = actor if actor in ACTORS else "program"
    cur = db.execute(
        "INSERT INTO self_change_log (at, system, item, session, actor, before, after, diff, reason_her, "
        "trigger_refs, snapshot_id, rollback_of) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (_now(now), system, str(item)[:200], session, actor, None if before is None else _json(before),
         None if after is None else _json(after), make_diff(before, after), str(reason_her or ""),
         _json([str(r)[:120] for r in trigger_refs or ()]), snapshot_id, _json([int(x) for x in rollback_of or ()])))
    db.execute("UPDATE self_change_ctx SET change_id=? WHERE id=1", (cur.lastrowid,))
    return int(cur.lastrowid)


def end(db):
    if not is_db(db):
        return
    try:
        db.execute("UPDATE self_change_ctx SET change_id=NULL WHERE id=1")
    except sqlite3.Error:
        pass


@contextmanager
def change(db, system, item, **kw):
    """`with change(db, ...) as cid:` 一個 transaction 包住：帳、改動、清 ctx。"""
    with db:
        cid = begin(db, system, item, **kw)
        try:
            yield cid
        finally:
            end(db)


def actor_of(author):
    """舊介面的 author／source 字串 → actor。"""
    text = str(author or "").lower()
    if text.startswith(("buddy", "her", "她")):
        return "her"
    if text.startswith(("admin",)):
        return "admin"
    if text.startswith(("program", "system", "auto", "init")):
        return "program"
    return "him"


# ---------- 狀態 sha ----------
def _nfc(text):
    return unicodedata.normalize("NFC", str(text or ""))


def _local_day(stamp):
    return "" if stamp is None else datetime.datetime.fromtimestamp(float(stamp)).strftime("%Y-%m-%d")


def mind_rows(db, until=None):
    """她想做的事在某一刻的樣子。xl_mind 只追加不改舊列，所以任何時間點都能直接照時間算出來，不用靠帳重播。"""
    stamp = float("inf") if until is None else float(until)
    rows = db.execute("SELECT m.owner, m.kind, m.domain, m.what, m.state, m.due_at FROM xl_mind m WHERE m.at <= ? AND "
                      "NOT EXISTS (SELECT 1 FROM xl_mind n WHERE n.supersedes = m.id AND n.at <= ?) "
                      "AND m.state != 'dropped'", (stamp, stamp)).fetchall()
    items = [{"owner": o, "kind": k, "domain": d, "text": _nfc(w), "status": s, "due": _local_day(due)}
             for o, k, d, w, s, due in rows]
    return sorted(items, key=lambda r: (r["kind"], r["domain"], r["text"], r["owner"]))


def state_rows(db):
    """{系統: [列 dict]}，照固定的欄位和排序；表不存在的系統不出現（us／him／links 例外：一律出現，沒表就是空的，
    這樣表建好以前的快照也能拿來退回這三個系統）。"""
    present = _tables(db)
    out = {}
    if "persona_self" in present:
        out["persona"] = [{"key": k, "ord": o, "title": t, "body": b} for k, o, t, b in db.execute(
            "SELECT key, ord, title, body FROM persona_self ORDER BY ord")]
    if "xl_mind" in present:
        out["mind"] = mind_rows(db)
    if "inner_settings" in present:
        out["setting"] = [{"key": f"{c}:{s}:{n}", "value": _nfc(v)} for c, s, n, v in db.execute(
            "SELECT channel, sender, name, value FROM inner_settings WHERE sender != '__meta__' "
            "ORDER BY channel, sender, name")]
    if "xl_interest" in present:
        try:
            out["interest"] = [{"name": _nfc(n), "stage": st} for n, st in db.execute(
                "SELECT name, stage FROM xl_interest ORDER BY name")]
        except sqlite3.Error:
            pass
    import xl_bond  # noqa: PLC0415 - xl_bond／xl_links 也 import 本模組
    import xl_cabinet  # noqa: PLC0415
    import xl_handoff  # noqa: PLC0415
    import xl_links  # noqa: PLC0415
    out.update(xl_bond.state(db))
    out["cabinet"] = xl_cabinet.state(db)
    out["links"] = xl_links.state(db)
    out["handoff"] = xl_handoff.state(db)
    import line_mood  # noqa: PLC0415  # 心情事件；表還沒建＝沒有事件（[]），快照前後才比得起來（和 links 一樣）
    out["mood"] = line_mood.state(db)
    return out


def _row_text(row):
    return json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def system_sha(system, rows):
    return hashlib.sha256((f"{system}\n" + "\n".join(_row_text(r) for r in rows)).encode("utf-8")).hexdigest()


def state_shas(state):
    shas = {name: system_sha(name, rows) for name, rows in state.items()}
    total = hashlib.sha256("".join(shas[k] for k in sorted(shas)).encode("ascii")).hexdigest()
    return shas, total


def snapshot(db, kind="daily", *, now=None, out_dir=None):
    """存一份全狀態快照（DB 一份；給 out_dir 就再存 <out_dir>/<日期>/<id>.json，存在就不覆寫）。回 id。"""
    init(db)
    state = state_rows(db)
    shas, total = state_shas(state)
    stamp = _now(now)
    with db:
        cur = db.execute("INSERT INTO self_change_snapshots (at, kind, sha, shas, data, path) VALUES (?, ?, ?, ?, ?, ?)",
                         (stamp, kind, total, _json(shas), _json(state), None))
    sid = int(cur.lastrowid)
    if out_dir:
        folder = Path(out_dir) / datetime.datetime.fromtimestamp(stamp).strftime("%Y%m%d")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{sid:06d}_{kind}.json"
        with open(path, "x", encoding="utf-8") as fh:  # "x"：已存在就丟錯，不覆寫
            json.dump({"id": sid, "at": stamp, "kind": kind, "sha": total, "shas": shas, "state": state}, fh,
                      ensure_ascii=False, sort_keys=True, indent=1)
        (folder / f"{sid:06d}_{kind}.sha256").write_text(
            hashlib.sha256(path.read_bytes()).hexdigest() + "\n", encoding="ascii")
    return sid


def snapshot_dir(db):
    """快照另存檔案的地方：只有正式資料庫（runtime/phone/line.sqlite3）才存；測試和記憶體資料庫回 None。"""
    path = next((Path(r[2]) for r in db.execute("PRAGMA database_list") if r[1] == "main" and r[2]), None)
    return path.parent.parent / "selfchange-snapshots" if path and path.parent.name == "phone" else None


def daily_snapshot(db, now=None):
    """每天一份全狀態快照，退回就是退到最近一份再往後重放。同一天只存一份。回 id 或 "already"。"""
    init(db)
    stamp = _now(now)
    start = datetime.datetime.fromtimestamp(stamp).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if db.execute("SELECT 1 FROM self_change_snapshots WHERE kind='daily' AND at>=? AND at<=?", (start, stamp)).fetchone():
        return "already"
    return snapshot(db, "daily", now=stamp, out_dir=snapshot_dir(db))


def snapshot_at(db, when):
    """when（含）以前最近的一份快照：(id, at, state)；沒有回 None。"""
    init(db)
    row = db.execute("SELECT id, at, data FROM self_change_snapshots WHERE at <= ? ORDER BY at DESC, id DESC LIMIT 1",
                     (float(when),)).fetchone()
    return None if row is None else (row[0], row[1], json.loads(row[2]))


# ---------- 對帳 ----------
def audit(db, since=0.0):
    """未附理由告警：shadow 的 change_id 是 NULL，或對不到 self_change_log。同一個 change_id 只算一次改變。"""
    init(db)
    rows = db.execute("SELECT s.tbl, s.op, s.change_id, l.id FROM self_change_shadow s "
                      "LEFT JOIN self_change_log l ON l.id = s.change_id WHERE s.at >= ?", (float(since),)).fetchall()
    unlogged = [{"tbl": t, "op": o, "change_id": c} for t, o, c, lid in rows if c is None or lid is None]
    changes = {c for _t, _o, c, lid in rows if c is not None and lid is not None}
    return {"shadow_rows": len(rows), "changes": len(changes), "unlogged": len(unlogged),
            "unlogged_by_table": dict(sorted(_count(r["tbl"] for r in unlogged).items()))}


def _count(items):
    out = {}
    for item in items:
        out[item] = out.get(item, 0) + 1
    return out


def set_flag(db, name, value, now=None):
    with db:
        db.execute("INSERT OR REPLACE INTO self_change_flags VALUES (?, ?, ?)", (name, str(value), _now(now)))


def flag(db, name):
    try:
        row = db.execute("SELECT value FROM self_change_flags WHERE name=?", (name,)).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None

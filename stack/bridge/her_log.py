"""她自己的一本帳。

每件事一列：什麼時候、在哪一邊（聊天／做事／醒來）、誰（她／他／程式）、內容、和哪一件事有關、證據在哪。
- 只加不改：觸發器不准 UPDATE／DELETE。事情變了就加一列指回舊的（supersedes），舊的留著。
- 寫只走 write()，讀只走 recent()、search()、open_matters()。不叫模型、不摘要、不改寫她的話。
- standby 開著不寫也不讀；讀不到開關就當開著，並記一筆，不能悄悄漏寫。
- 寫不進去記在 DB 旁邊的 her_log_errors.jsonl（壞的多半就是 DB，不能只記在 DB 裡），/health 看得到。
- 索引列（text 空的）：原文留在原表，讀的時候去拿。原表那列刪了，這裡就讀不到，不會留一份刪不掉的副本。
- 他刪掉或撤回的（taken_back）：帳上那列還在，但每一種讀法都不給她看；還原了就又看得到。
- 還在用舊表的地方也照帳看（standing、before）：哪一列還算數、以前怎麼說。設定頁 ob_self_log 關掉就照舊表。

抄誰：只追加的觸發器照同 repo xl_diary.init。一條串流、想法帶證據編號，參考 Generative Agents；
起訖時間、新的取代舊的而舊的留著，參考 Graphiti（都是 Apache-2.0，只取做法、沒有抄程式碼）。不做時間衰減。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from pathlib import Path

import xl_sqlite

LOG = logging.getLogger("her_log")
SIDES = ("chat", "work", "wake")
ACTORS = ("her", "him", "program")
KINDS = ("heard", "said", "saw", "thought", "felt", "view", "want", "promise", "did", "paused", "dropped", "changed")
OPENS = ("want", "promise")       # 一件要做的事從這兩種開始
CLOSED = ("did", "dropped")       # 最後一列是這兩種就算有下文
COLS = ("id", "owner", "at", "recorded_at", "side", "actor", "kind", "text", "matter", "to_him", "due_at",
        "valid_from", "valid_to", "supersedes", "src_table", "src_id", "evidence")
RECENT_DAYS = 3                   # recent 最多往回看幾天：補進來的舊資料不是新的事
ERRORS_NAME = "her_log_errors.jsonl"
SWITCH = None                     # bridge 掛的 standby 開關（app.STANDBY；owner → bool，讀不到就丟例外）；別的行程沒掛，讀 bridge 公布的 her_log_standby
BEAT, STALE = 30, 100             # bridge 每幾秒公布一次；幾秒沒公布就當讀不到
ERASED = "（他刪掉了）"            # 只在帳上的列（沒有原表可指）被他刪掉後留的字；這種列哪裡都不拿給她看
QUICK_MS = 50                     # 聊天當下寫帳，資料庫被別人佔住時最多等這麼久
RETRY = 2                         # 關著的這次沒公布成，幾秒後補一次
ON_WAIT = 0.5                     # 要開 standby 時，同一條連線上別人寫到一半，最多等他幾秒
_MISSED = set()                   # 沒公布成、還沒補上的人
_MEMORY_ERRORS = []               # :memory: 的庫沒有旁邊的檔可記


def init(db):
    marks = lambda values: ", ".join(f"'{v}'" for v in values)  # noqa: E731
    db.execute(f"""CREATE TABLE IF NOT EXISTS her_log (id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner TEXT NOT NULL CHECK (owner<>''), at REAL NOT NULL, recorded_at REAL NOT NULL,
        side TEXT NOT NULL CHECK (side IN ({marks(SIDES)})), actor TEXT NOT NULL CHECK (actor IN ({marks(ACTORS)})),
        kind TEXT NOT NULL CHECK (kind IN ({marks(KINDS)})), text TEXT NOT NULL DEFAULT '',
        matter INTEGER, to_him INTEGER NOT NULL DEFAULT 0, due_at REAL, valid_from REAL, valid_to REAL,
        supersedes INTEGER, src_table TEXT NOT NULL DEFAULT '', src_id TEXT NOT NULL DEFAULT '',
        evidence TEXT NOT NULL DEFAULT '[]',
        CHECK (text<>'' OR src_table<>''), CHECK ((src_table='')=(src_id='')))""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS her_log_src ON her_log (src_table, src_id, kind) WHERE src_table<>''")
    db.execute("CREATE INDEX IF NOT EXISTS her_log_at ON her_log (owner, at)")
    db.execute("CREATE INDEX IF NOT EXISTS her_log_matter ON her_log (matter)")
    db.execute("CREATE INDEX IF NOT EXISTS her_log_supersedes ON her_log (supersedes)")
    db.execute("CREATE TABLE IF NOT EXISTS her_log_shown (reader TEXT NOT NULL, log_id INTEGER NOT NULL, at REAL NOT NULL, "
               "wake_id TEXT NOT NULL DEFAULT '')")
    db.execute("CREATE INDEX IF NOT EXISTS her_log_shown_id ON her_log_shown (reader, log_id)")
    db.execute("CREATE TABLE IF NOT EXISTS mirror_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
               "type TEXT NOT NULL, src_table TEXT NOT NULL, src_id TEXT NOT NULL, wake_id TEXT NOT NULL DEFAULT '')")
    db.execute("CREATE TABLE IF NOT EXISTS her_log_standby (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, "
               "state TEXT NOT NULL, since REAL NOT NULL, seen REAL NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS her_log_erased (log_id INTEGER PRIMARY KEY, at REAL NOT NULL, "
               "by TEXT NOT NULL CHECK (by='him'))")
    db.execute("CREATE TABLE IF NOT EXISTS her_log_void (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, "
               "src_table TEXT NOT NULL, src_id TEXT NOT NULL, at REAL NOT NULL, gone INTEGER NOT NULL)")
    never = "BEGIN SELECT RAISE(ABORT, 'her_log is append-only'); END"
    same = " AND ".join(f"NEW.{c} IS OLD.{c}" for c in COLS if c != "text")
    for name, on in (("her_log_no_delete", "DELETE ON her_log "), ("her_log_erased_no_delete", "DELETE ON her_log_erased "),
                     ("her_log_erased_no_update", "UPDATE ON her_log_erased "),
                     # 只有 erase 先記下「他刪的」那幾列，可以把文字清掉；其他欄位、其他列都不能動
                     ("her_log_no_update", f"UPDATE ON her_log WHEN NOT ({same} AND NEW.text = CASE OLD.src_table WHEN '' THEN "
                                           f"'{ERASED}' ELSE '' END AND EXISTS (SELECT 1 FROM her_log_erased WHERE log_id=OLD.id)) ")):
        sql = f"CREATE TRIGGER {name} BEFORE {on}{never}"
        was = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?", (name,)).fetchone()
        if was is None or was[0] != sql:  # 之前的庫換成新的規則
            with db:
                db.execute(f"DROP TRIGGER IF EXISTS {name}")
                db.execute(sql)


def has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


# ---------- 不拖住聊天 ----------
def busy(exc):
    """資料庫正被別人佔著（不是壞掉），等一下就好。"""
    return isinstance(exc, sqlite3.OperationalError) and any(w in str(exc) for w in ("locked", "busy"))


@contextlib.contextmanager
def quick(db):
    """這段的寫入：被佔住最多等 QUICK_MS，提交不等磁碟落盤；出來就還原。聊天那條連線在事件迴圈裡同步寫，等多久整個
    bridge 就停多久。只給寫錯過了還補得回來的用（舊表已經落盤，每天對帳會補）。
    同一條連線上別人寫到一半還沒提交，也當被佔住：交易裡不能改 synchronous，硬寫還會把他那一半一起提交。"""
    with xl_sqlite.hold(db):
        if db.in_transaction:
            raise sqlite3.OperationalError("connection busy: someone else's transaction is still open")
        was = [(name, db.execute(f"PRAGMA {name}").fetchone()[0]) for name in ("busy_timeout", "synchronous")]
        try:
            db.execute(f"PRAGMA busy_timeout={QUICK_MS}")
            db.execute("PRAGMA synchronous=NORMAL")
            yield
        finally:
            for name, value in was:
                db.execute(f"PRAGMA {name}={value}")


# ---------- standby（接點說明在 app.STANDBY） ----------
# 開關在 bridge 裡。她的工具和 xl-host 是別的行程，所以 bridge 把「開著／關著」和時間公布在 her_log_standby。
# 最後說開著就一直算開著；說關著的，太久沒再公布就當讀不到。
def standby_state(db, owner, now=None):
    """'off'／'on'／'unknown'（讀不到）。只有明確說關著才是 off。"""
    try:
        if SWITCH is not None:
            value = SWITCH(owner)
            return "off" if value is False else "on" if value is True else "unknown"
        row = db.execute("SELECT state, seen FROM her_log_standby WHERE owner=? ORDER BY id DESC LIMIT 1",
                         (str(owner or ""),)).fetchone() if has(db, "her_log_standby") else None
    except Exception as exc:  # noqa: BLE001
        LOG.warning("her_log standby switch unreadable (%s)", type(exc).__name__)
        return "unknown"
    stamp = time.time() if now is None else float(now)
    return "unknown" if row is None or (row[0] == "off" and stamp - row[1] > STALE) else row[0]


def told_standby(db, owner):
    """bridge 說 standby 開著嗎：掛給別的行程的 line_deliver.STANDBY_ON（醒不醒、帶不帶他區）。這裡只有明確開著才算，讀不到照平常。
    要不要寫進帳另外看 standby_state，那邊讀不到就不寫。"""
    return standby_state(db, owner) == "on"


def publish_standby(db, owner, state=None, now=None):
    """bridge 公布現在是開還是關（state 沒給就問開關），回公布了沒。狀態沒變、中間沒斷過就只更新時間，不然另起一列。
    關著的剛好被佔住就先不公布，publish_loop 過幾秒會補。"""
    stamp = time.time() if now is None else float(now)
    try:
        state = state or standby_state(db, owner)
        if state == "on":
            _let_others_finish(db)
        with contextlib.nullcontext() if state == "on" else quick(db):
            if not has(db, "her_log_standby"):  # 全新的庫，第一次
                init(db)
            with db:
                row = db.execute("SELECT id, state, seen FROM her_log_standby WHERE owner=? ORDER BY id DESC LIMIT 1",
                                 (owner,)).fetchone()
                if row and row[1] == state and stamp - row[2] <= STALE:
                    db.execute("UPDATE her_log_standby SET seen=? WHERE id=?", (stamp, row[0]))
                else:
                    db.execute("INSERT INTO her_log_standby (owner, state, since, seen) VALUES (?, ?, ?, ?)",
                               (owner, state, stamp, stamp))
        _MISSED.discard(owner)
        return True
    except Exception as exc:  # noqa: BLE001 - 公布不了，別的行程過一會就當讀不到、不寫
        _MISSED.add(owner)
        if busy(exc) and state != "on":
            LOG.info("her_log standby switch not published this time (busy)")
        else:
            failed(db, "publish_standby", type(exc).__name__, exc=exc)
        return False


def _let_others_finish(db):
    """要開 standby，同一條連線上卻有別人寫到一半：等一下。等不到就照公布，他那一半會跟著提交——別的行程不知道 standby 開了、
    照寫照讀，比那個嚴重。"""
    until = time.monotonic() + ON_WAIT
    while getattr(db, "in_transaction", False) and time.monotonic() < until:
        time.sleep(0.01)
    if getattr(db, "in_transaction", False):
        LOG.warning("her_log standby switch published together with an unfinished transaction")


def standby_spans(db, owner):
    """[(狀態, 從, 到)]，照公布的紀錄。on 算到下一次公布為止（bridge 半路死掉也算開著），off 只算到最後一次公布再加 STALE。"""
    rows = db.execute("SELECT state, since, seen FROM her_log_standby WHERE owner=? ORDER BY id",
                      (owner,)).fetchall() if has(db, "her_log_standby") else []
    ends = [r[1] for r in rows[1:]] + [float("inf")]
    return [(state, since, end if state == "on" else min(end, seen + STALE)) for (state, since, seen), end in zip(rows, ends)]


async def publish_loop(db, owner_of):
    """bridge 的背景工作：一開機就公布，之後每 BEAT 秒一次；哪裡沒公布成（_MISSED）就過 RETRY 秒補，不睡滿。
    一直沒公布成超過 STALE 記一筆：那時別的行程已經當讀不到、她的事不寫進帳了。"""
    since = time.time()  # 上次公布成功（或上次記過）是什麼時候
    while True:
        try:
            owner = owner_of()
            done = not owner or publish_standby(db, owner)
            if done:
                since = time.time()
            elif time.time() - since > STALE:
                failed(db, "publish_standby", "held_too_long")
                since = time.time()
        except Exception as exc:  # noqa: BLE001
            failed(db, "publish_standby", type(exc).__name__, exc=exc)
            done = True  # 不是被佔住（例如還不知道主人是誰）：照平常的間隔再試
        slept = 0
        while slept < BEAT:
            await asyncio.sleep(RETRY)
            slept += RETRY
            if not done or _MISSED:
                break


def _open_to(db, owner, where):
    state = standby_state(db, owner)
    if state == "unknown":
        failed(db, where, "standby_unknown")
    return state == "off"


# ---------- 寫不進去要看得到 ----------
def _errors_path(db):
    row = next((r for r in db.execute("PRAGMA database_list") if r[1] == "main"), None)
    return Path(row[2]).with_name(ERRORS_NAME) if row and row[2] else None


def failed(db, where, error, *, src_table="", src_id="", now=None, exc=None):
    """記一筆失敗：在哪、錯誤類別、來源編號。不含內容。給 exc 就多記資料庫自己的那句錯誤和當時是不是有交易開著；
    只收 sqlite 的 OperationalError，它的訊息只有狀態和表名，沒有寫入的值。"""
    row = {"at": time.time() if now is None else float(now), "where": str(where), "error": str(error)[:60],
           "src": f"{src_table}:{src_id}" if src_table else ""}
    if isinstance(exc, sqlite3.OperationalError):
        row.update(why=str(exc)[:120], in_tx=bool(getattr(db, "in_transaction", False)))
    LOG.warning("her_log failed at %s (%s) %s %s", row["where"], row["error"], row["src"], row.get("why", ""))
    try:
        path = _errors_path(db)
        if path is None:
            _MEMORY_ERRORS.append(row)
            return
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001 - 檔也寫不進去：至少留在這個行程裡，/health 照樣數
        LOG.error("her_log error file not writable (%s)", type(exc).__name__)
        _MEMORY_ERRORS.append(row)


def errors(db, since):
    """since 之後的失敗，舊的在前（檔案只看最後 64KB）。"""
    rows = list(_MEMORY_ERRORS)
    path = _errors_path(db)
    if path is not None and path.is_file():
        with open(path, "rb") as fh:
            fh.seek(max(0, path.stat().st_size - 65536))
            for line in fh.read().decode("utf-8", "replace").splitlines():
                try:
                    rows.append(json.loads(line))
                except ValueError:  # 從中間切開的第一行
                    continue
    return sorted((r for r in rows if r["at"] >= since), key=lambda r: r["at"])


# ---------- 寫 ----------
def write(db, owner, kind, text="", *, side, actor, at=None, matter=None, to_him=False, due_at=None, valid_from=None,
          valid_to=None, supersedes=None, src_table="", src_id="", evidence=(), now=None):
    """加一列，回編號。同一個來源（src_table, src_id, kind）已經有了就回 0；standby 開著或寫不進去回 None（失敗會記錄，不丟例外）。
    matter＝同一件事第一列的編號；不給就是新的一件。"""
    try:
        if not _open_to(db, owner, "write"):
            return None
        with db:
            return insert(db, owner, kind, text, side=side, actor=actor, at=at, matter=matter, to_him=to_him, due_at=due_at,
                          valid_from=valid_from, valid_to=valid_to, supersedes=supersedes, src_table=src_table, src_id=src_id,
                          evidence=evidence, now=now)
    except Exception as exc:  # noqa: BLE001 - 記不進去不能弄壞她正在做的事，但一定要看得到
        failed(db, "write", type(exc).__name__, src_table=src_table, src_id=src_id, now=now)
        return None


def insert(db, owner, kind, text="", *, side, actor, at=None, matter=None, to_him=False, due_at=None, valid_from=None,
           valid_to=None, supersedes=None, src_table="", src_id="", evidence=(), now=None):
    """write 裡面那一句，給一次寫很多列的用：不看 standby、不提交、錯了丟例外，由叫的人管。"""
    stamp = time.time() if now is None else float(now)
    row = db.execute(
        "INSERT INTO her_log (owner, at, recorded_at, side, actor, kind, text, matter, to_him, due_at, valid_from, "
        "valid_to, supersedes, src_table, src_id, evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (src_table, src_id, kind) WHERE src_table<>'' DO NOTHING RETURNING id",
        (str(owner or ""), stamp if at is None else float(at), stamp, side, actor, kind, str(text or ""), matter,
         int(bool(to_him)), due_at, valid_from, valid_to, supersedes, src_table, str(src_id),
         json.dumps([[str(t), str(i)] for t, i in evidence], ensure_ascii=False))).fetchall()
    return int(row[0][0]) if row else 0


# ---------- 讀 ----------
# 索引列的原文在哪：表 → 一列的內容
BODY = {
    "xl_mind": "SELECT what || CASE COALESCE(why, '') WHEN '' THEN '' ELSE char(10) || why END FROM xl_mind WHERE id=?",
    "inner_self": "SELECT text FROM inner_self WHERE id=?",
    "xl_wake_runs": "SELECT CASE outcome WHEN 'error' THEN '這次醒來中途斷掉了' ELSE note END FROM xl_wake_runs WHERE wake_id=?",
    "xl_diary": "SELECT text FROM xl_diary WHERE id=?",
    # 滑到的寫明是別人發的、他傳的寫明是他傳的；後面是她自己記的話和網址，原文不在這裡
    "ownlife_notes": "SELECT CASE WHEN source='owner_shared' THEN '他傳給我看的：' WHEN url<>'' AND source IN "
                     "('ig_login', 'threads_login', 'instagram', 'threads') THEN '滑到別人發的貼文：' ELSE '' END || "
                     "COALESCE(title, '') || char(10) || note || CASE url WHEN '' THEN '' ELSE char(10) || url END "
                     "FROM ownlife_notes WHERE id=?",
    "xl_cabinet": "SELECT topic || char(10) || text || CASE because WHEN '' THEN '' ELSE '（因為' || because || '）' END "
                  "FROM xl_cabinet WHERE id=?",
    "mood_events": "SELECT what || char(10) || view FROM mood_events WHERE id=?",
    "mood_event_log": "SELECT e.what || char(10) || CASE l.kind WHEN 'judge' THEN COALESCE(json_extract(l.text, '$.view'), "
                      "json_extract(l.text, '$.handling'), '') WHEN 'closure' THEN l.closure_after || ' ' || l.text "
                      "ELSE l.text END FROM mood_event_log l JOIN mood_events e ON e.id=l.event_id WHERE l.id=? AND l.kind<>'redone'",
    "mood_log": "SELECT COALESCE(label, '') || char(10) || COALESCE(cause, '') FROM mood_log WHERE id=?",
    "life_log": "SELECT what FROM life_log WHERE id=?",
    "life_sched": "SELECT CASE WHEN kind<>'wake' THEN text ELSE CASE source WHEN 'plan_note' THEN '留話給下次醒來的自己' ELSE "
                  "CASE source WHEN 'plan_sleep' THEN '去睡，定了 ' ELSE '定了 ' END || strftime('%m/%d %H:%M', due, 'unixepoch', "
                  "'localtime') || ' 再醒' END || CASE text WHEN '' THEN '' ELSE '：' || text END END FROM life_sched WHERE id=?",
    "selfwork_log": "SELECT ask || char(10) || reply FROM selfwork_log WHERE request_id=?",
}


def taken_back(db, owner):
    """他刪掉或退回的：{(表, 編號)}，連同那件事更早的說法；心事和心情是整件。讀的時候才算，還原了自然又看得到。
    她自己放下、改寫的，和只是過期的，都不在裡面。"""
    owner, seeds, out = str(owner), set(), set()
    if not has(db, "her_log"):
        return out
    for table, key in (("inner_self", "id"), ("xl_mind", "id"), ("selfwork_log", "request_id")):  # 原表那列真的刪了
        if has(db, table):
            seeds |= {(table, r[0]) for r in db.execute(
                f"SELECT DISTINCT src_id FROM her_log h WHERE owner=? AND src_table=? AND NOT EXISTS "
                f"(SELECT 1 FROM {table} t WHERE t.{key}=h.src_id)", (owner, table))}
    for table, sql in (
            ("xl_mind", "SELECT id FROM xl_mind m WHERE owner=? AND state='dropped' AND src='restore' AND NOT EXISTS "
                        "(SELECT 1 FROM xl_mind n WHERE n.supersedes=m.id)"),
            ("mood_events", "SELECT id FROM mood_events WHERE sender=? AND invalid_at IS NOT NULL"),
            ("xl_cabinet", "SELECT id FROM xl_cabinet WHERE owner=? AND invalid_at IS NOT NULL AND superseded_by IS NULL "
                           "AND dropped=0")):
        if has(db, table):
            seeds |= {(table, str(r[0])) for r in db.execute(sql, (owner,))}
    seeds |= _deleted_memories(db)
    for table, src_id in seeds:
        out.add((table, src_id))
        for row, matter in db.execute("SELECT id, COALESCE(matter, id) FROM her_log WHERE src_table=? AND src_id=?",
                                      (table, src_id)).fetchall():
            whole = table in ("xl_mind", "mood_events")
            out |= {tuple(r) for r in db.execute(
                "SELECT src_table, src_id FROM her_log WHERE (id=? OR matter=?) AND id<=? AND src_table<>''",
                (matter, matter, 1 << 62 if whole else row))}
            out |= _schedules(db, matter)
    return out


def voided(db, owner):
    """帳上記著作廢的：{(表, 編號)}。"""
    return {(t, i) for t, i, gone, _last in db.execute(
        "SELECT src_table, src_id, gone, MAX(id) FROM her_log_void WHERE owner=? GROUP BY src_table, src_id", (str(owner),))
        if gone} if has(db, "her_log_void") else set()


def note_void(db, owner, now=None):
    """把「他刪掉或退回的」寫進帳（還原了再補一列），回新記幾列。現在讀的時候還是照舊表算（taken_back）；拆掉舊表之後，
    哪些不算數只剩這裡知道。每天對帳、他刪除、退回的時候叫。"""
    if db is None or not owner or not has(db, "her_log") or not _open_to(db, owner, "void"):
        return 0
    init(db)
    stamp = time.time() if now is None else float(now)
    real, known = taken_back(db, owner), voided(db, owner)
    rows = [(str(owner), t, str(i), stamp, int((t, i) in real)) for t, i in sorted(real ^ known)]
    if rows:
        with db:
            db.executemany("INSERT INTO her_log_void (owner, src_table, src_id, at, gone) VALUES (?, ?, ?, ?, ?)", rows)
    return len(rows)


def _schedules(db, matter):
    """替這一件排的時間（life_sched）：這件沒了，它也跟著。"""
    return {("life_sched", str(r[0])) for r in db.execute(
        "SELECT id FROM life_sched WHERE source=? OR source IN (SELECT src_table || ':' || src_id FROM her_log "
        "WHERE id=? OR matter=?)", (f"her_log:{matter}", matter, matter))} if has(db, "life_sched") else set()


def erase(db, owner, pairs, now=None):
    """他按了刪除：這幾件（[(舊表, 編號)]）在帳上的文字真的清掉，回清了幾列。編號、時間、哪件事都留著，her_log_erased 記
    是他清的、什麼時候。清的範圍：那一條、更早的說法、她為那件事在帳上寫的話、替它排的時間。
    全程式只有這裡清得掉（觸發器只認 her_log_erased 有記的列）。目的只有「他刪的就真的沒有」：她自己改寫、放下、過期的，
    和他按「退回」的都不經過這裡，照留。"""
    if db is None or not owner or not pairs or not has(db, "her_log"):
        return 0
    init(db)
    owner, stamp, rows, plans = str(owner), time.time() if now is None else float(now), set(), set()
    for table, src_id in {(t, str(i)) for t, i in pairs}:
        for row, matter in db.execute("SELECT id, COALESCE(matter, id) FROM her_log WHERE owner=? AND src_table=? AND src_id=?",
                                      (owner, table, src_id)).fetchall():
            after = db.execute("SELECT MIN(id) FROM her_log WHERE matter=? AND id>? AND src_table<>'' AND src_id<>?",
                               (matter, row, src_id)).fetchone()[0]  # 之後另外有新說法的，新的那幾列不動
            if table == "xl_mind" or after is None:
                after = 1 << 62
                plans |= {i for _t, i in _schedules(db, matter)}
            rows |= {r[0] for r in db.execute("SELECT id FROM her_log WHERE owner=? AND (id=? OR matter=?) AND id<?",
                                              (owner, matter, matter, after))}
    rows |= {r[0] for i in plans for r in db.execute(
        "SELECT id FROM her_log WHERE owner=? AND src_table='life_sched' AND src_id=?", (owner, i))}
    with xl_sqlite.hold(db):
        db.execute("PRAGMA secure_delete=ON")  # 清掉的字不留在檔案的空白處
        with db:
            db.executemany("INSERT OR IGNORE INTO her_log_erased (log_id, at, by) VALUES (?, ?, 'him')", [(r, stamp) for r in rows])
            done = sum(db.execute("UPDATE her_log SET text=CASE src_table WHEN '' THEN ? ELSE '' END WHERE id=? AND text NOT IN "
                                  "('', ?)", (ERASED, r, ERASED)).rowcount for r in rows)
            if plans:
                db.executemany("UPDATE life_sched SET status='dropped', done_at=? WHERE id=? AND status='open'",
                               [(stamp, int(i)) for i in plans])
    note_void(db, owner, now=now)
    return done


def erased(db):
    return {r[0] for r in db.execute("SELECT log_id FROM her_log_erased")} if has(db, "her_log_erased") else set()


def finish_erasing(db, owner):
    """他在記憶頁刪過、帳上卻還留著字的（刪的當下還沒進帳，或這個功能以前刪的）：補清。只看有他按刪除紀錄的。"""
    pairs = _deleted_memories(db)
    left = [p for p in pairs if db.execute("SELECT 1 FROM her_log WHERE src_table=? AND src_id=? AND text<>''", p).fetchone()]
    return erase(db, owner, left)


def _deleted_memories(db):
    """他在記憶頁刪掉的（line/self 那幾條）是哪一列來的。之後她又說了一次的不算。"""
    if not has(db, "self_change_log") or not has(db, "selfmem_sync"):
        return set()
    import line_selfmem  # noqa: PLC0415 - line_selfmem 也 import 這裡
    rows = db.execute("SELECT c.id, c.at, s.src FROM self_change_log c JOIN selfmem_sync s ON s.memory_id=c.item "
                      "WHERE c.system='selfmem' AND c.actor='him' AND c.trigger_refs LIKE '%\"op:delete\"%'").fetchall()
    if not rows:
        return set()
    import xl_selfchange  # noqa: PLC0415
    dead, out = xl_selfchange.rolled_back(db), set()
    for change, at, src in rows:
        table, src_id = line_selfmem.source_of(src)
        again = db.execute("SELECT 1 FROM inner_self WHERE id=? AND last_at>?", (src_id, at)).fetchone() \
            if table == "inner_self" and has(db, table) else None
        if table and change not in dead and not again:
            out.add((table, src_id))
    return out


def reading(db, owner):
    """她記得的自己的事現在照帳看嗎（設定頁 ob_self_log）。讀不到設定就照舊表，記一筆。"""
    try:
        if db is None or not owner or not has(db, "her_log"):
            return False
        import xl_shared  # noqa: PLC0415 - xl_shared 也 import 這裡
        return xl_shared.option(db, owner, "ob_self_log") == "on"
    except Exception as exc:  # noqa: BLE001
        failed(db, "reading", type(exc).__name__)
        return False


def standing(db, owner, table, rows, key=lambda row: row[0]):
    """舊表撈出來的列裡，照帳看還算數的：後來改口的、他刪掉或撤回的拿掉；還沒記進帳的照留。沒在讀帳就原樣回。"""
    rows = list(rows)
    if not rows or not reading(db, owner):
        return rows
    old = {r[0] for r in db.execute(
        "SELECT h.src_id FROM her_log h WHERE h.owner=? AND h.src_table=? GROUP BY h.src_id HAVING "
        "SUM(NOT EXISTS (SELECT 1 FROM her_log n WHERE n.supersedes=h.id))=0", (str(owner), table))}
    back = taken_back(db, owner)
    return [r for r in rows if str(key(r)) not in old and (table, str(key(r))) not in back]


def before(db, owner, table):
    """這張表裡改過的事以前怎麼說：{編號: [更早的列，舊的在前]}。"""
    if standby_state(db, owner) != "off":
        return {}
    chains = {}
    for row in _bodies(db, owner, _rows(
            db, "h.owner=? AND COALESCE(h.matter, h.id) IN (SELECT COALESCE(matter, id) FROM her_log WHERE owner=? AND "
                "src_table=? GROUP BY 1 HAVING COUNT(*)>1)", (str(owner), str(owner), table)), None):
        chains.setdefault(row["matter"], []).append(row)
    out = {}
    for rows in chains.values():
        for i, row in enumerate(rows):
            older = [r for r in rows[:i] if (r["src_table"], r["src_id"]) != (row["src_table"], row["src_id"])]
            if row["src_table"] == table and older:
                out[row["src_id"]] = older
    return out


def heard(db, owner, ids):
    """這幾件舊工作，帳上記的他那句話：{編號: 原話}（沒留下來就是空的）。沒在讀帳就都不給。"""
    if not ids or not reading(db, owner) or standby_state(db, owner) != "off":
        return {}
    rows = _rows(db, f"h.owner=? AND h.src_table='selfwork_log' AND h.kind='heard' AND h.src_id IN ({','.join('?' * len(ids))})",
                 (str(owner), *ids))
    return {r["src_id"]: r["text"] if r["actor"] == "him" else "" for r in _bodies(db, owner, rows, None)}


def _bodies(db, owner, rows, archive):
    """每列補上 text（索引列去原表或封存庫拿）；拿不到的（原表刪了、封存庫打不開）和他刪掉、撤回的不列。"""
    import xl_shared  # noqa: PLC0415
    back, gone = (taken_back(db, owner), erased(db)) if rows else ((), ())
    rows = [r for r in rows if (r["src_table"], r["src_id"]) not in back
            and not (r["id"] in gone and r["src_table"] in ("", "selfwork_log"))]  # 還原後，有原表的讀原表
    out, tables = [], {t for t in BODY if has(db, t)}
    said = [r for r in rows if not r["text"] and any(t == "archive" for t, _i in r["evidence"])]
    with xl_shared.opened(xl_shared.archive_source(db, archive) if said else None) as conn:
        for row in rows:
            if not row["text"]:
                ref = next((i for t, i in row["evidence"] if t == "archive"), None)
                if ref is not None:
                    got = conn.execute("SELECT content FROM archive WHERE msg_id=?", (ref,)).fetchone() if conn else None
                else:
                    got = (db.execute(BODY[row["src_table"]], (row["src_id"],)).fetchone()
                           if row["src_table"] in tables else None)
                row["text"] = str(got[0] or "").strip() if got else ""
            if row["text"]:
                out.append(row)
    return out


def _rows(db, where, args):
    """[{欄位…, matter, current}]，舊的在前。matter 是空的就是它自己；current＝沒有被後來的一列取代。"""
    got = db.execute(f"SELECT {', '.join('h.' + c for c in COLS)}, NOT EXISTS (SELECT 1 FROM her_log n "
                     f"WHERE n.supersedes=h.id) FROM her_log h WHERE {where} ORDER BY h.at, h.id", args).fetchall()
    out = []
    for values in got:
        row = dict(zip((*COLS, "current"), values))
        row.update(matter=row["matter"] or row["id"], to_him=bool(row["to_him"]), current=bool(row["current"]),
                   evidence=[tuple(e) for e in json.loads(row["evidence"])])
        out.append(row)
    return out


def _readable(db, owner, where):
    return db is not None and bool(owner) and _open_to(db, owner, where) and has(db, "her_log")


def recent(db, owner, reader, budget, *, now=None, archive=None, since=0, until=None, side="", kinds=(), chars=None):
    """這個 reader 還沒看過的新事：(列, 還有幾筆沒帶)。只看最近 RECENT_DAYS 天、還有效、不是程式搬的；
    budget 字放不下就留最新的（最新那筆一定帶），舊的在前。since／until／side／kinds 再縮小範圍，chars＝一筆最多算幾字。
    帶給她、那一輪也成功了，才由叫的人 mark_shown。"""
    if not _readable(db, owner, "recent"):
        return [], 0
    stamp = time.time() if now is None else float(now)
    rows = [r for r in _rows(db, "h.owner=? AND h.at>=? AND h.at<=? AND h.actor<>'program' AND h.id NOT IN "
                                 "(SELECT log_id FROM her_log_shown WHERE reader=?)",
                             (str(owner), max(since, stamp - RECENT_DAYS * 86400), stamp if until is None else min(until, stamp),
                              str(reader)))
            if r["current"] and side in ("", r["side"]) and (not kinds or r["kind"] in kinds)]
    rows = _bodies(db, owner, rows, archive)
    kept, used = [], 0
    for row in reversed(rows):
        size = len(row["text"]) if chars is None else min(len(row["text"]), chars)
        if budget <= 0 or (kept and used + size > budget):
            break
        kept.insert(0, row)
        used += size
    return kept, len(rows) - len(kept)


def mark_shown(db, reader, ids, *, wake_id="", now=None):
    """這幾列這個 reader 看過了：下次 recent 不再給。寫不進去就下次再帶一次，記一筆。"""
    ids = [int(i) for i in ids]
    if not ids or not has(db, "her_log_shown"):
        return
    stamp = time.time() if now is None else float(now)
    try:
        with quick(db), db:
            db.executemany("INSERT INTO her_log_shown (reader, log_id, at, wake_id) VALUES (?, ?, ?, ?)",
                           [(str(reader), i, stamp, str(wake_id)) for i in ids])
    except Exception as exc:  # noqa: BLE001 - 記不了不能弄壞這一輪
        failed(db, "mark_shown", type(exc).__name__)


def search(db, owner, query="", *, start=None, end=None, kinds=(), matter=None, limit=20, archive=None):
    """找帳：最像的在前（字面比對，不看新舊）；沒給 query 就新的在前。一件事只回一列：改過的回現在的說法，earlier＝以前
    還有幾列，latest＝這件事後來的進展。給 matter 就回那件事從頭到尾每一列，舊的在前。"""
    if not _readable(db, owner, "search"):
        return []
    if matter is not None:
        return _bodies(db, owner, _rows(db, "h.owner=? AND COALESCE(h.matter, h.id)=?", (str(owner), int(matter))), archive)
    rows = _bodies(db, owner, _rows(db, "h.owner=? AND h.at>=? AND h.at<?",
                             (str(owner), 0 if start is None else start, 1e12 if end is None else end)), archive)
    if kinds:
        rows = [r for r in rows if r["kind"] in kinds]
    if str(query or "").strip():
        import line_context  # noqa: PLC0415 - 同一套字面分數，不另寫一份
        scores = line_context.lex_scores(query, {r["id"]: r["text"] for r in rows})
        rows = [r for r in rows if r["id"] in scores]
        rows.sort(key=lambda r: (scores[r["id"]][0], r["at"], r["id"]), reverse=True)
    else:
        rows.reverse()
    hits = {}
    for row in rows:
        hits.setdefault(row["matter"], row)
        if len(hits) >= limit:
            break
    chains = {}
    for row in _bodies(db, owner, _rows(db, f"h.owner=? AND COALESCE(h.matter, h.id) IN ({','.join('?' * len(hits))})",
                                        (str(owner), *hits)), archive):
        chains.setdefault(row["matter"], []).append(row)
    out = []
    for matter, hit in hits.items():
        chain = chains.get(matter, [])
        for row in chain:  # 舊到新：命中的那列後來被取代，就換成新的說法
            if row["supersedes"] == hit["id"]:
                hit = row
        out.append({**hit, "latest": chain[-1] if chain and chain[-1]["id"] != hit["id"] else None,
                    "earlier": sum(r["id"] < hit["id"] for r in chain)})
    return out


def open_matters(db, owner, *, program=False):
    """想做的、答應過的、還沒有下文的事，一件一列（最新那列，附 opened＝什麼時候開始）。答應他的在前，再照開始的先後。
    整件都是程式搬來的不列；program=True 才一起列。"""
    if not _readable(db, owner, "open_matters"):
        return []
    chains = {}
    for row in _rows(db, "h.owner=?", (str(owner),)):
        chains.setdefault(row["matter"], []).append(row)
    out = []
    for rows in chains.values():
        last = rows[-1]
        if rows[0]["kind"] not in OPENS or last["kind"] in CLOSED:
            continue
        if program or any(r["actor"] != "program" for r in rows):
            out.append({**last, "opened": rows[0]["at"], "to_him": rows[0]["to_him"]})
    out = _bodies(db, owner, out, None)
    return sorted(out, key=lambda r: (not r["to_him"], r["opened"], r["id"]))


def unfinished(db, owner):
    """還沒完的事（matters 裡還開著的），三邊看的清單、鏡子、對照都從這裡拿。"""
    return [i for i in matters(db, owner) if not i["closed"]]


def matters(db, owner):
    """想做的、答應過的、掛在心上的，結了的也在（closed），一件一列：答應他的、想做的、掛在心上的都在這一份，三邊（聊天、做事、醒來）讀的是同一份。
    同一件在幾本舊表都有的只列一次（also＝其他幾處）：排程註明是哪件心事的就是那件；其他要整句一樣才算同一件，不硬配。
    結不結案看那件事自己的最後一列；接過來的排程被程式收掉不算她結了。舊城市生活排的假行程不列。
    [{matter, last, table, src, kind, what, why, by, last_by, last_kind, evidence, to_him, opened, at, due_at, state, also,
    closed, same_as}]，先開始的在前。same_as＝併到哪一件（併掉的 closed 也是 True）。"""
    if not _readable(db, owner, "matters"):
        return []
    chains = {}
    for row in _rows(db, "h.owner=? AND COALESCE(h.matter, h.id) IN (SELECT id FROM her_log WHERE owner=? AND matter IS NULL "
                         "AND kind IN ('want', 'promise') AND src_table<>'life_log')", (str(owner), str(owner))):
        chains.setdefault(row["matter"], []).append(row)
    home = {(r["src_table"], r["src_id"]): matter for matter, rows in chains.items() for r in rows if r["src_table"]}
    whole = {r["id"]: r["text"] for r in _bodies(db, owner, [dict(r) for rows in chains.values() for r in rows], None)}
    aliases, items = {}, {}
    for matter, rows in chains.items():
        mine = [r for r in rows if not r["src_table"] and r["actor"] != "program"]  # 只在帳上的事，她說過的為準
        last, told = (mine or rows)[-1], [r for r in rows if r["src_table"] and r["id"] in whole]
        if not told:  # 他刪掉的、原文不在了的
            continue
        what, _, why = whole[told[-1]["id"]].partition("\n")
        items[matter] = {
            "matter": matter, "last": last["id"], "table": rows[0]["src_table"], "src": told[-1]["src_id"], "kind": rows[0]["kind"],
            "what": what, "why": whole.get(last["id"], "") if mine else why, "by": rows[0]["actor"], "to_him": rows[0]["to_him"],
            "opened": rows[0]["at"], "at": last["at"], "due_at": last["due_at"] if mine or rows[0]["src_table"] == "xl_mind" else rows[0]["due_at"], "also": [],
            "state": {"paused": "later", "changed": "doing"}.get(last["kind"], "want") if mine else "want",
            "closed": last["kind"] in (*CLOSED, "view"), "same_as": None, "last_by": last["actor"], "last_kind": last["kind"],
            "evidence": sorted({e for r in rows for e in r["evidence"]})}
        ref = next((e for e in rows[0]["evidence"] if e[0] in ("xl_mind", "her_log")), None)
        if rows[0]["src_table"] == "life_sched" and ref:
            aliases[matter] = int(ref[1]) if ref[0] == "her_log" else home.get(ref)
    same = lambda text: "".join(text.casefold().split())  # noqa: E731
    hosts = {}
    for matter, item in items.items():
        if item["table"] == "xl_mind":
            hosts.setdefault(same(item["what"]), []).append(matter)
    for matter, item in items.items():
        if item["table"] == "xl_mind" or aliases.get(matter):
            continue
        twins = [m for m in hosts.get(same(item["what"]), []) if not items[m]["closed"] or items[m]["at"] >= item["opened"]]
        if twins:
            aliases[matter] = twins[-1]
        else:
            hosts.setdefault(same(item["what"]), []).append(matter)
    for matter, host in aliases.items():
        if host is None or host == matter:
            continue
        items[matter].update(closed=True, same_as=host)  # 那件心事被他刪掉的話，它的排程也不再單獨出現
        if host in items:
            items[host]["also"].append((items[matter]["table"], items[matter]["src"]))
    return list(items.values())


# ---------- /health ----------
def health(db, now=None):
    """幾列、最近一次對帳、連續幾天一致、24 小時內寫失敗幾次。帳還沒建又沒有錯就回 None。"""
    stamp = time.time() if now is None else float(now)
    bad = errors(db, stamp - 86400)
    out = {}
    if has(db, "her_log"):
        import her_log_old  # noqa: PLC0415
        out = {"rows": db.execute("SELECT COUNT(*) FROM her_log").fetchone()[0], **her_log_old.status(db, stamp)}
    if bad:
        out.update(errors_24h=len(bad), last_error=bad[-1]["error"], last_error_at=int(bad[-1]["at"]))
    return out or None

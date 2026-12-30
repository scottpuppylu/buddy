"""夥伴共享的心事與牽掛帳本（xl_mind）。

讓夥伴像一個完整的人一樣：
- 清楚區分「想做／答應過／掛念／想問／打算」（want／doing／later）和「已經做完」（done）；
- 所有角落共用這本帳：chat、work、life、reach、pet、mood；
- 只新增不覆蓋：狀態改變時寫一筆新列、supersedes 指回上一版，refs 指回真事；
- 也管：牽掛帳本、[LATER n] 延後標記、沒叫工具卻說查了就自動記待辦。
"""
from __future__ import annotations

import collections
import datetime
import hashlib
import json
import logging
import math
import re
import sqlite3
import time

import her_name

LOG = logging.getLogger("line.xl_mind")

KINDS = ("want", "promise", "care", "ask", "plan", "worry")
KIND_LABELS = {
    "want": "想做／想看",
    "promise": "答應過",
    "care": "掛念他",
    "ask": "想問他",
    "plan": "打算",
    "worry": "擔心",  # 擔心他（在意，不是要管他；程式不擋她怎麼說）
}
HEARD = "heard"  # 聊天裡提過、可以去做的事：只記誰說了什麼，要不要做她醒來看到時自己決定。她的工具不能直接記這種
KIND_LABELS[HEARD] = "聊天提過的"
DOMAINS = ("chat", "work", "life", "reach", "pet", "mood")
STATES = ("want", "doing", "done", "later", "dropped")
OPEN_STATES = ("want", "doing", "later")
LEDGER = 900000  # 只在她的帳上、心事帳沒有的事（聊天裡說的「等等跟你說」、便宜模型代記的承諾）：編號＝這個數＋帳上那件的編號
SIDE = {"promise": "his", "ask": "his", "care": "his", HEARD: "his"}  # 其他是她自己的（想做、打算、擔心）
CHAT_TURN, WAKE_TURN = 86400, 3600  # 輪著出現的事多久換一批：聊天一天一批（同一天看到的一樣），醒來每小時一批
HERS = ("mind_note", "read_later")  # 她自己用工具記的；同 her_log_old.MIND_HERS
DONE_SHOWN = 8  # 這一天做完的列幾件，再多就寫還有幾件
EVERY = 100000  # 全部開著的都看
PURPOSE = "xl_mind_extract"
EXTRACT_MAX_TOKENS = 6000  # 想的也算在裡面；一張表問完全部種類，每筆都附原話
EXTRACT_SECONDS = 90       # 背景做、沒有人在等；想完才寫，比別的短呼叫久

SETTINGS = {
    "mind_on": ("心裡掛著的事：每輪記得並從對話整理", ("on", "off"), "on"),
    "mind_scene_max": ("心裡掛著的事：每次最多帶幾件", ("3", "5", "8"), "5"),
}
HINTS = {
    "mind_on": "讓她清楚自己想做什麼、答應過什麼；關掉就不帶【我心裡掛著的事】也不在對話後抽新項目，舊帳不刪",
    "mind_scene_max": "聊天每輪、每次醒來最多擺幾件還在心上的事，其他的輪流出現；沒做完的不會被說成做過了",
}
OFF_REASONS = {}

LATER_TAG = re.compile(r"\[LATER\s*(\d{1,4})\s*(h|hr|hrs|小時|m|min|mins|分|分鐘)?\]", re.I)
SAY_ONLY = frozenset({"voice_reply", "map_button", "now_doing", "read_later", "say_to_him", "send_card", "pet_bubble", "desk"})  # 只是說話、記一句，查不到東西
_STATE_WORD = {
    "want": "想做",
    "doing": "正在做",
    "done": "已做完",
    "later": "稍後再做",
    "dropped": "放下了",
}


def _now(now=None):
    return time.time() if now is None else float(now)


def _day(stamp):
    return datetime.datetime.fromtimestamp(float(stamp)).strftime("%Y-%m-%d")


def _clean(text, limit=140):
    return " ".join(str(text or "").split())[:limit]


def _is_standby(owner):
    """standby 開著嗎（接點說明在 app.STANDBY）。"""
    try:
        import line_deliver  # noqa: PLC0415
        return bool(line_deliver.standby_on(owner))
    except Exception:  # noqa: BLE001 - 讀不到不擋
        return False


def _table_exists(db, name="xl_mind"):
    if db is None:
        return False
    try:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
    except sqlite3.Error:
        return False


def init(db):
    """建置 xl_mind 與每日整理計數表（append-only）。"""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS xl_mind (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            at REAL NOT NULL,
            kind TEXT NOT NULL,
            domain TEXT NOT NULL,
            what TEXT NOT NULL,
            why TEXT NOT NULL DEFAULT '',
            refs TEXT NOT NULL DEFAULT '[]',
            state TEXT NOT NULL DEFAULT 'want',
            supersedes INTEGER,
            src TEXT NOT NULL DEFAULT '',
            due_at REAL,
            day TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS xl_mind_owner_state ON xl_mind (owner, state, at);
        CREATE INDEX IF NOT EXISTS xl_mind_supersedes ON xl_mind (supersedes);
        CREATE INDEX IF NOT EXISTS xl_mind_domain ON xl_mind (owner, domain, at);
        CREATE TABLE IF NOT EXISTS xl_mind_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            day TEXT NOT NULL,
            at REAL NOT NULL,
            outcome TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS xl_mind_runs_day ON xl_mind_runs (owner, day);
    """)


# ---------- 設定 ----------
def setting(db, sender, name):
    spec = SETTINGS[name]
    if db is None or not sender:
        return spec[2]
    try:
        import line_inner  # noqa: PLC0415
        val = str(line_inner.setting(db, sender, name, spec[2]))
    except Exception:  # noqa: BLE001
        return spec[2]
    return val if val in spec[1] else spec[2]


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    val = "" if value is None else str(value).strip().strip('"')
    val = {"True": "on", "true": "on", "False": "off", "false": "off"}.get(val, val)
    if val not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, val)
    return f"{SETTINGS[name][0]}：{val}。"


# ---------- 核心帳本讀寫（append-only） ----------
def _grams(text):
    s = re.sub(r"[\s，。！？!?,.;:：「」『』（）()]+", "", str(text or "").casefold())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _key(text):
    return re.sub(r"\s+", "", str(text or "").casefold())


def _similar(a, b, strict=False):
    ca, cb = _key(a), _key(b)
    if not ca or not cb:
        return False
    if ca == cb or (len(ca) >= 3 and ca in cb) or (len(cb) >= 3 and cb in ca):
        return True
    ga, gb = _grams(ca), _grams(cb)
    need = 2 if min(len(ga), len(gb)) <= 5 else 3
    shared = len(ga & gb)
    # 「幫他查天氣」「幫他查股價」只共用「幫他／他查」兩個字組，舊規則就當成同一件，
    # 新事被吞掉還回「記好了」。現在共用的字組還要佔短的那句六成以上。
    if not strict:  # 關心他（感冒好了↔感冒還在發燒）、心情原因：主題對上就算
        return shared >= need
    return shared >= need and shared * 5 >= min(len(ga), len(gb)) * 3


def _row_to_dict(r):
    try:
        refs = json.loads(r[7] or "[]")
    except ValueError:
        refs = []
    return {
        "id": r[0], "owner": r[1], "at": float(r[2]), "kind": r[3], "domain": r[4],
        "what": r[5], "why": r[6] or "", "refs": refs if isinstance(refs, list) else [],
        "state": r[8], "supersedes": r[9], "src": r[10] or "", "due_at": r[11], "day": r[12] or "",
    }


def _ledger_rows(db, owner):
    """還沒完、但不在心事帳裡的事，寫成和心事同樣的一列（ledger＝帳上那件）。沒在讀帳就沒有，和以前一樣。"""
    import her_log  # noqa: PLC0415
    if not her_log.reading(db, owner) or her_log.standby_state(db, owner) != "off":
        return []
    return [{"id": LEDGER + u["matter"], "owner": str(owner), "at": u["at"], "kind": u["kind"], "domain": "chat", "what": u["what"],
             "why": u["why"], "refs": [], "state": u["state"], "supersedes": None, "src": u["table"], "due_at": u["due_at"],
             "day": _day(u["at"]), "opened": float(u["opened"]), "by": "我自己" if u["by"] == "her" else "聊天時程式", "root": None,
             "moves": None if u["at"] != u["opened"] else 0, "moved_at": float(u["at"]), "ledger": u} for u in her_log.unfinished(db, owner)
            if u["table"] != "xl_mind"]


def _ledger_row(db, item_id):
    owner = db.execute("SELECT owner FROM her_log WHERE id=?", (int(item_id) - LEDGER,)).fetchone()
    return next((r for r in _ledger_rows(db, owner[0]) if r["id"] == int(item_id)), None) if owner else None


def _ledger_move(db, row, state, why, due, now, actor, session):
    """結掉、改天、繼續做一件只在帳上的事：她這句寫進帳；排程裡那筆收掉，改了時間就另排一筆。"""
    import her_log  # noqa: PLC0415
    import her_log_old  # noqa: PLC0415
    import xl_reach  # noqa: PLC0415
    item, owner = row["ledger"], row["owner"]
    side = her_log_old.SESSIONS.get(session, "chat")
    new = her_log.write(db, owner, her_log_old.MIND_KIND.get(state, "changed"), why or _STATE_WORD[state], side=side, actor=actor,
                        at=now, now=now, matter=item["matter"], supersedes=item["last"], due_at=due,
                        evidence=her_log_old._this_turn(db, owner, side))  # noqa: SLF001
    if not new:
        return None
    xl_reach.close_ids(db, owner, [i for t, i in ((item["table"], item["src"]), *item["also"]) if t == "life_sched"],
                       "done" if state == "done" else "dropped", now)
    if state == "later" and due and due > now:
        xl_reach.add_sched(db, owner, due, row["what"], kind="promise", source=f"her_log:{item['matter']}", now=now)
    return row["id"]


def of_sched(db, owner, sid, source):
    """排程裡這一筆是清單上的哪一件：回她能用的編號，找不到回 None。"""
    table, _, ref = str(source or "").partition(":")
    if table == "xl_mind" and ref.isdigit():
        row = _latest_row(db, int(ref))
        return number(db, row["id"]) if row else None
    return next((r["id"] for r in _ledger_rows(db, owner) if ("life_sched", str(sid)) in
                 ((r["src"], r["ledger"]["src"]), *r["ledger"]["also"])), None)


def _latest_row(db, item_id):
    if int(item_id) > LEDGER:
        return _ledger_row(db, item_id)
    cur = db.execute(
        "SELECT id, owner, at, kind, domain, what, why, refs, state, supersedes, src, due_at, day "
        "FROM xl_mind WHERE id=?", (int(item_id),)
    ).fetchone()
    if cur is None:
        return None
    seen = {cur[0]}
    while True:
        nxt = db.execute(
            "SELECT id, owner, at, kind, domain, what, why, refs, state, supersedes, src, due_at, day "
            "FROM xl_mind WHERE supersedes=? ORDER BY id DESC LIMIT 1", (cur[0],)
        ).fetchone()
        if nxt is None or nxt[0] in seen:
            return _row_to_dict(cur)
        seen.add(nxt[0])
        cur = nxt


def add(db, owner, kind, domain, what, *, why="", refs=(), state="want", supersedes=None, src="", due_at=None,
        now=None, check_standby=True, actor="her", session="chat", exact=False):
    """新增一筆 xl_mind 項目（append-only）。若已有同 domain 高度相似且未結案者（且非 supersedes），回傳原 id。
    exact：整句一樣才算同一件。"""
    if db is None or not owner:
        return None
    if check_standby and _is_standby(owner):
        return None
    kind = str(kind or "want").strip()
    domain = str(domain or "chat").strip()
    state = str(state or "want").strip()
    what = _clean(what, 140)
    why = _clean(why, 160)
    if kind not in (*KINDS, HEARD) or domain not in DOMAINS or state not in STATES or not what:
        return None
    stamp = _now(now)
    refs_list = [str(r)[:120] for r in (refs or ()) if str(r or "").strip()][:8]
    init(db)
    if supersedes is None and state in OPEN_STATES:
        for existing in active(db, owner, domain=domain, limit=EVERY, now=stamp):
            if _key(existing["what"]) == _key(what) or (not exact and _similar(existing["what"], what, strict=True)):
                return existing["id"]
    import xl_selfchange as SC  # noqa: PLC0415
    with db:
        SC.begin(db, "mind", f"{kind}:{domain}", session=session, actor=actor, before=None,
                 after={"kind": kind, "domain": domain, "what": what, "state": state, "supersedes": supersedes},
                 reason_her=why if actor == "her" else "", trigger_refs=refs_list, now=stamp)
        cur = db.execute(
            "INSERT INTO xl_mind (owner, at, kind, domain, what, why, refs, state, supersedes, src, due_at, day) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(owner), stamp, kind, domain, what, why, json.dumps(refs_list, ensure_ascii=False),
             state, supersedes, _clean(src, 40), float(due_at) if due_at is not None else None, _day(stamp)),
        )
        SC.end(db)
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "xl_mind", owner=str(owner), session=session)
    return int(cur.lastrowid)


def transition(db, owner, item_id, new_state, *, why=None, refs=None, src="", due_at=None, now=None, actor="her",
               session="chat", rollback_of=(), clear_due=False):
    """將某筆項目切至新狀態：插入一筆帶 supersedes 的新列，不改舊列。"""
    if db is None or not owner or item_id is None or new_state not in STATES:
        return None
    init(db)
    cur = _latest_row(db, item_id)
    if cur is None or cur["owner"] != str(owner):
        return None
    if cur.get("ledger"):
        return _ledger_move(db, cur, new_state, why, None if clear_due else due_at, _now(now), actor, session)
    if cur["state"] == new_state and why is None and refs is None and due_at is None:
        return cur["id"]
    merged_refs = list(dict.fromkeys([*cur["refs"], *(str(r)[:120] for r in (refs or ()) if str(r or "").strip())]))[:8]
    merged_why = _clean(why, 160) if why is not None else cur["why"]
    stamp = _now(now)
    import xl_selfchange as SC  # noqa: PLC0415
    with db:
        SC.begin(db, "mind", f"xl_mind#{cur['id']}", session=session, actor=actor, before={"state": cur["state"]},
                 after={"state": new_state}, reason_her=merged_why if actor == "her" and why is not None else "",
                 trigger_refs=merged_refs, rollback_of=rollback_of, now=stamp)
        inserted = db.execute(
            "INSERT INTO xl_mind (owner, at, kind, domain, what, why, refs, state, supersedes, src, due_at, day) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cur["owner"], stamp, cur["kind"], cur["domain"], cur["what"], merged_why,
             json.dumps(merged_refs, ensure_ascii=False), new_state, cur["id"],
             _clean(src or cur["src"], 40), None if clear_due else float(due_at) if due_at is not None else cur["due_at"], _day(stamp)),
        )
        SC.end(db)
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "xl_mind", owner=str(owner), session=session)
    _sync_sched(db, owner, cur, new_state, due_at, stamp)
    return int(inserted.lastrowid)


def _sync_sched(db, owner, item, state, due, now):
    """「晚點再看」同時記在排程（life_sched）。心事改了狀態，排程那筆要跟著：收掉就收，改時間就換一筆。
    以前她在這裡做完或放下了，排程還開著，到期後每分鐘把她叫醒一次。
    只碰這一件自己排的那筆（source=xl_mind:最早那列的編號）；別件、聊天裡答應的、提醒都不動。"""
    try:
        import xl_reach  # noqa: PLC0415
        source = f"xl_mind:{chain(db, item['id'])[0]['id']}"
        xl_reach.close_sched(db, owner, source, "done" if state == "done" else "dropped", now,
                             text=item["what"], due=item["due_at"])
        if state == "later" and due is not None and float(due) > now:
            xl_reach.add_sched(db, owner, float(due), item["what"], kind="promise", source=source, now=now)
    except Exception as exc:  # noqa: BLE001 - 排程動不了不擋帳本
        LOG.warning("xl_mind sched sync skipped (%s)", type(exc).__name__)


def number(db, item_id):
    """給她看的編號：這件最早那列的，動過幾次都不變。中間任何一版的編號也都找得到同一件。"""
    rows = chain(db, item_id) if item_id is not None else []
    return rows[0]["id"] if rows else item_id


def chain(db, item_id):
    """這件事從記下到現在的每一列（舊到新）。"""
    if int(item_id) > LEDGER:
        row = _ledger_row(db, item_id)
        return [{**row, "at": row["opened"], "why": ""}, row] if row and row["at"] != row["opened"] else [row] if row else []
    cols = "id, owner, at, kind, domain, what, why, refs, state, supersedes, src, due_at, day"
    row, seen = db.execute(f"SELECT {cols} FROM xl_mind WHERE id=?", (int(item_id),)).fetchone(), set()
    while row is not None and row[9] is not None and row[0] not in seen:
        seen.add(row[0])
        before = db.execute(f"SELECT {cols} FROM xl_mind WHERE id=?", (row[9],)).fetchone()
        if before is None:
            break
        row = before
    out, seen = [], set()
    while row is not None and row[0] not in seen:
        seen.add(row[0])
        out.append(_row_to_dict(row))
        row = db.execute(f"SELECT {cols} FROM xl_mind WHERE supersedes=? ORDER BY id DESC LIMIT 1", (row[0],)).fetchone()
    return out


def match_open(db, owner, text, *, now=None):
    """全部開著的事裡和這句話對得上的：整句一樣的優先，沒有才看相似的（不分 domain、不限筆數）。"""
    rows = active(db, owner, limit=EVERY, now=now)
    return ([r for r in rows if _key(r["what"]) == _key(text)]
            or [r for r in rows if _similar(r["what"], text, strict=True)])


def told(rows, said):
    """整理員講的是清單上哪一件：照編號，或整句一樣。很像但不同的不動。"""
    num = re.fullmatch(r"[\[#\s]*(\d+)[\]\s]*", str(said))
    return [r for r in rows if (int(num.group(1)) in (r["id"], r.get("root")) if num else _key(r["what"]) == _key(said))]


def _latest_rows(db, owner, *, domain=None, kinds=None, states=None, since=0.0):
    if db is None or not owner or not _table_exists(db, "xl_mind"):
        return []
    clauses = ["m.owner=?", "m.at>=?", "NOT EXISTS (SELECT 1 FROM xl_mind s WHERE s.supersedes = m.id)"]
    args = [str(owner), float(since or 0.0)]
    if domain:
        clauses.append("m.domain=?")
        args.append(str(domain))
    if kinds:
        klist = [k for k in kinds if k in (*KINDS, HEARD)]
        if not klist:
            return []
        clauses.append(f"m.kind IN ({','.join('?' for _ in klist)})")
        args.extend(klist)
    if states:
        slist = [s for s in states if s in STATES]
        if not slist:
            return []
        clauses.append(f"m.state IN ({','.join('?' for _ in slist)})")
        args.extend(slist)
    sql = ("SELECT m.id, m.owner, m.at, m.kind, m.domain, m.what, m.why, m.refs, m.state, m.supersedes, "
           "m.src, m.due_at, m.day FROM xl_mind m WHERE " + " AND ".join(clauses) + " ORDER BY m.at DESC, m.id DESC")
    import her_log  # noqa: PLC0415 - 他刪掉、撤回的不算
    return with_facts(db, owner, [_row_to_dict(r) for r in her_log.standing(db, owner, "xl_mind", db.execute(sql, args).fetchall())])


# ---------- 每一件附上的事實 ----------
def _by(src, refs, marked):
    """誰起頭的。沒寫來源的不猜。"""
    if marked or src.startswith("lifeself"):
        return "以前的程式"
    if src in HERS:
        return "我自己"
    if src == "extract":
        return ("他說的、" if "said:him" in refs else "我說的、" if "said:me" in refs else "") + "聊完背景"
    return "程式" if src else ""


def with_facts(db, owner, rows):
    """每一件加上帳上數得出來的：root 最早那列、opened 哪天開始、by 誰起頭、moves 動過幾次、moved_at 最近一次。只讀，不改帳。
    背景替她記成「想做」、她還沒自己動過的，看的時候是「聊天提過的」；她動了才算她想做的。帳上那一列照舊。"""
    if not rows:
        return rows
    import xl_shared  # noqa: PLC0415
    marks, home, seen = xl_shared.old_marks(db, "xl_mind"), {}, {}
    for mid, at, before, src, refs in db.execute("SELECT id, at, supersedes, src, refs FROM xl_mind WHERE owner=? ORDER BY id", (str(owner),)):
        root = home[mid] = home.get(before, mid)
        one = seen.setdefault(root, {"root": root, "opened": float(at), "by": _by(src or "", refs or "", root in marks),
                                     "moves": -1, "moved_at": float(at), "hers": False, "back": src == "extract"})
        one.update(moves=one["moves"] + 1, moved_at=float(at), hers=one["hers"] or src in HERS)
    for row in rows:
        fact = seen.get(home.get(row["id"]))
        if fact is None:
            continue
        row.update({k: v for k, v in fact.items() if k not in ("hers", "back")})
        if row["kind"] in ("want", "plan", HEARD) and fact["back"]:
            row["kind"] = ("want" if row["kind"] == HEARD else row["kind"]) if fact["hers"] else HEARD
    return rows


NAMED = re.compile(r"[「『《]([^「」『』《》]{2,20})[」』》]|(?<![0-9A-Za-z_-])([A-Za-z][0-9A-Za-z]*(?:[-_][0-9A-Za-z]+)*)")
_SAID = {}


def _names(text):
    """這件事裡逐字找得到的名字：括起來的，和有大寫或數字的英文代號。只拿來比字，不猜意思。"""
    found = [a or b for a, b in NAMED.findall(str(text or ""))]
    return [n for n in dict.fromkeys(found) if len(n) >= (2 if not n.isascii() else 3) and (not n.isascii() or n != n.lower())]


def _his_words(db, owner, now):
    """他自己打過的字 [(時間, 小寫的字)]，舊的在前。留在記憶體，有新訊息只讀新增的那段；每天整份重讀一次（他要忘掉的就跟著不見）。"""
    import xl_shared  # noqa: PLC0415
    import xl_want  # noqa: PLC0415
    source = xl_shared.archive_source(db)
    with xl_shared.opened(source) as archive:
        mark = [db.execute("SELECT MAX(rowid) FROM xl_after").fetchone() if _table_exists(db, "xl_after") else None,
                archive.execute("SELECT MAX(rowid) FROM archive").fetchone() if archive and _table_exists(archive, "archive") else None]
        key = (str(owner), str(source) if source else id(db), int(now // 86400))
        held = _SAID.get(key)
        if held is None or held[0] != mark:
            old = held[1] if held else []
            rows = xl_shared.said_rows(db, owner, old[-1][0] - 3600 if old else 0, float(now) + 1, archive, [])  # 往回一小時：晚一點才進封存的那幾句
            new = {(r.at, xl_want.own_lines(r.text)[0].casefold()) for r in rows if r.role == "user"}
            _SAID.clear()
            _SAID[key] = (mark, sorted({*old, *new}), {})
    return _SAID[key][1:]


def his_last(db, owner, whats, now):
    """[他最近一次打出這件事裡的名字：(名字, 時間)]，照 whats 的順序；沒有名字、或聊天紀錄裡找不到的是 None。"""
    names = [_names(w) for w in whats]
    if not any(names):
        return [None] * len(names)
    try:
        said, known = _his_words(db, owner, now)
    except (sqlite3.Error, OSError) as exc:
        LOG.warning("his words unreadable (%s)", type(exc).__name__)
        return [None] * len(names)
    for n in {n for some in names for n in some} - known.keys():
        known[n] = next((at for at, text in reversed(said) if n.casefold() in text), None)
    hits = [[(known[n], len(n), n) for n in some if known[n]] for some in names]
    return [(max(h)[2], max(h)[0]) if h else None for h in hits]


def fact_words(row, now, *, clock=False):
    """一行事實：誰哪天記的、動過幾次、最近一次什麼時候、他最近一次說到是哪天（查得到才寫）。沒有建議。clock＝寫到幾點。"""
    import xl_shared  # noqa: PLC0415
    days = lambda at: (datetime.date.fromtimestamp(now) - datetime.date.fromtimestamp(at)).days  # noqa: E731
    day = lambda at: {0: "今天", 1: "昨天"}.get(days(at)) or f" {datetime.datetime.fromtimestamp(at):%m/%d} "  # noqa: E731
    when = lambda at: "今天" + (xl_shared.when(at, now) if clock else "") if not days(at) else day(at).rstrip()  # noqa: E731
    out = [f"{row.get('by') or ''}{day(row['opened'])}記的".strip()]
    if row.get("moves") is None:
        out.append(f"最近一次動是{when(row['moved_at'])}")
    else:
        out.append(f"動過 {row['moves']} 次，最近一次是{when(row['moved_at'])}" if row["moves"] else "還沒動過")
    said = row.get("told")
    if said:
        out.append(f"他最近一次說到「{said[0]}」是{day(said[1]).rstrip()}")
    return "，".join(out)


def by_lot(rows, now, every, name, pile):
    """程式不替她排先後：每過 every 秒重新抽一次順序。正在做、多久沒動、是不是新的都不影響，排在後面的也會輪到。
    一件的機會是 1/√堆的件數：多的那堆蓋不過少的，只有一件的堆也不會每次都占一格（加權抽籤：Efraimidis–Spirakis 2006）。"""
    slot, size = int(now // every), collections.Counter(map(pile, rows))
    luck = lambda r: int.from_bytes(hashlib.blake2b(f"{slot}:{name(r)}".encode(), digest_size=8).digest(), "big") / 2 ** 64  # noqa: E731
    return sorted(rows, key=lambda r: luck(r) ** math.sqrt(size[pile(r)]), reverse=True)


def _in_turn(rows, now, every):
    """心事照「她自己的／跟他有關的」和「誰起頭的」分堆來抽。"""
    return by_lot(rows, now, every, lambda r: r.get("root") or r["id"], lambda r: (SIDE.get(r["kind"], "mine"), r.get("by") or ""))


def active(db, owner, *, domain=None, kinds=None, states=OPEN_STATES, limit=20, now=None, every=CHAT_TURN):
    """還沒結案（最新鏈）的心事：到期的約定在前，其他輪流（_in_turn），每件附事實（with_facts）。同一件只有最新那一版。
    注意：domain='mood' 是舊心情模型留下的列；
    沒指定 domain 時不列，免得同一件事從兩個入口進來。明確查 domain='mood' 照樣查得到（她翻舊帳用）。
    照帳看的時候，只在帳上的那幾件（_ledger_rows）也在裡面：聊天、做事、醒來、mind_note 都從這裡拿，是同一份。"""
    stamp = _now(now)
    rows = _latest_rows(db, owner, domain=domain, kinds=kinds, states=states)
    if domain in (None, "chat") and set(states) & set(OPEN_STATES):
        rows += [r for r in _ledger_rows(db, owner) if r["state"] in states and (not kinds or r["kind"] in kinds)]
    if domain is None:
        rows = [r for r in rows if r["domain"] != "mood"]
    due = [r for r in rows if r["kind"] == "promise" and r["due_at"] is not None and r["due_at"] <= stamp]
    rest = [r for r in rows if r not in due]
    out = [*sorted(due, key=lambda r: (r["due_at"], r["id"])), *_in_turn(rest, stamp, every)][: max(0, int(limit))]
    for r, told in zip(out, his_last(db, owner, [r["what"] for r in out], stamp)):
        r["told"] = told
    return out


def recent(db, owner, *, since=0.0, domain=None, limit=80):
    """since 之後每條鏈最新版（含已做完／放下），供記憶同步與對帳使用。"""
    return _latest_rows(db, owner, domain=domain, since=since)[: max(0, int(limit))]


def hers(db, row):
    """這件是她自己記下的，或她後來自己動過的：結案、改天、放下都由她說，程式不替她結。
    只在帳上的事也一樣，是她說出口的話。程式自己開的（察覺他不舒服、說了沒查）程式才收。"""
    return bool(row.get("ledger")) or any(r["src"] in HERS for r in chain(db, row["id"]))


def complete_ref(db, owner, ref, *, src="done", now=None):
    """只把 refs 裡正好有這個標記（例如 req:{request_id}）的開放項目轉 done。
    工作做完不再用字面相似度去關別的承諾。她自己記的事不碰：做完了沒有由她說。"""
    ref = str(ref or "").strip()
    if db is None or not owner or not ref:
        return []
    out = []
    for row in active(db, owner, limit=EVERY, now=now):
        if ref in (row.get("refs") or []) and not hers(db, row):
            nid = transition(db, owner, row["id"], "done", src=src, now=now, actor="program")
            if nid:
                out.append(nid)
    return out


# ---------- [LATER n]／說了沒查 ----------
def _old_distress(db, owner, row, now):
    """以前程式照字詞記的「他最近不舒服」（現在由她自己記牽掛，不再有新的）過了幾天（mood_quiet_days 的中事）他沒再提，聊天就不再說「他最近」。
    只管聊天帶不帶；列還開著，醒來清單（附哪天記的）和 mind_note 照樣看得到，收不收由她決定。她自己記的不算。"""
    if row.get("src") != "distress":
        return False
    import line_mood  # noqa: PLC0415
    return now - float(row["at"]) >= line_mood.quiet_days(db, owner, "中") * 86400


def _for_chat(db, owner, limit, now):
    """聊天前文帶的幾件。便宜模型代記的承諾已經在「我自己」那一段，不在同一份前文說兩次；mind_note 的 list 看得到全部。"""
    rows = active(db, owner, limit=EVERY, now=now)
    return [r for r in rows if r["src"] != "inner_self" and not _old_distress(db, owner, r, now)][: max(0, int(limit))]


def parse_later(text):
    """解析並剝除 [LATER n] 標記，回傳 (乾淨回覆, [分鐘數...])。"""
    raw = str(text or "")
    mins = []
    for m in LATER_TAG.finditer(raw):
        val = int(m.group(1))
        unit = (m.group(2) or "").lower()
        minutes = val * 60 if unit.startswith(("h", "小")) else val
        mins.append(max(1, min(minutes, 7 * 24 * 60)))
    cleaned = re.sub(r"[ \t]*\[LATER\s*\d{1,4}\s*(?:h|hr|hrs|小時|m|min|mins|分|分鐘)?\][ \t]*", "", raw, flags=re.I)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, mins


def record_later(db, owner, what, minutes, *, domain="chat", refs=(), src="later", now=None, why="", session="chat",
                 kind="plan"):
    """把 [LATER n] 記進 xl_mind（state=later）並排一份提醒給主動訊息心跳。"""
    stamp = _now(now)
    due = stamp + max(1, int(minutes)) * 60
    summary = _clean(what, 100) or "稍後回頭看這件事"
    mid = add(db, owner, kind, domain, summary, why=why or f"約 {int(minutes)} 分鐘後再來看", refs=refs, state="later",
              due_at=due, src=src, now=stamp, session=session, exact=True)
    if mid is not None:
        row = _latest_row(db, mid)
        if row["due_at"] != due:  # 整句一樣的舊事：是那一件改時間，不是另開一筆
            return transition(db, owner, mid, "later", why=why or None, due_at=due, src=src, now=stamp, session=session)
        _sync_sched(db, owner, row, "later", due, stamp)
    return mid


def no_tools(tools_called) -> bool:
    """這一輪是不是一個工具都沒叫（用語音說、記一句這種只是說話的不算有叫）。"""
    import xl_work  # noqa: PLC0415
    return not {xl_work._bare(t) for t in (tools_called or ()) if t} - SAY_ONLY  # noqa: SLF001


# ---------- 對話後 Haiku 萃取 ----------
class ExtractFailed(RuntimeError):
    """這一輪沒整理成（模型沒回應、回的不是 JSON、本月花費到上限）：不能算做完，交件匣（xl_after 的 mind）晚點重做。"""


_IDLE = {"ran": False, "added": 0, "bond": 0}


def _norm(text):
    """比對用：去標點空白、簡體和異體字折成同一個字（一邊寫「熒幕」、一邊寫「螢幕」是同一個詞），
    「十點」「12/03」和「10點」「12/3」也算同一個寫法。"""
    import line_cn_num  # noqa: PLC0415
    import line_slots  # noqa: PLC0415
    import line_zh  # noqa: PLC0415
    text = line_zh.normalize_zh(str(text or "")).replace("熒", "螢")
    text = re.sub(r"[一二兩三四五六七八九十]{1,3}(?=[點月日號歲])", lambda m: str(line_cn_num.cn_int(m[0]) or m[0]), text)
    return line_slots._key(re.sub(r"(?<!\d)0+(?=\d)", "", text))  # noqa: SLF001


def _in_words(quote, said):
    """quote 是不是照抄自 said：不看標點空白；中間用「…」接兩段的，每一段都要在。"""
    whole = _norm(said)
    parts = [_norm(p) for p in re.split(r"…+|\.{3,}", str(quote or ""))]
    parts = [p for p in parts if p]
    return bool(parts) and all(p in whole for p in parts)


def _shares(text, said):
    """要記的內容和這段話有沒有連著兩個字一樣（只比字，看不懂意思）。"""
    import line_slots  # noqa: PLC0415
    said = _norm(said)
    return any(g in said for g in line_slots._grams(_norm(text)))  # noqa: SLF001


def _quote_check(item, zone, text, prompt, reply, before):
    """目的只有一個：她說的、她編的，不要記成他說的（或兩個人說好的）。回 None＝可以記，否則回原因碼。
    只查事實：附的原話在不在那個人的話裡、要記的字是從誰的話來的。他是答應、否認、開玩笑還是假設，由寫的她判斷。"""
    quote = str(item.get("quote") or "")
    if not _norm(quote):
        return "no_quote"
    if not _in_words(quote, prompt):
        return "not_his_words"
    if zone == "us" and not item.get("his_only"):  # 說好的＝兩邊都有原話；取消、改約（fix_of）他一個人說就算
        return None if item.get("fix_of") or _in_words(item.get("her_quote"), f"{before}\n{reply}") else "not_her_words"
    if "[附件：" in prompt or _shares(text, prompt):
        return None
    if _norm(item.get("asked")):  # 他只回「對啊」：他答的是哪一句，要真的是我上一句
        return None if _in_words(item["asked"], before) else "not_her_words"
    # 他這句沒有這些字、我上一句也沒有，只在我後來回的話裡：他還沒聽到，不可能是他的意思
    return "her_words" if _shares(text, reply) and not _shares(text, before) else None


def _with_him(text, who=""):
    """「他的事」沒寫是誰的補上：她填的是別人（who）而內容沒提到，就把那個人寫在前面，免得看起來像他的。"""
    text = re.sub(r"^(?:使用者|主人|我(?!們))", "他", str(text).strip())
    who = str(who or "").strip()
    name = re.sub(r"^他的?", "", who)
    if name and not re.search(rf"我|{her_name.NAME_RE}", name) and not any(c in text for c in name):
        return f"{who}：{text}"
    if "他" in text.replace("其他", ""):
        return text
    return ("他說" if text.startswith((*her_name.SELVES, "其他")) or (name and not who.startswith("他")) else "他") + text


def _bond_apply(db, owner, items, prompt, refs, stamp, session, reply="", before="", missed=None):
    """她整理出的他／我們的事寫進 xl_bond，照她寫的字存。只查事實（_quote_check），查不到就不寫、告訴 missed（下次提醒她）；
    已經有一模一樣的就不重複記。回寫入筆數。"""
    import guard_events  # noqa: PLC0415
    import xl_bond  # noqa: PLC0415
    written = 0
    for item in items or []:
        if not isinstance(item, dict):
            continue
        zone = xl_bond._zone(item.get("zone"))  # noqa: SLF001
        text = str(item.get("text") or item.get("what") or "").strip()
        if zone is None or not text:
            continue
        fix_of = item.get("fix_of")
        reason = _quote_check(item, zone, text, str(prompt or ""), str(reply or ""), str(before or ""))
        if reason:
            guard_events.note("bond_quote", reason, "block", "xl_mind.extract")
            if missed:
                missed(reason)
            continue
        if zone == "him":
            text = _with_him(text, item.get("who"))
        day = item.get("day")
        same = None if fix_of else next((r for r in xl_bond.rows(db, owner, zone) if _same_words(r["text"], text)), None)
        if same:
            if not day or same["day"] == day:
                continue  # 已經有一樣的字（不是擋：沒有新東西要寫）
            fix_of = same["id"]  # 字一樣，這次多知道是哪一天：補上日子
        said = [item.get("quote"), item.get("her_quote")]
        if _in_words(item.get("asked"), before):
            said.insert(0, item["asked"])
        clean = {"zone": zone, "text": text, "mutual": bool(item.get("mutual")) if zone == "us" else False,
                 "kind": str(item.get("kind") or ""), "quote": "／".join(q for q in (str(q or "").strip() for q in said) if q),
                 "day": day, "yearly": bool(item.get("yearly")), **{k: item[k] for k in ("pact", "scene", "felt") if item.get(k)}}
        if fix_of:
            clean["fix_of"] = fix_of
            clean["mistake"] = item.get("change_kind") == "correction_of_error"
        if xl_bond.add_from_extract(db, owner, clean, refs, now=stamp, session=session):
            written += 1
    return written


def _same_words(a, b):
    """兩筆的字一樣（標點、空白、句尾多一個「喔」「了」不算）。只是很像的不算：「他喝咖啡」和「他不喝咖啡了」是兩件事。"""
    a, b = sorted((_norm(a), _norm(b)), key=len)
    return bool(a) and (a == b or (b.startswith(a) and len(b) - len(a) == 1))


async def extract_after_turn(db, webui, owner, prompt, reply, *, now=None, ask_fn=None, refs=None, session="chat",
                             before="", earlier="", quoted="", tools=(), rid="", channel=""):
    """聊完靜下來那一次：她自己回頭看這一段，一次寫完要記的、要改的、可以放下的（問法、查事實、寫進哪裡都在 xl_sort）。
    每輪都整理，沒有次數上限：錢由本月花費上限管。
    沒整理成就丟 ExtractFailed（什麼都還沒寫），由呼叫端重做。refs＝這一輪的來源（例 ["req:<rid>"]）。
    before＝他這句之前她說的最後一句（他只回「對啊」時才知道他同意什麼）；earlier＝再往前幾句；quoted＝他用「回覆」指著的那句；
    tools＝她這一輪用過的工具名。"""
    import xl_sort  # noqa: PLC0415
    import xl_unsaved  # noqa: PLC0415
    if db is None or not owner or not str(reply or "").strip():
        return dict(_IDLE)
    if setting(db, owner, "mind_on") != "on" or _is_standby(owner):
        return dict(_IDLE)
    stamp = _now(now)
    day = _day(stamp)
    init(db)
    if refs is None:
        import xl_bond  # noqa: PLC0415
        refs = xl_bond.current_refs(db, owner) or [f"at:{int(stamp)}"]
    topics = xl_sort.topics(db, owner, stamp)
    unsaved = xl_unsaved.waiting(db, owner)
    user_msg = "【已經記著的】\n" + xl_sort.listing(db, owner, stamp, topics, rid) + "\n\n" + xl_sort.facts_text(
        stamp, tools=tools, quoted=quoted, earlier=earlier, before=_clean(before, 300), prompt=str(prompt or "")[:1500],
        reply=str(reply)[:900], unsaved=unsaved)
    raw = ""
    try:
        if ask_fn is not None:
            raw = await ask_fn(xl_sort.SYSTEM, user_msg)
        else:
            if webui is None:
                return dict(_IDLE)
            import line_spend  # noqa: PLC0415
            import xl_quick  # noqa: PLC0415 - 放函式裡避免啟動時的循環引用
            if line_spend.stopped(webui, xl_quick.housekeeping_model(webui, None, True, "inner")):  # 花費帳在 webui.context 那個庫，不在 db
                line_spend.note_skip(webui, "mind")
                raise ExtractFailed("spend_cap")
            choice = await xl_quick.ask_quick(
                webui, "inner",
                [{"role": "system", "content": xl_sort.SYSTEM}, {"role": "user", "content": user_msg}],
                EXTRACT_MAX_TOKENS, purpose=PURPOSE, timeout=EXTRACT_SECONDS, think=xl_quick.full_thinking,
            )
            raw = str((choice.get("message") or {}).get("content") or "")
        rows = xl_sort.rows_of(raw)
        if rows is None:
            raise ExtractFailed("not_json")
    except Exception as exc:  # noqa: BLE001 - 哪一種都一樣：這一輪沒整理成
        LOG.warning("xl_mind extract failed (%s)", exc if isinstance(exc, ExtractFailed) else type(exc).__name__)
        _run_note(db, owner, day, stamp, "failed")
        raise exc if isinstance(exc, ExtractFailed) else ExtractFailed(type(exc).__name__) from exc
    _run_note(db, owner, day, stamp, "ok")
    xl_unsaved.told(db, unsaved, stamp)
    # 每輪都整理後同一件事常被重提：add 對重複的回舊 id，只算真的新增的（id 比整理前大）
    count = "SELECT COUNT(*) FROM xl_mind WHERE supersedes IS NULL"
    had = db.execute(count).fetchone()[0]
    turn = xl_sort.Turn(db, owner, prompt, reply, before=before, quoted=quoted, tools=tools, refs=refs, rid=rid,
                        channel=channel, now=stamp, session=session, topics=topics, unsaved=unsaved)
    stored = xl_sort.store(turn, rows)
    if stored.get("我自己的") or stored.get("我認的錯"):
        try:  # 她說過的話要先算好向量，下一輪才找得到相關的
            import line_inner  # noqa: PLC0415
            await line_inner.index_facts(db, owner, getattr(getattr(webui, "context", None), "embedder", None))
        except Exception as exc:  # noqa: BLE001 - 只是加分
            LOG.warning("self facts not indexed (%s)", type(exc).__name__)
    return {**_IDLE, "ran": True, "added": db.execute(count).fetchone()[0] - had,
            "bond": sum(stored.get(k, 0) for k in ("他的事-長期", "他的事-暫時", "改掉舊的", "說好的")), "stored": stored}


def _run_note(db, owner, day, stamp, outcome):
    with db:
        db.execute("INSERT INTO xl_mind_runs (owner, day, at, outcome) VALUES (?, ?, ?, ?)",
                   (str(owner), day, stamp, outcome))


def _parse_json(text):
    text = str(text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


# ---------- 讀出給大腦／核心／桌寵 ----------
def _format_line(row, now):
    label = KIND_LABELS.get(row["kind"], row["kind"])
    state_word = "還沒決定要不要做" if row["kind"] == HEARD and row["state"] == "want" else _STATE_WORD.get(row["state"], row["state"])
    due_note = ""
    if row["state"] in OPEN_STATES and row.get("due_at"):
        due_note = "（已到時間）" if float(row["due_at"]) <= now else "（待會／約好時間）"
    why = f"｜原因：{row['why']}" if row.get("why") else ""
    noted = f"（{fact_words(row, now)}）" if row["state"] in OPEN_STATES and "opened" in row else ""
    return f"・[{label}・{state_word}{due_note}] {row['what']}{noted}{why}"


def scene_block(db, owner, *, now=None, limit=None):
    """xl-memory 現場段：【我心裡掛著的事】（第一人稱，含還沒做完＋剛做完的；無項目或關掉回 ""）。"""
    if db is None or not owner or _is_standby(owner) or setting(db, owner, "mind_on") != "on":
        return ""
    if not _table_exists(db, "xl_mind"):
        return ""
    stamp = _now(now)
    cap = int(limit if limit is not None else setting(db, owner, "mind_scene_max"))
    open_rows = _for_chat(db, owner, cap, stamp)
    recent_done = [r for r in _latest_rows(db, owner, states=("done",), since=stamp - 24 * 3600) if r["domain"] != "mood"]
    if not open_rows and not recent_done:
        return ""
    lines = ["【我心裡掛著的事】（我自己的念頭、答應過的事與進度；標「想做／稍後／正在做」的都還沒做完）："]
    for r in open_rows:
        lines.append(_format_line(r, stamp))
    lines += [_format_line(r, stamp) for r in recent_done[:DONE_SHOWN]]
    if len(recent_done) > DONE_SHOWN:
        lines.append(f"・這一天做完的另外還有 {len(recent_done) - DONE_SHOWN} 件")
    return "\n".join(lines)


def core_lines(db, owner, *, now=None, limit=5):
    """新會話第一輪核心層「關於我自己」帶的最掛心的 3～5 件：[(at, line)]。"""
    if db is None or not owner or _is_standby(owner) or setting(db, owner, "mind_on") != "on":
        return []
    if not _table_exists(db, "xl_mind"):
        return []
    stamp = _now(now)
    return [(r["at"], _format_line(r, stamp)) for r in _for_chat(db, owner, limit, stamp)]


def summary(db, owner, limit=8):
    """給控制頁顯示目前心裡掛著的事（唯讀）。"""
    if db is None or not owner or not _table_exists(db, "xl_mind"):
        return []
    rows = active(db, owner, limit=limit)
    return [
        {
            "id": r["id"],
            "kind": KIND_LABELS.get(r["kind"], r["kind"]),
            "domain": r["domain"],
            "what": r["what"],
            "why": r["why"],
            "state": _STATE_WORD.get(r["state"], r["state"]),
        }
        for r in rows
    ]

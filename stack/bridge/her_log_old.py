"""舊表 → 她的帳（her_log）：轉接、補進舊資料、新的事寫完舊表接著進帳、每日對帳、舊工作重新配對。

舊表只讀，一列都不改。每張表一個轉接，吐同一種格式（Item）；補資料和對帳用同一份 Item，所以「該有哪些編號」只有一個算法。
新的事也走同一份轉接：每個寫舊表的地方寫完叫 follow()，三邊（聊天、做事、醒來）同一個入口，不會各記各的。
同一個來源編號只會進帳一次，中斷了再跑就接著補。standby 開著的那段時間寫進舊表的，不進帳、對帳也不算漏。
誰寫的照來源判斷：只有她自己用工具寫的算她，其他一律算程式（寧可少算，不替她認）。
不搬的：他和她的原話、交辦的執行紀錄、滑手機紀錄、網頁紀錄（都是證據，留在原處）；xl_links（代想的連結，只封存）；
        心情裡從 mood_log 搬過去的那些（mood_log 已經有了）；life_log 還沒「做」的假行程；life_sched 的叫醒時間；空的或沒跑完的醒來。

  python her_log_old.py pairs <line.sqlite3> <輸出.md>   唯讀，舊工作的對照表（只有編號和時間）
  python her_log_old.py copy  <複本.sqlite3>             在複本上補資料加對帳；正式的資料夾不給跑
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import her_log
import line_selfmem
import xl_shared
import xl_sqlite

LOG = logging.getLogger("her_log.old")
# matter／supersedes 用來源 (表, 編號) 指，寫進帳時換成帳上的編號
Item = collections.namedtuple("Item", "table id kind side actor at text matter supersedes to_him due_at evidence",
                              defaults=("", None, None, False, None, ()))
MIND_HERS = ("mind_note", "read_later")  # xl_mind 裡她自己用工具寫的；其他來源都是程式
MIND_KIND = {"done": "did", "dropped": "dropped", "later": "paused"}  # 狀態變了的那一列；其他（doing、want）記 changed
NO_WORDS = "找不到原話"
FIRST_WAIT, EVERY = 120, 1800    # 開機後多久跑第一次、之後多久看一次今天對過沒
DUAL = True                       # 新的事同時寫進帳（follow）。關掉就只剩每天補一次；開著時對帳才補到的算漏寫
FRESH = 60                        # 剛寫的可能正在進帳，幾秒內的不算漏
# SQLite 同時只能一個人寫，排隊的人每 0.1 秒看一次。一批最多佔 HOLD 秒，之間讓開 GAP 秒（要比 0.1 長才輪得到別人）
HOLD, GAP = 0.05, 0.15
FEW = 20                          # follow 當下最多寫幾列，更多的交給背景
RETRY, GIVE_UP = 1.0, 900         # 背景補寫：被佔住隔幾秒再試、試多久放棄（放棄會記一筆，每天的對帳再補）


def _q(db, table, sql, args=()):
    return db.execute(sql, args).fetchall() if her_log.has(db, table) else []


# ---------- 每張舊表的轉接 ----------
def _mind(db, owner):
    """心事帳：第一列是想做／答應，之後每次改狀態各一列。"""
    marked = xl_shared.old_marks(db, "xl_mind")
    root = {}
    for mid, at, kind, what, why, refs, state, sup, src, due in _q(
            db, "xl_mind", "SELECT id, at, kind, what, why, refs, state, supersedes, src, due_at FROM xl_mind "
                           "WHERE owner=? ORDER BY id", (owner,)):
        root[mid] = root.get(sup, mid)
        first = root[mid] == mid
        yield Item("xl_mind", mid, ("promise" if kind == "promise" else "want") if first else MIND_KIND.get(state, "changed"),
                   "chat", "her" if src in MIND_HERS and mid not in marked else "program", at,
                   what + (f"\n{why}" if why else ""), None if first else ("xl_mind", root[mid]),
                   None if first else ("xl_mind", sup), first and kind == "promise", due,
                   tuple(("ref", str(r)) for r in json.loads(refs or "[]")))
        if first and state in ("done", "dropped"):  # 一記下就是結束的：補上結束那一列
            yield Item("xl_mind", mid, MIND_KIND[state], "chat", "program", at, what, ("xl_mind", mid), ("xl_mind", mid))


def _inner(db, owner):
    """「我自己」的舊條目：便宜模型代記的，不是她寫的。文字留在原表，他在設定頁刪掉一條，這裡也跟著讀不到。"""
    rows = _q(db, "inner_self", "SELECT id, kind, at, last_at, status, replaces FROM inner_self WHERE sender=? ORDER BY id",
              (owner,))
    known, root = {r[0] for r in rows}, {}
    replaced = {r[5] for r in rows if r[5]}
    for fid, kind, at, last_at, status, replaces in rows:
        old = replaces if replaces in known else None
        root[fid] = root.get(old, fid)
        yield Item("inner_self", fid, "promise" if kind == "promise" else "view", "chat", "program", at,
                   matter=("inner_self", root[fid]) if old else None, supersedes=("inner_self", old) if old else None,
                   to_him=kind == "promise")
        if status == "superseded" and fid not in replaced:
            yield Item("inner_self", fid, "dropped", "chat", "program", last_at or at,
                       matter=("inner_self", root[fid]), supersedes=("inner_self", fid))


def _sched(db, owner):
    """排程裡的「答應的事」：程式替心事帳排的到期時間。結案也是程式結的，不代表她做了，所以全部記程式。
    她自己定的下次醒來（kind=wake）是她做的一件事：一次一列，改了時間就接在上一次後面。"""
    plan = home = None
    for sid, due, status, at in _q(db, "life_sched", "SELECT id, due, status, created_at FROM life_sched "
                                   "WHERE sender=? AND kind='wake' ORDER BY id", (owner,)):
        home = home if plan else None
        yield Item("life_sched", sid, "did", "wake", "her", at, matter=("life_sched", home) if home else None,
                   supersedes=("life_sched", plan) if plan else None, due_at=due)
        plan, home = (sid, home or sid) if status == "replaced" else (None, None)
    for sid, due, status, source, at, done in _q(
            db, "life_sched", "SELECT id, due, status, source, created_at, done_at FROM life_sched "
                              "WHERE sender=? AND kind='promise' ORDER BY id", (owner,)):
        table, _, ref = str(source or "").partition(":")
        yield Item("life_sched", sid, "promise", "chat", "program", at, to_him=True, due_at=due,
                   evidence=((table, ref),) if ref else ())
        if status in ("done", "dropped"):
            yield Item("life_sched", sid, "did" if status == "done" else "dropped", "chat", "program", done or due,
                       matter=("life_sched", sid), supersedes=("life_sched", sid))


def _life(db, _owner):
    """以前程式替她排的一天（舊資料）：標過的是程式排的行程，不是真的做過，記成程式的打算；她在聊天說過的照列。
    現在程式還會寫的兩種：額度用完（source=idle）、他退回了什麼（source=selfchange），都是程式記的事實。"""
    marked = xl_shared.old_marks(db, "life_log")
    for lid, at, source, kind in _q(db, "life_log", "SELECT id, at, source, kind FROM life_log ORDER BY id"):
        if lid in marked:
            yield Item("life_log", lid, "want", "wake", "program", at)
        elif source != "skeleton" and kind == "said":
            yield Item("life_log", lid, "said", "chat", "program", at)
        elif source in ("idle", "selfchange"):
            yield Item("life_log", lid, "did" if source == "idle" else "changed", "wake", "program", at)


def _wakes(db, _owner):
    """她醒來時想的；中途斷掉的那次沒有她的話，記成程式的事實。"""
    for wid, at, broke in _q(db, "xl_wake_runs", "SELECT wake_id, at, COALESCE(outcome, '')='error' FROM xl_wake_runs "
                             "WHERE finished IS NOT NULL AND (note<>'' OR outcome='error') ORDER BY at"):
        yield Item("xl_wake_runs", wid, "paused" if broke else "thought", "wake", "program" if broke else "her", at)


def _diary(db, _owner):
    """日記每一版一列，同一天的是同一件事，新版取代舊版。"""
    first, last = {}, {}
    for did, day, at, actor in _q(db, "xl_diary", "SELECT id, day, at, actor FROM xl_diary WHERE text<>'' ORDER BY id"):
        old = last.get(day)
        yield Item("xl_diary", did, "thought", "wake", "her" if actor == "her" else "program", at,
                   matter=("xl_diary", first[day]) if old else None, supersedes=("xl_diary", old) if old else None)
        first.setdefault(day, did)
        last[day] = did


def _notes(db, _owner):
    for nid, at in _q(db, "ownlife_notes", "SELECT id, at FROM ownlife_notes ORDER BY id"):
        yield Item("ownlife_notes", nid, "saw", "wake", "her", at)


def _views(db, owner):
    """思想櫃：在想的、留下來的看法、寫的章節。換了說法就取代舊的；重新想一件原本的看法，算同一件事。"""
    rows = _q(db, "xl_cabinet", "SELECT id, zone, text, of_text, at, invalid_at, superseded_by FROM xl_cabinet "
                                "WHERE owner=? ORDER BY id", (owner,))
    before, root, kept = collections.defaultdict(list), {}, {}
    for rid, zone, text, of_text, at, gone_at, new in rows:
        olds = before.pop(rid, [])
        old = next((o for o in olds if kept.get(o)), olds[0] if olds else None)
        home = root[old] if old else kept.get(of_text) if of_text else None
        root[rid] = home or rid
        yield Item("xl_cabinet", rid, "thought" if zone == "thinking" else "view", "chat", "her", at,
                   matter=("xl_cabinet", home) if home else None, supersedes=("xl_cabinet", old) if old else None)
        if zone == "kept":
            kept[text] = root[rid]
            kept[rid] = True
        if new:
            before[new].append(rid)
        elif gone_at:
            yield Item("xl_cabinet", rid, "dropped", "chat", "her", gone_at, matter=("xl_cabinet", root[rid]),
                       supersedes=("xl_cabinet", rid))


def _feelings(db, owner):
    """心情事件：讓她有感覺的事，和之後她怎麼想、後來怎樣。內容留在心情表。從舊心情表搬過去的，接在舊的那列後面；
    舊表那列沒有搬進帳的（另一張舊表來的）就自己一列。"""
    old, home = {i.id for i in _moods(db, owner)}, {}
    for eid, at, origin, gone_at, legacy in _q(
            db, "mood_events", "SELECT id, at, origin, invalid_at, legacy_id FROM mood_events WHERE sender=? ORDER BY id", (owner,)):
        table, _, was = str(legacy or "").rpartition(":")
        if origin == "migrated" and (was in old or was.isdigit() and int(was) in old) and table in ("", "mood_log"):
            home[eid] = ("mood_log", int(was) if was.isdigit() else was)
        else:
            home[eid] = ("mood_events", eid)
            yield Item("mood_events", eid, "felt", "chat", "her" if origin == "her" else "program", at)
        if gone_at:
            yield Item("mood_events", eid, "dropped", "chat", "program", gone_at, matter=home[eid], supersedes=home[eid])
    for lid, eid, at, actor in _q(db, "mood_event_log", "SELECT id, event_id, at, actor FROM mood_event_log "
                                  "WHERE kind IN ('judge', 'after', 'redone', 'closure', 'restore') ORDER BY id"):
        if eid in home:
            yield Item("mood_event_log", lid, "changed", "chat", "her" if actor == "her" else "program", at,
                       matter=home[eid])


def _moods(db, owner):
    """舊的心情表，只放索引，內容留在原表。source=cap 是程式壓上限，不是她的感覺。"""
    for mid, at, source in _q(db, "mood_log", "SELECT id, ts, source FROM mood_log WHERE sender=? AND "
                                              "COALESCE(label, '')||COALESCE(cause, '')<>'' ORDER BY id", (owner,)):
        yield Item("mood_log", mid, "felt", "chat", "program" if source == "cap" else "her", at)


def _jobs(db, owner, archive=None, pair=True):
    """她在電腦上幫他做的事。以前沒記下他那句話的舊工作，用重新配對的結果：他那句指到封存庫的編號，配不到就寫找不到原話；
    她做的那列只寫用了什麼工具，不帶舊表裡配錯的那句。
    配過的照帳上那次的結果，不再重配：配對要靠稽核檔，那些檔只留 60 天，之後重配會配不到或配錯。
    pair=False：還沒配過的舊工作先跳過（剛做完一件事要進帳時，不順便去翻稽核檔）。"""
    paired = {rid: next((i for t, i in json.loads(proof) if t == "archive"), None) for rid, proof in _q(
        db, "her_log", "SELECT src_id, evidence FROM her_log WHERE src_table='selfwork_log' AND kind='heard'")}
    old = {r[0] for r in _q(db, "selfwork_log", "SELECT request_id FROM selfwork_log WHERE sender=? AND request_id LIKE ?",
                            (owner, line_selfmem.OLD_PREFIX + "%"))}
    if pair and old - paired.keys():
        paired = {**{p["id"]: p["msg"] for p in old_pairs(db, owner, archive)}, **paired}
    for rid, at, outcome, tools in _q(db, "selfwork_log", "SELECT request_id, at, outcome, tools FROM selfwork_log "
                                                          "WHERE sender=? ORDER BY at", (owner,)):
        if line_selfmem._only_recall(tools) or (not pair and rid in old and rid not in paired):  # noqa: SLF001
            continue
        if rid not in paired:
            yield Item("selfwork_log", rid, "did", "work", "her", at)
            continue
        msg = paired[rid]
        yield Item("selfwork_log", rid, "heard", "work", "him" if msg else "program", at, "" if msg else NO_WORDS,
                   evidence=(("archive", msg),) if msg else ())
        yield Item("selfwork_log", rid, "did", "work", "her", at,
                   f"在電腦上幫他做了一件事（{line_selfmem.WORK_WORDS.get(outcome, '做了')}），用了 {tools}",
                   matter=("selfwork_log", rid), evidence=(("selfwork_log", rid),))


READ = {"xl_mind": _mind, "inner_self": _inner, "life_sched": _sched, "life_log": _life, "xl_wake_runs": _wakes,
        "xl_diary": _diary, "ownlife_notes": _notes, "xl_cabinet": _views, "mood_log": _moods, "mood_events": _feelings}


def items(db, owner, archive=None):
    """全部舊表轉成同一種格式；同一張表裡被指到的那列一定在前面。"""
    for read in READ.values():
        yield from _not_standby(db, owner, read(db, str(owner)))
    yield from _not_standby(db, owner, _jobs(db, str(owner), archive))


def _not_standby(db, owner, found):
    """拿掉 standby 開著那段時間的（和接在它後面的）。已經在帳上的照留：standby 開著時寫不進來，會在帳上就不是那時寫的。"""
    dark = [(a, b) for state, a, b in her_log.standby_spans(db, owner) if state == "on"]
    if not dark:
        yield from found
        return
    have, out = _have(db), set()
    for item in found:
        if _key(item) not in have and (any(a <= item.at < b for a, b in dark) or item.matter in out):
            out.add((item.table, item.id))
        else:
            yield item


# ---------- 舊工作重新配對 ----------
def old_pairs(db, owner, archive=None, audit_dir=None):
    """舊工作重新配對：[{id, at, msg, said_at, was}]。was：empty 原本沒有原話、same 一樣、other 原本是別句。
    規則和 import_oldwork 同一份（開工之後、下一件開工之前的第一輪）。封存庫或稽核資料夾讀不到就丟例外：不能把打不開寫成「找不到原話」。"""
    jobs = {r[0]: r[1] for r in _q(db, "selfwork_log", "SELECT request_id, ask FROM selfwork_log WHERE sender=? AND "
                                                       "request_id LIKE ?", (owner, line_selfmem.OLD_PREFIX + "%"))}
    if not jobs:
        return []
    source = xl_shared.archive_source(db, archive)
    with xl_shared.opened(source) as conn:
        if not conn:
            raise OSError("archive not readable")
    folder = line_selfmem._audit_dir(db, audit_dir)  # noqa: SLF001
    if folder is None or not folder.is_dir():
        raise OSError("audit folder not readable")
    tasks = line_selfmem.old_tasks(db, owner, audit_dir)
    turns = line_selfmem._archive_turns(db, owner, source)  # noqa: SLF001
    out = []
    for i, (at, _tools, row) in enumerate(tasks):
        rid = f"{line_selfmem.OLD_PREFIX}{row.get('ts')}"
        if rid not in jobs:
            continue
        turn, ask = line_selfmem.pair_turn(tasks, i, turns), jobs.pop(rid)
        was = "empty" if not ask else "same" if turn and line_selfmem._clip(turn[1], 200) == ask else "other"  # noqa: SLF001
        out.append({"id": rid, "at": at, "msg": turn[3] if turn else None, "said_at": turn[0] if turn else None, "was": was})
    # 稽核檔裡找不到的那幾件：沒有開工順序可以配
    out += [{"id": rid, "at": line_selfmem._audit_ts(rid[len(line_selfmem.OLD_PREFIX):]), "msg": None, "said_at": None,  # noqa: SLF001
             "was": "other" if ask else "empty"} for rid, ask in jobs.items()]
    return sorted(out, key=lambda p: p["id"])


VERDICT = {(True, "empty"): "新配到", (True, "same"): "和原本一樣", (True, "other"): "改配",
           (False, "empty"): "配不到（留空）", (False, "other"): "配不到（原本那句不算）"}


def pairs_table(pairs):
    clock = lambda at: time.strftime("%m-%d %H:%M:%S", time.localtime(at)) if at else ""  # noqa: E731
    count = collections.Counter(VERDICT[bool(p["msg"]), p["was"]] for p in pairs)
    lines = ["# 舊工作重新配對（只有編號和時間）", "",
             f"共 {len(pairs)} 件：" + "、".join(f"{name} {n}" for name, n in count.most_common()) + "。",
             "配對規則：這件開工之後、下一件開工之前（最多 15 分鐘）他說的第一句。配不到就留空。",
             "工作編號在 `selfwork_log.request_id`，訊息編號在封存庫 `archive.msg_id`。舊列不改。", "",
             "| # | 工作編號 | 開工 | 他那句的訊息編號 | 說的時間 | 差幾秒 | 結果 |", "|---|---|---|---|---|---|---|"]
    for n, p in enumerate(pairs, 1):
        gap = f"{p['said_at'] - p['at']:.0f}" if p["msg"] else ""
        lines.append(f"| {n} | {p['id']} | {clock(p['at'])} | {p['msg'] or ''} | {clock(p['said_at'])} | {gap} "
                     f"| {VERDICT[bool(p['msg']), p['was']]} |")
    return "\n".join(lines) + "\n"


# ---------- 補進帳、對帳 ----------
def init(db):
    her_log.init(db)
    db.execute("CREATE TABLE IF NOT EXISTS her_log_checks (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, "
               "at REAL NOT NULL, ok INTEGER NOT NULL, expected INTEGER NOT NULL, late INTEGER NOT NULL, "
               "missing INTEGER NOT NULL, extra INTEGER NOT NULL, changed INTEGER NOT NULL, detail TEXT NOT NULL)")


def _have(db, tables=()):
    """帳上已經有的：(表, 編號, kind) → (帳上編號, 文字)。tables 給了就只查那幾張。"""
    where = f"src_table IN ({', '.join('?' * len(tables))})" if tables else "src_table<>''"
    return {(t, i, k): (n, text) for n, t, i, k, text in db.execute(
        f"SELECT id, src_table, src_id, kind, text FROM her_log WHERE {where}", tuple(tables))}


def _key(item):
    return item.table, str(item.id), item.kind


def backfill(db, owner, found, now=None, *, tables=(), side=None, proof=()):
    """帳上還沒有的補上，回新增幾筆。一小批提交一次、批和批之間讓開，別人的寫入不用等它搬完。
    一筆寫不進去就停：後面的可能指到它，下次從這裡接著補。資料庫被佔住丟例外，已經提交的留著。
    side／proof：正在哪一邊、是哪一輪（follow 給的；補舊資料時不知道，照轉接的預設）。"""
    have, ids, added = _have(db, tables), {}, 0  # ids：(表, 編號) → 帳上編號；一個來源有兩列（開始、結束）時指第一列
    for (table, sid, _kind), (log_id, _text) in sorted(have.items(), key=lambda kv: kv[1][0]):
        ids.setdefault((table, sid), log_id)
    link = lambda ref: ids[ref[0], str(ref[1])] if ref else None  # noqa: E731
    todo = collections.deque(item for item in found if _key(item) not in have)
    while todo:
        if added:
            time.sleep(GAP)
        if not her_log._open_to(db, owner, "backfill"):  # noqa: SLF001
            break
        with db:
            until = time.perf_counter() + HOLD
            batch = 0
            while todo and (not batch or time.perf_counter() < until):
                item = todo[0]
                try:
                    log_id = her_log.insert(
                        db, owner, item.kind, item.text, side=side or item.side, actor=item.actor, at=item.at,
                        matter=link(item.matter), to_him=item.to_him, due_at=item.due_at, supersedes=link(item.supersedes),
                        src_table=item.table, src_id=item.id, evidence=item.evidence or (proof if item.actor == "her" else ()),
                        now=now)
                except sqlite3.IntegrityError as exc:
                    her_log.failed(db, "write", type(exc).__name__, src_table=item.table, src_id=item.id, now=now)
                    todo.clear()
                    break
                if log_id == 0:  # 同一刻別的行程先寫了
                    log_id = _have(db, (item.table,))[_key(item)][0]
                ids.setdefault((item.table, str(item.id)), log_id)
                todo.popleft()
                added, batch = added + 1, batch + 1
    return added


_WAITING, _WAITING_LOCK, _WORKER = collections.deque(), threading.Lock(), [None]


def _later(db, owner, found, side, proof):
    """當下寫不進去的交給背景：自己開連線慢慢試，聊天不等。留的是這幾列本身，之後別輪寫的不會算到這一輪頭上。"""
    path = next((r[2] for r in db.execute("PRAGMA database_list") if r[1] == "main"), "")
    if not path:
        her_log.failed(db, "follow", "busy", src_table=found[0].table)
        return
    with _WAITING_LOCK:
        _WAITING.append((path, owner, found, side, proof, time.monotonic()))
        if _WORKER[0] is None:
            _WORKER[0] = threading.Thread(target=_write_waiting, name="her-log-later", daemon=True)
            _WORKER[0].start()


def _write_waiting():
    while True:
        with _WAITING_LOCK:
            if not _WAITING:
                _WORKER[0] = None
                return
            path, owner, found, side, proof, since = _WAITING[0]
        db = None
        try:
            db = _own(path)
            init(db)
            backfill(db, owner, found, tables={i.table for i in found}, side=side, proof=proof)
        except Exception as exc:  # noqa: BLE001
            if her_log.busy(exc) and time.monotonic() - since < GIVE_UP:
                time.sleep(RETRY)
                continue
            her_log.failed(db, "follow", type(exc).__name__, src_table=found[0].table)
        finally:
            if db is not None:
                db.close()
        with _WAITING_LOCK:
            _WAITING.popleft()


def _own(path):
    """背景用的連線。提交等磁碟落盤：舊表拆掉以後，這裡就是唯一的一份。"""
    db = xl_sqlite.connect(path, timeout=10)
    db.execute("PRAGMA synchronous=FULL")
    return db


SESSIONS = {"idle": "wake", "wake": "wake", "work": "work"}  # 舊表的 session → 哪一邊；其他都算聊天


def _this_turn(db, owner, side):
    """現在是哪一輪：醒來＝正在醒的那次，其他＝正在回他的那則。"""
    if side == "wake":
        row = _q(db, "xl_wake_runs", "SELECT wake_id FROM xl_wake_runs WHERE finished IS NULL ORDER BY at DESC LIMIT 1")
        return (("wake", row[0][0]),) if row else ()
    row = _q(db, "xl_inbox", "SELECT request_id FROM xl_inbox WHERE sender=? ORDER BY at DESC LIMIT 1", (owner,))
    return (("req", row[0][0]),) if row and row[0][0] else ()


def follow(db, *tables, owner=None, session=None):
    """剛寫完 tables 這幾張舊表：把帳上還沒有的接著寫進帳。聊天、做事、醒來、工具行程都叫這一個。
    回當下新增幾筆；資料庫被佔住就交給背景寫，不讓她的回覆等。出錯只記錄，不丟例外：舊表已經寫好了，每天的對帳會再補一次、並算一筆漏寫。"""
    if not DUAL or db is None:
        return 0
    try:
        if owner is None:
            import schedule_host  # noqa: PLC0415
            owner = schedule_host.owner(db)
        if not owner:
            her_log.failed(db, "follow", "no_owner", src_table=tables[0])
            return 0
        if not her_log._open_to(db, owner, "follow"):  # noqa: SLF001
            return 0
        side = SESSIONS.get(session, "chat") if session else None
        with xl_sqlite.hold(db):
            found = []
            for table in tables:
                found += (_jobs(db, str(owner), pair=False) if table == "selfwork_log"
                          else READ[table](db, str(owner)))
            both = (*tables, "mood_event_log", "mood_log") if "mood_events" in tables else tables
            have = _have(db, both) if her_log.has(db, "her_log") else {}
            new = [i for i in _not_standby(db, owner, found) if _key(i) not in have]
            if not new:
                return 0
            proof, added = _this_turn(db, owner, side) if side else (), 0
            try:
                with her_log.quick(db):
                    if not her_log.has(db, "her_log"):
                        init(db)
                    added = backfill(db, owner, new[:FEW], tables=both, side=side, proof=proof)
                    new = new[FEW:]
            except sqlite3.OperationalError as exc:
                if not her_log.busy(exc):
                    raise
            if new:
                _later(db, owner, new, side, proof)
            return added
    except Exception as exc:  # noqa: BLE001
        her_log.failed(db, "follow", type(exc).__name__, src_table=tables[0])
        return 0


def _missed(db, owner, late, found, now):
    """補到的這幾筆裡，哪些是真的漏寫：那時 bridge 明確說 standby 關著、而且不是剛剛才寫的。
    那時還沒接上、讀不到開關、或 bridge 沒開著的，本來就要靠對帳補，不算漏。
    哪一種列哪時接上的，看帳上這種列最早是什麼時候記的（這一段在補完之後才叫，剛接上的就是現在）。"""
    since = {tuple(r[:3]): r[3] for r in db.execute("SELECT src_table, kind, actor, MIN(recorded_at) FROM her_log GROUP BY 1, 2, 3")}
    at = {_key(i): i.at for i in found if i.at >= since.get((i.table, i.kind, i.actor), now)}
    ok = [(a, b) for state, a, b in her_log.standby_spans(db, owner) if state == "off"]
    return [k for k in late if at.get(k, now) < now - FRESH and any(a <= at[k] < b for a, b in ok)]


def _alive(db, table, sid):
    key = {"xl_wake_runs": "wake_id", "selfwork_log": "request_id"}.get(table, "id")
    return bool(_q(db, table, f"SELECT 1 FROM {table} WHERE {key}=?", (sid,)))  # noqa: S608  # 表名是自己寫進帳的


def compare(db, found):
    """比編號、比搬過來的字。missing 該有沒有；extra 帳上有、舊表那列還在卻不該有；gone 舊表那列刪掉了（讀不到，不算錯）；
    changed 同一個編號但字不一樣。各回 [(表, 編號, kind)]。心情事件退回後不再是失效的，那列「放下」照留、不算多。"""
    want, have, gone_words = {_key(i): i for i in found}, _have(db), her_log.erased(db)  # 他刪掉的只剩編號，不算字不一樣
    tables = {i.table for i in found}
    over = [k for k in have if k not in want and k[0] in tables and (k[0], k[2]) != ("mood_events", "dropped")]
    gone = [k for k in over if not _alive(db, k[0], k[1])]
    return {"missing": [k for k in want if k not in have], "extra": [k for k in over if k not in gone], "gone": gone,
            "changed": [k for k, item in want.items() if k in have and item.text != have[k][1] and have[k][0] not in gone_words]}


def run(db, owner, *, archive=None, now=None):
    """一次對帳：先比（這時少的就是漏寫的）→ 補上 → 再比 → 記一列。standby 開著或讀不到開關就不跑，回 None。"""
    if not her_log._open_to(db, owner, "check"):  # noqa: SLF001
        return None
    stamp = time.time() if now is None else float(now)
    init(db)
    with xl_sqlite.hold(db):
        found = list(items(db, owner, archive))
        late = compare(db, found)["missing"]
        added = backfill(db, owner, found, now=now) if late else 0
        her_log.finish_erasing(db, owner)
        voids = her_log.note_void(db, owner, now=now)
        after = compare(db, found)
        missed = _missed(db, owner, late, found, stamp) if DUAL else []
        ok = not (after["missing"] or after["extra"] or after["changed"] or missed)
        tables = collections.Counter(i.table for i in found)
        detail = {"tables": tables, "gone": len(after["gone"]), "voids": voids,
                  "ids": {name: [":".join(k) for k in after[name][:20]] for name in ("missing", "extra", "changed")},
                  "late": [":".join(k) for k in missed[:20]]}
        with db:
            db.execute("INSERT INTO her_log_checks (day, at, ok, expected, late, missing, extra, changed, detail) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (date.fromtimestamp(stamp).isoformat(), stamp, int(ok), len(found), len(missed), len(after["missing"]),
                        len(after["extra"]), len(after["changed"]), json.dumps(detail, ensure_ascii=False)))
    return {"ok": ok, "expected": len(found), "added": added, "late": len(missed),
            **{name: len(after[name]) for name in ("missing", "extra", "changed", "gone")}, "tables": dict(tables)}


def status(db, now=None):
    """給 /health：最近一次對帳，和到今天（今天還沒對就到昨天）為止連續幾天一致。同一天有一次不一致、或中間缺一天就重算。"""
    if not her_log.has(db, "her_log_checks"):
        return {}
    days = dict(db.execute("SELECT day, MIN(ok) FROM her_log_checks GROUP BY day").fetchall())
    last = db.execute("SELECT at, ok, missing, extra, changed, late FROM her_log_checks ORDER BY id DESC LIMIT 1").fetchone()
    if last is None:
        return {"days_same": 0}
    day, streak = date.fromtimestamp(time.time() if now is None else now), 0
    if day.isoformat() not in days:
        day -= timedelta(days=1)
    while days.get(day.isoformat()):
        streak, day = streak + 1, day - timedelta(days=1)
    return {"days_same": streak, "both_written": DUAL, "checked_at": int(last[0]), "same": bool(last[1]),
            **{name: n for name, n in zip(("missing", "extra", "changed", "late"), last[2:]) if n}}


def _daily(path, owner):
    """自己開一條連線，在背景執行緒跑，不佔聊天那條。今天對過了就不跑。"""
    db = _own(path)
    try:
        if her_log.has(db, "her_log_checks") and db.execute(
                "SELECT 1 FROM her_log_checks WHERE day=? AND ok=1", (date.today().isoformat(),)).fetchone():
            return None
        return run(db, owner)
    finally:
        db.close()


async def loop(db, owner_of):
    """每天對一次。bridge 的背景工作：永遠不結束，也不丟例外（結束了 /health 會變 503）。"""
    path = next((r[2] for r in db.execute("PRAGMA database_list") if r[1] == "main"), "")
    await asyncio.sleep(FIRST_WAIT)
    while True:
        try:
            owner = owner_of()
            if path and owner:
                got = await asyncio.to_thread(_daily, path, owner)
                if got:
                    LOG.info("her_log check: %s", {k: v for k, v in got.items() if k != "tables"})
        except Exception as exc:  # noqa: BLE001
            her_log.failed(db, "check", type(exc).__name__)
        await asyncio.sleep(EVERY)


def main(argv):
    op, path = argv[0], Path(argv[1]).resolve()
    if op == "pairs":
        db = xl_sqlite.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
        owner = db.execute("SELECT sender FROM owners LIMIT 1").fetchone()[0]
        pairs = old_pairs(db, owner)
        Path(argv[2]).write_text(pairs_table(pairs), encoding="utf-8")
        print(json.dumps(collections.Counter(VERDICT[bool(p["msg"]), p["was"]] for p in pairs), ensure_ascii=False))
    elif op == "copy":
        if path.parent.name == "phone" and path.parent.parent.name == "runtime":
            raise SystemExit("這是正式的資料夾，只能在複本上跑")
        her_log.SWITCH = lambda _owner: False
        db = xl_sqlite.connect(path, timeout=10)
        owner = db.execute("SELECT sender FROM owners LIMIT 1").fetchone()[0]
        start = time.time()
        print(json.dumps({**run(db, owner), "seconds": round(time.time() - start, 2)}, ensure_ascii=False))
    else:
        raise SystemExit(__doc__)
    db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    main(sys.argv[1:])

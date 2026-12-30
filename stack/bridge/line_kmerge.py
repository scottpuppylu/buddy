"""完全重複的記憶「加出處合併」、k_runs 稽核、整晚一鍵反轉。

- 對象：體檢記進 memory_review 的 same 群組（正規化後一字不差，跟 merge_same 同一套判斷），
  再用帳本現行版本的內容重驗一次（網頁上改過就不併）。待確認那一列維持 open（設定頁照樣數得到、可以回頭看；
  併過的那條已經沒有現行版本，隔晚不會重複併；網頁副本不見了就照舊標 gone）。
- 保留：出處最早的那條（現行版本出處的 COALESCE(said_at, ts) 最小；沒有出處用生效時間，再比 id）。
  較新那條現行版本的出處逐列複製一份掛到保留那條（said_at、ts 都照抄），所以保留那條的「原話時間」
  （line_facts._said_of／newer_than）自然變成兩條裡最新的；內容一個字都不改。
- 較新那條：line_facts.track(delete, reason='dup') ＋ supersede(→保留那條)，不刪、原文留著，past_block 找得到。
  記憶庫裡的那條不動。
- 不併：較新那條是狀態槽目前的值、兩條的狀態（memory_status）不一樣、反轉過的那一對。
- 每併一對寫一列 k_runs（ts、night、kind=dup_merge、kept_id、merged_id、新增出處列 id、改前快照）。
  快照只存版本號和欄位值（invalid_at、superseded_by、reason），不存記憶正文。
- 反轉（revert）：一次撤銷一晚的整批，倒序逐列：刪掉多掛的出處列、版本欄位逐欄恢復，
  標 reverted_at。反轉過的那一對隔晚不再自動併回去（比照「退回後不再換回」）。
- 0 次 LLM。
"""
import json
import logging
import re
import sqlite3
import time

import line_facts

LOG = logging.getLogger("line_kmerge")

KIND = "dup_merge"
REASON = "dup"
# 夜間整併（line_consolidate）也寫進同一張 k_runs，同一套快照與反轉。
# kind → 被處理那條失效時記的 reason（反轉時用來確認「之後沒人再改過」）。
REASONS = {KIND: REASON, "near_merge": "dup", "near_update": "updated", "near_end": "ended"}
PANEL_NIGHTS = 7     # 面板「合併了哪些重複的記憶」列最近幾晚
PANEL_ITEMS = 50     # 每晚最多列幾對

SCHEMA = """
CREATE TABLE IF NOT EXISTS k_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, night TEXT NOT NULL, kind TEXT NOT NULL,
    kept_id TEXT, merged_id TEXT, source_ids TEXT, before TEXT, reverted_at INTEGER);
CREATE INDEX IF NOT EXISTS k_runs_night ON k_runs(night);
"""


def ensure(db):
    db.executescript(SCHEMA)


def _has_table(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _norm(text):
    return re.sub(r"[\W_]+", "", text or "").lower()  # 跟 line_nightly._norm 同一套


def _sec(value):
    value = int(value or 0)
    return value // 1000 if value > 10 ** 11 else value


def _night(now):
    return time.strftime("%Y-%m-%d", time.localtime(now))


def _current(db, memory_id):
    """(version, content, valid_from) 或 None。"""
    return db.execute("SELECT version, content, valid_from FROM memory_validity WHERE memory_id=? AND invalid_at IS NULL "
                      "ORDER BY version DESC LIMIT 1", (memory_id,)).fetchone()


def _earliest(db, version, valid_from):
    """現行版本最早的出處時間（有人說過的優先；都沒有就用全部出處；再沒有用生效時間）。"""
    rows = db.execute("SELECT COALESCE(said_at, ts), speaker FROM memory_source WHERE version=?", (version,)).fetchall()
    said = [_sec(t) for t, who in rows if t and who and who != "none"]
    if not said:
        said = [_sec(t) for t, _who in rows if t]
    return min(said) if said else _sec(valid_from)


def _slot_held(db):
    if not _has_table(db, "memory_slot"):
        return set()
    return {row[0] for row in db.execute("SELECT DISTINCT memory_id FROM memory_slot WHERE state='current' "
                                         "AND memory_id IS NOT NULL")}


def _status(db, memory_id):
    if not _has_table(db, "memory_status"):
        return None
    row = db.execute("SELECT status FROM memory_status WHERE memory_id=?", (memory_id,)).fetchone()
    return row[0] if row else None


def blocked_pairs(db, kinds=(KIND,)):
    """反轉過的 {(保留 id, 被併 id)}：隔晚不再自動併回去。"""
    if not _has_table(db, "k_runs"):
        return set()
    marks = ", ".join("?" * len(kinds))
    return {(kept, merged) for kept, merged in db.execute(
        f"SELECT kept_id, merged_id FROM k_runs WHERE kind IN ({marks}) AND reverted_at IS NOT NULL", tuple(kinds))}


def _source_columns(db):
    return [row[1] for row in db.execute("PRAGMA table_info(memory_source)") if row[1] not in ("id", "memory_id",
                                                                                                  "version")]


def _merge_pair(db, kept, kept_version, dup, dup_version, night, now, kind=KIND, copy_sources=True):
    """呼叫端已經在交易裡。回傳新增的出處列 id。

    kind 決定失效原因（REASONS）；copy_sources=False 用在「更新／結束」：舊那條的出處不搬，只標失效、指向新那條。"""
    reason = REASONS.get(kind, REASON)
    before = db.execute("SELECT invalid_at, superseded_by, reason FROM memory_validity WHERE version=?",
                        (dup_version,)).fetchone()
    cols = _source_columns(db)
    added = []
    rows = db.execute(f"SELECT {', '.join(cols)} FROM memory_source WHERE version=? ORDER BY id",
                      (dup_version,)).fetchall() if copy_sources else []
    for row in rows:
        added.append(db.execute(
            f"INSERT INTO memory_source (memory_id, version, {', '.join(cols)}) VALUES (?, ?, {', '.join('?' * len(cols))})",
            (kept, kept_version, *row)).lastrowid)
    line_facts.track(db, "delete", dup, None, None, label=reason, now=now, reason=reason)
    line_facts.supersede(db, dup, kept)
    snap = {"kept_version": kept_version,
            "validity": [{"version": dup_version, "invalid_at": before[0], "superseded_by": before[1],
                          "reason": before[2]}]}
    db.execute("INSERT INTO k_runs (ts, night, kind, kept_id, merged_id, source_ids, before) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (int(now), night, kind, kept, dup, json.dumps(added), json.dumps(snap, sort_keys=True)))
    return added


def merge(ctx, memories, now):
    """夜間步驟：回傳只有數字的報告 {"merged", "sources_added", "skipped": {...}}。"""
    db = ctx.db
    ensure(db)
    now = int(now)
    night = _night(now)
    by_id = {str(m.get("id")): m for m in memories or [] if m.get("id")}
    budget, merged, added_total = max(1, len(memories or []) // 20), 0, 0
    skipped = {"changed": 0, "slot": 0, "status": 0, "reverted": 0, "budget": 0}
    blocked = blocked_pairs(db)
    held = _slot_held(db)
    for (ids,) in db.execute("SELECT ids FROM memory_review WHERE kind='same' AND status='open' ORDER BY id").fetchall():
        try:
            group = [str(i) for i in json.loads(ids or "[]") if str(i) in by_id]
        except ValueError:
            continue
        current = {mid: _current(db, mid) for mid in group}
        group = [mid for mid in group if current[mid] is not None]
        if len(group) < 2:
            continue
        if len({_norm(current[mid][1]) for mid in group}) != 1:  # 帳本內容不再一字不差（改過了）
            skipped["changed"] += 1
            continue
        group.sort(key=lambda mid: (_earliest(db, current[mid][0], current[mid][2]), _sec(current[mid][2]), mid))
        kept = group[0]
        todo = []
        for dup in group[1:]:
            if (kept, dup) in blocked:
                skipped["reverted"] += 1
            elif dup in held:
                skipped["slot"] += 1
            elif _status(db, dup) != _status(db, kept):
                skipped["status"] += 1
            else:
                todo.append(dup)
        if not todo:
            continue
        if merged + len(todo) > budget:
            skipped["budget"] += 1
            continue
        with db:
            for dup in todo:
                added_total += len(_merge_pair(db, kept, current[kept][0], dup, current[dup][0], night, now))
                merged += 1
    report = {"merged": merged, "sources_added": added_total, "skipped": {k: v for k, v in skipped.items() if v}}
    if merged:
        LOG.info("dup merge: %s", json.dumps(report))
    return report


def revert(db, night, now=None, kinds=(KIND,)):
    """反轉一晚的整批加出處合併（kinds 指定反轉哪幾種）。回傳 (反轉幾對, 對不上沒動幾對)。"""
    if not _has_table(db, "k_runs"):
        return 0, 0
    now = int(now or time.time())
    done, conflict = 0, 0
    with db:
        marks = ", ".join("?" * len(kinds))
        rows = db.execute("SELECT id, kind, kept_id, merged_id, source_ids, before FROM k_runs WHERE night=? "
                          f"AND kind IN ({marks}) AND reverted_at IS NULL ORDER BY id DESC",
                          (str(night), *kinds)).fetchall()
        for run_id, kind, kept, dup, source_ids, before in rows:
            reason = REASONS.get(kind, REASON)
            try:
                snap = json.loads(before or "{}")
                added = [int(i) for i in json.loads(source_ids or "[]")]
            except (ValueError, TypeError):
                conflict += 1
                continue
            versions = snap.get("validity") or []
            # 之後又被改過（不再是 dup 失效、或這條又有新的現行版本）：不硬蓋，留給人看
            ok = all((db.execute("SELECT reason FROM memory_validity WHERE version=?", (v["version"],)).fetchone()
                      or [None])[0] == reason for v in versions)
            if not ok or _current(db, dup) is not None:
                conflict += 1
                continue
            for source_id in added:
                db.execute("DELETE FROM memory_source WHERE id=? AND memory_id=?", (source_id, kept))
            for v in versions:
                db.execute("UPDATE memory_validity SET invalid_at=?, superseded_by=?, reason=? WHERE version=?",
                           (v.get("invalid_at"), v.get("superseded_by"), v.get("reason"), v["version"]))
            db.execute("UPDATE k_runs SET reverted_at=? WHERE id=?", (now, run_id))
            done += 1
    return done, conflict


# ---- 設定頁 ----------------------------------------------------------------------------
def _text(db, memory_id):
    row = db.execute("SELECT content FROM memory_validity WHERE memory_id=? AND content IS NOT NULL "
                     "AND COALESCE(reason, '') != 'late' ORDER BY version DESC LIMIT 1", (memory_id,)).fetchone()
    text = " ".join((row[0] if row else "").split())
    return text[:60] + ("…" if len(text) > 60 else "")


def panel_state(ctx):
    """「合併了哪些重複的記憶」：最近幾晚的 k_runs，按晚分組（唯讀；每晚一個「回滾這次」）。"""
    import line_nightly
    db = getattr(ctx, "db", None)
    out = {"mode": line_nightly.DUP_MERGE, "nights": [], "enabled": bool(getattr(ctx, "_k_merge_enabled", False))}
    if db is None or not out["enabled"]:
        return out
    try:
        if not _has_table(db, "k_runs"):
            return out
        nights = [row[0] for row in db.execute("SELECT DISTINCT night FROM k_runs WHERE kind=? ORDER BY night DESC "
                                               "LIMIT ?", (KIND, PANEL_NIGHTS))]
        for night in nights:
            rows = db.execute("SELECT kind, kept_id, merged_id, source_ids, reverted_at FROM k_runs WHERE night=? "
                              "AND kind=? ORDER BY id", (night, KIND)).fetchall()  # 夜間整併的另外列（line_consolidate）
            items = []
            for kind, kept, dup, source_ids, reverted in rows[:PANEL_ITEMS]:
                try:
                    count = len(json.loads(source_ids or "[]"))
                except ValueError:
                    count = 0
                items.append({"kind": kind, "kept": kept, "merged": dup, "text": _text(db, kept),
                              "sources": count, "reverted": bool(reverted)})
            open_count = sum(1 for r in rows if not r[4])
            out["nights"].append({"night": night, "count": len(rows), "open": open_count, "items": items,
                                  "more": max(0, len(rows) - PANEL_ITEMS)})
    except sqlite3.Error:  # 設定頁不能因為帳本讀不到就整頁壞掉
        LOG.warning("k_runs panel state unavailable")
    return out


def panel_act(ctx, op, value):
    """kmerge_revert：value＝那一晚的日期（YYYY-MM-DD）。"""
    db = getattr(ctx, "db", None)
    if db is None or not getattr(ctx, "_k_merge_enabled", False):
        return "記憶系統沒有連上。"
    if op != "revert":
        return "不認得的動作。"
    night = str(value or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", night):
        return "要指定哪一晚。"
    done, conflict = revert(db, night)
    if not done and not conflict:
        return f"{night} 沒有可以回滾的合併。"
    return f"{night} 的重複記憶合併已回滾 {done} 對" + (f"（{conflict} 對之後又改過，沒動）" if conflict else "") + \
        "；回滾過的這幾對之後不會再自動合併。"

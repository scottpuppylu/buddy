"""標成錯的記憶、日記更正。

- 標成錯的記憶（memory_validity reason 以 wrong: 開頭）：聊天想起來時附上「他後來更正過，現在是…」（corrected）；整理、體檢不拿來用（drop_wrong）。
- 日記的更正放在 memory_review（kind＝diary_fix、status＝applied），讀的時候套上，原文不動，可以還原。
"""
import json
import logging
import sqlite3

import line_sqlite

LOG = logging.getLogger("line_recall")

SYSTEM_PREFIX = "【系統："  # 心跳／主動訊息／桌寵泡泡存進對話時，user 那則是系統標記，不是他說的話
WRONG_PREFIX = "wrong:"    # memory_validity.reason：標成錯的（不是改口、不是整理）


def context_db(context):
    """LineContext 的資料庫：正式服務是 line_sqlite.LockedConnection（包了鎖），測試可能是原生連線；其他（假物件）不算。"""
    db = getattr(context, "db", None) if context is not None else None
    return db if isinstance(db, (sqlite3.Connection, line_sqlite.LockedConnection)) else None


# ---------- 標成錯的記憶、日記更正 ----------
def wrong_ids(db):
    """被標成錯的記憶 id（memory_validity reason＝wrong:*，而且之後沒有新的現行版本）。"""
    if db is None:
        return set()
    try:
        return {row[0] for row in db.execute(
            "SELECT DISTINCT memory_id FROM memory_validity WHERE reason LIKE 'wrong:%' AND invalid_at IS NOT NULL "
            "AND memory_id NOT IN (SELECT memory_id FROM memory_validity WHERE invalid_at IS NULL)")}
    except sqlite3.Error:
        return set()


def corrected(db):
    """{標成錯的記憶 id: 現在的說法}（接手的那一版的內容；沒有接手的就是空字串）。"""
    out = dict.fromkeys(map(str, wrong_ids(db)), "")
    if out:
        for memory_id, now_says in db.execute(
                "SELECT old.memory_id, new.content FROM memory_validity old JOIN memory_validity new ON new.version=old.superseded_by "
                "WHERE old.reason LIKE 'wrong:%' AND new.invalid_at IS NULL ORDER BY old.version"):
            if str(memory_id) in out:
                out[str(memory_id)] = str(now_says or "")
    return out


def drop_wrong(db, memories):
    """從 Open WebUI 讀回來的記憶清單拿掉標成錯的（原文還在 Open WebUI 和帳本裡，還原後就回來）。"""
    if not isinstance(memories, list):
        return memories
    wrong = wrong_ids(db)
    if not wrong:
        return memories
    return [m for m in memories if not (isinstance(m, dict) and str(m.get("id")) in wrong)]


def diary_fixes(db):
    """{日期: [(找, 換成)]}：memory_review 裡 kind＝diary_fix、status＝applied 的更正。"""
    if db is None:
        return {}
    try:
        rows = db.execute("SELECT note FROM memory_review WHERE kind='diary_fix' AND status='applied' ORDER BY id").fetchall()
    except sqlite3.Error:
        return {}
    out = {}
    for (note,) in rows:
        try:
            fix = json.loads(note or "{}")
        except ValueError:
            continue
        if isinstance(fix, dict) and fix.get("day") and isinstance(fix.get("find"), str) and fix["find"]:
            out.setdefault(fix["day"], []).append((fix["find"], str(fix.get("replace") or "")))
    return out


def fix_diary_rows(db, rows):
    """[(day, text, ...)] → 套上更正的同樣形狀（原文不動，只改讀出來的這份）。"""
    fixes = diary_fixes(db)
    if not fixes:
        return rows
    out = []
    for row in rows:
        day, text = row[0], row[1]
        for find, replace in fixes.get(day, ()):
            if isinstance(text, str):
                text = text.replace(find, replace)
        out.append((day, text, *row[2:]))
    return out

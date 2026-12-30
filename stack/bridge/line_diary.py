"""讀日記和週記的地方（從 line_nightly 搬出來）：聊天、醒來、她的工具都用這裡。

只靠標準庫和不碰網路的模組：她的工具（mylog_mcp）跑在引擎的 Python，那裡沒有 httpx。
"""
from __future__ import annotations

import json
import time

import line_recall
import xl_diary

WEEK_SCHEMA = """CREATE TABLE IF NOT EXISTS diary_week (week TEXT PRIMARY KEY, text TEXT NOT NULL, importance TEXT,
    days TEXT, ts INTEGER NOT NULL);"""
MINE, OLD = "mine", "old"  # 她自己寫的（line.sqlite3 的 xl_diary）／以前夜間整理的每日摘要（封存庫 diary 表）
WEEK_CARRY = 900           # 每輪聊天帶最近一份週記最多幾個字（她寫多長都整份存著）
WEEKLY = "on"              # 上週的週記還沒寫時要不要讓她知道（own_writing.due；設定頁 weekly_note 會覆寫）


def diary_rows(db, first, end, hers=None):
    """[(day, MINE|OLD, text)]，first <= day < end，照日期排；同一天她自己寫的在前。所有讀日記的地方都走這裡。
    hers＝line_nightly.own_ledger(ctx)；舊摘要套上日記更正。"""
    rows = [(day, 1, OLD, text) for day, text in line_recall.fix_diary_rows(db, db.execute(
        "SELECT day, text FROM diary WHERE day >= ? AND day < ? ORDER BY day", (first, end)).fetchall())]
    if hers is not None:
        rows += [(day, 0, MINE, text) for day, text in xl_diary.between(hers, first, end) if day < end]
    return [(day, kind, text) for day, _, kind, text in sorted(rows, key=lambda r: r[:2]) if str(text or "").strip()]


# ---- 夥伴這一週 -------------------------------------------------------------------
def last_week(now):
    """上一個完整的 ISO 週：(週 key, 週一日期, 下週一日期)。"""
    day = time.localtime(now)
    monday = time.mktime((day.tm_year, day.tm_mon, day.tm_mday - day.tm_wday, 0, 0, 0, 0, 0, -1))
    start = time.mktime((day.tm_year, day.tm_mon, day.tm_mday - day.tm_wday - 7, 0, 0, 0, 0, 0, -1))
    key = time.strftime("%G-W%V", time.localtime(start + 3600))
    return key, time.strftime("%Y-%m-%d", time.localtime(start)), time.strftime("%Y-%m-%d", time.localtime(monday))


def _clip(text, limit=160):
    return text if len(text) <= limit else text[:limit] + "…"


def changed_between(db, start, end):
    """那段時間記憶裡改掉的說法：[(舊, 新)]。"""
    first, last = (int(time.mktime(time.strptime(d, "%Y-%m-%d"))) for d in (start, end))
    return [(_clip(a), _clip(b)) for a, b in db.execute(
        "SELECT old.content, new.content FROM memory_validity old JOIN memory_validity new "
        "ON new.version = old.superseded_by WHERE old.invalid_at >= ? AND old.invalid_at < ? "
        "AND old.content IS NOT NULL AND new.content IS NOT NULL ORDER BY old.invalid_at LIMIT 10", (first, last)).fetchall()]


def week_note(db, now=None):
    """最新一份「夥伴這一週」：(週 key, 內容)；沒有就 None。只看最近 3 週內寫的。"""
    row = db.execute("SELECT week, text, ts FROM diary_week ORDER BY week DESC LIMIT 1").fetchone()
    if not row or (now or time.time()) - row[2] > 21 * 86400:
        return None
    return row[0], row[1] if len(row[1]) <= WEEK_CARRY else row[1][:WEEK_CARRY] + "…（全文用 look_back 看）"


def weeks_between(db, start_day, end_day):
    """時間詞指到的那段時間裡的週記（有日期重疊的）。"""
    out = []
    for week, text, days in db.execute("SELECT week, text, days FROM diary_week ORDER BY week"):
        try:
            covered = json.loads(days or "[]")
        except ValueError:
            covered = []
        if any(start_day <= d < end_day for d in covered):
            out.append((week, text))
    return out

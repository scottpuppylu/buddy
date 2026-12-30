"""她自己讀過的網頁：下次醒來她知道自己讀過哪篇。

文章和影片只有她自己想上網才看，程式不替她找、不擺標題。資料表沿用 xl_shelf，舊的沒看過的標題列留在表裡、不再讀出來。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path

VISIT_HOURS = 48         # 她自己找來讀的網頁，最近多久的要收進「看過的」


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_shelf (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
               "url TEXT NOT NULL UNIQUE, title TEXT NOT NULL, source TEXT NOT NULL, topic TEXT NOT NULL, read_at REAL)")
    if "extent" not in {r[1] for r in db.execute("PRAGMA table_info(xl_shelf)")}:
        db.execute("ALTER TABLE xl_shelf ADD COLUMN extent TEXT NOT NULL DEFAULT ''")
    db.commit()


def visits(db=None):
    """她讀過的網頁紀錄檔，和 dsh_service.WEBREAD_VISITS 同一個算法（bridge 不能 import dsh_service）。
    沒指定檔案、又是記憶體資料庫（測試）就回 None，不去讀正式的紀錄。"""
    given = os.environ.get("DSH_LINE_WEBREAD_VISITS")
    if given:
        return given
    if db is not None and not (db.execute("PRAGMA database_list").fetchone() or ("", "", ""))[2]:
        return None
    return str(Path(__file__).resolve().parents[2] / "runtime" / "dsh-onebrain" / "webread-visits.jsonl")


def extent(row):
    """一列紀錄 → 她讀到哪裡。舊紀錄沒記長度回空字串。"""
    try:
        chars, shown = int(row["chars"]), int(row["shown"])
    except (KeyError, TypeError, ValueError):
        return ""
    if shown <= 0:
        return "這頁抓不到文字"
    if row.get("cut"):
        return "網頁太大，只讀到前面一部分"
    if shown >= chars:
        return "整頁都讀到"
    part = shown / max(1, chars)
    return "只讀到" + ("大半" if part >= 0.6 else "前面一半左右" if part >= 0.4 else "前面一小部分")


def _title(text):
    """比對標題用：去掉網站尾巴和空白。"""
    text = re.sub(r"\s*[-|–]\s*YouTube\s*$", "", str(text or ""), flags=re.I)
    return re.sub(r"\s+", "", text).casefold()


def settle(db, visits, now=None):
    """她用 webread 讀過的（WEBREAD_LOG）收成看過的，同一個標題只記一次。讀不到紀錄檔就算了。回傳新收了幾筆。"""
    init(db)
    now = time.time() if now is None else float(now)
    try:
        lines = Path(visits).read_text(encoding="utf-8").splitlines()[-300:]
    except (OSError, TypeError):
        return 0
    have = {_title(t) for (t,) in db.execute("SELECT title FROM xl_shelf WHERE read_at IS NOT NULL")}
    n = 0
    with db:
        for line in lines:
            try:
                row = json.loads(line)
                url, at, title = str(row["url"]), float(row["at"]), str(row.get("title") or "").strip()
            except (ValueError, KeyError, TypeError):
                continue
            if not title or now - at > VISIT_HOURS * 3600 or _title(title) in have:
                continue
            if url == "https://www.youtube.com/watch":  # 紀錄檔的網址沒有 ?v=，同一頁要靠標題分
                url = f"{url}#{_title(title)[:80]}"
            db.execute("INSERT INTO xl_shelf (at, url, title, source, topic, read_at, extent) "
                       "VALUES (?, ?, ?, 'visit', '', ?, ?) ON CONFLICT(url) DO UPDATE SET title=excluded.title, "
                       "read_at=excluded.read_at, extent=excluded.extent", (at, url, title[:120], at, extent(row)))
            have.add(_title(title))
            n += 1
    return n


def read_lines(db, now, limit=3):
    """最近看過的（她接著想、接著查的起點）：她的讀書／滑社群筆記和讀過的網頁；標題、日子、她那時寫的，網頁再加讀到哪裡。"""
    try:
        rows = db.execute("SELECT at, title, '', note FROM ownlife_notes WHERE title<>'' ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
    except sqlite3.Error:
        rows = []
    rows += [(*row, "") for row in _pages(db, limit)]
    rows.sort(reverse=True)
    return [_line(at, title, far, now, note) for at, title, far, note in rows[:limit]]


def _pages(db, limit, since=0.0):
    init(db)
    return db.execute("SELECT read_at, title, extent FROM xl_shelf WHERE read_at>=? ORDER BY read_at DESC LIMIT ?",
                      (since, limit)).fetchall()


def _line(at, title, how_far, now, note=""):
    import xl_shared  # noqa: PLC0415
    note = " ".join(str(note or "").split())
    return (f"{xl_shared.when(at, now)}看過〈{str(title)[:30]}〉" + (f"（{how_far}）" if how_far else "")
            + (f"：{note[:100]}{'…' if len(note) > 100 else ''}" if note else ""))


def page_lines(db, now, limit=3):
    """聊天開頭帶的：這兩天讀過的網頁和讀到哪裡（先把紀錄檔收進來，聊天中途讀的也看得到）。"""
    settle(db, visits(db), now)
    return [_line(*row, now) for row in _pages(db, limit, float(now) - VISIT_HOURS * 3600)]

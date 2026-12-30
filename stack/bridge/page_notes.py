"""她讀過的頁、讀不到的頁：搜尋和讀網頁時多一行事實。只寫事實，要不要再讀由她決定。

資料都是現成的：webread-visits.jsonl（她讀過的）、旁邊的 webread-misses.jsonl（讀不到的，這支寫）、
line.sqlite3 的 xl_mind／ownlife_notes（她自己寫的筆記，唯讀）。只用標準函式庫；讀不到資料就當沒有，不擋讀網頁。
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import web_results
import xl_shelf

LOG = logging.getLogger("page_notes")
KEEP_QUERY = ("v", "list")   # 紀錄裡的網址只留這幾個查詢字（webread_mcp.VISIT_KEEP_QUERY 同一套），其他可能是金鑰、追蹤碼
AFTER = 600                  # 讀完這麼久以內寫的筆記，當成讀這頁那陣子寫的
TAIL = 3000                  # 只看最近這麼多列
NOTE = 160                   # 筆記最多帶幾個字


def clean(url):
    parts = urlsplit(str(url or ""))
    keep = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k in KEEP_QUERY])
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, keep, ""))[:300]


def mark(url):
    """整個網址（含查詢字串）的指紋：紀錄裡的網址去掉了查詢字串，靠這個分得出 ?id=1 和 ?id=2。看不回原本的字。"""
    return hashlib.sha256(web_results.key_of(url).encode("utf-8")).hexdigest()[:16]


def misses_file(log):
    return Path(log).with_name("webread-misses.jsonl")


def missed(log, url, reason, now=None):
    """讀不到的頁也記一行（以前只記讀到的，所以同一頁試了四次）。"""
    if not log:
        return
    try:
        row = {"at": time.time() if now is None else now, "url": clean(url), "k": mark(url), "why": str(reason)[:80]}
        with open(misses_file(log), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except (OSError, ValueError) as exc:
        LOG.warning("miss log failed (%s)", type(exc).__name__)


def _rows(path):
    try:
        lines = Path(path).read_text(encoding="utf-8").split("\n")[-TAIL:]
    except (OSError, TypeError, ValueError):
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
            row["at"], row["url"] = float(row["at"]), str(row["url"])
        except (ValueError, KeyError, TypeError):
            continue
        out.append(row)
    return out


def _by_page(rows):
    pages = {}
    for row in rows:
        pages.setdefault(web_results.key_of(row["url"]), []).append(row)
    return pages


def _mine(rows, url):
    """紀錄裡同一個網址的列 → 真的是這一頁的。有指紋照指紋；舊紀錄沒有，網址又帶著別的查詢字就不敢說是同一頁。"""
    given, bare = mark(url), web_results.key_of(url) == web_results.key_of(clean(url))
    return [r for r in rows if (r["k"] == given if r.get("k") else bare)]


class Notes:
    def __init__(self, log, db="", now=None):
        self.now = time.time() if now is None else now
        self.read = _by_page(_rows(log)) if log else {}
        self.miss = _by_page(_rows(misses_file(log))) if log else {}
        self.path = str(db or "")

    def _day(self, at):
        then, today = datetime.fromtimestamp(at), datetime.fromtimestamp(self.now)
        return f"{then.month}/{then.day}" if then.year == today.year else f"{then.year}/{then.month}/{then.day}"

    def _note(self, url, visits):
        """她自己寫的：先找寫明這個網址的，沒有就找讀完那陣子寫的第一件。"""
        if not self.path or not Path(self.path).is_file():
            return ""
        try:
            db = sqlite3.connect(f"file:{Path(self.path).resolve().as_posix()}?mode=ro", uri=True, timeout=2)
        except sqlite3.Error:
            return ""
        try:
            for sql, args in (("SELECT note FROM ownlife_notes WHERE url=? AND note<>'' ORDER BY at DESC LIMIT 1", (url,)),
                              ("SELECT what||'：'||COALESCE(why,'') FROM xl_mind WHERE src='mind_note' AND refs LIKE ? ESCAPE '\\' "
                               "ORDER BY at DESC LIMIT 1", ('%"' + _like(url) + '"%',)),
                              *(("SELECT what||'：'||COALESCE(why,'') FROM xl_mind WHERE src='mind_note' AND at BETWEEN ? AND ? "
                                 "ORDER BY at LIMIT 1", (v["at"], v["at"] + AFTER)) for v in reversed(visits[-5:]))):
                try:
                    row = db.execute(sql, args).fetchone()
                except sqlite3.Error:  # 沒有那張表
                    continue
                if row and row[0]:
                    text = " ".join(str(row[0]).split())
                    return text[:NOTE] + ("…" if len(text) > NOTE else "")
            return ""
        finally:
            db.close()

    def fact(self, url):
        key = web_results.key_of(clean(url))
        visits, misses = _mine(self.read.get(key, []), url), _mine(self.miss.get(key, []), url)
        visits = [v for v in visits if v.get("shown") != 0]  # 一個字都沒讀到的不算讀過
        said = []
        if visits:
            last = visits[-1]
            far = xl_shelf.extent(max(visits, key=lambda r: (r.get("shown") or 0)))
            line = f"這頁你 {self._day(last['at'])} 讀過" + (f"（{far}）" if far else "")
            note = self._note(clean(url), visits)
            said.append(line + (f"，那陣子你記下：「{note}」" if note else ""))
        if misses and (not visits or misses[-1]["at"] > visits[-1]["at"]):
            times = f"，共試過 {len(misses)} 次" if len(misses) > 1 else ""
            said.append(f"這頁 {self._day(misses[-1]['at'])} 讀不到：{misses[-1].get('why') or '原因沒記'}{times}")
        return "；".join(said)


def _like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

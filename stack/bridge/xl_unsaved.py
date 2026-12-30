"""她整理時寫了、程式卻沒存的那幾筆：下一次整理時當成一句事實告訴她（程式只提醒，由她決定）。

程式只查得到「這句原話在不在」，查不到就不寫成他說的；但不默默丟掉，也不替她改。同一筆只提一次，附上他那時真的說了什麼，
她可以補對的原話、改成自己的看法，或算了。
"""
from __future__ import annotations

import re
import time

SHOW = 3        # 一次最多提幾筆；剩的下次再提
WHY = {
    "no_quote": "沒有附原話",
    "not_his_words": "找不到他說過這句：「{quote}」",
    "not_her_words": "找不到我說過這句：「{quote}」",
    "not_said": "這一段裡找不到這句：「{quote}」",
    "only_mine": "裡面的字只有我自己說過，他沒有說過（他那句是「{quote}」）；是他答應我的就要寫清楚是我提的",
    "her_words": "這些字只有我自己回話時說過，他那時還沒聽到",
    "others_words": "同一句我也寫成「別人的話」",
    "hers": "我填的是我的事，卻放在他的事",
}


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_unsaved (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, key TEXT NOT NULL, "
               "kind TEXT NOT NULL, text TEXT NOT NULL, quote TEXT NOT NULL, why TEXT NOT NULL, said TEXT NOT NULL, mine TEXT NOT NULL, "
               "before TEXT NOT NULL, at REAL NOT NULL, shown_at REAL, UNIQUE(owner, key))")


def _key(text):
    return re.sub(r"\W+", "", str(text or "").casefold())[:200]


def add(db, owner, kind, text, quote, why, *, said="", mine="", before="", now=None):
    """留一筆沒存成的。同樣的內容以前提過（或正等著提）就不再留。"""
    key = _key(text)
    if db is None or not key or why not in WHY:
        return False
    init(db)
    with db:
        return db.execute("INSERT OR IGNORE INTO xl_unsaved (owner, key, kind, text, quote, why, said, mine, before, at) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (str(owner), key, str(kind), str(text)[:200], str(quote or "")[:120], why, str(said or "")[:1500],
                           str(mine or "")[:900], str(before or "")[:300], float(time.time() if now is None else now))).rowcount > 0


def waiting(db, owner, limit=SHOW):
    """還沒跟她提過的，舊的在前。"""
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='xl_unsaved'").fetchone():
        return []
    keys = ("id", "kind", "text", "quote", "why", "said", "mine", "before", "at")
    return [dict(zip(keys, r)) for r in db.execute(
        f"SELECT {', '.join(keys)} FROM xl_unsaved WHERE owner=? AND shown_at IS NULL ORDER BY id LIMIT ?", (str(owner), int(limit)))]


def lines(rows):
    """給她看的事實。沒有就空的。"""
    if not rows:
        return ""
    out = ["上次整理時我寫了、但沒存進去的（只說這一次；可以補上他真的說過的原話再寫一次、改寫成我自己的看法，或算了）："]
    for r in rows:
        said = r["said"].replace("\n", " ")
        out.append(f"- {r['kind']}「{r['text']}」：{WHY[r['why']].format(quote=r['quote'])}。他那時說的是：「{said[:200]}{'…' if len(said) > 200 else ''}」")
    return "\n".join(out)


def told(db, rows, now=None):
    """提過了：以後不再提，那幾句原文也清掉。"""
    if rows:
        with db:
            db.executemany("UPDATE xl_unsaved SET shown_at=?, said='', mine='', before='' WHERE id=?",
                           [(float(time.time() if now is None else now), r["id"]) for r in rows])

"""月回顧（month_chapter）：她自己寫、這裡存和帶。

- 寫：她本人。以前每月初用便宜模型代寫，再用程式檢核刪句子；都拿掉了，她寫什麼就存什麼。
- 儲存：每月每次一版（version 遞增），status 是 active／old／rolled_back（rejected 是以前檢核沒過的舊列）。
- 注入（不常駐）：只有這一輪他問到「上個月／那陣子／前陣子／○月的時候」這類過去某段時間，才在 life_block
  週記後面放那個月（或最近幾個月）的回顧。觸發詞在 line_memcheck.WORDS（month_*），可以在設定頁改。

"""
from __future__ import annotations

import json
import logging
import re
import time

import line_diary
import line_memcheck

LOG = logging.getLogger("line_month")

# name: (設定頁標題, 預設)；存成 inner_settings 的 k_sw_<name>
SWITCHES = {
    "month_chapter": ("月度章節：她每個月初可以寫上個月的回顧（還沒寫會讓她知道），你問到過去某段時間才帶", True),
}
_on = {name: default for name, (_, default) in SWITCHES.items()}

SCHEMA = """
CREATE TABLE IF NOT EXISTS month_chapter (
    id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT NOT NULL, version INTEGER NOT NULL, ts INTEGER NOT NULL,
    status TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', ranges TEXT NOT NULL DEFAULT '[]',
    check_result TEXT NOT NULL DEFAULT '{}', sentences INTEGER NOT NULL DEFAULT 0, dropped INTEGER NOT NULL DEFAULT 0,
    UNIQUE(month, version));
CREATE TABLE IF NOT EXISTS month_chapter_off (month TEXT PRIMARY KEY, ts INTEGER NOT NULL);
"""
STATUS_LABELS = {"active": "使用中", "old": "舊版", "rolled_back": "已退回", "rejected": "檢核沒過"}
INJECT_HEADER = ("【以前的月度回顧：你自己寫的；他問到那段時間才自然參考，不要逐條唸】\n")
MY_DIARY = "【我寫的日記】"


def _norm(text):
    return (text or "").replace("臺", "台").replace("　", " ")


def on(name):
    return _on.get(name, SWITCHES[name][1])


# ---- 設定（inner_settings） -----------------------------------------------------------
def apply(db, sender):
    """從 inner_settings 讀回開關（line_style.apply_guards 每輪會叫）。沒設定過就用預設。"""
    import line_inner
    for name, (_, default) in SWITCHES.items():
        value = line_inner.setting(db, sender, f"k_sw_{name}", "on" if default else "off")
        _on[name] = value == "on"


def set_option(db, sender, name, value):
    import line_inner
    if name.startswith("sw_") and name[3:] in SWITCHES:
        key = name[3:]
        flag = value in (True, "true", "on", 1, "1")
        _on[key] = flag
        line_inner.set_setting(db, sender, f"k_sw_{key}", "on" if flag else "off")
        return f"{SWITCHES[key][0].split('：')[0]}{'打開' if flag else '關掉'}了。"
    return "不認得這個設定。"


def ensure(db):
    db.executescript(SCHEMA)


def _has_table(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='month_chapter'").fetchone())


# ---- 月份 ---------------------------------------------------------------------------
def month_key(year, month):
    while month < 1:
        year, month = year - 1, month + 12
    while month > 12:
        year, month = year + 1, month - 12
    return f"{year:04d}-{month:02d}"


def previous_month(now):
    year, month = time.localtime(now)[:2]
    return month_key(year, month - 1)


def _bounds(month):
    """一個月（'2026-10'）的第一天和下個月的第一天：日記 day 欄的範圍。"""
    year, mon = int(month[:4]), int(month[5:7])
    return f"{month}-01", month_key(year, mon + 1) + "-01"


def sources(db, month, hers=None):
    """那個月的日記 {day: text} 和有日期重疊的週記 {week: (text, days)}。hers＝她自己寫日記的庫（line_nightly.own_ledger）。"""
    start, end = _bounds(month)
    diaries = {}
    for day, who, text in line_diary.diary_rows(db, start, end, hers):
        text = MY_DIARY + text if who == line_diary.MINE else text
        diaries[day] = f"{diaries[day]}\n{text}" if day in diaries else text
    weeks = {}
    for week, text, days in db.execute("SELECT week, text, days FROM diary_week ORDER BY week"):
        try:
            covered = [d for d in json.loads(days or "[]") if isinstance(d, str)]
        except ValueError:
            covered = []
        if any(start <= d < end for d in covered):
            weeks[week] = (text, covered)
    try:  # 她自己做過、說過的事（line_selfmem 留在這份 DB 的副本）接在當天日記後面，沒日記的那天也算
        import line_selfmem  # noqa: PLC0415
        for day, lines in line_selfmem.facts_by_day(db, start, end).items():
            mine = "\n".join(lines)
            diaries[day] = f"{diaries[day]}\n{mine}" if diaries.get(day) else mine
        diaries = dict(sorted(diaries.items()))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("month selfmem skipped (%s)", type(exc).__name__)
    return diaries, weeks


def is_off(db, month):
    return bool(db.execute("SELECT 1 FROM month_chapter_off WHERE month=?", (month,)).fetchone())


# ---- 儲存、退回 ------------------------------------------------------------------------
def save(db, month, status, text, ranges, result, now):
    with db:
        version = (db.execute("SELECT MAX(version) FROM month_chapter WHERE month=?", (month,)).fetchone()[0] or 0) + 1
        if status == "active":
            db.execute("UPDATE month_chapter SET status='old' WHERE month=? AND status='active'", (month,))
        db.execute("INSERT INTO month_chapter (month, version, ts, status, text, ranges, check_result, sentences, dropped) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (month, version, int(now), status, text, json.dumps(ranges, ensure_ascii=False),
                    json.dumps({k: result.get(k) for k in ("sentences", "dropped", "reasons", "reject", "trimmed")},
                               ensure_ascii=False),
                    int(result.get("sentences") or 0), int(result.get("dropped") or 0)))
    return version


def active(db, month):
    row = db.execute("SELECT version, text FROM month_chapter WHERE month=? AND status='active' "
                     "ORDER BY version DESC LIMIT 1", (month,)).fetchone()
    return {"version": row[0], "text": row[1]} if row else None


def rollback(db, month):
    """退回上一版：使用中的那版標 rolled_back，前一個寫成的舊版改回使用中（沒有舊版就這個月先不用章節）。"""
    if not month or not _has_table(db):
        return "找不到這個月的章節。"
    current = db.execute("SELECT id, version FROM month_chapter WHERE month=? AND status='active' "
                         "ORDER BY version DESC LIMIT 1", (month,)).fetchone()
    if not current:
        return "這個月沒有使用中的章節。"
    previous = db.execute("SELECT id, version FROM month_chapter WHERE month=? AND status='old' AND version<? "
                          "ORDER BY version DESC LIMIT 1", (month, current[1])).fetchone()
    with db:
        db.execute("UPDATE month_chapter SET status='rolled_back' WHERE id=?", (current[0],))
        if previous:
            db.execute("UPDATE month_chapter SET status='active' WHERE id=?", (previous[0],))
    if previous:
        return f"{month} 的章節退回第 {previous[1]} 版了。"
    return f"{month} 沒有更早的版本，這個月先不帶章節。"


def set_off(db, month, off=True, now=None):
    if not month or not _has_table(db):
        return "找不到這個月的章節。"
    with db:
        if off:
            db.execute("INSERT OR REPLACE INTO month_chapter_off VALUES (?, ?)", (month, int(now or time.time())))
        else:
            db.execute("DELETE FROM month_chapter_off WHERE month=?", (month,))
    return f"{month} 的章節{'不再使用' if off else '恢復使用'}了。"


def request_redo(db, month):
    """他想要她重寫這個月：下次整理日記的醒來她會知道（own_writing.due），寫不寫她決定；舊的那版留著。"""
    if not month or not re.fullmatch(r"\d{4}-\d{2}", month) or not _has_table(db):
        return "找不到這個月的章節。"
    with db:
        db.execute("INSERT OR REPLACE INTO meta VALUES (?, '1')", (f"month_redo:{month}",))
    return f"會跟她說你想要她重寫 {month}；她寫好之前先用現在這版。"


def redo_months(db):
    """他按了「重寫」、她還沒重寫的月份。"""
    return sorted(key[len("month_redo:"):] for (key,) in db.execute("SELECT key FROM meta WHERE key LIKE 'month_redo:%'"))


def redo_done(db, month):
    with db:
        db.execute("DELETE FROM meta WHERE key=?", (f"month_redo:{month}",))


# ---- 他刪掉的記憶 -------------------------------------------------------------------
# memory_validity.reason：前三個是他在設定頁刪、叫她忘掉，再來是他打 /memory 刪除，最後是他用講的、她動手收（她自己整理收的也寫這個，另外扣掉）
DELETED = ("deleted:panel", "deleted:forget", "deleted:user", "archived:asked", "archived:her")


def deleted(db, ids=None, after=0):
    """他刪掉（或他說別記了、她收掉）的記憶：[{id, ts, who, before, left}]，舊到新。她寫過的回顧可能還留著它，由她自己看要不要重寫。
    還原的不算；原文到期清掉（line_nightly.purge_trash）的就沒有了。ids＝只要這幾筆；after＝只要編號比它大的。"""
    where, args = ("id>?", [int(after)]) if ids is None else (f"id IN ({','.join('?' * len(ids))})", list(ids))
    try:
        rows = db.execute(f"SELECT id, ts, op, memory_id, before, after, source FROM memory_events WHERE undone=0 AND before IS NOT NULL "
                          f"AND {where} AND (op='update' AND source='asked' OR op='delete' AND (SELECT reason FROM memory_validity v "
                          f"WHERE v.memory_id=memory_events.memory_id ORDER BY version DESC LIMIT 1) IN ({','.join('?' * len(DELETED))})) "
                          "ORDER BY id", [*args, *DELETED]).fetchall()
        tidied = set()
        if any(r[6] == "her" for r in rows) and db.execute("SELECT 1 FROM sqlite_master WHERE name='k_runs'").fetchone():
            tidied = {r[0] for r in db.execute("SELECT merged_id FROM k_runs WHERE reverted_at IS NULL")}  # 她整理時自己收的，不是他要忘的
    except Exception as exc:  # noqa: BLE001 - 讀不到就不提，不擋她醒來
        LOG.warning("deleted memories unreadable (%s)", type(exc).__name__)
        return []
    return [{"id": r[0], "ts": r[1], "who": "我" if r[6] == "her" else "他", "before": r[4], "left": r[5] if r[2] != "delete" else ""}
            for r in rows if r[3] not in tidied]


def deleted_line(row):
    left = f"，只留下「{row['left']}」" if row["left"] else ""
    return f"{time.strftime('%m/%d %H:%M', time.localtime(row['ts']))} {row['who']}刪掉的記憶：「{_one_line(row['before'])}」{left}"


def _one_line(text, chars=300):
    text = " ".join(str(text or "").split())
    return text if len(text) <= chars else text[:chars] + "…"


def older_than(db, ts):
    """那個時間之前寫好、現在還在用的月回顧：{月份: 內容}。"""
    return dict(db.execute("SELECT month, text FROM month_chapter WHERE status='active' AND ts<=? AND month NOT IN "
                           "(SELECT month FROM month_chapter_off) ORDER BY month DESC", (int(ts),)).fetchall())


# ---- 注入（只有問到過去某段時間才放） ---------------------------------------------------------
CN_MONTH = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11,
            "十二": 12}


def _month_pattern():
    suffix = "|".join(re.escape(w) for w in sorted(line_memcheck.words("month_suffix"), key=len, reverse=True))
    if not suffix:
        return None
    return re.compile(r"(?:(\d{4})\s*年\s*|(去年|今年))?(?<![\d十一二三四五六七八九])"
                      r"(1[0-2]|0?[1-9]|十[一二]?|[一二三四五六七八九])\s*月(?:" + suffix + ")")


def triggered(query, now):
    """這句有沒有問到過去某段時間：回傳 (明確的月份清單, 有沒有模糊的「那陣子」)。"""
    if not isinstance(query, str) or not query.strip():
        return [], False
    text = _norm(query)
    year, cur = time.localtime(now)[:2]
    months = []
    for word in line_memcheck.words("month_last"):
        start = text.find(word)
        while start >= 0:
            back = 1
            while start - back >= 0 and text[start - back] == "上":
                back += 1  # 「上上個月」：前面每多一個「上」就再往前一個月
            months.append(month_key(year, cur - back))
            start = text.find(word, start + len(word))
    pattern = _month_pattern()
    for match in pattern.finditer(text) if pattern else ():
        raw = match.group(3)
        mon = int(raw) if raw.isdigit() else CN_MONTH.get(raw)
        if not mon:
            continue
        if match.group(1):
            y = int(match.group(1))
        elif match.group(2) == "去年":
            y = year - 1
        elif match.group(2) == "今年":
            y = year
        else:
            y = year if mon < cur else year - 1 if mon > cur else year
        key = month_key(y, mon)
        if key < month_key(year, cur):  # 這個月還沒有章節
            months.append(key)
    vague = any(w in text for w in line_memcheck.words("month_vague"))
    return list(dict.fromkeys(months)), vague


def inject(db, query, now=None):
    """這一輪要放的章節（已經加上標題）；沒觸發、沒章節、開關關掉都回空字串。"""
    if not on("month_chapter") or not query:
        return ""
    now = now or time.time()
    months, vague = triggered(query, now)
    if not months and not vague:
        return ""
    if not _has_table(db):
        return ""
    limit = line_memcheck.number("month_inject")
    off = {m for (m,) in db.execute("SELECT month FROM month_chapter_off")}
    rows = []
    for month in months:
        row = active(db, month)
        if row and month not in off:
            rows.append((month, row["text"]))
    if not months and vague:
        for month, text in db.execute("SELECT month, text FROM month_chapter WHERE status='active' "
                                      "ORDER BY month DESC, version DESC"):
            if month not in off and all(month != m for m, _ in rows):
                rows.append((month, text))
            if len(rows) >= limit:
                break
    rows = rows[:limit]
    if not rows:
        return ""
    rows.sort()
    chars = int(line_memcheck.number("month_chars"))  # 她寫多長都整份存著，聊天裡只先帶這麼多
    rows = [(m, t if len(t) <= chars else t[:chars] + "…（全文用 look_back 看）") for m, t in rows]
    return INJECT_HEADER + "\n\n".join(f"{int(m[:4])} 年 {int(m[5:])} 月\n{t}" for m, t in rows)


# ---- 設定頁 -------------------------------------------------------------------------------
def panel_state(db, sender, context=None):
    apply(db, sender)
    out = {"switches": [[k, label, _on[k]] for k, (label, _d) in SWITCHES.items()], "chapters": []}
    facts_db = getattr(context, "db", None)
    if facts_db is None or not getattr(context, "_month_enabled", False):
        return out
    try:
        if not _has_table(facts_db):
            return out
        off = {m for (m,) in facts_db.execute("SELECT month FROM month_chapter_off")}
        months = [m for (m,) in facts_db.execute("SELECT DISTINCT month FROM month_chapter ORDER BY month DESC LIMIT 6")]
        for month in months:
            rows = facts_db.execute("SELECT version, ts, status, text, sentences, dropped, check_result "
                                    "FROM month_chapter WHERE month=? ORDER BY version DESC", (month,)).fetchall()
            shown = next((r for r in rows if r[2] == "active"), rows[0])
            try:
                result = json.loads(shown[6] or "{}")
            except ValueError:
                result = {}
            out["chapters"].append({
                "month": month, "version": shown[0], "at": time.strftime("%m/%d %H:%M", time.localtime(shown[1])),
                "status": shown[2], "status_label": STATUS_LABELS.get(shown[2], shown[2]), "text": shown[3] or "",
                "sentences": shown[4], "dropped": shown[5], "reject": result.get("reject"),
                "reasons": [f"{r.get('why')}：{r.get('sentence')}" for r in (result.get("reasons") or [])][:20],
                "versions": len(rows), "rejected": sum(r[2] == "rejected" for r in rows),
                "has_prev": shown[2] == "active" and any(r[2] == "old" and r[0] < shown[0] for r in rows),
                "off": month in off})
    except Exception:  # noqa: BLE001 - 設定頁不能因為讀不到就整頁壞掉
        LOG.warning("month chapter panel state unavailable")
    return out


def panel_act(db, sender, context, name, value):
    """k_<name>：sw_month_chapter；month_rollback／month_off／month_on／month_redo（value＝月份 YYYY-MM）。"""
    if name.startswith("sw_"):
        return set_option(db, sender, name, value)
    facts_db = getattr(context, "db", None)
    if facts_db is None or not getattr(context, "_month_enabled", False):
        return "記憶系統沒有連上。"
    month = str(value or "").strip()
    if name == "month_rollback":
        return rollback(facts_db, month)
    if name == "month_off":
        return set_off(facts_db, month, True)
    if name == "month_on":
        return set_off(facts_db, month, False)
    if name == "month_redo":
        return request_redo(facts_db, month)
    return "不認得這個設定。"

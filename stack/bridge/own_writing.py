"""她自己寫的回顧：週記、月回顧、睡前回想。

以前是每晚用便宜模型代寫。現在程式只做兩件事：讓她知道「這週還沒寫」（due_lines，放進她平常整理日記的那次醒來），
和給她工具 look_back 看那段時間留下的紀錄、把她寫的存起來。寫不寫、寫多長、怎麼寫都是她；沒寫就是沒寫，沒有別的模型補。
寫的是同一批表（封存庫的 diary_week、month_chapter，主庫的 xl_links），讀的地方都不用改。寫入只有 save 一個入口。

每一份記三種結局之一（xl_idle_state 的 own_writing，不另開表）：did＝寫了、chose_not＝她知道還沒寫、這次沒寫、
error＝程式出錯（why 寫原因）。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time

import line_diary
import line_month
import line_selfmem
import xl_idle
import xl_links

LOG = logging.getLogger("line.own_writing")

STATE = "own_writing"
KEEP = 40              # 記最近幾份的結局
PIECE = 1500           # 材料一筆最多帶幾字
MATERIAL = 24000       # 一頁材料最多幾字：一次給太多會把她這輪的脈絡塞滿；後面的帶 page 再看
REMIND_S = 26 * 3600    # 還沒寫的平常跟著整理日記那次說；她那天早睡、沒有那次，隔天第一次醒來說
GONE_SEEN, GONE_SHOWN = "month_gone_seen", 8  # 他刪掉的記憶她看到哪一筆了；一次最多列幾筆，剩下的下次再列
KINDS = {"week": "週記", "month": "月回顧", "links": "睡前回想"}


def _key(kind, now):
    """現在該寫哪一份：上週、上個月、今晚。"""
    if kind == "week":
        return line_diary.last_week(now)[0]
    if kind == "month":
        return line_month.previous_month(now)
    return time.strftime("%Y-%m-%d", time.localtime(now))


def _week_span(key):
    monday = time.mktime(time.strptime(f"{key}-1", "%G-W%V-%u"))
    return time.strftime("%Y-%m-%d", time.localtime(monday)), time.strftime("%Y-%m-%d", time.localtime(monday + 7 * 86400 + 3600))


def _valid(kind, which, now):
    """她指定的那一份：週＝2026-W51、月＝2026-11；看不懂或還沒過完就 None。"""
    try:
        time.strptime(f"{which}-1", "%G-W%V-%u") if kind == "week" else time.strptime(which, "%Y-%m")
    except ValueError:
        return None
    return which if which <= _key(kind, now) else None


def written(db, archive, owner, kind, key):
    """那一份她寫過的內容；沒寫就空字串。"""
    if kind == "week":
        row = archive.execute("SELECT text FROM diary_week WHERE week=?", (key,)).fetchone()
        return row[0] if row else ""
    if kind == "month":
        row = line_month.active(archive, key)
        return row["text"] if row else ""
    start = time.mktime(time.strptime(key, "%Y-%m-%d"))
    return "\n".join(r["why"] for r in reversed(xl_links.recent(db, owner, 50)) if start <= float(r["at"]) < start + 86400)


# ---- 事實：哪些還沒寫 ----------------------------------------------------------------------
def due(db, archive, owner, now=None):
    """[(kind, key)]：那段時間有留下東西、她還沒寫的。設定頁關掉的那種不提。"""
    now = float(now or time.time())
    archive.executescript(line_diary.WEEK_SCHEMA)
    line_month.ensure(archive)
    out = []
    if line_diary.WEEKLY == "on" and not written(db, archive, owner, "week", key := _key("week", now)):
        start, end = _week_span(key)
        if line_diary.diary_rows(archive, start, end, db) or line_selfmem.facts_by_day(archive, start, end):
            out.append(("week", key))
    if line_month.on("month_chapter"):
        month = _key("month", now)
        redo = line_month.redo_months(archive)
        if (not written(db, archive, owner, "month", month) and not line_month.is_off(archive, month)
                and any(line_month.sources(archive, month, db))):
            redo = [month, *redo]
        out += [("month", key) for key in dict.fromkeys(redo)]
        gone = [r["id"] for r in line_month.deleted(archive, after=int(xl_idle.state_get(db, GONE_SEEN) or 0))
                if line_month.older_than(archive, r["ts"])][:GONE_SHOWN]
        if gone:
            out.append(("gone", ",".join(map(str, gone))))
    if not written(db, archive, owner, "links", _key("links", now)):
        out.append(("links", _key("links", now)))
    return out


def due_lines(archive, items):
    """放進醒來事實的話：只說還沒寫，寫不寫她決定。"""
    out = []
    for kind, key in items:
        if kind == "week":
            start, end = _week_span(key)
            out.append(f"上週（{start[5:].replace('-', '/')} 起那一週，{key}）的週記我還沒寫")
        elif kind == "month":
            asked = key in line_month.redo_months(archive)
            out.append(f"他在設定頁按了「重寫」，想要我把 {key} 的月回顧重寫一次" if asked else f"{key} 的月回顧我還沒寫")
        elif kind == "gone":
            out += _gone_lines(archive, key)
        else:
            out.append("今天的睡前回想還沒做：把最近幾天的事連起來想一想，哪件是因為哪件、哪件讓我想起哪件；"
                       "存在 look_back 的 links，以後聊到一件就會想起另一件（只寫在日記裡的，聊天時不會自己浮上來）。")
    return out and [*out, "想寫就用 look_back 看那段時間的紀錄，看完自己寫、用同一個工具存；不想寫就不寫"]


def _same_words(a, b):
    """a 裡有哪幾段字（兩個字以上，盡量長）在 b 也有。只比字，是不是同一件事由她看。"""
    out = []
    for part in re.findall(r"\w+", a):
        at = 0
        while at < len(part) - 1:
            end = at + 1
            while end < len(part) and part[at:end + 1] in b:
                end += 1
            if end - at > 1:
                out.append(part[at:end])
                at = end
            else:
                at += 1
    return out


def _gone_lines(archive, key):
    """他刪掉的記憶，和刪掉之前就寫好的月回顧。哪一份寫到那件事由她看；程式只說哪幾個字一樣。"""
    rows, months = line_month.deleted(archive, ids=[int(i) for i in key.split(",")]), {}
    if not rows:
        return []
    out = [line_month.deleted_line(row) for row in rows]
    for row in rows:
        for month, text in line_month.older_than(archive, row["ts"]).items():
            months.setdefault(month, []).extend(_same_words(row["before"], text))
    said = "、".join(month + (f"（裡面有{''.join(f'「{w}」' for w in sorted(dict.fromkeys(words), key=len, reverse=True)[:6])}這幾個字）"
                             if words else "") for month, words in sorted(months.items()))
    return [*out, f"這之前我寫好的月回顧：{said}。哪一份還寫著他刪掉的事，就用 look_back 把那個月重寫一次、不要再寫到它；都沒寫到就不用動"]


# ---- 三種結局 ------------------------------------------------------------------------------
def _ends(db):
    try:
        data = json.loads(xl_idle.state_get(db, STATE) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _mark(db, kind, key, end, why="", now=None):
    data = _ends(db)
    row = {"end": end, "at": float(now or time.time())}
    if why:
        row["why"] = why
    data.pop(f"{kind}:{key}", None)
    data[f"{kind}:{key}"] = row
    xl_idle.state_set(db, STATE, json.dumps(dict(list(data.items())[-KEEP:]), ensure_ascii=False))


def ends(db):
    """[{kind, key, end, at, why}]，舊到新。"""
    return [dict(zip(("kind", "key"), name.split(":", 1)), **row) for name, row in _ends(db).items()]


def remind(db, diary, now=None):
    """這次醒來要不要說哪些還沒寫：一天大約一次。"""
    now = float(now or time.time())
    last = float(xl_idle.state_get(db, "own_writing_shown") or 0)
    return diary or now - last > REMIND_S


def settle_diary(db, day, result, since):
    """整理日記的那次醒來結束：她這次寫了＝did、醒著沒寫＝chose_not、沒醒成＝error。"""
    import xl_diary  # noqa: PLC0415
    ok = bool(result.get("ok"))
    end = "did" if xl_diary.wrote_since(db, since) else "chose_not" if ok else "error"
    _mark(db, "diary", day, end, "" if end != "error" else f"那次醒來沒成（{result.get('error') or '沒寫原因'}）")
    return end


def settle(db, shown, result, since):
    """那次醒來結束：shown＝醒來事實裡列出來的 due()，since＝那次醒來開始的時間。她這次寫了或存失敗的已經記好；其他的補記。"""
    out = {}
    if shown and result.get("ok"):
        xl_idle.state_set(db, "own_writing_shown", since)
    for kind, key in shown:
        name = f"{kind}:{key}"
        if kind == "gone":  # 她看過這幾筆了：重寫了哪個月，或她看了覺得不用
            ok = bool(result.get("ok"))
            if ok:
                xl_idle.state_set(db, GONE_SEEN, max(map(int, key.split(","))))
            wrote = any(n.startswith("month:") and r["end"] == "did" and float(r["at"]) >= float(since) for n, r in _ends(db).items())
            _mark(db, kind, key, "did" if wrote else "chose_not" if ok else "error",
                  "" if wrote or ok else f"那次醒來沒成（{result.get('error') or '沒寫原因'}）")
            out[name] = _ends(db)[name]["end"]
            continue
        row = _ends(db).get(name) or {}
        if float(row.get("at") or 0) < float(since):
            ok = bool(result.get("ok"))
            _mark(db, kind, key, "chose_not" if ok else "error", "" if ok else f"那次醒來沒成（{result.get('error') or '沒寫原因'}）")
            row = _ends(db)[name]
        out[name] = row["end"]
    return out


# ---- 工具 look_back ------------------------------------------------------------------------
def _material(db, archive, owner, kind, key, now):
    """那段時間留下的紀錄：[一筆文字]，舊到新。"""
    if kind == "links":
        return [f"{ref}　{text}" for ref, text in xl_links.gather(db, owner, archive_db=archive, now=now)]
    if kind == "week":
        start, end = _week_span(key)
        out = [f"{day}{'' if who == line_diary.MINE else '（以前夜間整理的摘要）'}　{text}"
               for day, who, text in line_diary.diary_rows(archive, start, end, db)]
        out += [f"{day}　{line}" for day, lines in line_selfmem.facts_by_day(archive, start, end).items() for line in lines]
        changed = line_diary.changed_between(archive, start, end)
        return sorted(out, key=lambda t: t[:10]) + [f"這週改掉的記憶：{a} → {b}" for a, b in changed]
    diaries, weeks = line_month.sources(archive, key, db)
    return [f"週記 {week}　{text}" for week, (text, _days) in weeks.items()] + [f"{day}　{text}" for day, text in diaries.items()]


def _pages(items):
    pages, used = [[]], 0
    for item in items:
        item = item if len(item) <= PIECE else item[:PIECE] + "…（這筆太長，剩下的用 my_log 查）"
        if used + len(item) > MATERIAL and pages[-1]:
            pages.append([])
            used = 0
        pages[-1].append(item)
        used += len(item)
    return pages


def look_back(db, archive, owner, args, now=None, session="idle"):
    """kind＝week／month／links；which＝哪一份（預設最近過完的那份）；text 有寫就存，沒寫就給那段時間的紀錄。回 (文字, 是不是錯誤)。"""
    now = float(now or time.time())
    kind = str(args.get("kind") or "week").strip()
    if kind not in KINDS:
        return f"kind 是 {'、'.join(KINDS)} 其中一個。", True
    which = str(args.get("which") or "").strip()
    key = _key(kind, now) if kind == "links" or not which else _valid(kind, which, now)
    if key is None:
        return f"看不懂是哪一份：週寫成 {_key('week', now)}，月寫成 {_key('month', now)}（要是已經過完的）。", True
    archive.executescript(line_diary.WEEK_SCHEMA)
    line_month.ensure(archive)
    text = str(args.get("text") or "").strip()
    if text:
        try:
            save(db, archive, owner, kind, key, text, now, session)
        except sqlite3.Error as exc:
            LOG.warning("own writing not saved (%s: %s)", kind, type(exc).__name__)
            _mark(db, kind, key, "error", f"存的時候出錯（{type(exc).__name__}）", now)
            return "沒存成，程式出錯了，剛寫的還沒留下來；等一下再試一次。", True
        return f"{KINDS[kind]}（{key}）存好了。", False
    pages = _pages(_material(db, archive, owner, kind, key, now))
    try:
        page = min(max(1, int(args.get("page") or 1)), len(pages))
    except (TypeError, ValueError):
        page = 1
    if not pages[0]:
        return f"{key} 那段時間沒有留下紀錄。", False
    old = written(db, archive, owner, kind, key)
    again = {"week": "再存會整份換掉", "month": "再存會換成新的，舊的那版留著", "links": "再存會加在後面"}[kind]
    out = [f"{KINDS[kind]} {key}：" + (f"已經寫過（{again}）：\n{old}" if old else "還沒寫。"),
           f"\n那段時間留下的紀錄（第 {page}／{len(pages)} 頁；沒記到的事這裡看不到）："]
    out += pages[page - 1]
    dropped = line_month.deleted(archive)[-GONE_SHOWN:] if kind != "links" else []
    if dropped:
        out += ["\n最近刪掉的記憶（他不要留著的事，上面的紀錄裡可能還看得到）：", *(line_month.deleted_line(row) for row in dropped)]
    if page < len(pages):
        out.append(f"\n後面還有，看下一頁帶 page={page + 1}。")
    out.append("\n想寫的話，再叫一次同一個工具、把寫好的放在 text。" + (
        "寫哪些事之間有關係時帶上編號（例：mind:12），之後查得回去。" if kind == "links" else ""))
    return "\n".join(out), False


def save(db, archive, owner, kind, key, text, now=None, session="idle"):
    """她寫的回顧唯一的寫入口。內容照她寫的存，不截、不檢查。"""
    now = float(now or time.time())
    if kind == "week":
        start, end = _week_span(key)
        days = sorted({d for d, _w, _t in line_diary.diary_rows(archive, start, end, db)}
                      | set(line_selfmem.facts_by_day(archive, start, end))) or [start]
        with archive:
            archive.execute("INSERT OR REPLACE INTO diary_week VALUES (?, ?, ?, ?, ?)",
                            (key, text, "中", json.dumps(days), int(now)))
    elif kind == "month":
        line_month.save(archive, key, "active", text, [], {}, now)
        line_month.redo_done(archive, key)
    else:
        known = {ref for ref, _text in xl_links.gather(db, owner, archive_db=archive, now=now)}
        xl_links.save(db, owner, xl_links.parse(text, known), now=now, session=session)
    _mark(db, kind, key, "did", now=now)

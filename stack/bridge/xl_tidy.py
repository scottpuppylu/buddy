"""她自己整理記憶。這裡不叫模型。

誰做什麼：程式夜裡只算哪兩條很像（line_consolidate.candidates 原本就在算的），醒來時把幾對並排、外加幾條太長的放到她眼前；是同一件、後來變了、
還是兩件事，哪條重要、哪條收起來、他那一頁怎麼寫，都由她用工具 tidy 決定。她沒動就放著，不代做也不催。
存什麼：封存庫 tidy_pairs（只有編號、摘要碼、給她看過幾次）、tidy_log（哪天做了什麼、哪幾條）、tidy_core（她寫的那一頁，每版都留）。
合併和換新走記憶原本的寫入口：收起來的那條是封存，原文、出處、失效時間都在，k_runs 記一列，undo 用同一個編號放回去。
做法的來處：閒著時整理是 Letta sleep-time agent 的觀念，新的取代舊的、舊的留著是 Graphiti 的做法（都是 Apache-2.0，只取觀念，沒抄程式）。
設定頁：ob_tidy（預設開）。關＝矛盾掃描、合併、重要度照舊由夜間程式代做，他那一頁照舊由程式排。
"""
from __future__ import annotations

import json
import re
import logging
import sqlite3
import time

import line_consolidate
import line_facts
import line_kmerge

LOG = logging.getLogger("xl_tidy")

DAY = 86400.0
AGAIN_DAYS = 3        # 同一對隔幾天才再放一次；多久沒整理、那一頁還沒寫，也照這個天數才提
PASSES = 3            # 放過幾次都沒動就排到最後面
CLIP = 160            # 列出來時一條最多幾字
PAIR_CLIP = 700       # 醒來並排給她看的：要寫併起來的那一句，得看得到全文
LONGS = 4             # 醒來一次外加幾條太長的
LOOK_PAIRS = 10       # 她自己翻的時候一次列幾對
CORE_MAX = 2000       # 她寫的那一頁最多幾字：每段新對話都會帶，太長擠掉別的
KINDS = {"same": "her_same", "newer": "her_newer", "away": "her_away"}  # k_runs 的 kind
line_kmerge.REASONS.update({"her_same": "dup", "her_newer": "updated", "her_away": "archived:her"})
MERGED = ("dup_merge", "near_merge", "her_same")  # 內容併進另一條的
UNDER = (*MERGED, "her_newer")                     # 他刪掉留著的那條，這些也要一起刪（換新的和同一條改字一樣，舊版跟著走）

DDL = """
CREATE TABLE IF NOT EXISTS tidy_pairs (old_id TEXT NOT NULL, new_id TEXT NOT NULL, digest TEXT NOT NULL, origin TEXT NOT NULL,
    cos REAL, unlike INTEGER NOT NULL DEFAULT 0, first_at REAL NOT NULL, shown_at REAL NOT NULL DEFAULT 0,
    shown INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'open', PRIMARY KEY (old_id, new_id));
CREATE TABLE IF NOT EXISTS tidy_long (id TEXT PRIMARY KEY, digest TEXT NOT NULL, shown_at REAL NOT NULL DEFAULT 0,
    shown INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'open', before INTEGER);
CREATE TABLE IF NOT EXISTS tidy_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, what TEXT NOT NULL,
    ids TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS tidy_core (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, text TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1);
"""


def ensure(arch):
    arch.executescript(DDL)
    line_kmerge.ensure(arch)


def on(db, owner):
    import xl_shared  # noqa: PLC0415
    return bool(owner) and xl_shared.option(db, owner, "ob_tidy") == "on"


def hers_tonight():
    """今晚的整理歸她嗎（夜間流程問的）。不知道主人是誰、讀不到設定：照舊由程式做。"""
    import line_memory  # noqa: PLC0415 - 引擎那邊（xl_host）沒有 httpx，只有這裡和寫入時才要
    ledger = line_memory.SELF_LEDGER
    if ledger is None:
        return False
    try:
        import schedule_host  # noqa: PLC0415
        return on(ledger, schedule_host.owner(ledger))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("tidy setting unreadable (%s)", type(exc).__name__)
        return False


# ---------- 夜裡：算哪兩條很像 ----------
async def nightly(ctx, memories, now):
    """夜裡：先補齊向量、找出很像的，再記下來。vectors＝這次有沒有用到語意（False＝只有體檢那些）。"""
    close = await line_consolidate.close_pairs(ctx, memories)
    return {**refresh(ctx, memories, now, close), "vectors": close is not None}


def refresh(ctx, memories, now, close=None):
    """把很像的兩兩一對記下來，只有編號和摘要碼。她說過是兩件事的，兩條內容都沒變就不再列。
    close＝line_consolidate.close_pairs 找到的；None＝這次語意沒算成，以前靠語意找到的先留著。"""
    arch = ctx.db
    ensure(arch)
    line_consolidate.ensure(arch)
    pairs, skipped = line_consolidate.candidates(ctx, memories, extra=_identical(arch), close=close)
    judged = line_consolidate._judged(arch)  # noqa: SLF001 - 便宜模型以前判過無關的、她自己流水帳的排後面，不排除
    hers = {str(m["id"]) for m in memories or [] if m.get("id") and line_consolidate._is_self(m)}  # noqa: SLF001
    seen, new = set(), 0
    with arch:
        for origin, old, newer, old_text, new_text, cos in pairs:
            mine = old in hers and newer in hers
            if mine and _other_times(old_text, new_text):
                skipped["times"] = skipped.get("times", 0) + 1
                continue
            digest = line_consolidate._digest(old_text, new_text)  # noqa: SLF001
            before = judged.get((old, newer))
            unlike = 2 if mine else int(bool(before and before[0] == "unrelated"
                                              and before[1] == line_consolidate.plan_digest(old_text, new_text)))
            seen.add((old, newer))
            row = arch.execute("SELECT digest FROM tidy_pairs WHERE old_id=? AND new_id=?", (old, newer)).fetchone()
            if row is None:
                arch.execute("INSERT INTO tidy_pairs (old_id, new_id, digest, origin, cos, unlike, first_at) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?)", (old, newer, digest, origin, cos, unlike, float(now)))
                new += 1
            elif row[0] != digest:  # 內容變了：重新算一對
                arch.execute("UPDATE tidy_pairs SET digest=?, origin=?, cos=?, unlike=?, shown_at=0, shown=0, state='open' "
                             "WHERE old_id=? AND new_id=?", (digest, origin, cos, unlike, old, newer))
                new += 1
        for old, newer, origin in arch.execute("SELECT old_id, new_id, origin FROM tidy_pairs WHERE state='open'").fetchall():
            if (old, newer) not in seen and not (close is None and origin in line_consolidate.VECTOR_ORIGINS):
                arch.execute("DELETE FROM tidy_pairs WHERE old_id=? AND new_id=?", (old, newer))
    return {"open": _count(arch), "new": new, "skipped": skipped}


def _other_times(a, b):
    """她自己的流水帳只差日期、時間、數字：是不同時候的兩件事，沒什麼好比。"""
    a, b = _plain(a), _plain(b)
    return a != b and re.sub(r"\d+", "#", a) == re.sub(r"\d+", "#", b)


def _plain(text):
    return re.sub(r"[\W_]+", " ", str(text or "")).strip()


def _identical(arch):
    """體檢找到一字不差的：[("same", a, b)]，三條以上拆成一對一對。"""
    try:
        rows = arch.execute("SELECT ids FROM memory_review WHERE kind='same' AND status='open' ORDER BY id").fetchall()
        groups = [[str(i) for i in json.loads(ids or "[]")] for (ids,) in rows]
    except (sqlite3.Error, ValueError):
        return []
    return [("same", a, b) for group in groups for a, b in zip(group, group[1:])]


def _count(arch):
    return arch.execute("SELECT COUNT(*) FROM tidy_pairs WHERE state='open'").fetchone()[0]


def _day(at):
    return time.strftime("%Y/%m/%d", time.localtime(at)) if at else "日期不明"


def _clip(text, limit=CLIP):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _said_at(arch, memory_id):
    now = line_kmerge._current(arch, memory_id)  # noqa: SLF001
    return line_kmerge._earliest(arch, now[0], now[2]) if now else 0  # noqa: SLF001


def _row(arch, memory_id, text, limit=CLIP):
    return f"[{str(memory_id)[:12]}] {_day(_said_at(arch, memory_id))} 記的：{_clip(text, limit)}"


def _waiting(arch, now, limit, *, again=True):
    """還沒處理的幾對，內容現查：[(old, new, 舊內容, 新內容, 哪裡來的)]。
    again＝放到她眼前的：剛看過的、便宜模型看過說無關的先不列（她自己用 tidy 查都看得到）。"""
    out = []
    for old, new, digest, origin in arch.execute(
            "SELECT old_id, new_id, digest, origin FROM tidy_pairs WHERE state='open' AND shown_at<=? "
            + ("AND unlike<>1 " if again else "") +
            "ORDER BY shown>=?, unlike, CASE origin WHEN 'duplicate' THEN 0 WHEN 'same' THEN 0 WHEN 'contradiction' THEN 1 "
            "ELSE 2 END, shown, COALESCE(cos, 0) DESC, first_at, old_id",
            (float(now) - (AGAIN_DAYS * DAY if again else 0), PASSES)).fetchall():
        a, b = line_kmerge._current(arch, old), line_kmerge._current(arch, new)  # noqa: SLF001
        if a and b and line_consolidate._digest(a[1], b[1]) == digest:  # noqa: SLF001 - 改過了就等今晚重算
            out.append((old, new, a[1], b[1], origin))
        if len(out) >= limit:
            break
    return out


def _seems(origin):
    return "可能對不起來" if origin in ("contradiction", "version") else "很像"


# ---------- 醒來時放到她眼前的 ----------
def _count_at_once(db, owner):
    import xl_shared  # noqa: PLC0415
    return int(xl_shared.option(db, owner, "ob_tidy_pairs"))


def _longs(arch, now, limit, *, again=True):
    """體檢說太長、她還沒看過或還沒處理的幾條：[(id, 內容, 摘要碼)]，看過最少次的在前。她說過不用改的，內容沒變就不再列。"""
    try:
        rows = arch.execute("SELECT ids FROM memory_review WHERE kind='too_long' AND status='open' ORDER BY id").fetchall()
        ids = [str(json.loads(ids or "[]")[0]) for (ids,) in rows]
    except (sqlite3.Error, ValueError, IndexError):
        return []
    try:  # 他的、兩人的先：那些每段新對話都整份帶著
        hers = {r[0] for r in arch.execute("SELECT id FROM xl_memory_live WHERE path LIKE 'line/self%'")}
    except sqlite3.Error:
        hers = set()
    seen = {r[0]: r[1:] for r in arch.execute("SELECT id, digest, shown_at, shown, state FROM tidy_long")}
    out = []
    for place, ident in enumerate(ids):
        held = line_kmerge._current(arch, ident)  # noqa: SLF001
        if not held:
            continue
        digest = line_consolidate._digest(held[1], "")  # noqa: SLF001
        was = seen.get(ident)
        if was and was[0] == digest and (was[3] != "open" or again and was[1] > now - AGAIN_DAYS * DAY):
            continue
        out.append((was[2] if was and was[0] == digest else 0, ident in hers, place, ident, held[1], digest))
    return [x[3:] for x in sorted(out)[:limit]]


def pick(db, owner, arch, now):
    """這次醒來給她看的幾對和幾條太長的：{"lines", "pairs", "longs", "told"}；沒有、關了、讀不到就 None。她真的看到了才 mark。"""
    try:
        import her_log  # noqa: PLC0415
        if arch is None or not on(db, owner) or her_log.standby_state(db, owner) != "off":
            return None
        ensure(arch)
        rows, longs = _waiting(arch, now, _count_at_once(db, owner)), _longs(arch, now, LONGS)
        if not rows and not longs:
            return None
        lines = []
        if rows:
            lines.append(f"我記著的這 {len(rows)} 組，每組兩條字很像或可能對不起來；是同一件、後來變了、還是兩件不同的事，只有我看得出來。"
                         "tidy 可以一次改好幾組，看不準就 both；併起來的那句，兩條各自有的細節（日期、數字、名字、原因）都留著、不多加。"
                         "收起來的都查得到、放得回去：" + "".join(
                             f"\n　{n}. {_seems(origin)}\n　　{_row(arch, old, a, PAIR_CLIP)}\n　　{_row(arch, new, b, PAIR_CLIP)}"
                             for n, (old, new, a, b, origin) in enumerate(rows, 1)))
        if longs:
            lines.append(f"這 {len(longs)} 條記得很長；tidy 的 short 可以寫短：重要的事一件都不少、不多加，原本那條留著："
                         + "".join(f"\n　{_row(arch, i, text, PAIR_CLIP)}" for i, text, _digest in longs))
        told = arch.execute("SELECT COALESCE(MAX(at), 0) FROM tidy_log WHERE what='told'").fetchone()[0]
        tell = now - told >= AGAIN_DAYS * DAY
        if tell:
            lines.append(_status(arch, now))
        return {"lines": lines, "pairs": [r[:2] for r in rows], "longs": [(i, digest) for i, _text, digest in longs], "told": tell}
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("tidy facts skipped", exc_info=True)
        return None


def mark(arch, item, now):
    """這幾對、這幾條真的放到她眼前了。"""
    if item and arch is not None:
        with arch:
            arch.executemany("UPDATE tidy_pairs SET shown=shown+1, shown_at=? WHERE old_id=? AND new_id=?",
                             [(float(now), *pair) for pair in item["pairs"]])
            for ident, digest in item["longs"]:
                arch.execute("INSERT INTO tidy_long (id, digest, shown_at, shown) VALUES (?, ?, ?, 1) ON CONFLICT(id) DO UPDATE SET "
                             "shown=CASE WHEN digest=excluded.digest THEN shown+1 ELSE 1 END, digest=excluded.digest, "
                             "shown_at=excluded.shown_at, state='open'", (ident, digest, float(now)))
            if item["told"]:
                arch.execute("INSERT INTO tidy_log (at, what) VALUES (?, 'told')", (float(now),))


def _status(arch, now):
    """只有事實：還有幾對、上次整理是哪天、他那一頁是誰寫的。"""
    last = arch.execute("SELECT MAX(at) FROM tidy_log WHERE what<>'told'").fetchone()[0]
    page = arch.execute("SELECT at FROM tidy_core WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone()
    ago = f"（{int((now - last) // DAY)} 天前）" if last and now - last >= DAY else ""
    when = f"我上次整理是 {_day(last)}{ago}" if last else "我還沒整理過"
    whose = f"是我 {_day(page[0])} 寫的" if page else "是程式排的，我還沒自己寫過"
    return f"夜裡比出來很像或可能對不起來的有 {_count(arch)} 對；{when}；「我記得的他」那一頁{whose}"


# ---------- 她寫的那一頁 ----------
def core_text(arch):
    """她自己寫的「我記得的他」；沒寫過回 ""。arch 可以是唯讀連線。"""
    try:
        row = arch.execute("SELECT text FROM tidy_core WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone()
    except sqlite3.Error:  # 還沒有這張表
        return ""
    return str(row[0] or "").strip() if row else ""


def _core(arch, text, now):
    import xl_mem_server  # noqa: PLC0415
    text = xl_mem_server.redact("\n".join(line.rstrip() for line in str(text).strip().splitlines()))
    if len(text) > CORE_MAX:
        return f"這一頁 {len(text)} 字，超過 {CORE_MAX} 字，沒存；原本的還在。放不下的事都還在記憶裡，查得到。", False
    with arch:
        arch.execute("UPDATE tidy_core SET active=0 WHERE active=1")
        arch.execute("INSERT INTO tidy_core (at, text) VALUES (?, ?)", (now, text))
        _note(arch, "core", (), now)
    return f"「我記得的他」換成我寫的了（{len(text)} 字），下一段新對話開始用；undo 寫 core 就回到上一版。", True


def scrub(arch, texts):
    """他刪掉的那件事，她寫的那一頁（連舊版）裡講到的那幾行也拿掉。回拿掉幾行。"""
    texts = [t for t in (str(x or "").strip() for x in texts) if len(t) >= 2]
    ensure(arch)
    gone = 0
    with arch:
        for ident, page in arch.execute("SELECT id, text FROM tidy_core").fetchall():
            lines = page.splitlines()
            left = [ln for ln in lines if not any(_about(t, ln) for t in texts)]
            if len(left) != len(lines):
                gone += len(lines) - len(left)
                arch.execute("UPDATE tidy_core SET text=? WHERE id=?", ("\n".join(left).strip(), ident))
    return gone


def _about(text, line):
    """這一行寫的是不是那件事：整句都在，或字有六成以上對得上。"""
    short, body = line_kmerge._norm(text), line_kmerge._norm(line)  # noqa: SLF001
    if not short or not body:
        return False
    if short in body:
        return True
    a, b = line_consolidate._grams(short), line_consolidate._grams(body)  # noqa: SLF001
    return min(len(a), len(b)) >= 3 and len(a & b) >= 0.6 * min(len(a), len(b))


# ---------- 她的工具 tidy（工具行程送過來，bridge 這邊做） ----------
def _note(arch, what, ids, now):
    arch.execute("INSERT INTO tidy_log (at, what, ids) VALUES (?, ?, ?)", (now, what, json.dumps([str(i) for i in ids])))


def _find(memories, ident):
    ident = str(ident or "").strip().strip("[]#").casefold()
    got = [m for m in memories if str(m["id"]).casefold().startswith(ident)] if len(ident) >= 6 else []
    return got[0] if len(got) == 1 else None


async def run(webui, args, *, now=None):
    """做她這次要整理的：(每件一行的結果, 都做成了沒有)。一件做不成不影響別件。"""
    import xl_forget  # noqa: PLC0415 - xl_forget 也 import 這裡
    now = time.time() if now is None else float(now)
    arch = getattr(getattr(webui, "context", None), "db", None)
    memories = await xl_forget._read(webui)  # noqa: SLF001
    if memories is None or arch is None:
        return "記憶庫現在讀不到，什麼都沒動。", False
    ensure(arch)
    memories = [m for m in memories if isinstance(m, dict) and m.get("id") and m.get("content")]
    line_facts.mark_unsourced(arch, memories)
    out, fine = [], True
    for work, items in ((_pair, args.get("pairs")), (_away, args.get("put_away")), (_short, args.get("short")), (_weigh, args.get("weight"))):
        for item in items or []:
            text, ok = await work(webui, arch, memories, item, now)
            out.append(text)
            fine = fine and ok
    if str(args.get("core") or "").strip():
        text, ok = _core(arch, args["core"], now)
        out.append(text)
        fine = fine and ok
    if args.get("undo"):
        text, ok = await _undo(webui, arch, str(args["undo"]), now)
        out.append(text)
        fine = fine and ok
    if args.get("look") is not None or not out:
        out.append(_look(arch, memories, str(args.get("look") or "").strip(), now))
    return "\n".join(out), fine


def _how(value):
    """她寫的 same、newer、both；連欄位名一起寫的（「how same」）、大小寫、標點都認。兩個以上或沒有就不猜。"""
    got = set(re.findall(r"same|newer|both", str(value or "").lower()))
    return got.pop() if len(got) == 1 else ""


async def _short(webui, arch, memories, item, now):
    """太長的寫短：原本那句留在舊版本裡，undo 放回來。內容沒改＝看過了，這樣就好，之後不再列。"""
    import xl_forget  # noqa: PLC0415
    memory = _find(memories, item.get("id")) if isinstance(item, dict) else None
    if memory is None:
        return "short 要寫清單上的編號，這一條沒動。", False
    ident, text = memory["id"], str(item.get("text") or "").strip()
    before = line_kmerge._current(arch, ident)  # noqa: SLF001
    if before is None:
        return f"{ident[:12]}：找不到原本那條，沒動。", False
    if text and text != memory["content"]:
        if len(text) >= len(memory["content"]):
            return f"{ident[:12]}：寫的比原本還長（{len(memory['content'])} 字變 {len(text)} 字），沒動。", False
        if not await xl_forget._save(webui, "update", memory, label="tidy", reason=None, text=text):  # noqa: SLF001
            return f"{ident[:12]}：寫不進去，沒動。", False
        xl_forget._follow_slot(webui, ident, text)  # noqa: SLF001
        with arch:  # 換句話說，不是「後來變了」
            arch.execute("UPDATE memory_validity SET reason='dup' WHERE version=? AND invalid_at IS NOT NULL", (before[0],))
    state, done = ("short", f"寫短了（{len(memory['content'])} 字變 {len(text)} 字），原本那句查得到，undo 還原。") if text and text != memory["content"] \
        else ("keep", "就這樣留著，內容沒變就不再列。")
    with arch:
        arch.execute("INSERT INTO tidy_long (id, digest, shown_at, shown, state, before) VALUES (?, ?, ?, 1, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                     "digest=excluded.digest, shown_at=excluded.shown_at, state=excluded.state, before=excluded.before",
                     (ident, line_consolidate._digest(text or memory["content"], ""), now, state, before[0]))  # noqa: SLF001
        _note(arch, state, (ident,), now)
    return f"[{ident[:12]}] {done}", True


async def _undo_short(webui, arch, ident, now):
    """寫短的那條放回原本的字；不是寫短的、之後又改過的回 None（照併掉、收起來的那套找）。"""
    import xl_forget  # noqa: PLC0415
    rows = [r for r in arch.execute("SELECT id, before FROM tidy_long WHERE state='short'").fetchall()
            if len(ident) >= 6 and str(r[0]).casefold().startswith(ident)]
    memory = next((m for m in await xl_forget._read(webui) or [] if rows and m.get("id") == rows[0][0]), None)  # noqa: SLF001
    if len(rows) != 1 or memory is None:
        return None
    old = arch.execute("SELECT content, superseded_by FROM memory_validity WHERE version=?", (rows[0][1],)).fetchone()
    current = line_kmerge._current(arch, rows[0][0])  # noqa: SLF001
    if not old or not old[0] or not current or old[1] != current[0]:
        return None
    if not await xl_forget._save(webui, "update", memory, label="tidy", reason=None, text=old[0]):  # noqa: SLF001
        return f"{ident[:12]}：放不回去，沒動。", False
    xl_forget._follow_slot(webui, rows[0][0], old[0])  # noqa: SLF001
    with arch:
        arch.execute("UPDATE tidy_long SET state='keep', digest=?, before=NULL WHERE id=?",
                     (line_consolidate._digest(old[0], ""), rows[0][0]))  # noqa: SLF001
        _note(arch, "undo", (rows[0][0],), now)
    return f"[{rows[0][0][:12]}] 放回原本的字了：{_clip(old[0], 80)}", True


async def _pair(webui, arch, memories, item, now):
    import xl_forget  # noqa: PLC0415
    item = item if isinstance(item, dict) else {}
    ids, how = item.get("ids") or [], _how(item.get("how"))
    pair = [_find(memories, i) for i in ids]
    name = "、".join(str(i)[:12] for i in ids)
    if len(pair) != 2 or None in pair or pair[0]["id"] == pair[1]["id"] or not how:
        return f"{name}：要寫兩個不同的編號，和 how（same、newer、both）。這一對沒動。", False
    pair.sort(key=lambda m: (_said_at(arch, m["id"]), m.get("created_at") or 0, str(m["id"])))
    old, new = pair
    if how == "both":
        digest = line_consolidate._digest(old["content"], new["content"])  # noqa: SLF001
        with arch:
            for a, b in ((old, new), (new, old)):
                arch.execute("DELETE FROM tidy_pairs WHERE old_id=? AND new_id=?", (a["id"], b["id"]))
            arch.execute("INSERT INTO tidy_pairs (old_id, new_id, digest, origin, first_at, state) "
                         "VALUES (?, ?, ?, 'hers', ?, 'both')", (old["id"], new["id"], digest, now))
            _note(arch, "both", (old["id"], new["id"]), now)
        return f"{name}：兩件都留著，內容沒變就不再並排。", True
    if line_consolidate._is_self(old) != line_consolidate._is_self(new):  # noqa: SLF001
        return f"{name}：一條是我自己的事、一條是他的事，不能併成一條。沒動。", False
    kept, dup = (old, new) if how == "same" else (new, old)
    if item.get("keep"):
        chosen = _find([old, new], item["keep"])
        if chosen is None:
            return f"{name}：keep 要是這兩個編號其中一個。沒動。", False
        kept, dup = (old, new) if chosen is old else (new, old)
    held = line_kmerge._slot_held(arch)  # noqa: SLF001 - 現在的狀態記在這一條
    if dup["id"] in held:
        if kept["id"] in held or how == "newer" or item.get("keep"):
            return f"{name}：[{dup['id'][:12]}] 是他現在的狀態那一條，不能收；要改內容用 memory_change。沒動。", False
        kept, dup = dup, kept
    text = str(item.get("text") or "").strip()
    text = "" if text == kept["content"] else text
    before = line_kmerge._current(arch, kept["id"])  # noqa: SLF001
    if text:
        if not await xl_forget._save(webui, "update", kept, label="tidy", reason=None, text=text):  # noqa: SLF001
            return f"{name}：寫不進去，沒動。", False
        xl_forget._follow_slot(webui, kept["id"], text)  # noqa: SLF001
    if not await _put_down(webui, arch, dup, how, now, kept=kept["id"], text_before=before[0] if text and before else None):
        return f"{name}：收不起來，" + ("只改了留下那條的內容。" if text else "沒動。"), False
    if text and before and how == "same":  # 換句話說不是「後來變了」：留下那條改寫前的字標 dup，past_block 才不會說它已經不是這樣
        with arch:
            arch.execute("UPDATE memory_validity SET reason='dup' WHERE version=? AND invalid_at IS NOT NULL", (before[0],))
    size = f"兩條共 {len(old['content']) + len(new['content'])} 字，留下 {len(text or kept['content'])} 字；" if how == "same" else ""  # 只說字數，少了什麼由她看
    word = "併成一條了" if how == "same" else "舊的標成以前的了"
    return f"{name}：{word}，留著 [{kept['id'][:12]}] {_clip(text or kept['content'], 80)}（{size}原本兩條都查得到，undo 還原）", True


async def _put_down(webui, arch, memory, how, now, *, kept=None, text_before=None):
    """收起一條（封存）、同一件的把出處搬到留下的那條、記一列 k_runs。"""
    import xl_forget  # noqa: PLC0415
    kind = KINDS[how]
    version = line_kmerge._current(arch, memory["id"])  # noqa: SLF001
    if version is None:
        return False
    if not await xl_forget._save(webui, "delete", memory, label="her" if how == "away" else "tidy",  # noqa: SLF001
                                 reason=line_kmerge.REASONS[kind]):
        return False
    added = []
    with arch:
        target = line_kmerge._current(arch, kept) if kept else None  # noqa: SLF001
        if how == "same" and target:
            cols = line_kmerge._source_columns(arch)  # noqa: SLF001
            for row in arch.execute(f"SELECT {', '.join(cols)} FROM memory_source WHERE version=? ORDER BY id",
                                    (version[0],)).fetchall():
                added.append(arch.execute(
                    f"INSERT INTO memory_source (memory_id, version, {', '.join(cols)}) "
                    f"VALUES (?, ?, {', '.join('?' * len(cols))})", (kept, target[0], *row)).lastrowid)
        if kept:
            line_facts.supersede(arch, memory["id"], kept)
        snap = {"kept_before": text_before, "version": version[0], "path": memory.get("path")}
        arch.execute("INSERT INTO k_runs (ts, night, kind, kept_id, merged_id, source_ids, before) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (int(now), line_kmerge._night(now), kind, kept, memory["id"], json.dumps(added),  # noqa: SLF001
                      json.dumps(snap)))
        arch.execute("DELETE FROM tidy_pairs WHERE ? IN (old_id, new_id)", (memory["id"],))
        _note(arch, how, [i for i in (kept, memory["id"]) if i], now)
    return True


async def _away(webui, arch, memories, ident, now):
    memory = _find(memories, ident)
    if memory is None:
        return f"{str(ident)[:12]}：找不到這個編號，沒動。", False
    if memory["id"] in line_kmerge._slot_held(arch):  # noqa: SLF001
        return f"{memory['id'][:12]}：這是他現在的狀態那一條，不能收；要改內容用 memory_change。沒動。", False
    if not await _put_down(webui, arch, memory, "away", now):
        return f"{memory['id'][:12]}：收不起來，沒動。", False
    return f"{memory['id'][:12]}：收起來了，平常不會想起；undo 還原。", True


async def _weigh(_webui, arch, memories, item, now):
    memory = _find(memories, item.get("id")) if isinstance(item, dict) else None
    value = item.get("value") if isinstance(item, dict) else None
    if memory is None or isinstance(value, bool) or value not in (1, 2, 3):
        return "weight 要寫編號和 1～3，這一條沒動。", False
    with arch:
        arch.execute("INSERT OR REPLACE INTO mem_importance VALUES (?, ?)", (memory["id"], int(value)))
        _note(arch, "weight", (memory["id"],), now)
    return f"{memory['id'][:12]}：重要度記成 {value}。", True


def _undo_core(arch, now):
    rows = arch.execute("SELECT id FROM tidy_core WHERE id<=(SELECT MAX(id) FROM tidy_core WHERE active=1) "
                        "ORDER BY id DESC LIMIT 2").fetchall()
    if not rows:
        return "那一頁現在是程式排的，沒有我寫的可以退。", False
    with arch:
        arch.execute("UPDATE tidy_core SET active=0")
        if len(rows) == 2:
            arch.execute("UPDATE tidy_core SET active=1 WHERE id=?", (rows[1][0],))
        _note(arch, "undo", (), now)
    return "那一頁回到" + ("我寫的上一版。" if len(rows) == 2 else "程式排的。"), True


async def _undo(webui, arch, ident, now):
    import line_memory  # noqa: PLC0415
    import line_memory_live  # noqa: PLC0415
    import xl_forget  # noqa: PLC0415
    ident = ident.strip().strip("[]#").casefold()
    if ident == "core":
        return _undo_core(arch, now)
    short = await _undo_short(webui, arch, ident, now)
    if short is not None:
        return short
    marks = ",".join("?" * len(KINDS))
    runs = [r for r in arch.execute(
        f"SELECT id, kept_id, merged_id, source_ids, before FROM k_runs WHERE kind IN ({marks}) AND reverted_at IS NULL "
        "ORDER BY id DESC", tuple(KINDS.values())).fetchall()
        if len(ident) >= 6 and any(str(i or "").casefold().startswith(ident) for i in (r[2], r[1]))]
    if not runs:
        return f"{ident[:12]}：沒有我整理過的這一條可以還原。", False
    run_id, kept, gone, added, before = runs[0]
    snap = json.loads(before)
    saved = await webui.call("POST", f"/api/v1/memories/{gone}/restore")
    if not saved:
        return f"{gone[:12]}：放不回去，沒動。", False
    with arch:
        for source in json.loads(added or "[]"):
            arch.execute("DELETE FROM memory_source WHERE id=? AND memory_id=?", (source, kept))
        arch.execute("UPDATE memory_validity SET invalid_at=NULL, superseded_by=NULL, reason=NULL WHERE version=?",
                     (snap["version"],))
        arch.execute("UPDATE memory_events SET undone=1 WHERE id=(SELECT MAX(id) FROM memory_events WHERE memory_id=? "
                     "AND op='delete')", (gone,))
        arch.execute("UPDATE k_runs SET reverted_at=? WHERE id=?", (int(now), run_id))
        _note(arch, "undo", [i for i in (gone, kept) if i], now)
    await line_memory_live.after_write(webui, "add", gone, saved, {"path": snap.get("path")})
    line_memory._ledger_self("restore", gone, snap.get("path"), None, saved.get("content"), "tidy", "tidy:undo")  # noqa: SLF001
    note = ""
    if snap.get("kept_before"):  # 留下那條當時也改了字：之後沒再改過就一起改回去
        row = arch.execute("SELECT content, superseded_by FROM memory_validity WHERE version=?", (snap["kept_before"],)).fetchone()
        current = line_kmerge._current(arch, kept)  # noqa: SLF001
        memory = next((m for m in await xl_forget._read(webui) or [] if m.get("id") == kept), None)  # noqa: SLF001
        if row and row[0] and current and row[1] == current[0] and memory:
            await xl_forget._save(webui, "update", memory, label="tidy", reason=None, text=row[0])  # noqa: SLF001
        else:
            note = "；留下那條後來又改過，照現在的留著"
    return f"[{gone[:12]}] 放回來了：{_clip(saved.get('content'), 80)}{note}", True


def _look(arch, memories, about, now):
    """看：不寫＝還沒處理的幾對；core＝他那一頁現在的內容；編號＝那一條全文、從哪幾條併來的；其他字＝有這幾個字的。"""
    if about == "core":
        import line_layered  # noqa: PLC0415
        mine = core_text(arch)
        page = mine or str((line_layered.active(arch) or {}).get("text") or "").strip()
        whose = "我寫的" if mine else "程式排的"
        return f"「我記得的他」現在這一頁（{whose}，{len(page)} 字，最多 {CORE_MAX}）：\n{page}" if page \
            else "「我記得的他」還沒有內容。"
    if not about:
        rows = _waiting(arch, now, LOOK_PAIRS, again=False)
        return "\n".join([_status(arch, now), *(f"{_seems(o)}的一對：\n　{_row(arch, a, x)}\n　{_row(arch, b, y)}"
                                                for a, b, x, y, o in rows)])
    memory = _find(memories, about)
    if memory is not None:
        return "\n".join(_origins(arch, memory))
    words = [w for w in about.casefold().split() if w]
    hits = [m for m in memories if all(w in str(m["content"]).casefold() for w in words)]
    if not hits:
        return f"沒有寫到「{_clip(about, 30)}」的記憶。"
    more = f"\n（還有 {len(hits) - 12} 條，寫具體一點）" if len(hits) > 12 else ""
    return "\n".join(_row(arch, m["id"], m["content"]) for m in hits[-12:]) + more


def _origins(arch, memory):
    """這一條的全文，和它是從哪幾條、哪幾版來的。"""
    weight = arch.execute("SELECT importance FROM mem_importance WHERE memory_id=?", (memory["id"],)).fetchone()
    lines = [_row(arch, memory["id"], memory["content"], 1000) + (f"（重要度 {weight[0]}）" if weight else "")]
    marks = ",".join("?" * len(UNDER))
    for kind, gone in arch.execute(f"SELECT kind, merged_id FROM k_runs WHERE kept_id=? AND kind IN ({marks}) "
                                   "AND reverted_at IS NULL ORDER BY id", (memory["id"], *UNDER)).fetchall():
        row = arch.execute("SELECT content FROM memory_validity WHERE memory_id=? AND content IS NOT NULL "
                           "ORDER BY version DESC LIMIT 1", (gone,)).fetchone()
        if row:
            lines.append(("　以前是：" if kind == KINDS["newer"] else "　併進來的：") + f"[{gone[:12]}] {_clip(row[0], 400)}")
    for said, day in arch.execute("SELECT DISTINCT evidence, said_at FROM memory_source WHERE memory_id=? AND evidence<>'' "
                                  "AND speaker IN ('user', 'joint') ORDER BY id DESC LIMIT 3", (memory["id"],)).fetchall():
        if said != memory["content"]:
            lines.append(f"　那時他的原話（{_day(day)}）：「{_clip(said, 200)}」")
    told = {memory["content"]}
    for (text,) in arch.execute("SELECT content FROM memory_validity WHERE memory_id=? AND invalid_at IS NOT NULL "
                                "AND content IS NOT NULL ORDER BY version", (memory["id"],)).fetchall():
        if text not in told:
            told.add(text)
            lines.append(f"　改之前寫的：{_clip(text, 400)}")
    return lines


# ---------- 他刪掉一條：併進來的也要一起刪 ----------
async def deleted_by_him(webui, arch, memory_id, fields, *, label, reason, context):
    """他刪掉的那條如果是併過的：併進來的每一條也照他刪的刪（原文、出處對得到的帳一起清），她寫的那一頁講到的那幾行拿掉。
    回 (一起刪幾條, 那一頁拿掉幾行)。"""
    import line_memory  # noqa: PLC0415
    ensure(arch)
    marks = ",".join("?" * len(UNDER))
    gone = [r[0] for r in arch.execute(f"SELECT DISTINCT merged_id FROM k_runs WHERE kept_id=? AND kind IN ({marks}) "
                                       "AND reverted_at IS NULL", (memory_id, *UNDER)).fetchall()]
    texts = [r[0] for r in arch.execute("SELECT DISTINCT content FROM memory_validity WHERE memory_id=? "
                                        "AND content IS NOT NULL", (memory_id,)).fetchall()]
    for ident in gone:
        row = arch.execute("SELECT content FROM memory_validity WHERE memory_id=? AND content IS NOT NULL "
                           "ORDER BY version DESC LIMIT 1", (ident,)).fetchone()
        with arch:  # 先斷開，才不會兩條互相指來指去
            arch.execute("UPDATE k_runs SET reverted_at=? WHERE kept_id=? AND merged_id=? AND reverted_at IS NULL",
                         (int(time.time()), memory_id, ident))
        await line_memory._write(webui, arch, "delete", dict(fields), ident, before=row[0] if row else None,  # noqa: SLF001
                                 label=label, reason=reason, context=context)
        with arch:  # 記憶庫裡早就沒有的：出處表照樣標成他刪的，到期一起清
            arch.execute("UPDATE memory_validity SET reason=? WHERE version=(SELECT MAX(version) FROM memory_validity "
                         "WHERE memory_id=?)", (reason or f"deleted:{label}", ident))
    return len(gone), scrub(arch, texts)

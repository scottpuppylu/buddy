"""換代交接便條她自己寫。

以前 xl_rotate.continuity() 用句型 regex 從對話撿最多 12 句「他說過／妳答應過」。現在換代時請她自己寫：
- 舊會話還能用（原因不是 long／aborted／restore）：在舊會話多跑一輪「寫便條給接手的自己」，她回的原文就是便條；
- 舊會話不能用（被長輸入擋下、被中斷），或退回後強制換代（restore）：開一個臨時會話，給她上一段的原話紀錄、
  現在（退回後）的她自己、退回時加一句「有一段被退回了」，請她寫。被退回的那段（退回時間點之後的對話、
  他在那之後按的 👎）不放進去（「被退回的改變帳列和它們的觸發事件不放進去」）。
- 他按過 👎 的回覆當成事實放進她的脈絡，她怎麼寫都照收，不改寫、不擋、不要求格式。
- 程式記 ctx_refs（她寫的時候脈絡裡有哪些事件：req:<request_id>、fb:<feedback id>、state:core、restore:<change id>）。
- 每張便條存 xl_handoff（同一個 app DB），並記一列改變帳（system＝handoff，actor＝her）；退回時跟著退
  （xl_selfrestore 的 SYSTEMS_RESTORABLE），狀態 sha 要等於快照。

這裡只放表、帳、提示句和 👎 事實；叫大腦在 xl_host（同一把大腦鎖）。

抄誰：
- Letta（Apache-2.0）letta/agent.py summarize_messages_inplace＋letta/prompts/gpt_summarize.py：上下文快滿時讓
  模型自己寫摘要接到新的上下文 → 這裡也是她自己寫；不抄它的固定摘要提示（它要求「100 字內、第一人稱」，有格式要求）。
- OpenClaw（MIT）docs/concepts/compaction.md 的 pre-compaction memory flush：壓縮前先讓 agent 跑一輪「把要記的
  寫下來」→ 舊會話還能用就在舊會話多跑一輪；它寫進記憶檔、這裡寫進便條表。
- Claude Code 的 compaction（/compact、auto-compact）：用同一個對話請模型寫摘要再接上 → 舊會話那一輪；
  它是工具內建、拿不到程式碼，只抄做法。
- 表、帳、退回照 xl_links（同 repo）的 init／save／state／replay／restore。
"""
from __future__ import annotations

import json
import sqlite3
import time
import unicodedata

import xl_selfchange as SC

SYSTEM = "handoff"
ASK = "你心裡現在還掛著什麼、想帶著什麼？剛才你說的那幾句，你自己是因為什麼那樣想的"
# 她當時心裡想的不會留下來，換代後只剩說出口的話；趁還記得時自己寫一句
# 舊會話那一輪（附註，不是他說的話）：只問她，不給格式、不給長度、不說要換對話
WHERE = "直接寫在這裡就好，你寫的會原封不動留著，之後看得到；沒有掛著什麼也可以。這一則不會傳給他。"
OLD_PROMPT = f"（附註，不是他說的話）現在安靜下來了。{ASK}？用你自己的話，想不起來的不用寫。{WHERE}"
# 臨時會話：舊會話已經不能用，把原話紀錄交給她
TEMP_HEAD = f"（附註，不是他說的話）現在安靜下來了。下面是你和他剛剛聊的原話。{ASK}？用你自己的話，想不起來的不用寫。{WHERE}"
ROLLED = "有一段被退回了：退回那段之後的事已經不算數，下面的紀錄只到退回的時間點。"
DISLIKE_HEAD = "他按了 👎 的回覆（照實記下來的，不是要你怎麼寫）："
TRANSCRIPT_HEAD = "【剛剛聊的】"
# 送出前改過或沒送的那幾輪，附上他實際收到的（照實記下來的事實）
SENT_HEAD = "這段裡有幾則你寫的和他實際收到的不一樣（送出前整理過），他看到的是這個版本（照實記下來的，不是要你怎麼寫）："
STATE_HEAD = "【現在的你】"
DISLIKE_KEEP = 5
DISLIKE_CHARS = 200
TRANSCRIPT_CHARS = 12000  # 原話紀錄最多帶幾字（太長先丟最舊的；新會話的上下文有上限）


def _now(now=None):
    return float(time.time() if now is None else now)


def _nfc(text):
    return unicodedata.normalize("NFC", str(text or "")).strip()


def _has(db, table):
    if db is None:
        return False
    try:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None
    except sqlite3.Error:
        return False


def _clip(text, limit):
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


DDL = ("CREATE TABLE IF NOT EXISTS xl_handoff (id INTEGER PRIMARY KEY AUTOINCREMENT, base TEXT NOT NULL, "
       "session TEXT NOT NULL, gen INTEGER NOT NULL, note TEXT NOT NULL, ctx_refs TEXT NOT NULL DEFAULT '[]', "
       "reason TEXT NOT NULL DEFAULT '', mode TEXT NOT NULL DEFAULT 'old', at REAL NOT NULL, invalid_at REAL, "
       "src TEXT NOT NULL DEFAULT '')")


def init(db):
    db.execute(DDL)
    db.execute("CREATE INDEX IF NOT EXISTS xl_handoff_base ON xl_handoff (base, invalid_at, at)")
    SC.attach(db)


# ---------- 給她的脈絡 ----------
def dislikes(db, since, until):
    """他在 [since, until] 按 👎 的回覆，新的在前最多 DISLIKE_KEEP 則：[(feedback id, 一行事實)]。
    只讀主 app DB 的 feedback。"""
    if not _has(db, "feedback"):
        return []
    try:
        rows = db.execute("SELECT id, at, prompt, reply, reason FROM feedback WHERE rating=-1 AND at>=? AND at<=? "
                          "ORDER BY at DESC, id DESC LIMIT ?", (float(since), float(until), DISLIKE_KEEP)).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for fid, _at, prompt, reply, reason in reversed(rows):
        line = f"- 他說「{_clip(prompt, 60)}」，你回「{_clip(reply, DISLIKE_CHARS)}」"
        if str(reason or "").strip():
            line += f"，他選的原因：{_clip(reason, 40)}"
        out.append((int(fid), line))
    return out


def disliked(db, since, until):
    """他按過 👎 的回覆原文（照抄原話時不帶）：正規化後的前 200 字，一個 set。"""
    if not _has(db, "feedback"):
        return set()
    try:
        rows = db.execute("SELECT reply FROM feedback WHERE rating=-1 AND at>=? AND at<=?", (float(since), float(until))).fetchall()
    except sqlite3.Error:
        return set()
    return {plain(reply) for (reply,) in rows if plain(reply)}


def plain(text):
    return "".join(str(text or "").split())[:DISLIKE_CHARS]


def wrote_elsewhere(db, since, until):
    """請她寫的那一輪，她把話寫進日記、只回一句「寫好了」：回那一輪她寫進日記的原文（沒有回 ""）。
    日記每一版都留著、「接著寫」存的是整篇，所以減掉前一版，只收這一輪新寫的。"""
    if not _has(db, "xl_diary"):
        return ""
    try:
        rows = db.execute("SELECT id, day, text FROM xl_diary WHERE actor='her' AND session='chat' AND rollback_of IS NULL AND at>=? AND at<=? "
                          "ORDER BY id", (float(since), float(until))).fetchall()
        out = []
        for rid, day, text in rows:
            before = db.execute("SELECT text FROM xl_diary WHERE day=? AND id<? ORDER BY id DESC LIMIT 1", (day, rid)).fetchone()
            old = before[0] if before else ""
            out.append(text[len(old):].strip() if old and text.startswith(old) else text.strip())
    except sqlite3.Error:
        return ""
    return "\n".join(x for x in out if x)


def _dislike_block(items):
    return "\n".join([DISLIKE_HEAD] + [line for _fid, line in items]) if items else ""


def old_prompt(dislike_items=(), sent=()):
    """舊會話那一輪的附註。sent：xl_rotate.Rotation.sent_versions（送出前改過或沒送的那幾輪；沒有就不多一段）。"""
    blocks = [_dislike_block(dislike_items), "\n".join([SENT_HEAD] + ["- " + x for x in sent]) if sent else ""]
    return "\n\n".join([OLD_PROMPT] + [b for b in blocks if b])


def transcript_lines(history, until=None):
    """rotation.history → 原話紀錄行＋用到的 request id。until 之後的（退回的那段）不放。"""
    lines, refs = [], []
    for said in history:
        role, text = said[0], said[1]
        at = getattr(said, "at", None)
        if until is not None and at is not None and at > until:
            continue
        who = {"user": "他", "wake": "你自己醒來時"}.get(role, "你")
        lines.append(f"{who}：{' '.join(str(text).split())}")
        rid = getattr(said, "rid", None)
        if rid and f"req:{rid}" not in refs:
            refs.append(f"req:{rid}")
    while lines and sum(map(len, lines)) > TRANSCRIPT_CHARS:  # 太長先丟最舊的
        lines.pop(0)
    return lines, refs


# 主腦（Claude）和備援（DeepSeek）各有自己的會話；換過去、換回來時把另一邊的原話照抄給她
BACKUP_HEAD = "【前面的聊天】你和他在 {span} 聊的原話，照抄，舊的在前。他這一則在下面。"
RETURN_HEAD = ("【中間那段聊天】{span} 那段，你是用備援的 DeepSeek 跟他聊的{why}，現在換回 Claude 了。"
               "那段的原話照抄在這裡，舊的在前，他都看到了。")


def _clock_text(at, now):
    import xl_shared  # noqa: PLC0415
    return xl_shared.when(at, now)


def other_side(said, now, *, back=False, why=""):
    """另一邊的原話（Said 的 list）→ 要帶進去的一段；沒有回 ""。back＝換回主腦。"""
    lines, _refs = transcript_lines(said)
    if not lines:
        return ""
    times = [s.at for s in said[-len(lines):] if getattr(s, "at", None)]
    span = f"{_clock_text(min(times), now)} 到 {_clock_text(max(times), now)}" if times else "剛剛"
    head = RETURN_HEAD.format(span=span, why=f"（那時主腦：{why}）" if why else "") if back else \
        BACKUP_HEAD.format(span=span)
    return "\n".join([head] + lines)


def temp_prompt(lines, state="", rolled=False, dislike_items=()):
    parts = [TEMP_HEAD]
    if rolled:
        parts.append(ROLLED)
    parts.append("\n".join([TRANSCRIPT_HEAD] + (lines or ["（這一段沒有留下原話）"])))
    if str(state or "").strip():
        parts.append(f"{STATE_HEAD}\n{state}")
    block = _dislike_block(dislike_items)
    if block:
        parts.append(block)
    return "\n\n".join(parts)


# ---------- 存與帳 ----------
def add(db, base, session, gen, note, ctx_refs, *, reason="", mode="old", chan="chat", now=None):
    """存一張便條＋改變帳一列（system＝handoff，actor＝her）。她的原文照存，不改寫。回 xl_handoff id。"""
    init(db)
    stamp = _now(now)
    refs = [str(r) for r in ctx_refs or ()]
    row = {"base": base, "gen": int(gen), "note": _nfc(note), "ctx_refs": sorted(set(refs))}
    with db:
        SC.begin(db, SYSTEM, f"handoff:{base}", session=chan, actor="her", after={"op": "add", "rows": [row]},
                 trigger_refs=refs, now=stamp)
        try:
            cur = db.execute("INSERT INTO xl_handoff (base, session, gen, note, ctx_refs, reason, mode, at, src) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'her')",
                             (base, session, int(gen), str(note), json.dumps(row["ctx_refs"], ensure_ascii=False),
                              str(reason or ""), str(mode), stamp))
        finally:
            SC.end(db)
    return int(cur.lastrowid)


def latest(db, base):
    """最新一張還有效的便條：{id, session, gen, note, ctx_refs, reason, mode, at}；沒有回 None。"""
    if not _has(db, "xl_handoff"):
        return None
    row = db.execute("SELECT id, session, gen, note, ctx_refs, reason, mode, at FROM xl_handoff WHERE base=? AND "
                     "invalid_at IS NULL ORDER BY id DESC LIMIT 1", (base,)).fetchone()
    if row is None:
        return None
    keys = ("id", "session", "gen", "note", "ctx_refs", "reason", "mode", "at")
    out = dict(zip(keys, row))
    out["ctx_refs"] = json.loads(out["ctx_refs"] or "[]")
    return out


# ---------- 退回（xl_selfrestore 用） ----------
def _sort(rows):
    return sorted(rows, key=lambda r: (r["base"], r["gen"], r["note"], r["ctx_refs"]))


def state(db):
    """比對用的樣子：[{base, gen, note(NFC), ctx_refs(排好)}]，不含 id、時間。"""
    if not _has(db, "xl_handoff"):
        return []
    return _sort([{"base": b, "gen": int(g), "note": _nfc(n), "ctx_refs": sorted(set(json.loads(c or "[]")))}
                  for b, g, n, c in db.execute("SELECT base, gen, note, ctx_refs FROM xl_handoff "
                                               "WHERE invalid_at IS NULL")])


def replay(rows, after):
    out = [dict(r) for r in rows or ()]
    if isinstance(after, dict):
        if after.get("op") == "restore":
            out = [dict(r) for r in after.get("rows") or ()]
        elif after.get("op") == "add":
            out += [{"base": r.get("base", ""), "gen": int(r.get("gen") or 0), "note": _nfc(r.get("note")),
                     "ctx_refs": sorted(set(r.get("ctx_refs") or ()))} for r in after.get("rows") or ()]
    return _sort(out)


def restore(db, target, *, actor, session, rolled, now=None):
    """退回：現在有、目標沒有的標 invalid_at；目標有、現在沒有的追加（src＝restore）。不刪。"""
    init(db)
    stamp = _now(now)
    target = _sort([dict(r) for r in target or ()])
    remaining = [dict(r) for r in target]
    drop = []
    for hid, b, g, n, c in db.execute("SELECT id, base, gen, note, ctx_refs FROM xl_handoff WHERE invalid_at IS NULL "
                                      "ORDER BY id"):
        key = {"base": b, "gen": int(g), "note": _nfc(n), "ctx_refs": sorted(set(json.loads(c or "[]")))}
        if key in remaining:
            remaining.remove(key)
        else:
            drop.append(hid)
    with db:
        SC.begin(db, SYSTEM, "restore", session=session, actor=actor, before=state(db),
                 after={"op": "restore", "rows": target}, rollback_of=rolled, now=stamp)
        try:
            for hid in drop:
                db.execute("UPDATE xl_handoff SET invalid_at=? WHERE id=?", (stamp, hid))
            for want in remaining:
                db.execute("INSERT INTO xl_handoff (base, session, gen, note, ctx_refs, reason, mode, at, src) "
                           "VALUES (?, ?, ?, ?, ?, 'restore', 'restore', ?, 'restore')",
                           (want["base"], want["base"], want["gen"], want["note"],
                            json.dumps(want["ctx_refs"], ensure_ascii=False), stamp))
        finally:
            SC.end(db)
    return {"dropped": drop, "added": len(remaining)}

"""稱呼對照表的候選（alias_suggest，預設開；找到的不會自己生效）。

稱呼對照表（line_memreuse 的 alias，「麻糬、那隻貓、我家貓」同一組）是手填的，預設空。這裡每晚把記憶拿去問一次
整理用的模型：哪些叫法其實是同一個人／寵物／東西。找到的只列在設定頁讓他勾——勾了才加進對照表，
不勾或按「不是」就不會再列；絕對不會自己生效。

抄誰：沒有現成可抄（memory-palace 的 README 說別名表對順口提到的名字幫助不大；mem0 是實體向量 ≥0.95 直接合併，
我們不自動合併）。判斷規則照 Graphiti dedupe_nodes（Apache-2.0）：只有確定指的是同一個真實對象才算，拿不準就不要列。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time

import line_memreuse
import line_usage

LOG = logging.getLogger("line_aliases")

SCHEMA = """
CREATE TABLE IF NOT EXISTS alias_suggest (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, names TEXT NOT NULL, key TEXT NOT NULL UNIQUE,
    why TEXT, state TEXT NOT NULL DEFAULT 'open', decided_at INTEGER);
"""
MAX_MEMORIES = 200   # 一晚最多看幾條（最新的優先）
MAX_GROUPS = 10      # 一晚最多列幾組
PANEL_ITEMS = 20

PROMPT = """下面是關於一個人的長期記憶（每條一行）。找出「明明是同一個人、同一隻寵物、同一個地方或同一個東西，
卻用了不同叫法」的情況（例如本名和綽號、「我家的貓」和貓的名字、「我媽」和「媽媽」不用列，那是一般說法）。
規則：只有從記憶內容能確定指的是同一個真實對象才列；只是同一類（兩隻不同的貓）、或拿不準，就不要列。
每組 2～4 個叫法，叫法要原封不動出現在記憶裡。最多列 10 組。
只回 JSON：{"groups":[{"names":["麻糬","那隻橘貓"],"why":"十五個字以內的理由"}]}"""


def ensure(db):
    db.executescript(SCHEMA)


def _key(names):
    return "、".join(sorted({n.strip() for n in names if n and n.strip()}))


def _known(db):
    """已經在對照表的、已經列過的（不管勾了沒）：不再列。"""
    keys = {row[0] for row in db.execute("SELECT key FROM alias_suggest")}
    for group in line_memreuse.aliases():
        keys.add(_key(group))
    return keys


def clean(groups, texts):
    """模型的答案過一次規則：叫法要真的出現在記憶裡、2～4 個、不重複。"""
    joined = "\n".join(texts)
    out = []
    for group in groups or []:
        if not isinstance(group, dict):
            continue
        names = []
        for name in group.get("names") or []:
            name = " ".join(str(name or "").split())
            if 1 < len(name) <= 12 and name in joined and name not in names:
                names.append(name)
        if 2 <= len(names) <= 4:
            out.append((names, " ".join(str(group.get("why") or "").split())[:40]))
    return out[:MAX_GROUPS]


@line_usage.tagged("nightly")  # 用量記到夜間整理（以前沒掛，呼叫都沒記）
async def nightly(ctx, webui, memories, now):
    if not line_memreuse.on("alias_suggest"):
        return "skipped:off"
    import line_context
    import xl_quick  # noqa: PLC0415 - 放函式裡避免啟動時的循環引用
    db = ctx.db
    ensure(db)
    items = sorted((m for m in memories or [] if isinstance(m, dict) and (m.get("content") or "").strip()
                    and line_context.kind(m) != "technical"),
                   key=lambda m: float(m.get("updated_at") or m.get("created_at") or 0), reverse=True)[:MAX_MEMORIES]
    if len(items) < 2:
        return {"asked": 0, "new": 0}
    texts = [" ".join((m.get("content") or "").split())[:160] for m in items]
    result = await xl_quick.ask_json(webui, None, PROMPT, {"memories": texts},
                                        xl_quick.THINK_LONG, cheap=True,
                                        empty={"groups": []}, task="aliases")
    known = _known(db)
    added = 0
    with db:
        for names, why in clean(result.get("groups"), texts):
            key = _key(names)
            if key in known:
                continue
            db.execute("INSERT OR IGNORE INTO alias_suggest (ts, names, key, why) VALUES (?, ?, ?, ?)",
                       (int(now), json.dumps(names, ensure_ascii=False), key, why))
            known.add(key)
            added += 1
    report = {"asked": len(items), "new": added}
    LOG.info("alias_suggest: %s", json.dumps(report, ensure_ascii=False))
    return report


def open_items(db, limit=PANEL_ITEMS):
    try:
        ensure(db)
        rows = db.execute("SELECT id, names, why FROM alias_suggest WHERE state='open' ORDER BY id DESC LIMIT ?",
                          (limit,)).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for sid, names, why in rows:
        try:
            out.append({"id": sid, "names": json.loads(names), "why": why or ""})
        except ValueError:
            continue
    return out


def decide(db, settings_db, sender, suggestion_id, accept, *, source=None, session=None, reason=""):
    """設定頁勾選：accept＝加進稱呼對照表（存在設定庫 settings_db）；否則標成「不是」，之後不再列。
    source／session／reason：她自己決定時照實記進改變帳（actor=her）。
    db＝候選表所在的記憶庫（LineContext.db）。回傳給他看的一句話。"""
    ensure(db)
    try:
        sid = int(suggestion_id)
    except (TypeError, ValueError):
        return "要指定哪一組。"
    row = db.execute("SELECT names, state FROM alias_suggest WHERE id=?", (sid,)).fetchone()
    if not row:
        return "找不到這一組。"
    if row[1] != "open":
        return "這一組已經處理過了。"
    names = json.loads(row[0])
    with db:
        db.execute("UPDATE alias_suggest SET state=?, decided_at=? WHERE id=?",
                   ("accepted" if accept else "rejected", int(time.time()), sid))
    if not accept:
        if source:  # 她決定「不是同一個」也是她的決定：記一列改變帳（設定沒變，只記決定）
            import xl_selfchange as SC  # noqa: PLC0415
            with SC.change(settings_db, "setting", f"alias_suggest:{sid}", session=session or "chat",
                           actor=SC.actor_of(source), before=names, after="rejected", reason_her=reason,
                           trigger_refs=(f"source:{source}",)):
                pass
        return f"好，「{'、'.join(names)}」不算同一個，之後不會再列。"
    groups = line_memreuse.aliases() + [names]
    note = line_memreuse.set_option(settings_db, sender, "alias", "\n".join("、".join(g) for g in groups),
                                    source=source, session=session, reason=reason)
    return f"「{'、'.join(names)}」加進稱呼對照表了。" + ("" if "存好" in note else note) + \
        ("" if line_memreuse.on("alias") else "（稱呼對照表的開關還沒開，開了才會用）")


def panel_state(ctx):
    db = getattr(ctx, "db", None)
    return {"on": line_memreuse.on("alias_suggest"), "items": open_items(db) if db is not None else []}

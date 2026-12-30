"""LINE 設定頁的記憶檢視。

看得到：每條記憶、它在哪一塊、從什麼時候起有效、出處時間和原話片段、已失效的舊版本，
以及上一輪實際送給模型的記憶文字。改得到：編輯（舊版本標失效、原文留著）、手動標失效、刪除（進封存）。
只讀寫 webui.context 那一份。
"""
import logging
import sqlite3
import time

import httpx

from her_name import HER
import line_context
import line_facts
import line_memcheck
import line_memory
import line_slots
from line_context import clip, kind

LOG = logging.getLogger("buddy.line-memview")

KIND_LABELS = {k: title for title, k, _ in line_context.SECTIONS} | {"technical": "技術與工作"}
INVALID_REASON = "invalid:panel"  # 手動標失效：不清原文（不像刪除 14 天後清），問以前的事時還會帶
REASON_LABELS = {
    "update": "改過", "review": "對話中改口", "panel": "在設定頁改過", "consolidate": "整理合併", "undo": "還原",
    "deleted:panel": "在設定頁刪掉", "deleted:forget": f"叫{HER}忘掉", "deleted:user": f"叫{HER}忘掉",
    "deleted:consolidate": "整理時合併掉", "deleted:undo": "還原時拿掉", INVALID_REASON: "手動標失效",
    "late": "晚到的舊說法（說的時間比現在的版本早）", "deleted:web": "以前在網頁版刪掉", "deleted:external": "在聊天和設定頁以外的地方拿掉",
    "archived:asked": "他要她忘掉（收起來，可還原）", "archived:her": "她自己收起來（可還原）", "her": "她自己改",
    "mistake": "當初記錯了，他更正過（不當成他以前的事）",
    "wrong:recall": "標成錯的（回憶檢查：沒發生過，不帶進對話，可還原）",
}
ORIGIN_LABELS = {"panel": "在設定頁寫的", "consolidate": "整理合併的", "undo": "還原回來的", "manual": f"叫{HER}記住的",
                 "desk": "桌寵／語音整理"}
QUOTE_CHARS = 80
INJECTED_CHARS = 40000
EXPIRED_LIMIT = 5000  # 以前只給 50 列、更早的看不到；現在整份給，設定頁每頁 20 列分頁
EXPIRED_PAGE = 20
EXPIRED_HINT = ("待確認放太久沒處理的會移到這裡，不會刪掉，也不會帶進對話；想留就按「記下」，不要就按「丟掉」。"
                "他之後又說同一句，會自動搬回待確認。")


def _day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else None


def _current_info(db):
    """每條記憶現行版本的開始時間和最近一筆出處：{memory_id: (valid_from, said_at, evidence, speaker, channel)}。"""
    out = {}
    rows = db.execute(
        "SELECT v.memory_id, v.valid_from, s.said_at, s.evidence, s.speaker, s.channel FROM memory_validity v "
        "LEFT JOIN memory_source s ON s.version = v.version WHERE v.invalid_at IS NULL ORDER BY v.version, s.id")
    for memory_id, start, said_at, evidence, speaker, channel in rows:
        old = out.get(memory_id)
        if old and not evidence and old[2]:
            continue  # 有原話的出處優先
        out[memory_id] = (start, said_at, evidence, speaker, channel)
    return out


def _invalid(db, limit=50):
    rows = db.execute(
        "SELECT memory_id, content, valid_from, invalid_at, reason FROM memory_validity "
        "WHERE invalid_at IS NOT NULL AND content IS NOT NULL ORDER BY invalid_at DESC, version DESC LIMIT ?",
        (int(limit),)).fetchall()
    return [{"id": memory_id, "text": clip(content, 300), "from": _day(start), "until": _day(end),
             "reason": REASON_LABELS.get(reason or "", reason or "失效")} for memory_id, content, start, end, reason in rows]


def view(context, memories):
    """設定頁「記憶」分頁要的資料；context 或記憶讀不到就回 None（頁面照舊只列文字）。"""
    if context is None or memories is None or not hasattr(context, "db"):
        return None
    db = context.db
    try:
        info = _current_info(db)
        invalid = _invalid(db)
        valid_db = db.execute("SELECT COUNT(DISTINCT memory_id) FROM memory_validity WHERE invalid_at IS NULL"
                              ).fetchone()[0]
        invalid_db = db.execute("SELECT COUNT(*) FROM memory_validity WHERE invalid_at IS NOT NULL").fetchone()[0]
    except sqlite3.Error as exc:
        LOG.warning("memory view skipped (%s)", type(exc).__name__)
        return None
    ordered = sorted(memories, key=lambda m: (m.get("updated_at") or m.get("created_at") or 0, str(m.get("id"))),
                     reverse=True)
    items = []
    for memory in ordered[:1000]:
        ident = str(memory.get("id") or "")
        if not ident:
            continue
        start, said_at, evidence, speaker, channel = info.get(ident, (None,) * 5)
        origin = ORIGIN_LABELS.get(channel or "", "系統寫的") if speaker == "system" and not evidence else ""
        items.append({"id": ident, "text": memory.get("content") or "", "kind": KIND_LABELS.get(kind(memory), ""),
                      "since": _day(start or memory.get("created_at")), "said": _day(said_at),
                      "quote": clip(evidence, QUOTE_CHARS) if evidence else "",
                      "origin": origin, "unsourced": speaker in (None, "none") and not evidence})
    shot = getattr(context, "last_injected", None)
    injected = None
    if shot:
        injected = {"at": time.strftime("%m/%d %H:%M", time.localtime(shot["at"])),
                    "parts": [[title, text[:INJECTED_CHARS]] for title, text in shot["parts"] if text],
                    "chars": sum(len(text) for _, text in shot["parts"] if text)}
    try:  # 寫入前檢查擋下的：唯讀分成「待確認」和「過期的」，不在此改資料庫。過期的也照留、能按記下
        cutoff = time.time() - max(1, int(line_memcheck.number("pending_days"))) * 86400

        def row(h):
            return {"id": h["id"], "text": clip(h["content"], 300), "at": _day(h["ts"]),
                    "reason": line_memcheck.REASON_LABELS.get(h["reason"] or "", h["reason"] or ""),
                    "quote": clip((h["source"] or {}).get("evidence") or "", QUOTE_CHARS)}
        waiting = line_facts.held(db)
        held = [row(h) for h in waiting if (h.get("ts") or 0) >= cutoff]
        expired = [row(h) for h in waiting if (h.get("ts") or 0) < cutoff]  # 夜裡還沒移過去的也算
        expired += [row(h) for h in line_facts.held(db, EXPIRED_LIMIT, state="expired")]
    except sqlite3.Error:
        held, expired = [], []
    return {"items": items, "invalid": invalid, "injected": injected, "held": held, "held_expired": expired,
            "held_expired_hint": EXPIRED_HINT, "held_expired_page": EXPIRED_PAGE,
            "counts": {"stored": len(items), "valid_db": valid_db, "invalid_db": invalid_db}}


async def _find(webui, memory_id):
    memories = await webui.call("GET", "/api/v1/memories/") or []
    return next((m for m in memories if str(m.get("id") or "") == memory_id), None)


async def edit(webui, memory_id, text):
    """編輯＝更新：走 outbox，記憶庫換成新內容，舊版本在出處表標失效（superseded_by 指向新版），可從變更紀錄還原。"""
    context = getattr(webui, "context", None) if webui else None
    text = (text or "").strip()
    if context is None:
        return "記憶系統沒有連上。"
    if not text:
        return "內容不能是空的；要刪掉請按「刪除」。"
    if len(text) > 2000:
        return "太長了，一條記憶最多 2000 字。"
    try:
        target = await _find(webui, memory_id)
        if not target:
            return "找不到這條記憶，可能已經刪掉了。"
        if (target.get("content") or "").strip() == text:
            return "內容沒有改變。"
        saved = await line_memory._write(
            webui, context.db, "update",
            {"content": text, "type": target.get("type"), "path": target.get("path")},
            memory_id, before=target.get("content"), label="panel",
            source={"speaker": "system", "channel": "panel"}, context=context,
            content_only=True, raise_errors=True)
    except httpx.HTTPError:
        return "修改沒有成功，稍後再試。"
    if not saved and saved != {}:
        return "修改沒有成功，稍後再試。"
    try:  # 改的是某個狀態槽的現值 → 新內容成為現值並鎖住（背景整理不能改，只進待確認）
        if line_slots.on_panel_edit(context.db, memory_id, text):
            return "改好了，這個狀態也鎖住了：之後對話裡的新說法會先放待確認。舊的那版留著，可以還原。"
    except sqlite3.Error as exc:
        LOG.warning("slot lock after panel edit skipped (%s)", type(exc).__name__)
    return "改好了：舊的那版標成失效、原文留著，可以從「最近的記憶變更」還原。"


async def invalidate(webui, memory_id):
    """手動標失效：走 outbox 一次標成 invalid:panel（不經 deleted:panel 中間態），可從變更紀錄還原。"""
    context = getattr(webui, "context", None) if webui else None
    if context is None:
        return "記憶系統沒有連上。"
    try:
        target = await _find(webui, memory_id)
        if not target:
            return "找不到這條記憶，可能已經拿掉了。"
        saved = await line_memory._write(
            webui, context.db, "delete",
            {"type": target.get("type"), "path": target.get("path")},
            memory_id, before=target.get("content"), label="panel",
            reason=INVALID_REASON, context=context, raise_errors=True)
    except httpx.HTTPError:
        return "沒有成功，稍後再試。"
    if saved is None or saved is False:
        return "沒有成功，稍後再試。"
    return f"標成失效了：{HER}不會再當成現在的事，問以前的事時才會想起；可以從「最近的記憶變更」還原。"


async def state(webui):
    """設定頁狀態用：唯讀記憶（本機記憶庫）和出處表，打開設定頁不產生寫入副作用。"""
    context = getattr(webui, "context", None) if webui else None
    if context is None:
        return None
    try:
        memories = await webui.call("GET", "/api/v1/memories/")
    except httpx.HTTPError:
        return None
    if not isinstance(memories, list):
        return None
    return view(context, memories)


async def keep_held(webui, held_id):
    """待確認的那條他看過、按「記下」：照原本的出處寫進記憶（走 outbox）。"""
    context = getattr(webui, "context", None) if webui else None
    if context is None:
        return "記憶系統沒有連上。"
    try:
        item = line_facts.settle_held(context.db, held_id, "kept")
    except (ValueError, sqlite3.Error):
        item = None
    if not item:
        return "找不到這條，可能已經處理過了。"
    source = {**(item["source"] or {}), "channel": "panel"}
    slot = source.pop("slot", None)
    slot_value = source.pop("slot_value", None)
    target = cur = None
    if slot and slot_value and line_slots.slots_on():  # 槽的新說法 → 原地換掉現值那條，不另記一條
        cur = line_slots.current(context.db, slot)
        target = await _find(webui, cur["memory_id"]) if cur and cur["memory_id"] else None
    try:
        saved = await line_memory._write(webui, line_memory._facts_db(webui), "update" if target else "add",
                                         {"content": item["content"], "type": item["type"] or "user",
                                          "path": item["path"] or "line/preferences"},
                                         target["id"] if target else None,
                                         before=target.get("content") if target else None, label="panel",
                                         importance=item["importance"], source=source, raise_errors=True)
    except httpx.HTTPError:
        saved = None
    if saved and slot and slot_value and line_slots.slots_on():
        line_slots.set_current(context.db, slot, slot_value, (saved.get("id") if isinstance(saved, dict) else None)
                               or (target["id"] if target else None), valid_at=source.get("said_at"),
                               evidence=source.get("evidence"), speaker="user",
                               locked=1 if cur and cur["locked"] else 0)  # 原本鎖住就保持鎖住
    if not saved:
        with context.db:  # 放回原本的清單（待確認或過期的）
            context.db.execute("UPDATE memory_pending SET state=? WHERE id=?",
                               (item.get("state") or "held", int(held_id)))
        return "沒有寫成功，稍後再試（這條還留在原本的清單）。"
    return "記下了。"


def drop_held(webui, held_id):
    context = getattr(webui, "context", None) if webui else None
    if context is None:
        return "記憶系統沒有連上。"
    try:
        item = line_facts.settle_held(context.db, held_id, "dropped")
    except (ValueError, sqlite3.Error):
        item = None
    return "丟掉了，不會記。" if item else "找不到這條，可能已經處理過了。"

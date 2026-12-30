"""改「他的長期記憶」：她的工具 memory_change、他打的 /memory 刪除，同一條路。不叫模型。

他用講的（「忘掉我學過吉他」）一律是聊天，由她聽懂、自己用工具；這裡不讀他的話。

出處：DSH Go（ccch1mneyyy/dsh-Go，AGPL-3.0，commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356）
packages/dsh_client/lib/src/companion_memory_rules.dart 的 _matchesControlTarget：目標的每個詞都要在那一條裡才算對到、
對到唯一一條才動、做不成照實說沒改成。授權全文 https://www.gnu.org/licenses/agpl-3.0.txt
只動一段（old 原文照抄、剛好出現一次才換）是 Letta（letta-ai/letta，Apache-2.0）memory_replace 的做法。
我們改的：
- 比對用記憶本來就在用的斷詞（line_memory.memory_words）；「沒學過」不會被「學過」對到。
- 那一段除了講到的還多說了別的（誰的、哪一年、想去），就不算有把握：不動，列出來讓她用編號選。收掉和改內容同一套。
- 一條裡有好幾件事時只動講到的那段（old）；整條換掉會弄丟別的事就不動。
- 收起來＝封存（xl_mem_server 的 archived_at），設定頁的變更紀錄可以還原；不硬刪、不降權。
"""
import asyncio
import json
import logging
import re
import time
import unicodedata

import httpx

import line_memcheck
import line_memory
import xl_bond

LOG = logging.getLogger("xl_forget")

# ---------- 找那一條 ----------
_SPLIT = re.compile(r"[。；;\n]+")
_LIGHT = set("對跟和把被給就都也在是有過要")
SHOWN = 12        # 候選最多列幾條
ROW_CHARS = 300   # 一條最多列幾個字


def _norm(text):
    return unicodedata.normalize("NFKC", str(text or "")).replace("臺", "台").casefold().strip()


def _words(text):
    """要對到的詞（去掉人稱、虛詞）；沒有斷詞就用整段。"""
    text = re.sub(r"^(?:這次|那次|上次|我的|那場|這場|他的|我|他)+", "", _norm(text))
    got = [w for w in line_memory.memory_words(text) or [] if w not in _LIGHT]
    return got or [text]


def _negative(text):
    return line_memcheck.negations(text) > 0


def _parts(text):
    """一條記憶裡的一段一段（逗號、句號分開）。"""
    return [c.strip() for c in re.split(r"[，,。；;\n]+", str(text or "")) if c.strip()]


def _numbers(text):
    return set(re.findall(r"\d+", _norm(text)))


def _hit(content, target, words):
    """這一條記的是不是那件事：None＝不是；否則 {"sure", "mixed"}。mixed＝還記著別的事。"""
    if _norm(content).rstrip("。.") == _norm(target).rstrip("。."):
        return {"sure": True, "mixed": False}
    for sentence in (s for s in _SPLIT.split(_norm(content)) if s.strip()):
        if not all(w in sentence for w in words):
            continue
        about = [c for c in _parts(sentence) if any(w in c for w in words)]
        if any(_negative(c) for c in about) != _negative(target):
            continue  # 他說的是「學過」，這條記的是「沒學過」
        said = _norm(target)
        more = any(w not in said for c in about for w in _words(c)) or _numbers("".join(about)) != _numbers(target)
        return {"sure": not more, "mixed": len(_parts(content)) > len(about)}
    return None


def _his(memories):
    """他的長期記憶（不含她自己的、不含那天的紀錄）。"""
    return [m for m in memories if isinstance(m, dict) and m.get("id") and m.get("content")
            and not str(m.get("path") or "").startswith(("line/self", line_memory.MEMORY_PATHS["episode"]))]


def find(memories, about):
    """{"hits": [記憶…], "sure", "mixed", "near": [記憶…], "days": 那天的紀錄裡有幾則提到}。"""
    words = _words(about)
    pool = _his(memories)
    hits = [(m, h) for m in pool if (h := _hit(m["content"], about, words))]
    hits = [(m, h) for m, h in hits if _norm(m["content"]).rstrip("。.") == _norm(about).rstrip("。.")] or hits
    near = [] if hits else [m for m in pool if any(len(w) >= 2 and w in _norm(m["content"]) for w in words)]
    days = sum(1 for m in memories if isinstance(m, dict)
               and str(m.get("path") or "").startswith(line_memory.MEMORY_PATHS["episode"])
               and all(w in _norm(m.get("content")) for w in words))
    one = hits[0][1] if len(hits) == 1 else {}
    return {"hits": [m for m, _ in hits], "sure": bool(one.get("sure")), "mixed": bool(one.get("mixed")),
            "near": near, "days": days}


def by_id(memories, ident):
    """用編號（至少前 6 碼）找他的一條；對到兩條以上當沒找到。"""
    ident = str(ident or "").strip().strip("[]#").casefold()
    if len(ident) < 6:
        return None
    got = [m for m in _his(memories) if str(m["id"]).casefold().startswith(ident)]
    return got[0] if len(got) == 1 else None


def _clip(text):
    text = " ".join(str(text or "").split())
    return text if len(text) <= ROW_CHARS else text[:ROW_CHARS] + "…"


def _listing(rows):
    lines = [f"- [{m['id']}] {_clip(m['content'])}" for m in rows[:SHOWN]]
    if len(rows) > SHOWN:
        lines.append(f"（還有 {len(rows) - SHOWN} 條沒列，about 寫具體一點）")
    return "\n".join(lines)


# ---------- 動手（全部走 line_memory._write 的版本鏈） ----------
async def _read(webui):
    """他的記憶清單；讀不到回 None（不能當成沒有）。"""
    try:
        got = await webui.memories()
    except httpx.HTTPError as exc:
        LOG.warning("xl_forget: memories unreadable (%s)", type(exc).__name__)
        return None
    return got if isinstance(got, list) else None


async def _save(webui, op, memory, *, label, reason, text=None):
    """收起來或改內容；True＝真的寫成了。沒寫成時排隊的那筆也作廢：說了沒改成，就不能之後又偷偷改。"""
    context = getattr(webui, "context", None)
    db = getattr(context, "db", None)
    fields = {"type": memory.get("type"), "path": memory.get("path")}
    if op == "update":
        fields["content"] = text
    saved = await line_memory._write(  # noqa: SLF001 - 所有記憶寫入同一個入口
        webui, db, op, fields, memory["id"], before=memory["content"], label=label, reason=reason, context=context)
    if saved is None or saved is False:
        if db is not None:
            with db:
                db.execute("UPDATE memory_outbox SET state='failed' WHERE memory_id=? AND label=? AND state='pending'",
                           (memory["id"], label))
        return False
    return True


def _drop_bond(db, owner, about):
    """她記在【他】那區的同一件事一起收回（只標收回，不刪）：唯一一筆、有把握才動。回收回幾筆。"""
    if db is None or not owner:
        return 0
    words = _words(about)
    got = [(r, h) for r in xl_bond.rows(db, owner, "him") if (h := _hit(r["text"], about, words))]
    if len(got) != 1 or not got[0][1]["sure"] or got[0][1]["mixed"]:
        return 0
    return int(xl_bond.retract(db, owner, got[0][0]["id"], actor="him"))


async def forget(db, webui, owner, about):
    """他打 /memory 刪除：內容或編號都可以；和她的工具同一套。回要給他看的字。"""
    memories = await _read(webui) or []
    picked = by_id(memories, about)
    args = {"action": "forget", "id": picked["id"], "old": picked["content"]} if picked else {"action": "forget", "about": about}
    text, ok = await _run(db, webui, args, owner=owner, label="asked")
    return text if ok or picked or "- [" not in text else text + "\n要收哪一條：/memory 刪除 編號（整條收起來）"


def gone(db):
    """他或她收掉、改掉過的：[(什麼時候, 原本, 改成)]。給記憶整理看，剛收掉的不要從更早的話又記回來。"""
    if db is None:
        return []
    try:
        return db.execute("SELECT ts, before, after FROM memory_events WHERE source IN ('asked','her') AND undone=0 "
                          "AND before IS NOT NULL").fetchall()
    except Exception as exc:  # noqa: BLE001 - 查不到就照常整理
        LOG.warning("xl_forget: events unreadable (%s)", type(exc).__name__)
        return []


def was_dropped(rows, content, said_at):
    """這件事在他說了之後才被收掉、而且沒有比收掉的那條多講什麼。收掉以後他又說的照常記。"""
    words = _words(content)

    def covers(text):
        return (all(w in _norm(text) for w in words) and _numbers(content) <= _numbers(text)
                and _negative(text) == _negative(content))
    return any((said_at or 0) <= ts and covers(before) and not covers(after or "") for ts, before, after in rows)


# ---------- 她的工具 memory_change ----------
# 工具在另一個行程，碰不到記憶庫：把要做的事放進 line.sqlite3 的 xl_mem_ask，bridge 這邊做完寫回結果。
DDL = ("CREATE TABLE IF NOT EXISTS xl_mem_ask (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
       "args TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'asked', ok INTEGER, result TEXT)")
WAIT = 8.0       # 工具最多等幾秒（MCP 端 15 秒會斷）
POLL = 0.05
EVERY = 0.5      # bridge 多久看一次
KEEP = 86400     # 做完的留一天就清（裡面有記憶內容；變更本身記在 memory_events）
ACTIONS = ("find", "forget", "fix")
OTHERS = {}      # 不是記憶的事也走這條路送過來：{名稱: async (args) -> (文字, 成功沒有)}，app 啟動時登記（桌面：line_pet_worker.asked）
DEAD, UNSURE = "記憶庫現在沒有回應，沒改成。", "送出去了但還沒等到結果，不確定改了沒有；等一下用 find 看現在的內容。"


def init(db):
    db.execute(DDL)
    db.commit()


def ask(db, args, dead=DEAD, unsure=UNSURE):
    """（工具這邊）送一件事、等結果：(文字, 有沒有錯)。沒人接就收回那筆，之後也不會再執行。"""
    init(db)
    with db:
        ident = db.execute("INSERT INTO xl_mem_ask (at, args) VALUES (?, ?)",
                           (time.time(), json.dumps(args, ensure_ascii=False))).lastrowid
    end, grace = time.monotonic() + WAIT, False
    while True:
        state, ok, text = db.execute("SELECT state, ok, result FROM xl_mem_ask WHERE id=?", (ident,)).fetchone()
        if state == "done":
            return text, not ok
        if time.monotonic() >= end:
            if grace:
                return unsure, True
            with db:
                if db.execute("UPDATE xl_mem_ask SET state='dropped' WHERE id=? AND state='asked'", (ident,)).rowcount:
                    return dead, True
            end, grace = time.monotonic() + 3.0, True  # 已經有人在做：再等一下
        time.sleep(POLL)


def _without(content, old):
    """拿掉一段，收好多出來的標點。"""
    left = re.sub(r"[，,、；;。\s]+(?=[，,、；;。])", "", content.replace(old, ""))
    return re.sub(r"^[，,、；;。\s]+|[，,、；;\s]+$", "", left)


def _lost(content, text):
    """整條換成 text 會整段不見的：原本有好幾段，那一段的詞在新的裡一個都沒有。"""
    parts = _parts(content)
    return [p for p in parts if len(parts) > 1 and not any(w in _norm(text) for w in _words(p))]


async def _run(db, webui, args, *, owner=None, label="her"):
    """（bridge 這邊）做一件事：(文字, 成功沒有)。"""
    memories = await _read(webui)
    if memories is None:
        return "記憶庫現在讀不到，沒改成。", False
    action, about, old = args.get("action"), str(args.get("about") or "").strip(), str(args.get("old") or "").strip()
    got = find(memories, about) if about else {"hits": [], "near": [], "sure": False, "mixed": False, "days": 0}
    rows = got["hits"] or got["near"]
    if action == "find":
        if not rows:
            return "沒想起來有這件事。", True
        return ("" if got["hits"] else "沒有完全對上的，最接近的：\n") + _listing(rows), True
    if args.get("id"):
        target = by_id(memories, args["id"])
        if target is None:
            return "找不到這個編號的記憶，沒改成。", False
    elif len(got["hits"]) == 1 and got["sure"]:
        target = got["hits"][0]
    else:
        if action == "forget" and not got["hits"] and _drop_bond(db, owner, about):
            return "長期記憶裡沒有這件事；【他】那區記的那一筆收回了。", True
        why = ("這幾條都對得上" if len(got["hits"]) > 1 else "最像的是這一條，但不確定是不是同一件" if got["hits"]
               else "長期記憶裡沒有這件事" + ("，下面是最接近的" if rows else ""))
        return f"{why}。還沒動" + (f"，要動哪一條就給編號：\n{_listing(rows)}" if rows else "任何東西。"), False
    content, text = target["content"], str(args.get("text") or "").strip()
    if old and content.count(old) != 1:
        return f"old 要照抄這一條裡的一段，而且只出現一次。還沒動：\n{_listing([target])}", False
    lost = _parts(content)[1:] if action == "forget" else _lost(content, text)
    if lost and not old:
        how = "只動其中一段就把那段原文放 old；真的要整條，old 就放整條" if label == "her" else "只想收其中一段，跟我說就好"
        return f"這一條裡還記著別的事，整條動會一起不見，還沒動。{how}：\n{_listing([target])}", False
    if action == "forget":
        text = _without(content, old) if old else ""
    elif old:
        rest = _norm(_without(content, old))
        text = text if rest and rest in _norm(text) else content.replace(old, text)  # 她把剩下的也寫進來了：那就是完整的，不再接一次
    if text == content.strip():
        return "內容一樣，沒有東西要改。", True
    mistake = args.get("change_kind") == "correction_of_error"
    reason = f"archived:{label}" if not text else "mistake" if mistake else None
    if not await _save(webui, "update" if text else "delete", target, label=label, reason=reason, text=text or None):
        return f"寫不進去，沒改成；現在還是：{_clip(content)}", False
    if text:
        _follow_slot(webui, target["id"], text)
    if action == "fix":
        return f"改成了：{_clip(content)} → {_clip(text)}（舊的那版留著，可以還原）", True
    said = f"收起來了（找得回來）：{_clip(old or content)}" + (f"\n這一條還留著：{_clip(text)}" if text else "")
    if _drop_bond(db, owner, old or content):
        said += "\n（【他】那區的同一件事也收回了）"
    if got["days"]:
        said += f"\n（那天的紀錄還有 {got['days']} 則提到，沒動）"
    return said, True


def _follow_slot(webui, memory_id, text):
    """改的是某個狀態槽的現值：槽跟著換（不鎖；設定頁手動改的才鎖）。"""
    import line_slots  # noqa: PLC0415
    db = getattr(getattr(webui, "context", None), "db", None)
    try:
        key = line_slots.slot_of_memory(db, memory_id) if db is not None and line_slots.slots_on() else None
        if key:
            line_slots.set_current(db, key, text, memory_id, valid_at=int(time.time()), speaker="user", locked=0)
    except Exception as exc:  # noqa: BLE001 - 記憶已經改好了，槽沒跟上不能說成沒改
        LOG.warning("xl_forget: slot not updated (%s)", type(exc).__name__)


async def serve_once(db, webui):
    """做掉排著的（通常沒有）。每筆先搶下來再做，做完一定寫回結果。"""
    rows = db.execute("SELECT id, args FROM xl_mem_ask WHERE state='asked' ORDER BY id").fetchall()
    owner = (db.execute("SELECT sender FROM owners").fetchone() or [None])[0] if rows else None
    for ident, raw in rows:
        with db:
            if not db.execute("UPDATE xl_mem_ask SET state='doing' WHERE id=? AND state='asked'", (ident,)).rowcount:
                continue
        args = {}
        try:
            args = json.loads(raw)
            if args.get("tool") == "tidy":  # 她自己整理記憶：同一條路送過來
                import xl_tidy  # noqa: PLC0415
                text, ok = await xl_tidy.run(webui, args)
            elif args.get("tool"):
                doer = OTHERS.get(args["tool"])
                text, ok = await doer(args) if doer else ("現在沒有開，沒做成。", False)
            else:
                text, ok = await _run(db, webui, args, owner=owner)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_forget: change failed (%s)", type(exc).__name__)
            how = "不確定有沒有做成。" if args.get("tool") in OTHERS else "不確定改了沒有；用 find 看現在的內容。"
            text, ok = f"出錯了（{type(exc).__name__}），{how}", False
        with db:
            db.execute("UPDATE xl_mem_ask SET state='done', ok=?, result=? WHERE id=?", (int(ok), text, ident))
    if db.execute("SELECT 1 FROM xl_mem_ask WHERE at < ? LIMIT 1", (time.time() - KEEP,)).fetchone():
        with db:
            db.execute("DELETE FROM xl_mem_ask WHERE at < ?", (time.time() - KEEP,))
    return len(rows)


async def loop(db, webui):
    init(db)
    with db:  # 上次關機時做到一半的：不知道成了沒有，照實說，不重做
        db.execute("UPDATE xl_mem_ask SET state='done', ok=0, result='做到一半重開了，不確定改了沒有；用 find 看現在的內容。' "
                   "WHERE state='doing'")
        db.execute("UPDATE xl_mem_ask SET state='dropped' WHERE state='asked'")
    while True:
        try:
            await serve_once(db, webui)
        except Exception as exc:  # noqa: BLE001 - 下一輪再試
            LOG.warning("xl_forget loop (%s)", type(exc).__name__)
        await asyncio.sleep(EVERY)

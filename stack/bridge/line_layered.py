"""layered 核心模式（確定性 L2，0 次 LLM）。

- L2 由 Python 照固定順序組裝，裝到 l2_tokens 為止：身分與界線（profile、他在設定頁手寫的、鎖住的槽）→
  現行單值槽（每槽一行現值）→ 約定與偏好（重要度＋穩定度）→ hub 升級候選（很像閒聊、平常撈不到的；可關）→
  重要度 3、2 補滿。放不下的那行跳過，不截斷。
- 只收帳本有效、有出處（source level ≥1；開關 l2_unsourced 開著時沒出處的也收）、沒標 elapsed、不是被槽取代的舊值、不是技術、不像金鑰的記憶。
  內容以帳本（memory_validity 現行版本）為準；讀回的內容不一樣時照帳本並記 log。
- 每行的 memory_id 存在版本的 line_sources（[{section, text, ids}]），可以用 line_facts.evidence_of 追回原話；
  不寫進提示詞本身（UUID 很佔 token）。
- 版本存在 core_versions（mode='layered'，active 永遠 0、改用 l2_active 指標），all 模式的版本完全不受影響。
  每天最多換一版（保護 prompt cache）；夜間換版，白天只走 delta。設定改了可以當天重建一次。一鍵退回上一版。
- 影子模式（core_mode=all 時）：每輪另算一份 L2，只記數字和 id 到 l2_shadow，不改回覆、不存正文。

"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time

import line_embed

LOG = logging.getLogger("line_layered")

# name: (設定頁標題, 預設)；存成 inner_settings 的 k_sw_<name>
SWITCHES = {
    "l2_slot_block": ("L2 槽區塊：住哪、工作這類單值狀態獨立一段，每槽一行現值", True),
    "l2_hub_promote": ("L2 hub 升級：很像閒聊、平常撈不太到的記憶直接放進 L2（門檻在下面的數字）", True),
    "dedupe_by_id": ("id 級去重：L2 已經帶的記憶，每輪另外撈（相關記憶、舊說法、舊對話）時不再重複帶", True),
    # 早先存的、網頁上直接改的沒有原話，但裡面有重要的身分和偏好；
    # 開著就跟其他記憶一樣排隊搶 L2 預算，標註照出處程度（0 → [只記得有這回事]），不回填出處
    "l2_unsourced": ("沒有原話的舊記憶也常駐：標「只記得有這回事」，跟其他記憶一起排 L2 的位子；關掉就只放有出處的，沒出處的聊到才撈", True),
}
_on = {name: default for name, (_, default) in SWITCHES.items()}

SECTION_IDENTITY = "關於你（固定資料與界線）"
SECTION_SLOTS = "現在的狀態（每項只有一個答案）"
SECTION_STABLE = "約定與偏好"
SECTION_HUB = "常提到的事"
SECTION_FILL = "其他重要的事"
SECTION_ORDER = (SECTION_IDENTITY, SECTION_SLOTS, SECTION_STABLE, SECTION_HUB, SECTION_FILL)
DELTA_SECTION = "這幾天新記下的"
SHADOW_KEEP = 300  # l2_shadow 只留最近幾列
HUB_LIST = 20      # 版本裡記幾個 hub 候選給設定頁看名單（含沒升級的）
MANUAL_CHANNELS = ("panel", "manual")
SCHEMA = """
CREATE TABLE IF NOT EXISTS l2_shadow (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT NOT NULL, version_id INTEGER,
    tokens INTEGER, ids TEXT, hub TEXT, stats TEXT);
"""
_skip = {}  # {(版本 id, 設定指紋, 日期): True}：同一天確定不換版的組合，不用每輪重組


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
    """設定頁：sw_<開關>。回傳給使用者看的一句話。"""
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


# ---- 小工具 ------------------------------------------------------------------------------
def _sec(value):
    try:
        value = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return value / 1000 if value > 100000000000 else value


def _day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _digest(text):
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]


def _stamp(memory):
    return max(_sec(memory.get("created_at")), _sec(memory.get("updated_at")))


def _numbers():
    import line_memcheck
    return {name: line_memcheck.number(name)
            for name in ("l2_tokens", "l2_min_sources", "l2_ident_pct", "l2_hub_mu", "l2_hub_items")}


def fingerprint(now):
    """影響 L2 內容的設定；變了才允許當天重建。"""
    import line_context
    import line_slots
    payload = [_numbers(), on("l2_slot_block"), on("l2_hub_promote"), on("l2_unsourced"), line_slots.slots_on(),
               [(s["key"], s["label"]) for s in line_slots.slot_defs(enabled_only=True)],
               bool(line_context.CERTAINTY), time.localtime(now).tm_year]
    import line_memreuse  # 關鍵事實會改 L2 內容
    if line_memreuse.on("critical_keep"):
        payload.append(["critical_keep", "importance"])
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()[:16]


# ---- 帳本 ---------------------------------------------------------------------------------
def ledger(db):
    """{memory_id: 現行版本內容}（帳本有效＝invalid_at 為空的最新版本）。"""
    out = {}
    for mid, content in db.execute("SELECT memory_id, content FROM memory_validity WHERE invalid_at IS NULL "
                                   "ORDER BY version"):
        out[mid] = content
    return out


def _manual_ids(db):
    """現行版本是他在設定頁或明說要記住的（channel panel／manual）。"""
    return {row[0] for row in db.execute(
        "SELECT DISTINCT v.memory_id FROM memory_validity v JOIN memory_source s ON s.version = v.version "
        f"WHERE v.invalid_at IS NULL AND s.channel IN ({','.join('?' * len(MANUAL_CHANNELS))})", MANUAL_CHANNELS)}


def stability(db):
    """穩定度＝不同日期的出處數（同一條記憶在幾個不同的日子被說過；系統補的無出處不算）。"""
    out = {}
    for mid, when in db.execute("SELECT memory_id, COALESCE(said_at, ts) FROM memory_source "
                                "WHERE speaker IS NOT NULL AND speaker != 'none'"):
        out.setdefault(mid, set()).add(_day(_sec(when)))
    return {mid: len(days) for mid, days in out.items()}


def source_msg_ids(db, ids):
    """L2 記憶現行版本的原話訊息 id（related 用來排除同一則舊對話）。"""
    ids = list(ids or ())
    out = set()
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        out |= {row[0] for row in db.execute(
            "SELECT DISTINCT s.msg_id FROM memory_validity v JOIN memory_source s ON s.version = v.version "
            f"WHERE v.invalid_at IS NULL AND s.msg_id IS NOT NULL AND v.memory_id IN ({','.join('?' * len(chunk))})",
            chunk)}
    return out


def eligible(ctx, memories):
    """能進 L2 的記憶 {id: 記憶（內容換成帳本現行版本）} 和排除原因的計數。"""
    import line_context
    import line_facts
    import line_memcheck
    import line_nightly
    import line_slots
    db = ctx.db
    notes = {"not_in_ledger": 0, "ledger_only": 0, "mismatch": 0, "unsourced": 0, "elapsed": 0,
             "superseded_slot": 0, "technical": 0, "secret": 0}
    book = ledger(db)
    levels = line_facts.source_levels(db)
    gone = {mid for mid, v in line_slots.statuses(db).items() if v["status"] == "elapsed"}
    current_slot_ids = {row["memory_id"] for row in line_slots.currents(db).values() if row.get("memory_id")}
    old_slot_ids = {row[0] for row in db.execute(
        "SELECT DISTINCT memory_id FROM memory_slot WHERE state != 'current' AND memory_id IS NOT NULL")}
    old_slot_ids -= current_slot_ids
    pool, seen = {}, set()
    for memory in memories or []:
        mid = memory.get("id")
        if not mid:
            continue
        seen.add(mid)
        if mid not in book or book[mid] is None:
            notes["not_in_ledger"] += 1
            continue
        content = book[mid]
        if " ".join((content or "").split()) != " ".join((memory.get("content") or "").split()):
            notes["mismatch"] += 1
            LOG.info("layered: memory %s read back differs from ledger; ledger wins", mid)
            memory = dict(memory, content=content)
        if levels.get(mid, 0) < 1 and not on("l2_unsourced"):
            notes["unsourced"] += 1
            continue
        if mid in gone:
            notes["elapsed"] += 1
            continue
        if mid in old_slot_ids:
            notes["superseded_slot"] += 1
            continue
        if line_context.kind(memory) == "technical":
            notes["technical"] += 1
            continue
        if line_nightly.SECRET.search(content or ""):
            notes["secret"] += 1
            continue
        if line_memcheck.blank(content):  # 內容是空的不進 L2（只是不放，帳本和記憶都不動）
            notes["blank"] = notes.get("blank", 0) + 1
            continue
        pool[mid] = memory
    notes["ledger_only"] = sum(1 for mid in book if mid not in seen)
    if notes["ledger_only"]:  # 帳本有效、讀回沒有（網頁上剛刪、或還沒寫到）：不放，刪除要馬上生效
        LOG.info("layered: %d ledger-valid memories missing from read-back; left out", notes["ledger_only"])
    return pool, notes


def hub_candidates(ctx, pool):
    """[(id, μ)]，μ＝跟閒聊句庫平均向量的 cos（hub 抑制同一份統計）；向量模型不在就 None。只在夜間算。"""
    embedder = getattr(ctx, "embedder", None)
    if not embedder or not getattr(embedder, "available", lambda: False)() or not pool:
        return None
    try:
        items = list(pool.values())
        vectors = ctx._passage_vectors(items)
    except Exception as exc:  # noqa: BLE001 - hub 升級只是加分項
        LOG.warning("layered hub skipped (%s)", type(exc).__name__)
        return None
    if not vectors:
        return None
    out = []
    for memory in items:
        vec = vectors.get(memory["id"])
        if vec is None:
            continue
        digest = line_embed.digest(memory.get("content"))
        stats = ctx._hub_stats(digest, vec)
        if stats:
            out.append((memory["id"], float(stats[0])))
    out.sort(key=lambda p: (-p[1], str(p[0])))
    return out


# ---- 組裝 ---------------------------------------------------------------------------------
def compose(sources):
    """[{section, text, ids}] → 提示詞文字（段落照 SECTION_ORDER，段內照放進來的順序）。"""
    parts = []
    for section in SECTION_ORDER + tuple(s for s in dict.fromkeys(e.get("section") for e in sources)
                                         if s not in SECTION_ORDER):
        lines = [e["text"] for e in sources if e.get("section") == section]
        if lines:
            parts.append(f"## {section}\n" + "\n".join(lines))
    return "\n\n".join(parts)


def assemble(ctx, pool, now, hub=None):
    """照固定的順序裝 L2，回傳 {text, sources, ids, tokens, hub}。估算 token 一定 ≤ l2_tokens。"""
    import line_context
    import line_memreuse
    import line_memory
    import line_slots
    db = ctx.db
    nums = _numbers()
    budget = nums["l2_tokens"]
    importance = ctx.importance_of()
    stab = stability(db)
    if on("l2_unsourced"):
        # 沒有原話的舊記憶（早先存的、網頁上直接改的）在穩定度上算「說過一次」（它存在的那一天），
        # 才能跟只說過一次的記憶一起排「約定與偏好」；不然穩定度 0 永遠進不了那段，只剩最後的補滿。
        # 只影響排序，出處照舊是「沒有」（不回填、不猜；標註照樣是 [只記得有這回事]）。
        import line_facts
        levels = line_facts.source_levels(db)
        for mid in pool:
            if levels.get(mid, 0) < 1:
                stab.setdefault(mid, 1)
    manual = _manual_ids(db)
    slots_cur = line_slots.currents(db) if line_slots.slots_on() else {}
    defs = line_slots.slot_map()
    slot_block = on("l2_slot_block") and line_slots.slots_on()
    locked_ids = {row["memory_id"] for k, row in slots_cur.items()
                  if k in defs and row.get("locked") and row.get("memory_id")}
    sources, taken = [], set()
    used = 0
    heads = set()
    spent = {}  # 每段用掉多少（含段標題）

    def head_cost(section):
        return line_memory.estimate_tokens(f"## {section}")

    def put(section, text, ids, cap=None, keep=0):
        """裝得下才放：總數 ≤ budget－keep（keep＝替後面的段留的位子），這一段 ≤ cap。"""
        nonlocal used
        cost = line_memory.estimate_tokens(text)
        head = 0 if section in heads else head_cost(section)
        if used + cost + head > budget - keep:
            return False
        if cap is not None and spent.get(section, 0) + cost + head > cap:
            return False
        sources.append({"section": section, "text": text, "ids": list(ids)})
        heads.add(section)
        used += cost + head
        spent[section] = spent.get(section, 0) + cost + head
        taken.update(ids)
        return True

    def line(memory):
        return ctx._line(memory, line_context.kind(memory), now=now)

    def imp(mid):
        return importance.get(mid, 2)

    # 2 先算好：現行單值槽每槽一行現值（鎖住的先），位子先留著，身分資料再多也擠不掉
    slot_lines = []
    if slot_block:
        order = sorted(defs, key=lambda k: (0 if (slots_cur.get(k) or {}).get("locked") else 1,
                                            list(defs).index(k)))
        for key in order:
            row = slots_cur.get(key)
            mid = (row or {}).get("memory_id")
            if not row or not mid or mid not in pool or any(mid == m for _t, m in slot_lines):
                continue
            since = time.localtime(_sec(row.get("valid_at"))) if row.get("valid_at") else None
            text = f"- {defs[key]['label']}：{' '.join(str(row['value']).split())}" + \
                (f"（{since.tm_year}/{since.tm_mon} 起）" if since else "")
            slot_lines.append((text, mid))
    slot_ids = {mid for _t, mid in slot_lines}
    reserve = (head_cost(SECTION_SLOTS) + sum(line_memory.estimate_tokens(t) for t, _m in slot_lines)
               if slot_lines else 0)
    reserve = min(reserve, budget)
    # 1. 身分與界線（最多佔 l2_ident_pct %；槽那幾行的記憶留給槽區塊）
    ident = [m for m in pool.values() if m["id"] not in slot_ids
             and (line_context.kind(m) == "profile" or m["id"] in manual
                  or (not slot_block and m["id"] in locked_ids))]
    ident.sort(key=lambda m: (0 if line_context.kind(m) == "profile" else 1, -imp(m["id"]), _stamp(m), str(m["id"])))
    ident_cap = budget * nums["l2_ident_pct"] // 100
    # 她標成最重要的（3）最先放、不受身分段比例上限（總 token 上限照算）
    critical = [m for m in pool.values() if m["id"] not in slot_ids and line_memreuse.is_critical(imp(m["id"]))]
    critical.sort(key=lambda m: (-imp(m["id"]), _stamp(m), str(m["id"])))
    for memory in critical[:line_context.CRITICAL_MAX]:
        put(SECTION_IDENTITY, line(memory), [memory["id"]], keep=reserve)
    for memory in ident:
        if memory["id"] in taken:
            continue
        put(SECTION_IDENTITY, line(memory), [memory["id"]], cap=ident_cap, keep=reserve)
    # 2. 槽區塊
    for text, mid in slot_lines:
        put(SECTION_SLOTS, text, [mid])
    # 3. 約定與偏好：重要度、穩定度（不同日期的出處數），再看新舊
    stable = [m for m in pool.values() if m["id"] not in taken
              and line_context.kind(m) in ("agreement", "preference")
              and stab.get(m["id"], 0) >= nums["l2_min_sources"]]
    stable.sort(key=lambda m: (-imp(m["id"]), -stab.get(m["id"], 0), -_stamp(m), str(m["id"])))
    for memory in stable:
        put(SECTION_STABLE, line(memory), [memory["id"]])
    # 4. hub 升級候選
    hub_rows = []
    if hub:
        bar = nums["l2_hub_mu"] / 1000.0
        promoted = 0
        for mid, mu in hub:
            if mu < bar or mid not in pool:
                continue
            ok = False
            if on("l2_hub_promote") and promoted < nums["l2_hub_items"] and mid not in taken:
                ok = put(SECTION_HUB, line(pool[mid]), [mid])
                promoted += 1 if ok else 0
            if len(hub_rows) < HUB_LIST:
                hub_rows.append([mid, round(mu, 4), 1 if ok else 0])
    # 5. 重要度 3、2 補滿（沒打分的當 2）
    rest = [m for m in pool.values() if m["id"] not in taken and imp(m["id"]) >= 2]
    rest.sort(key=lambda m: (-imp(m["id"]), -_stamp(m), str(m["id"])))
    for memory in rest:
        put(SECTION_FILL, line(memory), [memory["id"]])
    text = compose(sources)
    return {"text": text, "sources": sources, "ids": sorted(taken), "tokens": line_memory.estimate_tokens(text),
            "hub": hub_rows}


# ---- 版本 ---------------------------------------------------------------------------------
_COLS = ("id", "ts", "text", "ids", "digest", "source_digests", "line_sources", "l2_cfg", "l2_hub", "l2_tokens")


def _has_columns(db):
    cols = {row[1] for row in db.execute("PRAGMA table_info(core_versions)")}
    return "l2_active" in cols


def active(db):
    try:
        row = db.execute(f"SELECT {', '.join(_COLS)} FROM core_versions WHERE l2_active=1 AND mode='layered' "
                         "ORDER BY id DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    return dict(zip(_COLS, row)) if row else None


def _meta(db, key, default=None):
    try:
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return row[0] if row else default


def _set_meta(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(value)))


def save_version(db, built, digests, cfg, now):
    text = built["text"]
    with db:
        db.execute("UPDATE core_versions SET l2_active=0 WHERE l2_active=1")
        return db.execute(
            "INSERT INTO core_versions (ts, mode, chars, ids, text, digest, active, source_digests, line_sources, "
            "rolled_back, l2_active, l2_cfg, l2_hub, l2_tokens) VALUES (?, 'layered', ?, ?, ?, ?, 0, ?, ?, 0, 1, ?, ?, ?)",
            (int(now), len(text), json.dumps(built["ids"]), text, hashlib.sha256(text.encode()).hexdigest(),
             json.dumps(digests, sort_keys=True, ensure_ascii=False),
             json.dumps(built["sources"], ensure_ascii=False), cfg,
             json.dumps(built.get("hub") or []), int(built["tokens"]))).lastrowid


def ensure_version(ctx, pool, now, *, night=False, hub=None):
    """目前使用中的 L2 版本（dict）；需要時換一版。換版規則：
    - 每天最多一版：今天已經有使用中的版本、設定沒變就不換（夜間也一樣）。
    - 白天不換版（只走 delta）；例外是還沒有任何版本，或設定改了（當天可以重建）。
    - 內容跟使用中那版一樣、或跟曾手動退回的某版一樣就不存；手動退回的那天整天不換。"""
    db = ctx.db
    if not _has_columns(db):
        return None
    cur = active(db)
    cfg = fingerprint(now)
    today = _day(now)
    if cur:
        if _meta(db, "l2_hold_day") == today:
            return cur
        same_cfg = cur.get("l2_cfg") == cfg
        if same_cfg and (not night or _day(cur["ts"]) == today):
            return cur
        if _skip.get((cur["id"], cfg, today)):
            return cur
    built = assemble(ctx, pool, now, hub=hub)
    digest = hashlib.sha256(built["text"].encode()).hexdigest()
    if cur and digest == cur["digest"]:
        if cur.get("l2_cfg") != cfg:  # 設定改了但內容一樣：只更新指紋，免得每輪重組
            with db:
                db.execute("UPDATE core_versions SET l2_cfg=? WHERE id=?", (cfg, cur["id"]))
            cur["l2_cfg"] = cfg
        return cur
    if cur and db.execute("SELECT 1 FROM core_versions WHERE mode='layered' AND rolled_back=1 AND digest=?",
                          (digest,)).fetchone():
        _skip[(cur["id"], cfg, today)] = True
        return cur
    digests = {mid: _digest(m.get("content")) for mid, m in pool.items()}
    save_version(db, built, digests, cfg, now)
    LOG.info("layered core version saved (%d tokens, %d ids)", built["tokens"], len(built["ids"]))
    return active(db)


def rollback(db, now=None):
    """退回上一版 L2（目前這版標 rolled_back=1，免得隔晚又被同一版換回去；當天不再換版）。回傳給人看的一句話。"""
    if not _has_columns(db):
        return "還沒有 L2 版本。"
    cur = active(db)
    if not cur:
        return "還沒有 L2 版本。"
    prev = db.execute("SELECT id, ts FROM core_versions WHERE mode='layered' AND id < ? ORDER BY id DESC LIMIT 1",
                      (cur["id"],)).fetchone()
    if not prev:
        return "已經是最早的一版了。"
    with db:
        db.execute("UPDATE core_versions SET l2_active=0, rolled_back=1 WHERE id=?", (cur["id"],))
        db.execute("UPDATE core_versions SET l2_active=1, rolled_back=0 WHERE id=?", (prev[0],))
        _set_meta(db, "l2_hold_day", _day(now if now is not None else time.time()))
    return f"L2 退回 {time.strftime('%m/%d %H:%M', time.localtime(prev[1]))} 那一版。"


def render(ctx, row, pool, now):
    """把使用中的版本照原文帶出來；任何一行的 id 已經不合格或內容變了，那行即時拿掉（刪除馬上生效）。
    回傳 (L2 文字, L2 id 集合, delta 文字, delta id 集合)。delta＝版本之後新記下或改過、又不在 L2 的。"""
    import line_context
    try:
        sources = json.loads(row.get("line_sources") or "[]")
        old = json.loads(row.get("source_digests") or "{}")
    except ValueError:
        sources, old = [], {}
    now_dig = {mid: _digest(m.get("content")) for mid, m in pool.items()}
    kept, dropped = [], 0
    for entry in sources if isinstance(sources, list) else []:
        ids = [i for i in (entry.get("ids") or []) if i]
        if ids and all(i in pool and now_dig[i] == old.get(i) for i in ids):
            kept.append(entry)
        else:
            dropped += 1
    if dropped:
        LOG.info("layered: %d L2 lines dropped (memory changed or no longer eligible)", dropped)
    text = compose(kept)
    l2_ids = {i for e in kept for i in e.get("ids") or []}
    importance = ctx.importance_of()
    fresh = [m for mid, m in pool.items() if mid not in l2_ids and (mid not in old or old[mid] != now_dig[mid])]
    fresh.sort(key=lambda m: (-importance.get(m["id"], 2), -_stamp(m), str(m["id"])))
    lines, delta_ids, used = [], set(), 0
    for memory in fresh:
        line = ctx._line(memory, line_context.kind(memory), now=now)
        if used + len(line) + 1 > line_context.DELTA_CHARS:
            continue  # 放不下的照樣在召回裡找得到（不在 L2 的 id 集合裡）
        lines.append(line)
        delta_ids.add(memory["id"])
        used += len(line) + 1
    return text, l2_ids, "\n".join(lines), delta_ids


def core(ctx, memories, now, *, night=False, hub=None):
    """layered 的核心區：(L2 文字, delta 文字, L2∪delta 的 id 集合, 版本 dict)。"""
    pool, _notes = eligible(ctx, memories)
    row = ensure_version(ctx, pool, now, night=night, hub=hub)
    if not row:
        built = assemble(ctx, pool, now)
        return built["text"], "", set(built["ids"]), None
    text, ids, delta, delta_ids = render(ctx, row, pool, now)
    return text, delta, ids | delta_ids, row


async def nightly(ctx, memories, now):
    """夜間換版（shadow 跟 layered 都存，hub 候選只在這裡算）。回傳只有數字的報告。"""
    import asyncio
    # 跟 version_core 一樣先讀最新的出處程度：L2 每行的 [大概記得] 這類標註在換版時就定了、整天不變，
    # 用舊的（上一輪對話時讀的）或根本沒讀過（bridge 剛重啟、夜間先跑）會讓白天新記的標錯、或整份沒有標註。
    refresh = getattr(ctx, "refresh_levels", None)
    if refresh is not None:
        refresh()
    pool, notes = eligible(ctx, memories)
    hub = await asyncio.to_thread(hub_candidates, ctx, pool)
    before = active(ctx.db)
    row = ensure_version(ctx, pool, now, night=True, hub=hub)
    if not row:
        return None
    changed = not before or before["id"] != row["id"]
    return {"version": row["id"], "changed": changed, "pool": len(pool),
            "excluded": {k: v for k, v in notes.items() if v}}


# ---- 影子 ---------------------------------------------------------------------------------
def shadow(ctx, memories, pinned, recall_ids, now, kind="turn"):
    """core_mode=all 時另算一份 L2 記下來（不改回覆）：token 數、id 清單、跟 all 的差異。只存數字和 id。"""
    import line_context
    import line_memory
    db = ctx.db
    text, delta, ids, row = core(ctx, memories, now)
    all_lines = [ln for ln in (pinned or "").splitlines() if ln.startswith("- ")]
    pool_ids = {m["id"] for m in memories or [] if m.get("id") and line_context.kind(m) != "technical"}
    recall_ids = {str(i) for i in recall_ids or ()}
    stats = {"all_count": len(all_lines), "all_tokens": line_memory.estimate_tokens(pinned or ""),
             "l2_count": len(ids), "l2_tokens": line_memory.estimate_tokens(text),
             "delta_tokens": line_memory.estimate_tokens(delta), "pool": len(pool_ids),
             "not_in_l2": len(pool_ids - ids), "recall": len(recall_ids),
             "recall_in_l2": len(recall_ids & {str(i) for i in ids}),
             "l2_msg_ids": len(source_msg_ids(db, ids))}
    hub = (row or {}).get("l2_hub") if row else None
    with db:
        db.execute("INSERT INTO l2_shadow (ts, kind, version_id, tokens, ids, hub, stats) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (int(now), kind, (row or {}).get("id"), stats["l2_tokens"] + stats["delta_tokens"],
                    json.dumps(sorted(ids)), hub, json.dumps(stats)))
        db.execute("DELETE FROM l2_shadow WHERE id <= (SELECT MAX(id) FROM l2_shadow) - ?", (SHADOW_KEEP,))
    return stats


def shadow_summary(db, limit=50):
    """設定頁：最近幾輪影子統計的平均。"""
    try:
        rows = db.execute("SELECT stats FROM l2_shadow ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    except sqlite3.Error:
        return None
    stats = []
    for (raw,) in rows:
        try:
            stats.append(json.loads(raw or "{}"))
        except ValueError:
            continue
    if not stats:
        return None
    keys = ("all_tokens", "l2_tokens", "delta_tokens", "all_count", "l2_count", "recall", "recall_in_l2")
    return {"turns": len(stats), **{k: round(sum(float(s.get(k) or 0) for s in stats) / len(stats), 1) for k in keys}}


# ---- 設定頁 -------------------------------------------------------------------------------
def panel_state(db, sender, context=None):
    apply(db, sender)
    import line_context
    out = {"switches": [[k, label, _on[k]] for k, (label, _d) in SWITCHES.items()],
           "mode": line_context.CORE_MODE, "version": None, "shadow": None, "hub": []}
    facts_db = getattr(context, "db", None)
    if facts_db is None or not getattr(context, "_layered_enabled", False):
        return out
    try:
        row = active(facts_db)
        count = facts_db.execute("SELECT COUNT(*) FROM core_versions WHERE mode='layered'").fetchone()[0] \
            if _has_columns(facts_db) else 0
        if row:
            hub_raw = (row.get("l2_hub"), row.get("l2_tokens"))
            try:
                sources = json.loads(row.get("line_sources") or "[]")
            except ValueError:
                sources = []
            out["version"] = {"id": row["id"], "at": time.strftime("%m/%d %H:%M", time.localtime(row["ts"])),
                              "tokens": hub_raw[1], "count": count,
                              "lines": len(sources), "text": row.get("text") or "",
                              "ids": [[e.get("section"), ",".join(e.get("ids") or [])] for e in sources][:200]}
            try:
                hub = json.loads(hub_raw[0] or "[]")
            except ValueError:
                hub = []
            texts = {i: e.get("text") for e in sources for i in e.get("ids") or []}
            out["hub"] = [{"id": r[0], "mu": r[1], "promoted": bool(r[2]), "text": texts.get(r[0]) if r[2] else None}
                          for r in hub if isinstance(r, list) and len(r) >= 3]
        out["shadow"] = shadow_summary(facts_db)
    except Exception:  # noqa: BLE001 - 設定頁不能因為帳本讀不到就整頁壞掉
        LOG.warning("layered panel state unavailable")
    return out


def panel_act(db, sender, context, name, value):
    """k_<name>：sw_<開關>；rollback 退回上一版 L2（改帳本 ctx.db）。"""
    if name == "rollback":
        facts_db = getattr(context, "db", None)
        if facts_db is None:
            return "記憶系統沒有連上。"
        return rollback(facts_db)
    return set_option(db, sender, name, value)

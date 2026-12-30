"""

- 單值狀態槽（cardinality=single）：住哪、工作、感情狀態…同一時間只有一個值。整理器只提議「哪個槽＋新值」，
  換值由程式做：舊列標 superseded、invalid_at＝新事實的原話時間（不刪）；那條記憶原地更新（舊版本留在 memory_validity）。
  有槽時不再走 keeps()≥0.5「保留一半舊字」那條路（兩條互相矛盾的記憶同時有效就是從那裡來的）。
  暫時的事（出差、借住）整理的她填 fact_kind=temporary，就不換槽、另記一條。
  晚到的舊消息（原話時間比現值舊）只進歷史；使用者手動設的槽（locked）背景不能改，只進待確認。
  沒槽的事實：整理器多填 relation（KEEP／STALE／REPLACE／UNKNOWN），她填 STALE／REPLACE 或 change_kind 就原地換新版本；沒填就兩條並存。
- 雙邊抽取：候選帶 speaker（user／bot／joint）、basis（stated／inferred）、corrected_by_bot。
  他有沒有接受由整理的她判斷；程式只查兩邊的原話真的在不在。bot 類另外存 memory_bot、
  永遠不寫進他的記憶；inferred 先放待確認。
- 過期行程：夜間確定性掃描（0 次 LLM），event_date 已過、他沒說結果的標 elapsed；不改正文、不推論去過了。
  注入時由程式寫「（原訂 11/25，已過 3 天，那天之後沒再聽你說起）」。他之後說去過／沒去成照樣出新版本。

三塊各一個總開關（設定頁兩個面板都有）；資料表照建（空表不影響）。
設定存 inner_settings。
"""
from __future__ import annotations

import datetime
import json
import re
import time

from her_name import HER

# name: (設定頁標題, 預設)
SWITCHES = {
    "slots": ("單值狀態槽：住哪、工作、感情狀態這類同一時間只有一個值，換值時舊的標失效（不刪）", True),
    "bilateral": (f"雙邊抽取：分清楚是你說的、{HER}說的、還是你接受了{HER}的提議", True),
    "elapsed": ("過期行程轉過去式：日期過了、你還沒說結果的，標「那天之後沒再聽你說起」", True),
}
# name: (設定頁標題, 預設, 最小, 最大)
NUMBERS = {
    "elapsed_days": ("過期行程：日期過了幾天內還會帶（超過就不再提）", 30, 1, 365),
    "elapsed_items": ("過期行程：每輪最多帶幾條", 3, 1, 10),
}

# 槽：key 是程式用的代號（英數），其餘可在設定頁改。
DEFAULT_SLOTS = [
    {"key": "residence", "label": "住在哪", "description": "他現在住的城市或區域（不記地址門牌）",
     "update_description": "搬家、說「我現在住…」時換成新的地方"},
    {"key": "household", "label": "跟誰住", "description": "一個人住、跟家人、跟室友或跟伴侶住",
     "update_description": "搬出去、室友搬走、開始同居時換"},
    {"key": "job", "label": "工作", "description": "現在的工作、職稱或公司類型",
     "update_description": "換工作、轉職、升遷改職稱時換"},
    {"key": "work_status", "label": "工作狀態", "description": "在職、待業、找工作中、留職停薪、退休",
     "update_description": "離職、找到工作、復職、退休時換"},
    {"key": "study", "label": "學業", "description": "在讀的學校、科系、年級，或正在上的課程",
     "update_description": "畢業、休學、轉學、換課程時換"},
    {"key": "relationship", "label": "感情狀態", "description": "單身、交往中（對象）、已婚",
     "update_description": "開始交往、分手、結婚、離婚時換"},
    {"key": "main_focus", "label": "最近主要在忙", "description": "目前花最多心力的一件事（專案、考試、比賽）",
     "update_description": "那件事結束或換成另一件時換"},
    {"key": "sleep", "label": "作息", "description": "現在的作息（早睡早起、夜貓、輪班）",
     "update_description": "說作息改了時換"},
    {"key": "diet", "label": "飲食方式", "description": "正在做的飲食方式（減醣、吃素、斷食、增肌）",
     "update_description": "開始或停止某種飲食方式時換"},
    {"key": "health", "label": "身體狀況", "description": "目前主要在處理的病痛或療程",
     "update_description": "病好了、換療程、出新狀況時換"},
    {"key": "exercise", "label": "運動習慣", "description": "現在固定做的運動",
     "update_description": "開始、停止或換運動時換"},
    {"key": "commute", "label": "通勤方式", "description": "平常怎麼上班上學（騎車、捷運、開車）",
     "update_description": "說改搭別的時換"},
    {"key": "vehicle", "label": "代步工具", "description": "他自己的機車或汽車",
     "update_description": "換車、賣掉時換"},
    {"key": "phone", "label": "手機", "description": "現在用的手機",
     "update_description": "換手機時換"},
    {"key": "smoke_drink", "label": "菸酒", "description": "抽菸、喝酒的現況（戒菸中也算）",
     "update_description": "開始戒、戒成功、又開始時換"},
    {"key": "hobby_now", "label": "最近迷上的", "description": "最近正在追的劇、遊戲或新嗜好",
     "update_description": "說迷上別的、或不玩了時換"},
    {"key": "next_trip", "label": "下一趟旅行", "description": "下一個排好的旅行（地點、日期）",
     "update_description": "改地點、改日期或取消時換"},
    {"key": "weight_goal", "label": "體重目標", "description": "他說的體重目標或目前在減／增重的狀態",
     "update_description": "目標改了或達成時換"},
]
KEY_RE = re.compile(r"[a-z][a-z0-9_]{1,30}")
MAX_SLOTS = 30

_on = {name: default for name, (_, default) in SWITCHES.items()}
_numbers = {name: default for name, (_, default, _lo, _hi) in NUMBERS.items()}
_slots = [dict(s, enabled=True) for s in DEFAULT_SLOTS]


def slots_on():
    return _on["slots"]


def bilateral_on():
    return _on["bilateral"]


def elapsed_on():
    return _on["elapsed"]


def number(name):
    return _numbers.get(name, NUMBERS[name][1])


def slot_defs(enabled_only=False):
    return [dict(s) for s in _slots if s.get("enabled", True) or not enabled_only]


def slot_map():
    return {s["key"]: s for s in slot_defs(enabled_only=True)}


# ---- 設定（inner_settings） ---------------------------------------------------------
def _parse_slots(raw):
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw.strip() else None
    except ValueError:
        data = None
    if not isinstance(data, list):
        return None
    out, seen = [], set()
    for item in data[:MAX_SLOTS]:
        if not isinstance(item, dict) or not KEY_RE.fullmatch(str(item.get("key") or "")):
            continue
        key = item["key"]
        if key in seen:
            continue
        seen.add(key)
        out.append({"key": key, "label": str(item.get("label") or key)[:20],
                    "description": str(item.get("description") or "")[:120],
                    "update_description": str(item.get("update_description") or "")[:120],
                    "enabled": bool(item.get("enabled", True))})
    return out


def apply(db, sender):
    """從 inner_settings 讀回開關、數字和槽清單（line_style.apply_guards 每輪會叫）。沒設定過就用預設；
    退役的設定（slot_w_*、temp_guard、echo_pct、bot_origin_pct）舊值還在庫裡，不讀。"""
    import line_inner
    for name, (_, default) in SWITCHES.items():
        value = line_inner.setting(db, sender, f"slot_sw_{name}", "on" if default else "off")
        _on[name] = value == "on"
    for name, (_, default, low, high) in NUMBERS.items():
        try:
            value = int(float(str(line_inner.setting(db, sender, f"slot_n_{name}", default))))
        except (TypeError, ValueError):
            value = default
        _numbers[name] = value if low <= value <= high else default
    global _slots
    _slots = _parse_slots(line_inner.setting(db, sender, "slot_defs", "")) or [dict(s, enabled=True) for s in DEFAULT_SLOTS]


def _save_slots(db, sender):
    import line_inner
    line_inner.set_setting(db, sender, "slot_defs", json.dumps(_slots, ensure_ascii=False))


def set_option(db, sender, name, value):
    """設定頁：sw_<開關>、n_<數字>、def_<槽>、enable_<槽>、add、reset。回傳給使用者看的一句話。"""
    import line_inner
    global _slots
    if name.startswith("sw_") and name[3:] in SWITCHES:
        key = name[3:]
        on = value in (True, "true", "on", 1, "1")
        _on[key] = on
        line_inner.set_setting(db, sender, f"slot_sw_{key}", "on" if on else "off")
        return f"{SWITCHES[key][0].split('：')[0]}{'打開' if on else '關掉'}了。"
    if name.startswith("n_") and name[2:] in NUMBERS:
        key = name[2:]
        label, default, low, high = NUMBERS[key]
        try:
            got = default if value in (None, "", "default") else int(float(str(value).strip()))
        except (TypeError, ValueError):
            got = None
        if got is None or not low <= got <= high:
            return f"{label}：要填 {low}～{high} 的整數。"
        _numbers[key] = got
        line_inner.set_setting(db, sender, f"slot_n_{key}", str(got))
        return f"{label}：存好了（{got}）。"
    if name.startswith("def_"):
        key = name[4:]
        slot = next((s for s in _slots if s["key"] == key), None)
        if slot is None:
            return "找不到這個槽。"
        parts = [p.strip() for p in re.split(r"[｜|]", str(value or ""))]
        if len(parts) < 3 or not parts[0]:
            return "格式：名稱｜說明｜什麼時候換（用｜隔開）。"
        slot.update(label=parts[0][:20], description=parts[1][:120], update_description=parts[2][:120])
        _save_slots(db, sender)
        return f"「{slot['label']}」存好了。"
    if name.startswith("enable_"):
        key = name[7:]
        slot = next((s for s in _slots if s["key"] == key), None)
        if slot is None:
            return "找不到這個槽。"
        slot["enabled"] = value in (True, "true", "on", 1, "1")
        _save_slots(db, sender)
        return f"「{slot['label']}」{'開始用' if slot['enabled'] else '先不用'}了。"
    if name == "add":
        parts = [p.strip() for p in re.split(r"[｜|]", str(value or ""))]
        if len(parts) < 4 or not KEY_RE.fullmatch(parts[0]) or not parts[1]:
            return "格式：代號（英文小寫）｜名稱｜說明｜什麼時候換。"
        if any(s["key"] == parts[0] for s in _slots):
            return "這個代號已經有了。"
        if len(_slots) >= MAX_SLOTS:
            return f"最多 {MAX_SLOTS} 個槽。"
        _slots.append({"key": parts[0], "label": parts[1][:20], "description": parts[2][:120],
                       "update_description": parts[3][:120], "enabled": True})
        _save_slots(db, sender)
        return f"加了「{parts[1]}」。"
    if name == "reset":
        _slots = [dict(s, enabled=True) for s in DEFAULT_SLOTS]
        _save_slots(db, sender)
        return "槽清單改回預設了（已經記下的值不受影響）。"
    return "不認得這個設定。"


# ---- 文字小工具 ------------------------------------------------------------------
def _key(text):
    return "".join(c for c in (text or "").casefold() if c.isalnum())


def _grams(text):
    k = _key(text)
    return {k[i:i + 2] for i in range(len(k) - 1)} or ({k} if k else set())


def overlap(a, b):
    """a 的二字詞有幾成出現在 b 裡（0～1）。"""
    grams = _grams(a)
    if not grams:
        return 0.0
    kb = _key(b)
    return sum(1 for g in grams if g in kb) / len(grams)


def same_value(a, b):
    return _key(a) == _key(b)


# ---- 槽的資料表（ctx.db） ------------------------------------------
_SLOT_COLS = ("id", "slot_key", "memory_id", "value", "valid_at", "invalid_at", "superseded_by", "state",
              "evidence", "msg_id", "speaker", "locked", "ts")


def _row(row):
    return dict(zip(_SLOT_COLS, row)) if row else None


def current(db, key):
    return _row(db.execute(f"SELECT {', '.join(_SLOT_COLS)} FROM memory_slot WHERE slot_key=? AND state='current' "
                           "ORDER BY id DESC LIMIT 1", (key,)).fetchone())


def currents(db):
    out = {}
    for row in db.execute(f"SELECT {', '.join(_SLOT_COLS)} FROM memory_slot WHERE state='current' ORDER BY id"):
        item = _row(row)
        out[item["slot_key"]] = item
    return out


def history(db, key, limit=20):
    return [_row(r) for r in db.execute(f"SELECT {', '.join(_SLOT_COLS)} FROM memory_slot WHERE slot_key=? "
                                        "AND state != 'current' ORDER BY COALESCE(valid_at, ts) DESC, id DESC LIMIT ?",
                                        (key, int(limit)))]


def set_current(db, key, value, memory_id, *, valid_at=None, evidence=None, msg_id=None, speaker="user", locked=0,
                now=None):
    """新值成為現值；舊的現值標 superseded、invalid_at＝新值的 valid_at（原話時間），不刪。回傳新列 id。"""
    now = int(now or time.time())
    valid_at = int(valid_at or now)
    with db:
        new_id = db.execute("INSERT INTO memory_slot (slot_key, memory_id, value, valid_at, state, evidence, msg_id, "
                            "speaker, locked, ts) VALUES (?, ?, ?, ?, 'current', ?, ?, ?, ?, ?)",
                            (key, memory_id, value, valid_at, (evidence or None), msg_id, speaker,
                             1 if locked else 0, now)).lastrowid
        db.execute("UPDATE memory_slot SET state='superseded', invalid_at=?, superseded_by=? "
                   "WHERE slot_key=? AND state='current' AND id != ?", (valid_at, new_id, key, new_id))
    return new_id


def add_history(db, key, value, *, valid_at, invalid_at=None, evidence=None, msg_id=None, speaker="user", now=None):
    """晚到的舊消息：只進歷史（state=history），現值和記憶都不動。"""
    with db:
        return db.execute("INSERT INTO memory_slot (slot_key, memory_id, value, valid_at, invalid_at, state, evidence, "
                          "msg_id, speaker, ts) VALUES (?, NULL, ?, ?, ?, 'history', ?, ?, ?, ?)",
                          (key, value, valid_at, invalid_at, (evidence or None), msg_id, speaker,
                           int(now or time.time()))).lastrowid


def set_lock(db, key, locked):
    with db:
        return db.execute("UPDATE memory_slot SET locked=? WHERE slot_key=? AND state='current'",
                          (1 if locked else 0, key)).rowcount


def slot_of_memory(db, memory_id):
    row = db.execute("SELECT slot_key FROM memory_slot WHERE memory_id=? AND state='current' ORDER BY id DESC LIMIT 1",
                     (memory_id,)).fetchone()
    return row[0] if row else None


def on_panel_edit(db, memory_id, text, now=None):
    """設定頁手動改了某個槽現值那條記憶：新內容成為現值並鎖住（背景整理不能再改，只進待確認）。"""
    if not slots_on() or db is None:
        return None
    key = slot_of_memory(db, memory_id)
    if not key:
        return None
    return set_current(db, key, text, memory_id, evidence=None, speaker="user", locked=1, now=now)


# ---- 夥伴說的另外存 ----------------------------------------------------------------
def add_bot(db, content, *, evidence=None, msg_id=None, said_at=None, reason=None, channel=None, now=None):
    if db.execute("SELECT 1 FROM memory_bot WHERE content=?", (content,)).fetchone():
        return None
    with db:
        return db.execute("INSERT INTO memory_bot (ts, content, evidence, msg_id, said_at, reason, channel) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (int(now or time.time()), content, (evidence or None), msg_id, said_at, reason,
                           channel)).lastrowid


def bot_items(db, limit=20):
    return [dict(zip(("id", "ts", "content", "evidence", "reason"), r)) for r in
            db.execute("SELECT id, ts, content, evidence, reason FROM memory_bot ORDER BY id DESC LIMIT ?",
                       (int(limit),))]


# ---- 過期行程 ------------------------------------------------------------------
def statuses(db):
    return {r[0]: {"status": r[1], "event_date": r[2], "status_at": r[3]}
            for r in db.execute("SELECT memory_id, status, event_date, status_at FROM memory_status")}


def set_status(db, memory_id, status, event_date=None, now=None):
    with db:
        db.execute("INSERT OR REPLACE INTO memory_status (memory_id, status, event_date, status_at) VALUES (?, ?, ?, ?)",
                   (memory_id, status, event_date, int(now or time.time())))


def _today(now):
    return time.strftime("%Y-%m-%d", time.localtime(now if now is not None else time.time()))


def _day_end(date):
    """那天最後一秒（epoch 秒）；日期看不懂回 None。"""
    try:
        return int(time.mktime(time.strptime(f"{date} 23:59:59", "%Y-%m-%d %H:%M:%S")))
    except (ValueError, OverflowError):
        return None


def mark_elapsed(db, memories, now=None):
    """夜間確定性掃描（0 次 LLM）：有 event_date、日期已過、還沒標結果的行程標 elapsed。不改正文。回傳標了幾條。
    跳過：共同經歷（episode，本來就是過去的事）、整理的她標過結果的（status）、那天過了以後他又講過這件事的
    （現行版本的原話時間比那天晚：不能再說「沒聽你說」）。"""
    import line_facts
    if not memories:
        return 0
    today = _today(now)
    meta, known = line_facts.meta(db), statuses(db)
    marked = 0
    for memory in memories:
        mid = memory.get("id")
        date = (meta.get(mid) or {}).get("event_date")
        if (meta.get(mid) or {}).get("fact_kind") == "yearly":  # 生日、紀念日每年都有，不會「過期」
            continue
        if not mid or not date or str(date) >= today:
            continue
        if (known.get(mid) or {}).get("status") in ("elapsed", "done", "cancelled"):
            continue
        if str(memory.get("path") or "").endswith("episodes") or line_facts.newer_than(db, mid, _day_end(date)):
            continue
        set_status(db, mid, "elapsed", str(date), now=now)
        marked += 1
    return marked


def elapsed_rows(db, memories, now=None):
    """要帶的過期行程：(event_date, 已過幾天, 記憶)，新到舊，最多 elapsed_items 條、只看 elapsed_days 天內。"""
    if not memories:
        return []
    now = now if now is not None else time.time()
    today = datetime.date.fromisoformat(_today(now))
    known = statuses(db)
    rows = []
    for memory in memories:
        info = known.get(memory.get("id"))
        if not info or info["status"] != "elapsed" or not info.get("event_date"):
            continue
        try:
            when = datetime.date.fromisoformat(str(info["event_date"]))
        except ValueError:
            continue
        days = (today - when).days
        if 1 <= days <= number("elapsed_days"):
            rows.append((when, days, memory))
    rows.sort(key=lambda r: (r[0], str(r[2].get("id"))), reverse=True)
    return rows[:number("elapsed_items")]


def elapsed_note(when, days):
    return f"（原訂 {when.month}/{when.day}，已過 {days} 天，那天之後沒再聽你說起）"


# ---- 提示詞 -------------------------------------------------------------------------
def prompt_rules():
    """開著的那幾塊才加規則；三個都關就是空字串。"""
    parts = []
    if slots_on() and slot_map():
        lines = "\n".join(f"- {s['key']}（{s['label']}）：{s['description']}；{s['update_description']}"
                          for s in slot_map().values())
        parts.append(
            "單值狀態槽（同一時間只有一個值；換值時舊的由程式標失效、留歷史，你不用把舊內容寫進新條目）：\n"
            f"{lines}\n"
            "他講到上面某個槽「現在」的狀態時，該條多填 slot（槽代號）和 slot_value（新的值，短語，例「台中」）；"
            "content 只寫現在的狀態和日期（例「11/20 搬到台中」），不要寫舊值。current_slots 是各槽目前的值，值沒變就不要再記。\n"
            "只是一陣子、之後會回到原本樣子的狀態，fact_kind 填 temporary、不填 slot（也不要用 replace_id 蓋掉槽的現值）。\n"
            "不屬於任何槽、但跟 saved_memories 某條有關時，填 relation：KEEP（兩條都還成立）、STALE（舊的那條他明說結束了）、"
            "REPLACE（同一件事換成新的說法）、UNKNOWN（不確定）。看整段的意思判斷，不必有特定的字：兩者不可能同時成立就是 STALE／REPLACE。"
            "填 STALE／REPLACE 會換掉 replace_id 那條（舊的留版本）；兩條都對就填 KEEP，會各存一條。")
    if bilateral_on():
        parts.append(
            f"每條另外填 speaker：user（他自己說的）、bot（只有{HER}說的，例如{HER}的建議、推測、承諾）、"
            f"joint（{HER}提議、他明確接受了，例「好啊就這樣」）。bot、joint 要多填 bot_evidence（{HER}原話的一段），"
            "evidence 一律是他自己的原話（joint 時是他接受的那句）。有沒有真的接受看整段的意思：附和、敷衍、反話都不算；"
            f"{HER}只是複述他說過的話，不要記成 bot 或 joint。不是他明說、是你從對話推出來的，填 basis：inferred（他明說的填 stated）；"
            f"{HER}先說錯、他糾正後才講清楚的，填 corrected_by_bot：true。")
    if elapsed_on():
        parts.append(
            "排定的行程，他之後說已經去過／做完，填 event_status：done；說沒去成或取消，填 event_status：cancelled；"
            "兩種都要填 replace_id 指向原本那條，content 寫清楚結果和日期。")
    return "\n".join(parts)


def payload_slots(db):
    """給整理器看的各槽現值（只在槽開著時）。"""
    if not slots_on() or db is None:
        return None
    defs = slot_map()
    return [{"slot": k, "label": defs[k]["label"], "value": row["value"], "locked": bool(row["locked"])}
            for k, row in currents(db).items() if k in defs]


# ---- 設定頁 -------------------------------------------------------------------------
def panel_state(db, sender, context=None):
    apply(db, sender)
    facts_db = getattr(context, "db", None)
    cur, bots, elapsed = {}, [], 0
    if facts_db is not None:
        try:
            cur = currents(facts_db)
            bots = bot_items(facts_db, 10)
            elapsed = sum(1 for v in statuses(facts_db).values() if v["status"] == "elapsed")
        except Exception:  # noqa: BLE001 - 設定頁不能因為帳本讀不到就整頁壞掉
            cur, bots, elapsed = {}, [], 0
    slots = []
    for s in _slots:
        row = cur.get(s["key"])
        slots.append({**s, "value": row["value"] if row else "", "locked": bool(row and row["locked"]),
                      "since": time.strftime("%Y-%m-%d", time.localtime(row["valid_at"])) if row and row["valid_at"] else "",
                      "past": len(history(facts_db, s["key"], 50)) if facts_db is not None and row else 0})
    return {"switches": [[k, label, _on[k]] for k, (label, _d) in SWITCHES.items()],
            "numbers": [[k, label, number(k), lo, hi] for k, (label, _d, lo, hi) in NUMBERS.items()],
            "slots": slots, "bot": [[b["content"], time.strftime("%m/%d", time.localtime(b["ts"]))] for b in bots],
            "elapsed": elapsed}


def panel_act(db, sender, context, name, value):
    """slots_<name>：開關、數字、槽定義；lock_<槽>／unlock_<槽> 改帳本（ctx.db）。"""
    if name.startswith(("lock_", "unlock_")):
        facts_db = getattr(context, "db", None)
        if facts_db is None:
            return "記憶系統沒有連上。"
        locked = name.startswith("lock_")
        key = name.split("_", 1)[1]
        if not current(facts_db, key):
            return "這個槽還沒有值。"
        set_lock(facts_db, key, locked)
        return "鎖住了：背景整理不能改，有新說法會放待確認。" if locked else "解鎖了：他之後的說法會直接更新。"
    return set_option(db, sender, name, value)

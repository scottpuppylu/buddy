"""夥伴的心情：事件＋她的判斷＋處理方式＋收尾狀態。

舊模型（v／a 兩軸、12 類標籤、0–3 強度、半衰期、負面 6 小時歸零）整個拿掉。心情現在是一件一件的事：
- 事件（what）：發生了什麼，她自己用 mood_note 記（大小 小／中／大 可記可不記）；
- 她的判斷（view）和處理方式（handling）：她自己寫、可以一直改；可以同時有好幾件、好壞混在一起；
- 之後發生的事（after）：她記下後來的事實（他道歉了、他說在開會）；
- 收尾狀態（closure）：只有她能改，程式永遠不改。

程式只做三件事：
1. 記：每次開事件、判斷、收尾都進改變帳（xl_selfchange，system＝mood），收尾改動時自動記下當時還沒收尾的事件（context_refs）；
2. 算事實：這件事幾天沒動靜（新判斷和「之後發生的事」才算動靜）、這週她主動提過幾次（他自己先提的不算）；
3. 帶：唯一入口 inject()。醒來／聊天開頭給事實（事件、多久前、之後發生的事、收尾狀態；**不給她上一次的判斷**，
   避免回音室：判斷每次照事實重新來），聊天每輪只帶她自己選的處理方式（行為提示，不帶心情名稱和數字）。
不刪、不降權、不模擬遺忘：收尾了的事查得到全文（mood_note action=list／read）。

抄誰：
- Generative Agents（https://github.com/joonspk-research/generative_agents，Apache-2.0）：memory stream（事件流＋時間戳），
  reflection 由角色自己寫，retrieval 時重新給事實、不把上次的結論當輸入；
- AIRI（https://github.com/moeru-ai/airi，MIT）：情緒是角色自己的狀態，怎麼表達（文字、桌寵動作）由角色決定，程式只轉送（pet_face）；
- 本 repo：xl_mind（SETTINGS 三元組、設定頁寫法）、xl_selfchange（改變帳）、xl_idle.fit（預算裁切）、
  xl_bond（state／replay／restore 退回寫法）。
"""
import json
import logging
import re
import sqlite3
import time
import unicodedata

import line_guard

LOG = logging.getLogger("line_mood")
CHANNEL = "line"

CLOSURES = ("還在意", "還有點介意但不提了", "講開了", "他道歉了", "放下了", "淡掉了")
CLOSED = frozenset({"講開了", "他道歉了", "放下了", "淡掉了"})
OPEN_DEFAULT = "還在意"
SIZES = ("小", "中", "大")
# 誰可以改收尾：她自己。程式（actor=program）不行。
CLOSURE_ACTORS = ("her", "him", "admin")
BUDGETS = {"wake": 1200, "start": 600, "chat": 240}  # 醒來 1200 字、聊天開頭 600 字；每輪的行為提示很短
REACTION_TTL = 120  # 她剛記下桌寵表情的 120 秒內，桌寵當成「聊完當下的反應」先做一次
AFTER_SHOW = 3  # 每件事帶最近幾則「之後發生的事」
LEGACY_DAYS = 7  # 只搬最近 7 天有原因的舊列
_MOVES = ("open", "judge", "after", "restore")  # 算「動靜」的紀錄種類（mention 不算：只是她提起，不是事情有變化）

SETTINGS = {
    "mood_quiet_days": ("心情：幾天沒動靜就讓她知道（小事／中事／大事）", ("2,5,10", "3,7,14", "5,10,21"), "3,7,14"),
    "mood_mention_watch": ("心情：一週提起幾次記進每週的紀錄（小事／中大事）", ("2,3", "3,4", "3,5"), "2,3"),
    "mood_wait_cap_min": ("「等我看完」最多等幾分鐘就告訴她你在等", ("10", "15", "20", "30"), "15"),
    # 舊設定 mood_p_pet_reaction_ttl_seconds 留下來（同一個 inner_settings 名稱，他調過的值照用；改成選項）
    "mood_pet_reaction_ttl_seconds": ("桌寵小反應有效秒數", ("30", "60", "120", "300", "600"), "120"),
}
HINTS = {
    "mood_quiet_days": "不是期限。過了這個天數，醒來和聊天開頭那件事旁邊多一行「已經 N 天沒動靜了」，放不放下她自己決定；沒記大小的照小事算。程式記的「他最近不舒服」也用中事的天數：他這麼久沒再提，聊天就不再帶，醒來清單還看得到",
    "mood_mention_watch": "只是觀察線。她一週主動提同一件事超過這個次數就記進每週的紀錄，看是不是在翻舊帳；不擋她說",
    "mood_wait_cap_min": "她說「等我看完」時自己估時間；估的時間和這個上限先到的那個一到，下次醒來就讓她知道他在等",
    "mood_pet_reaction_ttl_seconds": "她剛在一件事上記了想讓桌寵做的表情，這幾秒內桌寵當成「聊完當下的反應」先做一次",
}
OFF_REASONS = {}

# ---------- 設定（同 xl_mind 的寫法；設定頁從 xl_life.set_any 寫） ----------
def setting(db, sender, name):
    spec = SETTINGS[name]
    if db is None or not sender:
        return spec[2]
    try:
        import line_inner  # noqa: PLC0415
        val = str(line_inner.setting(db, sender, name, spec[2]))
    except Exception:  # noqa: BLE001
        return spec[2]
    return val if val in spec[1] else spec[2]


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    val = "" if value is None else str(value).strip().strip('"')
    if val not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, val)
    return f"{SETTINGS[name][0]}：{val}。"


def _numbers(text):
    return [int(x) for x in str(text).split(",") if x.strip().isdigit()]


def quiet_days(db, sender, size):
    """這件事過了幾天沒動靜要讓她知道（小 3、中 7、大 14；沒記大小照小事）。"""
    small, mid, big = (_numbers(setting(db, sender, "mood_quiet_days")) + [3, 7, 14])[:3]
    return {"中": mid, "大": big}.get(size, small)


def mention_line(db, sender, size):
    small, other = (_numbers(setting(db, sender, "mood_mention_watch")) + [2, 3])[:2]
    return small if size in ("", "小") else other


def wait_cap_min(db, sender):
    try:
        return float(setting(db, sender, "mood_wait_cap_min"))
    except (TypeError, ValueError):
        return 15.0


# ---------- 資料表 ----------
def init(db):
    # 心情狀態本身（被改變帳看管：xl_selfchange.WATCH["mood_events"]）。「最後動靜」不存在這張表，
    # 從 mood_event_log 算，所以記「之後發生的事」不會改到這張表（不會產生沒附理由的改動）。
    db.execute("CREATE TABLE IF NOT EXISTS mood_events (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, "
               "sender TEXT NOT NULL, at REAL NOT NULL, what TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '', "
               "size TEXT NOT NULL DEFAULT '', view TEXT NOT NULL DEFAULT '', handling TEXT NOT NULL DEFAULT '', "
               "closure TEXT NOT NULL DEFAULT '還在意', pet_face TEXT NOT NULL DEFAULT '', closed_at REAL, "
               "origin TEXT NOT NULL DEFAULT 'her', legacy_id TEXT UNIQUE, invalid_at REAL)")
    # 每件事的經過（open／judge／after／closure／mention／restore），只追加。mention 是程式從背後紀錄算的事實。
    db.execute("CREATE TABLE IF NOT EXISTS mood_event_log (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER NOT NULL, "
               "at REAL NOT NULL, kind TEXT NOT NULL, actor TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', "
               "closure_before TEXT, closure_after TEXT, context_refs TEXT NOT NULL DEFAULT '[]')")
    db.execute("CREATE INDEX IF NOT EXISTS mood_event_log_event ON mood_event_log (event_id, kind, at)")


_COLS = ("id", "sender", "at", "what", "ref", "size", "view", "handling", "closure", "pet_face", "touched_at",
         "closed_at", "origin")
_SELECT = ("SELECT e.id, e.sender, e.at, e.what, e.ref, e.size, e.view, e.handling, e.closure, e.pet_face, "
           "COALESCE((SELECT MAX(l.at) FROM mood_event_log l WHERE l.event_id=e.id AND l.kind IN "
           f"({', '.join(repr(k) for k in _MOVES)})), e.at) AS touched_at, e.closed_at, e.origin FROM mood_events e ")


def _row(values):
    return dict(zip(_COLS, values))


def _now(now=None):
    return float(time.time() if now is None else now)


def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _nfc(text):
    return unicodedata.normalize("NFC", str(text or ""))


def get(db, sender, event_id):
    init(db)
    try:
        eid = int(event_id)
    except (TypeError, ValueError):
        return None
    row = db.execute(_SELECT + "WHERE e.id=? AND e.sender=? AND e.invalid_at IS NULL", (eid, sender)).fetchone()
    return _row(row) if row else None


def events(db, sender, *, include_closed=False, limit=200):
    """事件（最近有動靜的在前）。include_closed＝False 只回還沒收尾的。"""
    init(db)
    rows = db.execute(_SELECT + "WHERE e.channel=? AND e.sender=? AND e.invalid_at IS NULL "
                      "ORDER BY touched_at DESC, e.id DESC LIMIT ?", (CHANNEL, sender, int(limit))).fetchall()
    import her_log  # noqa: PLC0415 - 他刪掉的不算
    out = [_row(r) for r in her_log.standing(db, sender, "mood_events", rows)]
    return out if include_closed else [e for e in out if e["closure"] not in CLOSED]


def _open_ids(db, sender):
    return [e["id"] for e in events(db, sender)]


def _log(db, event_id, kind, actor, text="", *, before=None, after=None, refs=(), now=None):
    db.execute("INSERT INTO mood_event_log (event_id, at, kind, actor, text, closure_before, closure_after, context_refs) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (int(event_id), _now(now), kind, actor, str(text or "")[:400], before,
                                                   after, json.dumps([int(x) for x in refs])))


def _state_row(event):
    return {"id": int(event["id"]), "sender": str(event["sender"]), "what": _nfc(event["what"]),
            "size": event["size"] or "", "view": _nfc(event["view"]), "handling": _nfc(event["handling"]),
            "closure": event["closure"], "pet_face": event["pet_face"] or ""}


def _begin(db, item, *, actor, session, before, rows, reason="", refs=(), now=None, rollback_of=()):
    """改變帳一列（system＝mood）。after 帶改完的完整列（op＝set），退回時照帳精確重放（replay）。"""
    import xl_selfchange as SC  # noqa: PLC0415
    return SC.begin(db, "mood", item, session=session, actor=actor, before=before,
                    after={"op": "set", "rows": list(rows)}, reason_her=reason,
                    trigger_refs=[f"mood_event:{x}" for x in refs], rollback_of=rollback_of, now=now)


def _end(db):
    import xl_selfchange as SC  # noqa: PLC0415
    SC.end(db)


def _follow(db, sender, session=None):
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "mood_events", owner=sender, session=session)


def _next_id(db):
    row = db.execute("SELECT seq FROM sqlite_sequence WHERE name='mood_events'").fetchone() \
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone() else None
    top = db.execute("SELECT COALESCE(MAX(id), 0) FROM mood_events").fetchone()[0]
    return max(int(row[0]) if row else 0, int(top)) + 1


# ---------- 她寫（mylog_mcp 的 mood_note 工具；actor 預設她自己） ----------
ACTS_H = 6      # 她記心情時，往回幾小時內她做過的事算「當時的脈絡」
ACTS_MAX = 4


def recent_acts(db, sender, now=None):
    """記心情那一刻，她最近做過的事的編號（reach／work／read／wake／said）：程式在背後記，她不用附、也不顯示給她
哪本帳還沒有就跳過。"""
    stamp = _now(now)
    got = []
    for name, sql, args in (
            ("reach", "SELECT at, id FROM reachout_log WHERE sender=? AND at>? AND at<=?", (sender,)),
            ("work", "SELECT created, request_id FROM ob_work WHERE sender=? AND created>? AND created<=?", (sender,)),
            ("read", "SELECT read_at, id FROM xl_shelf WHERE read_at>? AND read_at<=?", ()),
            ("wake", "SELECT at, wake_id FROM xl_wake_runs WHERE outcome='did' AND at>? AND at<=?", ()),
            ("life", "SELECT at, id FROM life_log WHERE kind='done' AND at>? AND at<=?", ())):
        try:
            got += [(float(at), f"{name}:{rid}") for at, rid in db.execute(
                sql + " ORDER BY 1 DESC LIMIT ?", (*args, stamp - ACTS_H * 3600, stamp, ACTS_MAX))]
        except sqlite3.Error:
            continue
    return [ref for _at, ref in sorted(got, reverse=True)[:ACTS_MAX]]


def open_event(db, sender, what, *, view="", handling="", size="", closure=OPEN_DEFAULT, pet_face="", ref="",
               actor="her", session="chat", now=None):
    """記一件讓她有感覺的事。回事件編號。"""
    what = _clip(what, 200)
    if not sender or not what:
        raise ValueError("要寫清楚是什麼事")
    if closure not in CLOSURES:
        closure = OPEN_DEFAULT
    if closure != OPEN_DEFAULT and actor not in CLOSURE_ACTORS:
        raise PermissionError("程式不能替她決定收尾")
    stamp = _now(now)
    init(db)
    refs = _open_ids(db, sender)
    with db:
        eid = _next_id(db)
        row = {"id": eid, "sender": sender, "what": _nfc(what), "size": size if size in SIZES else "",
               "view": _nfc(_clip(view, 300)), "handling": _nfc(_clip(handling, 200)), "closure": closure,
               "pet_face": _clip(pet_face, 20)}
        _begin(db, f"open:{eid}", actor=actor, session=session, before=None, rows=[row], reason=row["view"],
               refs=refs, now=stamp)
        try:
            db.execute("INSERT INTO mood_events (id, channel, sender, at, what, ref, size, view, handling, closure, "
                       "pet_face, closed_at, origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (eid, CHANNEL, sender, stamp, row["what"], _clip(ref, 120), row["size"], row["view"],
                        row["handling"], closure, row["pet_face"], stamp if closure in CLOSED else None,
                        "her" if actor == "her" else actor))
            _log(db, eid, "open", actor, what, after=closure, refs=refs, now=stamp)
        finally:
            _end(db)
    _follow(db, sender, session)
    return eid


def drop_redone(db, event_id, *, session="chat", now=None):
    """他補一句、她整段重想又記了一次：前一次那筆標失效，不刪。只有 xl_rethink.settle 會叫。"""
    row = db.execute(_SELECT + "WHERE e.id=? AND e.invalid_at IS NULL", (int(event_id),)).fetchone()
    if not row:
        return False
    event, stamp = _row(row), _now(now)
    import xl_selfchange as SC  # noqa: PLC0415
    with db:
        SC.begin(db, "mood", f"redo:{event['id']}", session=session, actor="her", before=_state_row(event),
                 after={"op": "drop", "id": event["id"]}, now=stamp)
        try:
            db.execute("UPDATE mood_events SET invalid_at=? WHERE id=?", (stamp, event["id"]))
        finally:
            _end(db)
    _follow(db, event["sender"], session)
    return True


def drop_redone_after(db, log_id):
    """同上，「後來發生的事」重記了一次：前一次那句留在紀錄裡，不再列出來。"""
    with db:
        return db.execute("UPDATE mood_event_log SET kind='redone' WHERE id=? AND kind='after'", (int(log_id),)).rowcount > 0


def judge(db, sender, event_id, *, view=None, handling=None, size=None, pet_face=None, actor="her", session="chat",
          now=None):
    """她重新判斷（看法、處理方式、大小、桌寵表情）。新判斷也算這件事的動靜。找不到回 False。"""
    event = get(db, sender, event_id)
    if not event:
        return False
    stamp = _now(now)
    change = {}
    if view is not None:
        change["view"] = _nfc(_clip(view, 300))
    if handling is not None:
        change["handling"] = _nfc(_clip(handling, 200))
    if size is not None and (size in SIZES or size == ""):
        change["size"] = size
    if pet_face is not None:
        change["pet_face"] = _clip(pet_face, 20)
    before = _state_row(event)
    change = {k: v for k, v in change.items() if v != before[k]}
    if not change:
        return True
    refs = _open_ids(db, sender)
    with db:
        _begin(db, f"judge:{event['id']}", actor=actor, session=session, before=before, rows=[{**before, **change}],
               reason=change.get("view", ""), refs=refs, now=stamp)
        try:
            sets = ", ".join(f"{k}=?" for k in change)
            db.execute(f"UPDATE mood_events SET {sets} WHERE id=?", (*change.values(), event["id"]))
            _log(db, event["id"], "judge", actor, json.dumps(change, ensure_ascii=False), refs=refs, now=stamp)
        finally:
            _end(db)
    _follow(db, sender, session)
    return True


def add_after(db, sender, event_id, text, *, actor="her", session=None, now=None):
    """之後發生的事（事實：他道歉了、他說他在開會）。只追加到經過紀錄，算這件事的動靜；收尾不動。"""
    event = get(db, sender, event_id)
    text = _clip(text, 200)
    if not event or not text:
        return False
    with db:
        _log(db, event["id"], "after", actor, text, refs=_open_ids(db, sender), now=now)
    _follow(db, sender, session)
    return True


def set_closure(db, sender, event_id, closure, *, reason="", actor="her", session="chat", now=None, rollback_of=()):
    """改收尾狀態。只有她可以；程式不行（硬擋，見 CLOSURE_ACTORS）。
    改的時候自動記下當時還沒收尾的事件（context_refs），她不用自己標。"""
    if actor not in CLOSURE_ACTORS:
        LOG.warning("mood closure blocked: rule=closure_actor kind=%s", actor)
        raise PermissionError("程式不能替她決定收尾")
    if closure not in CLOSURES:
        raise ValueError(f"收尾狀態只能是：{'、'.join(CLOSURES)}")
    event = get(db, sender, event_id)
    if not event:
        return False
    if event["closure"] == closure:
        return True
    stamp = _now(now)
    refs = _open_ids(db, sender)
    before = _state_row(event)
    with db:
        _begin(db, f"closure:{event['id']}", actor=actor, session=session, before=before,
               rows=[{**before, "closure": closure}], reason=reason, refs=refs, now=stamp, rollback_of=rollback_of)
        try:
            db.execute("UPDATE mood_events SET closure=?, closed_at=? WHERE id=?",
                       (closure, stamp if closure in CLOSED else None, event["id"]))
            _log(db, event["id"], "closure", actor, reason, before=event["closure"], after=closure, refs=refs, now=stamp)
        finally:
            _end(db)
    _follow(db, sender, session)
    return True


def history(db, sender, event_id, limit=30):
    """一件事的全部經過（給查詢工具和設定頁）。"""
    if not get(db, sender, event_id):
        return []
    return [{"at": at, "kind": kind, "actor": actor, "text": text, "closure_before": cb, "closure_after": ca,
             "context_refs": json.loads(refs or "[]")} for at, kind, actor, text, cb, ca, refs in db.execute(
        "SELECT at, kind, actor, text, closure_before, closure_after, context_refs FROM mood_event_log WHERE event_id=? "
        "AND kind<>'redone' ORDER BY id LIMIT ?", (int(event_id), int(limit)))]


# ---------- 程式算的事實 ----------
_STOP = frozenset({"我們", "你們", "他們", "今天", "昨天", "這個", "那個", "什麼", "真的", "一下", "可以", "就是", "沒有",
                   "不是", "因為", "所以", "覺得", "現在", "一個", "自己", "時候"})
_NON_TEXT = re.compile(r"[\s，。！？!?,.;:：；、「」『』（）()…~～\-—]+")


def _grams(text):
    text = _NON_TEXT.sub("", _nfc(text).casefold())
    return {text[i:i + 2] for i in range(len(text) - 1)} - _STOP


def note_turn(db, sender, prompt, reply, now=None):
    """每輪聊完（line_inner.after_turn）：她這一句主動提到哪件還沒收尾的事，記一筆 mention（背後紀錄）。
    他這一句先提的不算。只是事實：不擋、不改她的回覆、不動收尾、不算動靜。回記了哪些事件。"""
    if db is None or not sender or not str(reply or "").strip():
        return []
    said, asked = _grams(reply), _grams(prompt)
    hit = [e["id"] for e in events(db, sender) if len(_grams(e["what"]) & said) >= 2
           and len(_grams(e["what"]) & asked) < 2]
    if hit:
        with db:
            for eid in hit:
                _log(db, eid, "mention", "program", "", now=now)
    return hit


def mentions_this_week(db, event_id, now=None):
    init(db)
    return int(db.execute("SELECT COUNT(*) FROM mood_event_log WHERE event_id=? AND kind='mention' AND at>=?",
                          (int(event_id), _now(now) - 7 * 86400)).fetchone()[0])


def _afters(db, event_id, limit=AFTER_SHOW):
    rows = db.execute("SELECT text FROM mood_event_log WHERE event_id=? AND kind='after' ORDER BY id DESC LIMIT ?",
                      (int(event_id), int(limit))).fetchall()
    return [r[0] for r in reversed(rows)]


def _ago(seconds):
    seconds = max(0.0, float(seconds))
    if seconds < 3600:
        return f"{int(seconds // 60)} 分鐘前"
    if seconds < 86400:
        return f"{int(seconds // 3600)} 小時前"
    return f"{int(seconds // 86400)} 天前"


def facts(db, sender, event, now=None):
    """一件事給她的事實（不含她上一次的判斷 view，也不含處理方式）：事件、多久前、之後發生的事、收尾狀態、
    幾天沒動靜（過了天數才出現）、這週她主動提過幾次。回 (標題行, [細節行])。"""
    stamp = _now(now)
    size = f"；{event['size']}事" if event["size"] else ""
    title = f"{_clip(event['what'], 60)}（{_ago(stamp - event['at'])}{size}；{event['closure']}）"
    lines = []
    afters = _afters(db, event["id"])
    if afters:
        lines.append("之後：" + "；".join(_clip(a, 60) for a in afters))
    quiet = int((stamp - float(event["touched_at"])) // 86400)
    if quiet >= quiet_days(db, sender, event["size"]):
        lines.append(f"這件事已經 {quiet} 天沒動靜了")
    count = mentions_this_week(db, event["id"], stamp)
    if count:
        lines.append(f"這週我主動提過這件事 {count} 次")
    return title, lines


def _render(items):
    """一件事一行：「- 標題；細節；細節」（折起來的只有標題）。xl_idle.fit 也是一項一行，醒來時直接接得上。"""
    return "\n".join(f"- {title}" + ("；" + "；".join(lines) if lines and not folded else "")
                     for title, lines, folded in items)


def fit_events(rendered, budget):
    """[(標題, [細節])]（最近有動靜的在前）塞進 budget 字：超過就從最舊的開始只帶標題；
    標題也放不下時最後一行寫「還有 N 件沒收尾的事，可以查」（一筆都不刪，她查得到）。"""
    items = [(t, ls, False) for t, ls in rendered]
    text = _render(items)
    for index in range(len(items) - 1, -1, -1):
        if len(text) <= budget:
            return text
        title, lines, _ = items[index]
        items[index] = (title, lines, True)
        text = _render(items)
    dropped = 0
    while len(text) > budget and items:
        items.pop()
        dropped += 1
        text = _render(items) + f"\n還有 {dropped} 件沒收尾的事，可以查"
    return text


# ---------- 唯一的注入點（聊天每輪、聊天開頭、醒來都從這裡拿） ----------
_DIGITS = re.compile(r"[0-9０-９]+")


def inject(db, sender, now=None, *, where="chat", budget=None):
    """心情帶進她脈絡的唯一入口。
    where＝"start"（聊天開頭）／"wake"（醒來）：還沒收尾的事的事實（不給上次的判斷，避免回音室），塞進預算；
    where＝"chat"（每輪）：只帶她自己選的處理方式（行為提示）；不帶心情名稱、不帶數字。
"""
    if db is None or not sender:
        return ""
    try:
        import xl_mind  # noqa: PLC0415
        if xl_mind._is_standby(sender):  # noqa: SLF001
            return ""
        stamp = _now(now)
        opened = events(db, sender)
        if not opened:
            return ""
        limit = int(budget or BUDGETS.get(where, BUDGETS["chat"]))
        if where in ("start", "wake"):
            return fit_events([facts(db, sender, e, stamp) for e in opened], limit)
        text = ""
        for e in opened:
            if not e["handling"].strip():
                continue
            line = ("我自己決定的做法：" if not text else "；") + f"{_clip(e['handling'], 60)}（{_clip(e['what'], 24)}）"
            if len(text) + len(line) > limit:
                break
            text += line
        return _DIGITS.sub("幾", text)  # 每輪的行為提示不放數字；她自己寫的數字換成「幾」
    except Exception as exc:  # noqa: BLE001 - 心情壞掉不能拖垮聊天
        LOG.warning("mood inject skipped (%s)", type(exc).__name__)
        return ""


def now_rows(db, sender):
    """「現在的我」用的（her_now）：還沒收尾的事，最近有動靜的在前：[{at, what, view, view_at, after}]。
    view 只有她現在這句；重新想過就換掉，不把以前的判斷疊上來。"""
    out = []
    for e in events(db, sender):
        at = db.execute("SELECT MAX(at) FROM mood_event_log WHERE event_id=? AND kind IN ('open', 'judge')", (e["id"],)).fetchone()[0]
        out.append({"id": e["id"], "at": float(e["at"]), "what": e["what"], "view": e["view"], "view_at": float(at or e["at"]),
                    "after": _afters(db, e["id"]), "told": told(db, sender, e)})
    return out


TOLD_SHARE = 4  # 她傳給他的一則裡，有幾個兩字詞和這件事一樣，才算提過（聊完那筆 mention 是 2；這裡寫成次數給她看，要更確定）


def told(db, sender, event):
    """這件事她跟他說過幾次、他怎麼回：{"n", "at", "he"}；沒說過回 None。只是事實，要不要再提由她。
    算的是她先講的：聊天那一輪（xl_after，他那句先提的不算）和她主動傳的（reachout_log）。"""
    words, since, hits = _grams(event["what"]), float(event["at"]), []
    for sql, args in (("SELECT at, prompt, answer FROM xl_after WHERE sender=? AND at>=? ORDER BY at", (sender, since)),
                      ("SELECT at, '', text FROM reachout_log WHERE sender=? AND at>=? ORDER BY at", (sender, since))):
        try:
            hits += [float(at) for at, his, mine in db.execute(sql, args)
                     if len(words & _grams(mine)) >= TOLD_SHARE and len(words & _grams(his)) < 2]
        except sqlite3.Error:  # 那本帳還沒有
            continue
    if not hits:
        return None
    last = max(hits)
    try:
        row = db.execute("SELECT prompt FROM xl_after WHERE sender=? AND at>? AND TRIM(COALESCE(prompt, ''))<>'' ORDER BY at LIMIT 1",
                         (sender, last)).fetchone()
    except sqlite3.Error:
        row = None
    return {"n": len(hits), "at": last, "he": row[0] if row else ""}


# ---------- 給週報的觀察線（不擋她、不進她的脈絡） ----------
def watch_report(db, sender, now=None):
    """[(事件編號, 原因)]：一週主動提超過觀察線、或超過天數還是「還在意」。"""
    stamp = _now(now)
    out = []
    for event in events(db, sender):
        count = mentions_this_week(db, event["id"], stamp)
        if count > mention_line(db, sender, event["size"]):
            out.append((event["id"], f"這週她主動提了 {count} 次"))
        quiet = (stamp - float(event["touched_at"])) / 86400
        if event["closure"] == OPEN_DEFAULT and quiet >= quiet_days(db, sender, event["size"]):
            out.append((event["id"], f"{int(quiet)} 天沒動靜還是還在意"))
    return out


# ---------- 搬舊資料 ----------
def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _legacy_rows(db, sender, since):
    tables = _tables(db)
    rows = []
    if "mood_log" in tables:
        rows += [(f"mood_log:{i}", float(ts), str(cause)) for i, ts, cause in db.execute(
            "SELECT id, ts, cause FROM mood_log WHERE sender=? AND ts>=? AND cause IS NOT NULL AND TRIM(cause)<>'' "
            "ORDER BY ts, id", (sender, since))]
    if "inner_mood_v2" in tables:
        rows += [(f"inner_mood_v2:{sender}", float(at), str(cause)) for at, cause in db.execute(
            "SELECT COALESCE(cause_at, updated_at), cause FROM inner_mood_v2 WHERE sender=? AND "
            "COALESCE(cause_at, updated_at)>=? AND TRIM(cause)<>''", (sender, since))]
    seen, out = set(), []
    for legacy, at, cause in rows:  # 同一個原因連續好幾列（舊模型每輪寫一列）只搬一件
        key = _nfc(cause).strip()
        if key in seen:
            continue
        seen.add(key)
        out.append((legacy, at, key))
    return out


def legacy_counts(db, sender=None, now=None):
    """只數筆數（真 DB 用 ?mode=ro 開）：舊表總列數、7 天內有原因的列、新表事件數。不讀內容出來。"""
    stamp = _now(now)
    tables = _tables(db)
    who = "" if sender is None else " AND sender=?"
    args = () if sender is None else (sender,)
    out = {"mood_log": 0, "mood_log_7d_cause": 0, "inner_mood_v2": 0, "mood_events": 0, "mood_events_migrated": 0}
    if "mood_log" in tables:
        out["mood_log"] = db.execute(f"SELECT COUNT(*) FROM mood_log WHERE 1=1{who}", args).fetchone()[0]
        out["mood_log_7d_cause"] = db.execute(
            f"SELECT COUNT(*) FROM mood_log WHERE ts>=? AND cause IS NOT NULL AND TRIM(cause)<>''{who}",
            (stamp - LEGACY_DAYS * 86400, *args)).fetchone()[0]
    if "inner_mood_v2" in tables:
        out["inner_mood_v2"] = db.execute(f"SELECT COUNT(*) FROM inner_mood_v2 WHERE 1=1{who}", args).fetchone()[0]
    if "mood_events" in tables:
        out["mood_events"] = db.execute(f"SELECT COUNT(*) FROM mood_events WHERE 1=1{who}", args).fetchone()[0]
        out["mood_events_migrated"] = db.execute(
            f"SELECT COUNT(*) FROM mood_events WHERE origin='migrated'{who}", args).fetchone()[0]
    return out


def migrate_legacy(db, sender, now=None, *, actor="admin"):
    """舊 mood_log／inner_mood_v2 → 事件：只搬最近 7 天有原因的，收尾設「淡掉了」（搬家初始值，她之後可以重新判斷）；
    不搬強度、標籤、v／a。舊表不動（唯讀保留）。重跑不會重複（legacy_id）。回 {before, after, moved}。
要先在暫存複本上試跑。"""
    if actor not in CLOSURE_ACTORS:
        raise PermissionError("搬舊心情要由你跑")
    stamp = _now(now)
    init(db)
    before = legacy_counts(db, sender, stamp)
    new = [r for r in _legacy_rows(db, sender, stamp - LEGACY_DAYS * 86400)
           if not db.execute("SELECT 1 FROM mood_events WHERE legacy_id=?", (r[0],)).fetchone()]
    if new:
        with db:
            first = _next_id(db)
            rows = [{"id": first + i, "sender": sender, "what": _nfc(_clip(cause, 200)), "size": "", "view": "",
                     "handling": "", "closure": "淡掉了", "pet_face": ""} for i, (_l, _a, cause) in enumerate(new)]
            _begin(db, "migrate:legacy", actor=actor, session="admin", before=None, rows=rows,
                   reason="搬舊心情資料", now=stamp)
            try:
                for row, (legacy, at, _cause) in zip(rows, new):
                    db.execute("INSERT INTO mood_events (id, channel, sender, at, what, closure, closed_at, origin, "
                               "legacy_id) VALUES (?, ?, ?, ?, ?, '淡掉了', ?, 'migrated', ?)",
                               (row["id"], CHANNEL, sender, at, row["what"], stamp, legacy))
                    _log(db, row["id"], "open", actor, "搬自舊心情紀錄", after="淡掉了", now=at)
            finally:
                _end(db)
        _follow(db, sender)
    return {"before": before, "after": legacy_counts(db, sender, stamp), "moved": len(new)}


# ---------- 改變帳：狀態、重放、退回（xl_selfchange.state_rows／xl_selfrestore 用） ----------
def state(db):
    """心情系統的狀態列：每件還有效的事件一列（不含時間），照 id 排。表還沒建回 []（沒有事件）。"""
    if "mood_events" not in _tables(db):
        return []
    return [_state_row(dict(zip(("id", "sender", "what", "size", "view", "handling", "closure", "pet_face"), r)))
            for r in db.execute("SELECT id, sender, what, size, view, handling, closure, pet_face FROM mood_events "
                                "WHERE invalid_at IS NULL ORDER BY id")]


def replay(rows, after):
    """改變帳一列套到狀態列上：op＝set 照 id 換掉或補上；op＝drop 拿掉一件；op＝restore 整份換掉。"""
    out = {int(r["id"]): dict(r) for r in rows or ()}
    if isinstance(after, dict):
        if after.get("op") == "restore":
            out = {int(r["id"]): dict(r) for r in after.get("rows") or ()}
        elif after.get("op") == "drop":
            out.pop(int(after["id"]), None)
        elif after.get("op") == "set":
            for row in after.get("rows") or ():
                out[int(row["id"])] = dict(row)
    return [out[k] for k in sorted(out)]


def restore(db, target, *, actor, session, rolled=(), now=None):
    """退回到 target（state() 那種列）。"""
    stamp = _now(now)
    init(db)
    want = {int(r["id"]): r for r in target or ()}
    current = state(db) or []
    have = {r[0] for r in db.execute("SELECT id FROM mood_events")}  # 不靠 row_factory（真 DB 連線沒設）
    import xl_selfchange as SC  # noqa: PLC0415
    with db:
        SC.begin(db, "mood", "restore", session=session, actor=actor, before=current,
                 after={"op": "restore", "rows": [want[k] for k in sorted(want)]}, rollback_of=rolled, now=stamp)
        try:
            for row in current:
                if row["id"] not in want:
                    db.execute("UPDATE mood_events SET invalid_at=? WHERE id=?", (stamp, row["id"]))
            for eid, row in want.items():
                closed = stamp if row["closure"] in CLOSED else None
                if eid in have:
                    db.execute("UPDATE mood_events SET invalid_at=NULL, what=?, size=?, view=?, handling=?, closure=?, "
                               "pet_face=?, closed_at=? WHERE id=?", (row["what"], row["size"], row["view"],
                                                                      row["handling"], row["closure"],
                                                                      row["pet_face"], closed, eid))
                else:
                    db.execute("INSERT INTO mood_events (id, channel, sender, at, what, size, view, handling, closure, "
                               "pet_face, closed_at, origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'restore')",
                               (eid, CHANNEL, row["sender"], stamp, row["what"], row["size"], row["view"],
                                row["handling"], row["closure"], row["pet_face"], closed))
                _log(db, eid, "restore", actor, "退回", after=row["closure"], now=stamp)
        finally:
            _end(db)
    for sender in {str(r["sender"]) for r in (*current, *want.values())}:
        _follow(db, sender)


# ---------- 給桌寵（GET /pet/mood）、/health、設定頁 ----------
def face(pose, words=""):
    """她選的動作（pet_pose）和她自己寫的表情存在同一格：「開心｜笑到流淚」。沒選動作就只有她寫的字。"""
    pose, words = str(pose or "").strip(), str(words or "").strip()
    return f"{pose}｜{words}" if pose and words and pose != words else pose or words


def pet_view(db, sender, now=None):
    """桌寵：她自己記在最近一件還沒收尾的事上的表情（pet_face；沒記就沒有，桌寵不換動作）。她剛記下的 120 秒內當成反應先做一次。
    level 只有 0／1（有沒有還沒收尾的事），給桌寵挑動作用，不進她的脈絡。"""
    stamp = _now(now)
    empty = {"category": None, "level": 0, "at": None, "decays_at": None, "on": bool(sender), "reaction": None,
             "reaction_at": None}
    if not sender:
        return empty
    try:
        opened = events(db, sender)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("pet mood unreadable (%s)", type(exc).__name__)
        return empty
    if not opened:
        return empty
    faced = next((e for e in opened if e["pet_face"]), None)
    try:
        ttl = float(setting(db, sender, "mood_pet_reaction_ttl_seconds"))
    except (TypeError, ValueError):
        ttl = REACTION_TTL
    fresh = faced is not None and 0 <= stamp - float(faced["touched_at"]) <= ttl
    pose = faced["pet_face"].partition("｜")[0] if faced else None  # 她選的動作；沒選就是她寫的字（桌寵對不到就待機，不猜）
    return {"category": pose, "level": 1, "at": int(opened[0]["touched_at"]),
            "decays_at": None, "on": True, "reaction": pose if fresh else None,
            "reaction_at": int(faced["touched_at"]) if fresh else None}


def health(db, sender):
    """/health：只有還沒收尾的事件數、最後動靜時間、她自己最近一次記的時間，不含內容。"""
    if not sender:
        return {"open_events": 0, "updated_at": None, "her_last_at": None}
    opened = events(db, sender)
    last = db.execute("SELECT MAX(l.at) FROM mood_event_log l JOIN mood_events e ON e.id=l.event_id WHERE e.sender=? AND l.actor='her'",
                      (sender,)).fetchone()[0]  # 她自己最近一次記是什麼時候，停很久設定頁看得出來
    return {"open_events": len(opened), "updated_at": int(opened[0]["touched_at"]) if opened else None,
            "her_last_at": int(last) if last else None}


def panel_state(db, sender, now=None):
    """沒有標籤和數值。"""
    stamp = _now(now)
    everything = events(db, sender, include_closed=True, limit=60) if sender else []

    def item(e):
        return {"id": e["id"], "what": e["what"], "closure": e["closure"], "size": e["size"], "origin": e["origin"],
                "at": time.strftime("%m/%d %H:%M", time.localtime(e["at"])),
                "quiet_days": int((stamp - float(e["touched_at"])) // 86400)}
    return {
        "open": [item(e) for e in everything if e["closure"] not in CLOSED],
        "closed": [item(e) for e in everything if e["closure"] in CLOSED][:10],
        "settings": {name: setting(db, sender, name) for name in SETTINGS},
        "labels": {n: s[0] for n, s in SETTINGS.items()}, "hints": HINTS,
        "choices": {n: list(s[1]) for n, s in SETTINGS.items()},
        "watch": [{"id": eid, "why": why} for eid, why in watch_report(db, sender, stamp)] if sender else [],
    }

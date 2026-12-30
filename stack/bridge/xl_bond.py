"""她的「我們」區和「他」區。

- 「我們」（us）：兩個人之間的事——約定、共同的梗、一起做過的事、她覺得兩人之間的變化。
- 「他」（him）：關於他這個人的事——作息、喜好、近況、他說過的話。
- 只記事件，不打分數、不算好感度。mutual＝1 是兩個人都確認過的；0 是她單方面的感覺／推測。
- 改正走 Graphiti 的做法：舊列標 invalid_at＋superseded_by，再加一列新的；不硬刪、不覆寫原文。
- 每一次寫入、改正都記進她的改變帳（xl_selfchange，system＝us／him），trigger_refs＝source_refs。
- source_refs 由程式自動記（這一輪的 req:<request_id>、抽取時的來源），她不用自己寫。
- 日子（day）和是不是每年都有（yearly）由她填，程式只換算，不從句子裡猜。
- 約定（pact）：open＝還沒做到、always＝以後都照這樣、done＝做到了、dropped＝不算了。做到沒有由她標，程式不看字猜。
- 那時的原話（scene＝他當時的情形，felt＝她自己說過的感覺）：寫的地方查過真的在那段對話裡才存。
- 她怎麼寫、kind 叫什麼都不管。程式唯一會跳過的情況是 standby 開著，被跳過時只在 guard_events 記規則名＋類型。

抄誰：Graphiti（Apache-2.0）的 bi-temporal edge——invalid_at／expired_at 標舊、新事實另起一列，照做法自己寫；
mem0（Apache-2.0）的 ADD／UPDATE／DELETE 記憶操作分類（這裡 UPDATE＝改正、DELETE＝收回，都不真刪）；
Letta（Apache-2.0）core memory 的 human／persona 兩個 block 分開放——這裡改成「我們」「他」兩區，存事件不存一段摘要。
"""
from __future__ import annotations

import datetime
import json
import logging
import sqlite3
import time
import unicodedata

import xl_selfchange as SC

LOG = logging.getLogger("xl_bond")
ZONES = ("us", "him")
ZONE_ALIASES = {"us": "us", "我們": "us", "we": "us", "him": "him", "他": "him", "he": "him"}
ZONE_TITLES = {"us": "【我們】", "him": "【他】"}
SCENE_LIMIT = 8
TOPIC_LIMIT = 3
PACTS = ("open", "always", "done", "dropped")
EXTRA = (("pact", "TEXT"), ("scene", "TEXT"), ("felt", "TEXT"))
TEXT_MAX = 2000  # 只防一次塞進整份檔案；她平常寫的長度遠低於這個


def _now(now=None):
    return float(time.time() if now is None else now)


def _nfc(text):
    return unicodedata.normalize("NFC", str(text or "")).strip()


def _zone(value):
    return ZONE_ALIASES.get(str(value or "").strip().lower())


def _refs(*groups):
    out = set()
    for group in groups:
        if isinstance(group, str):
            group = [group]
        for ref in group or ():
            ref = str(ref or "").strip()
            if ref:
                out.add(ref[:120])
    return sorted(out)


def _has_table(db):
    try:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='xl_bond'").fetchone() is not None
    except sqlite3.Error:
        return False


def _has_reason(db):
    return any(r[1] == "reason" for r in db.execute("PRAGMA table_info(xl_bond)"))


def _has_day(db):
    return any(r[1] == "yearly" for r in db.execute("PRAGMA table_info(xl_bond)"))


def _has_pact(db):
    return any(r[1] == "felt" for r in db.execute("PRAGMA table_info(xl_bond)"))


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_bond (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, "
               "zone TEXT NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', "
               "mutual INTEGER NOT NULL DEFAULT 0, source_refs TEXT NOT NULL DEFAULT '[]', at REAL NOT NULL, "
               "invalid_at REAL, superseded_by INTEGER, src TEXT NOT NULL DEFAULT '', reason TEXT, quote TEXT, day TEXT, "
               "yearly INTEGER NOT NULL DEFAULT 0, pact TEXT, scene TEXT, felt TEXT)")
    if not _has_day(db):
        db.execute("ALTER TABLE xl_bond ADD COLUMN day TEXT")
        db.execute("ALTER TABLE xl_bond ADD COLUMN yearly INTEGER NOT NULL DEFAULT 0")
    if not any(r[1] == "quote" for r in db.execute("PRAGMA table_info(xl_bond)")):  # 他說這件事的原話，只放本機
        db.execute("ALTER TABLE xl_bond ADD COLUMN quote TEXT")
    if not _has_reason(db):
        db.execute("ALTER TABLE xl_bond ADD COLUMN reason TEXT")
    have = {r[1] for r in db.execute("PRAGMA table_info(xl_bond)")}
    for name, kind in EXTRA:
        if name not in have:
            db.execute(f"ALTER TABLE xl_bond ADD COLUMN {name} {kind}")
    db.execute("CREATE INDEX IF NOT EXISTS xl_bond_owner_zone ON xl_bond (owner, zone, invalid_at, at)")
    SC.attach(db)


def _standby(owner, where):
    """standby 開著就不寫。判斷方式和 xl_mind 完全一樣（同一個函式），不放寬也不收緊。"""
    import xl_mind  # noqa: PLC0415
    if not xl_mind._is_standby(owner):  # noqa: SLF001
        return False
    try:
        import guard_events  # noqa: PLC0415
        guard_events.note("bond_standby_skip", "standby_mode", "block", where)
    except Exception:  # noqa: BLE001 - 紀錄寫不進去不影響
        pass
    return True


def _row(r):
    if r is None:
        return None
    keys = ("id", "owner", "zone", "text", "kind", "mutual", "source_refs", "at", "invalid_at", "superseded_by", "src", "day",
            "yearly", "pact", "scene", "felt")
    out = dict(zip(keys, r))
    if not out["pact"] and out["mutual"] and out["kind"] == "約定":  # 這一欄之前記的約定：她還沒說做到了沒
        out["pact"] = "open"
    try:
        out["source_refs"] = json.loads(out["source_refs"] or "[]")
    except ValueError:
        out["source_refs"] = []
    return out


def _cols(db):
    """要讀的欄位；唯讀打開的舊庫還沒有後來加的那幾欄，就當沒填。"""
    return ("id, owner, zone, text, kind, mutual, source_refs, at, invalid_at, superseded_by, src, "
            + ("day, yearly" if _has_day(db) else "NULL, 0") + (", pact, scene, felt" if _has_pact(db) else ", NULL, NULL, NULL"))


def his_day(row, today):
    """她替這一筆填的日子（date）。每年都有的挑離今天最近的那一次；沒填回 None。"""
    try:
        day = datetime.date.fromisoformat(str(row.get("day") or ""))
    except ValueError:
        return None
    if not row.get("yearly"):
        return day

    def that(year):
        try:
            return day.replace(year=year)
        except ValueError:  # 2/29
            return datetime.date(year, 2, 28)
    return min((that(today.year + n) for n in (-1, 0, 1)), key=lambda d: abs((d - today).days))


def day_words(row):
    """寫在那一筆後面的日子：每年的寫「每年幾月幾日」，只有一次的寫「幾月幾日」；沒填是空的。"""
    try:
        day = datetime.date.fromisoformat(str(row.get("day") or ""))
    except ValueError:
        return ""
    return f"（每年 {day.month}/{day.day}）" if row.get("yearly") else f"（{day.month}/{day.day}）"


def get(db, item_id):
    if db is None or not _has_table(db):
        return None
    return _row(db.execute(f"SELECT {_cols(db)} FROM xl_bond WHERE id=?", (int(item_id),)).fetchone())


def rows(db, owner, zone=None, *, include_invalid=False, limit=None):
    """她的我們／他區，新的在前。include_invalid＝連被改正、收回的舊列一起。"""
    if db is None or not _has_table(db):
        return []
    sql = f"SELECT {_cols(db)} FROM xl_bond WHERE owner=?"
    args = [owner]
    if zone:
        sql += " AND zone=?"
        args.append(zone)
    if not include_invalid:
        sql += " AND invalid_at IS NULL"
    sql += " ORDER BY at DESC, id DESC"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    return [_row(r) for r in db.execute(sql, args).fetchall()]


def _key(row):
    return {"zone": row["zone"], "text": _nfc(row["text"]), "source_refs": sorted(row["source_refs"])}


def _after(op, row, **extra):
    out = {"op": op, "id": row.get("id"), "zone": row["zone"], "text": _nfc(row["text"]),
           "source_refs": sorted(row["source_refs"]), "mutual": int(row["mutual"]), "kind": row["kind"]}
    out.update(extra)
    return out


def _insert(db, owner, zone, text, kind, mutual, refs, src, now, quote="", day=None, yearly=False, pact=None, scene="", felt=""):
    cur = db.execute("INSERT INTO xl_bond (owner, zone, text, kind, mutual, source_refs, at, src, quote, day, yearly, pact, scene, "
                     "felt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (owner, zone, text, kind, int(bool(mutual)), json.dumps(refs, ensure_ascii=False), now, src,
                      str(quote or "")[:600] or None, day or None, int(bool(day and yearly)),
                      pact if pact in PACTS else None, str(scene or "")[:200] or None, str(felt or "")[:200] or None))
    return int(cur.lastrowid)


def add(db, owner, zone, text, *, mutual=False, kind="", refs=(), src="", actor="her", session="chat", now=None,
        check_standby=True, quote="", day=None, yearly=False, pact=None, scene="", felt=""):
    """記一筆（day＝她填的日子 YYYY-MM-DD，yearly＝每年都有）。回新列 id；同一區、同樣的話、同樣的 mutual 還有效的話回原本那筆 id（不重複記）。
"""
    zone = _zone(zone)
    text = _nfc(text)[:TEXT_MAX]
    if db is None or not owner or zone is None or not text:
        return None
    if check_standby and _standby(owner, "xl_bond.add"):
        return None
    init(db)
    refs = _refs(refs)
    mutual = int(bool(mutual))
    same = db.execute("SELECT id FROM xl_bond WHERE owner=? AND zone=? AND text=? AND mutual=? AND invalid_at IS NULL",
                      (owner, zone, text, mutual)).fetchone()
    if same:
        return int(same[0])
    stamp = _now(now)
    kind = str(kind or "").strip()[:60]
    row = {"zone": zone, "text": text, "source_refs": refs, "mutual": mutual, "kind": kind}
    with db:
        SC.begin(db, zone, "bond:new", session=session, actor=actor, after=_after("add", row), trigger_refs=refs,
                 now=stamp)
        try:
            new_id = _insert(db, owner, zone, text, kind, mutual, refs, str(src or ""), stamp, quote, day, yearly, pact, scene, felt)
        finally:
            SC.end(db)
    return new_id


def _latest(db, item_id):
    """被改正過的話一路接到最新那筆（還有效的、或被收回的最後一筆）。"""
    row = get(db, item_id)
    seen = set()
    while row and row["superseded_by"] and row["id"] not in seen:
        seen.add(row["id"])
        nxt = get(db, row["superseded_by"])
        if nxt is None:
            break
        row = nxt
    return row


def fix(db, owner, item_id, text=None, *, zone=None, mutual=None, kind=None, refs=(), src="", actor="her",
        session="chat", now=None, check_standby=True, mistake=False, quote="", day=None, yearly=None, pact=None, scene="", felt=""):
    """改正：舊列標 invalid_at／superseded_by，再加一列新的（舊原文不動）。回新列 id。
    text／zone／mutual／kind 沒給就沿用舊的；source_refs＝舊的＋新的。
    day 沒給：字沒改、或是每年都有的日子就沿用；改了字的一次性日子不沿用（改期了還留舊日子會說錯）。
    pact 沒給沿用舊的（約定改期還是同一件約定）；scene、felt 沒給：字沒改才沿用。
    mistake＝舊的那筆是當初記錯（舊列 reason=mistake，現場段不把它講成以前的事），不是後來變了。"""
    if db is None or not owner or not _has_table(db):
        return None
    if check_standby and _standby(owner, "xl_bond.fix"):
        return None
    old = _latest(db, item_id)
    if old is None or old["owner"] != owner or old["invalid_at"] is not None:
        return None
    init(db)
    new_zone = _zone(zone) if zone is not None else old["zone"]
    if new_zone is None:
        return None
    new_text = _nfc(text)[:TEXT_MAX] if text is not None and _nfc(text) else old["text"]
    row = {"zone": new_zone, "text": new_text, "source_refs": _refs(old["source_refs"], refs),
           "mutual": int(bool(old["mutual"] if mutual is None else mutual)),
           "kind": old["kind"] if kind is None else str(kind or "").strip()[:60]}
    if not day and (new_text == old["text"] or old["yearly"]):
        day = old["day"]
    yearly = old["yearly"] if yearly is None else yearly
    if new_text == old["text"]:
        scene, felt = scene or old["scene"], felt or old["felt"]
    stamp = _now(now)
    before = _key(old)
    with db:
        if new_zone == old["zone"]:
            SC.begin(db, new_zone, f"bond:{old['id']}", session=session, actor=actor, before=before,
                     after=_after("fix", row, old=old["id"]), trigger_refs=row["source_refs"], now=stamp)
        else:  # 換區：離開舊區一列、進新區一列
            SC.begin(db, old["zone"], f"bond:{old['id']}", session=session, actor=actor, before=before,
                     after={"op": "move_out", "id": old["id"], "to": new_zone}, trigger_refs=row["source_refs"],
                     now=stamp)
        try:
            db.execute("UPDATE xl_bond SET invalid_at=?, reason=? WHERE id=?",
                       (stamp, "mistake" if mistake else None, old["id"]))
            if new_zone != old["zone"]:
                SC.begin(db, new_zone, f"bond:{old['id']}", session=session, actor=actor,
                         after=_after("add", row, old=old["id"]), trigger_refs=row["source_refs"], now=stamp)
            new_id = _insert(db, owner, new_zone, new_text, row["kind"], row["mutual"], row["source_refs"],
                             str(src or ""), stamp, quote, day, yearly, pact or old["pact"], scene, felt)
            db.execute("UPDATE xl_bond SET superseded_by=? WHERE id=?", (new_id, old["id"]))
        finally:
            SC.end(db)
    return new_id


def retract(db, owner, item_id, *, actor="her", session="chat", now=None, check_standby=True):
    """收回一筆（她發現記錯、或這件事不算了）：只標 invalid_at，不刪。回 True／False。"""
    if db is None or not owner or not _has_table(db):
        return False
    if check_standby and _standby(owner, "xl_bond.retract"):
        return False
    old = _latest(db, item_id)
    if old is None or old["owner"] != owner or old["invalid_at"] is not None:
        return False
    stamp = _now(now)
    with db:
        SC.begin(db, old["zone"], f"bond:{old['id']}", session=session, actor=actor, before=_key(old),
                 after={"op": "drop", "id": old["id"]}, trigger_refs=old["source_refs"], now=stamp)
        try:
            db.execute("UPDATE xl_bond SET invalid_at=? WHERE id=?", (stamp, old["id"]))
        finally:
            SC.end(db)
    return True


def settle(db, owner, item_id, pact, *, actor="her", session="chat", now=None, check_standby=True):
    """她說這個約定做到了、不算了、還沒、或以後都照這樣：只改這一欄，事情本身還在。回 True／False。"""
    if db is None or not owner or pact not in PACTS or not _has_table(db):
        return False
    if check_standby and _standby(owner, "xl_bond.settle"):
        return False
    init(db)
    row = _latest(db, item_id)
    if row is None or row["owner"] != owner or row["invalid_at"] is not None:
        return False
    if row["pact"] == pact:
        return True
    with db:
        SC.begin(db, row["zone"], f"bond:{row['id']}", session=session, actor=actor, before={"pact": row["pact"] or ""},
                 after={"op": "pact", "id": row["id"], "pact": pact}, trigger_refs=row["source_refs"], now=_now(now))
        try:
            db.execute("UPDATE xl_bond SET pact=? WHERE id=?", (pact, row["id"]))
        finally:
            SC.end(db)
    return True


def current_refs(db, owner):
    """這一輪的來源：xl_inbox 裡正在跑的那則（同一個人優先，沒有就最新一則）→ ["req:<request_id>"]。"""
    try:
        row = db.execute("SELECT request_id FROM xl_inbox WHERE sender=? ORDER BY at DESC LIMIT 1", (owner,)).fetchone()
        if row is None:
            row = db.execute("SELECT request_id FROM xl_inbox ORDER BY at DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        return []
    return [f"req:{row[0]}"] if row and row[0] else []


def add_from_extract(db, owner, item, refs, *, now=None, session="chat"):
    """給對話後抽取（xl_mind）用。item 欄位：
    - zone（必填）："us"／"him"（也收「我們」「他」）
    - text（必填，也收 what）：一句話，照原文存
    - mutual（選填，預設 False）：兩個人都確認過才 True
    - kind（選填，自由字串）
    - fix_of（選填）：要改正的舊列 id；有給就走 fix（舊列標 invalid、加新列）
    - quote（選填）：他說這件事的原話，只存在這一列（不進改變帳、不進紀錄）
    - day、yearly（選填）：她填的日子 YYYY-MM-DD、是不是每年都有
    - mistake（選填）：舊的那筆是當初記錯，不是後來變了
    refs：這一輪的來源（例如 ["req:<rid>"]）。actor＝program、src＝extract。回新列 id 或 None。"""
    if not isinstance(item, dict):
        return None
    zone = _zone(item.get("zone"))
    text = item.get("text") or item.get("what")
    if zone is None:
        return None
    if item.get("fix_of"):
        try:
            target = int(item["fix_of"])
        except (TypeError, ValueError):
            target = None
        if target:
            new_id = fix(db, owner, target, text, zone=zone,
                         mutual=item.get("mutual") if "mutual" in item else None,
                         kind=item.get("kind") if "kind" in item else None, refs=refs, src="extract",
                         actor="program", session=session, now=now, mistake=bool(item.get("mistake")),
                         quote=item.get("quote"), day=item.get("day"), yearly=item.get("yearly") or None,
                         pact=item.get("pact"), scene=item.get("scene"), felt=item.get("felt"))
            if new_id:
                return new_id
    return add(db, owner, zone, text, mutual=bool(item.get("mutual")), kind=item.get("kind") or "", refs=refs,
               src="extract", actor="program", session=session, now=now, quote=item.get("quote"), day=item.get("day"),
               yearly=bool(item.get("yearly")), pact=item.get("pact"), scene=item.get("scene"), felt=item.get("felt"))


# ---------- 給大腦看的現場段 ----------
def unlisted(db, owner, *, now=None, limit=SCENE_LIMIT):
    """scene_block 這輪沒列出來的那幾筆（只有現行版），給每輪的相關回想當候選（xl_host._recall_pool），欄位照記憶即時表。
    編號加 bond: 才不會和記憶庫的撞；content 只有她寫的字（拿來比對），line 是她看到的那一行。"""
    import xl_mind  # noqa: PLC0415
    if db is None or not owner or xl_mind._is_standby(owner):  # noqa: SLF001
        return []
    stamp = _now(now)
    return [{"id": f"bond:{r['id']}", "content": r["text"], "path": f"bond/{zone}", "created_at": r["at"],
             "updated_at": r["at"], "line": _line(r, stamp, None)}
            for zone in ZONES for r in rows(db, owner, zone)[max(0, int(limit)):]]


def _days(now, at):
    days = int((float(now) - float(at)) // 86400)
    return "今天" if days <= 0 else f"{days} 天沒動靜"


def then(row):
    """記的時候他的原話、她自己說過的感覺（都查過真的在那段話裡）；沒有是空的。"""
    return "".join(f"（{who}：「{row[key]}」）" for key, who in (("scene", "他那時說"), ("felt", "我那時說")) if row.get(key))


def _line(row, now, earlier, ids=False):
    mark = "兩人確認過" if row["mutual"] else "我單方面"
    kind = f"・{row['kind']}" if row["kind"] else ""
    # 被改正的可能是當初記錯，也可能後來變了（當時是對的）→ 只說哪天記的是什麼，不替她認錯
    # 他明說記錯的那種不放舊內容（那不是他的過去），只說更正過；要看原文用 bond_list
    day = time.strftime("%m/%d", time.localtime(earlier[1])) if earlier else ""
    was = "" if not earlier else f"（{day} 記錯了，更正過）" if earlier[2] == "mistake" else f"（{day} 記的是：{earlier[0]}）"
    number = f"#{row['id']} " if ids else ""
    return f"・{number}[{mark}{kind}｜{_days(now, row['at'])}] {row['text']}{then(row)}{was}"


def _earlier(db, item_id):
    """改正前那一筆的 (原文, 記的時間, 原因)；沒有回 None。"""
    reason = "reason" if _has_reason(db) else "NULL"
    row = db.execute(f"SELECT text, at, {reason} FROM xl_bond WHERE superseded_by=? ORDER BY id DESC LIMIT 1",
                     (item_id,)).fetchone()
    return (row[0], float(row[1]), row[2]) if row else None


def topics(db, owner, *, now=None, limit=20):
    """她想問他、還沒問的事（xl_mind kind=ask，同一本帳，不另外存）。"""
    import xl_mind  # noqa: PLC0415
    if (db is None or not owner or not xl_mind._table_exists(db) or xl_mind._is_standby(owner)  # noqa: SLF001
            or xl_mind.setting(db, owner, "mind_on") != "on"):
        return []
    return xl_mind.active(db, owner, kinds=("ask",), limit=limit, now=now)


def _topic_lines(db, owner, stamp):
    """【我心裡掛著的事】一輪只帶幾件、答應過的排前面，想問他的常被擠掉：被擠掉的在這裡列出來（已經列過的不重複）。"""
    import xl_mind  # noqa: PLC0415
    items = topics(db, owner, now=stamp)
    if not items:
        return []
    shown = {r["id"] for r in xl_mind.active(db, owner, limit=int(xl_mind.setting(db, owner, "mind_scene_max")), now=stamp)}
    return [f"・{r['what']}（{_days(stamp, r['at'])}）" for r in items if r["id"] not in shown][:TOPIC_LIMIT]


def _his_facts(db, owner, stamp):
    """他自己說過、她該知道的現況（只是事實，不是規則）。一塊壞掉不影響其他。"""
    import line_cooldown  # noqa: PLC0415
    import line_schedule  # noqa: PLC0415
    import line_topics  # noqa: PLC0415
    senders = line_cooldown.senders_for(db, owner)
    out = []
    for title, lines in (("【他設的提醒，還沒響】（時間到會傳給他；要設、改、取消用 reminder 工具，# 是編號）",
                          lambda: line_schedule.waiting_lines(db, senders)),
                         ("【話題現況】（他說過的；他自己提起就照常聊）",
                          lambda: line_topics.fact_lines(db, senders, stamp))):
        try:
            got = lines()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_bond: %s skipped (%s)", title[:8], type(exc).__name__)
            continue
        if got:
            out.append("\n".join([title, *got]))
    return out


def scene_block(db, owner, *, now=None, limit=SCENE_LIMIT, ids=False, zones=ZONES):
    """【我們】【他】兩段（每段新的在前、最多 limit 筆，多的講還有幾筆）。
    每筆標「兩人確認過／我單方面」和「N 天沒動靜」；被改正過的附上之前哪天記的是什麼。
    ids=True 才帶編號（xl_idle 拿來去重）：聊天時帶著，她會對他講「#5 那條」；要改哪一筆用 bond_list 查編號。
    zones＝()：【我們】【他】已經整份在她眼前（xl_front），只給後面兩段。
    最後是【想問他的】（topics；【我心裡掛著的事】已經列的不重複）。"""
    import xl_mind  # noqa: PLC0415
    if db is None or not owner or xl_mind._is_standby(owner):  # noqa: SLF001
        return ""
    stamp = _now(now)
    parts = []
    for zone in zones:
        items = rows(db, owner, zone)
        if not items:
            continue
        shown = items[:max(1, int(limit))]
        lines = [ZONE_TITLES[zone]]
        lines += [_line(r, stamp, _earlier(db, r["id"]), ids) for r in shown]
        if len(items) > len(shown):
            lines.append(f"（還有 {len(items) - len(shown)} 筆沒列出來，要看可以用 bond_list）")
        parts.append("\n".join(lines))
    asks = _topic_lines(db, owner, stamp)
    if asks:
        parts.append("\n".join(["【想問他的】", *asks]))
    parts += _his_facts(db, owner, stamp)
    return "\n".join(parts)


# ---------- 退回（xl_selfrestore 用） ----------
def state(db):
    """{"us": [...], "him": [...]}；每列 {zone, text(NFC), source_refs(排序)}，照 (zone, text) 排，不含 id、時間。"""
    out = {zone: [] for zone in ZONES}
    if db is None or not _has_table(db):
        return out
    for zone, text, refs in db.execute("SELECT zone, text, source_refs FROM xl_bond WHERE invalid_at IS NULL"):
        if zone not in out:
            continue
        try:
            refs = sorted(json.loads(refs or "[]"))
        except ValueError:
            refs = []
        out[zone].append({"zone": zone, "text": _nfc(text), "source_refs": refs})
    for zone in out:
        out[zone].sort(key=lambda r: (r["zone"], r["text"], json.dumps(r["source_refs"], ensure_ascii=False)))
    return out


def replay(state_rows, after, before):
    """一列改變帳套到某一區的狀態列上（xl_selfrestore._replay 用）。回新的列（已排序）。"""
    out = [dict(r) for r in state_rows or ()]
    if isinstance(after, dict) and after.get("op") == "restore":
        out = [dict(r) for r in after.get("rows") or ()]
    else:
        if isinstance(before, dict) and "text" in before:
            want = {"zone": before.get("zone"), "text": _nfc(before.get("text")),
                    "source_refs": sorted(before.get("source_refs") or [])}
            for i, r in enumerate(out):
                if r == want:
                    del out[i]
                    break
        if isinstance(after, dict) and after.get("op") in ("add", "fix"):
            out.append({"zone": after["zone"], "text": _nfc(after["text"]),
                        "source_refs": sorted(after.get("source_refs") or [])})
    out.sort(key=lambda r: (r["zone"], r["text"], json.dumps(r["source_refs"], ensure_ascii=False)))
    return out


def restore(db, zone, target, *, actor, session, rolled, now=None):
    """把某一區退回到 target（state() 那種列）：現在有、目標沒有的標 invalid_at（src 不動、帳記 restore）；
    目標有、現在沒有的追加一列（mutual／kind／owner 從同樣內容的舊列找回，src＝restore）。舊列一律不刪。
"""
    init(db)
    stamp = _now(now)
    target = [dict(r) for r in target or ()]
    current = db.execute(f"SELECT {_cols(db)} FROM xl_bond WHERE zone=? AND invalid_at IS NULL ORDER BY id",
                         (zone,)).fetchall()
    current = [_row(r) for r in current]
    remaining = [dict(r) for r in target]
    drop = []
    for row in current:
        key = _key(row)
        if key in remaining:
            remaining.remove(key)
        else:
            drop.append(row)
    with db:
        SC.begin(db, zone, "restore", session=session, actor=actor, before=state(db)[zone],
                 after={"op": "restore", "rows": target}, rollback_of=rolled, now=stamp)
        try:
            for row in drop:
                db.execute("UPDATE xl_bond SET invalid_at=? WHERE id=?", (stamp, row["id"]))
            for want in remaining:
                old = db.execute("SELECT owner, kind, mutual, text, source_refs, day, yearly, pact, scene, felt FROM xl_bond WHERE zone=? "
                                 "ORDER BY id DESC", (zone,)).fetchall()
                hit = next((o for o in old if _nfc(o[3]) == want["text"]
                            and sorted(json.loads(o[4] or "[]")) == want["source_refs"]), None)
                if hit is None:
                    hit = next((o for o in old if _nfc(o[3]) == want["text"]), None)
                owner = hit[0] if hit else _first_owner(db)
                _insert(db, owner, zone, want["text"], hit[1] if hit else "", hit[2] if hit else 0,
                        want["source_refs"], "restore", stamp, day=hit[5] if hit else None, yearly=bool(hit and hit[6]),
                        **(dict(zip(("pact", "scene", "felt"), hit[7:])) if hit else {}))
        finally:
            SC.end(db)
    return {"dropped": [r["id"] for r in drop], "added": len(remaining)}


def _first_owner(db):
    try:
        row = db.execute("SELECT sender FROM owners LIMIT 1").fetchone()
    except sqlite3.Error:
        row = None
    return row[0] if row else ""

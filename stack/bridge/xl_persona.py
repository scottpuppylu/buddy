"""xl-persona：夥伴的人設分三區，組成每一代會話固定不變的 system 前綴。

抄誰：
- dsh-agent-soul（只抄做法）：人格分層、注入順序固定（邊界 → 人設 → 記憶 → 便條…），越不會變的放越前面。
  這裡：①原則（像它的 boundary，最前面）→ ②她自己的區（像 persona）→ 他的資料卡 → 段名說明。
- dsh-world（MIT）：分節人設，渲染時沒內容的節跳過；她自己寫的節「標題固定、每節和總字數有上限」才收
  （selfWriteRefusal）；每次改前留一份（keepSelfCopy）；自己的區只在開新會話時讀進來，快取才保得住。
- Letta：block 有 read_only 旗標（①原則就是唯讀 block）；改動留版本、可以退回（MemFS 用 git 留版）。
- SillyTavern：角色卡的版本號只給人看，不進提示詞（這裡版本號、雜湊都不進 system）。

三區：
- ①原則區（唯讀）：stack/persona_principles.md，固定的 4 條。程式不提供任何寫入它的路。
  只有它（或他的資料卡）改了，generation_key 才會變 → 呼叫端換新一代會話。
- ②她自己寫的區：從 stack/persona.md 照「## 」標題切成節，逐字（含換行 CRLF）存進 persona_self；
  串回來和 persona.md 一個位元組都不差（測試＋報告 diff 證明）。她改自己：不用審，有紀錄就好。
  寫入要 persona_self_write 開，而且要先存過「演化前」（save_preevo）。
  她改的只進「待併入」，下一代會話開始（begin_generation）才併進來，不換代、不打壞這一代的快取。
- ③版本：seed／edit／rollback／file／preevo／initial 每次都留一整份（persona_versions），退回＝把舊版複製成新的一版。
  原版（seed）、演化前（preevo）、正式初版（initial）和 4 條原則（principles）由資料庫觸發器鎖住，刪不掉也改不了。
還沒 seed 過就是 persona.md 原文。

不放進 system 的：日期、時間、心情、記憶、版本號（每天會變的一律放【現場】，xl_scene）；
DSH 的助理身分、AGENTS.md。persona-dsh-addendum.md 不在這三區裡，由 dsh_service.PersonaPlugin 接在人設後面
（一個大腦也用它：工具怎麼用、做事的方法）。
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import guard_events
import xl_selfchange as SC

ROOT = Path(__file__).resolve().parents[2]
PERSONA = ROOT / "stack" / "persona.md"
PRINCIPLES = ROOT / "stack" / "persona_principles.md"
PICKS = ROOT / "stack" / "personas"      # 個性範本：有這個資料夾才有第一次設定頁（first_setup）
MINE = ROOT / "runtime" / "persona.md"   # 第一次設定頁存的人設；放 runtime，更新程式不會蓋掉
CARD = ROOT / "runtime" / "user-card.md"
INITIAL_DIR = ROOT / "runtime" / "persona-initial"
PREEVO_DIR = ROOT / "runtime" / "persona-preevo"
PREEVO_LABEL = "演化前"
LOCK_KEY = "principles"
LOCK_TITLE = "不會變的原則"
STARTING_POINTS = ("seed", "preevo", "initial", "principles")  # 不准刪、不准改的版本列
WEEK_S = 7 * 86400
CHANNEL = "line"

# 三段的段名說明（在固定前綴說一次比較穩；不放日期、不放身分）
HIS_LINE = "【這句】"  # xl_host 標在他的話前面
SEGMENT_NOTE = ("（他傳來的訊息可能分成三段：【剛說過】是你們前面聊過的；【現場】是只有你知道的現場資訊，"
                "不是他說的話，不用念出來；【這句】才是他剛剛說的。）")

ON_OFF = ("on", "off")
# name: (設定頁標題, 選項, 預設)
SETTINGS = {
    "persona_self_write": ("她可以自己改人設（她自己的區）", ON_OFF, "off"),
    "persona_section_max": ("她自己的區：每一節最多幾字", ("1000", "1500", "3000"), "1500"),
    "persona_total_max": ("她自己的區：全部最多幾字", ("5000", "6000", "8000", "12000"), "6000"),
    "persona_weekly_delta_chars": ("她改人設：一週改超過幾字就另外記一筆", ("400", "800", "1500"), "800"),
}
HINTS = {
    "persona_self_write": "要先存好「演化前」那一份才能開。開了以後，她改的在下一段新對話生效，每改一次都留一版、可以退回",
    "persona_section_max": "她改某一節時超過就不收（標題不能改）",
    "persona_total_max": "她自己的區全部加起來超過就不收",
    "persona_weekly_delta_chars": "最近 7 天各節新增加刪除的字數總和。只是觀察線：超過時另外記一筆，不擋她。"
                                  "800 約是全部上限 6000 字的 13%，全部換掉至少要 8 週，也比一節的上限 1500 字小",
}
ACTIONS = ("persona_rollback",)


# ---------- 設定 ----------
def setting(db, sender, name):
    import line_inner  # noqa: PLC0415 - 共用 inner_settings 表
    default = SETTINGS[name][2]
    try:
        value = str(line_inner.setting(db, sender, name, default))
    except Exception:  # noqa: BLE001 - 讀不到用預設（預設是比較保守的那邊）
        return default
    return value if value in SETTINGS[name][1] else default


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip()
    value = {"True": "on", "true": "on", "False": "off", "false": "off"}.get(value, value)
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    if name == "persona_self_write" and value == "on" and not evolution_saved(db):
        return "還沒存「演化前」那一份，先存好才能打開（python xl_persona.py preevo）。"
    line_inner.set_setting(db, sender, name, value)
    label = SETTINGS[name][0]
    return f"{label}：{'開' if value == 'on' else '關'}。" if value in ON_OFF else f"{label}：{value}。"


def panel_state(db, sender):
    init(db)
    head = versions(db, limit=8)
    return {name: setting(db, sender, name) for name in SETTINGS} | {
        "labels": {name: spec[0] for name, spec in SETTINGS.items()},
        "hints": dict(HINTS),
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items() if spec[1] != ON_OFF},
        "initial": initial_saved(db),
        "preevo": evolution_saved(db),
        "week": week_delta(db),
        "applied": applied_version(db),
        "pending": pending(db),
        "versions": [{k: v[k] for k in ("id", "at", "kind", "author", "note")} for v in head]}


def panel_act(db, sender, op, value):
    """設定頁的「退回到某一版」：value＝版本編號。退回也是新的一版，下一代會話才生效。"""
    if op != "persona_rollback":
        return "不認得這個動作。"
    try:
        vid = int(str(value).strip())
    except ValueError:
        return "版本編號要是數字。"
    ok, msg = rollback(db, vid, author="panel")
    return msg


# ---------- 資料表 ----------
def init(db):
    with db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS persona_self (key TEXT PRIMARY KEY, ord INTEGER NOT NULL, title TEXT NOT NULL,
                body TEXT NOT NULL, author TEXT NOT NULL, source TEXT, updated_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS persona_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
                kind TEXT NOT NULL, author TEXT NOT NULL, note TEXT, sha TEXT NOT NULL, sections TEXT NOT NULL,
                locked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS persona_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
        """ + "".join(f"""
            CREATE TRIGGER IF NOT EXISTS persona_versions_keep_{op.lower()} BEFORE {op} ON persona_versions
                WHEN OLD.locked = 1 OR OLD.kind IN {STARTING_POINTS!r}
                BEGIN SELECT RAISE(ABORT, 'persona starting points are locked'); END;
        """ for op in ("UPDATE", "DELETE")))


def _meta(db, name, default=None):
    row = db.execute("SELECT value FROM persona_meta WHERE name=?", (name,)).fetchone()
    return row[0] if row else default


def _set_meta(db, name, value):
    db.execute("INSERT OR REPLACE INTO persona_meta VALUES (?, ?)", (name, str(value)))


# ---------- ②：照「## 」切節 ----------
def split_sections(text):
    """persona.md → [(key, title, body)]；body 逐字保留（含標題行、換行），''.join(body) == text。
    第一節是標題「## 」之前的開頭（key=preamble）。"""
    parts = re.split(r"(?m)^(?=## )", text)
    out = []
    for i, part in enumerate(parts):
        if not part:
            continue
        first = part.splitlines()[0] if part.splitlines() else ""
        if first.startswith("## "):
            title = first[3:].strip()
            key = f"s{i}"
        else:
            title, key = "", "preamble"
        out.append((key, title, part))
    return out


def render_sections(rows):
    """[(key, title, body)] 照順序串起來；空的節跳過（dsh-world：沒內容的不渲染）。前一節沒有換行結尾就補一個，
    後一節的標題才不會黏在上一句後面（她自己加的節排在檔案最後一節後面）。"""
    out = ""
    for _key, _title, body in rows:
        if body.strip():
            out += ("\n" if out and not out.endswith("\n") else "") + body
    return out


def _has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _read(path):
    with open(path, encoding="utf-8", newline="") as handle:  # newline='' 才保得住 CRLF
        return handle.read()


def persona_file():
    """人設現在讀哪一個檔：第一次設定頁存過就是那一份，其他一律 persona.md。"""
    return MINE if PICKS.is_dir() and MINE.is_file() else PERSONA


def _named(path):
    """人設檔、原則檔要給她看的樣子：裡面的名字照設定（her_name.in_file）。沒改名就是檔案原文，一個字都不動。"""
    import her_name  # noqa: PLC0415 - 它開頭就要讀這裡的人設檔
    return her_name.in_file(_read(path))


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rows(db):
    return db.execute("SELECT key, title, body FROM persona_self ORDER BY ord").fetchall()


def _snapshot(db, kind, author, note, now=None, locked=0, rows=None):
    rows = _rows(db) if rows is None else rows
    data = json.dumps([list(r) for r in rows], ensure_ascii=False)
    cur = db.execute("INSERT INTO persona_versions (at, kind, author, note, sha, sections, locked) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (float(now or time.time()), kind, author, note, _sha(render_sections(rows)), data, int(locked)))
    return cur.lastrowid


def seeded(db):
    """她自己的區建好了沒（還沒＝所有人都直接讀 persona.md）。只讀。"""
    return _has(db, "persona_self") and bool(_rows(db))


def seed(db, persona_path=None, now=None):
    """第一次：把 persona.md 逐字切進 persona_self，留 seed 版，標成這一代用的版本。已經有了就不動。"""
    init(db)
    if db.execute("SELECT 1 FROM persona_self LIMIT 1").fetchone():
        return False
    text = _named(persona_path or persona_file())
    rows = split_sections(text)
    with db:
        SC.begin(db, "persona", "seed", session="him", actor="him", before=None,
                 after=[[k, t, b] for k, t, b in rows], now=now)
        for ord_, (key, title, body) in enumerate(rows):
            db.execute("INSERT INTO persona_self VALUES (?, ?, ?, ?, 'him', 'persona.md', ?)",
                       (key, ord_, title, body, float(now or time.time())))
        vid = _snapshot(db, "seed", "him", "從 persona.md 逐字切節", now)
        _set_meta(db, "applied", vid)
        _set_meta(db, "file_rows", json.dumps({t: _same(b) for _k, t, b in rows}, ensure_ascii=False))
        _lock_principles(db, now)
        SC.end(db)
    return True


def _lock_principles(db, now=None):
    """4 條原則存一列鎖住的版本（locked=1）。檔案只有他能改；改了就再存一列，舊的留著。"""
    text = principles_text()
    row = db.execute("SELECT sha FROM persona_versions WHERE kind='principles' ORDER BY id DESC LIMIT 1").fetchone()
    if not row or row[0] != _sha(text):
        _snapshot(db, "principles", "him", "4 條固定原則，她不能改", now, locked=1, rows=[(LOCK_KEY, LOCK_TITLE, text)])


def _same(body):
    """比內容用的指紋：換行寫法（CRLF／LF）和結尾空白不算改動（git 在不同機器上會換）。"""
    return _sha(body.replace("\r\n", "\n").rstrip())


def sync_file(db, path=None, now=None):
    """
    回傳換了哪幾節（沒有就是空的）。還沒 seed 過不用併（讀的人本來就讀檔案）。"""
    init(db)
    rows = _rows(db)
    path = Path(path or persona_file())
    if not rows or not path.is_file():
        return []
    base = json.loads(_meta(db, "file_rows", "{}"))
    fresh = [(t, b) for _k, t, b in split_sections(_named(path))]
    seen = {t: _same(b) for t, b in fresh}
    if seen == base:
        return []
    mine = {t: (k, b) for k, t, b in rows}
    numbers = [int(k[1:]) for k, _t, _b in rows if re.fullmatch(r"s\d+", k)] + [0]
    out, changed, spare = [], [], max(numbers)
    for title, body in fresh:
        if title not in mine:
            spare += 1
            out.append((f"s{spare}", title, body))
            changed.append(title)
            continue
        key, old = mine[title]
        theirs = seen[title] != base.get(title) and _same(old) == base.get(title)
        out.append((key, title, body if theirs else old))
        changed += [title] if theirs else []
    for key, title, body in rows:
        if title in seen:
            continue
        if _same(body) == base.get(title):  # 檔案拿掉了、她也沒動過
            changed.append(title)
        else:
            out.append((key, title, body))
    with db:
        if changed:
            SC.begin(db, "persona", "file", session="admin", actor="admin", before=[list(r) for r in rows],
                     after=[list(r) for r in out], now=now)
            _replace(db, out, "admin", "persona.md", now)
            _snapshot(db, "file", "admin", "persona.md 更新：" + "、".join(t or "開頭" for t in changed), now)
            SC.end(db)
        _set_meta(db, "file_rows", json.dumps(seen, ensure_ascii=False))
    return changed


def hers(db, title):
    """這一節她自己改過了：回她現在寫的整節；沒改過、還沒開始用這套就回空字串。"""
    row = next((r for r in _rows(db) if r[1] == title), None) if seeded(db) else None
    return row[2] if row and _same(row[2]) != json.loads(_meta(db, "file_rows", "{}")).get(title) else ""


def let_go(db, title):
    """他說要換掉她改過的這一節：不再算她的，接下來 sync_file 會換成檔案那份。她寫的留在版本裡，可以退回。"""
    base = json.loads(_meta(db, "file_rows", "{}"))
    base[title] = _same(next(body for _key, name, body in _rows(db) if name == title))
    with db:
        _set_meta(db, "file_rows", json.dumps(base, ensure_ascii=False))


def _before_change(db, now=None):
    """改之前的全狀態快照。時間往前推 1 毫秒：和接著那筆帳同一個時間的話，退回重放會以為快照已經含這筆、漏掉它。"""
    if not SC.is_db(db):
        return None
    return SC.snapshot(db, "pre-persona", now=(time.time() if now is None else float(now)) - 0.001)


def _replace(db, rows, author, source, now=None):
    db.execute("DELETE FROM persona_self")
    for ord_, (key, title, body) in enumerate(rows):
        db.execute("INSERT INTO persona_self VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (key, ord_, title, body, str(author)[:40], source, float(now or time.time())))


def working_text(db):
    init(db)
    return render_sections(_rows(db))


def versions(db, limit=50):
    init(db)
    rows = db.execute("SELECT id, at, kind, author, note, sha, sections, locked FROM persona_versions "
                      "WHERE kind<>'principles' ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    keys = ("id", "at", "kind", "author", "note", "sha", "sections", "locked")
    return [dict(zip(keys, r)) for r in rows]


def version_rows(db, vid):
    row = db.execute("SELECT sections FROM persona_versions WHERE id=? AND kind<>'principles'", (int(vid),)).fetchone()
    return [tuple(x) for x in json.loads(row[0])] if row else None


def applied_version(db):
    init(db)
    value = _meta(db, "applied")
    return int(value) if value and str(value).isdigit() else None


def latest_version(db):
    """現在這一代該用的那一版。正式初版（initial）存的是演化前的內容，只留著，不能被當成最新版套回去。"""
    row = db.execute("SELECT MAX(id) FROM persona_versions WHERE kind NOT IN ('principles','initial')").fetchone()
    return row[0] if row else None


def pending(db):
    """她改了但還沒併進這一代的版本數（下一代開始才併）。"""
    applied, latest = applied_version(db), latest_version(db)
    if not latest or not applied:
        return 0
    return db.execute("SELECT COUNT(*) FROM persona_versions WHERE id>? AND kind IN ('edit','rollback','file')",
                      (applied,)).fetchone()[0]


def initial_saved(db):
    init(db)
    return bool(db.execute("SELECT 1 FROM persona_versions WHERE kind='initial' AND locked=1").fetchone())


def evolution_saved(db):
    """有沒有「演化前」那一份（自寫開放前的退回點）。正式初版（initial）另外存，不能拿來代替。"""
    init(db)
    return bool(db.execute("SELECT 1 FROM persona_versions WHERE kind='preevo' AND locked=1").fetchone())


# ---------- 慢慢變（觀察線，不擋） ----------
def _moved(before, after):
    """新增字數＋刪除字數（空白和換行不算）。"""
    a, b = (re.sub(r"\s+", "", str(x or "")) for x in (before, after))
    return sum((i2 - i1) + (j2 - j1) for op, i1, i2, j1, j2
               in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op != "equal")


def week_delta(db, now=None):
    """最近 7 天她自己改了人設多少字：{"chars", "edits", "by_section": {節名: 字數}}。只算她自己改的。"""
    out = {"chars": 0, "edits": 0, "by_section": {}}
    if not _has(db, "self_change_log") or not _has(db, "persona_self"):
        return out
    now = time.time() if now is None else float(now)
    titles = {k: t or "開頭" for k, t, _b in _rows(db)}
    dead = SC.rolled_back(db)  # 已經退回的不算
    for row_id, item, before, after in db.execute(
            "SELECT id, item, before, after FROM self_change_log WHERE system='persona' AND "
            "actor='her' AND at>? AND at<=? ORDER BY id", (now - WEEK_S, now)):
        if item not in titles or row_id in dead:
            continue
        n = _moved(json.loads(before or '""'), json.loads(after or '""'))
        out["chars"] += n
        out["edits"] += 1
        out["by_section"][titles[item]] = out["by_section"].get(titles[item], 0) + n
    return out


def week_line(db, now=None):
    """給她看的一行事實；這週沒改就是空的。"""
    week = week_delta(db, now)
    return f"這週我改了自己的人設 {week['chars']} 字（{'、'.join(week['by_section'])}）" if week["edits"] else ""


def health(db, sender, now=None):
    week, line = week_delta(db, now), int(setting(db, sender, "persona_weekly_delta_chars"))
    if week["chars"] <= line:
        return None
    return {"week_chars": week["chars"], "line": line,
            "alert": f"她這週改了自己的人設 {week['chars']} 字（{'、'.join(week['by_section'])}），超過觀察線 {line}，請看一下成品"}


def _context(db, sender, session, now, given):
    """改的當下脈絡裡有什麼：這則訊息、這週的心情事件、
    最近讀的和滑的；再加上來自哪幾天、是不是全部來自外部內容。不顯示給她，也不要求她附。"""
    now = time.time() if now is None else float(now)
    refs, days, inside, outside = [str(r) for r in given or ()], set(), 0, 0
    if session == "chat":
        import xl_bond  # noqa: PLC0415
        got = [r for r in xl_bond.current_refs(db, sender) if r not in refs]
        refs += got
        if any(r.startswith("req:") for r in refs):
            inside += 1
            days.add(time.strftime("%Y-%m-%d", time.localtime(now)))
    for name, sql, args, own in (
            ("mood", "SELECT at, id FROM mood_events WHERE sender=? AND at>? AND at<=?", (sender, now - WEEK_S, now), True),
            ("fb", "SELECT at, id FROM feedback WHERE sender=? AND rating IS NOT NULL AND at>? AND at<=?",
             (sender, now - WEEK_S, now), True),
            ("read", "SELECT read_at, id FROM xl_shelf WHERE read_at>? AND read_at<=?", (now - 2 * 86400, now), False),
            ("social", "SELECT at, id FROM social_feed_runs WHERE state IN ('ok', 'short') AND at>? AND at<=?", (now - 2 * 86400, now),
             False)):
        try:
            rows = db.execute(sql + " ORDER BY 1 DESC LIMIT 4", args).fetchall()
        except sqlite3.Error:
            continue
        for at, rid in rows:
            refs.append(f"{name}:{rid}")
            days.add(time.strftime("%Y-%m-%d", time.localtime(float(at))))
        inside, outside = inside + (len(rows) if own else 0), outside + (0 if own else len(rows))
    return [*refs, f"days:{len(days)}", "external:" + ("none" if not outside else "some" if inside else "all")]


# ---------- 她自己看自己（mylog_mcp 的 who_i_am） ----------
def sections(db):
    """[{key, title, chars, locked}]；第一個是鎖住的原則。還沒 seed 過就從檔案切（唯讀看，不寫）。"""
    rows = split_rows(db)
    return [{"key": LOCK_KEY, "title": LOCK_TITLE, "body": principles_text(), "locked": True}] + [
        {"key": k, "title": t or "開頭", "body": b, "locked": False} for k, t, b in rows]


def split_rows(db):
    return (_rows(db) if _has(db, "persona_self") else []) or split_sections(_named(persona_file()))


def section(db, name):
    want = _name(name)
    return next((s for s in sections(db) if want in (s["key"], s["title"])), None)


def _name(name):
    return str(name or "").strip().lstrip("#").strip()


# ---------- ③：版本、寫入、退回 ----------
def write_section(db, sender, key, body, author="buddy", reason="", now=None, *, session="chat", trigger_refs=()):
    """她改自己的一節（key＝節的代號或標題）。回傳 (成功?, 說明)。擋下的情況都不寫、不留版。
    硬擋只有一個：4 條固定原則（這四條不變，她是誰由她自己決定）。別的節寫什麼都收，不比對內容。"""
    init(db)
    if _name(key) in (LOCK_KEY, LOCK_TITLE):
        guard_events.note("PERSONA_LOCK", LOCK_TITLE, "deny", where="xl_persona")
        return False, "這 4 條原則是固定的，改不了；其他節都可以改。"
    if setting(db, sender, "persona_self_write") != "on" or not evolution_saved(db):
        return False, "改自己的人設還沒開放，現在只能看。"
    key = next((k for k, t, _b in _rows(db) if _name(key) in (k, t or "開頭")), key)
    body = "" if body is None else str(body)
    if not body.strip():
        return False, "內容是空的。"
    row = db.execute("SELECT title, body FROM persona_self WHERE key=?", (key,)).fetchone()
    if not row:
        return False, "沒有這一節。"
    title, old = row
    first = body.splitlines()[0] if body.splitlines() else ""
    old_first = old.splitlines()[0] if old.splitlines() else ""
    if first.strip() != old_first.strip():
        if first.startswith("## "):
            return False, "標題不能改（第一行要跟原本一樣）。"
        body = old_first + "\r\n\r\n" + body.lstrip("\r\n")  # 她只寫內容也可以，標題照舊補上
    line_end = "\r\n" if "\r\n" in old else "\n"
    body = body.replace("\r\n", "\n").replace("\n", line_end).rstrip() + old[len(old.rstrip()):]  # 後一節才不會黏上來
    if len(body) > int(setting(db, sender, "persona_section_max")):
        return False, "這一節太長了。"
    rows = [(k, t, body if k == key else b) for k, t, b in _rows(db)]
    if len(render_sections(rows)) > int(setting(db, sender, "persona_total_max")):
        return False, "全部加起來太長了。"
    if body == old:
        return False, "內容沒變。"
    snap = _before_change(db, now)
    with db:
        SC.begin(db, "persona", key, session=session, actor=SC.actor_of(author), before=old, after=body,
                 reason_her=reason if SC.actor_of(author) == "her" else "",
                 trigger_refs=_context(db, sender, session, now, trigger_refs),
                 snapshot_id=snap, now=now)
        db.execute("UPDATE persona_self SET body=?, author=?, source=?, updated_at=? WHERE key=?",
                   (body, str(author)[:40], str(reason)[:200] or None, float(now or time.time()), key))
        vid = _snapshot(db, "edit", str(author)[:40], f"{title or key}：{str(reason)[:120]}", now)
        SC.end(db)
    if SC.actor_of(author) == "her" and health(db, sender, now):
        guard_events.note("PERSONA_WEEK", title or "開頭", "observe", where="xl_persona")
    return True, f"已存成第 {vid} 版，下一段新會話生效。"


def add_section(db, sender, name, text, author="buddy", reason="", now=None, *, session="chat", trigger_refs=()):
    """她多寫一節（名字、內容都由她定），排在最後；之後和別的節一樣能改、有舊版。回 (成功?, 說明)。"""
    init(db)
    title, text = " ".join(_name(name).split()), str(text or "").replace("\r\n", "\n").strip()
    if title in (LOCK_KEY, LOCK_TITLE):
        guard_events.note("PERSONA_LOCK", LOCK_TITLE, "deny", where="xl_persona")
        return False, "這 4 條原則是固定的，改不了；換個名字就可以。"
    if setting(db, sender, "persona_self_write") != "on" or not evolution_saved(db):
        return False, "改自己的人設還沒開放，現在只能看。"
    if not title or not text:
        return False, "new 要寫 section（這一節叫什麼）和 text（寫什麼）。"
    if section(db, title):
        return False, f"已經有「{title}」這一節了，用 add 加一句或 write 重寫。"
    rows = _rows(db)
    line_end = "\r\n" if any("\r\n" in b for _k, _t, b in rows) else "\n"
    body = f"## {title}\n\n{text}\n".replace("\n", line_end)
    if len(body) > int(setting(db, sender, "persona_section_max")):
        return False, "這一節太長了。"
    key = f"s{max([int(k[1:]) for k, _t, _b in rows if re.fullmatch(r's[0-9]+', k)] + [0]) + 1}"
    if len(render_sections([*rows, (key, title, body)])) > int(setting(db, sender, "persona_total_max")):
        return False, "全部加起來太長了。"
    snap, stamp = _before_change(db, now), float(now or time.time())
    with db:
        SC.begin(db, "persona", key, session=session, actor=SC.actor_of(author), before=None, after=body,
                 reason_her=reason if SC.actor_of(author) == "her" else "",
                 trigger_refs=_context(db, sender, session, now, trigger_refs), snapshot_id=snap, now=now)
        db.execute("INSERT INTO persona_self VALUES (?, (SELECT COALESCE(MAX(ord), -1) + 1 FROM persona_self), ?, ?, ?, ?, ?)",
                   (key, title, body, str(author)[:40], str(reason)[:200] or None, stamp))
        vid = _snapshot(db, "edit", str(author)[:40], f"{title}（新的一節）：{str(reason)[:120]}", now)
        SC.end(db)
    if SC.actor_of(author) == "her" and health(db, sender, now):
        guard_events.note("PERSONA_WEEK", title, "observe", where="xl_persona")
    return True, f"多了「{title}」這一節。已存成第 {vid} 版，下一段新會話生效。"


def _sentences(body):
    for line in body.splitlines():
        if not line.startswith("## "):
            yield from (part.strip() for part in re.findall(r"[^。！？!?]+[。！？!?]*", line) if part.strip(" -"))


def edit_sentence(db, sender, old, text, name="", **kw):
    """只換一句：照字找，全部的節裡剛好出現一次才換（Letta memory_replace 的做法），舊版照存（write_section）。
    找不到就說沒找到、附最像的一句，不改寫整節。回 (成功?, 說明)。"""
    old = str(old or "").strip().replace("\r\n", "\n")
    if not old:
        return False, "要寫 old（原本那句，照抄）。沒有改。"
    every = [{**s, "body": s["body"].replace("\r\n", "\n")} for s in sections(db)]
    named = [s for s in every if _name(name) in (s["key"], s["title"])]
    hits = [s for s in (named if any(old in s["body"] for s in named) else every) if old in s["body"]]
    count = sum(s["body"].count(old) for s in hits)
    if not count:
        near = max(((difflib.SequenceMatcher(None, old, line).ratio(), s["title"], line)
                    for s in named or every for line in _sentences(s["body"])), default=None)
        return False, "沒找到這一句，沒有改。" + (f"最像的是「{near[1]}」裡的：{near[2]}" if near else "")
    if count > 1:
        return False, f"有 {count} 個地方一樣（{'、'.join(s['title'] for s in hits)}），沒有改；old 多抄一點，讓它只對到一句。"
    text = str(text or "").strip()
    body = hits[0]["body"].replace(old, text)
    if not text:  # 整行拿掉就不留空的項目符號
        body = "\n".join(line for line in body.split("\n") if line.strip() != "-")
        body = re.sub(r"\n{3,}", "\n\n", body)
    ok, message = write_section(db, sender, hits[0]["key"], body, **kw)
    if not ok:
        return False, message
    return True, f"「{hits[0]['title']}」" + (f"改了一句：{old} → {text}" if text else f"拿掉一句：{old}") + f"\n{message}"


def add_sentence(db, sender, name, text, **kw):
    """在一節最後加一句；那節是「- 」條列就照著加一條。"""
    found, text = section(db, name), str(text or "").strip()
    if found is None or not text:
        return False, "add 要寫 text，還有 section 加在哪一節：" + "、".join(
            s["title"] for s in sections(db) if not s["locked"])
    body = found["body"].rstrip()
    if body.splitlines()[-1].startswith("- ") and not text.startswith("- "):
        text = f"- {text}"
    ok, message = write_section(db, sender, found["key"], f"{body}\n{text}", **kw)
    return ok, f"「{found['title']}」加了一句：{text}\n{message}" if ok else message


def rollback(db, vid, author="him", now=None, *, session="him", rollback_of=()):
    """退回：把第 vid 版逐字複製成新的一版（不刪任何一版）。"""
    init(db)
    rows = version_rows(db, vid)
    if rows is None:
        return False, "沒有這一版。"
    snap = _before_change(db, now)
    with db:
        # 一次退回＝一列帳（DELETE＋逐列 INSERT 觸發的 N 列 shadow 都帶同一個 change_id）
        SC.begin(db, "persona", f"rollback:{vid}", session=session, actor=SC.actor_of(author),
                 before=[list(r) for r in _rows(db)], after=[list(r) for r in rows], snapshot_id=snap,
                 rollback_of=rollback_of, now=now)
        _replace(db, rows, author, f"rollback:{vid}", now)
        new = _snapshot(db, "rollback", str(author)[:40], f"退回第 {vid} 版", now)
        SC.end(db)
    return True, f"已退回第 {vid} 版（存成第 {new} 版），下一段新會話生效。"


def save_initial(db, out_dir=None, *, git_commit="", label="初版", now=None):
    """正式初版：檔案＋MANIFEST 放 runtime/persona-initial/<日期>/，資料庫留一份鎖住的 initial 版。
    只存一次：資料庫已經有鎖住的初版，換一天、換資料夾也不再存。"""
    init(db)
    if initial_saved(db):
        return False, "正式初版已經存過了，不再存第二份。"
    return _save_point(db, "initial", label, Path(out_dir) if out_dir else INITIAL_DIR / _day(now),
                       "正式初版", git_commit, now)


def save_formal_initial(db, preevo_dir, decision, out_dir=None, *, git_commit="", now=None):
    """正式初版的內容＝「演化前」那份檔案（不是現在被她改過的樣子），另外寫進 MANIFEST。
    先照演化前自己的 MANIFEST 驗 sha，對不上就不存；其他規則和 save_initial 一樣（只存一次、不覆蓋、讀回比對）。"""
    init(db)
    if initial_saved(db):
        return False, "正式初版已經存過了，不再存第二份。"
    source = Path(preevo_dir)
    try:
        before = json.loads((source / "MANIFEST.json").read_text(encoding="utf-8"))
        texts = {name: _read(source / "files" / name) for name in before["files"]}
    except (OSError, ValueError, KeyError) as exc:
        return False, f"演化前那份讀不到（{type(exc).__name__}），沒存。"
    if before.get("kind") != "preevo" or any(_sha(texts[n]) != sha for n, sha in before["files"].items()):
        return False, "演化前那份和它自己的 MANIFEST 對不上，沒存。"
    return _save_point(db, "initial", "初版", Path(out_dir) if out_dir else INITIAL_DIR / _day(now),
                       "正式初版（內容＝演化前快照）", git_commit, now, texts=texts,
                       extra={"from_preevo": str(source), "decision": dict(decision)})


def save_preevo(db, out_dir=None, *, git_commit="", now=None):
    """演化前快照：自寫開放前那一刻、還沒被她動過的完整人設。kind＝preevo、標籤「演化前」、鎖住，
    是退回點，不是正式初版，也不占初版的位置。還沒 seed 過就先 seed。存完讀回來比 sha，對不上就整份不算。"""
    seed(db, now=now)
    if evolution_saved(db):
        return False, "「演化前」已經存過了，不再存第二份。"
    ok, message = _save_point(db, "preevo", PREEVO_LABEL, Path(out_dir) if out_dir else PREEVO_DIR / _day(now),
                              "開放她自己改人設之前的退回點", git_commit, now)
    if ok:
        SC.snapshot(db, "preevo", now=now)  # 整個她的狀態也存一份：xl_selfrestore 退回到這一刻要從快照開始
    return ok, message


def _day(now=None):
    return time.strftime("%Y%m%d", time.localtime(now or time.time()))


def _read_back(out, vid, db):
    """讀回剛存的檔案和資料庫那一列，和 MANIFEST 比 sha；對不上就丟錯。"""
    manifest = json.loads((out / "MANIFEST.json").read_text(encoding="utf-8"))
    for name, sha in manifest["files"].items():
        if _sha(_read(out / "files" / name)) != sha:
            raise ValueError(f"{name} 讀回來不一樣")
    row = db.execute("SELECT sha FROM persona_versions WHERE id=?", (vid,)).fetchone()
    if row[0] != manifest["files"]["persona_self.md"] or _sha(render_sections(version_rows(db, vid))) != row[0]:
        raise ValueError("資料庫那一列和檔案不一樣")


def _save_point(db, kind, label, out, why, git_commit, now, *, texts=None, extra=None):
    if out.exists():
        return False, f"{out} 已經存在，不覆蓋。"
    rows = split_sections(texts["persona_self.md"]) if texts else None  # 沒給就存現在這一份
    if texts is None:
        texts = {"persona_self.md": working_text(db), "persona_principles.md": _read(PRINCIPLES)}
        if PERSONA.exists():
            texts["persona.md"] = _read(PERSONA)
    try:
        with db:  # 檔案、資料庫、讀回比對同進退：中間出錯，資料庫不留列、資料夾收掉
            vid = _snapshot(db, kind, "him", label, now, locked=1, rows=rows)
            (out / "files").mkdir(parents=True)
            for name, text in texts.items():
                with open(out / "files" / name, "w", encoding="utf-8", newline="") as handle:
                    handle.write(text)
            manifest = {"created": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now or time.time())),
                        "why": why, "kind": kind, "label": label, "git_commit": git_commit, "version_id": vid,
                        "files": {name: _sha(text) for name, text in texts.items()}, **(extra or {})}
            (out / "MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            _read_back(out, vid, db)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        shutil.rmtree(out, ignore_errors=True)
        return False, f"沒存成（{type(exc).__name__}），什麼都沒留下，可以再存一次。"
    return True, f"{label}存好了：{out}（第 {vid} 版，讀回比對一致）"


def tag_preevo(day, repo=ROOT):
    """本機 git tag（不 push）。已經有同名的就不動它。"""
    return _tag(f"persona-preevo-{day}", "persona before self-evolution", repo)


def _tag(name, message, repo):
    run = subprocess.run(["git", "-C", str(repo), "tag", "-a", name, "-m", message],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)
    return run.returncode == 0, name if run.returncode == 0 else f"{name} 沒打成：{(run.stderr or '').strip()[:120]}"


# ---------- 組 system ----------
def principles_text(path=None):
    return _named(path or PRINCIPLES).strip()


def card_text(path=None):
    path = Path(path or CARD)
    card = path.read_text(encoding="utf-8").strip() if path.exists() else ""
    if PICKS.is_dir():  # 他在第一次設定頁寫的那一行接在後面
        import her_name  # noqa: PLC0415 - 同 _named
        card = "\n\n".join(part for part in (card, her_name.own_note()) if part)
    return card


def generation_key(principles=None, card=None):
    """只看唯讀的部分（①原則＋他的資料卡）：這兩個變了才換新一代會話。"""
    principles = principles_text() if principles is None else principles
    card = card_text() if card is None else card
    return _sha(principles + "\x00" + card)[:16]


def begin_generation(db, now=None, sync=True):
    """新一代會話開始：把她改過、還沒併進來的版本併進來（只在這裡併，這一代中途不換、不破快取）。
退回（xl_selfrestore）用 sync=False，要和目標那一刻一模一樣。"""
    init(db)
    if sync:
        sync_file(db, now=now)
    latest = latest_version(db)
    if latest and latest != applied_version(db):
        with db:
            _set_meta(db, "applied", latest)
    return applied_version(db)


def applied_text(db):
    """這一代會話用的②區內容（applied 那一版）；還沒 seed 過就是 persona.md 原文。"""
    init(db)
    vid = applied_version(db)
    rows = version_rows(db, vid) if vid else None
    return render_sections(rows) if rows else _named(persona_file())


def live_text(db_path, *, latest=False, fallback=True):
    """現在這個她的人設。唯讀開資料庫，不建表、不生檔案。
    latest＝False：聊天這一代用的那一版（換代才換）；True：最新一版（閒時每次醒來都是新會話）。
    還沒 seed 過、資料庫打不開：persona.md 原文。seed 過就把 4 條原則放最前面，她怎麼改寫都還在。"""
    try:
        db = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            rows = _rows(db) if latest else None
            if not rows:
                row = db.execute("SELECT value FROM persona_meta WHERE name='applied'").fetchone()
                rows = version_rows(db, row[0]) if row else None
        finally:
            db.close()
    except (sqlite3.Error, ValueError, OSError):
        rows = None
    if not rows:
        return _named(persona_file()) if fallback else None
    return principles_text() + "\n\n" + render_sections(rows)


def current(*, latest=False):
    """
    沒有資料庫（worktree、沙盒）或她還沒開始改自己：persona.md 原文。"""
    return live_text(os.environ.get("XL_SHOT_DB") or ROOT / "runtime" / "phone" / "line.sqlite3", latest=latest)


def system_prefix(db=None, sender=None, *, self_text=None, principles=None, card=None):
    """固定前綴：①原則 → ②她自己的區 → 他的資料卡 → 段名說明。沒有日期、身分、版本號。"""
    principles = principles_text() if principles is None else principles
    self_text = (applied_text(db) if db is not None else _named(persona_file())) if self_text is None else self_text
    card = card_text() if card is None else card
    parts = [principles.strip(), self_text.strip(), card.strip(), SEGMENT_NOTE]
    return "\n\n".join(p for p in parts if p)


def main(argv=None):
    from her_name import HER  # noqa: PLC0415
    parser = argparse.ArgumentParser(description=f"{HER}的人設：演化前快照、本週改動、併入 persona.md 更新")
    parser.add_argument("action", choices=("preevo", "week", "sync"))
    parser.add_argument("--db", default=str(ROOT / "runtime" / "phone" / "line.sqlite3"))
    parser.add_argument("--no-tag", action="store_true", help="preevo 不打本機 git tag")
    args = parser.parse_args(argv)
    if not Path(args.db).is_file():
        print(f"找不到資料庫：{args.db}")
        return 1
    db = sqlite3.connect(args.db, timeout=15)
    try:
        if args.action == "week":
            print(json.dumps(week_delta(db), ensure_ascii=False, indent=1))
            return 0
        if args.action == "sync":
            print("換了：" + ("、".join(t or "開頭" for t in sync_file(db)) or "沒有"))
            return 0
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30,
                              check=False).stdout.strip()
        ok, msg = save_preevo(db, git_commit=head)
        print(msg)
        if ok and not args.no_tag:
            print("本機 tag：" + tag_preevo(_day())[1])
        return 0 if ok else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())

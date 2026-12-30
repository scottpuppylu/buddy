"""閒時會話：沒有人跟她說話的時候，她自己醒來、自己決定做什麼。

取代舊的 what_now（xl_lifeself）、心跳寫手（line_heartbeat.write）和 after_read：
程式只做三件事——排醒來的時間、把事實交給她（不給選項清單、不給規則）、事後從紀錄歸類這次醒來留下了什麼。
她怎麼做、做不做、說什麼，都在閒時會話（DSH idle profile，xl-host 的 /wake）裡她自己決定；
她要傳訊息給他、桌寵冒泡泡、去滑 IG，是呼叫工具（mylog MCP），工具把「動作」排進 xl_idle_acts，
bridge 這邊照安全底線送出（遊戲中不打斷、standby 開著時不送、花費上限；同一個動作最多送一次，傳幾則她自己決定）。

這支只用標準庫＋同資料夾的模組；DB 一律是呼叫端給的連線（測試用假 DB）。不印她或他的內容。

抄誰：
- 醒來事實（只給事實、超過預算改成只帶標題）：Letta（MIT）core memory 的「標題＋查得到全文」、
  Generative Agents（Park et al. 2023，Apache-2.0 reference impl）的 observation stream；
- 不規則醒來、避開睡覺和遊戲：同 repo line_heartbeat.Heartbeat.tick（uniform 間隔）＋xl_life.resting（睡覺，她自己說的）＋line_gpu_flag；
- wake_id 去重、同一個動作只送一次：Celery／Sidekiq 的 idempotency key 做法（主鍵 INSERT OR IGNORE；送之前先佔住那一列）。
"""
from __future__ import annotations

import datetime
import json
import logging
import random
import re
import sqlite3
import time
import urllib.parse
from pathlib import Path

import her_name

LOG = logging.getLogger("xl_idle")

SESSION = "obi-xl-idle"        # 閒時會話（idle profile 的 session_prefix 是 obi-）
PROFILE = "idle"
PURPOSE = "ownlife_idle"       # 花費記進「她自己的生活」那本每日帳（line_spend.DAY_BOOKS["ownlife"]）
BOOK = "ownlife"
FACT_BUDGET = 2000             # 醒來事實合計約 1200 字，加上他和她剛聊的原話 TALK_BUDGET 字
TALK_BUDGET = 800              # 設定頁 ob_wake_talk_chars 的預設；調大調小時 FACT_BUDGET 跟著加減
CHAT_BUDGET = 600              # 聊天開頭「她自己的事」約 600 字
GAP_MIN = (20.0, 70.0)         # 兩次醒來之間（分鐘，均勻亂數；不規則）
STALL_HOURS = 6.0              # 不在睡覺、不在遊戲，卻 6 小時沒醒來 → 告警（無聲停擺）
WAIT_CAP_MIN = 15.0            # 「等我看完」：她自己估的時間，和 15 分鐘取先到的
FAIL_OPEN_MAX = 3              # 花費帳讀不到、放行的次數：一天超過 3 次就今天不再醒來
DIARY_DAILY_HOUR = 22          # 一天一次整理日記：22 點以後第一次醒來
CAP_NOTE = "今天的額度用完了"

OUTCOMES = ("did", "view", "nothing", "error")   # 做了一件事／形成一個看法／什麼都沒留下／大腦出錯
OUTCOME_LABELS = {"did": "做了一件事", "view": "形成一個看法", "nothing": "什麼都沒留下", "error": "出錯"}
# 出錯的醒來：前三種是她的選擇，這種不是（抄 dsh-fish lib/proactive.js 分開記結局，MIT）。給她看的統計和清單都不算它
NOT_ERROR = "COALESCE(outcome, '')<>'error'"
ACT_KINDS = ("say", "card", "pet", "social", "alias", "post")  # 工具排進來、bridge 去做的動作（alias＝她決定名字對應）
SENT_KINDS = ("say", "card", "pet")     # 她主動「說出口」的（sent_counts 數這些）
MEMORY_TOOL = re.compile(r"my_log|mind_note|look_note|read_later|recall|memory|plan_next", re.I)
URL_RE = re.compile(r"https?://[^\s<>\"'）)】」]+")
FAMILY = (  # 工具名 → 重複統計用的「她在做什麼」家族（只拿來數，不評分）
    ("social", re.compile(r"social|scroll|feed_look|ig|threads", re.I)),
    ("read", re.compile(r"fetch|webread|web_search|read_page|read_note", re.I)),
    ("say", re.compile(r"say_to_him|send_card", re.I)),
    ("pet", re.compile(r"pet_bubble", re.I)),
    ("diary", re.compile(r"diary|look_back", re.I)),
    ("note", re.compile(r"mind_note|read_later|now_doing|look_note", re.I)),
    ("code", re.compile(r"pwsh|shell|fs_|write_file|edit", re.I)),
    ("github", re.compile(r"git_|gh_|github", re.I)),
)
FAMILY_LABELS = {"social": "滑 IG／Threads", "read": "看文章", "say": "找他說話", "pet": "在桌寵冒泡泡",
                 "diary": "寫日記", "note": "記心事", "code": "在資料夾寫東西", "github": "看程式紀錄", "rest": "休息"}


# ---------- 表 ----------
def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS xl_doing (domain TEXT PRIMARY KEY, text TEXT NOT NULL, since REAL NOT NULL,
            source_ref TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT 'idle', actor TEXT NOT NULL DEFAULT 'her');
        CREATE TABLE IF NOT EXISTS xl_doing_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
            domain TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, session TEXT NOT NULL, actor TEXT NOT NULL,
            source_ref TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS xl_waits (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, what TEXT NOT NULL,
            minutes REAL NOT NULL, due_at REAL NOT NULL, done_at REAL);
        -- 每次醒來一列。不叫 xl_mind_runs：那個名字是 xl_mind 對話後萃取的計數表（owner, day），線上已存在
        CREATE TABLE IF NOT EXISTS xl_wake_runs (wake_id TEXT PRIMARY KEY, at REAL NOT NULL, finished REAL,
            outcome TEXT, families TEXT NOT NULL DEFAULT '[]', tools INTEGER NOT NULL DEFAULT 0,
            usd REAL NOT NULL DEFAULT 0, model TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'wake');
        CREATE TABLE IF NOT EXISTS xl_idle_acts (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
            wake_id TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT 'idle', kind TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'queued', done_at REAL,
            result TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS xl_invites (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
            direction TEXT NOT NULL, channel TEXT NOT NULL, accepted INTEGER, answered_at REAL, gap_s REAL,
            his_doing TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS xl_block_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
            rule TEXT NOT NULL, kind TEXT NOT NULL, mode TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS xl_idle_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS xl_shared_links (url TEXT PRIMARY KEY, at REAL NOT NULL, read_at REAL);
        CREATE TABLE IF NOT EXISTS xl_interest_stage (topic TEXT PRIMARY KEY, stage TEXT NOT NULL, at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS xl_idle_acts_state ON xl_idle_acts (state, kind);
        CREATE INDEX IF NOT EXISTS xl_wake_runs_at ON xl_wake_runs (at);
    """)
    import xl_links  # noqa: PLC0415 - 「他傳的連結」原本和「想通的連結」撞了同一個表名，搬到自己的表
    xl_links.move_old_table(db)


def _now(now=None):
    if now is None:
        return time.time()
    return now.timestamp() if isinstance(now, datetime.datetime) else float(now)


def _dt(stamp):
    return datetime.datetime.fromtimestamp(float(stamp))


def state_get(db, key, default=""):
    init(db)
    row = db.execute("SELECT value FROM xl_idle_state WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def state_set(db, key, value):
    init(db)
    with db:
        db.execute("INSERT OR REPLACE INTO xl_idle_state VALUES (?, ?)", (key, str(value)))


def _num(text, default=0.0):
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def _ago(seconds):
    import xl_shared  # noqa: PLC0415
    return xl_shared.ago(seconds)


def _said_at(at, now):
    """事實裡的時間（人的說法）；要準的地方（她定下次醒來時的回覆）才用 _clock。"""
    import xl_shared  # noqa: PLC0415
    return xl_shared.when(at, _now(now))


def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


# ---------- 擋下紀錄 ----------
def log_block(db, rule, kind, mode="block", topic="", now=None):
    """每個硬擋被觸發都記一列（她醒來時也看得到「被擋下的事」的主題）。"""
    try:
        init(db)
        with db:
            db.execute("INSERT INTO xl_block_log (at, rule, kind, mode, topic) VALUES (?, ?, ?, ?, ?)",
                       (_now(now), str(rule)[:40], str(kind)[:20], str(mode)[:20], _clip(topic, 80)))
    except sqlite3.Error as exc:
        LOG.warning("block log failed (%s)", type(exc).__name__)


# 只寫主題：不留原句、不寫規則名、不寫內部細節。她下一輪、下次醒來、翻 my_log 都看得到。
UNSENT = {
    "backstage": "有一段沒送出去：那是後台工具的參數清單，不是話",
    "secret": "有一段沒送出去：那段長得像金鑰或密碼，送出前被遮掉了",
}


UNSURE = {  # 送到一半程式斷掉的那一則（settle_unsure）
    "say": "有一則不確定有沒有傳到他那邊：傳到一半程式斷掉了",
    "card": "有一張明信片不確定有沒有寄到他那邊：寄到一半程式斷掉了",
    "pet": "有一個泡泡不確定有沒有冒出來：冒到一半程式斷掉了",
    "post": "有一篇日常不確定有沒有貼出去：貼到一半程式斷掉了",
}


def note_unsent(db, what, now=None):
    """記不進去不影響送出。"""
    if db is None:
        return
    try:
        log_block(db, "UNSENT", "say", "block", UNSENT[what], now)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("unsent note skipped (%s)", type(exc).__name__)


def blocks(db, since=0.0, limit=3):
    init(db)
    return [dict(zip(("at", "rule", "kind", "mode", "topic"), r)) for r in db.execute(
        "SELECT at, rule, kind, mode, topic FROM xl_block_log WHERE at>=? AND rule<>'HOLD_EXPIRED' ORDER BY at DESC, id DESC LIMIT ?",
        (since, limit))]


# ---------- 「現在在做什麼」（只有一個讀取函式） ----------
def set_doing(db, text, *, session="idle", actor="her", source_ref="", now=None, domain="self", why=""):
    """閒時會話寫狀態列（同一個 domain 只有 1 列）；聊天會話追加 doing_update 事件。兩種都進改變帳（system=doing）。"""
    import xl_selfchange  # noqa: PLC0415
    init(db)
    text = _clip(text, 200)
    if not text:
        return None
    at = _now(now)
    before = db.execute("SELECT text FROM xl_doing_events WHERE domain=? ORDER BY at DESC, id DESC LIMIT 1", (domain,)).fetchone()
    with db:
        cid = xl_selfchange.begin(db, "doing", domain, session=session if session in xl_selfchange.SESSIONS else "chat",
                                  actor=actor, before=before[0] if before else None, after=text, now=at,
                                  reason_her=_clip(why, 160) if actor == "her" else "", trigger_refs=[source_ref] if source_ref else ())
        try:
            if session == "idle":
                db.execute("INSERT OR REPLACE INTO xl_doing (domain, text, since, source_ref, session, actor) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (domain, text, at, source_ref, session, actor))
            db.execute("INSERT INTO xl_doing_events (at, domain, kind, text, session, actor, source_ref) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)", (at, domain, "doing" if session == "idle" else "doing_update",
                                                        text, session, actor, source_ref))
        finally:
            xl_selfchange.end(db)
    return cid


NO_THING = {"text": "", "since": 0.0, "source_ref": "", "live": False, "of": "", "end": ""}
STOPPED = "現在沒在做"
AFTER = {"later": "後來先放著", "dropped": "後來放下了", "done": "後來做完了"}
TURN_MAX = 2400.0              # 一次醒來最久 30 分鐘（xl_host.WAKE_TIMEOUT）；開著超過這麼久的是中途斷掉的


def last_thing(db, now=None, domain="self"):
    """我最近一次真的做了什麼：{text, since, source_ref, live, of, end}。
    三種紀錄哪個新用哪個：她寫的「現在在做什麼」（said）、她標正在做或做完的心事（mind）、之後那次醒來用了哪一類工具（wake，程式記的）。
    live＝還在做：那次醒來或那一輪還沒結束，那件也沒被放下、改天、做完。end＝停下來的說法。沒有就是空的。"""
    try:
        init(db)
        found = [{"text": str(t), "since": float(at), "source_ref": str(ref or ""), "of": "said"} for t, at, ref in [*db.execute(
            "SELECT text, since, source_ref FROM xl_doing WHERE domain=?", (domain,)), *db.execute(
            "SELECT text, at, source_ref FROM xl_doing_events WHERE domain=? AND kind='doing_update' ORDER BY at DESC, id DESC LIMIT 1", (domain,))]]
        moved = _last_move(db)
        best = max([*found, *([moved] if moved else [])], key=lambda x: x["since"], default=None)
        woke = _last_family(db, best["since"] if best else 0.0)
        best = woke or best
        best = _last_scroll(db, best["since"] if best else 0.0) or best
        if best is None:
            return dict(NO_THING)
        end = "做完的" if best.get("state") == "done" else _put_away(db, best["source_ref"], best["since"]) if best["of"] == "said" else ""
        live = not end and best["of"] != "wake" and _still_on(db, best["since"], _now(now))
        return {**{k: best[k] for k in ("text", "since", "source_ref", "of")}, "live": live, "end": "" if live else end or STOPPED}
    except sqlite3.Error:
        return dict(NO_THING)


def _last_move(db):
    """她自己最近一次標正在做或做完的那件（連標兩次一樣的，算最近那次）：那件的名字＋她寫的那句。"""
    import xl_mind  # noqa: PLC0415
    if not xl_mind._table_exists(db):  # noqa: SLF001
        return None
    marks = ",".join("?" * len(xl_mind.HERS))
    row = db.execute(f"SELECT id, at, what, why, state FROM xl_mind WHERE state IN ('doing', 'done') AND domain<>'mood' AND src IN ({marks}) "
                     "ORDER BY at DESC, id DESC LIMIT 1", xl_mind.HERS).fetchone()
    if row is None:
        return None
    first = xl_mind.chain(db, row[0])[0]
    said = f"：{_clip(row[3], 60)}" if row[3] and row[3] != first["why"] else ""  # 沒寫新的一句時，why 是當初為什麼想做
    return {"text": _clip(row[2], 40) + said, "since": float(row[1]), "source_ref": f"mind:{first['id']}", "of": "mind", "state": row[4]}


def _last_family(db, since):
    """since 之後才開始、有做事的最近一次醒來用了哪幾類。只記心事、休息的不算（心事看 _last_move）。"""
    for at, fams, kind in db.execute(f"SELECT at, families, kind FROM xl_wake_runs WHERE at>? AND finished IS NOT NULL AND {NOT_ERROR} "
                                     "ORDER BY at DESC", (since,)):
        names = [FAMILY_LABELS.get(f, f) for f in dict.fromkeys([*json.loads(fams or "[]"), *(["diary"] if kind == "diary" else [])])
                 if f not in ("note", "rest")]
        if names:
            return {"text": "、".join(names), "since": float(at), "source_ref": "", "of": "wake"}
    return None


def _last_scroll(db, since):
    """since 之後才開始、真的看到貼文的最近一次滑（固定時段滑的那幾次不是醒來，xl_wake_runs 裡沒有）。"""
    import social_feed  # noqa: PLC0415
    try:
        row = db.execute(f"SELECT MAX(at) FROM social_feed_runs WHERE at>? AND ig+threads>0 AND {social_feed.SCROLLED}", (since,)).fetchone()
    except sqlite3.OperationalError:  # 還沒有這張表
        return None
    return {"text": FAMILY_LABELS["social"], "since": float(row[0]), "source_ref": "", "of": "wake"} if row and row[0] else None


def _still_on(db, since, now):
    """那時候的那次醒來、或回他的那一輪，到現在還沒結束嗎。兩邊都沒有紀錄就不說它停了。"""
    import xl_petstate  # noqa: PLC0415
    run = db.execute("SELECT at, finished FROM xl_wake_runs WHERE at<=? ORDER BY at DESC LIMIT 1", (since,)).fetchone()
    if run and run[1] is None and now - float(run[0]) < TURN_MAX:
        return True
    try:
        turn = db.execute("SELECT 1 FROM xl_petstate WHERE state<>'waking'").fetchone()
    except sqlite3.OperationalError:  # 還沒有這張表
        turn = None
    state, began = xl_petstate.read(db, now)  # at＝這一輪開始的時間；上一輪寫的那句不算
    return state in xl_petstate.BUSY and began <= since or not run and not turn


def _put_away(db, ref, since):
    """連著的那件（ref＝mind:編號）在寫這句的時候或之後，狀態改成不是正在做了：回怎麼說；沒有回空字串。之前就放下、又寫說在做的，照她最新寫的。"""
    if not re.fullmatch(r"mind:\d+", ref):
        return ""
    import xl_mind  # noqa: PLC0415
    rows = xl_mind.chain(db, int(ref[5:]))
    return AFTER.get(rows[-1]["state"], STOPPED) if rows and rows[-1]["state"] != "doing" and rows[-1]["at"] >= since else ""


def current_doing(db, domain="self", now=None):
    """{text, since, source_ref}：此刻真的還在做的（last_thing 的 live）；停下來了、沒在做什麼就是空的。"""
    got = last_thing(db, now, domain)
    return {k: got[k] if got["live"] else NO_THING[k] for k in ("text", "since", "source_ref")}


def doing_line(db, now=None, limit=120, public=False):
    """給人看的那一行，每個地方都是這一句：「在滑 IG（下午 3 點開始）」「在滑 IG（下午 3 點，現在沒在做）」。只有事實；太長就截前面那段。
    public＝別人也看得到的地方（Discord 狀態列）：心事的名字不外流，只寫「自己的一件事」；她用 now_doing 自己寫的照放。"""
    got, stamp = last_thing(db, now), _now(now)
    if not got["text"]:
        return ""
    tail = "開始" if got["live"] else got["end"] if got["end"] == "做完的" else f"，{got['end']}"
    tail = f"（{_said_at(got['since'], stamp)}{tail}）"
    text = "自己的一件事" if public and got["of"] == "mind" else got["text"]
    return _clip(text, max(10, limit - len(tail))) + tail


def last_doing(db, source_ref):
    """連著某一件事的最近一句「我在做…」→ (at, text)；沒有回 None。"""
    try:
        init(db)
        return db.execute("SELECT at, text FROM xl_doing_events WHERE source_ref=? ORDER BY at DESC, id DESC LIMIT 1",
                          (source_ref,)).fetchone()
    except sqlite3.Error:
        return None


def doing_times(db, start, end, limit=8):
    """[(at, id)]：這段時間她換過的在做的事（新到舊）。日記記來源用；doing 表只有這個檔讀。"""
    try:
        init(db)
        return db.execute("SELECT at, id FROM xl_doing_events WHERE at>=? AND at<? ORDER BY at DESC LIMIT ?",
                          (start, end, limit)).fetchall()
    except sqlite3.Error:
        return []


def presence_text(db, limit=120, now=None):
    """Discord 狀態列／桌寵用：和聊天同一句（doing_line）；Discord 狀態列有長度限制。"""
    return doing_line(db, now, limit)


# ---------- 桌寵看到的事（泡泡由閒時會話決定，桌寵只回報事實） ----------
PET_EVENT_TTL = 900.0           # 桌寵回報的事實（他剛回到電腦前、剛忙完一段）多久內還算「剛剛」


def note_pet_event(db, what, now=None):
    """桌寵看到的事實記一筆（不叫模型、不冒泡泡）；下一次醒來放進事實，要不要冒泡泡她自己決定。"""
    state_set(db, "pet_event", json.dumps({"at": _now(now), "what": _clip(what, 120)}, ensure_ascii=False))


def pet_event(db, now=None, ttl=PET_EVENT_TTL):
    """{at, what} 或 None（太舊、沒有）。"""
    try:
        got = json.loads(state_get(db, "pet_event") or "{}")
    except ValueError:
        return None
    if not got.get("what") or _now(now) - float(got.get("at") or 0) > ttl:
        return None
    return got


# ---------- 「等我看完」 ----------
def add_wait(db, what, minutes, now=None, *, cap_min=None):
    """她跟他說「等我看完」時自己估的分鐘數；到期＝估的時間和上限（設定頁「叫他等最多幾分鐘」，
    line_mood.wait_cap_min，預設 15）取先到的。cap_min 沒給就用 WAIT_CAP_MIN。"""
    init(db)
    try:
        cap = max(1.0, float(cap_min)) if cap_min is not None else WAIT_CAP_MIN
    except (TypeError, ValueError):
        cap = WAIT_CAP_MIN
    try:
        minutes = max(1.0, float(minutes))
    except (TypeError, ValueError):
        minutes = cap
    at = _now(now)
    with db:
        cur = db.execute("INSERT INTO xl_waits (at, what, minutes, due_at) VALUES (?, ?, ?, ?)",
                         (at, _clip(what, 120), minutes, at + min(minutes, cap) * 60))
    return int(cur.lastrowid)


def due_waits(db, now=None):
    """到期、還沒收的等待：[{id, what, waited_min}]。他後來又傳訊息就不算在等（交給呼叫端 close_waits）。"""
    init(db)
    stamp = _now(now)
    return [{"id": r[0], "what": r[1], "waited_min": int((stamp - r[2]) // 60)} for r in db.execute(
        "SELECT id, what, at FROM xl_waits WHERE done_at IS NULL AND due_at<=? ORDER BY at", (stamp,))]


HOLD = "until_back"  # 他說「等我回來再說」時她自己記的時間


def hold_until_back(db, on=True, now=None):
    """她自己記「等他回來再說，先不主動找他」；on=False＝她提早收掉。"""
    state_set(db, HOLD, _now(now) if on else "")


def holding(db, owner):
    """還在等他回來就回她記下的時間，沒有回 0。記下之後他從任何入口傳來一則（jobs 的收到時間）就算回來了，順手清掉。
    記的當下那一則是更早收到的，不算。只是給她看的事實，不擋她開口，也不管提醒和通知。"""
    since = _num(state_get(db, HOLD))
    if not since:
        return 0.0
    try:
        back = db.execute("SELECT 1 FROM jobs WHERE sender=? AND received_at>? LIMIT 1", (owner, since)).fetchone()
    except sqlite3.Error:  # 沒有 jobs 表＝沒收過訊息
        back = None
    if back:
        hold_until_back(db, False)
        return 0.0
    return since


def close_waits(db, now=None, ids=None):
    init(db)
    with db:
        if ids:
            db.executemany("UPDATE xl_waits SET done_at=? WHERE id=?", [(_now(now), int(i)) for i in ids])
        else:
            db.execute("UPDATE xl_waits SET done_at=? WHERE done_at IS NULL", (_now(now),))


# ---------- 醒來排程 ----------
def gaming():
    """他在玩遊戲（讓出旗標或偵測到遊戲）：安全底線④不打斷。"""
    try:
        import line_gpu_flag  # noqa: PLC0415
        return bool(line_gpu_flag.gaming())
    except Exception:  # noqa: BLE001 - 判斷不了就當沒在玩（不讓她一直睡）
        return False


def asleep(db, owner, now):
    """她自己說了去睡、還沒到起來的時間（plan_next 的 sleep）。"""
    try:
        import xl_life  # noqa: PLC0415
        return xl_life.resting(db, owner, _now(now)) is not None
    except Exception:  # noqa: BLE001 - 讀不到就當醒著
        LOG.warning("sleep unreadable", exc_info=True)
        return False


def next_gap(rng=None):
    rng = rng or random
    return rng.uniform(*GAP_MIN) * 60.0


# ---------- 下次什麼時候醒：她自己定 ----------
# 概念抄 dsh-world（MIT）packages/core/src/life 的 plan_next：只有一個鬧鐘、重設就覆蓋、附一句話給那時的自己、收尾只問一次。
# 排在同一張 life_sched（status='planned'，不會被當成答應他的事）。只夾時間，不擋、不改她寫的話。
PLAN_MIN_S = 600.0             # 最近 10 分鐘後：只防空轉燒錢（一直定 1 分鐘後＝一天 1440 次）；10 分鐘一次最多一天 144 次
ASK_HEAD = "（你剛才那段時間快結束了"


def plan_bounds(db, owner, now=None):
    """(最早, 最晚)：下次醒來可以排的範圍。最晚＝明天 22 點：只防一次定到好幾天後就再也不醒。"""
    import xl_life  # noqa: PLC0415
    stamp = _now(now)
    day = datetime.datetime.combine(xl_life.day_of(stamp), datetime.time())
    return stamp + PLAN_MIN_S, (day + datetime.timedelta(days=1, hours=DIARY_DAILY_HOUR)).timestamp()


def parse_when(text, now=None):
    """看不懂回 None。只有幾點幾分：剛過的算現在，早就過的算明天。"""
    base = _dt(_now(now))
    text = str(text or "").strip().replace("：", ":").replace("/", "-").replace("T", " ")
    for form, year in (("%Y-%m-%d %H:%M", ""), ("%Y-%m-%d %H:%M:%S", ""), ("%Y-%m-%d %H:%M", f"{base:%Y}-"),
                       ("%Y-%m-%d %H:%M", f"{base:%Y-%m-%d} ")):
        try:
            got = datetime.datetime.strptime(year + text, form)
        except ValueError:
            continue
        if year.endswith(" ") and (base - got).total_seconds() >= 1800:
            got += datetime.timedelta(days=1)
        elif year.endswith("-") and (base - got).days >= 180:  # 年底說 1/1
            got = got.replace(year=base.year + 1)
        return got.timestamp()
    try:
        return datetime.datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def next_plan(db, owner):
    """她現在留著的那一個：{id, due, note, timed, sleep, at}；沒有回 None。timed＝有定時間（不然只是留了一句話）；
    sleep＝那段時間她去睡。"""
    import xl_reach  # noqa: PLC0415
    xl_reach.init(db)
    row = db.execute("SELECT id, due, text, source, created_at FROM life_sched WHERE sender=? AND status='planned' "
                     "ORDER BY id DESC LIMIT 1", (owner,)).fetchone()
    return None if row is None else {"id": row[0], "due": float(row[1]), "note": str(row[2] or ""),
                                     "timed": row[3] in ("plan_next", "plan_sleep"), "sleep": row[3] == "plan_sleep",
                                     "at": float(row[4])}


def set_plan(db, owner, due=None, note="", now=None, *, sleep=False):
    """記下她定的下次醒來 →（實際的 plan, 調整規則名或空字串）。舊的那個換掉；分兩次講（先定時間、再留話）的合成一個。"""
    init(db)
    stamp, note, rule, old = _now(now), " ".join(str(note or "").split()), "", next_plan(db, owner)
    if old and due is None and old["timed"] and old["due"] > stamp:
        due, sleep = old["due"], sleep or old["sleep"]
    elif due is not None:
        first, last = plan_bounds(db, owner, stamp)
        rule = "WAKE_PLAN_MIN" if due < first - 1 else "WAKE_PLAN_MAX" if due > last + 1 else ""
        if rule:
            due = min(max(due, first), last)
            import guard_events  # noqa: PLC0415
            guard_events.note(rule, "plan_next", "log", "xl_idle.set_plan")
    if old and not note:
        started = db.execute("SELECT MAX(at) FROM xl_wake_runs WHERE finished IS NULL").fetchone()[0]
        note = old["note"] if started and old["at"] >= float(started) else ""
    with db:
        db.execute("UPDATE life_sched SET status='replaced', done_at=? WHERE sender=? AND status='planned'", (stamp, owner))
        db.execute("INSERT INTO life_sched (sender, kind, due, text, status, source, created_at) VALUES (?, 'wake', ?, ?, 'planned', ?, ?)",
                   (owner, stamp if due is None else due, note[:600], "plan_note" if due is None else "plan_sleep" if sleep else "plan_next", stamp))
    awake = db.execute("SELECT 1 FROM xl_wake_runs WHERE finished IS NULL LIMIT 1").fetchone()
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "life_sched", owner=owner, session="wake" if awake else "chat")
    return next_plan(db, owner), rule


def use_plan(db, plan, now=None):
    """醒來看過、時間也到了（或只是留話）的那一個收掉；她醒著時重新定的不動。"""
    stamp = _now(now)
    if plan and (not plan["timed"] or plan["due"] <= stamp):
        with db:
            db.execute("UPDATE life_sched SET status='done', done_at=? WHERE id=? AND status='planned'", (stamp, plan["id"]))


def _which_time(db, at, now):
    """哪一次的我寫的：第幾次醒來；不是醒來的時候寫的就是跟他聊天那時。"""
    row = db.execute(f"SELECT at FROM xl_wake_runs WHERE at<=? AND at>=? AND (finished IS NULL OR finished>=?) AND {NOT_ERROR} "
                     "ORDER BY at DESC LIMIT 1", (at + 1, at - 6 * 3600, at - 1)).fetchone()
    if row is None:
        return f"我{_said_at(at, now)}跟他聊天的時候"
    start = _dt(row[0]).replace(hour=0, minute=0, second=0, microsecond=0)
    nth = db.execute(f"SELECT COUNT(*) FROM xl_wake_runs WHERE at>=? AND at<=? AND {NOT_ERROR}", (start.timestamp(), row[0])).fetchone()[0]
    return f"我{_said_at(at, now)}那次醒來（{'今天' if start.date() == _dt(_now(now)).date() else '那天'}第 {nth} 次）"


def _clock(at, now):
    days = (_dt(_now(now)).date() - _dt(at).date()).days
    return {0: "", 1: "昨天 ", -1: "明天 "}.get(days, f"{_dt(at):%m/%d} ") + f"{_dt(at):%H:%M}"


def plan_line(db, owner, now=None, full=False):
    """「我上次留給自己的話」：哪一次的我、什麼時候留的、本來定幾點、晚了多久。
    那句話只說有留、去哪裡看（full＝她自己來查，整句給）。以前整句放在眼前，她就照著「沒回就繼續待著」做，
    再留一句一樣的給下一次。"""
    plan, stamp = next_plan(db, owner), _now(now)
    if not plan:
        return ""
    line = _which_time(db, plan["at"], stamp)
    if plan["timed"]:
        late = stamp - plan["due"]
        line += (f"去睡，說好{_said_at(plan['due'], stamp)}起來" if plan["sleep"] else f"定了{_said_at(plan['due'], stamp)}再醒") + (
            "（還沒到，是別的事先叫醒我）" if late < -60 else "（現在晚了一點）" if 600 <= late < 3600
            else f"（現在晚了 {int(late // 3600)} 個多小時）" if late >= 3600 else "")
    if plan["note"] and plan["timed"] and plan["due"] - stamp > 60:
        return line + (f"，留給那時的話：「{plan['note']}」" if full else "；留給那時的話到時候再看（想先看：my_log 的 kind=life）")
    if plan["note"] and not full:
        return line + ("，" if plan["timed"] else "") + "留了一句話給現在（想看：my_log 的 kind=life）"
    return line + (("，" if plan["timed"] else "") + f"留給現在的話：「{plan['note']}」" if plan["note"] else "")


def ask_facts(did, fallback, now=None):
    """收尾時還沒定下次就問這一次（wake_prompt 認得開頭，不加別的話）。不定也可以，照實說會在幾點自己醒。"""
    did = _clip(did, 400)
    return (f"{ASK_HEAD}，還沒留接下來的時間。）\n" + (f"你剛才寫的：「{did}」\n" if did else "") +
            "\n想過一會兒回來看看，或接著做什麼，就用 plan_next 定個時間、留句話給那時的自己；要去睡就帶 sleep。"
            f"沒有的話不用管，大約{_said_at(fallback, now)}會自己醒。他傳訊息來會馬上叫到我，不用特地回來看他回了沒。")


def ask_me_facts(lines):
    """收完日記單獨問的那一次（her_now.ask：現在放著的幾句，最後一行是問的話）。"""
    had = "".join(["【現在的我】我之前寫的\n", *(f"- {x}\n" for x in lines[:-1]), "\n"]) if lines[1:] else ""
    return f"{ASK_HEAD}，另外有一件只問這一次。）\n\n{had}{lines[-1]}。"


def wake_id_for(stamp):
    """同一分鐘只會有一次醒來（重啟、兩個排程撞在一起都不會醒兩次）。"""
    return "w" + _dt(stamp).strftime("%Y%m%d%H%M")


def claim_wake(db, wake_id, now=None, kind="wake"):
    """去重：這個 wake_id 第一次出現才回 True（INSERT OR IGNORE）。"""
    init(db)
    with db:
        cur = db.execute("INSERT OR IGNORE INTO xl_wake_runs (wake_id, at, kind) VALUES (?, ?, ?)",
                         (wake_id, _now(now), kind))
    return cur.rowcount == 1


def last_wake(db):
    """上一次真的醒來（出錯的不算）。"""
    init(db)
    row = db.execute(f"SELECT MAX(at) FROM xl_wake_runs WHERE {NOT_ERROR}").fetchone()
    return float(row[0]) if row and row[0] else 0.0


def fail_wake(db, wake_id="", *, error="", usd=0.0, model="", now=None):
    """這次醒來出錯：沒給 wake_id 就收掉還沒寫完的那幾列（同時只有一輪在跑，留著的就是中途斷掉的）。
    只讀一次的事實（表情、碰了我）這次等於沒看到，下次醒來再帶一次（once_lines）。"""
    init(db)
    where, args = ("wake_id=?", (wake_id,)) if wake_id else ("finished IS NULL", ())
    with db:
        db.execute(f"UPDATE xl_wake_runs SET finished=?, outcome='error', error=?, usd=?, model=? WHERE {where}",
                   (_now(now), str(error)[:120] or "failed", float(usd), str(model)[:60], *args))
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "xl_wake_runs", session="wake")
    state_set(db, "once_again", "1")


def once_lines(db, lines):
    """讀過就標成說過的事實：上次醒來出錯就把那次的補回來，再接這次新的。[(段名, 行)]"""
    old = []
    if state_get(db, "once_again"):
        try:
            old = [(str(t), str(x)) for t, x in json.loads(state_get(db, "once_lines") or "[]")]
        except (TypeError, ValueError):
            old = []
        state_set(db, "once_again", "")
    out = old + [(t, x) for t, x in lines if (t, x) not in old]
    state_set(db, "once_lines", json.dumps(out, ensure_ascii=False))
    return out


def leave_fact(db, key, text):
    """程式要讓她知道的一件事：放在醒來的事實裡，她真的醒來看過才拿掉；不替她記成心事、不替她說。"""
    left = left_facts(db)
    state_set(db, "left_facts", json.dumps({**left, key: str(text)}, ensure_ascii=False))


def left_facts(db):
    try:
        return dict(json.loads(state_get(db, "left_facts") or "{}"))
    except (TypeError, ValueError):
        return {}


def facts_told(db, told):
    """told＝這次醒來帶過去的那幾件；中途換成新內容的留著。"""
    state_set(db, "left_facts", json.dumps({k: v for k, v in left_facts(db).items() if told.get(k) != v}, ensure_ascii=False))


def note_open_time(db, now, quiet):
    """無聲停擺偵測：只累計「不在睡覺、不在遊戲」的時間；醒來就歸零。回 (累計秒數, 要不要告警)。"""
    stamp = _now(now)
    last_tick = _num(state_get(db, "tick_at"), stamp)
    open_s = _num(state_get(db, "open_s"), 0.0)
    if not quiet:
        open_s += max(0.0, min(stamp - last_tick, 3600.0))  # 排程停很久（關機）不算她停擺
    state_set(db, "tick_at", stamp)
    state_set(db, "open_s", open_s)
    alarm = open_s >= STALL_HOURS * 3600
    if alarm and _num(state_get(db, "stall_alarm_at")) < last_wake(db):
        state_set(db, "stall_alarm_at", stamp)
        LOG.error("xl_idle stalled: no wake for %.1f h outside sleep/game", open_s / 3600)
    return open_s, alarm


def woke(db, now=None):
    state_set(db, "open_s", 0.0)


# ---------- 花費 ----------
def model_known(db, model):
    """閒時模型一定要在 model_map（或認得出帳戶），不然花費閘門算不到它 → 不醒。"""
    try:
        import line_spend  # noqa: PLC0415
        return line_spend.account(model, line_spend.model_map(db)) in line_spend.ACCOUNTS
    except Exception:  # noqa: BLE001
        return False


def fail_open(db, now=None):
    """記一次「帳讀不到、放行」，回今天第幾次。"""
    day = _dt(_now(now)).strftime("%Y-%m-%d")
    key = f"fail_open:{day}"
    count = int(_num(state_get(db, key), 0)) + 1
    state_set(db, key, count)
    return count


def spend_check(db, target, owner, model, cap, now=None):
    """(可以醒, 原因)。target＝每日帳所在（webui.context 或連線）；cap＝ownlife day_cap。
    每天的額度用完：照樣醒、原因是 over，她的事實裡有一句，生活帳寫一筆（一天一次）；要不要繼續她自己決定。
    他把額度設成 0 是「她自己先不要醒」，照舊不醒。每月的硬上限在送出前擋（line_spend.turn_gate），不在這裡。"""
    import line_spend  # noqa: PLC0415
    stamp = _now(now)
    day = _dt(stamp).strftime("%Y-%m-%d")
    if not model_known(db, model):
        log_block(db, "IDLE_SPEND", "model", "block", f"模型 {model} 不在 model_map", now)
        return False, "model_unmapped"
    if int(_num(state_get(db, f"fail_open:{day}"), 0)) > FAIL_OPEN_MAX:
        return False, "fail_open_limit"
    try:
        spent = line_spend.day_spent(target, BOOK, _dt(stamp))["total"]
        if line_spend._db(target) is None:  # noqa: SLF001 - 讀不到帳：放行但記一次
            raise sqlite3.OperationalError("no spend db")
    except Exception:  # noqa: BLE001
        count = fail_open(db, now)
        LOG.warning("xl_idle spend ledger unreadable, fail-open %d/%d", count, FAIL_OPEN_MAX)
        return (count <= FAIL_OPEN_MAX), ("fail_open" if count <= FAIL_OPEN_MAX else "fail_open_limit")
    if cap is not None and float(cap) <= 0:
        return False, "cap"
    if cap is not None and spent >= float(cap):
        if state_get(db, "cap_noted") != day:
            state_set(db, "cap_noted", day)
            life_note(db, owner, CAP_NOTE, now)
        return True, "over"
    return True, ""


def life_note(db, owner, what, now=None):
    """生活帳寫一筆她自己的事（kind=done，source=idle）。"""
    try:
        import xl_life  # noqa: PLC0415
        xl_life.init(db)
        stamp = _now(now)
        with db:
            db.execute("INSERT INTO life_log (day, at, kind, cat, what, source, created_at) "
                       "VALUES (?, ?, 'done', 'idle', ?, 'idle', ?)", (xl_life.day_of(_dt(stamp)), stamp, what, stamp))
        import her_log_old  # noqa: PLC0415 - 同時進她的帳
        her_log_old.follow(db, "life_log", owner=owner, session="wake")
    except Exception as exc:  # noqa: BLE001
        LOG.warning("life note failed (%s)", type(exc).__name__)


# ---------- 她主動說出口幾則（事實，給她自己看；程式不設上限） ----------
def sent_counts(db, now=None):
    init(db)
    stamp = _now(now)
    start = _dt(stamp).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    marks = ",".join("?" * len(SENT_KINDS))
    hour = db.execute(f"SELECT COUNT(*) FROM xl_idle_acts WHERE state='sent' AND kind IN ({marks}) AND done_at>=?",
                      (*SENT_KINDS, stamp - 3600)).fetchone()[0]
    day = db.execute(f"SELECT COUNT(*) FROM xl_idle_acts WHERE state='sent' AND kind IN ({marks}) AND done_at>=?",
                     (*SENT_KINDS, start)).fetchone()[0]
    return int(hour), int(day)


# ---------- 動作佇列（工具排、bridge 做） ----------
def queue_act(db, kind, payload, *, wake_id="", session="idle", now=None):
    if kind not in ACT_KINDS:
        raise ValueError(f"unknown act {kind!r}")
    init(db)
    with db:
        cur = db.execute("INSERT INTO xl_idle_acts (at, wake_id, session, kind, payload) VALUES (?, ?, ?, ?, ?)",
                         (_now(now), wake_id, session, kind, json.dumps(payload, ensure_ascii=False)))
    return int(cur.lastrowid)


def pending_acts(db):
    init(db)
    return [{"id": r[0], "at": r[1], "wake_id": r[2], "kind": r[3], "payload": json.loads(r[4] or "{}")}
            for r in db.execute("SELECT id, at, wake_id, kind, payload FROM xl_idle_acts WHERE state='queued' "
                                "ORDER BY id")]


def claim_act(db, act_id, now=None):
    """要送出去的前一刻把這個動作佔住（queued → sending）；佔到才回 True、才可以送。
    目的：同一個動作（同一個 id）最多送一次。送出後、記狀態前程式當掉，重新起來也不會再送（見 settle_unsure）。
    只看 id，不比對內容：她想再說一次一樣的話是另一個動作，照送。"""
    init(db)
    with db:
        cur = db.execute("UPDATE xl_idle_acts SET state='sending', done_at=? WHERE id=? AND state='queued'",
                         (_now(now), int(act_id)))
    return cur.rowcount == 1


def settle_unsure(db, now=None):
    """上一次送到一半就斷掉的（還停在 sending）：不重送，記成 unsure，並讓她知道有一則不確定有沒有送到（不寫內容）。"""
    init(db)
    rows = db.execute("SELECT id, kind, done_at FROM xl_idle_acts WHERE state='sending' ORDER BY id").fetchall()
    for act_id, kind, at in rows:
        finish_act(db, act_id, "unsure", "送到一半程式斷掉", now)
        log_block(db, "SEND_UNSURE", kind, "note", UNSURE.get(kind, UNSURE["say"]), at or now)
    return len(rows)


def finish_act(db, act_id, state, result="", now=None):
    init(db)
    with db:
        db.execute("UPDATE xl_idle_acts SET state=?, done_at=?, result=? WHERE id=?",
                   (state, _now(now), _clip(result, 200), int(act_id)))


# 排太久沒送出去的：不替她補送，也不默默丟掉；附原文跟她說一次，補不補、改不改由她
HELD = {"say": "這則話", "card": "這張明信片", "pet": "這個泡泡", "post": "這篇日常"}
HELD_KEEP_S = 3 * 86400.0


def held_back(db, now=None, limit=3):
    """還沒跟她說過的，舊的在前：[{id, kind, at, text}]。"""
    init(db)
    marks = ",".join("?" * len(HELD))
    rows = db.execute(f"SELECT id, kind, at, payload FROM xl_idle_acts WHERE state='expired' AND kind IN ({marks}) AND at>=? "
                      "ORDER BY id LIMIT ?", (*HELD, _now(now) - HELD_KEEP_S, int(limit))).fetchall()
    out = [{"id": i, "kind": k, "at": at, "text": str(json.loads(p or "{}").get("text") or "").strip()} for i, k, at, p in rows]
    return [r for r in out if r["text"]]


def held_lines(rows, now=None):
    return [f"{HELD[r['kind']]}我{_said_at(r['at'], now)}想傳給他，沒送出去，過了 {(_now(now) - r['at']) / 3600:.0f} 小時："
            f"「{_clip(r['text'], 600)}」（只說這一次，補不補、改不改我自己決定）" for r in rows]


def held_told(db, rows):
    if rows:
        with db:
            db.executemany("UPDATE xl_idle_acts SET state='told' WHERE id=? AND state='expired'", [(r["id"],) for r in rows])


# ---------- 邀約帳（兩個方向） ----------
def his_doing(db, owner, now=None):
    """他當時在做什麼（只拿看得到的事實）：在玩遊戲／剛傳過訊息／不知道。"""
    if gaming():
        return "在玩遊戲"
    try:
        import line_pet_worker  # noqa: PLC0415
        desk = line_pet_worker.desk_fact(owner)
    except Exception:  # noqa: BLE001
        desk = ""
    if desk:
        return desk.rstrip("。")
    try:
        import last_heard  # noqa: PLC0415
        last = last_heard.last_any(db, owner, _now(now))
    except Exception:  # noqa: BLE001
        last = None
    if last and _now(now) - float(last) < 900:
        return "剛傳過訊息"
    return ""


HIS_NOW_HOURS = 12.0   # 他區裡幾小時內剛記的，也算「他這陣子在做的」


def his_bond_now(db, owner, now=None, hours=HIS_NOW_HOURS):
    """他區（xl_bond zone=him）裡和「現在」有關的一筆：他說的日子是今天，或幾小時內剛記的。回 (文字, ref)。
    standby 開著時不讀（同 care_items）。"""
    stamp = _now(now)
    if _care_standby(owner, "xl_idle.his_now"):
        return "", ""
    try:
        import xl_bond  # noqa: PLC0415
        rows = xl_bond.rows(db, owner, "him", limit=40)
    except Exception:  # noqa: BLE001
        return "", ""
    today = _dt(stamp).date()
    dated = [r for r in rows if xl_bond.his_day(r, today) == today]
    fresh = [r for r in rows if 0 <= stamp - float(r["at"]) <= hours * 3600]
    hit = (dated or fresh or [None])[0]
    if not hit:
        return "", ""
    return _clip(hit["text"], 50), f"bond:{hit['id']}"


def his_now(db, owner, now=None):
    """邀約帳「他當時在做什麼」：看得到的事實（his_doing）＋他區裡今天的事。回 (文字, ref)。"""
    seen = his_doing(db, owner, now)
    text, ref = his_bond_now(db, owner, now)
    parts = [p for p in (seen, f"我記得他說「{text}」" if text else "") if p]
    return "；".join(parts), ref


def record_invite(db, direction, channel, *, at=None, his="", ref=""):
    init(db)
    with db:
        cur = db.execute("INSERT INTO xl_invites (at, direction, channel, his_doing, ref) VALUES (?, ?, ?, ?, ?)",
                         (_now(at), direction, str(channel)[:20], _clip(his, 120), str(ref)[:80]))
    return int(cur.lastrowid)


def settle_invites(db, owner, now=None, window_h=6.0):
    """她找他的：他有沒有回看 last_heard.last_any（全部入口）；6 小時沒回算沒接。"""
    init(db)
    stamp = _now(now)
    try:
        import last_heard  # noqa: PLC0415
        last = last_heard.last_any(db, owner, stamp)
    except Exception:  # noqa: BLE001
        last = None
    rows = db.execute("SELECT id, at FROM xl_invites WHERE direction='her' AND accepted IS NULL").fetchall()
    with db:
        for rid, at in rows:
            if last and float(last) > float(at):
                db.execute("UPDATE xl_invites SET accepted=1, answered_at=?, gap_s=? WHERE id=?",
                           (float(last), float(last) - float(at), rid))
            elif stamp - float(at) > window_h * 3600:
                db.execute("UPDATE xl_invites SET accepted=0 WHERE id=?", (rid,))


def scan_his_links(db, owner, now=None):
    """他傳過的連結（從 jobs 找網址）放進「我還沒看」。他有沒有約她由她自己認（xl_sort 的「他約我」），程式不猜。"""
    init(db)
    since = _num(state_get(db, "his_invite_scan"), _now(now) - 86400)
    try:
        rows = db.execute("SELECT received_at, prompt FROM jobs WHERE sender=? AND received_at>? "
                          "ORDER BY received_at", (owner, since)).fetchall()
    except sqlite3.Error:
        return 0
    found = 0
    for at, prompt in rows:
        for url in URL_RE.findall(str(prompt or ""))[:5]:
            note_link(db, url, at)
            found += 1
        since = max(since, float(at))
    state_set(db, "his_invite_scan", since)
    return found


def invites(db, limit=5):
    init(db)
    keys = ("at", "direction", "channel", "accepted", "gap_s", "his_doing")
    return [dict(zip(keys, r)) for r in db.execute(
        "SELECT at, direction, channel, accepted, gap_s, his_doing FROM xl_invites ORDER BY at DESC LIMIT ?", (limit,))]


def invite_line(item, now):
    who = "我找他" if item["direction"] == "her" else "他約我"
    if item["accepted"] is None:
        got = "還沒回"
    elif item["accepted"]:
        got = f"他{_ago(item['gap_s'] or 0).replace('剛剛', '馬上').replace('前', '後')}回了" if item["direction"] == "her" else "有接"
    else:
        got = "他沒接"
    doing = f"，他那時：{item['his_doing']}" if item.get("his_doing") else ""
    return f"{_ago(now - item['at'])}{who}（{item['channel']}）：{got}{doing}"


def today_invites(db, now=None):
    init(db)
    stamp = _now(now)
    start = _dt(stamp).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    sent = db.execute("SELECT COUNT(*), SUM(accepted=1) FROM xl_invites WHERE direction='her' AND at>=?",
                      (start,)).fetchone()
    return int(sent[0] or 0), int(sent[1] or 0)


# ---------- 他傳的連結 ----------
def note_link(db, url, at=None):
    init(db)
    with db:
        db.execute("INSERT OR IGNORE INTO xl_shared_links (url, at) VALUES (?, ?)", (str(url)[:500], _now(at)))


def mark_link_read(db, url, now=None):
    init(db)
    with db:
        db.execute("UPDATE xl_shared_links SET read_at=? WHERE url=? AND read_at IS NULL", (_now(now), str(url)[:500]))


TRACKING = re.compile(r"^(utm_\w+|fbclid|gclid|igsh|igshid|si|t|list|index|feature)$", re.I)


def _page(url):
    """網址 → 同一頁的比對鍵（主機＋路徑，YouTube 加 v）。還有別的參數（?id=）就回空字串：讀過的紀錄只留 v 和 list，分不出來不猜。"""
    parts = urllib.parse.urlsplit(str(url))
    host, path = re.sub(r"^(www|m)\.", "", parts.hostname or ""), parts.path.rstrip("/")
    query = {k: v for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if not TRACKING.match(k)}
    if host == "youtu.be":
        host, path, query = "youtube.com", "/watch", {"v": path.strip("/")}
    video = query.pop("v", "")
    return "" if query else f"{host}{path}" + (f"?v={video}" if video else "")


def close_read_links(db, visits, now=None):
    """他傳的連結，她用 webread 讀過就標成看過。回傳標了幾個。"""
    init(db)
    stamp, seen = _now(now), {}
    try:
        lines = Path(visits).read_text(encoding="utf-8").splitlines()[-300:]
    except (OSError, TypeError):
        return 0
    for line in lines:
        try:
            row = json.loads(line)
            if int(row.get("shown") or 0) > 0:  # 抓不到文字的不算看過
                seen[_page(row["url"])] = max(float(row["at"]), seen.get(_page(row["url"]), 0.0))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    done = [(url, seen[_page(url)]) for url, at in db.execute(
        "SELECT url, at FROM xl_shared_links WHERE read_at IS NULL AND at>=?", (stamp - 3 * 86400,)).fetchall()
        if _page(url) and seen.get(_page(url), 0.0) >= float(at)]
    for url, at in done:
        mark_link_read(db, url, at)
    return len(done)


def unread_links(db, days=3, now=None):
    init(db)
    return [r[0] for r in db.execute("SELECT url FROM xl_shared_links WHERE read_at IS NULL AND at>=? ORDER BY at DESC LIMIT 5",
                                     (_now(now) - days * 86400,))]


# ---------- 歸類（程式看紀錄，不要她標） ----------
def families(tools, acts=()):
    found = []
    for name in list(tools or ()) + [f"{a}" for a in acts or ()]:
        name = str(name.get("tool") if isinstance(name, dict) else name)
        for fam, pattern in FAMILY:
            if pattern.search(name) and fam not in found:
                found.append(fam)
                break
    return found


def _count_since(db, sql, since):
    try:
        return int(db.execute(sql, (since,)).fetchone()[0] or 0)
    except sqlite3.Error:
        return 0


def classify(db, started, *, tools=(), workspace=None, acts=0):
    """這次醒來留下了什麼：did（有記憶以外的工具／動作／生活帳新列／資料夾新檔）、view（心事帳、日記、讀書筆記有新內容）、
    nothing。結果寫進 xl_wake_runs.outcome。"""
    used = [t for t in tools or () if not MEMORY_TOOL.search(str(t.get("tool") if isinstance(t, dict) else t))]
    life = _count_since(db, "SELECT COUNT(*) FROM life_log WHERE created_at>=? AND source<>'skeleton'", started)
    files = 0
    if workspace:
        try:
            files = sum(1 for p in Path(workspace).rglob("*") if p.is_file() and p.stat().st_mtime >= started)
        except OSError:
            files = 0
    if used or acts or life or files:
        return "did"
    views = (_count_since(db, "SELECT COUNT(*) FROM xl_mind WHERE at>=?", started)
             + _count_since(db, "SELECT COUNT(*) FROM xl_diary WHERE at>=?", started)
             + _count_since(db, "SELECT COUNT(*) FROM ownlife_notes WHERE at>=?", started))
    return "view" if views else "nothing"


def finish_wake(db, wake_id, *, outcome, fams=(), tools=0, usd=0.0, model="", error="", note="", now=None):
    init(db)
    with db:
        db.execute("UPDATE xl_wake_runs SET finished=?, outcome=?, families=?, tools=?, usd=?, model=?, error=?, note=? "
                   "WHERE wake_id=?", (_now(now), outcome, json.dumps(list(fams)), int(tools), float(usd),
                                       str(model)[:60], str(error)[:120], _clip(note, 400), wake_id))
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "xl_wake_runs", session="wake")


def recent_runs(db, day=None, limit=8):
    """最近幾次醒來（控制頁、【生活】格；取代 xl_lifeself.recent_decisions，欄位同名）：
    [{id, day, at, hhmm, kind, outcome, label, reason}]，新的在前。day＝YYYY-MM-DD 只看那天。"""
    init(db)
    rows = db.execute("SELECT wake_id, at, kind, outcome, families, note FROM xl_wake_runs WHERE finished IS NOT NULL "
                      f"AND {NOT_ERROR} ORDER BY at DESC LIMIT ?", (int(limit) * (6 if day else 1),)).fetchall()
    out = []
    for wid, at, kind, outcome, fams, note in rows:
        dt = _dt(at)
        if day and dt.strftime("%Y-%m-%d") != str(day):
            continue
        names = [FAMILY_LABELS.get(f, f) for f in json.loads(fams or "[]")]
        label = "整理日記" if kind == "diary" else ("、".join(names) or OUTCOME_LABELS.get(outcome or "", outcome or ""))
        out.append({"id": wid, "day": dt.strftime("%Y-%m-%d"), "at": float(at), "hhmm": dt.strftime("%H:%M"),
                    "kind": kind, "outcome": outcome, "label": label, "reason": _clip(note or "", 40)})
        if len(out) >= int(limit):
            break
    return out


def repetition(db, last=5):
    """純計數：最近 N 次醒來各做了什麼。[("滑 IG／Threads", 4, 5), …]，多的在前。"""
    init(db)
    rows = db.execute("SELECT families, outcome FROM xl_wake_runs WHERE finished IS NOT NULL AND kind='wake' "
                      f"AND {NOT_ERROR} ORDER BY at DESC LIMIT ?", (last,)).fetchall()
    total = len(rows)
    counts = {}
    for fams, outcome in rows:
        names = json.loads(fams or "[]") or (["rest"] if outcome == "nothing" else [])
        for name in names:
            counts[name] = counts.get(name, 0) + 1
    return [(FAMILY_LABELS.get(k, k), n, total) for k, n in sorted(counts.items(), key=lambda kv: -kv[1])]


# ---------- 興趣生命週期（開始／升溫／淡掉都進改變帳） ----------
STAGE_ORDER = {"curious": 1, "like": 2, "love": 3, "past": 0}


def interest_lifecycle(db, owner, day=None, now=None):
    """照 xl_interest.stages 比對上次記的階段：新主題＝開始、往上＝升溫、變 past＝淡掉，每個轉變記一列改變帳
    （system=interest，actor=program：這是程式數篇數算出來的，不是她改了自己）；喜不喜歡由她自己寫。
    最後照舊 xl_interest.settle（只拿來挑看什麼）。回 [(主題, 轉變)]。"""
    import xl_interest  # noqa: PLC0415
    import xl_selfchange  # noqa: PLC0415
    init(db)
    try:
        items = xl_interest.stages(db, owner, day)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("interest stages failed (%s)", type(exc).__name__)
        return []
    _explain_old_interest(db, now)
    old = dict(db.execute("SELECT topic, stage FROM xl_interest_stage").fetchall())
    moves = []
    for item in items:
        topic, stage = item["topic"], item["stage"]
        before = old.get(topic)
        if before == stage:
            continue
        if before is None:
            move = "開始" if stage != "past" else ""
        elif stage == "past":
            move = "淡掉"
        elif STAGE_ORDER.get(stage, 0) > STAGE_ORDER.get(before, 0):
            move = "升溫"
        else:
            move = "降溫"
        with db:
            if move:
                xl_selfchange.begin(db, "interest", topic, session="idle", actor="program", before=before, after=stage,
                                    reason_her="", trigger_refs=[f"notes:{item['n']}/{item['days']}d"], now=now)
            try:
                db.execute("INSERT OR REPLACE INTO xl_interest_stage VALUES (?, ?, ?)", (topic, stage, _now(now)))
            finally:
                xl_selfchange.end(db)
        if move:
            moves.append((topic, move))
    try:
        xl_interest.settle(db, owner, day)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("interest settle failed (%s)", type(exc).__name__)
    return moves


def _explain_old_interest(db, now=None):
    """以前的興趣列記成她改的：舊帳不動，只加一列說明（有舊列才加、只加一次）。"""
    import xl_selfchange  # noqa: PLC0415
    xl_selfchange.init(db)
    n = db.execute("SELECT COUNT(*) FROM self_change_log WHERE system='interest' AND actor='her'").fetchone()[0]
    if not n or db.execute("SELECT 1 FROM self_change_log WHERE system='interest' AND item='note' AND actor='program'").fetchone():
        return
    with db:
        xl_selfchange.begin(db, "interest", "note", session="idle", actor="program", now=now,
                            after=f"在這之前的 {n} 筆興趣改變是程式照看過的篇數算的，當時記成 her；不是她自己改的。這之後都記 program")
        xl_selfchange.end(db)


# ---------- 事實（醒來／聊天開頭） ----------
def fit(sections, budget):
    """sections＝[(標題, [行…])]（重要的在前）。超過預算：從最後一段往上改成只帶「標題：N 項（可以查）」；
    還是太長，最後一行寫「還有 N 項，可以查」。不砍內容的存在（她查得到全文）。"""
    full = [(title, list(lines)) for title, lines in sections if lines]

    def render(parts):
        out = []
        for title, lines, folded in parts:
            if folded:
                out.append(f"【{title}】{len(lines)} 項（只帶標題，可以用 my_log 查）")
            else:
                out.append(f"【{title}】\n" + "\n".join(f"- {line}" for line in lines))
        return "\n".join(out)

    parts = [(t, ls, False) for t, ls in full]
    text = render(parts)
    for index in range(len(parts) - 1, -1, -1):
        if len(text) <= budget:
            break
        title, lines, _ = parts[index]
        parts[index] = (title, lines, True)
        text = render(parts)
    dropped = 0
    while len(text) > budget and len(parts) > 1:
        title, lines, _ = parts.pop()
        dropped += len(lines)
        text = render(parts) + f"\n還有 {dropped} 項，可以查"
    return text


def _weekday(dt):
    return "一二三四五六日"[dt.weekday()]


QUIET_DAYS = 3  # 掛著的事幾天沒新動靜，就附「N 天沒動靜」讓她自己想要不要放下


def _quiet(at, stamp):
    """只給事實，不替她改狀態、不藏、不刪。"""
    try:
        days = int((float(stamp) - float(at)) // 86400)
    except (TypeError, ValueError):
        return ""
    return f"{days} 天沒動靜" if days >= QUIET_DAYS else ""


def mind_ref(db, item_id):
    """一件心事不管改過幾次狀態，都用最早那一列的編號連起來。"""
    import xl_mind  # noqa: PLC0415
    rows = xl_mind.chain(db, item_id)
    return f"mind:{rows[0]['id']}" if rows else ""


def mind_line(db, row, stamp, chars=40, *, last_chars=30, why_chars=24):
    """一件還開著的事一行：狀態、誰哪天記的、動過幾次、上次寫的、為什麼、編號（beads 的 id＋狀態＋備註，MIT）。只有事實。"""
    import xl_mind  # noqa: PLC0415
    rows = xl_mind.chain(db, row["id"]) or [row]
    first = rows[0]
    state = (xl_mind.KIND_LABELS.get(row["kind"], row["kind"]) if row["state"] == "want"
             else xl_mind._STATE_WORD.get(row["state"], row["state"]))  # noqa: SLF001
    last = max(((r["at"], r["why"]) for prev, r in zip(rows, rows[1:]) if r["why"] and r["why"] != prev["why"]),
               default=None)
    doing = last_doing(db, f"mind:{first['id']}")
    if doing and (last is None or float(doing[0]) >= last[0]):
        last = (float(doing[0]), doing[1])
    quiet = _quiet(max(row["at"], last[0] if last else 0.0), stamp)
    known = row if "opened" in row else xl_mind.with_facts(db, row["owner"], [dict(row)])[0]
    parts = [xl_mind.fact_words(known, stamp, clock=True)]
    if row["state"] == "later" and row["due_at"]:
        parts.append(f"{_said_at(row['due_at'], stamp)}再看")
    if last:
        parts.append(f"上次 {_dt(last[0]):%m/%d}：{_clip(last[1], last_chars)}")
    if first["why"]:
        parts.append(("" if re.match("[他我]說：「", first["why"]) else "因為") + _clip(first["why"], why_chars))
    if quiet:
        parts.append(quiet)
    parts.append(f"mind_note 用 id={first['id']}")  # 編號放最後：放句首她跟他講的時候會念「#12 那件」
    return f"{state}：{_clip(row['what'], chars)}（{'；'.join(parts)}）"


def _mind_lines(db, owner, limit, chars=40, stamp=None):
    """我手上還沒做完的事：輪流露出幾件（xl_mind.active 每小時換一批）＋總共還有幾件。
    要繼續、放下、改主意都是她的事；程式不替她收，也不催。"""
    try:
        import xl_mind  # noqa: PLC0415
        stamp = _now(stamp)
        rows = xl_mind.active(db, owner, limit=xl_mind.EVERY, now=stamp, every=xl_mind.WAKE_TURN)
        tail = [f"另外還有 {len(rows) - limit} 件（最早是 {_dt(min(r['opened'] for r in rows)):%m/%d} 記的），mind_note 的 list 看得到全部"
                ] if len(rows) > limit else []
        return [mind_line(db, r, stamp, chars) for r in rows[:limit]] + tail
    except Exception:  # noqa: BLE001
        LOG.warning("mind lines skipped", exc_info=True)
        return []


def _pace_words(db, owner, stamp):
    """次數和現在能不能滑的事實：排程固定的、她自己滑的分開講；沒有排程（一天 0 次）就不提。"""
    import social_feed  # noqa: PLC0415
    import social_scroll  # noqa: PLC0415
    when = _dt(stamp)
    done = social_feed.scrolled_today(db, when)
    can = "他在玩遊戲，等他玩完就可以滑" if gaming() else "現在可以滑"
    runs, mine = social_feed.settings(db, owner)["runs"], social_scroll.days(db, stamp, 1)
    hers = f"自己滑了 {mine[0]['times'] if mine else 0} 輪；{can}"
    return f"今天固定的滑了 {done['sched']} 次（一天 {runs} 次），{hers}" if runs else f"今天{hers}"


def social_now(db, owner, now=None):
    """IG／脆現在能不能滑、上次什麼時候、今天固定的和自己多滑的各幾次（只讀 social_feed 的設定和帳）。
    {"open": bool, "lines": [事實行]}；來源沒開、停著或讀不到時 open=False。"""
    stamp = _now(now)
    try:
        import social_feed  # noqa: PLC0415
        cfg = social_feed.settings(db, owner)  # 不看 social_feed.ENABLED：那只在 bridge 行程打開，聊天和工具是別的行程
        if not cfg.get("platforms"):
            return {"open": False, "lines": []}
        if not cfg.get("on"):
            import her_social  # noqa: PLC0415
            return {"open": False, "lines": ["登入滑的來源現在停著，滑不了"] if her_social.has(db, owner) else []}
        social_feed.init(db)
        last = db.execute("SELECT COALESCE(ended, at), ig, threads FROM social_feed_runs WHERE " + social_feed.SCROLLED +
                          " AND at<=? ORDER BY at DESC LIMIT 1", (stamp,)).fetchone()
        when = (f"上次滑是 {_ago(stamp - float(last[0]))}（IG {last[1]} 則、Threads（脆） {last[2]} 則）" if last else "還沒滑過")
        held = social_feed.held()
        import social_scroll  # noqa: PLC0415
        lines = [f"{when}；{_pace_words(db, owner, stamp)}", *filter(None, [social_scroll.place(db)])]
        if held:  # 跳出來的那段字她醒來時看過了，還沒決定：固定的先停著
            stay = "固定的先停著，" if cfg.get("runs") else ""
            lines.append(f"上次滑到一半畫面跳出「{held}」，{stay}等我決定：再去一次（scroll 的 open）還是先不去（stop）")
        return {"open": True, "lines": lines}
    except Exception:  # noqa: BLE001 - 讀不到就當沒有，其他事實照帶
        return {"open": False, "lines": []}


def _read_lines(db, stamp):
    """最近看過的（xl_shelf：標題、日子、網頁讀到哪裡）。"""
    try:
        import xl_shelf  # noqa: PLC0415
        return xl_shelf.read_lines(db, stamp)
    except Exception:  # noqa: BLE001
        return []


def _page_lines(db, stamp):
    """這兩天讀過的網頁、各讀到哪裡（換了會話她也知道自己到底讀了多少）。"""
    try:
        import xl_shelf  # noqa: PLC0415
        return xl_shelf.page_lines(db, stamp)
    except Exception:  # noqa: BLE001
        return []


def today_counts(db, owner, now=None):
    """今天到現在我做過的，同一件合成一筆：[{what, n, first, last, mind}]，次數多的在前。只有事實和次數。
    mind＝心裡掛著的哪一件（_mind_moves），其他＝那次醒來用了哪一類（FAMILY，程式記的）。
    n＝幾次醒來有做；聊天時做的一筆算一次。什麼都沒做的那幾次不寫。"""
    init(db)
    stamp = _now(now)
    start = _dt(stamp).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    runs = db.execute(f"SELECT at, finished, families, kind FROM xl_wake_runs WHERE at>=? AND at<=? AND finished IS NOT NULL AND {NOT_ERROR} "
                      "ORDER BY at", (start, stamp)).fetchall()
    seen = {}
    for at, _end, fams, kind in runs:
        for fam in dict.fromkeys([*json.loads(fams or "[]"), *(["diary"] if kind == "diary" else [])]):
            if fam not in ("note", "rest"):  # 記心事：下面照是哪一件寫
                seen.setdefault((FAMILY_LABELS.get(fam, fam), False), {})[float(at)] = float(at)
    if owner and not _care_standby(owner, "xl_idle.today_counts"):
        wake = lambda at: next((float(a) for a, end, *_ in runs if a <= at <= end + 60), at)  # noqa: E731
        for what, at in _mind_moves(db, owner, start, stamp):
            seen.setdefault((what, True), {})[wake(at)] = at
    out = [{"what": what, "mind": mind, "n": len(times), "first": min(times.values()), "last": max(times.values())}
           for (what, mind), times in seen.items()]
    return sorted(out, key=lambda r: (-r["n"], r["first"]))


def _mind_moves(db, owner, start, stamp):
    """今天她做過哪幾件心事：[(那件的名字, 時間)]，看她標正在做、做完，或寫說在做它的時候。只是記下、改天、放下不算做；程式自己記的也不算。"""
    import xl_mind  # noqa: PLC0415
    xl_mind.init(db)
    marks = ",".join("?" * len(xl_mind.HERS))
    hits = [(i, at) for i, at in db.execute(
        f"SELECT id, at FROM xl_mind WHERE owner=? AND at>=? AND at<=? AND domain<>'mood' AND state IN ('doing', 'done') AND src IN ({marks})", (owner, start, stamp, *xl_mind.HERS))]
    hits += [(int(ref[5:]), at) for ref, at in db.execute(
        "SELECT source_ref, at FROM xl_doing_events WHERE at>=? AND at<=? AND source_ref LIKE 'mind:%'", (start, stamp)) if ref[5:].isdigit()]
    out = []
    for i, at in hits:
        rows = xl_mind.chain(db, i)
        if rows:
            out.append((_clip(rows[-1]["what"], 30), float(at)))
    return out


def today_words(db, owner, now=None, most=12):
    """聊天【生活】用的一行：「看完那筆合併… 7 次、滑 IG／Threads 3 次、寫日記 1 次」；太多就寫還有幾件。"""
    rows = today_counts(db, owner, now)
    left = len(rows) - most
    return "、".join(f"{r['what']} {r['n']} 次" for r in rows[:most]) + (f"，另外還有 {left} 件" if left > 0 else "")


def _today_lines(db, owner, now, most=20):
    """我今天做了什麼（my_log 的 life）：全天，同一件一行、幾次、從什麼時候到什麼時候；後面接生活帳記的。太多就寫還有幾件。"""
    out = []
    for r in today_counts(db, owner, now):
        first, last = _said_at(r["first"], now), _said_at(r["last"], now)
        out.append(f"{r['what']} {r['n']} 次（{first if first == last else f'{first}到{last}'}）")
    out += list(dict.fromkeys(line for _at, line in _life_lines(db, now, 100)))
    return out[:most] + ([f"另外還有 {len(out) - most} 件"] if len(out) > most else [])


def _life_lines(db, now, limit, chars=40):
    try:
        import xl_life  # noqa: PLC0415
        xl_life.init(db)
        import xl_shared  # noqa: PLC0415
        old = xl_shared.old_marks(db, "life_log")
        rows = [(at, (xl_shared.OLD_WORDS["life_log"] if rid in old else "") + what) for rid, at, what in db.execute(
            "SELECT id, at, what FROM life_log WHERE day=? AND kind IN ('done', 'said') "
            "ORDER BY at DESC LIMIT ?", (xl_life.day_of(_dt(now)), limit))]
    except Exception:  # noqa: BLE001
        return []
    return [(float(at), f"{_said_at(at, now)} {_clip(what, chars)}") for at, what in rows]


# ---------- 她在意他的事 ----------
# 只讀現成的帳：xl_bond（他區、我們區）、xl_mind（擔心／掛念）、xl_interest（興趣）。不另建記憶。
# 每行只有事實：他說的話、哪天記的、他說的日子是今天的哪一天。問不問、什麼時候問、怎麼說，她自己決定。
CARE_WAKE = 5
CARE_CHAT = 3
CARE_NEAR_DAYS = 3                # 他說的日子離今天 3 天內（前後）排最前面（10 號的事，11 號她看得到「昨天」）
CARE_RECENT_DAYS = 7              # 7 天內記的他區
CARE_BACK_DAYS = (7, 30)          # 7–30 天前的他區，每次帶一筆（依日子輪替，不固定同一筆）
CARE_CHARS = 60
PROMISE_KIND = re.compile(r"約定|答應|承諾|promise", re.I)


def _rel(day, today):
    diff = (day - today).days
    return {0: "今天", 1: "明天", 2: "後天", -1: "昨天", -2: "前天"}.get(diff) or (
        f"{diff} 天後" if diff > 0 else f"{-diff} 天前")


def _written(at, today):
    days = (today - _dt(at).date()).days
    return "今天記的" if days <= 0 else f"{_dt(at):%m/%d} 記的，{days} 天前"


def _care_standby(owner, where):
    """目的：standby 開著時，平常的他區／我們區不進她的現場（和 xl_bond／xl_mind 的 scene_block 同一個判斷、同一個做法）。
判斷失敗不擋（fail-open，和 xl_mind._is_standby 一樣）。被擋記 guard_events。"""
    try:
        import xl_mind  # noqa: PLC0415
        standby = xl_mind._is_standby(owner)  # noqa: SLF001
    except Exception:  # noqa: BLE001
        standby = False
    if standby:
        try:
            import guard_events  # noqa: PLC0415
            guard_events.note("CARE_STANDBY_SKIP", "standby_mode", "block", where)
        except Exception:  # noqa: BLE001
            pass
    return standby


def _closed_topics(db, owner, stamp):
    """他說「別提／不用你管」或已經結束／先放著的話題：[(話題, 狀態)]。讀不到回 []。"""
    try:
        import line_topics  # noqa: PLC0415
        return list(line_topics.closed(db, owner, stamp))
    except Exception:  # noqa: BLE001
        return []


def _topic_of(text, closed):
    try:
        import line_topics  # noqa: PLC0415
        return next(((t, s) for t, s in closed if line_topics.mentions(t, text)), None)
    except Exception:  # noqa: BLE001
        return None


def care_items(db, owner, now=None, limit=CARE_WAKE, *, chars=CARE_CHARS, where="xl_idle.care", every=3600):
    """她在意他的事（事實清單）：[{line, ref, rank, day（他說的日子）, at}]。
    他說的日子離今天 3 天內的在前（過了就沒用）；其他的輪流：擔心、我們說好的事、7 天內記的他、7–30 天前的他（一筆，依日子輪替）、
    掛念，每過 every 秒重抽一次（以前掛念永遠排最後）。每行附「哪天記的」；講到日子的附「他說的日子 M/D（＝昨天／明天…）」。
他說過先別提、已經結束、先放著的照帶，附上他說過的狀態，提不提由她決定。"""
    stamp = _now(now)
    if _care_standby(owner, where):
        return []
    today = _dt(stamp).date()
    closed = _closed_topics(db, owner, stamp)
    picked = []
    back = []
    try:
        import xl_bond  # noqa: PLC0415
        bond = xl_bond.rows(db, owner)
    except Exception:  # noqa: BLE001
        bond = []
    for row in bond:
        text = str(row.get("text") or "")
        day = xl_bond.his_day(row, today)
        age = (today - _dt(row["at"]).date()).days
        near = day is not None and abs((day - today).days) <= CARE_NEAR_DAYS
        promise = row["zone"] == "us" and bool(PROMISE_KIND.search(str(row.get("kind") or "")))
        if near:
            rank = 0
        elif promise and age <= CARE_BACK_DAYS[1]:
            rank = 2
        elif row["zone"] == "him" and age < CARE_BACK_DAYS[0]:
            rank = 3
        elif row["zone"] == "him" and age <= CARE_BACK_DAYS[1]:
            back.append((row, day))
            continue
        else:
            continue
        picked.append((rank, -float(row["at"]), row, day))
    if back:  # 每天換一筆（依日子序號輪替），不固定挑最舊或最新
        back.sort(key=lambda item: (float(item[0]["at"]), int(item[0]["id"])))
        row, day = back[today.toordinal() % len(back)]
        picked.append((4, -float(row["at"]), row, day))
    try:
        import xl_mind  # noqa: PLC0415
        for r in xl_mind.active(db, owner, kinds=("worry", "care"), limit=xl_mind.EVERY, now=stamp):
            picked.append((1 if r["kind"] == "worry" else 5, -float(r["at"]), {"mind": r}, None))
    except Exception:  # noqa: BLE001
        pass
    near, rest = sorted((p for p in picked if p[0] == 0), key=lambda p: p[1]), [p for p in picked if p[0]]
    if rest:
        rest = xl_mind.by_lot(rest, stamp, every, lambda p: f"mind:{p[2]['mind']['root'] or p[2]['mind']['id']}" if "mind" in p[2] else f"bond:{p[2]['id']}",
                              lambda p: p[0])
    picked = near + rest
    out = []
    for rank, _, row, day in picked:
        if "mind" in row:
            mind = row["mind"]
            label = "擔心" if mind["kind"] == "worry" else "掛念"
            text = str(mind["what"] or "")
            line = f"{label}：{_clip(text, chars)}（{_written(mind['at'], today)}）"
            ref = f"mind:{mind.get('id', '')}"
        else:
            text = str(row["text"])
            who = "他：" if row["zone"] == "him" else ("我們（兩人確認過）：" if row["mutual"] else "我們（我單方面）：")
            if row["zone"] == "him" and text.startswith("他"):
                who = ""  # 「他：他喜歡…」不重複
            notes = [_written(row["at"], today)]
            if day is not None:
                notes.append(f"他說的日子 {day:%m/%d}＝{_rel(day, today)}")
            if rank == 4:
                notes.append("比較久以前的")
            line = f"{who}{_clip(text, chars)}（{'；'.join(notes)}）"
            ref = f"bond:{row['id']}"
        hit = _topic_of(text, closed)
        if hit:
            import line_topics  # noqa: PLC0415
            state = "先別提" if hit[1] == "hush" else line_topics.LABELS.get(hit[1], hit[1])
            line = line[:-1] + f"；他說過「{hit[0]}」{state}）"
        out.append({"line": line, "ref": ref, "rank": rank, "day": day,
                    "at": float(row["mind"]["at"] if "mind" in row else row["at"])})
        if len(out) >= limit:
            return out
    return out[:limit]


def care_lines(db, owner, now=None, limit=CARE_WAKE, **kw):
    return [item["line"] for item in care_items(db, owner, now, limit, **kw)]


SYSTEM_LABELS = {"persona": "人設", "mood": "心情", "mind": "心事", "selfmem": "對自己的認識", "us": "我們之間",
                 "him": "對他的認識", "interest": "興趣", "cabinet": "思想櫃", "setting": "設定", "rotation": "輪替",
                 "diary": "日記", "links": "想通的連結", "handoff": "換新對話時留給自己的話"}


def _shown_bond(care):
    """「我在意的事」已經列出全文（沒被截短）的 xl_bond id；【我們】【他】那格就不再重複列。"""
    out = set()
    for item in care:
        ref, line = str(item.get("ref") or ""), str(item.get("line") or "")
        if ref.startswith("bond:") and "…" not in line:
            out.add(ref[5:])
    return out


def _bond_lines(db, owner, now, limit, skip=()):
    """【我們】【他】（xl_bond.scene_block，和聊天那份同一個來源）。
    skip：上一格已列過全文的 id，這裡不重複（只是不重複列，資料不動，bond_list 照查得到）。"""
    try:
        import xl_bond  # noqa: PLC0415
        block = xl_bond.scene_block(db, owner, now=now, limit=limit, ids=True)
    except Exception as exc:  # noqa: BLE001 - 一塊壞掉不影響醒來
        LOG.warning("xl_idle: bond lines skipped (%s)", type(exc).__name__)
        return []
    skip = {str(i) for i in skip}
    lines = [line for line in block.splitlines()
             if line.strip() and not (skip and (m := BOND_ID.match(line)) and m.group(1) in skip)]
    titles = set(getattr(xl_bond, "ZONE_TITLES", {}).values())
    return [line for i, line in enumerate(lines)  # 一段全被上一格列過：標題也不留
            if line not in titles or (i + 1 < len(lines) and lines[i + 1] not in titles)]


BOND_ID = re.compile(r"・#(\d+) ")


def _view_lines(db, owner, now, thinking, kept):
    """「我在想的事」「我自己的看法」：他講相反的看法時，她知道自己原本怎麼想。"""
    import xl_cabinet  # noqa: PLC0415
    return xl_cabinet.lines(db, owner, thinking, kept, now, clip=lambda text: _clip(text, 60))


def _persona_week(db, now):
    import xl_persona  # noqa: PLC0415
    line = xl_persona.week_line(db, now)
    return [line] if line else []


def _persona_change(db, item, after):
    """人設的帳存整節前後；這裡講是哪一節、現在寫什麼（標題列不算）。"""
    import xl_persona  # noqa: PLC0415
    title = next((t for k, t, _b in xl_persona.split_rows(db) if k == item), item) or "開頭"
    try:
        body = json.loads(after or '""')
    except ValueError:
        body = ""
    words = " ".join(x.strip() for x in str(body).splitlines() if x.strip() and not x.startswith("## "))
    return f"{title}：{words}"


STANDBY_OK = ("persona", "setting", "rotation")  # standby 開著時，這一格只列她自己的樣子和設定；其他每一區在各自的那一格收起來


def _change_lines(db, limit, chars=40, owner=None, shown=""):
    """她最近改了自己什麼（改變帳 actor=her）。「現在在做什麼」是狀態不是改變、交接便條整張已經在會話開頭：帳照記，
    這裡不列；興趣的舊列是程式數篇數記的，也不列。已經被退回的不算（_rollback_lines 會說退回了）。
    心情事件是跟某個人的：別人的那幾件不放進主人的會話。
    這裡直接寫出她記的那句話，所以 standby 開著時只留 STANDBY_OK（他區、心事、想法那時候各自那一格都不列）。
    shown：前面幾格已經寫出來的字；同一句不再說一次。"""
    try:
        rows = db.execute("SELECT id, at, system, item, diff, after FROM self_change_log WHERE actor='her' "
                          "AND system NOT IN ('doing', 'handoff', 'interest') ORDER BY id DESC LIMIT ?", (limit * 5,)).fetchall()
        if any(row[2] not in STANDBY_OK for row in rows) and _care_standby(owner, "xl_idle._change_lines"):
            rows = db.execute("SELECT id, at, system, item, diff, after FROM self_change_log WHERE actor='her' "
                              f"AND system IN ({','.join('?' * len(STANDBY_OK))}) ORDER BY id DESC LIMIT ?",
                              (*STANDBY_OK, limit * 5)).fetchall()
    except sqlite3.Error:
        return []
    import xl_selfchange  # noqa: PLC0415
    out, dead = [], xl_selfchange.rolled_back(db)
    for row_id, at, system, item, diff, after in rows:
        if row_id in dead:
            continue
        if system == "mood":
            text = _mood_change(item, after, owner)
            if text is None:
                continue
        elif system == "cabinet":
            import xl_cabinet  # noqa: PLC0415
            text = xl_cabinet.change_text(after)
        elif system == "selfmem" and str(item).startswith("inner_self:"):
            text = _said_change(after)
        elif system == "persona":
            text = _persona_change(db, item, after)
        elif system == "mind":
            text = _mind_change(db, item, after)
        elif system == "setting":
            import xl_want  # noqa: PLC0415
            text = f"{xl_want.change_label(item)}：{diff}"
        else:
            text = _row_text(after) or f"{item}：{diff}"
        if text and text in shown:
            continue
        out.append(_clip(f"{_dt(at):%m/%d} 改了{SYSTEM_LABELS.get(system, system)}・{text}", chars))
        if len(out) >= limit:
            break
    return out


def _mind_change(db, item, after):
    """心事的帳：新的一筆存整件事，改狀態的只存狀態，內容從那一列找（xl_mind#id）。"""
    import xl_mind  # noqa: PLC0415
    try:
        value = json.loads(after or "{}")
        what = value.get("what") or db.execute("SELECT what FROM xl_mind WHERE id=?",
                                               (int(str(item).rpartition("#")[2]),)).fetchone()[0]
    except (AttributeError, TypeError, ValueError, sqlite3.Error):
        return ""
    state = xl_mind._STATE_WORD.get(value.get("state"), "")  # noqa: SLF001
    return f"{state}：{what}".lstrip("：")


def _row_text(after):
    """我們／對他的認識／想通的連結：帳裡存的是重放用的整列，這裡只拿她寫的那句；沒有就空的。"""
    try:
        value = json.loads(after or "{}")
        row = value if "text" in value else (value.get("rows") or [{}])[0]
        return str(row.get("text") or row.get("why") or "")
    except (AttributeError, IndexError, TypeError, ValueError):
        return ""


def _said_change(after):
    """她改變想法的那一句（line_inner.add_fact；帳裡是第三人稱「夥伴…」，這裡換成我）。"""
    try:
        said = json.loads(after or '""')
    except ValueError:
        said = ""
    return her_name.as_me(said if isinstance(said, str) else "")


def _mood_change(item, after, owner=None):
    """心情帳列：帳裡存的是重放用的完整列，這裡只講「哪件事、我怎麼處理／收尾到哪」；
    不帶她上次的判斷（view），避免回音室。不是 owner 的事件回 None（不列）；讀不懂的列不列。"""
    try:
        rows = (json.loads(after or "{}") or {}).get("rows") or []
    except (TypeError, ValueError, AttributeError):
        rows = []
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return None  # 搬家（migrate）一次好幾件、或退回：不是她這幾天自己改的單件事
    row = rows[0]
    if owner is not None and str(row.get("sender", "")) != str(owner):
        return None
    kind = str(item).split(":", 1)[0]
    tail = row.get("closure") if kind == "closure" else (row.get("handling") or row.get("closure"))
    return f"{row.get('what', '')}：{tail or ''}".rstrip("：")


def _rollback_lines(db, now, days=3):
    """最近那一次退回；退回又被拿回來的，說拿回來了（不然她會以為自己改的還是不算數）。"""
    try:
        rows = db.execute("SELECT id, at, system, rollback_of FROM self_change_log "
                          "WHERE rollback_of NOT IN ('', '[]') ORDER BY id DESC").fetchall()
    except sqlite3.Error:
        return []
    if not rows or rows[0][1] < _now(now) - days * 86400:
        return []
    last = rows[0][1]  # 一次退回會一個系統寫一列；同一次的合成一句
    latest = [row for row in reversed(rows) if last - row[1] < 60]
    earlier = {row[0] for row in rows}
    names = "、".join(dict.fromkeys(SYSTEM_LABELS.get(row[2], row[2]) for row in latest))
    if any(earlier & set(json.loads(row[3])) for row in latest):
        return [f"{_dt(last):%m/%d} 我的{names}之前被退回過，後來又拿回來了，現在的樣子是算數的"]
    return [f"{_dt(last):%m/%d} 我的{names}被退回到之前的樣子，那之後改的不算數了"]


def _alias_lines(db):
    try:
        n = db.execute("SELECT COUNT(*) FROM alias_suggest WHERE state='open'").fetchone()[0]
    except sqlite3.Error:
        return []
    return [f"有 {n} 組名字對應（他講的叫法→我記的叫法）還沒決定，要不要用 name_map 自己決定"] if n else []


def _hush_lines(db, owner, stamp):
    try:
        import line_cooldown  # noqa: PLC0415
        return line_cooldown.fact_lines(line_cooldown.facts(db, line_cooldown.senders_for(db, owner), stamp))
    except Exception:  # noqa: BLE001 - 讀不到就這次不帶
        return []


def _new_since(db):
    """「上次之後」從哪裡算起：上一次好好醒完的那次（出錯的、這次剛開始的都不算）；從沒醒過就回 0。"""
    row = db.execute(f"SELECT MAX(at) FROM xl_wake_runs WHERE finished IS NOT NULL AND {NOT_ERROR}").fetchone()
    return float(row[0] or 0.0)


def _last_did(db, stamp):
    """上一次醒來真的做了什麼。那次她自己寫的不抄：抄了她會照同樣的句子再寫一次。"""
    row = db.execute("SELECT at, families FROM xl_wake_runs WHERE finished IS NOT NULL AND outcome IN ('did', 'view') "
                     "AND at<=? ORDER BY at DESC LIMIT 1", (stamp,)).fetchone()
    names = "、".join(FAMILY_LABELS.get(f, f) for f in json.loads(row[1] or "[]")) if row else ""
    return f"我{_said_at(row[0], stamp)}醒來：{names}" if names else ""


def _new_lines(db, owner, stamp, since, care, talked=False):
    """上次之後的新事：發生過的事，一件一行；沒有就沒有這一段。talked＝已經帶了剛聊的原話，不再說一次「他跟我說過話」。"""
    out = []
    pet = pet_event(db, stamp)
    if pet:
        out.append(f"{pet['what']}（{_ago(stamp - float(pet['at']))}）")
    try:
        import discord_human  # noqa: PLC0415
        reacted = discord_human.reaction_facts(db, owner, stamp)
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        reacted = []
    try:
        import pet_touch  # noqa: PLC0415
        touched = pet_touch.facts(db, owner, stamp)
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        touched = []
    try:
        import his_acts  # noqa: PLC0415 - 他對她做的別的事，醒來時說一次
        out += his_acts.facts(db, owner, stamp)
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("his acts unreadable", exc_info=True)
    try:
        import app_facts  # noqa: PLC0415
        out += app_facts.facts(db, stamp, idle=True)
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("app facts unreadable", exc_info=True)
    try:
        import app_phone  # noqa: PLC0415
        out += app_phone.facts(db, stamp, owner, idle=True)
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("phone facts unreadable", exc_info=True)
    out += [x for _t, x in once_lines(db, [("他按的表情", x) for x in reacted] + [("他碰了我", x) for x in touched])]
    try:
        import last_heard  # noqa: PLC0415
        last = last_heard.last_any(db, owner, stamp)
    except Exception:  # noqa: BLE001
        last = None
    if last and float(last) > since and not talked:
        out.append(f"他 {_ago(stamp - float(last))}跟我說過話")
    out += [f"他傳給我的連結（我還沒看）：{r[0]}" for r in db.execute(
        "SELECT url FROM xl_shared_links WHERE read_at IS NULL AND at>? AND at>=? ORDER BY at DESC LIMIT 5",
        (since, stamp - 3 * 86400))]
    out += [c["line"] for c in sorted(care, key=lambda c: -c["at"]) if c["ref"].startswith("bond:") and c["at"] > (since or stamp - 86400)][:3]
    return out + list(left_facts(db).values())


MINE, HIS = ("want", "plan", "worry"), ("promise", "ask", "care", "heard")  # 種類是她記的時候自己選的；heard＝聊天提過、她還沒決定的（xl_mind.HEARD）


def _on_hand(db, owner, stamp, skip=None):
    """手上的事：還開著的輪流擺幾件（幾件＝設定頁 mind_scene_max，每小時換一批），每件一行附事實；做哪件、做不做由她看著挑。
    我上次寫著在做的那句跟著它那一件一起輪（mind_line 附在那一行），不每次都釘在這裡；沒連著哪一件、之後也沒做別的，才單獨寫一行。skip＝這次已經列過的那件。"""
    doing = last_thing(db, stamp)
    try:
        import xl_mind  # noqa: PLC0415
        opened = xl_mind.active(db, owner, limit=xl_mind.EVERY, now=stamp, every=xl_mind.WAKE_TURN)
        rows = [r for r in opened if r["id"] != skip and not (r["state"] == "later" and r["due_at"] and r["due_at"] > stamp)]  # 說好晚點再看的，時間到才會出現
        shown = rows[:int(xl_mind.setting(db, owner, "mind_scene_max"))]
        out = [mind_line(db, r, stamp, 80, last_chars=60, why_chars=60) for r in shown]
        if doing["of"] == "said" and not doing["source_ref"]:
            out.append(f"我最近做的：{doing_line(db, stamp)}")
        left = len(rows) - len(shown)
        return out + ([f"另外還有 {left} 件，mind_note 的 list 看得到全部"] if left else [])
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("things on hand skipped", exc_info=True)
        return []


CODE_ID = re.compile(r"(?<![0-9A-Za-z])(?:(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}|[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-?\d[A-Z0-9-]*)(?![0-9A-Za-z])")
CIRCLE_N = 3                   # 一天裡幾次醒來都寫到同一個編號，才說一句


def circling(db, stamp):
    """同一個編號（提交、工單、型號這種，只比對字面、不猜意思）這一天在幾次醒來的話裡出現過：只說次數和時間，不擋、不建議。"""
    seen, total = {}, 0
    for at, note in db.execute(f"SELECT at, note FROM xl_wake_runs WHERE at>=? AND at<? AND finished IS NOT NULL AND {NOT_ERROR} "
                               "ORDER BY at", (stamp - 86400, stamp)):
        total += 1
        for code in set(CODE_ID.findall(str(note or ""))):
            if len(code) >= 5:
                seen.setdefault(code, []).append(float(at))
    top = max(seen, key=lambda c: (len(seen[c]), seen[c][-1], len(c)), default="")
    if len(seen.get(top) or ()) < CIRCLE_N:
        return []
    return [f"我這一天醒來 {total} 次，有 {len(seen[top])} 次寫的都是 {top}（" + "、".join(_said_at(at, stamp) for at in seen[top][-6:]) + "）"]


# 她自己可以用、但很容易忘記有的：(怎麼說, 工具, 這段時間用過幾次)
OWN_TOOLS = (
    ("記心情", "mood_note", "SELECT count(*) FROM mood_event_log WHERE actor='her' AND at>=?"),
    ("貼日常頻道", "post_daily", "SELECT count(*) FROM xl_idle_acts WHERE kind='post' AND at>=?"),
    ("改我自己的樣子", "who_i_am", "SELECT count(*) FROM self_change_log WHERE system='persona' AND actor='her' AND at>=?"),
    ("放下不想做的事", "mind_note 的 drop", "SELECT count(*) FROM her_log WHERE kind='dropped' AND actor='her' AND at>=?"),
    ("整理記憶", "tidy", "SELECT count(*) FROM tidy_log WHERE what<>'told' AND at>=?"),
)


def own_counts(db, archive=None, now=None, days=7):
    """[(怎麼說, 工具, 次數)]：這幾天她自己用過幾次。帳還沒建起來＝沒用過；整理記憶的帳在封存庫，沒給就不列。"""
    since, out = _now(now) - days * 86400, []
    for name, tool, sql in OWN_TOOLS:
        source = archive if tool == "tidy" else db
        if source is None:
            continue
        try:
            n = source.execute(sql, (since,)).fetchone()[0]
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                LOG.warning("own tool count skipped (%s)", tool)
                continue
            n = 0
        out.append((name, tool, int(n or 0)))
    return out


def day_lines(db, archive=None, now=None, *, spent=None, floor=None):
    """一天說一次的兩件事實：這七天她沒用過哪些自己的東西；昨天的生活用了多少、他每天至少留多少。用不用都是她決定。"""
    unused = [f"{name}（{tool}）" for name, tool, n in own_counts(db, archive, now) if not n]
    out = [f"這七天我一次都沒用過的：{'、'.join(unused)}"] if unused else []
    if floor and spent is not None and spent < floor:
        out.append(f"昨天我自己的生活用了 US${spent:.2f}；他每天至少留 US${floor:.2f} 給我")
    return out


def _slept(db, owner, stamp):
    """上次睡覺是幾點到幾點（一天內的才說）。"""
    try:
        import xl_life  # noqa: PLC0415
        last = xl_life._last_sleep(db, owner)  # noqa: SLF001
        return xl_life.sleep_line(db, owner, stamp) if last and stamp - last["until"] < 86400 else ""
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("sleep line skipped", exc_info=True)
        return ""


def set_occasions(db, texts, now=None):
    """今天是他記過的哪些日子（生日、紀念日）：line_care 每天對一次日期，這裡只留原文。"""
    init(db)
    day = _dt(_now(now)).strftime("%Y-%m-%d")
    state_set(db, "occasions", json.dumps({"day": day, "texts": [str(t) for t in texts]}, ensure_ascii=False) if texts else "")


def occasions(db, now=None):
    """今天的日子一件一行；過了那天就沒有。"""
    try:
        data = json.loads(state_get(db, "occasions") or "{}")
    except ValueError:
        return []
    if data.get("day") != _dt(_now(now)).strftime("%Y-%m-%d"):
        return []
    return [f"今天是這件事的日子：{_clip(text, 60)}" for text in data.get("texts") or []]


def wake_facts(db, owner, now=None, *, due=(), screen=(), unwritten=(), mirror=None, tidy=None, held_acts=(), daily=(), spent="", mine=None):
    """醒來時交給她的事實：現在幾點、上次留的話、上次之後的新事、他在等的和到期的、手上的幾件事，
    加上他說過別提的。花費、次數、被擋、被退回和其他的在 more_facts（my_log kind=life），她想看才看。
    due＝到期的事、screen＝剛滑到還沒看的畫面、unwritten＝還沒寫的回顧（都是 line_idle 給，已經寫成一行一件）、
    mirror＝回頭看到的一件（xl_mirror.pick）。tidy＝她記著的幾對很像、幾條太長（xl_tidy.pick）。放在 user 訊息（不進快取前綴）。
    剛滑到的放在上次留的話前面：畫面這次就關，留的話多半是給之後那次的，放前面她就照著做、不看畫面。daily＝day_lines。
    mine＝寫的我和最近的我（self_view.pick）。"""
    init(db)
    stamp = _now(now)
    dt = _dt(stamp)
    import xl_calendar  # noqa: PLC0415  今天／明天放假或補班（沒有 CSV 就是空字串）
    left, did = plan_line(db, owner, stamp), _last_did(db, stamp)
    broke = {"": "", "long": "那次做到一半，對話太長先停在那裡，換了新的一段；後面還沒做"}.get(
        state_get(db, "gave_way") or "", "那次做到一半他傳訊息來，我就先停下來回他了，後面還沒做")
    care = care_items(db, owner, stamp, 50, where="xl_idle.wake_facts")
    waits = [f"我說「{w['what']}」，他在等，{_ago(w['waited_min'] * 60)}說的" for w in due_waits(db, stamp)]
    dates = [c["line"] for c in care if c["day"] is not None and abs((c["day"] - dt.date()).days) <= 1][:3]
    thing = _on_hand(db, owner, stamp, (mirror or {}).get("id"))
    since = _new_since(db)
    talk, seen, work, extra = _shared(db, owner, since, stamp)
    held = holding(db, owner)
    told = state_get(db, "hold_told") == str(held)  # 還沒回來這件事說過一次就好，沒變化不用每次醒來再說
    hold = [f"他說等他回來再說：我{_said_at(held, stamp)}記的，先不主動找他" + ("" if told else "；他到現在還沒傳訊息來")] if held else []
    if held and not told:
        state_set(db, "hold_told", held)
    plan = next_plan(db, owner)
    slept = "" if plan and plan["sleep"] else _slept(db, owner, stamp)  # 剛睡醒的那次，上次留的話裡就有
    import self_view  # noqa: PLC0415
    import her_now  # noqa: PLC0415
    me = her_now.lines(db, owner, stamp, ids=True)
    tidied, listed = self_view.tidied(db, owner, since, stamp)
    new = [x for x in _new_lines(db, owner, stamp, since, [c for c in care if c["ref"] not in {f"bond:{i}" for i in listed}], talked=bool(talk))
           if x not in dates and not any(x in line for line in thing)]
    scroll = _scroll_lines(db, owner, stamp)
    return fit([
        ("現在", [f"現在 {dt:%Y/%m/%d}（{_weekday(dt)}）{_said_at(stamp, stamp)}（{dt:%H:%M}）" + xl_calendar.suffix(stamp), *([slept] if slept else []), *hold]),
        *([("剛滑到的", list(screen))] if screen else []),
        ("我上次留給自己的話" if left else "我上次醒來", [x for x in (left, did, broke) if x] + circling(db, stamp)),
        (her_now.HEAD, me),  # 放在滑多少、要做什麼的前面：擺在後面時她每次都先照數字和清單走
        ("他在等的和到期的", [*waits, *due, *occasions(db, stamp), *dates]),  # 到期的放前面：事實一長也不會先被折掉
        ("沒送出去的", held_lines(held_acts, stamp)),
        ("回頭看", [mirror["line"]] if mirror else []),
        ("我最近滑到的", [] if screen else _feed_lines(db, stamp)),
        ("滑 IG 和脆", scroll),
        ("我今天的花費", [spent] if spent else []),
        ("我還沒寫的", list(unwritten)),
        ("我的記憶", list(tidy["lines"]) if tidy else []),
        ("上次醒來之後我們聊的", talk),
        ("上次聊完記下的", tidied),
        ("我們上次聊的（我上次醒來之前）", seen),  # 每次醒來是新的一段對話，之前那次醒來看過的這次不會記得
        ("我幫他做的事", work),
        ("他說過別提的", _hush_lines(db, owner, stamp)),
        ("上次之後的新事", new),
        ("我手上的事", thing),
        ("寫的我和最近的我", list(mine["lines"]) if mine else []),
        ("我自己的東西", list(daily)),
    ], FACT_BUDGET - TALK_BUDGET + extra + max(0, sum(map(len, screen)) - 300) + sum(map(len, daily)) + sum(map(len, scroll)) + len(spent)
       + sum(map(len, tidied)) + sum(map(len, thing)) + sum(map(len, me)) + sum(map(len, mine["lines"] if mine else ()))
       + sum(map(len, tidy["lines"] if tidy else ())))  # 要整理的整段看得到，也不把別的擠掉


def _scroll_lines(db, owner, stamp):
    """她自己滑 IG、脆的事實：他交代的每天的事、今天做到哪、滑到哪、昨天（那天第一次醒來才說）。來源關著就不提。"""
    try:
        import social_scroll  # noqa: PLC0415
        told = state_get(db, "day_told") == _dt(stamp).strftime("%Y-%m-%d")
        import social_self  # noqa: PLC0415
        return [*social_scroll.lines(db, stamp, owner, yesterday=not told, standard=not told), *social_self.lines(db, owner, stamp)] if social_now(db, owner, stamp)["open"] else []
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("scroll facts skipped", exc_info=True)
        return []


def _shared(db, owner, since, stamp):
    """上次醒來之後他和她聊的原話、她幫他做的事做到哪（xl_shared，設定頁可關）→ (原話, 更早那次的最後幾句, 做的事, 原話上限幾字)。
    上次醒來之後沒聊，就帶再上一次聊的最後幾句（四分之一的字數）。"""
    try:
        import xl_shared  # noqa: PLC0415 - xl_shared 也 import 這裡
        budget = xl_shared.chars(db, owner, "ob_wake_talk_chars")
        if not budget:
            return [], [], [], 0
        oldest = stamp - xl_shared.WAKE_DAYS * 86400
        start = max(since, oldest)
        if xl_shared.one_talk(db, owner):  # 接在同一段對話：聊過的就在前面，不用再抄一次
            return [], [], [row.text for row in xl_shared.work(db, owner, start, stamp)], 0
        talk = xl_shared.talk_lines(xl_shared.talk(db, owner, start, stamp), stamp, budget)
        seen = [] if talk else xl_shared.talk_lines(xl_shared.talk(db, owner, oldest, start), stamp, budget // 4)
        return (talk, seen, [row.text for row in xl_shared.work(db, owner, start, stamp)], budget)
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("shared talk skipped", exc_info=True)
        return [], [], [], 0


def more_facts(db, owner, now=None, query=""):
    """我自己現在的狀況（my_log kind=life）：以前每次醒來都塞給她的那些，現在她想看才看。
    query：只看標題或內容有這幾個字的段。只有事實和計數。"""
    init(db)
    stamp = _now(now)
    if _care_standby(owner, "xl_idle.more_facts"):
        return "現在先不看這一頁，等一下再看。"
    import her_now  # noqa: PLC0415
    import line_mood  # noqa: PLC0415  # 只有事實、不帶上次的判斷
    import xl_want  # noqa: PLC0415
    care = care_items(db, owner, stamp, CARE_WAKE, where="xl_idle.more_facts")
    sent, answered = today_invites(db, stamp)
    hour, day = sent_counts(db, stamp)
    spend = state_get(db, "spend_line")
    plan = plan_line(db, owner, stamp, full=True)
    sections = [
        ("我排好的下一次醒來", [plan] if plan else []),
        ("我的生活花費", [spend] if spend else []),
        ("我今天做了什麼", _today_lines(db, owner, stamp)),
        ("最近看過的", _read_lines(db, stamp)),
        ("滑 IG 和 Threads（脆）", social_now(db, owner, stamp)["lines"]),  # 社群的事實照帶；文章和影片她自己想上網才看
        *_liked_lines(db, stamp),
        ("他傳給我的連結（我還沒看）", unread_links(db, now=stamp)),
        ("現在的我", her_now.lines(db, owner, stamp)),
        ("我心裡還沒收尾的事", [x[2:] if x.startswith("- ") else x
                        for x in line_mood.inject(db, owner, stamp, where="wake").splitlines()]),
        ("我手上還沒做完的事", _mind_lines(db, owner, 5, stamp=stamp)),
        ("我在意的事", [c["line"] for c in care]),
        ("我們說好的、他的事", _bond_lines(db, owner, stamp, 5, skip=_shown_bond(care))),  # 和聊天同一份；上一格已列全文的不重複
        *_view_lines(db, owner, stamp, 2, 3),
        ("我想跟他要的", xl_want.lines(db, owner, 5)),
        ("我最近的重複", [f"最近 {total} 次醒來有 {n} 次{'' if label.startswith('在') else '在'}{label}" for label, n, total in repetition(db)[:2]]),
        ("找他的結果", [*(invite_line(i, stamp) for i in invites(db, 5)),
                   f"今天我主動找他 {sent} 次、他回了 {answered} 次；今天主動說出口 {day} 則"]),
    ]
    sections += [
        ("我最近改了自己什麼", _persona_week(db, stamp) + _change_lines(
            db, 3, owner=owner, shown="\n".join(line for _title, lines in sections for line in lines))),
        ("被擋下的事", [f"{b['topic'] or b['rule']}（{_ago(stamp - b['at'])}）" for b in blocks(db, stamp - 86400)]),
        ("被退回的事", _rollback_lines(db, stamp)),
        ("等我決定的", _alias_lines(db)),
    ]
    word = str(query or "").strip().lower()
    kept = [(title, lines) for title, lines in sections if lines and (not word or word in "\n".join([title, *lines]).lower())]
    return fit(kept, 10 ** 6) or (f"現在的狀況裡沒有「{query}」。" if word else "現在沒有什麼特別的。")


def _liked_lines(db, stamp):
    """這 30 天看得比較多的主題（篇數、天數），和以前看過、這陣子沒再看的。只有數字：喜不喜歡由她自己說。"""
    try:
        import line_ownlife  # noqa: PLC0415
        likes = line_ownlife.life_recall(db, "", _dt(stamp), intent="interests", limit=1)["interests"]
    except sqlite3.Error:
        return []
    return [(title, ["、".join(likes[key])] if likes[key] else [])
            for title, key in (("這 30 天我看得比較多的", "active"), ("以前看過、這陣子沒再看的", "past"))]


def _has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _feed_lines(db, stamp):
    """最近一次滑到什麼、自己的反應。"""
    try:
        import social_look  # noqa: PLC0415
        line = social_look.chat_line(db, stamp)
        return [line] if line else []
    except Exception:  # noqa: BLE001 - 少一格事實，其他照常
        LOG.warning("feed line skipped", exc_info=True)
        return []


def _did_lines(db, owner, stamp):
    """最近半天自己滑的時候做了什麼（讚、收藏、追蹤）和滑到哪；聊天的她跟醒來的她知道的一樣。"""
    try:
        import social_scroll  # noqa: PLC0415
        import social_self  # noqa: PLC0415
        return [line for line in (social_scroll.lately(db, owner, stamp), social_scroll.place(db), *social_self.lines(db, owner, stamp)) if line]
    except Exception:  # noqa: BLE001 - 少一格事實，照常聊
        LOG.warning("scroll line skipped", exc_info=True)
        return []


def _daily_scroll(db, owner, stamp):
    """聊天時的那兩句：他交代的每天的事、今天做到哪（滑到哪在 _did_lines）。"""
    try:
        import social_scroll  # noqa: PLC0415
        return social_scroll.lines(db, stamp, owner, yesterday=False, spot=False) if social_now(db, owner, stamp)["open"] else []
    except Exception:  # noqa: BLE001 - 少一格事實，照常聊
        LOG.warning("daily scroll line skipped", exc_info=True)
        return []


def scroll_today(db, owner, now=None):
    """定下次醒來時附的事實：今天滑了幾輪、兩邊各差幾則。來源關著或他沒交代就空字串。"""
    stamp = _now(now)
    try:
        import social_scroll  # noqa: PLC0415
        return social_scroll.today(db, stamp, owner) if social_now(db, owner, stamp)["open"] else ""
    except Exception:  # noqa: BLE001 - 少一句，時間照定
        LOG.warning("scroll count skipped", exc_info=True)
        return ""


def chat_facts(db, owner, now=None, woke_before=None, used=None):
    """聊天開頭「她自己的事」裡新增的幾列：現在在做什麼（全文）、邀約最近 1 筆、最近改了自己 2 筆、
    被擋下最近 1 筆、上次聊天之後她醒來想的、這兩天讀的網頁讀到哪裡、她在意他的事 3 項。今天做了什麼／心事／心情由 xl_host 原本的【關於我自己】帶。"""
    stamp = _now(now)
    sections = []
    doing = doing_line(db, stamp)
    if doing:
        sections.append(("我現在在做的" if last_thing(db, stamp)["live"] else "我最近做的", [doing]))
    plan = next_plan(db, owner)
    if plan and (plan["note"] or plan["due"] > stamp):
        sections.append(("我自己排的下一次", [
            (f"{'睡到' if plan['sleep'] else ''}{_said_at(plan['due'], stamp)}{'' if plan['sleep'] else '醒來'}"
             if plan["timed"] and plan["due"] > stamp else "下次醒來")
            + (f"，留給那時的話（{_which_time(db, plan['at'], stamp)}寫的）：「{_clip(plan['note'], 120)}」" if plan["note"] else "")]))
    thought = []
    try:
        import xl_shared  # noqa: PLC0415 - xl_shared 也 import 這裡
        thought = xl_shared.wake_lines(db, owner, stamp, xl_shared.chars(db, owner, "ob_chat_wake_chars"), woke_before, used)
    except Exception:  # noqa: BLE001 - 少一格事實，照常聊
        LOG.warning("wake thoughts skipped", exc_info=True)
    if thought:
        sections.append(("我醒來時想的", thought))
    sections.append(("我最近滑到的", _feed_lines(db, stamp) + _did_lines(db, owner, stamp)))
    daily = _daily_scroll(db, owner, stamp)
    sections.append(("滑 IG 和脆", daily))
    sections.append(("今天的日子", occasions(db, stamp)))
    sections.append(("我這兩天讀的網頁", _page_lines(db, stamp)))
    sections.append(("我在意的事", care_lines(db, owner, stamp, CARE_CHAT, chars=40, where="xl_idle.chat_facts", every=86400)))
    sections += _view_lines(db, owner, stamp, 1, 2)
    last = invites(db, 1)
    if last:
        sections.append(("我上次找他", [invite_line(last[0], stamp)]))
    import xl_want  # noqa: PLC0415
    if not _care_standby(owner, "xl_idle.want"):
        sections.append(("我想跟他要的", xl_want.lines(db, owner)))
    sections.append(("我最近改了自己什麼", _persona_week(db, stamp) + _change_lines(db, 2, owner=owner)))
    sections.append(("被退回的事", _rollback_lines(db, stamp)))
    got = blocks(db, stamp - 86400, 1)
    if got:
        sections.append(("剛被擋下的", [got[0]["topic"] or got[0]["rule"]]))
    return fit(sections, CHAT_BUDGET + sum(len(x) + 3 for x in (*thought, *daily)))  # 醒來想的另外算，不擠掉原本的幾列


# ---------- 醒來的提示詞（給她的話；只放事實） ----------
WAKE_NOTE = Path(__file__).resolve().parents[1] / "persona-wake-note.md"


def wake_note(db=None, owner=""):
    """自己一個人的時候是怎麼回事：聊天那份人設沒有的才寫在這裡，一段對話只說一次。讀不到就不帶。"""
    import her_social  # noqa: PLC0415
    try:
        text = WAKE_NOTE.read_text(encoding="utf-8").strip()
        return text if db is None or her_social.has(db, owner) else her_social.without(text)
    except OSError:
        LOG.warning("wake note unreadable", exc_info=True)
        return ""


def wake_prompt(facts, kind="wake", *, one_talk=False):
    """one_talk：接在和他聊的同一段對話裡，開頭要說清楚這不是他說的。"""
    if str(facts).startswith(ASK_HEAD):
        return facts
    lead = "（沒有人跟你說話，你剛醒過來。下面是現在的事實；做事就用你的工具，想跟他說話用 say_to_him。）"
    if kind == "diary":
        lead = ("（一天快結束了，沒有人跟你說話。要不要整理今天的日記、寫多寫少、寫成什麼樣子，都隨你；"
                "用 diary 工具看今天寫了什麼，my_log 的 life 看今天做過什麼。）")
    if one_talk:
        lead = "（附註，不是他說的話。" + lead[1:]
    return f"{lead}\n\n{facts}"

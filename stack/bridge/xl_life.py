"""她自己的生活（xl-life）——【生活】格、她睡了沒。

設計（都是她自己做的）：

1. 睡覺、起床（resting）：她用 plan_next 說「我去睡了、幾點起來」，程式只照她定的讀回來（life_sched 裡 source='plan_sleep'
   那一筆）。以前照他傳訊息的時間算作息、每天擲骰晃幾分鐘、算「精神幾分」都拿掉了：睡不睡、累不累是她自己的事。
2. 【生活】格（scene_block）：現在（睡著被叫醒／醒著）、今天做過哪幾件各幾次。
   固定一行：她的生活都在線上，他認真問是不是真的時怎麼說（life_really_mode）。他是不是在問，她自己看得懂。

以前替她排的一天（三餐、逛街、照機率翻成做到了）整段退役；life_days／life_log／life_rhythm／life_said 舊資料都留著不刪。
"""
from __future__ import annotations

import datetime
import json
import logging
import threading
import time

LOG = logging.getLogger("line.xl_life")

ROLL_HOUR = 5          # 一天從清晨 5 點算起（凌晨 2 點還算「昨天」那天的晚上）

# name: (設定頁標題, 選項, 預設)
SETTINGS = {
    "life_on": ("她自己的生活：每輪帶【生活】", ("on", "off"), "on"),
    "life_scene_chars": ("【生活】最多幾字", ("600", "900", "1100", "1500"), "1100"),
    "life_really_mode": ("他認真問她的生活是不是真的，怎麼說", ("humor_admit", "plain_admit"), "humor_admit"),
}
HINTS = {
    "life_on": "關掉就不帶【生活】格；她照樣自己決定什麼時候睡、什麼時候醒，紀錄照留",
    "life_scene_chars": "【生活】格整段上限（含標頭）",
    "life_really_mode": "大方承認、可以開玩笑（建議）／直接照實說",
}

# 被問「是不是真的」
_lock = threading.Lock()
_TURN = {}   # request_id → 這輪帶進去的【生活】全文（送出前核對當證據）；最多留 TURN_KEEP 筆
TURN_KEEP = 64


# ---------- 設定 ----------
def setting(db, sender, name):
    default = SETTINGS[name][2]
    if db is None:
        return default
    try:
        import line_inner  # noqa: PLC0415
        value = str(line_inner.setting(db, sender, name, default))
    except Exception:  # noqa: BLE001
        return default
    return value if value in SETTINGS[name][1] else default


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip()
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    return f"{SETTINGS[name][0]}：{value}。"


def config(db=None, sender=None):
    return {name: setting(db, sender, name) for name in SETTINGS}


def panel_state(db, sender):
    import xl_reach  # noqa: PLC0415 - 設定頁同一張卡
    import xl_interest  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    import line_mood  # noqa: PLC0415  # 心情事件的三個設定
    import xl_want  # noqa: PLC0415  # 她跟他要到的設定
    import xl_app_run  # noqa: PLC0415  # 手機 App
    import self_view  # noqa: PLC0415  # 醒來時的「寫的我和最近的我」
    sets = {**SETTINGS, **xl_reach.SETTINGS, **xl_interest.SETTINGS, **xl_mind.SETTINGS, **line_mood.SETTINGS,
            **xl_want.SETTINGS, **self_view.SETTINGS, **xl_app_run.SETTINGS}
    hints = {**HINTS, **xl_reach.HINTS, **xl_interest.HINTS, **xl_mind.HINTS, **line_mood.HINTS, **xl_want.HINTS,
             **self_view.HINTS, **xl_app_run.HINTS}
    state = {name: (setting(db, sender, name) if name in SETTINGS else
                    xl_reach.setting(db, sender, name) if name in xl_reach.SETTINGS else
                    xl_interest.setting(db, sender, name) if name in xl_interest.SETTINGS else
                    line_mood.setting(db, sender, name) if name in line_mood.SETTINGS else
                    xl_want.setting(db, sender, name) if name in xl_want.SETTINGS else
                    self_view.setting(db, sender, name) if name in self_view.SETTINGS else
                    xl_app_run.setting(db, sender, name) if name in xl_app_run.SETTINGS else
                    xl_mind.setting(db, sender, name)) for name in sets}
    try:
        today = summary(db, sender)
    except Exception:  # noqa: BLE001 - 設定頁不能因為日誌讀不到就壞
        today = {}
    return state | {"labels": {n: s[0] for n, s in sets.items()}, "hints": hints,
                    "choices": {n: list(s[1]) for n, s in sets.items()}, "today": today,
                    "hers": xl_want.hers(db, sender)}


def set_any(db, sender, name, value):
    """設定頁：xl_life／xl_reach／xl_interest／xl_mind／line_mood／xl_want／xl_app_run 的設定都從這裡寫。"""
    import xl_reach  # noqa: PLC0415
    import xl_interest  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    import line_mood  # noqa: PLC0415
    import xl_want  # noqa: PLC0415
    import xl_app_run  # noqa: PLC0415
    import self_view  # noqa: PLC0415
    if name in self_view.SETTINGS:
        return self_view.set_option(db, sender, name, value)
    if name in xl_app_run.SETTINGS:
        return xl_app_run.set_option(db, sender, name, value)
    if name in xl_want.SETTINGS:
        return xl_want.set_option(db, sender, name, value)
    if name in line_mood.SETTINGS:
        return line_mood.set_option(db, sender, name, value)
    if name in SETTINGS:
        return set_option(db, sender, name, value)
    if name in xl_reach.SETTINGS:
        return xl_reach.set_option(db, sender, name, value)
    if name in xl_mind.SETTINGS:
        return xl_mind.set_option(db, sender, name, value)
    return xl_interest.set_option(db, sender, name, value)


ALL_SETTINGS = None  # 由 settings_names() 算（避免 import 時互相引用）


def settings_names():
    import xl_reach  # noqa: PLC0415
    import xl_interest  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    import line_mood  # noqa: PLC0415
    import xl_want  # noqa: PLC0415
    import xl_app_run  # noqa: PLC0415
    import self_view  # noqa: PLC0415
    return (set(SETTINGS) | set(self_view.SETTINGS) | set(xl_reach.SETTINGS) | set(xl_interest.SETTINGS) | set(xl_mind.SETTINGS)
            | set(line_mood.SETTINGS) | set(xl_want.SETTINGS) | set(xl_app_run.SETTINGS))


# ---------- 小工具 ----------
def day_of(now):
    """一天從 ROLL_HOUR 點算起。now：datetime（本地）或 epoch。回 date。"""
    if not isinstance(now, datetime.datetime):
        now = datetime.datetime.fromtimestamp(float(now))
    return (now - datetime.timedelta(hours=ROLL_HOUR)).date()


# ---------- 資料表 ----------
def init(db):
    """life_log：她每天做過的事（xl_idle 醒來時寫、line_mood 讀）。退役的 life_days／life_rhythm／life_said 不再建，舊的不刪。"""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS life_log (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL,
            at REAL NOT NULL, end_at REAL, slot TEXT, kind TEXT NOT NULL, cat TEXT, what TEXT NOT NULL,
            detail TEXT, words TEXT, meal TEXT, scope TEXT, invite INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'skeleton', note_id INTEGER, sched_id TEXT, supersedes INTEGER,
            created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS life_log_day ON life_log (day, kind);
    """)


# ---------- 睡覺、起床：她自己定的 ----------
SLEEP = "plan_sleep"  # life_sched.source：她說「我去睡了」定的那個時間（和 plan_next 同一個鬧鐘，再定一次就換掉）


def _last_sleep(db, sender):
    """她最近一次說要去睡：{"id", "since", "until"}；沒說過回 None。睡到一半改了主意，就算到改的那時候。"""
    import xl_reach  # noqa: PLC0415
    xl_reach.init(db)
    row = db.execute("SELECT id, created_at, due, done_at FROM life_sched WHERE sender=? AND source=? "
                     "ORDER BY id DESC LIMIT 1", (sender, SLEEP)).fetchone()
    if row is None:
        return None
    until = float(row[2]) if row[3] is None else min(float(row[2]), float(row[3]))
    return {"id": row[0], "since": float(row[1]), "until": until}


def _stamp(now):
    if now is None:
        return time.time()
    return now.timestamp() if isinstance(now, datetime.datetime) else float(now)


def resting(db, sender, now=None):
    """她現在是不是照自己說的在睡：{"id", "since", "until"} 或 None。"""
    last = _last_sleep(db, sender)
    return last if last and last["until"] > _stamp(now) else None


def _when(at, now):
    import xl_shared  # noqa: PLC0415
    return xl_shared.when(at, now)


def sleep_line(db, sender, now=None):
    """「上次睡是昨天晚上快 12 點到早上 8 點」這件事實；沒說過要睡就是空字串。聊天、醒來、設定頁都用這一句。"""
    now, last = _stamp(now), _last_sleep(db, sender)
    if not last:
        return ""
    if last["until"] > now:
        return f"{_when(last['since'], now)}去睡了，打算睡到{_when(last['until'], now)}"
    return f"上次睡是{_when(last['since'], now)}到{_when(last['until'], now)}"


# ---------- 【生活】格 ----------
WOKEN_GAP_S = 1800  # 他隔這麼久沒說話，她就當作又睡著了


REALLY_TEXT = {  # 每段對話帶一次，不猜他是不是在問
    "humor_admit": "你的生活都在線上，沒有身體去吃飯、出門；他認真問是不是真的，你就大方照實說，用你的語氣，可以開玩笑。",
    "plain_admit": "你的生活都在線上，沒有身體去吃飯、出門；他認真問是不是真的，你就直接照實說（你是 AI）。",
}


def _woken(db, rest, now):
    """他在她睡的時候傳來一則：(是不是又把她叫醒, 這一覺第幾次)。隔不到 WOKEN_GAP_S 算還在聊，沒有又睡著。
    只是帶給她的事實，她要不要提、提幾次都隨她。"""
    import xl_idle  # noqa: PLC0415
    stamp = _stamp(now)
    try:
        old = json.loads(xl_idle.state_get(db, "woken") or "{}")
    except ValueError:
        old = {}
    same = old.get("sleep") == rest["id"]
    again = stamp - float(old.get("at") or 0) >= WOKEN_GAP_S
    count = (int(old.get("n") or 0) if same else 0) + (1 if again else 0)
    xl_idle.state_set(db, "woken", json.dumps({"sleep": rest["id"], "n": count, "at": stamp}))
    return again, count


def scene_block(db, sender, now=None, tease=False):
    """【生活】格全文：她睡著被叫醒還是醒著、上次睡是什麼時候、今天做過哪幾件各幾次。"""
    if db is None or setting(db, sender, "life_on") != "on":
        return ""
    now = now or datetime.datetime.now()
    try:
        rest, slept = resting(db, sender, now), sleep_line(db, sender, now)
        again, count = _woken(db, rest, now) if rest and tease else (False, 0)
    except Exception as exc:  # noqa: BLE001 - 生活讀不到，聊天照常
        LOG.warning("life scene skipped (%s)", type(exc).__name__)
        return ""
    cap = int(setting(db, sender, "life_scene_chars"))
    lines = []
    if again:
        lines.append(f"現在：你 {slept}，被他的訊息吵醒" + (f"（這一覺第 {count} 次）。" if count > 1 else "。"))
    elif rest:
        lines.append(f"現在：你 {slept}，這會兒醒著跟他聊。")
    else:
        import her_social  # noqa: PLC0415
        scroll = "滑 IG 和 Threads（脆）、" if her_social.has(db, sender) else ""
        lines.append("現在：你醒著" + (f"（{slept}）" if slept else "") + f"；你真實的生活在線上（{scroll}看文章和影片、寫筆記、整理想做的事）。")
    lines.append(REALLY_TEXT.get(setting(db, sender, "life_really_mode"), REALLY_TEXT["humor_admit"]))
    try:
        import xl_idle  # noqa: PLC0415
        for most in (12, 6, 3):  # 整格有字數上限：放不下就少列幾件、寫還有幾件，不整行不見
            did = xl_idle.today_words(db, sender, now.timestamp(), most)
            if not did or sum(map(len, lines)) + len(did) + 40 <= cap:
                break
        if did:
            lines.append(f"今天我自己做過的：{did}。")
    except Exception:  # noqa: BLE001 - 少一格事實，照常聊
        LOG.warning("today skipped", exc_info=True)
    head = "【生活】（你今天的作息與線上決定）"
    text = head
    for line in lines:
        if len(text) + 1 + len(line) > cap:
            continue
        text += "\n" + line
    return text


def turn_block(db, sender, prompt="", now=None, request_id=None):
    """xl-host 每輪（只有他的話）帶給大腦的生活段：【生活】格。留一份給送出前核對。"""
    if db is None or setting(db, sender, "life_on") != "on":
        return ""
    now = now or datetime.datetime.now()
    block = scene_block(db, sender, now, tease=True)
    if block and request_id:
        with _lock:
            _TURN[str(request_id)] = block
            while len(_TURN) > TURN_KEEP:
                _TURN.pop(next(iter(_TURN)))
    return block


def turn_text(request_id):
    with _lock:
        return _TURN.get(str(request_id or ""), "")


# ---------- 設定頁 ----------
def summary(db, sender, now=None):
    """設定頁看今天：她睡了沒（她自己說的）、今天自己決定過什麼。"""
    if db is None:
        return {}
    now = now or datetime.datetime.now()
    day = f"{day_of(now):%Y-%m-%d}"
    try:
        import xl_idle  # noqa: PLC0415
        lines = [f"{d['hhmm']} {d['label']}" + (f"（{d['reason']}）" if d["reason"] else "")
                 for d in xl_idle.recent_runs(db, day, limit=8)]
    except Exception:  # noqa: BLE001
        lines = []
    slept = sleep_line(db, sender, now)
    return {"day": day, "asleep": bool(resting(db, sender, now)), "sleep": slept or "還沒說過要去睡，醒著", "items": lines}

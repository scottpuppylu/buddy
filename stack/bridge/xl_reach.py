"""她答應過他的事和早上的排程。

要不要找他、說什麼、什麼時候說，都由她閒時自己決定；這裡只有資料：
- life_sched：她說過「等等跟你說」「明天提醒你」的事，到時間交給她自己處理（line_idle）。做完、改天、放下由她說
  （mind_note 或 say_to_him 帶編號），晚多久都不替她收。
- life_reach_log：以前送過哪一件的舊紀錄。
- life_morning_mode：固定早報要不要照舊。

"""
from __future__ import annotations

import datetime
import logging
import time

LOG = logging.getLogger("line.xl_reach")

SETTINGS = {
    "life_morning_mode": ("早上怎麼找他", ("rotate", "old_report", "off"), "rotate"),
}
HINTS = {
    "life_morning_mode": "rotate＝她醒來後道早安＋一件事（今天打算／剛醒／問他今天），取代固定早報；"
                         "old_report＝照舊早報；off＝都不送。右鍵天氣照舊",
}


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


def _life_on(db, sender):
    try:
        import xl_life  # noqa: PLC0415
        return xl_life.setting(db, sender, "life_on") == "on"
    except Exception:  # noqa: BLE001
        return False


# ---------- 資料表 ----------
def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS life_sched (id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL,
            kind TEXT NOT NULL, due REAL NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            nth INTEGER NOT NULL DEFAULT 0, source TEXT, created_at REAL NOT NULL, done_at REAL);
        CREATE TABLE IF NOT EXISTS life_reach_log (key TEXT PRIMARY KEY, sender TEXT NOT NULL, kind TEXT NOT NULL,
            at REAL NOT NULL, outcome TEXT NOT NULL);
    """)


def add_sched(db, sender, due, text, kind="promise", source="chat", now=None):
    """記一件答應的事（promise）或她自己的打算（own），幾件都記（沒有件數上限）。"""
    init(db)
    with db:
        sid = db.execute("INSERT INTO life_sched (sender, kind, due, text, source, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (sender, kind, float(due), str(text)[:120], source, float(now or time.time()))).lastrowid
    _follow(db, sender)
    return sid


def _follow(db, sender):
    import her_log_old  # noqa: PLC0415 - 同時進她的帳
    her_log_old.follow(db, "life_sched", owner=str(sender))


def close_sched(db, sender, source, status, now=None, *, text="", due=None):
    """這個來源（xl_mind:編號）還開著的收掉（心事帳收掉一件事時叫，xl_mind._sync_sched）。
    以前排的只寫 xl_mind、沒有編號：同一句、同一個時間的才算它的。"""
    init(db)
    with db:
        n = db.execute("UPDATE life_sched SET status=?, done_at=? WHERE sender=? AND status='open' "
                       "AND (source=? OR (source='xl_mind' AND text=? AND due=?))",
                       (status, float(now or time.time()), sender, source, str(text)[:120], due)).rowcount
    if n:
        _follow(db, sender)
    return n


def close_ids(db, sender, ids, status, now=None):
    """這幾筆排程收掉：她在 mind_note 或 say_to_him 說這件做完、改天、放下的時候叫（xl_mind._ledger_move）。"""
    if not ids:
        return 0
    init(db)
    with db:
        n = db.execute(f"UPDATE life_sched SET status=?, done_at=? WHERE sender=? AND status='open' AND id IN "
                       f"({','.join('?' * len(ids))})", (status, float(now or time.time()), sender, *map(int, ids))).rowcount
    if n:
        _follow(db, sender)
    return n


def due_sched(db, sender, now):
    """到時間、還開著的答應事項：[(id, text, late 秒數, nth)]，早到期的在前。晚多久都還在，收不收由她。"""
    init(db)
    stamp = now.timestamp()
    return [(sid, text, stamp - due, nth) for sid, text, due, nth in db.execute(
        "SELECT id, text, due, nth FROM life_sched WHERE sender=? AND status='open' AND due<=? ORDER BY due",
        (sender, stamp)).fetchall()]


# ---------- 素材 ----------


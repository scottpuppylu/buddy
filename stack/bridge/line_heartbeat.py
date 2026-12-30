"""心跳的設定、紀錄和設定頁狀態。

主動訊息的「要不要說、說什麼」改由閒時會話的她自己決定（line_idle／xl_idle，say_to_him 工具）；
舊的心跳寫手（Heartbeat.tick→write→faults）已刪、不留開關。這裡留下：
- init／log：heartbeat_log（每次主動傳了什麼，閒時跑者也寫這本）；
- panel_state：設定頁顯示今天傳了幾則、最近幾則。
要不要在半夜開口由她自己決定。
"""
import datetime
import logging

from her_name import HER
import line_deliver

LOG = logging.getLogger("line_heartbeat")
KIND = line_deliver.HEARTBEAT_KIND
PURPOSE = "reachout"
BOOK = "reachout"
KEEP_DAYS = 14          # heartbeat_log 留幾天
MARKER = f"【系統：下面這則是{HER}自己主動傳給他的（心跳）】"
OUTCOMES = {"sent": "送出", "pass": "她決定不說", "dropped": "檢查沒過，不送", "skip": "沒開口"}


def day_start(now):
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


# ---------- 資料表 ----------
def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS heartbeat_log (id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, "
               "at REAL NOT NULL, outcome TEXT NOT NULL, material TEXT, mkey TEXT, channels TEXT, text TEXT, reason TEXT)")


def log(db, sender, now, outcome, reason="", material=None, text="", channels=()):
    init(db)
    stamp = now.timestamp()
    with db:
        db.execute("DELETE FROM heartbeat_log WHERE at<?", (stamp - KEEP_DAYS * 86400,))
        db.execute("INSERT INTO heartbeat_log (sender, at, outcome, material, mkey, channels, text, reason) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (sender, stamp, outcome, (material or {}).get("kind"), (material or {}).get("key"),
                    ",".join(channels), text or "", reason or ""))


REACH_MENTIONED = "reach:mentioned"


def mode_notice(mode):
    """「主動找你」關著時，設定頁要寫清楚（其他模式一律由閒時的她自己決定要不要傳）。"""
    if mode == "off":
        return "主動找你目前是關的：閒時的她不會主動傳訊息給你（她自己的生活照過）。"
    return ""


def panel_state(db, sender, now):
    """設定頁：模式（不是心跳要說清楚）、今天各通道送了幾則、下一輪大約幾點、最近幾輪的結果。"""
    import line_reachout  # noqa: PLC0415 - 互相引用
    init(db)
    since = day_start(now)
    mode = line_reachout.setting(db, sender, "reachout")
    rows = db.execute("SELECT at, outcome, reason, text, channels FROM heartbeat_log WHERE sender=? "
                      "ORDER BY at DESC, id DESC LIMIT 8", (sender,)).fetchall()
    counts = dict(db.execute("SELECT outcome, count(*) FROM heartbeat_log WHERE sender=? AND at>=? GROUP BY outcome",
                             (sender, since)).fetchall())
    names = {"discord": "Discord", "line": "LINE", "app": "App", "web": "聊天頁"}
    return {"hb_mode": mode, "hb_modes": list(line_reachout.MODES.items()), "hb_on": mode == "heartbeat",
            "hb_notice": mode_notice(mode),
            "hb_next": "閒時的她自己決定（不規則醒來；睡覺、玩遊戲時不醒）" if mode != "off" else "",
            "hb_today": {ch: n for ch in ("discord", "app", "web")  # 聊天頁沒送過就不列
                         if (n := line_deliver.proactive_count(db, sender, ch, since, KIND)) or ch != "web"},
            "hb_rounds": {OUTCOMES[k]: counts.get(k, 0) for k in OUTCOMES},
            "hb_log": [{"at": datetime.datetime.fromtimestamp(r[0], now.tzinfo).strftime("%m/%d %H:%M"),
                        "outcome": OUTCOMES.get(r[1], r[1]), "reason": r[2] or "", "text": r[3] or "",
                        "channels": "、".join(names.get(c, c) for c in (r[4] or "").split(",") if c)}
                       for r in rows]}

"""回覆下面的 👍👎：存下這一則的問題、回答、模型和評價，之後拿來分析怎麼調夥伴。

按鈕是 LINE 快速回覆的 postback（/fb up <id>、/fb down <id>），點了用那次的回覆額度回一句，不用推播。
👎 之後再給幾顆「哪裡不好」讓他點（/fb why <id> <原因>），一樣存起來。
設定頁可選：關、每則都有。
"""
import random
import time

from her_name import HER
import line_inner
import line_menu

CHANNEL = "line"
COMMAND = "/fb"
MODES = {"off": "關", "all": "每則都有"}
DEFAULT = "all"
# 👎 的原因最多 7 個（太多就沒人點）；記憶相關的兩個（記錯或忘了、前後矛盾）是評記憶系統用的
REASONS = ("記錯或忘了", "前後矛盾", "答錯了", "沒接住我的話", f"不像{HER}", "太客套", "太長")
THANKS_UP = ("嘿嘿，被誇了 😏 記住了。", "哼，本來就很好。好啦，記住你喜歡這樣的。", "收到～這種的我多來一點。")
THANKS_DOWN = "哼…哪裡不好？點一個給我，下次改。"
THANKS_WHY = "好，記下了，下次注意 👌"


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, "
               "sender TEXT NOT NULL, at REAL NOT NULL, model TEXT, prompt TEXT NOT NULL, reply TEXT NOT NULL, "
               "rating INTEGER, reason TEXT)")
    try:  # 舊表補欄位：那一輪帶進去的記憶（之後分析「記錯或忘了」用）
        columns = {row[1] for row in db.execute("PRAGMA table_info(feedback)").fetchall()}
        if columns and "context" not in columns:
            db.execute("ALTER TABLE feedback ADD COLUMN context TEXT")
    except Exception:  # noqa: BLE001 - 測試用的假資料庫不支援 PRAGMA
        pass


def mode(db, sender):
    value = line_inner.setting(db, sender, "feedback", DEFAULT)
    return value if value in MODES else DEFAULT


def set_mode(db, sender, value):
    if value not in MODES:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, "feedback", value)
    return {"off": "回覆下面不放 👍👎 了。", "all": "每則回覆下面都會放 👍👎。"}[value]


def wanted(db, sender, prompt):
    """prompt 不看：要不要按，他自己決定。"""
    return mode(db, sender) == "all"


def record(db, sender, prompt, reply, model=None, now=None, context=""):
    """context：這一輪帶進去的「她說過的／記得你的」附註，👎「記錯或忘了」時才看得出是沒找到還是沒用上。"""
    init(db)
    with db:
        cursor = db.execute(
            "INSERT INTO feedback (channel, sender, at, model, prompt, reply, context) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (CHANNEL, sender, now or time.time(), model, str(prompt)[:2000], str(reply)[:4000],
             str(context or "")[:3000]))
        # 沒評的舊紀錄留 30 天就清掉，評過的一直留著
        db.execute("DELETE FROM feedback WHERE rating IS NULL AND at < ?", ((now or time.time()) - 30 * 86400,))
    return cursor.lastrowid


def rated(db, sender, limit=8):
    """他按過 👍👎 的真實例句，新的在前。讚和倒讚一起列、附他當時說的，
    只講發生過什麼；要不要因此改，是她自己的事。"""
    init(db)
    rows = db.execute("SELECT at, prompt, reply, rating, reason FROM feedback WHERE channel=? AND sender=? "
                      "AND rating IS NOT NULL ORDER BY at DESC, id DESC LIMIT ?", (CHANNEL, sender, int(limit))).fetchall()

    def short(text, size):
        text = " ".join(str(text or "").split())
        return text if len(text) <= size else text[:size] + "…"
    return [f"{time.strftime('%m/%d', time.localtime(at))} 他按了{'讚' if rating > 0 else '倒讚'}"
            f"{f'（{reason}）' if reason else ''}。他說：「{short(prompt, 80)}」我說：「{short(reply, 160)}」"
            for at, prompt, reply, rating, reason in rows]


def buttons(feedback_id):
    up = line_menu.postback("👍", f"{COMMAND} up {feedback_id}")
    down = line_menu.postback("👎", f"{COMMAND} down {feedback_id}")
    up["displayText"], down["displayText"] = "👍", "👎"
    return up, down


def is_command(prompt):
    """/fb 按鈕。"""
    return isinstance(prompt, str) and prompt.partition(" ")[0] == COMMAND


def handle(db, sender, prompt, rng=random):
    """回 (文字, 要附的 postback 按鈕)。"""
    init(db)
    parts = prompt.split(maxsplit=3)
    if len(parts) < 3 or parts[1] not in ("up", "down", "why") or not parts[2].isdigit():
        return "這顆按鈕過期了。", ()
    feedback_id, reason = int(parts[2]), ""
    row = db.execute("SELECT id FROM feedback WHERE id=? AND channel=? AND sender=?",
                     (feedback_id, CHANNEL, sender)).fetchone()
    if not row:
        return "這則太久了，找不到了。", ()
    with db:
        if parts[1] == "why":
            reason = parts[3].strip()[:30] if len(parts) > 3 else ""
            # 只補理由、不改評分：他先 👎 後來改按 👍，晚到的「為什麼」不能把評分改回 👎
            changed = db.execute("UPDATE feedback SET reason=? WHERE id=? AND rating=-1", (reason, feedback_id)).rowcount
        else:
            changed = db.execute("UPDATE feedback SET rating=?, reason=NULL WHERE id=?",
                                 (1 if parts[1] == "up" else -1, feedback_id)).rowcount
    if changed and (parts[1] != "why" or reason):
        import his_acts  # noqa: PLC0415
        reply = db.execute("SELECT reply FROM feedback WHERE id=?", (feedback_id,)).fetchone()[0]
        mark = {"up": "按了 👍", "down": "按了 👎", "why": f"按 👎 是因為：{reason}"}[parts[1]]
        his_acts.note(db, sender, f"對{his_acts.ME}說的「{his_acts.clip(reply)}」{mark}", time.time(), tell=True)
    if parts[1] == "why":
        return THANKS_WHY, ()
    if parts[1] == "up":
        return rng.choice(THANKS_UP), ()
    reasons = []
    for reason in REASONS:
        action = line_menu.postback(reason, f"{COMMAND} why {feedback_id} {reason}")
        action["displayText"] = reason
        reasons.append(action)
    return THANKS_DOWN, tuple(reasons)


def panel_state(db, sender, now=None):
    init(db)
    since = (now or time.time()) - 30 * 86400
    up, down = db.execute(
        "SELECT COALESCE(SUM(rating=1), 0), COALESCE(SUM(rating=-1), 0) FROM feedback "
        "WHERE channel=? AND sender=? AND at>=?", (CHANNEL, sender, since)).fetchone()
    bad = db.execute("SELECT prompt, reply, reason FROM feedback WHERE channel=? AND sender=? AND rating=-1 "
                     "ORDER BY at DESC LIMIT 5", (CHANNEL, sender)).fetchall()
    return {"feedback": mode(db, sender), "feedbacks": list(MODES.items()),
            "fb_up": int(up), "fb_down": int(down),
            "fb_bad": [{"prompt": row[0][:60], "reply": row[1][:80], "reason": row[2] or ""} for row in bad]}


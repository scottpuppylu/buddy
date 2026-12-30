"""她看過的主題照「證據」分級。只拿來挑看什麼、記帳（actor=program）；
給她看的只有篇數和天數（line_ownlife.seen），喜不喜歡由她自己寫。

- 證據＝ownlife_notes 裡她看完覺得喜歡（liked=1）的筆記；只讀，不改舊表的資料。
- 最近 interest_window_days 天內：同一主題 ≥ interest_up_n 篇、而且分散在 ≥ interest_up_days 天 → 喜歡；
  兩倍以上 → 很愛；有但不到 → 好奇。
- 視窗內一篇都沒有 → 「以前喜歡過」（status=past）；**資料照留**，之後又有證據就回來（不模擬遺忘：只改分級，不刪）。
  persona 固定的喜好（source=canon）永遠不會變成以前喜歡過。
- 誰算「以前喜歡過」由這裡照證據決定；分數只拿來排序，不會每天自動變淡。

做法參考：Humanoid Agents（Apache-2.0）「狀態要有證據才升級」；dsh-memory affect.py（MIT）兩軸＋潮汐的累積做法只抄觀念。
"""
from __future__ import annotations

import datetime
import logging

LOG = logging.getLogger("line.xl_interest")

SETTINGS = {
    "interest_stage_on": ("看過的主題照篇數分級（只拿來挑看什麼）", ("on", "off"), "on"),
    "interest_window_days": ("興趣：看最近幾天的證據", ("30", "60", "90", "180"), "90"),
    "interest_up_n": ("主題升一級：至少幾篇筆記", ("2", "3", "4", "5"), "3"),
    "interest_up_days": ("主題升一級：至少分散在幾天", ("1", "2", "3"), "2"),
}
HINTS = {
    "interest_stage_on": "喜不喜歡由她自己說，這裡只算篇數和天數。關掉就不把很久沒看的收起來",
    "interest_window_days": "這麼多天內一篇喜歡的筆記都沒有，就先收到「以前看過」（資料照留，又看到就回來）",
    "interest_up_n": "同一主題在視窗內看了幾篇才升級",
    "interest_up_days": "那幾篇至少分散在幾天（避免一天看一堆就升級）",
}
STAGES = ("curious", "like", "love", "past")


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


def _today(day=None):
    if day is None:
        return datetime.date.today()
    return day if isinstance(day, datetime.date) else datetime.date.fromisoformat(str(day))


def evidence(db, sender, day=None):
    """{主題: (篇數, 天數)}：視窗內她喜歡的筆記。"""
    import line_ownlife  # noqa: PLC0415
    line_ownlife.init(db)
    day = _today(day)
    start = day - datetime.timedelta(days=int(setting(db, sender, "interest_window_days")))
    rows = db.execute("SELECT topic, COUNT(*), COUNT(DISTINCT day) FROM ownlife_notes WHERE liked=1 AND topic<>'' "
                      "AND day>? AND day<=? GROUP BY topic", (f"{start:%Y-%m-%d}", f"{day:%Y-%m-%d}")).fetchall()
    return {topic: (int(n), int(days)) for topic, n, days in rows if topic}


def stage_of(n, days, up_n, up_days):
    if n <= 0:
        return "past"
    if n >= up_n * 2 and days >= up_days * 2:
        return "love"
    if n >= up_n and days >= up_days:
        return "like"
    return "curious"


def stages(db, sender, day=None):
    """[{topic, source, score, stage, n, days}]（全部興趣，含以前喜歡過）。canon 至少算好奇。"""
    import line_ownlife  # noqa: PLC0415
    line_ownlife.init(db)
    found = evidence(db, sender, day)
    up_n, up_days = int(setting(db, sender, "interest_up_n")), int(setting(db, sender, "interest_up_days"))
    rows = db.execute("SELECT topic, score, source FROM ownlife_interests ORDER BY score DESC, topic").fetchall()
    out = []
    for topic, score, source in rows:
        n, days = found.get(topic, (0, 0))
        stage = stage_of(n, days, up_n, up_days)
        if stage == "past" and source == "canon":
            stage = "curious"
        out.append({"topic": topic, "source": source, "score": float(score), "stage": stage, "n": n, "days": days})
    return out


def settle(db, sender, day=None):
    """每天讀完之後：照證據重設 status（active／past）。資料不刪。回改了幾筆。"""
    if setting(db, sender, "interest_stage_on") != "on":
        return 0
    changed = 0
    with db:
        for item in stages(db, sender, day):
            status = "past" if item["stage"] == "past" else "active"
            changed += db.execute("UPDATE ownlife_interests SET status=? WHERE topic=? AND status<>?",
                                  (status, item["topic"], status)).rowcount
    return changed

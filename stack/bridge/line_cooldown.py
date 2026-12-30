"""他說過別提的事。

是不是要她別提、別提哪件事、到什麼時候，都由她聊完靜下來時自己看他的原話記（xl_sort 的「別提」）；程式不看字詞。
沒講多久就一直算，直到他自己又提起（xl_sort 的「又提起」），或在設定頁拿掉。
每輪把「他說過 X 別提（日期）」當事實放進她看得到的脈絡（fact_lines），醒來也看得到；不刪記憶、不擋她說話，提不提由她決定。
記憶回顧會跳過含這件事的那幾條。standby 開著時不記。
"""
import hashlib
import logging
import re
import time

CHANNEL = "line"
DAY = 86400
FOREVER = 10 ** 12  # 他沒講到哪天為止
LIMIT = 20  # 每輪最多給她看幾件，最新的優先；其他的還在，設定頁看得到
LOG = logging.getLogger("line_cooldown")


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS hush_topics (channel TEXT NOT NULL, sender TEXT NOT NULL, "
               "topic TEXT NOT NULL, at REAL NOT NULL, until REAL NOT NULL, PRIMARY KEY(channel, sender, topic))")


def remember(db, sender, topic, until=None, now=None):
    """她記下的一件「別提」：topic 是那件事的名字，until 是他講的期限（沒講就一直算）。回真的記下的名字。"""
    topic = " ".join(str(topic or "").split())[:40]
    if not topic:
        return ""
    now = now or time.time()
    init(db)
    with db:
        db.execute("INSERT OR REPLACE INTO hush_topics (channel, sender, topic, at, until) VALUES (?, ?, ?, ?, ?)",
                   (CHANNEL, sender, topic, now, float(until) if until and until > now else FOREVER))
    _event(topic, "heard")
    return topic


def topic_id(topic):
    """紀錄只放話題的雜湊，不放內容。"""
    return hashlib.sha1(str(topic or "").encode("utf-8")).hexdigest()[:8]


def _event(topic, where):
    try:
        import guard_events  # noqa: PLC0415
        guard_events.note("HUSH", "topic:" + topic_id(topic), "log", where)
    except Exception:  # noqa: BLE001
        pass


def facts(db, senders, now=None):
    """所有身分（LINE、Discord）還在期限內的「他說過別提」：[(topic, at, until)]，最新的在前、同話題只留一筆。"""
    now = now or time.time()
    out = {}
    for sender in dict.fromkeys(s for s in senders or () if s):
        try:
            init(db)
            rows = db.execute("SELECT topic, at, until FROM hush_topics WHERE channel=? AND sender=? AND until>?",
                              (CHANNEL, sender, now)).fetchall()
        except Exception as exc:  # noqa: BLE001 - 讀不到就這輪不帶
            LOG.warning("hush facts skipped (%s)", type(exc).__name__)
            continue
        for topic, at, until in rows:
            if topic not in out or at > out[topic][1]:
                out[topic] = (topic, at, until)
    return sorted(out.values(), key=lambda item: -item[1])[:LIMIT]


def senders_for(db, *owners):
    """他在各入口的身分（schedule 的主人、LINE owners 表、Discord transports）；清單是照收到那則的 sender 記的。"""
    ids = [str(o) for o in owners if o]
    for sql in ("SELECT sender FROM owners", "SELECT address FROM transports WHERE channel='discord'"):
        try:
            ids += [str(row[0]) for row in db.execute(sql).fetchall() if row[0]]
        except Exception:  # noqa: BLE001 - 沒這張表就略過
            continue
    return list(dict.fromkeys(ids))


def _md(at):
    return time.strftime("%m/%d", time.localtime(at))


def fact_lines(items):
    """facts() 的結果寫成她看得到的事實句（帶到她看得到的地方，不是規則、不擋她）。"""
    lines = []
    for topic, at, until in items or ():
        end = f"，到 {_md(until)} 為止" if until < FOREVER / 2 else ""
        lines.append(f"他 {_md(at)} 說過「{topic}」的事別提{end}（他自己聊到就照常聊）")
    return lines


def active(db, sender, now=None):
    """還算數的「別提」：[(topic, until)]，最新的在前。"""
    init(db)
    rows = db.execute("SELECT topic, until FROM hush_topics WHERE channel=? AND sender=? AND until>? "
                      "ORDER BY at DESC", (CHANNEL, sender, now or time.time())).fetchall()
    return [(row[0], row[1]) for row in rows]


def blocks(db, sender, text, now=None):
    """這段話提到冷卻中的哪件事（回傳那件事；沒有就回空字串）。判斷失敗不擋。"""
    if not isinstance(text, str) or not text:
        return ""
    try:
        body = re.sub(r"\s", "", text)
        return next((topic for topic, _ in active(db, sender, now) if topic in body), "")
    except Exception:  # noqa: BLE001 - 清單壞了照常送，不能擋掉提醒以外的訊息
        return ""


def panel_state(db, sender, now=None):
    now = now or time.time()
    init(db)
    rows = db.execute("SELECT topic, at, until FROM hush_topics WHERE channel=? AND sender=? AND until>? "
                      "ORDER BY at DESC", (CHANNEL, sender, now)).fetchall()
    return [{"topic": row[0], "at": row[1], "until": row[2],
             "left": "一直" if row[2] >= FOREVER / 2 else max(1, int((row[2] - now + DAY - 1) // DAY))} for row in rows]


def delete(db, sender, topic):
    init(db)
    with db:
        gone = db.execute("DELETE FROM hush_topics WHERE channel=? AND sender=? AND topic=?",
                          (CHANNEL, sender, str(topic or ""))).rowcount
    return f"已經把「{topic}」從不用管的清單拿掉。" if gone else "清單裡沒有這件事。"


def clear(db, sender):
    init(db)
    with db:
        db.execute("DELETE FROM hush_topics WHERE channel=? AND sender=?", (CHANNEL, sender))
    return "不用管的清單清空了。"

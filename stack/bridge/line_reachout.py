"""「主動找你」的設定和紀錄（reachout_log），加上桌寵說話用的來源附註。

舊版每天一兩次的寫手（write／due／Reachout.tick）和心跳寫手都已刪、不留開關。
這裡留下：設定（setting／set_option，「主動找你」關掉＝她不主動傳）、said（她說過的話給大腦帶）、
hushed（他說不用管的事）、桌寵的來源附註。
"""
import logging
import re
import time

import her_name
from her_name import HER
import line_inner
import transport

LOG = logging.getLogger("line_reachout")
CHANNEL = transport.HOME  # 對話、模型偏好、思考強度存在哪個名下（現有列都是這個名字）
# 舊的「1／2＝每天最多幾次」「安靜時段」「多久沒傳才找」都拿掉了；以前存著 1／2 的，讀到就當成開
MODES = {"off": "關", "heartbeat": "開（要不要傳她自己決定）"}
DEFAULT = "heartbeat"
HEARTBEAT = "heartbeat"
DEFAULTS = {"reachout": DEFAULT}
MARKER = f"【系統：他有一陣子沒傳訊息，下面這則是{HER}自己主動傳給他的】"
SKIP = "略過"


def setting(db, sender, name):
    value = line_inner.setting(db, sender, name, DEFAULTS.get(name))
    return DEFAULT if name == "reachout" and value not in MODES else value


def init(db):
    line_inner.init(db)
    db.execute("CREATE TABLE IF NOT EXISTS reachout_log (id INTEGER PRIMARY KEY AUTOINCREMENT, "
               "channel TEXT NOT NULL, sender TEXT NOT NULL, at REAL NOT NULL, text TEXT NOT NULL)")


def said(db, sender, text, channel, at=None):
    """別的程式替她說出去的話（桌寵泡泡、提醒、早報、紀念日、回顧、價格提醒、日常分享）也記一筆，
    大腦下一輪用【剛說過】帶進她的會話（xl_host._reach_lead）：她的生活要讓她覺得是自己做的。
    channel 不能用 CHANNEL（"line" 是舊版主動找你算每天次數用的）。記不了不影響送出。"""
    text = str(text or "").strip()
    if db is None or not text or not sender or channel == CHANNEL:
        return False
    try:
        init(db)
        with db:
            db.execute("INSERT INTO reachout_log (channel, sender, at, text) VALUES (?, ?, ?, ?)",
                       (str(channel), str(sender), float(at if at is not None else time.time()), text[:2000]))
        return True
    except Exception as exc:  # noqa: BLE001 - 只是給她記得，送出照常
        LOG.warning("reachout said log failed (%s)", type(exc).__name__)
        return False


def set_option(db, sender, name, value):
    value = str(value)
    if name == "reachout" and value in MODES:
        line_inner.set_setting(db, sender, name, value)
        return {"off": "她不會主動找你了。",
                "heartbeat": "打開了：她有想說的話才主動找你，要不要傳、傳什麼她自己決定。"}[value]
    return "不認得這個設定。"


def clean(text, longest=120):
    text = (text or "").strip().strip("「」\"' ")
    text = re.sub(rf"^({her_name.NAME_RE}|訊息)[:：]\s*", "", text)
    # 開頭／結尾的括號動作（「（小泡泡冒出來）」）直接拿掉；留著會被 faults 扣分，兩版都被刷掉就整句沒了
    text = re.sub(r"^(?:[（(][^）)]{1,12}[）)]\s*)+|(?:\s*[（(][^）)]{1,12}[）)])+$", "", text).strip()
    if not text or SKIP in text[:6] or len(text) > longest:
        return ""
    return text


# ---------- 送到桌寵：泡泡、桌面對話的輕量路徑 ----------

# 來源：不管什麼互動都讓她知道是從哪裡來的。每則只有「他在桌寵打字／用講的」；記號的意思一段對話說一次（xl_notes.WAYS）。
# LINE、Discord、桌寵是同一段對話。記錄裡只有桌寵的話開頭標〔桌寵〕；LINE 和 Discord 都不標。
PET_MARK = "〔桌寵〕"  # 桌面說的話存進對話記錄時加在開頭，之後在 LINE／Discord 翻記錄也分得出來
MARK_NOTE = "〔桌寵〕開頭的舊對話是他在電腦桌面的桌寵跟你說的，沒標的是用手機傳的。"
PET_TYPE_NOTE = "他在桌寵打字，你的回話冒在他電腦桌面的泡泡裡。"
PET_VOICE_NOTE = "他對著桌寵用講的（語音轉成文字），你的回話會在他電腦上念出來。"


def pet_note(line="", voice=False):
    """這一則怎麼來的（事實），加他現在畫面上的那一行。"""
    return "\n".join(x for x in (PET_VOICE_NOTE if voice else PET_TYPE_NOTE, str(line or "").strip()) if x)


def clean_chat(text):
    text = (text or "").strip()
    text = re.sub(rf"^({her_name.NAME_RE})[:：]\s*", "", text)
    return text[:300]


def panel_state(db, sender):
    init(db)
    rows = db.execute("SELECT at, text FROM reachout_log WHERE channel=? AND sender=? AND text<>'' "
                      "ORDER BY at DESC LIMIT 3", (CHANNEL, sender)).fetchall()
    return {"reachout": setting(db, sender, "reachout"), "reachouts": list(MODES.items()),
            "reach_log": [{"at": time.strftime("%m/%d %H:%M", time.localtime(row[0])), "text": row[1]}
                          for row in rows]}

"""「他最後一次跟她說話」看全部入口。

舊版心跳／主動找你只看 jobs 表（LINE、Discord 進來的訊息），他只在 Open WebUI 網頁或桌寵說話時，
她以為他一直沒回：退避一路加倍、聊完不插話的判斷也失效。

來源（取最新的那個）：
1. jobs 表（LINE、Discord）：即時，訊息一進來就有。
2. line_archive 的 archive 表（Open WebUI 同步下來的全部對話）：網頁直接打的、桌寵打的（存成「〔桌寵〕原文」）
   都在這裡。同步由 LineContext.start_sync 做，排程每輪叫一次、自帶 10 分鐘節流，所以網頁／桌寵最多慢 10 分鐘看到。
   只對主人套用。
   不算他說的：系統標記（「【系統：…」「【系統附註…」，心跳／主動訊息／回想註記存進對話的 user 那則）、
   桌寵泡泡（「〔桌寵〕【系統：…」）、機器人自己開的暫時對話（標題「深查子任務…」，用完會刪，但同步剛好遇到會留在封存裡）。
為什麼不用別的來源：Open WebUI 的 chats 清單只有 updated_at（她回話也會更新），分不出是誰說的；
桌寵的 pet_log 只記泡泡和看螢幕，沒有他打字的時間；封存是唯一同時有角色和時間、而且三個入口都會進的地方。

抄誰：dsh-dafeiyu-life 的 owner-contact-policy（「主人沉默多久」看主對話最後一句，不分入口）、
OpenClaw heartbeat（最後一次互動看整個 session，不看單一通道）——只學做法（MIT）。
"""
import logging
import sqlite3
import time

LOG = logging.getLogger("buddy.last_heard")

ARCHIVE = None  # () → line_archive 連線或 None；schedule_host.start 設
OWNER = None  # () → 主人 principal 或 None；schedule_host.start 設
BRIDGE = None  # 設定時的 bridge 資料庫：只有查同一個庫時才看封存（測試一個接一個建庫，不會讀到上一個的封存）
LOOKBACK_DAYS = 14  # 封存只往回看這麼久（退避最多等約 21 小時；再久就跟「很久沒說話」一樣了）
NOT_HIS = ("【系統%", "〔桌寵〕【系統%")
BOT_TITLES = ("深查子任務%",)


def configure(archive=None, owner=None, db=None):
    global ARCHIVE, OWNER, BRIDGE  # noqa: PLW0603
    ARCHIVE, OWNER, BRIDGE = archive, owner, db


def from_jobs(db, sender):
    """LINE、Discord、App 或電腦上的聊天頁（web）最後一則（Discord、App 進來的 sender 也是他的 LINE id）。"""
    try:
        row = db.execute("SELECT MAX(received_at) FROM jobs WHERE sender=? AND channel IN ('line', 'discord', 'app', 'ig', 'web')",
                         (sender,)).fetchone()
    except sqlite3.Error:  # 沒有 jobs 表就當沒聊過
        return None
    return row[0] if row and row[0] else None


def from_archive(archive, now=None):
    """封存裡他最後一句（網頁、桌寵、LINE、Discord 都在）。沒有回 None。"""
    if archive is None:
        return None
    since = int((now if now is not None else time.time()) - LOOKBACK_DAYS * 86400)
    has_meta = bool(archive.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_meta'").fetchone())
    where = " AND ".join(["a.content NOT LIKE ?"] * len(NOT_HIS))
    params = [since, *NOT_HIS]
    if has_meta:
        where += " AND " + " AND ".join(["(m.title IS NULL OR m.title NOT LIKE ?)"] * len(BOT_TITLES))
        params += list(BOT_TITLES)
        sql = ("SELECT MAX(a.ts) FROM archive a LEFT JOIN chat_meta m ON m.chat_id=a.chat_id "
               f"WHERE a.role='user' AND a.ts>=? AND {where}")
    else:
        sql = f"SELECT MAX(a.ts) FROM archive a WHERE a.role='user' AND a.ts>=? AND {where}"
    row = archive.execute(sql, params).fetchone()
    return row[0] if row and row[0] else None


def last_any(db, sender, now=None):
    """他最後一次跟她說話（任何入口）。心跳、主動找你的「他回了沒」「聊完不插話」「多久沒傳」都看這個。"""
    found = [from_jobs(db, sender)]
    try:
        if ARCHIVE is not None and OWNER is not None and db is BRIDGE and sender and sender == OWNER():
            found.append(from_archive(ARCHIVE(), now))
    except Exception as exc:  # noqa: BLE001 - 封存讀不到就只看 jobs（跟舊版一樣），不擋心跳
        LOG.warning("last heard archive read failed (%s)", type(exc).__name__)
    found = [value for value in found if value]
    return max(found) if found else None

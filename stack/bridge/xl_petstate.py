"""桌寵看得出她現在在想、在做事、等他核准、出錯、做完了、剛醒。

大腦（xl-host 行程）每一輪把狀態寫進共用資料庫的一列，桌寵（bridge 行程）讀了換動作。只存狀態和時間，不存內容。
狀態 → 動作的做法改寫自 ccch1mneyyy/dsh-Go（AGPL-3.0，commit 48586e7a6e8daf715dc8fb3e3f56814ce4a8f54b）
app/assets/companion/float.js 的 states 對照表（做完了、剛醒是 commit b3922cc 的 attention、waking 兩列）；動作換成桌寵程式（dsh-pet）本來就有的
（events/workStatus、categories/小动作），沒有拿它的圖片或角色。
狀態只有這一份（read()），電腦桌寵和之後的手機 App 都讀它。見 stack/third_party/NOTICES.md。
"""
from __future__ import annotations

import contextlib
import logging
import sqlite3

LOG = logging.getLogger("line.xl_petstate")

# 狀態 → (dsh-pet 動畫名, 同一個狀態持續時每幾秒再做一次；0＝只做一次)
ANIMS = {
    "thinking": ("工作状态-思考冒泡", 20),
    "working": ("工作状态-忙碌点按", 20),
    "approve": ("工作状态-原地踱步张望", 60),
    "error": ("工作状态-垂头叹气冒汗", 0),
    "done": ("工作状态-雀跃庆祝", 0),   # 上游：開心＋點頭
    "waking": ("超大伸懒腰", 0),       # 上游：伸懶腰
}
BUSY = ("thinking", "working")
BUSY_MAX = 20 * 60.0  # 大腦行程中途被關掉時，狀態不會永遠卡在「在想」
ERROR_SHOW = 60.0     # 出錯那一下之後多久就不用再演
DONE_SHOW = 60.0      # 做完了：同上（桌寵 2 秒讀一次，全螢幕、離開時沒演到就算了，不補演）
WAKING_SHOW = 15.0    # 剛醒：過了就只是醒著


def put(db, state, request_id, now, *, until=0.0, only_if=None, lock=None):
    """記下現在的狀態；only_if：目前還是這個 request_id、而且在想／在做才改（收尾用，不蓋掉後面的狀態）。"""
    if db is None:
        return
    try:
        with lock or contextlib.nullcontext(), db:
            db.execute("CREATE TABLE IF NOT EXISTS xl_petstate (id INTEGER PRIMARY KEY CHECK (id=1), "
                       "state TEXT NOT NULL, request_id TEXT NOT NULL, at REAL NOT NULL, until REAL NOT NULL)")
            if only_if is not None:
                db.execute("UPDATE xl_petstate SET state=?, at=?, until=? WHERE id=1 AND request_id=? AND state IN (?,?)",
                           (state, now, until, str(only_if), *BUSY))
            else:
                db.execute("INSERT OR REPLACE INTO xl_petstate VALUES (1,?,?,?,?)", (state, str(request_id), now, until))
    except sqlite3.Error as exc:
        LOG.info("pet state not saved (%s)", type(exc).__name__)


def read(db, now):
    """回 (狀態, 開始的時間)；過期、沒有、閒著都回 ("", 0)。"""
    try:
        row = db.execute("SELECT state, at, until FROM xl_petstate WHERE id=1").fetchone()
    except sqlite3.Error:
        return "", 0.0
    if row is None or row[0] not in ANIMS or (row[2] and now > row[2]):
        return "", 0.0
    return row[0], float(row[1])

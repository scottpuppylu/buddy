"""他對她做過的事：摸、餵、玩、按表情、按 👍👎、改她的動作、看她寄的明信片、換她的房間…，都接進她的記憶。

聊天的原話本來就有封存；這裡記的是不說話的互動。各處原本的表（pet_touches、dc_reactions、app_notes）是「還沒跟她說的」，
聊天和醒來各說一次、幾天後就清掉；這張只加不清，所以：
- 她用 my_log（kind=him）翻得到，不管過了多久；
- 每天過完，line_selfmem.day_digests 用一句話寫進長期記憶；
- tell=True 的（原本沒有別處會跟她說的）聊天和醒來各說一次。
只記發生了什麼，要不要提、怎麼想是她的事。standby 開著時不記。

抄誰：told／told_idle 兩欄照 pet_touch；查和彙總接 line_selfmem 現有的來源與每日一句，沒有另做一套。
只用標準函式庫和 her_log：xl-host、她的工具也讀這裡。
"""
from __future__ import annotations

import logging
import sqlite3
import time

import guard_events
import her_log

LOG = logging.getLogger("his_acts")
ME = "{me}"              # 句子裡的她：跟她說的時候是「你」，她自己翻的時候是「我」
TELL_DAYS = 7            # 這麼久以前、還沒說過的就不主動說了（翻還是翻得到）
TELL_LINES = 6           # 一次最多說幾行
WHAT_MAX = 160
DAY_ACTS = 8             # 每日一句最多列幾種
# 手機送來的 act（xl_app.facts）→ 句子；不在這裡的不收。{name} 是手機給的名字
ACTS = {"look": "把{me}在手機上的樣子換成新的外觀", "room": "在手機上換了{me}房間的樣子", "float": "把{me}叫到手機畫面上陪他", "float_off": "把{me}從手機畫面上收起來",
        "voice": "聽了{me}說的語音", "island": "在手機的鯨嶼上玩", "side": "在手機的側邊小窗跟{me}說話",
        "summon": "在手機上把{me}當助理叫出來", "widget": "從手機桌面的小工具點進來找{me}", "chart": "看了{me}附的圖表",
        "file": "打開了{me}給的檔案", "photo": "看了{me}給的圖", "diary": "看了{me}的日記", "bond": "看了「我們的事」那頁",
        "move": "在手機上點{me}的動作來看", "keep": "把{me}給的東西存到手機裡", "share": "把{me}給的分享出去",
        "copy": "複製了{me}說的話", "link": "點開{me}給的連結", "map": "打開{me}給的地圖", "calendar": "翻了「我們的月曆」",
        "album": "翻了手帳，看{me}寄的明信片", "daily": "看了{me}貼的日常", "status": "點開看{me}現在在做什麼",
        "past": "翻了以前跟{me}說過的話"}
QUIET_ACTS = ("voice", "widget", "chart", "file", "photo", "island", "side", "keep", "share", "copy", "link", "map", "calendar",
              "album", "daily", "status", "past")   # 只記，不特地跟她說


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS his_acts (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, at REAL NOT NULL, "
               "what TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 1, tell INTEGER NOT NULL DEFAULT 0, "
               "told INTEGER NOT NULL DEFAULT 0, told_idle INTEGER NOT NULL DEFAULT 0)")
    db.execute("CREATE INDEX IF NOT EXISTS his_acts_at ON his_acts (at)")


def clip(text, most=40):
    text = " ".join(str(text or "").split()).replace(ME, "")
    return text if len(text) <= most else text[:most - 1] + "…"


def note(db, owner, what, at, *, n=1, tell=False, kind=""):
    """記一件。what 是接在「他」後面的話，她用 {me}。回記了沒有；永遠不丟例外。"""
    owner = str(owner or "")
    try:
        if her_log.told_standby(db, owner):
            guard_events.note("his_acts_standby_skip", "standby_mode", "block", "his_acts")
            return False
        init(db)
        with db:
            db.execute("INSERT INTO his_acts (owner, at, what, kind, n, tell) VALUES (?, ?, ?, ?, ?, ?)",
                       (owner, float(at), str(what)[:WHAT_MAX], kind, max(1, int(n)), int(tell)))
        return True
    except (sqlite3.Error, ValueError, TypeError) as exc:
        LOG.warning("his act not noted (%s)", type(exc).__name__)
        return False


def act(db, owner, what, name, n, at):
    """手機送來的一件；不認得的不記。"""
    if what not in ACTS:
        return False
    return note(db, owner, ACTS[what] + (f"（{clip(name, 20)}）" if name else ""), at, n=n, tell=what not in QUIET_ACTS)


def _group(rows, key):
    """[(id, at, what, n)] → [{what, n, first, last, id}]，一天裡同一種合成一筆，照最後一次的時間。"""
    found = {}
    for ident, at, what, n in rows:
        one = found.setdefault((key(at), what), {"what": what, "n": 0, "first": at, "last": at, "id": ident})
        one.update(n=one["n"] + n, first=min(one["first"], at), last=max(one["last"], at), id=max(one["id"], ident))
    return sorted(found.values(), key=lambda one: one["last"])


def _day(at):
    return time.strftime("%Y-%m-%d", time.localtime(at))


def say(one, me):
    what = one["what"].replace(ME, me)
    return what if one["n"] == 1 else f"{what.removesuffix('一下')}（{one['n']} 次）"


def days(db, owner, since, until=float("inf")):
    """這段時間他做的事，一天一種一筆，舊的在前。沒有這張表就是空的；讀壞了丟例外（叫的人要知道不完整）。"""
    if not her_log.has(db, "his_acts") or her_log.told_standby(db, str(owner or "")):
        return []
    return _group(db.execute("SELECT id, at, what, n FROM his_acts WHERE owner IN (?, '') AND at>=? AND at<? ORDER BY at",
                             (str(owner or ""), since, min(until, 1e12))).fetchall(), _day)


def reactions(db, owner, limit=20):
    """他在我哪幾句話上按了表情（who_i_am 的 feedback），新的在前。👍👎 按鈕那本帳是 line_feedback，那邊自己列。"""
    if not her_log.has(db, "his_acts") or her_log.told_standby(db, str(owner or "")):
        return []
    rows = db.execute("SELECT at, what FROM his_acts WHERE owner IN (?, '') AND kind='react' ORDER BY at DESC LIMIT ?",
                      (str(owner or ""), limit)).fetchall()
    return [f"{_day(at)} 他{what.replace(ME, '我')}" for at, what in rows]


def facts(db, owner, now, *, idle=True):
    """還沒跟她說的，一種一行；聊天、醒來各一次。"""
    col, owner = "told_idle" if idle else "told", str(owner or "")
    try:
        if not her_log.has(db, "his_acts") or her_log.told_standby(db, owner):
            return []
        rows = db.execute(f"SELECT id, at, what, n FROM his_acts WHERE tell=1 AND {col}=0 AND owner IN (?, '') AND at>? ORDER BY at",
                          (owner, now - TELL_DAYS * 86400)).fetchall()
        if rows:
            with db:
                db.executemany(f"UPDATE his_acts SET {col}=1 WHERE id=?", [(row[0],) for row in rows])
    except sqlite3.Error as exc:
        LOG.warning("his acts not read (%s)", type(exc).__name__)
        return []
    lines = [f"他 {time.strftime('%m/%d %H:%M', time.localtime(one['last']))} {say(one, '你')}。" for one in _group(rows, lambda _at: 0)]
    left = len(lines) - TELL_LINES
    return lines if left <= 0 else [f"（還有 {left} 件更早的，my_log 的 him 看得到）", *lines[left:]]


def digest(ones):
    """每日一句裡的這一段：「他摸了我的頭（12 次）、餵我吃了布丁」；種類多就列次數多的。"""
    top = sorted(ones, key=lambda one: -one["n"])[:DAY_ACTS]
    more = len(ones) - len(top)
    return ("他" + "、".join(say(one, "我") for one in top) + (f"，還有別的 {more} 種" if more else "")) if top else ""

"""她自己選的 Discord 表情（回覆裡的 [表情:…] 標記）。

xl_turn.finish（xl-host 行程）把標記抽出來、從要送的字裡拿掉、寫進 DB；discord_human.HumanChannel（bridge 行程）
送完那則之後讀出來按上去。兩個行程只透過 DB 傳。按不按、按哪個、按幾個都是她決定，這裡沒有冷卻、上限、白名單。

標記格式和「先抽出來再送」改寫自 dsh-discord-cyberfriend（https://github.com/puffdog-git/dsh-discord-cyberfriend，
MIT，Copyright (c) 2026 puffdog-git，commit 8c452aff，src/persona.js）。授權全文見 stack/third_party/NOTICES.md。
"""
from __future__ import annotations

import logging
import re
import sqlite3

LOG = logging.getLogger("line.xl_react")

KEEP = 86400.0
MAX_ON_MESSAGE = 20  # Discord 自己的上限：一則訊息最多 20 種表情
# 一顆 emoji：國旗、數字鍵帽，或符號本體＋膚色／變體／ZWJ 串接。
_ONE = (r"(?:[\U0001F1E6-\U0001F1FF]{2}|[0-9#*]\uFE0F?\u20E3|"
        r"(?:[\U0001F000-\U0001FAFF\u2190-\u21FF\u2300-\u23FF\u2460-\u24FF\u25A0-\u27BF\u2900-\u297F\u2B00-\u2BFF"
        r"\u3030\u303D\u3297\u3299\u00A9\u00AE\u203C\u2049\u2122\u2139][\uFE0F\U0001F3FB-\U0001F3FF]*"
        r"(?:\u200D[\U0001F000-\U0001FAFF\u2190-\u2BFF][\uFE0F\U0001F3FB-\U0001F3FF]*)*))")
EMOJI = re.compile(_ONE)
# 標記：「[表情:」開頭（全形括號、全形冒號也認）。有收尾括號就整段拿掉；沒收尾（半截）只拿掉開頭和緊跟著的 emoji，
# 後面的字是她說的話，留著。「表情包」「表情：有點困惑」沒有左括號＋冒號，不會碰到。
# 模型偶爾在「表情」前後多打一兩個字（實例「[c表情:有點悶]」），目的只有不把這種標記漏給他看：前後各認最多兩個
# 小寫字母或引號星號。中文、大寫、數字（「[他的表情：很好笑]」「【LINE表情：新貼圖】」「【2. 表情：自然一點】」）是她說的話，不碰。
_STRAY = r"\s*[a-z_*~`'\"]{0,2}\s*"
_HEAD = rf"[\[［【]{_STRAY}表情{_STRAY}[:：]"
MARK = re.compile(rf"{_HEAD}([^\[\]［］【】\n]{{0,60}})[\]］】]|{_HEAD}((?:[ \t]|{_ONE})*)")


def split(text):
    """回 (拿掉標記的字, [她選的 emoji])。標記裡不是 emoji 的字只拿掉、不按。"""
    text = str(text or "")
    picked, seen = [], set()
    for m in MARK.finditer(text):
        for emoji in EMOJI.findall(m.group(1) or m.group(2) or ""):
            key = emoji.replace("\uFE0F", "")
            if key not in seen:
                seen.add(key)
                picked.append(emoji)
    if not MARK.search(text):
        return text, []
    clean = re.sub(r"[ \t]+(?=\n|\Z)", "", MARK.sub("", text))
    return re.sub(r"\n{3,}", "\n\n", clean).strip(), picked[:MAX_ON_MESSAGE]


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS dc_marks (request_id TEXT PRIMARY KEY, target TEXT NOT NULL, "
               "emoji TEXT NOT NULL, at REAL NOT NULL)")


def event_of(request_id):
    """xl-host 的 request_id → Discord 那則的 event_id（xl_channel.rid_of 的反向）。"""
    return str(request_id or "").rpartition("discord-")[2]


def save_marks(db, item, emojis, now):
    """這一輪她選的表情。他一口氣傳好幾則時按在最後那則上。"""
    if db is None or not emojis:
        return
    target = event_of((item.get("merged_ids") or [item.get("request_id")])[-1])
    try:
        with db:
            init(db)
            db.execute("DELETE FROM dc_marks WHERE at<?", (now - KEEP,))
            db.execute("INSERT OR REPLACE INTO dc_marks VALUES (?,?,?,?)",
                       (str(item.get("request_id")), target, " ".join(emojis), now))
    except sqlite3.Error as exc:
        LOG.warning("her reaction not saved (%s)", type(exc).__name__)


def take_marks(db, request_id):
    """回 [(event_id, emoji)]，拿過就刪。"""
    try:
        with db:
            init(db)
            row = db.execute("SELECT target, emoji FROM dc_marks WHERE request_id=?", (str(request_id),)).fetchone()
            if row is None:
                return []
            db.execute("DELETE FROM dc_marks WHERE request_id=?", (str(request_id),))
    except sqlite3.Error as exc:
        LOG.warning("her reaction not read (%s)", type(exc).__name__)
        return []
    return [(row[0], emoji) for emoji in row[1].split(" ") if emoji]

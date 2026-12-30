"""他碰她的時候，她馬上回的那一句。話是她自己先寫好存著的；人設有變才重寫一次。

- 每種碰法她寫幾句，存成一份；碰到時從裡面挑一句，不叫模型、不用等。
- 她還沒寫、或那一種她不想說，就不說話（程式沒有內建句子可以補）。
- 人設變了：先用舊的，她重寫好了再換。寫失敗隔一天再試。
- 沒有親密分數：不會因為分數高低換一套話。

抄自 DSH Go（https://github.com/ccch1mneyyy/dsh-Go，AGPL-3.0，commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356）
app/lib/companion/companion_lines.dart：時刻表、請她照人設寫的提示、依人設指紋只寫一次、解析 JSON。
改寫成 Python 並改了：拿掉 patClose／hugClose（親密分數）和小屋物品（snack／play／rest 第 4 批起加回來，snack 叫 feed）；
加上桌面才有的拖、甩；可以留空＝那時候不說話；沒有內建預設句子。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import sqlite3

LOG = logging.getLogger("line_bridge")
RETRY = 86400.0  # 秒：寫失敗多久再試
MAX_TOKENS = 1600  # 十六個時刻各三句，夠用
VERSION = "3"  # 時刻表或提示改了就加一：她會照新的重寫一次
MOMENTS = {
    "tap": "他用滑鼠點了你一下",
    "tease": "他一直戳你、連點好幾下",
    "drag": "他把你拖到別的地方放下",
    "throw": "他把你甩出去，你飛出去撞到邊邊",
    "pat": "他摸你的頭",
    "hug": "他抱住你",
    "shake": "他一直搖手機，搖到你頭暈",
    "feed": "他餵你吃點心",
    "play": "他跟你玩泡泡球",
    "rest": "他讓你靠在軟墊上休息",
    "orb": "他把你縮成一顆玻璃球",
    "tapHead": "他點了你的頭",
    "tapFace": "他戳你的臉",
    "tapBody": "他點了你的身體",
    "tapTail": "他碰了你的尾巴",
    "tapLegs": "他點了你的腳邊",
}
ZONES = {"head": "tapHead", "face": "tapFace", "body": "tapBody", "tail": "tapTail", "legs": "tapLegs"}
TEASE = 3  # 一陣連點這麼多下算「一直戳」
SYSTEM = ("你在幫自己先寫好：他碰你的時候，你脫口而出的短短一句。完全照下面的人設說話，語氣、自稱、口癖都是你自己的。"
          "用繁體中文（台灣用語）。每個時刻寫 3 句，都很短；哪個時刻你不想說話，就給空陣列。"
          "只輸出一個 JSON 物件，鍵是時刻的英文名，值是字串陣列。")


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS pet_lines (id INTEGER PRIMARY KEY CHECK (id=1), fingerprint TEXT NOT NULL "
               "DEFAULT '', lines TEXT NOT NULL DEFAULT '{}', at REAL NOT NULL DEFAULT 0, tried REAL NOT NULL DEFAULT 0)")
    # 只有第一次才寫：沒寫到東西的 INSERT 也會開交易、佔住寫鎖
    if db.execute("SELECT 1 FROM pet_lines WHERE id=1").fetchone() is None:
        with contextlib.nullcontext() if db.in_transaction else db:
            db.execute("INSERT OR IGNORE INTO pet_lines (id) VALUES (1)")


def fingerprint(persona):
    return hashlib.sha256((VERSION + "\n" + str(persona or "")).encode("utf-8")).hexdigest()[:16]


def request(persona):
    return "\n".join(["人設：", str(persona), "", "時刻：", *(f"- {key}：{what}" for key, what in MOMENTS.items())])


def parse(text):
    """她寫的那份 → {時刻: [句子]}。認得的時刻、不是空的句子才留；讀不懂回 {}。"""
    text = str(text or "")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return {}
    out = {}
    for key in MOMENTS:
        value = data.get(key)
        lines = [value] if isinstance(value, str) else value if isinstance(value, list) else []
        lines = [line.strip() for line in lines if isinstance(line, str) and line.strip()]
        if lines:
            out[key] = lines
    return out


def due(db, persona, now):
    """要不要請她（重）寫：讀得到人設、和上次寫的時候不一樣、不是剛失敗過。"""
    if not str(persona or "").strip():
        return False
    init(db)
    seen, last = db.execute("SELECT fingerprint, tried FROM pet_lines WHERE id=1").fetchone()
    return seen != fingerprint(persona) and now - last >= RETRY


def tried(db, now):
    init(db)
    with db:
        db.execute("UPDATE pet_lines SET tried=? WHERE id=1", (now,))


def save(db, persona, lines, now):
    init(db)
    with db:
        db.execute("UPDATE pet_lines SET fingerprint=?, lines=?, at=?, tried=0 WHERE id=1",
                   (fingerprint(persona), json.dumps(lines, ensure_ascii=False), now))


def load(db):
    try:
        init(db)
        return parse(db.execute("SELECT lines FROM pet_lines WHERE id=1").fetchone()[0])
    except sqlite3.Error as exc:
        LOG.warning("pet lines not read (%s)", type(exc).__name__)
        return {}


def pick(lines, how, place, n, *, last="", rng):
    """挑一句；盡量不和上一句一樣。她沒寫就回空字串。"""
    keys = [how]
    if how == "tap":
        keys = [*(["tease"] if n >= TEASE else []), *([ZONES[place]] if place in ZONES else []), "tap"]
    elif how == "pat" and ZONES.get(place, "tapHead") != "tapHead":
        keys = [ZONES[place]]  # 「pat」那幾句是寫給摸頭的；摸尾巴就用尾巴的，沒寫就不說話
    for key in keys:
        found = lines.get(key)
        if found:
            return rng.choice([line for line in found if line != last] or found)
    return ""

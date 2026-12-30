"""他碰了她 → 記一件事實，聊天下一輪和閒時醒來各帶一次。不叫大腦。

記的是真的收得到的：怎麼碰（how：點、拖、甩；手機還有摸、逗、抱、搖、餵；餵了什麼記在 what）、哪裡（place：電腦桌寵分不出部位，留空）、
從哪邊碰的（dev：電腦或手機，同一份紀錄）、她當下說了哪一句（said，pet_lines 她自己先寫好的）。
電腦上的點分不出是摸還是戳，所以只說「碰了你一下」，不猜。連點在 dsh-pet 那邊就合成一次（pet_touch_patch.py），這裡記次數。
做法同 discord_human（他按的表情）：told／told_idle 兩欄，聊天會話、閒時會話各說一次。
桌寵關著、沒套補丁時收不到，這張表就是空的，其他照常。

怎麼碰、哪裡的分法抄自 DSH Go（https://github.com/ccch1mneyyy/dsh-Go，AGPL-3.0，commit b3922cc8）
app/assets/companion/stage.js 的 touch 事件（zone：head／face／body／tail／legs，kind：pat／hug…）；親密分數不拿。
餵點心（feed）抄自同一個 App 的 companion_room.dart（commit da15c4d81）：只記「他餵了什麼」這件事，不加分。
"""
from __future__ import annotations

import logging
import sqlite3
import time

import his_acts
import xl_idle

LOG = logging.getLogger("line_bridge")
KEEP = 7 * 86400.0  # 留幾天（同他按的表情）
PLACES = {"head": "頭", "face": "臉", "body": "身體", "tail": "尾巴", "legs": "腳"}
HOWS = {"drag": "把你拖到別的地方", "throw": "把你甩出去", "pat": "摸了你", "tease": "逗了你", "hug": "抱了你",
        "shake": "搖了搖你", "feed": "餵你吃了", "play": "跟你玩了泡泡球", "rest": "讓你靠在軟墊上休息",
        "orb": "把你縮成玻璃球"}
DEVS = {"desk": "在桌面上", "phone": "在手機上"}
COLUMNS = (("how", "tap"), ("place", ""), ("dev", "desk"), ("said", ""), ("what", ""))


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS pet_touches (sender TEXT NOT NULL, n INTEGER NOT NULL, at REAL NOT NULL, "
               "told INTEGER NOT NULL DEFAULT 0, told_idle INTEGER NOT NULL DEFAULT 0)")
    have = {row[1] for row in db.execute("PRAGMA table_info(pet_touches)")}
    for name, default in COLUMNS:  # 舊表補欄位
        if name not in have:
            db.execute(f"ALTER TABLE pet_touches ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'")


def note(db, sender, n, now, *, how="tap", place="", dev="desk", said="", what=""):
    """他碰了一陣（n 下）→ 一列。回記了沒有；永遠不丟例外。認不得的碰法當成碰了一下。"""
    try:
        init(db)
        with db:
            db.execute("DELETE FROM pet_touches WHERE at<?", (now - KEEP,))
            db.execute("INSERT INTO pet_touches (sender, n, at, how, place, dev, said, what) VALUES (?,?,?,?,?,?,?,?)",
                       (sender, max(1, int(n)), now, how if how in HOWS else "tap", place if place in PLACES and how != "feed" else "",
                        dev if dev in DEVS else "desk", str(said or ""), str(what or "")[:20] if how == "feed" else ""))
        _keep(db, sender, n, now, how if how in HOWS else "tap", place if place in PLACES else "", DEVS.get(dev, DEVS["desk"]), str(what or "")[:20])
        return True
    except sqlite3.Error as exc:
        LOG.warning("pet touch not noted (%s)", type(exc).__name__)
        return False


def _keep(db, sender, n, now, how, place, where, what):
    """上面那張說過就清；這裡留一份她以後翻得到的。"""
    did = _did(how, place, "", [1]) if how != "feed" else HOWS[how]
    his_acts.note(db, sender, where + did.replace("你", his_acts.ME) + ((what or "點心") if how == "feed" else ""), now, n=n)


def _did(how, place, what, counts):
    """同一種碰法的幾次 → 一句。"""
    times, total = len(counts), sum(counts)
    if how == "feed":
        return HOWS[how] + (what or "點心") + (f" {total} 次" if total > 1 else "")
    if how != "tap":
        times = total  # 拖、甩一陣裡可能不只一次
        where = f"的{PLACES[place]}" if place else "的頭" if how == "pat" else ""  # 沒說哪裡的摸＝摸頭
        return HOWS[how] + (where if how in ("pat", "tease") else "") + (f" {times} 次" if times > 1 else "")
    you = "你" + (f"的{PLACES[place]}" if place else "")
    if times > 1:
        return f"碰了{you} {times} 次，一共 {total} 下"
    return f"連著碰了{you} {total} 下" if total > 1 else f"碰了{you}一下"


def _span(ats):
    first, last = (time.strftime("%m/%d %H:%M", time.localtime(at)) for at in (ats[0], ats[-1]))
    return first if first == last else f"{first}～{last[6:] if last[:5] == first[:5] else last}"


def facts(db, sender, now, *, idle=True):
    """還沒說過的，合成一行，先發生的在前。idle=True 給閒時醒來，False 給聊天。"""
    col = "told_idle" if idle else "told"
    try:
        init(db)
        rows = db.execute(f"SELECT dev, how, place, what, n, at, said FROM pet_touches WHERE sender=? AND {col}=0 AND at>? "
                          "ORDER BY at", (sender, now - KEEP)).fetchall()
        if rows:
            with db:
                db.execute(f"UPDATE pet_touches SET {col}=1 WHERE sender=? AND {col}=0", (sender,))
    except sqlite3.Error as exc:
        LOG.warning("pet touches not read (%s)", type(exc).__name__)
        return []
    if not rows:
        return []
    found = {}
    for dev, how, place, what, n, at, _said in rows:
        found.setdefault(dev, {}).setdefault((how, place, what), []).append((n, at))
    several = len(rows) > 1  # 好幾次就每件各帶幾點，她才排得出先後，也對得上換房間那些
    did = "；".join(DEVS.get(dev, DEVS["desk"]) + "、".join(
        (_span([at for _n, at in ones]) + " " if several else "") + _did(*kind, [n for n, _at in ones]) for kind, ones in kinds.items())
        for dev, kinds in found.items())
    when = xl_idle._ago(now - rows[-1][5])
    if several:
        when = f"最近一次{'' if when == '剛剛' else ' '}{when}；都是上次跟你說過以後的"
    said = f"，你當下說了「{rows[-1][6]}」" if rows[-1][6] else ""
    return [f"他{did}（{when}）{said}。"]

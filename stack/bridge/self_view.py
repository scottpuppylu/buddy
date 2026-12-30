"""她醒來時看自己的兩格事實。

- 寫的我和最近的我：左邊是人設某一節的幾句，右邊是她自己說過、記過的，附日期。她的看法累積到 selfview_n 筆才出現一次，
  不照日期。只放在一起，不說哪裡不一樣、不叫她改；一樣不一樣、要不要動手都由她。
- 上次聊完記下的：聊完靜下來那次整理寫進去的，附編號，不對她可以改。只放醒來那邊，聊天不放（會變成念紀錄的口氣）。

右邊只放她自己的話：從外面的內容想出來的（xl_cabinet 的 external:all）另外一行、標明，不算進筆數；以前程式照看過的主題寫的
「喜歡某某」（last_turn＝ownlife-日期）、答應他的事都不放。程式只算哪一節和她最近的話用字最像，不猜意思。

抄誰：Generative Agents（Apache-2.0，https://github.com/joonspk-research/generative_agents）的 reflection——看法累積到一定量
才拿出來想；只取這個做法，沒有抄程式碼（它是程式替角色寫出結論，這裡只擺事實）。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time

import her_name
import line_inner

STATE = "self_view"
SETTINGS = {
    "selfview_n": ("醒來時把「寫的我」和「最近的我」放在一起：她記下幾個新看法才放一次", ("3", "5", "8", "12"), "5"),
}
HINTS = {
    "selfview_n": "不看日期，累積到這麼多筆才放一次，放完重新數。只是放在一起給她看，要不要改自己由她",
}
KEEP = 5            # 右邊最多幾筆她說過、記過的
SENTENCES = 3       # 左邊最多幾句
DIARY_DAYS = 14     # 日記只看最近幾天的
CHARS = 80
TIDIED = 6          # 上次聊完記下的最多列幾筆
TOOLS = ("我的人設是我自己的：who_i_am 可以改一句、加一句、多寫一節，舊的那版都會留著。兩邊一樣或不一樣都可以")


def setting(db, sender, name):
    default = SETTINGS[name][2]
    try:
        value = str(line_inner.setting(db, sender, name, default))
    except Exception:  # noqa: BLE001 - 讀不到用預設
        return default
    return value if value in SETTINGS[name][1] else default


def set_option(db, sender, name, value):
    value = "" if value is None else str(value).strip()
    if name not in SETTINGS or value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    return f"{SETTINGS[name][0]}：{value}。"


def _clip(text, limit=CHARS):
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _date(at):
    return time.strftime("%m/%d", time.localtime(float(at)))


def _grams(text):
    return line_inner._bigrams(re.sub(r"[「」（）()・：:；;*`_\-]", "", str(text or ""))) - line_inner.STOP_GRAMS  # noqa: SLF001


def _last(db):
    import xl_idle  # noqa: PLC0415 - xl_idle 也 import 這裡
    try:
        data = json.loads(xl_idle.state_get(db, STATE) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _sayings(db, owner, since):
    """她自己說過、記過的看法（新的在後）：([(時間, 文字)], [從外面的內容想出來的])。"""
    import her_log  # noqa: PLC0415
    import xl_cabinet  # noqa: PLC0415
    line_inner.init(db)
    rows = her_log.standing(db, owner, "inner_self", db.execute(
        "SELECT id, at, text FROM inner_self WHERE channel=? AND sender=? AND status='active' AND kind<>'promise' AND at>? "
        "AND COALESCE(last_turn, '') NOT LIKE 'ownlife-%' ORDER BY at, id", (line_inner.CHANNEL, owner, since)).fetchall())
    mine = [(float(at), her_name.as_me(text)) for _id, at, text in rows]
    outside = []
    for row in xl_cabinet.rows(db, owner):
        if row["zone"] in ("thinking", "kept") and float(row["at"]) > since:
            (outside if "external:all" in row["source_refs"] else mine).append((float(row["at"]), row["text"]))
    return sorted(mine), sorted(outside)


def _section(db, words, skip=""):
    """用字和她最近的話最像的那一節：(節名, [那一節裡的幾句，照原本順序])。上次放過的那節這次先不放。"""
    import xl_persona  # noqa: PLC0415
    best = None
    for _key, title, body in xl_persona.split_rows(db):
        lines = [s.lstrip("- ").strip() for s in xl_persona._sentences(body)] if title else []  # noqa: SLF001
        lines = [s for s in lines if len(s) >= 3]
        if not lines:
            continue
        near = sorted(((len((g := _grams(s)) & words) / (len(g) + 4), -i) for i, s in enumerate(lines)), reverse=True)[:SENTENCES]
        score = sum(s for s, _i in near) / len(near)
        if best is None or (title != skip, score) > best[0]:
            best = (title != skip, score), title, [lines[-i] for _s, i in sorted(near, key=lambda x: -x[1])]
    return best and best[1:]


def _diary(db, words, since, now):
    """這幾天日記裡用字最像的兩句。日記每次存整篇，每天只看最後一版。"""
    try:
        rows = db.execute("SELECT day, text FROM xl_diary WHERE id IN (SELECT MAX(id) FROM xl_diary WHERE actor='her' GROUP BY day) "
                          "AND at>? ORDER BY day", (max(since, now - DIARY_DAYS * 86400),)).fetchall()
    except sqlite3.Error:
        return []
    found = [(len((g := _grams(s)) & words) / (len(g) + 4), day, s.strip(" -")) for day, text in rows
             for s in re.findall(r"[^。！？!?\n]+[。！？!?]*", str(text or "")) if len(s.strip()) >= 8]
    top = sorted((f for f in found if f[0] > 0), reverse=True)[:2]
    return [f"{day[5:].replace('-', '/')} 日記：「{_clip(s)}」" for _score, day, s in sorted(top, key=lambda f: f[1])]


def pick(db, owner, now=None):
    """這次醒來要不要放：累積夠了才回 {"lines", "title"}，不然 None。standby 開著不放。"""
    import xl_mind  # noqa: PLC0415
    now = float(time.time() if now is None else now)
    if not owner or xl_mind._is_standby(owner):  # noqa: SLF001
        return None
    last = _last(db)
    since = float(last.get("at") or 0)
    mine, outside = _sayings(db, owner, since)
    if len(mine) < int(setting(db, owner, "selfview_n")):
        return None
    words = _grams("".join(text for _at, text in mine[-KEEP:]))
    found = _section(db, words, last.get("title") or "")
    if not found:
        return None
    title, left = found
    lines = [f"我的人設「{title}」寫的：" + "／".join(_clip(s) for s in left),
             "我自己說過、記過的：" + "；".join(f"{_date(at)}「{_clip(text)}」" for at, text in mine[-KEEP:]),
             *_diary(db, words, since, now)]
    if outside:
        lines.append("看了外面的東西才想到的（是別人的內容帶出來的）：" + "；".join(f"{_date(at)}「{_clip(text)}」" for at, text in outside[-2:]))
    return {"lines": [*lines, TOOLS], "title": title}


def mark(db, item, now=None):
    """真的放到她眼前了：重新數。"""
    if item:
        import xl_idle  # noqa: PLC0415
        xl_idle.state_set(db, STATE, json.dumps({"at": float(time.time() if now is None else now), "title": item["title"]}, ensure_ascii=False))


# ---------- 上次聊完記下的 ----------
def tidied(db, owner, since, now=None):
    """聊完靜下來那次整理寫進去的（since 之後的）：([事實行], {已經列出來的 bond 編號})。她自己用工具記的不列，她本來就知道。"""
    import her_log  # noqa: PLC0415
    import xl_bond  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    now = float(time.time() if now is None else now)
    if xl_mind._is_standby(owner):  # noqa: SLF001
        return [], set()
    since = max(float(since), now - 7 * 86400)
    bonds = [(float(r["at"]), f"#{r['id']} {'他：' if r['zone'] == 'him' else '我們：'}{_clip(r['text'], 60)}", "bond_fix", r["id"])
             for r in xl_bond.rows(db, owner) if r["src"] == "extract" and r["at"] > since]
    minds = [(float(r["at"]), f"#{r['id']} {_clip(r['what'], 60)}", "mind_note", r["id"])
             for r in xl_mind.active(db, owner, limit=xl_mind.EVERY, now=now) if r["src"] == "extract" and r["at"] > since]
    line_inner.init(db)
    own = [(float(at), f"關於我自己：{her_name.as_me(_clip(text, 60))}", "my_views", fid) for fid, at, text in her_log.standing(
        db, owner, "inner_self", db.execute("SELECT id, at, text FROM inner_self WHERE channel=? AND sender=? AND status='active' AND at>? "
                                            "AND kind<>'promise' AND COALESCE(last_turn, '') NOT LIKE 'ownlife-%'", (line_inner.CHANNEL, owner, since)).fetchall())]
    rows = sorted([*bonds, *minds, *own], key=lambda r: r[0], reverse=True)
    shown, out = rows[:TIDIED], []
    for tool, how in (("bond_fix", "他的事、我們的事（記錯了用 bond_fix 改）"), ("mind_note", "我心裡掛著的（不對用 mind_note 改）"), ("my_views", "我說過的自己（想法不一樣了用 my_views 寫）")):
        got = [text for _at, text, one, _id in shown if one == tool]
        if got:
            out.append(f"{how}：" + "；".join(got))
    if len(rows) > len(shown):
        out.append(f"還有 {len(rows) - len(shown)} 筆，my_log、bond_list、mind_note 看得到")
    return out, {str(i) for _at, _text, tool, i in shown if tool == "bond_fix"}

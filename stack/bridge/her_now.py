"""現在的我。

聊天、醒來、滑 IG 和脆拿的是同一份：
- 現在的心情：還沒收尾的事，是哪件事引起的、她自己寫的那句（只有現在這句；以前怎麼想的留在帳上，不一直疊上來）、後來怎樣；
- 她自己寫的「現在的我」：收完日記單獨問她一次，用現在的話寫幾句，或從說過的裡面留幾句（my_views 的 me）；還沒寫過就不放；
- 她最近改了自己哪裡、為什麼。
全部是她自己的原話加日期。程式不說她該怎樣、不算分數、不替她收尾；過去了、變了都由她用 mood_note、my_views、who_i_am 改，
下一次三邊都看得到。從外面的內容想出來的（external:all）、以前程式照看過的主題寫的「喜歡」不算她的話。standby 開著回空的。

心情從 line_mood.now_rows 拿（心情進她脈絡的唯一入口還是 line_mood）。沒有抄程式碼。
"""
from __future__ import annotations

import datetime
import json
import logging
import re
import sqlite3
import time

import her_name
import line_inner

LOG = logging.getLogger("line.her_now")

HEAD = "現在的我：心情，和我自己留下的幾句（變了就用 mood_note、my_views、who_i_am 改）"
MOODS, KEEP = 2, 8               # 心情最多幾件、她留的最多放幾句；其他的用工具看得到
LIST, LIST_TASTES = 14, 5        # 給她挑的清單最多幾句，其中喜惡最多幾句
ASKED = "her_now_asked"
# 把說過的整份列給她挑，她會全部留下（連做事的規矩）；請她自己寫，才會寫成在講自己的話。所以這裡不提清單，她想看 me 不帶東西就列
ASK = ("我現在是怎樣的人，想寫就用 my_views 的 me 的 write 寫幾句，用現在的話，講我這個人（做事的規矩不用寫）。"
       "這幾句會放在我跟他說話前、醒來時看到的「現在的我」，整份換成新的；原本說過的都還在。沒有想寫的就不用管")
CHANGED_DAYS = 14                # 最近改了自己哪裡：幾天內的
TASTE_WORDS = {"like": "喜歡", "over": "膩了", "dislike": "討厭"}


def _clip(text, limit):
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _date(at, now):
    """今天、昨天、幾天前；兩週以上寫幾月幾號。寫成 12/24 的話，聊天時她會照著念「我 12/24 寫的是…」（真模型量到的）。"""
    days = (datetime.date.fromtimestamp(now) - datetime.date.fromtimestamp(float(at))).days
    return "今天" if days <= 0 else "昨天" if days == 1 else f"{days} 天前" if days <= 14 else time.strftime("%m/%d", time.localtime(float(at)))


def _moods(db, owner, now, ids=False):
    """ids：附 mood_note 的編號（醒來時改得到那一件）；聊天不放，她會念出來。"""
    import line_mood  # noqa: PLC0415
    rows = line_mood.now_rows(db, owner)
    out = []
    for r in rows[:MOODS]:
        at, thought = _date(r["at"], now), _date(r["view_at"], now)
        about = f"{at}「{_clip(r['what'], 60)}」"  # 感覺寫前面、哪件事寫後面：以前是「心裡有事：…」，開心的事讀起來像掛著一件事
        mine = f"心情：{'' if thought == at else thought}「{_clip(r['view'], 90)}」（因為{about}）" if r["view"].strip() else f"心裡有事：{about}"
        then = f"；後來：{'；'.join(_clip(a, 50) for a in r['after'])}" if r["after"] else ""
        told = r["told"]
        said = (f"；這件我跟他說過 {told['n']} 次，上次是{_date(told['at'], now)}，"
                + (f"他回「{_clip(told['he'], 40)}」" if told["he"] else "他還沒回")) if told else ""
        out.append(f"{mine}{then}{said}" + (f"（mood_note 用 id={r['id']}）" if ids else ""))
    if len(rows) > MOODS:
        out.append(f"還有 {len(rows) - MOODS} 件沒收尾的，mood_note 看得到")
    return out


# ---------- 她自己挑的那幾句 ----------
# 照日期拿最近幾句會拿錯：最近幾句的喜惡可能是好幾個星期前的，看法多半是做事時說的。哪幾句是現在的自己只有她知道，
# 所以由她自己寫。還沒寫過就只有心情和改過自己哪裡。
def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS her_now_me (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, at REAL NOT NULL, "
               "items TEXT NOT NULL, session TEXT NOT NULL DEFAULT '')")  # 只追加，最新一列是現在的；items＝[{ref, text, at}]


def sayings(db, owner):
    """她自己說過、還算數的話：{編號: {text, at, times, word}}，新的在前。s＝喜惡和看法（inner_self）、c＝看法櫃。"""
    import her_log  # noqa: PLC0415
    import xl_cabinet  # noqa: PLC0415
    line_inner.init(db)
    found = []
    if line_inner.setting(db, owner, "selfmem") == "on":
        found = [(float(at), f"s{fid}", her_name.as_me(text), int(times or 1), TASTE_WORDS.get(kind, "")) for fid, kind, text, at, times in her_log.standing(
            db, owner, "inner_self", db.execute(
                "SELECT id, kind, text, COALESCE(last_at, at), times FROM inner_self WHERE channel=? AND sender=? AND status='active' AND kind IN "
                "('like', 'over', 'dislike', 'view', 'fact') AND COALESCE(last_turn, '') NOT LIKE 'ownlife-%'", (line_inner.CHANNEL, owner)).fetchall())]
    found += [(float(r["at"]), f"c{r['id']}", r["text"], 1, "") for r in xl_cabinet.rows(db, owner)
              if r["zone"] in ("thinking", "kept") and "external:all" not in r["source_refs"]]
    return {ref: {"at": at, "text": text, "times": times, "word": word} for at, ref, text, times, word in sorted(found, reverse=True)}


def picked(db, owner):
    """(什麼時候挑的, [{ref, text, at}])；沒挑過回 (None, [])。後來改口、被刪掉的那句跟著不見。"""
    init(db)
    row = db.execute("SELECT at, items FROM her_now_me WHERE owner=? ORDER BY id DESC LIMIT 1", (owner,)).fetchone()
    if row is None:
        return None, []
    alive = sayings(db, owner)
    return float(row[0]), [i for i in json.loads(row[1]) if not i.get("ref") or i["ref"] in alive]


def put(db, owner, keep=(), write=(), *, session="chat", now=None, add=False):
    """她挑好的整份換上去（add＝加在原本那份後面）：keep＝留哪幾句（編號），write＝她改寫的或新寫的一句。回 (幾句, [認不得的編號])。"""
    init(db)
    now, known = float(time.time() if now is None else now), sayings(db, owner)
    keep = re.findall(r"[A-Za-z]+\d+", keep) if isinstance(keep, str) else keep  # 工具收一整段字：收成清單時她常把引號寫壞、整個沒存到
    write = write.splitlines() if isinstance(write, str) else write
    items, lost = (picked(db, owner)[1] if add else []), []
    for ref in keep or ():
        ref = str(ref).strip().lstrip("#")
        if ref in known:
            items = [i for i in items if i.get("ref") != ref] + [{"ref": ref, "text": known[ref]["word"] and f"{known[ref]['word']}：{known[ref]['text']}" or known[ref]["text"],
                                                                  "at": known[ref]["at"]}]
        else:
            lost.append(ref)
    items += [{"ref": "", "text": text, "at": now} for text in (" ".join(str(w or "").split())[:200] for w in write or ()) if text]
    if not items and (lost or add):
        return 0, lost
    with db:
        db.execute("INSERT INTO her_now_me (owner, at, items, session) VALUES (?, ?, ?, ?)", (owner, now, json.dumps(items, ensure_ascii=False), session))
    return len(items), lost


def listing(db, owner, now=None):
    """my_views 的 me 不帶東西時列的：她說過的話、幾天前說的、講過幾次、現在有沒有留著。"""
    now = float(time.time() if now is None else now)
    mine = picked(db, owner)[1]
    kept, all_ = {i["ref"] for i in mine if i.get("ref")}, sayings(db, owner)
    rows = list(all_.items())
    tastes = [r for r in rows if r[1]["word"]][:LIST_TASTES]
    rows = [r for r in rows if r in tastes or not r[1]["word"]][:LIST]
    out = [f"{ref}：{s['word'] + '：' if s['word'] else ''}「{_clip(s['text'], 90)}」（{_date(s['at'], now)}說的" + (f"，講過 {s['times']} 次" if s["times"] > 1 else "")
           + ("，現在留著" if ref in kept else "") + "）" for ref, s in rows]
    return out + [f"（我自己寫的，現在留著）「{_clip(i['text'], 90)}」" for i in mine if not i.get("ref")]


def ask(db, owner):
    """收完日記要不要問她（line_idle._ask_me）：還沒問過，或上次問過之後又多了 selfview_n 句。回 [她現在放著的…, 問的那句]。"""
    import self_view  # noqa: PLC0415
    import xl_idle  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    if not owner or xl_mind._is_standby(owner):  # noqa: SLF001
        return []
    seen, all_ = float(xl_idle.state_get(db, ASKED) or 0), sayings(db, owner)
    if sum(s["at"] > seen for s in all_.values()) < (1 if not seen else int(self_view.setting(db, owner, "selfview_n"))):
        return []
    return [*(f"「{i['text']}」" for i in picked(db, owner)[1]), ASK]


def asked(db, lines, now=None):
    """真的放到她眼前了：重新數。"""
    if lines:
        import xl_idle  # noqa: PLC0415
        xl_idle.state_set(db, ASKED, str(float(time.time() if now is None else now)))


def _mine(db, owner, now):
    at, items = picked(db, owner)
    if not items:
        return []
    import line_ownlife  # noqa: PLC0415
    seen = line_ownlife.seen(db, datetime.datetime.fromtimestamp(now))
    out = []
    for i in items[-KEEP:]:
        n = next((n for topic, n, _days in seen if len(topic) > 1 and topic in i["text"]), 0) if i["text"][:2] in TASTE_WORDS.values() else 0
        out.append(f"{_date(i['at'], now)}說的，{'剛剛' if now - at < 3600 else _date(at, now)}我留下：「{_clip(i['text'], 90)}」" if i.get("ref") else f"{_date(i['at'], now)}我寫的：「{_clip(i['text'], 90)}」")
        out[-1] += f"（這 {line_ownlife.SEEN_DAYS} 天看了 {n} 篇）" if n else ""
    return out


def _changed(db, now):
    """最近一次改自己的人設，有寫為什麼的。"""
    import xl_persona  # noqa: PLC0415
    import xl_selfchange  # noqa: PLC0415
    try:
        row = db.execute("SELECT id, at, item, reason_her FROM self_change_log WHERE system='persona' AND actor='her' AND at>? AND TRIM(reason_her)<>'' "
                         "ORDER BY id DESC LIMIT 1", (now - CHANGED_DAYS * 86400,)).fetchone()
    except sqlite3.Error:
        return []
    if row is None or row[0] in xl_selfchange.rolled_back(db):
        return []
    title = next((t for k, t, _b in xl_persona.split_rows(db) if k == row[2]), "")
    return [f"{_date(row[1], now)}我改了自己的「{title or '開頭'}」，因為{_clip(row[3], 80)}"]


def lines(db, owner, now=None, ids=False):
    """回傳每行一件的清單。沒寫過、standby 開著、讀不到都是空的（少一格事實，照常聊、照常醒來）。"""
    import xl_mind  # noqa: PLC0415
    if db is None or not owner or xl_mind._is_standby(owner):  # noqa: SLF001
        return []
    now, out = float(time.time() if now is None else now), []
    for name, part in (("moods", lambda: _moods(db, owner, now, ids)), ("mine", lambda: _mine(db, owner, now)), ("changed", lambda: _changed(db, now))):
        try:
            out += part()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("her now: %s skipped (%s)", name, type(exc).__name__)
    return out


def block(db, owner, now=None, mark="・"):
    got = lines(db, owner, now)
    return "\n".join([HEAD + "：", *(mark + x for x in got)]) if got else ""

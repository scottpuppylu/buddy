"""他和我們的事全部在她眼前。這裡不叫模型。

一段新對話開頭放一次整份：記憶庫裡不是她自己的那些、她記在【我們】【他】的、還沒做到的約定（xl_promise）。
之後那一段對話裡，新記的補一行、改過的說改成什麼、收起來的說不算了；沒變就一個字都不加，前面的字不動，後面幾輪才吃得到快取。

- 記過給她看的什麼版本：xl_carried 的 front 那一格，只有編號和摘要碼，沒有內容。引擎把對話濃縮過、換新的一段，就整份再放一次。
- standby 開著時不帶。讀不到記憶庫就照原本的核心那一頁，不把「讀不到」當成「全沒了」。
- 不刪、不淡化、不照時間挑。超過設定的字數時先不放最長的那幾條，寫明還有幾條，聊到照樣想得起來（xl_recall_find 照跑）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from pathlib import Path

import her_name
import xl_notes
import xl_promise
import xl_redact
import xl_sqlite

LOG = logging.getLogger("line.xl_front")
WHAT = "front"           # xl_carried 的哪一格
HEAD = "【現場】（我記得的他和我們的事，都在這裡了；月份和日期是記下的時候。不是他說的話）"
MOVED = "【現場】（我記著的有幾件變了；不是他說的話）"
PARTS = (("pact", "說好了、還沒做到的："), ("steady", "他這個人："), ("us", "我們說好的、一起經過的："), ("him", "他的事："))
NEAR_DAYS = 7            # 這幾天的寫哪一天，更早的只寫哪個月
OLD_CLIP = 40            # 說「不算了」時帶原本那句的前幾字
STATUS = {"elapsed": "（那天過了，後來怎樣沒聽他說）", "done": "（結束了）", "cancelled": "（取消了）"}


def on(host):
    """「關於我自己」開著，而且有設字數（ob_front_chars）。預設 0＝不帶：整份帶會讓她硬扯舊事、編造。"""
    return getattr(host, "db", None) is not None and str(host.cfg("ob_core_lead")) == "on" and int(host.cfg("ob_front_chars")) > 0


# ---------- 寫法 ----------
def words(text):
    """整理時寫的稱呼換成她自己的：使用者→他、夥伴→我。程式名詞（使用者介面）和講她名字的（叫夥伴）不動。"""
    text = " ".join(str(text or "").split())
    text = re.sub(r"(?<!其他)(?<!一般)(?<!新)(?<!個)(?<!位)使用者(?!介面|端|名|帳|體驗|經驗|代理|自訂)", "他", text)
    return re.sub(rf"(?<![叫名「『]){her_name.NAME_RE}(?![」』])", "我", text)


def _when(at, now):
    """記下的時候：這幾天寫日子，更早寫月份。"""
    then, today = time.localtime(at), time.localtime(now)
    if now - at < NEAR_DAYS * 86400:
        return f"{then.tm_mon}/{then.tm_mday}（週{'一二三四五六日'[then.tm_wday]}）"
    return f"{then.tm_mon} 月" if then.tm_year == today.tm_year else f"{then.tm_year} 年 {then.tm_mon} 月"


def _clip(text, cap=OLD_CLIP):
    text = " ".join(str(text or "").split())
    return text if len(text) <= cap else text[:cap] + "…"


# ---------- 現在有哪些 ----------
def _part(path):
    if path.startswith("profile") or path == "line/preferences":
        return "steady"
    return "us" if path == "line/agreements" or path.startswith(("line/shared/episodes", "line/episodes")) else "him"


def _notes(conn):
    """記憶庫那邊另外記著的事實：{編號: 要附的一句}（日期過了、取消了、那一項後來換過了）。沒有那幾張表就沒有。"""
    out = {}
    try:
        out = {str(i): STATUS[s] for i, s in conn.execute("SELECT memory_id, status FROM memory_status") if s in STATUS}
        for (i,) in conn.execute("SELECT DISTINCT memory_id FROM memory_slot WHERE state<>'current' AND memory_id IS NOT NULL AND "
                                 "memory_id NOT IN (SELECT memory_id FROM memory_slot WHERE state='current' AND memory_id IS NOT NULL)"):
            out.setdefault(str(i), "（後來變了）")
    except sqlite3.Error:
        pass
    return out


def _open(source):
    """封存庫：（連線, 要不要關）；沒有接、檔案不在回 (None, False)。"""
    if source is None or isinstance(source, sqlite3.Connection):
        return source, False
    path = Path(source)
    if not path.is_file():
        return None, False
    return xl_sqlite.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2), True


def _kept(conn):
    """記憶庫裡不是她自己的那些。他說記錯了的換成現在的說法，沒有現在的說法就不放。"""
    import line_memory_live  # noqa: PLC0415
    import line_recall  # noqa: PLC0415
    rows = line_memory_live.about_him(conn)
    now_says, notes, out = line_recall.corrected(conn) if rows else {}, _notes(conn) if rows else {}, []
    have = {" ".join(r["content"].split()) for r in rows}
    for r in rows:
        text, ident = " ".join(r["content"].split()), str(r["id"])
        if ident in now_says:
            text = " ".join(now_says[ident].split())
            if not text or text in have:
                continue
        out.append({"key": f"k{ident}", "part": _part(r["path"]), "at": float(r["created_at"] or r["updated_at"] or 0),
                    "text": words(text) + notes.get(ident, "")})
    return out


def _bond(db, owner, skip):
    import xl_bond  # noqa: PLC0415
    out = []
    for r in xl_bond.rows(db, owner):
        if f"b{r['id']}" in skip:
            continue
        note = "（我單方面這樣覺得）" if r["zone"] == "us" and not r["mutual"] else ""
        if r["pact"] in ("done", "dropped"):
            note = f"（{xl_promise.SETTLED[r['pact']]}）"
        part = "steady" if r["zone"] == "him" and (r["kind"] == "長期" or r["yearly"]) else r["zone"]
        out.append({"key": f"b{r['id']}", "part": part, "at": float(r["at"]),
                    "text": words(r["text"]) + xl_bond.day_words(r) + xl_bond.then(r) + note})
    return out


def gather(host, now):
    """現在該在她眼前的：（[{key, part, at, text}], 記憶庫讀到了嗎, 還沒做到的約定）。"""
    import xl_host  # noqa: PLC0415
    db, owner = host.db, xl_host._principal(host)  # noqa: SLF001
    pacts = xl_promise.open_rows(db, owner, now)
    items = [{"key": p["key"], "part": "pact", "at": p["at"], "text": words(xl_promise.line(p, now)[1:])} for p in pacts]
    items += _bond(db, owner, {p["key"] for p in pacts})
    read = True
    try:
        conn, close = _open(xl_host._archive_source(host))  # noqa: SLF001
        if conn is not None:
            try:
                items += _kept(conn)
            finally:
                if close:
                    conn.close()
    except Exception as exc:  # noqa: BLE001 - 這輪讀不到：先放讀得到的，下一輪整份再放
        LOG.warning("xl_front: memories unreadable (%s)", type(exc).__name__)
        read = False
    known = xl_redact.known_secrets()
    for item in items:
        item["text"] = xl_redact.redact(item["text"], known, record=False)[0]
    return items, read, pacts


# ---------- 整份、變了的 ----------
def _digest(item):
    return hashlib.sha256(f"{item['part']}\n{item['text']}".encode()).hexdigest()[:10]


def _fit(items, cap):
    """放得下的，和先不放的有幾條：太長的先不放（約定一定放）。"""
    room, out = cap - sum(len(i["text"]) + 2 for i in items), set()
    for item in sorted((i for i in items if i["part"] != "pact"), key=lambda i: (-len(i["text"]), i["key"])):
        if room >= 0:
            break
        room += len(item["text"]) + 2
        out.add(item["key"])
    return [i for i in items if i["key"] not in out], len(out)


def whole(items, now, cap):
    shown, left = _fit(items, cap)
    lines = [HEAD]
    for part, title in PARTS:
        mine = sorted((i for i in shown if i["part"] == part), key=lambda i: (i["at"], i["key"]))
        if not mine:
            continue
        lines.append(title)
        last = ""
        for item in mine:
            when = _when(item["at"], now) if part in ("us", "him") else last
            if when != last:
                lines.append(f"〔{when}〕")
                last = when
            lines.append("・" + item["text"])
    if left:
        lines.append(f"（還有 {left} 條太長的沒放進來，聊到會想起來；用 tidy 寫短就放得下）")
    return "\n".join(lines) if len(lines) > 1 else ""


def _gone_words(host, key):
    """一條不在了：（原本的字, 怎麼了）；併進別條的不用說，回 None。"""
    import xl_host  # noqa: PLC0415
    if key[0] == "m":
        return xl_promise.ended(host.db, key)
    if key[0] == "b":
        import xl_bond  # noqa: PLC0415
        row = xl_bond.get(host.db, int(key[1:]))
        return (row["text"], "") if row else ("", "")
    conn, close = _open(xl_host._archive_source(host))  # noqa: SLF001
    if conn is None:
        return "", ""
    try:
        text = conn.execute("SELECT content FROM xl_memory_live WHERE id=?", (key[1:],)).fetchone()
        try:
            why = conn.execute("SELECT reason FROM memory_validity WHERE memory_id=? AND invalid_at IS NOT NULL ORDER BY version DESC "
                               "LIMIT 1", (key[1:],)).fetchone()
        except sqlite3.Error:
            why = None
    finally:
        if close:
            conn.close()
    why = str(why[0] or "") if why else ""
    if why == "dup":
        return None
    return (text[0] if text else "", "以前是這樣，現在不是了" if why == "updated" else "")


def moved(host, items, before):
    """和她上次看到的比，變了的那幾行。"""
    import xl_bond  # noqa: PLC0415
    now_keys, lines, told = {i["key"] for i in items}, [], set()
    for item in items:
        was = before.get(item["key"])
        if was == _digest(item):
            continue
        said = "改成" if was else "新記的"
        old = ""
        if item["key"][0] == "b" and not was:  # 改正過的是另開一列：說清楚換掉哪一句
            for key in before:
                row = xl_bond.get(host.db, int(key[1:])) if key[0] == "b" and key not in now_keys else None
                if row and row["superseded_by"] and f"b{(xl_bond._latest(host.db, row['id']) or row)['id']}" == item["key"]:  # noqa: SLF001
                    said, old = "改成", f"（原本記的是：{_clip(words(row['text']))}）"
                    told.add(key)
        head = "約好了、還沒做到" if item["part"] == "pact" and said == "新記的" else said
        lines.append(f"・{head}：{item['text']}{old}")
    for key in before:
        if key in now_keys or key in told:
            continue
        got = _gone_words(host, key)
        if got is None or not got[0]:
            continue
        lines.append(f"・{got[1] or '不算了、收起來了'}：「{_clip(words(got[0]))}」")
    return "\n".join([MOVED, *lines]) if lines else ""


class Lead:
    """這一輪要放的：text；every＝這是整份，不是只有變了的；whole＝整份裡有記憶庫的；state＝她看過的版本，那一輪成功了才存；promised、pacts＝約定那段已經列了的（inner_self 的編號、
    【我心裡掛著的事】的那一行），「關於我自己」不再列一次。"""

    def __init__(self, text="", *, on=False, every=False, whole=False, state="", promised=(), pacts=()):
        self.text, self.on, self.every, self.whole, self.state = text, on, every, whole, state
        self.promised, self.pacts = promised, pacts

    def save(self, host, session):
        if self.state:
            host._carried.put(session, WHAT, [self.state], host.clock(), only=True)  # noqa: SLF001


def lead(host, session, lines, now, *, fresh=False):
    """fresh＝這一段對話剛開始。"""
    import xl_host  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    try:
        owner = xl_host._principal(host)  # noqa: SLF001
        if not on(host) or not owner or xl_mind._is_standby(owner):  # noqa: SLF001
            return Lead()
        items, read, pacts = gather(host, now)
        try:
            before = json.loads(host._carried.last(session, WHAT, "") or "null")  # noqa: SLF001
        except ValueError:
            before = None
        every = fresh or not isinstance(before, dict)
        if every:
            text = whole(items, now, int(host.cfg("ob_front_chars")))
        else:
            if not read:  # 這輪讀不到記憶庫：只看【我們】【他】和約定，其他當作沒變
                before = {k: v for k, v in before.items() if k[0] != "k"}
            text = moved(host, items, before)
        state = json.dumps({i["key"]: _digest(i) for i in items}, separators=(",", ":")) if read else ""
        xl_notes.remember(text, lines)
        mind = {xl_mind._format_line(p["row"], now) for p in pacts if p["key"][0] == "m"}  # noqa: SLF001
        xl_notes.remember("\n".join(mind), lines)  # 同一件在【我心裡掛著的事】不用再說一次
        return Lead(text, on=True, every=every, whole=every and any(i["key"][0] == "k" for i in items), state=state,
                    promised={int(p["row"]["ledger"]["src"]) for p in pacts
                              if p["row"].get("ledger") and p["row"]["ledger"]["table"] == "inner_self"}, pacts=mind)
    except Exception as exc:  # noqa: BLE001 - 這一塊壞掉不影響聊天
        LOG.warning("xl_front: skipped (%s)", type(exc).__name__)
        return Lead()


def again(host, session):
    """引擎把前面的對話濃縮過：下一輪整份再放一次。"""
    host._carried.put(session, WHAT, ["-"], host.clock(), only=True)  # noqa: SLF001

"""聊天的她和醒來的她讀同一份東西。只讀：不叫模型、不摘要、不寫任何資料，每筆都帶編號、時間、原句。
  talk   他和她最近的原話：還沒封存的在交件匣 xl_after，封存過的用固定的訊息 id 去封存庫唯讀拿
  wakes  她醒來時寫下的（xl_wake_runs.note）
  work   他要她做的事做到哪（ob_work 的狀態＋selfwork_log 記的那句交代）
  said   更早的原話（封存庫，my_log 的 chat 用）
standby 開著時四個都回空（和 xl_idle._care_standby 同一個判斷）。
封存庫的來源可以是路徑或已經開好的連線；None＝沒有封存庫，False＝打不開（呼叫端要知道，不能當成沒有）。"""
from __future__ import annotations

import collections
import contextlib
import logging
import os
import sqlite3
import time
from datetime import date
from pathlib import Path

import xl_sqlite

LOG = logging.getLogger("xl_shared")
Row = collections.namedtuple("Row", "src at text role")  # role：user＝他說的、assistant＝她說的、wake、work
ARCHIVE_NAME = "line_archive.sqlite3"
TALK_MAX = 40        # 一次最多往回看幾輪
LINE_CHARS = 200     # 放進事實時一句最多幾字（my_log 的 chat 看得到整句）
SPLIT = 1800         # 隔 30 分鐘沒說話算另一段聊天
RECENT_DAYS = 7      # 換代時照抄的原話最多往回看幾天
RECENT_CHARS = 16000 # 換代時照抄的原話最多幾字（最後一輪不算在內，一定整輪帶）
WAKE_CLIP = 300      # 夾在原話中間的醒來想法一次最多幾字
WAKE_CHARS = 140     # 一次醒來的想法最多帶幾字
WAKE_DAYS = 3        # 聊天開頭帶的醒來想法最多往回幾天
ARCHIVE_PART = "以前聊天的原話"
OLD_WORDS = {"xl_mind": "（程式搬進來的，不是我說的）", "life_log": "（舊程式排的行程，不是真的做過）"}


def _standby(owner, where):
    import xl_idle  # noqa: PLC0415 - xl_idle 也 import 這裡
    return xl_idle._care_standby(owner, where)  # noqa: SLF001


def standby_on(owner):
    """standby 開著嗎（只問，不記擋的紀錄：背景每幾秒問一次）。"""
    try:
        import xl_mind  # noqa: PLC0415
        return bool(xl_mind._is_standby(owner))  # noqa: SLF001
    except Exception:  # noqa: BLE001 - 和 xl_idle._care_standby 一樣：判斷不了當沒開
        return False


def option(db, owner, name):
    """設定頁的值（xl_host.SETTINGS）；數字回 int。"""
    import xl_host  # noqa: PLC0415 - xl_host 也 import 這裡
    return xl_host._typed(xl_host.setting(db, owner, name))  # noqa: SLF001


def chars(db, owner, name):
    """這一段帶幾字：總開關關掉就是 0。"""
    return option(db, owner, name) if option(db, owner, "ob_shared_mind") == "on" else 0


def _has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


# ---------- 封存庫 ----------
def archive_source(db, given=None):
    """封存庫在哪：給的（連線或路徑）＞環境變數 LINE_ARCHIVE＞主 DB 旁邊的 line_archive.sqlite3；:memory: 的測試庫沒有。"""
    if given is not None:
        return given
    explicit = os.environ.get("LINE_ARCHIVE", "").strip()
    if explicit:
        return Path(explicit)
    for _seq, name, file in db.execute("PRAGMA database_list").fetchall():
        if name == "main" and file:
            return Path(file).with_name(ARCHIVE_NAME)
    return None


@contextlib.contextmanager
def opened(source):
    """給連線就直接用（不關）；給路徑就唯讀開、用完關。沒有這個檔回 None，打不開回 False。"""
    if source is None or source is False or isinstance(source, sqlite3.Connection):
        yield source
        return
    conn, path = None, Path(source)
    try:
        if path.is_file():
            conn = xl_sqlite.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    except (sqlite3.Error, OSError) as exc:
        LOG.warning("xl_shared: archive not readable (%s)", type(exc).__name__)
        conn = False
    try:
        yield conn
    finally:
        if conn:
            conn.close()


# ---------- 他和她的原話 ----------
def talk(db, owner, start, end, *, archive=None, skip_rid="", limit=TALK_MAX, errors=None):
    """這段時間一般聊天的原話，舊的在前。封存過卻拿不到內容的那幾句略過，並在 errors 記一筆。"""
    if db is None or _standby(owner, "xl_shared.talk"):
        return []
    import xl_after  # noqa: PLC0415
    try:
        if not _has(db, "xl_after"):
            return []
        rows = db.execute("SELECT rid, prompt, answer, at FROM xl_after WHERE at>=? AND at<? AND rid<>? "
                          "ORDER BY at DESC LIMIT ?", (start, end, skip_rid, limit)).fetchall()[::-1]
        stored = any(row[2] is None for row in rows)
        out, missing = [], False
        with opened(archive_source(db, archive) if stored else None) as conn:
            for rid, prompt, answer, at in rows:
                ids = xl_after.message_ids(rid)
                if answer is None:
                    got = dict(conn.execute("SELECT msg_id, content FROM archive WHERE msg_id IN (?, ?)",
                                            (ids["user"], ids["answer"])).fetchall()) if conn else {}
                    prompt, answer = got.get(ids["user"]), got.get(ids["answer"])
                    missing = missing or not got
                out += [Row(rid, float(at), str(text), role) for role, text in (("user", prompt), ("assistant", answer))
                        if str(text or "").strip()]
        if missing and errors is not None:
            errors.append(ARCHIVE_PART)
        return out
    except (sqlite3.Error, OSError) as exc:
        LOG.warning("xl_shared: earlier turns unreadable (%s)", type(exc).__name__)
        if errors is not None:
            errors.append(ARCHIVE_PART)
        return []


def _spoken(row):
    """真的說出口的字：拿掉系統加的標記；桌寵選單那種不是他打的回空字串。"""
    import line_topics  # noqa: PLC0415
    text = " ".join(line_topics.strip_markers(row.text).split())
    return "" if row.role == "user" and text.startswith("【系統") else text


def spoken_time(at):
    """人講時間的說法：「中午快 1 點」「下午 2 點半」。她會照著念，不給幾點幾分。"""
    import line_schedule  # noqa: PLC0415
    got = time.localtime(float(at))
    hour = lambda h: (h - 1) % 12 + 1  # noqa: E731
    word = (f"快 {hour(got.tm_hour + 1)} 點" if got.tm_min >= 45 else
            f" {hour(got.tm_hour)} 點" + ("半" if got.tm_min >= 25 else "多" if got.tm_min >= 10 else ""))
    return line_schedule.day_part(got.tm_hour) + word


def when(at, now):
    """今天的只講幾點，昨天、明天和更遠的前面加日子。她看到的事實都用這一句。"""
    at, now = float(at), float(now)
    days = (date.fromtimestamp(now) - date.fromtimestamp(at)).days
    return {0: "", 1: "昨天", -1: "明天"}.get(days, f"{date.fromtimestamp(at).month}/{date.fromtimestamp(at).day} ") + spoken_time(at)


def ago(seconds):
    """隔了多久，人的說法：「剛剛」「20 分鐘前」「3 小時前」「2 天前」。"""
    minutes = max(0.0, float(seconds)) / 60
    if minutes < 5:
        return "剛剛"
    if minutes < 57.5:
        return f"{int(minutes / 5 + 0.5) * 5} 分鐘前"
    return f"{max(1, int(minutes // 60))} 小時前" if minutes < 1440 else f"{int(minutes // 1440)} 天前"


def talk_lines(rows, now, budget, clip=LINE_CHARS):
    """原話 → 一句一行「下午 2 點 他：…」，舊的在前；超過 budget 字就留最近的，前面寫還有幾句。"""
    import xl_idle  # noqa: PLC0415
    lines = []
    for row in rows:
        text = _spoken(row)
        if text:
            lines.append(f"{when(row.at, now)} {'他' if row.role == 'user' else '我'}："  # noqa: SLF001
                         + xl_idle._clip(text, clip))  # noqa: SLF001
    kept, used = [], 0
    for line in reversed(lines):
        if used + len(line) > budget and kept:
            break
        kept.append(line)
        used += len(line)
    kept.reverse()
    left = len(lines) - len(kept)
    return ([f"（前面還聊了 {left} 句，my_log 的 chat 看得到）"] if left else []) + kept


def recent(rows, *, rounds, woke=(), after=0.0, hide=None, bad=(), budget=RECENT_CHARS):
    """換代時照抄的原話：最後一整段聊天、最少 rounds 輪，補齊到那一段的開頭（隔 SPLIT 秒算另一段）。
    rows＝talk() 的樣子，舊的在前；woke＝wakes()，夾在中間的照時間放。after 之前的、hide（起, 迄］裡的（退回的那段）不帶；
    bad＝他按過 👎 的回覆（xl_handoff.disliked），那句不抄。最後一輪絕不截斷。回 (文字, 用到的編號)。"""
    import line_topics  # noqa: PLC0415
    import xl_handoff  # noqa: PLC0415
    import xl_idle  # noqa: PLC0415
    turns = []
    for row in sorted(rows, key=lambda r: r.at):
        if row.at < after or (hide and hide[0] < row.at <= hide[1]):
            continue
        text = line_topics.strip_markers(row.text).strip()
        if not text or (row.role == "user" and text.startswith("【系統")):
            continue
        if row.role == "assistant" and xl_handoff.plain(row.text) in bad:
            text = "（這則他按了 👎）"
        line = row._replace(text=f"{'他' if row.role == 'user' else '我'}：{text}")
        if row.role == "user" or not turns:
            turns.append([line])
        else:
            turns[-1].append(line)
    kept, used = [], 0
    for turn in reversed(turns):
        size = sum(len(row.text) for row in turn)
        if kept and (used + size > budget or (len(kept) >= rounds and kept[0][0].at - turn[-1].at > SPLIT)):
            break
        kept.insert(0, turn)
        used += size
    if not kept:
        return "", []
    lines = [row for turn in kept for row in turn]
    first, last, left = lines[0].at, lines[-1].at, len(turns) - len(kept)
    lines += [row._replace(text=f"（我那時自己醒來，寫下：{xl_idle._clip(row.text, WAKE_CLIP)}）")  # noqa: SLF001
              for row in woke if first < row.at < last]
    out, before = [], None
    for row in sorted(lines, key=lambda r: r.at):
        if before is None or row.at - before > SPLIT or date.fromtimestamp(row.at) != date.fromtimestamp(before):
            out.append(f"（{date.fromtimestamp(row.at):%m/%d} {spoken_time(row.at)}）")
        out.append(row.text)
        before = row.at
    if left and used >= budget // 2 and kept[0][0].at - turns[left - 1][-1].at <= SPLIT:
        out.insert(0, "（這一段前面還有，這裡放不下）")
    return "\n".join(out), [row.src for row in lines]


def said(db, owner, start, end, archive, errors):
    """my_log 的 chat：[(編號, 時間, 她看到的那一行)]。"""
    return [(f"chat:{row.src[:8]}", row.at, said_line(row)) for row in said_rows(db, owner, start, end, archive, errors)]


def said_line(row):
    return f"{date.fromtimestamp(row.at)} {spoken_time(row.at)} {'他' if row.role == 'user' else '我'}說：「{row.text}」"


def said_rows(db, owner, start, end, archive, errors):
    """我和他聊的原話 [Row]。封存庫的＋還沒封存的，同一句只算一次。
    別人的對話、深查子任務開的對話、系統標記那一則都不算。archive：連線／None／False（打不開）。"""
    if _standby(owner, "xl_shared.said"):
        return []
    import last_heard  # noqa: PLC0415
    import line_topics  # noqa: PLC0415
    import xl_after  # noqa: PLC0415
    got = {}
    if archive is False:
        errors.append(ARCHIVE_PART)
    elif archive is not None:
        try:
            others = {r[0] for r in db.execute("SELECT chat_id FROM chats WHERE sender<>?", (owner,))} if _has(db, "chats") else set()
            bots = {r[0] for r in archive.execute(
                "SELECT chat_id FROM chat_meta WHERE " + " OR ".join(["title LIKE ?"] * len(last_heard.BOT_TITLES)),
                last_heard.BOT_TITLES)} if _has(archive, "chat_meta") else set()
            for msg_id, chat_id, role, content, ts in archive.execute(
                    "SELECT msg_id, chat_id, role, content, ts FROM archive WHERE ts>=? AND ts<? AND role IN ('user', 'assistant')",
                    (int(start), end)) if _has(archive, "archive") else ():
                if chat_id not in others and chat_id not in bots:
                    got[str(msg_id)] = Row(str(msg_id), float(ts), str(content or ""), role)
        except sqlite3.Error as exc:
            LOG.warning("xl_shared: archive unreadable (%s)", type(exc).__name__)
            errors.append(ARCHIVE_PART)
    if _has(db, "xl_after"):
        for rid, prompt, answer, at in db.execute("SELECT rid, prompt, answer, at FROM xl_after WHERE at>=? AND at<? "
                                                  "AND answer IS NOT NULL", (start, end)):
            ids = xl_after.message_ids(rid)
            got.setdefault(ids["user"], Row(ids["user"], float(at), str(prompt or ""), "user"))
            got.setdefault(ids["answer"], Row(ids["answer"], float(at), str(answer or ""), "assistant"))
    out = []
    for row in got.values():
        text = line_topics.strip_markers(row.text)
        if text and not (row.role == "user" and text.startswith("【系統")):
            # 同一輪的兩句常是同一秒：她的排在他的後面
            out.append(Row(row.src, row.at + 0.1 * (row.role == "assistant"), text, row.role))
    return out


# ---------- 她醒來時寫的 ----------
def wakes(db, owner, start, end, limit=20):
    """[Row]，舊的在前。出錯的、還沒醒完的、沒寫字的都不算。"""
    if db is None or _standby(owner, "xl_shared.wakes") or not _has(db, "xl_wake_runs"):
        return []
    rows = db.execute("SELECT wake_id, at, note FROM xl_wake_runs WHERE at>=? AND at<? AND finished IS NOT NULL "
                      "AND COALESCE(outcome, '')<>'error' AND note<>'' ORDER BY at DESC LIMIT ?", (start, end, limit)).fetchall()
    return [Row(f"wake:{wid}", float(at), str(note), "wake") for wid, at, note in reversed(rows)]


def one_talk(db, owner):
    """醒來和聊天接在同一段對話？設定頁「醒來用自己的一段」打開就不是。"""
    return option(db, owner, "ob_wake_own") != "on"


WAKE_KINDS = {"thought": "", "felt": "記下的心情：", "view": "我的看法：", "want": "想做：", "promise": "答應他："}


def wake_lines(db, owner, now, budget, before=None, used=None):
    """上次聊天之後她醒來時想的，新的在前，合計 budget 字。上次聊天＝交件匣最後一輪（這一輪還沒寫進去）。
    before：只要這之前的（這段對話開始之後醒來的那幾次本來就在對話裡）。
    讀帳時（her_log.reading）連她醒來時記下的心情、看法、想做的一起，帶過的不再帶；這次帶了哪幾列放進 used。"""
    import her_log  # noqa: PLC0415
    import xl_idle  # noqa: PLC0415
    if budget <= 0:
        return []
    last = db.execute("SELECT MAX(at) FROM xl_after WHERE at<?", (now,)).fetchone()[0] if _has(db, "xl_after") else None
    start, end = max(float(last or 0), now - WAKE_DAYS * 86400), now if before is None else min(now, before)
    if her_log.reading(db, owner):
        rows, _left = her_log.recent(db, owner, "chat", budget, now=now, since=start, until=end, side="wake",
                                     kinds=tuple(WAKE_KINDS), chars=WAKE_CHARS)
        if used is not None:
            used += [r["id"] for r in rows]
        return [f"{when(r['at'], now)} {WAKE_KINDS[r['kind']]}{xl_idle._clip(r['text'], WAKE_CHARS)}" for r in reversed(rows)]  # noqa: SLF001
    out, size = [], 0
    for row in reversed(wakes(db, owner, start, end)):
        line = f"{when(row.at, now)} {xl_idle._clip(row.text, WAKE_CHARS)}"  # noqa: SLF001
        if out and size + len(line) > budget:
            break
        out.append(line)
        size += len(line)
    return out


# ---------- 他要她做的事做到哪 ----------
RESENT = "做完了，回他的結果剛剛重送成功，他已經看得到了。"  # _lead_line 的 done 只寫給重送成功那種；醒來看的是全部做完的


def work(db, owner, since, now, limit=3):
    """since 之後有動靜的事：他怎麼說的、做到哪。只讀，不標成「跟他講過了」（那是 xl_work.mark_told，聊天才做）。"""
    if db is None or _standby(owner, "xl_shared.work") or not _has(db, "ob_work"):
        return []
    import xl_idle  # noqa: PLC0415
    import xl_work  # noqa: PLC0415
    asks = _has(db, "selfwork_log")
    out = []
    for (rid,) in db.execute("SELECT request_id FROM ob_work WHERE sender=? AND updated>? AND updated<=? ORDER BY updated DESC LIMIT ?",
                             (str(owner), since, now, limit * 3)).fetchall():
        row = xl_work.get(db, rid)
        if row is None or (row["tools"] and all(xl_work.MEMORY_TOOLS.search(str(t)) for t in row["tools"])):
            continue
        dropped = xl_work.dropped_ask(row)
        line = xl_work._lead_line({**row, "reason": ""} if dropped else row, now).replace(RESENT, "做完了，結果他看得到。").replace("你", "我")  # noqa: SLF001
        ask = db.execute("SELECT ask FROM selfwork_log WHERE request_id=?", (rid,)).fetchone() if asks else None
        ask = (dropped,) if dropped else ask
        if ask and str(ask[0] or "").strip():
            line += f"他那時說的是：「{xl_idle._clip(ask[0], 80)}」"  # noqa: SLF001
        out.append(Row(f"work:{rid}", float(row["updated"]), line, "work"))
    return out[:limit][::-1]


# ---------- 標過的舊資料（程式排的，不是她真的做過） ----------
def old_marks(db, table):
    """這張表裡標過「不是她的」的編號；還沒標過（沒有那張表）回空集合。"""
    if not _has(db, "xl_old_marks"):
        return set()
    return {r[0] for r in db.execute("SELECT row_id FROM xl_old_marks WHERE tbl=? AND undone_at IS NULL", (table,))}

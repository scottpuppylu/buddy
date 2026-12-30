"""照鏡子：她說過的事後來怎樣，用她當初的原話和日期放到她眼前。

只讀她的帳（her_log）和執行紀錄，不叫模型、不擋任何動作、不改帳。只決定一件事：這次醒來要不要列、列哪一件。
- promise／own：她本人說要做、答應他的，過了她自己定的時間，或沒定時間放了 ob_mirror_days 天，還沒有下文。
- read／feed：她說做完了但讀網頁的紀錄只到開頭；滑完看過了，那次醒來一句話都沒留。
她也知道一句事實，不算在她頭上。
一次醒來最多一件，同一件一天最多一次。她先不理的，沒定時間的一週才再出現一次；定了時間的列過 PASSES 次也改成一週一次。
答應他的事列過 PASSES 次都沒動，/health 才多一筆（只有件數）。程式記的、程式搬來的一律不列；沒紀錄可查的不列。

什麼都沒做的醒來、睡覺、他在玩遊戲都不是線索（不讀 outcome='nothing'）。每次列出記一行 mirror_log：種類、來源、時間，沒有內容。
設定頁：ob_mirror 開關、ob_mirror_days 沒定時間的放幾天後列。每週一段文字（weekly），不通知他。
"""
from __future__ import annotations

import datetime
import json
import logging
import time
from pathlib import Path

import her_log

LOG = logging.getLogger("line.xl_mirror")

DAY = 86400.0
LATE_S = 3600.0        # 過了她自己定的時間多久才算沒下文：剛到點的那次醒來本來就是去做它
PASSES = 3             # 放到她眼前幾次都沒動，才算一直沒處理
APART_S = 3600.0       # 那幾次至少各隔這麼久
AGAIN_S = 120.0        # 離上一次醒來不到兩分鐘又醒：程式重複叫醒
CHECK_DAYS = 7         # 說做完、滑完的只回頭看幾天內的
SHORT = 0.4            # 讀到的字不到全頁的這個比例，才說「只讀到前面」（和 xl_shelf.extent 同一條線）
RUNNING_S = 3600.0     # 滑到一半一小時還沒結束：程式中途重開了
SCROLL_FAULTS = {"error": "fault_scroll", "cut": "fault_cut", "launch": "fault_scroll", "no_browser": "fault_scroll", "restricted": "fault_scroll",
                 "login": "fault_scroll", "checkpoint": "fault_scroll", "challenge": "fault_scroll", "blocked": "fault_cut"}
FAULT_WORDS = {"fault_wake": "我醒來的時候程式出錯，沒醒成", "fault_again": "我一直被重複叫醒",
               "fault_scroll": "IG 和 Threads（脆）打不開，沒滑成", "fault_cut": "IG 和 Threads（脆）滑到一半斷掉"}


def on(db, owner):
    import xl_shared  # noqa: PLC0415
    return her_log.reading(db, owner) and xl_shared.option(db, owner, "ob_mirror") == "on"


# ---------- 程式害她做不到的 ----------
def faults(db, since, until):
    """[(原因, 時間)]，舊的在前。他在玩遊戲、設定檔有人在用、正在跟他聊而沒醒成的，都不算誰的錯，不在裡面。"""
    out = []
    if her_log.has(db, "xl_wake_runs"):
        rows = db.execute("SELECT at, outcome, error FROM xl_wake_runs WHERE at>=? AND at<=? ORDER BY at",
                          (since - AGAIN_S, until)).fetchall()
        last = None
        for at, outcome, error in rows:
            bad = outcome == "error" and error != "busy"
            if at >= since and bad:
                out.append(("fault_wake", at))
            elif at >= since and outcome != "error" and last is not None and at - last < AGAIN_S:
                out.append(("fault_again", at))
            last = at if outcome != "error" else None  # 出錯或讓路後再試一次，不是重複叫醒
    if her_log.has(db, "social_feed_runs"):
        for at, state in db.execute("SELECT at, state FROM social_feed_runs WHERE at>=? AND at<=?", (since, until)).fetchall():
            kind = SCROLL_FAULTS.get(state) or ("fault_cut" if state == "running" and until - at > RUNNING_S else "")
            if kind:
                out.append((kind, at))
    return sorted(out, key=lambda x: x[1])


def _fault(db, now):
    """今天還沒跟她說過的程式問題，一句。說過的那個原因，今天不再說。"""
    today = _midnight(now)
    for kind in FAULT_WORDS:
        told = _last(db, kind, kind)
        new = [at for k, at in faults(db, max(now - DAY, told), now) if k == kind and at > told]
        if new and told < today:
            times = f"，前後 {len(new)} 次" if len(new) > 1 else ""
            return {"type": kind, "table": kind, "src": kind, "line": f"{_when(new[-1], now)}{FAULT_WORDS[kind]}{times}，是程式的問題，不是我沒做"}
    return None


# ---------- 她說過、還沒有下文的 ----------
def _hers(item):
    """當初就是她本人說的。程式記的、搬來的不算，她後來動過也一樣：那句不是她的原話。"""
    return item["by"] == "her"


def waiting(db, owner, now, days):
    """她本人說了、過了時間還沒有下文的，一件一列：答應他的在前，再照等了多久。"""
    out = []
    for item in her_log.matters(db, owner):
        if item["closed"] or not _hers(item) or item["kind"] not in her_log.OPENS:
            continue
        promised = item["to_him"] or item["kind"] == "promise"
        since = item["due_at"] + LATE_S if item["due_at"] else item["at"] + days * DAY
        if now >= since:
            out.append({**item, "type": "promise" if promised else "own", "since": since})
    return sorted(out, key=lambda i: (i["type"] != "promise", i["since"]))


def _again(db, item, now):
    """這件今天能不能再列：同一件一天最多一次；沒定時間的、列過 PASSES 次還沒動的，一週一次。"""
    seen = _shown(db, item)
    if not seen:
        return True
    weekly = not item["due_at"] or len(seen) >= PASSES
    return seen[-1] < _midnight(now) and (not weekly or now - seen[-1] >= 7 * DAY)


def _shown(db, item):
    """這件從上次有動靜以後，放到她眼前的時間（那次醒來正常結束的才算）。"""
    return [r[0] for r in db.execute(
        "SELECT m.at FROM mirror_log m JOIN xl_wake_runs w ON w.wake_id=m.wake_id AND w.finished IS NOT NULL AND w.outcome<>'error' "
        "WHERE m.type IN ('promise', 'own') AND m.src_table='her_log' AND m.src_id=? AND m.at>? ORDER BY m.at",
        (str(item["matter"]), item["at"])).fetchall()]


def ignored(db, owner, now):
    """答應他的事，隔著 APART_S 以上放到她眼前 PASSES 次都沒動的：[帳上哪一件]。"""
    out = []
    for item in waiting(db, owner, now, 0):
        apart = []
        for at in _shown(db, item) if item["type"] == "promise" else ():
            if not apart or at - apart[-1] >= APART_S:
                apart.append(at)
        if len(apart) >= PASSES:
            out.append(item["matter"])
    return out


def _said_line(db, item, now):
    word = "答應他" if item["type"] == "promise" else "說要"
    due = f"，那時候說{_when(item['due_at'], now)}" if item["due_at"] else ""
    if item["last_kind"] == "paused" and item["last_by"] == "her":
        due = f"，{_when(item['at'], now)}我說改天" + (f"（{_when(item['due_at'], now)}）" if item["due_at"] else "")
    return (f"我{_when(item['opened'], now)}{word}：「{_clip(item['what'], 80)}」{due}，到現在還沒有下文"
            + ("。這件是答應他的" if item["type"] == "promise" else "") + f"（mind_note 用 id={number(db, item)}）")


def number(db, item):
    import xl_mind  # noqa: PLC0415
    return xl_mind.number(db, int(item["src"])) if item["table"] == "xl_mind" else xl_mind.LEDGER + item["matter"]


# ---------- 說做完了，紀錄對不起來的 ----------
def unmatched(db, owner, now, visits=""):
    """[{type, table, src, line}]。只比有紀錄可查的：她說做完的那件指著一個網址、讀網頁的紀錄裡也有那一頁，而且每次都只讀到
    前面一小部分；或滑完她看過了，那次醒來一句話都沒留。紀錄沒有、壞掉、沒記長度的＝沒得對照，不列。"""
    out = []
    pages = _pages(visits)
    for item in her_log.matters(db, owner):
        if item["last_kind"] != "did" or item["last_by"] != "her" or item["same_as"] or now - item["at"] > CHECK_DAYS * DAY:
            continue
        urls = {_bare(ref) for table, ref in item["evidence"] if table == "ref" and str(ref).startswith("http")}
        reads = [r for u in urls for r in pages.get(u, ()) if r["at"] <= item["at"] + 60]
        if len(urls) == 1 and reads and all(r["chars"] and 0 < r["shown"] < r["chars"] * SHORT for r in reads):
            best = max(reads, key=lambda r: r["shown"] / r["chars"])
            out.append({"type": "read", "table": "her_log", "src": str(item["last"]), "line":
                        f"我{_when(item['at'], now)}說「{_clip(item['what'], 80)}」做完了，紀錄是那一頁只讀到前面"
                        f"（全部 {best['chars']} 字，看到 {best['shown']} 字）"})
    if her_log.has(db, "social_feed_runs") and her_log.has(db, "xl_wake_runs"):
        for run, at, ended, detail in db.execute(
                "SELECT id, at, COALESCE(ended, at), detail FROM social_feed_runs WHERE state IN ('ok', 'short') AND notes=0 AND at>=? ORDER BY at",
                (now - CHECK_DAYS * DAY,)).fetchall():
            if _look(detail).get("end") != "did":  # 她選擇不看、程式出錯、沒記下來的都不算
                continue
            wake = db.execute("SELECT at, finished FROM xl_wake_runs WHERE at>=? AND finished IS NOT NULL AND outcome<>'error' "
                              "ORDER BY at LIMIT 1", (ended,)).fetchone()
            if wake and not db.execute("SELECT 1 FROM her_log WHERE owner=? AND actor='her' AND at>=? AND at<=? "
                                       "AND NOT (src_table='life_sched' AND kind='did') LIMIT 1",  # 只定了下次幾點醒，不算有留話
                                       (str(owner), wake[0], wake[1] + 60)).fetchone():
                out.append({"type": "feed", "table": "social_feed_runs", "src": str(run), "line":
                            f"我{_when(at, now)}那次滑完有看，後來一句話都沒留下"})
    return out


def _look(detail):
    try:
        return (json.loads(detail or "{}") or {}).get("look") or {}
    except ValueError:
        return {}


def _bare(url):
    return str(url).split("#")[0].split("?")[0].rstrip("/")


def _pages(visits):
    out = {}
    try:
        lines = Path(visits).read_text(encoding="utf-8").splitlines() if visits else []
    except OSError:
        return out
    for line in lines[-1000:]:
        try:
            row = json.loads(line)
            out.setdefault(_bare(row["url"]), []).append(
                {"at": float(row["at"]), "chars": int(row["chars"]), "shown": int(row["shown"])})
        except (ValueError, KeyError, TypeError, AttributeError):
            continue  # 壞掉的一行＝沒得對照
    return out


# ---------- 這次醒來列哪一件 ----------
def pick(db, owner, now, visits=""):
    """這次醒來要列的那一件 {type, table, src, line, matter}；沒有就 None。她真的看到了才 mark。"""
    try:
        if not on(db, owner) or her_log.standby_state(db, owner) != "off":
            return None
        import xl_shared  # noqa: PLC0415
        rows = [i for i in waiting(db, owner, now, xl_shared.option(db, owner, "ob_mirror_days")) if _again(db, i, now)]
        mine = [{"type": i["type"], "table": "her_log", "src": str(i["matter"]), "matter": i["matter"], "id": number(db, i),
                 "line": _said_line(db, i, now)} for i in rows]
        if mine and mine[0]["type"] == "promise":
            return mine[0]
        fault = _fault(db, now)
        if fault or mine:
            return fault or mine[0]
        return next((u for u in unmatched(db, owner, now, visits) if not _last(db, u["type"], u["src"])), None)
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("mirror skipped", exc_info=True)
        return None


def mark(db, item, wake_id, now):
    """這一件真的放到她眼前了：記種類、來源、時間，不記內容。"""
    if item:
        with db:
            db.execute("INSERT INTO mirror_log (at, type, src_table, src_id, wake_id) VALUES (?, ?, ?, ?, ?)",
                       (float(now), item["type"], item["table"], str(item["src"]), str(wake_id)))


def _last(db, kind, src):
    return db.execute("SELECT COALESCE(MAX(at), 0) FROM mirror_log WHERE type=? AND src_id=?", (kind, str(src))).fetchone()[0]


def health(db, owner, now=None):
    """{"faults": {原因: {n, last_at}}, "promises_waiting": 幾件}；24 小時內沒事就回 None。只有種類、次數、時間。"""
    now = time.time() if now is None else float(now)
    out, by = {}, {}
    for kind, at in faults(db, now - DAY, now):
        got = by.setdefault(kind, {"n": 0, "last_at": 0})
        got.update(n=got["n"] + 1, last_at=int(at))
    if by:
        out["faults"] = by
    if owner and her_log.has(db, "her_log") and her_log.has(db, "xl_wake_runs"):
        waits = ignored(db, owner, now)
        if waits:
            out["promises_waiting"] = len(waits)
    return out or None


# ---------- 每週一段 ----------
def weekly(db, owner, now=None, archive=None):
    """這週的一段字：答應他幾件、做到幾件、放下幾件和她寫的原因，她自己想做的，程式害她沒做成幾次。不寫達成率。
帳現在不能讀回空字串。"""
    now = time.time() if now is None else float(now)
    since = now - 7 * DAY
    standby = [(a, b) for state, a, b in her_log.standby_spans(db, str(owner)) if state != "off"]
    hidden = lambda at: any(a <= at < b for a, b in standby)  # noqa: E731
    items = [i for i in her_log.matters(db, owner) if not i["same_as"] and i["kind"] in her_log.OPENS
             and not hidden(i["opened"]) and not hidden(i["at"])]
    if her_log.standby_state(db, owner) != "off":
        return ""
    lines = []
    for promised, start in ((True, "這週她答應你 {} 件事"), (False, "她自己想做的，這週記了 {} 件")):
        rows = [i for i in items if (i["to_him"] or i["kind"] == "promise") == promised]
        new = [i for i in rows if i["opened"] >= since and (promised or i["by"] == "her")]
        ended = [i for i in rows if i["at"] >= since and i["last_by"] == "her"]
        did, dropped = ([i for i in ended if i["last_kind"] == k] for k in ("did", "dropped"))
        if new or did or dropped:
            lines.append(start.format(len(new)) + f"；做到 {len(did)} 件，放下 {len(dropped)} 件。")
            lines += [f"  放下「{_clip(i['what'], 40)}」：{_clip(i['why'], 80) or '沒寫原因'}" for i in dropped]
    by = {}
    for kind, _at in faults(db, since, now):
        by[kind] = by.get(kind, 0) + 1
    if by:
        top = max(by, key=by.get)
        lines.append(f"有 {sum(by.values())} 次是程式的問題，主要是：{FAULT_WORDS[top].replace('我', '她')}（{by[top]} 次）。")
    if not lines:
        lines.append("這週帳上沒有她答應的、想做的事。")
    import xl_idle  # noqa: PLC0415
    used = xl_idle.own_counts(db, archive, now)
    unused = [name for name, _tool, n in used if not n]
    lines.append("她自己的東西這週用了：" + "、".join(f"{name} {n} 次" for name, _tool, n in used)
                 + (f"。一次都沒有的：{'、'.join(unused)}。" if unused else "。"))
    return "\n".join(lines)


def write_weekly(db, owner, folder, now=None, *, archive=None):
    """每週摘要的文字檔（mirror_weekly.txt，蓋掉上週的），回路徑；沒東西可寫回 None。不通知他。"""
    now = time.time() if now is None else float(now)
    text = weekly(db, owner, now, archive)
    if not text:
        return None
    path = Path(folder) / "mirror_weekly.txt"
    path.write_text(f"{datetime.datetime.fromtimestamp(now):%Y/%m/%d %H:%M}（往前七天）\n{text}\n", encoding="utf-8")
    return path


def _midnight(now):
    return datetime.datetime.combine(datetime.datetime.fromtimestamp(now).date(), datetime.time()).timestamp()


def _when(at, now):
    import xl_shared  # noqa: PLC0415
    return xl_shared.when(at, now)


def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"

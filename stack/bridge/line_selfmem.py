"""

不另做一套記憶：把她自己做過、說過的事（主動傳給他的話、深查報告、桌寵上回他的話、讀過的文章影片和她的筆記、
她發的日常）轉成第一人稱事實句，經 line_memory._write（同一條 outbox）寫進他用的同一個記憶庫，
path 是 `line/self`。記憶頁、每輪撈相關、夜間整理看到的都是同一批。

- 原表不搬、不改：每筆記 (來源, 原表 id) → memory_id（selfmem_sync），同一筆不重寫。
- 句子一律第一人稱、帶日期、指回原表（source 欄），問「上個月你查的那個」撈得到也查得回。
- `line/self` 不在 line_memory.MEMORY_PATHS 裡：記憶審查不會把它當成他的事改寫或合併（_replaceable 為假）。
- 不模擬遺忘：寫進去就留著，只做可逆整併（夜間整理另外處理）。
- 任何一筆壞掉就跳過，不擋別的。

抄誰：Generative Agents 記憶流（每件事一句、
時間戳、可檢索）、dsh-fish lib/use.js（各子系統寫同一本帳）、dafeiyu-life owner-recent-life.mjs（讀物分深淺）。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime

LOG = logging.getLogger("line_selfmem")

PATH = "line/self"
TYPE = "context"
LABEL = "selfmem"
LOOKBACK_DAYS = 35   # 第一次開或停了一陣子，往回補多久
BATCH = 400          # 一天最多寫幾筆（第一次補 35 天通常一天補完）
TEXT_MAX = 320       # 一句最多幾字

WHERE = {"pet": "在桌寵上跟他說", "said:card": "寄明信片給他", "said:remind": "提醒他", "said:brief": "傳早報給他", "said:care": "紀念日傳給他",
         "said:recall": "跟他回顧", "said:post": "跟他分享日常", "said:price": "傳價格提醒給他",
         "said:deep": "", "said:petchat": "在桌寵上回他"}


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS selfmem_sync (src TEXT PRIMARY KEY, memory_id TEXT, at REAL NOT NULL)")


def record_fact(ledger, src, at, content):
    """月度章節用（line_month 跑在記憶那份 DB，讀不到她的帳）：每條寫進記憶的也在 ledger 留一份（依日）。"""
    if ledger is None:
        return
    with ledger:
        ledger.execute("CREATE TABLE IF NOT EXISTS selfmem_facts (src TEXT PRIMARY KEY, day TEXT NOT NULL, "
                       "content TEXT NOT NULL, at REAL NOT NULL)")
        ledger.execute("INSERT OR REPLACE INTO selfmem_facts (src, day, content, at) VALUES (?, ?, ?, ?)",
                       (src, _day(at), content, float(at or 0)))


def facts_by_day(ledger, start, end):
    """{day: [content…]}，start <= day < end；沒有表就空的。"""
    if ledger is None or not _table(ledger, "selfmem_facts"):
        return {}
    out = {}
    for day, content in ledger.execute("SELECT day, content FROM selfmem_facts WHERE day >= ? AND day < ? "
                                       "ORDER BY at, src", (start, end)):
        out.setdefault(day, []).append(content)
    return out


def _day(at):
    try:
        return datetime.fromtimestamp(float(at)).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return ""


def _clip(text, limit=TEXT_MAX):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _said(db, owner, since):
    """reachout_log：她主動對他說過的話（心跳、桌寵、提醒、早報、深查、桌寵回話…）。"""
    if not owner or not _table(db, "reachout_log"):
        return
    rows = db.execute("SELECT id, channel, at, text FROM reachout_log WHERE sender=? AND at>=? "
                      "ORDER BY at, id", (owner, since)).fetchall()
    for rid, channel, at, text in rows:
        body = _clip(text)
        if not body:
            continue
        where = WHERE.get(str(channel or ""))
        if where == "":  # 深查那句本身就是第一人稱（「我把…查完整理成報告傳給他了」）
            sentence = body
        else:
            sentence = f"我{where or '主動傳給他'}：「{body}」"
        yield f"reach:{rid}", at, f"【我自己的事】{_day(at)} {sentence}", {"table": "reachout_log", "id": rid}


POSTS = ("ig_login", "threads_login", "instagram", "threads")  # 這幾種來源＝滑到的、別人發的貼文


def _notes(db, since):
    """ownlife_notes：她自己讀過、看過的東西和她寫的筆記。"""
    if not _table(db, "ownlife_notes"):
        return
    rows = db.execute("SELECT id, day, at, source, title, note, liked, url FROM ownlife_notes WHERE at>=? "
                      "ORDER BY at, id", (since,)).fetchall()
    for nid, day, at, source, title, note, liked, url in rows:
        what = _clip(title, 80) or "一篇東西"
        where = f"在{_clip(source, 20)}" if source else ""
        feel = "，很喜歡" if liked else ""
        if source in POSTS and url:  # 寫明是別人發的：不寫的話，她會把貼文的話當成他說過的
            sentence = f"我滑到別人發的貼文〈{what}〉{feel}，我自己記的：{_clip(note, 400)}（{url}）"
        elif source == "owner_shared":
            sentence = f"他傳給我看〈{what}〉{feel}，我自己記的：{_clip(note, 400)}" + (f"（{url}）" if url else "")
        else:
            sentence = f"我{where}看了〈{what}〉{feel}，我的筆記：{_clip(note, 200)}"
        yield f"note:{nid}", at, f"【我自己的事】{day or _day(at)} {sentence}", {"table": "ownlife_notes", "id": nid}


def post_notes(db, since):
    """滑 IG、Threads 記下的那幾篇，facts 的 src：my_log 的 kind=feed 用。"""
    if not _table(db, "ownlife_notes"):
        return set()
    return {f"note:{r[0]}" for r in db.execute(
        f"SELECT id FROM ownlife_notes WHERE at>=? AND source IN ({','.join('?' * len(POSTS))})", (since, *POSTS))}


def _posts(db, since):
    """ownlife_days：她那天真的發出去的日常（post_status=sent 才算）。"""
    if not _table(db, "ownlife_days"):
        return
    rows = db.execute("SELECT day, post_at, post_status, post_text FROM ownlife_days WHERE post_at>=? "
                      "ORDER BY post_at", (since,)).fetchall()
    for day, at, status, text in rows:
        if str(status or "") != "sent" or not str(text or "").strip():
            continue
        yield (f"post:{day}", at, f"【我自己的事】{day} 我發了一則日常：「{_clip(text, 240)}」",
               {"table": "ownlife_days", "id": day})


INNER = {"promise": "我答應過他", "like": "我說過我喜歡", "over": "我說過我膩了", "dislike": "我說過我不喜歡", "view": "我的看法",
         "fact": "我說過我自己"}


def _moods(db, owner, since):
    """mood_events／mood_event_log：她自己記下的心裡的事、她自己改的收尾。
    只記發生過的事和她自己寫的收尾狀態，不記心情名稱或數值（舊 mood_log 的標籤不再搬）。"""
    if not owner or not _table(db, "mood_events"):
        return
    rows = db.execute("SELECT id, at, what FROM mood_events WHERE sender=? AND at>=? AND invalid_at IS NULL "
                      "AND origin='her' ORDER BY at, id", (owner, since)).fetchall()
    for eid, at, what in rows:
        yield (f"mood:event:{eid}", at, f"【我自己的事】{_day(at)} 我心裡記了一件事：{_clip(what, 160)}",
               {"table": "mood_events", "id": eid})
    if not _table(db, "mood_event_log"):
        return
    rows = db.execute("SELECT l.id, l.at, e.what, l.closure_after FROM mood_event_log l JOIN mood_events e "
                      "ON e.id=l.event_id WHERE e.sender=? AND l.at>=? AND l.kind='closure' AND e.invalid_at IS NULL "
                      "ORDER BY l.at, l.id", (owner, since)).fetchall()
    for lid, at, what, closure in rows:
        yield (f"mood:closure:{lid}", at,
               f"【我自己的事】{_day(at)} 「{_clip(what, 80)}」這件事，我覺得{_clip(closure, 20)}",
               {"table": "mood_event_log", "id": lid})


def _inner(db, owner, since):
    """inner_self：她自己說過的喜好、看法、答應過的事（status=active；含穩度）。"""
    if not owner or not _table(db, "inner_self"):
        return
    cols = {row[1] for row in db.execute("PRAGMA table_info(inner_self)").fetchall()}
    has_stance, changed = "stance" in cols, "COALESCE(changed, 0)" if "changed" in cols else "0"
    sel = ("SELECT id, kind, text, at, status, COALESCE(stance, 'view'), " if has_stance
           else "SELECT id, kind, text, at, status, 'view', ") + changed + " "
    rows = db.execute(sel + "FROM inner_self WHERE sender=? "
                      "AND status IN ('active', 'superseded') AND at>=? ORDER BY at, id", (owner, since)).fetchall()
    tag_map = {"admit": "（我認下）", "guess": "（我猜的）"}
    for iid, kind, text, at, status, stance, moved in rows:
        body = _clip(text, 200)
        if not body:
            continue
        tag = tag_map.get(str(stance or "view"), "") + ("（改變了想法）" if moved else "")
        said = f"{INNER.get(str(kind), '我說過')}：{body}{tag}"
        if status == "superseded":  # 改口前的那句：留著當經過，標明後來改口了（不當現在的我）
            yield f"inner-old:{iid}", at, f"【我自己的事】{_day(at)} 我以前{said}（後來改口了，現在不算）", \
                {"table": "inner_self", "id": iid}
        else:
            yield f"inner:{iid}", at, f"【我自己的事】{_day(at)} {said}", {"table": "inner_self", "id": iid}


WORK_WORDS = {"done": "做完了", "partial": "只做到一半", "pending": "還在等結果", "failed": "沒做成"}


def record_work(db, owner, request_id, outcome, tools, ask, reply, at=None):
    """她在電腦上幫他做的工作（xl_host 交辦那一輪）也記一筆她自己的帳；記不了不影響回覆。"""
    if db is None or not owner or not request_id:
        return False
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS selfwork_log (request_id TEXT PRIMARY KEY, sender TEXT NOT NULL, "
                       "at REAL NOT NULL, outcome TEXT NOT NULL, tools TEXT NOT NULL, ask TEXT NOT NULL, "
                       "reply TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO selfwork_log (request_id, sender, at, outcome, tools, ask, reply) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (str(request_id), str(owner), float(at if at is not None else time.time()), str(outcome),
                        ",".join(str(t) for t in (tools or ())[:6]), _clip(ask, 200), _clip(reply, 400)))
        import her_log_old  # noqa: PLC0415 - 同時進她的帳
        her_log_old.follow(db, "selfwork_log", owner=str(owner))
        return True
    except Exception as exc:  # noqa: BLE001
        LOG.warning("selfwork record skipped (%s)", type(exc).__name__)
        return False


def _only_recall(tools):
    """只用了記憶／翻自己帳的工具（my_log…）＝只是回想，不是幫他做事。"""
    import xl_work  # noqa: PLC0415 - 同一組判斷（xl_work.MEMORY_TOOLS），不另寫一份

    names = [t.strip() for t in str(tools or "").split(",") if t.strip()]
    return bool(names) and all(xl_work.MEMORY_TOOLS.search(t) for t in names)


def _work(db, owner, since):
    """selfwork_log：她在電腦上幫他做過的工作（交辦、做到哪、怎麼回他）。"""
    if not owner or not _table(db, "selfwork_log"):
        return
    rows = db.execute("SELECT request_id, at, outcome, tools, ask, reply FROM selfwork_log WHERE sender=? AND at>=? "
                      "ORDER BY at", (owner, since)).fetchall()
    import her_log  # noqa: PLC0415
    rows = her_log.standing(db, owner, "selfwork_log", rows)
    heard = her_log.heard(db, owner, [r[0] for r in rows if str(r[0]).startswith(OLD_PREFIX)])
    for rid, at, outcome, tools, ask, reply in rows:
        if _only_recall(tools):
            continue
        if rid in heard and heard[rid] != ask:  # 以前配錯句子的，帳上是重新配過的；那時的回覆也是配錯的，不帶
            ask, reply = heard[rid], ""
        used = f"（用了 {tools}）" if tools else ""
        said = f"，我回他：「{_clip(reply, 160)}」" if reply else ""
        done = WORK_WORDS.get(outcome, '做了')
        if str(ask or "").strip():
            sentence = f"他請我在電腦上「{_clip(ask, 80)}」，我{done}{used}{said}"
        else:  # 舊路徑只留下工具和時間，他那句話沒留下：照實說細節沒留下，不編
            sentence = f"我在電腦上幫他做了一件事（他那句話沒留下來），我{done}{used}{said}"
        yield f"work:{rid}", at, f"【我自己的事】{_day(at)} {sentence}", {"table": "selfwork_log", "id": rid}


# ---------- 舊路徑的電腦工作補帳 ----------
# 舊版走另一條路徑（line → dsh_service，會話 id 是他那條 dsh_sessions.session_id）在電腦上幫他做事，
# 沒有 selfwork_log（record_work 只在新路徑 xl_host._task_status），所以她記憶裡有、帳上沒有，
# 問起來就變成「來源不明」。這裡把 DSH 自己的稽核檔（runtime/dsh-line/audit/tasks-*.jsonl，只有工具名和時間，
# 沒有內容）補進 selfwork_log。
OLD_PREFIX = "old:"
OLD_PAIR_AFTER = 900   # task 的 ts 是開工那刻，封存是回完才寫：他那句一定在開工之後（通常一分鐘上下）


def _audit_dir(db, audit_dir=None):
    import os  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    if audit_dir:
        return Path(audit_dir)
    if os.environ.get("LINE_SELFMEM_AUDIT_DIR"):
        return Path(os.environ["LINE_SELFMEM_AUDIT_DIR"])
    try:  # 正式 DB 在 runtime/phone/line.sqlite3 → runtime/dsh-line/audit；記憶體 DB／暫存 DB 沒有就不補
        row = next((r for r in db.execute("PRAGMA database_list") if r[1] == "main"), None)
    except Exception:  # noqa: BLE001
        return None
    if not row or not row[2]:
        return None
    return Path(row[2]).resolve().parent.parent / "dsh-line" / "audit"


def _audit_ts(value):
    try:
        return time.mktime(time.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S"))  # DSH 稽核寫的是本機時間
    except (TypeError, ValueError, OverflowError):
        return None


def _archive_turns(db, owner, archive=None):
    """封存庫裡這個人跟她的對話：[(ts, 他那句, 她的回覆, 他那句的 msg_id)]，舊的在前。讀不到就回空的（照實說細節沒留下）。
    系統自己塞的那種（她主動開口、桌寵選單）不是他說的話，不算；同一段對話才配成一輪。"""
    from contextlib import closing  # noqa: PLC0415
    import last_heard  # noqa: PLC0415
    import line_topics  # noqa: PLC0415
    import mylog_mcp  # noqa: PLC0415 - 封存庫放哪、怎麼唯讀開都在那裡

    row = next((r for r in db.execute("PRAGMA database_list") if r[1] == "main"), None)
    if not _table(db, "chats") or not (archive or (row and row[2])):
        return []
    conn = mylog_mcp._open_archive(mylog_mcp.archive_path(row[2] if row else "", archive))
    if not conn:
        return []
    not_his = tuple(p.rstrip("%") for p in last_heard.NOT_HIS)
    turns = []
    with closing(conn):
        for (chat_id,) in db.execute("SELECT DISTINCT chat_id FROM chats WHERE sender=?", (owner,)).fetchall():
            turn = None
            for role, content, ts, msg_id in conn.execute(
                    "SELECT role, content, ts, msg_id FROM archive WHERE chat_id=? ORDER BY ts, rowid", (chat_id,)):
                if role == "user":
                    turn = None if str(content).startswith(not_his) else [
                        float(ts), line_topics.strip_markers(content), "", msg_id]
                    if turn:
                        turns.append(turn)
                elif role == "assistant" and turn and not turn[2]:
                    turn[2] = str(content)
    return sorted(turns, key=lambda t: t[0])


def old_tasks(db, owner, audit_dir=None):
    """稽核檔裡舊路徑在電腦上做過的事：[(開工時間, 工具, 那一行)]，舊的在前。"""
    import json  # noqa: PLC0415
    import xl_work  # noqa: PLC0415

    if db is None or not owner or not _table(db, "dsh_sessions"):
        return []
    folder = _audit_dir(db, audit_dir)
    if folder is None or not folder.is_dir():
        return []
    sessions = {str(r[0]) for r in db.execute("SELECT session_id FROM dsh_sessions WHERE sender=?", (owner,))
                if str(r[0] or "").strip()}
    if not sessions:
        return []
    tasks = []
    for path in sorted(folder.glob("tasks-*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line) if line.strip() else None
            except ValueError:
                continue
            if not isinstance(row, dict) or str(row.get("gen_ai.conversation.id") or "") not in sessions:
                continue
            tools = [str(t) for t in (row.get("tools") or ()) if not xl_work.MEMORY_TOOLS.search(str(t))]
            at = _audit_ts(row.get("ts"))
            if tools and at is not None:
                tasks.append((at, tools, row))
    return sorted(tasks, key=lambda task: task[0])


def pair_turn(tasks, i, turns):
    """第 i 件配到哪一輪：開工之後、下一件開工之前的第一輪就是這件（一次只做一件，回完才封存）；沒有就回 None。"""
    at = tasks[i][0]
    end = min([at + OLD_PAIR_AFTER] + [task[0] for task in tasks[i + 1:] if task[0] > at][:1])
    return next((turn for turn in turns if at < turn[0] <= end), None)


def import_oldwork(db, owner, audit_dir=None, archive=None):
    """舊路徑在電腦上做過的事補進 selfwork_log（request_id＝old:<開工時間>，同一筆不重補）；回傳補了幾筆。"""
    tasks = old_tasks(db, owner, audit_dir)
    if not tasks:
        return 0
    done = set()
    if _table(db, "selfwork_log"):
        done = {r[0] for r in db.execute("SELECT request_id FROM selfwork_log WHERE request_id LIKE ?",
                                         (OLD_PREFIX + "%",))}
    if all(f"{OLD_PREFIX}{row.get('ts')}" in done for _at, _tools, row in tasks):
        return 0  # 都補過了，不用再開封存庫
    try:
        turns = _archive_turns(db, owner, archive)
    except Exception as exc:  # noqa: BLE001 - 封存讀不到：工作照補，只是沒有他那句話
        LOG.warning("selfmem old work archive read failed (%s)", type(exc).__name__)
        turns = []
    added = 0
    for i, (at, tools, row) in enumerate(tasks):
        rid = f"{OLD_PREFIX}{row.get('ts')}"
        if rid in done:
            continue
        if row.get("error"):
            outcome = "failed"
        elif row.get("aborted") or str(row.get("finish") or "completed") not in ("completed", "stop", "ok"):
            outcome = "partial"
        else:
            outcome = "done"
        turn = pair_turn(tasks, i, turns)
        ask, reply = turn[1:3] if turn else ("", "")  # 沒配到就是那句話沒留下來
        if record_work(db, owner, rid, outcome, tools, ask, reply, at=at):
            added += 1
            done.add(rid)
    return added


def _feed(db, since):
    """social_feed_runs：她自己滑 IG／Threads 的每一回合（滑了幾則、記了幾篇；沒滑成也是她的事）。"""
    if not _table(db, "social_feed_runs"):
        return
    import social_look  # noqa: PLC0415
    rows = db.execute("SELECT id, at, state, ig, threads, notes, detail, ended FROM social_feed_runs WHERE at>=? ORDER BY at, id",
                      (since,)).fetchall()
    for fid, at, state, ig, threads, notes, detail, ended in rows:
        detail = json.loads(detail or "{}")
        look = detail.get("look") or {}
        if look:  # 她自己看的（看了、選擇不看、程式出錯沒看到）
            if look.get("end") not in social_look.ENDS:  # 畫面還開著，看完再記
                continue
            line = social_look.look_line({"at": float(at), "ig": ig, "threads": threads, **look})
            sentence = "我 " + line.partition(" ")[2]  # 日期前面已經有了
        elif state == "ok":
            seen = "、".join(f"{name}（看了 {n} 則）" for name, n in (("IG", ig), ("Threads", threads)) if n)
            if not seen:
                continue
            if detail.get("scroll"):  # 她自己一步一步滑的：滑完了再記這一句，做了什麼一起講（每一步在 _scrolls）
                import social_scroll  # noqa: PLC0415
                if not detail.get("left") and time.time() - float(ended or at) < social_scroll.RUN_GAP_S:
                    continue
                did = social_scroll.did_words(detail.get("did"))
                seen += f"，{did}" if did else "，沒有按讚、收藏或追蹤"  # 筆記寫喜歡不等於按了讚
            sentence = f"我滑了一下 {seen}" + (f"，挑了 {notes} 篇記筆記" if notes else "" if detail.get("scroll") else "，沒有想記下來的")
        elif state == "gaming":
            sentence = "我本來想滑 IG／Threads，看他在打遊戲，就先不滑，電腦讓給他"
        elif state in ("blocked", "error", "no_browser"):
            sentence = "我想滑 IG／Threads，但那次沒滑成"
        else:
            continue
        yield f"feed:{fid}", at, f"【我自己的事】{_day(at)} {sentence}", {"table": "social_feed_runs", "id": fid}


def _scrolls(db, owner, since):
    """她自己滑的時候每一步（讚了哪則、追蹤誰、點開什麼、當時怎麼想）：原文在她的帳 her_log，這裡只讀。細的只給 my_log（LEDGER_ONLY）。"""
    if not _table(db, "her_log"):
        return
    for item, at, text in db.execute("SELECT src_id, at, text FROM her_log WHERE owner=? AND src_table='social' AND at>=? ORDER BY at, id",
                                     (str(owner), since)).fetchall():
        yield f"feedstep:{item}", at, f"【我自己的事】{_day(at)} {time.strftime('%H:%M', time.localtime(at))} {text}", {"table": "social", "id": item}


def feed_counts(db, since, until=None):
    """這段時間她滑 IG／Threads 的合計：{runs, ig, threads, notes}（只算真的滑成的回合）；沒表或沒滑過回 None。
    「看了」＝滑過的則數（ig、threads），「記了」＝挑出來寫成筆記的篇數（notes），兩個不能混。"""
    if db is None:
        return None
    until = time.time() + 86400 if until is None else until
    row = (0, 0, 0, 0)
    if _table(db, "social_feed_runs"):
        row = db.execute("SELECT COUNT(*), COALESCE(SUM(ig), 0), COALESCE(SUM(threads), 0), COALESCE(SUM(notes), 0) "
                         "FROM social_feed_runs WHERE COALESCE(ig, 0) + COALESCE(threads, 0) > 0 "
                         "AND COALESCE(json_extract(detail, '$.look.end'), CASE state WHEN 'ok' THEN 'did' END)='did' "
                         "AND at>=? AND at<?", (since, until)).fetchone() or row
    # 筆記照來源分 IG／Threads
    ig_notes = threads_notes = 0
    if _table(db, "ownlife_notes"):
        marks = ",".join("?" * len(IG_NOTE_SOURCES + THREADS_NOTE_SOURCES))
        for source, n in db.execute(f"SELECT source, COUNT(*) FROM ownlife_notes WHERE at>=? AND at<? "
                                    f"AND source IN ({marks}) GROUP BY source",
                                    (since, until, *IG_NOTE_SOURCES, *THREADS_NOTE_SOURCES)).fetchall():
            if source in IG_NOTE_SOURCES:
                ig_notes += int(n or 0)
            else:
                threads_notes += int(n or 0)
    if not row[0] and not ig_notes and not threads_notes:
        return None
    return {"runs": int(row[0] or 0), "ig": int(row[1] or 0), "threads": int(row[2] or 0), "notes": int(row[3] or 0),
            "ig_notes": ig_notes, "threads_notes": threads_notes}


IG_NOTE_SOURCES = ("instagram", "ig_login")
THREADS_NOTE_SOURCES = ("threads", "threads_login")


def feed_words(counts):
    """feed_counts → 「滑了 2 次：IG 看了 10 則、Threads 看了 30 則，挑了 6 篇記筆記（這段時間的筆記裡 IG 來的 2 篇…）」；
    None 回 ""。沒整回合滑、但有 IG／Threads 來的筆記 → 「記了 IG 的筆記 2 篇」。"""
    if not counts:
        return ""
    by = "、".join(f"{name} 的筆記 {counts.get(key, 0)} 篇" for name, key in
                  (("IG", "ig_notes"), ("Threads", "threads_notes")) if counts.get(key))
    if not counts.get("runs"):
        return f"記了 {by}" if by else ""
    seen = "、".join(f"{name} 看了 {counts[key]} 則" for name, key in (("IG", "ig"), ("Threads", "threads")))
    kept = f"，挑了 {counts['notes']} 篇記筆記" if counts["notes"] else "，沒有記筆記"
    tail = f"（這段時間記的 {by}）" if by else ""
    return f"滑了 {counts['runs']} 次：{seen}{kept}{tail}"


def _mind(db, owner, since):
    """xl_mind：她自己心裡掛著的事（只讀最新鏈；想做與做完用不同字眼區分）。"""
    if not owner or not _table(db, "xl_mind"):
        return
    import xl_mind  # noqa: PLC0415
    import xl_shared  # noqa: PLC0415
    old = xl_shared.old_marks(db, "xl_mind")
    for row in xl_mind.recent(db, owner, since=since, limit=120):
        kind_label = xl_mind.KIND_LABELS.get(row["kind"], row["kind"])
        why = f"（{_clip(row['why'], 100)}）" if row.get("why") else ""
        if row["state"] == "done":
            chain = xl_mind.chain(db, row["id"])  # 收掉時寫的那句是結果，不是當初的原因：分清楚她才不會當成還沒做完
            if why and len(chain) > 1 and chain[-2]["why"] != row["why"]:
                why = f"（後來：{_clip(row['why'], 100)}）"
            sentence = f"這件已經做完了（{kind_label}）：{_clip(row['what'], 120)}{why}"
        elif row["state"] == "dropped":
            sentence = f"我決定先放下之前記下的事（{kind_label}）：{_clip(row['what'], 120)}{why}"
        elif row["state"] == "doing":
            sentence = f"我正在進行（{kind_label}）：{_clip(row['what'], 120)}{why}"
        elif row["state"] == "later":
            sentence = f"我記著稍後要做（{kind_label}）：{_clip(row['what'], 120)}{why}"
        else:
            sentence = f"我心裡想著（{kind_label}）：{_clip(row['what'], 120)}{why}"
        sentence = (xl_shared.OLD_WORDS["xl_mind"] if row["id"] in old else "") + sentence
        yield f"xl_mind:{row['id']}", row["at"], f"【我自己的事】{row['day'] or _day(row['at'])} {sentence}", {
            "table": "xl_mind", "id": row["id"]
        }


def _decisions(db, since):
    """ownlife_decisions：她每次自主決定接下來做什麼與理由。"""
    if not _table(db, "ownlife_decisions"):
        return
    action_words = {
        "social": "去滑 IG／Threads", "read": "去找東西看", "post": "寫今天的日常貼文",
        "reach": "主動找他聊聊", "reflect": "整理自己的想法", "later": "等一下再決定", "rest": "先休息",
        "next": "接續看下一篇", "dig": "順著這個主題深挖下去", "drop": "換別的看", "stop": "先看到這裡",
    }
    rows = db.execute(
        "SELECT id, day, at, stage, action, topic, reason FROM ownlife_decisions WHERE at>=? ORDER BY at, id",
        (since,),
    ).fetchall()
    for did, day, at, stage, action, topic, reason in rows:
        label = action_words.get(str(action or ""), str(action or ""))
        what = f"「{label}」" + (f"（主題：{_clip(topic, 40)}）" if str(topic or "").strip() else "")
        why = f"，因為{_clip(reason, 120)}" if str(reason or "").strip() else ""
        prefix = "看文章後" if stage == "after_read" else ""
        yield (
            f"ownlife_decide:{did}",
            at,
            f"【我自己的事】{day or _day(at)} 我{prefix}決定{what}{why}",
            {"table": "ownlife_decisions", "id": did},
        )


# 她現在自己做的選擇。
# 都是已經有的帳，只讀不另記：改變帳（她換成在做什麼、改人設、調自己的設定）、她主動做的動作。沒寫理由就不寫「因為」。
_CHOICE_SYSTEMS = {"doing": "去做", "persona": "改了人設", "setting": "調了自己的設定", "rotation": "換了自己的安排"}
_CHOICE_ACTS = {"say": "主動跟他說", "card": "寄明信片給他", "social": "去滑 IG／Threads", "post": "貼到日常頻道", "pet": "在他桌面冒泡泡"}


def _choices(db, since):
    if _table(db, "self_change_log"):
        import xl_idle  # noqa: PLC0415
        import xl_selfchange  # noqa: PLC0415
        dead = xl_selfchange.rolled_back(db)
        marks = ",".join("?" * len(_CHOICE_SYSTEMS))
        for cid, at, system, item, after, diff, why in db.execute(
                f"SELECT id, at, system, item, after, diff, reason_her FROM self_change_log WHERE actor='her' AND at>=? "
                f"AND system IN ({marks}) ORDER BY id", (since, *_CHOICE_SYSTEMS)).fetchall():
            if cid in dead:
                continue
            if system == "doing":
                what = json.loads(after or '""')
            elif system == "persona":
                what = xl_idle._persona_change(db, item, after)  # noqa: SLF001
            elif system == "setting":
                import xl_want  # noqa: PLC0415
                what = f"{xl_want.change_label(item)}：{diff}"
            else:
                what = f"{item}：{diff}"
            tail = f"，因為{_clip(why, 120)}" if str(why or "").strip() else ""
            yield (f"decide:{cid}", at, f"【我自己的事】{_day(at)} 我決定{_CHOICE_SYSTEMS[system]}：{_clip(what, 120)}{tail}",
                   {"table": "self_change_log", "id": cid})
    if _table(db, "xl_idle_acts"):
        for aid, at, kind, payload, state in db.execute(
                "SELECT id, at, kind, payload, state FROM xl_idle_acts WHERE at>=? ORDER BY id", (since,)).fetchall():
            data = json.loads(payload or "{}")
            why = str(data.get("why") or "").strip()
            if kind not in _CHOICE_ACTS or not why:  # 沒寫理由的，說過、滑過本來就在別的帳
                continue
            what = f"：{_clip(data['text'], 80)}" if data.get("text") else ""
            miss = "" if state in ("sent", "done", "queued", "sending") else "（後來沒做成）"
            yield (f"decide:act{aid}", at, f"【我自己的事】{_day(at)} 我決定{_CHOICE_ACTS[kind]}{what}，因為{_clip(why, 120)}{miss}",
                   {"table": "xl_idle_acts", "id": aid})


def _views(db, owner, since):
    """xl_cabinet：她自己想清楚的看法（my_views），現在的說法。讀帳時才有這一格。"""
    import her_log  # noqa: PLC0415
    if not _table(db, "xl_cabinet") or not her_log.reading(db, owner):
        return
    import xl_cabinet  # noqa: PLC0415
    for row in xl_cabinet.rows(db, owner):
        if row["at"] >= since:
            because = f"（因為{_clip(row['because'], 100)}）" if row["because"] else ""
            topic = f"〈{_clip(row['topic'], 40)}〉" if row["topic"] else ""
            yield (f"view:{row['id']}", row["at"],
                   f"【我自己的事】{_day(row['at'])} 我的看法{topic}：{_clip(row['text'], 200)}{because}",
                   {"table": "xl_cabinet", "id": row["id"]})


def _wakes(db, owner, since):
    """她自己醒來時寫下的（xl_wake_runs.note）。一天幾十筆，只給 my_log 查，不進記憶庫（LEDGER_ONLY）。"""
    import xl_shared  # noqa: PLC0415
    for row in xl_shared.wakes(db, owner, since, float("inf"), limit=5000):
        when = datetime.fromtimestamp(row.at).strftime("%Y-%m-%d %H:%M")
        yield row.src, row.at, f"【我自己的事】{when} 我醒來時想：{row.text}", {"table": "xl_wake_runs", "id": row.src[5:]}


def _his(db, owner, since):
    """他對我做的（his_acts）：一天一種一筆。每天過完由 day_digests 寫一句進記憶庫，細的只給 my_log（LEDGER_ONLY）。"""
    import his_acts  # noqa: PLC0415
    for one in his_acts.days(db, owner, since):
        first, last = (datetime.fromtimestamp(one[k]).strftime("%H:%M") for k in ("first", "last"))
        yield (f"his:{one['id']}", one["last"], f"【我自己的事】{_day(one['last'])} {first}{f'～{last}' if last != first else ''} "
               f"他{his_acts.say(one, '我')}", {"table": "his_acts", "id": one["id"]})


def _phone(db, owner, since):
    """他手機上的通知、用了什麼 App、我看過他手機的什麼（app_phone）。和 _his 一樣：每天一句進記憶庫，細的只給 my_log。"""
    import app_phone  # noqa: PLC0415
    for ident, at, text in app_phone.recent(db, since):
        yield f"phone:{ident}", at, f"【我自己的事】{_day(at)} {text}", {"table": "phone_notices", "id": ident}


SOURCES = {"his": "his_acts", "phone": "phone_notices", "reach": "reachout_log", "note": "ownlife_notes", "post": "ownlife_days", "mood:event": "mood_events",
           "mood:closure": "mood_event_log", "inner": "inner_self", "inner-old": "inner_self", "work": "selfwork_log",
           "feed": "social_feed_runs", "feedstep": "social", "xl_mind": "xl_mind", "ownlife_decide": "ownlife_decisions",
           "decide": "self_change_log", "wake": "xl_wake_runs", "view": "xl_cabinet"}


def source_of(src):
    """facts 的 src → (表, 編號)；認不得的回 ("", "")。"""
    src = str(src or "")
    if src.startswith("decide:act"):
        return "xl_idle_acts", src[10:]
    name, _, item = src.rpartition(":") if src.startswith("mood:") else src.partition(":")
    return (SOURCES[name], item) if name in SOURCES and item else ("", "")


def sources(db, memory_id):
    """這一條記憶是從哪幾列來的：[(表, 編號)]。"""
    found = (source_of(r[0]) for r in db.execute("SELECT src FROM selfmem_sync WHERE memory_id=?", (str(memory_id),)))
    return [pair for pair in found if pair[0]]


PAST_STEPS, PAST_CHARS = 3, 60  # 改過的事後面附幾步以前、一步幾字
_PAST_WORDS = {"want": "想做", "promise": "答應他", "view": "想的是", "did": "做完", "dropped": "放下", "felt": "記下"}


def _past_note(db, rows, now_text):
    """「（以前：12/20 想做、12/21 正在做）」：和現在同一句的只寫那時的狀態。"""
    import xl_mind  # noqa: PLC0415
    ids = [r["src_id"] for r in rows if r["src_table"] == "xl_mind"]
    state = {str(i): xl_mind.KIND_LABELS.get(kind, kind) if state == "want" else xl_mind._STATE_WORD.get(state, state)  # noqa: SLF001
             for i, state, kind in (db.execute(f"SELECT id, state, kind FROM xl_mind WHERE id IN ({','.join('?' * len(ids))})", ids)
                                    if ids else ())}
    steps = []
    for row in rows:
        text = _clip(row["text"], PAST_CHARS)
        word = state.get(row["src_id"], "") if row["src_table"] == "xl_mind" else _PAST_WORDS.get(row["kind"], "")
        same = row["text"] in now_text or text in now_text
        steps.append(f"{_day(row['at'])[5:].replace('-', '/')} {word}" + ("" if same and word else f"「{text}」"))
    more = len(steps) - PAST_STEPS
    return f"（以前：{'、'.join(steps[-PAST_STEPS:])}{f'，更早還改過 {more} 次' if more > 0 else ''}）" if steps else ""


def _by_ledger(db, owner, rows, bare):
    """照她的帳看：他刪掉、撤回的拿掉，有新說法接手的舊說法不單獨列；還算數而且改過的，後面附以前怎麼說。"""
    import her_log  # noqa: PLC0415
    back = her_log.taken_back(db, owner)
    olds = [r for r in rows if r[0].startswith("inner-old:")]
    alone = {r[0] for r in her_log.standing(db, owner, "inner_self", olds, key=lambda r: r[3]["id"])}  # 沒有新說法接手的還是單獨列
    rows = [r for r in rows if (r[3]["table"], str(r[3]["id"])) not in back and (not r[0].startswith("inner-old:") or r[0] in alone)]
    if bare:
        return rows
    past = {table: her_log.before(db, owner, table) for table in ("inner_self", "xl_mind", "xl_cabinet")}
    return [(src, at, content + _past_note(db, past.get(source["table"], {}).get(str(source["id"]), ()), content), source)
            for src, at, content, source in rows]


def facts(db, owner, since, errors=None, *, bare=False):
    """她的帳（還沒寫進記憶庫的也算）：[(src, at, content, source)]，舊的在前。
    errors：給一個 list 就把打不開的來源名字放進去。
    bare：只要有哪些、什麼時候，不附以前怎麼說。"""
    out = []
    for read, args in ((_said, (db, owner, since)), (_notes, (db, since)), (_posts, (db, since)),
                      (_moods, (db, owner, since)), (_inner, (db, owner, since)),
                      (_work, (db, owner, since)), (_feed, (db, since)), (_scrolls, (db, owner, since)),
                      (_mind, (db, owner, since)), (_views, (db, owner, since)), (_decisions, (db, since)), (_choices, (db, since)),
                      (_wakes, (db, owner, since)), (_his, (db, owner, since)), (_phone, (db, owner, since))):
        try:
            out.extend(read(*args))
        except Exception as exc:  # noqa: BLE001 - 一個來源壞掉不影響別的
            name = str(getattr(read, "__name__", "") or "source").lstrip("_")
            LOG.warning("selfmem source %s skipped (%s)", name, type(exc).__name__)
            if errors is not None:
                errors.append(name)
    import her_log  # noqa: PLC0415
    if her_log.reading(db, owner):
        out = _by_ledger(db, owner, out, bare)
    out.sort(key=lambda row: float(row[1] or 0))
    return out


def recall_view(db, owner, items):
    """召回的記憶（line/self）照她的帳看：他刪掉或撤回的拿掉；後來改口的附上現在怎麼說。沒在讀帳就原樣回。"""
    import her_log  # noqa: PLC0415
    if db is None or not any(is_self(m) for m in items) or not _table(db, "selfmem_sync") or not her_log.reading(db, owner):
        return items
    src = {str(mid): source_of(s) for mid, s in db.execute("SELECT memory_id, src FROM selfmem_sync WHERE memory_id IS NOT NULL")}
    back = her_log.taken_back(db, owner)
    newer = {row["src_id"]: (table, last) for table in ("inner_self", "xl_cabinet")
             for last, older in her_log.before(db, owner, table).items() for row in older if row["src_table"] == table}
    out = []
    for memory in items:
        table, item = src.get(str(memory.get("id")), ("", "")) if is_self(memory) else ("", "")
        if (table, item) in back:
            continue
        got = newer.get(item)
        content = str(memory.get("content") or "")
        if got and got[0] == table:
            row = db.execute(her_log.BODY[table], (got[1],)).fetchone()
            if row and str(row[0] or "").strip():
                memory = {**memory, "content": f"{content}（後來變成：{_clip(row[0], PAST_CHARS)}）"}
        out.append(memory)
    return out


OLDER_SCAN_DAYS = 365  # older_summary 往回最多看多久（不再 since=0 每輪全表掃）


def _standby(owner):
    """standby 開著（或讀不到開關）就當開著：fail closed，跟 line_deliver.standby_on 一樣。"""
    try:
        import line_deliver  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return True
    return bool(line_deliver.standby_on(owner))


def older_summary(db, owner, cutoff, *, scan_days=OLDER_SCAN_DAYS):
    """cutoff 之前、往回最多 scan_days 天內的帳有幾件、最早哪一刻：(件數, 最早 at) 或 None。
    給 xl_host._core_older_summary 換掉 facts(db, who, 0.0)：有界線、standby 開著時不提。"""
    if db is None or not owner or _standby(owner):
        return None
    cutoff = float(cutoff)
    since = cutoff - max(1, int(scan_days)) * 86400
    older = [float(at) for src, at, _c, _s in facts(db, owner, since, bare=True)
             if since <= float(at or 0) < cutoff and not src.startswith(("his:", "phone:"))]  # 數的是她自己做的
    return (len(older), min(older)) if older else None


# 每一次「下一步做什麼」的決定（一天 150 筆上下）和心裡掛著的事的每一次狀態變化，
# 細帳留在她自己的帳本（ownlife_decisions／xl_mind，my_log 查得到），不再一筆一筆寫進記憶庫；
# 記憶庫只收過完的那一天一句彙總（selfday:日期）。已經寫進去的舊條目不刪（不模擬遺忘）。
LEDGER_ONLY = ("ownlife_decide:", "decide:", "xl_mind:", "wake:", "his:", "phone:", "feedstep:")
DAY_PREFIX = "selfday:"
_ACTION_WORDS = {
    "social": "滑 IG／Threads", "read": "找東西看", "post": "寫日常貼文", "reach": "主動找他聊",
    "reflect": "整理自己的想法", "later": "晚點再決定", "rest": "休息", "next": "接著看下一篇",
    "dig": "順著主題深挖", "drop": "換別的看", "stop": "先看到這裡",
}
_STATE_WORDS = (("want", "新記下"), ("doing", "正在做"), ("later", "排到稍後"), ("done", "做完"),
                ("dropped", "放下"))


def ledger_only(src):
    """這個來源只留在帳本（my_log 查），不逐筆同步進記憶庫。"""
    return str(src or "").startswith(LEDGER_ONLY)


def day_digests(db, owner, since, now):
    """過完的每一天一句：她那天自己做了幾次什麼決定、心裡的事新記／做完／放下幾件（只算過完的日子）。
    回 [(src, at, content, source)]；當天還沒過完的不寫（隔天才寫，數字才不會再變）。"""
    today = _day(now)
    days = {}
    if _table(db, "ownlife_decisions"):
        for day, at, action in db.execute(
                "SELECT day, at, action FROM ownlife_decisions WHERE at>=? ORDER BY at, id", (since,)):
            day = day or _day(at)
            if day >= today:
                continue
            entry = days.setdefault(day, {"at": 0.0, "actions": {}, "states": {}, "done": []})
            entry["at"] = max(entry["at"], float(at or 0))
            key = str(action or "")
            entry["actions"][key] = entry["actions"].get(key, 0) + 1
    if owner and _table(db, "xl_mind"):
        for row in db.execute("SELECT day, at, state, what FROM xl_mind WHERE owner=? AND at>=? ORDER BY at, id",
                              (str(owner), since)):
            day = row[0] or _day(row[1])
            if day >= today:
                continue
            entry = days.setdefault(day, {"at": 0.0, "actions": {}, "states": {}, "done": []})
            entry["at"] = max(entry["at"], float(row[1] or 0))
            entry["states"][row[2]] = entry["states"].get(row[2], 0) + 1
            if row[2] == "done" and len(entry["done"]) < 3:
                entry["done"].append(_clip(row[3], 40))
    import his_acts  # noqa: PLC0415
    his = {}
    for one in his_acts.days(db, owner, since):  # 他那天對我做的（摸、餵、按表情…）
        day = _day(one["last"])
        if day < today:
            days.setdefault(day, {"at": 0.0, "actions": {}, "states": {}, "done": []})
            his.setdefault(day, []).append(one)
            days[day]["at"] = max(days[day]["at"], one["last"])
    import app_phone  # noqa: PLC0415
    phone = {day: one for day, one in app_phone.days(db, since).items() if day < today}   # 他手機上那天的通知和用了什麼
    for day, one in phone.items():
        entry = days.setdefault(day, {"at": 0.0, "actions": {}, "states": {}, "done": []})
        entry["at"] = max(entry["at"], one["at"])
    out = []
    for day in sorted(days):
        entry = days[day]
        parts = []
        if entry["actions"]:
            total = sum(entry["actions"].values())
            top = sorted(entry["actions"].items(), key=lambda kv: (-kv[1], kv[0]))[:4]
            parts.append(f"我自己決定了 {total} 次接下來做什麼（"
                         + "、".join(f"{_ACTION_WORDS.get(k, k or '其他')} {n} 次" for k, n in top) + "）")
        states = [f"{label} {entry['states'][key]} 件" for key, label in _STATE_WORDS if entry["states"].get(key)]
        if states:
            parts.append("心裡掛著的事" + "、".join(states))
        if entry["done"]:
            parts.append("做完的有：" + "；".join(entry["done"]))
        if his.get(day):
            parts.append(his_acts.digest(his[day]))
        if day in phone and (said := app_phone.digest(phone[day])):
            parts.append(said)
        if not parts:
            continue
        content = _clip(f"【我自己的事】{day} 這天" + "；".join(parts) + "（細節用 my_log 想得起來）")
        out.append((f"{DAY_PREFIX}{day}", entry["at"], content, {"table": "selfday", "id": day}))
    return out


def pending(db, owner, now=None, lookback=LOOKBACK_DAYS):
    init(db)
    now = time.time() if now is None else now
    since = now - lookback * 86400
    done = {row[0] for row in db.execute("SELECT src FROM selfmem_sync")}
    every = facts(db, owner, since)
    rows = [row for row in every if row[0] not in done and not ledger_only(row[0])]
    try:
        digests = day_digests(db, owner, since, now)
    except Exception as exc:  # noqa: BLE001 - 彙總壞掉不擋其他
        LOG.warning("selfmem day digest skipped (%s)", type(exc).__name__)
        digests = []
    # 以前逐筆同步過的那幾天細帳已經在記憶庫裡：不再加彙總，免得同一天記兩份
    synced_days = {_day(at) for src, at, _c, _s in every if ledger_only(src) and src in done}
    rows.extend(d for d in digests if d[0] not in done and d[0][len(DAY_PREFIX):] not in synced_days)
    rows.sort(key=lambda row: float(row[1] or 0))
    return rows


async def sync(webui, db, owner, now=None, limit=BATCH):
    """把還沒寫的寫進同一個記憶庫；回傳寫了幾筆。寫失敗的留著下次再寫。
    db＝她的帳所在的 DB（reachout_log、ownlife_*，也記 selfmem_sync）；記憶的 outbox 跟著 webui.context。"""
    import line_memory  # noqa: PLC0415 - 測試可以不帶整套

    ledger = line_memory._facts_db(webui)  # outbox／出處記在記憶那份 DB（和他的記憶同一條佇列）；測試沒有就直接寫
    try:  # 舊路徑做過的電腦工作先補進帳（同一筆不重補），這一輪就跟著寫進記憶庫
        import_oldwork(db, owner)
    except Exception as exc:  # noqa: BLE001 - 補不了不擋其他
        LOG.warning("selfmem old work import skipped (%s)", type(exc).__name__)
    written = 0
    for src, at, content, source in pending(db, owner, now)[:limit]:
        try:
            saved = await line_memory._write(webui, ledger, "add", {"content": content, "type": TYPE, "path": PATH},
                                             None, label=LABEL, source={"kind": "self", **source})
        except Exception as exc:  # noqa: BLE001
            LOG.warning("selfmem write skipped (%s)", type(exc).__name__)
            continue
        if not saved:
            continue
        memory_id = saved.get("id") if isinstance(saved, dict) else None
        with db:
            db.execute("INSERT OR REPLACE INTO selfmem_sync (src, memory_id, at) VALUES (?, ?, ?)",
                       (src, memory_id, time.time() if now is None else now))
        try:
            record_fact(ledger, src, at, content)
        except Exception as exc:  # noqa: BLE001 - 月度用的副本壞了不擋記憶
            LOG.warning("selfmem month copy skipped (%s)", type(exc).__name__)
        written += 1
    return written


def is_self(memory):
    """這條記憶是她自己的事（撈出來放進她的會話時要當第一人稱，不能說成他的事）。"""
    return str((memory or {}).get("path") or "").startswith(PATH)

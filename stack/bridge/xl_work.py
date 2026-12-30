"""大腦交辦工作的結果分四種，而且 Discord 那邊真的看到才算做完。

一個大腦（xl_host → dsh_service /task）的一輪，只要她用了記憶以外的工具（跑指令、改檔、查網路、操作桌面…），
或碰到每輪上限被停，就是「交辦工作」，在 ob_work 表記一列：

- done     做完了，而且回他的話在 Discord 送到、拿到訊息 id（沒拿到就還是 pending）
- partial  做到一半就停了（碰到每輪的時間／工具次數上限），要說做到哪、還差什麼
- pending  還沒有定論：停下來等他回、電腦那邊可能還在跑（逾時、連線斷）、
           或做完了但回覆還沒送到（重試中、存在暫存區、不確定送到沒）
- failed   沒做成（模型或 runtime 出錯）

outcome＝電腦那邊的結果（done／partial／pending／failed），status＝對外的狀態（done 要等送達才算）。
delivery＝回覆送到哪一步：waiting（還沒送）、sending、sent、retrying（discord_outbox 重試中）、held（重試用完，
存在暫存區）、unknown（不確定送到沒）、carried（他又傳了，剩下的留到下一輪）、lost（沒人能重送）。

給他看的兩種東西都從這裡出來，所以說法一定和帳一致：
- fail_text(row)：大腦這輪失敗時，她回的那一句（取代 line_deliver.failure_text 的固定句）。
- lead(db, sender)：下一輪他的話前面帶一行【現場】附註（狀態變了只帶一次，told），讓她被問起時照實說。

抄誰：
- 以前的 line_route.dsh_status／STATUS_LINES／_REFUSED：四種狀態的分法、
  每種狀態該怎麼說，原樣照抄；「等他」改看有沒有開確認單、或她自己說停著等他；那時的 unknown 併進 pending（還沒拿到結果）。
- GitHub Actions 的 conclusion（success／failure／cancelled／timed_out）和 Celery 的 task state
  （PENDING／STARTED／SUCCESS／FAILURE／RETRY）：「結果」和「送達」分兩個欄位記、RETRY 歸在未定，學這個分法。
- line_outbox（ob_outbox，送出帳）：送達與否只看它（每個泡泡 sent 才算），不另外記一套。
- discord_outbox：送不出去的重試、用完存暫存區照它；這裡只在它送成功／存起來時更新狀態。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time

LOG = logging.getLogger("buddy.xl_work")

STATUSES = ("done", "partial", "pending", "failed")
DELIVERY = ("waiting", "sending", "sent", "retrying", "held", "unknown", "carried", "lost", "cancelled")
KIND = "xlwork"  # discord_outbox.kind 的前綴：xlwork:<request_id>
KEEP_DAYS = 30
LEAD_HOURS = 24
LEAD_MAX = 2
ID_MAX = 200

# 記憶工具不算交辦工作。舊的子字串比對會把 get_memory_usage、
# check_recall_notice、remember_window_size 這種真的電腦工作當成記憶，她做過的事就不記進工作帳。
MEMORY_TOOL_NAMES = frozenset({
    "memory_search", "search_memory", "recall_memories", "memory_recall", "recall",
    "remember", "memory_add", "add_memory", "memory_save", "save_memory", "memory_store", "memory_list",
    "my_log", "mylog", "mind_note", "read_later", "mood_note",  # mylog_mcp.py 的工具
    "bond_note", "bond_fix", "bond_list",  # mylog_mcp.py：我們區／他區
    # 看自己滑到的、翻自己的紀錄寫回顧、改自己，都是她自己的事（聊天翻了週記不能記成「幫他在電腦上做了一件事」）
    "feed_look", "look_note", "look_back", "scroll", "my_account", "diary", "now_doing", "plan_next", "name_map", "who_i_am", "my_views", "my_settings",
    "memory_change", "tidy", "reminder",  # mylog_mcp.py：改他的長期記憶、他的提醒（各有自己的帳，不進工作帳）
    "voice_reply", "map_button", "send_card", "desk",  # 用語音說、附一張地圖、寄明信片：只是說話，不是幫他做事
})
_MCP_PREFIX = re.compile(r"^mcp__[a-z0-9_-]+?__", re.I)


def is_memory_tool(name) -> bool:
    """工具名（可帶 mcp__<server>__ 前綴）是不是記憶／自己帳的工具：精確比對，不用子字串。"""
    bare = _MCP_PREFIX.sub("", str(name or "").strip()).lower()
    return bare in MEMORY_TOOL_NAMES


# 這一輪有沒有做了「會留下結果」的事（寄訊息、寫檔、設提醒、操作電腦）。
# 目的只有一個：同一個動作不做兩次。主腦出錯換備援（xl_guard）和他補一句就重想（xl_rethink）都用這一份。下面這些只是看、查、或記她自己的
# 筆記，重來一次沒有後果；認不出來的、替他記住一件事（remember…）都算動過手。
LOOK_TOOL_NAMES = frozenset({
    "read", "read_file", "read_image", "glob", "grep", "list", "ls", "list_dir",
    "web_search", "websearch", "web_fetch", "webfetch", "webread", "search", "fetch",
    "snapshot", "screenshot", "wait",  # Windows 桌面工具裡只看畫面的
    "memory_search", "search_memory", "recall_memories", "memory_recall", "recall", "memory_list",
    # mylog_mcp：她自己的紀錄
    "my_log", "mylog", "mind_note", "read_later", "mood_note", "bond_note", "bond_fix", "bond_list",
    "his_phone",  # 看他手機的通知、相簿、行事曆；哪個 App 不用跟她說是她自己的筆記（app_phone）
    "now_doing", "diary", "name_map", "who_i_am", "my_views", "voice_reply", "map_button", "look_note", "look_back", "feed_look",
})
_LOOK_SERVERS = re.compile(r"^mcp__(?:ghread|webread)__", re.I)  # 整個伺服器都是唯讀的
SHELL_TOOL_NAMES = frozenset({"pwsh", "bash", "shell", "powershell"})
# 只看不改的指令（每一段的第一個字）；git、gh 另外看子指令。專案內和三方都沒有現成的分類器，所以只收常用的。
_LOOK_COMMANDS = frozenset(
    "cat type ls dir gci gc head tail wc grep rg findstr sls pwd echo date whoami hostname tree where which sort uniq cut"
    " select measure ft fl cd".split())
_LOOK_VERBS = frozenset("get select where sort measure test format compare resolve convertfrom convertto group join split"
                        " write-output write-host set-location".split())
_LOOK_GIT = re.compile(r"^git(?:\s+-C\s+\S+|\s+--no-pager)*\s+(?:log|show|status|diff|blame|ls-files|rev-parse"
                       r"|rev-list|shortlog|describe|grep)\b(?!.*\s--output)", re.I)
_LOOK_GH = re.compile(r"^gh\s+(?:search\s+\w+|(?:repo|pr|issue|run|release|workflow)\s+(?:view|list|diff|checks|status))\b", re.I)
_QUIET = re.compile(r"(?:\d|\*)?>\s*(?:\$null|/dev/null|&\s*\d)", re.I)
_CMDLET = re.compile(r"(?<![\w.-])([a-z]+)-[a-z]+\b", re.I)


def _only_looks(command) -> bool:
    """一行指令是不是只看不改。看不出來（被截斷、有轉向、有括號裡的程式）就當成會改。"""
    text = _QUIET.sub("", str(command or "")).strip()
    if text.endswith("…"):
        return False
    text = re.sub(r"'[^']*'|\"[^\"$`]*\"", "Q", text)  # 引號裡的 | ; > 是文字，不是指令
    if not text or re.search(r"[>`]|\$\(|::|\.\w+\(", text):
        return False
    for part in re.split(r"[;|\n]|&&|&", text):
        part = part.strip().lstrip("(").rstrip(")").strip()
        if not part:
            continue
        head = part.split()[0].lower().removesuffix(".exe")
        if head in ("git", "gh"):
            if not (_LOOK_GIT if head == "git" else _LOOK_GH).search(part):
                return False
            continue
        if head not in _LOOK_COMMANDS and head not in _LOOK_VERBS and not (
                _CMDLET.fullmatch(head) and head.partition("-")[0] in _LOOK_VERBS):
            return False
        if "{" in part and any(verb.lower() not in _LOOK_VERBS for verb in re.findall(r"(?<![\w.$-])([A-Za-z]{3,})-[A-Z]\w+", part)):
            return False  # Where-Object { … } 裡面藏了會改東西的指令
    return True


def acted(result) -> bool:
    """這一輪是不是已經叫過會留下結果的工具（叫了但失敗的也算：不知道做到哪）。"""
    result = result or {}
    names = [str(t.get("name") if isinstance(t, dict) else t or "").strip() for t in (result.get("tools_called") or ())]
    names = [name for name in names if name]
    trace = [t for t in (result.get("trace") or ()) if isinstance(t, dict)]
    if not names and not trace:
        return bool(result.get("tool_calls"))  # 只知道叫過工具、不知道叫了什麼
    shells = [t for t in trace if _bare(t.get("tool")) in SHELL_TOOL_NAMES]
    for name in names + [str(t.get("tool") or "") for t in trace]:
        bare = _bare(name)
        if bare in LOOK_TOOL_NAMES or _LOOK_SERVERS.search(name):
            continue
        if bare in SHELL_TOOL_NAMES and shells and len(trace) < TRACE_FULL:
            continue
        return True
    return any(not _only_looks(t.get("brief")) for t in shells)


TRACE_FULL = 40  # dsh_service 的 trace 最多記這麼多筆；滿了就不知道後面還做了什麼


def _bare(name) -> str:
    return _MCP_PREFIX.sub("", str(name or "").strip()).lower()


class _ExactNames:
    """保留舊介面 MEMORY_TOOLS.search(name)（line_selfmem、xl_host、xl_mind、xl_rotate 都這樣叫）。"""

    @staticmethod
    def search(name):
        return is_memory_tool(name)


MEMORY_TOOLS = _ExactNames()
# 結果還不知道（電腦那邊可能還在跑）：DshTaskBrain 送出去了但沒等到回應（逾時、中途斷線，xl_host._no_answer）。
# dsh_service 自己回的 timeout／network 是那一輪已經結束（模型那邊出錯），算 failed。
UNSETTLED_CLASSES = frozenset({"no_answer"})

# 工具名 → 白話（做到哪）。沒列到的算「其他電腦工作」。
TOOL_WORDS = (
    (re.compile(r"his_phone", re.I), "看手機"),  # 通知、相簿、行事曆（app_phone）
    (re.compile(r"pwsh|bash|shell|exec|command|job", re.I), "跑指令"),
    (re.compile(r"write|edit|patch|move|delete|mkdir|trash", re.I), "改檔案"),
    (re.compile(r"web|fetch|browse", re.I), "查網路"),  # 要在看檔案前面：webread 的名字裡有 read
    (re.compile(r"read|fs|file|glob|grep|search_files|list", re.I), "看檔案"),
    (re.compile(r"search", re.I), "查網路"),
    (re.compile(r"windows|desktop|screen|shot|click|mouse|keyboard", re.I), "操作桌面"),
    (re.compile(r"subagent|agent", re.I), "開分身"),
)

NOT_STARTED, ASK_MAX = "not_started:", 300   # 還沒動就取消的：reason 後面接他當時說的

STATUS_WORDS = {"done": "做完了", "partial": "只做到一半", "pending": "還沒有定論", "failed": "沒做成"}


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS ob_work (request_id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
               "sender TEXT NOT NULL, outcome TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', "
               "tools TEXT NOT NULL DEFAULT '[]', message_ids TEXT NOT NULL DEFAULT '[]', "
               "delivery TEXT NOT NULL DEFAULT 'waiting', told INTEGER NOT NULL DEFAULT 0, "
               "created REAL NOT NULL, updated REAL NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS ob_work_told ON ob_work (sender, told, updated)")
    db.execute("CREATE TABLE IF NOT EXISTS ob_work_ask (request_id TEXT PRIMARY KEY, items TEXT NOT NULL)")  # 等他確認的是哪幾件


# ---------- 分類 ----------
def work_tools(result) -> list:
    """這一輪用過、不算記憶的工具名（去重、照原順序）。"""
    tools = [str(t) for t in (result.get("tools_called") or ()) if isinstance(t, str) and t.strip()]
    return list(dict.fromkeys(t for t in tools if not MEMORY_TOOLS.search(t)))


def classify(result) -> tuple | None:
    """大腦結果 → (outcome, reason)；不是交辦工作回 None。順序照以前的 dsh_status：
    成功但開了確認單（〔待確認動作〕）→ pending；成功 → done；碰到上限被停 → partial；結果不明 → pending；其他錯 → failed。"""
    tools = work_tools(result)
    unsettled = not result.get("ok") and result.get("error_class") in UNSETTLED_CLASSES
    if not tools and not unsettled and (result.get("ok") or not acted(result)):
        return None  # 只聊天、只用記憶（或還沒動手就被長輸入守門／時間上限停下）：不是交辦工作
    if result.get("ok"):
        import line_authz  # noqa: PLC0415
        if line_authz.parse_pending(result.get("text")):
            return "pending", "waiting"
        return "done", ""
    if bool(result.get("aborted")) or result.get("error_class") == "limit":
        return "partial", "limit"
    if unsettled:
        return "pending", "running"
    if acted(result):  # 動過手才出錯＝做到一半（不叫他把原話再傳一次，免得同一件事做兩次）
        return "partial", str(result.get("error_class") or "error")[:40]
    return "failed", str(result.get("error_class") or "error")[:40]


def waiting_for_him(db, request_id, *, now=None):
    """這一輪動過手，他沒回她就做不下去（聊完整理時她自己說的，xl_sort「等他」）：從「做完了」改成等他。沒有這筆帳就不動。"""
    row = get(db, request_id)
    if row is None or row["outcome"] != "done":
        return False
    _update(db, request_id, now, outcome="pending", status="pending", reason="waiting", told=0)
    return True


def asked(db, request_id, reason="", *, now=None):
    """不是停在等他：""＝她說他要的做完了，只是多問一句；asked＝她問了一句、沒說做完沒有；answered＝本來在等，他回了。
    出錯、跑到一半停的不動：那是程式看到的事實。回有沒有改到。"""
    row = get(db, request_id)
    if row is None or not (row["outcome"] == "done" or row["reason"] == "waiting" and row["outcome"] == "pending"):
        return False
    if reason == "asked" and row["outcome"] != "done":
        return False  # 開著確認單的本來就在等他
    status = _settle({**row, "outcome": "done"}, row["delivery"], row["message_ids"])
    _update(db, request_id, now, outcome="done", status=status, reason=reason, told=1 if status == "done" else row["told"])
    return True


def _ask_keys(pairs):
    """要他確認的幾件 → 比對用的 [動作, 對象]。動作的別名算同一種（搬移、改名），路徑的大小寫、斜線不分。"""
    import line_authz  # noqa: PLC0415
    return [[line_authz.kind_of(verb) or str(verb).strip().casefold(), " ".join(str(target).replace("/", "\\").split()).casefold()]
            for verb, target in pairs or ()]


def settled(db, sender, pairs, *, skip="", now=None):
    """這幾件他回過了（按了照這樣做、回了好、按了先不要），或她重新列了一次（skip＝新的那一列）：
    舊的那列不再等這幾件；一件都不剩就不是在等他了。只比對清單上寫的動作和對象，用講的問由她整理時說（xl_sort 等他）。"""
    if db is None or not sender or not pairs:
        return []
    ended = []
    try:
        keys = _ask_keys(pairs)
        with db:
            init(db)
        rows = db.execute("SELECT w.request_id, a.items FROM ob_work w JOIN ob_work_ask a ON a.request_id=w.request_id "
                          "WHERE w.sender=? AND w.status='pending' AND w.reason='waiting' AND w.delivery<>'cancelled' "
                          "AND w.request_id<>?", (str(sender)[:ID_MAX], str(skip)[:ID_MAX])).fetchall()
        for rid, items in rows:
            had = json.loads(items)
            left = [key for key in had if key not in keys]
            if len(left) == len(had):
                continue
            if left:
                with db:
                    db.execute("UPDATE ob_work_ask SET items=? WHERE request_id=?", (json.dumps(left, ensure_ascii=False), rid))
            elif asked(db, rid, "answered", now=now):
                ended.append(rid)
    except (sqlite3.Error, ValueError, TypeError):  # 帳沒改到：那列多留一下，不能擋他剛同意的事
        LOG.warning("ob_work settle failed", exc_info=True)
    return ended


def waiting(db, sender, limit=6):
    """停下來問他、還在等他回的：[(編號, request_id, 他當時說的)]，新的在前。"""
    if db is None or not sender:
        return []
    try:
        init(db)
        rows = db.execute("SELECT rowid, request_id FROM ob_work WHERE sender=? AND status='pending' AND reason='waiting' "
                          "AND delivery<>'cancelled' ORDER BY created DESC LIMIT ?", (str(sender)[:ID_MAX], limit)).fetchall()
        logged = rows and db.execute("SELECT 1 FROM sqlite_master WHERE name='selfwork_log'").fetchone()
        said = {rid: db.execute("SELECT ask FROM selfwork_log WHERE request_id=?", (rid,)).fetchone() for _n, rid in rows} if logged else {}
    except sqlite3.Error:
        LOG.warning("ob_work waiting failed", exc_info=True)
        return []
    return [(n, rid, " ".join(str((said.get(rid) or ("",))[0] or "").split())[:80]) for n, rid in rows]


def tool_summary(tools) -> str:
    """做到哪（白話）：跑指令、改檔案…；空的回 ""。"""
    words = []
    for name in tools or ():
        word = next((w for pattern, w in TOOL_WORDS if pattern.search(str(name))), "其他電腦工作")
        if word not in words:
            words.append(word)
    return "、".join(words)


def opened_urls(result) -> tuple:
    """這一輪她真的打開過（結果是成功）的網頁網址。只搜到沒打開、打開失敗、只是記下來的（read_later）都不算。"""
    return tuple(dict.fromkeys(t["url"] for t in ((result or {}).get("trace") or ()) if isinstance(t, dict)
                               and t.get("ok") is True and t.get("url") and _bare(t.get("tool")) in ("fetch", "web_fetch")))


# ---------- 帳 ----------
def _now(now):
    return time.time() if now is None else now


def _row(db, request_id):
    init(db)
    cur = db.execute("SELECT request_id, channel, sender, outcome, status, reason, tools, message_ids, delivery, "
                     "told, created, updated FROM ob_work WHERE request_id=?", (str(request_id)[:ID_MAX],))
    row = cur.fetchone()
    if not row:
        return None
    keys = ("request_id", "channel", "sender", "outcome", "status", "reason", "tools", "message_ids", "delivery",
            "told", "created", "updated")
    out = dict(zip(keys, row))
    for name in ("tools", "message_ids"):
        try:
            out[name] = list(json.loads(out[name] or "[]"))
        except ValueError:
            out[name] = []
    return out


def get(db, request_id):
    if db is None:
        return None
    try:
        return _row(db, request_id)
    except sqlite3.Error:
        LOG.warning("ob_work read failed", exc_info=True)
        return None


def start(db, item, result, *, error_text=None, now=None):
    """大腦回來就記：是交辦工作才記一列，回那一列（dict）；不是回 None。
    status：done 先記 pending（delivery waiting），送到才改 done；其他照 outcome。"""
    found = classify(result)
    if found is None:
        return None
    outcome, reason = found
    if reason == "limit":
        reason = "limit:" + str(error_text if error_text is not None else result.get("error") or "")[:80]
    row = {"request_id": str(item["request_id"])[:ID_MAX], "channel": str(item.get("channel") or "")[:40],
           "sender": str(item.get("sender") or "")[:ID_MAX], "outcome": outcome,
           "status": "pending" if outcome == "done" else outcome, "reason": reason,
           "tools": work_tools(result), "message_ids": [], "delivery": "waiting", "told": 0}
    if db is None:
        return row
    pairs = ()
    if reason == "waiting":
        import line_authz  # noqa: PLC0415
        pairs = line_authz.parse_pending(result.get("text"))
    at = _now(now)
    try:
        with db:
            init(db)
            db.execute("DELETE FROM ob_work WHERE updated < ?", (at - KEEP_DAYS * 86400,))
            db.execute("INSERT OR REPLACE INTO ob_work (request_id, channel, sender, outcome, status, reason, tools, "
                       "message_ids, delivery, told, created, updated) VALUES (?, ?, ?, ?, ?, ?, ?, '[]', 'waiting', "
                       "0, ?, ?)", (row["request_id"], row["channel"], row["sender"], outcome, row["status"],
                                    reason, json.dumps(row["tools"], ensure_ascii=False), at, at))
            db.execute("DELETE FROM ob_work_ask WHERE request_id NOT IN (SELECT request_id FROM ob_work)")
            if pairs:
                db.execute("INSERT OR REPLACE INTO ob_work_ask (request_id, items) VALUES (?, ?)",
                           (row["request_id"], json.dumps(_ask_keys(pairs), ensure_ascii=False)))
    except sqlite3.Error:
        LOG.warning("ob_work start failed", exc_info=True)
    settled(db, row["sender"], pairs, skip=row["request_id"], now=now)
    return row


def _update(db, request_id, now=None, **changes):
    if db is None or not changes:
        return
    if "message_ids" in changes:
        changes["message_ids"] = json.dumps(list(changes["message_ids"]), ensure_ascii=False)
    sets = ", ".join(f"{name}=?" for name in changes)
    try:
        with db:
            init(db)
            db.execute(f"UPDATE ob_work SET {sets}, updated=? WHERE request_id=?",
                       (*changes.values(), _now(now), str(request_id)[:ID_MAX]))
    except sqlite3.Error:
        LOG.warning("ob_work update failed", exc_info=True)


def _settle(row, delivery, ids):
    """送達之後的對外狀態：只有「做完了＋送到（Discord 要有訊息 id）」才是 done。"""
    if row["outcome"] != "done":
        return row["outcome"]
    if delivery != "sent":
        return "pending"
    if row["channel"] == "discord" and not ids:
        return "pending"  # 說送到了卻沒有訊息 id：不算看到
    return "done"


def request_of(key) -> str:
    """送出帳的鍵 ob:<request_id>:<seq> → request_id。"""
    text = str(key or "")
    return text[3:].rpartition(":")[0] if text.startswith("ob:") else ""


def _bubbles(db, request_id):
    try:
        rows = db.execute("SELECT state FROM ob_outbox WHERE request_id=?", (str(request_id)[:ID_MAX],)).fetchall()
    except sqlite3.Error:
        return []
    return [r[0] for r in rows]


def on_ack(db, key, state, ids=(), *, now=None):
    """xl_host.ack 改完送出帳之後叫：照這一輪全部泡泡的狀態更新 delivery／status。回更新後的列（沒有就 None）。"""
    if db is None:
        return None
    rid = request_of(key)
    row = get(db, rid) if rid else None
    if row is None:
        return None
    got = [str(i) for i in (ids or ()) if str(i or "").strip()]
    message_ids = list(dict.fromkeys(row["message_ids"] + got))
    states = _bubbles(db, rid)
    if state == "sent":
        delivery = "sent" if states and all(s == "sent" for s in states) else "sending"
    elif state == "not_sent":
        delivery = "retrying"
    elif state == "carried":
        # 他又傳了，剩下的留到下一輪（xl_host._carry）；前面送到的有 id 就算看到了
        delivery = "carried"
    elif state == "blocked":
        delivery = "lost"  # 薄轉接層不准送（被擋）：沒人會重送
    else:
        delivery = "unknown"
    status = _settle(row, "sent" if delivery == "carried" and message_ids else delivery, message_ids)
    if delivery == "sending":
        status = row["status"]
    changes = {"delivery": delivery, "message_ids": message_ids, "status": status}
    if status != row["status"]:
        # 第一次就送到的 done 不用再跟她說；其他狀態變了，下一輪帶一次
        changes["told"] = 1 if (status == "done" and row["delivery"] in ("waiting", "sending")) else 0
    _update(db, rid, now, **changes)
    return {**row, **changes, "message_ids": message_ids}


def is_kind(kind) -> bool:
    return str(kind or "").partition(":")[0] == KIND


def kind_for(request_id) -> str:
    return f"{KIND}:{str(request_id)[:ID_MAX]}"


def on_retry(db, kind, *, sent=False, held=False, lost=False, now=None):
    """discord_outbox 重試的結果（kind＝xlwork:<request_id>）：送到 → 照結果定案；存進暫存區 → held；
    沒人能重送 → lost。不是我們的 kind 不動。"""
    if db is None or not is_kind(kind):
        return None
    rid = str(kind).partition(":")[2]
    row = get(db, rid)
    if row is None:
        return None
    delivery = "sent" if sent else ("held" if held else ("lost" if lost else row["delivery"]))
    # discord_outbox 送成功＝notify_route.send_discord 拿到 Discord 的回傳（Delivered）；那裡不回 id，記一個標記
    ids = row["message_ids"] or (["resent"] if sent else [])
    status = _settle(row, delivery, ids)
    _update(db, rid, now, delivery=delivery, message_ids=ids, status=status,
            told=0 if (status != row["status"] or delivery != row["delivery"]) else row["told"])
    return {**row, "delivery": delivery, "status": status}


def cancelled(db, request_id, *, now=None):
    """他取消了這一輪（xl_turn）：他自己知道，不用再跟她說；做完的沒送到，不算 done。"""
    row = get(db, request_id)
    if row is None:
        return
    _update(db, request_id, now, delivery="cancelled", told=1,
            status="pending" if row["outcome"] == "done" else row["outcome"])


def dropped(db, item, *, told, now=None):
    """他取消的那件什麼都還沒動：也記一列（原本只有動過手的才記）。已經有帳的不動。"""
    if db is None or item.get("author") != "owner" or get(db, item["request_id"]) is not None:
        return
    at = _now(now)
    try:
        with db:
            init(db)
            db.execute("INSERT OR IGNORE INTO ob_work (request_id, channel, sender, outcome, status, reason, delivery, told, "
                       "created, updated) VALUES (?, ?, ?, 'cancelled', 'cancelled', ?, 'cancelled', ?, ?, ?)",
                       (str(item["request_id"])[:ID_MAX], str(item.get("channel") or "")[:40], str(item.get("sender") or "")[:ID_MAX],
                        NOT_STARTED + " ".join(str(item.get("text") or "").split())[:ASK_MAX], int(told), float(item.get("at") or at), at))
    except sqlite3.Error:
        LOG.warning("ob_work drop failed", exc_info=True)


def dropped_ask(row):
    """還沒動就取消的那件，他當時說的（最多 ASK_MAX 字）；不是這種就空字串。"""
    reason = str(row.get("reason") or "")
    return reason[len(NOT_STARTED):] if reason.startswith(NOT_STARTED) else ""


# ---------- 給他看的話 ----------
FAIL_WORDS = {"quota": "額度用完了", "billing": "帳單那邊有問題", "rate_limit": "太多人在用、被擋下來",
              "server": "模型那邊出錯", "auth": "金鑰不能用", "nokey": "沒有金鑰", "startup": "我的電腦工具沒開起來",
              "invalid": "請求被退回", "down": "沒開著（連不上）", "timeout": "模型那邊等太久沒回",
              "network": "網路斷了"}


def _limit_reason(row):
    reason = str(row.get("reason") or "")
    if not reason.startswith("limit"):
        return f"（{FAIL_WORDS.get(reason, '中途出錯了')}）"
    detail = reason.partition(":")[2].strip()
    return f"（{detail}）" if detail else "（碰到每輪的上限）"


def fail_text(row) -> str:
    """大腦這輪沒成功（或回覆空白）時她說的那一句，照狀態講。"""
    did = tool_summary(row.get("tools"))
    status = row.get("status")
    if status == "partial":
        done = f"已經{did}了，" if did else ""
        return (f"這件我只做到一半就停了{_limit_reason(row)}，這次沒做完😣\n"
                f"{done}後面還沒做。要我接著做就回我「繼續」；要從頭來就把剛剛那句再傳一次。")
    if status == "pending" and row.get("reason") == "running":
        return ("我開的工作還在跑，還沒拿到結果，還不知道成功了沒，也不一定是失敗。\n"
                "等一下再問我進度，我去看結果再跟你說。")
    if row.get("outcome") == "done":
        return ("我有做完，可是整理結果的時候卡住了，回你的話沒寫出來😣\n"
                "回我「繼續」我就把做完的結果重新跟你說。")
    reason = str(row.get("reason") or "")
    why = FAIL_WORDS.get(reason, "出錯了")
    tried = f"，有{did}但沒有完成" if did else ""
    return (f"這件我沒做成😣（{why}{tried}）。\n"
            "把剛剛那句再傳一次，我就重弄。")


NOTICES = {  # 照實際狀態說（done 用原本的 discord_routes.DSH_DONE）
    "partial": "交辦的電腦工作只做到一半，做到哪在原本的頻道。",
    "failed": "交辦的電腦工作沒做成，原因在原本的頻道。",
    "waiting": "交辦的電腦工作在等你回，她問的在原本的頻道。",
    "pending": "交辦的電腦工作還沒有定論（還在跑，或結果還沒送到），說明在原本的頻道。",
}


def shown_status(row) -> str:
    """給 #設定 那則看的狀態：停在等他的單獨一種（App 那邊是「在等你回」）。"""
    return "waiting" if row["status"] == "pending" and row["reason"] == "waiting" else row["status"]


def notice_text(status):
    """#設定 那一則要換成什麼話；done、沒記帳（只是聊天）回 None＝照舊 DSH_DONE。"""
    return NOTICES.get(str(status or ""))


def _when(at, now=None) -> str:
    """附註裡寫實際時間，不寫「剛剛」：過了幾小時還說剛剛，她會當成眼前的事。"""
    try:
        at = float(at)
    except (TypeError, ValueError):
        return ""
    if at <= 0:
        return ""
    day = time.strftime("%m/%d", time.localtime(at))
    today = time.strftime("%m/%d", time.localtime(_now(now)))
    return ("今天 " if day == today else day + " ") + time.strftime("%H:%M", time.localtime(at))


def _lead_line(row, now=None) -> str:
    did = tool_summary(row.get("tools"))
    did = f"（你用了：{did}）" if did else ""
    # 用電腦做的事要讓她覺得是自己做的——不寫成「交辦／電腦那邊／系統」
    when = _when(row.get("created"), now)
    me = f"你{when} 幫他做的那件事" if when else "你幫他做的那件事"
    status, delivery = row.get("status"), row.get("delivery")
    if status == "cancelled":
        ask = dropped_ask(row)
        return f"他{when} 交代過一件事{f'（「{ask[:80]}」）' if ask else ''}，你還沒開始，他就取消了。"
    if delivery == "cancelled" and row.get("outcome") == "pending":
        return f"{me}{did}停下來問他，他說不用做了。"
    if row.get("reason") == "answered":
        return f"{me}{did}停下來問過他，他回了。"
    if status == "done":
        return f"{me}{did}做完了，回他的結果剛剛重送成功，他已經看得到了。"
    if status == "partial":
        return (f"{me}{did}只做到一半就停了{_limit_reason(row)}，還沒做完。")
    if status == "failed":
        return f"{me}{did}沒做成。"
    if row.get("outcome") == "pending" and row.get("reason") == "waiting":
        return f"{me}{did}停下來問他了，在等他回。"
    if row.get("outcome") == "pending":
        return (f"{me}{did}還沒拿到結果（你開的工作可能還在跑）。")
    where = {"retrying": "還沒送到他那邊，正在重送",
             "held": "沒送到他那邊，存在暫存區（他下次在 Discord 說話後會自動補送，點「看結果」也拿得到）",
             "unknown": "不確定有沒有送到他那邊",
             "lost": "沒送到他那邊",
             "carried": "只送到一部分，剩下的留到這一輪"}.get(delivery, "還沒確定送到他那邊")
    return f"{me}{did}做完了，但回他的結果{where}。"


def lead(db, sender, *, exclude="", now=None):
    """下一輪他的話前面帶的附註：最近 LEAD_HOURS 小時內、狀態變了還沒跟她說的交辦（最多 LEAD_MAX 件）。
    回 (文字, [request_id…])；沒有回 ("", [])。呼叫端這輪成功後再叫 mark_told。"""
    if db is None or not sender:
        return "", []
    try:
        init(db)
        rows = db.execute("SELECT request_id FROM ob_work WHERE sender=? AND told=0 AND updated>=? AND request_id<>? "
                          "ORDER BY updated DESC LIMIT ?",
                          (str(sender)[:ID_MAX], _now(now) - LEAD_HOURS * 3600, str(exclude or "")[:ID_MAX],
                           LEAD_MAX)).fetchall()
    except sqlite3.Error:
        LOG.warning("ob_work lead failed", exc_info=True)
        return "", []
    found = [get(db, r[0]) for r in rows]
    found = [r for r in found if r is not None and not (r["status"] == "pending" and r["delivery"] in
                                                       ("waiting", "sending") and r["outcome"] == "done")
             and not (r["tools"] and all(MEMORY_TOOLS.search(str(t)) for t in r["tools"]))]  # 舊帳裡只查 my_log 的那幾筆
    if not found:
        return "", []
    return "\n".join(_lead_line(r, now) for r in found), [r["request_id"] for r in found]


def mark_told(db, request_ids, *, now=None):
    for rid in request_ids or ():
        _update(db, rid, now, told=1)


def recent(db, sender=None, limit=10):
    """最近幾件交辦的狀態。還沒動就取消的那種，reason 裡有他當時說的（dropped_ask），要拿去印就先拿掉。"""
    if db is None:
        return []
    try:
        init(db)
        sql = "SELECT request_id FROM ob_work" + (" WHERE sender=?" if sender else "") + " ORDER BY updated DESC LIMIT ?"
        rows = db.execute(sql, ((str(sender)[:ID_MAX], limit) if sender else (limit,))).fetchall()
    except sqlite3.Error:
        return []
    return [r for r in (get(db, row[0]) for row in rows) if r is not None]

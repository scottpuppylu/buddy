"""大腦（xl-host）回完之後的事——共用 DB 交件匣，bridge 那邊補做。

為什麼這樣做：
- xl-host 是看門狗起的獨立行程，環境裡沒有模型金鑰；回完之後要做的事（封存、每 5 輪抽記憶、心情、
  她自己的生活筆記）有一半要叫模型，只有 bridge 叫得到（功能宿主走 xl_quick 直連、同一本用量帳）。
- 兩個行程本來就共用 runtime\\line.sqlite3。xl-host 回完寫一列進 xl_after（和泡泡放進送出帳是同一刻），
  bridge 的背景工作來拿、照順序做、做完標 done。bridge 沒開、重啟、做到一半當掉：那一列還在，下次再做；
  每一步做完就記在 steps，重來時跳過做過的；封存用固定的訊息 id（從 request_id 算），
  就算「寫進去了但還沒記 done」就當掉，重來也是同一列、不寫第二次。
- 對話只寫封存庫（LineContext archive）；對話編號沿用 chats 表那一列
  （舊資料接得上），沒有就自己開一個新編號。
- 重試有上限（MAX_ATTEMPTS），超過標 failed 留著給人看（7 天後清）；log 只記步驟名和錯誤類型，不記原話。

抄誰：
- 交件匣（transactional outbox）：微信橋 host.js 的 ack／outbox——先落地再送、送完才刪、重送靠 id 去重；
  dsh-im 的 outbox 重試上限；OpenClaw 的 post-turn hook（回完才跑、失敗不影響已送出的回覆）。
- 認領用「UPDATE … WHERE state='new'」看 rowcount（sqlite 的單句原子性），兩個 drain 搶同一列只有一個拿得到。
"""
from __future__ import annotations

import asyncio
import collections
import inspect
import logging
import sqlite3
import threading
import time
import uuid

import line_memcheck

LOG = logging.getLogger("line.xl_after")

MAX_ATTEMPTS = 3      # 同一列最多做幾次（含當掉後被收回的那次）
STALE = 300.0         # running 超過這麼久沒做完：當成上次當掉，收回重做
BACKOFF = 30.0        # 失敗後隔多久再試（× 第幾次）
KEEP = 7 * 86400      # done／failed 留幾天
BATCH = 5             # 一次最多拿幾列
IDLE_POLL = 5.0       # 沒事時多久看一次
BUSY_POLL = 1.0       # 剛做完一批：快一點看下一批
CATCH_UP = "mind"     # 這一步試到上限還是沒成的列（failed）留著；下次有一輪整理成了，順便各補一次
AGAIN = "again"       # 補過的記號（記在 steps）：一列只補一次，不會一直重試
PENDING_CAP = 50      # xl-host 寫不進 DB 時，先放記憶體的上限（下次寫入時一起補）
CHANNELS = ("discord", "line", "pet", "app", "ig", "web")  # 桌寵、手機 App、IG 私訊和 Discord 同一個會話，收尾也走同一條
PET_MENU = "【系統：他在桌寵的右鍵選單點了一項，不是他打的字："  # 封存時這樣標，收尾不把它當成他說的話

STEPS = ("archive", "memory", "inner", "shared", "mind")
STEP_LABELS = {
    "archive": "封存（context.record_turn；對話只存這一份，一定寫）",
    "memory": "每 5 輪從封存讀最近幾輪抽記憶（xl_base.Host._review_memory）",
    "inner": "她這句主動提到哪件還沒收尾的事（line_inner.after_turn，不叫模型）",
    "shared": "他傳的截圖：和她那輪自己寫的筆記對起來（line_ownlife.after_shared，不叫模型）",
    "mind": "她回頭看這一段，一次寫完要記的、要改的、可以放下的（xl_mind.extract_after_turn、xl_sort；沒整理成就重做）",
}

DDL = ("CREATE TABLE IF NOT EXISTS xl_after (rid TEXT PRIMARY KEY, channel TEXT NOT NULL, chat TEXT NOT NULL, "
       "sender TEXT NOT NULL, prompt TEXT, answer TEXT, at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'new', "
       "attempts INTEGER NOT NULL DEFAULT 0, steps TEXT NOT NULL DEFAULT '', claimed_at REAL, next_at REAL NOT NULL "
       "DEFAULT 0, done_at REAL, error TEXT NOT NULL DEFAULT '', tools TEXT NOT NULL DEFAULT '', quoted TEXT NOT NULL DEFAULT '')")
FACTS = ("tools", "quoted")  # 整理那一步要的事實：這一輪用過的工具名（逗號分開）、他用「回覆」指著的那句（discord_human.quote_line）


def init(db):
    db.execute(DDL)
    have = {row[1] for row in db.execute("PRAGMA table_info(xl_after)")}
    for name in FACTS:
        if name not in have:
            try:
                db.execute(f"ALTER TABLE xl_after ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError as exc:  # 兩個行程同時補同一欄：另一邊補好了就好
                if "duplicate column" not in str(exc):
                    raise
    db.commit()


# ---------- 對話編號、抽記憶的進度、她自己開口的話 ----------
def chat_of(db, home, sender, create=False):
    """這個人那段對話的編號（chats 表；舊的是 Open WebUI 給的，封存裡的舊資料就是用它，照用）。
    create：沒有（第一次、剛按「新對話」）就自己開一個新編號記下來。"""
    row = db.execute("SELECT chat_id FROM chats WHERE channel=? AND sender=?", (home, sender)).fetchone()
    if row and row[0]:
        return row[0]
    if not create:
        return None
    new = str(uuid.uuid4())
    with db:
        db.execute("INSERT OR REPLACE INTO chats (channel, sender, chat_id) VALUES (?, ?, ?)", (home, sender, new))
    return new


REVIEW_DDL = "CREATE TABLE IF NOT EXISTS xl_after_review (chat_id TEXT PRIMARY KEY, turns INTEGER NOT NULL)"


def review_gap(db, chat_id, turns, every):
    """上次抽記憶之後又過了幾輪（turns＝這段對話他那邊總共幾則）。第一次：照舊規則對齊 every 的倍數；
    封存變少過（清過資料）就重新對齊。夾進她自己開口的話也不會讓「第 5 輪」被跳過。"""
    db.execute(REVIEW_DDL)
    row = db.execute("SELECT turns FROM xl_after_review WHERE chat_id=?", (chat_id,)).fetchone()
    if row and row[0] <= turns:
        return turns - row[0]
    last = max(0, (turns - 1) // every * every)
    reviewed(db, chat_id, last)
    return turns - last


def reviewed(db, chat_id, turns):
    with db:
        db.execute("INSERT OR REPLACE INTO xl_after_review VALUES (?, ?)", (chat_id, turns))


def record_said(db, context, home, sender, marker, text, ts=None):
    """她自己開口的話（桌寵泡泡、閒時傳的）寫進封存：marker 那則寫在他那邊，說明這句是她自己說的。寫了回 True。"""
    if context is None or not str(text or "").strip():
        return False
    return bool(context.record_turn(chat_of(db, home, sender, create=True), str(uuid.uuid4()), marker,
                                    str(uuid.uuid4()), str(text), ts=ts))


def spoken(row):
    """這一輪他真的說的話；桌寵右鍵選單那種不是他說的，回空字串。"""
    prompt = row.get("prompt") or ""
    return "" if row.get("channel") == "pet" and prompt.startswith(PET_MENU) else prompt


def _prompt(item):
    text = str(item.get("text") or "")
    if item.get("channel") == "pet":
        import xl_pet  # noqa: PLC0415 - 只有桌寵要看
        if xl_pet.MENU_FLAG in str(item.get("hint") or ""):
            return f"{PET_MENU}{text}】"
    return text


def _tools(result):
    """這一輪叫過的工具名（不含來源前綴），照原順序、不重複。"""
    import xl_work  # noqa: PLC0415
    return ",".join(dict.fromkeys(xl_work._bare(t) for t in ((result or {}).get("tools_called") or ()) if t))  # noqa: SLF001


def _quoted(item):
    import discord_human  # noqa: PLC0415
    return "\n".join(line for line in str(item.get("hint") or "").splitlines() if discord_human.is_quote(line))


def message_ids(rid):
    """寫封存用的固定 id：同一輪重做幾次都是同一對（重做時看得出已經寫過）。"""
    base = uuid.uuid5(uuid.NAMESPACE_URL, f"xl-after:{rid}")
    return {"user": str(base), "answer": str(uuid.uuid5(base, "answer"))}


# ---------- xl-host 端：回完寫一列 ----------
class Writer:
    """TurnFlow.after_answer(item, text, result)。只收主人的一般聊天（LINE／Discord／桌寵），「這段先不要記」開著時傳的（paused）不收，INSERT OR IGNORE（同一輪不寫兩次）；
    DB 忙或壞掉：先放記憶體（最多 PENDING_CAP 列），下一輪寫入時一起補；補不進去的超過上限才丟（記 log）。"""

    def __init__(self, db, *, clock=time.time, enabled=None):
        self.db, self.clock = db, clock
        self.enabled = enabled
        self.pending = collections.deque()
        self.stats = collections.Counter()
        self._lock = threading.Lock()
        try:
            init(db)
        except sqlite3.Error as exc:
            LOG.warning("xl_after: table not ready (%s)", type(exc).__name__)

    def __call__(self, item, text, result=None):
        if item.get("author") != "owner" or item.get("test") or item.get("paused") or item.get("channel") not in CHANNELS:
            self.stats["skipped"] += 1
            return False
        if not str(text or "").strip():
            self.stats["skipped"] += 1
            return False
        if self.enabled is not None and not self.enabled(item):
            self.stats["off"] += 1
            return False
        row = (str(item["request_id"]), str(item["channel"]), str(item.get("chat") or ""), str(item["sender"]),
               _prompt(item), str(text), float(self.clock()), _tools(result), _quoted(item))
        with self._lock:
            self.pending.append(row)
            return self.flush()

    def flush(self):
        """把記憶體裡的列寫進 DB（呼叫時已拿鎖）。全部寫進去回 True。"""
        while self.pending:
            row = self.pending[0]
            try:
                self.db.execute("INSERT OR IGNORE INTO xl_after (rid, channel, chat, sender, prompt, answer, at, tools, quoted) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
                self.db.commit()
            except sqlite3.Error as exc:
                self.stats["write_error"] += 1
                LOG.warning("xl_after: write deferred (%s), %d waiting", type(exc).__name__, len(self.pending))
                try:
                    init(self.db)  # 表被刪了：補建，下一輪再寫
                except sqlite3.Error:
                    pass
                while len(self.pending) > PENDING_CAP:
                    self.pending.popleft()
                    self.stats["dropped"] += 1
                    LOG.warning("xl_after: pending over cap, oldest dropped")
                return False
            self.pending.popleft()
            self.stats["written"] += 1
        return True


# ---------- bridge 端：拿列、照順序做 ----------
def _steps_done(text):
    return [s for s in str(text or "").split(",") if s]


def claim(db, now, limit=BATCH):
    """收回當掉的、超過次數的標 failed、拿最多 limit 列 new（到時間的）改成 running。回拿到的列（dict）。"""
    with db:
        db.execute("UPDATE xl_after SET state='new', attempts=attempts+1, error='stale' "
                   "WHERE state='running' AND claimed_at < ?", (now - STALE,))
        db.execute("UPDATE xl_after SET state='failed', done_at=? WHERE state='new' AND attempts >= ?",
                   (now, MAX_ATTEMPTS))
        db.execute("DELETE FROM xl_after WHERE state IN ('done','failed') AND COALESCE(done_at, at) < ?",
                   (now - KEEP,))
    rows = db.execute("SELECT rid, tools FROM xl_after WHERE state='new' AND next_at <= ? ORDER BY at LIMIT ?",
                      (now, limit)).fetchall()
    out = []
    for rid, _ in rows:
        with db:
            got = db.execute("UPDATE xl_after SET state='running', claimed_at=? WHERE rid=? AND state='new'",
                             (now, rid)).rowcount
        if got == 1:
            keys = ("rid", "channel", "chat", "sender", "prompt", "answer", "at", "attempts", "steps", *FACTS)
            row = db.execute(f"SELECT {', '.join(keys)} FROM xl_after WHERE rid=?", (rid,)).fetchone()
            out.append(dict(zip(keys, tuple(row))))
    return out


async def _run(fn, row, db=None):
    # 每一步都用這一列那個人的記憶寫入檢查設定（詞表、數字），不吃上一個人留下的
    with line_memcheck.scope(db, row.get("sender")):
        out = fn(row)
        if inspect.isawaitable(out):
            out = await out
    return out


async def run_row(db, row, steps, *, clock=time.time):
    """照 STEPS 的順序做這一列還沒做過的步驟；每做完一步就記下來。全部做完標 done（原話清掉）。
    中途出錯：記錯誤類型、attempts+1、隔一段時間再試（做過的步驟不重做）。回 "done"／"retry"。"""
    done = _steps_done(row.get("steps"))
    for name in STEPS:
        fn = steps.get(name)
        if name in done or fn is None:
            continue
        try:
            got = await _run(fn, row, db)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 一步壞掉：這列晚點重來，不拖垮別列
            attempts = int(row.get("attempts") or 0) + 1
            LOG.warning("xl_after: step %s failed (%s), attempt %d/%d", name, type(exc).__name__, attempts,
                        MAX_ATTEMPTS)
            with db:
                db.execute("UPDATE xl_after SET state='new', attempts=?, next_at=?, error=? WHERE rid=?",
                           (attempts, clock() + BACKOFF * attempts, f"{name}:{type(exc).__name__}"[:120],
                            row["rid"]))
            return "retry"
        done.append(name)
        with db:
            db.execute("UPDATE xl_after SET steps=? WHERE rid=?", (",".join(done), row["rid"]))
        if name == CATCH_UP and isinstance(got, dict) and got.get("ran"):
            catch_up(db)
    with db:
        db.execute("UPDATE xl_after SET state='done', done_at=?, prompt=NULL, answer=NULL, error='' WHERE rid=?",
                   (clock(), row["rid"]))
    return "done"


def catch_up(db):
    """整理的模型又有回應了：之前沒整理成的那幾輪（failed）各再試一次。回幾列。"""
    with db:
        return db.execute("UPDATE xl_after SET state='new', attempts=?, next_at=0, steps=steps || ? WHERE state='failed' "
                          "AND error LIKE ? AND ',' || steps || ',' NOT LIKE ?",
                          (MAX_ATTEMPTS - 1, f",{AGAIN}", f"{CATCH_UP}:%", f"%,{AGAIN},%")).rowcount


async def drain_once(db, steps, *, clock=time.time, limit=BATCH):
    """拿一批、做完。回 {"done": n, "retry": n}。表不存在就建（空的就什麼都不做）。"""
    try:
        rows = claim(db, clock(), limit)
    except sqlite3.OperationalError:
        init(db)
        rows = claim(db, clock(), limit)
    stats = collections.Counter()
    for row in rows:
        stats[await run_row(db, row, steps, clock=clock)] += 1
    return dict(stats)


STATUS = {"loops": 0, "done": 0, "retry": 0, "error": ""}


async def drain_loop(db, steps, *, clock=time.time, sleep=asyncio.sleep):
    """bridge 的背景工作：永遠不結束（/health 看 workers 有沒有停），壞掉只記 log、等一下再來。"""
    while True:
        wait = IDLE_POLL
        try:
            got = await drain_once(db, steps, clock=clock)
            STATUS["loops"] += 1
            STATUS["done"] += got.get("done", 0)
            STATUS["retry"] += got.get("retry", 0)
            if got:
                wait = BUSY_POLL
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            STATUS["error"] = type(exc).__name__
            LOG.warning("xl_after: drain failed (%s)", type(exc).__name__)
            wait = IDLE_POLL * 6
        await sleep(wait)


def counts(db):
    """設定頁、報告用：各狀態幾列（只有數字）。"""
    try:
        return {state: n for state, n in db.execute("SELECT state, COUNT(*) FROM xl_after GROUP BY state")}
    except sqlite3.Error:
        return {}


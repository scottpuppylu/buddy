"""xl-memory 後端雛形：照 dsh-mem0 0.5.1 server 模式要打的 6 個端點做的本機 REST 服務。

只綁本機（127.0.0.1），埠 15000 以上（或 0＝系統給，測試用）。不打任何外部服務；沒有 /v1 前綴。
- POST /search            {query, filters:{user_id}, top_k?, threshold?} → {results:[…]}，依分數由高到低，score 0～1
- POST /memories          {messages, user_id, agent_id, run_id?, metadata, infer} → {results:[{id, memory, event, previous_memory?}]}（同步完成）
- GET  /memories?user_id=&top_k=  → {results:[…]}，由新到舊
- GET  /memories/{id}     → 記憶物件本身（帶 user_id）；找不到 404 {detail}
- PUT  /memories/{id}     {text, metadata?} → {message:"Memory updated successfully!"}
- DELETE /memories/{id}   → {message:"Memory deleted successfully!"}（封存，不硬刪；restore 找得回）

隔離：
- 每把金鑰綁可存取的 user_id；search／add／list 沒帶 user_id 回 400，user_id 不在這把金鑰的範圍回 404（不透露存不存在）。
- 只帶 id 的 GET／PUT／DELETE 一律加 user_id 條件查，別人的記憶回 404。

檢索：FTS5 二字詞（line_facts 簡繁折疊後建索引，原文照存）。以前存的向量（memories.vec）留著不刪，但不再寫、不再讀。
秘密：外掛只認簡體「密码」，這裡存進去前再濾一次（繁簡都認，外掛的英文樣式也照抄）。
分數：idf 加權的字詞覆蓋率，0～1。
infer:true：交給 extractor（呼叫模型）抽事實並回 ADD／UPDATE／DELETE／NONE；失敗回 422＋LLM_EXTRACT_FAILED 歸因欄位。

不硬刪、不原地覆寫：
- 刪除＝標 archived_at（archived_by 記理由），不進 list／search／get，restore 找得回；只有他明說要刪的理由
  照舊硬刪。HTTP DELETE、模型推斷的 DELETE 一律封存。
- 改口（PUT、infer UPDATE）＝舊內容另存一列失效版本（invalid_at、superseded_by＝主列 id），主列換新內容；
  versions() 查得回每一版原文。主列 id 不變：bridge 帳本、外掛都用 id 對應這條記憶（Graphiti 雙時間的做法，
  「舊的標失效＋新的一列」，只是新事實沿用原 id、舊事實換新 id）。
- infer:false 直接存：附件、引用行、標成轉貼的先放待確認（line_authz.content_source＋line_facts.hold
  同一套），他自己說的照常記。held_list／confirm_held／drop_held 處理；丟掉的只標 dropped。

線上用的是這裡的 Store（line_xl_store 包起來，同一個程序直接呼叫）；下面的 HTTP 服務線上沒有開，只有測試用。
"""
from __future__ import annotations

import argparse
import logging
import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import line_authz
import line_facts
import line_memcheck
import xl_redact

LOG = logging.getLogger("xl_mem_server")

ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
PORT_MIN = 15000
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
BODY_MAX = 1_000_000
TOP_K_DEFAULT = 10
TOP_K_MAX = 100
LIST_MAX = 1000
MIN_SCORE = 0.0        # 後端最低分；0＝不擋（外掛和 mem0 的 recall 都不設門檻，照抄）
EXTRACT_NEIGHBORS = 8  # infer:true 抽取時給模型看的既有記憶數
UPDATED = {"message": "Memory updated successfully!"}
DELETED = {"message": "Memory deleted successfully!"}
# 他明說要刪（設定頁刪除、叫她忘掉）：照舊硬刪。和 line_nightly.USER_DELETES 同一份（測試釘住）；其他理由一律封存。
HIS_DELETES = ("deleted:panel", "deleted:forget", "deleted:user")
ACTIVE = "archived_at IS NULL AND invalid_at IS NULL"  # 進召回的列：沒封存、沒被改口取代
_EXTRA_COLUMNS = ("archived_at TEXT", "archived_by TEXT", "invalid_at TEXT", "superseded_by TEXT")
# 待確認表：沿用 line_facts 的 memory_pending（hold／held／settle_held 同一套函式）
PENDING_DDL = re.search(r"CREATE TABLE IF NOT EXISTS memory_pending \([^;]*\);", line_facts.SCHEMA).group(0)

# 記憶裡不存金鑰、密碼：規則在 xl_redact（格式＋「密碼是…」這種標籤後面的值；值要以 ASCII 開頭，「密碼是什麼」不動）

EXTRACT_PROMPT = """你是長期記憶整理器。下面是一段對話（user＝使用者，assistant＝聊天對象），和記憶庫裡跟它最像的幾條既有記憶（編號在方括號裡）。
只從 user 說的話整理「之後聊天還用得到的、關於使用者的事實」：身分、喜好、習慣、人際、健康、計畫和它們的變化。
規則：
- assistant 的建議、猜測、客套話不算事實；閒聊、打招呼、一次性的情緒不用記。
- 既有記憶已經有同樣的事：NONE。使用者更正或事實變了（搬家、換工作、分手、數字改了）：UPDATE 那一條，text 寫新的完整事實。
- 使用者明說某件事不成立或不要記：DELETE 那一條。全新的事：ADD。
- 不要記密碼、金鑰、帳號。每條 text 用繁體中文、一句話、以「他」開頭。
只回 JSON，不要其他字：{"memory":[{"event":"ADD","text":"..."},{"event":"UPDATE","id":"1","text":"..."},{"event":"DELETE","id":"2"},{"event":"NONE","id":"3"}]}
沒有要記的就回 {"memory":[]}。"""


def redact(text):
    return xl_redact.redact(str(text or ""), [], where="xl_mem_server", mask="[REDACTED]", labeled=True)[0]


def iso(ts):
    dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def tokens(text):
    return [t for t in line_facts.bigram_tokens(redact(text)) if len(t) > 1 or t.isascii()]


def idf(token_lists):
    """這個 user 的記憶裡每個二字詞的 idf＝ln(1＋N/df)。"""
    lists = [set(t) for t in token_lists]
    df = {}
    for tokens_ in lists:
        for t in tokens_:
            df[t] = df.get(t, 0) + 1
    n = len(lists)
    return {t: math.log(1 + n / count) for t, count in df.items()}


def lexical_score(query_tokens, memory_tokens, weights):
    """idf 加權的查詢覆蓋率：只算記憶庫裡出現過的詞（「你還記得…嗎」這種問句字不會稀釋分數），罕見詞比常見詞重。"""
    q = {t for t in query_tokens if t in weights}
    total = sum(weights[t] for t in q)
    if not total:
        return 0.0
    have = set(memory_tokens)
    return sum(weights[t] for t in q if t in have) / total


class ExtractError(Exception):
    def __init__(self, reason, detail=""):
        super().__init__(detail or reason)
        self.reason, self.detail = reason, detail or reason


def parse_extract(text):
    """模型回的 JSON → 動作清單。壞掉的分 empty／truncated／not_json（外掛遇到這三種會重試一次）。"""
    raw = str(text or "").strip()
    if not raw:
        raise ExtractError("empty", "model returned nothing")
    fenced = re.search(r"\{[\s\S]*\}", raw)
    if not fenced:
        raise ExtractError("truncated" if raw.startswith("{") else "not_json", "no JSON object in reply")
    try:
        data = json.loads(fenced.group(0))
    except ValueError as exc:
        raise ExtractError("not_json", f"bad JSON: {exc}") from exc
    items = data.get("memory") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ExtractError("not_json", "missing memory list")
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        event = str(item.get("event") or "").upper()
        if event in ("ADD", "UPDATE", "DELETE", "NONE"):
            out.append({"event": event, "id": str(item.get("id") or "").strip(), "text": str(item.get("text") or "").strip()})
    return out


class Store:
    """一個 SQLite 檔＝一個記憶庫。每個查詢都帶 user_id 條件。執行緒安全（一把鎖）。"""

    def __init__(self, path, extractor=None, now=time.time):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.extractor, self.now = extractor, now
        self.lock = threading.RLock()
        with self.lock, self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS memories(
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, agent_id TEXT, run_id TEXT, memory TEXT NOT NULL,
                    hash TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, vec BLOB);
                CREATE INDEX IF NOT EXISTS memories_user ON memories(user_id, created_at);
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(tokens, id UNINDEXED, user_id UNINDEXED);
                CREATE TABLE IF NOT EXISTS history(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT, user_id TEXT, event TEXT,
                    old TEXT, new TEXT, at TEXT);
            """)
            have = {r[1] for r in self.db.execute("PRAGMA table_info(memories)")}
            for column in _EXTRA_COLUMNS:  # 舊檔補欄位（封存／版本）
                if column.split()[0] not in have:
                    self.db.execute(f"ALTER TABLE memories ADD COLUMN {column}")
            self.db.execute("CREATE INDEX IF NOT EXISTS memories_superseded ON memories(superseded_by)")
            self.db.executescript(PENDING_DDL)

    # ---- 寫入 ----
    def _row(self, row, score=None):
        out = {"id": row["id"], "memory": row["memory"], "user_id": row["user_id"], "agent_id": row["agent_id"],
               "metadata": json.loads(row["metadata"] or "{}"), "created_at": row["created_at"],
               "updated_at": row["updated_at"]}
        if row["run_id"]:
            out["run_id"] = row["run_id"]
        for key in ("archived_at", "archived_by", "invalid_at", "superseded_by"):  # 現行列都是 NULL：輸出跟以前一樣
            if row[key]:
                out[key] = row[key]
        if score is not None:
            out["score"] = round(score, 4)
        return out

    def _log(self, memory_id, user_id, event, old, new):
        self.db.execute("INSERT INTO history(memory_id, user_id, event, old, new, at) VALUES (?,?,?,?,?,?)",
                        (memory_id, user_id, event, old, new, iso(self.now())))

    def insert(self, user_id, text, *, agent_id=None, run_id=None, metadata=None, created_at=None,
               memory_id=None):
        """逐字存一條（先濾秘密）；同一個 user 已經有一模一樣的字就不重存，回 (id, "NONE")。
        memory_id：搬家時沿用舊 id（橋接的封存庫用 id 對應版本標記、情節來源），格式不對或已被用掉就換新的。"""
        text = redact(text).strip()
        if not text:
            raise ValueError("empty memory")
        digest = hashlib.sha256(line_facts.normalize_zh(text).encode("utf-8")).hexdigest()
        with self.lock:
            same = self.db.execute(f"SELECT id FROM memories WHERE user_id=? AND hash=? AND {ACTIVE}",
                                   (user_id, digest)).fetchone()
            if same:
                return same["id"], "NONE"
            if not (memory_id and ID_RE.match(str(memory_id))
                    and not self.db.execute("SELECT 1 FROM memories WHERE id=?", (str(memory_id),)).fetchone()):
                memory_id = f"mem_{uuid.uuid4().hex}"
            memory_id = str(memory_id)
            stamp = iso(self.now() if created_at is None else created_at)
            with self.db:
                self.db.execute("INSERT INTO memories(id, user_id, agent_id, run_id, memory, hash, metadata, created_at,"
                                " updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                                (memory_id, user_id, agent_id, run_id, text, digest,
                                 json.dumps(metadata or {}, ensure_ascii=False), stamp, stamp))
                self.db.execute("INSERT INTO memories_fts(tokens, id, user_id) VALUES (?,?,?)",
                                (" ".join(tokens(text)), memory_id, user_id))
                self._log(memory_id, user_id, "ADD", None, text)
            return memory_id, "ADD"

    def get(self, memory_id, users, include_archived=False):
        """預設只回進召回的列；include_archived＝封存、失效的版本也回（退回、查原文用）。"""
        users = list(users)
        if not ID_RE.match(str(memory_id or "")) or not users:
            return None
        active = "" if include_archived else f" AND {ACTIVE}"
        with self.lock:
            row = self.db.execute(f"SELECT * FROM memories WHERE id=? AND user_id IN ({','.join('?' * len(users))})"
                                  f"{active}", (memory_id, *users)).fetchone()
        return self._row(row) if row else None

    def update(self, memory_id, text, users, metadata=None):
        """改口：舊內容另存一列失效版本（invalid_at、superseded_by＝memory_id），主列換新內容（id 不變）。"""
        current = self.get(memory_id, users)
        if not current:
            return None
        text = redact(text).strip()
        if not text:
            raise ValueError("empty memory")
        digest = hashlib.sha256(line_facts.normalize_zh(text).encode("utf-8")).hexdigest()
        meta = dict(current["metadata"])
        if isinstance(metadata, dict):
            meta.update(metadata)
        with self.lock:
            old = self.db.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if old["hash"] == digest:  # 字沒變：只更新附帶資料，不另存版本
                with self.db:
                    self.db.execute("UPDATE memories SET metadata=? WHERE id=?",
                                    (json.dumps(meta, ensure_ascii=False), memory_id))
                return current
        with self.lock, self.db:
            stamp = iso(self.now())
            n = self.db.execute("SELECT COUNT(*) FROM memories WHERE superseded_by=?", (memory_id,)).fetchone()[0] + 1
            while self.db.execute("SELECT 1 FROM memories WHERE id=?", (f"{memory_id}:v{n}",)).fetchone():
                n += 1
            self.db.execute("INSERT INTO memories(id, user_id, agent_id, run_id, memory, hash, metadata, created_at, "
                            "updated_at, vec, invalid_at, superseded_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (f"{memory_id}:v{n}", old["user_id"], old["agent_id"], old["run_id"], old["memory"],
                             old["hash"], old["metadata"], old["created_at"], old["updated_at"], old["vec"], stamp,
                             memory_id))
            # 舊的向量跟著舊版那一列走；換了內容，主列就不留對不上的
            self.db.execute("UPDATE memories SET memory=?, hash=?, metadata=?, updated_at=?, vec=NULL WHERE id=?",
                            (text, digest, json.dumps(meta, ensure_ascii=False), stamp, memory_id))
            self.db.execute("UPDATE memories_fts SET tokens=? WHERE id=?", (" ".join(tokens(text)), memory_id))
            self._log(memory_id, current["user_id"], "UPDATE", current["memory"], text)
        return current

    def delete(self, memory_id, users, reason=None):
        """reason 是他明說要刪：硬刪（連同舊版本）。其他（程式、模型、外掛）：封存，restore 找得回。"""
        current = self.get(memory_id, users, include_archived=reason in HIS_DELETES)  # 他要刪的：收起來的也真的刪掉
        if not current:
            return None
        with self.lock, self.db:
            if reason in HIS_DELETES:
                self.db.execute("DELETE FROM memories WHERE id=? OR superseded_by=?", (memory_id, memory_id))
                self.db.execute("DELETE FROM memories_fts WHERE id=?", (memory_id,))
                self._log(memory_id, current["user_id"], "DELETE", current["memory"], None)
            else:
                self.db.execute("UPDATE memories SET archived_at=?, archived_by=? WHERE id=?",
                                (iso(self.now()), str(reason or "program")[:60], memory_id))
                self._log(memory_id, current["user_id"], "ARCHIVE", current["memory"], None)
        return current

    def restore(self, memory_id, users):
        """把封存的列放回召回。同一個 user 已經有一模一樣的現行記憶：不重複放回（回 True，那條就是它）。"""
        row = self.get(memory_id, users, include_archived=True)
        if not row or row.get("invalid_at"):
            return False
        if not row.get("archived_at"):
            return True
        with self.lock, self.db:
            digest = self.db.execute("SELECT hash FROM memories WHERE id=?", (memory_id,)).fetchone()[0]
            if self.db.execute(f"SELECT 1 FROM memories WHERE user_id=? AND hash=? AND {ACTIVE}",
                               (row["user_id"], digest)).fetchone():
                return True
            self.db.execute("UPDATE memories SET archived_at=NULL, archived_by=NULL WHERE id=?", (memory_id,))
            self._log(memory_id, row["user_id"], "RESTORE", None, row["memory"])
        return True

    def versions(self, memory_id, users):
        """這條記憶的每一版（舊到新）：失效的舊版＋主列（主列封存了也回）。"""
        users = list(users)
        if not ID_RE.match(str(memory_id or "")) or not users:
            return []
        marks = ",".join("?" * len(users))
        with self.lock:
            rows = self.db.execute(f"SELECT * FROM memories WHERE superseded_by=? AND user_id IN ({marks}) "
                                   "ORDER BY invalid_at, rowid", (memory_id, *users)).fetchall()
            head = self.db.execute(f"SELECT * FROM memories WHERE id=? AND user_id IN ({marks})",
                                   (memory_id, *users)).fetchone()
        return [self._row(r) for r in rows] + ([self._row(head)] if head else [])

    def archived(self, user_id):
        """封存的（不含改口留下的舊版本），由新到舊。"""
        with self.lock:
            rows = self.db.execute("SELECT * FROM memories WHERE user_id=? AND archived_at IS NOT NULL "
                                   "AND invalid_at IS NULL ORDER BY archived_at DESC, rowid DESC", (user_id,)).fetchall()
        return [self._row(r) for r in rows]

    def list(self, user_id, top_k=100):
        """由新到舊；內容是空的（舊版或手動寫進來的）不回。"""
        top_k = max(1, min(LIST_MAX, int(top_k or 100)))
        with self.lock:
            rows = self.db.execute(f"SELECT * FROM memories WHERE user_id=? AND {ACTIVE} "
                                   "ORDER BY created_at DESC, rowid DESC", (user_id,)).fetchall()
        return [self._row(r) for r in rows if not line_memcheck.blank(r["memory"])][:top_k]

    def history(self, user_id):
        with self.lock:
            rows = self.db.execute("SELECT memory_id, event, old, new, at FROM history WHERE user_id=? ORDER BY seq",
                                   (user_id,)).fetchall()
        return [dict(r) for r in rows]

    # ---- 檢索 ----
    def search(self, user_id, query, top_k=TOP_K_DEFAULT, threshold=None):
        top_k = max(1, min(TOP_K_MAX, int(top_k or TOP_K_DEFAULT)))
        query = redact(query)[:6000]
        q_tokens = tokens(query)
        with self.lock:
            rows = self.db.execute(f"SELECT * FROM memories WHERE user_id=? AND {ACTIVE}", (user_id,)).fetchall()
            live = {r["id"] for r in rows}  # 封存、失效的不算 idf、也不回
            indexed = {r[0]: r[1].split() for r in self.db.execute(
                "SELECT id, tokens FROM memories_fts WHERE user_id=?", (user_id,)) if r[0] in live}
        weights = idf(indexed.values())
        floor = MIN_SCORE if threshold is None else max(MIN_SCORE, float(threshold))
        scored = []
        for row in rows:
            if line_memcheck.blank(row["memory"]):  # 空內容不當成「查到的」回給模型
                continue
            score = lexical_score(q_tokens, indexed.get(row["id"]) or (), weights)
            if score >= floor:
                scored.append((score, row["created_at"], row))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [self._row(row, score) for score, _at, row in scored[:top_k]]

    # ---- 新增（infer）----
    def add(self, user_id, messages, *, agent_id=None, run_id=None, metadata=None, infer=False):
        messages = [m for m in messages or [] if isinstance(m, dict) and str(m.get("content") or "").strip()]
        if not infer:
            out = []
            for message in messages:
                text = redact(message["content"]).strip()
                why = line_authz.content_source(message["content"])
                if not why and isinstance(metadata, dict) and metadata.get("origin") == "quoted":
                    why = "from_forward"  # 記的她自己標：這是他貼上來的別人的話
                if why:  # 附件、引用、轉貼先放待確認；其他照常直接記
                    self._hold(user_id, text, why, agent_id, run_id, metadata)
                    out.append({"id": "", "memory": text, "event": "NONE", "held": why})
                    continue
                memory_id, event = self.insert(user_id, message["content"], agent_id=agent_id, run_id=run_id,
                                               metadata=metadata)
                out.append({"id": memory_id, "memory": text, "event": event})
            return out
        if not self.extractor:
            raise ExtractError("no_extractor", "infer:true needs an extractor")
        said = "\n".join(str(m["content"]) for m in messages if m.get("role") == "user")
        neighbors = self.search(user_id, said, EXTRACT_NEIGHBORS) if said.strip() else []
        numbered = {str(n + 1): item for n, item in enumerate(neighbors)}
        dialog = "\n".join(f"{m.get('role', 'user')}: {redact(m['content'])}" for m in messages)
        existing = "\n".join(f"[{key}] {item['memory']}" for key, item in numbered.items()) or "（沒有）"
        try:
            reply = self.extractor(EXTRACT_PROMPT, f"對話：\n{dialog}\n\n既有記憶：\n{existing}")
        except ExtractError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ExtractError("llm_error", f"{type(exc).__name__}: {exc}"[:200]) from exc
        out = []
        for action in parse_extract(reply):
            target = numbered.get(action["id"])
            if action["event"] == "ADD" and action["text"]:
                memory_id, event = self.insert(user_id, action["text"], agent_id=agent_id, run_id=run_id,
                                               metadata=metadata)
                out.append({"id": memory_id, "memory": redact(action["text"]), "event": "ADD" if event == "ADD" else "NONE"})
            elif action["event"] == "UPDATE" and target and action["text"]:
                self.update(target["id"], action["text"], [user_id], metadata)
                out.append({"id": target["id"], "memory": redact(action["text"]), "event": "UPDATE",
                            "previous_memory": target["memory"]})
            elif action["event"] == "DELETE" and target:
                self.delete(target["id"], [user_id], reason="infer")  # 模型推斷的刪除只封存
                out.append({"id": target["id"], "memory": target["memory"], "event": "DELETE"})
            elif action["event"] == "NONE" and target:
                out.append({"id": target["id"], "memory": target["memory"], "event": "NONE"})
        return out

    # ---- 待確認----
    def _hold(self, user_id, text, why, agent_id, run_id, metadata):
        meta = metadata if isinstance(metadata, dict) else {}
        source = {"user_id": user_id, "agent_id": agent_id, "run_id": run_id, "metadata": meta}
        with self.lock:
            line_facts.hold(self.db, text, meta.get("type"), meta.get("path"), why, source=source, now=self.now())
        LOG.info("xl hold: rule=attach kind=%s", why)  # 紀錄只留規則名＋類型，不留內容

    def held_list(self, limit=50):
        with self.lock:
            return [item for state in line_facts.PENDING_STATES
                    for item in line_facts.held(self.db, limit, state=state)]

    def confirm_held(self, held_id, user_id):
        """他按了記下：照原本要存的樣子存進記憶庫，待確認那筆標 kept。"""
        with self.lock:
            item = next((h for h in self.held_list(1000) if h["id"] == int(held_id)), None)
            if not item:
                return None
            source = item["source"] if isinstance(item["source"], dict) else {}
            memory_id, event = self.insert(user_id, item["content"], agent_id=source.get("agent_id"),
                                           run_id=source.get("run_id"), metadata=source.get("metadata") or None)
            line_facts.settle_held(self.db, held_id, "kept")
        return {"id": memory_id, "event": event}

    def drop_held(self, held_id):
        """丟掉：只標 dropped，不刪那一筆。"""
        with self.lock:
            return bool(line_facts.settle_held(self.db, held_id, "dropped"))

    def close(self):
        with self.lock:
            self.db.close()


class _Handler(BaseHTTPRequestHandler):
    server_version = "xl-mem/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 不寫存取紀錄（裡面會有查詢字）
        return

    def _send(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _users(self):
        """這把金鑰能存取的 user_id（x-api-key，或 Authorization: Bearer／Token）。認不得回 None。"""
        given = self.headers.get("x-api-key") or ""
        auth = self.headers.get("Authorization") or ""
        if not given and " " in auth:
            scheme, _, value = auth.partition(" ")
            if scheme.lower() in ("bearer", "token"):
                given = value.strip()
        if not given:
            return None
        for key, users in self.server.keys.items():
            if hmac.compare_digest(key.encode("utf-8"), given.encode("utf-8")):
                return users
        return None

    def _body(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > BODY_MAX:
            raise ValueError("body too large")
        raw = self.rfile.read(size) if size else b""
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if not isinstance(data, dict):
            raise ValueError("body must be an object")
        return data

    def _route(self, method):
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        try:  # 先把本文讀完再檢查金鑰：沒讀完就回 401，同一條 keep-alive 連線的下一個請求會壞掉
            body = self._body() if method in ("POST", "PUT") else {}
            error = None
        except ValueError as exc:
            body, error = {}, str(exc)
            self.close_connection = True
        users = self._users()
        if users is None:
            return self._send(401, {"detail": "unauthorized"})
        if error:
            return self._send(400, {"detail": error})
        store = self.server.store
        if path == "/search" and method == "POST":
            user_id = (body.get("filters") or {}).get("user_id") if isinstance(body.get("filters"), dict) else None
            if not user_id:
                return self._send(400, {"detail": "filters.user_id is required"})
            if user_id not in users:
                return self._send(404, {"detail": "user not found"})
            query = str(body.get("query") or "")
            threshold = body.get("threshold")
            threshold = float(threshold) if isinstance(threshold, (int, float)) and not isinstance(threshold, bool) else None
            return self._send(200, {"results": store.search(user_id, query, body.get("top_k") or TOP_K_DEFAULT,
                                                            threshold)})
        if path == "/memories" and method == "POST":
            user_id = body.get("user_id")
            if not user_id:
                return self._send(400, {"detail": "user_id is required"})
            if user_id not in users:
                return self._send(404, {"detail": "user not found"})
            messages = body.get("messages")
            if not isinstance(messages, list) or not messages:
                return self._send(400, {"detail": "messages is required"})
            try:
                results = store.add(user_id, messages, agent_id=body.get("agent_id"), run_id=body.get("run_id"),
                                    metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
                                    infer=body.get("infer") is True)
            except ExtractError as exc:
                return self._send(422, {"code": "LLM_EXTRACT_FAILED", "extractReason": exc.reason, "component": "llm",
                                        "step": "llm_extract", "detail": exc.detail})
            except ValueError as exc:
                return self._send(400, {"detail": str(exc)})
            return self._send(200, {"results": results})
        if path == "/memories" and method == "GET":
            query = parse_qs(parts.query)
            user_id = (query.get("user_id") or [""])[0]
            if not user_id:
                return self._send(400, {"detail": "user_id is required"})
            if user_id not in users:
                return self._send(404, {"detail": "user not found"})
            try:
                top_k = int((query.get("top_k") or ["100"])[0])
            except ValueError:
                return self._send(400, {"detail": "top_k must be a number"})
            return self._send(200, {"results": store.list(user_id, top_k)})
        if path.startswith("/memories/"):
            memory_id = unquote(path[len("/memories/"):])
            if not ID_RE.match(memory_id):
                return self._send(404, {"detail": "Memory not found"})
            if method == "GET":
                found = store.get(memory_id, users)
                return self._send(200, found) if found else self._send(404, {"detail": "Memory not found"})
            if method == "PUT":
                text = body.get("text")
                if not isinstance(text, str) or not text.strip():
                    return self._send(400, {"detail": "text is required"})
                try:
                    done = store.update(memory_id, text, users, body.get("metadata"))
                except ValueError as exc:
                    return self._send(400, {"detail": str(exc)})
                return self._send(200, UPDATED) if done else self._send(404, {"detail": "Memory not found"})
            if method == "DELETE":  # 外掛、模型的刪除一律封存；他的刪除走 bridge、帶理由
                done = store.delete(memory_id, users)
                return self._send(200, DELETED) if done else self._send(404, {"detail": "Memory not found"})
        return self._send(404, {"detail": "not found"})

    def do_GET(self):  # noqa: N802
        self._route("GET")

    def do_POST(self):  # noqa: N802
        self._route("POST")

    def do_PUT(self):  # noqa: N802
        self._route("PUT")

    def do_DELETE(self):  # noqa: N802
        self._route("DELETE")


class MemoryServer:
    """一個記憶庫一個服務：store＋金鑰→可存取的 user_id。"""

    def __init__(self, store, keys, host="127.0.0.1", port=0):
        if host not in LOCAL_HOSTS:
            raise ValueError("xl-mem only binds to this machine")
        if port and port < PORT_MIN:
            raise ValueError(f"port must be >= {PORT_MIN}")
        if not keys or any(not k or not users for k, users in keys.items()):
            raise ValueError("every key needs at least one user_id")
        self.httpd = ThreadingHTTPServer((host, port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.store = store
        self.httpd.keys = {k: frozenset(v) for k, v in keys.items()}
        self.thread = None

    @property
    def url(self):
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self):
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        self.thread.start()
        return self.url

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.thread:
            self.thread.join(5)


def main(argv=None):
    parser = argparse.ArgumentParser(description="xl-memory 後端雛形（本機 REST，一個記憶庫）")
    parser.add_argument("--db", required=True, help="SQLite 檔")
    parser.add_argument("--port", type=int, required=True, help=f">= {PORT_MIN}")
    parser.add_argument("--user", required=True, action="append", help="這把金鑰可存取的 user_id（可多個）")
    parser.add_argument("--key-env", required=True, help="金鑰放在哪個環境變數（不印）")
    args = parser.parse_args(argv)
    key = os.environ.get(args.key_env) or ""
    if not key:
        raise SystemExit(f"環境變數 {args.key_env} 沒有金鑰")
    server = MemoryServer(Store(args.db), {key: args.user}, port=args.port)
    print(f"xl-mem listening on {server.url}", flush=True)
    try:
        server.httpd.serve_forever()
    finally:
        server.httpd.server_close()


if __name__ == "__main__":
    main()

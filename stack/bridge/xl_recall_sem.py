"""每輪找記憶的「意思」那一半：記憶的向量放在記憶體，問一句就比一次。

- 模型：line_embed（embeddinggemma-2，只有 xl-host 開著一份）。別的行程用 line_embed_remote 向它要，同一個 Semantic 照樣能用。
- 記憶向量的鍵是 line_embed.digest（含模型名、維度、執行環境）。bridge 封存庫 mem_vec 已經算好的唯讀借用；
  沒有的自己算、只放記憶體（不寫封存庫，避免和 bridge 搶寫）。
- 模型沒開、當掉：當場開起來再算（最多等 WAIT 秒）。真的不行才回 None，呼叫端靠字面和她自己的判斷，並留紀錄。
- 分數只看意思，沒有時間衰減、不降權（不模擬遺忘）。怎麼排、帶不帶在 xl_recall_rank。
"""
from __future__ import annotations

import array
import collections
import logging
import sqlite3
import threading
import time
from pathlib import Path

import line_embed
import xl_recall_rank

LOG = logging.getLogger("line.xl_recall_sem")
WAIT = 6.0  # 每輪最多等幾秒（平常一句 0.1 秒；當掉重開 1.3～3.7 秒）；超過這輪只比字面
TURN_EMBED = 4  # 每輪順手補算幾條還沒有向量的記憶（剛寫進去的）；更多的交給背景
READY_WAIT = 2.0  # 剛寫進去的那幾條最多等幾秒（平常 0.4 秒）；沒趕上這輪那幾條只比字面
WARM_BATCH = 8  # 背景一次算幾條（每批放一次鎖，輪到聊天時不用等太久）
QUERY_CHARS = 500  # 前幾句＋這句太長時留最後幾字（他這句在最後）
TIMINGS = 200  # 記最近幾輪的耗時（量 p95）
digest = line_embed.digest


def _open(source):
    """封存庫：測試給連線（不關），正式給路徑（唯讀開、用完關）。回 (連線, 要不要關)。"""
    if source is None:
        return None, False
    if isinstance(source, sqlite3.Connection):
        return source, False
    path = Path(source)
    if not path.is_file():
        return None, False
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2), True


def _bar():
    """翻聊天紀錄用的語意門檻（z）和寬限：設定頁 search_sem_z10／search_sem_grace10。"""
    try:
        import line_memcheck  # noqa: PLC0415
        return (line_memcheck.number("search_sem_z10") / 10.0,
                line_memcheck.number("search_sem_grace10") / 10.0)
    except Exception:  # noqa: BLE001
        return 3.0, 0.5


class Semantic:
    """一個 xl-host 一份。look() 給每輪用（同步、有時限）；warm() 給背景用（開模型、補算向量）。"""

    QUERY_CHARS = QUERY_CHARS

    def __init__(self, embedder):
        self.embedder = embedder
        self.vecs = {}  # 內容雜湊 → 向量（只在記憶體；array 比 list 省約十倍）
        self.usual = {}  # 內容雜湊 → 這條記憶平常和閒聊多像（平均, 標準差）
        self.anchors = None  # 64 句背景錨點的向量
        self.casual = None  # (360 句閒聊的平均向量, 每 5 句取一句的向量)：和 line_context._cohort_vectors 一樣
        self._looked = set()  # 封存庫找過的內容雜湊（找不到的也記，不每輪重查）
        self._warm = self._ask = self._refill = None
        self._warm_lock = threading.Lock()
        self._base_lock = threading.RLock()  # 背景句只算一次：剛開機他就說話時，等正在算的那次，不另外再算
        self.timings = collections.deque(maxlen=TIMINGS)  # (毫秒, 狀態)
        self.state = "new"

    def _keep(self, key, vec):
        self.vecs[key] = array.array("f", vec)

    def _usual(self, key):
        got = self.usual.get(key)
        if got is None:
            vec = self.vecs[key]
            mean, sample = self._cohort()
            got = self.usual[key] = (xl_recall_rank.dot(vec, mean),
                                     xl_recall_rank.spread([xl_recall_rank.dot(vec, c) for c in sample])[1])
        return got

    # ---- 封存庫借用 bridge 算好的向量 ----
    def seed(self, source, digests):
        """mem_vec 唯讀借用；壞了、沒有就算了。鍵裡有模型名，別的模型算的借不到。回借到幾條。"""
        want = [d for d in digests if d not in self.vecs and d not in self._looked]
        if not want:
            return 0
        got = 0
        try:
            conn, close = _open(source)
        except (sqlite3.Error, OSError) as exc:
            LOG.warning("xl_recall_sem: archive open failed (%s)", type(exc).__name__)
            return 0
        if conn is None:
            return 0
        try:
            for start in range(0, len(want), 400):
                chunk = want[start:start + 400]
                marks = ",".join("?" * len(chunk))
                for key, blob in conn.execute(f"SELECT digest, vec FROM mem_vec WHERE digest IN ({marks})", chunk):
                    if len(blob) == 4 * line_embed.DIM:
                        self.vecs[key] = array.array("f", blob)
                        got += 1
            self._looked.update(want)
        except sqlite3.Error as exc:
            LOG.warning("xl_recall_sem: archive vectors skipped (%s)", type(exc).__name__)
        finally:
            if close:
                conn.close()
        return got

    # ---- 背景：開模型、補算 ----
    def warm(self, pool, source=None, usual=True):
        """同步：借封存庫的向量、開模型、算背景句和還沒有向量的記憶。回這次算了幾條；模型壞了回 -1。
        usual＝連每條記憶平常跟閒聊多像也先算好（翻聊天用不到）。"""
        if self.embedder is None:
            return -1
        try:
            return self._warm_now(pool, source, usual)
        except Exception as exc:  # noqa: BLE001 - 模型壞了：這次不算，下次再來
            LOG.warning("xl_recall_sem: warm failed (%s)", type(exc).__name__)
            self.state = "down"
            return -1

    def _embed(self, texts, kind):
        vecs = self.embedder.embed(texts, kind)
        if not vecs or len(vecs) != len(texts):
            raise RuntimeError("no vectors")
        return vecs

    def _base(self):
        """64 句背景錨點（先算好的，line_embed.prepared；換了模型才現算一次）。"""
        with self._base_lock:
            if self.anchors is None:
                import line_context  # noqa: PLC0415
                self.anchors = [array.array("f", v) for v in self._embed(list(line_context.NULL_ANCHORS), "passage")]
            return self.anchors

    def _cohort(self):
        """閒聊句庫：(全部的平均向量, 每幾句取一句的向量)。也是先算好的。"""
        with self._base_lock:
            if self.casual is None:
                import line_casual_corpus  # noqa: PLC0415
                import line_context  # noqa: PLC0415
                words = list(line_casual_corpus.SENTENCES)
                vecs = [v for start in range(0, len(words), WARM_BATCH) for v in self._embed(words[start:start + WARM_BATCH], "query")]
                self.casual = (array.array("f", [sum(col) / len(vecs) for col in zip(*vecs)]),
                               [array.array("f", v) for v in vecs[::line_context.HUB_SIGMA_STEP]])
            return self.casual

    def _warm_now(self, pool, source, usual):
        keys = {digest(m.get("content")): m.get("content") for m in pool or () if str(m.get("content") or "").strip()}
        self.seed(source, list(keys))
        wake = getattr(self.embedder, "wake", None)  # 向量全都借得到也要把模型開著，不等他開口才開
        if wake is not None and not wake():
            raise RuntimeError("model not running")
        self._base()
        if usual:
            self._cohort()
        missing = [(k, text) for k, text in keys.items() if k not in self.vecs]
        for start in range(0, len(missing), WARM_BATCH):
            part = missing[start:start + WARM_BATCH]
            for (key, _text), vec in zip(part, self._embed([text for _k, text in part], "passage")):
                self._keep(key, vec)
        for key in keys if usual else ():
            self._usual(key)
        self.state = "ready"
        return len(missing)

    def kick(self, pool_fn, source=None):
        """背景跑 warm（同時只跑一個）。pool_fn：讀記憶池的函式（在背景執行緒裡讀）。"""
        with self._warm_lock:
            self._refill = (pool_fn, source)
            if self._warm is not None and self._warm.is_alive():
                return False

            def run():
                try:
                    self.warm(pool_fn(), source)
                except Exception as exc:  # noqa: BLE001 - 背景補算壞了下次再來
                    LOG.warning("xl_recall_sem: warm failed (%s)", type(exc).__name__)
                    self.state = "down"

            self._warm = threading.Thread(target=run, name="xl-recall-warm", daemon=True)
            self._warm.start()
            return True

    def tend(self):
        """xl-host 每幾秒看一眼：模型當掉或被關掉就在背景重開。回 True＝這次去開了。"""
        running = getattr(self.embedder, "running", None)
        if running is None or running():
            return False
        LOG.warning("xl_recall_sem: the embedding server is not running; starting it")
        return self.kick(*(self._refill or (list, None)))

    def vectors(self, texts, kind):
        """別的行程沒有自己的模型，來這裡要。模型沒開就當場開。文字不留、不記。
        一次 WARM_BATCH 條放一次鎖，她回話時找記憶不用排在整批後面。
        這邊已經算過的記憶直接給：重開後兩邊會要同一批，會等到逾時。"""
        out = [self.vecs.get(digest(text)) if kind == "passage" else None for text in texts]
        todo = [i for i, vec in enumerate(out) if vec is None]
        for start in range(0, len(todo), WARM_BATCH):
            part = todo[start:start + WARM_BATCH]
            vecs = self.embedder.embed([texts[i] for i in part], kind) if self.embedder is not None else None
            if not vecs or len(vecs) != len(part):
                return None
            for i, vec in zip(part, vecs):
                out[i] = vec
        return [list(vec) for vec in out]

    # ---- 每輪 ----
    def ask(self, texts, kind, usual=True, wait=None):
        """[向量…]，最多等 wait 秒；拿不到回 None（留紀錄）。usual＝接著要用 alike()。"""
        start, box = time.perf_counter(), {}

        def run():
            try:
                self._base()
                if usual:
                    self._cohort()
                box["got"] = self._embed(texts, kind)
            except Exception as exc:  # noqa: BLE001
                box["err"] = type(exc).__name__
        if self.embedder is None:
            return None
        thread = threading.Thread(target=run, name="xl-recall-query", daemon=True)
        thread.start()
        thread.join(wait or WAIT)
        got = box.get("got")
        state = "ok" if got else "slow" if thread.is_alive() else "down"
        self.timings.append(((time.perf_counter() - start) * 1000.0, state))
        if not got:
            LOG.warning("xl_recall_sem: no vector this turn (%s); words only", box.get("err") or state)
        return got

    def ready(self, pool, source=None, pool_fn=None):
        """這批記憶的向量備好：借封存庫的、順手補幾條剛寫的，其餘背景補（這輪那幾條只比字面）。"""
        keys = {digest(m.get("content")): m.get("content") for m in pool}
        if any(k not in self.vecs and k not in self._looked for k in keys):
            self.seed(source, list(keys))
        missing = [k for k in keys if k not in self.vecs]
        for key, vec in zip(missing[:TURN_EMBED], (self.ask([keys[k] for k in missing[:TURN_EMBED]], "passage", wait=READY_WAIT) if missing else None) or ()):
            self._keep(key, vec)
        if len(missing) > TURN_EMBED:
            self.kick(pool_fn or (lambda: pool), source)

    def cos(self, pool, vec):
        """(每條記憶和這個向量的 cosine（沒有向量的是 None）, 64 句背景的 cosine)。"""
        dot = xl_recall_rank.dot
        rows = [self.vecs.get(digest(m.get("content"))) for m in pool]
        return [None if r is None else dot(vec, r) for r in rows], [dot(vec, a) for a in self.anchors]

    def alike(self, pool, vec):
        cos, null = self.cos(pool, vec)
        usual = [(0.0, 1.0) if c is None else self._usual(digest(m.get("content"))) for c, m in zip(cos, pool)]
        return xl_recall_rank.alike(cos, null, usual)

    def scores(self, pool, query, source=None):
        """{記憶 id: 背景錨點 z}：翻聊天紀錄用（mylog_mcp）。拿不到回 None。"""
        query = str(query or "").strip()
        pool = [m for m in pool or () if str(m.get("content") or "").strip()]
        got = self.ask([query[-QUERY_CHARS:]], "query", usual=False) if query and pool else None
        if not got:
            return None
        cos, null = self.cos(pool, got[0])
        mu, sigma = xl_recall_rank.spread(null)
        return {str(m.get("id")): (c - mu) / sigma for m, c in zip(pool, cos) if c is not None}

    def p95(self):
        """最近幾次的耗時（毫秒）：(p50, p95, 筆數)。"""
        values = sorted(ms for ms, _state in self.timings)
        if not values:
            return None
        return values[len(values) // 2], values[max(0, int(len(values) * 0.95 + 0.5) - 1)], len(values)

    def close(self):
        try:
            if self.embedder is not None:
                self.embedder.close()
        except Exception:  # noqa: BLE001
            pass

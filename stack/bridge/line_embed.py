"""找記憶用的語意向量：embeddinggemma-2 Q8，由 llama.cpp 的 llama-server 常駐算（只用 CPU、2 緒，私有約 340 MB）。

- 模型和執行檔在 runtime/models/gguf（不進 git）。執行檔用拿掉 CUDA 元件的那份：同一個程式，只是不會去載顯示卡的東西。
- 一直開著，不自己睡。當掉、被關掉、沒反應：下一次要的時候當場重開再算一次；沒人要的時候由 xl-host 每幾秒看一眼補開。
- 只綁 127.0.0.1，埠用當下空的，通行碼每次開都換、只在兩邊的記憶體裡。綁在 xl-host 身上（winjob），xl-host 停它就停。
- 文字只在記憶體裡經過：不寫檔、關掉伺服器自己的紀錄；這裡的 log 只有錯誤類別和條數。
- 向量已正規化，cosine 就是內積。查詢和記憶要加的開頭照模型頁（PREFIX）。
"""
from __future__ import annotations

import functools
import hashlib
import http.client
import json
import logging
import operator
import os
import secrets
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

LOG = logging.getLogger("line_embed")
ROOT = Path(__file__).resolve().parents[2]


def _main_root(root=ROOT):
    """工作樹（.claude/worktrees、.session-scratch）裡沒有模型：往上找第一個有的資料夾，都沒有就用自己這層。"""
    return next((p for p in (root, *root.parents) if (p / "runtime" / "models" / "gguf").is_dir()), root)


GGUF = Path(os.environ.get("LINE_GGUF_DIR") or (_main_root() / "runtime" / "models" / "gguf"))
MODEL = GGUF / "embeddinggemma-2-Q8" / "embeddinggemma-2-Q8_0.gguf"
SERVER = GGUF / "llama-b13759-cpu" / "llama-server.exe"
DIM = 768
# 向量是誰算的：模型、維度、執行環境。存起來的向量都帶這個名字，任何一樣換了舊向量就對不上、會重算
SPACE = f"embeddinggemma-2-Q8-{DIM}-llama-b13759"
PREFIX = {"query": "task: search result | query: ", "passage": "title: none | text: "}
ARGS = ("--embedding", "--pooling", "mean", "-ngl", "0", "--device", "none", "-c", "1024", "-b", "1024", "-ub", "1024",
        "-np", "1", "-t", "2", "-tb", "2", "--threads-http", "2", "--cache-ram", "0", "--no-cache-prompt",
        "--ctx-checkpoints", "0", "--no-slots", "--no-webui", "--log-disable")
MAX_CHARS = 900        # 一段最多送幾字（一個中文字大約一個 token，上下文 1024）；還是太長就再對半切
PORTS = range(15960, 15990)  # 15000 以上（動態埠可能被系統保留）；挑當下空的
START_SECONDS = 60     # 開起來最多等幾秒（平常 1.1 秒）
TIMEOUT = 20           # 一批最多等幾秒（設定頁 memreuse_n_embed_timeout）
CHUNK = 32             # 一次送幾條，每批各自算 TIMEOUT
RETRY_SOON, RETRY_AFTER = 5, 60  # 重開過還是不行：停幾秒再試；連續第二次起停久一點
# 向量壞掉時外面看得出來（只有錯誤類別和數字，不含任何文字），/health 照這個顯示
TROUBLE = {}           # 模型名 → {"error", "at", "until", "failures"}
TROUBLE_SHOW = 3600    # 壞過的在 /health 留一小時，恢復成功就拿掉


class TooLong(ValueError):
    """這段字超過模型一次能看的長度。"""


def digest(content):
    """記憶向量的鍵：同一段字、同一個模型才會一樣。"""
    return hashlib.sha256(f"{SPACE}|passage:{content or ''}".encode()).hexdigest()


def named(key):
    """整組存一列的向量（背景錨點、閒聊句庫）的鍵。"""
    return f"{key}@{SPACE}"


# 拿來比的固定句子（64 句背景錨點、360 句閒聊，都是自編的）先算好放在 repo：剛開起來就能用，不用先算四十幾秒。
# 檔頭是模型名的雜湊，換模型就對不上、照平常那樣算；重做：stack/evals/recall_find_eval.py base
BASE = Path(__file__).resolve().parent / "assets" / "recall_base.bin"
_HALF = struct.Struct(f"<{DIM}e")


def base_key(text, kind):
    return hashlib.sha256(f"{kind}:{text}".encode()).digest()[:16]


@functools.lru_cache(maxsize=2)
def _base(space):
    try:
        raw = BASE.read_bytes()
    except OSError:
        return {}
    if raw[:32] != hashlib.sha256(space.encode()).digest():
        return {}
    return {raw[i:i + 16]: raw[i + 16:i + 16 + _HALF.size] for i in range(32, len(raw), 16 + _HALF.size)}


def prepared(texts, kind):
    """這幾句全部都是先算好的就直接回向量，不用叫模型；不是回 None。"""
    table = _base(SPACE)
    rows = [table.get(base_key(t, kind)) for t in texts] if texts and table else [None]
    return None if None in rows else [list(_HALF.unpack(r)) for r in rows]


def cosine(a, b):
    if len(a) != len(b):  # 不同模型（維度不同）的向量不能比：回 0，不靜默截斷
        return 0.0
    return sum(map(operator.mul, a, b))


def health(now=None):
    """給 /health：最近一小時壞過、還沒恢復的向量模型。沒有就回 {}（/health 不多一個欄位）。"""
    now = time.time() if now is None else now
    return {name: {"error": item["error"], "failures": item["failures"], "retry_in_s": max(0, int(item["until"] - now))}
            for name, item in list(TROUBLE.items()) if now - item["at"] < TROUBLE_SHOW}


def trouble(error, until, now):
    before = TROUBLE.get(SPACE) or {}
    TROUBLE[SPACE] = {"error": error, "at": now, "until": until, "failures": int(before.get("failures") or 0) + 1}


def _free_port(ports=PORTS):
    for port in ports:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise OSError("no free port for the embedding server")


class Embedder:
    """開著 llama-server 的那一份（正式只有 xl-host 開）。embed 是同步的、可以從好幾條執行緒叫：排隊用同一個行程，不會開出第二份。"""

    def __init__(self, server=SERVER, model=MODEL):
        self.server, self.model = Path(server), Path(model)
        self.model_dir = Path(SPACE)  # 向量快取看這個名字認模型
        self.proc = self.port = self._key = self._job = None
        self.lock = threading.RLock()
        self.down_until, self.misses, self.starts, self._closed = 0.0, 0, 0, False

    def available(self):
        return self.server.is_file() and self.model.is_file() and time.time() >= self.down_until

    def wake(self):
        """背景用：確定它開著、算得出來（沒開就開）。不行就和 embed 一樣停一下再試。"""
        return self._part([PREFIX["query"]]) is not None

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        """沒在跑就開起來（已經在跑什麼都不做）。開不起來丟例外。"""
        with self.lock:
            if self.running():
                return
            if self._closed:
                raise RuntimeError("closed")
            self._stop()
            self.port, self._key = _free_port(), secrets.token_urlsafe(24)
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("LLAMA_", "HF_"))}
            env["LLAMA_API_KEY"] = self._key  # 不放在命令列，別的程式看不到
            self.proc = subprocess.Popen(
                [str(self.server), "-m", str(self.model), "--host", "127.0.0.1", "--port", str(self.port), *ARGS],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            import winjob  # noqa: PLC0415
            self._job = winjob.tie(self.proc)
            until = time.monotonic() + START_SECONDS
            while self.running() and time.monotonic() < until:
                try:
                    if self._http("GET", "/health", None, 2)[0] == 200:
                        self.starts += 1
                        LOG.info("embedding server up (pid %s, port %s, start %d)", self.proc.pid, self.port, self.starts)
                        return
                except (OSError, http.client.HTTPException, ValueError):
                    pass
                time.sleep(0.05)
            self._stop()
            raise TimeoutError("embedding server did not start")

    def _http(self, method, path, body, timeout):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
                         {"Content-Type": "application/json", "Authorization": f"Bearer {self._key}"})
            response = conn.getresponse()
            return response.status, json.loads(response.read() or b"{}")
        finally:
            conn.close()

    def _stop(self):
        if self.proc is not None:
            try:
                self.proc.kill()
                self.proc.wait(5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        self.proc = None

    def embed(self, texts, kind="passage"):
        """[[float…]…]，順序和 texts 一樣。壞了會當場重開再試一次；還是不行回 None（呼叫端只比字面）。"""
        head, texts, out = PREFIX[kind], [str(t or "")[:MAX_CHARS] for t in texts or ()], []
        known = prepared(texts, kind)
        if known:
            return known
        for start in range(0, len(texts), CHUNK):
            part = self._part([head + t for t in texts[start:start + CHUNK]])
            if part is None:
                return None
            out += part
        return out

    def _part(self, texts):
        if not self.available():
            return None
        with self.lock:
            for again in (False, True):
                try:
                    self.start()
                    vectors = self._ask(texts)
                    self.misses = 0
                    TROUBLE.pop(SPACE, None)  # 恢復了
                    return vectors
                except Exception as exc:  # noqa: BLE001 - 語意檢索壞了不能拖垮回話
                    name = type(exc).__name__
                    LOG.warning("embedding failed (%s, %d texts)%s", name, len(texts), "" if again else "; restarting it once")
                    self._stop()
                    if self._closed:
                        return None
            self.misses += 1
            now = time.time()
            self.down_until = now + (RETRY_SOON if self.misses == 1 else RETRY_AFTER)
            trouble(name, self.down_until, now)
            return None

    def _ask(self, texts):
        try:
            return self._post(texts)
        except TooLong:
            if len(texts) == 1:
                if len(texts[0]) < 60:
                    raise
                return self._ask([texts[0][:len(texts[0]) // 2]])
            return [v for t in texts for v in self._ask([t])]

    def _post(self, texts):
        code, data = self._http("POST", "/v1/embeddings", {"input": texts, "encoding_format": "float"}, TIMEOUT)
        if code != 200:
            said = str((data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data).lower()
            if "too large" in said or "exceed" in said or "too long" in said:
                raise TooLong
            raise RuntimeError(f"HTTP {code}")
        rows = sorted(data["data"], key=lambda r: r["index"])
        out = []
        for row in rows:
            vec = row["embedding"]
            size = sum(map(operator.mul, vec, vec)) ** 0.5
            if len(vec) != DIM or not size > 0:
                raise RuntimeError("bad vector")
            out.append([x / size for x in vec])
        if len(out) != len(texts):
            raise RuntimeError("missing vectors")
        return out

    def close(self):
        self._closed = True
        self._stop()

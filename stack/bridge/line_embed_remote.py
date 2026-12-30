"""找記憶用的向量：向 xl-host 開著的那一份模型要，自己不載。

- xl-host 正在重開：當場等它最多 WAIT_BACK 秒，不直接退回只比字面。真的等不到才回 None，並記一筆。

"""
from __future__ import annotations

import http.client
import json
import logging
import threading
import time
from pathlib import Path

import line_embed

LOG = logging.getLogger("line_embed_remote")
PART = 8               # 一次送幾條，每次各自算逾時（32 條在電腦忙時會超過 20 秒，整批作廢）
WAIT_BACK = 5.0        # 連不上（在重開）時當場等多久（Windows 上連沒人聽的埠，一次就要兩秒才被拒）
PAUSE, PAUSE_LONG = 5, 30  # 等過了還是沒有：隔幾秒再試；連續第二次起久一點


class RemoteEmbedder:
    def __init__(self, *, port=None, token_path=None, clock=time.time, sleep=time.sleep):
        self.model_dir = Path(line_embed.SPACE)
        self._port, self._token_path, self.clock, self.sleep = port, token_path, clock, sleep
        self.down_until, self.misses = 0.0, 0
        self.lock = threading.Lock()

    def _where(self):
        import xl_host  # noqa: PLC0415 - 只拿埠和 token 的位置；用到才載
        return self._port or xl_host.DEFAULT_PORT, self._token_path or xl_host.TOKEN_PATH

    def available(self):
        return self.clock() >= self.down_until

    def _ask(self, texts, kind):
        port, token_path = self._where()
        token = token_path.read_text(encoding="utf-8").strip()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=line_embed.TIMEOUT)
        try:
            conn.request("POST", "/embed", json.dumps({"texts": texts, "kind": kind}, ensure_ascii=False).encode("utf-8"),
                         {"Content-Type": "application/json", "Authorization": "Bearer " + token})
            response = conn.getresponse()
            data = json.loads(response.read())
        finally:
            conn.close()
        vectors = data.get("vectors") if isinstance(data, dict) else None
        if response.status == 200 and isinstance(vectors, list) and len(vectors) == len(texts):
            return vectors
        raise RuntimeError(f"HTTP {response.status}")

    def embed(self, texts, kind="passage"):
        texts, out = [str(t or "")[:line_embed.MAX_CHARS] for t in texts or []], []
        known = line_embed.prepared(texts, kind)
        if known:
            return known
        for start in range(0, len(texts), PART):
            part = self._part(texts[start:start + PART], kind)
            if part is None:
                return None
            out += part
        return out

    def _part(self, texts, kind):
        if not self.available():
            return None
        until = time.monotonic() + WAIT_BACK
        while True:
            try:
                vectors = self._ask(texts, kind)
                break
            except ConnectionRefusedError as exc:  # 還沒起來：等一下再問，它回來就拿得到
                if time.monotonic() >= until:
                    return self._missed(exc, len(texts))
                self.sleep(0.25)
            except Exception as exc:  # noqa: BLE001 - 語意檢索壞了不能拖垮回話
                return self._missed(exc, len(texts))
        self.misses = 0
        line_embed.TROUBLE.pop(line_embed.SPACE, None)  # 恢復了
        return vectors

    def _missed(self, exc, count):
        with self.lock:
            self.misses += 1
            pause = PAUSE if self.misses == 1 else PAUSE_LONG
            now = self.clock()
            self.down_until = now + pause
            line_embed.trouble(type(exc).__name__, self.down_until, now)
        LOG.warning("shared embedder unavailable (%s, %d texts); keyword recall only for %ss", type(exc).__name__, count, pause)
        return None

    def close(self):
        """模型是 xl-host 的，這邊收掉時不能關它。"""

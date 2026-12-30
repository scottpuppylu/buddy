"""本機假 OpenAI 相容伺服器，錄下每個 request 的完整 body（不是測試檔，給測試和實驗腳本 import）。

只綁 127.0.0.1，從不連外。

- POST .../chat/completions：stream=true 回 SSE（照 OpenAI chunk 格式，最後一塊帶 usage），否則回一般 JSON。
- GET  .../models：回空清單。
- 其他路徑：404，照樣記一筆。

錄下的東西（records / --log 的每一行）：路徑、完整 JSON body、有沒有送 Authorization（只記有沒有，不記值）、
其他 header 的名稱。金鑰值永遠不落地。

    server = serve()               # port=0 → 系統挑空的埠
    ...  base_url = server.url     # 例如 http://127.0.0.1:53711/v1
    server.records                 # [{"path", "body", "auth_sent", "header_names"}...]
    server.close()

也能單獨跑（給 DSH runtime 實驗用）：
    python -I -X utf8 fake_openai_capture.py --port 15961 --log <檔案.jsonl>
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SECRET_HEADERS = frozenset({"authorization", "x-api-key", "api-key", "cookie", "proxy-authorization"})
DEFAULT_REPLY = "OK fake-openai"


class CaptureServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0, reply: str = DEFAULT_REPLY, log: Path | None = None) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.reply = reply
        self.log_path = Path(log) if log else None
        self.records: list[dict] = []
        self.lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/v1"

    def record(self, entry: dict) -> None:
        with self.lock:
            self.records.append(entry)
            if self.log_path is not None:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def bodies(self, suffix: str = "/chat/completions") -> list[dict]:
        with self.lock:
            return [item["body"] for item in self.records if item["path"].split("?", 1)[0].rstrip("/").endswith(suffix)]

    def start(self) -> "CaptureServer":
        self._thread = threading.Thread(target=self.serve_forever, name="fake-openai-capture", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    server: CaptureServer
    server_version = "g5-fake-openai/0.1"

    def log_message(self, *_args) -> None:  # 安靜：records 就是紀錄
        return

    def _entry(self, body) -> dict:
        names = sorted(name.lower() for name in self.headers.keys())
        return {"at": round(time.time(), 3), "method": self.command, "path": self.path, "body": body,
                "auth_sent": any(name in SECRET_HEADERS for name in names),
                "header_names": [name for name in names if name not in SECRET_HEADERS]}

    def _json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        self.server.record(self._entry(None))
        if self.path.split("?", 1)[0].rstrip("/").endswith("/models"):
            return self._json(200, {"object": "list", "data": []})
        return self._json(404, {"error": {"message": f"no route {self.path}"}})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            self.server.record(self._entry({"_unparsed_bytes": len(raw)}))
            return self._json(400, {"error": {"message": "bad json"}})
        self.server.record(self._entry(body))
        if not self.path.split("?", 1)[0].rstrip("/").endswith("/chat/completions"):
            return self._json(404, {"error": {"message": f"no route {self.path}"}})
        model = str((body or {}).get("model") or "")
        usage = {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105}
        if not (body or {}).get("stream"):
            return self._json(200, {"id": "chatcmpl-fake", "object": "chat.completion", "created": int(time.time()),
                                    "model": model, "usage": usage,
                                    "choices": [{"index": 0, "finish_reason": "stop",
                                                 "message": {"role": "assistant", "content": self.server.reply}}]})
        base = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
        chunks = [
            {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": self.server.reply},
                                  "finish_reason": None}]},
            {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage},
            "[DONE]",
        ]
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("connection", "close")
        self.end_headers()
        for chunk in chunks:
            data = chunk if isinstance(chunk, str) else json.dumps(chunk, ensure_ascii=False)
            self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
            self.wfile.flush()
        self.close_connection = True


def serve(port: int = 0, reply: str = DEFAULT_REPLY, log: Path | None = None) -> CaptureServer:
    return CaptureServer(port, reply, log).start()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=15961)
    parser.add_argument("--log", required=True)
    args = parser.parse_args()
    server = serve(args.port, log=Path(args.log))
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

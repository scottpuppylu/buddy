"""假的 llama-server：Embedder(server=python, model="fake_llama") 就會跑成 `python -m fake_llama --host … --port …`。
只有 /health 和 /v1/embeddings、一樣要通行碼；每次起來在 FAKE_LLAMA_LOG 記一行行程號（數開了幾份用）。"""
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

import recall_fake

KEY = os.environ["LLAMA_API_KEY"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._send(200, {"status": "ok"})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + KEY):
            self._send(401, {"error": {"message": "Invalid API Key"}})
            return
        self._send(200, {"data": [{"index": i, "embedding": recall_fake.vector(t)} for i, t in enumerate(body["input"])]})


if __name__ == "__main__":
    with open(os.environ["FAKE_LLAMA_LOG"], "a", encoding="utf-8") as log:
        log.write(f"{os.getpid()}\n")
    HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Handler).serve_forever()

"""測試用的假 cloudflared：只在 127.0.0.1 開 metrics，不連外。網址每次不同；旁邊有 down 檔就回沒連上，有 broken 檔就啟動失敗。"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

folder = Path(os.environ["FAKE_CLOUDFLARED"])
if (folder / "broken").exists():
    sys.exit(1)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        ready = not (folder / f"down-{os.getpid()}").exists()
        body, status = {"/ready": ({"readyConnections": int(ready)}, 200 if ready else 503),
                        "/quicktunnel": ({"hostname": f"fake-{os.getpid()}.trycloudflare.com"}, 200)}.get(
            self.path, ({}, 404))
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args):
        pass


HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--metrics") + 1].rpartition(":")[2])), Handler).serve_forever()

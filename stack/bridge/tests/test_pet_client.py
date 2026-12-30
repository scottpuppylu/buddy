"""dsh-pet 用戶端（假的服務，只聽 127.0.0.1）、桌面輸入框送字。
dsh-pet 沒開時短逾時、回 None、不丟例外；身分不對不連；每個 API 都帶權杖。"""
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_pet as L  # noqa: E402
import line_pet_input as I  # noqa: E402

TOKEN = "fake-token-for-tests"


class FakeN1(BaseHTTPRequestHandler):
    seen = []
    identity = {"name": L.NAME, "version": L.VERSION, "pid": 4321}
    clicks = {}

    def log_message(self, *args):
        pass

    def reply(self, body, code=200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.reply(self.identity)
        self.handle_api(None)

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        self.handle_api(json.loads(self.rfile.read(length) or b"null"))

    def handle_api(self, body):
        self.seen.append((self.command, self.path, self.headers.get("X-DSH-Pet-Token"), body))
        if self.headers.get("X-DSH-Pet-Token") != TOKEN:
            return self.reply({"ok": False, "error": "token"}, 401)
        if self.path.startswith(L.PREFIX + "/menu/events"):
            return self.reply({"ok": True, "events": self.clicks})
        self.reply({"ok": True})


class ClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeN1)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="pet_home_"))
        FakeN1.seen = []
        FakeN1.identity = {"name": L.NAME, "version": L.VERSION, "pid": 4321}

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def write_runtime(self, port=None, token=TOKEN, pid=4321):
        path = L.runtime_file(self.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"port": port or self.port, "token": token, "pid": pid}), encoding="utf-8")

    def test_not_running_is_quick_and_quiet(self):
        pet = L.Pet(self.home, timeout=0.5)
        started = time.monotonic()
        self.assertFalse(pet.check(force=True))
        self.assertIsNone(pet.broadcast("hi", 1000))
        self.assertLess(time.monotonic() - started, 2)

    def test_dead_port_times_out(self):
        self.write_runtime(port=1)  # 沒人聽的埠
        pet = L.Pet(self.home, timeout=0.5)
        started = time.monotonic()
        self.assertFalse(pet.check(force=True))
        self.assertLess(time.monotonic() - started, 3)

    def test_identity_must_match(self):
        self.write_runtime()
        FakeN1.identity = {"name": "something-else", "version": L.VERSION, "pid": 4321}
        self.assertFalse(L.Pet(self.home).check(force=True))
        FakeN1.identity = {"name": L.NAME, "version": L.VERSION, "pid": 9}
        self.assertFalse(L.Pet(self.home).check(force=True))

    def test_calls_carry_token_and_shape(self):
        self.write_runtime()
        pet = L.Pet(self.home)
        self.assertTrue(pet.check(force=True))
        self.assertEqual(pet.status, {"reachable": True, "version": L.VERSION})
        self.assertEqual(pet.broadcast("嗨", 300000), {"ok": True})
        pet.menu(["跟小星說話"])
        method, path, token, body = FakeN1.seen[0]
        self.assertEqual((method, token), ("POST", TOKEN))
        self.assertEqual(path, L.PREFIX + "/broadcast?pet=main&surface=desktop&by=buddy-tools")
        self.assertEqual(body, {"text": "嗨", "duration": 300000, "anim": False})
        self.assertEqual(FakeN1.seen[1][3], {"owner": L.OWNER, "labels": ["跟小星說話"]})

    def test_menu_events_only_clicked(self):
        self.write_runtime()
        FakeN1.clicks = {"跟小星說話": "main", "我離開一下": None}
        pet = L.Pet(self.home)
        self.assertEqual(pet.menu_events(0), ["跟小星說話"])
        self.assertIn("wait=0", FakeN1.seen[-1][1])

    def test_wrong_token_is_business_error_not_crash(self):
        self.write_runtime(token="wrong")
        pet = L.Pet(self.home)
        self.assertTrue(pet.check(force=True))
        self.assertIsNone(pet.broadcast("x", 1))  # 401 → 當連不上
        self.assertFalse(pet.status["reachable"])


class InputTest(unittest.TestCase):
    def test_send_to_bridge(self):
        got = []

        class Bridge(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                got.append((self.path, self.headers.get("x-pet-token"), body))
                ok = self.headers.get("x-pet-token") == "good"
                data = json.dumps({"ok": ok}).encode()
                self.send_response(200 if ok else 403)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            self.assertTrue(I.send(url, "good", "你在嗎"))
            self.assertFalse(I.send(url, "bad", "你在嗎"))
            self.assertEqual(got[0], ("/pet/chat", "good", {"text": "你在嗎"}))
            self.assertFalse(I.send("http://127.0.0.1:1", "good", "x", timeout=0.5))
        finally:
            server.shutdown()
            server.server_close()

    def test_main_refuses_non_local_url(self):
        import os
        old = dict(os.environ)
        try:
            os.environ["BUDDY_PET_URL"] = "http://example.com"
            os.environ["BUDDY_PET_TOKEN"] = "t"
            self.assertEqual(I.main(), 1)
        finally:
            os.environ.clear()
            os.environ.update(old)


class AiSettingsTest(ClientTest):
    def test_ai_settings_root_path_and_tools_owner(self):
        self.write_runtime()
        pet = L.Pet(self.home)
        pet.ai_settings("http://127.0.0.1:18791/pet/v1", "k")
        method, path, token, body = FakeN1.seen[-1]
        self.assertEqual((method, path, token), ("POST", "/standalone-ai/settings", TOKEN))
        self.assertEqual(body["baseUrl"], "http://127.0.0.1:18791/pet/v1")
        self.assertEqual((body["protocol"], body["model"], body["apiKey"]), ("openai-compatible", L.AI_MODEL, "k"))
        self.assertFalse(body["automaticWhispers"])
        pet.menu(["碎碎念"], L.TOOLS_OWNER, "web")
        self.assertEqual(FakeN1.seen[-1][3], {"owner": L.TOOLS_OWNER, "labels": ["碎碎念"], "target": "web"})
        FakeN1.clicks = {"碎碎念": "main"}
        self.assertEqual(pet.menu_events(0, L.TOOLS_OWNER), ["碎碎念"])
        self.assertIn("owner=" + L.TOOLS_OWNER, FakeN1.seen[-1][1])


if __name__ == "__main__":
    unittest.main()

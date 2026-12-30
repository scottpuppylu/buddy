"""dsh.py 的 /config client 契約測試。

只用 httpx.MockTransport 模擬服務，不啟動真實 DSH、不連 18792、不呼叫網路。
"""

import asyncio
import json
import sys
import unittest
from pathlib import Path

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import her_name  # noqa: E402
from dsh import Dsh, DshError  # noqa: E402


class FakeService:
    """記錄每個請求並回傳預先準備的 httpx.Response。"""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    def handle(self, request):
        self.requests.append(request)
        return self.routes(request)

    def client(self, **kwargs):
        transport = httpx.MockTransport(self.handle)
        kwargs.setdefault("token", TEST_TOKEN)
        return Dsh(httpx.AsyncClient(transport=transport), "http://127.0.0.1:9", **kwargs)


TEST_TOKEN = "t" * 40


def run(coroutine):
    return asyncio.run(coroutine)


CATALOG = {
    "ok": True,
    "ready": True,
    "busy": False,
    "model": "deepseek-flash",
    "effort": "high",
    "models": [
        {"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash"},
        {"id": "deepseek-v4-pro", "name": "DeepSeek-V4-Pro"},
    ],
    "efforts": ["off", "low", "high", "max"],
}


class DshConfigClientTest(unittest.TestCase):
    def test_config_returns_dict(self):
        service = FakeService(lambda request: httpx.Response(200, json=CATALOG))
        result = run(service.client().config())
        self.assertEqual(result, CATALOG)
        self.assertEqual(len(service.requests), 1)
        self.assertEqual(service.requests[0].method, "GET")
        self.assertEqual(service.requests[0].url.path, "/config")

    def test_config_failures_return_none(self):
        responses = (
            httpx.Response(500, json={"ok": False, "error": "boom"}),
            httpx.Response(404, json={"ok": False, "error": "not found"}),
            httpx.Response(200, text="not json"),
            httpx.Response(200, json=["not", "a", "dict"]),
        )
        for response in responses:
            service = FakeService(lambda request, response=response: response)
            self.assertIsNone(run(service.client().config()))


class DshAuthAndBusyTest(unittest.TestCase):
    """修正 1／4：每個請求帶 Bearer 權杖、POST 一律 JSON；409 轉成清楚的忙碌訊息。"""

    def test_every_request_sends_token_and_posts_are_json(self):
        service = FakeService(lambda request: httpx.Response(200, json={**CATALOG, "text": "ok"}))
        client = service.client()
        run(client.health())
        run(client.config())
        run(client.reload())
        run(client.task("p", "line-1"))
        run(client.shutdown())
        self.assertEqual(len(service.requests), 5)
        for request in service.requests:
            self.assertEqual(request.headers.get("authorization"), f"Bearer {TEST_TOKEN}")
            if request.method == "POST":
                self.assertTrue(request.headers.get("content-type", "").startswith("application/json"),
                                request.url.path)

    def test_token_is_read_from_file(self):
        import tempfile

        from dsh import read_pipe_token

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pipe-token.txt"
            self.assertIsNone(read_pipe_token(path))
            path.write_text("short\n", encoding="utf-8")
            self.assertIsNone(read_pipe_token(path))
            path.write_text("f" * 43 + "\n", encoding="utf-8")
            self.assertEqual(read_pipe_token(path), "f" * 43)
            service = FakeService(lambda request: httpx.Response(200, json=CATALOG))
            run(service.client(token=None, token_file=path).config())
            self.assertEqual(service.requests[0].headers.get("authorization"), "Bearer " + "f" * 43)

    def test_missing_token_file_sends_no_header(self):
        service = FakeService(lambda request: httpx.Response(200, json=CATALOG))
        run(service.client(token=None, token_file=Path("Z:/no/such/token.txt")).health())
        self.assertNotIn("authorization", service.requests[0].headers)

    def test_task_409_raises_busy_with_chinese_message(self):
        from dsh import DshBusy

        service = FakeService(lambda request: httpx.Response(
            409, json={"ok": False, "error": "busy", "reason": "busy"}))
        with self.assertRaises(DshBusy) as caught:
            run(service.client().task("p", "line-1"))
        self.assertIn(her_name.HER + "正在做另一件電腦工作", str(caught.exception))
        self.assertIsInstance(caught.exception, DshError)

    def test_task_409_starting_says_starting(self):
        from dsh import DshBusy

        service = FakeService(lambda request: httpx.Response(
            409, json={"ok": False, "error": "busy", "reason": "starting"}))
        with self.assertRaises(DshBusy) as caught:
            run(service.client().task("p", "line-1"))
        self.assertIn("啟動", str(caught.exception))

    def test_task_401_explains_token(self):
        service = FakeService(lambda request: httpx.Response(401, json={"ok": False, "error": "unauthorized"}))
        with self.assertRaises(DshError) as caught:
            run(service.client().task("p", "line-1"))
        self.assertIn("權杖", str(caught.exception))


if __name__ == "__main__":
    unittest.main()

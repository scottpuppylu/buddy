"""HTTP 層的最小整合測試（ASGITransport，走真的 FastAPI 路由和中介層）。
- lifespan 起得來、/health 回 200、收尾會把資料庫關掉；
- LINE webhook 驗簽：簽錯 401、簽對才收件；
- 設定頁：沒金鑰、別人的金鑰、非 ASCII 金鑰一律 403；主人拿得到狀態，回應不含頻道密鑰、token、設定頁金鑰，並帶 no-store 標頭。
全部用暫存資料夾的資料庫；不連 Open WebUI、LINE、DSH（環境變數清空），也不開桌寵。"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import httpx

import app as A
import line_web_panel

SECRET = "g19-channel-secret-0123456789abcdef"
TOKEN = "g19-channel-token-0123456789abcdef"
OWNER = "U-g19-owner"


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=A.app), base_url="http://testserver")


def signed(body):
    return base64.b64encode(hmac.digest(SECRET.encode(), body, hashlib.sha256)).decode()


class AppStateMixin:
    """測試之間 app.state 和幾個全域 dict 原樣還回去。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {
            "DB_PATH": os.path.join(self.tmp.name, "bridge.sqlite3"),
            "LINE_MEDIA_DIR": os.path.join(self.tmp.name, "media"),
            "XL_DEFAULT_MODEL": "", "DSH_URL": "", "LINE_TOKEN": "", "LINE_SECRET": "",
            "LINE_OWNER": "", "IG_TOKEN": "", "IG_APP_SECRET": "", "LINE_PET": "0",
            "LINE_VOICE": "0"})
        self.env.start()
        self.saved_state = dict(A.app.state._state)
        self.saved = {name: dict(getattr(A, name)) for name in ("VOICE", "FISH", "PET")}
        # lifespan 會開排程宿主（現在沒 Open WebUI 也開），schedule_host 會打開這幾個模組開關；
        # 不還原的話後面的排程測試會真的去跑每週評測子程序，收尾收不掉、整套卡住
        import line_evals, line_ownlife, social_feed  # noqa: E401, PLC0415
        self.flags = [(m, m.ENABLED) for m in (line_evals, line_ownlife, social_feed)]

    def tearDown(self):
        for module, value in self.flags:
            module.ENABLED = value
        A.app.state._state.clear()
        A.app.state._state.update(self.saved_state)
        for name, value in self.saved.items():
            getattr(A, name).clear()
            getattr(A, name).update(value)
        self.env.stop()
        self.tmp.cleanup()


class LifespanTests(AppStateMixin, unittest.TestCase):
    def test_lifespan_starts_serves_health_and_closes_the_db(self):
        async def scenario():
            with mock.patch.object(A, "setup_logging"):  # 不在測試裡掛檔案 log handler
                async with A.app.router.lifespan_context(A.app):
                    db = A.app.state.db
                    self.assertTrue(A.app.state.workers)
                    async with client() as c:
                        health = await c.get("/health")
                        self.assertEqual(health.status_code, 200)
                        self.assertEqual(health.json()["service"], "bridge")
                        outside = await c.get("/health", headers={"cf-ray": "x"})  # 經通道進來：只給本機
                        self.assertEqual(outside.status_code, 404)
                        nowhere = await c.post("/webhooks/line", content=b"{}")  # 沒設 token：頻道沒開
                        self.assertEqual(nowhere.status_code, 404)
            return db

        db = asyncio.run(scenario())
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")
        import line_memory  # noqa: PLC0415
        self.assertIsNone(line_memory.SELF_LEDGER)  # 夜間整理的 self_snapshot 用它：不能指著關掉的庫


class ManualStateMixin(AppStateMixin):
    def setUp(self):
        super().setUp()
        self.db = A.open_db()
        A.app.state.db = self.db
        A.app.state.channels = {"line": A.Channel("line", SECRET, TOKEN, OWNER, "")}
        A.app.state.webui = None
        A.app.state.dsh = None
        A.app.state.workers = []

    def tearDown(self):
        self.db.close()
        super().tearDown()


class WebhookTests(ManualStateMixin, unittest.TestCase):
    BODY = json.dumps({"events": [{"type": "message", "source": {"userId": OWNER},
                                   "message": {"type": "text", "id": "m1", "text": "嗨"}}]}).encode()

    def test_line_messages_are_not_taken_any_more(self):
        """簽章對、金鑰還在也一樣，外面、本機都 404，什麼都不排。"""
        async def scenario(headers):
            async with client() as c:
                return await c.post("/webhooks/line", content=self.BODY,
                                    headers={"x-line-signature": signed(self.BODY), **headers})
        with mock.patch.object(A, "enqueue") as enqueue:
            for headers in ({}, {"cf-ray": "x"}):
                self.assertEqual(asyncio.run(scenario(headers)).status_code, 404)
        enqueue.assert_not_called()


class PanelTests(ManualStateMixin, unittest.TestCase):
    def get(self, path, key=None):
        async def scenario():
            async with client() as c:
                return await c.get(path, headers={"x-panel-key": key} if key is not None else {})
        return asyncio.run(scenario())

    def test_panel_api_needs_the_owner_key(self):
        stranger = line_web_panel.key_for(self.db, "U-someone-else")
        for key in (None, "", "not-a-key", stranger, "金鑰".encode()):
            with self.subTest(key=key):
                self.assertEqual(self.get("/panel/api/state", key).status_code, 403)

    def test_owner_state_hides_secrets_and_is_not_cached(self):
        key = line_web_panel.key_for(self.db, OWNER)
        response = self.get("/panel/api/state", key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        for value in (SECRET, TOKEN, key):
            self.assertNotIn(value, response.text)

    def test_panel_page_headers(self):
        response = self.get("/panel")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")


from sched_flags import setUpModule, tearDownModule  # noqa: E402,F401  # 排程模組開關跑完還原


if __name__ == "__main__":
    unittest.main()

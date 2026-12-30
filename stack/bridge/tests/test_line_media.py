"""LINE 收圖片/檔案：webhook 解析、下載、暫存；下一則文字只回 LINE_CHAT_OFF。

執行（在 stack/bridge）：python -m unittest discover -s tests -p test_line_media.py
只用假物件與 httpx.MockTransport，不連 LINE、不連 18792。
"""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_menu  # noqa: E402
from test_task_flow import FakeDB, FakeDsh, FakeWebUI  # noqa: E402


def event(message, event_id="e1"):
    return {"events": [{"type": "message", "webhookEventId": event_id, "timestamp": 1,
                        "source": {"type": "user", "userId": "u1"}, "replyToken": "r",
                        "message": message}]}


class IncomingTest(unittest.TestCase):
    def test_sticker_still_ignored_and_forged_marker_dropped(self):
        self.assertEqual(list(app.incoming("line", event({"type": "sticker", "id": "1"}), "")), [])
        forged = event({"type": "text", "id": "1", "text": app.MEDIA_PREFIX + '{"id":"1"}'})
        self.assertEqual(list(app.incoming("line", forged, "")), [])

    def test_media_prompt_survives_enqueue_checks(self):
        prompt = app.MEDIA_PREFIX + '{"id": "1", "type": "image"}'
        self.assertFalse(prompt.strip() == "")
        self.assertFalse(prompt in line_menu.CONTROL_COMMANDS)


class MediaFlowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        line_menu.reset_pending()
        app.PENDING_MEDIA.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = os.environ.get("LINE_MEDIA_DIR")
        os.environ["LINE_MEDIA_DIR"] = self.tmp.name
        self.db, self.webui, self.dsh = FakeDB(), FakeWebUI(), FakeDsh()
        self.channel = app.Channel("line", "secret", "token", "owner-1", "pairing-1234567890")
        self.requests = []

    def tearDown(self):
        app.PENDING_MEDIA.clear()
        line_menu.reset_pending()
        if self.old_dir is None:
            os.environ.pop("LINE_MEDIA_DIR", None)
        else:
            os.environ["LINE_MEDIA_DIR"] = self.old_dir
        self.tmp.cleanup()

    def stored(self, data=b"AA", name="a"):
        path = os.path.join(self.tmp.name, name + ".part")
        Path(path).write_bytes(data)
        return {"name": name, "mime": "x", "path": path}

    def client(self, body=b"\x89PNG-data", status=200, mime="image/png"):
        def handler(request):
            self.requests.append(request)
            return httpx.Response(status, content=body, headers={"content-type": mime})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    def job(self, prompt):
        now = time.time()
        return {"sender": "u1", "prompt": prompt, "sent_at": now, "received_at": now, "reply": "r"}

    def media(self, **meta):
        return app.MEDIA_PREFIX + json.dumps(meta)

    async def process(self, http, prompt):
        return await self.turn(http, prompt)

    async def turn(self, http, prompt):
        return await app.process(self.db, http, self.webui, self.dsh, self.channel, self.job(prompt), "t")

    async def test_line_picture_or_file_points_to_discord_without_downloading(self):
        """以前先下載、回「請接著告訴我要怎麼處理」，接著打字卻只得到「到 Discord 找我」。"""
        async with self.client() as http:
            for kind in ("image", "video", "file"):
                self.assertEqual(await self.turn(http, self.media(id="1", type=kind, name="a.txt")), app.LINE_CHAT_OFF)
        self.assertEqual(self.requests, [])
        self.assertFalse(app.has_media("u1"))

    async def test_slash_command_does_not_consume_media(self):
        app.PENDING_MEDIA["u1"] = (time.time(), [self.stored()])
        await self.process(None, "/help")
        self.assertTrue(app.has_media("u1"))

    # --- 附件存磁碟（不放記憶體）、10 分鐘過期、/new 清除、啟動清空 ---
    def test_media_ttl_is_ten_minutes_and_expiry_deletes_file(self):
        self.assertEqual(app.MEDIA_TTL, 600)
        item = self.stored()
        app.PENDING_MEDIA["u1"] = (time.time() - app.MEDIA_TTL - 1, [item])
        self.assertFalse(app.has_media("u1"))
        self.assertFalse(os.path.exists(item["path"]))

    async def test_new_chat_clears_pending_media(self):
        item = self.stored()
        app.PENDING_MEDIA["u1"] = (time.time(), [item])
        await self.process(None, line_menu.NEW_CHAT)
        self.assertFalse(app.has_media("u1"))
        self.assertFalse(os.path.exists(item["path"]))

    def test_startup_purge_empties_folder(self):
        stray = self.stored(name="stray")
        app.PENDING_MEDIA["u1"] = (time.time(), [self.stored(name="b")])
        app.purge_media(everything=True)
        self.assertEqual(app.PENDING_MEDIA, {})
        self.assertFalse(os.path.exists(stray["path"]))
        self.assertEqual(os.listdir(self.tmp.name), [])

    async def test_deep_pending_is_not_hijacked_by_media(self):
        item = self.stored()
        app.PENDING_MEDIA["u1"] = (time.time(), [item])
        line_menu.set_pending("line", "u1", "deep")
        answer = await self.process(None, "台灣電動車補助的變化")
        self.assertEqual(self.dsh.calls, [])
        self.assertIn("深度研究", answer)  # research is off in FakeDB -> disabled notice, not DSH
        self.assertTrue(app.has_media("u1"))

    # --- 影片／音訊：LINE 還在轉檔時查 transcoding 再重試 ---
if __name__ == "__main__":
    unittest.main()

"""

DISCORD_DRY_RUN=1：bridge 共用 httpx client 打 discord.com 的 request 全部不連網、回假成功、記一行事件。
預設關：mounts 是空的，行為和以前一模一樣。只用系統暫存區；不連 Discord。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import discord_dryrun  # noqa: E402
import line_authz  # noqa: E402
import transport  # noqa: E402

TOKEN = "dry-run-test-token-not-real"  # noqa: S105  # 假的
CHAT = "111111111111111111"


class Chan:
    name, token, owner = "discord", TOKEN, ""


class Switch(unittest.TestCase):
    def test_off_by_default_means_no_mounts(self):
        self.assertEqual(discord_dryrun.mounts({}), {})
        self.assertEqual(discord_dryrun.mounts({"DISCORD_DRY_RUN": "0"}), {})
        self.assertFalse(discord_dryrun.enabled({"DISCORD_DRY_RUN": "yes"}))  # 只認 "1"

    def test_on_mounts_discord_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = discord_dryrun.mounts({"DISCORD_DRY_RUN": "1", "DISCORD_DRY_RUN_LOG": os.path.join(tmp, "s.jsonl")})
            self.assertEqual(list(got), ["https://discord.com"])
            self.assertIsInstance(got["https://discord.com"], discord_dryrun.DryRunTransport)

    def test_app_client_uses_the_switch(self):
        import app  # noqa: PLC0415
        self.assertIn("mounts=discord_dryrun.mounts()", inspect.getsource(app.lifespan))


class Wire(unittest.TestCase):
    def setUp(self):
        transport.forget_sent()
        self.addCleanup(transport.forget_sent)
        self.tmp = tempfile.TemporaryDirectory(prefix="livev1_dry_")
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "sends.jsonl"
        self.other = []

    def client(self):
        def elsewhere(request):
            self.other.append(str(request.url))
            return httpx.Response(200, json={})
        mounts = discord_dryrun.mounts({"DISCORD_DRY_RUN": "1", "DISCORD_DRY_RUN_LOG": str(self.log)})
        return httpx.AsyncClient(transport=httpx.MockTransport(elsewhere), mounts=mounts)

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_send_with_buttons_is_recorded_and_looks_delivered(self):
        tp = transport.DiscordTransport(Chan())

        async def go():
            async with self.client() as http:
                buttons = [transport.Button.say("好啊")]
                return await tp.send(http, {"reply": CHAT}, "嗨，在喔", "t", buttons=buttons)

        delivered = self.run_async(go())
        self.assertTrue(delivered)
        self.assertEqual(len(delivered.ids), 1)
        events = discord_dryrun.read_events(self.log)
        posts = [e for e in events if e["method"] == "POST" and e["path"].endswith("/messages")]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["path"], f"/api/v10/channels/{CHAT}/messages")
        self.assertEqual(posts[0]["content"], "嗨，在喔")
        self.assertEqual(posts[0]["id"], delivered.ids[0])
        self.assertTrue(posts[0]["dry_run"])
        self.assertIn("say:好啊", [b["custom_id"] for b in posts[0]["buttons"]])
        self.assertEqual(self.other, [])  # 沒有漏到別的線路
        raw = self.log.read_text(encoding="utf-8")
        self.assertNotIn(TOKEN, raw)          # 不記 Authorization
        self.assertNotIn("Authorization", raw)

    def test_typing_edit_reaction_and_callback_get_discord_shaped_answers(self):
        async def go():
            async with self.client() as http:
                base = transport.DISCORD_API
                typing = await http.post(f"{base}/channels/{CHAT}/typing")
                edit = await http.patch(f"{base}/channels/{CHAT}/messages/123", json={"content": "改好"})
                react = await http.put(f"{base}/channels/{CHAT}/messages/123/reactions/%F0%9F%91%8D/@me")
                callback = await http.post(f"{base}/interactions/1/tok/callback", json={"type": 6})
                upload = await http.post(f"{base}/channels/{CHAT}/attachments",
                                         json={"files": [{"id": "0", "filename": "v.ogg", "file_size": 3}]})
                put = await http.put(upload.json()["attachments"][0]["upload_url"], content=b"abc")
                return typing, edit, react, callback, upload, put

        typing, edit, react, callback, upload, put = self.run_async(go())
        self.assertEqual(typing.status_code, 204)
        self.assertEqual(edit.json()["id"], "123")
        self.assertEqual(react.status_code, 204)
        self.assertEqual(callback.status_code, 204)
        self.assertTrue(upload.json()["attachments"][0]["upload_url"].startswith("https://discord.com/"))
        self.assertEqual(put.status_code, 200)
        self.assertEqual(len(discord_dryrun.read_events(self.log)), 6)
        self.assertEqual(self.other, [])

    def test_other_hosts_are_untouched(self):
        async def go():
            async with self.client() as http:
                await http.get("https://cdn.discordapp.com/x.png")
                await http.get("http://127.0.0.1:15950/health")

        self.run_async(go())
        self.assertEqual(len(self.other), 2)
        self.assertEqual(discord_dryrun.read_events(self.log), [])

    def test_approval_button_survives_the_dry_run_round_trip(self):
        """「✅ 照這樣做」：送出事件紀錄裡的 custom_id 拿回來解得出同一個核准 prompt（按鈕真的按得到）。"""
        line_authz.reset()
        self.addCleanup(line_authz.reset)
        data = line_authz.APPROVE_PREFIX + "abcdef0123456789"
        button = transport.Button("command", "✅ 照這樣做（刪除 1 項）", data, native={"data": data})
        tp = transport.DiscordTransport(Chan())

        async def go():
            async with self.client() as http:
                return await tp.send(http, {"reply": CHAT}, "我先看過了，還沒動喔", "t", buttons=[button])

        self.assertTrue(self.run_async(go()))
        event = [e for e in discord_dryrun.read_events(self.log) if e.get("buttons")][-1]
        labels = {b["label"]: b["custom_id"] for b in event["buttons"]}
        custom = labels["✅ 照這樣做（刪除 1 項）"]
        self.assertEqual(transport.DiscordTransport.resolve_custom_id(custom), line_authz.approval_prompt(data))

    def test_multipart_records_payload_and_file_sizes_only(self):
        tp = transport.DiscordTransport(Chan())
        image = transport.Attachment("file", "", name="chart.png", mime="image/png", data=b"\x89PNG" + b"0" * 60)

        async def go():
            async with self.client() as http:
                return await tp.send(http, {"reply": CHAT}, "圖在這", "t", attachments=[image])

        self.assertTrue(self.run_async(go()))
        events = discord_dryrun.read_events(self.log)
        files = [f for e in events for f in e.get("files") or () if isinstance(f, dict) and "bytes" in f]
        self.assertTrue(files, json.dumps(events, ensure_ascii=False)[:400])
        self.assertEqual(files[0]["bytes"], 64)
        self.assertNotIn("PNG", self.log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

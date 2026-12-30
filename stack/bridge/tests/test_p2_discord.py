"""DiscordTransport.send（REST、切段、components、附件、429／5xx 重試、沒 token 就 disabled）、
discord_gateway 事件轉換和白名單（不 import discord，用假的 message／interaction）、DISCORD_ENABLED=0 時對 LINE 零影響。"""
import asyncio
import datetime
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import line_authz  # noqa: E402
import line_menu  # noqa: E402
import transport  # noqa: E402

T = transport.DiscordTransport
CHANNEL_ID = "112233445566778899"
OWNER_ID = "998877665544332211"


def chan(token="tok-discord-test", owner="Uowner"):
    return app.Channel("discord", "", token, owner, "")


def job(reply=CHANNEL_ID, sender="Uowner"):
    return {"reply": reply, "sender": sender, "received_at": 0, "sent_at": 0}


class Wire:
    """假 Discord：照順序回 responses（用完就一直回 200），記下每個 request。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def handler(self, request):
        self.requests.append(request)
        if self.responses:
            item = self.responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return httpx.Response(200, json={"id": "1"})

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def quiet(tp):
    tp.slept = []

    async def sleep(seconds):
        tp.slept.append(seconds)
    tp.sleep = sleep
    return tp


def run_send(wire, body, *, token="tok-discord-test", job_row=None, **kwargs):
    transport.forget_sent()  # 上一個測試送過的按鈕不算（不然這一則送出後會多一個停用舊按鈕的 PATCH）
    tp = quiet(T(chan(token)))

    async def go():
        async with wire.client() as http:
            return await tp.send(http, job_row or job(), body, "私人助理・Discord", **kwargs)
    return asyncio.run(go()), tp


def bodies(wire):
    return [json.loads(r.content) for r in wire.requests]


def utf16(text):
    return len(text.encode("utf-16-le")) // 2


class Disabled(unittest.TestCase):
    def test_no_token_means_disabled_without_errors(self):
        wire = Wire()
        result, tp = run_send(wire, "hi", token="")
        self.assertFalse(result)
        self.assertFalse(tp.enabled)
        self.assertEqual(wire.requests, [])

        async def go():
            async with wire.client() as http:
                return await T(chan("")).typing(http, CHANNEL_ID)
        self.assertIsNone(asyncio.run(go()))
        self.assertEqual(wire.requests, [])

    def test_missing_or_bad_channel_id_is_not_sent(self):
        for row in ({}, job(reply=None), job(reply="Uabc"), job(reply="../x")):
            wire = Wire()
            result, _ = run_send(wire, "hi", job_row=row or {"sender": "U"})
            self.assertFalse(result)
            self.assertEqual(wire.requests, [])


class TextAndHeaders(unittest.TestCase):
    def test_post_shape_headers_and_no_mentions(self):
        wire = Wire()
        result, _ = run_send(wire, "嗨 @everyone")
        self.assertTrue(result)
        (request,) = wire.requests
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), f"https://discord.com/api/v10/channels/{CHANNEL_ID}/messages")
        self.assertEqual(request.headers["authorization"], "Bot tok-discord-test")
        self.assertTrue(request.headers["user-agent"].startswith("DiscordBot ("))
        sent = json.loads(request.content)
        self.assertEqual(len(sent.pop("nonce")), 24)  # 防重送
        self.assertIs(sent.pop("enforce_nonce"), True)
        self.assertEqual(sent, {"content": "嗨 @everyone", "allowed_mentions": {"parse": []}})

    def test_long_text_is_split_at_2000_and_kept_whole(self):
        text = "\n\n".join(f"第{i}段。" + "這是一段很長的中文內容，" * 30 for i in range(15))
        wire = Wire()
        run_send(wire, text, buttons=[transport.Button.say("繼續")])
        sent = bodies(wire)
        self.assertGreater(len(sent), 2)
        for payload in sent:
            self.assertLessEqual(utf16(payload["content"]), 2000)
        self.assertEqual(re.sub(r"\s+", "", "".join(p["content"] for p in sent)), re.sub(r"\s+", "", text))
        self.assertTrue(all("components" not in p for p in sent[:-1]))  # 按鈕只放最後一則
        self.assertIn("components", sent[-1])

    def test_emoji_counts_as_two_units(self):
        wire = Wire()
        run_send(wire, "😀" * 1500)
        sent = bodies(wire)
        self.assertEqual(len(sent), 2)
        self.assertTrue(all(utf16(p["content"]) <= 2000 for p in sent))

    def test_very_long_answer_is_capped_with_webui_hint(self):
        # 超過 10 則改送前 3 則＋完整內容的 answer.md（原本是 10 則＋「請到 Open WebUI 看」）
        wire = Wire()
        run_send(wire, "長" * 30000)
        self.assertEqual(len(wire.requests), transport.DISCORD_LONG_HEAD)
        sent = [json.loads(r.content) for r in wire.requests[:-1]]
        last = wire.requests[-1]
        self.assertTrue(last.headers["content-type"].startswith("multipart/form-data"))
        payload = json.loads(re.search(rb'name="payload_json"\r\n\r\n(.*?)\r\n--', last.content, re.S).group(1))
        self.assertTrue(payload["content"].endswith(transport.DISCORD_LONG_NOTE.format(name="answer.md")))
        self.assertEqual(payload["attachments"], [{"id": 0, "filename": "answer.md"}])
        for body in sent + [payload]:
            self.assertLessEqual(utf16(body["content"]), 2000)
        self.assertIn(("長" * 30000).encode("utf-8"), last.content)

    def test_line_parts_cards_and_names(self):
        tp = T(chan())
        out = tp.messages(["第一段", "第二段"], "t", names=["阿哲", ""])
        self.assertEqual(out[0][0]["content"], "**阿哲**\n第一段\n\n第二段")
        card = line_menu.postback("看結果", line_menu.RESULT_COMMAND)
        flex = {"type": "flex", "altText": "模型", "contents": {"type": "bubble", "body": {"type": "box", "contents": [
            {"type": "text", "text": "選一個模型"}, {"type": "button", "action": card}]}}}
        card_embed = tp.messages(flex, "t")[0][0]["embeds"][0]  # 卡片改成 embed
        self.assertEqual(card_embed["title"], "選一個模型")
        self.assertEqual(tp.messages({"type": "text", "text": "想一下"}, "t")[0][0]["content"], "想一下")


class Components(unittest.TestCase):
    def test_rows_order_and_kinds(self):
        tp = T(chan())
        buttons = [transport.Button.say(f"問題{i}") for i in range(12)]
        rows = tp.components(buttons, transport.Button.command("看結果", line_menu.RESULT_COMMAND),
                             transport.Button.link("⚙️ 設定", "https://example.test/panel"))
        flat = [c for row in rows for c in row["components"]]
        self.assertTrue(all(row["type"] == 1 and len(row["components"]) <= 5 for row in rows))
        self.assertEqual(len(flat), 14)
        self.assertEqual(flat[0], {"type": 2, "style": 1, "label": "看結果",
                                   "custom_id": line_menu.POSTBACK_PREFIX + line_menu.RESULT_COMMAND})
        self.assertEqual(flat[1]["custom_id"], "say:問題0")
        self.assertEqual(flat[1]["style"], 2)
        self.assertEqual(flat[-1], {"type": 2, "style": 5, "label": "⚙️ 設定", "url": "https://example.test/panel"})

    def test_at_most_five_rows_and_settings_kept_last(self):
        tp = T(chan())
        rows = tp.components([transport.Button.say(f"b{i}") for i in range(40)], None,
                             transport.Button.command("☰ 功能", line_menu.MENU_PANEL))
        flat = [c for row in rows for c in row["components"]]
        self.assertEqual((len(rows), len(flat)), (5, 25))
        self.assertEqual(flat[-1]["custom_id"], line_menu.POSTBACK_PREFIX + line_menu.MENU_PANEL)

    def test_duplicates_and_bad_links_are_dropped(self):
        tp = T(chan())
        rows = tp.components([transport.Button.say("好"), transport.Button.say("好"),
                              transport.Button.link("壞", "javascript:alert(1)"), transport.Button.say("  ")])
        flat = [c for row in rows for c in row["components"]]
        self.assertEqual([c["custom_id"] for c in flat], ["say:好"])

    def test_long_say_goes_through_hash_and_back(self):
        long_text = "請幫我把剛剛那份比較表整理成三點重點，每點不超過三十個字，最後再附上一句你自己的建議和理由。" * 3
        cid = T.custom_id(transport.Button.say(long_text))
        self.assertTrue(cid.startswith("say#"))
        self.assertLessEqual(len(cid), 100)
        self.assertEqual(T.resolve_custom_id(cid), long_text)
        self.assertEqual(T.resolve_custom_id("say#" + "0" * 32), None)  # 不認得的雜湊

    def test_custom_ids_use_the_line_postback_whitelist(self):
        self.assertEqual(T.resolve_custom_id(line_menu.POSTBACK_PREFIX + line_menu.RESULT_COMMAND),
                         line_menu.RESULT_COMMAND)
        self.assertIsNone(T.resolve_custom_id(line_menu.POSTBACK_PREFIX + "/forget everything"))
        self.assertIsNone(T.resolve_custom_id("whatever"))
        self.assertIsNone(T.resolve_custom_id("say:\x01some-ref 1"))
        self.assertIsNone(T.resolve_custom_id("x" * 101))
        approve = line_authz.button("0123abcd", [("寫", "a.txt")])
        cid = T.custom_id(transport.Button.from_line(approve))
        self.assertEqual(cid, approve["data"])
        self.assertEqual(T.resolve_custom_id(cid), line_authz.APPROVE_PREFIX + "0123abcd")
        self.assertIsNone(T.resolve_custom_id(line_menu.POSTBACK_PREFIX + line_authz.APPROVE_COMMAND + " nothex!"))


class Attachments(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p2_discord_")
        self.chart = Path(self.tmp.name) / "c.png"
        self.chart.write_bytes(b"\x89PNG-chart")
        self.voice = Path(self.tmp.name) / "v.m4a"
        self.voice.write_bytes(b"m4a-voice")

    def tearDown(self):
        self.tmp.cleanup()

    def test_chart_and_voice_upload_as_multipart(self):
        wire = Wire()
        with mock.patch("line_chart.file_for", return_value=str(self.chart)), \
                mock.patch("line_voice.file_for", return_value=str(self.voice)):
            result, _ = run_send(wire, "圖在這", buttons=[transport.Button.say("再一張")], attachments=[
                transport.Attachment("image", "https://x.trycloudflare.com/chart/abc123.png"),
                transport.Attachment("audio", "https://x.trycloudflare.com/voice/def456.m4a", 3000)])
        self.assertTrue(result)
        (request,) = wire.requests
        self.assertTrue(request.headers["content-type"].startswith("multipart/form-data"))
        raw = request.content
        self.assertIn(b"m4a-voice", raw)
        self.assertIn(b"\x89PNG-chart", raw)
        self.assertLess(raw.index(b'name="files[0]"; filename="voice-1.m4a"'),
                        raw.index(b'name="files[1]"; filename="chart-2.png"'))
        match = re.search(rb'name="payload_json"\r\n\r\n(.*?)\r\n--', raw, re.S)
        payload = json.loads(match.group(1))
        self.assertEqual(payload["attachments"], [{"id": 0, "filename": "voice-1.m4a"},
                                                  {"id": 1, "filename": "chart-2.png"}])
        self.assertEqual(payload["content"], "圖在這")
        self.assertIn("components", payload)

    def test_not_local_attachment_becomes_a_link(self):
        wire = Wire()
        with mock.patch("line_chart.file_for", return_value=None):
            run_send(wire, "看圖", attachments=[transport.Attachment("image", "https://x.test/chart/zz9.png")])
        (payload,) = bodies(wire)
        self.assertEqual(payload["content"], "看圖\nhttps://x.test/chart/zz9.png")


class Retries(unittest.TestCase):
    def test_429_waits_retry_after_from_body(self):
        wire = Wire(httpx.Response(429, json={"retry_after": 1.5, "global": False}), httpx.Response(200, json={}))
        result, tp = run_send(wire, "hi")
        self.assertTrue(result)
        self.assertEqual(len(wire.requests), 2)
        self.assertEqual(tp.slept, [1.5])

    def test_429_header_fallback(self):
        wire = Wire(httpx.Response(429, headers={"Retry-After": "2"}, text="slow down"))
        result, tp = run_send(wire, "hi")
        self.assertTrue(result)
        self.assertEqual(tp.slept, [2.0])

    def test_429_too_long_gives_up(self):
        wire = Wire(httpx.Response(429, json={"retry_after": 3600}))
        with self.assertRaises(httpx.HTTPStatusError):
            run_send(wire, "hi")
        self.assertEqual(len(wire.requests), 1)

    def test_5xx_limited_retries(self):
        wire = Wire(httpx.Response(502), httpx.Response(503), httpx.Response(200, json={}))
        result, tp = run_send(wire, "hi")
        self.assertTrue(result)
        self.assertEqual(len(wire.requests), 3)
        # 退避改 full jitter（random(0, min(8, 2**(n-1)))），不再固定 1、2 秒
        self.assertEqual(len(tp.slept), 2)
        self.assertTrue(0 <= tp.slept[0] <= 1 and 0 <= tp.slept[1] <= 2, tp.slept)
        wire = Wire(*[httpx.Response(500)] * 10)
        with self.assertRaises(httpx.HTTPStatusError):
            run_send(wire, "hi")
        self.assertEqual(len(wire.requests), 1 + T.retries)

    def test_connect_error_retried_but_read_timeout_not(self):
        wire = Wire(httpx.ConnectError("down"), httpx.Response(200, json={}))
        result, _ = run_send(wire, "hi")
        self.assertTrue(result)
        self.assertEqual(len(wire.requests), 2)
        wire = Wire(httpx.ReadTimeout("maybe sent"), httpx.Response(200, json={}))
        result, _ = run_send(wire, "hi")
        self.assertTrue(result)
        self.assertEqual(len(wire.requests), 2)
        first, second = (json.loads(r.content) for r in wire.requests)
        self.assertEqual(first["nonce"], second["nonce"])
        self.assertIs(first["enforce_nonce"], True)

    def test_4xx_raises_and_logs_only_the_status(self):
        wire = Wire(httpx.Response(403, json={"message": "Missing Access 秘密內容", "code": 50001}))
        with self.assertLogs("buddy.transport", "WARNING") as logs, \
                self.assertRaises(httpx.HTTPStatusError):
            run_send(wire, "秘密內容")
        self.assertEqual(logs.output, ["WARNING:buddy.transport:discord send rejected (403)"])

    def test_typing(self):
        wire = Wire()

        async def go():
            async with wire.client() as http:
                await quiet(T(chan())).typing(http, CHANNEL_ID)
        asyncio.run(go())
        (request,) = wire.requests
        self.assertEqual(str(request.url), f"https://discord.com/api/v10/channels/{CHANNEL_ID}/typing")


class AppSendIntoDiscord(unittest.TestCase):
    def test_app_send_builds_components_from_the_same_button_list(self):
        wire = Wire()
        async def go():
            async with wire.client() as http:
                return await app.send(http, chan(), job(), "答案", "私人助理・Discord", more=True,
                                      suggestions=["再說一次"])
        self.assertTrue(asyncio.run(go()))
        (payload,) = bodies(wire)
        flat = [c for row in payload["components"] for c in row["components"]]
        # Discord 的聊天回覆不帶 ⚙️／☰，設定都在 #設定 的釘選卡
        self.assertEqual([c["label"] for c in flat], ["看結果", "再說一次"])
        self.assertNotIn("https://panel.test/panel", json.dumps(payload))

# ---------- 收訊（discord_gateway），全部用假物件 ----------

NOW = datetime.datetime.now(datetime.timezone.utc)


def fake_message(content="你好", author=OWNER_ID, bot=False, channel=CHANNEL_ID, nsfw=None, kind=0, webhook=None,
                 message_id="5001"):
    ch = types.SimpleNamespace(id=int(channel))
    if nsfw is not None:
        ch.nsfw = nsfw
    return types.SimpleNamespace(id=int(message_id), author=types.SimpleNamespace(id=int(author), bot=bot),
                                 content=content, channel=ch, type=types.SimpleNamespace(value=kind),
                                 webhook_id=webhook, created_at=NOW, attachments=[])


class FakeResponse:
    def __init__(self, log):
        self.log, self.done = log, False

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        self.log.append(("defer", kwargs))
        self.done = True


def fake_interaction(custom_id, user=OWNER_ID, kind=3, component=2, log=None, interaction_id="7001"):
    log = [] if log is None else log
    return types.SimpleNamespace(id=int(interaction_id), type=kind, user=types.SimpleNamespace(id=int(user)),
                                 channel_id=int(CHANNEL_ID), channel=types.SimpleNamespace(id=int(CHANNEL_ID)),
                                 data={"custom_id": custom_id, "component_type": component},
                                 created_at=NOW, response=FakeResponse(log))


class Conversion(unittest.TestCase):
    def test_message_becomes_a_line_shaped_event(self):
        event = gw.message_event(fake_message())
        self.assertEqual(event[:4], ("m5001", OWNER_ID, "你好", CHANNEL_ID))
        self.assertAlmostEqual(event[4], NOW.timestamp() * 1000)
        self.assertEqual(gw.message_event(fake_message(kind=19))[2], "你好")  # 回覆也收

    def test_messages_that_are_ignored(self):
        for message in (fake_message(bot=True), fake_message(webhook=123), fake_message(kind=7),
                        fake_message(content="  "), fake_message(content="\x01some-ref 3"),
                        fake_message(nsfw=True)):
            self.assertIsNone(gw.message_event(message))
        self.assertIsNone(gw.message_event(fake_message(author="42"), bot_id=42))
        self.assertIsNotNone(gw.message_event(fake_message(nsfw=False)))

    def test_button_interaction(self):
        event = gw.interaction_event(fake_interaction("say:好啊"))
        self.assertEqual(event[:4], ("i7001", OWNER_ID, "好啊", CHANNEL_ID))
        cmd = gw.interaction_event(fake_interaction(line_menu.POSTBACK_PREFIX + line_menu.RESULT_COMMAND))
        self.assertEqual(cmd[2], line_menu.RESULT_COMMAND)
        for item in (fake_interaction(line_menu.POSTBACK_PREFIX + "/rm -rf"),  # 不在白名單
                     fake_interaction("say:hi", kind=2),                       # slash command
                     fake_interaction("say:hi", component=3)):                 # select menu
            self.assertIsNone(gw.interaction_event(item))


def principal_db():
    folder = tempfile.mkdtemp(prefix="p2_gateway_")
    db = sqlite3.connect(os.path.join(folder, "t.sqlite3"))
    db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT NOT NULL)")
    db.execute("INSERT INTO owners VALUES ('line', 'Uowner')")
    db.commit()
    transport.migrate(db, {}, now=1.0)
    transport.link(db, "Uowner", "discord", OWNER_ID, now=2.0)
    return db, folder


def drop(db, folder):
    db.close()
    for name in os.listdir(folder):
        os.remove(os.path.join(folder, name))
    os.rmdir(folder)


class Whitelist(unittest.TestCase):
    def setUp(self):
        self.db, self.folder = principal_db()
        self.calls = []
        self.channels = {"discord": chan(owner="")}
        self.gateway = gw.Gateway(self.db, self.channels, lambda db, ch, events, now: self.calls.append((ch, events)))

    def tearDown(self):
        drop(self.db, self.folder)

    def test_owner_message_is_enqueued_as_principal(self):
        asyncio.run(self.gateway.on_message(fake_message()))
        ((channel, events),) = self.calls
        self.assertEqual(channel.owner, "Uowner")
        self.assertIs(self.channels["discord"], channel)  # worker 讀同一個通道物件比對主人
        self.assertEqual(events[0][1:4], ("Uowner", "你好", CHANNEL_ID))

    def test_strangers_and_missing_table_are_ignored(self):
        asyncio.run(self.gateway.on_message(fake_message(author="123456")))
        self.assertEqual(self.calls, [])
        transport.unmigrate(self.db)
        asyncio.run(self.gateway.on_message(fake_message()))
        self.assertEqual(self.calls, [])

    def test_no_token_channel_is_ignored(self):
        self.channels["discord"] = chan(token="")
        asyncio.run(self.gateway.on_message(fake_message()))
        self.assertEqual(self.calls, [])

    def test_interaction_is_deferred_before_enqueue_only_for_the_owner(self):
        log = []
        self.gateway.enqueue = lambda db, ch, events, now: log.append(("enqueue", events[0][2]))
        asyncio.run(self.gateway.on_interaction(fake_interaction("say:好", log=log)))
        self.assertEqual(log, [("defer", {}), ("enqueue", "好")])
        log.clear()
        asyncio.run(self.gateway.on_interaction(fake_interaction("say:好", user="123456", log=log)))
        self.assertEqual(log, [("defer", {})])  # 不是主人：現在靜靜 ack（3 秒規則），不回任何字、不排隊

    def test_enqueue_failure_is_swallowed(self):
        def boom(*_):
            raise app.HTTPException(503, "Queue full")
        self.gateway.enqueue = boom
        with self.assertLogs("buddy.discord", "WARNING"):
            asyncio.run(self.gateway.on_message(fake_message()))

    def test_typing_after_enqueue(self):
        wire = Wire()

        async def go():
            async with wire.client() as http:
                self.gateway.http = http
                await self.gateway.on_message(fake_message())
                await asyncio.gather(*self.gateway.background)
        asyncio.run(go())
        self.assertEqual([str(r.url) for r in wire.requests],
                         [f"https://discord.com/api/v10/channels/{CHANNEL_ID}/typing"])


class RealEnqueue(unittest.TestCase):
    def test_job_lands_like_a_line_job(self):
        with tempfile.TemporaryDirectory(prefix="p2_enqueue_") as folder:
            saved = os.environ.get("DB_PATH")
            os.environ["DB_PATH"] = os.path.join(folder, "bridge.sqlite3")
            try:
                db = app.open_db()
                with db:
                    db.execute("INSERT INTO owners VALUES ('line', 'Uowner')")
                transport.migrate(db, {})
                transport.link(db, "Uowner", "discord", OWNER_ID)
                channels = {"discord": chan(owner="")}
                gateway = gw.Gateway(db, channels, app.enqueue)
                asyncio.run(gateway.on_message(fake_message("今天天氣如何")))
                asyncio.run(gateway.on_message(fake_message("今天天氣如何")))  # 同一則重送：event_id 去重
                asyncio.run(gateway.on_message(fake_message("陌生人", author="111", message_id="5002")))
                rows = [tuple(r) for r in db.execute("SELECT channel, event_id, sender, prompt, reply, status FROM jobs")]
                db.close()
            finally:
                if saved is None:
                    os.environ.pop("DB_PATH", None)
                else:
                    os.environ["DB_PATH"] = saved
        self.assertEqual(rows, [("discord", "m5001", "Uowner", "今天天氣如何", CHANNEL_ID, "queued")])


class FakeDiscord:
    """discord.py 的最小替身：Intents.none()、Client(intents=…)、@client.event、start／close。"""

    class Intents:
        @classmethod
        def none(cls):
            return cls()

    class Client:
        def __init__(self, intents):
            self.intents, self.events, self.closed = intents, {}, False
            self.user = types.SimpleNamespace(id=4242)
            self.started = asyncio.Event()

        def event(self, func):
            self.events[func.__name__] = func
            return func

        async def start(self, token):
            self.token = token
            self.started.set()
            await asyncio.Event().wait()

        async def close(self):
            self.closed = True


class Startup(unittest.TestCase):
    def setUp(self):
        self.db, self.folder = principal_db()
        gw.STATUS.update(state="off", error="")

    def tearDown(self):
        drop(self.db, self.folder)
        gw.STATUS.update(state="off", error="")

    def test_reasons_to_stay_off(self):
        async def go(channels, loader):
            return gw.tasks(self.db, None, channels, app.enqueue, loader=loader)
        self.assertEqual(asyncio.run(go({}, lambda: FakeDiscord)), [])
        self.assertEqual(gw.STATUS["state"], "no_token")
        self.assertEqual(asyncio.run(go({"discord": chan(token="")}, lambda: FakeDiscord)), [])
        self.assertEqual(gw.STATUS["state"], "no_token")
        self.assertEqual(asyncio.run(go({"discord": chan()}, lambda: None)), [])
        self.assertEqual(gw.STATUS["state"], "unavailable")
        transport.unmigrate(self.db)
        self.assertEqual(asyncio.run(go({"discord": chan()}, lambda: FakeDiscord)), [])
        self.assertEqual(gw.STATUS["state"], "no_owner")

    def test_real_import_is_unavailable_here(self):
        if "discord" in sys.modules or __import__("importlib").util.find_spec("discord") is not None:
            self.skipTest("這台裝了 discord.py，這題只在沒裝時才跑")
        self.assertIsNone(gw.load())

    def test_client_wiring_and_shutdown(self):
        channels = {"discord": chan(owner="")}
        seen = []

        async def go():
            started = gw.tasks(self.db, None, channels, lambda db, ch, ev, now: seen.append(ev), loader=lambda: FakeDiscord)
            self.assertEqual(len(started), 1)
            self.assertEqual(gw.STATUS["state"], "starting")
            await asyncio.sleep(0)
            client = started[0].get_coro().cr_frame.f_locals["client"]
            await client.started.wait()
            self.assertEqual(client.token, "tok-discord-test")
            intents = client.intents
            self.assertTrue(all((intents.guilds, intents.guild_messages, intents.dm_messages, intents.message_content)))
            # 多了斷線偵測（on_disconnect／on_resumed，設定頁、/health 看得到「斷線了」）
            self.assertEqual(sorted(client.events),
                             ["on_disconnect", "on_interaction", "on_message", "on_raw_reaction_add", "on_raw_reaction_remove", "on_ready", "on_resumed",
                              "on_typing"])  # 他在打字時先等
            await client.events["on_ready"]()
            self.assertEqual(gw.STATUS["state"], "connected")
            await client.events["on_message"](fake_message(author="4242"))  # 自己（bot）的訊息不收
            await client.events["on_message"](fake_message())
            started[0].cancel()
            with self.assertRaises(asyncio.CancelledError):
                await started[0]
            self.assertTrue(client.closed)
        asyncio.run(go())
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0][1], "Uowner")


class LineUntouchedWhenOff(unittest.TestCase):
    def test_default_off_keeps_channels_and_tasks_as_before(self):
        self.assertFalse(transport.DISCORD_ENABLED)
        self.assertEqual(sorted(app.channel_settings()), ["ig", "line"])
        self.assertEqual(app.discord_channel_tasks(None, None, None, {}, None, None), [])

    def test_gateway_never_imports_discord_at_module_level(self):
        source = (HERE.parent / "discord_gateway.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"^(import|from)\s+discord\b", source, re.M))
        for name in ("transport.py", "app.py"):
            text = (HERE.parent / name).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"^\s*(import|from)\s+discord\b", text, re.M), name)
            self.assertIsNone(re.search(r"^import discord_gateway", text, re.M), name)
        # 另開一個乾淨的 Python 看：同一輪別的測試可能先載入過 discord
        code = "import sys, transport, discord_gateway, app; print('discord' in sys.modules)"
        out = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=str(HERE.parent), text=True, encoding="utf-8",
                             capture_output=True, timeout=240, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(out.stdout.split()[-1:], ["False"], out.stderr[-500:])

    def test_discord_channel_ready_needs_only_the_token(self):
        self.assertTrue(chan().ready)
        self.assertFalse(chan(token="").ready)
        self.assertFalse(app.Channel("line", "", "tok", "", "").ready)  # LINE 照舊要 secret

    def test_line_ps1_carries_the_token(self):
        script = (HERE.parents[2] / "Line.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("'DiscordKey'", next(line for line in script.split("\n") if line.startswith("$actions = ")))
        self.assertIn("$env:DISCORD_TOKEN = Plain $config.DiscordToken", script)
        block = script[script.index("    'DiscordKey' {"):script.index("    'Start' {")]
        self.assertIn("-AsSecureString", block)
        self.assertIn("https://discord.com/api/v10/users/@me", block)
        self.assertIn('Authorization = "Bot $(Plain $value)"', block)
        self.assertLess(block.index("Invoke-RestMethod"), block.index("Save-Config"))
        self.assertNotIn("Write-Host $value", block)
        self.assertNotIn("Plain $config.DiscordToken", block)


if __name__ == "__main__":
    unittest.main()

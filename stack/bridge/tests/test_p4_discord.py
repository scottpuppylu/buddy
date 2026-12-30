"""Discord：收發檔案、圖片、語音。
收：gateway 把附件包成一筆 media job（最多 8 個、只收 Discord CDN、檔名去路徑、語音旗標）；
receive_discord_media 下載（假 CDN：大小、MIME、過期、不帶 token、不跟轉址）、文字說明當指示、沒說明回「已收到」、
工作模式關著純文字直接讀、語音訊息轉 m4a 再聽寫。
送：圖表／DSH 圖片沒有公開網址也上傳本機檔（LINE 照舊只送網址）、「🔊 聽語音」上傳 m4a、
長答案前 3 則＋完整 .md、深查報告附 .md、DSH 回傳資料夾（白名單、不跟連結、送完就刪）、413 改送純文字。
全部用假 ID、假的 message、httpx.MockTransport：不連 Discord、不打 Discord／LINE API。"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_media  # noqa: E402
import line_chart  # noqa: E402
import line_menu  # noqa: E402
import line_voice  # noqa: E402
import transport  # noqa: E402
from test_p2_finish import LINE_OWNER, TempDb, line_owner_row  # noqa: E402

CHAT = "111111111111111111"
AUTHOR = "998877665544332211"
TOKEN = "tok-discord-p4-SECRET-0123456789"
CDN = "https://cdn.discordapp.com/attachments/111111111111111111/222222222222222222"
TITLE = "私人助理・Discord"


def discord_chan():
    return app.Channel("discord", "", TOKEN, LINE_OWNER, "")


def attachment(name="a.txt", size=5, mime="text/plain", url=None, duration=None):
    return types.SimpleNamespace(url=url or f"{CDN}/{name}?ex=1", filename=name, size=size, content_type=mime,
                                 duration=duration)


def message(content="", attachments=(), flags=0, nsfw=None):
    channel = types.SimpleNamespace(id=int(CHAT))
    if nsfw is not None:
        channel.nsfw = nsfw
    return types.SimpleNamespace(id=5001, author=types.SimpleNamespace(id=int(AUTHOR), bot=False), content=content,
                                 channel=channel, type=types.SimpleNamespace(value=0), webhook_id=None,
                                 created_at=None, attachments=list(attachments),
                                 flags=types.SimpleNamespace(value=flags))


def media_meta(event):
    prompt = event[2]
    assert prompt.startswith(app.MEDIA_PREFIX)
    return json.loads(prompt[len(app.MEDIA_PREFIX):])


class CDNWire:
    """假 CDN：網址最後一段 → (狀態碼, bytes, content-type)；記下每個 request（看有沒有帶 token）。"""

    def __init__(self, files):
        self.files, self.requests = files, []

    def handler(self, request):
        self.requests.append(request)
        name = request.url.path.rsplit("/", 1)[-1]
        status, data, mime = self.files.get(name, (404, b"", "text/plain"))
        headers = {"content-type": mime} if mime else {}
        if status in (301, 302):
            headers["location"] = "https://evil.example/x"
        return httpx.Response(status, content=data, headers=headers)

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def parse_multipart(request):
    """multipart 請求 → (payload_json, [(檔名, content-type, bytes)])。"""
    boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
    payload, files = None, []
    for part in request.content.split(b"--" + boundary)[1:-1]:
        head, _, body = part[2:-2].partition(b"\r\n\r\n")
        head = head.decode("utf-8")
        if 'name="payload_json"' in head:
            payload = json.loads(body)
            continue
        filename = re.search(r'filename="([^"]*)"', head).group(1)
        ctype = re.search(r"Content-Type: (\S+)", head, re.I).group(1)
        files.append((filename, ctype, body))
    return payload, files


class SendWire:
    """假 Discord REST：POST 回遞增 ID；route(request) 回 Response 就用它。"""

    def __init__(self, route=None):
        self.requests, self.route, self.next = [], route, 900000000000000000

    def handler(self, request):
        self.requests.append(request)
        if self.route is not None:
            response = self.route(request)
            if response is not None:
                return response
        if request.method == "PATCH":
            return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[-1]})
        self.next += 1
        return httpx.Response(200, json={"id": str(self.next)})

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def posts(self):
        out = []
        for request in self.requests:
            if request.method != "POST":
                continue
            if request.headers.get("content-type", "").startswith("multipart/"):
                payload, files = parse_multipart(request)
            else:
                payload, files = json.loads(request.content), []
            if isinstance(payload, dict):  # 防重送 nonce 每次隨機，比對內容時拿掉（test_p2 另外驗）
                payload.pop("nonce", None)
                payload.pop("enforce_nonce", None)
            out.append((payload, files))
        return out


async def no_wait(_self, _seconds):
    return None


def run(coro_factory, wire):
    async def go():
        async with wire.client() as http:
            return await coro_factory(http)
    with mock.patch.object(transport.DiscordTransport, "sleep", no_wait):
        return asyncio.run(go())


def send_job(prompt="你好", event_id="m5001"):
    return {"event_id": event_id, "sender": LINE_OWNER, "prompt": prompt, "reply": CHAT, "received_at": 0,
            "sent_at": 0}


# ---------- gateway ----------

class Gateway(unittest.TestCase):
    def test_prefix_matches_app(self):
        self.assertEqual(discord_media.MEDIA_PREFIX, app.MEDIA_PREFIX)
        self.assertEqual(discord_media.MAX_ITEMS, app.MEDIA_MAX_FILES)
        self.assertEqual(discord_media.MAX_BYTES, app.MEDIA_MAX_BYTES)

    def test_attachments_and_caption_become_one_media_job(self):
        event = gw.message_event(message("幫我整理", [attachment("a.txt"), attachment("b.png", 9, "image/png")]))
        self.assertEqual(event[:2], ("m5001", AUTHOR))
        self.assertEqual(event[3], CHAT)
        meta = media_meta(event)
        self.assertEqual(meta["src"], "discord")
        self.assertEqual(meta["caption"], "幫我整理")
        self.assertEqual(meta["type"], "file")
        self.assertEqual([item["name"] for item in meta["items"]], ["a.txt", "b.png"])
        self.assertEqual(meta["items"][1]["mime"], "image/png")
        self.assertEqual(meta["items"][1]["size"], 9)
        self.assertEqual((meta["dropped"], meta["skipped"]), (0, 0))

    def test_more_than_eight_keeps_the_first_eight(self):
        meta = media_meta(gw.message_event(message("", [attachment(f"f{i}.txt") for i in range(11)])))
        self.assertEqual([item["name"] for item in meta["items"]], [f"f{i}.txt" for i in range(8)])
        self.assertEqual(meta["dropped"], 3)

    def test_non_cdn_attachments_are_skipped(self):
        bad = [attachment("x.txt", url="https://evil.example/x.txt"),
               attachment("y.txt", url="http://cdn.discordapp.com/y.txt"),
               attachment("z.txt", url="https://cdn.discordapp.com.evil.example/z.txt"),
               attachment("u.txt", url="https://user@cdn.discordapp.com/u.txt"),
               attachment("p.txt", url="https://cdn.discordapp.com:8443/p.txt")]
        meta = media_meta(gw.message_event(message("看", bad + [attachment("ok.txt")])))
        self.assertEqual([item["name"] for item in meta["items"]], ["ok.txt"])
        self.assertEqual(meta["skipped"], 5)
        self.assertIsNone(gw.message_event(message("", bad)))  # 一個都收不了、也沒文字：不排隊
        self.assertEqual(gw.message_event(message("只剩文字", bad))[2], "只剩文字")
        self.assertTrue(discord_media.cdn_url(f"https://media.discordapp.net/attachments/1/2/a.png"))

    def test_file_names_lose_path_characters(self):
        items, _, _ = discord_media.attachment_items(message("", [
            attachment("../../evil.exe"), attachment("..\\..\\win.bat"), attachment("CON.txt"),
            attachment('a<b>:"|?*.md'), attachment(""), attachment("x" * 300 + ".txt")]))
        names = [item["name"] for item in items]
        self.assertEqual(names[:4], ["evil.exe", "win.bat", "_CON.txt", "a_b______.md"])
        self.assertEqual(names[4], "discord-5")
        self.assertTrue(names[5].endswith(".txt") and len(names[5]) <= discord_media.NAME_MAX)
        for name in names:
            self.assertNotIn("/", name)
            self.assertNotIn("\\", name)

    def test_voice_message_flag_marks_audio(self):
        voice = attachment("voice-message.ogg", 3000, "audio/ogg", duration=2.5)
        self.assertEqual(media_meta(gw.message_event(message("", [voice], flags=8192)))["type"], "audio")
        plain_audio = attachment("song.mp3", 3000, "audio/mpeg", duration=3.0)
        self.assertEqual(media_meta(gw.message_event(message("", [plain_audio])))["type"], "audio")
        no_length = attachment("clip.mp3", 3000, "audio/mpeg")
        self.assertEqual(media_meta(gw.message_event(message("", [no_length])))["type"], "file")
        two = [plain_audio, attachment("a.txt")]
        self.assertEqual(media_meta(gw.message_event(message("", two, flags=8192)))["type"], "file")

    def test_age_restricted_and_internal_prefix_are_dropped(self):
        self.assertIsNone(gw.message_event(message("看", [attachment()], nsfw=True)))
        self.assertIsNone(gw.message_event(message("\x01media {}", [attachment()])))
        self.assertIsNotNone(gw.message_event(message("看", [attachment()], nsfw=False)))


# ---------- 下載 ----------

class Download(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p4_dl_")
        self.path = os.path.join(self.tmp.name, "x.part")

    def tearDown(self):
        self.tmp.cleanup()

    def get(self, wire, name, max_bytes=discord_media.MAX_BYTES):
        async def go():
            async with wire.client() as http:
                return await discord_media.download(http, f"{CDN}/{name}", self.path, max_bytes)
        return asyncio.run(go())

    def test_ok_returns_mime_size_and_sends_no_token(self):
        wire = CDNWire({"a.txt": (200, b"hello", "text/plain; charset=utf-8")})
        self.assertEqual(self.get(wire, "a.txt"), ("text/plain", 5))
        self.assertEqual(Path(self.path).read_bytes(), b"hello")
        (request,) = wire.requests
        self.assertNotIn("authorization", request.headers)
        self.assertNotIn("cookie", request.headers)

    def test_expired_and_errors(self):
        for status in (403, 404, 410):
            with self.assertRaises(discord_media.Expired):
                self.get(CDNWire({"a.txt": (status, b"", "text/plain")}), "a.txt")
        with self.assertRaises(httpx.HTTPStatusError):  # 不跟轉址
            self.get(CDNWire({"a.txt": (302, b"", "")}), "a.txt")
        with self.assertRaises(httpx.HTTPStatusError):
            self.get(CDNWire({"a.txt": (500, b"", "")}), "a.txt")

    def test_too_big_by_header_and_by_stream(self):
        with self.assertRaises(discord_media.TooBig):
            self.get(CDNWire({"a.bin": (200, b"x" * 50, "application/octet-stream")}), "a.bin", max_bytes=10)

        async def chunks():
            for _ in range(5):
                yield b"y" * 8

        def handler(request):
            return httpx.Response(200, content=chunks(), headers={"content-type": "application/octet-stream"})

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                return await discord_media.download(http, f"{CDN}/s.bin", self.path, 20)
        with self.assertRaises(discord_media.TooBig):
            asyncio.run(go())

    def test_non_cdn_is_rejected_before_any_request(self):
        wire = CDNWire({})

        async def go():
            async with wire.client() as http:
                return await discord_media.download(http, "https://evil.example/a.txt", self.path)
        with self.assertRaises(ValueError):
            asyncio.run(go())
        self.assertEqual(wire.requests, [])


# ---------- 收進暫存、文字說明、已收到、語音 ----------

class Receive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p4_media_")
        env = mock.patch.dict(os.environ, {"LINE_MEDIA_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        app.clear_media(LINE_OWNER)

    def tearDown(self):
        app.clear_media(LINE_OWNER)
        self.tmp.cleanup()

    def prompt(self, items, caption="", kind="file", dropped=0, skipped=0):
        meta = {"src": "discord", "items": items, "caption": caption, "dropped": dropped, "skipped": skipped,
                "type": kind}
        return app.MEDIA_PREFIX + json.dumps(meta, ensure_ascii=False)

    def item(self, name, size=5, mime="text/plain", url=None):
        return {"url": url or f"{CDN}/{name}", "name": name, "size": size, "mime": mime, "duration": None}

    def receive(self, wire, prompt, webui=None):
        async def go():
            async with wire.client() as http:
                return await app.receive_discord_media(http, discord_chan(), {"sender": LINE_OWNER}, prompt,
                                                       webui=webui)
        return asyncio.run(go())

    def test_no_caption_says_received_like_line(self):
        wire = CDNWire({"a.txt": (200, b"hello", "text/plain"), "b.png": (200, b"\x89PNG", "image/png")})
        text = self.receive(wire, self.prompt([self.item("a.txt"), self.item("b.png", 4, "image/png")]))
        self.assertEqual(text, "已收到 2 個附件：a.txt、b.png\n請接著告訴我要怎麼處理（例如「這張圖是什麼」「幫我整理這份檔案」）。")
        held = app.PENDING_MEDIA[LINE_OWNER][1]
        self.assertEqual([(f["name"], f["mime"]) for f in held], [("a.txt", "text/plain"), ("b.png", "image/png")])
        self.assertEqual(Path(held[0]["path"]).read_bytes(), b"hello")
        self.assertTrue(all(Path(f["path"]).parent == Path(self.tmp.name) for f in held))
        self.assertTrue(all("authorization" not in r.headers for r in wire.requests))

    def test_caption_is_the_instruction(self):
        wire = CDNWire({"a.txt": (200, b"hello", "")})
        got = self.receive(wire, self.prompt([self.item("a.txt", mime="text/plain")], caption="幫我翻成英文"))
        self.assertIsInstance(got, app.MediaCaption)
        self.assertEqual((str(got), got.raw), ("幫我翻成英文", "幫我翻成英文"))
        self.assertEqual(app.PENDING_MEDIA[LINE_OWNER][1][0]["mime"], "text/plain")  # 沒有 header 就用宣告的

    def test_too_big_declared_matches_line_text(self):
        wire = CDNWire({})
        text = self.receive(wire, self.prompt([self.item("big.zip", 30 * 1024 * 1024, "application/zip")]))
        self.assertEqual(text, "這個檔案有 30 MB，超過上限 20 MB，請壓縮或分開傳。")
        self.assertEqual(wire.requests, [])
        self.assertNotIn(LINE_OWNER, app.PENDING_MEDIA)

    def test_expired_and_partial_failures(self):
        text = self.receive(CDNWire({}), self.prompt([self.item("gone.txt")]))
        self.assertEqual(text, app.DISCORD_DOWNLOAD_FAILED)
        self.assertEqual(os.listdir(self.tmp.name), [])  # 下載失敗不留半個檔
        wire = CDNWire({"ok.txt": (200, b"hi", "text/plain"), "empty.txt": (200, b"", "text/plain")})
        text = self.receive(wire, self.prompt(
            [self.item("ok.txt"), self.item("gone.txt"), self.item("empty.txt"),
             self.item("far.txt", url="https://evil.example/far.txt")], dropped=2, skipped=1))
        self.assertTrue(text.startswith("已收到 1 個附件：ok.txt\n"))
        for needle in ("「gone.txt」下載失敗", "「empty.txt」是空的", "「far.txt」不是 Discord 上傳的檔案",
                       "後面 2 個沒收", "有 1 個附件不是 Discord 上傳的檔案"):
            self.assertIn(needle, text)
        self.assertFalse(any(r.url.host == "evil.example" for r in wire.requests))
        self.assertEqual(len(os.listdir(self.tmp.name)), 1)

    def test_shares_the_eight_file_room_with_held_files(self):
        files = {f"f{i}.txt": (200, b"x", "text/plain") for i in range(10)}
        self.receive(CDNWire(files), self.prompt([self.item(f"f{i}.txt") for i in range(6)]))
        text = self.receive(CDNWire(files), self.prompt([self.item(f"f{i}.txt") for i in range(6, 10)]))
        self.assertTrue(text.startswith("已收到 8 個附件："))
        self.assertIn("後面 2 個沒收", text)
        self.assertEqual(self.receive(CDNWire(files), self.prompt([self.item("f0.txt")])),
                         "一次最多收 8 個附件，請先告訴我要怎麼處理這些。")

    def test_voice_message_is_converted_and_transcribed(self):
        seen = {}

        def convert(source, target):
            seen["source"] = Path(source).read_bytes()
            Path(target).write_bytes(b"m4a")
            return True

        async def transcribe(webui, path, mime):
            seen["m4a"] = (Path(path).read_bytes(), mime, path.endswith(".m4a"))
            return "明天八點開會"

        wire = CDNWire({"voice-message.ogg": (200, b"OggS-opus", "audio/ogg")})
        prompt = self.prompt([self.item("voice-message.ogg", 9, "audio/ogg")], kind="audio")
        with mock.patch.object(line_voice, "file_to_m4a", convert), mock.patch.object(app, "transcribe", transcribe):
            got = self.receive(wire, prompt, webui=object())
        self.assertIsInstance(got, app.VoiceText)
        self.assertEqual(str(got), "明天八點開會")
        self.assertEqual(seen, {"source": b"OggS-opus", "m4a": (b"m4a", "audio/mp4", True)})
        self.assertEqual(os.listdir(self.tmp.name), [])  # ogg、m4a 都刪掉
        self.assertNotIn(LINE_OWNER, app.PENDING_MEDIA)
        with mock.patch.object(line_voice, "file_to_m4a", lambda s, t: False):
            self.assertIn("沒聽清楚", self.receive(wire, prompt, webui=object()))

    def test_process_turn_routes_caption_like_typed_text(self):
        """附件的說明在 Discord 交大腦（XL_HANDOFF），不在舊 worker 交 DSH；附件照樣先收好。
        （正常情況 route 已經把附件直接交大腦，這裡是舊 worker 意外拿到的保險。）"""
        wire = CDNWire({"a.csv": (200, b"a,b", "text/csv")})
        with TempDb() as db:
            line_owner_row(db)

            async def go():
                async with wire.client() as http:
                    job = {"event_id": "m1", "sender": LINE_OWNER, "reply": CHAT, "received_at": 0, "sent_at": 0,
                           "prompt": self.prompt([self.item("a.csv", 3, "text/csv")], caption="畫成圖")}
                    return await app.process_turn(db, http, None, None, discord_chan(), job, TITLE)
            self.assertIs(asyncio.run(go()), app.XL_HANDOFF)
            self.assertEqual([f["name"] for f in app.PENDING_MEDIA[LINE_OWNER][1]], ["a.csv"])
            app.clear_media(LINE_OWNER)

    @unittest.skipUnless(line_voice.ffmpeg(), "no ffmpeg")
    def test_real_ffmpeg_converts_ogg_to_m4a(self):
        source = os.path.join(self.tmp.name, "in.ogg")
        target = os.path.join(self.tmp.name, "out.m4a")
        subprocess.run([line_voice.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=0.4", "-c:a", "libopus", source],
                       capture_output=True, check=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertTrue(line_voice.file_to_m4a(source, target))
        self.assertGreater(os.path.getsize(target), 100)
        self.assertFalse(line_voice.file_to_m4a(os.path.join(self.tmp.name, "missing.ogg"), target + "2"))
        self.assertFalse(os.path.exists(target + "2"))


# ---------- 圖表、語音、長答案、413 ----------

class SendFiles(unittest.TestCase):
    def setUp(self):
        transport.forget_sent()
        self.tmp = tempfile.TemporaryDirectory(prefix="p4_send_")
        self.chart = Path(self.tmp.name) / "c.png"
        self.chart.write_bytes(b"\x89PNG-local")
        self.voice = Path(self.tmp.name) / "v.m4a"
        self.voice.write_bytes(b"m4a-local")
        for target, value in ((line_chart, str(self.chart)), (line_voice, str(self.voice))):
            patcher = mock.patch.object(target, "file_for", lambda *_a, _v=value: _v)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        transport.forget_sent()
        self.tmp.cleanup()

    def test_chart_without_public_url_uploads_on_discord(self):
        answer = '圖來了\n```chart\n{"type":"bar","x":["a"],"series":[{"values":[1]}]}\n```\n[[圖片:pic.png]]'
        with mock.patch.object(line_chart, "render", return_value="c" * 24), \
                mock.patch.object(line_chart, "adopt", return_value="d" * 24), \
                mock.patch.object(line_chart, "purge", return_value=None):
            body, refs = line_chart.take(answer)
            self.assertEqual(refs, ["/chart/" + "c" * 24 + ".png", "/chart/" + "d" * 24 + ".png"])
            self.assertEqual(body.strip(), "圖來了")
            wire = SendWire()
            with TempDb() as db:
                line_owner_row(db)
                run(lambda http: app.discord_chat(db, http, discord_chan(), send_job(), answer, TITLE, "done",
                                                  False), wire)
        ((payload, files),) = wire.posts()
        self.assertEqual(payload["content"], "圖來了")
        self.assertEqual([(n, t) for n, t, _ in files], [("chart-1.png", "image/png"), ("chart-2.png", "image/png")])
        self.assertEqual(files[0][2], b"\x89PNG-local")

    def test_voice_button_uploads_m4a(self):
        answer = app.Suggested("🔊")
        answer.voice = ("/voice/" + "v" * 24 + ".m4a", 900)
        wire = SendWire()
        with TempDb() as db:
            line_owner_row(db)
            job = send_job(prompt=line_menu.VOICE_COMMAND + " n-abcd1234", event_id="i7001")
            run(lambda http: app.deliver_discord(db, http, discord_chan(), job, answer, TITLE, False, "done"), wire)
        ((payload, files),) = wire.posts()
        self.assertTrue(payload["content"].startswith("🔊"))
        self.assertEqual(files, [("voice-1.m4a", "audio/mp4", b"m4a-local")])

    def test_voice_is_offered_on_discord_without_public_url(self):
        class Engine:
            async def speak(self, text):
                return ("/voice/" + "v" * 24 + ".m4a", 900)

        class Line:
            name = "line"

        with TempDb() as db, mock.patch.dict(app.VOICE, {"engine": Engine()}):
            line_owner_row(db)
            line_voice.command(db, "line", LINE_OWNER, "/語音 開")
            job = {"sender": LINE_OWNER, "prompt": "今天天氣如何"}
            self.assertTrue(app.voice_wanted(db, discord_chan(), job))  # 設定共用 LINE 那份（home_key）

            async def offer():
                answer = app.offer_voice(LINE_OWNER, app.Suggested("今天晴天喔"), "今天晴天喔")
                await asyncio.sleep(0)
                return getattr(answer, "actions", ())
            try:
                actions = asyncio.run(offer())
                self.assertEqual(actions[0]["label"], app.VOICE_LABEL)
            finally:
                app.VOICE_PENDING.clear()
            ig = types.SimpleNamespace(name="instagram")
            self.assertFalse(app.voice_wanted(db, ig, job))
            self.assertTrue(app.voice_wanted(db, Line(), job))

    def test_long_answer_posts_three_parts_and_full_markdown(self):
        text = "\n\n".join(f"第{i}段。" + "很長的內容，" * 300 for i in range(20))
        wire = SendWire()
        run(lambda http: app.send(http, discord_chan(), send_job(), text, TITLE), wire)
        posts = wire.posts()
        self.assertEqual(len(posts), transport.DISCORD_LONG_HEAD)
        self.assertEqual([files for _, files in posts[:-1]], [[], []])
        payload, files = posts[-1]
        self.assertTrue(payload["content"].endswith(transport.DISCORD_LONG_NOTE.format(name="answer.md")))
        self.assertNotIn("Open WebUI", payload["content"])
        self.assertTrue(all(len(p["content"].encode("utf-16-le")) // 2 <= 2000 for p, _ in posts))
        self.assertEqual(payload["attachments"], [{"id": 0, "filename": "answer.md"}])
        ((name, mime, data),) = files
        self.assertEqual((name, mime), ("answer.md", "text/markdown"))
        self.assertEqual(data.decode("utf-8"), text + "\n")

    def test_short_answer_has_no_markdown_but_deep_report_does(self):
        wire = SendWire()
        run(lambda http: app.send(http, discord_chan(), send_job(), "短短的", TITLE), wire)
        self.assertEqual(wire.posts(), [({"content": "短短的", "allowed_mentions": {"parse": []}}, [])])
        wire = SendWire()
        report = transport.DeepAnswer("# 報告\n結論：可以。\n\n[1] https://example.org")
        run(lambda http: app.send(http, discord_chan(), send_job(), report, TITLE), wire)
        ((payload, files),) = wire.posts()
        self.assertTrue(payload["content"].startswith("# 報告"))
        self.assertEqual([(n, t) for n, t, _ in files], [("deep-research.md", "text/markdown")])
        self.assertEqual(files[0][2].decode("utf-8"), str(report) + "\n")

    def test_markdown_is_redacted_like_the_text(self):
        secret = "sk-" + "A" * 30
        wire = SendWire()
        run(lambda http: app.send(http, discord_chan(), send_job(), transport.DeepAnswer(f"金鑰 {secret}"), TITLE),
            wire)
        ((payload, files),) = wire.posts()
        self.assertNotIn(secret, payload["content"])
        self.assertNotIn(secret.encode(), files[0][2])

    def test_413_falls_back_to_text(self):
        def route(request):
            if request.headers.get("content-type", "").startswith("multipart/"):
                return httpx.Response(413, json={"message": "Request entity too large"})
            return None

        wire = SendWire(route)
        sent = run(lambda http: app.send(http, discord_chan(), send_job(), "圖在這", TITLE,
                                         images=["/chart/" + "c" * 24 + ".png"]), wire)
        self.assertTrue(sent)
        (_, (payload, files)) = wire.posts()
        self.assertEqual(files, [])
        self.assertEqual(payload["content"], "圖在這\n\n" + transport.DISCORD_TOO_LARGE)
        self.assertNotIn("attachments", payload)

    def test_413_trims_text_to_fit(self):
        tp = transport.DiscordTransport(discord_chan())
        plain = tp.without_files({"content": "字" * 2000, "attachments": [{"id": 0}], "components": []})
        self.assertLessEqual(len(plain["content"].encode("utf-16-le")) // 2, 2000)
        self.assertTrue(plain["content"].endswith(transport.DISCORD_TOO_LARGE))
        self.assertEqual(plain["components"], [])
        self.assertEqual(tp.without_files({"attachments": []})["content"], transport.DISCORD_TOO_LARGE)


# ---------- DSH 回傳資料夾 ----------

class Outbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p4_outbox_")
        env = mock.patch.dict(os.environ, {"DSH_OUTBOX_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_collect_takes_only_whitelisted_direct_files_and_removes_folder(self):
        folder = discord_media.new_outbox()
        self.assertEqual(folder.parent, Path(self.tmp.name))
        (folder / "report.md").write_text("ok sk-" + "B" * 30, encoding="utf-8")
        (folder / "data.csv").write_bytes(b"a,b\n")
        (folder / "tool.exe").write_bytes(b"MZ")
        (folder / "empty.txt").write_bytes(b"")
        (folder / "huge.pdf").write_bytes(b"x" * 64)
        (folder / "sub").mkdir()
        (folder / "sub" / "deep.md").write_text("no", encoding="utf-8")
        outside = Path(self.tmp.name) / "secret.txt"
        outside.write_text("secret", encoding="utf-8")
        try:
            os.symlink(outside, folder / "link.txt")
        except OSError:
            pass  # Windows 沒開發者模式不能建連結：其他規則照測
        got = discord_media.collect_outbox(folder, redact=lambda t: t.replace("sk-" + "B" * 30, "〔已遮蔽〕"),
                                           max_bytes=48)
        self.assertEqual([(f["name"], f["mime"]) for f in got], [("data.csv", "text/csv"),
                                                                 ("report.md", "text/markdown")])
        self.assertEqual(got[1]["data"].decode("utf-8"), "ok 〔已遮蔽〕")
        self.assertFalse(folder.exists())
        self.assertTrue(outside.exists())

    def test_folder_is_where_her_sandbox_lets_her_write(self):
        """回傳資料夾要在她的工作資料夾裡；設定頁換了資料夾，下一輪就跟著換。"""
        import ob_options
        mine, chosen = Path(self.tmp.name).resolve() / "mine", Path(self.tmp.name).resolve() / "chosen"
        with mock.patch.dict(os.environ, {"DSH_LINE_XL_WORKSPACE": str(mine)}):
            del os.environ["DSH_OUTBOX_DIR"]
            with mock.patch.object(ob_options, "workdir_resolve", return_value=(None, "")):
                self.assertEqual(discord_media.new_outbox().parent.parent, mine)
            with mock.patch.object(ob_options, "workdir_resolve", return_value=(chosen, "")):
                self.assertEqual(discord_media.new_outbox().parent.parent, chosen)

    def test_limit_and_purge(self):
        folder = discord_media.new_outbox()
        for i in range(10):
            (folder / f"f{i}.txt").write_text(str(i), encoding="utf-8")
        self.assertEqual(len(discord_media.collect_outbox(folder)), discord_media.OUTBOX_MAX)
        old = discord_media.new_outbox()
        keep = Path(self.tmp.name) / "not-ours"
        keep.mkdir()
        os.utime(old, (1, 1))
        os.utime(keep, (1, 1))
        self.assertEqual(discord_media.purge_outbox(), 1)
        self.assertFalse(old.exists())
        self.assertTrue(keep.exists())

    def test_send_attaches_file_kind_with_safe_unique_names(self):
        wire = SendWire()
        files = [transport.Attachment("file", "", name="a/b.md", mime="text/markdown", data=b"1"),
                 transport.Attachment("file", "", name="b.md", mime="text/markdown", data=b"2"),
                 transport.Attachment("file", "", name="answer.md", mime="text/markdown", data=b"3"),
                 transport.Attachment("file", "", name="nothing.md", data=b"")]
        run(lambda http: app.send(http, discord_chan(), send_job(), transport.DeepAnswer("報告"), TITLE,
                                  files=files), wire)
        ((payload, sent),) = wire.posts()
        self.assertEqual([n for n, _, _ in sent], ["a_b.md", "b.md", "answer.md", "deep-research.md"])
        wire = SendWire()
        dup = [transport.Attachment("file", "", name="x.md", data=b"1"),
               transport.Attachment("file", "", name="X.md", data=b"2")]
        run(lambda http: app.send(http, discord_chan(), send_job(), "看", TITLE, files=dup), wire)
        ((_, sent),) = wire.posts()
        self.assertEqual([n for n, _, _ in sent], ["x.md", "X-2.md"])


if __name__ == "__main__":
    unittest.main()

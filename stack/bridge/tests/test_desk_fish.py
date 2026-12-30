"""Fish Audio 用戶端（TTS／ASR／餘額）、用量和花費、聽寫整理、LINE 語音改走 Fish。
全部用假的 HTTP，不連 Fish、不碰金鑰。"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_fish  # noqa: E402
import line_voice  # noqa: E402


def setUpModule():
    """沒有預設聲音（沒填就不念）；這裡測的是怎麼送、怎麼重試，先給一個假的。"""
    voice = mock.patch.object(line_fish, "VOICE_ID", "voice-for-test")
    voice.start()
    unittest.addModuleCleanup(voice.stop)


def stream_wav(pcm, rate=24000):
    """Fish 串流格式：RIFF 和 data 長度都是假的 0x7FFFFFFF。"""
    fake = (0x7FFFFFFF).to_bytes(4, "little")
    fmt = (1).to_bytes(2, "little") + (1).to_bytes(2, "little") + rate.to_bytes(4, "little") + \
        (rate * 2).to_bytes(4, "little") + (2).to_bytes(2, "little") + (16).to_bytes(2, "little")
    return b"RIFF" + fake + b"WAVE" + b"fmt " + (16).to_bytes(4, "little") + fmt + b"data" + fake + pcm


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self.responses.pop(0)

    async def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self.responses.pop(0)


def fish(responses, db=None, key="k-test"):
    http = FakeHttp(responses)
    return line_fish.Fish(http, db, key_source=lambda: key), http


class CleanTests(unittest.TestCase):
    def test_strips_speaker_tags_and_keeps_emotions_apart(self):
        text, tags = line_fish.clean_transcript("<|speaker:0|>[愉悦]你好，我是小星。<|speaker:1|>（笑）")
        self.assertNotIn("<|", text)
        self.assertNotIn("愉", text)
        self.assertTrue(text.startswith("你好"))
        self.assertEqual(len(tags), 2)

    @unittest.skipUnless(os.name == "nt", "LCMapStringEx 只有 Windows")
    def test_traditional(self):
        self.assertEqual(line_fish.to_traditional("这个软件怎么样"), "這個軟件怎麼樣")

    def test_phrase_fixes_after_char_mapping(self):
        """一簡多繁（聽寫常回來的 游戲／之后／這周）轉對，皇后、公里、周杰倫這類不動。"""
        cases = {"結果三點還在打游戲": "結果三點還在打遊戲", "重新開機之后再說": "重新開機之後再說",
                 "這周的待辦": "這週的待辦", "下周三上線": "下週三上線", "周末去哪": "週末去哪",
                 "頭發好亂": "頭髮好亂", "吃泡面": "吃泡麵", "這里好干凈": "這裡好乾淨", "輕松一點": "輕鬆一點",
                 "沒關系": "沒關係", "一只貓": "一隻貓", "臺北": "台北",
                 "皇后": "皇后", "天后": "天后", "走了三公里": "走了三公里", "這只是測試": "這只是測試",
                 "周杰倫": "周杰倫", "萬里長城": "萬里長城", "游泳": "游泳"}
        for wrong, right in cases.items():
            with self.subTest(wrong):
                self.assertEqual(line_fish.fix_phrases(wrong), right)

    def test_numbers_in_brackets_are_not_emotions(self):
        text, tags = line_fish.clean_transcript("第[1]點")
        self.assertEqual(tags, [])
        self.assertIn("1", text)


class AudioTests(unittest.TestCase):
    def test_fix_wav_rebuilds_header(self):
        pcm = b"\x01\x00" * 24000  # 1 秒
        wav, ms = line_fish.fix_wav(stream_wav(pcm))
        self.assertEqual(ms, 1000)
        self.assertAlmostEqual(line_fish.wav_seconds(wav), 1.0, places=2)
        self.assertEqual(line_fish.fix_wav(b"nope"), (b"", 0))

    def test_multipart_round_trip(self):
        body, ctype = line_fish.multipart((("language", "zh"),), (("audio", "a.wav", "audio/wav", b"\x00\x01RIFF"),))
        parts = line_fish.parse_multipart(body, ctype)
        self.assertEqual(parts["audio"], ("a.wav", "audio/wav", b"\x00\x01RIFF"))
        self.assertEqual(parts["language"][2], b"zh")
        self.assertEqual(line_fish.parse_multipart(body, "application/json"), {})


class UsageTests(unittest.TestCase):
    def test_cost_and_promo(self):
        self.assertAlmostEqual(line_fish.cost("tts", "drama-3", 1_000_000, "2026-11-21"), 10.0)
        self.assertAlmostEqual(line_fish.cost("tts", "drama-3", 1_000_000, "2026-12-01"), 50.0)
        self.assertAlmostEqual(line_fish.cost("tts", "s2.1-pro-free", 1_000_000, "2026-11-21"), 0.0)
        self.assertAlmostEqual(line_fish.cost("asr", "transcribe-1-pro", 3600, "2026-11-21"), 0.36)

    def test_record_summary_and_text(self):
        db = sqlite3.connect(":memory:")
        line_fish.init(db)
        now = 1795000000  # 2026-11 某天
        line_fish.record(db, "tts", "s2.1-pro", 300, "line", now)
        line_fish.record(db, "tts", "s2.1-pro", 300, "pet", now)
        line_fish.record(db, "asr", "transcribe-1-pro", 90, "pet", now)
        day = line_fish.today(db, now)
        self.assertEqual(day["tts"], {"count": 2, "bytes": 600})
        self.assertEqual(day["asr"]["count"], 1)
        text = line_fish.usage_text(db, now)
        self.assertIn("語音 2 次", text)
        self.assertIn("1.5 分鐘", text)
        self.assertIn("US$", text)


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_tts_records_bytes_and_fixes_wav(self):
        db = sqlite3.connect(":memory:")
        line_fish.init(db)
        client, http = fish([httpx.Response(200, content=stream_wav(b"\x00\x00" * 12000))], db)
        wav, ms = await client.tts("你好", model="s2.1-pro", voice="v1")
        self.assertEqual(ms, 500)
        method, url, kw = http.calls[0]
        self.assertTrue(url.endswith("/v1/tts"))
        self.assertEqual(kw["headers"]["model"], "s2.1-pro")
        self.assertEqual(kw["json"]["reference_id"], "v1")
        self.assertEqual(line_fish.today(db)["tts"]["bytes"], len("你好".encode()))

    async def test_tts_without_key_never_calls(self):
        client, http = fish([], key="")
        self.assertIsNone(await client.tts("你好"))
        self.assertEqual(http.calls, [])
        self.assertEqual(client.errors, {"no-key": 1})

    async def test_tts_http_error_counts_reason(self):
        client, _ = fish([httpx.Response(402, content=b"{}")])
        self.assertIsNone(await client.tts("你好"))
        self.assertEqual(client.errors, {"http-402": 1})

    async def test_asr_sends_multipart_and_cleans(self):
        db = sqlite3.connect(":memory:")
        line_fish.init(db)
        body = {"text": "<|speaker:0|>[愉悦]你好，我是小星。", "duration": 2.5}
        client, http = fish([httpx.Response(200, content=json.dumps(body).encode())], db)
        heard = await client.asr(b"RIFFxxxx", model="transcribe-1")
        self.assertEqual(heard["text"], "你好，我是小星。")
        self.assertEqual(heard["seconds"], 2.5)
        _, url, kw = http.calls[0]
        self.assertTrue(url.endswith("/v1/asr"))
        self.assertIn("multipart/form-data", kw["headers"]["Content-Type"])
        self.assertIn(b'name="audio"', kw["content"])
        self.assertEqual(line_fish.today(db)["asr"]["seconds"], 2.5)

    async def test_credit(self):
        client, http = fish([httpx.Response(200, content=b'{"credit": "4.25"}')])
        self.assertEqual(await client.credit(), 4.25)
        self.assertTrue(http.calls[0][1].endswith("/wallet/self/api-credit"))
        client, _ = fish([httpx.Response(500, content=b"")])
        self.assertIsNone(await client.credit())


class FakeFish:
    def __init__(self, ready=True):
        self.ready_flag, self.calls = ready, []

    def ready(self):
        return self.ready_flag

    async def tts(self, text, **kw):
        self.calls.append((text, kw))
        return b"RIFFwav", 1200


class LineVoiceFishTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patch = mock.patch.dict(os.environ, {"LINE_VOICE_DIR": self.folder.name})
        patch.start()
        self.addCleanup(patch.stop)

    async def test_fish_path_converts_and_saves(self):
        fake = FakeFish()
        voice = line_voice.Voice(fake, lambda: {"model": "drama-3", "voice": "v9"})
        with mock.patch.object(line_voice, "to_m4a", return_value=b"m4a-bytes"):
            url, ms = await voice.speak("你好呀")
        self.assertTrue(url.startswith("/voice/"))
        self.assertEqual(ms, 1200)
        self.assertEqual(fake.calls[0][1]["model"], "drama-3")
        self.assertEqual(fake.calls[0][1]["voice"], "v9")
        self.assertEqual(fake.calls[0][1]["purpose"], "line")

    async def test_daily_limit_and_missing_key_mean_text_only(self):
        fake = FakeFish()
        voice = line_voice.Voice(fake, lambda: {"allowed": False})
        self.assertIsNone(await voice.speak("你好"))
        self.assertEqual(fake.calls, [])
        voice = line_voice.Voice(FakeFish(ready=False))
        self.assertFalse(await voice.alive())
        self.assertIsNone(await voice.speak("你好"))

    def test_to_m4a_without_ffmpeg(self):
        with mock.patch.object(line_voice, "ffmpeg", return_value=""):
            self.assertIsNone(line_voice.to_m4a(b"RIFF"))


if __name__ == "__main__":
    unittest.main()

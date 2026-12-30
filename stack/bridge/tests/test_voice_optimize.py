"""語音優化（Fish 方案收尾）：Fish 重試與錯誤說明、設定頁參數、念之前的數字符號正規化。
全部用假的 HTTP，不連 Fish。"""
import re
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_fish  # noqa: E402
import line_inner  # noqa: E402
import line_pet_presence  # noqa: E402
import line_voice  # noqa: E402
import line_web_panel  # noqa: E402
from test_desk_fish import stream_wav  # noqa: E402


def setUpModule():
    """沒有預設聲音（沒填就不念）；這裡測的是怎麼送、怎麼重試，先給一個假的。"""
    voice = mock.patch.object(line_fish, "VOICE_ID", "voice-for-test")
    voice.start()
    unittest.addModuleCleanup(voice.stop)


class ScriptedHttp:
    """依序回應或丟例外；記下每次呼叫。"""

    def __init__(self, script):
        self.script, self.calls = list(script), []

    async def post(self, url, **kw):
        self.calls.append((url, kw))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    async def get(self, url, **kw):
        return await self.post(url, **kw)


def client(script, db=None, tuning=None):
    http = ScriptedHttp(script)
    return line_fish.Fish(http, db, key_source=lambda: "k-test", tuning=tuning), http


def good_wav():
    return httpx.Response(200, content=stream_wav(b"\x00\x00" * 2400))


class FishRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        line_fish.init(self.db)
        line_fish._last.update(why="", at=0.0)
        self.addCleanup(line_fish._last.update, why="", at=0.0)

    def tts_count(self):
        return line_fish.today(self.db)["tts"]["count"]

    async def test_5xx_retries_once_and_records_usage_once(self):
        fish, http = client([httpx.Response(503), good_wav()], self.db)
        self.assertIsNotNone(await fish.tts("你好"))
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(self.tts_count(), 1)
        self.assertEqual(line_fish.last_error(), "")

    async def test_connect_error_retries_once(self):
        fish, http = client([httpx.ConnectError("down"), good_wav()], self.db)
        self.assertIsNotNone(await fish.tts("你好"))
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(self.tts_count(), 1)

    async def test_two_failures_give_up_without_usage(self):
        fish, http = client([httpx.Response(500), httpx.Response(502)], self.db)
        self.assertIsNone(await fish.tts("你好"))
        self.assertEqual(len(http.calls), 2)  # 只重試一次
        self.assertEqual(self.tts_count(), 0)
        self.assertIn("http-502", line_fish.last_error())

    async def test_4xx_is_not_retried(self):
        fish, http = client([httpx.Response(400)], self.db)
        self.assertIsNone(await fish.tts("你好"))
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(fish.errors, {"http-400": 1})

    async def test_402_no_retry_and_clear_message(self):
        fish, http = client([httpx.Response(402)], self.db)
        self.assertIsNone(await fish.tts("你好"))
        self.assertEqual(len(http.calls), 1)
        self.assertIn("額度用完", line_fish.last_error())
        self.assertEqual(line_fish.last_error(now=time.time() + 7 * 3600), "")  # 太久以前的不提
        fish, _ = client([good_wav()], self.db)  # 之後成功過就清掉
        await fish.tts("你好")
        self.assertEqual(line_fish.last_error(), "")

    async def test_read_timeout_is_not_retried(self):
        fish, http = client([httpx.ReadTimeout("slow")], self.db)
        self.assertIsNone(await fish.tts("你好"))
        self.assertEqual(len(http.calls), 1)  # Fish 可能已經在念（會算錢），不重送

    async def test_asr_retries_5xx_and_records_once(self):
        body = httpx.Response(200, json={"text": "你好", "duration": 1.5})
        fish, http = client([httpx.Response(500), body], self.db)
        heard = await fish.asr(b"RIFFxxxx")
        self.assertEqual(heard["text"], "你好")
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(line_fish.today(self.db)["asr"]["count"], 1)


class FishTuningTests(unittest.IsolatedAsyncioTestCase):
    async def test_defaults(self):
        fish, http = client([good_wav(), httpx.Response(200, json={"text": "嗨"})])
        await fish.tts("你好")
        _, kw = http.calls[0]
        self.assertEqual(kw["json"]["latency"], "balanced")
        self.assertEqual(kw["json"]["prosody"], {"speed": 1.0})
        self.assertEqual(kw["timeout"], 20)
        self.assertEqual(kw["headers"]["model"], "s2.1-pro")  # 模型預設沒動
        self.assertEqual(kw["json"]["reference_id"], line_fish.VOICE_ID)  # 聲音沒動
        await fish.asr(b"RIFFxxxx")
        self.assertEqual(http.calls[1][1]["timeout"], 15)

    async def test_no_voice_means_silent(self):
        """沒有預設聲音、也沒填：不送、不花錢，原因寫得出來；有填就照填的念。"""
        with mock.patch.object(line_fish, "VOICE_ID", ""):
            fish, http = client([good_wav()])
            self.assertIsNone(await fish.tts("你好"))
            self.assertEqual((http.calls, fish.errors), ([], {"no-voice": 1}))
            self.assertIsNotNone(await fish.tts("你好", voice="mine"))
            self.assertEqual(http.calls[0][1]["json"]["reference_id"], "mine")

    async def test_settings_page_values_are_used(self):
        tune = {"tts_latency": "normal", "tts_speed": "1.1", "tts_timeout": "30", "asr_timeout": "60"}
        fish, http = client([good_wav(), httpx.Response(200, json={"text": "嗨"})], tuning=lambda: tune)
        await fish.tts("你好")
        _, kw = http.calls[0]
        self.assertEqual((kw["json"]["latency"], kw["json"]["prosody"]["speed"], kw["timeout"]), ("normal", 1.1, 30))
        await fish.asr(b"RIFFxxxx")
        self.assertEqual(http.calls[1][1]["timeout"], 60)

    async def test_bad_values_and_broken_settings_fall_back(self):
        tune = {"tts_latency": "turbo", "tts_speed": "9", "tts_timeout": "abc"}
        fish, http = client([good_wav()], tuning=lambda: tune)
        await fish.tts("你好")
        _, kw = http.calls[0]
        self.assertEqual((kw["json"]["latency"], kw["json"]["prosody"]["speed"], kw["timeout"]), ("balanced", 1.0, 20))

        def broken():
            raise RuntimeError("db locked")
        fish, http = client([good_wav()], tuning=broken)
        self.assertIsNotNone(await fish.tts("你好"))

    async def test_explicit_arguments_win(self):
        fish, http = client([good_wav()], tuning=lambda: {"tts_speed": "0.9"})
        await fish.tts("你好", latency="normal", speed=1.05, timeout=10)
        _, kw = http.calls[0]
        self.assertEqual((kw["json"]["latency"], kw["json"]["prosody"]["speed"], kw["timeout"]), ("normal", 1.05, 10))


class SettingsPageTests(unittest.TestCase):
    def test_voice_settings_exist_with_defaults(self):
        db = sqlite3.connect(":memory:")
        line_inner.init(db)
        cfg = line_pet_presence.settings(db, "u1")
        self.assertEqual((cfg["tts_latency"], cfg["tts_speed"], cfg["tts_timeout"], cfg["asr_timeout"]),
                         ("balanced", "1.0", "20", "15"))
        self.assertEqual(cfg["tts_model"], "s2.1-pro")
        line_pet_presence.set_option(db, "u1", "tts_speed", "1.05")
        self.assertEqual(line_pet_presence.setting(db, "u1", "tts_speed"), "1.05")
        self.assertEqual(line_pet_presence.set_option(db, "u1", "tts_timeout", "999"), "不認得這個選項。")
        names = [name for title, group, _ in line_web_panel.PET_GROUPS for name in group]
        for name in ("tts_latency", "tts_speed", "tts_timeout", "asr_timeout"):
            self.assertIn(name, names)

    def test_no_gpu_wording(self):
        for name in ("line_voice.py", "line_web_panel.py", "line_panels.py", "line_menu.py",
                     "line_control_status.py", "line_control_page.py"):
            text = (BRIDGE / name).read_text(encoding="utf-8")
            self.assertNotIn("開嗓", text, name)
            self.assertNotIn("不佔顯示卡", text, name)

    def test_voice_is_hers_to_use_by_default(self):
        db = sqlite3.connect(":memory:")
        line_voice.init(db)
        self.assertEqual(line_voice.mode(db, "line", "u1"), "auto")


class NormalizeTests(unittest.TestCase):
    CHANGED = {
        "明天 18~23 度": "明天 18到23 度",
        "氣溫 18～23°C": "氣溫 18到23度",
        "降雨機率 50%": "降雨機率 百分之50",
        "降雨 30~40%": "降雨 百分之30到40",
        "跌 -1.5%": "跌 負百分之1.5",
        "氣溫-3°C": "氣溫零下3度",
        "18 - 23°C": "18到23度",
        "2-3%": "百分之2到3",
        "華氏 70°F": "華氏70度",
        "30℃": "30度",
        "等一下——我想想": "等一下，我想想",
        "3/4（五）開會": "3月4日星期五開會",
        "3/4~3/6 出差": "3月4日到3月6日 出差",
        "從 11/21 開始": "從 11月21日 開始",
        "2026-03-04 出發": "2026年3月4日 出發",
    }
    UNCHANGED = ("大概 3/4 的人", "50/50 的機率", "1/2 杯", "13/5 不是日期", "電話 0912-345-678", "編號 A-3",
                 "比數 3:2", "14:30 見", "版本 1.2.3", "好喔~", "~30 分鐘", "第 3-4 章", "溫度 28 度")

    def test_unambiguous_formats_are_spoken(self):
        for text, spoken in self.CHANGED.items():
            with self.subTest(text=text):
                self.assertEqual(line_voice.prepare_for_tts(text), spoken)

    def test_ambiguous_text_is_left_alone(self):
        for text in self.UNCHANGED:
            with self.subTest(text=text):
                self.assertEqual(line_voice.prepare_for_tts(text), text)

    def test_number_values_never_change(self):
        """念法可以變，數字本身不能變：每個數字（含小數）原樣、照順序留下。"""
        digits = re.compile(r"\d+(?:\.\d+)?")
        for text in (*self.CHANGED, *self.UNCHANGED, "台積電 1450 元，漲 2.35%，明天 18~23°C"):
            with self.subTest(text=text):
                values = [float(x) for x in digits.findall(line_voice.prepare_for_tts(text))]
                self.assertEqual(values, [float(x) for x in digits.findall(text)])  # 03→3 只是念法


if __name__ == "__main__":
    unittest.main()

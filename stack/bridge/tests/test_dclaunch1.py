"""

研究：每 24 小時最多 1000 次 IDENTIFY（Resume 不算），超過會斷掉所有
session 並重設 token。現況查證：
- 重連退避＋抖動、優先 resume：discord.py 2.7.1 自己做（Client.connect 的 ExponentialBackoff、ReconnectWebSocket
  帶 resume、非第一次 IDENTIFY 前等 5 秒）。這裡用真的 discord.Client 驗「優先 resume、不是第一次才等」。
- 每日上限：discord.py 單一 Client 不看 /gateway/bot 的 session_start_limit（只有 AutoShardedClient 有
  fetch_session_start_limits）。補上：每次 IDENTIFY 前問 Discord 自己的計數，剩下 <= IDENTIFY_RESERVE 才等到
  reset_after；其他情況（還夠、問不到）照常連，不誤擋。
不連真的 Discord：get_bot_gateway 換成假的。"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import discord_gateway as gw  # noqa: E402
from test_p2_discord import FakeDiscord, chan, drop, principal_db  # noqa: E402

_LOADED_BEFORE = set(sys.modules)


def tearDownModule():
    """測完把這裡帶進來的 discord.py 移出 sys.modules（同 test_gpu01_toggle 的做法），
    不汙染 test_p1_transport／test_p2_discord「LINE 不 import discord」的檢查（全套照字母順序跑會撞）。"""
    for name in [n for n in sys.modules if (n == "discord" or n.startswith("discord.")) and n not in _LOADED_BEFORE]:
        del sys.modules[name]


try:
    import discord  # noqa: E402
except ImportError:  # pragma: no cover - 沒裝 discord.py 的環境
    discord = None


class FakeHttp:
    def __init__(self, remaining=1000, reset_after=3_600_000, error=None):
        self.remaining, self.reset_after, self.error, self.calls = remaining, reset_after, error, 0

    async def get_bot_gateway(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return 1, "wss://gateway.discord.gg", {"total": 1000, "remaining": self.remaining,
                                                "reset_after": self.reset_after, "max_concurrency": 1}


class Client:
    def __init__(self, http):
        self.http = http


class IdentifyGuard(unittest.TestCase):
    def setUp(self):
        gw.STATUS.update(state="connected", error="")
        self.slept = []

    def tearDown(self):
        gw.STATUS.update(state="off", error="")

    async def sleep(self, seconds):
        self.slept.append(seconds)

    def guard(self, http):
        return asyncio.run(gw.identify_guard(Client(http), sleep=self.sleep))

    def test_waits_for_the_reset_when_discord_says_the_day_is_almost_used_up(self):
        with self.assertLogs("buddy.discord", "WARNING") as logs:  # 被擋留紀錄
            waited = self.guard(FakeHttp(remaining=gw.IDENTIFY_RESERVE, reset_after=7_200_000))
        self.assertEqual(waited, 7200.0)
        self.assertEqual(self.slept, [7200.0])
        self.assertTrue(any("identify paused" in line for line in logs.output), logs.output)
        self.assertEqual(gw.STATUS["error"], "identify_limit")  # 設定頁看得到為什麼還沒連上

    def test_zero_left_waits_too_and_the_wait_is_capped_at_a_day(self):
        self.assertEqual(self.guard(FakeHttp(remaining=0, reset_after=10 ** 12)), 86400.0)

    # 反例：不該擋的正常情況
    def test_plenty_left_identifies_at_once(self):  # 反例 1：一般重開、一般重連
        self.assertEqual(self.guard(FakeHttp(remaining=999)), 0.0)
        self.assertEqual(self.slept, [])
        self.assertEqual(gw.STATUS["state"], "connected")

    def test_just_above_the_reserve_identifies_at_once(self):  # 反例 2：邊界上一格也不擋
        self.assertEqual(self.guard(FakeHttp(remaining=gw.IDENTIFY_RESERVE + 1)), 0.0)
        self.assertEqual(self.slept, [])

    def test_cannot_ask_discord_identifies_as_before(self):  # 反例 3：問不到（斷網、5xx）照舊連，不卡住
        with self.assertLogs("buddy.discord", "INFO"):
            self.assertEqual(self.guard(FakeHttp(error=OSError("down"))), 0.0)
        self.assertEqual(self.slept, [])

    def test_odd_answer_identifies_as_before(self):  # 反例 4：回傳格式怪（缺欄位）也不擋
        http = FakeHttp()

        async def odd():
            return 1, "wss://x", {}
        http.get_bot_gateway = odd
        self.assertEqual(self.guard(http), 0.0)


class Wiring(unittest.TestCase):
    def setUp(self):
        self.db, self.folder = principal_db()
        self.gateway = gw.Gateway(self.db, {"discord": chan()}, lambda *a, **k: None)
        gw.STATUS.update(state="off", error="")

    def tearDown(self):
        drop(self.db, self.folder)
        gw.STATUS.update(state="off", error="")

    def test_fake_client_without_the_hook_still_builds(self):
        client = gw.build_client(FakeDiscord, self.gateway)
        self.assertTrue(callable(client.before_identify_hook))

    @unittest.skipIf(discord is None, "discord.py not installed")
    def test_real_client_asks_before_identify_and_keeps_the_library_wait(self):
        client = gw.build_client(discord, self.gateway)
        http = FakeHttp(remaining=500)
        client.http.get_bot_gateway = http.get_bot_gateway
        slept = []
        real_sleep = asyncio.sleep

        async def fake_sleep(seconds, *a, **k):
            slept.append(seconds)
            await real_sleep(0)

        async def go():
            asyncio.sleep, saved = fake_sleep, asyncio.sleep
            try:
                await client._call_before_identify_hook(None, initial=True)   # 第一次：問過、不等
                await client._call_before_identify_hook(None, initial=False)  # 重新 IDENTIFY：照 discord.py 等 5 秒
            finally:
                asyncio.sleep = saved
        asyncio.run(go())
        self.assertEqual(http.calls, 2)
        self.assertEqual(slept, [5.0])

    @unittest.skipIf(discord is None, "discord.py not installed")
    def test_library_already_backs_off_with_jitter_and_prefers_resume(self):
        """已有（discord.py 2.7.1）：ExponentialBackoff 上下浮動、重連一律先 RESUME。這裡鎖住版本行為。"""
        from discord.backoff import ExponentialBackoff
        backoff = ExponentialBackoff()
        delays = [backoff.delay() for _ in range(6)]
        self.assertTrue(all(0 <= d <= 2 ** (i + 1) for i, d in enumerate(delays)), delays)
        import inspect
        source = inspect.getsource(discord.Client.connect)
        self.assertIn("ExponentialBackoff()", source)
        self.assertIn("resume=True", source)


if __name__ == "__main__":
    unittest.main()

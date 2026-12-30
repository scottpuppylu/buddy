"""

- 模擬 429：照 retry_after 等，不連打；桶用完（X-RateLimit-Remaining: 0）下一則先等到重置；
- 全域 429：別的頻道也一起等；
- 反例：不同頻道各自一桶、沒有限速 header 不等、要等超過 max_wait 不先等（照舊交給 429 那段）。

Run (in stack/bridge): python -X utf8 -m unittest tests.test_b3d_discord_rate -v
只用 httpx.MockTransport；不連 Discord。
"""

import asyncio
import sys
import unittest
from pathlib import Path

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import transport  # noqa: E402

CH1 = "123456789012345678"
CH2 = "223456789012345678"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Channel:
    token = "tok-discord-test"


def make_tp(clock):
    tp = transport.DiscordTransport(Channel())
    tp.rate = transport.DiscordRateLimits(clock=clock)
    tp.slept = []

    async def sleep(seconds):  # 假的 sleep：時間往前走
        tp.slept.append(seconds)
        clock.now += seconds
    tp.sleep = sleep
    return tp


def run(tp, answers, calls):
    """calls：[(method, url)]；answers(request, index) → Response。回傳每次真的打出去的 (時間, method, path)。"""
    wire = []

    def handler(request):
        wire.append((tp.rate.clock(), request.method, request.url.path))
        return answers(request, len(wire) - 1)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return [await tp.request(http, method, url) for method, url in calls]
    return asyncio.run(go()), wire


def msg_url(channel):
    return f"{transport.DISCORD_API}/channels/{channel}/messages"


class BucketTest(unittest.TestCase):
    def test_simulated_429_storm_does_not_hammer(self):
        clock = Clock()
        tp = make_tp(clock)

        def answers(request, i):
            if i < 3:
                return httpx.Response(429, json={"retry_after": 2.0, "global": False},
                                      headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "2.0",
                                               "X-RateLimit-Bucket": "abc"})
            return httpx.Response(200, json={"id": "1"},
                                  headers={"X-RateLimit-Remaining": "4", "X-RateLimit-Reset-After": "5"})

        results, wire = run(tp, answers, [("POST", msg_url(CH1))])
        self.assertEqual(results[0].status_code, 200)
        self.assertEqual(len(wire), 4)
        gaps = [b[0] - a[0] for a, b in zip(wire, wire[1:])]
        self.assertTrue(all(gap >= 2.0 for gap in gaps), gaps)  # 每次都等滿 retry_after，不連打
        self.assertEqual(tp.slept, [2.0, 2.0, 2.0])  # 不會照桶再多等一次

    def test_empty_bucket_waits_before_the_next_message(self):
        clock = Clock()
        tp = make_tp(clock)

        def answers(request, i):
            remaining = "0" if i == 0 else "4"
            return httpx.Response(200, json={"id": str(i)},
                                  headers={"X-RateLimit-Remaining": remaining, "X-RateLimit-Reset-After": "1.5",
                                           "X-RateLimit-Bucket": "b1"})

        _, wire = run(tp, answers, [("POST", msg_url(CH1)), ("POST", msg_url(CH1))])
        self.assertEqual(tp.slept, [1.5])  # 第二則先等桶重置，不是送出去吃 429
        self.assertGreaterEqual(wire[1][0] - wire[0][0], 1.5)

    def test_global_429_holds_other_channels_too(self):
        clock = Clock()
        tp = make_tp(clock)

        def answers(request, i):
            if i == 0:
                return httpx.Response(429, json={"retry_after": 3.0, "global": True},
                                      headers={"X-RateLimit-Global": "true"})
            return httpx.Response(200, json={"id": "1"})

        async def go():
            wire = []

            def handler(request):
                wire.append((clock(), request.url.path))
                return answers(request, len(wire) - 1)
            hold = asyncio.Event()

            async def first_sleep(seconds):  # 第一個請求照 retry_after 等的這段時間
                tp.slept.append(seconds)
                await hold.wait()
            tp.sleep = first_sleep
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                # 第一個頻道吃到全域 429，等的同時另一個頻道也要送
                first = asyncio.create_task(tp.request(http, "POST", msg_url(CH1)))
                for _ in range(20):
                    if tp.slept:
                        break
                    await asyncio.sleep(0)
                other = make_tp(clock)
                other.rate = tp.rate  # 同一個 bot token 共用一份
                second = await other.request(http, "POST", msg_url(CH2))
                hold.set()
                await first
                return wire, other.slept, second
        wire, other_slept, second = asyncio.run(go())
        self.assertEqual(second.status_code, 200)
        self.assertEqual(other_slept, [3.0])  # 另一個頻道也先等全域的 3 秒


class NoFalseBlockTest(unittest.TestCase):
    """不誤擋：限速只延後同一桶，以下正常情況都不能多等。"""

    def test_other_channel_has_its_own_bucket(self):
        clock = Clock()
        tp = make_tp(clock)

        def answers(request, i):
            return httpx.Response(200, json={"id": "1"},
                                  headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "2"})

        run(tp, answers, [("POST", msg_url(CH1)), ("POST", msg_url(CH2))])
        self.assertEqual(tp.slept, [])  # CH1 的桶用完不影響 CH2

    def test_no_ratelimit_headers_means_no_wait(self):
        clock = Clock()
        tp = make_tp(clock)
        run(tp, lambda r, i: httpx.Response(200, json={"id": "1"}),
            [("POST", msg_url(CH1)), ("POST", msg_url(CH1)), ("POST", msg_url(CH1))])
        self.assertEqual(tp.slept, [])

    def test_remaining_left_means_no_wait(self):
        clock = Clock()
        tp = make_tp(clock)

        def answers(request, i):
            return httpx.Response(200, json={"id": "1"},
                                  headers={"X-RateLimit-Remaining": "3", "X-RateLimit-Reset-After": "5"})
        run(tp, answers, [("POST", msg_url(CH1))] * 3)
        self.assertEqual(tp.slept, [])

    def test_bucket_already_reset_means_no_wait(self):
        clock = Clock()
        tp = make_tp(clock)

        def answers(request, i):
            return httpx.Response(200, json={"id": "1"},
                                  headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "2"})
        run(tp, answers, [("POST", msg_url(CH1))])
        clock.now += 3  # 兩則之間過了 3 秒，桶早就重置
        run(tp, answers, [("POST", msg_url(CH1))])
        self.assertEqual(tp.slept, [])

    def test_too_long_bucket_wait_is_not_pre_waited(self):
        clock = Clock()
        tp = make_tp(clock)

        def answers(request, i):
            return httpx.Response(200, json={"id": "1"},
                                  headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "3600"})
        results, _ = run(tp, answers, [("POST", msg_url(CH1))] * 2)
        self.assertEqual(tp.slept, [])  # 不先卡一小時；真的 429 時照舊放棄交給上層
        self.assertEqual([r.status_code for r in results], [200, 200])

    def test_message_ids_share_the_channel_route(self):
        key = transport.DiscordRateLimits.route(
            "PATCH", f"{transport.DISCORD_API}/channels/{CH1}/messages/323456789012345678")
        self.assertEqual(key, ("PATCH /api/v10/channels/{id}/messages/{id}", CH1))


class FullJitterTest(unittest.TestCase):
    def test_backoff_is_full_jitter_within_cap(self):
        tp = transport.DiscordTransport(Channel())
        tp.rand = lambda: 1.0
        self.assertEqual([tp.backoff(n) for n in (1, 2, 3, 4, 5, 6)], [1, 2, 4, 8, 8, 8])
        tp.rand = lambda: 0.25
        self.assertEqual(tp.backoff(3), 1.0)
        tp.rand = lambda: 0.0
        self.assertEqual(tp.backoff(4), 0.0)


if __name__ == "__main__":
    unittest.main()

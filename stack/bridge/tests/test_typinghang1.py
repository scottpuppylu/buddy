"""xl-host 已經送過的 request_id 又被轉發一次時，「輸入中…」不能一直續打。

同一個 request_id 在 ob_outbox 已經是 sent（例如 xl-host 重開過、記憶體裡的 seen 沒了），
bridge 又轉發一次 → Host 去重不出泡泡、也沒有 closed → bridge 的 job 停在 'xl'，續打「輸入中…」到上限。
修後：xl-host 認得「這一輪已經回過了」（記憶體 seen 或 ob_outbox 帳），回 duplicate、不再叫大腦，
而且放進 closed 讓 bridge 收尾（job 標 done、停輸入中）；原本那一輪還在想的話不收（泡泡照常送）。
只用假大腦、假 Discord（httpx.MockTransport）、系統暫存區的 DB。"""
from __future__ import annotations

import asyncio
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import line_outbox  # noqa: E402
import transport  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
from test_g3_b1_xl_channel import Base, CHAT, HIS_ID, TOKEN  # noqa: E402
from test_p2_discord import CHANNEL_ID, Wire, chan, drop, fake_message, principal_db  # noqa: E402
from test_p2_finish import LINE_OWNER, line_chan  # noqa: E402

RID = "xlh-discord-m6101"


class Reforward(Base):
    def first_turn(self):
        """第一次照常回完；bridge 沒記到 done（例如 ack 之後、標 done 之前當掉）。"""
        self.assertEqual(self.say("你好", "m6101"), "forwarded")
        self.assertEqual(self.send.texts(), ["好喔"])
        with self.db:
            self.db.execute("UPDATE jobs SET status='xl', prompt='你好' WHERE channel='discord' AND event_id='m6101'")

    def reforward(self, xl, host):
        async def go():
            stop = transport.typing_watch("m6101")
            result = await xl.forward(self.job("你好", "m6101"))
            while host.process_one():
                pass
            for _ in range(3):
                await xl.pump_once(0)
            return result, stop.is_set()
        return asyncio.run(go())

    def test_restarted_host_closes_a_request_it_already_sent(self):
        self.first_turn()
        again = xl_host.Host(self.brain, db=self.hostdb, owner_ids=[LINE_OWNER])  # 重開：記憶體的 seen 沒了
        again.busy_delay = 0.01
        self.addCleanup(again.stop)
        xl = self.channel_for(xl_channel.LocalHost(again))
        result, stopped = self.reforward(xl, again)
        self.assertEqual(result, "duplicate")
        self.assertEqual(len(self.brain.calls), 1)  # 不再叫大腦（不花錢、不重記）
        self.assertEqual(self.send.texts(), ["好喔"])  # 什麼都不重送
        self.assertEqual(self.status("m6101"), ("done", None))
        self.assertFalse(xl.is_open("m6101"))
        self.assertTrue(stopped)  # 輸入中停了

    def test_same_host_duplicate_after_the_turn_finished_is_closed(self):
        self.first_turn()
        result, stopped = self.reforward(self.xl, self.host)
        self.assertEqual(result, "duplicate")
        self.assertEqual(len(self.brain.calls), 1)
        self.assertEqual(self.status("m6101"), ("done", None))
        self.assertFalse(self.xl.is_open("m6101"))
        self.assertTrue(stopped)

    def test_duplicate_while_the_first_is_still_thinking_is_not_closed(self):
        self.assertEqual(self.enqueue("你好", "m6101"), ["m6101"])

        async def go():
            first = await self.xl.forward(self.job("你好", "m6101"))
            second = await self.xl.forward(self.job("你好", "m6101"))  # 大腦還沒想
            closed_before = list(self.host.closed)
            while self.host.process_one():
                pass
            while await self.xl.pump_once(0):
                pass
            return first, second, closed_before
        first, second, closed_before = asyncio.run(go())
        self.assertEqual((first, second), ("forwarded", "duplicate"))
        self.assertEqual(closed_before, [])  # 還在想的不收
        self.assertEqual(self.send.texts(), ["好喔"])  # 泡泡照常送一次
        self.assertEqual(len(self.brain.calls), 1)
        self.assertEqual(self.status("m6101"), ("done", None))

    def test_duplicate_while_bubbles_still_wait_to_be_sent_is_not_closed(self):  # 反例：想完、泡泡還沒送
        self.assertEqual(self.enqueue("你好", "m6101"), ["m6101"])

        async def go():
            first = await self.xl.forward(self.job("你好", "m6101"))
            while self.host.process_one():
                pass
            second = await self.xl.forward(self.job("你好", "m6101"))  # 泡泡還在 outbox 等 bridge 拿
            closed_before = list(self.host.closed)
            while await self.xl.pump_once(0):
                pass
            return first, second, closed_before
        with self.assertLogs("line.xl_host", "INFO") as logs:
            first, second, closed_before = asyncio.run(go())
        self.assertEqual((first, second), ("forwarded", "duplicate"))
        self.assertEqual(closed_before, [])
        self.assertEqual(self.send.texts(), ["好喔"])  # 泡泡照常送
        self.assertTrue(any("still running" in line for line in logs.output), logs.output)

    def test_next_message_after_a_closed_duplicate_is_answered_normally(self):  # 反例：下一則照常回
        self.first_turn()
        with self.assertLogs("line.xl_host", "INFO") as logs:
            self.assertEqual(self.reforward(self.xl, self.host)[0], "duplicate")
        self.assertTrue(any("already answered" in line for line in logs.output), logs.output)  # 被擋留紀錄
        self.assertEqual(self.say("還在嗎", "m6102"), "forwarded")
        self.assertEqual(len(self.brain.calls), 2)
        self.assertEqual(self.send.texts(), ["好喔", "好喔"])
        self.assertEqual(self.status("m6102"), ("done", None))

    def test_host_only_counts_ledger_rows_of_the_same_request(self):  # 反例：別的 request_id 送過不影響
        """帳上別的 request_id 送過，不影響這一則（照常叫大腦、出泡泡）。"""
        line_outbox.reserve("xlh-discord-m9999", "discord", CHAT, 1, db=self.hostdb)
        line_outbox.mark(line_outbox.key_of("xlh-discord-m9999", 0), "sending", db=self.hostdb)
        line_outbox.mark(line_outbox.key_of("xlh-discord-m9999", 0), "sent", db=self.hostdb)
        self.assertEqual(self.say("你好", "m6101"), "forwarded")
        self.assertEqual(self.send.texts(), ["好喔"])
        self.assertEqual(list(self.host.closed), [])


class GatewayTyping(Base):
    """重現：Gateway 收到 → 交給 xl-host → 帳上這個 request_id 已經 sent。"""

    def setUp(self):
        super().setUp()
        transport.link(self.db, LINE_OWNER, "discord", HIS_ID)
        line_outbox.reserve(RID, "discord", CHAT, 2, sender=LINE_OWNER, db=self.hostdb)
        for seq in range(2):
            line_outbox.mark(line_outbox.key_of(RID, seq), "sending", db=self.hostdb)
            line_outbox.mark(line_outbox.key_of(RID, seq), "sent", db=self.hostdb)

    def test_typing_stops_when_the_host_already_sent_this_request(self):
        wire = Wire()

        async def go():
            async with wire.client() as http:
                hooks = {"xl_send": lambda *a, **k: None, "xl_host": xl_channel.LocalHost(self.host),
                         "fast": app.is_fast, "hold": self.hold}
                gateway = gw.Gateway(self.db, {"line": line_chan(),
                                               "discord": app.Channel("discord", "", TOKEN, "", "")},
                                     app.enqueue, http, hooks=hooks)
                gateway.typing_floor = 0.001
                gateway.typing_plan = lambda principal: (0.02, 30.0)
                await gateway.on_message(fake_message("今天好累，陪我聊一下", author=HIS_ID, channel=CHAT,
                                                      message_id="6101"))
                await asyncio.gather(*gateway.background)
                while self.host.process_one():
                    pass
                for _ in range(3):
                    await gateway.xl.pump_once(0)
                await asyncio.sleep(0.3)
                running = [task for task in gateway.keepers if not task.done()]
                typed = sum(1 for r in wire.requests if r.url.path.endswith("/typing"))
                await asyncio.sleep(0.2)
                typed_later = sum(1 for r in wire.requests if r.url.path.endswith("/typing"))
                for task in list(gateway.keepers):
                    task.cancel()
                await asyncio.sleep(0)
                return running, typed, typed_later
        started = time.monotonic()
        running, typed, typed_later = asyncio.run(go())
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(running, [])  # 續打已經結束（修前會一直續打到上限）
        self.assertEqual(typed, typed_later)  # 之後不再打「輸入中」
        self.assertEqual(self.status("m6101"), ("done", None))
        self.assertEqual(self.brain.calls, [])  # 帳上已經送過：不叫大腦
        self.assertFalse(gateway_messages(wire))


class FirstTypingAfterAnswer(unittest.TestCase):
    """first() 第一下前要看 stop：答案已經送出就不打。
    這個擋只對準「這一筆已經叫停」；下面的反例都要照常打。"""

    def setUp(self):
        self.db, self.folder = principal_db()
        self.gateway = gw.Gateway(self.db, {"discord": chan()}, lambda *a, **k: None)
        self.gateway.typing_plan = lambda principal: (8.0, 0)  # 只看第一下（不續打）
        transport.TYPING_STOP.clear()
        transport.TYPING_HUSH.clear()

    def tearDown(self):
        transport.TYPING_STOP.clear()
        drop(self.db, self.folder)

    def run_typing(self, before_first):
        """typing() 登記好、first() 還沒跑之前做 before_first（模擬直接回的那則先送完），再讓 first() 跑。"""
        wire = Wire()

        async def go():
            async with wire.client() as http:
                self.gateway.http = http
                before_first(self.gateway)
                await asyncio.gather(*self.gateway.background)
        asyncio.run(go())
        return [r for r in wire.requests if r.url.path.endswith("/typing")]

    def test_no_typing_after_a_direct_reply_already_stopped_it(self):
        def direct_reply_first(gateway):
            gateway.typing(chan(), CHANNEL_ID, "e-gone")
            transport.typing_stop("e-gone")  # _direct 很快送完：typing_stop 比背景的第一下先跑
        with self.assertLogs("buddy.discord", "INFO") as logs:
            typed = self.run_typing(direct_reply_first)
        self.assertEqual(typed, [])
        self.assertTrue(any("already answered" in line for line in logs.output), logs.output)  # 被擋留紀錄

    def test_normal_message_still_types(self):  # 反例 1：一般訊息（還沒回）照常打
        self.assertEqual(len(self.run_typing(lambda g: g.typing(chan(), CHANNEL_ID, "e-normal"))), 1)

    def test_another_event_stopping_does_not_block_this_one(self):  # 反例 2：別筆叫停不影響這筆
        def other_stopped(gateway):
            transport.typing_watch("e-other")
            gateway.typing(chan(), CHANNEL_ID, "e-mine")
            transport.typing_stop("e-other")
        self.assertEqual(len(self.run_typing(other_stopped)), 1)

    def test_same_event_registered_again_still_types_once(self):  # 反例 3：同一筆重登記（新的那個沒叫停）照常打
        def twice(gateway):
            gateway.typing(chan(), CHANNEL_ID, "e-again")
            gateway.typing(chan(), CHANNEL_ID, "e-again")
        self.assertEqual(len(self.run_typing(twice)), 1)

    def test_stop_after_the_first_typing_keeps_that_one(self):  # 反例 4：先打了、之後才回完：第一下照打
        wire = Wire()

        async def go():
            async with wire.client() as http:
                self.gateway.http = http
                self.gateway.typing(chan(), CHANNEL_ID, "e-late")
                await asyncio.gather(*self.gateway.background)
                transport.typing_stop("e-late")
        asyncio.run(go())
        self.assertEqual(len([r for r in wire.requests if r.url.path.endswith("/typing")]), 1)


def gateway_messages(wire):
    return [r for r in wire.requests if r.method == "POST" and r.url.path.endswith("/messages")]


if __name__ == "__main__":
    unittest.main()

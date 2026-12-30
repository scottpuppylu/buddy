"""App 開著時的整條路（xl_app_live）。門口、收件匣、XlChannel、xl-host 都是真的，只有腦、通道、Discord 是假的。
要先裝門口的套件（jwcrypto、segno）。"""
import asyncio
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import httpx  # noqa: E402

import app  # noqa: E402
import app_crypto  # noqa: E402
import discord_routes  # noqa: E402
import reply_pacing  # noqa: E402
import transport  # noqa: E402
import xl_app_live  # noqa: E402
import xl_app_run  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_sqlite  # noqa: E402
from tests.app1_phone import Phone  # noqa: E402
from tests.test_app1_gateway import ADDRESS, free_port  # noqa: E402
from tests.test_app1_run import OWNER, Case  # noqa: E402


class FakeTunnel:
    """不開行程。url 給了就當通道是通的。"""
    started = stopped = 0

    def __init__(self, inbox, devices, notify, **_kw):
        self.inbox, self.notify, self.now, self.bad_since = inbox, notify, None, None

    async def run(self):
        type(self).started += 1
        self.now = object()
        await asyncio.Event().wait()

    async def stop(self):
        type(self).stopped += 1
        self.now = None


class LiveCase(Case):
    reply = "好喔"

    def setUp(self):
        super().setUp()
        FakeTunnel.started = FakeTunnel.stopped = 0
        transport.forget_sent()
        self.addCleanup(transport.forget_sent)
        self.addCleanup(xl_app_run.RUN.update, live=None, error="")
        self.addCleanup(transport.APP_SINK.__setitem__, "send", None)
        folder = Path(self.tmp.name)
        self.devices = app_crypto.Devices(folder / "d.json", wrap=lambda key: key, unwrap=lambda key: key)
        self.hostdb = xl_sqlite.connect(folder / "host.sqlite3")
        self.addCleanup(self.hostdb.close)
        self.brain = xl_host.EchoBrain(fn=self.think)
        self.asked = []
        self.host = xl_host.Host(self.brain, db=self.hostdb, owner_ids=[OWNER])
        self.host.busy_delay = 0.01
        self.addCleanup(self.host.stop)
        xl_life.set_option(self.hostdb, self.host.sender, "life_on", "off")
        for name in ("discord_rp_timing", "discord_rp_carry", "discord_rp_typing_clean"):  # 節奏另外測（OfflineTests）
            discord_routes.set_setting(self.db, OWNER, name, "關")
        self.channels, self.linked, self.link_ok = {}, [], True

    def think(self, turn):
        self.asked.append(turn)
        return self.reply

    async def notify(self, text):
        self.linked.append(text)
        return self.link_ok

    def hooks(self):
        return {"owner": lambda: OWNER, "channels": self.channels, "enqueue": app.enqueue, "fast": app.is_fast,
                "channel": lambda owner: app.Channel("app", "", "", owner, ""), "notify": self.notify,
                "host": xl_channel.LocalHost(self.host)}

    def make(self, **kw):
        self.live = xl_app_live.Live(self.db, None, self.hooks(), devices=self.devices, tunnel=FakeTunnel,
                                     ports=(free_port(), free_port()), **kw)
        self.live.channel.scene = False
        return self.live

    async def opened(self):
        """開起來、配對一支手機。門口走 ASGI，pump 由測試自己推（跑幾次都一樣快）。"""
        live = self.make()
        live.jobs = {"tunnel": live.tunnel.run}
        live.start()
        self.addAsyncCleanup(live.stop)
        live.inbox.set_address(ADDRESS)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=live.gateway.public_app), base_url="https://app.test")
        self.addAsyncCleanup(http.aclose)
        self.phone = Phone(http)
        link, _until = self.devices.start_pairing([ADDRESS])
        self.assertEqual((await self.phone.pair(link))[0], 200)
        self.phone.number = 1
        return live

    async def work(self):
        """把已經收下的都想完、送完。"""
        while self.live.background:
            await asyncio.gather(*self.live.background)
        while await asyncio.to_thread(self.host.process_one):
            pass
        while await self.live.channel.pump_once(0):
            pass

    def box(self, role="her"):
        return [tuple(row) for row in self.db.execute(
            "SELECT text, kind, request_id FROM app_inbox WHERE role=? ORDER BY seq", (role,))]

    def status(self, ident):
        row = self.db.execute("SELECT status FROM jobs WHERE channel='app' AND event_id=?", (ident,)).fetchone()
        return row and row[0]


class ChatTests(LiveCase):
    async def test_a_line_from_the_phone_reaches_the_brain_and_her_answer_reaches_the_phone(self):
        await self.opened()
        self.reply = "我在，剛剛在看脆\n\n你呢"
        ident = "11111111-1111-4111-8111-111111111111"
        status, body = await self.phone.call("messages", id=ident, text="在幹嘛")
        self.assertEqual((status, body["ok"]), (200, True))
        await self.work()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual("".join(text for text, _k, _r in self.box()).replace("\n", ""), "我在，剛剛在看脆你呢")
        self.assertEqual({rid for _t, _k, rid in self.box()}, {ident})
        await self.phone.poll(0, True)
        self.assertEqual("".join(item["text"] for item in self.phone.saved.values() if item["role"] == "her").replace("\n", ""),
                         "我在，剛剛在看脆你呢")
        self.assertEqual(self.status(ident), "done")
        self.assertFalse(self.live.channel.typing())

    async def test_discord_and_the_app_are_one_conversation(self):
        """先在 Discord 說、再從 App 問：進同一個主會話，前一句她看得到。"""
        await self.opened()
        self.host.receive({"channel": "discord", "message_id": "d1", "sender": OWNER, "chat": "c1", "text": "我明天要去看牙"})
        while await asyncio.to_thread(self.host.process_one):
            pass
        await self.phone.call("messages", id="22222222-2222-4222-8222-222222222222", text="我明天要幹嘛")
        await self.work()
        self.assertEqual([turn["session_id"] for turn in self.asked], [xl_host.MAIN_SESSION] * 2)
        self.assertEqual(self.box("her")[0][0], "好喔")

    async def test_the_same_line_sent_again_is_answered_once(self):
        live = await self.opened()
        for _ in range(3):
            self.assertTrue((await live.app.message({"id": "m1", "text": "你好"}))["ok"])
        self.assertEqual(live.submit("m1", "你好", time.time() * 1000), "ok")  # 門口的收據沒寫到就斷電：jobs 那一筆擋住
        await self.work()
        self.assertEqual((len(self.asked), len(self.box())), (1, 1))

    async def test_what_she_says_is_not_changed(self):
        await self.opened()
        self.reply = "我覺得「好」可以耶～ **不過** /help 我不會用 XD\nhttps://github.com/demo-user 你看"
        await self.live.app.message({"id": "m1", "text": "隨便"})
        await self.work()
        self.assertEqual("\n".join(text for text, _k, _r in self.box()), self.reply)

    async def test_commands_are_answered_in_words(self):
        live = await self.opened()
        self.assertEqual(live.submit("c1", "/help", time.time() * 1000), "ok")
        self.assertEqual(self.status("c1"), "queued")  # 指令走舊路徑的快速道，不叫大腦
        self.assertTrue(await transport.APP_SINK["send"](self.db.execute("SELECT * FROM jobs").fetchone(), "說明文字"))
        self.assertTrue(await transport.APP_SINK["send"](self.db.execute("SELECT * FROM jobs").fetchone(), "說明文字"))
        self.assertEqual([text for text, _k, _r in self.box()], ["說明文字"])

    async def test_a_chart_in_an_answer_is_said_not_dropped(self):
        live = await self.opened()
        self.assertTrue(await live.sink({"event_id": "d1", "reply": "app"}, "看這張\n[[圖片:a.png]]"))
        said = [text for text, _k, _r in self.box()]
        self.assertEqual(said[0], "看這張")
        self.assertEqual(len(said), 2)

    async def test_pair_code_typed_in_the_chat_gets_an_answer(self):
        live = await self.opened()
        self.assertEqual(live.submit("p1", "/pair 123456", time.time() * 1000), "ok")
        self.assertEqual([kind for _t, kind, _r in self.box()], ["notice"])

    async def test_full_queue_is_told_to_the_phone(self):
        live = await self.opened()
        live.hooks["enqueue"] = mock.Mock(side_effect=app.HTTPException(503, "Queue full"))
        self.assertEqual((await live.app.message({"id": "m1", "text": "你好"}))["why"], "busy")
        live.hooks["enqueue"] = app.enqueue
        self.assertTrue((await live.app.message({"id": "m1", "text": "你好"}))["ok"])

    async def test_a_locked_database_is_tried_again(self):
        live = await self.opened()
        real, tries = live.inbox.put, []

        def flaky(*args, **kw):
            tries.append(1)
            if len(tries) == 1:
                raise sqlite3.OperationalError("database is locked")
            return real(*args, **kw)
        live.inbox.put = flaky
        self.assertTrue(await live.send({"event_id": "m1", "key": "k1", "received_at": 0}, "好"))
        self.assertEqual((len(tries), len(self.box())), (2, 1))


class OfflineTests(LiveCase):
    """手機離線時打的幾句，連上後一句一句補送：節奏用預設（開），看會不會被當成連發併成一題。"""

    def setUp(self):
        super().setUp()
        for name in ("discord_rp_timing", "discord_rp_carry", "discord_rp_typing_clean"):
            discord_routes.set_setting(self.db, OWNER, name, "開")
        now = [time.time()]  # 假時鐘：等幾秒就往前跳幾秒

        async def sleep(seconds):
            now[0] += seconds
            await asyncio.sleep(0)
        gather = reply_pacing.gather
        patch = mock.patch.object(reply_pacing, "gather",
                                  lambda *a, **kw: gather(*a, **{**kw, "sleep": sleep, "clock": lambda: now[0]}))
        patch.start()
        self.addCleanup(patch.stop)
        pause = mock.patch.object(transport.DiscordTransport, "pause", lambda _self, _address, seconds: sleep(seconds))
        pause.start()
        self.addCleanup(pause.stop)

    async def test_three_lines_become_one_turn_and_every_line_is_closed(self):
        live = await self.opened()
        for index, text in enumerate(("今天去看醫生", "他說沒事", "晚點再跟你說")):
            self.assertTrue((await live.app.message({"id": f"o{index}", "text": text}))["ok"])
        await self.work()
        self.assertEqual(len(self.asked), 1)
        self.assertIn("今天去看醫生\n他說沒事\n晚點再跟你說", self.asked[0]["prompt"])
        self.assertEqual([self.status(f"o{i}") for i in range(3)], ["merged", "merged", "done"])

    async def test_many_lines_keep_their_order_and_none_is_lost(self):
        """一次併的句數有上限（跟 Discord 同一套）：多的接成下一題，順序不變、每一句剛好一次。"""
        live = await self.opened()
        lines = [f"第{index}件事。" for index in range(1, 13)]
        for index, text in enumerate(lines):
            self.assertTrue((await live.app.message({"id": f"o{index}", "text": text}))["ok"])
        await self.work()
        said = "\n".join(turn["prompt"] for turn in self.asked)
        self.assertLess(len(self.asked), 4)
        self.assertEqual([said.count(text) for text in lines], [1] * 12)
        self.assertEqual([said.index(text) for text in lines], sorted(said.index(text) for text in lines))
        self.assertLessEqual({self.status(f"o{i}") for i in range(12)}, {"merged", "done"})


class QuietHost:
    """一直沒有話要送的 xl-host（真的那個會在別的執行緒等 25 秒，開關測試收尾時資料庫已經關了）。"""

    async def take_channel(self, _channel, _wait):
        await asyncio.Event().wait()


class SwitchTests(LiveCase):
    def hooks(self):
        return {**super().hooks(), "host": QuietHost()}

    async def until(self, check, seconds=5):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, "等不到")
            await asyncio.sleep(0.02)

    def supervised(self):
        """真的 run()，Live 換成測試用的門口埠和假通道。"""
        real = xl_app_live.Live
        ports = self.ports = (free_port(), free_port())
        patch = mock.patch.object(xl_app_live, "Live", lambda db, http, hooks: real(
            db, http, hooks, devices=self.devices, tunnel=FakeTunnel, ports=ports))
        patch.start()
        self.addCleanup(patch.stop)
        task = asyncio.create_task(xl_app_run.run(self.db, None, self.hooks(), every=0.02))

        async def end():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.addAsyncCleanup(end)
        return task

    async def answers(self):
        try:
            async with httpx.AsyncClient() as http:
                return (await http.get(f"http://127.0.0.1:{self.ports[0]}/health")).status_code
        except httpx.HTTPError:
            return None

    async def test_on_off_on(self):
        self.supervised()
        await asyncio.sleep(0.1)
        self.assertEqual((xl_app_run.RUN["live"], xl_app_run.health(), FakeTunnel.started, self.channels), (None, None, 0, {}))
        self.assertIsNone(await self.answers())
        xl_app_run.set_option(self.db, OWNER, "xl_app_on", "開")
        await self.until(lambda: xl_app_run.RUN["live"] and xl_app_run.RUN["live"]._up("gateway"))
        for _ in range(100):
            if await self.answers():
                break
            await asyncio.sleep(0.05)
        self.assertEqual(await self.answers(), 404)  # 門口開著，不認識的路徑一律 404
        self.assertEqual(xl_app_run.health(), {"enabled": True, "gateway": True, "tunnel": True, "phones": 0, "last_error": ""})
        self.assertFalse(xl_app_run.RUN["live"].healthy())  # 還沒配對手機：主動訊息不算送得到
        xl_app_run.set_option(self.db, OWNER, "xl_app_on", "關")
        await self.until(lambda: xl_app_run.RUN["live"] is None and FakeTunnel.stopped)
        self.assertIsNone(await self.answers())
        self.assertIsNone(transport.APP_SINK["send"])
        self.assertIsNone(xl_app_run.health())
        xl_app_run.set_option(self.db, OWNER, "xl_app_on", "開")  # 同一組埠馬上再開
        await self.until(lambda: xl_app_run.RUN["live"] is not None)
        await self.until(lambda: xl_app_run.health()["gateway"])

    async def test_bridge_closing_leaves_the_tunnel_up(self):
        task = self.supervised()
        xl_app_run.set_option(self.db, OWNER, "xl_app_on", "開")
        await self.until(lambda: FakeTunnel.started)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual((FakeTunnel.stopped, xl_app_run.RUN["live"]), (0, None))

    async def test_a_part_that_stops_is_started_again_and_the_wait_grows(self):
        now = [0.0]
        live = self.make(clock=lambda: now[0])
        starts = []

        async def dies():
            starts.append(now[0])
            raise OSError("port in use")

        async def stays():
            await asyncio.Event().wait()
        live.jobs = {"gateway": dies, "tunnel": stays}
        live.start()
        self.addAsyncCleanup(live.stop)
        other = live.tasks["tunnel"]
        for _ in range(80):
            await asyncio.sleep(0)
            now[0] += 1
            live.tend()
        self.assertEqual(len(starts), 4)  # 0、約 10、約 30、約 70 秒
        self.assertEqual(live.health()["last_error"], "gateway: OSError")
        self.assertIs(live.tasks["tunnel"], other)  # 別的照跑
        self.assertFalse(live.healthy())

    async def test_missing_package_is_shown_and_does_not_raise(self):
        with mock.patch.dict(sys.modules, {"xl_app_live": None}):
            task = asyncio.create_task(xl_app_run.run(self.db, None, self.hooks(), every=0.01))
            xl_app_run.set_option(self.db, OWNER, "xl_app_on", "開")
            await self.until(xl_app_run.health)
            self.assertFalse(task.done())
            self.assertTrue(xl_app_run.health()["last_error"].startswith("ModuleNotFoundError"))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class LinkTests(LiveCase):
    async def test_failed_link_waits_a_minute_before_the_next_try(self):
        now = [100.0]
        live = self.make(clock=lambda: now[0])
        self.link_ok = False
        for _ in range(20):
            self.assertFalse(await live.tunnel.notify("連結"))
            now[0] += 5
        self.assertEqual(len(self.linked), 2)
        self.link_ok = True
        now[0] += 60
        self.assertTrue(await live.tunnel.notify("連結"))

    async def test_link_goes_to_discord_word_for_word(self):
        posted = []

        async def post(_self, _http, channel_id, payload):
            posted.append((channel_id, payload["content"]))
            return mock.Mock(status_code=200)
        text = "在手機上點這個\nhttps://a.trycloudflare.com/app/v1/open#LINE-sk-abcdefghijklmnopqrstuvwxyz0123456789"
        before = dict(app.DISCORD)
        self.addCleanup(app.DISCORD.update, before)
        app.DISCORD.update(http=None, channels=None)
        self.assertFalse(await app.app_notify(self.db, text))
        app.DISCORD.update(http=object(), channels={"discord": app.Channel("discord", "", "t", OWNER, "")})
        with mock.patch.object(transport.DiscordTransport, "post_message", post), \
                mock.patch.object(app.notify_route, "discord_target",
                                  lambda _db, _owner, role, _channel: {"settings": "", "chat": "111"}[role]):
            self.assertTrue(await app.app_notify(self.db, text))
        self.assertEqual(posted, [("111", text)])


if __name__ == "__main__":
    unittest.main()

"""通道。假的 cloudflared（python.exe 複製一份改名，讓「認自己的行程」也是真的在認），不開任何對外通道。"""
import asyncio
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import app_crypto
import app_inbox
import app_tunnel
import quick_tunnel
from tests.test_app1_gateway import free_port

FAKE = Path(__file__).with_name("app1_fake_cloudflared.py")
HIDE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class TunnelTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(sys.base_prefix)
        cls.exe = Path(cls.tmp.name) / "cloudflared.exe"
        shutil.copy(base / "python.exe", cls.exe)
        for dll in base.glob("*.dll"):
            shutil.copy(dll, cls.tmp.name)

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"FAKE_CLOUDFLARED": str(self.folder), "PYTHONHOME": sys.base_prefix})
        env.start()
        self.addCleanup(env.stop)
        self.db = sqlite3.connect(self.folder / "t.sqlite3")
        self.addCleanup(self.db.close)
        self.inbox = app_inbox.Inbox(self.db)
        self.devices = app_crypto.Devices(self.folder / "d.json", wrap=lambda key: key, unwrap=lambda key: key)
        self.port, self.metrics = free_port(), (free_port(), free_port())
        self.messages, self.deliver = [], True
        self.skew = 0.0
        self.outside, self.asked = True, []   # 從外面打得開嗎、問過哪些網址
        self.tunnel = self.make()
        self.addAsyncCleanup(self.clean)

    def make(self):
        def notify(text):
            if self.deliver:
                self.messages.append(text)
            return self.deliver
        return app_tunnel.Tunnel(self.inbox, self.devices, notify, command=[str(self.exe), str(FAKE)], port=self.port,
                                 metrics=self.metrics, logs=self.folder, clock=lambda: time.monotonic() + self.skew,
                                 every=0.05, ready_within=20, reach=self.reach, reach_every=0.05)

    async def reach(self, url):
        self.asked.append(url)
        return self.outside

    async def clean(self):
        await self.tunnel.stop()

    def phone(self):
        self.devices.start_pairing([self.inbox.address()["url"]])
        row = self.devices.finish_pairing("install-1", "Pixel 8")
        self.inbox.join(row["id"])
        return row

    async def later(self, seconds):
        self.skew += seconds
        await self.tunnel.step()

    async def kill(self):
        self.tunnel.now.process.kill()
        self.tunnel.now.process.wait()

    def read(self, phone, text, known):
        token = text.rpartition("#")[2].split("\n")[0]
        return app_crypto.read_address(phone["key"], phone["id"], token, known)

    async def test_first_start_says_nothing(self):
        await self.tunnel.step()
        self.assertEqual(self.inbox.address(), {"url": self.tunnel.now.url, "n": 1})
        self.phone()
        await self.later(31)
        self.assertEqual(self.messages, [])

    async def test_sudden_death_gives_one_message_and_the_link_works(self):
        await self.tunnel.step()
        phone, first = self.phone(), self.tunnel.now.url
        await self.kill()
        await self.tunnel.step()
        self.assertNotEqual(self.tunnel.now.url, first)
        await self.later(5)
        self.assertEqual(self.messages, [])  # 還沒穩，先不說
        for _ in range(4):
            await self.later(31)
        self.assertEqual(len(self.messages), 1)
        self.assertTrue(self.messages[0].split("\n")[1].startswith(self.tunnel.now.url + "/app/v1/open#"))
        self.assertLess(len(self.messages[0]), 2000)
        self.assertLess(self.messages[0].index("https://"), 20, "連結排前面，通知切短時才留得住")
        self.assertEqual(self.read(phone, self.messages[0], 1), {"url": self.tunnel.now.url, "n": 2})
        self.assertIsNone(self.read(phone, self.messages[0], 2))       # 重播
        self.assertIsNone(self.read(phone, self.messages[0].split("\n")[1][:-4] + "AAAA", 1))  # 假造
        self.assertNotIn(app_crypto.b64(phone["key"]), self.messages[0])
        again = self.make()  # bridge 重開：同一條、同一個網址、不再說一次
        await again.adopt()
        self.assertEqual(again.now.pid, self.tunnel.now.pid)
        self.skew += 40
        await again.step()
        self.assertEqual((len(self.messages), self.inbox.address()["n"]), (1, 2))

    async def test_an_address_nobody_can_reach_yet_is_not_told_or_replaced(self):
        """Cloudflare 的新網址常要幾分鐘才查得到：這段時間不說、不重開；通了才說。"""
        await self.tunnel.step()
        self.phone()
        old = self.inbox.address()["url"]
        self.inbox.heard(self.devices.ids()[0], self.inbox.address()["n"])
        self.outside = False
        self.tunnel.now.process.terminate()
        self.tunnel.now.process.wait(10)
        await self.tunnel.step()
        new = self.inbox.address()["url"]
        self.assertNotEqual(old, new)
        for _ in range(3):
            self.skew += 60
            await self.tunnel.step()
        self.assertEqual((self.messages, self.tunnel.seen, self.inbox.address()["url"]), ([], False, new))
        self.outside = True
        self.skew += 60
        await self.tunnel.step()
        self.assertEqual((len(self.messages), self.tunnel.seen, self.inbox.address()["url"]), (1, True, new))
        self.skew += 60
        await self.tunnel.step()
        self.assertEqual(self.asked.count(new), 4, "通了就不再一直問")

    async def test_an_address_that_never_works_is_given_up(self):
        self.outside = False
        await self.tunnel.step()
        first = self.inbox.address()["url"]
        self.skew += self.tunnel.reach_within + 1
        await self.tunnel.step()
        self.assertNotEqual(self.inbox.address()["url"], first)
        self.assertFalse(self.tunnel.seen)

    async def test_message_that_did_not_go_out_is_tried_again(self):
        await self.tunnel.step()
        self.phone()
        await self.kill()
        await self.tunnel.step()
        self.deliver = False
        await self.later(31)
        self.deliver = True
        await self.later(5)
        self.assertEqual(len(self.messages), 1)

    async def said_during(self, hours):
        """每 10 分鐘看一次，回第幾分鐘又說了一次。前兩次整個走一遍（通道死了會重開），之後只看要不要說，不然要跑好幾分鐘。"""
        out = []
        for turn in range(round(hours * 6)):
            before = len(self.messages)
            self.skew += 600
            await (self.tunnel.step() if turn < 2 else self.tunnel._tell())
            out += [round(self.skew / 60)] * (len(self.messages) - before)
        return out

    async def lost(self):
        """有一支手機沒收到新網址，剛說過第一次。之後的時間從這裡算。"""
        await self.tunnel.step()
        phone = self.phone()
        await self.kill()
        await self.tunnel.step()
        self.skew = 0.0
        self.inbox.clock = lambda: 1_800_000_000 + self.skew
        self.tunnel.up_since -= 60
        await self.tunnel.step()
        self.assertEqual(len(self.messages), 1)
        return phone

    async def test_a_phone_that_does_not_come_back_is_told_again_until_it_does(self):
        phone = await self.lost()
        self.assertEqual(await self.said_during(43), [30, 120, 360, 18 * 60, 30 * 60, 42 * 60])
        self.assertEqual(self.read(phone, self.messages[-1], 1), {"url": self.tunnel.now.url, "n": 2})
        self.inbox.heard(phone["id"], 2)
        self.assertEqual(await self.said_during(24), [])
        self.assertEqual(self.inbox.waits(), {}, "下次換網址從頭算")

    async def test_a_restart_goes_on_counting_and_says_a_new_address_at_once(self):
        await self.lost()
        self.assertEqual(await self.said_during(3), [30, 120])
        self.tunnel, before = self.make(), self.tunnel.now   # bridge 重開：同一條通道
        await self.tunnel.adopt()
        self.assertEqual(self.tunnel.now.pid, before.pid)
        self.assertEqual(await self.said_during(4), [360])
        os.kill(before.pid, 9)                               # 整台重開：網址換了，舊的那則沒用了，馬上說；下一次照原本的時間
        self.skew += 60
        self.tunnel = self.make()
        self.assertEqual(await self.said_during(12), [7 * 60 + 1 + 20, 18 * 60 + 1], "第一次看先開新的，第二次看通了就說")

    async def test_off_for_two_days_says_it_once_not_all_it_missed(self):
        await self.lost()
        self.skew += 50 * 3600
        self.assertEqual(await self.said_during(5), [50 * 60 + 10, 54 * 60])

    async def test_an_unpaired_phone_is_not_waited_for(self):
        phone = await self.lost()
        self.devices.remove(phone["id"])
        self.inbox.keep_only(self.devices.ids())
        self.assertEqual((await self.said_during(3), self.inbox.waits()), ([], {}))

    async def move(self):
        """整台重開：網址換了。"""
        os.kill(self.tunnel.now.pid, 9)
        self.skew += 60
        self.tunnel = self.make()

    async def test_a_week_away_stops_it_and_a_new_address_starts_over(self):
        phone = await self.lost()
        said = await self.said_during(24 * 8)
        self.assertEqual((len(said), said[-1]), (16, 162 * 60), "30 分、2 小時、6 小時、每 12 小時，滿 7 天就停")
        self.assertEqual(await self.said_during(24 * 20), [])
        again, before = self.make(), len(self.messages)      # 重開 bridge 也不會又開始
        await again.adopt()
        self.tunnel = again
        self.assertEqual((await self.said_during(24), len(self.messages)), ([], before))
        await self.move()
        start = self.skew / 60
        self.assertEqual([at - start for at in await self.said_during(8)], [20, 50, 140, 380])
        self.inbox.heard(phone["id"], 3)
        await self.move()
        start = self.skew / 60
        self.assertEqual([at - start for at in await self.said_during(3)], [20, 50, 140], "接回來過：下次從頭算")

    async def test_a_phone_given_up_on_does_not_slow_down_or_bother_for_another(self):
        await self.lost()                                    # 舊手機
        old = self.devices.ids()[0]
        self.devices.start_pairing([self.inbox.address()["url"]])
        new = self.devices.finish_pairing("install-2", "新手機")
        self.inbox.join(new["id"])
        self.assertEqual(await self.said_during(3), [30, 120], "只為舊的那支")
        await self.move()
        start = self.skew / 60
        self.assertEqual([at - start for at in await self.said_during(3)], [20, 50, 140, 180],
                         "新手機照自己的時間，不跟著舊的隔半天；180 是舊手機原本的 6 小時")
        self.inbox.heard(new["id"], 3)
        await self.said_during(24 * 7)
        self.assertEqual((await self.said_during(24 * 3), list(self.inbox.waits())), ([], [old]))

    async def test_phone_that_already_moved_gets_no_message(self):
        await self.tunnel.step()
        phone = self.phone()
        await self.kill()
        await self.tunnel.step()
        self.inbox.heard(phone["id"], 2)
        await self.later(31)
        self.assertEqual(self.messages, [])

    async def test_planned_change_keeps_the_old_one_until_the_phone_knows(self):
        await self.tunnel.step()
        phone, old = self.phone(), self.tunnel.now
        self.assertTrue(await self.tunnel.replace())
        await self.later(60)
        self.assertIsNone(old.process.poll())
        self.assertEqual(self.messages, [])
        self.inbox.heard(phone["id"], 2)
        await self.later(1)
        self.assertIsNotNone(old.process.poll())
        await self.later(60)
        self.assertEqual(self.messages, [])

    async def test_planned_change_with_a_sleeping_phone_ends_with_a_link(self):
        await self.tunnel.step()
        self.phone()
        old = self.tunnel.now
        await self.tunnel.replace()
        await self.later(601)
        self.assertIsNotNone(old.process.poll())
        self.assertEqual(len(self.messages), 1)

    async def test_short_network_drop_keeps_the_same_address(self):
        await self.tunnel.step()
        pipe = self.tunnel.now
        down = self.folder / f"down-{pipe.pid}"
        down.touch()
        await self.tunnel.step()
        await self.later(60)
        down.unlink()
        await self.later(5)
        self.assertEqual((self.tunnel.now, self.inbox.address()["n"], self.tunnel.bad_since), (pipe, 1, None))
        down.touch()
        await self.tunnel.step()
        await self.later(121)
        self.assertIsNotNone(pipe.process.poll())
        self.assertEqual(self.inbox.address()["n"], 2)

    async def test_failed_start_keeps_trying_slower(self):
        (self.folder / "broken").touch()
        await self.tunnel.step()
        self.assertIsNone(self.tunnel.now)
        self.assertEqual(self.tunnel.wait, 60)
        (self.folder / "broken").unlink()
        await self.later(1)
        self.assertIsNone(self.tunnel.now)
        await self.later(31)
        self.assertEqual(self.inbox.address()["n"], 1)

    async def test_never_touches_another_tunnel(self):
        other_port = free_port()
        for target in (f"http://127.0.0.1:{self.port}1", "http://127.0.0.1:18791"):  # 埠號開頭一樣的、LINE 那條
            other = subprocess.Popen([str(self.exe), str(FAKE), "tunnel", "--url", target, "--metrics",
                                      f"127.0.0.1:{other_port}"], creationflags=HIDE)
            try:
                await self.tunnel.step()
                self.assertIn(self.tunnel.now.pid, await self.tunnel._mine())
                await self.tunnel.stop()
                self.assertIsNone(other.poll())
                again = self.make()
                await again.adopt()
                self.assertIsNone(other.poll())
                self.assertIsNone(again.now)
            finally:
                other.kill()
                other.wait()

    async def test_run_survives_a_failed_look_and_leaves_the_tunnel_up_when_cancelled(self):
        real, calls = quick_tunnel.command_lines, []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired("powershell", 60)
            return real()
        with mock.patch.object(quick_tunnel, "command_lines", flaky):
            task = asyncio.create_task(self.tunnel.run())
            for _ in range(400):
                if self.tunnel.now:
                    break
                await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertIsNone(self.tunnel.now.process.poll())
        self.assertEqual(self.inbox.address()["n"], 1)

    async def test_leftovers_are_closed_and_only_one_is_adopted(self):
        await self.tunnel.step()
        first = self.tunnel.now
        await self.tunnel.replace()
        second = self.tunnel.now
        again = self.make()
        await again.adopt()
        self.assertEqual(again.now.pid, second.pid)
        self.assertIsNotNone(first.process.wait(5))


class OnDiscord(unittest.IsolatedAsyncioTestCase):
    """換網址那則在 Discord 怎麼放（app.app_new_address）：假的 Discord，什麼都沒送出去。"""
    OWNER, HIM, ROOM = "U_owner", "123456789012345678", "111"
    LINK = "小星 App 的連線換了網址：\nhttps://a.trycloudflare.com/app/v1/open#abc.def\n說明"

    def setUp(self):
        import app  # noqa: PLC0415 - 只有這幾題要整個 bridge
        self.app, self.db = app, sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.addCleanup(app.DISCORD.update, dict(app.DISCORD))
        app.DISCORD.update(http=object(), channels={"discord": app.Channel("discord", "", "t", self.OWNER, "")})
        self.posted, self.log, self.status, self.gone = [], [], 200, 204

        async def post(_self, _http, channel_id, payload):
            self.posted.append(payload)
            if self.status < 300:
                self.log.append(f"貼 {len(self.posted)}")
            return mock.Mock(status_code=self.status, json=lambda n=len(self.posted): {"id": f"90{n}"})

        async def delete(_tp, _http, channel_id, message_id):
            self.log.append(f"刪 {channel_id}/{message_id}")
            if isinstance(self.gone, Exception):
                raise self.gone
            return self.gone
        for patch in (mock.patch.object(app.transport.DiscordTransport, "post_message", post),
                      mock.patch.object(app.discord_routes, "delete_message", delete),
                      mock.patch.object(app.schedule_host, "owner", lambda *_: self.OWNER),
                      mock.patch.object(app.transport, "addresses", lambda *_: [("line", "U1", True), ("discord", self.HIM, False)]),
                      mock.patch.object(app.notify_route, "discord_target", lambda *_: self.ROOM)):
            patch.start()
            self.addCleanup(patch.stop)

    async def test_it_calls_him_after_the_link_and_the_ig_one_does_not(self):
        self.assertTrue(await self.app.app_new_address(self.db, self.LINK))
        self.assertEqual(self.posted[0], {"content": f"{self.LINK}\n<@{self.HIM}>", "allowed_mentions": {"parse": [], "users": [self.HIM]}})
        self.assertTrue(await self.app.ig_hooks(self.db, None, self.app.DISCORD["channels"])["tell"]("IG 的事 <@1>"))
        self.assertEqual(self.posted[1], {"content": "IG 的事 <@1>", "allowed_mentions": {"parse": []}})
        self.assertEqual(self.log, ["貼 1", "貼 2"], "IG 那則不碰換網址的")

    async def test_the_new_one_is_up_before_the_last_one_goes(self):
        for _ in range(3):
            await self.app.app_new_address(self.db, self.LINK)
        self.assertEqual(self.log, ["貼 1", "貼 2", "刪 111/901", "貼 3", "刪 111/902"])

    async def test_a_failed_post_keeps_the_last_one_and_a_failed_delete_is_tried_next_time(self):
        await self.app.app_new_address(self.db, self.LINK)
        self.status = 500
        self.assertFalse(await self.app.app_new_address(self.db, self.LINK))
        self.assertEqual(self.log, ["貼 1"])
        self.status, self.gone = 200, OSError("斷線")
        self.assertTrue(await self.app.app_new_address(self.db, self.LINK))
        self.gone = 404                                      # 他自己刪掉了：不再管
        await self.app.app_new_address(self.db, self.LINK)
        self.assertEqual(self.log[1:], ["貼 3", "刪 111/901", "貼 4", "刪 111/901", "刪 111/903"])
        self.assertEqual(app_inbox.Inbox(self.db).told_messages(), [["111", "904"]])


class PhoneReadsIt(unittest.TestCase):
    """手機從 Discord 的通知裡找更新連結（XlProtocol.kt 的 LINK）：找得到電腦真的會傳的，別的連結不碰。"""
    SOURCE = Path(__file__).resolve().parents[2] / "app/android/app/src/main/kotlin/app/buddy/phone/XlProtocol.kt"
    LINK = re.compile(re.search(r'LINK = Regex\("""(.+?)"""\)', SOURCE.read_text(encoding="utf-8"))[1])

    def test_every_link_in_the_real_message_is_found_whole(self):
        phones = {f"d.{n}": {"id": f"d.{n}", "name": f"手機 {n}", "key": os.urandom(32)} for n in range(3)}
        sent = []
        tunnel = app_tunnel.Tunnel(mock.Mock(**{"address.return_value": {"n": 9}, "unaware.return_value": list(phones), "told.return_value": 0, "clock.return_value": 0,
                                               "waits.return_value": {}}),
                                   phones, sent.append)
        tunnel.now = quick_tunnel.Pipe(1, 2, "https://new-words-here.trycloudflare.com")
        asyncio.run(tunnel._tell())
        found = [match[2] for match in self.LINK.finditer(sent[0])]
        self.assertEqual([app_crypto.read_address(phone["key"], phone["id"], token, 8) for phone, token in zip(phones.values(), found, strict=True)],
                         [{"url": tunnel.now.url, "n": 9}] * 3)

    def test_other_links_and_words_are_left_alone(self):
        for text in ("連線換了網址是什麼意思", "https://discord.com/open#general", "https://example.com/app/v1/open?tab=1#top",
                     "https://example.com/app/v1/openings#eyJhbGciOiJkaXIi"):
            self.assertIsNone(self.LINK.search(text), text)


if __name__ == "__main__":
    unittest.main()

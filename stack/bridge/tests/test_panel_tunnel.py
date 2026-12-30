"""手機要開設定頁時才臨時開的連線。假的 cloudflared（同 test_app1_tunnel），不開任何對外通道。"""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import panel_tunnel
from tests.test_app1_gateway import free_port

FAKE = Path(__file__).with_name("app1_fake_cloudflared.py")
HIDE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class PanelTunnelTests(unittest.IsolatedAsyncioTestCase):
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
        self.port, self.metrics, self.skew, self.minutes = free_port(), (free_port(),), 0.0, 30
        self.others = []
        self.tunnel = self.make()
        self.addAsyncCleanup(self.clean)

    def make(self, reach=None):
        async def there(_url):
            return True
        return panel_tunnel.PanelTunnel(self.port, lambda: self.minutes, reach=reach or there, metrics=self.metrics, every=0.05,
                                        command=[str(self.exe), str(FAKE)], logs=self.folder, ready_within=20, reach_every=0,
                                        clock=lambda: time.monotonic() + self.skew)

    async def clean(self):
        for _ready, pipe in await self.tunnel.left_over():
            await self.tunnel._stop(pipe)
        for process in self.others:
            process.kill()
            process.wait()

    async def test_the_link_waits_until_it_really_opens(self):
        asked = []

        async def reach(url):
            asked.append(url)
            return len(asked) == 3
        self.tunnel = self.make(reach)
        url = await self.tunnel.open()
        self.assertEqual(asked, [url] * 3)

    async def test_one_that_does_not_open_yet_is_not_given_and_the_next_press_goes_on_waiting(self):
        there = []

        async def reach(_url):
            return bool(there)
        self.tunnel = self.make(reach)
        with mock.patch.object(panel_tunnel, "REACH_S", 0.2):
            self.assertEqual(await self.tunnel.open(), "")
            first = self.tunnel.now
            self.assertEqual(await self.tunnel.open(), "")
            self.assertIs(self.tunnel.now, first, "不重開：重開又是新網址，從頭等")
            self.skew += self.tunnel.reach_within + 1
            there.append(1)
            self.assertEqual(await self.tunnel.open(), first.url, "隔很久才再按，但已經通了：照給")

    async def test_one_that_never_opens_is_replaced(self):
        seen = []

        async def reach(url):
            seen.append(url)
            return url != seen[0]
        self.tunnel = self.make(reach)
        with mock.patch.object(panel_tunnel, "REACH_S", 0.2):
            self.assertEqual(await self.tunnel.open(), "")
            old = self.tunnel.now
            self.skew += self.tunnel.reach_within + 1
            url = await self.tunnel.open()
        self.assertEqual((url, bool(url), len(await self.running())), (self.tunnel.now.url, True, 1))
        self.assertNotEqual(url, old.url)

    async def test_it_is_not_closed_while_he_is_waiting(self):
        there = []

        async def reach(_url):
            return bool(there)
        self.tunnel = self.make(reach)
        waiting = asyncio.create_task(self.tunnel.open())
        while self.tunnel.now is None:
            await asyncio.sleep(0.02)
        self.skew += 13 * 60
        self.minutes = 10
        await asyncio.sleep(0.2)
        await self.tunnel.step()
        there.append(1)
        self.assertEqual(await waiting, self.tunnel.now.url)

    async def test_dying_while_he_waits_says_so_at_once(self):
        async def reach(_url):
            return False
        self.tunnel = self.make(reach)
        waiting = asyncio.create_task(self.tunnel.open())
        while self.tunnel.now is None:
            await asyncio.sleep(0.02)
        self.tunnel.now.process.kill()
        self.tunnel.now.process.wait()
        await self.tunnel.step()
        self.assertEqual(await asyncio.wait_for(waiting, 5), "")

    async def running(self):
        return set(await self.tunnel._mine())

    def other(self, *args):
        process = subprocess.Popen([str(self.exe), str(FAKE), *args], creationflags=HIDE)
        self.others.append(process)
        return process

    async def test_nothing_runs_until_it_is_asked_for(self):
        await self.tunnel.step()
        self.assertEqual(((await self.running()), self.tunnel.now), (set(), None))

    async def test_two_presses_give_one_tunnel_and_the_same_link(self):
        first, second = await asyncio.gather(self.tunnel.open(), self.tunnel.open())
        self.assertTrue(first.startswith("https://fake-"))
        self.assertEqual((first, len((await self.running()))), (second, 1))
        self.assertEqual(await self.tunnel.open(), first)

    async def test_closes_only_after_nobody_used_it_long_enough(self):
        await self.tunnel.open()
        self.skew += 29 * 60
        await self.tunnel.step()
        self.assertEqual(len((await self.running())), 1)
        self.tunnel.touch()                      # 有人在用：重新算
        self.skew += 29 * 60
        await self.tunnel.step()
        self.assertEqual(len((await self.running())), 1)
        self.skew += 60
        await self.tunnel.step()
        self.assertEqual(((await self.running()), self.tunnel.now), (set(), None))

    async def test_the_setting_is_read_each_time(self):
        await self.tunnel.open()
        self.skew, self.minutes = 11 * 60, 10
        await self.tunnel.step()
        self.assertEqual((await self.running()), set())

    async def test_restart_takes_over_the_one_it_left(self):
        url = await self.tunnel.open()
        again = self.make()
        await again.step()
        self.assertEqual((again.now.pid, len((await self.running()))), (self.tunnel.now.pid, 1))
        self.assertEqual(await again.open(), url)
        self.skew += 31 * 60                     # 接手後照樣會自己關，不留孤兒
        await again.step()
        self.assertEqual((await self.running()), set())

    async def test_restart_closes_one_that_no_longer_answers(self):
        await self.tunnel.open()
        (self.folder / f"down-{self.tunnel.now.pid}").touch()
        again = self.make()
        await again.step()
        self.assertEqual((again.now, (await self.running())), (None, set()))

    async def test_only_this_bridge_port_is_touched(self):
        """App 那條、別人的、埠只是開頭一樣的，一律不碰；沒有 metrics 的舊 LINE 那條（同一個埠）收掉。"""
        app_side = self.other("tunnel", "--url", "http://127.0.0.1:15954", "--metrics", f"127.0.0.1:{free_port()}")
        longer = self.other("tunnel", "--url", f"http://127.0.0.1:{self.port}1", "--metrics", f"127.0.0.1:{free_port()}")
        named = self.other("tunnel", "run", "home", "--metrics", f"127.0.0.1:{free_port()}")
        old = subprocess.Popen([str(self.exe), "-c", "import time; time.sleep(60)", "tunnel", "--url",
                                f"http://127.0.0.1:{self.port}"], creationflags=HIDE)
        self.others.append(old)
        await self.tunnel.step()
        self.assertIsNotNone(old.wait(10))
        await self.tunnel.open()
        self.skew += 31 * 60
        await self.tunnel.step()
        for process in (app_side, longer, named):
            self.assertIsNone(process.poll())

    async def test_cannot_open_says_so_and_a_later_press_works(self):
        (self.folder / "broken").touch()
        with mock.patch.dict(panel_tunnel.RUN, {"tunnel": self.tunnel}):
            self.assertEqual(await panel_tunnel.open_base(), "")
            self.assertEqual((panel_tunnel.state(), (await self.running())), ("failed", set()))
            (self.folder / "broken").unlink()
            self.assertTrue(await panel_tunnel.open_base())
            self.assertEqual(panel_tunnel.state(), "open")

    async def test_died_by_itself_is_not_reopened_until_pressed(self):
        first = await self.tunnel.open()
        self.tunnel.now.process.kill()
        self.tunnel.now.process.wait()
        await self.tunnel.step()
        self.assertEqual((self.tunnel.now, (await self.running())), (None, set()))
        self.assertNotEqual(await self.tunnel.open(), first)

    async def test_no_link_or_key_in_the_log(self):
        with self.assertLogs("buddy", "DEBUG") as logs:
            url = await self.tunnel.open()
            self.skew += 31 * 60
            await self.tunnel.step()
        self.assertNotIn(url.removeprefix("https://"), "\n".join(logs.output))


class WhoManages(unittest.IsolatedAsyncioTestCase):
    async def test_a_bridge_without_the_port_never_manages_tunnels(self):
        """測試、評測另外起的 bridge 沒有 PANEL_TUNNEL_PORT：不看也不關任何 cloudflared。"""
        with mock.patch.dict(os.environ), mock.patch.dict(panel_tunnel.RUN):
            os.environ.pop(panel_tunnel.ENV, None)
            self.assertIsNone(panel_tunnel.start(lambda: 30))
            self.assertEqual((await panel_tunnel.open_base(), panel_tunnel.state()), ("", "off"))
            panel_tunnel.touch()

    async def test_the_real_bridge_gets_the_port_and_children_do_not(self):
        with mock.patch.dict(os.environ, {panel_tunnel.ENV: "18791"}), mock.patch.dict(panel_tunnel.RUN), \
                mock.patch.object(panel_tunnel.PanelTunnel, "run", mock.AsyncMock()):
            await panel_tunnel.start(lambda: 30)
            self.assertEqual(panel_tunnel.RUN["tunnel"].target, "http://127.0.0.1:18791")
            self.assertNotIn(panel_tunnel.ENV, os.environ)
        script = (Path(__file__).resolve().parents[3] / "Line.ps1").read_text(encoding="utf-8-sig")
        self.assertIn('$env:PANEL_TUNNEL_PORT = "$port"', script)


if __name__ == "__main__":
    unittest.main()

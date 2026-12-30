"""winjob：開子行程的那支程式被強制停掉，子行程也要跟著結束。"""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import social_feed
import winjob

BRIDGE = Path(winjob.__file__).resolve().parent
CHILD = "import time; time.sleep(120)"
PARENT = f"""
import subprocess, sys, time
sys.path.insert(0, {str(BRIDGE)!r})
import winjob
child = subprocess.Popen([sys.executable, "-c", {CHILD!r}])
job = winjob.tie(child) if sys.argv[1] == "tie" else None
print(child.pid, flush=True)
time.sleep(120)
"""


def alive(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, errors="replace",
                         creationflags=0x08000000, check=False).stdout
    return str(pid) in out


@unittest.skipUnless(os.name == "nt", "Windows only")
class TieTest(unittest.TestCase):
    def _child_after_parent_is_killed(self, how):
        parent = subprocess.Popen([sys.executable, "-c", PARENT, how], stdout=subprocess.PIPE, text=True,
                                  creationflags=0x08000000)
        self.addCleanup(parent.stdout.close)
        pid = int(parent.stdout.readline())
        self.addCleanup(subprocess.run, ["taskkill", "/PID", str(pid), "/F"], capture_output=True,
                        creationflags=0x08000000, check=False)
        self.assertTrue(alive(pid))
        parent.kill()  # 只停父程式，不帶 /T：和部署時強制停橋接一樣
        parent.wait(10)
        for _ in range(50):
            if not alive(pid):
                return False
            time.sleep(0.1)
        return True

    def test_child_dies_with_a_killed_parent(self):
        self.assertFalse(self._child_after_parent_is_killed("tie"))

    def test_without_the_tie_it_would_stay(self):
        self.assertTrue(self._child_after_parent_is_killed("plain"))


class SocialBrowserTest(unittest.IsolatedAsyncioTestCase):
    async def _start(self, tie):
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = 0
        browser = social_feed.ReadOnlyBrowser(exe="x.exe", profile=self.enterContext(__import__("tempfile").TemporaryDirectory()))
        with mock.patch.object(social_feed, "_spawn", return_value=proc), mock.patch.object(winjob, "tie", tie):
            with self.assertRaisesRegex(RuntimeError, "browser exited"):
                await browser.start(timeout=1)
        return browser, proc

    async def test_browser_is_tied_to_the_bridge(self):
        tie = mock.Mock(return_value="job")
        browser, proc = await self._start(tie)
        tie.assert_called_once_with(proc)
        self.assertEqual(browser.job, "job")

    async def test_a_failed_tie_does_not_stop_the_browse(self):
        with self.assertLogs(social_feed.LOG, "WARNING"):
            await self._start(mock.Mock(side_effect=RuntimeError("no job")))


if __name__ == "__main__":
    unittest.main()

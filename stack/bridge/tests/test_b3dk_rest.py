"""

1. 閒時醒來（Host.wake）在跑時，/health 原本看不到（不算 inflight／queue），redeploy 會當成閒置。
   - xl_host.health() 多帶 waking（0／1）和 waking_age_s；
   - xl_host_health.ps1 Get-XlHostBusy（redeploy 用）把 waking>0 算忙。
   起真的 xl-host（make_server、假大腦、系統挑空埠、token 放系統暫存區），用真的 PowerShell 打。
   **不跑 redeploy**：只讀 redeploy.ps1 的文字確認它用的是同一個 Get-XlHostBusy。
2. finish_error：xl_turn 記 host.flag("finish_error") → /health alert → 看門狗 log 記 `(alert:finish_error)`，
   原本只記 log。改成照現有的「健康警示」通知，不開新推播通道；
   同一種 6 小時只講一次，設定頁「健康警示」關掉就不講。
"""
import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_care  # noqa: E402
import xl_host  # noqa: E402

HEALTH_PS1 = BRIDGE / "xl_host_health.ps1"
REDEPLOY_PS1 = next((p / "dev" / "tools" / "redeploy.ps1" for p in Path(__file__).resolve().parents
                     if (p / "dev" / "tools" / "redeploy.ps1").exists()), Path("redeploy.ps1"))
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")

HARNESS = r"""
$ErrorActionPreference = 'Stop'
. $env:KF_HELPER
$probe = Get-XlHostHealth ([int]$env:KF_PORT) $env:KF_TOKEN 5
$busy = if ($probe.status -eq 'ok') { Get-XlHostBusy $probe.health } else { $null }
[Console]::Out.Write((ConvertTo-Json -InputObject ([pscustomobject]@{ status = [string]$probe.status; busy = $busy }) -Compress))
"""


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Waking:
    """讓真的 Host.wake() 卡在「生成中」：brain.run 換成等事件的假函式（不叫任何大腦）。"""

    def __init__(self, host):
        self.host, self.entered, self.release = host, threading.Event(), threading.Event()
        self.thread = None

    def __enter__(self):
        def slow_turn(turn):
            self.entered.set()
            self.release.wait(30)
            return {"ok": True, "text": "看完了"}
        self.patch = mock.patch.object(self.host.brain, "run", slow_turn)
        self.patch.start()
        self.thread = threading.Thread(target=self.host.wake, args=({"wake_id": "w-test"},), daemon=True)
        self.thread.start()
        assert self.entered.wait(10), "wake 沒進到生成中"
        return self

    def __exit__(self, *exc):
        self.release.set()
        self.thread.join(10)
        self.patch.stop()


class HealthWakingTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.host = xl_host.Host(xl_host.EchoBrain(fn=lambda turn: "好"), clock=self.clock)
        self.addCleanup(self.host.stop)

    def test_idle_host_reports_not_waking(self):
        body = self.host.health()
        self.assertEqual(body["waking"], 0)
        self.assertIsNone(body["waking_age_s"])

    def test_wake_in_progress_shows_in_health_with_age(self):
        with Waking(self.host):
            self.clock.now += 42
            body = self.host.health()
            self.assertEqual(body["waking"], 1)
            self.assertEqual(body["waking_age_s"], 42.0)
            self.assertEqual(body["inflight"], 0)  # 舊欄位看不到它，這就是 redeploy 漏掉的那段
        after = self.host.health()  # 反例：醒完就歸零，不會一直卡著「忙」
        self.assertEqual((after["waking"], after["waking_age_s"]), (0, None))

    def test_wake_that_raises_still_clears_waking(self):
        with mock.patch.object(self.host.brain, "run", side_effect=RuntimeError("brain down")):
            self.assertFalse(self.host.wake({"wake_id": "w-boom"})["ok"])  # 大腦失敗：照實回報，不往外丟
        self.assertEqual(self.host.health()["waking"], 0)
        with mock.patch.object(self.host, "_idle_usage", side_effect=RuntimeError("ledger down")):
            with self.assertRaises(RuntimeError):
                self.host.wake({"wake_id": "w-boom2"})
        self.assertEqual(self.host.health()["waking"], 0)

    def test_second_wake_rejected_as_busy_does_not_clear_the_first(self):
        with Waking(self.host):
            self.assertTrue(self.host.wake({"wake_id": "w-2"})["busy"])
            self.assertEqual(self.host.health()["waking"], 1)


@unittest.skipUnless(POWERSHELL and os.name == "nt", "needs Windows PowerShell")
class RedeployBusyTests(unittest.TestCase):
    """redeploy 的忙碌判斷（Get-XlHostBusy）打真的 xl-host。"""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="b3dk-busy-")
        self.token_path = os.path.join(self.folder, "host-token.txt")
        self.token = xl_host.load_or_create_token(self.token_path)
        self.harness = os.path.join(self.folder, "harness.ps1")
        with open(self.harness, "w", encoding="utf-8-sig") as handle:
            handle.write(HARNESS)
        self.clock = Clock()
        self.host = xl_host.Host(xl_host.EchoBrain(fn=lambda turn: "好"), clock=self.clock)
        self.server = xl_host.make_server(self.host, self.token, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.host.stop()
        shutil.rmtree(self.folder, ignore_errors=True)

    def probe(self):
        env = dict(os.environ, KF_HELPER=str(HEALTH_PS1), KF_PORT=str(self.port), KF_TOKEN=self.token_path)
        done = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", self.harness], env=env, capture_output=True, timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out, err = done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")
        self.assertNotIn(self.token, out + err)
        self.assertEqual(done.returncode, 0, err)
        return json.loads(out)

    def test_generating_idle_wake_is_not_idle(self):
        """假的「生成中」：閒時醒來卡在大腦那一輪 → redeploy 判「不閒置」。"""
        with Waking(self.host):
            got = self.probe()
        self.assertEqual(got["status"], "ok")
        self.assertIn("waking=1", got["busy"])
        self.assertIn("inflight=0", got["busy"])

    def test_counter_examples_not_busy(self):
        """不誤擋：醒過（stats 有 idle_wakes）、醒完、被拒的第二次醒來都不算忙。"""
        self.host.stats["idle_wakes"] = 5
        self.host.stats["finish_error"] = 1
        with Waking(self.host):
            pass
        got = self.probe()
        self.assertEqual(got["status"], "ok")
        self.assertIsNone(got["busy"])

    def test_old_host_without_waking_field_still_works(self):
        """部署順序：xl-host 還是舊版（/health 沒有 waking）時，判斷照舊、不出錯。"""
        with mock.patch.object(xl_host.Host, "health", lambda self: {"ok": True, "queue": 0, "inflight": 0,
                                                                      "pending": 0, "sending": 0}):
            self.assertIsNone(self.probe()["busy"])


class RedeployWiringTests(unittest.TestCase):
    def test_helper_counts_waking(self):
        text = HEALTH_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("'waking'", text)
        self.assertEqual(HEALTH_PS1.read_bytes()[:3], b"\xef\xbb\xbf")

    @unittest.skipUnless(REDEPLOY_PS1.exists(), "redeploy.ps1 不在這台")
    def test_redeploy_uses_the_shared_busy_check(self):
        """只讀文字，不執行 redeploy。"""
        text = REDEPLOY_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("xl_host_health.ps1", text)
        self.assertIn("Get-XlHostBusy", text)

# ---------- finish_error 警示 ----------
OWNER = "U-owner"


def write_log(folder, lines):
    path = os.path.join(folder, "watchdog.log")
    with open(path, "w", encoding="utf-8") as handle:
        for line in lines:
            handle.write(line + "\n")
    return path


def stamp(now, minutes_ago):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now.timestamp() - minutes_ago * 60))


BASE = "wsl=Running search=OK bridge=OK dsh=OK action=none xlhost=OK"


class FinishErrorAlertTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="b3dk-fe-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        line_care.init(self.db)
        self.sent = []

        async def notice(owner, text):
            self.sent.append((owner, text))
        self.care = SimpleNamespace(db=self.db, owner=lambda: OWNER, notice=notice)
        self.now = datetime.now()

    def check(self, lines):
        path = write_log(self.folder, lines)
        with mock.patch.object(line_care, "WATCHDOG_LOG", path):
            asyncio.run(line_care.Care.xlhost_alert(self.care, self.now))
        return self.sent

    def test_finish_error_in_watchdog_log_raises_a_notice(self):
        sent = self.check([f"{stamp(self.now, 3)} {BASE} xlhost-health=ok(alert:finish_error)"])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], OWNER)
        self.assertIn("finish_error", sent[0][1])

    def test_same_alert_only_once_in_six_hours(self):
        line = f"{stamp(self.now, 3)} {BASE} xlhost-health=ok(alert:finish_error)"
        self.check([line])
        self.check([line, f"{stamp(self.now, 1)} {BASE} xlhost-health=ok(alert:finish_error)"])
        self.assertEqual(len(self.sent), 1)

    def test_counter_examples_no_notice(self):
        """不該叫的：只有 ok、alert 是一小時前的、別的欄位剛好有 finish_error 字樣、看門狗沒授權／沒開。"""
        lines = [f"{stamp(self.now, 3)} {BASE} xlhost-health=ok",
                 f"{stamp(self.now, 70)} {BASE} xlhost-health=ok(alert:finish_error)",
                 f"{stamp(self.now, 2)} {BASE} note=finish_error xlhost-health=unauthorized",
                 f"{stamp(self.now, 1)} {BASE} xlhost-health=no-health"]
        self.assertEqual(self.check(lines), [])

    def test_health_switch_off_means_no_notice(self):
        with self.db:
            self.db.execute("INSERT INTO care_settings VALUES ('line', ?, 'health', 0)", (OWNER,))
        self.assertEqual(self.check([f"{stamp(self.now, 3)} {BASE} xlhost-health=ok(alert:finish_error)"]), [])

    def test_missing_log_is_quiet(self):
        with mock.patch.object(line_care, "WATCHDOG_LOG", os.path.join(self.folder, "none.log")):
            asyncio.run(line_care.Care.xlhost_alert(self.care, self.now))
        self.assertEqual(self.sent, [])

    def test_health_tick_runs_the_finish_error_check(self):
        """接線：Care.health 每輪會跑到這個檢查（不新開推播通道，走同一個 notice）。"""
        import inspect  # noqa: PLC0415
        self.assertIn("self.xlhost_alert(now)", inspect.getsource(line_care.Care.health))


if __name__ == "__main__":
    unittest.main()

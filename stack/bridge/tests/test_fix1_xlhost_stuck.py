"""

- LineWatchdog.ps1 Invoke-XlHostStuckCheck：/health stuck=true 連兩輪才停那個程序；24 小時最多 3 次；
  alert（例如 finish_error）只記不停；/health 連不上不動；連得上但兩輪都不回也停。
- 真的函式用 PowerShell parser 從 LineWatchdog.ps1 拿出來跑，Invoke-RestMethod／Stop-Process 換成假的；
  不停任何真的程序，狀態檔放系統暫存區，做完就刪。
假的 Invoke-RestMethod 要收到
  Authorization header 才回。起真的 xl-host 的整合測試在 test_xlhost_health.py。
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WATCHDOG_PS1 = ROOT / "LineWatchdog.ps1"
HEALTH_PS1 = ROOT / "stack" / "bridge" / "xl_host_health.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")

HARNESS = r"""
$ErrorActionPreference = 'Stop'
$text = [IO.File]::ReadAllText($env:K5_PS1, [Text.Encoding]::UTF8)
$ast = [System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$null, [ref]$null)
$wanted = @('Read-XlHostRepair', 'Save-XlHostRepair', 'Invoke-XlHostStuckCheck')
$found = $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)
foreach ($definition in $found) {
    if ($definition.Name -in $wanted) { . ([scriptblock]::Create($definition.Extent.Text)) }
}
. $env:K5_HELPER
$xlHostStuckStrikes = 2
$xlHostStuckMax = 3
$xlHostHungWaitSec = 20
$script:round = $null
$script:stopped = @()
function Invoke-RestMethod {
    param($Uri, $TimeoutSec, $Headers, $ErrorAction)
    if (-not $Headers -or -not ([string]$Headers.Authorization).StartsWith('Bearer ')) { throw 'no auth header' }
    if ($null -eq $script:round) {
        throw (New-Object System.Net.WebException('refused', [System.Net.WebExceptionStatus]::ConnectFailure))
    }
    if ($script:round.hang -gt $TimeoutSec) {
        throw (New-Object System.Net.WebException('slow', [System.Net.WebExceptionStatus]::Timeout))
    }
    return $script:round
}
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) $script:stopped += $Id }
$out = @()
foreach ($item in (ConvertFrom-Json $env:K5_ROUNDS)) {
    $script:round = if ($item.none) { $null } else { $item }
    $script:stopped = @()
    $step = Invoke-XlHostStuckCheck 15950 $env:K5_STATE { @([pscustomobject]@{ ProcessId = 4242 }) } $env:K5_TOKEN
    $out += [pscustomobject]@{ step = [string]$step; stopped = ($script:stopped -join ',') }
}
[Console]::Out.Write((ConvertTo-Json -InputObject @($out) -Compress))
"""

OK = {"ok": True, "inflight": 0, "stuck": False}
STUCK = {"ok": True, "inflight": 1, "inflight_age_s": 1200, "stuck": True, "alert": ["stuck"]}
NONE = {"none": True}
HUNG = {"hang": 9999}            # 連得上，永遠不回
SLOW = dict(OK, hang=12)         # 電腦忙：5 秒回不來，20 秒內回得來


@unittest.skipUnless(POWERSHELL and os.name == "nt", "needs Windows PowerShell")
class StuckCheck(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="kifix1-xlhost-")
        self.state = os.path.join(self.folder, "xl-host-repair.json")
        self.harness = os.path.join(self.folder, "harness.ps1")
        with open(self.harness, "w", encoding="utf-8-sig") as handle:
            handle.write(HARNESS)
        self.token = os.path.join(self.folder, "host-token.txt")
        with open(self.token, "w", encoding="utf-8") as handle:
            handle.write("t" * 40 + "\n")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def rounds(self, *rounds):
        env = dict(os.environ, K5_PS1=str(WATCHDOG_PS1), K5_STATE=self.state, K5_ROUNDS=json.dumps(list(rounds)),
                   K5_HELPER=str(HEALTH_PS1), K5_TOKEN=self.token)
        done = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", self.harness], env=env, capture_output=True, timeout=90,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        return [(item["step"], item["stopped"]) for item in json.loads(done.stdout.decode("utf-8"))]

    def test_stuck_twice_stops_the_process(self):
        self.assertEqual(self.rounds(STUCK, STUCK), [("stuck", ""), ("stuck-stopped", "4242")])

    def test_one_stuck_round_then_recovered_does_nothing(self):
        self.assertEqual(self.rounds(STUCK, OK, STUCK), [("stuck", ""), ("ok", ""), ("stuck", "")])

    def test_at_most_three_stops_a_day(self):
        got = self.rounds(*([STUCK] * 8))
        self.assertEqual([s for _step, s in got if s], ["4242"] * 3)
        self.assertEqual(got[-1][0], "stuck-capped")

    def test_alert_is_logged_but_not_stopped(self):
        self.assertEqual(self.rounds(dict(OK, alert=["finish_error"])), [("ok(alert:finish_error)", "")])

    def test_no_health_answer_is_left_alone(self):
        self.assertEqual(self.rounds(NONE, NONE, NONE), [("no-health", "")] * 3)

    def test_never_answering_twice_stops_the_process(self):
        """只記 timeout 的話，卡住了會一直沒人救。"""
        self.assertEqual(self.rounds(HUNG, HUNG), [("stuck(timeout)", ""), ("stuck-stopped(timeout)", "4242")])

    def test_slow_computer_is_not_mistaken_for_hung(self):
        self.assertEqual(self.rounds(SLOW, SLOW, SLOW), [("ok", "")] * 3)

    def test_one_silent_round_then_recovered_does_nothing(self):
        self.assertEqual(self.rounds(HUNG, OK, HUNG), [("stuck(timeout)", ""), ("ok", ""), ("stuck(timeout)", "")])

    def test_hung_shares_the_daily_cap(self):
        got = self.rounds(*([HUNG] * 8))
        self.assertEqual([s for _step, s in got if s], ["4242"] * 3)
        self.assertEqual(got[-1][0], "stuck-capped(timeout)")


class Wiring(unittest.TestCase):
    def test_watchdog_checks_health_before_starting(self):
        text = WATCHDOG_PS1.read_text(encoding="utf-8-sig")
        body = text[text.index("$xlHostResult = Start-XlHostIfEnabled") - 1200:text.index("$xlHostResult = Start-XlHostIfEnabled")]
        self.assertIn("Invoke-XlHostStuckCheck $xlHostPort", body)
        self.assertIn("$xlHostTokenPath", body)  # 要帶 token 檔
        # 停 xl-host 只在卡住檢查和 Line.ps1 叫它停的時候（-XlHost Stop）；自己跑的那一輪照舊只起不停
        self.assertEqual(text.count("Stop-Process -Id $proc.ProcessId"), 2)
        self.assertNotIn("Stop-XlHost", text[text.index("$runLock = "):])
        self.assertIn("xlhost-health=", text)

    def test_watchdog_keeps_bom(self):
        self.assertEqual(WATCHDOG_PS1.read_bytes()[:3], b"\xef\xbb\xbf")  # 含中文的 .ps1 要有 BOM


if __name__ == "__main__":
    unittest.main()

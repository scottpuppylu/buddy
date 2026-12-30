"""AutoStart restarts a bridge that holds port 18791 but whose /health is not ok.

Run (in stack/bridge): python -m unittest discover -s tests -p "test_j2_autostart_repair.py"

Stub test: the real Repair-Bridge / Invoke-BridgeCheck functions are taken from Line.ps1 by the
PowerShell parser and run with stand-ins for Get-NetTCPConnection, Invoke-RestMethod, Get-Listener,
Stop-Bridge and Start-Bridge. Nothing is stopped or started, no port is opened, and the counter file
lives in a temp folder that is removed afterwards.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LINE_PS1 = Path(os.environ.get("J2_LINE_PS1") or ROOT / "Line.ps1")
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")

HARNESS = r"""
$ErrorActionPreference = 'Stop'
$text = [IO.File]::ReadAllText($env:J2_LINE_PS1, [Text.Encoding]::UTF8)
$ast = [System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$null, [ref]$null)
$wanted = @('Test-BridgeOk', 'Get-BridgeBusy', 'Read-BridgeRepair', 'Save-BridgeRepair', 'Repair-Bridge', 'Invoke-BridgeCheck')
$found = $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)
foreach ($definition in $found) {
    if ($definition.Name -in $wanted) { . ([scriptblock]::Create($definition.Extent.Text)) }
}
$port = 18791
$address = 'http://stub.invalid'
$bridgeRepairState = $env:J2_STATE
$bridgeRepairStrikes = 2
$bridgeRepairStrikeMinutes = 16
$bridgeRepairCooldownMinutes = 30
$bridgeBusyMaxSeconds = 1200  # the "she is replying" cases are in test_livefix_watchdog_busy.py
$script:round = $null
$script:calls = @()
function Get-NetTCPConnection { if ($script:round.listen) { return @{ OwningProcess = 1 } } }
function Invoke-RestMethod { if ($script:round.health) { return @{ status = 'ok' } }; throw 'health 503' }
function Get-Listener {
    if (-not $script:round.listen) { return }
    if ($script:round.other) { throw 'Port 18791 is used by another process.' }
    return @{ ProcessId = 1 }
}
function Stop-Bridge { $script:calls += 'stop' }
function Start-Bridge { $script:calls += 'start' }
function Write-Warning { }
$out = @()
foreach ($item in (ConvertFrom-Json $env:J2_ROUNDS)) {
    $script:round = $item
    $script:calls = @()
    $step = Invoke-BridgeCheck
    $out += [pscustomobject]@{ step = [string]$step; calls = ($script:calls -join ',') }
}
[Console]::Out.Write((ConvertTo-Json -InputObject @($out) -Compress))
"""

BAD = {"listen": True, "health": False}
OK = {"listen": True, "health": True}
FREE = {"listen": False, "health": False}
OTHER = {"listen": True, "health": False, "other": True}


@unittest.skipUnless(POWERSHELL and os.name == "nt", "needs Windows PowerShell")
class AutoStartRepairTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="j2-autostart-")
        self.state = os.path.join(self.folder, "bridge-repair.json")
        self.harness = os.path.join(self.folder, "harness.ps1")
        with open(self.harness, "w", encoding="utf-8-sig") as handle:
            handle.write(HARNESS)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def rounds(self, *rounds):
        env = dict(os.environ, J2_LINE_PS1=str(LINE_PS1), J2_STATE=self.state, J2_ROUNDS=json.dumps(list(rounds)))
        done = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", self.harness], env=env, capture_output=True, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        return [(item["step"], item["calls"]) for item in json.loads(done.stdout.decode("utf-8"))]

    def test_autostart_uses_the_check(self):
        text = LINE_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("Invoke-AutoStart }", text[text.index("'AutoStart' {"):])
        self.assertIn("Invoke-BridgeCheck", text[text.index("function Invoke-AutoStart"):text.index("switch ($Action)")])
        self.assertIn("$bridgeRepairStrikes = 2", text)
        self.assertIn("$bridgeRepairCooldownMinutes = 30", text)

    def test_free_port_starts_the_bridge(self):
        self.assertEqual(self.rounds(FREE), [("started", "start")])

    def test_healthy_bridge_is_left_alone(self):
        self.assertEqual(self.rounds(OK, OK), [("ok", ""), ("ok", "")])

    def test_two_bad_rounds_restart_then_cooldown(self):
        self.assertEqual(self.rounds(BAD, BAD, BAD, BAD), [
            ("wait", ""),             # one bad /health is not enough (slow or still starting)
            ("restarted", "stop,start"),
            ("wait", ""),             # the counter starts again after a restart
            ("cooldown", ""),         # and a second restart waits for the cooldown
        ])

    def test_recovery_resets_the_counter(self):
        self.assertEqual(self.rounds(BAD, OK, BAD), [("wait", ""), ("ok", ""), ("wait", "")])

    def test_other_program_on_the_port_is_never_stopped(self):
        steps = self.rounds(OTHER, OTHER, OTHER)
        self.assertEqual([calls for _, calls in steps], ["", "", ""])
        self.assertTrue(all(step.startswith("not repaired") for step, _ in steps), steps)

    def test_old_repair_is_past_the_cooldown(self):
        long_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        with open(self.state, "w", encoding="utf-8") as handle:
            json.dump({"strikes": 1, "last": long_ago}, handle)
        self.assertEqual(self.rounds(BAD), [("restarted", "stop,start")])

    def test_a_bad_round_from_long_ago_is_not_in_a_row(self):
        # 沒有每 15 分鐘的檢查幫忙歸零了，所以很久以前那一次不算連續；剛剛那一次才算
        for minutes, want in ((60, ("wait", "")), (5, ("restarted", "stop,start"))):
            with open(self.state, "w", encoding="utf-8") as handle:
                json.dump({"strikes": 1, "last": "", "at": int(time.time()) - minutes * 60}, handle)
            self.assertEqual(self.rounds(BAD), [want], minutes)


if __name__ == "__main__":
    unittest.main()

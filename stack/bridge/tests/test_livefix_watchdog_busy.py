"""the watchdog does not restart the bridge while she is replying.

- /health 503 ("Worker stopped") now carries running_job_age_s and restart_wait_s (panel setting
  dlv_restart_wait, minutes; 0 = do not wait). The 200 body is unchanged.
- Line.ps1 Repair-Bridge: a bad /health that still answers with a running reply younger than the limit
  returns "busy" and does not restart; the round still counts, so the restart comes right after she is
  done. Past the limit it restarts as before. No answer at all (timeout): exactly the old behaviour.
- LineWatchdog.ps1 writes running=Ns into watchdog.log while a reply runs.

Only fakes: the real Repair-Bridge is taken from Line.ps1 by the PowerShell parser and run with stand-ins
for Stop-Bridge / Start-Bridge / Get-Listener; one test points it at a fake /health on a free loopback
port (a thread in this process). Nothing is stopped or started; temp files are removed.
"""

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_deliver  # noqa: E402
from test_line_lanes import CHANNEL, add_job, make_db  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
LINE_PS1 = ROOT / "Line.ps1"
WATCHDOG_PS1 = ROOT / "LineWatchdog.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")


class Done:
    def done(self):
        return True


class HealthBodyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db, self.path = make_db()

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def request(self, workers):
        state = types.SimpleNamespace(workers=workers, db=self.db, channels={"line": CHANNEL}, dsh=None)
        return types.SimpleNamespace(app=types.SimpleNamespace(state=state))

    async def test_503_carries_running_age_and_wait(self):
        add_job(self.db, "old", "正在回的那一則", age=90)
        with self.db:
            self.db.execute("UPDATE jobs SET status='running' WHERE event_id='old'")
        response = await app.health(self.request([Done()]))
        self.assertEqual(response.status_code, 503)
        body = json.loads(response.body)
        self.assertEqual(body["detail"], "Worker stopped")
        self.assertGreaterEqual(body["running_job_age_s"], 89)
        self.assertEqual(body["restart_wait_s"], 1200)  # default 20 minutes
        self.assertNotIn("正在回", response.body.decode("utf-8"))  # numbers only, no content

    async def test_503_without_running_reply_has_no_age(self):
        body = json.loads((await app.health(self.request([Done()]))).body)
        self.assertNotIn("running_job_age_s", body)
        self.assertEqual(body["restart_wait_s"], 1200)

    async def test_panel_setting_changes_the_wait(self):
        owner = app.line_owner(self.db, CHANNEL)
        self.assertEqual(line_deliver.set_option(self.db, owner, "restart_wait", "0"),
                         "重開服務前最多等她回完幾分鐘（0＝不等）：0。")
        body = json.loads((await app.health(self.request([Done()]))).body)
        self.assertEqual(body["restart_wait_s"], 0)

    async def test_200_body_unchanged(self):
        body = await app.health(self.request([]))
        self.assertEqual(body["status"], "ok")
        self.assertNotIn("restart_wait_s", body)

    def test_default_matches_existing_timeouts(self):
        # 20 min must cover the longest DSH task (deep research, 900 s) plus the answer wait (240 s).
        self.assertIn('"DSH_LINE_TASK_MAX_SECONDS", "900"', (BRIDGE / "dsh_service.py").read_text(encoding="utf-8"))
        self.assertGreaterEqual(line_deliver.RESTART_WAIT_DEFAULT, 900 + 240)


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
if ($env:J2_ADDRESS) { $address = $env:J2_ADDRESS }
$bridgeRepairState = $env:J2_STATE
$bridgeRepairStrikes = 2
$bridgeRepairStrikeMinutes = 16
$bridgeRepairCooldownMinutes = 30
$bridgeBusyMaxSeconds = 1200
$script:round = $null
$script:calls = @()
function Get-NetTCPConnection { return @{ OwningProcess = 1 } }
if (-not $env:J2_ADDRESS) {
    function Invoke-RestMethod {
        if ($script:round.health) { return @{ status = 'ok' } }
        if ($null -eq $script:round.body) { throw 'The operation has timed out.' }
        $record = [System.Management.Automation.ErrorRecord]::new([Exception]::new('(503) Server Unavailable'),
            'WebException', 'InvalidOperation', $null)
        $record.ErrorDetails = [System.Management.Automation.ErrorDetails]::new((ConvertTo-Json $script:round.body -Compress))
        throw $record
    }
}
function Get-Listener { return @{ ProcessId = 1 } }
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


def bad(running=None, wait=None):
    body = {"detail": "Worker stopped"}
    if running is not None:
        body["running_job_age_s"] = running
    if wait is not None:
        body["restart_wait_s"] = wait
    return {"health": False, "body": body}


OK = {"health": True}
TIMEOUT = {"health": False}  # /health did not answer at all: no body


@unittest.skipUnless(POWERSHELL and os.name == "nt", "needs Windows PowerShell")
class RepairBusyTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="livefix-busy-")
        self.state = os.path.join(self.folder, "bridge-repair.json")
        self.harness = os.path.join(self.folder, "harness.ps1")
        with open(self.harness, "w", encoding="utf-8-sig") as handle:
            handle.write(HARNESS)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def rounds(self, *rounds, address=None):
        env = dict(os.environ, J2_LINE_PS1=str(LINE_PS1), J2_STATE=self.state, J2_ROUNDS=json.dumps(list(rounds)))
        env.pop("J2_ADDRESS", None)
        if address:
            env["J2_ADDRESS"] = address
        done = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", self.harness], env=env, capture_output=True, timeout=90,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        return [(item["step"].split(" ")[0], item["calls"]) for item in json.loads(done.stdout.decode("utf-8"))]

    def test_replying_bridge_waits_then_restarts_when_done(self):
        self.assertEqual(self.rounds(bad(60, 1200), bad(360, 1200), bad(660, 1200), bad()), [
            ("busy", ""), ("busy", ""), ("busy", ""),  # she is replying: no restart, however many bad rounds
            ("restarted", "stop,start"),               # reply gone, bad rounds already counted: restart now
        ])

    def test_stuck_reply_past_the_limit_is_restarted(self):
        self.assertEqual(self.rounds(bad(1100, 1200), bad(1400, 1200)), [("busy", ""), ("restarted", "stop,start")])

    def test_limit_from_health_body(self):
        self.assertEqual(self.rounds(bad(400, 300), bad(500, 300)), [("wait", ""), ("restarted", "stop,start")])
        self.assertEqual(self.rounds(bad(5, 0)), [("wait", "")])  # 0 = do not wait (old behaviour)

    def test_old_bridge_without_wait_field_uses_default(self):
        self.assertEqual(self.rounds(bad(1000), bad(1300)), [("busy", ""), ("restarted", "stop,start")])

    def test_no_answer_is_handled_as_before(self):
        self.assertEqual(self.rounds(TIMEOUT, TIMEOUT), [("wait", ""), ("restarted", "stop,start")])
        self.assertEqual(self.rounds(OK), [("ok", "")])

    def test_cooldown_still_applies_after_busy(self):
        self.assertEqual(self.rounds(bad(), bad(), bad(30, 1200), bad(), bad()), [
            ("wait", ""), ("restarted", "stop,start"), ("busy", ""), ("cooldown", ""), ("cooldown", "")])

    def test_real_invoke_restmethod_reads_the_503_body(self):
        """Not stubbed: Windows PowerShell's own Invoke-RestMethod against a fake 503 /health."""
        bodies = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                data = json.dumps(bodies.pop(0)).encode()
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            bodies[:] = [bad(120, 1200)["body"], bad(None, 1200)["body"]]
            address = f"http://127.0.0.1:{server.server_address[1]}"
            self.assertEqual(self.rounds({}, {}, address=address), [("busy", ""), ("restarted", "stop,start")])
        finally:
            server.shutdown()
            server.server_close()


class WatchdogLogTest(unittest.TestCase):
    def test_watchdog_reads_running_age_and_logs_it(self):
        text = WATCHDOG_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("running_job_age_s", text)
        self.assertIn("ErrorDetails", text)  # the 503 body too
        self.assertIn("' running={0}s'", text)
        line = text[text.index("$line = '{0} bridge={1}"):]
        self.assertIn("if ($null -ne $script:bridgeRunning)", line.splitlines()[2])

    def test_line_ps1_keeps_the_old_limits(self):
        text = LINE_PS1.read_text(encoding="utf-8-sig")
        self.assertIn("$bridgeRepairStrikes = 2", text)
        self.assertIn("$bridgeRepairCooldownMinutes = 30", text)
        self.assertIn("$bridgeBusyMaxSeconds = 1200", text)


if __name__ == "__main__":
    unittest.main()

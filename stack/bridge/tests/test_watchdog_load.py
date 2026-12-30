"""電腦滿載時看門狗不誤判、bridge 先起來、bridge 的優先順序高於一般程式。

電腦滿載時會這樣：`wsl -l --running` 15 秒沒回被記成 Stopped；AutoStart 的 180 秒全花在等 DSH 回 /health，
還沒輪到 bridge 就被砍。PowerShell 只跑從腳本取出來的函式（替身），不碰真的程序、服務、WSL。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WATCHDOG = ROOT / "LineWatchdog.ps1"
LINE = ROOT / "Line.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

LOAD = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:KI_PS1, [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    if ($f.Name -in ($env:KI_FUNCS -split ',')) { . ([scriptblock]::Create($f.Extent.Text)) }
}
$case = ConvertFrom-Json $env:KI_CASE
$folder = $env:KI_DIR
$script:calls = @()
"""

WAIT = LOAD + r"""
$root = $folder; $lineOutLog = 'o'; $lineErrLog = 'e'
$autoStartStepPath = Join-Path $folder 'step.txt'
$autoStartTimeoutSeconds = 180
$autoStartMaxSeconds = 420
$script:now = [datetime]'2026-12-18T19:17:46'
$script:t0 = $script:now
function Get-Date { return $script:now }
function Start-Sleep { param($Seconds) $script:now = $script:now.AddSeconds($Seconds)
    $age = ($script:now - $script:t0).TotalSeconds
    foreach ($s in $case.steps) { if ($age -ge $s.at -and $script:calls -notcontains $s.name) {
        $script:calls += $s.name; [IO.File]::WriteAllText($autoStartStepPath, $s.name) } } }
function Start-Process { param($FilePath, $ArgumentList, $WindowStyle, $RedirectStandardOutput, $RedirectStandardError, [switch]$PassThru)
    $p = [pscustomobject]@{ Id = 4242 }
    $p | Add-Member ScriptProperty HasExited { (($script:now - $script:t0).TotalSeconds) -ge $case.done }
    return $p }
function Stop-Process { param($Id, [switch]$Force, $ErrorAction) $script:calls += ('stop ' + $Id) }
if ($case.stale) { [IO.File]::WriteAllText($autoStartStepPath, [string]$case.stale) }
$result = Start-AutoStartAndWait
[Console]::Out.Write((ConvertTo-Json @{ result = $result; seconds = ($script:now - $script:t0).TotalSeconds; calls = @($script:calls) } -Compress))
"""

ORDER = LOAD + r"""
$runtime = $folder
$autoStartStep = Join-Path $folder 'step.txt'
function Invoke-BridgeCheck { $script:calls += 'bridge'; if ($case.bad -contains 'bridge') { throw 'bridge slow' }; return 'started' }
function Start-DshService { $script:calls += 'dsh'; if ($case.bad -contains 'dsh') { throw 'dsh slow' } }
function Write-Warning { }
Invoke-AutoStart
[Console]::Out.Write((ConvertTo-Json @{ calls = @($script:calls) } -Compress))
"""

DSH = LOAD + r"""
$dshPython = $env:KI_PS1; $dshService = $env:KI_PS1; $dshRoot = $folder; $dshPort = 18792
$serviceWaitSeconds = 30
$script:now = [datetime]'2026-12-18T19:17:46'
$script:t0 = $script:now
function Get-Date { return $script:now }
function Start-Sleep { param($Milliseconds, $Seconds) $script:now = $script:now.AddMilliseconds($Milliseconds) }
function Test-DshService { $script:now = $script:now.AddSeconds(3); return $null }  # 滿載：每次都等滿 3 秒
function Get-NetTCPConnection { if ($case.listening) { return @{ OwningProcess = 1 } } }
function Invoke-WithDshKey { $script:calls += 'launch' }
$err = ''
try { Start-DshService } catch { $err = $_.Exception.Message }
[Console]::Out.Write((ConvertTo-Json @{ calls = @($script:calls); seconds = ($script:now - $script:t0).TotalSeconds; error = $err } -Compress))
"""


@unittest.skipUnless(POWERSHELL and os.name == "nt", "needs Windows PowerShell")
class ScriptTests(unittest.TestCase):
    def ps(self, harness, script, functions, case):
        folder = tempfile.mkdtemp(prefix="ki071-")
        self.addCleanup(shutil.rmtree, folder, True)
        path = Path(folder) / "h.ps1"
        path.write_text(harness, encoding="utf-8-sig")
        done = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
            capture_output=True, timeout=300, creationflags=NO_WINDOW,
            env=dict(os.environ, KI_PS1=str(script), KI_FUNCS=",".join(functions), KI_DIR=folder, KI_CASE=json.dumps(case)))
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        return json.loads(done.stdout.decode("utf-8"))

    def wait(self, **case):
        return self.ps(WAIT, WATCHDOG, ["Start-AutoStartAndWait"], {"steps": [], "done": 9999, **case})

    def test_progress_extends_the_limit(self):
        out = self.wait(steps=[{"at": 2, "name": "bridge"}, {"at": 90, "name": "dsh"}, {"at": 240, "name": "webhook"}], done=300)
        self.assertEqual(out["result"], "done")

    def test_no_progress_stops_at_180(self):
        out = self.wait(steps=[{"at": 2, "name": "bridge"}])
        self.assertEqual(out["result"], "timeout")
        self.assertLessEqual(out["seconds"], 186)
        self.assertEqual(out["calls"][-1], "stop 4242")
        self.assertLessEqual(self.wait(stale="webhook old")["seconds"], 182)  # 上一輪留下的進度不算進度

    def test_hard_cap_even_with_progress(self):
        out = self.wait(steps=[{"at": 100 * i, "name": f"s{i}"} for i in range(1, 20)])
        self.assertEqual(out["result"], "timeout")
        self.assertLessEqual(out["seconds"], 422)

    def test_bridge_comes_first_and_one_bad_step_does_not_stop_the_rest(self):
        for bad in ([], ["bridge"], ["dsh"], ["bridge", "dsh"]):
            out = self.ps(ORDER, LINE, ["Invoke-AutoStart", "Set-AutoStartStep"], {"bad": bad})
            self.assertEqual(out["calls"], ["bridge", "dsh"], bad)

    def test_waiting_for_dsh_is_bounded_by_the_clock(self):
        out = self.ps(DSH, LINE, ["Get-InstallProblem", "Assert-Environment", "Start-DshService", "Test-PortListening"], {"listening": False})
        self.assertEqual(out["calls"], ["launch"])
        self.assertLessEqual(out["seconds"], 40)  # 以前 60 次 × 3.5 秒＝210 秒

    def test_a_slow_dsh_that_holds_the_port_is_not_started_twice(self):
        out = self.ps(DSH, LINE, ["Get-InstallProblem", "Assert-Environment", "Start-DshService", "Test-PortListening"], {"listening": True})
        self.assertEqual(out["calls"], [])
        self.assertIn("18792", out["error"])


class TextTests(unittest.TestCase):
    def test_bridge_start_does_not_wait_for_dsh(self):
        text = LINE.read_text(encoding="utf-8-sig")
        start = text[text.index("function Start-Bridge {"):]
        self.assertNotIn("Start-Dsh", start[:start.index("\n}")])
        run = text[text.index("    'Run' {"):text.index("    'Status' {")]
        self.assertNotIn("Start-Dsh", run)
        self.assertIn("$env:BRIDGE_PRIORITY = 'above_normal'", run)

    def test_limits_fit_inside_the_scheduled_task_limit(self):
        text = WATCHDOG.read_text(encoding="utf-8-sig")
        self.assertIn("$autoStartTimeoutSeconds = 180", text)
        self.assertIn("$autoStartMaxSeconds = 420", text)  # 排程工作 10 分鐘上限，前後的檢查最多約 2 分鐘

    def test_host_checks_wait_longer_but_stay_inside_the_task_limit(self):
        text = WATCHDOG.read_text(encoding="utf-8-sig")
        self.assertEqual(text.count("$check.WaitForExit((Get-HostCheckWait))"), 1)
        body = re.search(r"function Get-HostCheckWait \{.*?\n\}", text, re.S).group(0)
        code = ("$hostCheckWaitMs = 90000; " + body + "; (0, 420000, 500000, 700000 | % { "
                "$scriptClock = [pscustomobject]@{ElapsedMilliseconds = $_}; Get-HostCheckWait }) -join ','")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", code], text=True, capture_output=True,
                             timeout=300, creationflags=NO_WINDOW)
        self.assertEqual(out.stdout.strip(), "90000,90000,40000,30000", out.stderr)


@unittest.skipUnless(os.name == "nt", "Windows priority classes")
class PriorityTests(unittest.TestCase):
    # 先照一般優先載入、再自己降到 below_normal（工作排程器開出來的那一級）：一開始就低一級的話，CPU 滿載時連 Python 都載不完
    CODE = ("import proc_priority as P, os, subprocess, sys; k = P._kernel32(); me = k.GetCurrentProcess(); "
            "k.SetPriorityClass(me, 0x4000); before = P.current(); done = P.apply(); now = P.current(); "
            "k.SetPriorityClass(me, 0x8000 if done else 0x20); "
            "kid = subprocess.run([sys.executable, '-c', 'import proc_priority as P; print(P.current())'], "
            "capture_output=True, text=True, creationflags=0x08000000).stdout.strip(); "
            "print(before, done, now, kid, os.environ.get('BRIDGE_PRIORITY'))")

    def run_code(self, value):
        env = {k: v for k, v in os.environ.items() if k != "BRIDGE_PRIORITY"}
        if value is not None:
            env["BRIDGE_PRIORITY"] = value
        out = subprocess.run([sys.executable, "-c", self.CODE], cwd=str(ROOT / "stack" / "bridge"), env=env, text=True,
                             capture_output=True, timeout=240, creationflags=subprocess.NORMAL_PRIORITY_CLASS | NO_WINDOW)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.split()

    def test_below_normal_start_becomes_above_normal_and_children_do_not(self):
        self.assertEqual(self.run_code("above_normal"), ["below_normal", "True", "above_normal", "normal", "None"])

    def test_memory_and_disk_priority_come_back_to_normal_and_are_inherited(self):
        text = WATCHDOG.read_text(encoding="utf-8-sig")
        self.assertRegex(text, r"if \(-not \$DryRun\) \{ try \{ Set-NormalResourcePriority \} catch")
        body = re.search(r"function Set-NormalResourcePriority \{.*?\[XlPrio\]::Set\(2, 5\).*?\n\}", text.replace("\r\n", "\n"), re.S).group(0)
        kid = ("import ctypes; n = ctypes.WinDLL('ntdll'); n.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_int, "
               "ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]; v = [ctypes.c_uint(), ctypes.c_uint()]; "
               "[n.NtQueryInformationProcess(-1, c, ctypes.byref(x), 4, None) for c, x in zip((33, 39), v)]; print(*[x.value for x in v], sep=',')")
        code = (body + "\nSet-NormalResourcePriority; [XlPrio]::Set(1, 2) | Out-Null; [XlPrio]::Get(); "
                "Set-NormalResourcePriority; [XlPrio]::Get(); & $env:KID_PY -c $env:KID_CODE")
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "prio.ps1"
            script.write_text(code, encoding="utf-8-sig")
            out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], text=True,
                                 capture_output=True, timeout=300, creationflags=NO_WINDOW,
                                 env={**os.environ, "KID_PY": sys.executable, "KID_CODE": kid})
        self.assertEqual(out.stdout.split(), ["1,2", "2,5", "2,5"], out.stderr)

    def test_without_the_switch_nothing_changes(self):
        self.assertEqual(self.run_code(None)[:3], ["below_normal", "False", "below_normal"])  # 沒開開關就不拉高
        self.assertEqual(self.run_code("realtime")[:3], ["below_normal", "False", "below_normal"])  # 認得的是 above_normal


if __name__ == "__main__":
    unittest.main()

"""Line.ps1、LineWatchdog.ps1、stack/setup/first_start.ps1：開、停、重開只動自己這個資料夾的；一行指令開到聊天頁。

跑的是真的腳本（複製到暫存資料夾），起程序、停程序、查程序、連網、問金鑰全部是替身：程序清單是假的，不會碰到這台電腦上真的在跑的。
資料夾名字故意有中文和空格，另一份的名字只差最後幾個字。
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
KEY = "sk-ant-api03-FAKE" + "x" * 40
BRIDGE, DSH, HOST = 18791, 18792, 15950
LISTS = ("requirements.txt", "requirements-engine.txt", "requirements-build.txt", "downloads.json")

# 安裝程式的替身：叫了幾次記下來；case 的 setup 是 fail 就照真的那樣印原因、回 1，不然把環境和「裝好了」那張放好
SETUP = r"""param([switch]$FromStart)
Note "SETUP $FromStart"
Write-Host '1/5 看這台電腦'
if ($W.setup -eq 'fail') { Write-Host '沒有裝完：連不到下載套件的網站（pypi.org）。'; Write-Host '  怎麼辦：檢查網路後重跑。'; exit 1 }
foreach ($name in 'phone', 'dsh-line') { [IO.File]::WriteAllText("$PSScriptRoot\runtime\$name\.venv\Scripts\python.exe", 'fake') }
. "$PSScriptRoot\stack\setup\state.ps1"
[IO.File]::WriteAllText((Get-InstallFile $PSScriptRoot), (Get-InstallHash $PSScriptRoot))
exit 0
"""

STUBS = r"""param([string]$Script, [string]$Case)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$global:W = [IO.File]::ReadAllText($Case) | ConvertFrom-Json
$global:Procs = [Collections.ArrayList]@($W.procs)
$global:Calls = [Collections.ArrayList]@()
$global:NextId = 9000
$global:Typed = [Collections.Queue]@($W.typed)
$global:Filled = $W.filled
function global:Flat($v) { if ($v -is [array]) { ($v | ForEach-Object { Flat $_ }) -join ' ' } elseif ($v -is [Collections.IDictionary]) { ($v.Keys | Sort-Object | ForEach-Object { "$_=$(Flat $v[$_])" }) -join ';' } else { "$v" } }
function global:Note([string]$Text) { $null = $global:Calls.Add($Text) }
function global:Add-Proc($Name, $Cmd, $Port, $Parent) { $global:NextId++; $null = $global:Procs.Add([pscustomobject]@{ ProcessId = $global:NextId; ParentProcessId = $Parent; Name = $Name; CommandLine = $Cmd; Port = $Port }); $global:NextId }
function global:Remove-Proc([int]$Id) {
    # 殺掉虛擬環境的 python.exe，真的那個也會跟著走；反過來也是
    $one = @($global:Procs | Where-Object { $_.ProcessId -eq $Id })[0]
    if (-not $one) { return }
    $global:Procs.Remove($one)
    foreach ($kid in @($global:Procs | Where-Object { $_.ParentProcessId -eq $Id })) { Remove-Proc $kid.ProcessId }
    $up = @($global:Procs | Where-Object { $_.ProcessId -eq $one.ParentProcessId })[0]
    if ($up -and $up.Name -eq $one.Name) { Remove-Proc $up.ProcessId }
}
function global:Get-CimInstance { param($Class, $Filter)
    @($global:Procs | Where-Object { $p = $_; @($Filter -split ' OR ' | Where-Object { $_ -eq "Name='$($p.Name)'" -or $_ -eq "ProcessId=$($p.ProcessId)" }).Count }) }
function global:Get-NetTCPConnection { param($LocalAddress, $LocalPort, $State)
    foreach ($p in $global:Procs) { if ($p.Port -eq $LocalPort) { return [pscustomobject]@{ OwningProcess = $p.ProcessId } } } }
function global:Stop-Process { param($Id, [switch]$Force) Note "STOP $Id"; Remove-Proc $Id }
function global:Wait-Process { }
function global:Start-Sleep { }
function global:Start-Process { param($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle, $RedirectStandardOutput, $RedirectStandardError, [switch]$PassThru)
    $line = Flat $ArgumentList
    $keys = @('DSH_LINE_OB_ANTHROPIC_KEY', 'DSH_LINE_OB_DEEPSEEK_KEY' | Where-Object { [Environment]::GetEnvironmentVariable($_) }) -join ','
    Note "START $(Split-Path -Leaf $FilePath) $line KEYS<$keys> $WindowStyle"
    $folder = Split-Path -Parent $Script
    $code = 0
    if ($line -match '--check') { $code = [int]$W.check }
    elseif ($line -match '-Action Run') { $a = Add-Proc 'python.exe' "`"$folder\runtime\phone\.venv\Scripts\python.exe`" -m uvicorn app:app --host 127.0.0.1 --port 18791 --no-access-log" 0 1; $null = Add-Proc 'python.exe' '"C:\Python311\python.exe" -m uvicorn app:app --host 127.0.0.1 --port 18791 --no-access-log' 18791 $a }
    elseif ($line -match 'dsh_service') { $a = Add-Proc 'python.exe' "`"$FilePath`" $line" 0 1; $b = Add-Proc 'python.exe' "`"C:\Python311\python.exe`" $line" 18792 $a
        $null = Add-Proc 'deepseek-harness-sdk-runtime-win-x64.exe' "x.exe --profile sdk --patch `"$folder\runtime\dsh-onebrain\main\profiles\main\patch.yml`"" 0 $b }
    elseif ($line -match 'xl_host') { $a = Add-Proc 'pythonw.exe' "`"$FilePath`" $line" 0 1; $null = Add-Proc 'pythonw.exe' "`"C:\Python311\pythonw.exe`" $line" 15950 $a }
    $o = [pscustomobject]@{ Id = 4242; HasExited = $false; ExitCode = $code; Handle = 1 }
    $o | Add-Member ScriptMethod WaitForExit { param($ms) $true } -Force
    if ($PassThru) { $o } }
function global:Invoke-RestMethod { param($Uri, $Method, $Headers, $ContentType, $Body, $TimeoutSec)
    $port = if ("$Uri" -match '127\.0\.0\.1:(\d+)') { [int]$Matches[1] } else { 0 }
    if (-not $port) { Note "ASK $Uri"; if ($W.reject -and $global:Rejected -lt $W.reject) { $global:Rejected++; throw 'no network' }; return }
    $who = @($global:Procs | Where-Object { $_.Port -eq $port })[0]
    if (-not $who) { throw 'refused' }
    if ("$Uri" -match '/shutdown') { Note "SHUTDOWN $port"; Remove-Proc $who.ProcessId; return }  # 整個資料夾複製過去的，鑰匙一樣：誰在那個埠就關誰
    [pscustomobject]@{ status = 'ok'; ready = $true; model = 'm'; mode = 'x'; stuck = [bool]$W.stuck; alert = @() } }
function global:New-Object {
    if ("$($args[0])" -eq 'System.Net.Sockets.TcpClient') {
        $o = [pscustomobject]@{ Connected = $false }
        $o | Add-Member ScriptMethod BeginConnect { param($h, $p, $a, $b) $this.Connected = [bool]@($global:Procs | Where-Object { $_.Port -eq $p }).Count; [pscustomobject]@{ AsyncWaitHandle = ([pscustomobject]@{} | Add-Member ScriptMethod WaitOne { param($ms) $true } -PassThru) } }
        $o | Add-Member ScriptMethod Close { }
        return $o }
    if ($args.Count -gt 1) { Microsoft.PowerShell.Utility\New-Object $args[0] @($args | Select-Object -Skip 1) } else { Microsoft.PowerShell.Utility\New-Object $args[0] } }
function global:Read-Host { param($Prompt, [switch]$AsSecureString) Write-Host "$Prompt"
    $said = if ($global:Typed.Count) { "$($global:Typed.Dequeue())" } else { '' }
    if (-not $AsSecureString) { return $said }
    if ($said) { ConvertTo-SecureString $said -AsPlainText -Force } else { [Security.SecureString]::new() } }
function global:Fake-Python { Note "PYTHON $(Flat $args)"
    $global:LASTEXITCODE = 0
    if ($args -contains 'check') { $global:LASTEXITCODE = [int](-not $global:Filled) }
    elseif ($args -contains 'first') { if ($W.closed) { $global:LASTEXITCODE = 3 } else { $global:Filled = $true } } }
$argv = @($W.args | Where-Object { $_ })
$out = ''
try { if ($Script -match 'Watchdog') { & $Script @argv | Out-Null } else { & $Script @argv } } catch { "THROW $($_.Exception.Message)" }
$code = $LASTEXITCODE
[IO.File]::WriteAllText("$Case.out", (ConvertTo-Json -Depth 5 @{ procs = @($global:Procs); calls = @($global:Calls); code = $code }))
"""


def shell(*args, **more):
    return subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", *map(str, args)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=0x08000000, **more)


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="start65_")
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        (self.base / "stubs.ps1").write_text(STUBS, encoding="utf-8-sig")
        self.other = self.base / "夥伴 一號 2"

    def make(self, pages=False, flag=True, installed=True):
        """一份裝好的資料夾：真的腳本、假的環境。pages：有沒有第一次設定頁和聊天頁。"""
        root = self.base / "夥伴 一號"
        for name in ("runtime/phone/.venv/Scripts", "runtime/dsh-line/.venv/Scripts", "runtime/xl-host", "stack/bridge", "stack/setup"):
            (root / name).mkdir(parents=True)
        for name in ("Line.ps1", "LineWatchdog.ps1", "stack/setup/first_start.ps1"):
            text = (ROOT / name).read_text(encoding="utf-8-sig")
            (root / name).write_text(text.replace("& $python ", "& Fake-Python "), encoding="utf-8-sig", newline="")
        shutil.copy(ROOT / "stack/bridge/xl_host_health.ps1", root / "stack/bridge")
        for name in ("runtime/phone/.venv/Scripts/python.exe", "runtime/phone/.venv/Scripts/pythonw.exe", "runtime/dsh-line/.venv/Scripts/python.exe",
                     "stack/bridge/dsh_service.py", "stack/bridge/xl_host.py"):
            (root / name).write_text("fake")
        (root / "runtime/dsh-line/pipe-token.txt").write_text("t" * 40)
        (root / "runtime/xl-host/host-token.txt").write_text("h" * 40)
        if pages:
            (root / "stack/personas").mkdir()
            (root / "setup.ps1").write_text(SETUP, encoding="utf-8-sig")
            for name in ("state.ps1", *LISTS):
                shutil.copy(ROOT / "stack/setup" / name, root / "stack/setup")
            if installed:
                self.mark(root)
            else:
                for name in ("phone", "dsh-line"):
                    (root / "runtime" / name / ".venv/Scripts/python.exe").unlink()
        if flag:
            (root / "runtime/xl-host/enabled.flag").write_text("")
        return root

    def mark(self, root):
        """setup.ps1 裝完留下的那一張（雜湊在這裡另外算一次，兩邊寫的要一樣）。"""
        texts = [(root / "stack/setup" / name).read_bytes().decode("utf-8").replace("\r", "") for name in LISTS]
        (root / "runtime/setup-ok.txt").write_text(hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest())

    def service(self, root, start, ports=(BRIDGE, DSH, HOST), slash=False):
        """一整份在跑的樣子：主程式、引擎服務、引擎、聊天服務，每個都是「虛擬環境的 python → 真的 python」兩層。"""
        rows, n = [], start

        def two(name, exe, rest, port):
            nonlocal n
            for cmd, parent, listen in ((f'"{exe}" {rest}', 1, 0), (f'"C:\\Python311\\{name}" {rest}', n, port)):
                rows.append({"ProcessId": n if parent == 1 else n + 1, "ParentProcessId": parent, "Name": name, "CommandLine": cmd, "Port": listen})
            n += 2
        fix = (lambda text: text.replace("\\", "/").upper()) if slash else str
        two("python.exe", root / "runtime/phone/.venv/Scripts/python.exe", f"-m uvicorn app:app --host 127.0.0.1 --port {ports[0]} --no-access-log", ports[0])
        two("python.exe", root / "runtime/dsh-line/.venv/Scripts/python.exe", f'"{fix(str(root / "stack/bridge/dsh_service.py"))}"', ports[1])
        rows.append({"ProcessId": n, "ParentProcessId": n - 1, "Name": "deepseek-harness-sdk-runtime-win-x64.exe", "Port": 0,
                     "CommandLine": f'"{root}\\runtime\\dsh-line\\.venv\\x.exe" --profile sdk --patch "{root}\\runtime\\dsh-onebrain\\main\\profiles\\main\\patch.yml"'})
        n += 1
        two("pythonw.exe", root / "runtime/phone/.venv/Scripts/pythonw.exe",
            f'-I -X utf8 "{root}\\stack\\bridge\\xl_host.py" --db "{root}\\runtime\\phone\\line.sqlite3" --owners-from-db --brain dsh --port {ports[2]}', ports[2])
        return rows

    def run_it(self, root, *args, script="Line.ps1", **world):
        case = self.base / "case.json"
        case.write_text(json.dumps({"args": args, "procs": [], "typed": [], "filled": True, "check": 0, **world}), encoding="utf-8")
        done = shell("-File", self.base / "stubs.ps1", "-Script", root / script, "-Case", case)
        text = done.communicate(timeout=120)[0].decode("utf-8", "replace")
        out = Path(f"{case}.out")
        if not out.exists():
            self.fail(text[-3000:])
        got = json.loads(out.read_text(encoding="utf-8"))
        out.unlink()
        got["ids"] = {p["ProcessId"] for p in got["procs"]}
        got["screen"] = text
        return got

    def key(self, root):
        """存一把假金鑰（真的用 Windows 加密存，和正式一樣）。"""
        done = subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"@{{ AnthropicKey = (ConvertTo-SecureString '{KEY}' -AsPlainText -Force) }} | Export-Clixml -LiteralPath '{root}\\runtime\\phone\\line.clixml'"], creationflags=0x08000000, timeout=60)
        self.assertEqual(done.returncode, 0)


def ids(rows):
    return {row["ProcessId"] for row in rows}


class OnlyMine(Case):
    """兩份同時在：停錯 0，自己的漏停 0。"""
    OTHER_PORTS = (28791, 28792, 25950)

    def both(self, root, slash=False):
        return self.service(root, 100, slash=slash), self.service(self.other, 200, self.OTHER_PORTS)

    def test_stop(self):
        for pages in (False, True):
            with self.subTest(pages=pages):
                root = self.make(pages)
                self.addCleanup(shutil.rmtree, root, True)
                mine, other = self.both(root)
                got = self.run_it(root, "Stop", procs=mine + other)
                self.assertEqual(got["ids"], ids(other), got["screen"])
                shutil.rmtree(root)

    def test_reload(self):
        for pages in (False, True):
            with self.subTest(pages=pages):
                root = self.make(pages)
                self.key(root)
                mine, other = self.both(root)
                got = self.run_it(root, "Reload", procs=mine + other)
                self.assertLessEqual(ids(other), got["ids"], got["screen"])
                self.assertFalse(ids(mine) & got["ids"])
                self.assertEqual(sorted(p["Port"] for p in got["procs"] if p["ProcessId"] > 9000 and p["Port"]), sorted((BRIDGE, DSH, HOST)), got["screen"])
                shutil.rmtree(root)

    def test_watchdog(self):
        root = self.make()
        (root / "runtime/xl-host/xl-host-repair.json").write_text('{"strikes":1,"stops":[]}')
        mine, other = self.both(root)
        got = self.run_it(root, script="LineWatchdog.ps1", procs=mine + other, stuck=True)
        self.assertLessEqual(ids(other), got["ids"])
        self.assertEqual(ids(mine) - got["ids"], ids(mine[-2:]), "卡住的只有自己的聊天服務")
        self.assertEqual(len([c for c in got["calls"] if c.startswith("START") and "--check" not in c]), 1)

    def test_the_other_one_holds_the_ports(self):
        """別份用著一樣的埠、連鑰匙都一樣（整個資料夾複製過去的）：一個都不停，也不去叫它關機。"""
        for pages in (False, True):
            root = self.make(pages)
            self.key(root)
            other = self.service(self.other, 200)
            for action in ("Stop", "Reload", "Start", *(("Chat", "Setup") if pages else ())):
                with self.subTest(pages=pages, action=action):
                    got = self.run_it(root, action, procs=other)
                    self.assertLessEqual(ids(other), got["ids"], got["screen"])
                    self.assertFalse([c for c in got["calls"] if c.startswith(("STOP", "SHUTDOWN"))])
                    if pages:
                        self.assertEqual(got["ids"], ids(other))
                        if action != "Stop":
                            self.assertIn("被別的程式用了", got["screen"])
                            self.assertEqual(got["code"], 1)
            got = self.run_it(root, script="LineWatchdog.ps1", procs=other, stuck=True)
            self.assertLessEqual(ids(other), got["ids"])
            shutil.rmtree(root)

    def test_same_folder_written_another_way_is_still_mine(self):
        root = self.make()
        mine, other = self.both(root, slash=True)
        self.assertEqual(self.run_it(root, "Stop", procs=mine + other)["ids"], ids(other))

    def test_things_that_look_alike_stay(self):
        root = self.make()
        exe = f'"{root}\\runtime\\dsh-line\\.venv\\x.exe"'
        alike = [
            ("deepseek-harness-sdk-runtime-win-x64.exe", f"{exe} --profile sdk --patch C:\\Temp\\lab\\main\\profiles\\main\\patch.yml"),  # 測試借用這裡的引擎
            ("deepseek-harness-sdk-runtime-win-x64.exe", f'{exe} --patch "{root}\\runtime\\dsh-onebrain-old\\patch.yml"'),
            ("python.exe", f'"C:\\Python311\\python.exe" "{root}\\stack\\bridge\\dsh_service.py.bak"'),
            ("python.exe", f'"C:\\Python311\\python.exe" "{root}\\stack\\bridge\\mylog_mcp.py"'),
            ("python.exe", '"C:\\Python311\\python.exe" dsh_service.py'),
            ("pythonw.exe", f'"C:\\Python311\\pythonw.exe" "{root}\\stack\\bridge\\xl_host.py" --brain echo --port 15999'),  # 測試開的，別的埠
        ]
        rows = [{"ProcessId": 300 + n, "ParentProcessId": 1, "Name": name, "CommandLine": cmd, "Port": 0} for n, (name, cmd) in enumerate(alike)]
        got = self.run_it(root, "Stop", procs=self.service(root, 100) + rows)
        self.assertEqual(got["ids"], ids(rows))

    def test_one_that_is_still_starting_is_stopped_too(self):
        root = self.make()
        mine = self.service(root, 100)
        for row in mine:
            row["Port"] = 0
        self.assertEqual(self.run_it(root, "Stop", procs=mine)["ids"], set())


class OneXlHost(Case):
    def test_no_flag_no_chat_service(self):
        root = self.make(flag=False)
        for action in ("Start", "Reload"):
            got = self.run_it(root, action)
            self.assertFalse([c for c in got["calls"] if "xl_host" in c], action)

    def test_line_and_watchdog_start_it_the_same_way(self):
        root = self.make()
        line = [c for c in self.run_it(root, "Start")["calls"] if "xl_host" in c]
        dog = [c for c in self.run_it(root, script="LineWatchdog.ps1", procs=self.service(root, 100)[:5])["calls"] if "xl_host" in c]
        self.assertEqual(len(line), 2)
        self.assertEqual(line, dog)
        self.assertTrue(all("Hidden" in c for c in line))

    def test_both_at_the_same_moment_start_one(self):
        """兩個真的行程一起叫：假程序清單放在檔案裡，檢查那一步故意慢。"""
        root = self.make()
        log, stub = self.base / "started.txt", self.base / "two.ps1"
        stub.write_text(r"""param($Script, $Log)
function global:Get-CimInstance { if (Test-Path -LiteralPath $Log) { @([IO.File]::ReadAllLines($Log) | Where-Object { $_ } | ForEach-Object { [pscustomobject]@{ ProcessId = 1; CommandLine = $_ } }) } }
function global:Start-Process { param($FilePath, $ArgumentList, $WindowStyle, $RedirectStandardOutput, [switch]$PassThru)
    if ("$ArgumentList" -match '--check') { Start-Sleep -Seconds 3 } else { [IO.File]::AppendAllText($Log, "$ArgumentList`n") }
    $o = [pscustomobject]@{ Id = 1; ExitCode = 0; Handle = 1 }; $o | Add-Member ScriptMethod WaitForExit { param($ms) $true } -Force; if ($PassThru) { $o } }
& $Script -XlHost Start
""", encoding="utf-8-sig")
        text = (root / "LineWatchdog.ps1").read_text(encoding="utf-8-sig")
        (root / "LineWatchdog.ps1").write_text(text.replace("$xlHostPort = 15950", "$xlHostPort = 25997"), encoding="utf-8-sig", newline="")  # 埠不查到真的那個
        runs = [shell("-File", stub, "-Script", root / "LineWatchdog.ps1", "-Log", log) for _ in range(3)]
        said = sorted(run.communicate(timeout=120)[0].decode("utf-8", "replace").strip() for run in runs)
        self.assertEqual(said, ["STARTING", "STARTING", "started"])
        self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 1)


class NoEnvironment(Case):
    def test_an_environment_made_by_hand_says_which_line_to_run_too(self):
        """自己手動裝好的環境（沒有 setup-ok.txt）照樣要開得起來，少東西時用中文講去跑哪一行。"""
        root = self.make()
        self.assertEqual(sorted(p["Port"] for p in self.run_it(root, "Start")["procs"] if p["Port"]), sorted((BRIDGE, DSH, HOST)))
        for name, part in (("phone", "主程式"), ("dsh-line", "引擎")):
            venv = root / "runtime" / name / ".venv"
            (venv / "setup-unfinished.txt").write_text("x")
            self.assertRegex(self.run_it(root, "Start")["screen"].replace("\r\n", ""), rf"{part}的 Python 環境上次沒有裝完.*setup\.ps1")
            (venv / "setup-unfinished.txt").unlink()
            (venv / "Scripts/python.exe").rename(venv / "Scripts/python.off")
            self.assertRegex(self.run_it(root, "Start")["screen"].replace("\r\n", ""), rf"找不到{part}的 Python 環境.*setup\.ps1")
            (venv / "Scripts/python.off").rename(venv / "Scripts/python.exe")


class FirstStart(Case):
    """一行指令，從沒有金鑰到聊天頁。"""
    def steps(self, got):
        return ["check" if " check " in c else "first" if " first " in c else "talk" if " talk " in c else "bridge" if "-Action Run" in c
                else "dsh" if "dsh_service" in c else "xlhost" for c in got["calls"] if c.startswith(("PYTHON", "START")) and "--check" not in c]

    def test_first_time(self):
        root = self.make(True, flag=False)
        got = self.run_it(root, "Start", filled=False, typed=["1", KEY])
        self.assertEqual(self.steps(got), ["check", "first", "bridge", "dsh", "xlhost", "talk"], got["screen"])
        self.assertTrue((root / "runtime/xl-host/enabled.flag").exists())
        self.assertIn("--keys anthropic --db", " ".join(got["calls"]))
        self.assertNotIn(KEY, " ".join(got["calls"]) + got["screen"] + (root / "runtime/phone/line.clixml").read_text(encoding="utf-16", errors="replace"))
        self.assertIn("KEYS<DSH_LINE_OB_ANTHROPIC_KEY>", next(c for c in got["calls"] if "dsh_service" in c))
        self.assertIn("聊天頁打開了", got["screen"])
        again = self.run_it(root, "Chat", procs=got["procs"])
        self.assertEqual(self.steps(again), ["check", "talk"], "已經在跑就只打開聊天頁")

    def test_the_key_is_wrong_then_right(self):
        root = self.make(True)
        got = self.run_it(root, "Start", typed=["9", "2", "sk-bad", KEY], reject=1)
        self.assertEqual(got["calls"].count("ASK https://api.deepseek.com/user/balance"), 2)
        self.assertIn("再貼一次", got["screen"])
        self.assertIn("talk", self.steps(got))

    def test_stops_with_what_to_do(self):
        for name, world, why, fix in (
                ("沒有金鑰", {"typed": ["1", ""]}, "沒有金鑰", "「打開夥伴」"),
                ("設定頁關掉", {"typed": ["1", KEY], "filled": False, "closed": True}, "還沒有存", "「打開夥伴」"),
                ("外掛不對", {"typed": ["1", KEY], "check": 3}, "外掛", "「打開夥伴」")):
            with self.subTest(name):
                root = self.make(True)
                got = self.run_it(root, "Start", **world)
                self.assertEqual(got["code"], 1, got["screen"])
                self.assertIn(why, got["screen"])
                self.assertIn("怎麼辦", got["screen"])
                self.assertIn(fix, got["screen"])
                self.assertNotIn("talk", self.steps(got))
                self.assertNotRegex(got["screen"], r"powershell|\.ps1", "不用打字")
                self.assertEqual((root / "runtime/setup-ok.txt").exists(), name != "外掛不對")   # 外掛壞了：下次打開會先補
                shutil.rmtree(root)

    def test_not_installed_installs_then_opens(self):
        """沒裝過：先說裝什麼、多大、裝在哪，按 Enter 才裝，裝好直接接著打開。斷線一次，再按就接著裝。"""
        root = self.make(True, installed=False)
        for name in ("打開夥伴.cmd", "關掉夥伴.cmd", "Line.ps1"):                     # 從網路下載的標記
            shutil.copy(ROOT / name, root / name) if name != "Line.ps1" else None
            Path(f"{root / name}:Zone.Identifier").write_text("[ZoneTransfer]\nZoneId=3\n")
        got = self.run_it(root, "Start", setup="fail", typed=[""])
        self.assertEqual((got["code"], got["calls"]), (1, ["SETUP True"]), got["screen"])
        self.assertEqual([Path(f"{root / name}:Zone.Identifier").exists() for name in ("打開夥伴.cmd", "關掉夥伴.cmd", "Line.ps1")],
                         [False, False, True], "只拿掉說過的那兩個檔的標記")
        said, _, after = got["screen"].partition("按 Enter 開始裝")
        for words in ("第一次打開", "MB", "GB", "安全性警告", f"{root}\\runtime"):
            self.assertIn(words, said.replace("\r\n", ""))
        self.assertIn("1/5", after)
        self.assertIn("怎麼辦", after)
        (root / "runtime/setup.log").write_text("x")
        got = self.run_it(root, "Start", filled=False, typed=["", "1", KEY])
        self.assertEqual((got["calls"].count("SETUP True"), self.steps(got)), (1, ["check", "first", "bridge", "dsh", "xlhost", "talk"]), got["screen"])
        self.assertIn("接著裝", got["screen"])
        self.assertNotRegex(got["screen"], r"powershell|\.ps1", "不用打字")
        self.assertNotIn("SETUP True", self.run_it(root, "Start", procs=got["procs"])["calls"], "裝好了就不再問")

    def test_when_it_has_to_install_again(self):
        root = self.make(True)
        self.key(root)
        asked = lambda: "SETUP True" in self.run_it(root, "Start")["calls"]  # noqa: E731
        listing = root / "stack/setup/downloads.json"
        listing.write_bytes(listing.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertFalse(asked(), "換行不同不算")
        (root / "runtime/setup-ok.txt").unlink()                                 # 套件裝好、下載到一半斷線
        self.assertTrue(asked())
        listing.write_bytes(listing.read_bytes() + b"\n")                       # 更新到新版
        self.assertTrue(asked())
        (root / "runtime/phone/.venv/setup-unfinished.txt").write_text("x")
        self.assertTrue(asked())

    def test_other_actions_point_to_the_double_click(self):
        root = self.make(True, installed=False)
        for action in ("Reload", "Setup", "Status"):
            got = self.run_it(root, action)
            self.assertEqual((got["code"], got["calls"]), (1, []), action)
            self.assertIn("「打開夥伴」", got["screen"])

    def test_status_and_setup(self):
        root = self.make(True)
        self.key(root)
        rows = self.service(root, 100)
        for part in ("主程式在跑", "引擎在跑", "聊天服務在跑"):
            self.assertIn(part, self.run_it(root, "Status", procs=rows)["screen"])
        self.assertIn("聊天服務沒有在跑", self.run_it(root, "Status", procs=rows[:5])["screen"])
        got = self.run_it(root, "Setup", procs=rows)
        self.assertEqual((got["ids"], self.steps(got)), (ids(rows), ["check", "first"]))
        self.assertIn("-Action Reload", got["screen"])

    # ---------- 按兩下的那兩個檔 ----------
    def double_click(self, root, name, unix=False, **world):
        """真的用 cmd /c 跑 .cmd；它叫的 Line.ps1 外面包一層，程序清單是假的。回 (畫面, 假的程序清單, 有沒有停在畫面上等他按鍵)。"""
        case = self.base / "case.json"
        case.write_text(json.dumps({"args": [], "procs": [], "typed": [], "filled": True, "check": 0, **world}), encoding="utf-8")
        real = root / "Line.real.ps1"
        if not real.exists():
            (root / "Line.ps1").rename(real)
        (root / "Line.ps1").write_text(f"param($Action)\n$w = [IO.File]::ReadAllText('{case}') | ConvertFrom-Json; $w.args = @($Action); "
                                       f"[IO.File]::WriteAllText('{case}', (ConvertTo-Json -Depth 5 $w))\n. '{self.base}\\stubs.ps1' -Script '{real}' -Case '{case}'\nexit [int]$code\n",
                                       encoding="utf-8-sig")
        for each in ("打開夥伴.cmd", "關掉夥伴.cmd"):   # 從 GitHub 下載的可能是另一種換行
            raw = (ROOT / each).read_bytes().replace(b"\r\n", b"\n")
            (root / each).write_bytes(raw if unix else raw.replace(b"\n", b"\r\n"))
        run = subprocess.Popen(f'cmd.exe /c ""{root}\\{name}""', stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=0x08000000)
        text, waits = b"", False
        try:
            while part := run.stdout.read1(65536):
                text += part
                if b". . ." in text and not waits:                        # Windows 自己的「請按任意鍵繼續 . . .」
                    with self.assertRaises(subprocess.TimeoutExpired):   # 還開著，沒有自己關掉
                        run.wait(1.5)
                    waits = True
                    run.stdin.write(b"\r\n")
                    run.stdin.flush()
        finally:
            run.stdin.close()
            run.stdout.close()
            run.wait(60)
        out = Path(f"{case}.out")
        got = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {"procs": [], "calls": []}
        out.unlink(missing_ok=True)
        return text.decode("utf-8", "replace"), got, waits

    def test_double_click_starts_and_stops(self):
        for unix in (False, True):
            root = self.make(True)
            self.key(root)
            other = self.service(self.other, 200, (28791, 28792, 25950))
            screen, got, waits = self.double_click(root, "打開夥伴.cmd", unix, procs=other)
            self.assertFalse(waits, screen)
            self.assertEqual(self.steps(got), ["check", "bridge", "dsh", "xlhost", "talk"], screen)     # 各開一次
            screen, again, _ = self.double_click(root, "打開夥伴.cmd", unix, procs=got["procs"])
            self.assertEqual(self.steps(again), ["check", "talk"], "已經開著：只打開聊天頁")
            screen, got, waits = self.double_click(root, "關掉夥伴.cmd", unix, procs=again["procs"])
            self.assertEqual((waits, {p["ProcessId"] for p in got["procs"]}), (False, ids(other)), screen)  # 自己的剩 0，別份的都在
            self.assertIn("停掉了", screen)
            shutil.rmtree(root)

    def test_double_click_keeps_the_reason_on_the_screen(self):
        for unix in (False, True):
            root = self.make(True, installed=False)
            screen, got, waits = self.double_click(root, "打開夥伴.cmd", unix, setup="fail")
            self.assertEqual((waits, got["calls"]), (True, ["SETUP True"]), screen)
            for words in ("沒有裝完", "怎麼辦"):
                self.assertIn(words, screen)
            screen, got, waits = self.double_click(root, "打開夥伴.cmd", unix, typed=["", "1", KEY])
            self.assertEqual((waits, self.steps(got)[-1]), (False, "talk"), screen)
            (root / "Line.ps1").unlink()                                          # 直接在壓縮檔裡按：旁邊沒有別的檔
            for name in ("打開夥伴.cmd", "關掉夥伴.cmd"):
                run = subprocess.run(f'cmd.exe /c ""{root}\\{name}""', stdin=subprocess.DEVNULL, capture_output=True, creationflags=0x08000000, timeout=60)
                self.assertIn(b"Line.ps1", run.stdout + run.stderr)
                self.assertIn(b". . .", run.stdout)
            shutil.rmtree(root)

    def test_double_click_works_without_the_pages_too(self):
        """自己手動裝好的：同一支 Line.ps1 的 Start、Stop，做的事一模一樣。"""
        root = self.make(False)
        self.key(root)
        typed = self.run_it(root, "Start")
        screen, got, waits = self.double_click(root, "打開夥伴.cmd")
        self.assertEqual((waits, [c.replace(".real", "") for c in got["calls"]]), (False, typed["calls"]), screen)

    def test_without_the_pages_there_is_no_chat(self):
        root = self.make(False)
        got = self.run_it(root, "Chat")
        self.assertIn("Unknown action", got["screen"])


if __name__ == "__main__":
    unittest.main()

"""

真的 Line.ps1／Manage.ps1 由 PowerShell 剖析器取出要測的那一段，用替身跑；不讀真的 line.clixml、不碰 WSL／Docker／
Open WebUI。參數綁定用整份 Line.ps1 的複本在系統暫存區跑。"""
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
LINE_PS1, MANAGE_PS1 = ROOT / "Line.ps1", ROOT / "Manage.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
needs_ps = unittest.skipUnless(POWERSHELL and os.name == "nt", "needs Windows PowerShell")


def text(path):
    return path.read_text(encoding="utf-8-sig")


def clause(path, action, following):
    body = text(path)
    return body[body.index(f"    '{action}' {{"):body.index(f"    '{following}' {{")]


def code(block):
    """拿掉整行註解，只看真的會執行的。"""
    return "\n".join(line for line in block.splitlines() if not line.strip().startswith("#"))


def powershell(*args, env=None, timeout=90):
    return subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", *map(str, args)],
                          capture_output=True, timeout=timeout, creationflags=NO_WINDOW, env=env)


class ScriptTextTests(unittest.TestCase):
    def test_run_gives_the_bridge_no_open_webui_settings(self):
        run = code(clause(LINE_PS1, "Run", "Status"))
        for name in ("WEBUI_URL", "WEBUI_KEY", "WEBUI_TERMINAL", "WEBUI_HOST_TERMINAL", "WebuiKey"):
            self.assertNotIn(name, run)
        self.assertNotIn("XL_DEFAULT_MODEL", run)  # 她用哪個模型只看設定頁「她的大腦」
        for kept in ("XL_QUICK_ANTHROPIC_KEY", "XL_QUICK_DEEPSEEK_KEY", "DISCORD_TOKEN", "DB_PATH"):
            self.assertIn("$env:" + kept, run)

    def test_configure_asks_nothing_about_open_webui_but_keeps_the_saved_field(self):
        block = code(clause(LINE_PS1, "Configure", "VoiceKeys"))
        self.assertNotIn("Read-Key 'Open WebUI", block)
        self.assertNotIn("/api/models", block)
        self.assertNotIn("Plain $previous.WebuiKey", block)
        self.assertIn("$config = Get-Config", block)  # 整份原樣存回：舊欄位、LINE 的金鑰都不動、不解密
        self.assertIn("Save-Config $config", block)
        self.assertNotIn("Read-Key", block)

    def test_manage_never_names_open_webui(self):
        body = code(text(MANAGE_PS1))
        for word in ("18300", "8788", "Test-WebUI", "WEBUI_"):
            self.assertNotIn(word, body)
        self.assertNotRegex(body, r"(?m)^\s*Compose .*\bwebui\b")

    def test_old_web_and_old_bridge_are_gone(self):
        self.assertNotIn("WebuiKey)", text(LINE_PS1))  # 舊金鑰沒有人解密

    def test_login_script_still_hidden_and_without_open_webui(self):
        body = (ROOT / "Startup.vbs").read_text(encoding="ascii")
        self.assertIn("-Action Startup", body)
        self.assertNotIn("webui", body.lower())

    def test_bom_and_line_endings_kept(self):
        for path in (LINE_PS1, MANAGE_PS1):
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), path.name)
            self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"), path.name)


STARTUP = r"""
param([string]$Manage, [string]$Search)
$ErrorActionPreference = 'Stop'
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Manage, [ref]$null, [ref]$errors)
if ($errors.Count) { throw "does not parse: $($errors[0].Message)" }
$switch = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.SwitchStatementAst] }, $true) | Select-Object -Last 1
$body = ($switch.Clauses | Where-Object { $_.Item1.Extent.Text -eq "'Startup'" }).Item2.Extent.Text
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Content -LiteralPath (Join-Path $root 'Line.ps1') -Value 'param([string]$Action) "line $Action"'
$script:seen = @()
function Test-Search { return $Search -eq 'up' }
function Start-Process { param($FilePath, $ArgumentList, $WindowStyle, $RedirectStandardOutput, $RedirectStandardError)
    $script:seen += "start $WindowStyle $ArgumentList" }
$inner = $body.Substring(1, $body.Length - 2).Replace('$PSScriptRoot', '$root')
$lines = . ([scriptblock]::Create($inner))
$script:seen += $lines
[Console]::Out.Write((ConvertTo-Json -InputObject @($script:seen) -Compress))
"""


@needs_ps
class WatchdogOnlyCountsTheLiveBrainTests(unittest.TestCase):
    """測試也會跑 xl_host.py（別的埠）。看門狗只認正式那支，不然會以為它在啟動、一直不起。"""

    def count(self, name, port_var, port, lines):
        body = text(ROOT / "LineWatchdog.ps1")
        start = body.index(f"function {name} {{")
        func = body[start:re.search(r"\r?\n}\r?\n", body[start:]).end() + start]
        rows = ",".join("[pscustomobject]@{CommandLine='%s'}" % line for line in lines)
        out = powershell("-Command", f"${port_var}={port}; function Get-CimInstance {{ @({rows}) }}; {func}; "
                                     f"@({name}).Count")
        return int(out.stdout.decode("utf-8", "replace").strip() or -1)

    def test_the_main_brain_is_told_apart_by_its_port(self):
        live = 'pythonw.exe -I "D:\\x\\xl_host.py" --db d --port 15950 --log l'
        others = ["python.exe xl_host.py --port 44007 --db t", "python.exe xl_host.py --port 159501",
                  "python.exe xl_host.py --port 15950 --check"]
        self.assertEqual(self.count("Get-XlHostProcess", "xlHostPort", 15950, others), 0)
        self.assertEqual(self.count("Get-XlHostProcess", "xlHostPort", 15950, [live, *others]), 1)


@needs_ps
class StartupTests(unittest.TestCase):
    def startup(self, search):
        folder = Path(tempfile.mkdtemp(prefix="b3dops-startup-"))
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "probe.ps1").write_text(STARTUP, encoding="utf-8-sig")
        done = powershell("-File", folder / "probe.ps1", "-Manage", MANAGE_PS1, "-Search", search)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        return json.loads(done.stdout.decode("utf-8"))

    def test_login_only_checks_the_bridge_and_leaves_the_search_vm_off(self):
        """搜尋用到才開，登入時不先開。"""
        self.assertEqual(self.startup("down"), ["line AutoStart"])
        self.assertEqual(self.startup("up"), ["line AutoStart"])


@needs_ps
class ActionBindingTests(unittest.TestCase):
    """整份 Line.ps1 複本在暫存資料夾跑：$PSScriptRoot 底下全是假的。"""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="b3dops-bind-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        (self.folder / "runtime" / "phone").mkdir(parents=True)
        (self.folder / "stack" / "bridge").mkdir(parents=True)
        # $python 固定是 runtime\phone\.venv\Scripts\python.exe：複本裡換成跑測試的這個 python
        body = text(LINE_PS1)
        needle = "$python = Join-Path $runtime '.venv\\Scripts\\python.exe'"
        self.assertIn(needle, body)
        (self.folder / "Line.ps1").write_text(body.replace(needle, f"$python = '{sys.executable}'"),
                                              encoding="utf-8-sig", newline="")

    def test_other_actions_still_bind_by_name_and_position(self):
        # 沒有 line.clixml 的複本：VoiceKeys 一進來就因為沒設定而停，證明 -Action／位置參數／-Only 綁得對。
        for args in (("-Action", "VoiceKeys"), ("VoiceKeys",), ("-Action", "VoiceKeys", "-Only", "FishAudio")):
            done = powershell("-File", self.folder / "Line.ps1", *args)
            self.assertIn(b"Run -Action Configure first", done.stderr, args)


if __name__ == "__main__":
    unittest.main()

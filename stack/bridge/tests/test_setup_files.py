"""安裝程式和它的清單（setup.ps1、stack/setup）：套件不缺不多、下載的檔放對地方、腳本沒寫壞。
只讀檔、只在暫存資料夾跑 -Check：不安裝、不連網、不碰任何環境。"""
import ast
import csv
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
ROOT = BRIDGE.parents[1]
SETUP = ROOT / "stack" / "setup"
CLASSES = ROOT / "stack" / "tools" / "public" / "classify.csv"  # 沒有這張表：資料夾裡有的都算
SCRIPT = ROOT / "setup.ps1"
sys.path[:0] = [str(BRIDGE), str(SETUP)]
import line_embed  # noqa: E402
import verify  # noqa: E402
import xl_host  # noqa: E402
import zh_words  # noqa: E402

# 程式會匯入、但清單故意不放的。每個都要寫為什麼。
ELSEWHERE = {
    "config": "social_cli 在自己另外的環境裡跑的那段，是那個工具自己的模組",
    "egress": "同 config",
    "threads": "同 config",
    "certifi": "同 config；主環境裡的那份是 httpx 帶進來的",
    "cryptography": "只有測試直接用；jwcrypto 會帶進來",
    "yaml": "只有測試用，沒裝就跳過（test_design_tokens）",
}
PIN = re.compile(r"^([A-Za-z0-9._-]+)==(\S+) --hash=sha256:([0-9a-f]{64})$")


def plain(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def read_list(name):
    """→ {套件: {"version", "hash", "import"（直接用到的）, "for"（誰要的）}}"""
    out, note = {}, {}
    for line in (SETUP / name).read_text(encoding="utf-8").splitlines():
        if hit := re.match(r"^# import ([\w.]+)：(.+)$", line):
            note = {"import": hit[1], "why": hit[2]}
        elif hit := re.match(r"^# 給 (.+)$", line):
            note = {"for": hit[1].split("、")}
        elif line and not line.startswith(("#", "-r ")):
            pin = PIN.match(line)
            if not pin:
                raise AssertionError(f"{name} 有一行沒有釘死版本和雜湊：{line}")
            out[plain(pin[1])] = {"version": pin[2], "hash": pin[3], **note}
            note = {}
    return out


def public_python():
    if CLASSES.is_file():
        with CLASSES.open(encoding="utf-8-sig", newline="") as file:
            names = [row["path"] for row in csv.DictReader(file) if row["class"] != "不放"]
        paths = [ROOT / name for name in names if name.endswith(".py")]
    else:
        paths = list((ROOT / "stack").rglob("*.py"))
    return [path for path in paths if path.is_file()]


def outside_imports():
    """程式匯入的第三方模組 → 用到的檔。函式裡面才匯入的也算。"""
    files = public_python()
    ours = {path.stem for path in (ROOT / "stack").rglob("*.py")} | {path.parent.name for path in files}
    out = {}
    for path in files:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # 別的檔寫法舊的警告，不是這裡要看的
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [item.name for item in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module]
            for name in {full.split(".")[0] for full in names} - sys.stdlib_module_names - ours:
                out.setdefault(name, set()).add(path.relative_to(ROOT).as_posix())
    return out


def powershell(command, **more):
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                           "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command],
                          capture_output=True, text=True, encoding="utf-8", timeout=100,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **more)


class Packages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main, cls.engine = read_list("requirements.txt"), read_list("requirements-engine.txt")
        cls.dev, cls.build = read_list("requirements-dev.txt"), read_list("requirements-build.txt")
        cls.used = outside_imports()

    def test_every_import_is_listed(self):
        listed = {row["import"] for row in [*self.main.values(), *self.engine.values()] if "import" in row}
        self.assertGreater(len(self.used), 10)
        used = self.used
        if not CLASSES.is_file():  # 測試和評測可能提到沒裝的自家模組，分不出是不是套件，只看主程式
            used = {name: files for name, files in used.items() if any(file.count("/") == 2 and "/bridge/" in file for file in files)}
        missing = {name: sorted(files)[:3] for name, files in used.items() if name not in listed and name not in ELSEWHERE}
        self.assertEqual(missing, {}, "清單少了這些（或是在 ELSEWHERE 寫為什麼不放）")

    def test_nothing_extra(self):
        real = {name for name, files in self.used.items() if any("/tests/" not in file for file in files)}
        for name, rows in (("requirements.txt", self.main), ("requirements-engine.txt", self.engine)):
            for package, row in rows.items():
                with self.subTest(list=name, package=package):
                    if "import" in row:
                        self.assertIn(row["import"], real, "沒有程式直接用它了")
                    else:
                        self.assertTrue(row.get("for"), "沒寫是誰要的")
                        self.assertLessEqual({plain(who) for who in row["for"]}, set(rows))

    def test_needed_by_is_true(self):
        """「給 誰」照套件自己的說明核對一次（跑測試的環境裡有裝的才核對）。"""
        checked = 0
        for rows in (self.main, self.engine, {**self.main, **self.dev}):
            for package, row in rows.items():
                for who in row.get("for", ()):
                    try:
                        needs = importlib.metadata.requires(who) or []
                    except importlib.metadata.PackageNotFoundError:
                        continue
                    checked += 1
                    self.assertIn(package, {plain(re.match(r"[\w.-]+", need)[0]) for need in needs}, who)
        self.assertGreater(checked, 30)

    def test_reasons_are_still_needed(self):
        self.assertEqual(set(ELSEWHERE) - set(self.used), set(), "已經沒有人匯入，從 ELSEWHERE 拿掉")

    def test_standby_package_stays_out(self):
        for rows in (self.main, self.engine, self.dev):
            self.assertFalse([name for name in rows if "sqlcipher" in name])

    def test_same_versions_as_here(self):
        """正在跑測試的環境升級了、清單沒跟著改，會在這裡發現。"""
        wrong = {}
        for name, row in {**self.main, **self.dev}.items():
            try:
                have = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                continue
            if have != row["version"]:
                wrong[name] = (row["version"], have)
        self.assertEqual(wrong, {})
        for name in set(self.main) & set(self.engine):
            self.assertEqual((self.main[name]["version"], self.main[name]["hash"]), (self.engine[name]["version"], self.engine[name]["hash"]))

    def test_pip_reads_them_on_any_windows(self):
        """pip 看前兩行決定編碼；沒寫的話會用系統的（cp950），中文說明就讓它當掉。"""
        for path in SETUP.glob("requirements*.txt"):
            self.assertEqual(path.read_text(encoding="utf-8").splitlines()[0], "# -*- coding: utf-8 -*-", path.name)


class Downloads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = {row["id"]: row for row in json.loads((SETUP / "downloads.json").read_text(encoding="utf-8"))["items"]}

    def test_goes_where_the_program_looks(self):
        self.assertEqual(set(self.items), {"embedding", "llama", "jieba-dict", "windows-mcp"})
        inside = lambda path: "runtime/models/gguf/" + path.relative_to(line_embed.GGUF).as_posix()  # noqa: E731
        self.assertEqual(self.items["embedding"]["to"], inside(line_embed.MODEL))
        self.assertEqual(self.items["llama"]["to"], inside(line_embed.SERVER.parent))
        self.assertIn(line_embed.SERVER.name, self.items["llama"]["files"])
        self.assertEqual(self.items["jieba-dict"]["to"], zh_words._REL.as_posix())

    def test_plugin_is_the_one_the_chat_service_wants(self):
        row = self.items["windows-mcp"]
        with mock.patch.dict(os.environ):
            os.environ.pop("DSH_LINE_OB_NATIVE_STORE", None)
            self.assertEqual(ROOT / row["to"], xl_host.native_store() / "node_modules" / xl_host.NATIVE_PACKAGE)
        self.assertIn(f"-{row['version']}.tgz", row["url"])
        self.assertIn("package.json", row["files"])

    def test_start_check_passes_with_the_plugin(self):
        """放好之後，聊天服務啟動前的檢查（xl_host.native_check）不再說缺件；verify 看得出缺件和版本不對。"""
        row = self.items["windows-mcp"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "stack" / "setup").mkdir(parents=True)
            listing = Path(shutil.copy(SETUP / "downloads.json", root / "stack" / "setup"))
            store, nowhere = root / "runtime" / "dsh-onebrain" / "native", root / "no-desktop"
            self.assertEqual(xl_host.native_check(store, nowhere)["reason"], "native_missing")
            self.assertEqual(len(verify.plugin_problems(listing)), 1)
            package = root / row["to"] / "package.json"
            package.parent.mkdir(parents=True)
            package.write_text(json.dumps({"name": "dsh-windows-mcp", "version": "0.2.15"}), encoding="utf-8")
            self.assertIn("0.2.15", verify.plugin_problems(listing)[0])
            package.write_text(json.dumps({"name": "dsh-windows-mcp", "version": row["version"]}), encoding="utf-8")
            self.assertEqual(verify.plugin_problems(listing), [])
            self.assertTrue(xl_host.native_check(store, nowhere)["ok"])

    def test_right_build(self):
        build = re.search(r"b\d{4,}", line_embed.SPACE)[0]  # 換了 llama.cpp 版本，舊向量會對不上
        self.assertIn(f"/{build}/", self.items["llama"]["url"])

    def test_pinned(self):
        for row in self.items.values():
            with self.subTest(item=row["id"]):
                self.assertRegex(row["url"], r"^https://")
                self.assertNotRegex(row["url"], r"/(latest|main|master|HEAD)/")
                if "integrity" in row:
                    self.assertRegex(row["integrity"], r"^sha512-[A-Za-z0-9+/]{86}==$")
                for file in [*([] if "integrity" in row else [row]), *row.get("files", {}).values()]:
                    self.assertRegex(file["sha256"], r"^[0-9a-f]{64}$")
                    self.assertGreater(file["size"], 0)
                self.assertTrue(row["license"] and row["page"])


@unittest.skipUnless(os.name == "nt", "只在 Windows 用")
class Script(unittest.TestCase):
    def test_no_syntax_error(self):
        self.assertEqual(SCRIPT.read_bytes()[:3], b"\xef\xbb\xbf", "要有 BOM，Windows PowerShell 5.1 才讀得對中文")
        done = powershell("$e=$null; [void][Management.Automation.Language.Parser]::ParseFile($env:SETUP_FILE,[ref]$null,[ref]$e); "
                          "$e | ForEach-Object { $_.Message }; exit $e.Count", env={**os.environ, "SETUP_FILE": str(SCRIPT)})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_leaves_the_system_alone(self):
        text = SCRIPT.read_text(encoding="utf-8-sig")
        self.assertNotRegex(text, r"(?i)runas|setx|schtasks|ScheduledTask|Set-ExecutionPolicy|Set-ItemProperty|New-ItemProperty|"
                                  r"New-Service|netsh|'(Machine|User)'")

    def check(self, *made):
        """只有安裝檔的資料夾（名字有空格和中文），made 裡的先建好 → (結束碼, 畫面, 多出來的檔)。"""
        with tempfile.TemporaryDirectory(prefix="setup 測試 ") as folder:
            root = Path(folder)
            shutil.copy(SCRIPT, root)
            shutil.copytree(SETUP, root / "stack" / "setup", ignore=shutil.ignore_patterns("__pycache__"))
            for name in made:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("x", encoding="utf-8")
            before = {path for path in root.rglob("*")}
            done = powershell("& (Join-Path $env:SETUP_ROOT 'setup.ps1') -Check; exit $LASTEXITCODE", env={**os.environ, "SETUP_ROOT": folder})
            return done.returncode, done.stdout + done.stderr, {path for path in root.rglob("*")} - before

    def test_check_in_an_empty_folder(self):
        code, text, new = self.check()
        self.assertEqual(code, 1, text)
        for name in ("主程式的套件", "引擎的套件", "找記憶用的模型", "跑那個模型的程式", "中文字典", "聊天引擎的外掛", "runtime"):
            self.assertRegex(text, rf"\[缺\] {name}")
        self.assertEqual(new, set(), "-Check 不能寫檔")

    def test_half_installed_is_not_installed(self):
        venv = "runtime/phone/.venv/"
        code, text, _ = self.check(venv + "Scripts/python.exe", venv + "setup-unfinished.txt", "runtime/dsh-line/.venv/Scripts/python.exe",
                                   zh_words._REL.as_posix())
        self.assertEqual(code, 1, text)
        self.assertRegex(text, r"\[缺\] 主程式的套件：上次裝到一半")
        self.assertRegex(text, r"\[缺\] 引擎的套件：有一個不是這支程式建的環境")
        self.assertRegex(text, r"\[缺\] 中文字典")


class Manual(unittest.TestCase):
    def test_commands_exist(self):
        text = (ROOT / "INSTALL.md").read_text(encoding="utf-8")
        steps = re.findall(r"(?m)^## 第 (\d) 步", text)
        self.assertEqual(steps, [str(n) for n in range(1, len(steps) + 1)])
        self.assertLessEqual(len(steps), 6)
        actions = re.search(r"\$actions = @\(([^)]*)\)", (ROOT / "Line.ps1").read_text(encoding="utf-8-sig"))[1]
        actions += " ".join(re.findall(r"\$moreActions\[('\w+')\] =", (SETUP / "first_start.ps1").read_text(encoding="utf-8-sig")))
        for text in (text, SCRIPT.read_text(encoding="utf-8-sig")):
            for action in set(re.findall(r"Line\.ps1 -Action (\w+)", text)):
                self.assertIn(f"'{action}'", actions)

    def test_no_one_elses_name(self):
        for path in (ROOT / "INSTALL.md", SCRIPT, *SETUP.glob("*.*")):
            self.assertNotIn("小星", path.read_text(encoding="utf-8-sig"), path.name)


if __name__ == "__main__":
    unittest.main()

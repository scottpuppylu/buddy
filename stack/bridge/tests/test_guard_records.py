"""硬擋一覽表（stack/GUARDS.md）和程式、測試對得上；她讀網頁／看 GitHub 被擋時真的留得下紀錄。"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE / "tests"))

import ghread_exe  # noqa: E402

TABLE = BRIDGE.parent / "GUARDS.md"


class RecordsFromIsolatedPrograms(unittest.TestCase):
    """這兩支是單獨的行程：webread 用 python -I 跑（sys.path 沒有 bridge，以前 import guard_events 失敗，紀錄一筆都沒寫），
    ghread 是 Rust 寫的，自己寫同一個格式。"""

    def run_tool(self, command, calls):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "events.jsonl"
            lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                        "params": {"name": name, "arguments": arguments}}) + "\n"
                            for i, (name, arguments) in enumerate(calls))
            done = subprocess.run(command, input=lines.encode(), capture_output=True, timeout=90,
                                  env={**os.environ, "GUARD_EVENTS_LOG": str(log)},
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(len(done.stdout.splitlines()), len(calls), done.stderr[-500:])
            raw = log.read_text(encoding="utf-8") if log.exists() else ""
        return raw, [(r["rule"], r["type"], r["action"], r["where"]) for r in map(json.loads, raw.splitlines())]

    def test_web_reading_blocks_are_written_without_the_url(self):
        fake_key = "sk-" + "ant-" + "a1B2" * 10
        raw, rows = self.run_tool([sys.executable, "-I", "-X", "utf8", str(BRIDGE / "webread_mcp.py")], [
            ("fetch", {"url": "http://127.0.0.1:18791/panel/api/keys"}),
            ("fetch", {"url": f"https://example.invalid/?k={fake_key}"}),
            ("search", {"q": fake_key})])
        self.assertEqual([row[1:] for row in rows], [("admin_url", "block", "webread.fetch"),
                                                     ("url", "block", "webread.fetch"),
                                                     ("query", "block", "webread.search")])
        self.assertEqual([row[0] for row in rows[1:]], ["OUTBOUND_SECRET"] * 2)
        for word in (fake_key, "example.invalid", "18791"):
            self.assertNotIn(word, raw)

    def test_github_blocks_are_written_without_the_path(self):
        raw, rows = self.run_tool([str(ghread_exe.program()), "--repos", str(BRIDGE.parents[1])], [
            ("gh_file", {"repo": "octo/hello", "path": "config/.env.local"}),
            ("git_log", {"n": 1})])
        self.assertEqual(rows, [("DENY_PATH", "path", "block", "ghread")])  # 看 commit 是正常的，不記
        self.assertNotIn("config", raw)


class Table(unittest.TestCase):
    """一覽表每列都要有目的、比對、反例測試、紀錄；寫到的測試和程式檔真的存在（表過期就會紅）。"""

    def rows(self):
        out = []
        for line in TABLE.read_text(encoding="utf-8").splitlines():
            if line.startswith("|") and not line.startswith("|---") and not line.startswith("|規則"):
                out.append([cell.strip() for cell in line.strip().strip("|").split("|")])
        return out

    def test_every_row_is_complete(self):
        rows = self.rows()
        self.assertGreater(len(rows), 30)
        for row in rows:
            with self.subTest(rule=row[0]):
                self.assertEqual(len(row), 5)
                self.assertTrue(all(row), row)

    def test_named_tests_exist(self):
        for row in self.rows():
            names = re.findall(r"`(test_\w+)(?:\.([A-Z]\w+))?(?:\.(test_\w+))?`", row[3])
            with self.subTest(rule=row[0]):
                self.assertTrue(names, row[3])
                for module, case, test in names:
                    files = [BRIDGE / "tests" / f"{module}{more}.py" for more in ("", "_evals")]   # 其他幾題拆在旁邊
                    text = "\n".join(path.read_text(encoding="utf-8") for path in files if path.is_file())
                    self.assertTrue(text, module)
                    if case:
                        self.assertRegex(text, rf"class {case}\b")
                    if test:
                        self.assertRegex(text, rf"def {test}\b")

    def test_named_code_exists(self):
        for row in self.rows():
            for file, name in re.findall(r"`(core-rs/[\w/-]+\.rs):(\w+)`", row[2]):
                with self.subTest(rule=row[0], name=name):
                    self.assertRegex((BRIDGE.parent / file).read_text(encoding="utf-8"), rf"\b{name}\b")
            for module, name in re.findall(r"`([a-z_]+)\.py:(\w+)`", row[2]):
                with self.subTest(rule=row[0], name=name):
                    self.assertRegex((BRIDGE / f"{module}.py").read_text(encoding="utf-8"), rf"\b{name}\b")


if __name__ == "__main__":
    unittest.main()

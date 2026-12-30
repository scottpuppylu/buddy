"""網路一律 mock。"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))
sys.path.insert(0, str(BRIDGE / "tests"))

import test_dsh_service  # noqa: E402,F401  # 先裝好 deepseek_harness 替身

import dsh_service  # noqa: E402
import ghread_exe as G  # noqa: E402
import webread_mcp as W  # noqa: E402
import xl_host  # noqa: E402

NEXT = re.compile(r"start=(\d+)")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def text_of(out):
    return out.text if isinstance(out, G.Said) else out["content"][0]["text"]


def read_all(call):
    """照工具最後寫的 start 一直接著讀，回 (全部內容, 讀了幾次)。"""
    parts, start = [], 0
    for turn in range(1, 60):
        text = text_of(call(start))
        body, _sep, tail = text.partition("\n…（還沒完")
        parts.append(body)
        if not tail:
            return parts, turn
        start = int(NEXT.search(tail).group(1))
    raise AssertionError("一直讀不完")


class OwnFolder(unittest.TestCase):
    """她的 pwsh 要能跑：沙盒得拿到她自己那個資料夾的完全控制。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.group = Path(tmp.name).resolve()
        self.main = dsh_service.ProfileSpec(name="main", mode="workspace-write")
        dsh_service._OB_GRANTED.clear()

    def test_only_her_own_folder_and_once(self):
        mine, other = self.group / "profiles" / "main" / "workspace", self.group.parent
        with mock.patch.object(dsh_service.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            dsh_service.ob_own_folder(self.main, other, self.group)
            dsh_service.ob_own_folder(dsh_service.replace(self.main, mode="read-only"), mine, self.group)
            run.assert_not_called()
            dsh_service.ob_own_folder(self.main, mine, self.group)
            dsh_service.ob_own_folder(self.main, mine, self.group)
        if sys.platform == "win32":
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][1], str(mine))

    @unittest.skipUnless(sys.platform == "win32", "Windows")
    def test_real_folder_can_be_labelled(self):
        dsh_service.ob_own_folder(self.main, self.group, self.group)
        self.assertIn(self.group, dsh_service._OB_GRANTED)

    def test_room_to_finish_writing(self):
        source = (BRIDGE / "dsh_service.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(dsh_service.OB_WORK_OUTPUT, 32000)
        self.assertEqual(source.count("max_tokens=OB_WORK_OUTPUT"), 3)  # main、idle、deep


class RuntimeCwd(unittest.TestCase):
    """引擎的啟動位置和她的工作資料夾分開；沙盒範圍仍是她的資料夾。"""

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_engine_starts_on_c_when_her_folder_is_elsewhere(self):
        self.assertEqual(dsh_service.ob_runtime_cwd(Path("D:/x/workspace")), "C:\\")
        self.assertIsNone(dsh_service.ob_runtime_cwd(Path("c:/x/workspace")))

    def test_write_limit_still_points_at_her_folder(self):
        spec, folder = dsh_service.builtin_profiles()["main"], Path("D:/x/workspace")
        rows = [json.loads(line[2:]) for line in
                dsh_service.build_ob_patch(spec, Path("D:/x/group"), cwd=folder).splitlines() if line.startswith("- {")]
        policy = next(row["config"] for row in rows if row.get("id") == "sandbox-policy")
        self.assertEqual(policy, {"mode": "workspace-write", "workspaceRoot": str(folder)})


class LocalLog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.repo = Path(cls.tmp.name) / "demo"
        cls.repo.mkdir()
        cls.git("init", "-q")
        stream = []
        for i in range(1, 601):  # 12/01 起每天 50 筆，共 12 天
            day = 1 + (i - 1) // 50
            when = 1764547200 + (day - 1) * 86400 + i
            msg = f"commit number {i:03d} " + "x" * 60
            stream.append(f"commit refs/heads/main\ncommitter t <t@example.com> {when} +0800\n"
                          f"data {len(msg)}\n{msg}\n")
        subprocess.run(["git", "-C", str(cls.repo), "fast-import", "--quiet"], input="".join(stream).encode(),
                       check=True, capture_output=True, creationflags=NOWIN)
        cls.git("symbolic-ref", "HEAD", "refs/heads/main")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def git(cls, *args):
        subprocess.run(["git", "-C", str(cls.repo), *args], check=True, capture_output=True, creationflags=NOWIN)

    def log(self, **args):
        return G.call("git_log", args, repos=self.repo)

    def test_whole_period_is_readable_to_the_end(self):
        parts, turns = read_all(lambda start: self.log(since="2025-12-01", start=start))
        seen = re.findall(r"commit number (\d{3})", "\n".join(parts))
        self.assertEqual(len(seen), 600)
        self.assertEqual(len(set(seen)), 600)  # 沒漏也沒重複
        self.assertGreater(turns, 1)

    def test_since_until_and_n(self):
        text = self.log(since="2025-12-03", until="2025-12-03").text
        self.assertEqual(len(text.splitlines()), 51)
        self.assertIn("這段共 50 筆", text.splitlines()[0])
        self.assertEqual(len(self.log().text.splitlines()), 20)
        self.assertEqual(len(self.log(since="2025-12-01", n=5).text.splitlines()), 6)  # 5 筆＋開頭那行

    def test_bad_day_blocked_and_normal_days_not(self):
        said = self.log(since="--output=C:/x.txt")
        self.assertTrue(said.error)
        self.assertIn("rule=GIT_DAY", said.stderr)
        for day in ("2025-12-01", "2026-02-28", " 2025-12-03 ", ""):
            with self.subTest(day=day):
                self.assertFalse(self.log(since=day).error)

    def test_past_the_end_says_done(self):
        self.assertIn("已經讀完了", self.log(n=2, start=999999).text)


class GitHub(unittest.TestCase):
    def test_long_file_to_the_end(self):
        body = "\n".join(f"line {i:05d}" for i in range(9000))
        page = {"path": "a.md", "encoding": "base64", "content": base64.b64encode(body.encode()).decode()}
        pages = {"https://api.github.com/repos/o/r/contents/a.md": (200, json.dumps(page))}
        parts, turns = read_all(lambda start: G.call("gh_file", {"repo": "o/r", "path": "a.md", "start": start}, pages=pages))
        self.assertEqual(re.findall(r"line \d{5}", "\n".join(parts)), body.split("\n"))
        self.assertGreater(turns, 2)

    def test_commit_pages(self):
        item = {"sha": "abcdef1234", "commit": {"author": {"name": "A", "date": "2026-12-10T01:00:00Z"}, "message": "m"}}
        pages = lambda n: {"https://api.github.com/": (200, json.dumps([item] * n))}  # noqa: E731
        said = G.call("gh_commits", {"repo": "o/r", "limit": 100, "since": "2026-12-01"}, pages=pages(100))
        self.assertIn("page=2", said.text)
        self.assertIn("since=2026-12-01", said.asked[0])
        self.assertNotIn("page=", G.call("gh_commits", {"repo": "o/r", "limit": 100}, pages=pages(3)).text)


class Web(unittest.TestCase):
    def test_long_page_to_the_end(self):
        full = "".join(f"[{i:05d}]" for i in range(8000))
        page = {"final_url": "https://example.com/", "title": "", "truncated": False, "text": full}
        got, start = "", 0
        with mock.patch.object(W, "fetch_page", return_value=page), mock.patch.object(W, "_write_cache"), \
                mock.patch.object(W, "_note_visit"):
            for _ in range(10):
                text = text_of(W.tool_fetch({"url": "https://example.com/", "start": start}))
                got += "".join(re.findall(r"\[\d{5}\]|(?<=\n)\d*\]|\[\d*(?=\n)", text.partition("\n（還沒完")[0]))
                if "還沒完" not in text:
                    break
                start = int(NEXT.search(text.partition("還沒完")[2]).group(1))
            self.assertIn("已經讀完", text_of(W.tool_fetch({"url": "https://example.com/", "start": 10 ** 7})))
        self.assertIn("[07999]", got)
        self.assertEqual(start, 40000)


class Guard(unittest.TestCase):
    def guard(self, sent):
        meter = mock.Mock()
        meter.observe.return_value = {"input": sent, "cache_read": 0, "cache_write": 0}
        return dsh_service.TaskGuard(lambda: None, 60, 10, meter=meter, long_guard_tokens=90000,
                                     work_guard_tokens=160000)

    def test_reading_turn_is_not_cut_at_90k(self):
        guard = self.guard(120000)
        guard.tool_calls = 3
        guard.observe({})
        self.assertFalse(guard.tripped)

    def test_first_step_and_real_ceiling_still_stop(self):
        guard = self.guard(120000)
        guard.observe({})
        self.assertIn("90000", guard.tripped)
        guard = self.guard(170000)
        guard.tool_calls = 3
        guard.observe({})
        self.assertIn("160000", guard.tripped)
        self.assertTrue(guard.long_input)

    def test_outer_wait_is_longer_than_the_turn(self):
        self.assertGreater(xl_host.DshTaskBrain().timeout, dsh_service.OB_TURN_MAX_SECONDS)
        self.assertGreater(xl_host.STUCK_AFTER, dsh_service.OB_TURN_MAX_SECONDS)


if __name__ == "__main__":
    unittest.main()

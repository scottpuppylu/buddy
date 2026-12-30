"""ghread（唯讀看公開 GitHub＋本機 git log）。

網路一律是假的，不打外網；本機 repo 用這個工作樹，要固定內容的用暫存區新建的。逐位元組的輸出由
stack/core-rs/crates/ghread/tests/（compare.py、golden.rs）守著，這裡守「什麼該擋、什麼不該擋、怎麼掛上去」。
"""
from __future__ import annotations

import base64
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))
sys.path.insert(0, str(BRIDGE / "tests"))

import test_dsh_service  # noqa: E402,F401  # 先裝好 deepseek_harness 替身

import dsh_service  # noqa: E402
import ghread_exe as G  # noqa: E402

REPO_ROOT = Path(G.git(BRIDGE, "rev-parse", "--show-toplevel"))
API = "https://api.github.com/repos/"


def request(mid, method, **params):
    return {"jsonrpc": "2.0", "id": mid, "method": method, "params": params}


def readme(text, path="README.md"):
    body = text if isinstance(text, bytes) else text.encode("utf-8")
    return json.dumps({"path": path, "encoding": "base64", "content": base64.b64encode(body).decode()})


class Protocol(unittest.TestCase):
    def test_initialize_and_list(self):
        said = G.send(request(1, "initialize", protocolVersion="2025-06-18"), {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                      {"jsonrpc": "2.0", "method": "notifications/initialized"}, request(3, "tools/call", name="git_commit"))
        init, listed, bad = said.replies  # 通知沒有回覆
        self.assertEqual(init["result"]["serverInfo"]["name"], "ghread")
        self.assertEqual({t["name"] for t in listed["result"]["tools"]},
                         {"gh_repo", "gh_commits", "gh_commit", "gh_file", "git_log", "git_show"})
        self.assertIn("error", bad)

    def test_stdio_roundtrip(self):
        said = G.send(request(1, "initialize"), request(2, "tools/call", name="git_log", arguments={"n": 2}), repos=REPO_ROOT)
        self.assertEqual(len(said.replies), 2)
        self.assertFalse(said.error, said.replies[1])
        self.assertEqual(len(said.text.strip().splitlines()), 2)


class GitHub(unittest.TestCase):
    def test_repo_info_no_token_get_only(self):
        heard = []

        class Local(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                heard.append((self.command, {k.lower(): v for k, v in self.headers.items()}))
                body = json.dumps({"full_name": "octo/hello", "description": "hi", "language": "Python", "stargazers_count": 3,
                                   "license": {"spdx_id": "MIT"}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET  # noqa: N815

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Local)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        said = G.call("gh_repo", {"repo": "https://github.com/octo/hello"}, env={"GITHUB_TOKEN": "made-up", "GH_TOKEN": "made-up", "NO_PROXY": "127.0.0.1"},
                      pages={API + "octo/hello": (200, {"real": "http://127.0.0.1:%d/" % server.server_port})})
        self.assertFalse(said.error, said.text)
        self.assertIn("license: MIT", said.text)
        [(method, headers)] = heard  # 真的送出去的那一次
        self.assertEqual(method, "GET")
        self.assertNotIn("authorization", headers)
        self.assertNotIn("made-up", str(headers))

    def test_commits_and_commit(self):
        commits = [{"sha": "abcdef1234", "commit": {"author": {"name": "A", "date": "2026-12-10T01:00:00Z"},
                                                     "message": "fix: thing\n\nbody"}}]
        detail = {**commits[0], "stats": {"additions": 3, "deletions": 1},
                  "files": [{"status": "modified", "filename": "a.py", "additions": 3, "deletions": 1}]}
        pages = {API + "octo/hello/commits?": (200, json.dumps(commits)),
                 API + "octo/hello/commits/abcdef1": (200, json.dumps(detail))}
        said = G.call("gh_commits", {"repo": "octo/hello", "limit": 5, "path": "docs/env.md", "ref": "main"}, pages=pages)
        self.assertFalse(said.error, said.text)
        self.assertIn("abcdef1 2026-12-10 A: fix: thing", said.text)
        self.assertIn("path=docs%2Fenv.md", said.asked[0])
        said = G.call("gh_commit", {"repo": "octo/hello", "sha": "abcdef1"}, pages=pages)
        self.assertFalse(said.error, said.text)
        self.assertIn("modified a.py", said.text)

    def test_file_readme_and_truncate(self):
        said = G.call("gh_file", {"repo": "octo/hello"},
                      pages={API + "octo/hello/readme": (200, readme("x" * (G.MAX_CHARS + 500)))})
        self.assertFalse(said.error)
        self.assertIn("接著讀", said.text)
        self.assertLess(len(said.text), G.MAX_CHARS + 200)

    def test_404_says_not_found(self):
        self.assertIn("找不到", G.call("gh_repo", {"repo": "octo/nope"}, pages={API + "octo/nope": (404, "{}")}).text)

    def test_blocks_other_hosts(self):
        for url in ("https://example.com/x", "http://api.github.com/repos/a/b", "https://api.github.com:8443/x",
                    "https://github.com.evil.io/x", "http://127.0.0.1:18791/panel/api/keys"):
            with self.subTest(url=url):
                said = G.call("gh_file", {"repo": "octo/hello", "path": "x"},
                              pages={API: (200, json.dumps({"path": "x", "download_url": url}))})
                self.assertTrue(said.error)
                self.assertIn("GH_HOST", said.text)
                self.assertIn("rule=GH_HOST kind=url", said.stderr)
                self.assertEqual(len(said.asked), 1)  # 那個網址一次都沒去問

    def test_redirect_off_github_blocked(self):
        said = G.call("gh_repo", {"repo": "octo/hello"}, pages={API: (302, {"location": "https://evil.example/steal"})})
        self.assertTrue(said.error)
        self.assertIn("GH_HOST", said.text)
        self.assertEqual(len(said.asked), 1)

    def test_bad_repo_names_blocked(self):
        for repo in ("octo", "octo/hello/../../users", "../x/y", "octo/hel lo", "a/b?x=1"):
            with self.subTest(repo=repo):
                said = G.call("gh_repo", {"repo": repo}, pages={})
                self.assertTrue(said.error)
                self.assertIn("GH_NAME", said.text)
                self.assertEqual(said.asked, [])

    def test_deny_path_on_github(self):
        for path in ("runtime/private/store.sqlite3", ".env", "config/.env.local", "runtime/phone/line.clixml",
                     "runtime/phone/app1-devices.json"):
            with self.subTest(path=path):
                said = G.call("gh_file", {"repo": "octo/hello", "path": path}, pages={})
                self.assertTrue(said.error)
                self.assertIn("DENY_PATH", said.text)
                self.assertEqual(said.asked, [])

    def test_normal_counterexamples_not_blocked(self):
        """要放行的：名字像金鑰但不是的，不能擋。"""
        cases = [("octo/token-bucket", "README.md"), ("octo/hello", "docs/env.md"),
                 ("octo/hello", ".env.example"), ("octo/hello", "tests/app1_vectors.json"),
                 ("octo/hello", "docs/devices.json"), ("octo/hello", "notes/private-notes.md"),
                 ("octo/hello", "runtime/privacy.md"), ("octo/secret-santa", "src/cookie_recipe.py")]
        for repo, path in cases:
            with self.subTest(repo=repo, path=path):
                said = G.call("gh_file", {"repo": repo, "path": path}, pages={API: (200, readme("ok", "x"))})
                self.assertFalse(said.error, said.text)
                self.assertIn("ok", said.text)


class LocalGit(unittest.TestCase):
    def call(self, name, **args):
        said = G.call(name, args, repos=REPO_ROOT)
        return said.text, said.error

    def test_real_git_log_and_show(self):
        text, err = self.call("git_log", n=3)
        self.assertFalse(err, text)
        self.assertEqual(len(text.strip().splitlines()), 3)
        text, err = self.call("git_log", repo=REPO_ROOT.name, n=2, rev="HEAD~3", path="stack/bridge")
        self.assertFalse(err, text)
        text, err = self.call("git_show", repo=str(REPO_ROOT), rev="HEAD~1")
        self.assertFalse(err, text)
        self.assertEqual(text.splitlines()[0], G.git(REPO_ROOT, "rev-parse", "HEAD~1"))

    def test_repo_outside_whitelist_blocked(self):
        for repo in (str(REPO_ROOT.parent), "C:/Windows", "other-repo", str(REPO_ROOT / "stack")):
            with self.subTest(repo=repo):
                text, err = self.call("git_log", repo=repo)
                self.assertTrue(err)
                self.assertIn("GIT_REPO", text)

    def test_bad_rev_blocked(self):
        for rev in ("--output=C:/x.txt", "HEAD:runtime/phone/line.clixml", "a b", "HEAD;whoami", "x" * 81):
            with self.subTest(rev=rev):
                text, err = self.call("git_show", rev=rev)
                self.assertTrue(err)
                self.assertIn("GIT_REV", text)

    def test_good_revs_not_blocked(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as repo:  # 每個名字都真的有
            G.git(repo, "init", "-q", "-b", "main")
            G.git(repo, "fast-import", "--quiet", stdin=b"".join(
                b"commit refs/heads/main\ncommitter t <t@example.com> %d +0800\ndata 1\nm\n" % (1764547200 + i) for i in range(5)))
            G.git(repo, "branch", "worktree-check-0123456789abcdef0")
            for rev in ("HEAD~3", "HEAD^", "main", "worktree-check-0123456789abcdef0"):
                with self.subTest(rev=rev):
                    said = G.call("git_show", {"rev": rev}, repos=repo)
                    self.assertFalse(said.error, said.text)
                    self.assertEqual(said.text.splitlines()[0], G.git(repo, "rev-parse", rev))

    def test_deny_path_local(self):
        text, err = self.call("git_log", path="runtime/private")
        self.assertTrue(err)
        self.assertIn("DENY_PATH", text)
        text, err = self.call("git_log", path="../outside")
        self.assertTrue(err)
        self.assertIn("GH_PATH", text)
        text, err = self.call("git_log", path="docs/env.md", n=1)
        self.assertFalse(err, text)


class Changes(unittest.TestCase):
    """git_show 看得到改了什麼內容，一頁一頁讀到完；擋著的檔連改動內容也不給。"""
    BLOCKED = (".env", "config/.env.local", "runtime/private/store.txt", "runtime/private/deep/er.md", "sub/Runtime/PRIVATE/x.md",
               "runtime/phone/line.clixml", "runtime/phone/app1-devices.json", ".ENV.production")
    FINE = (".env.example", "docs/env.md", "my.env", "notes/private-notes.md", "runtime/privacy.md", "runtime/public/private/a.md",
            "devices.json", "src/token_bucket.py", "文件/說明 一.md")

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.repo = Path(tmp.name)
        G.git(cls.repo, "init", "-q", "-b", "main")
        G.git(cls.repo, "config", "user.name", "t")
        G.git(cls.repo, "config", "user.email", "t@example.com")
        cls.write({p: cls.lines("藏起來", p) for p in cls.BLOCKED} | {p: cls.lines("看得到", p) for p in cls.FINE})
        cls.first = cls.commit("every file")
        cls.write({p: cls.lines("藏起來", p) + "藏起來 多一行\n" for p in cls.BLOCKED} | {p: cls.lines("看得到", p) + "看得到 多一行\n" for p in cls.FINE})
        cls.second = cls.commit("one more line in each")
        (cls.repo / "config/.env.local").replace(cls.repo / "config/settings.txt")  # 改名搬出來，內容改一點
        with open(cls.repo / "config/settings.txt", "a", encoding="utf-8") as file:
            file.write("藏起來 又一行\n")
        (cls.repo / "docs/env.md").replace(cls.repo / "runtime/private/env.md")  # 搬進去
        with open(cls.repo / "runtime/private/env.md", "a", encoding="utf-8") as file:
            file.write("藏起來 又一行\n")
        cls.renamed = cls.commit("names change across the line")
        cls.write({"long.txt": "".join(f"line {i:05d}\n" for i in range(9000))})
        cls.long = cls.commit("a long file")
        cls.write({"huge.txt": ("x" * 99 + "\n") * 90_000})
        cls.huge = cls.commit("nine million characters")

    @staticmethod
    def lines(word, path):
        return "".join(f"{word} {path} {i}\n" for i in range(12))

    @classmethod
    def write(cls, files):
        for path, text in files.items():
            (cls.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (cls.repo / path).write_text(text, encoding="utf-8", newline="\n")

    @classmethod
    def commit(cls, message):
        G.git(cls.repo, "-c", "core.autocrlf=false", "add", "-A", "-f")
        G.git(cls.repo, "commit", "-q", "-m", message)
        return G.git(cls.repo, "rev-parse", "HEAD")

    def show(self, rev, **more):
        said = G.call("git_show", {"rev": rev, **more}, repos=self.repo)
        self.assertFalse(said.error, said.text)
        return said

    def test_changed_lines_are_shown(self):
        text = self.show(self.second).text
        self.assertTrue(text.startswith(self.second), text[:100])
        self.assertIn("17 files changed", text)
        for path in self.FINE:
            with self.subTest(path=path):
                self.assertRegex(text, r"(?m)^diff --git .*" + path.replace(".", r"\."))
        self.assertEqual(text.count("+看得到 多一行"), len(self.FINE))

    def test_blocked_files_are_left_out(self):
        for rev in (self.first, self.second, f"{self.first[:12]}..{self.second[:12]}", self.renamed, f"{self.first[:12]}..{self.renamed[:12]}"):
            with self.subTest(rev=rev):
                said = self.show(rev)
                self.assertNotIn("藏起來", said.text)
                self.assertIn("DENY_PATH", said.text)  # 說一聲有東西沒列，她不會以為那個檔沒改
                self.assertIn("rule=DENY_PATH", said.stderr)
                patch = said.text.partition("\ndiff --git")[2]
                for path in self.BLOCKED:
                    self.assertNotRegex(patch, "/" + re.escape(path) + r"(?![\w.-])")

    def test_long_change_is_readable_to_the_end(self):
        parts, start = [], 0
        for _turn in range(20):
            body, _sep, tail = self.show(self.long, start=start).text.partition("\n…（還沒完")
            self.assertLessEqual(len(body), G.MAX_CHARS)
            parts.append(body)
            if not tail:
                break
            start = int(re.search(r"start=(\d+)", tail)[1])
        self.assertEqual(re.findall(r"(?m)^\+line (\d{5})$", "\n".join(parts)), [f"{i:05d}" for i in range(9000)])

    def test_enormous_change_says_it_was_cut(self):
        self.assertIn("改動內容太長，後面的沒有列", self.show(self.huge, start=7_995_000).text)

    def test_the_number_of_a_file_is_not_a_commit(self):
        """擋著的檔不能改用它的內容編號讀出來；資料夾編號、範圍兩端、指到檔案的 tag 也一樣。"""
        blob = G.git(self.repo, "rev-parse", f"{self.first}:.env")
        fine = G.git(self.repo, "rev-parse", f"{self.first}:docs/env.md")
        tree = G.git(self.repo, "rev-parse", f"{self.first}:runtime")
        G.git(self.repo, "tag", "-a", "-m", "t", "points-at-a-file", blob)
        for rev in (blob, blob[:12], fine, tree, f"{fine[:12]}..{blob[:12]}", "points-at-a-file"):
            with self.subTest(rev=rev):
                said = G.call("git_show", {"rev": rev}, repos=self.repo)
                self.assertTrue(said.error, said.text[:200])
                self.assertIn("GIT_REV", said.text)
                self.assertNotIn("藏起來", said.text)
        G.git(self.repo, "tag", "-a", "-m", "t", "v1", self.second)
        for rev in ("HEAD", "main", "v1", self.second, self.second[:8], f"{self.first[:12]}..{self.second[:12]}", "HEAD~1"):
            with self.subTest(rev=rev):
                said = G.call("git_show", {"rev": rev}, repos=self.repo)
                self.assertFalse(said.error, said.text[:200])

    def test_a_merge_shows_what_came_in(self):
        G.git(self.repo, "checkout", "-q", "-b", "side", self.renamed)
        self.write({"side.txt": "看得到 side\n", ".env": "藏起來 side\n"})
        self.commit("on the side")
        G.git(self.repo, "checkout", "-q", "main")
        G.git(self.repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
        text = self.show("HEAD").text
        self.assertIn("+看得到 side", text)
        self.assertNotIn("藏起來", text)


class Mounted(unittest.TestCase):
    """掛在她身上的那一列真的叫得動，而且是用現在的原始碼建的。"""

    def row(self, exe):
        with mock.patch.object(dsh_service, "GHREAD", Path(exe)):
            return dsh_service.ghread_row(dsh_service.ProfileSpec(name="main"))

    def test_the_mounted_command_answers(self):
        config = self.row(G.program())["insert"][0]["config"]
        ask = "".join(json.dumps(m) + "\n" for m in (request(1, "initialize"), request(2, "tools/call", name="git_log", arguments={"n": 1})))
        done = subprocess.run([config["command"], *config["args"]], input=ask.encode(), capture_output=True, timeout=60,
                              env={**os.environ, "GUARD_EVENTS_LOG": "off"}, creationflags=G.NOWIN)
        replies = [json.loads(x) for x in done.stdout.decode("utf-8").splitlines()]
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "ghread")
        self.assertFalse(replies[1]["result"]["isError"], replies[1])
        self.assertEqual(config["args"], ["--repos", str(dsh_service.ROOT), "--events-root", str(dsh_service.ROOT)])

    def test_missing_program_is_not_mounted_but_noticed(self):
        self.assertIsNone(self.row(BRIDGE / "nope.exe"))
        self.assertIn("ghread-mcp", dsh_service.ob_rows_wanted(dsh_service.ProfileSpec(name="main"))[0])  # 該開卻沒開 → plugins_alert

    def test_where_the_program_is(self):
        code = "import sys; sys.path[:0] = sys.argv[1:]; import test_dsh_service, dsh_service; print(dsh_service.GHREAD)"
        for custom, expected in (("", str(REPO_ROOT / "runtime" / "core-rs" / "ghread.exe")), ("C:\\x\\mine.exe", "C:\\x\\mine.exe")):
            with self.subTest(custom=custom):
                done = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(BRIDGE), str(BRIDGE / "tests")], capture_output=True, timeout=60,
                                      env={**os.environ, "DSH_LINE_GHREAD": custom}, creationflags=G.NOWIN)
                self.assertEqual(done.stdout.decode("utf-8").strip(), str(Path(expected)), done.stderr[-500:])

    def test_program_is_built_from_this_source(self):
        """改了 Rust 沒重建，掛上去的會是舊的，而且看不出來。"""
        exe = G.program()
        built = (exe.parent / "built.txt").read_text(encoding="utf-8").splitlines()[0]
        now = f"source {G.git(REPO_ROOT, 'rev-parse', 'HEAD:stack/core-rs')}"
        if built != now and REPO_ROOT not in exe.parents:
            self.skipTest("這個工作樹沒有自己的 exe，用的是主工作樹的，原始碼版本不同")
        self.assertEqual(built, now, "先跑 stack\\core-rs\\build.ps1（改動要先 commit）")


@unittest.skipUnless(os.name == "nt", "Windows")
class Swap(unittest.TestCase):
    """build.ps1 換檔：執行中的 exe 不能覆蓋，但可以改名。"""

    def test_program_is_replaced_while_it_runs(self):
        script = (BRIDGE.parent / "core-rs" / "build.ps1").read_text(encoding="utf-8")
        function = script[script.index("function Set-Program"):]
        function = function[:function.index("\n}") + 2]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            folder = Path(folder)
            live, first, second = folder / "live", folder / "first.exe", folder / "second.exe"
            first.write_bytes(G.program().read_bytes())
            second.write_bytes(first.read_bytes() + b"newer")

            def put(source):
                done = subprocess.run(["powershell", "-NoProfile", "-Command", "$ErrorActionPreference = 'Stop'\n" + function
                                       + f"\n$null = Set-Program '{source}' '{live}' 'demo'"], capture_output=True, timeout=60, creationflags=G.NOWIN)
                self.assertEqual(done.returncode, 0, done.stderr)

            def names():
                return sorted(p.name if p.name == "demo.exe" else p.name.split(".")[0] + ".*." + p.name.split(".", 2)[2] for p in live.iterdir())

            put(first)
            self.assertEqual(names(), ["demo.exe"])
            running = subprocess.Popen([str(live / "demo.exe"), "--repos", ""], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env={**os.environ, "GUARD_EVENTS_LOG": "off"}, creationflags=G.NOWIN)
            try:
                with self.assertRaises(OSError):  # 就是因為這樣才要改名
                    (live / "demo.exe").write_bytes(b"x")
                put(second)
                self.assertEqual((live / "demo.exe").read_bytes(), second.read_bytes())
                self.assertEqual(names(), ["demo.*.old.exe", "demo.exe"])
                put(second)  # 沒有變就不動
                self.assertEqual(len(names()), 2)
                out, _ = running.communicate(b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n', timeout=30)
                self.assertIn(b'"id": 1', out)  # 執行中的照樣回答
            finally:
                running.kill()
                running.wait()
            put(first)  # 再換一次：更早的那個清掉，只留前一個
            self.assertEqual(names(), ["demo.*.old.exe", "demo.exe"])


if __name__ == "__main__":
    unittest.main()

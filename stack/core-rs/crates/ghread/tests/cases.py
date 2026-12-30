"""The questions compare.py asks both programs. A case is one run of the program: a few input lines, one output.

`tool(...)` builds a tools/call line. `err="120"` says which error path of the old program the case is for. In input lines {REPO}, {TOP} etc. stand for paths that only exist while the
cases run.
"""
import base64
import json

API = "https://api.github.com"
CASES = []


class Case(dict):
    def __getattr__(self, name):
        return self.get(name)


def case(group, name, *lines, **more):
    assert name not in {c.name for c in CASES}, name
    CASES.append(Case(group=group, name=name, lines=list(lines), **more))


def msg(mid, method, **params):
    return json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params}, ensure_ascii=False)


def tool(name, mid=1, **args):
    return msg(mid, "tools/call", name=name, arguments=args)


def page(url="/", body=None, code=200, **more):
    """One pretend answer; a body that is not text is sent as JSON."""
    if body is not None:
        more["body"] = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return {"url": url if url.startswith("http") else API + url, "code": code, **more}


def b64(text):
    return base64.b64encode(text if isinstance(text, bytes) else text.encode("utf-8")).decode()


def file(text, path="a.md", **more):
    return {"path": path, "encoding": "base64", "content": b64(text), **more}


PING = msg("next", "ping")

# ---------------------------------------------------------------- A: protocol
case("A", "init", msg(1, "initialize", protocolVersion="2024-11-05"), '{"jsonrpc":"2.0","method":"notifications/initialized"}')
case("A", "init_default", msg(1, "initialize"))
case("A", "init_version_empty_or_number", msg(1, "initialize", protocolVersion=""), msg(2, "initialize", protocolVersion=5))
case("A", "init_version_chinese", msg(1, "initialize", protocolVersion="版本\t一"))
case("A", "ping_chinese_id", msg("甲", "ping"))
case("A", "list", msg(2, "tools/list"))
case("A", "bad_json", "{壞掉", PING, err="481")
case("A", "not_object", "[1,2]", '"text"', "5", "null", PING, err="436")
case("A", "unknown_method", msg(3, "沒有這個"), err="454")
case("A", "unknown_tool", tool("rm_rf"), err="452")
case("A", "bad_repo", tool("gh_repo", repo="../../etc"))
case("A", "bad_path", tool("gh_file", repo="a/b", path="../.env"))
case("A", "env_path", tool("gh_file", repo="a/b", path=".env"))
case("A", "bad_rev", tool("git_show", repo="{NAME}", rev="--output=x"))
case("A", "no_repo", tool("git_log", repo="沒有的專案"))
case("A", "bad_day", tool("git_log", repo="{NAME}", since="昨天"))
case("A", "blank_then_ping", "", "   ", "\t\x0b\x0c", msg(11, "ping"))
for name, raw in {"zero": "0", "minus_zero": "-0", "empty": '""', "false": "false", "null": "null", "list": "[1, {\"a\": null}]", "float": "1.50", "exponent": "1E3",
                  "tiny": "1e-7", "big_float": "1e16", "huge_int": "123456789012345678901234567890", "infinite": "1e999", "odd_text": '"\\u0001\\u007f\\u2028\\"\\\\\\/\\ud83d\\ude00"'}.items():
    case("A", f"id_{name}", f'{{"id": {raw}, "method": "ping"}}', f'{{"id": {raw}, "method": "nope"}}')
case("A", "no_id", '{"method": "ping"}', '{"method": "tools/call", "params": [1]}', PING)
case("A", "no_method", '{"id": 1}', '{"id": 2, "method": null}', '{"id": 3, "method": 5}', '{"id": 4, "method": ["ping", {"a": "it\'s", "b": true}]}')
case("A", "method_with_odd_characters", json.dumps({"id": 1, "method": ["\x7f\xa0\u200b\u3000中😀", "'", '"', "'\""]}))
case("A", "params_list", '{"id": 1, "method": "tools/call", "params": [1]}', '{"id": 2, "method": "ping", "params": [1]}', PING)
case("A", "params_empty_list", '{"id": 1, "method": "tools/call", "params": []}', '{"id": 2, "method": "initialize", "params": []}')
case("A", "params_text_or_number", '{"id": 1, "method": "initialize", "params": "x"}', '{"id": 2, "method": "initialize", "params": 0}', PING)
case("A", "initialize_params_list", '{"id": 1, "method": "initialize", "params": [1]}', PING, err="486")
case("A", "tool_name_odd", *(f'{{"id": {i}, "method": "tools/call", "params": {{"name": {raw}}}}}' for i, raw in enumerate(
    ['""', "null", "[]", '["gh_repo"]', "{}", "true", "1.0", "1e5", '"gh_repo "', '"GH_REPO"'], 1)))
case("A", "arguments_odd", *(f'{{"id": {i}, "method": "tools/call", "params": {{"name": "git_log", "arguments": {raw}}}}}' for i, raw in enumerate(
    ["null", "[1]", '"x"', "5", "{}"], 1)))
case("A", "arguments_missing", '{"id": 1, "method": "tools/call", "params": {"name": "gh_repo"}}')
case("A", "bom", "\ufeff" + PING, PING)
case("A", "windows_line_ends", PING + "\r", PING + " \r")
case("A", "two_on_one_line", PING + PING, PING)
case("A", "duplicate_keys", '{"id": 1, "method": "nope", "id": 2, "method": "ping"}')
case("A", "json_that_is_nearly_right", '{"id": 01, "method": "ping"}', '{"id": 1, "method": "ping",}', "{'id': 1}", '{"id": 1, "method": "pi\tng"}', '{"id": +1}', "", '{"id":1.,"method":"ping"}')
case("A", "deep_but_fine", '{"id": 1, "method": ' + "[" * 200 + "]" * 200 + "}")
case("A", "long_number", '{"id": ' + "9" * 4300 + ', "method": "ping"}', '{"id": ' + "9" * 4301 + ', "method": "ping"}', PING)
case("A", "not_utf8", PING, b"\xff\xfe{}", b'{"id": "\xe4\xb8", "method": "ping"}', PING)
case("A", "no_newline_at_the_end", PING, no_newline=True)
case("A", "nothing")

# ---------------------------------------------------------------- B: blocked
OLD_TEST = "test_ghread_mcp"
HOSTS = ["https://example.com/x", "http://api.github.com/repos/a/b", "https://api.github.com:8443/x", "https://github.com.evil.io/x", "http://127.0.0.1:18791/panel/api/keys"]
for i, url in enumerate(HOSTS):
    case("B", f"host_{i}", tool("gh_file", repo="o/r", path="a.bin"), pages=[page(body={"path": "a.bin", "download_url": url})], old="test_blocks_other_hosts", err="139" if i == 0 else None)
for i, url in enumerate(["https://api.github.com@evil.io/", "https://api.github.com.", "https:/api.github.com/x", "//api.github.com/x", "file:///C:/x", "https://[::1]/", "https://API.GitHub.com:80/", "x", " ",
                         "https://127.0.0.1/", "https://api.github.com%2F@evil.io/x", "https://api\u3002github.com/"]):
    case("B", f"host_odd_{i}", tool("gh_file", repo="o/r", path="a.bin"), pages=[page(body={"path": "a.bin", "download_url": url})])
case("B", "host_not_text", *(tool("gh_file", i, repo=f"o/r{i}", path="a.bin") for i in range(4)),
     pages=[page(f"/repos/o/r{i}/", {"path": "a.bin", "download_url": v}) for i, v in enumerate([5, ["https://api.github.com/"], {"a": 1}, True])])
for i, repo in enumerate(["octo", "octo/hello/../../users", "../x/y", "octo/hel lo", "a/b?x=1"]):
    case("B", f"repo_{i}", tool("gh_repo", repo=repo), old="test_bad_repo_names_blocked", err="167" if i == 0 else None)
for name, repo in {"missing": None, "zero": 0, "number": 5, "list": ["a/b"], "blank": "  ", "slashes": "///", "chinese": "作者/專案", "owner_39": "a" * 39 + "/b", "owner_40": "a" * 40 + "/b", "dash_first": "-a/b",
                   "name_101": "a/" + "b" * 101, "only_git": "a/.git", "three_parts": "a/b/c", "newline_inside": "a/b\nc", "full_width": "ａ/b", "address_short": "https://github.com/a",
                   "address_other": "https://gitlab.com/a/b", "address_upper": "https://GitHub.com/a/b", "address_upper_twice": "GITHUB.com/github.com/a/b"}.items():
    case("B", f"repo_{name}", tool("gh_repo", repo=repo), tool("gh_commit", 2, repo=repo, sha="abc"), pages=[page(body={"full_name": "x"})])
for i, path in enumerate(["runtime/private/store.sqlite3", ".env", "config/.env.local", "runtime/phone/line.clixml", "runtime/phone/app1-devices.json"]):
    case("B", f"deny_{i}", tool("gh_file", repo="octo/hello", path=path), old="test_deny_path_on_github", err="122" if i == 1 else None)
for i, path in enumerate(["RUNTIME\\Private\\x", "a/runtime//./private", "x/runtime/private/y/z", ".ENV", ".env.", ".env.example.bak", "a\\LINE.clixml", "app1-devices.tmp", ".env/", "runtime/private/"]):
    case("B", f"deny_odd_{i}", tool("gh_file", repo="octo/hello", path=path), tool("gh_commits", 2, repo="octo/hello", path=path), tool("git_log", 3, path=path))
case("B", "path_up", tool("gh_file", repo="o/r", path="../a"), err="120")
for name, path in {"up_middle": "a/../b", "up_backslash": "a\\..\\b", "absolute": "/etc/passwd", "absolute_backslash": "\\\\server\\x", "drive": "C:/x", "control": "a\x01b", "newline": "a\nb", "star": "a*", "quote": 'a"b',
                   "pipe": "a|b", "angle": "<a>", "question": "a?b", "chars_301": "中" * 301, "list": ["a"], "only_up": ".."}.items():
    case("B", f"path_{name}", tool("gh_file", repo="o/r", path=path), tool("git_log", 2, path=path))
for i, rev in enumerate(["--output=C:/x.txt", "HEAD:runtime/phone/line.clixml", "a b", "HEAD;whoami", "x" * 81]):
    case("B", f"rev_{i}", tool("git_show", rev=rev), old="test_bad_rev_blocked")
case("B", "rev_option", tool("git_show", rev="--output=x"), err="293")
case("B", "rev_odd", *(tool("git_show", i, rev=v) for i, v in enumerate(["-1", " -p", "HEAD@{1}", "中", ["a"], "a\nb", " "], 1)), tool("gh_commit", 20, repo="a/b"), tool("gh_commit", 21, repo="a/b", sha=0),
     tool("gh_file", 22, repo="a/b", ref="a b"), tool("gh_commits", 23, repo="a/b", ref="-x"), tool("git_log", 24, rev="a:b"))
case("B", "day_word", tool("git_log", since="昨天"), err="301")
case("B", "day_option", tool("git_log", since="--output=C:/x.txt"), old="test_bad_day_blocked_and_normal_days_not")
case("B", "day_odd", *(tool("git_log", i, until=v) for i, v in enumerate(["2025-1-01", "2025-01-01 ", "2025-01-01x", "20250101", "２０２５-01-0Ⅷ", 20250101, ["2025-01-01"], "2025-01-01\n2"], 1)),
     tool("gh_commits", 20, repo="a/b", since="x"), tool("gh_commits", 21, repo="a/b", until="x"))
case("B", "repo_unknown", tool("git_log", repo="沒有的專案"), err="318")
for i, repo in enumerate(["{PARENT}", "C:/Windows", "other-repo", "{REPO}/sub"]):
    case("B", f"local_{i}", tool("git_log", repo=repo), old="test_repo_outside_whitelist_blocked")
case("B", "local_nul", tool("git_log", repo="a\x00b"), tool("git_log", 2, repo="{REPO}\x00"), err="316")
case("B", "local_odd", *(tool("git_log", i, repo=v) for i, v in enumerate(["..", "{NAME}/", "{NAME}/..", "\\\\?\\", "CON", "{REPO}/.git", 5, ["{NAME}"], "*", "{TOP}"], 1)))
case("B", "local_two_repos_need_a_name", tool("git_log"), tool("git_show", 2, repo=""), repos="{REPO};{SPACED}")
case("B", "local_none_listed", tool("git_log"), tool("git_log", 2, repo="{REPO}"), repos="")
case("B", "local_deny_and_up", tool("git_log", path="runtime/private"), tool("git_log", 2, path="../outside"), old="test_deny_path_local")
case("B", "which_block_comes_first", tool("gh_commits", repo="x", path="..", since="x", ref="-"), tool("gh_commits", 2, repo="a/b", path="..", since="x", ref="-"), tool("gh_commits", 3, repo="a/b", path="..", ref="-"),
     tool("git_log", 4, repo="x", path="..", since="x", rev="-"), tool("git_log", 5, path="..", since="x", rev="-"), tool("git_log", 6, path="..", rev="-"), tool("gh_file", 7, repo="a/b", path="..", ref="-"))

# ---------------------------------------------------------------- C: must not be blocked
OK = [page(body=file("ok", "x"))]
COUNTER = [("octo/token-bucket", "README.md"), ("octo/hello", "docs/env.md"), ("octo/hello", ".env.example"), ("octo/hello", "tests/app1_vectors.json"), ("octo/hello", "docs/devices.json"),
           ("octo/hello", "notes/private-notes.md"), ("octo/hello", "runtime/privacy.md"), ("octo/secret-santa", "src/cookie_recipe.py")]
for i, (repo, path) in enumerate(COUNTER):
    case("C", f"fine_{i}", tool("gh_file", repo=repo, path=path), pages=OK, old="test_normal_counterexamples_not_blocked", fine=True)
for i, path in enumerate([".env.sample", ".ENV.Template", "environment/.envrc", "runtime/x/private", "private/runtime", "my-runtime/private", "line.clixml.md", "a..b/..c", "...", "中" * 300, "a b/c+d&e=f#g%20~.txt", "./x",
                          "a\\b", " spaced ", "runtime"]):
    case("C", f"fine_odd_{i}", tool("gh_file", repo="o/r", path=path), pages=OK, fine=True)
for i, repo in enumerate(["https://github.com/octo/hello", "http://github.com/octo/hello/", "github.com/octo/hello.git", "HTTPS://github.com/octo/hello/tree/main/x", " octo/hello ", "/octo/hello/", "o/" + "b" * 100, "a" * 39 + "/b",
                          "o/.github", "o/r.git.git", "1/2"]):
    case("C", f"repo_fine_{i}", tool("gh_repo", repo=repo), pages=[page(body={"full_name": "x"})], fine=True)
for i, rev in enumerate(["HEAD~3", "HEAD^", "main", "worktree-check-0123456789abcdef0"]):
    case("C", f"rev_fine_{i}", tool("git_show", rev=rev), old="test_good_revs_not_blocked", fine=True)
case("C", "rev_80", tool("git_show", rev="x" * 80), fine=True)
case("C", "day_fine", *(tool("git_log", i, since=v) for i, v in enumerate(["2025-12-01", "2026-02-28", " 2025-12-03 ", "", "9999-99-99"], 1)), old="test_bad_day_blocked_and_normal_days_not", fine=True)
case("C", "day_full_width", tool("gh_commits", repo="a/b", since="２０２５-01-02", until="٢٠٢٥-٠١-٠٢"), pages=[page(body=[])], fine=True)
case("C", "local_env_md", tool("git_log", path="docs/env.md", n=1), old="test_deny_path_local", fine=True)

# ---------------------------------------------------------------- D: what GitHub says
FACTS = {"full_name": "octo/hello", "description": "說明：\"hi\" 😀\n第二行", "language": "Python", "stargazers_count": 3, "forks_count": 0, "open_issues_count": 1.0, "default_branch": "main", "pushed_at": "2026-12-10T01:00:00Z",
         "updated_at": None, "license": {"spdx_id": "MIT", "name": "MIT License"}, "homepage": "", "archived": False}


def repo_case(name, body, **more):
    case("D", name, tool("gh_repo", repo="octo/hello"), pages=[page(body=body)], **more)


def commit(message="fix: thing\n\nbody", name="A", date="2026-12-10T01:00:00Z", sha="abcdef1234567890"):
    return {"sha": sha, "commit": {"author": {"name": name, "date": date}, "message": message}}


repo_case("repo_facts", FACTS, old="test_repo_info_no_token_get_only")
repo_case("repo_archived", {**FACTS, "archived": True, "homepage": "https://x.y"})
repo_case("repo_no_license", {**FACTS, "license": None})
repo_case("repo_license_odd", {**FACTS, "license": {"spdx_id": None, "name": "Other"}})
repo_case("repo_license_empty", {**FACTS, "license": {}})
repo_case("repo_license_text", {**FACTS, "license": "MIT"})
repo_case("repo_nested", {"description": {"a": ["x", None, True, 1.5, "it's"]}, "homepage": [], "language": {}, "archived": 0})
repo_case("repo_empty", {})
for code in (200, 201, 204, 301, 304, 401, 403, 404, 429, 500, 503):
    case("D", f"status_{code}", tool("gh_repo", repo="octo/nope"), tool("gh_commits", 2, repo="octo/nope"), tool("gh_commit", 3, repo="octo/nope", sha="a"), tool("gh_file", 4, repo="octo/nope"), pages=[page(body={}, code=code)],
         old="test_404_says_not_found" if code == 404 else None, err={404: "173 175 (155)", 403: "175", 500: "177"}.get(code))
for name, body in {"broken": "{壞", "empty": "", "null": "null", "bom": "\ufeff{}", "text": "\"x\"", "number": "5", "true": "true", "list": "[{}]", "two": "{} {}", "long_number": '{"stargazers_count": ' + "9" * 4301 + "}"}.items():
    case("D", f"json_{name}", tool("gh_repo", repo="o/r"), tool("gh_commits", 2, repo="o/r"), tool("gh_commit", 3, repo="o/r", sha="a"), tool("gh_file", 4, repo="o/r"), pages=[page(body=body)],
         err={"broken": "181", "list": "429 (AttributeError)"}.get(name))
case("D", "json_too_deep", tool("gh_repo", repo="o/r"), pages=[page(body='{"description": ', repeat=["[", 5000], tail="")])
case("D", "json_deep_but_fine", tool("gh_repo", repo="o/r"), pages=[page(body='{"description": ' + "[" * 300 + "]" * 300 + "}")])
case("D", "json_not_utf8", tool("gh_repo", repo="o/r"), pages=[page(b64=b64(b'{"description": "a\xe4\xb8b\xff\xed\xa0\x80c\xf0\x9f\x98"}'))])
case("D", "too_big", tool("gh_repo", repo="o/r"), pages=[page(body='{"description": "', repeat=["中文字", 900_000], tail='"}')])
case("D", "just_fits", tool("gh_repo", repo="o/r"), pages=[page(body='{"description": "', repeat=["0123456789", 799_998], tail='"}')])

case("D", "commits", tool("gh_commits", repo="octo/hello", limit=5, path="docs/env.md", ref="main"), tool("gh_commit", 2, repo="octo/hello", sha="abcdef1"),
     pages=[page("/repos/octo/hello/commits?", [commit()]), page("/repos/octo/hello/commits/abcdef1", {**commit(), "stats": {"additions": 3, "deletions": 1}, "files": [{"status": "modified", "filename": "a.py", "additions": 3, "deletions": 1}]})],
     old="test_commits_and_commit")
case("D", "commit_messages", tool("gh_commits", repo="o/r"), pages=[page(body=[commit(m) for m in (
    "one\r\ntwo", "one\u2028two", "one\x85two", "one\x0btwo", "one\x1ctwo", "\nsecond", "\r\r", "", None, "😀👨\u200d👩 表情", "  spaces  ", "tab\tend", "a\rb", "quote\"\\")])])
case("D", "commit_no_author", tool("gh_commits", repo="o/r"), pages=[page(body=[{"sha": "abc", "commit": {"author": None, "message": "m"}}, {"sha": None, "commit": None}, {}, {"sha": 12345678901, "commit": {"author": {}, "message": "x"}},
                                                                              {"sha": "中文字中文字中文字", "commit": {"author": {"name": 5, "date": "2026"}, "message": "x"}}])])
case("D", "commit_date_list", tool("gh_commits", repo="o/r"), pages=[page(body=[commit(date=list(range(12)))])])
for name, item in {"date_number": commit(date=5), "date_object": commit(date={"a": 1}), "message_number": commit(5), "message_list": commit(["a"]), "author_text": {"commit": {"author": "x"}}, "commit_text": {"commit": "x"},
                   "item_number": 5, "item_null": None, "date_and_message": commit(5, date=5)}.items():
    case("D", f"commit_odd_{name}", tool("gh_commits", repo="o/r"), tool("gh_commit", 2, repo="o/r", sha="a"), pages=[page("/repos/o/r/commits?", [item]), page("/repos/o/r/commits/", item)])
case("D", "commit_full_message", tool("gh_commit", repo="o/r", sha="v1/x^~2"), pages=[page(body={**commit("\x1c\n title\n\nbody \u3000\n"), "stats": {}, "files": [
    {"status": "renamed", "filename": "新 檔.py", "additions": None}, {}, {"filename": ["x"], "deletions": 1.5}]})])
case("D", "commit_without_stats", tool("gh_commit", repo="o/r", sha="a"), pages=[page(body={"commit": {"message": 5}, "stats": {"total": 1}, "files": None})])
for name, extra in {"stats_list": {"stats": [1]}, "files_text": {"files": "ab"}, "files_object": {"files": {"a": 1}}, "files_number": {"files": 5}, "files_true": {"files": True}, "files_zero": {"files": 0}, "files_numbers": {"files": [1]}}.items():
    case("D", f"commit_{name}", tool("gh_commit", repo="o/r", sha="a"), pages=[page(body={**commit(), **extra})])
case("D", "commits_none", tool("gh_commits", repo="o/r"), tool("gh_commits", 2, repo="o/r", page=2), tool("gh_commits", 3, repo="o/r", page=0), pages=[page(body=[])], err="236")
case("D", "commits_object", tool("gh_commits", repo="o/r"), tool("gh_commits", 2, repo="o/r", page="2"), pages=[page(body={"a": 1})])
case("D", "commits_full_page", tool("gh_commits", repo="o/r", limit=100, since="2026-12-01"), tool("gh_commits", 2, repo="o/r", limit=3, page=9), tool("gh_commits", 3, repo="o/r", limit=1, page=99999999999999999999),
     pages=[page(body=[commit(sha=f"{i:040x}") for i in range(100)])], old="test_commit_pages")
case("D", "commits_short_page", tool("gh_commits", repo="o/r", limit=100), pages=[page(body=[commit()] * 3)], old="test_commit_pages")
case("D", "limits_and_pages", *(tool("gh_commits", i, repo="o/r", limit=a, page=b) for i, (a, b) in enumerate([("abc", "abc"), ([1], [1]), ({}, {}), (0, 0), (-5, -5), (1000, 3), ("7", "8"), (" ７ ", "1_0"), (2.9, 2.9), (True, True),
                                                                                                          ("", ""), (10**30, 5), ("0x5", "1e2"), (None, None)], 1)), pages=[page(body=[commit()] * 2)], err="214 218")
case("D", "limit_infinite", '{"id": 1, "method": "tools/call", "params": {"name": "gh_commits", "arguments": {"repo": "o/r", "limit": 1e999}}}',
     '{"id": 2, "method": "tools/call", "params": {"name": "gh_commits", "arguments": {"repo": "o/r", "page": -1e999}}}', pages=[page(body=[])])
case("D", "query_everything", tool("gh_commits", repo="o/r", limit=2, page=3, since="2026-01-02", until="2026-03-04", path="a b/中+文&.txt", ref=" feature/x~1^ "), pages=[page(body=[])])

case("D", "file_readme", tool("gh_file", repo="octo/hello"), pages=[page("/repos/octo/hello/readme", {"path": "README.md", "encoding": "base64", "content": base64.encodebytes("標題\r\n\n內文 😀\n".encode() * 9).decode()})])
case("D", "file_ref", tool("gh_file", repo="o/r", ref=" v1/x "), tool("gh_file", 2, repo="o/r", path="a/b c.md", ref="main"), pages=OK)
for name, content in {"no_padding": "QQ", "one_character": "Q", "padding_early": "QQ==QUJD", "junk": "Q!U@J#D\n", "url_alphabet": "-_-_", "not_ascii": "QUé=", "only_padding": "====", "not_utf8": b64(b"\xff\xe4\xb8a"), "nul": b64("a\x00b")}.items():
    case("D", f"file_b64_{name}", tool("gh_file", repo="o/r"), pages=[page(body={"path": "x", "encoding": "base64", "content": content})], err="278" if name == "no_padding" else None)
case("D", "file_b64_not_text", *(tool("gh_file", i, repo=f"o/r{i}") for i in range(3)), pages=[page(f"/repos/o/r{i}/", {"encoding": "base64", "content": v}) for i, v in enumerate([5, ["QQ=="], True])])
case("D", "file_folder", tool("gh_file", repo="o/r", path="src"), pages=[page(body=[{"type": "dir", "path": "src/中"}, {"type": "file", "path": "src/a b"}, {"name": "x"}, {"type": None, "path": 5}])])
case("D", "file_folder_empty", tool("gh_file", repo="o/r", path="src"), tool("gh_file", 2, repo="o/r", path="src", start=3), pages=[page(body=[])])
case("D", "file_folder_odd", tool("gh_file", repo="o/r", path="src"), pages=[page(body=["x"])])
RAW = "https://raw.githubusercontent.com/o/r/main/big.txt"
case("D", "file_download", tool("gh_file", repo="o/r", path="big.txt"), pages=[page(body={"path": "big.txt", "encoding": "none", "content": "", "download_url": RAW}), page(RAW, "大檔\r\n內容")])
case("D", "file_download_fails", tool("gh_file", repo="o/r", path="big.txt"), pages=[page(body={"path": "big.txt", "download_url": RAW}), page(RAW, "x", 404)], err="283")
case("D", "file_download_204", tool("gh_file", repo="o/r", path="big.txt"), pages=[page(body={"path": "big.txt", "download_url": RAW}), page(RAW, "", 204)])
case("D", "file_download_address_odd", *(tool("gh_file", i, repo=f"o/r{i}", path="a") for i in range(5)), pages=[*(page(f"/repos/o/r{i}/", {"path": "a", "download_url": u}) for i, u in enumerate(
    [" https://RAW.githubusercontent.com:443/x ", "https://api.github.com:/y#part", "https://api.github.com:99999/", "https://a℀b@api.github.com/", "https://[x]/"])), page("https://", "got it")])
case("D", "file_no_content", tool("gh_file", repo="o/r", path="x"), tool("gh_file", 2, repo="o/s", path="x"), pages=[page("/repos/o/r", {"path": "x"}), page("/repos/o/s", {"path": "x", "content": "abc", "encoding": "utf-8"})], err="285")
case("D", "file_leads_to_key_file", tool("gh_file", repo="o/r"), pages=[page(body=file("K=1", "config/.env"))], err="273")
case("D", "file_path_odd", *(tool("gh_file", i, repo=f"o/r{i}") for i in range(4)), pages=[page(f"/repos/o/r{i}/", {**file("ok"), "path": v}) for i, v in enumerate([None, 5, ["runtime/private"], ""])])
case("D", "file_path_missing", tool("gh_file", repo="o/r"), pages=[page(body={"encoding": "base64", "content": b64("ok")})])

# ---------------------------------------------------------------- E: page by page
LONG = "\n".join(f"第{i:05d}行" for i in range(9000))


def starts(*values, text=LONG, **more):
    return [tool("gh_file", i, repo="o/r", path="a.md", start=v, **more) for i, v in enumerate(values, 1)], [page(body=file(text))]


def paged(name, values, text=LONG, **more):
    lines, pages = starts(*values, text=text)
    case("E", name, *lines, pages=pages, **more)


HEAD = len("a.md\n\n")


def following_pages(text, size=20_000):
    """The starts she is told one after the other: each page ends after its last line break."""
    found = [0]
    while found[-1] + size < len(text):
        found.append(text.rindex("\n", 0, found[-1] + size) + 1)
    return found


paged("whole_file", following_pages("a.md\n\n" + LONG), old="test_long_file_to_the_end")
SHORT = "".join(f"{i:02d} " for i in range(30))  # enough to see where the page starts
for size in (19_999, 20_000, 20_001, 40_000):
    paged(f"exactly_{size}", [0, 20_000], "中" * (size - HEAD))
paged("truncate_x", [None], "x" * 20_500, old="test_file_readme_and_truncate")
paged("no_line_breaks", [0, 20_000, 40_000, 40_001], "字😀" * 20_000)
paged("line_break_in_first_half_only", [0], "a" * 9_000 + "\n" + "b" * 30_000)
paged("line_break_just_before_half", [0], "a" * (9_999 - HEAD) + "\n" + "b" * 30_000)
paged("line_break_at_half", [0], "a" * (10_000 - HEAD) + "\n" + "b" * 30_000)
paged("line_break_last_in_page", [0], "a" * (19_999 - HEAD) + "\n" + "b" * 30_000)
paged("line_break_after_page", [0], "a" * (20_000 - HEAD) + "\n" + "b" * 30_000)
paged("many_line_breaks", [0], "a" * 15_000 + "\n" * 5_000 + "b" * 30_000)
paged("start_past_the_end", [HEAD + len(LONG), HEAD + len(LONG) - 1, HEAD + len(LONG) - 9, 999_999, 10**30], err="83")
paged("start_negative", [-1, -10**30], SHORT)
paged("start_text", ["5", "５", " 7 ", "1_0", "+3", "３.9", "3.9", "", "\x1c5", "٣"], SHORT)
paged("start_not_a_number", ["abc", [1], {"a": 1}, None, []], SHORT, err="96")
paged("start_fraction", [3.9, 0.5, -0.5, 1e4], SHORT)
paged("start_true_false", [True, False], SHORT)
case("E", "start_infinite", '{"id": 1, "method": "tools/call", "params": {"name": "gh_file", "arguments": {"repo": "o/r", "start": 1e400}}}', pages=OK)
case("E", "start_everywhere", tool("gh_repo", repo="o/r", start=3), tool("gh_commits", 2, repo="o/r", start=3), tool("gh_commit", 3, repo="o/r", sha="a", start=3), tool("git_log", 4, start=3), tool("git_show", 5, start=3),
     tool("gh_repo", 6, repo="o/r", start=9999), pages=[page("/repos/o/r/commits?", [commit()]), page("/repos/o/r/commits/", commit()), page("/repos/o/r", FACTS)])
case("E", "git_log_past_the_end", tool("git_log", n=2, start=999999), old="test_past_the_end_says_done")
case("E", "git_log_pages", tool("git_log", repo="{MANY_NAME}", since="2025-12-01"), tool("git_log", 2, repo="{MANY_NAME}", since="2025-12-01", start=19_900), repos="{REPO};{MANY}", old="test_whole_period_is_readable_to_the_end")

# ---------------------------------------------------------------- F: git on this computer
case("F", "log_default", tool("git_log"), old="test_real_git_log_and_show")
case("F", "show_default", tool("git_show"), old="test_real_git_log_and_show")
case("F", "log_by_name", tool("git_log", repo="{NAME}", n=2, rev="HEAD~3", path="docs"), old="test_real_git_log_and_show")
case("F", "log_by_path", tool("git_log", repo="{REPO}"), tool("git_log", 2, repo="{REPO}\\"), tool("git_log", 3, repo="{REPO_SLASH}"), tool("git_log", 4, repo=" {REPO} "))
case("F", "log_by_name_upper", tool("git_log", repo="{NAME_UPPER}", n=1), tool("git_log", 2, repo="{REPO_UPPER}", n=1))
case("F", "path_with_dots", tool("git_log", repo="{REPO}\\sub\\..", n=1), tool("git_log", 2, repo="{REPO}\\nope\\..", n=1), tool("git_log", 3, repo="{REPO}\\.", n=1), tool("git_log", 4, repo="{REPO}...", n=1), tool("git_log", 5, repo="{REPO}\\ ", n=1))
case("F", "path_in_git_form", tool("git_log", repo="\\\\?\\{REPO}", n=1), tool("git_log", 2, repo="{REPO_SLASH}/", n=1), tool("git_log", 3, repo="//?/{REPO_SLASH}", n=1), tool("git_log", 4, repo="\\\\.\\{REPO}", n=1))
case("F", "relative_path_from_inside", tool("git_log", repo=".", n=1), tool("git_log", 2, repo="sub\\..", n=1), tool("git_log", 3, repo="./", n=1), cwd="{REPO}")
case("F", "two_repos", tool("git_log", repo="{SPACED_NAME}"), tool("git_log", 2, repo="{NAME}", n=1), tool("git_show", 3, repo="{SPACED}"), repos=" {REPO} ; ;{SPACED};{REPO_UPPER};{TOP}\\nope")
case("F", "log_numbers", *(tool("git_log", i, n=v) for i, v in enumerate(["abc", [1], 0, -3, 1, 1.9, "２", True, 5000, None, ""], 1)), err="339")
case("F", "log_n_infinite", '{"id": 1, "method": "tools/call", "params": {"name": "git_log", "arguments": {"n": 1e999}}}')
case("F", "log_since", tool("git_log", since="2025-12-02"), tool("git_log", 2, since="2025-12-02", until="2025-12-03"), tool("git_log", 3, until="2025-12-02"), tool("git_log", 4, since="2025-12-01", n=5), tool("git_log", 5, since=" ", n=None),
     tool("git_log", 6, since="2025-12-01", n="abc"), old="test_since_until_and_n")
case("F", "log_since_full", tool("git_log", repo="{MANY_NAME}", since="2025-12-01", start=60_000), tool("git_log", 2, repo="{MANY_NAME}", since="2025-12-01", n=1000, start=50_000), tool("git_log", 3, repo="{MANY_NAME}", n=9999, start=60_000), repos="{REPO};{MANY}")
case("F", "log_nothing", tool("git_log", since="2099-01-01"), tool("git_log", 2, path="nope/nothing.txt"), err="356")
case("F", "log_path", tool("git_log", path="docs/a b.md"), tool("git_log", 2, path="docs\\a b.md"), tool("git_log", 3, path="文件/中文.md"), tool("git_log", 4, path="-x"), tool("git_log", 5, path="docs/[a].md"), tool("git_log", 6, path=":(top)x"))
case("F", "unknown_rev", tool("git_show", rev="nope"), tool("git_log", 2, rev="nope"), tool("git_log", 3, rev="nope", since="2025-12-01"), err="330")
case("F", "every_commit", *(tool("git_show", i, rev=f"HEAD~{i}") for i in range(12)))
case("F", "show_parts", tool("git_show", rev="HEAD^"), tool("git_show", 2, rev="main"), tool("git_show", 3, rev="v1"), tool("git_show", 4, rev=" HEAD "), tool("git_show", 5, rev="refs/heads/main"), tool("git_show", 6, rev="HEAD^^"))
# what a commit changed
CHANGES = {"last": "HEAD", "too_many_blocked": "HEAD~1", "merge": "HEAD~2", "private_folder": "HEAD~3", "nothing": "HEAD~4", "renames": "HEAD~5", "only_blocked": "HEAD~6", "every_file": "HEAD~7", "first": "HEAD~8", "tag": "v1"}
for name, rev in CHANGES.items():
    case("F", f"changes_{name}", tool("git_show", rev=rev), repos="{CHANGES}")
case("F", "changes_range", tool("git_show", rev="HEAD~8..HEAD~4"), tool("git_show", 2, rev="HEAD^-"), repos="{CHANGES}")
case("F", "changes_pages", *(tool("git_show", i, rev="HEAD~8", start=v) for i, v in enumerate([5, 4000, 999999], 1)), repos="{CHANGES}")
case("H", "record_left_out", tool("git_show", rev="HEAD~7"), tool("git_show", 2, rev="HEAD"), repos="{CHANGES}", events="file")
case("F", "repo_without_commits", tool("git_log"), tool("git_show", 2), repos="{EMPTY}")
case("F", "folder_that_is_no_repo", tool("git_log"), repos="{PLAIN}", err="330")
case("F", "folder_that_is_gone", tool("git_log"), repos="{TOP}\\gone")
case("F", "git_says_a_lot_and_fails", tool("git_log"), tool("git_show", 2), env={"PATH": "{FAKEGIT}", "FAKEGIT_FAILS": "1"}, err="330", needs="env")
case("F", "git_missing", tool("git_log"), tool("git_show", 2), env={"PATH": "{PLAIN}"}, err="326", needs="env")
case("F", "git_never_ends", tool("git_log"), PING, env={"PATH": "{FAKEGIT}"}, err="326", needs="env", slow=True)

# ---------------------------------------------------------------- G: redirects (the rules are also tested in Rust alone, tests/redirects.rs)
START, OTHER = API + "/repos/o/r", API + "/repositories/1"


def redirect(name, *pages, **more):
    case("G", f"go_{name}", tool("gh_repo", repo="o/r"), pages=list(pages), **more)


END = page(OTHER, {"full_name": "moved"})
for code in (301, 302, 303, 307, 308, 300, 305, 399):
    redirect(f"status_{code}", page(START, code=code, location=OTHER), END)
redirect("off_github", page(START, code=302, location="https://evil.example/steal"), old="test_redirect_off_github_blocked")
for i, to in enumerate(["http://api.github.com/x", "https://api.github.com:8443/x", "ftp://api.github.com/x", "file:///c:/x", "javascript:alert(1)", "//evil.example/x", "https://api.github.com:x/", "https://[/", "",
                        "//api.github.com/repositories/1", "/repositories/1", "../../repositories/1", "?a=b", "#x", " https://api.github.com/repositories/1", "https://API.github.com/repositories/1", "/repositories/1?q=a b\xe9\xff"]):
    redirect(f"to_{i}", page(START + "?", {"full_name": "with a query"}), page(API + "/repositories/1", {"full_name": "moved"}), page("https://API", {"full_name": "upper"}), page(START, code=302, location=to))
redirect("no_location", page(START, code=302))
redirect("ten_hops", *(page(f"{API}/h{i:02d}", code=302, location=f"/h{i + 1:02d}") for i in range(10)), page(f"{API}/h10", {"full_name": "end"}), page(START, code=302, location="/h01"))
redirect("eleven_hops", *(page(f"{API}/h{i:02d}", code=302, location=f"/h{i + 1:02d}") for i in range(11)), page(f"{API}/h11", {"full_name": "end"}), page(START, code=302, location="/h01"))
redirect("same_address_again", page(START, code=307, location=START))
redirect("two_in_a_circle", page(API + "/a", code=301, location="/b"), page(API + "/b", code=301, location="/a"), page(START, code=301, location="/a"))
redirect("download", page(START + "/readme", {"path": "x", "download_url": RAW}), page(RAW, code=302, location="https://raw.githubusercontent.com/z"), page("https://raw.githubusercontent.com/z", "text"))

# ---------------------------------------------------------------- H: the record of blocks
BLOCKS = {"GH_PATH": tool("gh_file", repo="a/b", path="../x"), "DENY_PATH": tool("gh_file", repo="a/b", path=".env"), "GH_NAME": tool("gh_repo", repo="x"), "GIT_REV": tool("git_show", rev="-x"), "GIT_DAY": tool("git_log", since="x"),
          "GIT_REPO": tool("git_log", repo="x"), "GH_HOST": tool("gh_file", repo="a/b", path="x")}
for rule, line in BLOCKS.items():
    case("H", f"record_{rule}", line, pages=[page(body={"download_url": "https://evil.example/"})], events="file", err="76 427" if rule == "GH_NAME" else None)
case("H", "record_returned_path", tool("gh_file", repo="a/b"), pages=[page(body=file("x", "runtime/private/x"))], events="file")
case("H", "record_all", *BLOCKS.values(), tool("git_log", 9), pages=[page(body={"download_url": "https://evil.example/"})], events="file")
case("H", "record_new_folder", *BLOCKS.values(), pages=[page(body={"download_url": "https://evil.example/"})], events="folder/sub/file")
case("H", "record_nothing_blocked", tool("git_log"), events="file")
case("H", "record_off", *BLOCKS.values(), pages=[page(body={"download_url": "https://evil.example/"})], events="off")
case("H", "record_off_upper", *BLOCKS.values(), pages=[page(body={"download_url": "https://evil.example/"})], events="OFF")
case("H", "record_to_a_folder", *BLOCKS.values(), pages=[page(body={"download_url": "https://evil.example/"})], events="{PLAIN}", err="74 (guard_events 64)")
case("H", "record_module_missing", *BLOCKS.values(), pages=[page(body={"download_url": "https://evil.example/"})], events="off", old_alone=True, err="74")
case("H", "record_events_root", *BLOCKS.values(), pages=[page(body={"download_url": "https://evil.example/"})], events="root")

# ---------------------------------------------------------------- I: a server on this computer, through the real network code
for name, what in {"ok": "/ok", "chunked": "/chunked", "slow_but_fine": "/slow", "no_length": "/no-length", "status_404": "/404", "silent": "/silent", "half_then_silent": "/half-silent", "half_then_closed": "/half-closed",
                   "chunked_half_then_closed": "/chunked-closed", "closed_at_once": "/closed", "not_http": "/garbage"}.items():
    case("I", f"net_{name}", tool("gh_repo", repo="o/r"), PING, pages=[page(real="{SERVER}" + what)], needs="server", err={"half_then_silent": "429 (TimeoutError)"}.get(name))
case("I", "net_nobody_there", tool("gh_repo", repo="o/r"), PING, pages=[page(real="{CLOSED}/x")], needs="server", err="429 (URLError)")
case("I", "net_download", tool("gh_file", repo="o/r", path="x"), pages=[page(RAW, real="{SERVER}/text"), page(body={"path": "x", "download_url": RAW})], needs="server")

# ---------------------------------------------------------------- known differences: checked apart, never counted as equal
KNOWN = {
    "not JSON although Python takes it": "NaN, Infinity or half of a surrogate pair in the input: the old program took it and could even stop for good; the new one answers with a parse error. DSH (Node) never sends these.",
    "line break at the end of a repo name": "The old pattern let one line break through, and the request failed later; the new one blocks it at once.",
    "nested deeper than Python takes": "From 995 levels on the old program ended for good; the new one answers with a parse error and goes on.",
}
case("K", "nan", '{"id": NaN, "method": "ping"}', PING, known="not JSON although Python takes it", want=["Parse error", '"id": "next"'])
case("K", "infinity", '{"id": 1, "method": "ping", "params": {"a": -Infinity}}', PING, known="not JSON although Python takes it", want=["Parse error", '"id": "next"'])
case("K", "half_a_pair", '{"id": "\\ud83d", "method": "ping"}', PING, known="not JSON although Python takes it", want=["Parse error", '"id": "next"'])
case("K", "nested_too_deep", '{"id": 1, "method": "ping", "params": ' + "[" * 994 + "]" * 994 + "}", PING, known="nested deeper than Python takes", want=["Parse error", '"id": "next"'])
case("K", "repo_with_line_break", tool("gh_repo", repo="a/b\n.git"), pages=[page(body={"full_name": "x"})], known="line break at the end of a repo name", want=["GH_NAME"])

ERROR_PATHS = [
    ("76 427", "擋下 → 「沒讀：…（規則）」", "record_GH_NAME"), ("120", "GH_PATH", "path_up"), ("122", "DENY_PATH（參數）", "deny_1"), ("139", "GH_HOST", "host_0"), ("167", "GH_NAME", "repo_0"),
    ("273", "DENY_PATH（回來的路徑）", "file_leads_to_key_file"), ("293", "GIT_REV", "rev_option"), ("301", "GIT_DAY", "day_word"), ("318", "GIT_REPO", "repo_unknown"),
    ("74", "記紀錄失敗也照樣擋（舊版旁邊沒有 guard_events.py）", "record_module_missing"), ("guard_events 64", "檔案寫不進去也照樣擋", "record_to_a_folder"), ("83", "已經讀完", "start_past_the_end"), ("96", "start 不是數字", "start_not_a_number"), ("214 218", "limit、page 不是數字", "limits_and_pages"),
    ("339", "n 不是數字", "log_numbers"), ("155 173", "GitHub 404", "status_404"), ("175", "GitHub 403", "status_403"), ("177", "其他狀態碼", "status_500"), ("181", "回的不是 JSON", "json_broken"), ("236", "沒有 commit、翻到最後", "commits_none"),
    ("278", "base64 解不開", "file_b64_no_padding"), ("283", "下載檔案失敗", "file_download_fails"), ("285", "沒有內容可看", "file_no_content"), ("316", "路徑解析失敗", "local_nul"), ("326", "git 不存在", "git_missing"), ("326", "git 逾時", "git_never_ends"),
    ("330", "git 回失敗", "unknown_rev"), ("356", "沒有 commit", "log_nothing"), ("429", "其他例外：AttributeError", "json_list"), ("429", "其他例外：URLError", "net_nobody_there"), ("429", "其他例外：TimeoutError", "net_half_then_silent"),
    ("436", "不是物件", "not_object"), ("452", "沒有這個工具", "unknown_tool"), ("454", "沒有這個方法", "unknown_method"), ("481", "解析錯誤", "bad_json"), ("486", "內部錯誤，下一則還能回", "initialize_params_list"),
]

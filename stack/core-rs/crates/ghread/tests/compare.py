"""Asks ghread the questions in cases.py and compares the answers byte for byte with the right ones.

The right ones are what the Python program it replaced answered. With --old it can still be asked itself (from a checkout before that: it needs its neighbours).

    python -X utf8 compare.py                 all cases (builds the Rust side first)
    python -X utf8 compare.py --mutants       breaks the Rust program on purpose, one place at a time: every one must be noticed
    python -X utf8 compare.py --record        saves golden/, which tests/golden.rs replays without Python: the old answers with
                                              --old; without it only what the new program now answers differently on purpose.
                                              The names are listed: read the difference in git before committing it
    options: --only TEXT (part of a case name), --out FOLDER (compare.txt and error_paths.txt), --old FILE (ghread_mcp.py),
             --coverage (which lines of the old program no case reached), --no-build

Compared for every case: everything on stdout, every request that would go to GitHub, the guard event file (times hidden)
and the block lines on stderr. GitHub is a list of pages (cases.py); on the old side it sits under urllib's own redirect and
error handling, so those rules are compared as well.
"""
import argparse
import base64
import concurrent.futures
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE = HERE.parents[2]
GOLDEN = HERE / "golden"
TOP = CORE.parents[1]
TARGET = Path(os.environ["LOCALAPPDATA"]) / "xl-rust" / "target"
BUILT = TARGET / ("main" if (TOP / ".git").is_dir() else TOP.name)  # as in build.ps1
QUIET = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
NET_TIMEOUT = 2.5  # seconds; the real 20 are compared once, with git


# ---------------------------------------------------------------- the old program with a pretend GitHub (child process)
def run_old(spec_file):
    """Runs the untouched ghread_mcp.py; only the https connection is replaced."""
    import email.message
    import http.client
    import importlib.util
    import io
    import urllib.request
    import urllib.response

    spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
    reached = set()
    if spec.get("coverage"):
        def trace(frame, event, _arg):
            if frame.f_code.co_filename != spec["old"]:
                return None
            reached.add(frame.f_lineno)
            return trace
        sys.settrace(trace)
    loader = importlib.util.spec_from_file_location("ghread_mcp", spec["old"])
    ghread = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(ghread)
    seen = []

    class PretendGitHub(urllib.request.HTTPSHandler):
        def https_open(self, request):
            seen.append(f"{request.get_header('Accept')} {request.full_url}")
            assert request.get_method() == "GET" and request.get_header("User-agent") == "ghread/1.0 (read-only)"
            assert {k.lower() for k, _ in request.header_items()} <= {"accept", "user-agent", "host"}  # nothing that identifies us
            page = next((p for p in spec["pages"] if request.full_url.startswith(p["url"])), None)
            assert page, "unexpected address"
            if "real" in page:
                local = urllib.request.Request(page["real"], headers=dict(request.header_items()))
                local.timeout = request.timeout
                return self.do_open(http.client.HTTPConnection, local)
            body = base64.b64decode(page["b64"]) if "b64" in page else page.get("body", "").encode()
            unit, times = page.get("repeat", ["", 0])
            headers = email.message.Message()
            if page.get("location") is not None:
                headers["Location"] = page["location"]
            answer = urllib.response.addinfourl(io.BytesIO(body + unit.encode() * times + page.get("tail", "").encode()), headers, request.full_url, page["code"])
            answer.msg = "pretend"
            return answer

    ghread._OPENER = urllib.request.build_opener(ghread._SameHostsRedirect(), PretendGitHub())  # noqa: SLF001
    ghread.HTTP_TIMEOUT = spec["timeout"]
    try:
        ghread.main(["--repos", spec["repos"]])
    finally:
        sys.settrace(None)
        Path(spec["seen"]).write_text("".join(f"{x}\n" for x in seen), encoding="utf-8", newline="\n")
        if spec.get("coverage"):
            Path(spec["coverage"]).write_text(json.dumps(sorted(reached)))


# ---------------------------------------------------------------- the place where the cases run
def commit_stream(commits):
    """git fast-import input with fixed names and times, so that the commit ids never change."""
    out = b""
    for number, (author, when, message, changes, *merge) in enumerate(commits, 1):
        message = message if isinstance(message, bytes) else message.encode("utf-8")
        author = author if isinstance(author, bytes) else author.encode("utf-8")
        out += b"commit refs/heads/main\nmark :%d\nauthor %s <a@example.com> %d +0800\ncommitter C <c@example.com> %d +0800\ndata %d\n%s\n" % (number, author, when, when, len(message), message)
        if number > 1:
            out += b"from :%d\n" % (number - 1)
        for other in merge:
            out += b"merge :%d\n" % other
        for change in changes:
            path, text = change if isinstance(change, tuple) else (change, None)
            out += path.encode("utf-8") + b"\n" + (b"" if text is None else b"data %d\n%s\n" % (len(text.encode("utf-8")), text.encode("utf-8")))
        out += b"\n"
    last = b"from :%d\n\n" % len(commits)
    return out + b"reset refs/tags/v1\nfrom :2\n\nreset refs/heads/worktree-check-0123456789abcdef0\n" + last + b"done\n"


def demo_stream():
    day = 86400
    t = 1764547200
    add = "M 100644 inline "
    return commit_stream([
        ("Ann", t, "first commit\n", [(add + "docs/env.md", "a\nb\nc\n"), (add + '"docs/a b.md"', "x\n" * 30), (add + "文件/中文.md", "中文\n"), (add + "docs/[a].md", "z\n")]),
        (b"J\xf6rg \xff", t + 60, "author name that is not UTF-8", [(add + "docs/env.md", "a\nB\nc\n")]),
        ("王小明", t + day, "中文訊息 😀\n\n第二段\n\n- 一\n- 二\n", [(add + "src/main.py", "print(1)\n" * 20)]),
        ("Ann", t + day + 60, "odd\x85line\u2028breaks\x0b in \x1c the subject\n\nbody\r\nwith returns\r", [(add + "src/util.py", "x = 1\n")]),
        ("Ann", t + 2 * day, "rename and delete\n", ["R src/util.py src/tools/helper.py", "D docs/[a].md", (add + "-x", "dash\n")]),
        ("Ann", t + 2 * day + 60, "", [(add + "empty message.txt", "e\n")]),
        ("Bob \"B\" O'Neil", t + 3 * day, "   spaces   and\ttab  \n\n\n\ntrailing   \n\n", [(add + "docs/env.md", "".join(f"{i}\n" for i in range(500)))]),
        ("Ann", t + 3 * day + 60, b"message \xe4\xb8 that is not UTF-8\n", [(add + "bin.dat", "a\x00b\x00")]),
        ("Ann", t + 4 * day, "many files\n", [(add + f"many/file{i:02d}.txt", "1\n" * (i + 1)) for i in range(40)]),
        ("Ann", t + 4 * day + 60, "long subject " + "很長的標題" * 60 + "\n", [(add + "many/very/long/path/that/git/has/to/shorten/in/its/statistics/because/it/is/long.txt", "1\n")]),
        ("Ann", t + 5 * day, "merge\n", [(add + "m.txt", "m\n")], 3),
        ("Ann", t + 5 * day + 60, "docs again\n", ["D docs/env.md", (add + "docs/env.md", "new\n")]),
        ("Ann", t + 5 * day + 120, "last\n\nwith a body\n", [(add + "last.txt", "last\n")]),
    ])


def changes_stream():
    """Commits that touch files nobody may read, next to files with similar names. Lines of the first say HIDDEN, of the others OPEN."""
    t = 1767225600
    lines = lambda word, n, change="": "".join(f"{word} {i}{change if i == 3 else ''}\n" for i in range(n))  # noqa: E731
    add = "M 100644 inline "
    blocked = [".env", "config/.env.local", "runtime/private/store.txt", "runtime/private/deep/er.md", "sub/Runtime/PRIVATE/x.md", "runtime/phone/line.clixml", "runtime/phone/app1-devices.json", ".ENV.production"]
    fine = [".env.example", "docs/env.md", "my.env", "notes/private-notes.md", "runtime/privacy.md", "runtime/public/private/a.md", "devices.json", "src/token_bucket.py", "文件/說明 一.md"]
    every = lambda change: [(add + f'"{p}"', lines("HIDDEN" if p in blocked else "OPEN", 12, change)) for p in blocked + fine]  # noqa: E731
    return commit_stream([
        ("Ann", t, "everything new\n", every("")),
        ("Ann", t + 60, "a line in every file\n", every(" changed")),
        ("Ann", t + 120, "only files nobody may read\n", [(add + p, lines("HIDDEN", 9)) for p in blocked[:4]]),
        ("Ann", t + 180, "names change across the line, both ways\n", ["R config/.env.local config/settings.txt", (add + "config/settings.txt", lines("HIDDEN", 12, " again")), "R docs/env.md runtime/private/env.md", (add + "runtime/private/env.md", lines("HIDDEN", 1) + lines("OPEN", 12)), "R my.env your.env", (add + "your.env", lines("OPEN", 12, " again")), (add + "docs/new.md", lines("OPEN", 3))]),
        ("Ann", t + 240, "nothing changed\n", []),
        ("Ann", t + 300, "one thousand files in the private folder\n", [(add + f"runtime/private/many/{'long-name-' * 8}{i:04d}.txt", "HIDDEN\n") for i in range(1000)] + [(add + "docs/new.md", lines("OPEN", 4))]),
        ("Ann", t + 360, "merge\n", [(add + ".env", lines("HIDDEN", 5)), (add + "docs/new.md", lines("OPEN", 5))], 2),
        ("Ann", t + 420, "too many of them to name each\n", [(add + f"{'very-long-folder-name/' * 6}{i:03d}/.env", "HIDDEN\n") for i in range(300)] + [(add + "docs/new.md", lines("OPEN", 6))]),
        ("Ann", t + 480, "mode, binary, no line break at the end\n", ["M 100755 inline docs/new.md\ndata 5\nOPEN", (add + "bin.dat", "OPEN\x00\x01"), "D devices.json"]),
    ])


def many_stream():
    return commit_stream([("t", 1764547200 + i * 60, f"commit number {i:04d}", []) for i in range(1, 1006)])


class World:
    """A temporary folder with the repos, and the names cases use for them."""

    def __init__(self, built):
        self.top = Path(tempfile.mkdtemp(prefix="ghread-compare-")).resolve()
        self.config = self.top / "gitconfig"
        self.config.write_text("")
        repo, spaced, many, empty, plain, fake, changes = (self.top / n for n in ("Demo程式", "second repo", "many", "empty", "plain", "fakegit", "changes"))
        for path in (repo / "sub", spaced, many, empty, plain, fake, changes):
            path.mkdir(parents=True)
        for path, stream in ((repo, demo_stream()), (spaced, demo_stream()), (many, many_stream()), (changes, changes_stream()), (empty, None)):
            self.git(path, "init", "-q", "-b", "main")
            if stream:
                self.git(path, "fast-import", "--quiet", stdin=stream)
        shutil.copy(built / "examples" / "fakegit.exe", fake / "git.exe")
        self.server = LocalServer()
        self.names = {"REPO": str(repo), "REPO_UPPER": str(repo).upper(), "REPO_SLASH": str(repo).replace("\\", "/"), "NAME": repo.name, "NAME_UPPER": repo.name.upper(), "PARENT": str(self.top), "TOP": str(self.top),
                      "SPACED": str(spaced), "SPACED_NAME": spaced.name, "MANY": str(many), "MANY_NAME": many.name, "EMPTY": str(empty), "CHANGES": str(changes), "PLAIN": str(plain), "FAKEGIT": str(fake), "SERVER": self.server.address, "CLOSED": self.server.closed}

    def git_env(self):
        return {"GIT_CONFIG_GLOBAL": str(self.config), "GIT_CONFIG_NOSYSTEM": "1"}

    def git(self, path, *args, stdin=None):
        subprocess.run(["git", "-C", str(path), *args], input=stdin, check=True, capture_output=True, creationflags=QUIET, env={**os.environ, **self.git_env()})

    def fill(self, text, inside_json=False):
        for name, value in self.names.items():
            text = text.replace("{%s}" % name, json.dumps(value, ensure_ascii=False)[1:-1] if inside_json else value)
        return text

    def close(self):
        self.server.close()
        for _ in range(20):  # the fake git may still be ending
            shutil.rmtree(self.top, onexc=None, ignore_errors=True) if sys.version_info >= (3, 12) else shutil.rmtree(self.top, onerror=make_writable)
            if not self.top.exists():
                return
            time.sleep(0.5)
        print("left behind:", self.top)


def make_writable(remove, path, _error):
    try:
        os.chmod(path, 0o700)
        remove(path)
    except OSError:
        pass


class LocalServer:
    """Answers the way real servers do when things go wrong."""

    def __init__(self):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.address = "http://127.0.0.1:%d" % self.listener.getsockname()[1]
        self.unused = socket.socket()
        self.unused.bind(("127.0.0.1", 0))  # bound but not listening: connecting is refused
        self.closed = "http://127.0.0.1:%d" % self.unused.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def close(self):
        self.listener.close()
        self.unused.close()

    def accept(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.answer, args=(connection,), daemon=True).start()

    def answer(self, connection):
        with connection:
            request = b""
            while b"\r\n\r\n" not in request:
                piece = connection.recv(4096)
                if not piece:
                    return
                request += piece
            head, _, _ = request.partition(b"\r\n\r\n")
            path = head.split(b" ")[1].decode()
            asked = {line.split(b":")[0].lower() for line in head.split(b"\r\n")[1:]}
            body = json.dumps({"full_name": "o/r", "description": "本機 " + ",".join(sorted(a.decode() for a in asked - {b"connection"}))}, ensure_ascii=False).encode()
            sized = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body)
            chunk = b"%x\r\n%s\r\n" % (len(body), body)
            half = len(body) // 2
            try:
                if path == "/ok":
                    connection.sendall(sized + body)
                elif path == "/text":
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\n\xe4\xb8\xad\r\n.")
                elif path == "/chunked":
                    connection.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + chunk + b"0\r\n\r\n")
                elif path == "/no-length":
                    connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n" + body)
                elif path == "/slow":  # longer in all than the time limit, but never silent that long
                    connection.sendall(sized)
                    for i in range(0, len(body), len(body) // 5):
                        time.sleep(NET_TIMEOUT / 3)
                        connection.sendall(body[i:i + len(body) // 5])
                elif path == "/404":
                    connection.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}")
                elif path == "/silent":
                    time.sleep(NET_TIMEOUT * 3)
                elif path == "/half-silent":
                    connection.sendall(sized + body[:half])
                    time.sleep(NET_TIMEOUT * 3)
                elif path == "/half-closed":
                    connection.sendall(sized + body[:half])
                elif path == "/chunked-closed":
                    connection.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + chunk[:half])
                elif path == "/garbage":
                    connection.sendall(b"what is this\r\n\r\n")
            except OSError:
                pass


# ---------------------------------------------------------------- running one case
class Result(dict):
    __getattr__ = dict.get


def run_case(case, side, world, args):
    """side: old, new (with a pretend GitHub) or shipped (the real ghread.exe, only for cases without pages)."""
    work = Path(tempfile.mkdtemp(prefix=f"{side}-", dir=world.top))
    env = {**os.environ, **world.git_env(), "PYTHONDONTWRITEBYTECODE": "1", "GUARD_EVENTS_LOG": "off"}
    env.update({k: world.fill(v) for k, v in (case.env or {}).items()})
    events, root = None, []
    if case.events in ("file", "folder/sub/file"):
        events = work / case.events
        env["GUARD_EVENTS_LOG"] = str(events)
    elif case.events == "root" and side == "old":  # the old program found its root by itself; the file is what counts
        events = work / "file"
        env["GUARD_EVENTS_LOG"] = str(events)
    elif case.events == "root":
        del env["GUARD_EVENTS_LOG"]
        root = ["--events-root", str(work)]
        events = work / "runtime" / "guard-events" / time.strftime("events-%Y%m.jsonl")
    elif case.events:
        env["GUARD_EVENTS_LOG"] = world.fill(case.events)
    repos = world.fill("{REPO}" if case.repos is None else case.repos)
    pages = json.loads(world.fill(json.dumps(case.pages or [], ensure_ascii=False), inside_json=True))
    seen = work / "seen.txt"
    timeout = NET_TIMEOUT if case.needs == "server" else 20
    if side == "old":
        program = args.old
        if case.old_alone:  # without guard_events.py next to it
            program = Path(shutil.copy(args.old, work))
        spec = {"old": str(program), "pages": pages, "repos": repos, "seen": str(seen), "timeout": timeout, "coverage": str(work / "lines.json") if args.coverage else None}
        (work / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        command = [sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), "--run-old", str(work / "spec.json")]
    elif side == "new":
        (work / "pages.json").write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
        command = [str(args.built / "examples" / "ghread_fixture.exe"), "--repos", repos, "--pages", str(work / "pages.json"), "--seen", str(seen), "--timeout-ms", str(int(timeout * 1000)), *root]
    else:
        # It has the real network code, so there is no way out: every address goes to a port nobody listens on.
        env.update(HTTPS_PROXY=world.server.closed, HTTP_PROXY=world.server.closed, ALL_PROXY=world.server.closed, NO_PROXY="")
        command = [str(args.built / "ghread.exe"), "--repos", repos, *root]
    stdin = b"\n".join(line if isinstance(line, bytes) else world.fill(line, inside_json=True).encode("utf-8") for line in case.lines)
    stdin += b"" if case.no_newline or not case.lines else b"\n"
    started = time.time()
    done = subprocess.run(command, input=stdin, capture_output=True, timeout=120, env=env, cwd=world.fill(case.cwd) if case.cwd else work, creationflags=QUIET)
    stderr = done.stderr.decode("utf-8", "replace")
    record = events.read_bytes() if events and events.exists() else b""
    result = Result(
        out=done.stdout, seen=seen.read_text(encoding="utf-8") if seen.exists() else "",
        events=re.sub(rb'"ts": "\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d"', b'"ts": "(time)"', record).decode("utf-8"),
        blocks=re.findall(r"ghread block rule=\w+ kind=\w+|\w+ failed \(\w+\)", stderr), code=done.returncode, stderr=stderr, seconds=time.time() - started)
    if side == "old" and args.coverage and (work / "lines.json").exists():
        result["lines"] = json.loads((work / "lines.json").read_text())
    shutil.rmtree(work, ignore_errors=True)
    return result


PARTS = ("out", "seen", "events", "blocks", "code")


def differences(case, expected, got, parts=PARTS):
    found = []
    for part in parts:
        a, b = expected[part], got[part]
        if a == b:
            continue
        if part == "out":
            at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            show = lambda raw: raw[max(0, at - 60):at + 100].decode("utf-8", "replace")  # noqa: E731
            found.append(f"stdout, byte {at} (lengths {len(a)} and {len(b)})\n      old …{show(a)!r}\n      new …{show(b)!r}")
        else:
            found.append(f"{part}\n      old {a!r:.600}\n      new {b!r:.600}")
    return found


# ---------------------------------------------------------------- golden files
def save_golden(cases, results):
    GOLDEN.mkdir(exist_ok=True)
    texts, rows = [], []

    def share(value):
        """Long texts are stored once."""
        if len(value) < 2000:
            return value
        if value not in texts:
            texts.append(value)
        return {"text": texts.index(value)}

    for case in cases:
        if case.known:
            continue
        old = results[case.name]
        row = {k: case[k] for k in ("group", "name", "repos", "env", "cwd", "events", "needs", "slow", "no_newline") if case.get(k) is not None}
        row["lines"] = [{"b64": base64.b64encode(x).decode()} if isinstance(x, bytes) else share(x) for x in case.lines]
        row["pages"] = [{k: share(v) if k in ("body", "b64") else v for k, v in p.items()} for p in case.pages or []]
        row.update(out=[share(x) for x in old.out.decode("utf-8").splitlines(keepends=True)] if len(old.out.decode().splitlines()) == old.out.count(b"\n") else [share(x + "\n") for x in old.out.decode("utf-8").split("\n")[:-1]],
                   seen=old.seen, record=old.events)
        rows.append(row)
    body = ",\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    shared = ",\n".join(json.dumps(text, ensure_ascii=False) for text in texts)
    (GOLDEN / "cases.json").write_text(f'{{"texts": [\n{shared}\n],\n"cases": [\n{body}\n]}}\n', encoding="utf-8", newline="\n")
    (GOLDEN / "demo.fi").write_bytes(demo_stream())
    (GOLDEN / "many.fi").write_bytes(many_stream())
    (GOLDEN / "changes.fi").write_bytes(changes_stream())


def load_golden():
    data = json.loads((GOLDEN / "cases.json").read_text(encoding="utf-8"))
    whole = lambda x: data["texts"][x["text"]] if isinstance(x, dict) else x  # noqa: E731
    return {row["name"]: Result(out="".join(map(whole, row["out"])).encode("utf-8"), seen=row["seen"], events=row["record"]) for row in data["cases"]}


# ---------------------------------------------------------------- mutants
# (file, right text, wrong text)
MUTANTS = {
    "lengths count bytes": ("pytext/src/text.rs", "text.char_indices().nth(n).map_or(text.len(), |(at, _)| at)", "(n..).find(|&i| text.is_char_boundary(i)).unwrap()"),
    "no space after the comma": ("pytext/src/json.rs", 'if first { Ok(()) } else { out.write_all(b", ") }', 'if first { Ok(()) } else { out.write_all(b",") }'),
    "one key file is not blocked": ("ghread/src/guard.rs", '"app1-devices.tmp"];', '"app1-devices.tm"];'),
    "example settings are blocked": ("ghread/src/guard.rs", '".env.example", ', '".env.examples", '),
    "full-width digits are no numbers": ("pytext/src/text.rs", "(c - zero < 10).then(|| (c - zero) as u8)", "(c - zero < 1).then(|| (c - zero) as u8)"),
    "strip leaves U+001C": ("pytext/src/text.rs", "c.is_whitespace() || ('\\u{1c}'..='\\u{1f}').contains(&c)", "c.is_whitespace()"),
    "splitlines ignores U+0085": ("pytext/src/text.rs", "| '\\u{85}' ", ""),
    "a page may be cut one line late": ("pytext/src/text.rs", "half + at + 1", "half + at"),
    "one more character before the end": ("pytext/src/text.rs", "if start + limit >= total", "if start + limit > total"),
    "a redirect is not checked": ("ghread/src/net.rs", "            check(&next)?;\n", ""),
    "one redirect too many": ("ghread/src/net.rs", "MAX_HOPS: usize = 10", "MAX_HOPS: usize = 11"),
    "a rare status is not a redirect": ("ghread/src/net.rs", "301 | 302 | 303 | 307 | 308", "301 | 302 | 303 | 307"),
    "missing padding is accepted": ("pytext/src/b64.rs", "if !complete && data.len() % 4 != 0", "if !complete && data.len() % 4 == 1"),
    "null prints as nothing": ("pytext/src/value.rs", 'Value::Null => out.push_str("None")', 'Value::Null => out.push_str("")'),
    "an infinite number is no error": ("ghread/src/lib.rs", 'Err(Failure::Raised("OverflowError"))', "Ok(unusable.into())"),
    "the record ends lines with \\n": ("guardlog/src/lib.rs", '"\\r\\n")).is_err()', '"\\n")).is_err()'),
    "blocks are not recorded": ("ghread/src/guard.rs", "    log.block(rule, kind);\n", ""),
    "git errors are cut one character late": ("ghread/src/local.rs", "pytext::strip(&err), 300)", "pytext::strip(&err), 301)"),
    "the drop of a silent server has another name": ("ghread/src/net.rs", 'ureq::Error::Timeout(_) => "TimeoutError"', 'ureq::Error::Timeout(_) => "URLError"'),
    "a rename away from a key file is shown": ("ghread/src/local.rs", "names.iter().any(|name|", "names.last().into_iter().any(|name|"),
    "a rename into the private folder is shown": ("ghread/src/local.rs", "names.iter().any(|name|", "names.first().into_iter().any(|name|"),
    "more than the private folder is left out": ("ghread/src/local.rs", "return Some(&path[..end]);", "return path.split_once('/').map(|(top, _)| top);"),
    "key files are left out but it is not recorded": ("ghread/src/local.rs", 'let _ = block(&self.log, "DENY_PATH", "path", "");', ""),
    "a merge shows no contents": ("ghread/src/local.rs", '"--diff-merges=first-parent", ', ""),
    "a crash ends the program": ("mcpio/src/lib.rs", "Ok(Err(Internal)) | Err(_) => Some(error", 'Ok(Err(Internal)) => panic!(), Err(_) => Some(error'),
}


def build(*args, core=CORE):
    done = subprocess.run(["powershell", "-NoProfile", "-File", str(core / "build.ps1"), *args], capture_output=True, creationflags=QUIET)
    if done.returncode:
        sys.exit("the build failed:\n" + (done.stdout + done.stderr).decode("utf-8", "replace")[-3000:])


def run_mutants(cases, golden, world, args, say):
    copy = world.top / "mutant-copy"  # apart from the cases: one of them wants a folder that is in no repo
    core = copy / "stack" / "core-rs"
    shutil.copytree(CORE, core, copy_function=shutil.copy)  # new file times, or cargo would take the last run's result
    # build.ps1 finds the main checkout through .git
    (copy / ".git").write_text(f"gitdir: {git_folder()}\n", encoding="utf-8")
    flags = ("build", "--profile", "mutant", "--locked", "-j", "4", "-p", "ghread", "--examples")
    args.built = TARGET / copy.name / "mutant"
    build(*flags, core=core)
    cases = [c for c in cases if not c.slow]

    def differing():
        """Asked twice, so that a busy computer (some cases have time limits) does not count as noticing."""
        first = {name for name, _ in run_all(cases, golden, "new", world, args)}
        return [name for name, _ in run_all([c for c in cases if c.name in first], golden, "new", world, args)]

    unexpected = differing()
    say(f"unchanged copy: {len(unexpected)} of {len(cases)} cases differ {unexpected or ''}")
    survivors = ["unchanged copy"] if unexpected else []
    for name, (file, right, wrong) in MUTANTS.items():
        path = core / "crates" / file
        source = path.read_text(encoding="utf-8")
        assert source.count(right) >= 1, f"{name}: the text to break is not in {file}"
        path.write_text(source.replace(right, wrong), encoding="utf-8", newline="\n")
        build(*flags, core=core)
        noticed = differing()
        path.write_text(source, encoding="utf-8", newline="\n")
        say(f"{'noticed ' if noticed else 'MISSED  '} {name}: {len(noticed)} cases differ, e.g. {', '.join(noticed[:3])}")
        if not noticed:
            survivors.append(name)
    say(f"{len(MUTANTS) - len([s for s in survivors if s in MUTANTS])} of {len(MUTANTS)} deliberate mistakes noticed")
    return not survivors


def git_folder():
    dot = TOP / ".git"
    if dot.is_file():
        return dot.read_text(encoding="utf-8").strip().removeprefix("gitdir: ")
    return (dot / "worktrees" / "any").as_posix()  # only the three levels above it are used


ASKED_AGAIN = []


def run_undisturbed(case, side, world, args):
    """Git gets 20 seconds in both programs. On a computer with too much to do even a small git needs longer, and the
    answer then says nothing about the program: whatever took that long is asked again, on either side, at most twice."""
    for _ in range(3):
        start = time.monotonic()
        got = run_case(case, side, world, args)
        if case.slow or time.monotonic() - start < 19:
            break
        ASKED_AGAIN.append(f"{case.name} ({side})")
    return got


def run_all(cases, expected, side, world, args, keep=None):
    """Yields (name, differences) for the cases where `side` does not answer as expected."""
    def one(case):
        got = run_undisturbed(case, side, world, args)
        if keep is not None:
            keep[case.name] = got
        parts = [p for p in PARTS if p in expected[case.name] and not (side == "shipped" and p == "seen")]
        return case.name, differences(case, expected[case.name], got, parts)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        return [(name, found) for name, found in pool.map(one, cases) if found]


# ---------------------------------------------------------------- main
def shown(raw, limit=400):
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    return text if len(text) <= limit else f"{text[:limit // 2]} …（共 {len(text)} 字）… {text[-limit // 2:]}"


def error_report(paths, cases, old, new, ok):
    lines = ["# 錯誤路徑逐一對", "行號是舊版 ghread_mcp.py 的。每列：輸入、舊輸出、新輸出。", ""]
    missing = 0
    for line, what, name in paths:
        case = cases.get(name)
        if not case or name not in new:
            missing += 1
            lines.append(f"## 行 {line}：{what}\n  缺口：沒有案例 {name}\n")
            continue
        same = "一樣" if name in ok else "不一樣"
        lines += [f"## 行 {line}：{what}  [{name}]  → {same}", *(f"  輸入  {shown(x, 300)}" for x in case.lines)]
        lines += [f"  假網路 {shown(json.dumps(p, ensure_ascii=False), 200)}" for p in case.pages or []] + [f"  環境  {case.env}"] * bool(case.env)
        lines += [f"  舊    {shown(x)}" for x in old[name].out.decode("utf-8").split("\n")[:-1]] + [f"  新    {shown(x)}" for x in new[name].out.decode("utf-8").split("\n")[:-1]]
        lines.append("")
    lines += [f"列數 {len(paths)}，有案例 {len(paths) - missing}，缺 {missing}", "guard_events.py 47 行（次數不是數字）：從外面走不到，ghread 永遠傳預設值 1；Rust 的次數是 u32，型別上就不可能不是數字。"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for flag in ("--mutants", "--record", "--coverage", "--no-build"):
        parser.add_argument(flag, action="store_true")
    parser.add_argument("--only", default="")
    parser.add_argument("--old", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--run-old", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.run_old:
        return run_old(args.run_old)
    sys.path.insert(0, str(HERE))
    import cases as questions
    args.built = BUILT / "release"
    report = []

    def say(text):
        print(text, flush=True)
        report.append(text)

    if not args.no_build:
        build("-Fixture")
    cases = [c for c in questions.CASES if args.only in c.name]
    by_name = {c.name: c for c in cases}
    plain = [c for c in cases if not c.known]
    world, started = World(args.built), time.time()
    try:
        say(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {len(plain)} cases, {sum(len(c.lines) for c in plain)} input lines")
        if args.mutants:
            passed = run_mutants(plain, load_golden(), world, args, say)
        else:
            passed = compare(cases, plain, by_name, questions, world, args, say)
        say(f"{'PASS' if passed else 'FAIL'} in {time.time() - started:.0f} s")
    finally:
        world.close()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / ("mutants.txt" if args.mutants else "compare.txt")).write_text("\n".join(report) + "\n", encoding="utf-8", newline="\n")
    sys.exit(0 if passed else 1)


def compare(cases, plain, by_name, questions, world, args, say):
    old, new, saved, passed = {}, {}, {}, True
    if args.old:
        run_all(cases, {c.name: {} for c in cases}, "old", world, args, keep=old)
        source = f"the old program {args.old}"
    else:
        saved = load_golden()
        old = {c.name: saved.get(c.name, Result(out=b"", seen="", events="")) for c in plain}
        source = "the saved answers in golden/"
    wrong = dict(run_all(plain, old, "new", world, args, keep=new))
    replaced = [c.name for c in plain if c.name in wrong or c.name not in saved] if args.record and not args.old else []
    for name in replaced:
        say(f"  saved anew: {name}{'' if name in saved else ' (new case)'}")
        old[name] = new[name]
        wrong.pop(name, None)
    offline = [c for c in plain if not c.pages and not old[c.name].seen]  # never asks for an address
    for name, found in run_all(offline, old, "shipped", world, args):
        wrong[name] = wrong.get(name, []) + [f"(ghread.exe itself) {x}" for x in found]
    say(f"compared with {source}; {len(offline)} cases also with the program that is shipped")
    for group in sorted({c.group for c in plain}):
        of = [c for c in plain if c.group == group]
        say(f"  {group}: {len(of)} cases, {sum(c.name in wrong for c in of)} different")
    for name, found in wrong.items():
        passed = False
        say(f"DIFFERENT {name}\n    input {shown(repr(by_name[name].lines), 500)}\n    " + "\n    ".join(found))
    for case in plain:
        if case.fine and re.search("（G[HI]_|（GIT_|（DENY_", new[case.name].out.decode("utf-8")):
            passed = False
            say(f"BLOCKED although it should not be: {case.name}")
    for case in (c for c in cases if c.known):
        got = run_case(case, "new", world, args)
        fine = got.code == 0 and all(want in got.out.decode("utf-8") for want in case.want)
        passed &= fine
        was = f"\n      old exit {old[case.name].code} {shown(old[case.name].out, 200)!r}" if args.old else ""
        say(f"  known difference [{case.known}] {case.name}: {'as described' if fine else 'NOT as described'}{was}\n      new exit {got.code} {shown(got.out, 200)!r}")
    for reason, text in questions.KNOWN.items():
        say(f"  allowed: {reason}: {text}")
    if not args.only:
        left = without_a_place(questions, world, args)
        passed &= not left
        say(f"  ghread.exe with neither GUARD_EVENTS_LOG nor --events-root: {'wrote nothing' if not left else f'WROTE {left}'}")
    say(f"  asked again because the computer was too slow: {len(ASKED_AGAIN)} {ASKED_AGAIN or ''}")
    if args.record and (not passed or args.only):
        say("NOT saved: that needs all cases, and every one of them right")
    elif args.record:
        save_golden(cases, old)
        say(f"saved {GOLDEN / 'cases.json'}")
    elif args.old and (GOLDEN / "cases.json").is_file():
        golden = load_golden()
        stale = [c.name for c in plain if c.name not in golden or any(golden[c.name][p] != old[c.name][p] for p in ("out", "seen", "events"))]
        passed &= not stale
        say(f"  golden/: {len(golden)} cases, {len(stale)} not up to date {stale[:5] if stale else ''}")
    if args.coverage:
        coverage(old, args, say)
    if args.out and not args.only:
        args.out.mkdir(parents=True, exist_ok=True)
        ok = {c.name for c in plain} - set(wrong)
        (args.out / "error_paths.txt").write_text(error_report(questions.ERROR_PATHS, by_name, old, new, ok), encoding="utf-8", newline="\n")
        passed &= all(name in ok for _, _, name in questions.ERROR_PATHS)
    return passed


def without_a_place(questions, world, args):
    """Runs by hand must not reach the real record: blocks everything there is to block and returns the files that appeared."""
    work = Path(tempfile.mkdtemp(prefix="place-", dir=world.top))
    env = {k: v for k, v in {**os.environ, **world.git_env()}.items() if k != "GUARD_EVENTS_LOG"}
    lines = [world.fill(line, inside_json=True) for rule, line in questions.BLOCKS.items() if rule != "GH_HOST"]  # that one needs an answer first
    done = subprocess.run([str(args.built / "ghread.exe"), "--repos", world.names["REPO"]], input="\n".join(lines).encode(), capture_output=True, env=env, cwd=work, creationflags=QUIET, timeout=60)
    assert done.stdout.count(b'"isError": true') == len(lines), done.stdout
    here = [str(p) for p in work.rglob("*")]
    return here + [str(p) for p in (args.built / "runtime", TOP / "runtime" / "guard-events") if p.exists()]


def coverage(old, args, say):
    """Lines of the old program inside functions that no case reached."""
    import dis
    source = args.old.read_text(encoding="utf-8")
    lines, todo = set(), [c for c in compile(source, str(args.old), "exec").co_consts if hasattr(c, "co_code")]
    while todo:
        code = todo.pop()
        lines |= {line for _, line in dis.findlinestarts(code) if line}
        todo += [c for c in code.co_consts if hasattr(c, "co_code")]
    reached = {line for result in old.values() for line in result.lines or []}
    missed = sorted(lines - reached)
    say(f"  old program: {len(lines & reached)} of {len(lines)} lines inside functions were reached; not reached:")
    for line in missed:
        say(f"    {line}: {source.splitlines()[line - 1].strip()[:110]}")


if __name__ == "__main__":
    main()

"""測試用：找到 ghread（Rust 寫的，stack/core-rs）並叫它。開發用的那一份沒建過就直接失敗，不跳過（need.py）。

exe 找法：DSH_LINE_GHREAD → 這個工作樹的 runtime/core-rs → 主工作樹的 runtime/core-rs（只改 Python 的工作樹不用自己編）。
假的 GitHub 用旁邊 test/ghread_fixture.exe（同一套程式，只有網路換成網頁清單，不部署）。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import NamedTuple
from unittest import SkipTest

import need

TOP = Path(__file__).resolve().parents[3]
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_CHARS = 20000  # 一頁多少字（crates/ghread/src/lib.rs）


def git(folder, *args, stdin=None):
    return subprocess.run(["git", "-C", str(folder), *args], input=stdin, check=True, capture_output=True,
                          creationflags=NOWIN).stdout.decode("utf-8", "replace").strip()


def program():
    custom = os.environ.get("DSH_LINE_GHREAD")
    try:
        main = Path(git(TOP, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent
    except (OSError, subprocess.CalledProcessError):   # 下載壓縮檔、沒有用 git 的人
        main = TOP
    places = [Path(custom)] if custom else [top / "runtime" / "core-rs" / "ghread.exe" for top in (TOP, main)]
    for exe in places:
        if exe.is_file():
            return exe
    raise _missing(places[0])


def _missing(exe):
    return AssertionError(f"沒有 {exe}：先跑 stack\\core-rs\\build.ps1") if need.OURS else SkipTest(need.GHREAD)


def fixture():
    exe = program().parent / "test" / "ghread_fixture.exe"
    if not exe.is_file():
        raise _missing(exe)
    return exe


class Said(NamedTuple):
    """一次執行：每則回覆、標準錯誤輸出、送去 GitHub 的請求（「Accept 網址」一行一個）。"""
    replies: list
    stderr: str
    asked: list

    @property
    def text(self):
        return self.replies[-1]["result"]["content"][0]["text"]

    @property
    def error(self):
        return self.replies[-1]["result"]["isError"]


def send(*messages, repos="", pages=None, env=None):
    """把這幾則 JSON-RPC 訊息交給新開的一個 ghread。pages＝假的 GitHub（{網址開頭: (狀態碼, 內容)}，內容是 dict 就直接當那一頁的設定）；
    不給就用正式的 exe，網路指到沒人聽的埠，絕不會真的連出去。"""
    env = {**os.environ, "GUARD_EVENTS_LOG": "off", **(env or {})}
    with tempfile.TemporaryDirectory() as folder:
        command, seen = [str(program()), "--repos", str(repos)], Path(folder) / "seen.txt"
        if pages is None:
            env.update(dict.fromkeys(("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"), "http://127.0.0.1:9"), NO_PROXY="")
        else:
            rows = [{"url": url, "code": code, **(more if isinstance(more, dict) else {"body": more})}
                    for url, (code, more) in pages.items()]
            (Path(folder) / "pages.json").write_text(json.dumps(rows), encoding="utf-8")
            command = [str(fixture()), "--repos", str(repos), "--pages", str(Path(folder) / "pages.json"),
                       "--seen", str(seen)]
        done = subprocess.run(command, input="".join(json.dumps(m) + "\n" for m in messages).encode("utf-8"),
                              capture_output=True, timeout=120, env=env, creationflags=NOWIN)
        asked = seen.read_text(encoding="utf-8").splitlines() if seen.exists() else []
    stderr = done.stderr.decode("utf-8", "replace")
    if done.returncode:
        raise AssertionError(f"ghread 結束碼 {done.returncode}：{stderr[-500:]}")
    return Said([json.loads(line) for line in done.stdout.decode("utf-8").split("\n")[:-1]], stderr, asked)


def call(name, args, **more):
    """叫一次工具。"""
    return send({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, **more)

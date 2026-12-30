"""一條 cloudflared 臨時通道（quick tunnel）的開、看、認、關。夥伴 App 的（app_tunnel）和手機設定頁的（panel_tunnel）共用。

從 app_tunnel.py 原樣搬出來，抄誰寫在那支檔頭；分開是為了 App 沒開的時候不載入 App 那幾個模組。
"""
import asyncio
import logging
import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

LOG = logging.getLogger("xl_app.tunnel")
HOSTNAME = re.compile(r"^[a-z0-9-]+\.trycloudflare\.com$")
LOGS = Path(__file__).resolve().parents[2] / "runtime" / "app1"
FIND = ("Get-CimInstance Win32_Process -Filter \"Name='cloudflared.exe'\" | "
        "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }")


@dataclass
class Pipe:
    pid: int
    metrics: int
    url: str = ""
    process: object = None  # 自己開的才有；接手的是 None


def command_lines():
    """電腦上每個 cloudflared 的 [(pid, 命令列)]。"""
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                          "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + FIND], capture_output=True,
                         timeout=60, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    rows = (line.strip().partition(" ") for line in out.stdout.decode("utf-8", "replace").splitlines())
    return [(int(pid), command) for pid, _, command in rows if pid.isdigit()]


class Quick:
    """自己這個埠的 quick tunnel：開、看、認、關。App 的（Tunnel）和設定頁的（panel_tunnel）共用這一份。"""

    def __init__(self, port, metrics, *, command=None, logs=LOGS, clock=time.monotonic, every=5, ready_within=40,
                 reach=None, reach_every=10, reach_within=2700):
        self.command, self.target, self.metrics, self.logs = command, f"http://127.0.0.1:{port}", metrics, Path(logs)
        self.clock, self.every, self.ready_within = clock, every, ready_within
        self.now, self.up_since = None, 0
        self.reach, self.reach_every, self.reach_within = reach, reach_every, reach_within
        self.seen, self.reach_next = False, 0

    # ---------- 外面打得開了沒 ----------
    def _fresh(self, pipe):
        """換成這一條，從頭看它外面打不打得開。"""
        self.now, self.up_since, self.seen, self.reach_next = pipe, self.clock(), False, 0

    async def _reached(self):
        """現在這條從外面真的打得開（reach）了沒。通了就不再問；還沒通隔 reach_every 秒才再問。"""
        pipe = self.now
        if pipe and not self.seen and self.clock() >= self.reach_next:
            self.reach_next = self.clock() + self.reach_every
            if await self.reach(pipe.url) and pipe is self.now:
                self.seen = True
                LOG.info("tunnel reachable from outside after %ds", self.clock() - self.up_since)
        return self.seen

    def _never(self):
        """等了 reach_within 秒還是打不開：這條的網址不會有了，要另外開。"""
        return self.now is not None and not self.seen and self.clock() - self.up_since >= self.reach_within

    # ---------- 行程 ----------
    async def _mine(self):
        """只認命令列裡 --url 剛好是自己這個埠的。別的埠、別人的都不算。"""
        exact = re.compile(r"--url " + re.escape(self.target) + r"(?=\s|$)")
        return {pid: text for pid, text in await asyncio.to_thread(command_lines) if exact.search(text)}

    async def _stop(self, pipe):
        if pipe.process is not None:
            if pipe.process.poll() is None:
                pipe.process.terminate()
                await asyncio.to_thread(pipe.process.wait, 10)
        elif pipe.pid in await self._mine():  # 接手的：關之前再認一次，pid 可能已經換人用
            os.kill(pipe.pid, signal.SIGTERM)

    async def _ask(self, pipe):
        """(連上了沒, 網址)。問不到＝(None, "")。"""
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{pipe.metrics}", timeout=3, trust_env=False) as http:
                ready = (await http.get("/ready")).status_code == 200
                name = (await http.get("/quicktunnel")).json().get("hostname") or ""
        except (httpx.HTTPError, ValueError, AttributeError):
            return None, ""
        return ready, "https://" + name if HOSTNAME.match(name) else ""

    async def _open(self):
        """開一條新的，連上了才回；開不成就關掉、回 None。"""
        command = self.command or [shutil.which("cloudflared") or "cloudflared"]
        port = next(each for each in self.metrics if self.now is None or each != self.now.metrics)
        self.logs.mkdir(parents=True, exist_ok=True)
        with open(self.logs / f"cloudflared-{port}.log", "wb") as log:
            try:
                process = subprocess.Popen([*command, "tunnel", "--no-autoupdate", "--url", self.target, "--metrics",
                                            f"127.0.0.1:{port}"], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                LOG.error("tunnel not started (%s)", type(exc).__name__)
                return None
        pipe = Pipe(process.pid, port, process=process)
        until = self.clock() + self.ready_within
        try:
            while self.clock() < until and process.poll() is None:
                ready, pipe.url = await self._ask(pipe)
                if ready and pipe.url:
                    return pipe
                await asyncio.sleep(min(0.5, self.every))
        except asyncio.CancelledError:
            process.terminate()
            raise
        LOG.warning("tunnel did not become ready (metrics %d)", port)
        await self._stop(pipe)
        return None

    async def left_over(self):
        """上次開的、還在跑的：[(連上了沒, Pipe)]。"""
        found = []
        for pid, text in (await self._mine()).items():
            port = re.search(r"--metrics 127\.0\.0\.1:(\d+)", text)
            pipe = Pipe(pid, int(port[1]) if port else 0)
            ready, pipe.url = await self._ask(pipe) if port else (None, "")
            found.append((bool(ready and pipe.url), pipe))
        return found

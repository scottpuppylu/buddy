"""Discord 乾跑開關＋送出事件紀錄。

DISCORD_DRY_RUN=1 時，bridge 共用的 httpx client 打 https://discord.com 的每個 request（送訊息、改訊息、
輸入中、表情、附件、interaction callback）都不連 Discord：照 Discord 的回應形狀假裝成功，並在
DISCORD_DRY_RUN_LOG（預設 runtime\\discord-dry-run\\sends.jsonl）記一行 JSON（送出事件紀錄）。

- 用途：自驗按鈕、送出流程，不開測試帳號、不送真訊息。
- 預設關；沒設環境變數＝和以前一模一樣（mounts 是空的）。
- 只擋 bridge 自己的 REST 送出。discord.py 的 Gateway 連線和 interaction 的 defer 走 discord.py 自己的連線，不在這裡。
- 紀錄不寫 Authorization 標頭；附件只記檔名和大小。
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

import httpx

LOG = logging.getLogger("buddy.discord_dryrun")
ROOT = Path(__file__).resolve().parents[2]
ENV_ON = "DISCORD_DRY_RUN"
ENV_LOG = "DISCORD_DRY_RUN_LOG"
DEFAULT_LOG = ROOT / "runtime" / "discord-dry-run" / "sends.jsonl"
HOST = "https://discord.com"
UPLOAD_PATH = "/dry-run-upload/"
_IDS = itertools.count(990000000000000001)
_LOCK = threading.Lock()
_PART = re.compile(rb'name="(?P<name>[^"]+)"(?:; filename="(?P<file>[^"]*)")?\r\n(?:[^\r\n]+\r\n)*\r\n(?P<body>.*?)\r\n--',
                   re.S)


def enabled(environ=None) -> bool:
    return str((environ if environ is not None else os.environ).get(ENV_ON, "")).strip() == "1"


def log_path(environ=None) -> Path:
    raw = str((environ if environ is not None else os.environ).get(ENV_LOG, "")).strip()
    return Path(raw) if raw else DEFAULT_LOG


def _buttons(components):
    """components 裡每顆按鈕的 (label, custom_id／url)，給人看紀錄用。"""
    out = []
    for row in components or ():
        for item in (row.get("components") or ()) if isinstance(row, dict) else ():
            if isinstance(item, dict):
                out.append({"label": item.get("label"), "custom_id": item.get("custom_id"), "url": item.get("url"),
                            "disabled": bool(item.get("disabled")), "type": item.get("type")})
    return out


def _payload(request: httpx.Request) -> dict:
    """request body 摘要：JSON 照記（content、components…）；multipart 拆出 payload_json，檔案只記名字和大小。"""
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    body = request.content or b""
    if not body:
        return {}
    if media == "application/json":
        try:
            value = json.loads(body.decode("utf-8"))
        except ValueError:
            return {"bytes": len(body)}
        return value if isinstance(value, dict) else {"json": value}
    if media == "multipart/form-data":
        out, files = {}, []
        for part in _PART.finditer(body):
            if part.group("file") is not None:
                files.append({"field": part.group("name").decode("utf-8", "replace"),
                              "filename": part.group("file").decode("utf-8", "replace"),
                              "bytes": len(part.group("body"))})
            elif part.group("name") == b"payload_json":
                try:
                    out.update(json.loads(part.group("body").decode("utf-8")))
                except ValueError:
                    pass
        out["files"] = files
        return out
    return {"bytes": len(body), "media": media}


def _fake(request: httpx.Request, payload: dict) -> tuple[int, dict | None, str | None]:
    """照 Discord 的回應形狀假裝成功。回 (status, json, 假 id)。"""
    path, method = request.url.path, request.method
    parts = path.strip("/").split("/")
    channel = parts[3] if len(parts) > 3 and parts[2] == "channels" else None
    if path.startswith(UPLOAD_PATH):
        return 200, None, None
    if method == "POST" and path.endswith("/typing"):
        return 204, None, None
    if "/reactions/" in path or method == "DELETE" or "/interactions/" in path:
        return 204, None, None
    if method == "POST" and path.endswith("/attachments"):
        uploads = []
        for index, item in enumerate(payload.get("files") or ()):
            key = next(_IDS)
            uploads.append({"id": item.get("id", index) if isinstance(item, dict) else index,
                            "upload_url": f"{HOST}{UPLOAD_PATH}{key}", "upload_filename": f"dry/{key}"})
        return 200, {"attachments": uploads}, None
    if path.endswith("/messages") and method == "POST":
        new_id = str(next(_IDS))
        return 200, {"id": new_id, "channel_id": channel, "content": payload.get("content", "")}, new_id
    if "/messages/" in path and method == "PATCH":
        mid = parts[-1]
        return 200, {"id": mid, "channel_id": channel, "content": payload.get("content", "")}, mid
    return 200, {}, None


class DryRunTransport(httpx.AsyncBaseTransport):
    """https://discord.com 的假線路：不連網，記一行送出事件，回假成功。"""

    def __init__(self, path: Path | None = None, clock=time.time):
        self.path = Path(path) if path else log_path()
        self.clock = clock
        self.count = 0

    def _write(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        payload = _payload(request)
        status, body, fake_id = _fake(request, payload)
        record = {"t": round(self.clock(), 3), "dry_run": True, "method": request.method, "path": request.url.path,
                  "status": status, "id": fake_id}
        for key in ("content", "flags", "message_reference", "embeds", "files", "type"):
            if key in payload:
                record[key] = payload[key]
        components = payload.get("components")
        if components is None and isinstance(payload.get("data"), dict):  # interaction callback
            components = payload["data"].get("components")
            if "content" in payload["data"]:
                record["content"] = payload["data"]["content"]
        if components is not None:
            record["buttons"] = _buttons(components)
        self.count += 1
        try:
            self._write(record)
        except OSError as exc:  # 紀錄寫不進去也照樣假裝成功（乾跑本來就不送）
            LOG.warning("discord dry-run log write failed (%s)", type(exc).__name__)
        if body is None:
            return httpx.Response(status, request=request)
        return httpx.Response(status, json=body, request=request)


def mounts(environ=None) -> dict:
    """給 httpx.AsyncClient(mounts=...)：乾跑開著才把 discord.com 換成假線路；關著回空 dict（行為不變）。"""
    if not enabled(environ):
        return {}
    path = log_path(environ)
    LOG.warning("DISCORD_DRY_RUN=1: Discord REST sends are NOT delivered; events go to %s", path)
    return {HOST: DryRunTransport(path)}


def read_events(path: Path | None = None) -> list[dict]:
    """讀送出事件紀錄（測試、自驗用）。"""
    target = Path(path) if path else log_path()
    if not target.is_file():
        return []
    with open(target, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]

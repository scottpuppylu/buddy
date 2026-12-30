"""Discord：收發檔案、圖片、語音的共用小工具（不 import discord、不 import app）。

收：
- discord_gateway 把一則訊息的附件（最多 8 個）和文字說明包成一筆 media job：MEDIA_PREFIX + JSON
  {"src": "discord", "items": [{url, name, size, mime, duration}], "caption", "dropped", "skipped", "type"}。
- 只收 Discord CDN（cdn.discordapp.com、media.discordapp.net）的 https 網址；下載不帶 token、不跟轉址、
  邊下邊算大小（超過 20 MB 就停）。檔名去掉路徑字元和 Windows 保留名。

送：
- 工作模式（DSH）要把檔案傳給他：橋接每一輪開一個新資料夾（她的工作資料夾/buddy-outbox/<亂數>），只把資料夾告訴 DSH。
  做完只收資料夾下「直接放著」的一般檔案（不跟連結、不進子資料夾）、白名單副檔名、每個 20 MB 以內、最多 8 個；
  送完就刪。模型從頭到尾不能指定路徑。
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import stat
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

LOG = logging.getLogger("buddy.discord")
MEDIA_PREFIX = "\x01media "  # 和 app.MEDIA_PREFIX 一樣（測試對過）
SOURCE = "discord"
CDN_HOSTS = frozenset({"cdn.discordapp.com", "media.discordapp.net"})
VOICE_FLAG = 8192           # MessageFlags.is_voice_message
MAX_ITEMS = 8               # 和 LINE 的 MEDIA_MAX_FILES 一樣
MAX_BYTES = 20 * 1024 * 1024
NAME_MAX = 120
MIME_RE = re.compile(r"[a-z0-9][a-z0-9.+-]{0,63}/[a-z0-9][a-z0-9.+-]{0,127}")
RESERVED = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                      *(f"LPT{i}" for i in range(1, 10))})

ROOT = Path(__file__).resolve().parents[2]
OUTBOX_KEEP = 3600          # 沒送出去（例如出錯）的資料夾放超過 1 小時就清
OUTBOX_MAX = 8
OUTBOX_EXTS = frozenset({".md", ".txt", ".csv", ".tsv", ".json", ".log", ".py", ".pdf", ".docx", ".xlsx", ".pptx",
                         ".png", ".jpg", ".jpeg", ".gif", ".webp"})
TEXT_EXTS = frozenset({".md", ".txt", ".csv", ".tsv", ".json", ".log", ".py"})
OUTBOX_MIMES = {".md": "text/markdown", ".txt": "text/plain", ".csv": "text/csv", ".tsv": "text/tab-separated-values",
                ".json": "application/json", ".log": "text/plain", ".py": "text/x-python", ".pdf": "application/pdf",
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp"}
OUTBOX_NOTE = (  # 兩行：這一則的資料夾；收哪些檔。xl-host 把規則放在會話開頭帶一次，每一則只留資料夾的名字（xl_skills）
    "【回傳檔案】{folder}\n只收這些副檔名：{exts}；每個 20 MB 以內、最多 {count} 個。"
    "回覆裡說附了哪些檔就好，不寫路徑；不用傳檔就什麼都不用放。"
)


class Expired(Exception):
    """CDN 回 403／404／410：網址過期或檔案被刪了。"""


class TooBig(Exception):
    """下載中超過上限（宣告的大小不可信，邊下邊算）。"""


def cdn_url(url):
    """只收 Discord CDN 的 https 網址（不帶帳密、不指定別的埠）。"""
    if not isinstance(url, str) or len(url) > 2048:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "https" and (parts.hostname or "").lower() in CDN_HOSTS
            and port in (None, 443) and not parts.username and not parts.password)


def safe_name(name, fallback="file"):
    """附件檔名 → 安全檔名：只留最後一段、去掉控制字元和 Windows 不能用的字、保留名前面加底線、最長 120 字。"""
    name = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", name).strip(" .")
    if not name:
        return fallback
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.split(".")[0].upper() in RESERVED:
        stem = "_" + stem
    ext = ext[:16]
    stem = stem[:max(1, NAME_MAX - len(ext) - 1)] if ext else stem[:NAME_MAX]
    return f"{stem}.{ext}" if ext else stem


def clean_mime(value):
    mime = str(value or "").split(";")[0].strip().lower()
    return mime if MIME_RE.fullmatch(mime) else ""


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value >= 0:
        return value
    return None


def attachment_items(message):
    """discord.Message 的附件 → ([{url, name, size, mime, duration}], 不是 CDN 而略過的數量, 是不是語音訊息)。"""
    flags = getattr(message, "flags", None)
    value = getattr(flags, "value", flags)
    voice = isinstance(value, int) and not isinstance(value, bool) and bool(value & VOICE_FLAG)
    if not voice and getattr(flags, "voice", False) is True:
        voice = True
    items, skipped = [], 0
    for index, item in enumerate(getattr(message, "attachments", None) or ()):
        url = str(getattr(item, "url", "") or "")
        if not cdn_url(url):
            skipped += 1
            continue
        size = _number(getattr(item, "size", None))
        duration = _number(getattr(item, "duration", None))
        items.append({"url": url, "name": safe_name(getattr(item, "filename", ""), f"discord-{index + 1}"),
                      "size": int(size) if size is not None else None,
                      "mime": clean_mime(getattr(item, "content_type", "")),
                      "duration": float(duration) if duration is not None else None})
    return items, skipped, voice


def spoken(items, voice):
    """要轉文字的一則：語音訊息，或只有一個帶長度的音訊檔。"""
    if len(items) != 1:
        return False
    item = items[0]
    return bool(voice or (str(item.get("mime") or "").startswith("audio/") and item.get("duration")))


async def download(http, url, path, max_bytes=MAX_BYTES):
    """串流下載到 path；回傳 (MIME, bytes 數)。不帶任何 header（沒有 token）、不跟轉址。
    403／404／410 → Expired；超過上限 → TooBig（寫了一半的檔案由呼叫的人刪）。"""
    if not cdn_url(url):
        raise ValueError("not a discord cdn url")
    size = 0
    with open(path, "wb") as sink:
        async with http.stream("GET", url, timeout=120, follow_redirects=False) as response:
            if response.status_code in (403, 404, 410):
                raise Expired(str(response.status_code))
            if response.status_code != 200:
                raise httpx.HTTPStatusError(f"status {response.status_code}", request=response.request,
                                            response=response)
            declared = response.headers.get("content-length", "")
            if declared.isdecimal() and int(declared) > max_bytes:
                raise TooBig(declared)
            mime = clean_mime(response.headers.get("content-type"))
            async for part in response.aiter_bytes():
                size += len(part)
                if size > max_bytes:
                    raise TooBig(str(size))
                sink.write(part)
    return mime, size


# ---------- DSH 回傳檔案的資料夾 ----------

def outbox_root():
    """她的沙盒只能寫自己的工作資料夾，回傳資料夾要開在那裡面（設定頁換了資料夾就跟著換），不然檔案寫不進去、附不出來。"""
    if os.getenv("DSH_OUTBOX_DIR"):
        return Path(os.environ["DSH_OUTBOX_DIR"])
    import line_idle  # noqa: PLC0415
    import ob_options  # noqa: PLC0415
    return (ob_options.workdir_resolve()[0] or line_idle.workspace()) / "buddy-outbox"


def purge_outbox(root=None, now=None, keep=OUTBOX_KEEP):
    """清掉放太久的回傳資料夾（只動名字是 8 位（舊的 32 位）hex 的資料夾，不跟進連結）。"""
    root = Path(root or outbox_root())
    now = time.time() if now is None else now
    try:
        entries = list(os.scandir(root))
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        try:
            if (re.fullmatch(r"[0-9a-f]{8}|[0-9a-f]{32}", entry.name) and entry.is_dir(follow_symlinks=False)
                    and now - entry.stat(follow_symlinks=False).st_mtime > keep):
                shutil.rmtree(entry.path, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def new_outbox(root=None):
    root = Path(root or outbox_root())
    purge_outbox(root)
    folder = root / secrets.token_hex(4)  # 名字短：每一則都要帶給她，她也要照著打
    folder.mkdir(parents=True, exist_ok=False)
    return folder


def outbox_note(folder):
    return OUTBOX_NOTE.format(folder=folder, exts=" ".join(sorted(OUTBOX_EXTS)), count=OUTBOX_MAX)


def drop_outbox(folder):
    """沒用到（DSH 出錯）就整個刪掉，裡面的檔不送。"""
    shutil.rmtree(folder, ignore_errors=True)


def collect_outbox(folder, redact=None, max_bytes=MAX_BYTES, limit=OUTBOX_MAX):
    """回傳資料夾 → [{"name", "mime", "data"}]（照檔名排序）。只收直接放著的一般檔案、白名單副檔名、
    20 MB 以內、最多 8 個；文字檔先遮掉金鑰（redact）。讀完整個資料夾就刪掉，不留在 runtime。"""
    folder = Path(folder)
    out = []
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        entries = []
    for entry in entries:
        if len(out) >= limit:
            break
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode) or entry.is_symlink() or info.st_size > max_bytes or not info.st_size:
            continue
        ext = os.path.splitext(entry.name)[1].lower()
        if ext not in OUTBOX_EXTS:
            continue
        name = safe_name(entry.name, f"file{ext}")
        if os.path.splitext(name)[1].lower() != ext:
            continue
        try:
            with open(entry.path, "rb") as handle:
                data = handle.read(max_bytes + 1)
        except OSError:
            continue
        if len(data) > max_bytes:
            continue
        if ext in TEXT_EXTS and redact is not None:
            try:
                data = redact(data.decode("utf-8")).encode("utf-8")
            except UnicodeDecodeError:
                pass
        out.append({"name": name, "mime": OUTBOX_MIMES.get(ext, "application/octet-stream"), "data": data})
    shutil.rmtree(folder, ignore_errors=True)
    return out

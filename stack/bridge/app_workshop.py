"""創意工坊的外觀（手機聊天頁和浮著的那隻小的長什麼樣）。電腦去逛、下載、檢查，手機只跟電腦拿。

- 手機問 looks（一頁 12 個，帶預覽圖）→ 這裡拿目錄和預覽圖；問 look_get → 再看一次目錄（下架的不給）、下載、檢查、重新打包，手機用 blob_get 拿。
- 只逛、只下載：不投稿、不登入、不檢舉，也不接門廊。電腦只連 HOST，不跟轉址。
- 下載來的只是圖和一份 pack.json：清單對過大小和雜湊、每張都真的是 PNG、只重新打包 pack.json 用到的圖；其他檔案（字型、程式、文件）一律不要。

抄誰：網址、目錄欄位、下架規則照 DSH Go lib/workshop/workshop_models.dart、workshop_http.dart；檔案上限照 lib/pets/pet_pack_rules.g.dart
（commit da15c4d8，AGPL-3.0）。
"""
import concurrent.futures
import hashlib
import io
import json
import logging
import re
import struct
import threading
import time
import urllib.request
import zipfile

import guard_events
import line_zh

LOG = logging.getLogger("xl_app")
ASKS = {"looks": "looks", "look_get": "looks"}   # 介面 → caps 裡的字（xl_app.ASKS 的做法）
HOST = "https://go.chimneys.ai"
PAGE = 12
FRESH = 600.0           # 目錄多久再拿一次；要安裝時一定重拿
KEEP = 7 * 86400.0      # 下載來的留幾天，手機早就拿走了
CATALOG_MAX, PREVIEW_MAX, ZIP_MAX = 4 << 20, 2 << 20, 48 << 20
JSON_MAX, SHEET_MAX, SHEETS, TOTAL_MAX, SIDE, PIXELS = 262144, 8 << 20, 64, 48 << 20, 4096, 16 << 20
SHA, IDENT = re.compile(r"[a-f0-9]{64}"), re.compile(r"f_w_([a-f0-9]{64})")
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
VERSION = re.compile(r"[0-9A-Za-z.+-]{1,64}")
SHEET = re.compile(r"[^/\\\x00-\x1f:*?\"<>|.][^/\\\x00-\x1f:*?\"<>|]{0,119}")
SAY = {"network": "現在連不到工坊，等一下再試。", "gone": "這個已經下架了。", "bad": "這個檔案有問題，沒有裝。"}


class Bad(Exception):
    """這一包不能用；引數是代號，不含內容。"""


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None   # 不跟轉址：轉走的當成拿不到


_OPEN = urllib.request.build_opener(_Stay).open


def fetch(path, most):
    """工坊的一個檔。超過 most、轉址、連不到都丟 OSError。"""
    ask = urllib.request.Request(HOST + path, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
    with _OPEN(ask, timeout=30) as got:
        data = got.read(most + 1)
    if len(data) > most:
        raise OSError("too big")
    return data


def _text(value, most):
    return line_zh.to_hant(" ".join(str(value or "").split())[:most])


def _title(raw):
    names = raw.get("title") if isinstance(raw.get("title"), dict) else {}
    return _text(names.get("zh") or names.get("en") or raw.get("id"), 60)


def png(data):
    """真的是一張 PNG 就回 (寬, 高)，不是就丟 Bad。"""
    if len(data) < 45 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR" or b"IEND" not in data[-16:]:
        raise Bad("not_png")
    w, h = struct.unpack(">II", data[16:24])
    if not (0 < w <= SIDE and 0 < h <= SIDE and w * h <= PIXELS):
        raise Bad("png_size")
    return w, h


def entries(catalog):
    """目錄 → 可以逛的外觀，新的在前。格式不對的、下架的跳過。"""
    if not isinstance(catalog, dict) or catalog.get("schema") != 1:
        raise Bad("catalog")
    gone = {(e.get("kind"), e.get("id"), e.get("version")) for e in catalog.get("withdrawn") or [] if isinstance(e, dict)}
    found = {}
    for raw in [*(catalog.get("entries") or []), *(catalog.get("largeEntries") or [])]:
        if not isinstance(raw, dict) or raw.get("kind") != "pet":
            continue
        ident, version, sha, size, cover = (raw.get(k) for k in ("id", "version", "sha256", "size", "preview"))
        if not (isinstance(ident, str) and NAME.fullmatch(ident) and isinstance(version, str) and VERSION.fullmatch(version)
                and isinstance(sha, str) and SHA.fullmatch(sha) and type(size) is int and 0 < size <= ZIP_MAX):
            continue
        base = f"/market/workshop/pet/{ident}/{version}/{sha}"
        if ("pet", ident, version) in gone or version in (raw.get("blockedVersions") or ()) or raw.get("url") != base + ".zip":
            continue
        if not (isinstance(cover, dict) and isinstance(cover.get("sha256"), str) and SHA.fullmatch(cover["sha256"])
                and type(cover.get("size")) is int and 0 < cover["size"] <= PREVIEW_MAX and cover.get("path") == f"{base}/preview/{cover['sha256']}.png"):
            cover = None
        found[ident] = {"id": ident, "name": _title(raw), "author": _text(raw.get("author"), 60), "license": _text(raw.get("license"), 60),
                        "source": str(raw.get("source") or "")[:300], "about": _text(raw.get("description"), 300), "size": size,
                        "at": str(raw.get("updatedAt") or "")[:10], "sha": sha, "url": base + ".zip", "cover": cover}
    return sorted(found.values(), key=lambda e: (e["at"], e["id"]), reverse=True)


def clean(data):
    """下載來的壓縮檔 → (pack.json 的內容, 只有 pack.json 和用到的圖的新壓縮檔)。不對就丟 Bad。"""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as box:
            infos = {i.filename: i for i in box.infolist() if not i.is_dir()}
            if len(infos) > 256 or sum(i.file_size for i in infos.values()) > 256 << 20:
                raise Bad("too_many")
            if "pack.json" not in infos or infos["pack.json"].file_size > JSON_MAX:
                raise Bad("no_pack")
            text = box.read("pack.json")
            pack = json.loads(text)
            moves = pack.get("animations") if isinstance(pack, dict) else None
            if not isinstance(moves, dict) or not moves or pack.get("schema") != 1:
                raise Bad("pack")
            names = {move.get("sheet") if isinstance(move, dict) else None for move in moves.values()}
            if len(names) > SHEETS or any(not isinstance(n, str) or not SHEET.fullmatch(n) for n in names):
                raise Bad("sheet_name")
            total, out = 0, io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as made:
                made.writestr(zipfile.ZipInfo("pack.json"), text)
                for name in sorted(names):
                    info = infos.get(name)
                    if not info or info.file_size > SHEET_MAX:
                        raise Bad("sheet_missing")
                    sheet = box.read(info)
                    total += len(sheet)
                    if total > TOTAL_MAX:
                        raise Bad("too_big")
                    png(sheet)
                    made.writestr(zipfile.ZipInfo(name), sheet)
    except Bad:
        raise
    except (zipfile.BadZipFile, ValueError, KeyError, RuntimeError, NotImplementedError, EOFError, OSError, RecursionError, zipfile.LargeZipFile) as exc:
        raise Bad("broken") from exc
    return pack, out.getvalue()


def asked(op, body):
    """xl_app.asked 的一部分；格式不對丟 ValueError。"""
    if op == "looks":
        words, after = body.get("words") or "", body.get("after", 0)
        if not isinstance(words, str) or len(words) > 60 or type(after) is not int or not 0 <= after <= 10_000:
            raise ValueError("looks")
        return {"words": words.strip(), "after": after}
    ident = body.get("look")
    if not isinstance(ident, str) or not NAME.fullmatch(ident) or len(ident) > 80:
        raise ValueError("look")
    return {"look": ident}


class Workshop:
    def __init__(self, folder, get=fetch, clock=time.time):
        self.folder, self.get, self.clock = folder, get, clock
        self._found, self._at, self._lock = [], 0.0, threading.Lock()

    def asks(self):
        return {"looks": self.looks, "look_get": self.look_get}

    def file(self, ident):
        """app_files.Files.other：編號 → (路徑, 大小, sha256)。只給已經下載、檢查過的。"""
        found = IDENT.fullmatch(ident) if isinstance(ident, str) else None
        path = self.folder / found[1] if found else None
        return (path, path.stat().st_size, found[1]) if path and path.is_file() else None

    def _keep(self, data):
        digest = hashlib.sha256(data).hexdigest()
        path = self.folder / digest
        if not path.is_file():
            self.folder.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(f".{threading.get_ident()}")
            part.write_bytes(data)
            try:
                part.replace(path)
            except OSError:  # 別的執行緒剛放好同一張、正被讀（Windows 換不掉）；檔名就是內容的雜湊，留它那份
                part.unlink(missing_ok=True)
                if not path.is_file():
                    raise
        return {"file": "f_w_" + digest, "sha256": digest, "size": len(data)}

    def _sweep(self):
        for path in self.folder.glob("*") if self.folder.is_dir() else ():
            try:
                if path.stat().st_mtime < self.clock() - KEEP:
                    path.unlink()
            except OSError:
                pass   # 正在被拿，下次再清

    def catalog(self, again=False):
        with self._lock:
            if again or not self._found or self.clock() - self._at > FRESH:
                try:
                    self._found = entries(json.loads(self.get("/market/workshop.json", CATALOG_MAX)))
                    self._at = self.clock()
                except (OSError, ValueError, Bad) as exc:
                    if again or not self._found:   # 逛的時候有舊的就先用舊的
                        raise OSError("catalog") from exc
            return self._found

    def _cover(self, one):
        cover = one["cover"]
        if not cover:
            return None
        kept = self.file("f_w_" + cover["sha256"])
        try:
            if not kept:
                data = self.get(cover["path"], PREVIEW_MAX)
                png(data)
                if hashlib.sha256(data).hexdigest() != cover["sha256"]:
                    raise Bad("sum")
                self._keep(data)
        except (OSError, Bad):
            return None   # 沒有預覽圖也能裝
        return {"file": "f_w_" + cover["sha256"], "sha256": cover["sha256"], "size": cover["size"]}

    def looks(self, want):
        try:
            found = self.catalog()
        except OSError:
            return {"ok": False, "why": "network", "say": SAY["network"]}
        self._sweep()
        words = line_zh.to_hant(want["words"]).lower()
        found = [one for one in found if not words or words in f"{one['name']} {one['author']} {one['about']} {one['id']}".lower()]
        page = found[want["after"]:want["after"] + PAGE]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            covers = list(pool.map(self._cover, page))
        rows = [{**{k: one[k] for k in ("id", "name", "author", "license", "source", "about", "size", "at", "sha")}, "cover": cover}
                for one, cover in zip(page, covers)]
        after = want["after"] + len(page)
        return {"looks": rows, "total": len(found), "next": after if after < len(found) else None}

    def look_get(self, want):
        try:
            one = next((e for e in self.catalog(again=True) if e["id"] == want["look"]), None)
            if not one:
                return {"ok": False, "why": "not_found", "say": SAY["gone"]}
            data = self.get(one["url"], one["size"])
            if len(data) != one["size"] or hashlib.sha256(data).hexdigest() != one["sha"]:
                raise Bad("sum")
            _pack, made = clean(data)
        except Bad as exc:
            LOG.warning("workshop look refused (%s)", exc)
            guard_events.note("app_look", str(exc), "block", "app_workshop")
            return {"ok": False, "why": "bad", "say": SAY["bad"]}
        except OSError as exc:
            LOG.warning("workshop unreachable (%s)", type(exc).__name__)
            return {"ok": False, "why": "network", "say": SAY["network"]}
        return {"look": one["id"], "name": one["name"], "sha": one["sha"], **self._keep(made)}

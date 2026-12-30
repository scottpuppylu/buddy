"""App 的檔案倉。他傳上來的、她送出去的都放這一個資料夾，資料庫記是哪個檔；手機只拿得到編號。

抄誰：
- 分塊、斷線只補缺的、整包 sha256：tus（MIT，https://tus.io/protocols/resumable-upload ）的 creation、checksum、expiration，
  包在我們自己加密的信封裡。tus 一條線往後接，這裡一塊一個檔，缺哪塊補哪塊，順序不拘。
- 檔名、類型、張數、大小照 discord_media（Discord 收附件那一份），不另訂。

編號是亂數，猜不到、改不出別的檔。清理只刪這個資料夾裡、名字是我們自己取的、過期的檔，一次一個。
會等硬碟：呼叫的人放到別的執行緒；資料庫連線要有鎖（line_sqlite／xl_sqlite）。
"""
import base64
import binascii
import hashlib
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path

import app_files
import app_ours
import discord_media
import line_chart

LOG = logging.getLogger("xl_app")
PART = app_files.PART
THUMB_FROM = 200 * 1024   # 比這個小的圖直接看原圖，不用另做小圖
MAX_BYTES, MAX_FILES = discord_media.MAX_BYTES, discord_media.MAX_ITEMS
KEEP = {"in": 86400, "out": 30 * 86400}   # 他傳的、她送的（沒傳完的照他傳的）
KINDS = ("image", "file", "voice", "chart")
FIELDS = ("id", "kind", "name", "mime", "size", "sha256", "w", "h", "secs")
OURS = re.compile(r"(f_u[0-9a-f]{24})\.(?:bin|\d{1,3})(?:\.[0-9a-f]{8}\.tmp)?")


def folder():
    """預設在資料庫旁邊（正式環境是 runtime/phone/app-files）。"""
    return Path(os.getenv("APP_FILES_DIR") or
                Path(os.path.abspath(os.getenv("DB_PATH", "bridge.sqlite3"))).parent / "app-files")


class Refused(Exception):
    """不收。why 是協定裡的代號，more 是多帶的欄位。"""

    def __init__(self, why, **more):
        super().__init__(why)
        self.why, self.more = why, more


class Store:
    def __init__(self, db, root, clock=time.time):
        self.db, self.root, self.clock, self.lock = db, Path(root), clock, threading.RLock()
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_blobs'").fetchone():
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS app_blobs (id TEXT PRIMARY KEY, key TEXT NOT NULL UNIQUE, "
                           "side TEXT NOT NULL, state TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, "
                           "mime TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, w INTEGER, h INTEGER, "
                           "secs INTEGER, at REAL NOT NULL)")

    # --- 查 ---
    def _row(self, value, by="id"):
        """還沒過期的那一列，沒有回 None。"""
        cursor = self.db.execute(f"SELECT {', '.join(FIELDS)}, side, state, at FROM app_blobs WHERE {by}=?", (value,))
        found = cursor.fetchone()
        row = dict(zip((*FIELDS, "side", "state", "at"), found)) if found else None
        return row if row and self.clock() - row["at"] < KEEP[row["side"]] else None

    def shown(self, row):
        """給手機的樣子。小圖是檔案倉裡的另一個檔（key 是 thumb:編號）；沒有就三欄都是 null，手機拿原圖。"""
        small = self._row("thumb:" + row["id"], "key") if row["kind"] in ("image", "chart") else None
        if small and not self.path(small["id"]).is_file():
            small = None
        return {**{name: row[name] for name in FIELDS}, **(
            {"thumb": small["id"], "thumb_sha256": small["sha256"], "thumb_size": small["size"]} if small else app_ours.NO_THUMB)}

    def _shrink(self, ident):
        """大圖另做一張小的（會跑一下，不要拿著鎖叫）。做不出來就算了：照樣能看原圖。動圖不做，縮了就不會動。"""
        row = self._row(ident)
        if (not row or row["kind"] not in ("image", "chart") or row["size"] < THUMB_FROM or row["mime"] == "image/gif"
                or self._row("thumb:" + ident, "key")):
            return
        small = self._new()
        temp = self.root / f"{small}.bin.{secrets.token_hex(4)}.tmp"
        try:
            line_chart.thumb(self.path(ident), temp)
            data = temp.read_bytes()
            if not 0 < len(data) < row["size"]:
                return
            digest = self._write(self.path(small), data)
            wide, high = app_ours.picture_size(self.path(small))
            with self.lock, self.db:
                self.db.execute("DELETE FROM app_blobs WHERE key=?", ("thumb:" + ident,))
                self._insert(small, "thumb:" + ident, row["side"], "done", "image", "thumb.webp", "image/webp", len(data),
                             digest, wide, high)
        except Exception as exc:  # noqa: BLE001 - 沒有小圖就看原圖
            LOG.warning("app thumb not made (%s)", type(exc).__name__)
        finally:
            self._remove(temp)

    def path(self, ident):
        return self.root / f"{ident}.bin"

    def file(self, ident):
        """app_files.Files.other：編號 → (路徑, 大小, sha256)。沒有這個編號、過期、沒傳完都回 None。"""
        row = self._row(ident) if isinstance(ident, str) else None
        if not row or row["state"] != "done" or not self.path(ident).is_file():
            return None
        return self.path(ident), row["size"], row["sha256"]

    def take(self, idents):
        """他這一句帶的檔（要是他傳上來、傳完的）→ 給手機的樣子；有一個不對就回 None。"""
        rows = [self._row(ident) for ident in idents]
        if not all(row and row["side"] == "in" and row["state"] == "done" for row in rows):
            return None
        return [self.shown(row) for row in rows]

    # --- 他傳上來 ---
    def begin(self, body):
        """開始傳，或斷線後問還缺哪幾塊。"""
        ident, size, digest = body.get("id"), body.get("size"), body.get("sha256")
        if (not isinstance(ident, str) or not 0 < len(ident) <= 64 or type(size) is not int or size < 1
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise Refused("bad_request")
        if size > MAX_BYTES:
            raise Refused("too_big")
        with self.lock:
            row = self._row("up:" + ident, "key")
            if row and (row["size"], row["sha256"]) != (size, digest):
                raise Refused("bad_request")  # 同一個 id 換了內容：是另一個檔，要用新的 id
            if row:
                return {"file": row["id"], "missing": self._missing(row)}
            kind = "image" if body.get("kind") == "image" else "file"
            row = {"id": self._new(), "size": size}
            with self.db:
                self.db.execute("DELETE FROM app_blobs WHERE key=?", ("up:" + ident,))   # 過期的那一次
                self._insert(row["id"], "up:" + ident, "in", "open", kind,
                             discord_media.safe_name(body.get("name"), "photo" if kind == "image" else "file"),
                             discord_media.clean_mime(body.get("mime")) or "application/octet-stream", size, digest)
            return {"file": row["id"], "missing": list(range(self._parts(size)))}

    def put(self, body):
        ident, part, data = body.get("file"), body.get("part"), body.get("data")
        row = self._row(ident) if isinstance(ident, str) else None
        if not row or row["side"] != "in":
            raise Refused("not_found")
        if type(part) is not int or not 0 <= part < self._parts(row["size"]) or not isinstance(data, str):
            raise Refused("bad_request")
        if row["state"] == "done":
            return {}   # 傳完了才又到的重送
        try:
            data = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise Refused("bad_request") from None
        if len(data) != self._length(row["size"], part):
            raise Refused("bad_request")
        self._write(self.root / f"{ident}.{part}", data)
        return {}

    def end(self, body):
        done = self._end(body)
        self._shrink(done["id"])
        return {"file": self.shown(done)}

    def _end(self, body):
        ident = body.get("file")
        with self.lock:
            row = self._row(ident) if isinstance(ident, str) else None
            if not row or row["side"] != "in":
                raise Refused("not_found")
            if row["state"] == "done":
                return row
            missing = self._missing(row)
            if missing:
                raise Refused("missing", missing=missing)
            parts = [self.root / f"{ident}.{part}" for part in range(self._parts(row["size"]))]
            if self._write(self.path(ident), parts) != row["sha256"]:
                self._remove(self.path(ident), *parts)   # 不知道壞在哪一塊，全部重傳
                raise Refused("bad_sum", missing=list(range(len(parts))))
            wide, high = app_ours.picture_size(self.path(ident)) if row["kind"] == "image" else (None, None)
            with self.db:
                self.db.execute("UPDATE app_blobs SET state='done', w=?, h=?, at=? WHERE id=?",
                                (wide, high, self.clock(), ident))
            self._remove(*parts)
            return {**row, "w": wide, "h": high}

    # --- 她送出去 ---
    def add(self, key, name, mime, data, kind=None, secs=None):
        """她送的一個檔。同一個 key 只存一次。回給手機的樣子；讀不到、空的、太大就丟例外。"""
        row = self._add(key, name, mime, data, kind, secs)
        self._shrink(row["id"])
        return self.shown(row)

    def _add(self, key, name, mime, data, kind, secs):
        with self.lock:
            row = self._row("out:" + key, "key")
            if row and self.path(row["id"]).is_file():
                return row
            if not isinstance(data, (bytes, bytearray)):
                with open(data, "rb") as file:
                    data = file.read(MAX_BYTES + 1)
            if not 0 < len(data) <= MAX_BYTES:
                raise ValueError("size")
            mime = discord_media.clean_mime(mime) or "application/octet-stream"
            kind = kind if kind in KINDS else "image" if mime.startswith("image/") else "file"
            ident = self._new()
            digest = self._write(self.path(ident), bytes(data))
            wide, high = app_ours.picture_size(self.path(ident)) if kind in ("image", "chart") else (None, None)
            with self.db:
                self.db.execute("DELETE FROM app_blobs WHERE key=?", ("out:" + key,))
                self._insert(ident, "out:" + key, "out", "done", kind, discord_media.safe_name(name), mime, len(data),
                             digest, wide, high, None if secs is None else max(1, round(secs)))
            return self._row(ident)

    # --- 清理 ---
    def purge(self):
        """過期的一個一個刪；沒有紀錄的（寫到一半斷電）放一天也刪。只碰我們自己取名的檔。回刪了幾個檔。"""
        now, gone = self.clock(), 0
        with self.lock:
            with self.db:
                for side, keep in KEEP.items():
                    self.db.execute("DELETE FROM app_blobs WHERE side=? AND at<=?", (side, now - keep))
            known = {row[0] for row in self.db.execute("SELECT id FROM app_blobs").fetchall()}
            try:
                entries = list(os.scandir(self.root))
            except OSError:
                return 0
            for entry in entries:
                name = OURS.fullmatch(entry.name)
                try:
                    if (name and name[1] not in known and entry.is_file(follow_symlinks=False)
                            and now - entry.stat(follow_symlinks=False).st_mtime > KEEP["in"]):
                        os.remove(entry.path)
                        gone += 1
                except OSError:   # 正在被讀：下次再清
                    continue
        return gone

    # --- 小工具 ---
    @staticmethod
    def _new():
        return "f_u" + secrets.token_hex(12)

    def _insert(self, ident, key, side, state, kind, name, mime, size, digest, wide=None, high=None, secs=None):
        self.db.execute("INSERT INTO app_blobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            ident, key, side, state, kind, name, mime, size, digest, wide, high, secs, self.clock()))

    @staticmethod
    def _parts(size):
        return -(-size // PART)

    @staticmethod
    def _length(size, part):
        return min(PART, size - part * PART)

    def _missing(self, row):
        if row["state"] == "done":
            return []
        out = []
        for part in range(self._parts(row["size"])):
            try:
                if (self.root / f"{row['id']}.{part}").stat().st_size == self._length(row["size"], part):
                    continue
            except OSError:
                pass
            out.append(part)
        return out

    def _write(self, path, data):
        """寫完整了才換成正式的名字。data 是內容，或照順序接起來的檔。回 sha256。"""
        self.root.mkdir(parents=True, exist_ok=True)
        temp, digest = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp"), hashlib.sha256()
        try:
            with temp.open("wb") as file:
                for piece in ([data] if isinstance(data, bytes) else data):
                    piece = piece if isinstance(piece, bytes) else piece.read_bytes()
                    digest.update(piece)
                    file.write(piece)
            os.replace(temp, path)
        except OSError:
            self._remove(temp)
            raise
        return digest.hexdigest()

    @staticmethod
    def _remove(*paths):
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass

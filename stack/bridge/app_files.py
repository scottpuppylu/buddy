"""給手機分塊拿的檔案：App 自己的安裝檔、月曆上的照片（app_ours）。她送的圖片、檔案、語音接在 other 後面。

抄誰：
- 分塊、整包 sha256、斷線從缺的那塊接：HTTP Range 和 tus（https://tus.io/protocols/resumable-upload ）的做法，
  包在我們自己加密的信封裡。
- 版號直接從安裝檔讀（AndroidManifest.xml 的二進位格式，AOSP ResourceTypes.h），不另外放一個會對不上的檔。
  pyaxmlparser、androguard 做得到但要裝一串套件，這裡不想多裝；要的只有兩個數字，這裡 25 行。
手機只能用編號要檔。編號含內容的雜湊，檔案換了舊編號就找不到，不會拼到兩個版本。
"""
import base64
import hashlib
import struct
import zipfile
from pathlib import Path

PART = 512 * 1024
CODE, NAME = 0x0101021B, 0x0101021C   # android:versionCode、android:versionName


def apk_version(path):
    """(versionName, versionCode)。不是安裝檔就丟例外。"""
    with zipfile.ZipFile(path) as package:
        data = package.read("AndroidManifest.xml")
    strings, names, at = [], (), 8
    while at < len(data):
        kind, head, size = struct.unpack_from("<HHI", data, at)
        if size < 8:
            break
        if kind == 0x0001:  # 字串表
            count, _, flags, start = struct.unpack_from("<IIII", data, at + 8)
            for offset in struct.unpack_from(f"<{count}I", data, at + head):
                here = at + start + offset
                if flags & 0x100:  # UTF-8：字數、位元組數各一或兩個 byte
                    here += 2 if data[here] & 0x80 else 1
                    length, here = (((data[here] & 0x7F) << 8) | data[here + 1], here + 2) if data[here] & 0x80 else (
                        data[here], here + 1)
                    strings.append(data[here:here + length].decode("utf-8", "replace"))
                else:
                    length = struct.unpack_from("<H", data, here)[0]
                    strings.append(data[here + 2:here + 2 + length * 2].decode("utf-16-le", "replace"))
        elif kind == 0x0180:  # 屬性編號表
            names = struct.unpack_from(f"<{(size - head) // 4}I", data, at + head)
        elif kind == 0x0102:  # 第一個元素就是 <manifest>
            start, width, count = struct.unpack_from("<HHH", data, at + head + 8)
            found = {}
            for n in range(count):
                name, _, _, value = struct.unpack_from("<IIII", data, at + head + start + n * width + 4)
                if name < len(names):
                    found[names[name]] = value
            return strings[found[NAME]], int(found[CODE])
        at += size
    raise ValueError("no version")


class Files:
    def __init__(self, apk=None, version=apk_version):
        self.apk, self.version = apk, version
        self.other = lambda ident: None   # 安裝檔以外的編號 → (路徑, 大小, sha256)，沒有回 None
        self._seen = None   # (檔案的時間和大小, 給手機的樣子)

    def update(self):
        """電腦上最新的安裝檔；沒有、讀不出版號就回 None。檔案沒變就不重算。"""
        try:
            path = Path(self.apk)
            stat = path.stat()
            mark = (str(path), stat.st_mtime_ns, stat.st_size)
            if not self._seen or self._seen[0] != mark:
                name, code = self.version(path)
                with path.open("rb") as file:
                    digest = hashlib.file_digest(file, "sha256").hexdigest()
                self._seen = (mark, {"version": name, "code": code, "size": stat.st_size, "sha256": digest,
                                     "file": "f_" + digest[:24]})
            return self._seen[1]
        except (TypeError, OSError, ValueError, KeyError, IndexError, struct.error, zipfile.BadZipFile):
            return None

    def get(self, ident, part):
        """第 part 塊；編號不對、檔案換了回 None。"""
        info = self.update()
        if info and ident == info["file"]:
            path, size, digest = self.apk, info["size"], info["sha256"]
        else:
            found = self.other(ident)
            if not found:
                return None
            path, size, digest = found
        parts = max(1, -(-size // PART))
        if part >= parts:
            return None
        with Path(path).open("rb") as file:
            file.seek(part * PART)
            data = file.read(PART)
        if len(data) != min(PART, size - part * PART):
            return None  # 正好在換檔
        return {"ok": True, "id": ident, "part": part, "parts": parts, "size": size, "sha256": digest,
                "data": base64.b64encode(data).decode("ascii")}

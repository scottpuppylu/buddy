"""我們的事（bond，手機那條珍珠）和我們的月曆（calendar）。只讀她已經記下的東西，不算分數、不算連續幾天。

- 我們的事＝xl_bond 的「我們」那一區；日記＝xl_diary 每天現在的版本；照片＝他傳給她、她留著的圖（ownlife_shots）。

- 圖片寬高的讀法抄 imagesize（MIT，https://github.com/shibukawa/imagesize_py ），只留會存的四種格式。
"""
import datetime
import hashlib
import mimetypes
import os
import re
import sqlite3
import struct
from pathlib import Path

import line_ownlife
import xl_bond
import xl_diary

TAIPEI = datetime.timezone(datetime.timedelta(hours=8))
ZONE = "us"


def day_of(at):
    return datetime.datetime.fromtimestamp(at, TAIPEI).strftime("%Y-%m-%d")


def picture_size(path):
    """(寬, 高)；看不懂回 (None, None)。"""
    try:
        with open(path, "rb") as file:
            head = file.read(32)
            if head.startswith(b"\x89PNG\r\n\x1a\n"):
                return struct.unpack(">II", head[16:24])
            if head[:6] in (b"GIF87a", b"GIF89a"):
                return struct.unpack("<HH", head[6:10])
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                if head[12:16] == b"VP8X":
                    return (int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1)
                if head[12:16] == b"VP8L":
                    bits = int.from_bytes(head[21:25], "little")
                    return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
                wide, high = struct.unpack("<HH", head[26:30])
                return wide & 0x3FFF, high & 0x3FFF
            if head.startswith(b"\xff\xd8"):
                file.seek(2)
                while True:
                    mark, size = struct.unpack(">HH", file.read(4))
                    if 0xFFC0 <= mark <= 0xFFCF and mark not in (0xFFC4, 0xFFC8, 0xFFCC):
                        high, wide = struct.unpack(">xHH", file.read(5))
                        return wide, high
                    if mark >> 8 != 0xFF or size < 2:
                        break
                    file.seek(size - 2, 1)
    except (OSError, struct.error):
        pass
    return None, None


NO_THUMB = {"thumb": None, "thumb_sha256": None, "thumb_size": None}   # 沒有小圖：手機直接拿原圖


class Ours:
    def __init__(self, db, owner):
        self.db, self.owner, self._digests = db, owner, {}

    def _things(self):
        return [{"id": row["id"], "at": row["at"], "text": row["text"]} for row in xl_bond.rows(self.db, self.owner(), ZONE)]

    def bond(self, want):
        """新的在前。游標是「時間＋編號」，中間有幾件被她收回也接得上。"""
        found = re.fullmatch(r"b([\d.]{1,20})_(\d{1,18})", want["before"])
        try:
            below = (float(found[1]), int(found[2])) if found else (float("inf"), 0)
        except ValueError:
            below = (float("inf"), 0)
        rows = [row for row in self._things() if (row["at"], row["id"]) < below]
        page = rows[:want["limit"]]
        return {"items": page, "next": f"b{page[-1]['at']!r}_{page[-1]['id']}" if page else "", "more": len(rows) > len(page)}

    # ---------- 照片 ----------
    def _shots(self, where="", args=()):
        """[(編號, 路徑, 名字, 格式, 時間)]：還留著、檔案真的在那個資料夾裡的，舊的在前。"""
        try:
            rows = self.db.execute("SELECT id, path, name, mime, turn_at FROM ownlife_shots WHERE status<>'deleted'"
                                   + where + " ORDER BY turn_at, id", args).fetchall()
        except sqlite3.OperationalError:  # 還沒收過圖，表還沒建
            return []
        home = Path(line_ownlife.shot_dir()).resolve()
        return [tuple(row) for row in rows if os.path.isfile(row[1]) and Path(row[1]).resolve().parent == home]

    def _digest(self, path):
        stat = os.stat(path)
        mark = (path, stat.st_mtime_ns, stat.st_size)
        if mark not in self._digests:
            with open(path, "rb") as file:
                self._digests[mark] = hashlib.file_digest(file, "sha256").hexdigest()
        return self._digests[mark], stat.st_size

    def _photo(self, shot):
        number, path, name, mime, _at = shot
        digest, size = self._digest(path)
        wide, high = picture_size(path)
        return {"id": f"f_s{number}_{digest[:16]}", "kind": "image", "name": name or os.path.basename(path),
                "mime": mime or mimetypes.guess_type(path)[0] or "application/octet-stream", "size": size, "sha256": digest,
                "w": wide, "h": high, **NO_THUMB}

    def file(self, ident):
        """blob_get 用：編號 → (路徑, 大小, sha256)。刪掉了、換過了、不是這種編號回 None。"""
        found = re.fullmatch(r"f_s(\d{1,18})_([0-9a-f]{16})", ident)
        for _id, path, *_ in self._shots(" AND id=?", (int(found[1]),)) if found else ():
            digest, size = self._digest(path)
            if digest.startswith(found[2]):
                return path, size, digest
        return None

    # ---------- 月曆 ----------
    def calendar(self, want):
        if want["day"]:
            return self._day(want["day"])
        days = {}
        for name, found in (("diary", [day for day, _text in xl_diary.between(self.db, "0000-00-00", "9999-99-99")]),
                            ("things", [day_of(row["at"]) for row in self._things()]),
                            ("photos", [day_of(shot[4]) for shot in self._shots()])):
            for day in found:
                one = days.setdefault(day, {"day": day, "diary": False, "photos": 0, "things": 0})
                one[name] = True if name == "diary" else one[name] + 1
        return {"month": want["month"], "first": min(days)[:7] if days else "",
                "days": [days[day] for day in sorted(days) if day.startswith(want["month"])]}

    def _day(self, day):
        start = datetime.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TAIPEI).timestamp()
        entry = xl_diary.current(self.db, day)
        return {"day": day, "diary": entry and {"at": entry["at"], "text": entry["text"]},
                "photos": [self._photo(shot) for shot in self._shots(" AND turn_at>=? AND turn_at<?", (start, start + 86400))],
                "things": [row for row in self._things() if day_of(row["at"]) == day]}

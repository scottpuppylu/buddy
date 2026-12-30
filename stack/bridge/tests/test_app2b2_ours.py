"""我們的事、我們的月曆、月曆照片分塊拿（app_ours、app_files）。資料庫和圖都是暫存的假資料。"""
import asyncio
import base64
import datetime
import hashlib
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app_files  # noqa: E402
import app_ours  # noqa: E402
import line_ownlife  # noqa: E402
import line_sqlite  # noqa: E402
import xl_app  # noqa: E402
import xl_bond  # noqa: E402
import xl_diary  # noqa: E402

OWNER = "U-fake"
NOON = datetime.datetime(2026, 12, 20, 12, tzinfo=app_ours.TAIPEI).timestamp()
DAY = 86400


def png(wide, high, more=0):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", wide, high) + b"\x08\x06\0\0\0" + os.urandom(more)


class OursCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name, "shots")
        self.folder.mkdir()
        self.db = line_sqlite.connect(os.path.join(tmp.name, "line.sqlite3"))
        self.addCleanup(self.db.close)
        patch = mock.patch.object(line_ownlife, "SHOT_DIR", str(self.folder))
        patch.start()
        self.addCleanup(patch.stop)
        xl_bond.init(self.db)
        xl_diary.init(self.db)
        self.ours = app_ours.Ours(self.db, lambda: OWNER)

    def thing(self, text, at, zone="us", owner=OWNER):
        return xl_bond.add(self.db, owner, zone, text, src="her", now=at)

    def shot(self, name, data, at, folder=None, mime="image/png"):
        path = (folder or self.folder) / name
        path.write_bytes(data)
        line_ownlife._shots_init(self.db)
        with self.db:
            return self.db.execute("INSERT INTO ownlife_shots (path, name, mime, size, turn_at) VALUES (?,?,?,?,?)",
                                   (str(path), name, mime, len(data), at)).lastrowid

    def bond(self, limit=3, before=""):
        return self.ours.bond({"limit": limit, "before": before})

    def month(self, month="2026-12"):
        return self.ours.calendar({"month": month, "day": ""})

    def day(self, day="2026-12-20"):
        return self.ours.calendar({"month": "", "day": day})


class Bond(OursCase):
    def test_newest_first_and_pages_meet(self):
        for number in range(7):
            self.thing(f"假的事 {number}", NOON + number // 2 + 0.123456789)   # 有兩件同一刻的
        seen, before = [], ""
        while True:
            got = self.bond(before=before)
            seen += [item["text"] for item in got["items"]]
            if not got["more"]:
                break
            before = got["next"]
        self.assertEqual(seen, [f"假的事 {number}" for number in reversed(range(7))])
        self.assertEqual(set(got["items"][0]), {"id", "at", "text"})   # 沒有分數、沒有天數

    def test_only_the_us_part_and_only_his(self):
        self.thing("我們的", NOON)
        self.thing("他的", NOON, zone="him")
        self.thing("別人的", NOON, owner="U-other")
        self.assertEqual([item["text"] for item in self.bond()["items"]], ["我們的"])

    def test_what_she_took_back_is_gone(self):
        self.thing("留著", NOON)
        self.thing("收回", NOON + 1)
        with self.db:
            self.db.execute("UPDATE xl_bond SET invalid_at=? WHERE text='收回'", (NOON + 2,))
        self.assertEqual([item["text"] for item in self.bond()["items"]], ["留著"])
        self.assertEqual(self.month()["days"][0]["things"], 1)

    def test_nothing_yet_and_an_odd_cursor(self):
        self.assertEqual(self.bond(), {"items": [], "next": "", "more": False})
        self.thing("一件", NOON)
        for odd in ("x", "b1.2.3_4", "h1.2", "b_"):
            self.assertEqual(len(self.bond(before=odd)["items"]), 1, odd)


class Calendar(OursCase):
    def test_a_month(self):
        xl_diary.write(self.db, "2026-12-20", "假日記", now=NOON)
        xl_diary.write(self.db, "2026-11-30", "上個月", now=NOON)
        self.thing("一件事", NOON)
        self.shot("a.png", png(3, 2), NOON)
        self.shot("b.png", png(3, 2), NOON + DAY)
        got = self.month()
        self.assertEqual(got, {"month": "2026-12", "first": "2026-11", "days": [
            {"day": "2026-12-20", "diary": True, "photos": 1, "things": 1},
            {"day": "2026-12-21", "diary": False, "photos": 1, "things": 0}]})
        self.assertEqual(self.month("2026-10")["days"], [])

    def test_a_day(self):
        xl_diary.write(self.db, "2026-12-20", "舊的一版", now=NOON)
        xl_diary.write(self.db, "2026-12-20", "現在這版", mode="replace", now=NOON + 5)
        self.thing("那天的", NOON)
        self.thing("隔天的", NOON + DAY)
        self.shot("a.png", png(640, 480), NOON)
        got = self.day()
        self.assertIn("現在這版", got["diary"]["text"])
        self.assertEqual([item["text"] for item in got["things"]], ["那天的"])
        photo = got["photos"][0]
        self.assertEqual((photo["kind"], photo["w"], photo["h"], photo["thumb"]), ("image", 640, 480, None))
        self.assertEqual(self.day("2026-12-01"), {"day": "2026-12-01", "diary": None, "photos": [], "things": []})

    def test_midnight_belongs_to_the_taipei_day(self):
        start = NOON - 12 * 3600
        self.thing("前一天最後", start - 1)
        self.thing("這天開始", start)
        self.shot("a.png", png(1, 1), start - 1)
        self.shot("b.png", png(1, 1), start)
        got = self.day()
        self.assertEqual(([row["text"] for row in got["things"]], [row["name"] for row in got["photos"]]),
                         (["這天開始"], ["b.png"]))

    def test_no_photo_table_yet(self):
        with self.assertRaises(Exception):
            self.db.execute("SELECT 1 FROM ownlife_shots")
        self.assertEqual(self.month(), {"month": "2026-12", "first": "", "days": []})
        self.assertIsNone(self.ours.file("f_s1_" + "0" * 16))

    def test_deleted_missing_and_outside_files_are_not_shown(self):
        gone, lost = self.shot("a.png", png(1, 1), NOON), self.shot("b.png", png(1, 1), NOON)
        self.shot("c.png", png(1, 1), NOON, folder=self.folder.parent)   # 不在她放圖的資料夾裡
        self.shot("ok.png", png(1, 1), NOON)
        with self.db:
            self.db.execute("UPDATE ownlife_shots SET status='deleted' WHERE id=?", (gone,))
        os.remove(self.folder / "b.png")
        self.assertTrue(lost)
        self.assertEqual([row["name"] for row in self.day()["photos"]], ["ok.png"])
        self.assertEqual(self.month()["days"][0]["photos"], 1)


class PictureSize(OursCase):
    def test_four_formats_and_junk(self):
        jpeg = (b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\0" * 9
                + b"\xff\xc2" + struct.pack(">HBHH", 17, 8, 300, 400) + b"\0" * 10)
        riff = b"RIFF\0\0\0\0WEBP"
        cases = {
            "png": (png(40, 30), (40, 30)), "gif": (b"GIF89a" + struct.pack("<HH", 21, 12) + b"\0" * 30, (21, 12)),
            "jpeg": (jpeg, (400, 300)),
            "vp8x": (riff + b"VP8X" + b"\0" * 8 + (99).to_bytes(3, "little") + (49).to_bytes(3, "little") + b"\0" * 9, (100, 50)),
            "vp8l": (riff + b"VP8L" + b"\0" * 4 + b"\x2f" + (9 | 19 << 14).to_bytes(4, "little") + b"\0" * 9, (10, 20)),
            "vp8": (riff + b"VP8 " + b"\0" * 10 + struct.pack("<HH", 60, 70) + b"\0" * 9, (60, 70)),
            "junk": (b"hello", (None, None)), "empty": (b"", (None, None)), "cut": (b"\xff\xd8\xff", (None, None))}
        for name, (data, size) in cases.items():
            path = self.folder / name
            path.write_bytes(data)
            self.assertEqual(app_ours.picture_size(path), size, name)
        self.assertEqual(app_ours.picture_size(self.folder / "none"), (None, None))


class PhotoParts(OursCase):
    def setUp(self):
        super().setUp()
        self.files = app_files.Files()
        self.files.other = self.ours.file

    def test_the_parts_make_the_same_file(self):
        data = png(8, 8, more=app_files.PART * 2 + 77)
        self.shot("big.png", data, NOON)
        photo = self.day()["photos"][0]
        first = self.files.get(photo["id"], 0)
        self.assertEqual((first["parts"], first["size"], first["sha256"]), (3, len(data), photo["sha256"]))
        whole = b"".join(base64.b64decode(self.files.get(photo["id"], part)["data"]) for part in range(3))
        self.assertEqual(hashlib.sha256(whole).hexdigest(), photo["sha256"])
        self.assertIsNone(self.files.get(photo["id"], 3))

    def test_a_changed_or_deleted_photo_is_not_found(self):
        number = self.shot("a.png", png(2, 2, more=9), NOON)
        ident = self.day()["photos"][0]["id"]
        for odd in ("f_s999_" + "0" * 16, f"f_s{number}_" + "0" * 16, f"f_s{number}", "../a.png", ""):
            self.assertIsNone(self.files.get(odd, 0), odd)
        (self.folder / "a.png").write_bytes(png(2, 2, more=10))
        self.assertIsNone(self.files.get(ident, 0))
        ident = self.day()["photos"][0]["id"]
        self.assertTrue(self.files.get(ident, 0))
        with self.db:
            self.db.execute("UPDATE ownlife_shots SET status='deleted'")
        self.assertIsNone(self.files.get(ident, 0))


class Trouble(unittest.TestCase):
    """查資料出錯：手機收到 why 和一句話，不是 5xx；log 只有型別。"""

    def app(self, **more):
        db = line_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        import app_inbox  # noqa: PLC0415
        return xl_app.XlApp(app_inbox.Inbox(db), lambda: OWNER, lambda *_: "ok", standby_on=lambda _owner: False, **more)

    def test_a_broken_lookup_says_wait(self):
        def broken(_want):
            raise RuntimeError("假的內容不能進 log")
        xl = self.app(asks={"bond": broken})
        with self.assertLogs("xl_app", "WARNING") as logs:
            got = asyncio.run(xl.ask("bond", {}))
        self.assertEqual((got["ok"], got["why"]), (False, "busy"))
        self.assertTrue(got["say"])
        self.assertNotIn("假的內容", "".join(logs.output))

    def test_a_broken_photo_says_wait(self):
        xl = self.app()
        xl.files.other = mock.Mock(side_effect=OSError("壞了"))
        with self.assertLogs("xl_app", "WARNING"):
            got = asyncio.run(xl.blob_get({"id": "f_s1_x", "part": 0}))
        self.assertEqual((got["ok"], got["why"]), (False, "busy"))


if __name__ == "__main__":
    unittest.main()

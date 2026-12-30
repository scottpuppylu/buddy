"""創意工坊的外觀。電腦去逛和下載，手機只跟電腦拿；下載來的先檢查。假的工坊，不連網。"""
import asyncio
import base64
import hashlib
import io
import json
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_workshop  # noqa: E402
import guard_events  # noqa: E402
import his_acts  # noqa: E402
from tests.test_app2_live import PhoneLive  # noqa: E402


def png(w=48, h=36):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(b"\0" * ((w * 4 + 1) * h))) + chunk(b"IEND", b""))


def pack(sheet="a.png", **more):
    return {"schema": 1, "id": "x", "animations": {"idle": {"sheet": sheet}}, **more}


def box(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
        for name, data in files.items():
            made.writestr(name, json.dumps(data) if isinstance(data, dict) else data)
    return out.getvalue()


class Shop:
    """假的工坊：路徑 → 內容。"""

    def __init__(self):
        self.files, self.asked, self.catalog = {}, [], {"schema": 1, "entries": [], "largeEntries": [], "withdrawn": []}

    def add(self, ident, data, large=False, kind="pet", **more):
        sha, cover = hashlib.sha256(data).hexdigest(), png(8, 8)
        base = f"/market/workshop/{kind}/{ident}/1.0.0/{sha}"
        small = hashlib.sha256(cover).hexdigest()
        self.files[base + ".zip"], self.files[f"{base}/preview/{small}.png"] = data, cover
        self.catalog["largeEntries" if large else "entries"].append({
            "kind": kind, "id": ident, "version": "1.0.0", "title": {"zh": "圆滚滚" + ident, "en": ident}, "author": "某人", "license": "MIT",
            "source": "https://example.com", "sha256": sha, "size": len(data), "url": base + ".zip", "blockedVersions": [],
            "preview": {"path": f"{base}/preview/{small}.png", "sha256": small, "size": len(cover), "width": 8, "height": 8},
            "updatedAt": "2026-12-08T10:02:04.980Z", **more})

    def get(self, path, most):
        self.asked.append(path)
        if path == "/market/workshop.json":
            return json.dumps(self.catalog).encode()
        if path not in self.files:
            raise OSError("404")
        return self.files[path]


class Checks(unittest.TestCase):
    def test_only_the_pack_and_its_pictures_come_through(self):
        data = box({"pack.json": pack(), "a.png": png(), "run.exe": b"MZ", "extra.ttf": b"x", "unused.png": png()})
        made, out = app_workshop.clean(data)
        self.assertEqual(made["animations"]["idle"]["sheet"], "a.png")
        self.assertEqual(zipfile.ZipFile(io.BytesIO(out)).namelist(), ["pack.json", "a.png"])

    def test_ordinary_packs_pass(self):
        """像壞的但該放行：中文檔名、放大的圖、大小寫和空白、多一層資料夾裡的說明檔。"""
        for files in ({"pack.json": pack("待機 1.png"), "待機 1.png": png()}, {"pack.json": pack(), "a.png": png(4096, 1024)},
                      {"pack.json": pack("Idle-Main_v2.PNG"), "Idle-Main_v2.PNG": png()},
                      {"pack.json": pack(), "a.png": png(), "docs/read me.txt": b"hi"}):
            app_workshop.clean(box(files))

    def test_bad_ones_are_refused(self):
        for why, files in {"no_pack": {"a.png": png()}, "pack": {"pack.json": {"schema": 2, "animations": {"idle": {}}}},
                           "sheet_missing": {"pack.json": pack("b.png")}, "not_png": {"pack.json": pack(), "a.png": b"MZ" + b"\0" * 90},
                           "png_size": {"pack.json": pack(), "a.png": png(5000, 1)},
                           "sheet_name": {"pack.json": pack("../a.png"), "../a.png": png()}}.items():
            with self.assertRaises(app_workshop.Bad) as caught:
                app_workshop.clean(box(files))
            self.assertEqual(str(caught.exception), why)
        for junk in (b"", b"not a zip", box({"pack.json": b"{"}), box({"pack.json": b"[1]"})):
            with self.assertRaises(app_workshop.Bad):
                app_workshop.clean(junk)

    def test_the_list_keeps_only_looks_he_can_get(self):
        shop = Shop()
        good = box({"pack.json": pack(), "a.png": png()})
        shop.add("ok", good)
        shop.add("big", good, large=True)
        shop.add("theme-x", good, kind="theme")
        shop.add("gone", good)
        shop.add("blocked", good, blockedVersions=["1.0.0"])
        shop.add("elsewhere", good, url="https://evil.example/x.zip")
        shop.add("BAD ID", good)
        shop.catalog["withdrawn"].append({"kind": "pet", "id": "gone", "version": "1.0.0"})
        self.assertEqual({one["id"] for one in app_workshop.entries(shop.catalog)}, {"ok", "big"})
        self.assertEqual(app_workshop.entries(shop.catalog)[0]["name"][:3], "圓滾滾")

    def test_it_only_talks_to_the_workshop_and_never_follows_away(self):
        self.assertEqual(app_workshop.HOST, "https://go.chimneys.ai")
        self.assertIsNone(app_workshop._Stay().redirect_request(None, None, 302, "", {}, "https://evil.example"))
        source = Path(app_workshop.__file__).read_text(encoding="utf-8")
        for word in ("/submissions", "/reports", "oauth", "github.com/login", "method="):
            self.assertNotIn(word, source.lower(), "只逛、只下載")


class FromThePhone(PhoneLive):
    async def opened(self):
        await super().opened()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.shop = Shop()
        self.live.looks.get, self.live.looks.folder = self.shop.get, Path(tmp.name) / "looks"

    async def bytes_of(self, file):
        body = (await self.phone.call("blob_get", id=file["file"], part=0))[1]
        data = base64.b64decode(body["data"])
        self.assertEqual((hashlib.sha256(data).hexdigest(), len(data)), (file["sha256"], file["size"]))
        return data

    async def test_browse_search_and_get(self):
        await self.opened()
        for n in range(14):
            self.shop.add(f"look-{n}", box({"pack.json": pack(), "a.png": png(), "junk.js": b"x"}))
        self.assertIn("looks", self.live.app.caps())
        body = (await self.phone.call("looks"))[1]
        self.assertEqual((len(body["looks"]), body["total"], body["next"]), (12, 14, 12))
        self.assertEqual(await self.bytes_of(body["looks"][0]["cover"]), png(8, 8))
        body = (await self.phone.call("looks", after=12))[1]
        self.assertEqual((len(body["looks"]), body["next"]), (2, None))
        body = (await self.phone.call("looks", words="圓滾滾look-3"))[1]
        self.assertEqual([one["id"] for one in body["looks"]], ["look-3"])
        got = (await self.phone.call("look_get", look="look-3"))[1]
        self.assertTrue(got["ok"])
        self.assertEqual(zipfile.ZipFile(io.BytesIO(await self.bytes_of(got))).namelist(), ["pack.json", "a.png"])

    async def test_taken_down_changed_and_offline(self):
        await self.opened()
        self.shop.add("a", box({"pack.json": pack(), "a.png": png()}))
        self.shop.add("evil", box({"pack.json": pack(), "a.png": b"MZ" + b"\0" * 90}))
        await self.phone.call("looks")
        self.shop.catalog["withdrawn"].append({"kind": "pet", "id": "a", "version": "1.0.0"})
        got = (await self.phone.call("look_get", look="a"))[1]
        self.assertEqual((got["ok"], got["say"]), (False, "這個已經下架了。"))
        with mock.patch.object(guard_events, "note") as note:
            got = (await self.phone.call("look_get", look="evil"))[1]
        self.assertEqual(got["why"], "bad")
        self.assertIn(mock.call("app_look", "not_png", "block", "app_workshop"), note.call_args_list)
        self.live.looks.get = mock.Mock(side_effect=OSError("off"))
        self.assertEqual((await self.phone.call("look_get", look="evil"))[1]["why"], "network")
        self.assertTrue((await self.phone.call("looks"))[1]["ok"], "逛的時候先用剛才那份")
        self.assertEqual((await self.phone.call("look_get", look="../x"))[1]["why"], "bad_request")
        self.assertIsNone(self.live.looks.file("f_w_" + "0" * 64))

    async def test_she_knows_he_changed_it(self):
        self.assertIn("外觀", his_acts.ACTS["look"])
        self.assertNotIn("look", his_acts.QUIET_ACTS)


if __name__ == "__main__":
    unittest.main()

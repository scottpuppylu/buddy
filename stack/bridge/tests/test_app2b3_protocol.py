"""協定和假伺服器。從手機的角度走：傳檔、拿檔、語音、網址卡、地圖；門口、加密、檔案倉都是真的。"""
import base64
import hashlib
import os
import re
import struct
import tempfile
import unittest
import uuid
import zlib
from pathlib import Path
from unittest import mock

import app_gateway
import app_inbox
import app_ours
import app_store
import line_chart
import xl_sqlite
from tests.app1_fake_server import FakeBrain, png
from tests.app1_phone import CAN, PART
from tests.test_app1_gateway import ADDRESS
from tests.test_app2_phone import NewPhone, PhoneCase

B3 = ("image", "file", "voice", "chart", "link_card", "map")


class OldPhone(NewPhone):
    """還沒更新的手機：不會處理第 3 批（APP1_PROTOCOL.md）加的東西。"""
    can = [word for word in CAN if word not in B3]


class Case(PhoneCase):
    def open(self):
        self.db = xl_sqlite.connect(self.folder / "t.sqlite3")
        self.addCleanup(self.db.close)
        self.store_folder = self.folder / "files"
        self.brain = FakeBrain(self.db, delay=0, folder=self.store_folder)
        self.store = self.brain.xl.store
        clock = lambda: self.now  # noqa: E731
        self.brain.inbox.clock = self.brain.xl.clock = self.brain.xl.buttons.clock = self.store.clock = clock
        self.brain.inbox.set_address(ADDRESS)
        self.gateway = app_gateway.Gateway(self.devices, self.brain.inbox, self.brain.xl, clock=clock, tick=0.01)
        self.http = self.client(self.gateway.public_app, "https://app.test")
        self.local = self.client(self.gateway.local_app, "http://127.0.0.1:15955")

    async def ask(self, phone, op, /, **body):
        status, answer = await phone.call(op, **body)
        self.assertEqual(status, 200)
        return answer

    def begin(self, phone, data, ident="up-1", **more):
        return self.ask(phone, "blob_begin", **{"id": ident, "kind": "file", "name": "a.bin", "mime": "text/plain",
                                                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), **more})

    def put(self, phone, file, part, data):
        return self.ask(phone, "blob_put", file=file, part=part,
                        data=base64.b64encode(data[part * PART:(part + 1) * PART]).decode())

    def blocked(self):
        return [note[:2] for note in self.notes if note[2] == "block"]


class UploadTests(Case):
    async def test_a_picture_and_a_file_go_with_one_line(self):
        phone, picture, big = await self.phone(), png(), os.urandom(3 * PART + 77)
        shown = await phone.upload("貓.png", picture, "image/png", "image")
        self.assertEqual((shown["kind"], shown["name"], shown["w"], shown["h"], shown["size"]),
                         ("image", "貓.png", 640, 480, len(picture)))
        other = await phone.upload("報告.pdf", big, "application/pdf")
        answer, new = await self.say(phone, "幫我看看", files=[shown["id"], other["id"]])
        self.assertTrue(answer["ok"])
        self.assertEqual((new[0]["role"], new[0]["text"], new[0]["files"]), ("me", "幫我看看", [shown, other]))
        self.assertIn("收到 2 個檔案：貓.png", new[1]["text"])
        self.assertIn("你說「幫我看看」", new[1]["text"])
        self.assertEqual((await phone.download(shown), await phone.download(other)), (picture, big))
        self.assertEqual(self.blocked(), [])

    async def test_only_a_picture_without_words(self):
        phone = await self.phone()
        shown = await phone.upload("a.png", png(8, 8), "image/png", "image")
        _, new = await self.say(phone, "", files=[shown["id"]])
        self.assertEqual((new[0]["text"], new[0]["files"]), ("", [shown]))
        self.assertIn("收到 1 個檔案", new[1]["text"])
        self.assertEqual((await phone.say(""))[1]["why"], "bad_request")

    async def test_cut_off_then_only_the_missing_parts(self):
        phone, data = await self.phone(), os.urandom(4 * PART)
        begun = await self.begin(phone, data)
        self.assertEqual(begun["missing"], [0, 1, 2, 3])
        for part in (2, 0, 2):   # 順序不拘，同一塊重送沒關係
            self.assertTrue((await self.put(phone, begun["file"], part, data))["ok"])
        again = await self.begin(phone, data)
        self.assertEqual((again["file"], again["missing"]), (begun["file"], [1, 3]))
        early = await self.ask(phone, "blob_end", file=begun["file"])
        self.assertEqual((early["why"], early["missing"]), ("missing", [1, 3]))
        self.assertTrue(early["say"])
        for part in early["missing"]:
            await self.put(phone, begun["file"], part, data)
        done = await self.ask(phone, "blob_end", file=begun["file"])
        self.assertEqual(await self.ask(phone, "blob_end", file=begun["file"]), done)       # 重送一樣
        self.assertTrue((await self.put(phone, begun["file"], 0, data))["ok"])
        self.assertEqual((await self.begin(phone, data))["missing"], [])
        self.assertEqual(await phone.download(done["file"]), data)
        self.assertEqual(sorted(os.listdir(self.store_folder)), [begun["file"] + ".bin"])    # 一塊一塊的收乾淨了

    async def test_same_id_with_other_content_is_refused(self):
        phone, data = await self.phone(), b"x" * 100
        first = await self.begin(phone, data)
        self.assertEqual((await self.begin(phone, data + b"y"))["why"], "bad_request")
        self.assertEqual((await self.begin(phone, b"z" * 100))["why"], "bad_request")
        self.assertEqual((await self.begin(phone, data))["file"], first["file"])

    async def test_wrong_sum_can_be_sent_again(self):
        phone, data = await self.phone(), os.urandom(PART + 5)
        begun = await self.begin(phone, data)
        await self.put(phone, begun["file"], 0, b"\0" * len(data))
        await self.put(phone, begun["file"], 1, data)
        bad = await self.ask(phone, "blob_end", file=begun["file"])
        self.assertEqual((bad["why"], bad["missing"]), ("bad_sum", [0, 1]))
        self.assertEqual((await phone.say("", files=[begun["file"]]))[1]["why"], "not_found")   # 壞的不會交給她
        self.assertEqual(await phone.download(await phone.upload("a.bin", data, ident="up-1")), data)

    async def test_too_big_too_many_and_nonsense(self):
        phone = await self.phone()
        self.assertEqual((await self.begin(phone, b"x", size=app_store.MAX_BYTES + 1))["why"], "too_big")
        self.assertTrue((await self.begin(phone, b"x", "up-max", size=app_store.MAX_BYTES))["ok"])
        for bad in ({"size": 0}, {"size": True}, {"size": "9"}, {"sha256": "x"}, {"id": ""}, {"id": 5}):
            self.assertEqual((await self.begin(phone, b"x", **bad))["why"], "bad_request", bad)
        begun = await self.begin(phone, b"abc", "up-3")
        for bad in ({"part": 1}, {"part": -1}, {"part": True}, {"data": "!!"}, {"data": 3}, {"data": "YWJjZA=="}):
            body = {"file": begun["file"], "part": 0, "data": "YWJj", **bad}
            self.assertEqual((await self.ask(phone, "blob_put", **body))["why"], "bad_request", bad)
        shown = await phone.upload("a", b"abc")
        many = (await phone.say("", files=[shown["id"]] * 9))[1]
        self.assertEqual((many["why"], "8 個" in many["say"]), ("too_big", True))
        self.assertEqual((await phone.say("看", files="f_1"))[1]["why"], "bad_request")
        self.assertEqual(self.blocked(), [("app_too_large", "file"), ("app_too_large", "files")])

    async def test_two_files_at_once_do_not_mix(self):
        phone, one, two = await self.phone(), os.urandom(2 * PART), os.urandom(2 * PART)
        first, second = await self.begin(phone, one, "up-a"), await self.begin(phone, two, "up-b")
        for part in (0, 1):
            await self.put(phone, first["file"], part, one)
            await self.put(phone, second["file"], part, two)
        for begun, data in ((second, two), (first, one)):
            self.assertEqual(await phone.download((await self.ask(phone, "blob_end", file=begun["file"]))["file"]), data)

    async def test_a_full_part_fits_through_the_door(self):
        phone = await self.phone()
        await phone.upload("a.bin", os.urandom(PART))
        size = max(len(token) for token in phone.sent)
        self.assertTrue(900_000 < size < app_gateway.BODY_MAX, size)

    async def test_the_line_with_files_counts_once(self):
        phone = await self.phone()
        shown = await phone.upload("a.txt", b"abc")
        first, _ = await self.say(phone, "看", ident="same", files=[shown["id"]])
        self.now += 90_000                                     # 檔案都過期了才又重送同一句
        again, new = await self.say(phone, "看", ident="same", files=[shown["id"]])
        self.assertEqual((again["duplicate"], again["seq"], new), (True, first["seq"], []))
        self.assertEqual(len(self.brain.said), 1)

    async def test_shaky_line_from_the_fake_server(self):
        phone = await self.phone()
        await self.say(phone, "傳到一半斷掉")
        begun = await self.begin(phone, b"abc")
        self.assertEqual([(await self.put(phone, begun["file"], 0, b"abc")).get("why") for _ in range(2)], ["busy", None])

    async def test_a_computer_without_a_store(self):
        self.brain.xl.store = None
        phone = await self.phone()
        self.assertFalse({"upload", "files"} & set((await self.ask(phone, "status"))["caps"]))
        self.assertEqual((await self.begin(phone, b"x"))["why"], "unsupported")
        self.assertEqual((await phone.say("看", files=["f_u1"]))[1]["why"], "unsupported")
        self.assertTrue((await phone.say("看"))[1]["ok"])


class OnlyWhatSheSentTests(Case):
    """放行的在前面，擋的在後面。"""

    async def test_going_on_from_part_five_and_looking_again(self):
        phone = await self.phone()
        data = os.urandom(6 * PART + 9)
        file = (await self.brain.xl.keep("k", [{"name": "大.zip", "mime": "application/zip", "data": data}]))[0]
        for part in (5, 6, 5):                                 # 斷線後從第 5 塊接、同一塊再要一次
            got = await self.ask(phone, "blob_get", id=file["id"], part=part)
            self.assertEqual(base64.b64decode(got["data"]), data[part * PART:(part + 1) * PART])
        self.now += 29 * 86400                                 # 快一個月後回頭再看
        self.store.purge()
        self.assertEqual(await phone.download(file), data)
        self.assertEqual(await phone.download(file), data)     # 同一個按兩次
        self.assertEqual(self.blocked(), [])

    async def test_paths_guesses_and_expired_ones(self):
        phone = await self.phone()
        _, new = await self.say(phone, "檔案過期")
        gone = new[-1]["files"][0]["id"]
        mine = await phone.upload("a.txt", b"abc")
        hers = (await self.brain.xl.keep("k", [{"name": "b.txt", "mime": "text/plain", "data": b"abc"}]))[0]
        await self.begin(phone, b"abc", "open")
        half = self.db.execute("SELECT id FROM app_blobs WHERE state='open'").fetchone()[0]
        self.now += 86401
        for ident in (gone, mine["id"], half, "f_u" + "0" * 24, "../t.sqlite3", "C:\\Windows\\win.ini", "f_u%", "",
                      str(self.store.path(hers["id"]))):
            self.assertEqual((await self.ask(phone, "blob_get", id=ident, part=0))["why"], "not_found", ident)
        self.assertEqual((await phone.say("", files=[hers["id"]]))[1]["why"], "not_found")   # 她送的不能當成他傳的
        self.assertTrue((await self.ask(phone, "blob_get", id=hers["id"], part=0))["ok"])
        self.assertEqual(set(self.blocked()), {("app_file", "not_found")})


class StandbyTests(Case):
    async def test_chat_still_takes_files(self):
        phone = await self.phone()
        self.brain.standby = True                              # standby 開著，聊天照常傳圖
        shown = await phone.upload("我的照片.png", png(8, 8), "image/png", "image")
        self.assertTrue((await self.say(phone, "這張照片", files=[shown["id"]]))[0]["ok"])
        self.brain.standby = False                             # 關掉後再傳
        self.assertTrue((await self.say(phone, "再一次", files=[shown["id"]]))[0]["ok"])
        self.assertEqual(self.blocked(), [])


class HerFilesTests(Case):
    async def test_every_kind_arrives_and_downloads(self):
        phone = await self.phone()
        for word, kinds in (("圖片", ["image"]), ("檔案", ["file", "file"]), ("圖表", ["chart"]), ("語音", ["voice"]),
                            ("長答案", ["file"])):
            _, new = await self.say(phone, word)
            last = new[-1]
            self.assertEqual(([file["kind"] for file in last["files"]], last["text"], last["kind"]), (kinds, "", "reply"))
            for file in last["files"]:
                self.assertEqual(set(file), {"id", "kind", "name", "mime", "size", "sha256", "w", "h", "secs", "thumb", "thumb_sha256", "thumb_size"})
                self.assertEqual(len(await phone.download(file)), file["size"])
                self.assertEqual((file["w"], file["h"]), (640, 480) if file["kind"] in ("image", "chart") else (None, None))
                self.assertEqual(file["secs"], 2 if word == "語音" else None)
                self.assertEqual([file[name] is None for name in ("thumb", "thumb_sha256", "thumb_size")],
                                 [file["w"] is None] * 3)
                if file["thumb"]:
                    small = await phone.download({"id": file["thumb"], "sha256": file["thumb_sha256"]})
                    self.assertEqual(len(small), file["thumb_size"])
                    self.assertNotEqual(file["thumb_sha256"], file["sha256"])

    async def test_one_that_did_not_make_it_is_said(self):
        phone = await self.phone()
        _, new = await self.say(phone, "少一個檔")
        self.assertEqual((new[-1]["text"], [file["name"] for file in new[-1]["files"]]), ("有 1 個檔案沒附上。", ["筆記.txt"]))

    async def test_phones_that_cannot_take_files_read_the_old_line(self):
        old, plain = await self.phone(OldPhone), await self.phone()
        plain.can = None                                       # 最早那版的手機
        for phone in (old, plain):
            _, new = await self.say(phone, "檔案")
            self.assertEqual((new[-1]["text"], new[-1]["files"], new[-1]["kind"]),
                             (app_inbox.FILES_LINE.format(n=2), [], "notice"))
            _, new = await self.say(phone, "語音")
            self.assertEqual(new[-1]["text"], "那我用說的。")    # 只多了聲音的那一則不用提
            _, new = await self.say(phone, "地圖")
            self.assertIsNone(new[-1]["map"])
            _, new = await self.say(phone, "網址")
            self.assertEqual(new[-1]["type"], "message")
            await phone.poll()

    async def test_a_phone_that_takes_only_some(self):
        phone = await self.phone()
        phone.can = [word for word in CAN if word != "file"]
        shown = await phone.upload("a.png", png(8, 8), "image/png", "image")
        note = await phone.upload("b.txt", b"abc")
        _, new = await self.say(phone, "", files=[shown["id"], note["id"]])
        self.assertEqual((new[0]["files"], new[0]["text"]), ([shown], "（傳了 1 個檔案）"))

    async def test_quoting_a_picture_says_which(self):
        phone = await self.phone()
        _, new = await self.say(phone, "圖片")
        await self.say(phone, "這張好看", quote={"key": new[-1]["key"]})
        self.assertEqual([item for item in phone.saved.values() if item["text"] == "這張好看"][0]["quote"]["text"], "（貓.png）")


class LinkAndMapTests(Case):
    async def test_the_words_first_then_the_card_under_them(self):
        phone = await self.phone()
        _, new = await self.say(phone, "網址")
        words, update = new[-2:]
        self.assertEqual((update["type"], update["ref"]), ("card_update", words["key"]))
        card = phone.screen[words["key"]]["card"]
        self.assertEqual((card["kind"], card["title"], card["footer"]), ("link", "一隻貓坐在鋼琴上", "新聞網"))
        self.assertEqual(card["sections"][0]["actions"], [{"type": "link", "label": "打開", "url": "https://example.com/cat"}])
        self.assertIn("https://example.com/cat", phone.screen[words["key"]]["text"])
        self.assertEqual(len(await phone.download({"id": card["image"], "sha256": card["image_sha256"]})), card["image_size"])
        _, new = await self.say(phone, "網址沒圖")
        self.assertIsNone(new[-1]["card"]["image"])
        _, new = await self.say(phone, "網址抓不到")
        self.assertEqual((new[-1]["type"], new[-1]["card"], "https://" in new[-1]["text"]), ("message", None, True))

    async def test_map(self):
        phone = await self.phone()
        _, new = await self.say(phone, "地圖")
        self.assertEqual(set(new[-1]["map"]), {"q", "label"})
        _, new = await self.say(phone, "一般的話")
        self.assertIsNone(new[-1]["map"])


class PaperTests(Case):
    async def test_paper_and_computer_say_the_same(self):
        paper = (Path(__file__).parent.parent / "APP1_PROTOCOL.md").read_text(encoding="utf-8")
        phone = await self.phone()
        caps = (await self.ask(phone, "status"))["caps"]
        for word in caps:
            self.assertIn(f'"{word}"', re.search(r'"caps":\[(.*?)\]', paper, re.S)[1])
        for word in ("upload", "files", "voice", "link_preview", "map"):
            self.assertIn(word, caps)
        for word in B3:
            self.assertIn(f"`{word}`", re.search(r"   - 內容：(.*)", paper)[1])
        import xl_app  # noqa: PLC0415
        for why in xl_app.SAY:
            self.assertIn(f"`{why}`", paper)
        fakes = re.search(r"第 3 批的假資料.*?\n\n(.*?)\n\n", paper, re.S)[1]
        words = [word for word in re.findall(r"^\| `(.+?)` \|", fakes, re.M)]
        self.assertEqual(len(words), 12)
        for word in words:                                     # 紙上寫的關鍵字都真的有反應
            await self.say(phone, word)
            self.assertNotIn(f"你說「{word}」", [item["text"] for item in phone.saved.values()], word)

    async def test_old_computer_has_none_of_it(self):
        phone = await self.phone()
        self.gateway.new_ops = False
        for op in ("blob_begin", "blob_put", "blob_end"):
            self.assertEqual((await phone.call(op, id=str(uuid.uuid4())))[0], 404)

    async def test_nothing_readable_on_the_wire(self):
        phone = await self.phone()
        shown = await phone.upload("很特別的檔名.txt", b"very special words")
        await self.say(phone, "", files=[shown["id"]])
        for text in phone.sent + phone.received:
            self.assertNotIn("special", text)
            self.assertNotIn("檔名", text)


class PurgeTests(Case):
    async def test_his_a_day_hers_a_month_and_nothing_else(self):
        phone = await self.phone()
        mine = await phone.upload("a.txt", b"abc")
        hers = (await self.brain.xl.keep("k", [{"name": "b.txt", "mime": "text/plain", "data": b"abc"}]))[0]
        begun = await self.begin(phone, b"abc", "never-finished")
        await self.put(phone, begun["file"], 0, b"abc")
        for name in ("主人的.txt", "f_u123.bin", "f_u" + "0" * 24 + ".bin.bak"):     # 不是我們取的名字：不動
            (self.store_folder / name).write_bytes(b"x")
        lone = "f_u" + "a" * 24 + ".bin"                       # 沒有紀錄的：放一天也清掉
        (self.store_folder / lone).write_bytes(b"x")
        (self.store_folder / ("f_u" + "b" * 24 + ".bin")).mkdir()
        self.assertEqual(self.store.purge(), 0)
        self.now += 86401
        self.assertEqual(self.store.purge(), 3)
        left = set(os.listdir(self.store_folder))
        self.assertEqual(left, {hers["id"] + ".bin", "主人的.txt", "f_u123.bin", "f_u" + "0" * 24 + ".bin.bak",
                                "f_u" + "b" * 24 + ".bin"})
        self.assertIsNone(self.store.file(mine["id"]))
        self.now += 30 * 86400
        self.assertEqual((self.store.purge(), self.store.file(hers["id"])), (1, None))
        self.assertNotIn(hers["id"] + ".bin", os.listdir(self.store_folder))

    async def test_opening_twice_does_not_write(self):
        before = self.db.total_changes
        app_store.Store(self.db, self.store_folder)
        self.assertEqual(self.db.total_changes, before)


def noise(wide, high):
    """壓不小的 PNG，當作真的照片那麼大。"""
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    rows = b"".join(b"\0" + os.urandom(wide * 3) for _ in range(high))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", wide, high, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


class ThumbTests(unittest.TestCase):
    """真的縮一次（和畫圖表同一個系統 Python）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder, self.now = Path(tmp.name) / "中文資料夾", 1000.0   # 路徑裡有中文也要能用
        self.db = xl_sqlite.connect(Path(tmp.name) / "t.sqlite3")
        self.addCleanup(self.db.close)
        self.store = app_store.Store(self.db, self.folder, lambda: self.now)

    def test_a_big_picture_gets_a_small_one(self):
        data = noise(1000, 500)
        shown = self.store.add("k", "圖.png", "image/png", data)
        path, size, digest = self.store.file(shown["thumb"])
        small = path.read_bytes()
        self.assertEqual((len(small), hashlib.sha256(small).hexdigest()), (shown["thumb_size"], shown["thumb_sha256"]))
        self.assertEqual((size, digest), (shown["thumb_size"], shown["thumb_sha256"]))
        self.assertLess(size, len(data))
        self.assertEqual(app_ours.picture_size(path), (720, 360))
        self.assertEqual(self.store.file(shown["id"])[0].read_bytes(), data)          # 原圖一個位元組都沒動
        with mock.patch.object(line_chart, "thumb", side_effect=AssertionError):
            self.assertEqual(self.store.add("k", "圖.png", "image/png", data), shown)   # 再來一次不重做
        self.now += app_store.KEEP["out"] + 1
        for each in self.folder.iterdir():
            os.utime(each, (0, 0))
        self.assertEqual((self.store.purge(), list(self.folder.iterdir())), (2, []))

    def test_small_moving_or_not_a_picture_has_none(self):
        big = os.urandom(300 * 1024)
        with mock.patch.object(line_chart, "thumb", side_effect=AssertionError):
            for key, mime, data in (("a", "image/png", noise(40, 40)), ("b", "image/gif", b"GIF89a" + big),
                                    ("c", "application/pdf", big)):
                self.assertIsNone(self.store.add(key, "x", mime, data)["thumb"], key)

    def test_a_broken_picture_still_goes(self):
        data = b"\x89PNG\r\n\x1a\n" + os.urandom(300 * 1024)
        with self.assertLogs("xl_app", "WARNING"):
            shown = self.store.add("k", "壞的.png", "image/png", data)
        self.assertEqual((shown["thumb"], shown["thumb_sha256"], shown["thumb_size"]), (None, None, None))
        self.assertEqual(self.store.file(shown["id"])[1], len(data))
        self.assertEqual(len(list(self.folder.iterdir())), 1)

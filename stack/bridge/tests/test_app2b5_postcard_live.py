"""手機上的「她的手帳」那一頁：手帳、收藏、拿圖，對的是真的電腦端。要先裝門口的套件（jwcrypto、segno）。"""
import base64
import hashlib
import time
import uuid
from unittest import mock

import app_facts
import guard_events
import xl_postcard
from tests.test_app2b2_ours import png
from tests.test_app2b4_live import Room

EMPTY = {"ok": True, "items": [], "next": "", "more": False, "unread": 0}


class AlbumTests(Room):
    def write(self, text, picture=None, sent=True, about=""):
        xl_postcard.init(self.db)
        image = xl_postcard._keep(self.db, picture) if picture else {}
        with self.db:
            return str(self.db.execute(
                "INSERT INTO xl_postcards (made, sent, text, about, name, mime, size, sha256, w, h) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (time.time(), time.time() if sent else None, text, about,
                 *(image.get(name) for name in ("name", "mime", "size", "sha256", "w", "h")))).lastrowid)

    async def page(self, **want):
        return await self.ask("postcards", **want)

    async def act(self, op, card, **more):
        return await self.ask("postcard_act", id=more.pop("id", str(uuid.uuid4())), op=op, card=card)

    async def test_turning_the_pages(self):
        await self.opened()
        self.assertIn("postcards", await self.caps())
        self.assertEqual(await self.page(), EMPTY)
        ids = [self.write(f"第 {n} 張", about="路上") for n in range(1, 6)]
        self.write("還沒寄的", sent=False)
        first = await self.page(limit=2)
        self.assertEqual(([row["id"] for row in first["items"]], first["more"], first["unread"]), ([ids[4], ids[3]], True, 5))
        self.assertEqual({key: first["items"][0][key] for key in ("text", "about", "image", "kept", "read")},
                         {"text": "第 5 張", "about": "路上", "image": None, "kept": False, "read": False})
        second = await self.page(limit=2, before=first["next"])
        last = await self.page(limit=2, before=second["next"])
        self.assertEqual([row["id"] for row in second["items"] + last["items"]], [ids[2], ids[1], ids[0]])
        self.assertEqual((last["more"], last["next"]), (False, ""))

    async def test_the_picture_never_expires(self):
        await self.opened()
        data = png(30, 20, 300_000)
        self.write("你看", data)
        image = (await self.page())["items"][0]["image"]
        self.assertEqual((image["kind"], image["mime"], image["w"], image["h"], image["size"]), ("image", "image/png", 30, 20, len(data)))
        got, part, parts = b"", 0, 1
        while part < parts:
            answer = await self.ask("blob_get", id=image["id"], part=part)
            got, part, parts = got + base64.b64decode(answer["data"]), part + 1, answer["parts"]
        self.assertEqual(hashlib.sha256(got).hexdigest(), image["sha256"])
        for wrong in ("f_c1_" + "0" * 16, "f_c9_" + image["sha256"][:16], "f_c_", "f_c1"):
            self.assertEqual((await self.ask("blob_get", id=wrong, part=0))["why"], "not_found", wrong)

    async def test_keeping_one_and_she_knows(self):
        await self.opened()
        one, two = self.write("今天的雲好像鯨魚"), self.write("想你")
        self.assertEqual(await self.act("read", two), {"ok": True, "say": ""})
        self.assertEqual((await self.act("keep", one, id="k1"))["say"], "收進手帳了。")
        self.assertTrue((await self.act("keep", one, id="k1"))["ok"])          # 斷線重送
        kept = await self.page(kept=True)
        self.assertEqual(([row["id"] for row in kept["items"]], kept["unread"]), ([one], 0))
        self.assertIn("你寄的那張明信片「今天的雲好像鯨魚」", await self.told())
        self.assertNotIn("你寄的那張明信片", await self.told())
        self.assertIn("鯨魚", app_facts.facts(self.db, time.time(), idle=True)[0])   # 自己醒著的她也聽說一次
        self.assertEqual(app_facts.facts(self.db, time.time(), idle=True), [])
        self.assertTrue((await self.act("unkeep", one))["ok"])
        self.assertEqual((await self.page(kept=True))["items"], [])
        for op in ("unkeep", "keep", "unkeep"):                                       # 她還沒聽說就又拿掉：不提
            self.assertTrue((await self.act(op, two))["ok"])
        self.assertNotIn("明信片", await self.told())
        self.assertEqual((await self.act("keep", "99"))["why"], "not_found")
        self.assertEqual((await self.act("keep", self.write("還沒寄的", sent=False)))["why"], "not_found")

    async def test_standby_shuts_the_album(self):
        live = await self.opened()
        one = self.write("今天的雲好像鯨魚", png(9, 9))
        with mock.patch.object(live.app, "standby_now", lambda: True), mock.patch.object(guard_events, "note") as note:
            for _ in range(2):
                self.assertEqual(await self.page(), EMPTY)
                self.assertEqual((await self.act("keep", one))["why"], "standby")
            self.assertEqual([call.args for call in note.call_args_list if call.args[0] == "app_standby"],
                             [("app_standby", "postcards", "block", "app.postcards")])
        self.assertEqual((await self.page())["items"][0]["kept"], False)

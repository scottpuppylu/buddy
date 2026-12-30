"""協定和假伺服器。從手機的角度走：交代的事、幫手、明信片、現在別吵我；門口和加密都是真的。"""
from unittest import mock

import xl_app
from tests.test_app2b3_protocol import Case

B5 = ("helpers", "quiet", "work", "postcards")


class WorkTests(Case):
    async def items(self, phone, **body):
        return (await self.ask(phone, "work", **body))["items"]

    async def after(self, phone):
        await self.settle()
        return await phone.poll()

    async def test_caps_and_an_old_computer(self):
        phone = await self.phone()
        self.assertEqual([word for word in B5 if word not in (await self.ask(phone, "status"))["caps"]], [])
        self.gateway.new_ops = False
        for op in ("work", "work_act", "postcards", "postcard_act"):
            self.assertEqual((await phone.call(op))[0], 404, op)

    async def test_two_pages_live_ones_only_on_the_first(self):
        phone = await self.phone()
        first = await self.ask(phone, "work", limit=20)
        self.assertEqual((len(first["items"]), first["more"], first["items"][0]["state"]), (22, True, "asking"))
        last = await self.ask(phone, "work", limit=20, before=first["next"])
        self.assertEqual((len(last["items"]), last["more"], last["next"]), (7, False, ""))
        self.assertEqual(len({row["id"] for row in first["items"] + last["items"]}), 29)

    async def test_cancel_once_then_it_is_used(self):
        phone = await self.phone()
        done = await self.ask(phone, "work_act", id="a1", op="cancel", work="w1")
        self.assertEqual(done, {"ok": True, "say": "取消了。"})
        self.assertEqual(await self.ask(phone, "work_act", id="a1", op="cancel", work="w1"), done)      # 重送給一樣的
        self.assertEqual((await self.ask(phone, "work_act", id="a2", op="cancel", work="w1"))["why"], "used")
        row = next(row for row in await self.items(phone) if row["id"] == "w1")
        self.assertEqual((row["state"], row["can"]), ("cancelled", ["retry", "due"]))

    async def test_retry_says_his_words_again_once(self):
        phone = await self.phone()
        for _ in range(2):
            self.assertEqual(await self.ask(phone, "work_act", id="r1", op="retry", work="w2"), {"ok": True, "say": "重新交給她了。"})
        new = await self.after(phone)
        self.assertEqual([(item["key"], item["text"]) for item in new if item["role"] == "me"], [("self:r1", "幫我查明天高鐵還有沒有位子")])
        self.assertEqual(self.brain.said, ["幫我查明天高鐵還有沒有位子"])

    async def test_after_a_restart_a_resend_does_nothing_again(self):
        phone = await self.phone()
        await self.ask(phone, "work_act", id="r1", op="retry", work="w2")
        self.brain.xl._acted.clear()
        self.assertEqual(await self.ask(phone, "work_act", id="r1", op="retry", work="w2"), {"ok": True, "say": "", "duplicate": True})
        self.assertEqual(len(self.brain.said), 1)

    async def test_due(self):
        phone = await self.phone()
        for due, kept in ((self.now + 60, int(self.now + 60)), (None, 0)):
            self.assertTrue((await self.ask(phone, "work_act", id=f"d{kept}", op="due", work="w3", due=due))["ok"])
            self.assertEqual(next(row for row in await self.items(phone) if row["id"] == "w3")["due"], kept)

    async def test_helpers_can_be_stopped_one_by_one(self):
        phone = await self.phone()
        self.brain.work.start("big", "幫我比較三台除濕機")
        self.assertTrue((await self.ask(phone, "work_act", id="s1", op="stop", work="big", helper="h1"))["ok"])
        row = (await self.items(phone))[0]
        self.assertEqual([(each["state"], each["can"]) for each in row["helpers"]], [("stopped", []), ("doing", ["stop"])])
        _, new = await self.say(phone, "派幫手")
        self.assertEqual(new[-1]["extra"]["steps"], ["上網查", "整理"])

    async def test_bad_shapes(self):
        phone = await self.phone()
        for body in ({}, {"id": "x", "op": "delete", "work": "w1"}, {"id": "x", "op": "cancel"}, {"id": "x", "op": "stop", "work": "w1"},
                     {"id": "x", "op": "due", "work": "w1", "due": "明天"}, {"id": "x" * 65, "op": "cancel", "work": "w1"},
                     {"id": "x", "op": "due", "work": "w1", "due": True}):
            self.assertEqual((await self.ask(phone, "work_act", **body))["why"], "bad_request", body)
        for op, body in (("work", {"limit": 0}), ("work", {"before": 3}), ("postcards", {"limit": "x"}),
                         ("postcard_act", {"id": "x", "op": "burn", "card": "1"})):
            self.assertEqual((await self.ask(phone, op, **body))["why"], "bad_request", body)

    async def test_a_failure_does_not_use_up_the_id(self):
        phone = await self.phone()
        with mock.patch.dict(self.brain.xl.asks, {"work_act": lambda want: xl_app.fail("busy")}):
            self.assertEqual((await self.ask(phone, "work_act", id="a1", op="cancel", work="w1"))["why"], "busy")
        self.assertTrue((await self.ask(phone, "work_act", id="a1", op="cancel", work="w1"))["ok"])


class PostcardTests(Case):
    async def test_a_card_arrives_as_a_message_and_in_the_album(self):
        phone = await self.phone()
        _, new = await self.say(phone, "明信片")
        came = new[-1]
        self.assertEqual((came["kind"], came["text"], came["extra"]["postcard"]), (
            "proactive", "路上看到這個，想給你看。", {"id": "4", "about": "滑脆看到的"}))
        album = await self.ask(phone, "postcards")
        self.assertEqual((album["items"][0]["id"], album["unread"], album["more"]), ("4", 3, False))
        self.assertEqual(album["items"][0]["image"], came["files"][0])
        self.assertEqual(len(await phone.download(came["files"][0])), came["files"][0]["size"])
        _, new = await self.say(phone, "明信片沒圖")
        self.assertEqual(new[-1]["files"], [])

    async def test_keep_read_and_pages(self):
        phone = await self.phone()
        self.assertEqual([card["id"] for card in (await self.ask(phone, "postcards", kept=True))["items"]], ["2"])
        await self.ask(phone, "postcard_act", id="k1", op="keep", card="3")
        kept = await self.ask(phone, "postcards", kept=True, limit=1)
        self.assertEqual(([card["id"] for card in kept["items"]], kept["next"], kept["unread"]), (["3"], "3", 1))
        self.assertEqual([card["id"] for card in (await self.ask(phone, "postcards", kept=True, before="3"))["items"]], ["2"])
        await self.ask(phone, "postcard_act", id="k2", op="unkeep", card="3")
        self.assertEqual((await self.ask(phone, "postcard_act", id="k3", op="read", card="99"))["why"], "not_found")

    async def test_waits_while_standby(self):
        phone = await self.phone()
        await self.say(phone, "先不要記")
        _, new = await self.say(phone, "明信片")
        self.assertEqual([item for item in new if item["extra"].get("postcard")], [])
        _, new = await self.say(phone, "先不要記")
        self.assertTrue([item for item in new if item["extra"].get("postcard")])


class QuietTests(Case):
    async def test_quiet_until_and_off(self):
        phone = await self.phone()
        for n, until in enumerate((self.now + 3600, self.now + 90 * 3600, 0, self.now - 5, "x", None)):
            self.assertEqual(await self.ask(phone, "facts", id=f"q{n}", items=[{"kind": "quiet", "at": self.now, "until": until}]), {"ok": True})
        self.assertEqual([until for kind, until in self.brain.notes if kind == "quiet"],
                         [self.now + 3600, self.now + 86400, 0, 0, 0, 0])

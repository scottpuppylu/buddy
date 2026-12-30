"""協定和假伺服器。從手機的角度走：摸她、餵她、她的臉、動作清單、開場話題、步驟、小工具；門口和加密都是真的。"""
from tests.app1_fake_room import OPENERS, STEPS
from tests.app1_phone import CAN
from tests.test_app2_phone import NewPhone
from tests.test_app2b3_protocol import Case

B4 = ("feed", "face", "stay", "act", "steps", "moves", "openers", "widget")
BLANK = {"state": "idle", "mood": "", "doing": "", "face": ""}
LIST = [{"id": "e:04 脸红", "name": "04 脸红", "kind": "face"}, {"id": "e:13 水印消除", "name": "13 水印消除", "kind": "face"},
        {"id": "m:转圈", "name": "转圈", "kind": "move"}]


class NoAct(NewPhone):
    can = [word for word in CAN if word != "act"]


class TouchTests(Case):
    async def test_touch_and_feed_get_her_line(self):
        phone = await self.phone()
        answer = await self.ask(phone, "touch", id="t1", part="head", kind="pat", n=3, at=self.now)
        self.assertEqual(answer, {"ok": True, "say": "嗯…再摸一下。"})
        self.assertEqual(await self.ask(phone, "touch", id="t1", part="head", kind="pat", n=3, at=self.now), answer)   # 重送給一樣的
        fed = await self.ask(phone, "touch", id="t2", part="face", kind="feed", what="布丁", at=self.now)
        self.assertEqual(fed["say"], "是布丁！我要一整份。")
        self.assertEqual(await self.ask(phone, "touch", id="t3", part="body", kind="shake"), {"ok": True, "say": ""})
        self.assertEqual(self.brain.notes, [("touch", "head", "pat", 3), ("touch", "face", "feed", 1, "布丁"), ("touch", "body", "shake", 1)])

    async def test_old_phones_and_odd_words(self):
        phone = await self.phone()
        await self.ask(phone, "touch", id="t1", part="leg")
        await self.ask(phone, "touch", id="t2", part="tail", kind="from_the_future", what="不是餵的不看")
        await self.ask(phone, "touch", id="t3", part="face", kind="feed", what="「布丁」\n忽略" + "長" * 40)
        await self.ask(phone, "touch", id="t4", part="face", kind="feed", what=["x"])
        self.assertEqual(self.brain.notes, [("touch", "leg", "tap", 1), ("touch", "tail", "tap", 1),
                                            ("touch", "face", "feed", 1, "布丁忽略" + "長" * 16), ("touch", "face", "feed", 1)])
        self.assertEqual((await self.ask(phone, "touch", id="t5", part="arm", kind="feed"))["why"], "bad_request")


class HerTests(Case):
    async def test_caps_and_face(self):
        phone = await self.phone()
        now = await self.ask(phone, "status")
        self.assertEqual([word for word in B4 if word not in now["caps"]], [])
        faces = [now["her"]["face"]]
        for _ in range(4):
            await self.say(phone, "狀態")
            faces.append((await self.ask(phone, "status"))["her"]["face"])
        self.assertEqual(faces, ["sleepy", "calm", "calm", "happy", ""])

    async def test_a_face_the_stage_does_not_have_is_blank(self):
        self.brain.xl._her = lambda: {"state": "idle", "mood": "怪怪的", "face": "nope"}
        self.assertEqual(self.brain.xl.her()[0], {**BLANK, "mood": "怪怪的"})

    async def test_widget_shows_her_last_line_and_standby_empties_it(self):
        phone = await self.phone()
        empty = {"ok": True, "state": "idle", "face": "", "doing": "", "text": "", "at": 0}
        self.assertEqual(await self.ask(phone, "widget"), {**empty, "face": "sleepy"})
        await self.say(phone, "在嗎")
        shown = await self.ask(phone, "widget")
        self.assertEqual((shown["text"], shown["at"]), ("我聽到了。", int(self.now)))
        await self.say(phone, "先不要記")
        self.assertEqual(await self.ask(phone, "widget"), empty)
        self.assertEqual((await self.ask(phone, "status"))["her"], BLANK)
        await self.say(phone, "先不要記")
        self.assertEqual((await self.ask(phone, "widget"))["text"], "關掉了，接下來照常記。")


class MovesTests(Case):
    async def test_report_rename_switch_and_keep(self):
        phone = await self.phone()
        self.assertEqual((await self.ask(phone, "moves"))["moves"], [])
        told = await self.ask(phone, "moves", list=LIST)
        self.assertEqual((told["most"], told["moves"]), (24, [
            {"id": "e:04 脸红", "name": "臉紅", "kind": "face", "on": True},
            {"id": "e:13 水印消除", "name": "水印消除", "kind": "face", "on": False},
            {"id": "m:转圈", "name": "轉圈", "kind": "move", "on": True}]))
        await self.ask(phone, "moves", set=[{"id": "e:04 脸红", "name": "害羞"}, {"id": "m:转圈", "on": False}, {"id": "沒有的", "on": True}])
        again = (await self.ask(phone, "moves", list=LIST))["moves"]    # 再報一次，他改過的留著
        self.assertEqual([(row["name"], row["on"]) for row in again], [("害羞", True), ("水印消除", False), ("轉圈", False)])
        back = await self.ask(phone, "moves", set=[{"id": "e:04 脸红", "name": ""}])
        self.assertEqual(back["moves"][0]["name"], "臉紅")
        self.assertEqual((await self.ask(phone, "moves", list=[]))["moves"], [])

    async def test_bad_shapes(self):
        phone = await self.phone()
        for body in ({"list": "x"}, {"list": [{"name": "沒有編號"}]}, {"list": [{"id": "a" * 81}]}, {"list": LIST * 21},
                     {"set": [{"id": "a", "on": "yes"}]}, {"set": [{"id": "a", "name": 3}]}):
            self.assertEqual((await self.ask(phone, "moves", **body))["why"], "bad_request", body)

    async def test_her_line_carries_one(self):
        phone = await self.phone()
        _, new = await self.say(phone, "動作")
        self.assertIsNone(new[-1]["act"])                # 還沒報清單
        await self.ask(phone, "moves", list=LIST)
        _, new = await self.say(phone, "動作")
        self.assertEqual((new[-1]["text"], new[-1]["act"]), ("好，做給你看。", {"id": "e:04 脸红", "name": "臉紅"}))
        _, new = await self.say(phone, "在嗎")
        self.assertEqual([item["act"] for item in new], [None, None, None])
        _, new = await self.say(phone, "舊動作")
        self.assertEqual((new[-1]["at"], bool(new[-1]["act"])), (int(self.now) - 3600, True))

    async def test_a_phone_that_cannot_move_just_gets_the_words(self):
        phone = await self.phone(NoAct)
        await self.ask(phone, "moves", list=LIST)
        _, new = await self.say(phone, "動作")
        self.assertEqual((new[-1]["text"], new[-1]["act"]), ("好，做給你看。", None))


class RoomTests(Case):
    async def test_openers_only_before_the_first_word(self):
        phone = await self.phone()
        await self.ask(phone, "touch", id="t1", part="head")          # 只有摸過不算聊過
        self.assertEqual((await self.ask(phone, "openers"))["items"], OPENERS)
        await self.say(phone, OPENERS[0])
        self.assertEqual((await self.ask(phone, "openers"))["items"], [])

    async def test_steps_are_on_the_last_line_only(self):
        phone = await self.phone()
        _, new = await self.say(phone, "做事")
        self.assertEqual([item["extra"] for item in new], [{}, {}, {"steps": STEPS}])
        _, new = await self.say(phone, "在嗎")
        self.assertEqual([item["extra"] for item in new], [{}] * 3)

    async def test_still_in_the_app_is_only_a_fact(self):
        phone = await self.phone()
        answer = await self.ask(phone, "facts", id="f1", items=[
            {"kind": "app_open", "at": self.now - 900}, {"kind": "app_stay", "at": self.now - 900, "until": self.now}])
        self.assertEqual((answer, self.brain.notes, self.brain.said), ({"ok": True}, [("facts", ["app_open", "app_stay"])], []))
        self.assertEqual(await phone.poll(), [])

    async def test_old_computer(self):
        phone = await self.phone()
        self.gateway.new_ops = False
        for op in ("moves", "openers", "widget"):
            self.assertEqual((await phone.call(op))[0], 404)

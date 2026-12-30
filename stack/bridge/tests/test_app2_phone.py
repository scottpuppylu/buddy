"""從手機的角度走一遍。真的加解密、門口、收件匣、按鈕表、卡片；腦是假伺服器那個。"""
import asyncio
import base64
import hashlib
import json
import uuid

import app_buttons
import app_cards
import app_files
from tests.app1_phone import CAN, Phone
from tests.test_app1_gateway import Case

FIRST = ("seq", "key", "role", "kind", "request_id", "text", "part", "total", "actions", "files", "at")


class NewPhone(Phone):
    """新版的手機：把事件套到畫面上（泡泡、卡片、下面的小字、表情），照 APP1_PROTOCOL.md。"""
    can = CAN

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.screen, self.cards, self.under, self.marks, self.presence = {}, {}, {}, {}, None

    async def poll(self, wait=0, **more):
        before = set(self.saved)
        await super().poll(wait, **more)
        new = [item for key, item in self.saved.items() if key not in before]
        for item in new:
            kind, ref = item["type"], item["ref"]
            if kind == "message":
                self.screen[item["key"]] = item
            elif kind == "edit" and ref in self.screen:
                self.screen[ref] = {**item, "key": ref}
            elif kind == "retract":
                self.screen.pop(ref, None)
            elif kind == "card_update":
                if ref in self.screen:
                    self.screen[ref]["card"] = item["card"]
                self.cards[ref] = item["card"]
            elif kind == "action_done":
                self.under[ref] = item
            elif kind == "react":
                self.marks.setdefault(ref, set()).add((item["role"], item["extra"]["emoji"]))
            elif kind == "presence":
                self.presence = item
        return new

    async def view(self, name):
        answer = (await self.call("view_get", name=name))[1]
        assert answer["ok"], answer
        self.cards[answer["key"]] = answer["card"]
        return answer["card"]

    async def press(self, action, value=None, ident=None):
        body = {"id": ident or str(uuid.uuid4()), "token": action["token"]}
        return (await self.call("action", **body, **({} if value is None else {"value": value})))[1]


def buttons(card):
    return [action for part in card["sections"] for action in part["actions"]]


def named(card, label):
    return next(action for action in buttons(card) if label in action["label"])


class PhoneCase(Case):
    def open(self):
        super().open()
        self.brain.xl.clock = self.brain.xl.buttons.clock = lambda: self.now

    async def phone(self, cls=NewPhone):
        phone = cls(self.http)
        await phone.pair(self.devices.start_pairing(["https://first-test.trycloudflare.com"])[0])
        phone.number = 1
        return phone

    async def settle(self):
        while self.brain.tasks or self.brain.xl._tasks:
            await asyncio.gather(*self.brain.tasks, *self.brain.xl._tasks)

    async def say(self, phone, text, **more):
        answer = (await phone.say(text, **more))[1]
        await self.settle()
        return answer, await phone.poll()


class KeywordTests(PhoneCase):
    """APP1_PROTOCOL.md「假伺服器」那張表，一個關鍵字一條。"""

    async def test_choices_and_suggestions_are_his_words(self):
        phone = await self.phone()
        for word, count in (("選項", 3), ("建議", 4)):
            _, new = await self.say(phone, word)
            asked = new[-1]
            self.assertEqual(len(asked["actions"]), count)
            first = asked["actions"][0]
            ident = str(uuid.uuid4())
            self.assertTrue((await phone.press(first, ident=ident))["ok"])
            await self.settle()
            new = await phone.poll()
            self.assertEqual((new[0]["key"], new[0]["role"], new[0]["text"]), ("self:" + ident, "me", first["label"]))
            self.assertEqual(self.brain.said[-1], first["label"])

    async def test_thumbs_down_asks_what_was_wrong_under_the_same_line(self):
        phone = await self.phone()
        _, new = await self.say(phone, "建議")
        line = new[-1]
        up, down = [action for action in line["actions"] if action["type"] == "feedback"]
        await phone.press(down)
        await self.settle()
        await phone.poll()
        why = phone.under[line["key"]]
        self.assertIn("哪裡不好", why["text"])
        self.assertEqual(len(why["actions"]), 7)
        await phone.press(why["actions"][0])
        await self.settle()
        await phone.poll()
        self.assertEqual(self.db.execute("SELECT rating, reason FROM feedback").fetchone()[:], (-1, "記錯或忘了"))
        self.assertEqual(len(phone.screen), 2)  # 沒有多出泡泡

    async def test_a_card_with_every_button(self):
        phone = await self.phone()
        _, new = await self.say(phone, "卡片")
        card, key = new[-1]["card"], new[-1]["key"]
        self.assertEqual({action["type"] for action in buttons(card)},
                         {"say", "choice", "command", "input", "select", "link", "open", "from_the_future"})
        await phone.press(named(card, "寫一句"), "你好")
        await self.settle()
        await phone.poll()
        self.assertEqual(phone.under[key]["text"], "收到「你好」。")
        await phone.press(named(card, "選一個"), "1")
        await self.settle()
        await phone.poll()
        self.assertEqual(phone.under[key]["text"], "收到「乙」。")
        await phone.press(named(card, "換一張卡"))
        await self.settle()
        await phone.poll()
        self.assertIn("倒垃圾", json.dumps(phone.screen[key]["card"], ensure_ascii=False))
        self.assertNotIn("/fake", json.dumps(phone.received))

    async def test_menu_views_and_cancelling_a_reminder(self):
        phone = await self.phone()
        menu = await phone.view("menu")
        self.assertEqual(named(menu, "開新對話")["confirm"], app_cards.CONFIRM_NEW)
        remind = await phone.view(named(menu, "提醒")["view"])
        cancel = [action for action in buttons(remind) if action.get("style") == "danger"]
        self.assertEqual(len(cancel), 2)
        await phone.press(cancel[0])
        await self.settle()
        await phone.poll()
        self.assertEqual(self.db.execute("SELECT count(*) FROM reminders WHERE done=0").fetchone()[0], 1)
        left = phone.cards["view:remind"]
        self.assertEqual(len([action for action in buttons(left) if action.get("style") == "danger"]), 1)
        self.assertEqual(phone.screen, {})  # 卡片的事不進聊天
        for view in (await phone.call("status"))[1]["views"]:
            self.assertTrue((await phone.view(view["name"]))["sections"], view)

    async def test_opening_work_mode(self):
        """卡上那顆、打字，都直接開關。"""
        phone = await self.phone()
        self.assertTrue((await phone.press(named(await phone.view("work"), "開啟工作模式")))["ok"])
        await self.settle()
        self.assertTrue(self.brain.work_on)
        await self.say(phone, "/dsh off")
        self.assertFalse(self.brain.work_on)
        await self.say(phone, "/dsh on")
        self.assertTrue(self.brain.work_on)

    async def test_edit_retract_reaction_quote_rooms_presence(self):
        phone = await self.phone()
        await self.say(phone, "處理")
        self.assertIn("想好了，答案是 42。", [item["text"] for item in phone.screen.values()])
        self.assertNotIn("我想一下…", [item["text"] for item in phone.screen.values()])
        await self.say(phone, "收回")
        self.assertNotIn("啊這句我說錯了", [item["text"] for item in phone.screen.values()])
        ident = str(uuid.uuid4())
        await self.say(phone, "表情", ident=ident)
        self.assertEqual(phone.marks["self:" + ident], {("her", "😂")})
        _, new = await self.say(phone, "引用")
        self.assertEqual((new[-1]["quote"]["text"], new[-1]["quote"]["role"]), ("引用", "me"))
        for word, room in (("系統", "system"), ("日常", "daily")):
            self.assertEqual((await self.say(phone, word))[1][-1]["room"], room)
        await self.say(phone, "狀態")
        self.assertEqual(phone.presence["extra"]["state"], "thinking")
        self.assertEqual((await phone.call("status"))[1]["her"]["state"], "thinking")

    async def test_old_computer_and_back(self):
        phone = await self.phone()
        self.brain.gateway = self.gateway
        await self.say(phone, "舊電腦")
        for op in ("action", "react", "view_get", "blob_get", "touch", "facts"):
            self.assertEqual((await phone.call(op))[0], 404)
        self.assertEqual((await self.say(phone, "你好"))[1][-1]["text"], "我聽到了。")  # 還是能聊
        await self.say(phone, "舊電腦")
        self.assertTrue((await phone.view("console"))["sections"])


class OldPhoneTests(PhoneCase):
    """最早那版的手機（不帶 can）連新電腦。"""

    async def test_it_sees_what_it_always_saw(self):
        phone = await self.phone(Phone)
        for word in ("系統", "日常", "表情", "狀態", "收回", "處理", "卡片", "建議", "你好"):
            await phone.say(word)
            await self.settle()
        await phone.poll()
        her = [item for item in phone.saved.values() if item["role"] == "her"]
        self.assertEqual([item["text"] for item in her][:3], ["啊這句我說錯了", "我想一下…", "想好了，答案是 42。"])
        self.assertTrue(all(item["type"] == "message" and item["room"] == "chat" and not item["actions"]
                            and item["card"] is None and item["text"] for item in her))
        self.assertTrue(all(set(FIRST) <= set(item) for item in her))

    async def test_choices_are_written_out_and_approve_still_works(self):
        phone = await self.phone(Phone)
        await phone.say("選項")
        await phone.say("按鈕")
        await self.settle()
        await phone.poll()
        asked, offer = [item for item in phone.saved.values() if item["role"] == "her"]
        self.assertIn("拉麵／咖哩／你決定", asked["text"])
        self.assertEqual([action["type"] for action in offer["actions"]], ["approve"])


class ButtonTests(PhoneCase):
    """一次性代號：擋重做，不擋重送、不擋別顆。"""

    async def card(self, phone):
        return (await self.say(phone, "卡片"))[1][-1]["card"]

    async def test_same_press_sent_again_runs_once_and_a_second_press_is_refused(self):
        phone = await self.phone()
        action, ident = named(await self.card(phone), "寫一句"), str(uuid.uuid4())
        for _ in range(3):
            self.assertTrue((await phone.press(action, "你好", ident))["ok"])
        again = await phone.press(action, "再來")
        self.assertEqual((again["why"], again["say"]), ("used", app_buttons.SAY["used"]))
        await self.settle()
        self.assertEqual(self.brain.said.count("/fake echo 你好"), 1)
        self.assertIn(("app_button", "used", "block", "app.action"), self.notes)

    async def test_ten_minutes(self):
        phone = await self.phone()
        card = await self.card(phone)
        self.now += 599
        self.assertTrue((await phone.press(named(card, "顯示一句")))["ok"])
        self.now += 2
        self.assertEqual((await phone.press(named(card, "換一張卡")))["why"], "expired")
        self.assertIn(("app_button", "expired", "block", "app.action"), self.notes)
        self.assertTrue((await phone.press(named(card, "再說一次")))["ok"])  # 說一句話的一天內都能按

    async def test_input_limits_are_checked_on_the_computer(self):
        phone = await self.phone()
        action = named(await self.card(phone), "寫一句")
        for value, why in (("字" * 21, "too_long"), ("  ", "bad_request"), (None, "bad_request")):
            self.assertEqual((await phone.press(action, value))["why"], why)
        self.assertTrue((await phone.press(action, "字" * 20))["ok"])  # 被退的不算按過

    async def test_made_up_token(self):
        phone = await self.phone()
        self.assertEqual((await phone.press({"token": "x" * 16}))["why"], "expired")
        self.assertEqual((await phone.press(named(await self.card(phone), "選一個"), "9"))["why"], "bad_request")

    async def test_a_button_is_never_an_approval(self):
        phone = await self.phone()
        await self.say(phone, "按鈕")
        await self.say(phone, "選項")
        for item in list(phone.screen.values()):
            for action in item["actions"]:
                if action["type"] == "approve":
                    self.assertEqual((await phone.press(action))["why"], "expired")  # 同意不走 action


class SmallTests(PhoneCase):
    async def test_quote_uses_the_stored_words(self):
        phone = await self.phone()
        _, new = await self.say(phone, "你好")
        key = new[-1]["key"]
        _, new = await self.say(phone, "這句是什麼意思", ident=None)
        ident = str(uuid.uuid4())
        await phone.call("messages", id=ident, text="這句呢", quote={"key": key, "text": "手機亂改的"})
        await phone.call("messages", id=ident + "2", text="這句呢", quote={"key": "沒有這則"})
        await self.settle()
        await phone.poll()
        self.assertEqual(phone.saved["self:" + ident]["quote"], {"key": key, "role": "her", "text": "我聽到了。"})
        lost = phone.saved["self:" + ident + "2"]
        self.assertEqual((lost["quote"], lost["extra"]), (None, {"quote_lost": True}))

    async def test_reactions(self):
        phone = await self.phone()
        _, new = await self.say(phone, "你好")
        key, ident = new[-1]["key"], str(uuid.uuid4())
        for _ in range(2):
            self.assertEqual((await phone.call("react", id=ident, key=key, emoji="👍", on=True))[1], {"ok": True})
        await phone.poll()
        self.assertEqual(phone.marks[key], {("me", "👍")})
        self.assertEqual(self.brain.notes, [("react", "her", "👍", True)])
        for bad in ({"key": "沒有", "emoji": "👍"}, {"key": key, "emoji": "ok"}, {"key": key, "emoji": "👍" * 20}):
            self.assertFalse((await phone.call("react", id=str(uuid.uuid4()), **bad))[1]["ok"], bad)

    async def test_deadline(self):
        phone = await self.phone()
        late = (await phone.say("幫我關燈", expires_at=int(self.now) - 1))[1]
        self.assertEqual((late["ok"], late["why"]), (False, "expired"))
        self.assertNotIn("幫我關燈", self.brain.said)
        self.assertTrue((await phone.say("幫我關燈", expires_at=int(self.now) + 60))[1]["ok"])
        await phone.poll()
        self.assertIn({"until": int(self.now) + 60}, [item["extra"] for item in phone.saved.values()])

    async def test_touch_and_facts(self):
        phone = await self.phone()
        ident = str(uuid.uuid4())
        for _ in range(2):
            self.assertEqual((await phone.call("touch", id=ident, part="leg", kind="tease", n=3, at=self.now))[1],
                             {"ok": True, "say": ""})
        await phone.call("touch", id=str(uuid.uuid4()), part="head")
        await phone.call("touch", id=str(uuid.uuid4()), part="head", kind="不認得")
        await phone.call("facts", id=str(uuid.uuid4()), items=[{"kind": "app_open", "at": self.now}, {"kind": "location"}])
        self.assertEqual(self.brain.notes, [("touch", "leg", "tease", 3), ("touch", "head", "tap", 1),
                                            ("touch", "head", "tap", 1), ("facts", ["app_open"])])
        self.assertEqual((await phone.call("touch", id="x", part="window"))[1]["why"], "bad_request")
        self.assertEqual(self.brain.said, [])  # 不會因此說話


class UpdateTests(PhoneCase):
    async def test_download_in_parts_and_a_changed_file(self):
        phone = await self.phone()
        apk = self.folder / "app.apk"
        apk.write_bytes(b"\x01\x02" * 600_000)
        self.brain.xl.files = app_files.Files(version=lambda _path: ("0.2.0", 3))
        self.brain.xl._apk = lambda: apk
        info = (await phone.call("status"))[1]["app"]
        self.assertEqual((info["version"], info["code"], info["size"]), ("0.2.0", 3, 1_200_000))
        parts = [(await phone.call("blob_get", id=info["file"], part=n))[1] for n in range(3)]
        whole = b"".join(base64.b64decode(part["data"]) for part in parts)
        self.assertEqual((parts[0]["parts"], hashlib.sha256(whole).hexdigest()), (3, info["sha256"]))
        self.assertEqual((await phone.call("blob_get", id=info["file"], part=3))[1]["why"], "not_found")
        self.assertEqual((await phone.call("blob_get", id="../../line.clixml", part=0))[1]["why"], "not_found")
        apk.write_bytes(b"new" * 9)
        self.assertEqual((await phone.call("blob_get", id=info["file"], part=0))[1]["why"], "not_found")
        apk.unlink()
        self.assertIsNone((await phone.call("status"))[1]["app"])


class StandbyTests(PhoneCase):
    async def test_while_standby_is_on_ordinary_things_still_work(self):
        phone = await self.phone()
        self.brain.standby = True
        self.assertEqual((await self.say(phone, "有件事想問"))[1][-1]["text"], "我聽到了。")
        self.assertTrue((await phone.view("remind"))["sections"])
        self.assertEqual((await phone.call("status"))[1]["her"], {"state": "idle", "mood": "", "doing": "", "face": ""})
        for word in ("系統", "日常", "狀態"):
            self.assertEqual([item["role"] for item in (await self.say(phone, word))[1]], ["me"])  # 先等著
        self.brain.standby = False
        self.assertEqual([item["room"] for item in await phone.poll()], ["system", "daily"])


class CardTests(PhoneCase):
    async def test_big_cards_are_cut_from_the_long_part_and_keep_their_buttons(self):
        lines = [{"type": "text", "text": f"第 {n} 行" + "字" * 500} for n in range(80)]
        card = app_cards.from_line({"type": "flex", "contents": {"body": {"contents": [{"type": "text", "text": "很長"}, *lines]},
                                    "footer": {"contents": [{"type": "button", "action": {
                                        "type": "message", "label": "好", "text": "好"}}]}}})
        self.assertLessEqual(app_cards._nodes(card), 40)
        self.assertLessEqual(len(json.dumps(card, ensure_ascii=False).encode()), 16_000)
        self.assertEqual([action["label"] for action in buttons(card)], ["好"])
        self.assertTrue(card["footer"])

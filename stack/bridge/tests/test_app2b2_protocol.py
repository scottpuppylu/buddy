"""協定和假伺服器。從手機的角度走（真的加解密、門口、收件匣、按鈕表），資料是 app1_fake_pages 編的。"""
import base64
import hashlib
import json
import re
import uuid

import app_buttons
import app_inbox
import line_web_panel
import xl_app
from tests.app1_fake_pages import DIARY, PAGE
from tests.app1_phone import CAN
from tests.test_app2_phone import PhoneCase, buttons, named

NEW = ("history", "search", "panel_page", "panel_state", "panel_status", "panel_act", "panel_diary", "panel_pet_chats",
       "bond", "calendar")


class Case(PhoneCase):
    async def ask(self, phone, op, /, **body):
        status, answer = await phone.call(op, **body)
        self.assertEqual(status, 200)
        return answer

    async def act(self, phone, op, value=None, ident=None, **more):
        return await self.ask(phone, "panel_act", id=ident or str(uuid.uuid4()), op=op, value=value, **more)

    async def done(self, phone):
        await self.settle()
        return await phone.poll()


class HistoryTests(Case):
    async def test_scrolling_up_reaches_the_end_and_down_again(self):
        phone = await self.phone()
        seen, before, pages = [], "", 0
        while True:
            page = await self.ask(phone, "history", before=before, limit=50)
            self.assertEqual([item["at"] for item in page["items"]], sorted(item["at"] for item in page["items"]))
            seen, before, pages = page["items"] + seen, page["next"], pages + 1
            if not page["more"]:
                break
        self.assertEqual((pages, len(seen), len({item["key"] for item in seen})), (3, 130, 130))
        self.assertEqual({item["from"] for item in seen}, {"app", "discord", "pet", ""})
        self.assertTrue(all(item["past"] and item["seq"] is None and not item["actions"] for item in seen))
        down = await self.ask(phone, "history", after=page["newer"], limit=50)
        self.assertEqual([item["key"] for item in down["items"]], [item["key"] for item in seen[30:80]])
        self.assertTrue(down["more_newer"])
        self.assertFalse((await self.ask(phone, "history"))["more_newer"])

    async def test_same_turn_can_be_matched_with_what_the_phone_has(self):
        phone = await self.phone()
        _, new = await self.say(phone, "一般的話")
        last = phone.last
        mine, hers = (await self.ask(phone, "history", limit=2))["items"]
        self.assertEqual(mine["key"], new[0]["key"])
        self.assertEqual({item["request_id"] for item in new[1:]}, {hers["request_id"]})
        self.assertEqual(hers["text"], "\n\n".join(item["text"] for item in new[1:]))
        self.assertEqual((await phone.poll(), phone.last), ([], last))   # 不動 events 的位置
        near = await self.ask(phone, "history", around=new[-1]["key"], limit=4)   # 手機裡的泡泡也能當起點
        self.assertIn(hers["key"], [item["key"] for item in near["items"]])

    async def test_search_then_jump_there(self):
        phone = await self.phone()
        found = await self.ask(phone, "search", q=" 貓 ", limit=5)
        self.assertEqual((len(found["items"]), found["more"]), (5, True))
        self.assertTrue(all("貓" in item["text"] for item in found["items"]))
        self.assertEqual([item["at"] for item in found["items"]], sorted((item["at"] for item in found["items"]), reverse=True))
        self.assertEqual({side: len(near) for side, near in found["items"][0]["context"].items()}, {"before": 1, "after": 1})
        older = await self.ask(phone, "search", q="貓", limit=50, before=found["next"])
        self.assertFalse(older["more"])
        keys = [item["key"] for item in found["items"] + older["items"]]
        self.assertEqual((len(keys), len(set(keys))), (13, 13))
        there = await self.ask(phone, "history", around=keys[-1], limit=20)
        self.assertIn(keys[-1], [item["key"] for item in there["items"]])

    async def test_nothing_found_is_not_an_error_and_an_ordinary_word_is_found(self):
        phone = await self.phone()
        none = await self.ask(phone, "search", q="恐龍")
        self.assertEqual((none["ok"], none["items"], none["more"]), (True, [], False))
        self.assertTrue((await self.ask(phone, "search", q="備份"))["items"])

    async def test_bad_questions(self):
        phone = await self.phone()
        for op, body in (("search", {"q": "  "}), ("search", {"q": "長" * 101}), ("search", {}), ("history", {"limit": 0}),
                         ("history", {"before": "h1", "after": "h2"}), ("history", {"before": 5}), ("calendar", {}),
                         ("calendar", {"month": "2026-13"}), ("calendar", {"month": "2026-12", "day": "2026-12-24"}),
                         ("panel_page", {"name": "nope"}), ("panel_act", {"op": "work"}), ("panel_diary", {"version": "x"})):
            self.assertEqual((await self.ask(phone, op, **body)).get("why"), "bad_request", (op, body))
        self.assertEqual((await self.ask(phone, "history", around="nowhere"))["why"], "not_found")
        self.assertEqual(len((await self.ask(phone, "history", limit=999))["items"]), 50)
        self.assertFalse((await self.ask(phone, "history", before="看不懂的游標"))["more_newer"])


class PanelTests(Case):
    async def test_pages_are_sent_once(self):
        phone = await self.phone()
        for name, html in (("panel", PAGE), ("diary", DIARY)):
            page = await self.ask(phone, "panel_page", name=name, have="")
            self.assertEqual(page["html"], html)
            again = await self.ask(phone, "panel_page", name=name, have=page["version"])
            self.assertEqual(again, {"ok": True, "version": page["version"]})

    async def test_everything_can_be_changed(self):
        phone = await self.phone()
        state = await self.ask(phone, "panel_state")
        self.assertNotIn("locks", state)
        self.assertEqual((await self.act(phone, "no_such_thing", "on"))["why"], "not_found")
        self.assertEqual(self.brain.pages.done, [])
        for op, value in (("dlv_chat_split", "off"), ("dlv_proactive_daily", 2), ("backup_now", None), ("memory_invalid", 3),
                          ("spend_cap_claude", "30"), ("pet_s_titles", "on"), ("work", "on"), ("work", "off")):
            self.assertTrue((await self.act(phone, op, value))["data"]["notice"], op)
        for name in ("careful", "human"):
            self.assertTrue((await self.act(phone, "preset_apply", name))["ok"], name)
        self.assertIn("preview", (await self.act(phone, "morning_now"))["data"])
        self.assertTrue((await self.ask(phone, "panel_status"))["data"]["spend"])

    async def test_same_id_is_done_once_even_after_a_restart(self):
        phone, ident = await self.phone(), str(uuid.uuid4())
        first = await self.act(phone, "backup_now", ident=ident)
        self.assertEqual(await self.act(phone, "backup_now", ident=ident), first)
        self.assertEqual(self.brain.pages.done, ["backup_now"])
        self.brain.xl._acted.clear()   # 電腦重開
        later = await self.act(phone, "backup_now", ident=ident)
        self.assertEqual((later["ok"], later["duplicate"], later["data"]["notice"]), (True, True, ""))
        self.assertTrue(later["data"]["state"]["settings"])
        self.assertEqual(self.brain.pages.done, ["backup_now"])
        for _ in range(xl_app.KEPT + 5):
            await self.act(phone, "backup_now")
        self.assertEqual(len(self.brain.xl._acted), xl_app.KEPT)

    async def test_diary_and_pet_chats(self):
        phone = await self.phone()
        data = (await self.ask(phone, "panel_diary", day="", version=None))["data"]
        self.assertEqual((len(data["days"]), data["entry"]["day"]), (3, data["days"][0]["day"]))
        two = next(day["day"] for day in data["days"] if day["versions"] == 2)
        both = (await self.ask(phone, "panel_diary", day=two))["data"]
        old = (await self.ask(phone, "panel_diary", day=two, version=both["versions"][0]["id"]))["data"]
        self.assertNotEqual(old["entry"]["text"], both["entry"]["text"])
        self.assertIsNone((await self.ask(phone, "panel_diary", day="2001-01-01"))["data"]["entry"])
        self.assertFalse(any(item["auto"] for item in (await self.ask(phone, "panel_pet_chats"))["data"]["items"]))
        self.assertTrue(any(item["auto"] for item in (await self.ask(phone, "panel_pet_chats", bubbles=True))["data"]["items"]))

    async def test_pages_only_use_what_the_app_lets_through(self):
        allowed = {"panel_state", "panel_status", "panel_act", "panel_diary", "panel_pet_chats", "open"}
        for html in (PAGE, DIARY):
            self.assertLessEqual(set(re.findall(r'call\("(\w+)"', html)), allowed)
            self.assertNotIn("http", html)


class OursTests(Case):
    async def test_pearls(self):
        phone = await self.phone()
        first = await self.ask(phone, "bond")
        rest = await self.ask(phone, "bond", before=first["next"])
        self.assertEqual((len(first["items"]), first["more"], len(rest["items"]), rest["more"]), (50, True, 10, False))
        ids = [item["id"] for item in first["items"] + rest["items"]]
        self.assertEqual(ids, sorted(set(ids), reverse=True))
        self.assertEqual(set(first["items"][0]), {"id", "at", "text"})   # 沒有分數、等級

    async def test_calendar_only_has_days_with_something(self):
        phone = await self.phone()
        yesterday = self.brain.pages.diary[-1]["day"]
        month = await self.ask(phone, "calendar", month=yesterday[:7])
        self.assertEqual(set(month), {"ok", "month", "first", "days"})
        one = next(day for day in month["days"] if day["day"] == yesterday)
        self.assertEqual(one, {"day": yesterday, "diary": True, "photos": 2, "things": 1})
        self.assertTrue(all(day["diary"] or day["photos"] or day["things"] for day in month["days"]))
        self.assertEqual((await self.ask(phone, "calendar", month="2001-01"))["days"], [])
        self.assertLess(month["first"], yesterday[:7])

    async def test_a_day_and_its_photo(self):
        phone = await self.phone()
        day = await self.ask(phone, "calendar", day=self.brain.pages.diary[-1]["day"])
        self.assertTrue(day["diary"]["text"] and day["things"])
        photo = day["photos"][0]
        blob = await self.ask(phone, "blob_get", id=photo["id"], part=0)
        data = base64.b64decode(blob["data"])
        self.assertEqual((data[:4], hashlib.sha256(data).hexdigest(), len(data)), (b"\x89PNG", photo["sha256"], photo["size"]))
        empty = await self.ask(phone, "calendar", day="2001-01-01")
        self.assertEqual((empty["diary"], empty["photos"], empty["things"]), (None, [], []))


class AgainTests(Case):
    async def test_a_new_id_is_a_new_press_and_the_same_id_is_not(self):
        phone = await self.phone()
        _, new = await self.say(phone, "卡片")
        key, more = new[-1]["key"], named(new[-1]["card"], "可以一直按")
        self.assertTrue(more["again"])
        ident = str(uuid.uuid4())
        for one in (ident, ident, str(uuid.uuid4()), str(uuid.uuid4())):
            self.assertTrue((await phone.press(more, ident=one))["ok"])
            await self.done(phone)
        self.assertEqual((self.brain.count, phone.under[key]["text"]), (3, "第 3 次。"))
        self.now += app_buttons.SHORT + 1
        self.assertEqual((await phone.press(more))["why"], "expired")
        self.assertTrue((await phone.press(more, ident=ident))["ok"])   # 早就做過的那次，過期後重送還是「收到」
        self.assertEqual(self.brain.count, 3)

    async def test_buttons_that_must_stay_once(self):
        mint = self.brain.xl.buttons.mint
        base = {"label": "x", "do": "/fake note", "again": True}
        for extra in ({"type": "command", "style": "danger"}, {"type": "say"}, {"type": "choice"}, {"type": "feedback"},
                      {"type": "command", "again": "yes"}):
            made = mint("k", [{**base, **extra}])[0]
            self.assertNotIn("again", made, extra)
            self.brain.xl.buttons.used(made["token"], "first")
            with self.assertRaises(app_buttons.Refused):
                self.brain.xl.buttons.press(made["token"], "second")
        for kind in ("command", "input"):
            self.assertTrue(mint("k", [{**base, "type": kind}])[0]["again"])
        phone = await self.phone()
        for name in ("remind", "work", "console"):
            for action in buttons(await phone.view(name)):
                self.assertFalse(action.get("again") and action.get("style") == "danger", action)

    async def test_adding_reminders_one_after_another(self):
        phone = await self.phone()
        add = named(await phone.view("remind"), "新增提醒")
        for what in ("澆花", "倒水"):
            self.assertTrue((await phone.press(add, what))["ok"])
            await self.done(phone)
        words = json.dumps(phone.cards["view:remind"], ensure_ascii=False)
        self.assertTrue("澆花" in words and "倒水" in words)


class RemindTests(Case):
    async def test_change_the_words_then_the_time(self):
        phone = await self.phone()
        card = await phone.view("remind")
        self.assertTrue((await phone.press(named(card, "改")))["ok"])
        await self.done(phone)
        edit = phone.cards["view:remind"]
        words, when = named(edit, "改內容"), named(edit, "改時間")
        self.assertEqual((edit["title"], words["value"]), ("改提醒", "倒垃圾"))
        self.assertRegex(when["value"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        await phone.press(words, "倒垃圾和回收")
        await self.done(phone)
        edit = phone.cards["view:remind"]
        self.assertEqual(edit["sections"][0]["title"], "倒垃圾和回收")
        self.assertIn("原本是「倒垃圾」", edit["sections"][0]["lines"][1])
        for bad in ("看不懂的時間", "2001-01-01 08:00"):
            await phone.press(named(phone.cards["view:remind"], "改時間"), bad)
            await self.done(phone)
            self.assertIn("沒有改", phone.cards["view:remind"]["sections"][0]["lines"][1])
        await phone.press(named(phone.cards["view:remind"], "改時間"), "2099-01-02 08:30")
        await self.done(phone)
        self.assertEqual(named(phone.cards["view:remind"], "改時間")["value"], "2099-01-02 08:30")
        self.assertEqual(self.db.execute("SELECT count(*) FROM reminders WHERE done=0").fetchone()[0], 2)
        self.assertEqual(named(phone.cards["view:remind"], "回提醒清單")["view"], "remind")

    async def test_a_reminder_that_is_gone(self):
        phone = await self.phone()
        card = await phone.view("remind")
        self.db.execute("UPDATE reminders SET done=1")
        await phone.press(named(card, "改"))
        await self.done(phone)
        self.assertIn("找不到", phone.cards["view:remind"]["sections"][0]["lines"][0])


class GuardTests(Case):
    async def test_failed_unlock_is_only_noted(self):
        phone, ident = await self.phone(), str(uuid.uuid4())
        newest = self.brain.inbox.newest()
        items = [{"kind": "guard", "what": "unlock", "why": why, "at": self.now} for why in ("cancel", "lockout", "error")]
        items += [{"kind": "guard", "what": "unlock", "why": ["x"]}, {"kind": "guard", "what": "other", "why": "cancel"},
                  {"kind": "guard"}, {"kind": "app_open", "at": self.now}]
        for _ in range(2):
            self.assertEqual(await self.ask(phone, "facts", id=ident, items=items), {"ok": True})
        self.assertEqual([note for note in self.notes if note[0] == "app_unlock"], [
            ("app_unlock", "phone_" + why, "block", "app.facts") for why in ("cancel", "lockout", "error")])
        self.assertEqual((self.brain.notes, self.brain.said), ([("facts", ["app_open"])], []))   # 她不知道，也不回話
        self.assertEqual(self.brain.inbox.newest(), newest)
        self.assertTrue((await self.act(phone, "work", "on"))["ok"])   # 不擋下一次


class OldTests(Case):
    async def test_caps_say_what_is_wired(self):
        phone = await self.phone()
        caps = (await self.ask(phone, "status"))["caps"]
        self.assertLessEqual({"history", "search", "panel", "bond", "calendar", "again", "facts_guard"}, set(caps))
        del self.brain.xl.asks["panel_act"]
        self.assertNotIn("panel", (await self.ask(phone, "status"))["caps"])   # 少一支就不報
        self.assertEqual((await self.act(phone, "rp_quote_reply", "on"))["why"], "unsupported")
        bare = xl_app.XlApp(app_inbox.Inbox(self.db), lambda: "o", None)   # 正式的電腦現在：還沒接
        self.assertFalse(set(bare.caps()) & {"history", "search", "panel", "bond", "calendar"})

    async def test_old_computer_answers_404(self):
        phone = await self.phone()
        self.gateway.new_ops = False
        for op in NEW:
            self.assertEqual((await phone.call(op))[0], 404, op)

    async def test_a_phone_that_cannot_open_app_pages_gets_no_such_button(self):
        phone = await self.phone()
        await phone.poll()   # 帶過一次 can 電腦才知道
        self.assertEqual({action["view"] for action in buttons(await phone.view("console")) if action["type"] == "open"
                          and action["view"].startswith("page:")}, {"page:panel", "page:panel/mem", "page:diary", "page:calendar"})
        phone.can = [word for word in CAN if word != "page"]   # 第 1 批的手機
        await phone.poll()
        self.assertFalse([action for action in buttons(await phone.view("console")) if str(action.get("view")).startswith("page:")])

    async def test_nothing_new_before_pairing(self):
        from tests.app1_phone import Phone
        stranger = Phone(self.http)
        for op in NEW:
            self.assertEqual((await stranger.call(op))[0], 401, op)

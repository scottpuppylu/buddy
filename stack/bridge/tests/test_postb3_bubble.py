"""泡泡上直接回答和核准。核准走原本那套（line_authz：一次性、只限他、幾分鐘內有效）；
字沒全部看到就沒有核准鈕；泡泡真的放上去了，Discord 那則就不出聲。全部用假桌寵、假大腦。"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import httpx  # noqa: E402
import line_authz  # noqa: E402
import line_pet  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_pet_worker as W  # noqa: E402
import pet_ask  # noqa: E402
import pet_bubble_patch as patch  # noqa: E402
import test_pet_worker as TW  # noqa: E402
import transport  # noqa: E402
import xl_pet  # noqa: E402
from test_integ_i1a_pet import FakeHost, bubble  # noqa: E402
from test_ownerless1_authz import PENDING_REPLY, Gate as GateBase  # noqa: E402
from test_p2_finish import LINE_OWNER  # noqa: E402

TMP = ("刪除", "D:\\下載\\a.tmp")
SHORT = "這個暫存檔好像沒在用了，要不要刪掉？"


def run(coro):
    return asyncio.run(coro)


async def settle(rt):
    """等他按了以後在背景做的事都做完。"""
    while rt.ask_jobs:
        await asyncio.gather(*rt.ask_jobs)


class Rules(unittest.TestCase):
    def test_choices_are_all_or_none(self):
        good = pet_ask.parse_choices("晚餐吃哪個\n〔選項：拉麵｜咖哩｜都不要〕")
        self.assertEqual(good, ("晚餐吃哪個", ("拉麵", "咖哩", "都不要")))
        four = pet_ask.parse_choices("選一個\n〔選項：一｜二｜三｜四〕")
        self.assertEqual(four, ("選一個\n一／二／三／四", ()))  # 太多：不放按鈕，但她寫的字要留著
        long = "這個選項的字實在是太長了長到泡泡上的按鈕根本放不下所以不行"
        self.assertEqual(pet_ask.parse_choices(f"選\n〔選項：好｜{long}〕"), (f"選\n好／{long}", ()))

    def test_ordinary_talk_is_left_alone(self):
        for text in ("我妹妹今年高中畢業旅行去哪好", "提醒我八點餵貓", "你以前小時候的日記呢",
                     "選項很多耶，你想吃哪個", "〔選項〕是什麼意思", ""):
            self.assertEqual(pet_ask.parse_choices(text), (text, ()))

    def test_approval_needs_the_whole_thing_on_the_bubble(self):
        text, whole = pet_ask.approval_text(SHORT, [TMP])
        self.assertTrue(whole)
        self.assertIn(SHORT, text)
        self.assertIn("刪除：D:\\下載\\a.tmp", text)
        text, whole = pet_ask.approval_text("說明" * 170, [TMP])  # 她說很長：泡泡上只放要做的那幾件
        self.assertEqual((text, whole), ("刪除：D:\\下載\\a.tmp", True))
        for items in ([("刪除", "D:\\" + "長" * 197)], [("刪除", "x" * 100)] * 4, [("刪", str(n)) for n in range(line_authz.MAX_ITEMS)]):
            text, whole = pet_ask.approval_text("", items)
            self.assertFalse(whole)  # 可能被截過、或太長：不給核准鈕
            self.assertTrue(text)
        self.assertTrue(pet_ask.approval_text("", [("刪", str(n)) for n in range(8)])[1])  # 沒碰到上限、全都看得到：可以按


class PetClient(TW.FakeClient):
    """套過補丁的 dsh-pet：放得上帶按鈕的泡泡。patched=False＝還沒套。"""
    patched = True

    def broadcast(self, text, ms, ask=None):
        self.calls.append(("broadcast", text, ms) + ((ask,) if ask else ()))
        return {"ok": True, "ask": True} if ask and self.patched else {"ok": True}

    def asks(self):
        return [c for c in self.calls if c[0] == "broadcast" and len(c) == 4]

    def texts(self):
        return [c[1] for c in self.calls if c[0] == "broadcast"]


class Pet(unittest.TestCase):
    def setUp(self):
        line_authz.reset()
        self.addCleanup(line_authz.reset)
        self.rt, self.model, self.desk, self.clock = TW.runtime()
        self.rt.client = self.client = PetClient()
        self.heard, self.opened, self.answer_text = [], [], "弄好了，備份放好了"

        async def answer(sender, text, cfg, line, **extra):
            self.heard.append((text, extra.get("approved")))
            return self.answer_text

        self.rt.answer = answer
        self.rt.link_opener = lambda url: self.opened.append(url) or True
        self.rt.ask_after = lambda text: 0.05  # 不真的等他讀完
        run(self.rt.tick())
        line_authz.set_option(self.rt.db, "owner", "authz_gate", "on")

    def token(self, items=(TMP,)):
        action = line_authz.offer_items(self.rt.db, "owner", items)
        return line_authz.action_token(action)

    def up(self, said=SHORT, items=(TMP,), **kw):
        token = self.token(items)
        shown = run(self.rt.ask_approval("owner", said, list(items), token, **kw))
        return token, shown

    def press(self, what, code=None):
        async def go():
            code_ = code or self.client.asks()[-1][3]["id"]
            await self.rt.on_tool(f"{line_pet.ANSWER}#{code_}#{what}")
            await settle(self.rt)
        run(go())

    # ---- 放上去 ----
    def test_short_ask_goes_up_with_buttons_and_no_real_token(self):
        token, shown = self.up()
        self.assertTrue(shown)
        _, text, ms, ask = self.client.asks()[-1]
        self.assertIn(SHORT, text)
        self.assertEqual((ask["kind"], ask["approvable"], ask["choices"]), ("approval", True, []))
        self.assertNotIn(token, json.dumps(ask))  # 桌寵那邊只拿到泡泡自己的號碼
        self.assertEqual(ms, int(line_authz.setting(self.rt.db, "owner", "authz_minutes")) * 60000)

    def test_not_put_up_when_he_cannot_see_it(self):
        def away(rt): rt.tracker.state = "away"
        def standby(rt): rt.standby = lambda sender: True
        def off(rt): P.set_option(rt.db, "owner", "pet_on", "off")
        def gone(rt): rt.connected = False
        def dnd(rt): rt.tracker.set_manual("dnd", rt.clock(), 1)
        for spoil in (away, standby, off, gone, dnd):
            with self.subTest(spoil.__name__):
                self.setUp()
                spoil(self.rt)
                self.assertFalse(self.up()[1])
                self.assertEqual(self.client.asks(), [])
                self.assertIn("owner", line_authz.PENDING)  # Discord 那顆照樣能按

    def test_pet_without_the_patch_takes_it_down_and_says_no(self):
        self.client.patched = False
        self.assertFalse(self.up()[1])
        self.assertEqual(self.client.calls[-1][0], "clear")
        self.assertEqual(self.rt.bubble_up["src"], "")

    # ---- 核准／拒絕 ----
    def test_allow_uses_the_one_time_code_and_hands_her_only_that_list(self):
        token, _ = self.up()
        self.press("allow")
        self.assertEqual(self.heard, [(line_authz.approved_task([TMP]), [TMP])])
        self.assertIsNone(line_authz.take_approval("owner", line_authz.APPROVE_PREFIX + token))  # Discord 那顆作廢
        self.assertIn("弄好了，備份放好了", self.client.texts()[-1])
        self.press("allow", code="0000")  # 再來一次、或別的號碼：什麼都不做，跟他說一聲
        self.assertEqual(len(self.heard), 1)
        self.assertEqual(self.client.texts()[-1], line_authz.APPROVAL_GONE)

    def test_wrong_number_never_covers_the_ask_that_is_up(self):
        self.up()
        for what in ("allow", "reject"):
            self.press(what, code="ffffffff")
        self.assertEqual(self.heard, [])
        self.assertIn("owner", line_authz.PENDING)
        self.assertEqual(self.client.calls[-1], self.client.asks()[-1])  # 正在等他按的那個還在畫面上

    def test_buttons_left_from_before_a_restart_say_they_are_gone(self):
        for what in ("allow", "reject", "choose:0", "open"):
            with self.subTest(what):
                self.setUp()
                self.press(what, code="0123abcd")
                self.assertEqual(self.client.texts()[-1:], [W.ASK_GONE if what in ("choose:0", "open")
                                                            else line_authz.APPROVAL_GONE])
                self.assertEqual(self.heard, [])

    def test_closing_an_old_bubble_or_standby_mode_stays_quiet(self):
        self.press("close", code="0123abcd")
        self.assertEqual(self.client.texts(), [])
        self.rt.standby = lambda sender: True
        self.press("allow", code="0123abcd")
        self.assertEqual(self.client.texts(), [])

    def test_used_or_expired_says_so_and_touches_nothing(self):
        token, _ = self.up()
        line_authz.take_approval("owner", line_authz.APPROVE_PREFIX + token)  # 他先在 Discord 按了
        self.press("allow")
        self.assertEqual(self.heard, [])
        self.assertEqual(self.client.texts()[-1], line_authz.APPROVAL_GONE)

    def test_reject_voids_it_and_she_hears_about_it(self):
        self.up()
        self.press("reject")
        self.assertNotIn("owner", line_authz.PENDING)
        (heard,) = self.heard
        self.assertIsNone(heard[1])  # 沒有授權
        self.assertIn("先不要", heard[0])

    def test_reject_does_not_void_a_newer_list(self):
        self.up()
        newer = self.token([("搬移", "D:\\b")])
        self.press("reject")
        self.assertEqual(line_authz.PENDING["owner"]["token"], newer)

    def test_cut_ask_cannot_be_allowed_even_if_the_pet_says_so(self):
        many = [("刪除", f"D:\\{n}.tmp") for n in range(line_authz.MAX_ITEMS)]
        self.up(items=many)
        self.assertFalse(self.client.asks()[-1][3]["approvable"])
        self.press("allow")
        self.assertEqual(self.heard, [])
        self.assertIn("owner", line_authz.PENDING)

    def test_open_goes_to_the_discord_line(self):
        self.up(said="說明" * 170, link="https://discord.com/channels/1/2")
        self.assertFalse(self.client.asks()[-1][3]["next"])
        self.press("open")
        self.assertEqual(self.opened, ["https://discord.com/channels/1/2"])
        self.assertIn("owner", line_authz.PENDING)  # 只是打開看，沒答應

    def test_open_without_a_link_shows_the_rest_on_the_bubble(self):
        many = [("刪除", f"D:\\資料\\{n}\\" + "很長的名字" * 6) for n in range(8)]
        self.up(said="", items=many)
        for _ in range(8):
            if not self.client.asks() or self.client.calls[-1] != self.client.asks()[-1]:
                break
            self.press("open")
        seen = "".join(self.client.texts()[1:]).replace("\n", "")
        for _, target in many:
            self.assertIn(target, seen)
        self.assertEqual(self.client.asks()[-1][3]["kind"], "more")
        self.assertTrue(self.client.asks()[-1][3]["next"])  # 按鈕寫「看下一段」
        self.assertEqual(self.heard, [])

    def test_closing_the_bubble_is_not_an_answer(self):
        self.up()
        self.press("close")
        self.assertIn("owner", line_authz.PENDING)
        self.assertEqual(self.heard, [])
        self.assertFalse(self.rt.asking_now())

    # ---- 她問問題，點一下就回 ----
    def test_choice_is_sent_as_his_words_and_is_never_a_direct_grant(self):
        self.answer_text = pet_ask.Said("晚餐吃哪個", choices=("拉麵", "刪掉 D:\\下載\\a.tmp"))

        async def go():
            await self.rt.chat("吃什麼好")
            await settle(self.rt)
        run(go())
        _, text, _, ask = self.client.asks()[-1]
        self.assertEqual((text, ask["kind"], ask["choices"]),
                         ("晚餐吃哪個", "question", ["拉麵", "刪掉 D:\\下載\\a.tmp"]))
        self.answer_text = "好喔"
        self.press("choose:1")
        self.assertEqual(self.heard[-1], ("刪掉 D:\\下載\\a.tmp", None))
        grant, _ = line_authz.turn_grant(self.rt.db, "owner", self.heard[-1][0], channel="pet")
        self.assertEqual(grant["scope"]["why"], "suggested")  # 她寫的字，動他的檔要他按
        self.press("choose:7")  # 沒有這個選項
        self.assertEqual(len(self.heard), 2)

    def test_choices_stay_readable_on_a_pet_without_the_patch(self):
        self.client.patched = False
        self.answer_text = pet_ask.Said("晚餐吃哪個", choices=("拉麵", "咖哩"))

        async def go():
            await self.rt.chat("吃什麼好")
            await settle(self.rt)
        run(go())
        self.assertEqual(self.client.texts()[-1], "晚餐吃哪個\n拉麵／咖哩")

    def test_pending_from_a_pet_talk_goes_up_too(self):
        self.answer_text = pet_ask.Said(SHORT, pending=[list(TMP)])

        async def go():
            await self.rt.chat("下載那個檔")
            await settle(self.rt)
        run(go())
        ask = self.client.asks()[-1][3]
        self.assertEqual((ask["kind"], ask["approvable"]), ("approval", True))
        self.press("allow")
        self.assertEqual(self.heard[-1], (line_authz.approved_task([TMP]), [TMP]))

    def talk(self, reply, text="下載那個檔"):
        self.answer_text = reply

        async def go():
            await self.rt.chat(text)
            await settle(self.rt)
        run(go())

    def test_without_buttons_her_reply_and_the_list_come_back(self):
        self.client.patched = False
        self.talk(pet_ask.Said(SHORT, pending=[list(TMP)]))
        last = self.client.calls[-1]
        self.assertEqual((last[0], len(last)), ("broadcast", 3))  # 最後留在畫面上的是普通泡泡，不是被清掉
        for part in (SHORT, "刪除：D:\\下載\\a.tmp", "Discord"):
            self.assertIn(part, last[1])
        self.assertIn("owner", line_authz.PENDING)  # 只是說給他看，沒有動清單

    def test_a_long_reply_still_leaves_room_for_the_list_and_where(self):
        self.client.patched = False
        self.talk(pet_ask.Said("說明" * 200, pending=[list(TMP)]))
        text = self.client.texts()[-1]
        self.assertLessEqual(len(text), 400)
        self.assertTrue(text.startswith("說明說明"))
        self.assertIn("刪除：D:\\下載\\a.tmp", text)
        self.assertIn("Discord", text)

    def test_nothing_is_replayed_once_he_turned_standby_on_or_the_gate_is_off(self):
        def standby(rt): rt.ask_after = lambda text: setattr(rt, "standby", lambda sender: True) or 0.05
        def gate_off(rt): line_authz.set_option(rt.db, "owner", "authz_gate", "off")
        for spoil in (standby, gate_off):
            with self.subTest(spoil.__name__):
                self.setUp()
                self.client.patched = False
                spoil(self.rt)
                self.talk(pet_ask.Said(SHORT, pending=[list(TMP)]))
                self.assertEqual(self.client.texts()[-1], SHORT)

    def together(self, *jobs):
        """第一個泡泡的回應比較慢回來；照順序開始，一起等完。"""
        plain, first = self.client.broadcast, [True]

        def slow(*args):
            result = plain(*args)
            if first:
                first.clear()
                time.sleep(0.15)
            return result
        self.client.broadcast = slow

        async def go():
            tasks = []
            for job in jobs:
                tasks.append(asyncio.create_task(job()))
                await asyncio.sleep(0.03)
            return await asyncio.gather(*tasks)
        return run(go())

    def test_an_ask_put_up_right_after_a_plain_bubble_is_still_waiting(self):
        token = self.token()
        self.together(lambda: self.rt.say("嗨", 60000, "reply"),
                      lambda: self.rt.ask_approval("owner", SHORT, [TMP], token))
        self.assertEqual(self.client.calls[-1][-1], self.client.asks()[-1][3])
        self.assertTrue(self.rt.asking_now())
        self.press("allow")
        self.assertEqual(self.heard, [(line_authz.approved_task([TMP]), [TMP])])

    def test_a_plain_bubble_right_after_an_ask_means_nothing_is_waiting(self):
        token = self.token()
        self.together(lambda: self.rt.ask_approval("owner", SHORT, [TMP], token),
                      lambda: self.rt.say("嗨", 60000, "reply"))
        self.assertEqual(self.client.texts()[-1], "嗨")
        self.assertFalse(self.rt.asking_now())
        self.assertEqual(self.rt.bubble_up["src"], "reply")

    def test_taking_an_unpatched_ask_down_does_not_wipe_the_next_bubble(self):
        self.client.patched = False
        token = self.token()
        self.together(lambda: self.rt.ask_approval("owner", SHORT, [TMP], token),
                      lambda: self.rt.say("嗨", 60000, "reply"))
        self.assertEqual(self.client.calls[-1][1], "嗨")
        self.assertEqual(self.rt.bubble_up["src"], "reply")

    def talk_twice(self, first, second):
        """第二句的回覆在第一句換成按鈕之前就到了。"""
        async def go():
            for text in (first, second):
                self.answer_text = text
                await self.rt.chat("嗯")
            await settle(self.rt)
        run(go())

    def test_an_older_ask_does_not_cover_a_newer_reply_or_ask(self):
        self.talk_twice(pet_ask.Said(SHORT, pending=[list(TMP)]), "今天滿熱的")
        self.assertEqual((self.client.texts()[-1], self.client.asks()), ("今天滿熱的", []))
        self.assertIn("owner", line_authz.PENDING)
        newer = ("搬移", "D:\\b")
        waits = [0.15, 0.05]
        self.rt.ask_after = lambda text: waits.pop(0)
        self.talk_twice(pet_ask.Said(SHORT, pending=[list(TMP)]), pet_ask.Said("要搬過去嗎", pending=[list(newer)]))
        (up,) = self.client.asks()
        self.assertIn("搬移：D:\\b", up[1])

    def test_an_older_question_does_not_cover_a_newer_reply(self):
        self.talk_twice(pet_ask.Said("晚餐吃哪個", choices=("拉麵", "咖哩")), "今天滿熱的")
        self.assertEqual((self.client.texts()[-1], self.client.asks()), ("今天滿熱的", []))

    def test_an_ask_answered_on_discord_meanwhile_does_not_go_up(self):
        def answered_there(text):
            line_authz.PENDING.clear()
            return 0.05
        self.rt.ask_after = answered_there
        self.talk(pet_ask.Said(SHORT, pending=[list(TMP)]))
        self.assertEqual((self.client.texts()[-1], self.client.asks()), (SHORT, []))

    def test_her_own_bubbles_wait_until_the_ask_is_gone(self):
        self.up()
        self.assertEqual(run(self.rt.show_bubble("owner", "剛看到一隻貓")), "held")
        run(self.rt.hold_tick(self.rt.cfg(), "owner", self.clock()))
        self.assertNotIn("剛看到一隻貓", self.client.texts())
        self.press("close")
        run(self.rt.hold_tick(self.rt.cfg(), "owner", self.clock()))
        self.assertIn("剛看到一隻貓", self.client.texts())


class PetTurn(unittest.TestCase):
    """桌寵對話：每輪帶授權碼、把她列的〔待確認動作〕和〔選項〕帶回來。"""

    def setUp(self):
        import app  # noqa: PLC0415
        self.app, self.db = app, TW.database()
        xl_pet.reset()
        line_authz.reset()
        self.addCleanup(xl_pet.reset)
        self.addCleanup(line_authz.reset)
        line_authz.set_option(self.db, "owner", "authz_gate", "on")

    def say(self, text, item, **kw):
        host = FakeHost([[item]], rid="r1")
        return host, run(self.app.pet_reply(self.db, host, "owner", text, **kw))

    def test_pending_and_grant(self):
        item = {**bubble("r1", 0, 1, SHORT), "pending": [list(TMP)]}
        host, said = self.say("幫我把那個檔案刪掉", item)
        self.assertEqual((str(said), said.pending), (SHORT, [list(TMP)]))
        self.assertRegex(host.events[0]["authz"]["block"], r"\A【本輪授權 #[0-9a-f]{8}】\Z")
        host, _ = self.say(line_authz.approved_task([TMP]), bubble("r1", 0, 1, "好"), approved=[TMP])
        block = host.events[0]["authz"]["block"]
        self.assertIn("他在 桌寵 按了", block)
        self.assertIn("- 刪除｜D:\\下載\\a.tmp", block)

    def test_gate_off_sends_no_code(self):
        line_authz.set_option(self.db, "owner", "authz_gate", "off")
        host, said = self.say("今天下雨", bubble("r1", 0, 1, "帶傘"))
        self.assertNotIn("authz", host.events[0])
        self.assertEqual((said, said.pending, said.choices), ("帶傘", [], ()))

    def test_choices_survive_a_long_reply(self):
        _, said = self.say("吃什麼", bubble("r1", 0, 1, "嗯" * 295 + "\n〔選項：拉麵｜咖哩〕"))
        self.assertEqual(said.choices, ("拉麵", "咖哩"))
        self.assertNotIn("選項", said)


class Discord(GateBase):
    """Discord 那則：桌寵泡泡放上去了就不出聲；沒放上去、壞掉都照舊。"""

    def deliver(self, shown):
        self.asked = []

        async def pet_ask(sender, text, items, token, link):
            self.asked.append((sender, text, items, token, link))
            if isinstance(shown, Exception):
                raise shown
            return shown
        self.xl.pet_ask = pet_ask
        self.reply = PENDING_REPLY
        self.say("幫我把那個檔案刪掉")
        return self.send.calls[-1]

    def test_quiet_only_when_the_bubble_is_really_up(self):
        call = self.deliver(True)
        self.assertTrue(call["humane"].silent)
        self.assertIsNotNone(self.approve_button())  # Discord 那顆照樣在
        ((sender, text, items, token, _link),) = self.asked
        self.assertEqual((sender, items), (LINE_OWNER, [TMP]))
        self.assertEqual(token, line_authz.PENDING[LINE_OWNER]["token"])
        self.assertIn("還沒動喔", text)

    def test_loud_when_not_up_or_broken(self):
        for shown in (False, RuntimeError("x")):
            with self.subTest(str(shown)):
                call = self.deliver(shown)
                self.assertFalse(getattr(call["humane"], "silent", False))
                self.assertIsNotNone(self.approve_button())
                self.doCleanups()
                self.tearDown()
                self.setUp()

    def test_plain_chat_never_asks_the_pet(self):
        asked = []

        async def pet_ask(*args):
            asked.append(args)
            return True
        self.xl.pet_ask = pet_ask
        for n, text in enumerate(("我妹妹今年高中畢業旅行去哪好", "你以前小時候的日記呢", "提醒我八點餵貓")):
            self.say(text, event_id=f"m70{n}")
        self.assertEqual(asked, [])
        self.assertFalse(any(getattr(c["humane"], "silent", False) for c in self.send.calls))

    def test_choices_become_buttons_he_can_tap(self):
        self.reply = "晚餐吃哪個\n〔選項：拉麵｜咖哩〕"
        self.say("吃什麼好")
        call = self.send.calls[-1]
        self.assertEqual(call["text"], "晚餐吃哪個")
        self.assertEqual([a["label"] for a in call["actions"] if a.get("type") == "message"], ["拉麵", "咖哩"])


class Silent(unittest.TestCase):
    def send(self, humane, edit=None):
        sent = []

        def reply(request):
            sent.append((request.method, json.loads(request.content or b"{}")))
            return httpx.Response(200, json={"id": "900000000000000001"})

        class Channel:
            enabled, token = True, "x"

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
                tp = transport.DiscordTransport(Channel())
                await tp.send(http, {"reply": "123456789012345678"}, "要不要刪", "", humane=humane, edit=edit)
        transport.forget_sent()
        self.addCleanup(transport.forget_sent)
        run(go())
        return [body for method, body in sent if "content" in body]

    def test_flag_is_on_the_message(self):
        self.assertEqual(self.send(transport.Humane(silent=True))[0].get("flags"), 4096)
        self.assertNotIn("flags", self.send(transport.Humane())[0])
        self.assertNotIn("flags", self.send(None)[0])


class Client(unittest.TestCase):
    def test_wire(self):
        calls = []
        pet = line_pet.Pet()
        with mock.patch.object(pet, "call", lambda *a, **k: calls.append(a) or {"ok": True}):
            pet.broadcast("嗨", 1000)
            pet.broadcast("要不要刪", 1000, {"id": "ab"})
        self.assertNotIn("ask", calls[0][2])
        self.assertEqual(calls[1][2]["ask"], {"id": "ab"})
        events = {"ok": True, "events": {line_pet.ANSWER: "main#ab#choose:1", "睡覺": "main"}}
        with mock.patch.object(pet, "call", lambda *a, **k: events):
            self.assertEqual(pet.menu_events(owner=line_pet.TOOLS_OWNER), [f"{line_pet.ANSWER}#ab#choose:1", "睡覺"])
        self.assertIn(line_pet.ANSWER, W.TOOLS)


# 假的泡泡：只夠跑 pet_bubble_patch.METHODS（畫按鈕、按按鈕），看它送出了什麼
DRIVE = """
let now = 0;
const performance = { now: () => now }, sent = [], BASE = '/x', WORK_AREAS = [];
const S = { resolveRect: () => null, postAction: async (url, body) => { sent.push(body.pet); } };
const window = { innerWidth: 100, innerHeight: 100 };
const node = () => ({ style: {}, kids: [], on: {}, appendChild(k) { this.kids.push(k); },
                      addEventListener(name, f) { this.on[name] = f; } });
const document = { createElement: node };
const pet = Object.assign({ pet: { id: 'main' }, pos: { x: 0, y: 0 }, winOffset: { x: 0, y: 0 }, row: null, xlAsk: null,
  renderBubble() { this.row = null; if (this.xlAsk) this.xlAskRow(); } }, METHODS);
pet.bubble = { getBoundingClientRect: () => ({ left: 1, top: 1, right: 9, bottom: 9 }), appendChild(k) { pet.row = k; },
               querySelector: (what) => what === '.xl-ask' ? null : { style: {} } };
const labels = () => pet.row ? pet.row.kids.map((b) => b.textContent) : [];
const press = (label) => pet.row.kids.find((b) => b.textContent === label)
  .on.click({ stopPropagation() {}, preventDefault() {} });
const show = (id) => { pet.xlAsk = { id, kind: 'approval', approvable: true, choices: [] }; pet.renderBubble(); };
"""


class Patch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pet = Path(folder.name)
        for name, edits in patch.FILES.items():
            path = self.pet / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("// 假檔\n" + "// ---\n".join(anchor for anchor, _, _ in edits)).encode())

    def go(self, *args):
        with mock.patch("builtins.print") as said, mock.patch.object(patch, "syntax_ok", lambda *a: True):
            code = patch.main(["--pet", str(self.pet), *args])
        return code, " ".join(str(c.args[0]) for c in said.call_args_list)

    def raw(self):
        return {name: (self.pet / name).read_bytes() for name in patch.FILES}

    def test_twice_then_restore(self):
        before = self.raw()
        self.assertEqual(self.go("--check")[0], 0)
        self.assertEqual(self.raw(), before)
        self.assertEqual(self.go()[0], 0)
        once = self.raw()
        self.assertTrue(all(once[name] != before[name] for name in before))
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.raw(), once)
        self.assertEqual(self.go("--restore")[0], 0)
        self.assertEqual(self.raw(), before)
        self.assertEqual(list(self.pet.rglob("*.before-bubble")), [])

    def test_one_unknown_file_means_none_are_written(self):
        name = list(patch.FILES)[-1]
        (self.pet / name).write_text("別的版本\n", encoding="utf-8")
        before = self.raw()
        self.assertEqual(self.go()[0], 1)
        self.assertEqual(self.raw(), before)

    def fail_at(self, n):
        """第 n 次換上新檔時失敗（檔案被佔住），其他次照常。"""
        real, count = os.replace, []

        def replace(source, target):
            count.append(target)
            if len(count) == n:
                raise PermissionError("檔案正在使用")
            return real(source, target)
        return mock.patch.object(patch.pet_touch_patch.os, "replace", replace)

    def test_failing_half_way_puts_everything_back(self):
        before = self.raw()
        for n in range(1, 7):  # 三個檔，各一次備份、一次寫入
            with self.subTest(n=n), self.fail_at(n):
                code, said = self.go()
                self.assertEqual(code, 1)
                self.assertIn("都還原", said)
                self.assertEqual(self.raw(), before)
                self.assertEqual([p.name for p in self.pet.rglob("*") if p.is_file() and
                                  p.suffix in (".tmp", patch.SUFFIX)], [])
        self.assertEqual(self.go()[0], 0)
        once = self.raw()
        for n in range(1, 4):
            with self.subTest(restore=n), self.fail_at(n):
                self.assertEqual(self.go("--restore")[0], 1)
                self.assertEqual(self.raw(), once)
        self.assertEqual(self.go("--restore")[0], 0)
        self.assertEqual(self.raw(), before)

    def test_what_cannot_be_put_back_is_named(self):
        real, count = os.replace, []

        def replace(source, target):
            count.append(target)
            if len(count) >= 4:  # 第二個檔開始一直失敗，第一個檔也還原不回去
                raise PermissionError("檔案正在使用")
            return real(source, target)
        with mock.patch.object(patch.pet_touch_patch.os, "replace", replace):
            code, said = self.go()
        self.assertEqual(code, 1)
        self.assertIn("app.js", said)
        self.assertNotIn("都還原", said)
        self.assertEqual(self.go("--restore")[0], 0)  # 手動再跑一次還原就乾淨

    @unittest.skipUnless(shutil.which("node"), "沒有 node")
    def test_the_button_says_what_it_does(self):
        script = patch.BUTTONS_JS + "\nconsole.log(JSON.stringify([" + ",".join(
            f"xlButtons({json.dumps({'kind': 'more', 'choices': [], 'next': more})}, {str(whole).lower()})[0][0]"
            for more, whole in ((True, True), (False, True), (True, False))) + "]));"
        done = subprocess.run([shutil.which("node"), "-"], input=script, capture_output=True, encoding="utf-8",
                              timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(json.loads(done.stdout), ["看下一段", "打開看完整", "打開看完整"])

    @unittest.skipUnless(shutil.which("node"), "沒有 node")
    def test_allow_is_not_taken_right_after_the_ask_appears(self):
        script = patch.BUTTONS_JS + DRIVE.replace("METHODS", "{\n" + patch.METHODS + "}") + """
const out = [];
const step = (at, what) => { now = at; if (what) press(what); out.push([sent.length, labels().length]); };
show('a');
step(300, '照這樣做');          // 太快：不送，按鈕還在
pet.renderBubble();              // 同一個泡泡重畫，不重新算
step(799, '照這樣做');
step(800, '照這樣做');          // 夠久了：送出去，按鈕收掉
now = 1000; show('b');           // 換了一個新的：重新算
step(1700, '照這樣做');
step(1700, '先不要');            // 拒絕不用等
now = 2000; show('c'); step(5000, '照這樣做');
console.log(JSON.stringify([out, sent]));
"""
        done = subprocess.run([shutil.which("node"), "-"], input=script, capture_output=True, encoding="utf-8",
                              timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(done.stderr, "")
        self.assertEqual(json.loads(done.stdout), [
            [[0, 2], [0, 2], [1, 0], [1, 2], [2, 0], [3, 0]], ["main#a#allow", "main#b#reject", "main#c#allow"]])

    @unittest.skipUnless(shutil.which("node"), "沒有 node")
    def test_which_buttons(self):
        script = patch.BUTTONS_JS + "\nconst out = " + json.dumps([]) + ";\n" + "".join(
            f"out.push(xlButtons({json.dumps(ask)}, {str(whole).lower()}).map((b) => b[1]));\n"
            for ask, whole in (({"kind": "approval", "approvable": True, "choices": []}, True),
                               ({"kind": "approval", "approvable": True, "choices": []}, False),
                               ({"kind": "approval", "approvable": False, "choices": []}, True),
                               ({"kind": "question", "choices": ["拉麵", "咖哩", "都可以"]}, True),
                               ({"kind": "question", "choices": ["拉麵"]}, False),
                               ({"kind": "more", "choices": []}, True))) + "console.log(JSON.stringify(out));"
        done = subprocess.run([shutil.which("node"), "-"], input=script, capture_output=True, encoding="utf-8",
                              timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(json.loads(done.stdout),
                         [["reject", "allow"], ["open"], ["open"], ["choose:0", "choose:1", "choose:2"], ["open"],
                          ["open"]])


if __name__ == "__main__":
    unittest.main()

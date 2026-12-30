"""
只用假訊息、假大腦、假的 send、系統暫存區的 DB；不連 Discord、不打模型。"""
from __future__ import annotations

import asyncio
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_human  # noqa: E402
import discord_routes  # noqa: E402
import guard_events  # noqa: E402
import line_pet_presence  # noqa: E402
import line_pet_worker  # noqa: E402
import transport  # noqa: E402
import xl_channel  # noqa: E402
import xl_scene  # noqa: E402
import xl_turn  # noqa: E402
from test_g3_b1_xl_channel import (CHAT, DM, LINE_OWNER, HIS_ID, STRANGER, TOKEN, Base,  # noqa: E402
                                   Wire, fake_message, line_chan)

BOT = "900000000000000001"


def said(content, author=BOT, channel=CHAT, message_id="4001", name="", **kw):
    """被引用的那一則。"""
    m = fake_message(content, author=author, channel=channel, message_id=message_id, **kw)
    m.author.display_name = name
    return m


def reply_to(content, target=None, *, channel=CHAT, message_id="5001", target_channel=None, fetch=None, target_id="4001"):
    m = fake_message(content, author=HIS_ID, channel=channel, message_id=message_id)
    m.reference = types.SimpleNamespace(message_id=int(target_id), channel_id=int(target_channel or channel),
                                        resolved=target, cached_message=None)
    if fetch is not None:
        m.channel.fetch_message = fetch
    return m


class GatewayBase(Base):
    """真的 Gateway＋真的 HumanChannel＋假大腦：看交給大腦的 prompt。"""

    def setUp(self):
        super().setUp()
        transport.link(self.db, LINE_OWNER, "discord", HIS_ID)
        self.events = []
        patch = mock.patch.object(guard_events, "note", side_effect=lambda rule, kind, *a, **kw: self.events.append(
            (rule, kind, kw.get("action"))))
        patch.start()
        self.addCleanup(patch.stop)
        self.reacted = []

        async def xl_send(http, channel, job, text, **kw):
            return await self.send(job, text, **kw)
        channels = {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")}
        self.gateway = gw.Gateway(self.db, channels, app.enqueue, None, hooks={
            "xl_send": xl_send, "xl_host": xl_channel.LocalHost(self.host), "fast": app.is_fast, "hold": self.hold})
        self.gateway.bot_id = int(BOT)
        self.gateway.typing = lambda *a, **k: None
        self.xl = self.gateway.xl

        async def react(address, message_id, emoji):
            self.reacted.append((address, message_id, emoji))
            return True
        self.xl.react = react

    def think(self):
        while self.host.process_one():
            pass

    def take(self, *messages):
        """收下這些訊息，讓假大腦想完、送完。"""
        async def go():
            async with Wire().client() as http:
                self.gateway.http = http
                for m in messages:
                    await self.gateway.on_message(m)
                while self.gateway.background:
                    await asyncio.gather(*list(self.gateway.background))
                self.think()
                while await self.xl.pump_once(0):
                    pass
                self.gateway.http = None
        asyncio.run(go())


class Seen(GatewayBase):
    def setUp(self):
        super().setUp()
        self.seen = []
        answer = self.brain.run

        def run(turn):
            self.seen.append(dict(turn))
            return answer(turn)
        self.brain.run = run


class Quote(Seen):
    def prompt(self, *messages):
        self.take(*messages)
        self.assertTrue(self.seen)
        return self.seen[-1]["prompt"]

    def test_quoting_her_line_shows_the_line_and_who_said_it(self):
        p = self.prompt(reply_to("這個是什麼意思", said("週末想去看海")))
        self.assertIn("指著你說過的這句：「週末想去看海」", p)
        self.assertLess(p.index("週末想去看海"), p.index("這個是什麼意思"))  # 事實在他的話前面

    def test_quoting_his_own_line(self):
        self.assertIn("指著他自己說過的這句：「我明天要簡報」", self.prompt(reply_to("記得喔", said("我明天要簡報", HIS_ID))))

    def test_quoting_someone_else_names_them(self):
        self.assertIn("指著別人（阿明）說過的這句：「晚點到」",
                      self.prompt(reply_to("他說的", said("晚點到", STRANGER, name="阿明"))))

    def test_long_quote_is_cut_and_says_so(self):
        p = self.prompt(reply_to("第一點呢", said("長" * 900)))
        self.assertIn("長" * discord_human.QUOTE_CAP + "…（後面還有，太長截掉了）", p)
        self.assertNotIn("長" * (discord_human.QUOTE_CAP + 1), p)

    def test_plain_message_has_no_quote_line(self):
        self.assertNotIn("回覆」", self.prompt(fake_message("早安", author=HIS_ID, channel=CHAT)))

    def test_deleted_or_unreachable_says_it_cannot_be_read(self):
        async def boom(_id):
            raise RuntimeError("404 Not Found")
        for i, m in enumerate((reply_to("那句", types.SimpleNamespace(id=1), message_id="5001"),
                               reply_to("那句", None, fetch=boom, message_id="5002"))):
            self.assertIn("那句抓不到", self.prompt(m), i)

    def test_slow_fetch_times_out(self):
        async def slow(_id):
            await asyncio.sleep(30)
        with mock.patch.object(discord_human, "FETCH_TIMEOUT", 0.05):
            m = reply_to("那句", None, fetch=slow)
            started = time.monotonic()
            got = asyncio.run(discord_human.read_quote(m, timeout=0.05))
        self.assertEqual(got["state"], "gone")
        self.assertLess(time.monotonic() - started, 2)

    def test_fetches_when_not_in_hand(self):
        async def fetch(mid):
            self.assertEqual(mid, 4001)
            return said("抓回來的那句")
        self.assertIn("「抓回來的那句」", self.prompt(reply_to("這個", None, fetch=fetch)))

    def test_only_attachment_is_named(self):
        target = said("")
        target.attachments = [types.SimpleNamespace(filename="貓.png")]
        self.assertIn("只有附件：貓.png", self.prompt(reply_to("這張", target)))

    def test_quote_is_told_once(self):
        self.prompt(reply_to("這個", said("週末想去看海")))
        self.assertNotIn("週末想去看海", self.prompt(fake_message("嗯嗯", author=HIS_ID, channel=CHAT, message_id="5002")))

    def test_burst_says_which_line_had_the_quote(self):
        """他連發三句、第一句是回覆：併成一輪時仍知道哪句引用了什麼。"""
        now = time.time()
        rows = [("m5001", "這個是真的嗎", "merged"), ("m5002", "我怎麼不知道", "xl")]
        for event_id, text, status in rows:
            self.db.execute("INSERT INTO jobs (channel,event_id,sender,prompt,reply,sent_at,received_at,status) "
                            "VALUES ('discord',?,?,?,?,?,?,?)", (event_id, LINE_OWNER, text, CHAT, now, now, status))
        discord_human.save_quote(self.db, "m5001", CHAT, LINE_OWNER, {"state": "ok", "who": "你", "text": "我會跳舞"}, now)
        got = discord_human.take_quotes(self.db, "m5002", CHAT, LINE_OWNER)
        self.assertEqual(got, ["他說「這個是真的嗎」那句是用「回覆」指著你說過的這句：「我會跳舞」"])
        self.assertEqual(discord_human.take_quotes(self.db, "m5002", CHAT, LINE_OWNER), [])

    def test_quote_on_a_command_is_not_stuck_to_a_later_message(self):
        discord_human.save_quote(self.db, "m4999", CHAT, LINE_OWNER, {"state": "ok", "who": "你", "text": "別的"}, time.time())
        self.assertEqual(discord_human.take_quotes(self.db, "m5002", CHAT, LINE_OWNER), [])


class QuotePrivacy(Seen):
    """他引用的那一句帶進來，不誤擋。"""

    def prompt(self, m):
        self.take(m)
        return self.seen[-1]["prompt"]

    def test_ok_own_words(self):
        self.assertIn("「我明天要簡報」", self.prompt(reply_to("這句", said("我明天要簡報", HIS_ID))))
        self.assertEqual(self.events, [])

    def test_ok_her_words(self):
        self.assertIn("「週末想去看海」", self.prompt(reply_to("這句", said("週末想去看海"))))
        self.assertEqual(self.events, [])

    def test_ok_another_ordinary_channel(self):
        self.assertIn("「另一個頻道的話」", self.prompt(reply_to("這句", said("另一個頻道的話"), target_channel=DM)))
        self.assertEqual(self.events, [])


class HisReactions(Seen):
    """他對她的話按（或拿掉）表情：記成事實，下一輪帶一次；按表情不叫大腦。"""

    def setUp(self):
        super().setUp()
        self.fetched = []
        self.line = said("週末想去看海", message_id="4001")

        async def fetch(mid):
            self.fetched.append(mid)
            return self.line
        self.gateway.client = types.SimpleNamespace(
            get_channel=lambda cid: types.SimpleNamespace(id=cid, nsfw=False, fetch_message=fetch), cached_messages=[])

    def react_event(self, emoji="❤️", on=True, user=HIS_ID, author=BOT, channel=CHAT, message_id=4001):
        payload = types.SimpleNamespace(user_id=int(user), channel_id=int(channel), message_id=message_id,
                                        message_author_id=int(author) if on and author else None,
                                        emoji=types.SimpleNamespace(name=emoji, id=None))
        asyncio.run(self.gateway.on_reaction(payload, on))

    def prompt(self, text="在嗎", mid="5001"):
        self.take(fake_message(text, author=HIS_ID, channel=CHAT, message_id=mid))
        return self.seen[-1]["prompt"]

    def test_next_turn_knows_which_line_and_which_emoji_once(self):
        self.react_event()
        self.assertEqual(self.seen, [])  # 按表情不叫大腦
        p = self.prompt()
        self.assertIn("他對你說的「週末想去看海」按了 ❤", p)
        self.assertNotIn("按了 ❤", self.prompt(mid="5002"))

    def test_taking_it_back_is_a_fact_too(self):
        self.react_event()
        self.react_event(on=False)
        self.assertIn("他對你說的「週末想去看海」按了 ❤ 又拿掉", self.prompt())
        self.react_event("👍")
        self.prompt(mid="5002")
        self.react_event("👍", on=False)
        self.assertIn("他把對你說的「週末想去看海」按的 👍 拿掉了", self.prompt(mid="5003"))

    def test_taken_back_one_she_never_saw_added(self):
        self.react_event("😂", on=False)
        self.assertIn("按的 😂 拿掉了", self.prompt())

    def test_several_on_one_line_are_one_sentence(self):
        for e in ("❤️", "😂"):
            self.react_event(e)
        self.assertIn("「週末想去看海」按了 ❤ 😂", self.prompt())

    def test_only_his_reactions_on_her_lines(self):
        self.react_event(user=STRANGER)
        self.react_event(user=BOT)
        self.react_event(author=HIS_ID)  # 按在他自己的話上
        self.assertEqual(self.fetched, [])
        self.line = said("我自己的話", HIS_ID)
        self.react_event(on=False)      # 拿掉的事件沒帶作者：抓來看不是她說的
        p = self.prompt()
        self.assertNotIn("按了", p)
        self.assertNotIn("拿掉", p)

    def test_unreadable_line_still_says_he_reacted(self):
        async def boom(_mid):
            raise RuntimeError("404")
        self.gateway.client.get_channel = lambda cid: types.SimpleNamespace(id=cid, nsfw=False, fetch_message=boom)
        self.react_event()
        self.assertIn("他對你的一則訊息按了 ❤（那則抓不到內容）", self.prompt())

    def test_idle_wake_gets_its_own_copy(self):
        self.react_event()
        self.prompt()  # 聊天那邊已經說過
        self.assertEqual(discord_human.reaction_facts(self.db, LINE_OWNER, time.time()),
                         ["他對你說的「週末想去看海」按了 ❤。"])
        self.assertEqual(discord_human.reaction_facts(self.db, LINE_OWNER, time.time()), [])

    def test_only_unprivileged_intents_and_events_are_wired(self):
        with mock.patch.dict(sys.modules):  # 用完還原：test_p2_discord 會檢查沒人在模組層載入 discord
            import discord
            client = gw.build_client(discord, self.gateway)
        self.assertTrue(client.intents.guild_reactions and client.intents.dm_reactions)
        self.assertFalse(client.intents.members or client.intents.presences)
        self.assertTrue(callable(client.on_raw_reaction_add) and callable(client.on_raw_reaction_remove))


class HerReaction(GatewayBase):
    """她自己選表情：標記抽出來按上去，不外露；沒有次數、冷卻、白名單。"""

    def setUp(self):
        super().setUp()
        # finish_reply 自己會 asyncio.run（正式環境 xl-host 是另一個行程）；這裡已經在迴圈裡，換成原樣通過，標記那段照走
        self.host.turn = xl_turn.TurnFlow(db=self.db, finish=lambda body, **kw: {"text": body})
        self.n = 5000
        self.outbox = []
        send = self.xl.send

        async def keep(job, text, **kw):
            self.outbox.append(str(text))
            return await send(job, text, **kw)
        self.xl.send = keep

    def talk(self, answer, text="我考上了"):
        self.n += 1
        self.brain.run = lambda turn: {"ok": True, "text": answer, "tools_called": []}
        before = len(self.outbox)
        self.take(fake_message(text, author=HIS_ID, channel=CHAT, message_id=str(self.n)))
        return "\n".join(self.outbox[before:])

    def test_mark_becomes_a_real_reaction_and_is_not_shown(self):
        out = self.talk("太好了！[表情:🎉]")
        self.assertIn("太好了", out)
        self.assertNotIn("表情", out)
        self.assertEqual(self.reacted, [(CHAT, "5001", "🎉")])

    def test_no_cooldown_no_cap_no_word_rules(self):
        for i in range(10):
            self.talk(f"第{i}個回覆，嗯[表情:🐟]", text=f"問題{i}？出錯了")
        self.assertEqual(len(self.reacted), 10)

    def test_no_mark_no_reaction_even_if_he_is_happy(self):
        self.talk("恭喜你！", text="太棒了搞定了")
        self.assertEqual(self.reacted, [])

    def test_only_a_reaction_without_words(self):
        for answer in ("[表情:❤️]", "[SILENT][表情:❤️]"):
            self.assertEqual(self.talk(answer), "", answer)
        self.assertEqual([r[2] for r in self.reacted], ["❤️", "❤️"])
        self.assertEqual(self.xl.jobs, {})

    def test_several_and_repeated(self):
        self.talk("好耶[表情:🎉 ❤️][表情:🎉]")
        self.assertEqual([r[2] for r in self.reacted], ["🎉", "❤️"])

    def test_broken_marks_never_leak(self):
        for bad in ("[表情:🎉", "［表情：🎉］", "[表情：🎉】", "【表情:🎉】", "[表情:]", "[表情: 🎉 好棒喔", "[表情:開心]"):
            out = self.talk(f"恭喜你{bad}")
            self.assertIn("恭喜你", out, bad)
            for piece in ("[表情", "［表情", "【表情", "表情:", "表情："):
                self.assertNotIn(piece, out, bad)

    def test_words_that_are_not_an_emoji_are_not_sent_to_discord(self):
        self.talk("好[表情:開心]")
        self.assertEqual(self.reacted, [])

    # 正常反例：講到「表情」的句子照送
    def test_ok_ordinary_talk_about_expressions(self):
        for text in ("你那個表情包好好笑", "她的表情：有點困惑", "[表情管理]這本書不錯", "表情符號可以按在訊息上"):
            self.assertIn(text.strip("[]")[:4], self.talk(text), text)

    def test_settings_room_and_switch_off(self):
        discord_routes.set_setting(self.db, LINE_OWNER, "discord_react", "關")
        out = self.talk("好耶[表情:🎉]")
        self.assertNotIn("表情", out)
        self.assertEqual(self.reacted, [])

    def test_default_is_on(self):
        self.assertEqual(discord_routes.setting(self.db, LINE_OWNER, "discord_react"), "開")

    def test_mark_from_the_phone_app_is_kept_for_pressing(self):
        """手機 App 也教她怎麼按：以前標記拿掉就沒了，她選的表情從來沒有按上去；只按表情的那次他什麼都看不到。"""
        for n, answer in enumerate(("晚安[表情:🌙]", "[表情:🌙]")):
            rid = xl_channel.rid_of(f"b{n}", "app")
            item = {"channel": "app", "chat": "app", "sender": LINE_OWNER, "author": "owner", "request_id": rid, "text": "我要睡了"}
            self.assertEqual(self.host.turn.finish(self.host, item, {"ok": True, "text": answer}, answer) or "", answer.partition("[")[0])
            self.assertEqual(discord_human.take_marks(self.db, rid), [(rid, "🌙")])

    def test_mark_is_stripped_everywhere_but_not_pressed_on_the_pet(self):
        item = {"channel": "pet", "chat": "desk", "sender": LINE_OWNER, "author": "owner", "request_id": "pet-1",
                "text": "嗨"}
        out = self.host.turn.finish(self.host, item, {"ok": True, "text": "嗨[表情:🎉"}, "嗨[表情:🎉")
        self.assertEqual(out, "嗨")
        self.assertEqual(discord_human.take_marks(self.db, "pet-1"), [])


class HerReactionGuide(Seen):
    """怎麼按：每一段對話說一次，不每輪附。兩邊重開、換名單的在 test_say_once。"""

    def test_told_once_per_talk(self):
        def ask(mid):
            self.take(fake_message("嗨", author=HIS_ID, channel=CHAT, message_id=mid))
            return self.seen[-1]["prompt"]
        self.assertIn("[表情:", ask("5001"))
        self.assertNotIn("[表情:", ask("5002"))
        with mock.patch.object(self.host.rotation, "session", lambda base: (base + "-7", "")):
            self.assertIn("[表情:", ask("5003"))
            self.assertNotIn("[表情:", ask("5004"))

    def test_not_told_when_switched_off(self):
        discord_routes.set_setting(self.db, LINE_OWNER, "discord_react", "關")
        self.take(fake_message("嗨", author=HIS_ID, channel=CHAT, message_id="5001"))
        self.assertNotIn("[表情:", self.seen[-1]["prompt"])


class PhoneScreen(Seen):
    def test_discord_turn_says_what_screen_he_is_on_and_nothing_about_tone(self):
        self.take(fake_message("早安", author=HIS_ID, channel=CHAT))
        p = self.seen[-1]["prompt"]
        line = xl_scene.channel_line("discord", "owner")
        self.assertIn(line, p)
        self.assertIn("手機", line)
        self.assertLessEqual(len(line), 80)
        for order in ("請", "要簡短", "不要", "必須", "語氣", "口語"):
            self.assertNotIn(order, line)

    def test_other_channels_unchanged(self):
        self.assertEqual(xl_scene.channel_line("line", "owner"), "這輪從 LINE 來；在聽的是只有他。")
        self.assertNotIn("手機", xl_scene.channel_line("pet", "owner"))


class DeskFact(Seen):
    """他在電腦前：沿用桌寵的偵測和設定頁開關。"""

    def setUp(self):
        super().setUp()
        self.standby_on = False
        db = self.db
        self.rt = line_pet_worker.PetRuntime(db, lambda: LINE_OWNER, client=object(), probe=lambda titles: None,
                                             standby=lambda sender: self.standby_on)
        self.rt.seen = {"app": "vlc.exe", "title": ""}
        self.rt.tracker.state = "active"
        line_pet_presence.set_option(db, LINE_OWNER, "pet_on", "on")
        patch = mock.patch.dict(line_pet_worker.CURRENT, {"runtime": self.rt})
        patch.start()
        self.addCleanup(patch.stop)
        self.n = 5000

    def say_one(self, text="在嗎"):
        self.n += 1
        self.take(fake_message(text, author=HIS_ID, channel=CHAT, message_id=str(self.n)))
        return self.seen[-1]["prompt"]

    def test_she_knows_what_he_is_using(self):
        p = self.say_one()
        self.assertIn("他現在在電腦前。他現在在用 vlc.exe", p)
        for order in ("不用提", "不要提", "可以提", "這只是背景"):
            self.assertNotIn(order, p)

    def test_same_fact_is_not_repeated_every_turn_but_a_change_is_told(self):
        self.assertIn("vlc.exe", self.say_one())
        self.assertNotIn("vlc.exe", self.say_one())
        self.rt.seen = {"app": "winword.exe", "title": ""}
        self.assertIn("winword.exe", self.say_one())

    def test_settings_switch_off(self):
        line_pet_presence.set_option(self.db, LINE_OWNER, "line_activity", "off")
        self.assertNotIn("在電腦前", self.say_one())

    def test_away_or_no_pet_runtime_tells_nothing(self):
        self.rt.tracker.state = "away"
        self.assertNotIn("在電腦前", self.say_one())
        self.rt.tracker.state = "active"
        line_pet_worker.CURRENT["runtime"] = None
        self.assertNotIn("在電腦前", self.say_one())

    def test_run_registers_and_clears_the_runtime(self):
        line_pet_worker.CURRENT["runtime"] = None

        async def idle():
            await asyncio.sleep(60)

        async def go():
            for name in ("tick", "menu_loop", "n1_loop", "status_loop"):
                if hasattr(self.rt, name):
                    setattr(self.rt, name, lambda *a: idle())
            task = asyncio.create_task(self.rt.run())
            await asyncio.sleep(0.05)
            self.assertIs(line_pet_worker.CURRENT["runtime"], self.rt)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertIsNone(line_pet_worker.CURRENT["runtime"])
        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()

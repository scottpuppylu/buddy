"""電腦上的聊天頁和 Discord、App 一樣完整：等他講完、指令和卡片、桌寵跟著動、語音、深查、重開。
真的 app.enqueue、收件的 worker、XlChannel、xl_host.Host；大腦是假的，全部在暫存裡。"""
import asyncio
import json
import os
import time
import unittest
import wave
from unittest import mock

import app
import app_past
import discord_human
import discord_routes
import line_deliver
import line_heartbeat
import line_idle
import line_menu
import line_ownlife
import line_pet_presence
import line_pet_worker
import line_schedule
import proactive_voice
import reply_pacing
import transport
import web_chat
import xl_after
import xl_channel
import xl_idle
import xl_scene
import xl_sqlite
import xl_turn
from tests import test_web_chat, test_web_push

hers = test_web_chat.hers


class Full(test_web_chat.Case):
    def pace(self, seconds=0.6):
        """節奏打開；等的秒數縮短，測的是有沒有等、有沒有併。"""
        for name in ("discord_rp_timing", "discord_pace"):
            discord_routes.set_setting(self.db, self.owner, name, "開")
        for patch in (mock.patch.object(reply_pacing, "BASE_PROFILES", {name: (seconds,) * 3 for name in reply_pacing.PROFILES}),
                      mock.patch.object(reply_pacing, "TYPE_MAX", 0.7), mock.patch.object(reply_pacing, "read_delay", lambda *a, **k: 0.0)):
            patch.start()
            self.addCleanup(patch.stop)

    async def three(self):
        for n, text in enumerate(("我跟你說", "今天超累", "主管又改需求")):
            await self.send(f"aaaa-000{n}", text)

    async def test_three_quick_lines_get_one_answer(self):
        self.pace(1.5)
        await self.three()
        rows = await self.until(hers)
        await asyncio.sleep(0.5)
        self.assertEqual((hers(await self.rows()), len(self.brain.calls)), (["好喔"], 1))
        self.assertIn("我跟你說\n今天超累\n主管又改需求", self.asked())
        self.assertEqual([row["text"] for row in rows if row["role"] == "me"], ["我跟你說", "今天超累", "主管又改需求"])   # 他說的還是三則

    async def test_restart_right_after_joining_loses_no_line(self):
        self.pace(1.5)
        self.late.host = None                                                     # 併好了，交不出去
        await self.three()
        for _ in range(400):
            if (await self.ask("/talk/api/open"))[1]["waiting"]:
                break
            await asyncio.sleep(0.05)
        await self.live_off()
        app.mark_interrupted(self.db, {})
        self.live_on()
        self.late.host = xl_channel.LocalHost(self.host)
        await self.until(lambda rows: "好喔" in hers(rows))
        await asyncio.sleep(0.3)
        self.assertEqual([self.asked().count(text) for text in ("我跟你說", "今天超累", "主管又改需求")], [1, 1, 1])
        self.assertEqual(len(self.brain.calls), 1)

    async def test_what_she_was_saying_when_he_cut_in(self):
        self.pace(1.0)

        async def until_he_speaks(address, _text, _pace, _budget, since, _state):
            while not transport.hurried(address, since):
                await asyncio.sleep(0.02)
            return 0.1
        web_chat.RUN["live"].channel.gap = until_he_speaks                         # 第二段等到他插話才輪到
        self.answer = lambda turn: "第一段先說到這裡喔\n\n" + "第二段比較長一點，" * 6 + "\n\n第三段還沒說"
        await self.send("aaaa-1111", "講個故事")
        await self.until(hers)
        self.answer = lambda turn: "好喔"
        await self.send("aaaa-2222", "等一下")
        await self.until(lambda rows: "好喔" in hers(rows))
        self.assertIn("第三段還沒說", str(self.brain.calls[-1]["prompt"]))          # 她知道自己剛才沒說完的

    async def test_menu_memory_and_help(self):
        self.assertTrue((await self.ask("/talk/api/menu", id="menu-0001"))[1]["ok"])
        card = next(row for row in await self.until(hers) if row["role"] == "her")
        self.assertTrue({"🧠 記憶", "使用說明"} <= set(card["buttons"]), card["buttons"])
        self.assertEqual(len(card["text"].split("\n")), 2, card["text"])          # 分類標題底下沒有按鈕，不列
        await self.ask("/talk/api/tap", id="menu-0002", key=card["key"], n=card["buttons"].index("使用說明"))
        said = hers(await self.until(lambda rows: len(hers(rows)) == 2))[1]
        self.assertIn("訊息框旁邊的「選單」", said)
        for gone in ("☰", "聊天室下方", "#設定", "Discord"):
            self.assertNotIn(gone, said)
        panel = mock.AsyncMock(return_value={"type": "text", "text": "記得 2 件"})
        with mock.patch.object(app, "memory_panel", panel), mock.patch.object(app, "discord_memory", mock.AsyncMock(return_value=None)):
            await self.send("aaaa-1111", "/memory")
            await self.until(lambda rows: "記得 2 件" in hers(rows)[-1])
        self.assertEqual(self.brain.calls, [])                                     # 指令不問她

    async def test_a_memory_is_shown_as_it_was_written(self):
        """記憶原文有「傳 /memory」「☰ 功能」這種字也不換。"""
        text = "他說傳 /memory 就好，也喜歡「☰ 功能」"
        await web_chat.RUN["live"].sink({"event_id": "maaaa-9999", "status": "running"}, {"type": "text", "text": text}, text)
        self.assertEqual(hers(await self.rows()), [text])

    async def test_a_slash_word_that_is_not_a_command_reaches_her(self):
        await self.send("aaaa-1111", "/first 是什麼")
        await self.until(lambda rows: "好喔" in hers(rows))
        self.assertIn("/first 是什麼", self.asked())
        self.assertEqual(self.db.execute("SELECT given, say FROM web_talk WHERE role='me'").fetchall()[0][:], (1, ""))

    async def test_restart_during_a_command_says_so(self):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO owners VALUES ('discord', ?)", (self.owner,))
            self.db.execute("INSERT INTO jobs VALUES ('web', 'maaaa-1111', ?, '/memory', 'web', ?, ?, 'running')", (self.owner, time.time(), time.time()))
        with mock.patch.object(app.schedule_host, "owner", return_value=self.owner):
            app.mark_interrupted(self.db, {})
        row, = await self.rows()
        self.assertEqual((row["kind"], row["text"]), ("note", app.RESTART_NOTE))

    async def test_title_and_place(self):
        seen = {}

        async def process(_db, _http, _webui, _dsh, channel, _job, title):
            seen.update(name=channel.name, title=title)
            return "好"
        with mock.patch.object(app, "process", process):
            await self.send("aaaa-1111", "/help")
            await self.until(hers)
        self.assertEqual(seen, {"name": "web", "title": "私人助理・聊天頁"})
        self.assertIn("電腦", xl_scene.channel_line("web", "owner"))
        await self.send("aaaa-2222", "在嗎")
        await self.until(lambda rows: "好喔" in hers(rows))
        self.assertIn(xl_scene.SCREENS["web"][:12], str(self.brain.calls[-1]))

    async def test_pet_moves_and_voice_plays(self):
        moved, path = [], os.path.join(self.folder, "voice.wav")
        with wave.open(path, "wb") as file:
            file.setnchannels(1), file.setsampwidth(2), file.setframerate(8000), file.writeframes(b"\0\0" * 8000)
        await self.live_off()
        made = transport.Attachment("audio", "http://x/voice/1.wav", 1000)
        with mock.patch.object(transport.DiscordTransport, "local_file", staticmethod(lambda _file: path)):
            web_chat.start(self.db, {"enqueue": app.enqueue, "channel": self.channel, "fast": app.is_fast, "owner": lambda: self.owner, "host": self.late,
                                     "archive": lambda: self.archive.db, "voice": mock.AsyncMock(return_value=made),
                                     "act_note": lambda sender: "可以動", "perform": lambda sender, act: moved.append(act)})
            live = web_chat.RUN["live"]
            self.assertIn("可以動", live.channel.act_hint(self.owner))
            await live.channel.deliver({"key": "ob:r:1", "request_id": xl_channel.rid_of("maaaa-1111", "web"), "sender": self.owner, "target": "web",
                                        "channel": "web", "text": "來囉", "seq": 1, "total": 1, "author": "owner", "act": {"anim": "wave"}, "voice": True})
            for _ in range(2):   # 同一輪再念一次也只有一份
                await live.aloud({"event_id": "maaaa-1111"}, "來囉")
            row = [row for row in await self.rows() if row["files"]]
        self.assertEqual(([each["files"][0]["kind"] for each in row], moved), (["voice"], [{"anim": "wave"}]))
        self.assertIn("web", line_pet_worker.PHONE_ORIGINS)                        # 照「回話時跟著動」那個開關

    async def test_research_report_comes_to_the_page(self):
        channel = self.channels["web"]
        job = {"channel": "web", "event_id": "maaaa-1111", "sender": self.owner, "reply": "web", "status": "xl", "prompt": None, "received_at": time.time()}

        async def work():
            return "查到了：電價分三段"
        app.start_deep(self.db, None, channel, job, "t", work(), question="電價")
        rows = await self.until(hers)
        self.assertEqual(hers(rows), ["查到了：電價分三段"])
        self.assertIsInstance(transport.for_channel(channel), transport.WebTransport)

    async def test_buttons_carry_only_known_things(self):
        self.assertIsNone(web_chat.button({"type": "postback", "label": "壞的", "data": line_menu.POSTBACK_PREFIX + "/rm -rf"}))
        self.assertIsNone(web_chat.button({"type": "uri", "label": "連結", "uri": "http://x"}))
        self.assertEqual(web_chat.button(line_menu.postback("記憶", "/memory"))["say"], "/memory")

    async def test_the_counts_know_the_page(self):
        sent = lambda name: line_deliver.record_proactive(self.db, self.owner, line_heartbeat.KIND, time.time(), channel=name)  # noqa: E731
        now = line_schedule.now_taipei()
        self.assertNotIn("web", json.dumps(line_pet_presence.quota_today(self.db, self.owner, time.time())))     # 沒送過就和以前一樣
        self.assertEqual(list(line_heartbeat.panel_state(self.db, self.owner, now)["hb_today"]), ["discord", "app"])
        sent("web")
        self.assertIn("聊天頁訊息 1 則", line_pet_presence.quota_today(self.db, self.owner, time.time())["text"])
        self.assertEqual(line_heartbeat.panel_state(self.db, self.owner, now)["hb_today"]["web"], 1)
        line_heartbeat.log(self.db, self.owner, now, "sent", "idle", None, "嗨", ("web",))
        self.assertEqual(line_ownlife.week_heartbeat(self.db, self.owner, now)["sent"]["web"], 1)

    async def test_she_rethinks_when_he_adds_a_line(self):
        turn = object.__new__(xl_turn.TurnFlow)
        turn.cfg = lambda name, sender: "on"
        for name, yes in (("web", True), ("discord", True), ("pet", False)):
            self.assertEqual(turn._can_rethink(self.host, {"author": "owner", "channel": name}), yes, name)


class Marks(test_web_chat.Case):
    """回覆某一句、兩邊的表情。她選的表情走真的 xl_turn。"""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        db = xl_sqlite.connect(os.path.join(self.folder, "line.sqlite3"))
        self.addCleanup(db.close)
        self.host.turn = xl_turn.TurnFlow(db=db, finish=lambda body, **_: {"text": body})

    async def talk(self, ident, text, answer="好喔", **more):
        n = len(self.brain.calls)
        self.answer = lambda turn: answer
        self.assertEqual((await self.ask("/talk/api/send", id=ident, text=text, **more))[0], 200)
        await self.until(lambda rows: len(self.brain.calls) > n and not web_chat.RUN["live"].channel.jobs)
        return str(self.brain.calls[-1]["prompt"])

    async def react(self, key, emoji="❤️", on=True):
        return await self.ask("/talk/api/react", key=key, emoji=emoji, on=on)

    async def one(self, key):
        return next(row for row in (await self.ask("/talk/api/open"))[1]["items"] if row["key"] == key)

    async def test_he_replies_to_one_line(self):
        await self.talk("aaaa-1111", "在幹嘛", "我在看一部貓的紀錄片")
        her = (await self.until(hers))[-1]
        seen = await self.talk("aaaa-2222", "哪一部", quote=her["key"])
        self.assertIn(discord_human.QUOTE_HEAD + "指著你說過的這句：「我在看一部貓的紀錄片」", seen)
        row = await self.one("maaaa-2222")
        self.assertEqual(row["quote"], {"key": her["key"], "who": "her", "text": "我在看一部貓的紀錄片"})
        self.assertIn("指著他自己說過的這句：「在幹嘛」", await self.talk("aaaa-3333", "我是說這句", quote="maaaa-1111"))
        self.assertIn("那句抓不到", await self.talk("aaaa-4444", "那這句呢", quote="no-such-line"))
        self.assertNotIn("用「回覆」", await self.talk("aaaa-5555", "沒事了"))                   # 說過一次就不再說
        await web_chat.RUN["live"].tell(self.owner, "備份失敗了", key="n1", how=web_chat.NOTE)
        self.assertIn("指著系統通知說過的這句：「備份失敗了」", await self.talk("aaaa-6666", "這是什麼", quote="n1:0"))

    async def test_a_reply_waits_for_her_through_a_restart(self):
        await self.talk("aaaa-1111", "在幹嘛", "我在看書")
        her = (await self.until(hers))[-1]
        self.late.host = None
        await self.ask("/talk/api/send", id="aaaa-2222", text="哪一本", quote=her["key"])
        for _ in range(100):
            if (await self.ask("/talk/api/open"))[1]["waiting"]:
                break
            await asyncio.sleep(0.05)
        await self.live_off()
        app.mark_interrupted(self.db, {})
        self.live_on()
        self.late.host = xl_channel.LocalHost(self.host)
        await self.until(lambda rows: len(self.brain.calls) == 2)
        self.assertIn("指著你說過的這句：「我在看書」", str(self.brain.calls[-1]["prompt"]))

    async def test_she_replies_to_one_of_his_lines(self):
        with mock.patch.object(reply_pacing, "should_quote", return_value=True):
            await self.talk("aaaa-1111", "今天好累", "辛苦了\n\n早點睡")
        first, *more = [row for row in await self.rows() if row["role"] == "her"]
        self.assertEqual(first["quote"], {"key": "maaaa-1111", "who": "me", "text": "今天好累"})
        self.assertTrue(all(row["quote"] is None for row in more))                                 # 和 Discord 一樣只掛在第一則

    async def test_her_reaction_shows_on_his_line(self):
        self.assertIn(discord_human.REACT_GUIDE, await self.talk("aaaa-1111", "我要睡了", "晚安[表情:🌙]"))
        self.assertEqual(hers(await self.rows()), ["晚安"])
        self.assertEqual((await self.one("maaaa-1111"))["marks"], {"me": [], "her": ["🌙"]})
        await self.talk("aaaa-2222", "真的要睡了", "[表情:😴]")                                       # 只按表情、不打字
        self.assertEqual(hers(await self.rows()), ["晚安"])
        self.assertEqual((await self.one("maaaa-2222"))["marks"]["her"], ["😴"])
        discord_routes.set_setting(self.db, self.owner, "discord_react", "關")
        await self.talk("aaaa-3333", "還沒睡", "快睡[表情:😡]")
        self.assertEqual((await self.one("maaaa-3333"))["marks"]["her"], [])
        self.assertNotIn("表情", str(hers(await self.rows())))

    async def test_an_open_page_gets_her_reaction_without_reloading(self):
        opened = (await self.ask("/talk/api/open"))[1]
        await self.talk("aaaa-1111", "我要睡了", "[表情:🌙]")
        got = (await self.ask("/talk/api/new", after=opened["last"], mark=opened["mark"], typing=False, wait=5))[1]
        self.assertEqual(got["marks"], {"maaaa-1111": {"me": [], "her": ["🌙"]}})
        again = (await self.ask("/talk/api/new", after=got["last"], mark=got["mark"], typing=False, wait=0))[1]
        self.assertEqual((again["items"], again["marks"]), ([], {}))

    async def test_he_reacts_to_her_line(self):
        await self.talk("aaaa-1111", "早", "早安呀")
        her = (await self.until(hers))[-1]["key"]
        for _ in range(2):                                                                          # 連點兩下也只算一次
            self.assertEqual(await self.react(her), (200, {"marks": {"me": ["❤️"], "her": []}}))
        self.assertEqual(self.db.execute("SELECT count(*) FROM his_acts WHERE kind='react'").fetchone()[0], 1)
        self.assertIn("他對你說的「早安呀」按了 ❤。", await self.talk("aaaa-2222", "吃了沒"))
        self.assertNotIn("按了 ❤", await self.talk("aaaa-3333", "我去吃了"))                          # 說一次
        self.assertEqual((await self.react(her, on=False))[1]["marks"]["me"], [])
        self.assertIn("他把對你說的「早安呀」按的 ❤ 拿掉了。", await self.talk("aaaa-4444", "吃飽了"))
        await self.react(her, "👍")
        self.assertEqual(len(self.brain.calls), 4)                                                  # 按表情本身不叫她
        self.assertTrue(any("👍" in line for line in discord_human.reaction_facts(self.db, self.owner, time.time())))   # 她自己醒來也知道
        for body in ({"key": "maaaa-1111", "emoji": "👍", "on": True}, {"key": "沒有這則", "emoji": "👍", "on": True}, {"key": her, "emoji": "讚", "on": True},
                     {"key": her, "emoji": "👍"}, {"emoji": "👍", "on": True}):
            self.assertEqual((await self.ask("/talk/api/react", **body))[0], 400, body)

    async def test_a_picture_without_words_is_named(self):
        await web_chat.RUN["live"]._write([("k1", "", "")], files=[{"id": "x", "name": "陽台的貓.png"}])
        await self.react("k1")
        seen = await self.talk("aaaa-1111", "好可愛", quote="k1")
        self.assertIn("他對你說的「（沒有文字，只有附件：陽台的貓.png）」按了 ❤", seen)
        self.assertIn("指著你說過的這句：「（沒有文字，只有附件：陽台的貓.png）」", seen)

    async def test_lines_from_the_archive_take_both_too(self):
        """Discord、App 說的，和這一頁很久以前說的（已經從封存拿）：一樣能回覆、能按，重新打開還在。"""
        ids = {"app": xl_after.message_ids(xl_channel.rid_of("ev-1", "app")), "web": xl_after.message_ids(xl_channel.rid_of("maaaa-1111", "web"))}
        app_past.note(self.db, xl_channel.rid_of("ev-1", "app"), "app")
        self.archive.record_turn("main", ids["app"]["user"], "手機說的", ids["app"]["answer"], "手機的回答", ts=1_790_000_000)
        her = "past:" + ids["app"]["answer"]
        self.assertEqual((await self.react(her))[1]["marks"]["me"], ["❤️"])
        self.assertEqual((await self.one(her))["marks"]["me"], ["❤️"])
        self.assertIn("指著你說過的這句：「手機的回答」", await self.talk("aaaa-1111", "還記得嗎", "記得呀\n\n當然", quote=her))
        last = (await self.until(hers))[-1]["key"]
        await self.react(last, "😂")
        app_past.note(self.db, xl_channel.rid_of("maaaa-1111", "web"), "web")
        self.archive.record_turn("main", ids["web"]["user"], "還記得嗎", ids["web"]["answer"], "記得呀\n\n當然", ts=1_790_000_100)
        rows = {row["key"]: row for row in web_chat.RUN["live"].older()["items"]}
        self.assertEqual(rows["self:" + ids["web"]["user"]]["quote"]["text"], "手機的回答")
        old = "past:" + ids["web"]["answer"]
        self.assertEqual(rows[old]["marks"]["me"], ["😂"])
        self.assertEqual((await self.react(old, "😂", False))[1]["marks"]["me"], [])                 # 從封存那一則也拿得掉


class HerVoiceFirst(test_web_push.Push):
    async def test_she_speaks_first_with_a_voice(self):
        """只有聊天頁：她選了用說的，那則附得了聲音，頁面上能播。"""
        path = os.path.join(self.folder, "voice.wav")
        with wave.open(path, "wb") as file:
            file.setnchannels(1), file.setsampwidth(2), file.setframerate(8000), file.writeframes(b"\0\0" * 8000)
        self.sched.voice = mock.Mock()
        made = transport.Attachment("audio", "http://x/voice/1.wav", 1000)
        with mock.patch.object(transport.DiscordTransport, "local_file", staticmethod(lambda _file: path)), \
                mock.patch.object(proactive_voice, "decide", side_effect=lambda db, owner, now, kind, where, **k: (bool(proactive_voice.WHERE & set(where)), "no-discord")), \
                mock.patch.object(proactive_voice, "engine_of", return_value=object()), \
                mock.patch("notify_route.speak_local", mock.AsyncMock(return_value=made)):
            got = await line_idle._say(self.sched, self.db, self.owner, line_schedule.now_taipei(), {"text": "想你了", "voice": True})
        self.assertEqual(got, ("sent", "web"))
        self.assertEqual([file["kind"] for row in await self.page() for file in row["files"]], ["voice"])


if __name__ == "__main__":
    unittest.main()

"""
假大腦、假 Discord、假語音；不連網、不花錢。真模型那一輪在 stack/evals/tools2_real.py。"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_routes  # noqa: E402
import line_fish  # noqa: E402
import line_menu  # noqa: E402
import line_pet_presence  # noqa: E402
import line_voice  # noqa: E402
import mylog_mcp  # noqa: E402
import transport  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
import xl_mind  # noqa: E402
import xl_voice  # noqa: E402
import xl_work  # noqa: E402
from test_g3_b1_xl_channel import CHAT, LINE_OWNER, Base, discord_chan  # noqa: E402

TOOL = "mcp__mylog__voice_reply"


def spoken_setting(db, value):
    with db:
        db.execute("INSERT OR REPLACE INTO voice_settings (channel, sender, mode) VALUES ('line', ?, ?)", (LINE_OWNER, value))


class HerBrain:
    """假大腦：這一輪照 picks 真的叫一次 voice_reply（None＝不叫），再說 text。"""

    def __init__(self, case, picks, text="今天好嗎\n\n我剛睡醒"):
        self.case, self.picks, self.text, self.calls, self.said = case, list(picks), text, [], []

    def run(self, turn):
        self.calls.append(dict(turn))
        pick, names = (self.picks.pop(0) if self.picks else None), []
        if pick is not None:
            self.said.append(self.case.call(**({} if pick else {"use": False})))
            names = [TOOL]
        return {"ok": True, "text": self.text, "usage": {}, "model": "fake", "tools_called": names}


class Case(Base):
    picks = (True,)

    def setUp(self):
        super().setUp()
        self.path = self.db.execute("PRAGMA database_list").fetchone()[2]
        self.spoken, self.voice_result, self.order = [], True, []
        spoken_setting(self.db, "auto")
        self.brain = HerBrain(self, self.picks)
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[LINE_OWNER])
        self.host.busy_delay = 0.01
        self.addCleanup(self.host.stop)
        import xl_life  # noqa: PLC0415
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), voice=self.voice, media=self.media)

    def call(self, **args):
        out = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": "voice_reply", "arguments": args}},
                               self.path)["result"]
        return out["content"][0]["text"], out["isError"]

    async def voice(self, job, text):
        self.spoken.append((job["reply"], text, len(self.send.calls)))
        if isinstance(self.voice_result, Exception):
            raise self.voice_result
        return transport.Delivered(job["reply"], ["777"]) if self.voice_result else False

    async def media(self, job, prompt):
        return {"text": "（他說的）早安", "files": [], "raw": "早安", "source": "voice"}

    def talk(self, text="早安", event_id="m5001"):
        async def go():
            result = await self.xl.forward(self.job(text, event_id))
            while self.host.process_one():
                pass
            while await self.xl.pump_once(0):
                pass
            for task in list(self.xl.speaking):
                await task
            return result
        self.assertEqual(self.enqueue(text, event_id), [event_id])
        return asyncio.run(go())

    def talk_by_voice(self, event_id="m5001"):
        return self.talk(xl_channel.MEDIA_PREFIX + json.dumps({"type": "audio"}), event_id)


class SheChooses(Case):
    def test_he_types_and_she_wants_to_say_it(self):
        self.talk()
        self.assertEqual(self.send.texts(), ["今天好嗎", "我剛睡醒"])  # 文字照送
        self.assertEqual(self.spoken, [(CHAT, "今天好嗎\n我剛睡醒", 2)])  # 兩個泡泡都送完才念，整段一則
        self.assertIn("語音", self.brain.said[0][0])
        self.assertFalse(self.brain.said[0][1])

    def test_no_listen_button(self):  # 不補「🔊 聽語音」
        self.talk()
        data = [line_menu.postback_prompt(a["data"]) for a in self.send.calls[-1]["actions"]]
        self.assertTrue(data and all(d.startswith("/fb ") for d in data), data)


class SheDoesNot(Case):
    picks = (None, True, None)

    def test_only_the_reply_she_chose(self):  # 不擲骰子、不殘留到別則
        self.talk()
        self.assertEqual(self.spoken, [])
        self.talk("說給我聽", "m5002")
        self.assertEqual(len(self.spoken), 1)
        self.talk("好喔", "m5003")
        self.assertEqual(len(self.spoken), 1)

    def test_every_reply_setting_does_not_choose_for_her(self):
        spoken_setting(self.db, "on")
        self.talk()
        self.assertEqual(self.spoken, [])


class HeSpoke(Case):
    picks = (None, False)

    def test_voice_in_voice_out_unless_she_says_no(self):
        self.talk_by_voice()
        self.assertEqual(len(self.spoken), 1)
        self.talk_by_voice("m5002")
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("文字", self.brain.said[0][0])


class SheKnows(Case):
    """會念出來就先讓她知道；語音沒送成，下一則告訴她一次（只放事實，不叫她道歉）。"""
    picks = (None,) * 6

    def hint(self):
        return str(self.brain.calls[-1].get("hint") or "") + str(self.brain.calls[-1].get("prompt") or "")

    def test_told_only_when_it_will_be_read_out(self):
        self.talk_by_voice("m7101")
        self.assertIn(xl_voice.WILL_SPEAK, self.hint())
        self.talk("早安", "m7102")
        self.assertNotIn(xl_voice.WILL_SPEAK, self.hint())
        with mock.patch.object(xl_voice, "room_left", return_value=False):
            self.talk_by_voice("m7103")
        self.assertNotIn(xl_voice.WILL_SPEAK, self.hint())
        spoken_setting(self.db, "off")
        self.talk_by_voice("m7104")
        self.assertNotIn(xl_voice.WILL_SPEAK, self.hint())

    def test_told_once_when_the_voice_did_not_go_out(self):
        for index, result in enumerate((False, RuntimeError("tts down"))):
            with self.subTest(result=result):
                self.voice_result = result
                self.talk_by_voice(f"m72{index}1")
                self.voice_result = True
                self.talk("在嗎", f"m72{index}2")
                self.assertEqual(self.hint().count(xl_voice.NOT_MADE), 1)
                self.talk("好喔", f"m72{index}3")
                self.assertNotIn(xl_voice.NOT_MADE, self.hint())
        self.assertNotIn("道歉", xl_voice.NOT_MADE)

    def test_not_told_when_it_may_have_arrived(self):
        self.voice_result = httpx.ReadTimeout("slow")
        self.talk_by_voice("m7301")
        self.talk("在嗎", "m7302")
        self.assertNotIn(xl_voice.NOT_MADE, self.hint())

    def test_never_set_means_she_may(self):  # 沒設過＝可以用，由她決定
        with self.db:
            self.db.execute("DELETE FROM voice_settings")
        self.assertTrue(xl_voice.allowed(self.db, LINE_OWNER))
        self.talk_by_voice("m7401")
        self.assertEqual(len(self.spoken), 1)


class BrainFailed(Case):
    def test_the_programs_error_line_is_not_spoken_in_her_voice(self):
        self.brain.run = lambda turn: {"ok": False, "error": "x", "error_class": "dsh"}
        self.talk_by_voice()
        self.assertEqual(len(self.send.calls), 1)
        self.assertEqual(self.spoken, [])


class Off(Case):
    def test_turned_off_means_text_only_and_she_is_told(self):
        spoken_setting(self.db, "off")
        self.talk_by_voice()
        self.assertEqual((self.send.texts(), self.spoken), (["今天好嗎", "我剛睡醒"], []))
        self.assertIn("關", self.brain.said[0][0])

    def test_today_is_used_up(self):
        full = {"tts": {"count": 5}, "asr": {"count": 0}}
        with mock.patch.object(line_pet_presence, "setting", lambda db, who, name: "5" if name == "voice_daily" else ""), \
                mock.patch.object(line_fish, "today", return_value=full):
            said, _ = self.call()
        self.assertIn("用完", said)

    def test_standby_mode_does_not_write(self):
        with mock.patch.object(xl_mind, "_is_standby", return_value=True):
            said, error = self.call()
        self.assertTrue(error)
        self.assertNotIn("xl_voice_pick", [r[0] for r in self.db.execute("SELECT name FROM sqlite_master")])


class VoiceFails(Case):
    def test_text_is_sent_anyway(self):
        for index, result in enumerate((False, RuntimeError("tts down"))):
            with self.subTest(result=result):
                self.voice_result, self.brain.picks = result, [True]
                self.send.calls.clear()
                self.talk("說給我聽", f"m600{index}")
                self.assertEqual(self.send.texts(), ["今天好嗎", "我剛睡醒"])
                self.assertEqual(self.status(f"m600{index}"), ("done", None))
        self.assertEqual(self.xl.stats["voice_failed"], 2)

    def test_text_does_not_wait_for_the_voice(self):
        gate = asyncio.Event()

        async def slow(job, text):
            await gate.wait()
            return True
        self.xl.voice = slow

        async def go():
            await self.xl.forward(self.job("早安"))
            while self.host.process_one():
                pass
            while await asyncio.wait_for(self.xl.pump_once(0), 5):
                pass
            done = self.status()
            gate.set()
            for task in list(self.xl.speaking):
                await task
            return done
        self.enqueue("早安")
        self.assertEqual(asyncio.run(go()), ("done", None))

    def test_text_that_did_not_arrive_is_not_read_out(self):
        self.send.behave = {1: "false"}
        import discord_outbox  # noqa: PLC0415
        with mock.patch.object(discord_outbox, "queue"):
            self.talk()
        self.assertEqual(self.spoken, [])


class Discord(unittest.TestCase):
    """app 的那一半：合成 → Discord 原生語音訊息；不動上一則的按鈕；金鑰不念出來。"""

    def setUp(self):
        transport.forget_sent()
        self.addCleanup(transport.forget_sent)
        self.requests, self.refuse, self.heard = [], False, []
        self.native = "開"
        case = self

        class Engine:
            async def speak(self, text):
                case.heard.append(text)
                return ("/voice/abc.m4a", 1200) if case.made else None
        self.made = True
        clip = Path(self.enterContext(__import__("tempfile").TemporaryDirectory(prefix="t2voice_"))) / "abc.m4a"
        clip.write_bytes(b"m4a-bytes")
        for patch in (mock.patch.dict(app.VOICE, {"engine": Engine()}),
                      mock.patch.object(line_voice, "file_for", lambda token: str(clip)),
                      mock.patch.object(transport, "ogg_voice", lambda path: (b"OggS", 1.2, "AAAA")),
                      mock.patch.object(discord_routes, "setting", lambda db, sender, name: self.native)):
            patch.start()
            self.addCleanup(patch.stop)

    def handler(self, request):
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/attachments"):
            return httpx.Response(200, json={"attachments": [{"upload_url": "https://up.example/x", "upload_filename": "u/x"}]})
        if path.endswith("/messages") and self.refuse and b'"flags":8192' in request.content.replace(b" ", b""):
            return httpx.Response(403, json={})
        return httpx.Response(200, json={"id": str(900 + len(self.requests))})

    def say(self, text="我剛睡醒"):
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(self.handler)) as http:
                job = {"reply": CHAT, "sender": LINE_OWNER, "received_at": time.time(), "event_id": "m1"}
                await app.discord_xl_send(http, discord_chan(), job, "我剛睡醒", actions=[
                    {"type": "postback", "label": "👍", "data": "/fb up 1", "displayText": "👍"}])
                self.requests.clear()
                return await app.discord_xl_voice(http, discord_chan(), job, text)
        return asyncio.run(go())

    def test_native_voice_message_and_buttons_stay(self):
        self.assertTrue(self.say())
        posted = [r for r in self.requests if r.url.path.endswith("/messages")]
        self.assertEqual(len(posted), 1)
        payload = json.loads(posted[0].content)
        self.assertEqual(payload["flags"], transport.VOICE_FLAG)
        self.assertNotIn("content", payload)
        self.assertEqual([r.method for r in self.requests if r.method == "PATCH"], [])  # 👍👎 不會被停用
        self.assertEqual(self.heard, ["我剛睡醒"])

    def test_refused_or_switched_off_native_goes_as_a_file(self):
        for refuse, native in ((True, "開"), (False, "關")):
            with self.subTest(native=native):
                self.refuse, self.native = refuse, native
                self.assertTrue(self.say())
                self.assertIn(b"m4a-bytes", self.requests[-1].content)

    def test_no_voice_made(self):
        self.made = False
        self.assertFalse(self.say())
        self.assertEqual(self.requests, [])

    def test_a_key_is_never_read_out(self):
        key = "sk-" + "ant-api03-" + "A1b2C3d4" * 6
        self.say("鑰匙是 " + key)
        self.assertNotIn(key, self.heard[0])


class Wired(unittest.TestCase):
    def test_gateway_gives_the_channel_a_voice(self):
        source = (HERE.parent / "app.py").read_text(encoding="utf-8")
        self.assertIn('"xl_voice": discord_xl_voice', source)
        import discord_gateway  # noqa: PLC0415
        import discord_human  # noqa: PLC0415
        got = []

        async def spoken(http, channel, job, text):
            got.append((channel, text))
            return True
        gateway = discord_gateway.Gateway.__new__(discord_gateway.Gateway)
        gateway.db, gateway.http, gateway.channels, gateway.owner = None, None, {"discord": "chan"}, lambda: LINE_OWNER
        gateway.clock = time.time
        gateway.hooks = {"xl_send": spoken, "xl_voice": spoken, "xl_host": object()}
        with mock.patch.object(discord_human, "HumanChannel", side_effect=lambda *a, **k: k):
            hooks = gateway._xl_channel()
        asyncio.run(hooks["voice"]({"reply": CHAT}, "嗨"))
        self.assertEqual(got, [("chan", "嗨")])

    def test_only_the_chat_side_has_it(self):
        names = {role: [t["name"] for t in tools] for role, tools in mylog_mcp.ROLE_TOOLS.items()}
        self.assertIn("voice_reply", names["chat"])
        self.assertNotIn("voice_reply", names["idle"])  # 她主動找他時用 say_to_him 自己選
        self.assertIn("voice_reply", xl_work.LOOK_TOOL_NAMES)  # 他補一句時那一輪可以重想


if __name__ == "__main__":
    unittest.main()

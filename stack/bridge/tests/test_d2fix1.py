"""指令層的功能，大腦這條路也有。每一項都從 Discord 入口（Gateway.on_message）進去測。

hooks 用 app.discord_start 真的交給 discord_gateway 的那一份（只換掉送出端和 xl-host），所以線沒接上這裡就會失敗。
假大腦、假 CDN、暫存 DB 和資料夾；不連 Discord、不花錢。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import os
import sys
import tempfile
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
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_voice  # noqa: E402
import line_ownlife as OL  # noqa: E402
import social_look  # noqa: E402
import transport  # noqa: E402
import xl_after  # noqa: E402
import xl_channel  # noqa: E402
import xl_pet  # noqa: E402
import xl_turn  # noqa: E402
import dsh as dsh_client  # noqa: E402
import httpx  # noqa: E402
from test_dchuman1 import BOT  # noqa: E402
from test_g3_b1_xl_channel import CHAT, LINE_OWNER, HIS_ID, TOKEN, Base, line_chan  # noqa: E402
from test_g3b2_turn import PLAIN_FINISH  # noqa: E402
from test_integ_i1a_pet import DATA_URL, FakeHost, bubble  # noqa: E402
from test_p2_discord import fake_message  # noqa: E402
from test_p4_discord import CDN, CDNWire  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def real_hooks(db):
    """app.discord_start 交給 Gateway 的那一份 hooks。"""
    got = {}
    with mock.patch.dict(app.DISCORD, {"task": None, "db": db, "http": None, "app": None,
                                       "channels": {"line": line_chan(), "discord": None}}), \
            mock.patch.object(gw, "tasks", side_effect=lambda *a, hooks=None, **k: got.update(hooks) or []):
        app.discord_start()
    return got


def attached(content, *files, message_id="5001"):
    message = fake_message(content, author=HIS_ID, channel=CHAT, message_id=message_id)
    message.attachments = [types.SimpleNamespace(
        id=i + 1, url=f"{CDN}/{name}", proxy_url=f"{CDN}/{name}", filename=name, size=size, content_type=mime,
        duration=duration, flags=types.SimpleNamespace(voice=duration is not None, value=0))
        for i, (name, mime, size, duration) in enumerate(files)]
    return message


class Entry(Base):
    """真的 Gateway＋真的 hooks＋真的 TurnFlow 和交件匣；假大腦、假 CDN。"""

    def setUp(self):
        super().setUp()
        transport.link(self.db, LINE_OWNER, "discord", HIS_ID)
        env = mock.patch.dict(os.environ, {"LINE_MEDIA_DIR": os.path.join(self.tmp.name, "media")})
        env.start()
        self.addCleanup(env.stop)
        app.clear_media(LINE_OWNER)
        self.addCleanup(app.clear_media, LINE_OWNER)
        self.wire = CDNWire({})
        live = mock.patch.dict(app.DISCORD, {"db": self.db})
        live.start()
        self.addCleanup(live.stop)

        async def xl_send(http, channel, job, text, **kw):
            return await self.send(job, text, **kw)
        hooks = {**real_hooks(self.db), "xl_send": xl_send, "xl_host": xl_channel.LocalHost(self.host),
                 "hold": self.hold}
        channels = {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")}
        self.gateway = gw.Gateway(self.db, channels, app.enqueue, None, hooks=hooks)
        self.gateway.bot_id = int(BOT)
        self.gateway.typing = lambda *a, **k: None
        self.xl = self.gateway.xl
        self.xl.inbox = Path(self.tmp.name) / "inbox"
        self.xl.outbox = None
        self.host.turn = xl_turn.TurnFlow(db=self.db, finish=PLAIN_FINISH, after_answer=xl_after.Writer(self.db))
        self.seen = []
        answer = self.brain.run

        def run(turn):
            self.seen.append(dict(turn))
            return answer(turn)
        self.brain.run = run

    def take(self, *messages):
        async def go():
            async with self.wire.client() as http:
                self.gateway.http = http
                for message in messages:
                    await self.gateway.on_message(message)
                while self.gateway.background:
                    await asyncio.gather(*list(self.gateway.background))
                while self.host.process_one():
                    pass
                while await self.xl.pump_once(0):
                    pass
                while self.gateway.background:
                    await asyncio.gather(*list(self.gateway.background))
                self.gateway.http = None
        asyncio.run(go())

    def after(self, webui=None, only=("shared",)):
        """bridge 那邊補做回完之後的事（只跑 only 這幾步）。"""
        steps = {k: v for k, v in app.xl_after_steps(self.db, webui).items() if k in only}

        async def go():
            return await xl_after.drain_once(self.db, steps)
        return asyncio.run(go())


# ---------- 截圖筆記 ----------
class ShotNotes(Entry):
    def setUp(self):
        super().setUp()
        self.standby = False
        self.shots = os.path.join(self.tmp.name, "ownlife-shots")
        for p in (mock.patch.object(OL, "ENABLED", True), mock.patch.object(OL, "OWNER", lambda: LINE_OWNER),
                  mock.patch.object(OL, "SHOT_DIR", self.shots),
                  mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: self.standby)):
            p.start()
            self.addCleanup(p.stop)
        OL.init(self.db)
        OL._shots_init(self.db)
        self.chat = xl_after.chat_of(self.db, app.home("discord"), LINE_OWNER, create=True)  # 正式跑時 archive 那一步先開
        self.wire.files["shot.png"] = (200, PNG, "image/png")

    def kept(self):
        return [tuple(r) for r in self.db.execute("SELECT name, rid, status FROM ownlife_shots ORDER BY id")]

    def test_discord_screenshot_becomes_her_note_after_the_answer(self):
        self.take(attached("你看這張", ("shot.png", "image/png", len(PNG), None)))
        self.assertEqual(self.send.texts(), ["好喔"])
        (name, rid, status), = self.kept()
        self.assertEqual((name, status), ("shot.png", "held"))
        self.assertEqual(rid, self.db.execute("SELECT rid FROM xl_after").fetchone()[0])  # 同一輪的編號
        social_look.save_note(self.db, LINE_OWNER, "他傳了一張截圖，看起來很期待週末", datetime.datetime.now(), title="他傳的截圖",
                              source="owner_shared")  # 她在那一輪自己用 look_note 記的
        self.assertEqual(self.after(), {"done": 1})
        (chat, note, status), = [tuple(r) for r in self.db.execute(
            "SELECT s.chat_id, n.note, s.status FROM ownlife_shots s JOIN ownlife_notes n ON n.id=s.note_id")]
        self.assertEqual((note, status), ("他傳了一張截圖，看起來很期待週末", "noted"))
        self.assertEqual(chat, self.chat)  # 對話編號有補上（過期刪圖要查得到那輪）

    def test_picture_first_then_the_question(self):
        """只傳圖沒說明（先收著）→ 下一句才交給大腦：圖一樣留得到。"""
        self.take(attached("", ("shot.png", "image/png", len(PNG), None)))
        self.assertEqual(self.kept(), [])
        self.take(fake_message("這張好笑嗎", author=HIS_ID, channel=CHAT, message_id="5002"))
        self.assertEqual([h[0] for h in self.kept()], ["shot.png"])

    def test_switch_off_and_standby_do_not_store(self):
        line_inner.set_setting(self.db, LINE_OWNER, OL.PREFIX + "shot_on", "off")
        self.take(attached("你看", ("shot.png", "image/png", len(PNG), None)))
        line_inner.set_setting(self.db, LINE_OWNER, OL.PREFIX + "shot_on", "on")
        self.standby = True
        self.take(attached("你看", ("shot.png", "image/png", len(PNG), None), message_id="5002"))
        self.assertEqual(self.send.texts(), ["好喔", "好喔"])
        self.assertEqual(self.kept(), [])
        self.assertFalse(os.path.isdir(self.shots) and os.listdir(self.shots))

    def test_a_broken_store_never_blocks_the_answer(self):
        with mock.patch.object(OL, "hold_shots", side_effect=RuntimeError("x")):
            self.take(attached("你看", ("shot.png", "image/png", len(PNG), None)))
        self.assertEqual(self.send.texts(), ["好喔"])
    def test_picture_he_pastes_to_the_pet_is_kept_but_auto_screens_are_not(self):
        """桌寵：dsh-pet 對話框貼的圖留一份；每句自動附的畫面不留（不是他傳給她的）。"""
        xl_pet.reset()
        self.addCleanup(xl_pet.reset)
        inbox = mock.patch.object(xl_pet, "INBOX", Path(self.tmp.name) / "pet-inbox")
        inbox.start()
        self.addCleanup(inbox.stop)
        with mock.patch.object(xl_pet, "new_id", side_effect=["p1", "p2"]):
            for rid, sent in (("xlh-pet-p1", False), ("xlh-pet-p2", True)):
                host = FakeHost([[bubble(rid, 0, 1, "看到了")]])
                asyncio.run(app.pet_reply(self.db, host, LINE_OWNER, "這張", images=[DATA_URL], sent=sent))
        self.assertEqual(self.kept(), [("pet-1.png", "xlh-pet-p2", "held")])


# ---------- 桌寵跟著動 ----------
class PetMoves(Entry):
    def setUp(self):
        super().setUp()
        from test_pet_self_act import P, anims, live  # noqa: PLC0415 - 真的 PetRuntime＋假 dsh-pet
        self.rt, _ = live()
        self.rt.owner, self.anims = (lambda: LINE_OWNER), (lambda: anims(self.rt))
        for name in ("self_act", "self_line"):
            P.set_option(self.rt.db, LINE_OWNER, name, "on")
        pet = mock.patch.dict(app.PET, {"runtime": self.rt, "chats": set()})
        pet.start()
        self.addCleanup(pet.stop)
        import line_pet_act  # noqa: PLC0415
        self.word = next(iter(line_pet_act.allowed(time.time())))
        self.reply = f"好啊走吧\n〔動作：{self.word}〕"

    def take(self, *messages):
        async def settle():
            while app.PET["chats"]:
                await asyncio.gather(*list(app.PET["chats"]))
        pump = self.xl.pump_once

        async def pump_once(wait):
            got = await pump(wait)
            await settle()
            return got
        self.xl.pump_once = pump_once
        super().take(*messages)

    def say(self, text, message_id="5001"):
        self.take(fake_message(text, author=HIS_ID, channel=CHAT, message_id=message_id))

    def test_pet_moves_with_her_discord_line_and_he_never_sees_the_mark(self):
        self.say("出門囉")
        self.assertIn("〔動作：名稱〕", self.seen[0]["prompt"])
        self.assertEqual(self.send.texts(), ["好啊走吧"])
        self.assertEqual(len(self.anims()), 1)
        row = self.db.execute("SELECT answer FROM xl_after").fetchone()[0]
        self.assertEqual(row, "好啊走吧")  # 封存也沒有標記
        self.say("再來", "5002")  # 同一個會話不重複那段附註
        self.assertNotIn("〔動作：名稱〕", self.seen[1]["prompt"].split("出門囉")[-1])

    def test_gaming_away_or_switched_off_stays_still(self):
        for n, change in enumerate((lambda: setattr(self.rt.tracker, "reason", "fullscreen"),
                                    lambda: setattr(self.rt.tracker, "state", "away"))):
            self.rt.tracker.state, self.rt.tracker.reason = "active", ""
            change()
            self.say("出門囉", str(5001 + n))
            self.assertNotIn("〔動作：名稱〕", self.seen[-1]["prompt"])
        self.assertEqual(self.send.texts(), ["好啊走吧"] * 2)
        self.assertEqual(self.anims(), [])

    def test_words_that_only_look_like_a_mark_stay(self):
        self.reply = "菜單：（動作：深蹲）三組，【動作：硬舉】兩組，[移動：到隔壁教室]"
        self.say("幫我排菜單")
        self.assertEqual(self.send.texts(), [self.reply])
        self.assertEqual(self.anims(), [])

    def test_leaving_said_on_discord_reaches_the_pet(self):
        """他在 Discord 說要離開、回來了，桌寵的狀態跟著變：由她聽懂（聊完整理），不看字；說法不限那幾句。"""
        import xl_quick  # noqa: PLC0415
        import xl_sort  # noqa: PLC0415
        for n, (said, kind, mode) in enumerate((("我離開一下", "他離開", "away"), ("我回來了", "他回來", "here"),
                                                ("我出門啦掰", "他離開", "away"), ("到家了", "他回來", "here"),
                                                ("昨天出門的時候下雨", "", "here"))):  # 只是提到出門：維持原樣
            rows = [{"k": kind, "t": said, "q": said, "who": "他"}] if kind else []
            answer = {"message": {"content": json.dumps({"rows": rows}, ensure_ascii=False)}}
            self.say(said, str(5001 + n))
            with mock.patch.object(xl_sort, "HIM", self.rt.him), \
                    mock.patch.object(xl_quick, "ask_quick", mock.AsyncMock(return_value=answer)):
                self.after(webui=mock.Mock(context=None), only=("mind",))
            self.assertEqual(self.rt.tracker.manual_view(self.rt.clock())["mode"], mode, said)

    def test_pet_chat_gets_her_pick_back(self):
        xl_pet.reset()
        self.addCleanup(xl_pet.reset)
        host, acts = xl_channel.LocalHost(self.host), {"note": "〔動作：名稱〕", "picked": None}

        async def go():
            task = asyncio.create_task(app.pet_reply(self.db, host, LINE_OWNER, "動一下", acts=acts))
            while not task.done():
                await asyncio.to_thread(self.host.process_one)
                await asyncio.sleep(0.01)
            return await task
        self.assertEqual(asyncio.run(go()), "好啊走吧")
        self.assertTrue(acts["picked"]["anim"])


# ---------- 剛聊過的讓她知道 ----------
class JustTalked(Entry):
    POINT = "原來拉坯要先把土定在正中間"

    def setUp(self):
        super().setUp()
        self.standby = False
        for p in (mock.patch.object(OL, "ENABLED", True),
                  mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: self.standby)):
            p.start()
            self.addCleanup(p.stop)
        self.host.life_owner = LINE_OWNER
        OL.init(self.hostdb)  # 生活筆記由 xl-host 的連線讀（正式環境兩邊是同一個檔）
        now = time.time()
        with self.hostdb:
            self.hostdb.execute(
                "INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                "VALUES (?, 'https://example.com/a', '拉坯力道從哪來', 'web', '', ?, '拉坯手法', 'her', 1, ?)",
                (time.strftime("%Y-%m-%d", time.localtime(now)), self.POINT + "。", now - 60))

    def say(self, text, message_id):
        self.take(fake_message(text, author=HIS_ID, channel=CHAT, message_id=message_id))
        return self.seen[-1]["prompt"]

    def mentions(self):
        OL._mention_init(self.hostdb)
        return self.hostdb.execute("SELECT COUNT(*) FROM ownlife_mentions").fetchone()[0]

    def test_note_she_just_told_him_is_marked_next_turn(self):
        self.reply = "我今天看到拉坯手法那篇，說要先把土定中心"
        self.assertIn(self.POINT, self.say("在幹嘛", "5001"))
        self.assertEqual(self.mentions(), 1)
        self.assertEqual(self.send.texts(), [self.reply])  # 她講的話不改
        second = self.say("哈哈", "5002")
        self.assertIn("剛跟他聊過（他都聽你講過了）：拉坯手法", second)
        self.say("再講一次拉坯那篇", "5003")
        self.assertEqual(self.send.texts()[-1], self.reply)  # 再講一次也照送（不擋）

    def test_not_mentioned_or_standby_records_nothing(self):
        self.reply = "在想晚餐吃什麼"
        self.say("在幹嘛", "5001")
        self.standby = True
        self.reply = "我今天看到拉坯手法那篇"
        self.say("在幹嘛呢", "5002")
        self.assertEqual(self.mentions(), 0)
        self.assertEqual(len(self.host.own_carried), 0)


# ---------- 語音聽不清楚，她自己說 ----------
class VoiceNotHeard(Entry):
    def setUp(self):
        super().setUp()
        self.heard = []
        self.wire.files["voice-message.ogg"] = (200, b"OggS-opus", "audio/ogg")

        async def asr(data, **kw):
            self.calls += 1
            return self.heard.pop(0) if self.heard else None

        def convert(source, target):
            Path(target).write_bytes(b"m4a")
            return True
        self.calls = 0

        async def same(webui, text):
            return text
        fish = types.SimpleNamespace(ready=lambda: True, asr=asr)
        for p in (mock.patch.dict(app.FISH, {"client": fish, "plan": lambda: {"asr_on": "on"}}),
                  mock.patch.dict(app.DISCORD, {"webui": object()}),
                  mock.patch.object(app.line_voice, "file_to_m4a", convert),
                  mock.patch.object(app, "polish_transcript", same)):
            p.start()
            self.addCleanup(p.stop)

    def voice(self, caption=""):
        self.take(attached(caption, ("voice-message.ogg", "audio/ogg", 9, 2.0)))

    def test_fish_fails_twice_she_asks_in_her_own_words(self):
        self.reply = "欸剛剛那段糊掉了，再說一次？"
        self.voice()
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.send.texts(), [self.reply])  # 不是寫死的那句，也不是沒回應
        prompt = self.seen[0]["prompt"]
        self.assertIn(app.VOICE_UNHEARD_NOTE, prompt)
        self.assertIn("（傳了一段語音訊息，沒有轉出文字）", prompt)
        kept = self.db.execute("SELECT prompt FROM xl_after").fetchone()[0]
        self.assertNotIn("不要猜內容", kept)  # 附註只給這一輪看，不存成他說的話

    def test_second_try_works_like_a_normal_voice_message(self):
        self.heard = [None, {"text": "明天八點開會"}]
        self.voice()
        self.assertIn("明天八點開會", self.seen[0]["prompt"])
        self.assertNotIn("【語音】", self.seen[0]["prompt"])

    def test_silence_is_not_paid_twice(self):
        self.heard = [{"text": ""}, {"text": "不該問第二次"}]
        self.voice()
        self.assertEqual(self.calls, 1)
        self.assertIn(app.VOICE_UNHEARD_NOTE, self.seen[0]["prompt"])

    def test_local_backup_can_be_plugged_in(self):
        self.assertIsNone(app.LOCAL_ASR)  # 預設沒有（要不要下載模型由使用者選）

        async def local(path, mime):
            return "本機聽到的"
        with mock.patch.object(app, "LOCAL_ASR", local):
            self.voice()
        self.assertIn("本機聽到的", self.seen[0]["prompt"])

    def test_unheard_voice_authorizes_nothing(self):
        import line_authz  # noqa: PLC0415
        raws, begin = [], line_authz.begin_turn

        def spy(db, sender, raw, source, *a, **kw):
            raws.append((raw, source))
            return begin(db, sender, raw, source, *a, **kw)
        with mock.patch.object(line_authz, "begin_turn", spy):
            self.voice()
        self.assertEqual(raws, [("", "voice")])

# ---------- 最後一輪：Discord 的指令（模型卡只說實話；語音開關；/pc） ----------
MAIN_MODEL = "claude-main-from-profile"  # 假 DSH 的 GET /profiles 裡 main 那一份（ProfileSpec.public() 的形狀）
PROFILES = {"ok": True, "profiles": {"main": {"name": "main", "model": MAIN_MODEL, "effort": "high"},
                                     "limited": {"name": "limited", "model": "claude-limited", "effort": "low"}}}


class DiscordCommand(Entry):
    """Discord #夥伴 的一則指令：真的 Gateway.on_message → 真的 app.enqueue 排進 jobs → app.process（worker 做的那一步）。
    DSH 用真的 dsh.Dsh，只把 HTTP 換成假的（GET /profiles 回 PROFILES）；不連任何服務。"""

    def setUp(self):
        super().setUp()
        self.dsh_calls = []

    def run_command(self, text, message_id):
        self.take(fake_message(text, author=HIS_ID, channel=CHAT, message_id=message_id))
        row = self.db.execute("SELECT rowid AS rid, * FROM jobs WHERE channel='discord' AND event_id=?",
                              (f"m{message_id}",)).fetchone()
        self.assertIsNotNone(row, text)
        self.assertEqual(row["status"], "queued", text)  # 指令不交大腦，排給舊 worker
        job = app.ui_discord.unwrap_job(row)
        channel = app.Channel("discord", "", TOKEN, "", "")
        webui = types.SimpleNamespace(model="bridge-default-model")

        def wire(request):
            self.dsh_calls.append((request.method, request.url.path))
            if request.method == "GET" and request.url.path == "/profiles":
                return httpx.Response(200, json=PROFILES)
            if request.method == "GET" and request.url.path == "/config":  # 舊的選單讀的模型目錄：xxx 在裡面
                return httpx.Response(200, json={"model": "dsh-x", "models": [{"id": "xxx"}, {"id": "claude-x"}]})
            return httpx.Response(404, json={"ok": False})

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http:
                fake = dsh_client.Dsh(http, "http://127.0.0.1:9", token="fake-token-for-tests-" + "0" * 20)
                return await app.process(self.db, None, webui, fake, channel, job, "私人助理・Discord")
        return asyncio.run(go())

    def rows(self, table):
        return self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


class ModelCardTellsTruth(DiscordCommand):
    """/model、/models、推理強度都是「她的大腦」卡，按了真的換；狀態欄的「她現在用的模型」
    照工作引擎回報的那一份說，讀不到就說讀不到。舊的 model_preferences／reasoning_preferences 不寫。"""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": os.path.join(folder.name, "options.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_model_commands_change_her_brain_not_the_old_tables(self):
        for index, (text, expect) in enumerate((("/model xxx", "不在可以選的模型裡"), ("/models", "Claude Haiku 5.5・思考程度高"),
                                                ("/model claude-sonnet-5-6", "Claude Sonnet 5.6・思考程度高"),
                                                ("/reasoning low", "Claude Sonnet 5.6・思考程度低"),
                                                ("/model -", "Claude Haiku 5.5・思考程度高"))):
            answer = str(self.run_command(text, f"60{index}"))
            self.assertIn(expect, answer, text)
            self.assertNotIn("bridge-default-model", answer, text)
        self.assertEqual((self.rows("model_preferences"), self.rows("reasoning_preferences")), (0, 0))
        self.assertIn(("GET", "/profiles"), self.dsh_calls)

    def test_unreadable_profile_says_so_instead_of_guessing(self):
        async def down(*a, **k):
            return None
        with mock.patch.object(dsh_client.Dsh, "profile", down):
            line = app.brain_model_line(*(asyncio.run(app.brain_profile(
                dsh_client.Dsh(None, "http://127.0.0.1:9", token="x" * 40))) or (None, None)))
        self.assertIn("讀不到", line)

    def test_settings_page_says_the_same_and_old_ops_write_nothing(self):
        async def main_profile(self, name="main"):
            return PROFILES["profiles"][name]
        with mock.patch.object(dsh_client.Dsh, "profile", main_profile):
            hooks = app.panel_hooks(self.db, types.SimpleNamespace(model="bridge-default-model"),
                                    dsh_client.Dsh(None, "http://127.0.0.1:9", token="fake-token-for-tests-" + "0" * 20))
            self.assertNotIn("set_model", hooks)
            self.assertNotIn("set_reasoning", hooks)
            brain = asyncio.run(hooks["brain"](LINE_OWNER))
            self.assertTrue(brain["line"].startswith(f"她現在用的模型：{MAIN_MODEL}"))
            self.assertEqual(brain["model"], "claude-haiku-5-5")
            for op in ("model", "effort"):
                said = asyncio.run(app.line_web_panel.act(self.db, None, LINE_OWNER, {"op": op, "value": "deepseek-flash"},
                                                          hooks))
                self.assertNotIn("之後用", said)
            self.assertEqual((self.rows("model_preferences"), self.rows("reasoning_preferences")), (0, 0))
            status = app.discord_status_text(self.db, LINE_OWNER, asyncio.run(app.brain_profile(
                dsh_client.Dsh(None, "http://127.0.0.1:9", token="fake-token-for-tests-" + "0" * 20))))
            self.assertIn(f"模型：{MAIN_MODEL}", status)

class DiscordVoiceAndPc(DiscordCommand):
    """對照表上沒有 Discord 專屬測試的兩項：#夥伴 打語音開關指令、打 /pc。"""

    def sender(self, message_id):
        row = self.db.execute("SELECT * FROM jobs WHERE channel='discord' AND event_id=?", (f"m{message_id}",)).fetchone()
        return app.ui_discord.unwrap_job(row)["sender"]

    def test_voice_switch_from_discord(self):
        home = app.home("discord")
        with mock.patch.dict(app.VOICE, {"engine": object()}):
            for index, (text, mode, said) in enumerate((("/語音 開", "on", "語音可以用了"),
                                                         ("/voice auto", "auto", "由她決定"),
                                                         ("/語音 關", "off", "語音關了，只回文字"))):
                mid = f"70{index}"
                answer = self.run_command(text, mid)
                self.assertIn(said, answer, text)
                self.assertEqual(line_voice.mode(self.db, home, self.sender(mid)), mode, text)
            answer = self.run_command("/語音", "709")  # 只問現況：不改
        self.assertIn("語音回覆現在是：關", answer)
        self.assertEqual(self.dsh_calls, [])  # 語音指令不經大腦或工作引擎

    def test_pc_from_discord_gives_the_guidance_without_the_brain(self):
        # run_command 的 webui 只有 model 一個屬性：要是往下交給聊天或工作，會當場 AttributeError
        for index, text in enumerate(("/pc", "/pc 打開記事本", "/pc-control")):
            self.assertEqual(self.run_command(text, f"72{index}"), app.PC_GUIDANCE, text)
        self.assertEqual(self.dsh_calls, [])  # 也沒有叫工作引擎（DSH）
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs WHERE channel='discord'").fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()

"""從手機的角度走一遍，對的是真的電腦端——傳檔給她、拿她送的檔、聽她的語音、網址卡、地圖。

門口、加解密、收件匣、檔案倉、附件流程（app.discord_xl_media，和 Discord 同一支）、xl-host 都是真的；腦、合成語音、外面的網站是假的。"""
import asyncio
import base64
import hashlib
import os
import sys
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import app_links  # noqa: E402
import app_store  # noqa: E402
import discord_media  # noqa: E402
import line_chart  # noqa: E402
import line_menu  # noqa: E402
import line_ownlife  # noqa: E402
import line_schedule  # noqa: E402
import line_voice  # noqa: E402
import mylog_mcp  # noqa: E402
import notify_route  # noqa: E402
import proactive_voice  # noqa: E402
import transport  # noqa: E402
import xl_app_live  # noqa: E402
import xl_app_run  # noqa: E402
import xl_app_say  # noqa: E402
import xl_channel  # noqa: E402
import xl_voice  # noqa: E402
import webread_mcp  # noqa: E402
from tests.app1_phone import PART  # noqa: E402
from tests.test_app1_run import OWNER  # noqa: E402
from tests.test_app2_live import PhoneLive  # noqa: E402
from tests.test_app2b2_ours import png  # noqa: E402
from tests.test_webread_mcp import FakeWeb  # noqa: E402


class Third(PhoneLive):
    def setUp(self):
        super().setUp()
        self.folder = Path(self.tmp.name)
        patch = mock.patch.dict(os.environ, {"LINE_MEDIA_DIR": str(self.folder / "media-pending"),
                                             "LINE_OWNLIFE_SHOT_DIR": str(self.folder / "shots"),
                                             "DSH_OUTBOX_DIR": str(self.folder / "outbox")})
        patch.start()
        self.addCleanup(patch.stop)
        for patch in (mock.patch.object(line_ownlife, "SHOT_DIR", str(self.folder / "shots")),
                      mock.patch.object(line_ownlife, "OWNER", lambda: OWNER), mock.patch.object(line_ownlife, "ENABLED", True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(app.PENDING_MEDIA.clear)
        app.PENDING_MEDIA.clear()
        old = dict(app.DISCORD)
        self.addCleanup(app.DISCORD.update, old)
        app.DISCORD.update(db=self.db, webui=None)

    def hooks(self):
        ours = app.app_hooks(self.db, None, self.channels)
        return {**super().hooks(), **{name: ours[name] for name in ("media", "pending", "shots", "outbox")}}

    async def opened(self):
        live = await super().opened()
        live.channel.inbox = self.folder / "host-inbox"
        return live

    def her(self):
        return [item for item in self.phone.saved.values() if item["role"] == "her" and item["room"] == "chat"]

    def files(self):
        return [file for item in self.her() for file in item["files"]]


class HisFilesTests(Third):
    async def test_a_picture_with_a_line_goes_through_the_discord_attachment_path(self):
        live = await self.opened()
        self.reply = "這隻貓好胖"
        picture, book = png(30, 20), os.urandom(PART + 9)
        files = [await self.phone.upload("胖胖的貓.png", picture, "image/png", "image"),
                 await self.phone.upload("../../帳本.pdf", book, "application/pdf")]
        with mock.patch.object(discord_media, "download", side_effect=AssertionError("不該上網拿")):
            ident = await self.say("牠是不是胖了", files=[file["id"] for file in files])
        turn = self.asked[0]
        self.assertIn("牠是不是胖了", str(turn))
        paths = [path for path in (self.folder / "host-inbox").rglob("*") if path.is_file()]
        self.assertEqual(sorted(path.read_bytes() for path in paths), sorted([picture, book]))
        self.assertEqual({file["name"] for file in files}, {"胖胖的貓.png", "帳本.pdf"})
        mine = self.phone.saved["self:" + ident]
        self.assertEqual((mine["text"], mine["files"]), ("牠是不是胖了", files))
        self.assertIn("這隻貓好胖", [item["text"] for item in self.her()])
        self.assertEqual(self.status(ident), "done")
        # 她會記得看過：圖留了一份給回完話那一步；手機也還看得到自己傳的
        self.assertEqual(self.db.execute("SELECT count(*) FROM ownlife_shots").fetchone()[0], 1)
        self.assertEqual(await self.phone.download(files[0]), picture)
        self.assertEqual(os.listdir(self.folder / "media-pending"), [])
        self.assertTrue({"upload", "files"} <= set(live.app.caps()))

    async def test_only_a_picture_waits_for_his_next_line_like_discord(self):
        await self.opened()
        file = await self.phone.upload("a.png", png(30, 20), "image/png", "image")
        await self.say("", files=[file["id"]])
        self.assertEqual(self.asked, [])
        self.assertTrue(self.her()[-1]["text"].startswith("已收到 1 個附件：a.png"))
        await self.say("這張好看嗎")
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(len(list((self.folder / "host-inbox").rglob("*a.png"))), 1)

    async def test_the_same_line_again_is_one_turn(self):
        await self.opened()
        file = await self.phone.upload("a.png", png(30, 20), "image/png", "image")
        ident = await self.say("看", files=[file["id"]])
        status, body = await self.phone.call("messages", id=ident, text="看", files=[file["id"]])
        await self.settle()
        self.assertEqual((status, body["duplicate"], len(self.asked)), (200, True, 1))

    async def test_a_file_that_vanished_says_so_without_naming_discord(self):
        live = await self.opened()
        file = await self.phone.upload("a.png", png(30, 20), "image/png", "image")
        taken = live.app.store.take([file["id"]])
        os.remove(live.store.path(file["id"]))
        with mock.patch.object(live.app.store, "take", lambda _ids: taken):
            await self.say("看", files=[file["id"]])
        self.assertEqual(self.her()[-1]["text"], app.APP_FILE_GONE)
        self.assertEqual(self.asked, [])

    async def test_pasted_long_text_is_read_as_his_words(self):
        await self.opened()
        file = await self.phone.upload("message.txt", "很長的貼上內容".encode(), "text/plain")
        await self.say("你看", files=[file["id"]])
        self.assertIn("很長的貼上內容", str(self.asked[0]))


class HerFilesTests(Third):
    def setUp(self):
        super().setUp()
        (self.folder / "charts").mkdir()
        patch = mock.patch.object(line_chart, "FOLDER", self.folder / "charts")
        patch.start()
        self.addCleanup(patch.stop)

    def chart(self, token="a" * 24):
        (self.folder / "charts" / f"{token}.png").write_bytes(png(40, 30))
        return f"local/chart/{token}.png"

    async def drawn(self, text):
        """notify_route.media 的假畫圖：第一個畫得出來，其他畫不出來。"""
        return xl_app_say.plain(text)[0], [transport.Attachment("image", self.chart())]

    async def test_files_she_puts_in_the_folder_arrive(self):
        live = await self.opened()
        live.channel.scene = True   # 她看到的附註裡有放檔案的資料夾

        def think(turn):
            self.asked.append(turn)
            folder = next(path for path in (self.folder / "outbox").iterdir() if path.is_dir())
            (folder / "報告.pdf").write_bytes(b"%PDF" + b"x" * PART)
            (folder / "筆記.txt").write_text("筆記", encoding="utf-8")
            (folder / "壞東西.exe").write_bytes(b"MZ")
            return "做好了，兩個檔都給你"
        self.think = think
        self.brain.fn = think
        await self.say("幫我整理成檔案")
        asked = str(self.asked[0])   # 她知道從哪裡來、檔案放哪一個資料夾
        self.assertIn("這輪從 手機 App 來", asked)
        self.assertRegex(asked, r"【回傳檔案】[0-9a-f]{8}")
        self.assertEqual([(file["name"], file["kind"]) for file in self.files()], [("報告.pdf", "file"), ("筆記.txt", "file")])
        self.assertEqual(await self.phone.download(self.files()[0]), b"%PDF" + b"x" * PART)
        self.assertEqual([item["text"] for item in self.her()], ["做好了，兩個檔都給你", ""])

    async def test_an_old_phone_still_gets_the_old_line(self):
        await self.opened()
        self.phone.can = [each for each in self.phone.can if each not in ("file", "image", "chart", "voice")]
        await self.phone.poll()
        await self.live.send({"event_id": "e1", "key": "k1", "reply": "app", "received_at": 0}, "給你", files=[
            {"name": "a.txt", "mime": "text/plain", "data": b"a"}])
        await self.phone.poll()
        self.assertEqual([item["text"] for item in self.her()], ["給你", "還有 1 個檔案，這版 App 還收不了。"])

    async def test_the_same_bubble_again_keeps_one_copy(self):
        live = await self.opened()
        for _ in range(2):
            await live.send({"event_id": "e1", "key": "k1", "reply": "app", "received_at": 0}, "給你", files=[
                {"name": "a.txt", "mime": "text/plain", "data": b"a"}])
        await self.phone.poll()
        self.assertEqual((len(self.her()), len(self.files())), (2, 1))
        self.assertEqual(self.db.execute("SELECT count(*) FROM app_blobs").fetchone()[0], 1)

    async def test_a_long_answer_brings_the_whole_text_as_a_file(self):
        live = await self.opened()
        long = "\n\n".join(f"第 {n} 段。" + "很長的內容" * 60 for n in range(120))
        await live.send({"event_id": "e1", "key": "k1", "reply": "app", "received_at": 0}, long)
        await self.phone.poll()
        self.assertEqual([file["name"] for file in self.files()], ["answer.md"])
        self.assertEqual((await self.phone.download(self.files()[0])).decode().strip(), long)
        await live.send({"event_id": "e2", "key": "k2", "reply": "app", "received_at": 0}, "一般長度的話。" * 40)
        await self.phone.poll()
        self.assertEqual(len(self.files()), 1)

    async def test_a_long_chat_answer_brings_the_whole_text_once(self):
        """一般聊天：xl-host 先拆成好幾則，每一則都不長，整段還是要附一次。"""
        await self.opened()
        key = "sk-ant-" + "a1B2" * 12
        self.reply = "開頭 " + key + "\n\n" + "很長的內容" * 6000
        await self.say("寫一篇很長的")
        said = [item for item in self.her() if item["text"]]
        self.assertGreater(len(said), 10)
        self.assertEqual([file["name"] for file in self.files()], ["answer.md"])
        whole = (await self.phone.download(self.files()[0])).decode()
        self.assertEqual(whole.count("很長的內容"), 6000)
        self.assertNotIn(key, whole)

    async def test_an_ordinary_answer_in_a_few_bubbles_brings_no_file(self):
        await self.opened()
        self.reply = "第一句\n\n第二句\n\n" + "還好的長度" * 900
        await self.say("講一下")
        self.assertGreater(len([item for item in self.her() if item["text"]]), 2)
        self.assertEqual(self.files(), [])

    async def test_a_deep_report_brings_its_file(self):
        await self.opened()
        channel = self.live._channel()
        job = {"event_id": "deep-1", "sender": OWNER, "prompt": "/deep x", "reply": "app", "received_at": 0}
        for _ in range(2):  # 沒收到確認又送一次
            self.assertTrue(await app.send(None, channel, job, transport.DeepAnswer("查到了三件事"), "t"))
        await self.phone.poll()
        self.assertEqual([item["text"] for item in self.her()], ["查到了三件事", ""])
        self.assertEqual([file["name"] for file in self.files()], ["deep-research.md"])

    async def test_a_command_answer_brings_its_chart(self):
        await self.opened()
        answer = app.Suggested("這週的走勢")
        answer.charts = (self.chart(), "local/chart/gone.png")
        job = {"event_id": "c1", "sender": OWNER, "prompt": "/x", "reply": "app", "received_at": 0, "status": "x"}
        self.assertEqual(await app.deliver(self.db, None, self.live._channel(), job, answer, "t", None, "done"), "done")
        await self.phone.poll()
        self.assertEqual([(file["kind"], file["w"], file["h"]) for file in self.files()], [("chart", 40, 30)])
        self.assertEqual(self.her()[-1]["text"], "有 1 個檔案沒附上。")


    async def test_a_picture_in_what_she_starts_herself(self):
        live = await self.opened()
        with mock.patch.object(notify_route, "media", self.drawn):
            last = xl_app_say.put(self.db, OWNER, "你看\n[[圖片:cat.png]]\n[[圖片:gone.png]]", "", "p1")
            self.assertEqual([item[0] for item in self.box()], ["你看"])   # 字先到
            await self.work()
        await self.phone.poll()
        self.assertEqual([(item["text"], item["kind"], len(item["files"])) for item in self.her()],
                         [("你看", "proactive", 0), ("有 1 個檔案沒附上。", "proactive", 1)])
        self.assertEqual(last, "p1:files")
        self.assertTrue(live.inbox.find(last))

    async def test_marks_in_a_command_answer_are_drawn_too(self):
        live = await self.opened()
        with mock.patch.object(notify_route, "media", self.drawn):
            await live.sink({"event_id": "s1", "sender": OWNER, "reply": "app"}, "看這張 [[圖片:cat.png]]")
        await self.phone.poll()
        self.assertEqual([(item["text"], len(item["files"])) for item in self.her()], [("看這張", 0), ("", 1)])


class Engine:
    """line_voice.Voice 的假的：不連 Fish，把字「念」成一個本機檔。"""

    def __init__(self, folder):
        self.folder, self.said, self.fail = folder, [], False

    async def speak(self, text):
        self.said.append(text)
        if self.fail:
            return None
        token = f"{len(self.said):032x}"
        (self.folder / f"{token}.m4a").write_bytes(b"m4a:" + text.encode())
        return f"local/voice/{token}.m4a", 2400


class HerVoiceTests(Third):
    def setUp(self):
        super().setUp()
        (self.folder / "voice").mkdir()
        self.engine = Engine(self.folder / "voice")
        for patch in (mock.patch.object(line_voice, "out_dir", lambda: str(self.folder / "voice")),
                      mock.patch.dict(app.VOICE, engine=self.engine), mock.patch.object(xl_voice, "room_left", lambda *_: True)):
            patch.start()
            self.addCleanup(patch.stop)

    def hooks(self):
        return {**super().hooks(), "voice": app.app_hooks(self.db, None, self.channels)["voice"]}

    async def opened(self):
        live = await super().opened()
        await self.phone.poll()   # 手機一連上就說自己會什麼
        return live

    def pick(self, want):
        """她這一輪叫了 voice_reply（假的腦不會叫工具，把 xl-host 看到的結果放進去）。"""
        patch = mock.patch.object(xl_voice, "picked", lambda *_: want)
        patch.start()
        self.addCleanup(patch.stop)

    async def settle(self):
        await super().settle()
        await asyncio.gather(*self.live.channel.speaking)
        return await self.phone.poll()

    async def test_she_answers_out_loud(self):
        self.reply, live = "晚安，早點睡", await self.opened()
        self.pick(True)
        await self.say("念給我聽")
        self.assertEqual([(item["text"], item["kind"]) for item in self.her()], [("晚安，早點睡", "reply"), ("", "reply")])
        file = self.files()[0]
        self.assertEqual((file["kind"], file["mime"], file["secs"]), ("voice", "audio/mp4", 2))
        self.assertEqual(await self.phone.download(file), "m4a:晚安，早點睡".encode())
        self.assertIn("voice", live.app.caps())

    async def test_she_decides(self):
        await self.opened()
        for want in (None, False):
            self.pick(want)
            await self.say("今天好累")
        self.assertEqual((self.engine.said, self.files()), ([], []))

    async def test_the_settings_page_switch_and_quota_are_the_same_ones(self):
        await self.opened()
        self.pick(True)
        with mock.patch.object(xl_voice, "allowed", lambda *_: False):
            await self.say("念給我聽")
        self.assertEqual(self.engine.said, [])

    async def test_the_same_turn_again_is_not_read_twice(self):
        live = await self.opened()
        for _ in range(2):
            self.assertTrue(await live.aloud({"event_id": "e1", "sender": OWNER, "reply": "app"}, "晚安"))
        await self.phone.poll()
        self.assertEqual((self.engine.said, len(self.files())), (["晚安"], 1))

    async def test_a_voice_that_failed_is_told_to_her_next_time(self):
        await self.opened()
        self.pick(True)
        self.engine.fail = True
        await self.say("念給我聽")
        self.assertEqual([item["text"] for item in self.her()], ["好喔"])   # 字照到，畫面上不多一句
        self.pick(None)
        await self.say("怎麼沒聲音")
        self.assertIn(xl_voice.NOT_MADE, str(self.asked[-1]))
        await self.say("嗯")
        self.assertNotIn(xl_voice.NOT_MADE, str(self.asked[-1]).split("怎麼沒聲音")[-1])

    async def test_an_old_phone_costs_nothing_and_sees_nothing(self):
        live = await self.opened()
        self.phone.can = [each for each in self.phone.can if each != "voice"]
        await self.phone.poll()
        self.assertFalse(await live.aloud({"event_id": "e1", "sender": OWNER, "reply": "app"}, "晚安"))
        self.assertEqual((self.engine.said, self.box()), ([], []))

    async def test_no_voice_engine_no_promise(self):
        app.VOICE["engine"] = None
        live = await self.opened()
        self.assertNotIn("voice", live.app.caps())
        self.assertIsNone(live.channel.voice)

    async def test_the_listen_button_brings_the_voice(self):
        live = await self.opened()
        channel = live._channel()
        self.addCleanup(app.VOICE_PENDING.clear)
        answer = app.offer_voice(OWNER, app.Suggested("這週的重點"), "這週的重點")
        job = {"event_id": "c1", "sender": OWNER, "prompt": "/x", "reply": "app", "received_at": 0, "status": "x"}
        self.assertEqual(await app.deliver(self.db, None, channel, job, answer, "t", None, "done"), "done")
        await self.phone.poll()
        button = self.her()[-1]["actions"][0]
        self.assertEqual((button["type"], button["label"]), ("command", app.VOICE_LABEL))
        self.assertNotIn(line_menu.VOICE_COMMAND, str(button))
        status, body = await self.phone.call("action", id="11111111-1111-4111-8111-111111111111", token=button["token"])
        self.assertEqual((status, body["ok"]), (200, True), body)
        await self.settle()
        self.assertEqual(self.failed, [])
        self.assertEqual([(file["kind"], file["secs"]) for file in self.files()], [("voice", 2)])
        self.assertEqual(self.engine.said, ["這週的重點"])

    def sched(self):
        sched = line_schedule.Scheduler(self.db, None, None, None, lambda *_: None)
        sched.voice, sched.targets = (lambda: self.engine), lambda *_: ("app",)
        return sched

    async def test_she_starts_with_a_voice(self):
        """平常走的那條：proactive_voice.attach → send_proactive → 收件匣 → sent。"""
        live = await self.opened()
        noon = datetime(2026, 12, 25, 12)
        with mock.patch.object(type(live), "healthy", lambda _self: True), \
                mock.patch.object(notify_route, "preference", lambda *_: notify_route.APP), \
                mock.patch.object(proactive_voice, "gaming", lambda *_: False):
            made = await proactive_voice.attach(self.sched(), self.db, OWNER, "在幹嘛", noon, "reachout", ("app",), want=True)
            sent = await self.sched().send_proactive(OWNER, "在幹嘛", "reachout", allowed=("app",), attachments=made)
            proactive_voice.sent(self.db, OWNER, noon, made, sent)
            await self.work()
            self.assertEqual(proactive_voice.decide(self.db, OWNER, noon, "reachout", ("app",), want=True), (False, "daily"))
        await self.phone.poll()
        self.assertEqual(sent, ("app",))
        self.assertEqual([(item["text"], item["kind"]) for item in self.her()], [("在幹嘛", "proactive"), ("", "proactive")])
        self.assertEqual([file["kind"] for file in self.files()], ["voice"])

    async def test_a_lost_voice_is_not_a_lost_file(self):
        await self.opened()
        gone = transport.Attachment("audio", f"local/voice/{'f' * 32}.m4a", 1000)
        xl_app_say.put(self.db, OWNER, "在幹嘛", "", "p1", (gone,))
        await self.work()
        await self.phone.poll()
        self.assertEqual([item["text"] for item in self.her()], ["在幹嘛"])


def html(title, image="", site="", about="", head=""):
    tags = "".join(f'<meta property="og:{name}" content="{value}">' for name, value in
                   (("title", title), ("image", image), ("site_name", site), ("description", about)) if value)
    return 200, {"Content-Type": "text/html; charset=utf-8"}, f"<html><head>{tags}{head}</head><body><p>字</p></body></html>".encode()


def moved(where):
    return 302, {"Location": where}, b""


class LinkCardTests(Third):
    """網址卡：真的 app_links、webread_mcp；假的只有 DNS 和對外的那條連線。"""
    PICTURE = png(40, 30)
    IPS = {"home.example.com": "192.168.1.1"}   # 名字看起來在外面，其實指向家裡；其他主機都給公網位址

    def setUp(self):
        super().setUp()
        pic = 200, {"Content-Type": "image/png"}, self.PICTURE
        self.web = FakeWeb({
            ("news.example.com", "/cat"): html("一隻貓坐在鋼琴上", "/cat.png", "新聞網", "牠不肯下來。"),
            ("news.example.com", "/cat.png"): pic,
            ("www.instagram.com", "/p/abc/"): html("小明在 Instagram", "https://cdn.example.com/ig.png", "Instagram"),
            ("www.threads.com", "/@a/post/1"): html("小華（@a）", "https://cdn.example.com/ig.png", "Threads"),
            ("cdn.example.com", "/ig.png"): pic,
            ("youtu.be", "/abcdefghijk"): moved("https://www.youtube.com/watch?v=abcdefghijk"),
            ("www.youtube.com", "/watch?v=abcdefghijk"): html("手沖教學", "", "YouTube"),
            ("plain.example.com", "/"): html("", head="<title>只有標題</title>"),
            ("empty.example.com", "/"): html(""),
            ("trick.example.com", "/"): moved("http://192.168.1.1/admin"),
            ("spy.example.com", "/"): html("正常的標題", "http://127.0.0.1:18791/health"),
            ("fake.example.com", "/"): html("圖是假的", "https://empty.example.com/"),
            ("192.168.1.1", "/admin"): html("路由器"), ("127.0.0.1:18791", "/health"): pic, ("home.example.com", "/"): html("家裡"),
        })
        self.looked = []

    def hooks(self):
        return {**super().hooks(), "link_preview": self.look}

    def look(self, url):
        self.looked.append(url)

        def resolve(host, port, *_, **__):
            return [(2, 1, 6, "", (self.IPS.get(host, "93.184.216.34"), port))]
        with mock.patch.object(webread_mcp.socket, "getaddrinfo", resolve), \
                mock.patch.object(webread_mcp, "_connection", self.web.connection):
            return app.app_hooks(self.db, None, self.channels)["link_preview"](url)

    async def opened(self):
        live = await super().opened()
        await self.phone.poll()
        return live

    def cards(self):
        return [item["card"] for item in self.phone.saved.values() if item["type"] == "card_update"]

    async def ask(self, reply):
        self.reply = reply
        await self.say("有什麼好看的")
        await self.work()
        await self.phone.poll()
        return self.cards()

    def blocked(self):
        return [note for note in self.notes if note[0] == "app_link"]

    async def test_a_link_gets_its_title_and_picture(self):
        live = await self.opened()
        card, = await self.ask("你看這篇 https://news.example.com/cat 好好笑")
        self.assertEqual((card["title"], card["footer"], card["sections"][0]["lines"]), ("一隻貓坐在鋼琴上", "新聞網", ["牠不肯下來。"]))
        self.assertEqual(card["sections"][0]["actions"][0]["url"], "https://news.example.com/cat")
        self.assertEqual(await self.phone.download({"id": card["image"], "size": card["image_size"], "sha256": card["image_sha256"]}),
                         self.PICTURE)
        self.assertEqual([item["text"] for item in self.her() if item["type"] == "message"], ["你看這篇 https://news.example.com/cat 好好笑"])
        self.assertIn("link_preview", live.app.caps())

    async def test_ordinary_sites_are_not_blocked(self):
        await self.opened()
        for url, title in (("https://www.instagram.com/p/abc/", "小明在 Instagram"), ("https://www.threads.com/@a/post/1", "小華（@a）"),
                           ("https://youtu.be/abcdefghijk", "手沖教學"), ("https://plain.example.com/", "只有標題")):
            self.assertEqual((await self.ask(f"看這個：{url}。"))[-1]["title"], title, url)
        self.assertEqual(self.blocked(), [])

    async def test_no_title_still_leaves_the_link(self):
        await self.opened()
        for url in ("https://empty.example.com/", "https://gone.example.com/nothing", "https://news.example.com/cat.png"):
            self.assertEqual(await self.ask(f"看 {url}"), [], url)
            self.assertIn(url, self.her()[-1]["text"])

    async def test_nothing_at_home_is_touched(self):
        await self.opened()
        for url in ("http://192.168.1.1/admin", "http://127.0.0.1:18791/health", "http://localhost:18791/health", "http://home.example.com/",
                    "https://trick.example.com/"):
            self.notes.clear()
            self.assertEqual(await self.ask(f"看 {url}"), [], url)
            self.assertEqual(self.blocked(), [("app_link", "inside", "block", "app.link")], url)
            self.assertIn(url, self.her()[-1]["text"])
        self.assertEqual({call["ip"] for call in self.web.calls}, {"93.184.216.34"})

    async def test_a_page_cannot_point_its_picture_at_home(self):
        await self.opened()
        card, = await self.ask("https://spy.example.com/")
        self.assertEqual((card["title"], card["image"]), ("正常的標題", None))
        self.assertEqual({call["ip"] for call in self.web.calls}, {"93.184.216.34"})
        self.assertEqual(len(self.blocked()), 1)

    async def test_a_picture_that_is_not_a_picture_is_left_out(self):
        await self.opened()
        card, = await self.ask("https://fake.example.com/")
        self.assertEqual((card["title"], card["image"]), ("圖是假的", None))

    async def test_the_words_do_not_wait_for_the_site(self):
        live, gate = await self.opened(), threading.Event()
        live.hooks["link_preview"] = lambda url: gate.wait(5) and self.look(url)
        self.assertTrue(await live.send({"event_id": "e1", "key": "k1", "reply": "app", "received_at": 0}, "https://news.example.com/cat"))
        await self.phone.poll()
        self.assertEqual((len(self.her()), self.cards()), (1, []))
        gate.set()
        await self.work()
        await self.phone.poll()
        self.assertEqual(len(self.cards()), 1)

    async def test_the_same_line_again_is_looked_up_once(self):
        live = await self.opened()
        for _ in range(2):
            await live.send({"event_id": "e1", "key": "k1", "reply": "app", "received_at": 0}, "https://news.example.com/cat")
            await self.work()
        await self.phone.poll()
        self.assertEqual((len(self.looked), len(self.cards())), (1, 1))

    async def test_an_old_phone_asks_nothing(self):
        live = await self.opened()
        self.phone.can = [each for each in self.phone.can if each != "link_card"]
        await self.phone.poll()
        await live.send({"event_id": "e2", "reply": "app", "received_at": 0}, "https://news.example.com/cat")
        await self.work()
        self.assertEqual(self.looked, [])

    async def test_what_she_starts_and_command_answers_have_cards_too(self):
        live = await self.opened()
        xl_app_say.put(self.db, OWNER, "https://news.example.com/cat", "", "p1")
        await live.sink({"event_id": "s1", "sender": OWNER, "reply": "app"}, "找到了 https://plain.example.com/")
        await self.work()
        await self.phone.poll()
        self.assertEqual({card["title"] for card in self.cards()}, {"一隻貓坐在鋼琴上", "只有標題"})

    async def test_a_broken_page_hurts_nothing(self):
        live = await self.opened()
        live.hooks["link_preview"] = mock.Mock(side_effect=RuntimeError("壞掉"))
        self.assertEqual(await self.ask("https://news.example.com/cat"), [])
        self.assertEqual(self.failed, [])

    def test_which_address(self):
        for text, url in (("看https://a.com/x，很好笑", "https://a.com/x"), ("[標題](https://a.com/x?v=1&b=2)", "https://a.com/x?v=1&b=2"),
                          ("https://a.com/x. https://b.com", "https://a.com/x"), ("a.com", ""), ("", ""), (None, "")):
            self.assertEqual(app_links.first(text), url)


class CleanTests(Third):
    """過期的由電腦自己清，只動自己的檔。"""

    async def ticks(self, live, until, seconds=5):
        with mock.patch.object(xl_app_live, "PRESENCE_EVERY", 0.01):
            task = asyncio.create_task(live._presence())
            try:
                async with asyncio.timeout(seconds):
                    while not until():
                        await asyncio.sleep(0.01)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_his_after_a_day_hers_after_a_month(self):
        live = await self.opened()
        mine = await self.phone.upload("a.txt", b"mine")
        hers = (await live.app.keep("k", [{"name": "b.txt", "mime": "text/plain", "data": b"hers"}]))[0]
        root = live.store.root
        (root / "主人的筆記.txt").write_bytes(b"x")
        now = [live.store.clock()]
        live.clock = live.store.clock = lambda: now[0]
        names = lambda: {path.name for path in root.iterdir()}  # noqa: E731
        await self.ticks(live, lambda: not live.background)       # 剛傳的不清
        self.assertEqual(names(), {mine["id"] + ".bin", hers["id"] + ".bin", "主人的筆記.txt"})
        now[0] += 86400 + 1
        await self.ticks(live, lambda: mine["id"] + ".bin" not in names())
        self.assertEqual(await self.phone.download(hers), b"hers")
        now[0] += 29 * 86400
        await self.ticks(live, lambda: hers["id"] + ".bin" not in names())
        self.assertEqual(names(), {"主人的筆記.txt"})

    async def test_once_an_hour_and_a_failure_does_not_stop_her_presence(self):
        live = await self.opened()
        now, runs, shown = [1000.0], [], []
        live.clock = lambda: now[0]
        with mock.patch.object(live.store, "purge", side_effect=lambda: runs.append(now[0]) or 1 / 0), \
                mock.patch.object(live.app, "presence", lambda: shown.append(1)):
            def seen():
                if len(shown) == 5:
                    now[0] += xl_app_live.CLEAN_EVERY
                return len(shown) >= 10 and len(runs) >= 2
            await self.ticks(live, seen)
        self.assertEqual(runs, [1000.0, 1000.0 + xl_app_live.CLEAN_EVERY])

    async def test_the_app_switched_off_touches_nothing(self):
        live = self.make()
        self.assertFalse(live.store.root.exists())
        self.assertEqual((live.background, live.store.root.exists()), (set(), False))


class ShakyLineTests(Third):
    """線路斷斷續續，對真的電腦端走一遍；最後她只收到一次、內容對。"""

    async def begin(self, data, ident, name="a.bin", **more):
        return (await self.phone.call("blob_begin", **{
            "id": ident, "kind": "file", "name": name, "mime": "application/octet-stream", "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), **more}))[1]

    async def put(self, file, part, data):
        return (await self.phone.call("blob_put", file=file, part=part,
                                      data=base64.b64encode(data[part * PART:(part + 1) * PART]).decode()))[1]

    async def end_file(self, file):
        return (await self.phone.call("blob_end", file=file))[1]

    async def reached(self, *want):
        paths = [path for path in (self.folder / "host-inbox").rglob("*") if path.is_file()]
        self.assertEqual(sorted(path.read_bytes() for path in paths), sorted(want))
        self.assertEqual(len(self.asked), 1)

    async def test_cut_off_halfway_the_computer_restarts_and_the_rest_is_sent(self):
        live, data = await self.opened(), os.urandom(3 * PART + 5)
        file = (await self.begin(data, "up"))["file"]
        for part in (2, 0, 2):                                    # 第 2 塊的回音沒收到：同一塊再送
            self.assertTrue((await self.put(file, part, data))["ok"])
        live.app.store = live.store = app_store.Store(self.db, live.store.root, live.store.clock)   # 電腦重開
        early = await self.end_file(file)
        self.assertEqual((early["why"], early["missing"]), ("missing", [1, 3]))
        self.assertEqual((await self.phone.call("messages", id="m", text="看", files=[file]))[1]["why"], "not_found")
        done = await self.phone.upload("a.bin", data, ident="up")
        self.assertEqual(done["id"], file)
        await self.say("看", files=[file])
        await self.reached(data)

    async def test_a_changed_or_damaged_or_huge_one_does_not_reach_her(self):
        await self.opened()
        data = os.urandom(PART + 5)
        file = (await self.begin(data, "up"))["file"]
        self.assertEqual((await self.begin(data + b"x", "up"))["why"], "bad_request")        # 換了大小
        self.assertEqual((await self.begin(data, "big", size=app_store.MAX_BYTES + 1))["why"], "too_big")
        await self.put(file, 0, b"\0" * PART)
        await self.put(file, 1, data)
        self.assertEqual((await self.end_file(file))["why"], "bad_sum")
        self.assertEqual((await self.phone.call("messages", id="m", text="看", files=[file]))[1]["why"], "not_found")
        await self.phone.upload("a.bin", data, ident="up")                                   # 重傳就好
        await self.say("看", files=[file])
        await self.reached(data)

    async def test_two_at_once(self):
        await self.opened()
        one, two = os.urandom(2 * PART), os.urandom(2 * PART + 1)
        files = await asyncio.gather(self.phone.upload("1.bin", one), self.phone.upload("2.bin", two))
        await self.say("比一下", files=[file["id"] for file in files])
        await self.reached(one, two)


class MapTests(Third):
    """地圖按鈕：她叫 map_button（真的 mylog_mcp、真的 xl-host），按鈕跟著這一輪最後一句到手機。"""

    def setUp(self):
        super().setUp()
        self.path = self.hostdb.execute("PRAGMA database_list").fetchone()[2]
        with self.hostdb:
            self.hostdb.execute("CREATE TABLE IF NOT EXISTS owners (sender TEXT PRIMARY KEY)")
            self.hostdb.execute("INSERT OR IGNORE INTO owners (sender) VALUES (?)", (OWNER,))
        self.switch("開")
        self.args, run = {}, self.brain.run

        def turn(asked):
            if not self.args:
                return run(asked)
            self.said = self.call(**self.args)
            return {**run(asked), "tools_called": ["mcp__mylog__map_button"]}
        self.brain.run = turn

    def switch(self, value):
        xl_app_run.set_option(self.hostdb, OWNER, "xl_app_on", value)

    def tools(self, role="chat"):
        return [tool["name"] for tool in mylog_mcp.handle({"id": 1, "method": "tools/list"}, self.path, role)["result"]["tools"]]

    def call(self, role="chat", **args):
        out = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": "map_button", "arguments": args}}, self.path, role)
        return out["result"]["content"][0]["text"], out["result"]["isError"]

    def gives(self, **args):
        """接下來每一輪她都叫這個工具（args 空的＝不叫）。"""
        self.args = args

    async def test_the_button_comes_with_her_last_words(self):
        live = await self.opened()
        self.reply = "那家在巷子裡\n\n不太好找"
        self.gives(place="台北市中正區重慶南路一段122號", label="那家麵店")
        await self.say("在哪")
        self.assertEqual([(item["text"], item["map"]) for item in self.her()],
                         [("那家在巷子裡", None), ("不太好找", {"q": "台北市中正區重慶南路一段122號", "label": "那家麵店"})])
        self.assertIn("在地圖打開 那家麵店", self.said[0])
        self.assertIn("map", live.app.caps())
        self.gives()
        await self.say("好")
        self.assertIsNone(self.her()[-1]["map"])   # 不會留到下一輪

    async def test_she_decides_names_alone_give_no_button(self):
        await self.opened()
        self.reply = "去台北 101 看煙火吧，地址是信義路五段 7 號"
        await self.say("跨年去哪")
        self.assertIsNone(self.her()[-1]["map"])

    async def test_a_place_she_could_not_give_is_told_to_her(self):
        await self.opened()
        self.gives(place="台北車站")
        await self.say("在哪")
        self.assertEqual(self.her()[-1]["map"], {"q": "台北車站", "label": "台北車站"})
        self.gives(place="很長" * 60)
        await self.say("再說一次")
        self.assertTrue(self.said[1])
        self.assertIsNone(self.her()[-1]["map"])   # 也不會拿上一次的來用

    async def test_an_old_phone_sees_only_the_words(self):
        await self.opened()
        self.phone.can = [each for each in self.phone.can if each != "map"]
        self.gives(place="台北車站")
        await self.say("在哪")
        self.assertEqual((self.her()[-1]["text"], self.her()[-1]["map"]), ("好喔", None))

    def test_only_when_the_app_is_on_and_she_is_answering_him(self):
        self.assertEqual([("map_button" in self.tools(role)) for role in ("chat", "both", "idle")], [True, True, False])
        self.assertTrue(self.call("idle", place="台北車站")[1])
        self.switch("關")
        self.assertEqual(self.tools(), [tool["name"] for tool in mylog_mcp.ROLE_TOOLS["chat"]])
        self.assertTrue(self.call(place="台北車站")[1])


if __name__ == "__main__":
    unittest.main()

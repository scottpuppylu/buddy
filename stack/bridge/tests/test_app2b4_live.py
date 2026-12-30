"""她在房間裡，對的是真的電腦端（xl_app_live、XlChannel、xl-host、設定都是真的，腦是假的，資料庫是暫存的）。
要先裝門口的套件（jwcrypto、segno）。"""
import json
import os
import time
from unittest import mock

import app_facts
import app_room
import discord_routes
import line_mood
import mylog_mcp
import line_pet_presence
import pet_lines
import pet_touch
import xl_host
import xl_petstate
import xl_sqlite
from tests.test_app1_run import OWNER
from tests.test_app2_live import PhoneLive


class Room(PhoneLive):
    def setUp(self):
        """正式環境 bridge 和 xl-host 開的是同一個資料庫檔：手機的清單、做過的事互相讀得到。"""
        real = xl_sqlite.connect
        with mock.patch("tests.test_app1_live.xl_sqlite.connect", lambda _path: real(os.environ["DB_PATH"])):
            super().setUp()

    async def opened(self):
        live = await super().opened()
        live.channel.scene = True   # 把「剛剛發生的事」放進脈絡
        return live

    async def ask(self, op, /, **body):
        status, answer = await self.phone.call(op, **body)
        self.assertEqual(status, 200, answer)
        return answer

    async def told(self, text="嗨"):
        """他說一句 → 她這一輪看得到的脈絡。"""
        asked = len(self.asked)
        await self.say(text)
        self.assertEqual(len(self.asked), asked + 1)
        return self.asked[-1]["prompt"]

    def count(self, table):
        return self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    async def caps(self):
        return (await self.ask("status"))["caps"]


class TouchTests(Room):
    async def test_a_touch_becomes_one_row_and_she_hears_it_once(self):
        """摸她 → 電腦有一列 → 下一輪聊天脈絡看得到、只帶一次；醒來的她也知道一次。"""
        await self.opened()
        self.assertIn("feed", await self.caps())
        now, asked = time.time(), len(self.asked)
        for _ in range(2):  # 斷線重送也只有一列
            await self.ask("touch", id="t1", part="face", kind="feed", what="布丁", n=1, at=now)
        await self.ask("touch", id="t2", part="leg", kind="tap", n=2, at=now)
        self.assertEqual(self.count("pet_touches"), 2)
        await self.settle()
        self.assertEqual(len(self.asked), asked)  # 摸她不會叫模型
        at = time.strftime("%m/%d %H:%M", time.localtime(now))
        line = f"他在手機上{at} 餵你吃了布丁、{at} 連著碰了你的腳 2 下"
        self.assertIn(line, await self.told())
        self.assertNotIn("布丁", await self.told())
        self.assertIn(line, pet_touch.facts(self.db, OWNER, now, idle=True)[0])
        self.assertEqual(pet_touch.facts(self.db, OWNER, now, idle=True), [])


class FaceTests(Room):
    async def her(self):
        return (await self.ask("status"))["her"]

    async def test_her_face_is_the_mood_she_wrote_down(self):
        live = await self.opened()
        self.assertIn("face", await self.caps())
        self.assertEqual((await self.her())["face"], "")      # 沒有真的心情就給空的
        now = time.time()
        event = line_mood.open_event(self.db, OWNER, "他記得我說過的話", pet_face="臉紅", now=now)
        for pose, words, name in (("害羞", "臉紅", "shy"), ("賭氣", "氣呼呼", "angry"), ("有點悶", "有點難過", "sad"), ("平靜", "", ""),
                                  ("開心", "笑到流淚", "happy"),   # 她挑哪一張就是哪一張，不看她寫的字
                                  ("", "臉紅", ""), ("", "說不上來", "")):  # 只寫了字、沒挑：不替她猜
            line_mood.judge(self.db, OWNER, event, pet_face=line_mood.face(pose, words), now=now)
            self.assertEqual((await self.her())["face"], name, (pose, words))
        line_mood.judge(self.db, OWNER, event, pet_face="開心", now=now)
        self.assertTrue(live.app.presence())                   # 同一張臉也送到 presence
        await self.phone.poll()
        self.assertEqual(self.phone.presence["extra"]["face"], "happy")

    async def test_the_same_table_the_pet_uses(self):
        await self.opened()
        now = time.time()
        line_mood.open_event(self.db, OWNER, "x", pet_face="開心", now=now)
        line_pet_presence.set_option(self.db, OWNER, "mood_map", "開心=\n爆炸=点击回应-傲娇生气")
        self.assertEqual((await self.her())["face"], "")
        line_mood.open_event(self.db, OWNER, "y", pet_face="爆炸", now=now + 1)
        self.assertEqual((await self.her())["face"], "angry")

    async def test_thinking_and_working_come_from_the_turn(self):
        """她在 Discord 想事情、做事，房間裡也看得到。"""
        await self.opened()
        now = time.time()
        for state, name in (("thinking", "thinking"), ("working", "working"), ("done", "idle"), ("error", "idle")):
            xl_petstate.put(self.db, state, "r1", now, until=now + 60)
            self.assertEqual((await self.her())["state"], name)
        xl_petstate.put(self.db, "thinking", "r1", now - 90, until=now - 30)
        self.assertEqual((await self.her())["state"], "idle")

    async def test_standby_shows_nothing_and_comes_back(self):
        live = await self.opened()
        line_mood.open_event(self.db, OWNER, "x", pet_face="開心", now=time.time())
        with mock.patch.object(live.app, "standby_now", lambda: True):
            self.assertEqual(await self.her(), {"state": "idle", "mood": "", "doing": "", "face": ""})
        self.assertEqual((await self.her())["face"], "happy")

    async def test_mood_line_is_her_own_mood_only(self):
        await self.opened()
        self.assertEqual((await self.her())["mood"], "")
        line_mood.open_event(self.db, OWNER, "x", pet_face="開心", now=time.time())
        self.assertEqual((await self.her())["mood"], "😊 心情不錯")


class LineTests(Room):
    LINES = {"pat": ["再摸我要睡著了喔"], "feed": ["是布丁！"], "tap": ["幹嘛啦"], "hug": ["……借你抱一下"]}

    async def test_what_she_says_is_what_she_wrote(self):
        """不叫模型、程式不補台詞；她說了哪一句，聊天的她也知道。"""
        await self.opened()
        self.assertEqual(await self.ask("touch", id="t0", part="head", kind="pat"), {"ok": True, "say": ""})  # 她還沒寫
        pet_lines.save(self.db, "人設", self.LINES, time.time())
        for index, (part, kind, said) in enumerate((("head", "pat", "再摸我要睡著了喔"), ("face", "feed", "是布丁！"),
                                                    ("hug", "hug", "……借你抱一下"), ("tail", "tap", "幹嘛啦"),
                                                    ("tail", "pat", ""), ("body", "shake", ""))):
            self.assertEqual((await self.ask("touch", id=f"a{index}", part=part, kind=kind))["say"], said, (part, kind))
        self.assertEqual(self.asked, [])
        await self.ask("touch", id="t9", part="head", kind="pat")
        self.assertIn("你當下說了「再摸我要睡著了喔」", await self.told())
        self.assertEqual([text for _role, text in self.chat() if "睡著" in text], [])   # 泡泡，不存進聊天

    async def test_her_switch_and_old_touches(self):
        await self.opened()
        pet_lines.save(self.db, "人設", self.LINES, time.time())
        self.assertEqual((await self.ask("touch", id="t1", part="head", kind="pat", at=time.time() - 3600))["say"], "")
        line_pet_presence.set_option(self.db, OWNER, "touch_say", "off")
        self.assertEqual((await self.ask("touch", id="t2", part="head", kind="pat"))["say"], "")
        self.assertEqual(self.count("pet_touches"), 2)   # 事實照記

    async def test_playing_with_her_is_remembered(self):
        """玩泡泡球、靠軟墊、拖她、縮成玻璃球、換房間：她這次知道，以後也翻得到。"""
        await self.opened()
        for index, kind in enumerate(("play", "rest", "drag", "orb")):
            self.assertTrue((await self.ask("touch", id=f"p{index}", part="body", kind=kind, n=2))["ok"])
        for _again in range(2):   # 斷線重送只算一次
            await self.ask("facts", id="act1", items=[{"kind": "act", "what": "room", "name": "夜空", "at": time.time()}])
        told = await self.told()
        for words in ("跟你玩了泡泡球", "讓你靠在軟墊上休息", "把你拖到別的地方", "把你縮成玻璃球", "換了你房間的樣子（夜空）"):
            self.assertIn(words, told)
        self.db.execute("INSERT OR IGNORE INTO owners (sender) VALUES (?)", (OWNER,))
        kept = mylog_mcp.search(self.db, {"kind": "him", "limit": 20}, time.time() + 1)
        for words in ("跟我玩了泡泡球（2 次）", "把我縮成玻璃球（2 次）", "換了我房間的樣子（夜空）\n"):
            self.assertIn(words, kept + "\n")


class ActTests(Room):
    LIST = [{"id": "e:04 脸红", "name": "04 脸红", "kind": "face"}, {"id": "e:13 水印消除", "name": "13 水印消除", "kind": "face"},
            {"id": "m:转圈", "name": "转圈", "kind": "move"}, {"id": "m:转圈2", "name": "转圈", "kind": "move"},
            {"id": "m:Idle", "name": "Idle", "kind": "move"}]

    def hooks(self):
        self.pet_did = []
        return {**super().hooks(), "act_note": lambda _sender: "【桌寵動作】", "perform": lambda _sender, act: self.pet_did.append(act)}

    async def moved(self, reply, text="轉一圈給我看"):
        """他說一句 → 她回的每一則 (字, 動作)。"""
        self.reply, seen = reply, len(self.box())
        await self.say(text)
        rows = self.db.execute("SELECT text, more FROM app_inbox WHERE role='her' AND type IN ('message','edit') ORDER BY seq").fetchall()
        return [(text, json.loads(more).get("act")) for text, more in rows[seen and -(len(self.box()) - seen):]]

    async def test_he_asks_for_a_spin_and_she_spins(self):
        await self.opened()
        self.assertLessEqual({"act", "moves"}, set(await self.caps()))
        shown = (await self.ask("moves", list=self.LIST))["moves"]
        self.assertEqual([(row["name"], row["on"]) for row in shown],
                         [("臉紅", True), ("水印消除", False), ("轉圈", True), ("轉圈 2", True), ("Idle", False)])
        got = await self.moved("好啦，轉給你看\n\n就一次喔\n〔動作：轉圈〕")
        self.assertEqual(got, [("好啦，轉給你看", {"id": "m:转圈", "name": "轉圈"}), ("就一次喔", None)])
        told = self.asked[-1]["prompt"]
        self.assertIn("〔動作：名稱〕寫在回話最後", told)
        self.assertIn("手機房間裡現在挑得到的：臉紅、轉圈、轉圈 2\n", told)
        self.assertNotIn("桌寵動作", told)
        self.assertEqual(self.pet_did, [])                                              # 手機的動作不叫桌寵做
        self.assertEqual(await self.moved("我在啊", "在嗎"), [("我在啊", None)])      # 沒有標記的一般回話
        self.assertNotIn("〔動作：名稱〕", self.asked[-1]["prompt"])                # 一段對話只說一次
        self.assertEqual(await self.moved("〔動作：後空翻〕不會啦", "後空翻"), [("不會啦", None)])
        self.assertEqual(await self.moved("第三組（動作：深蹲）做十下", "課表"), [("第三組（動作：深蹲）做十下", None)])

    async def test_renamed_and_switched_off(self):
        await self.opened()
        await self.ask("moves", list=self.LIST, set=[{"id": "m:转圈", "name": "陀螺"}, {"id": "e:04 脸红", "on": False}])
        self.assertEqual((await self.moved("看我\n〔動作：陀螺〕"))[0][1], {"id": "m:转圈", "name": "陀螺"})
        self.assertEqual((await self.moved("哼\n〔動作：臉紅〕"))[0], ("哼", None))
        again = (await self.ask("moves", list=self.LIST))["moves"]
        self.assertEqual([(row["name"], row["on"]) for row in again[:3]], [("臉紅", False), ("水印消除", False), ("陀螺", True)])

    async def test_too_many_in_an_hour_keeps_the_words(self):
        live = await self.opened()
        await self.ask("moves", list=self.LIST)
        line_pet_presence.set_option(self.db, OWNER, "self_hourly", "3")
        with mock.patch("app_moves.guard_events.note") as noted:
            for _ in range(3):
                self.assertTrue((await self.moved("一\n〔動作：轉圈〕"))[0][1])
            self.assertEqual(await self.moved("二\n〔動作：轉圈〕"), [("二", None)])
            noted.assert_called_once_with("app_act_hourly", "act", "block", "app.send")
        live.moves.clock = lambda: time.time() + 3700
        self.assertTrue((await self.moved("三\n〔動作：轉圈〕"))[0][1])            # 過了一小時又可以
        line_pet_presence.set_option(self.db, OWNER, "self_act", "off")
        self.assertEqual(await self.moved("四\n〔動作：轉圈〕"), [("四", None)])

    async def test_he_never_set_a_limit_so_she_is_only_told_how_many(self):
        """他沒在設定頁選過上限：不停，動到平常那個數才跟她說一次動了幾次。"""
        await self.opened()
        await self.ask("moves", list=self.LIST)
        for _ in range(6):
            self.assertTrue((await self.moved("一\n〔動作：轉圈〕"))[0][1])
            self.assertNotIn("已經動了", self.asked[-1]["prompt"])
        self.assertTrue((await self.moved("二\n〔動作：轉圈〕"))[0][1])
        self.assertIn("這一小時你在他手機房間裡已經動了 6 次", self.asked[-1]["prompt"])
        self.assertTrue((await self.moved("三\n〔動作：轉圈〕"))[0][1])
        self.assertNotIn("已經動了", self.asked[-1]["prompt"])                       # 只說一次

    async def test_without_a_list_the_pet_moves_as_before(self):
        await self.opened()
        self.assertEqual(await self.moved("好\n〔動作：揮手〕"), [("好", None)])
        self.assertIn("【桌寵動作】", self.asked[-1]["prompt"])
        self.assertEqual(len(self.pet_did), 1)


def at_hour(days, hour, minute=0):
    """幾天前的幾點幾分。"""
    day = time.localtime(time.time() - days * 86400)
    return time.mktime((day.tm_year, day.tm_mon, day.tm_mday, hour, minute, 0, 0, 0, -1))


class StayTests(Room):
    async def report(self, ident, at, until=None):
        item = {"kind": "app_stay", "at": at, "until": until} if until else {"kind": "app_open", "at": at}
        self.assertEqual(await self.ask("facts", id=ident, items=[item]), {"ok": True})

    async def test_just_opened_is_told_once_to_each(self):
        await self.opened()
        self.assertIn("stay", await self.caps())
        await self.report("o1", time.time() - 20)
        await self.settle()
        self.assertEqual((self.asked, self.chat()), ([], []))            # 不叫她、不替她打招呼
        self.assertIn("他剛打開手機上的 App", await self.told())
        self.assertNotIn("打開手機上的 App", await self.told())
        self.assertEqual(len(app_facts.facts(self.db, time.time(), idle=True)), 1)
        self.assertEqual(app_facts.facts(self.db, time.time(), idle=True), [])

    async def test_a_late_night_is_told_once_that_night(self):
        live = await self.opened()
        opened, now = at_hour(2, 23, 50), at_hour(1, 0, 20)
        with mock.patch.object(live.app, "_at", lambda at: at):
            await self.report("o1", opened)
            await self.report("s1", opened, opened + 900)
            await self.report("s2", opened, now)
            await self.report("s2", opened, now)
            await self.report("s3", opened, now + 900)
            line = app_facts.facts(self.db, now + 950)
            self.assertEqual(len(line), 1)
            self.assertRegex(line[0], r"^半夜了，他 .* 23:50 打開手機上的 App，到 00:35 還開著，待了 45 分鐘。$")
            await self.report("s4", opened, now + 1800)                    # 還在滑：同一晚不再說
            await self.report("s5", now + 3600, now + 4600)                # 關掉又打開也一樣
            self.assertEqual(app_facts.facts(self.db, now + 4700), [])
            self.assertEqual(len(app_facts.facts(self.db, now + 4700, idle=True)), 1)   # 醒來的她另外知道一次
            self.assertEqual(app_facts.facts(self.db, now + 4700, idle=True), [])
            await self.report("s6", opened + 86400, now + 86400)           # 隔天晚上又是新的一件
            self.assertEqual(len(app_facts.facts(self.db, now + 86500)), 1)

    async def test_daytime_and_short_visits_are_not_late(self):
        live = await self.opened()
        with mock.patch.object(live.app, "_at", lambda at: at):
            for index, (start, minutes) in enumerate((((14, 0), 120), ((22, 0), 45), ((7, 0), 30), ((23, 30), 5))):
                await self.report(f"s{index}", at_hour(1, *start), at_hour(1, *start) + minutes * 60)
        self.assertEqual(app_facts.facts(self.db, at_hour(1, 23, 40)), [])


class OpenerTests(Room):
    async def test_only_before_the_first_word(self):
        await self.opened()
        self.assertIn("openers", await self.caps())
        await self.ask("touch", id="t1", part="head", kind="pat")      # 摸過、打開過都不算聊過
        await self.ask("facts", id="f1", items=[{"kind": "app_open", "at": time.time()}])
        items = (await self.ask("openers"))["items"]
        self.assertEqual(len(items), 3)
        self.assertIn(items[0], await self.told(items[0]))              # 點了就是他說的一句話
        self.assertEqual((await self.ask("openers"))["items"], [])


class StepTests(Room):
    async def did(self, *tools, text="改好了", ok=True):
        run = xl_host.EchoBrain.run

        def busy(brain, turn):
            return {**run(brain, turn), "tools_called": list(tools), "ok": ok}
        self.reply, seen = text, len(self.box())
        with mock.patch.object(xl_host.EchoBrain, "run", busy):
            await self.say("幫我改一下 D:\\\\家裡\\\\帳單.txt")
        rows = self.db.execute("SELECT more FROM app_inbox WHERE role='her' AND type IN ('message','edit') ORDER BY seq").fetchall()
        return [json.loads(more).get("extra") or {} for (more,) in rows[seen and -(len(self.box()) - seen):]]

    async def test_what_she_really_did_in_plain_words(self):
        await self.opened()
        self.assertIn("steps", await self.caps())
        found = await self.did("mcp__fs__read_file", "edit_file", "pwsh", "edit_file", "memory_search", text="我看看\n\n改好了")
        self.assertEqual(found[-1], {"steps": ["看檔案", "改檔案", "跑指令"]})
        self.assertTrue(all(not extra for extra in found[:-1]))            # 只跟著最後一則
        self.assertNotIn("帳單", str(found))

    async def test_talking_has_no_steps(self):
        await self.opened()
        for tools in ((), ("memory_search",), ("my_log", "mood_note"), ("map_button",), ("mcp__mylog__voice_reply", "now_doing")):
            with self.subTest(tools=tools):
                self.assertTrue(all("steps" not in extra for extra in await self.did(*tools, text="嗯嗯")))


class WidgetTests(Room):
    async def look(self):
        answer = await self.ask("widget")
        self.assertTrue(answer.pop("ok"))
        return answer

    async def test_her_state_and_last_line(self):
        live = await self.opened()
        self.assertIn("widget", await self.caps())
        self.assertEqual(await self.look(), app_room.BLANK)                                   # 還沒說過話
        line_mood.open_event(self.db, OWNER, "x", pet_face="開心", now=time.time())
        self.reply = "先說一句\n\n那隻貓又更胖了"
        await self.say("牠最近怎樣")
        shown = await self.look()
        self.assertEqual((shown["face"], shown["text"]), ("happy", "那隻貓又更胖了"))
        self.assertLess(abs(shown["at"] - time.time()), 60)
        last = self.db.execute("SELECT key FROM app_inbox WHERE role='her' AND type='message' ORDER BY seq DESC LIMIT 1").fetchone()[0]
        live.app.retract(last)
        self.assertEqual((await self.look())["text"], "先說一句")                               # 收回的那句不留在桌面
        live.app.inbox.put("wait", discord_routes.INTERIM)
        live.app.inbox.put("n1", "電腦重開過", kind="notice")
        live.app.inbox.put("p1", "日常貼文", kind="proactive", room="daily")
        self.assertEqual((await self.look())["text"], "先說一句")
        live.app.inbox.put("long", "很" * 200 + "\n長")
        self.assertEqual(len((await self.look())["text"]), 80)

    async def test_standby_empties_it_and_the_rest_goes_on(self):
        """standby 開著時桌面小工具是空的；心情、聊天、摸她都照常，關掉就恢復。"""
        live = await self.opened()
        line_mood.open_event(self.db, OWNER, "x", pet_face="開心", now=time.time())
        await self.say("有件小事想講")
        self.assertEqual(((await self.look())["face"], (await self.look())["text"]), ("happy", "好喔"))   # 現在的心情、聊天的最後一句
        with mock.patch.object(live.app, "standby_now", lambda: True):
            for _ in range(3):
                self.assertEqual(await self.look(), app_room.BLANK)
            self.assertEqual([note for note in self.notes if note[0] == "app_standby"], [("app_standby", "widget", "block", "app.widget")])
            await self.ask("touch", id="t1", part="head", kind="pat")
            self.reply = "在呀"
            self.assertIn("摸了你的頭", await self.told("你在嗎"))
        self.assertEqual((await self.look())["text"], "在呀")                                  # 關掉後恢復

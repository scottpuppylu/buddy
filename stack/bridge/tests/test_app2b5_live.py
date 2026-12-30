"""手機功能（第 5 批）對真的電腦端（xl_app_live、XlChannel、xl-host 都是真的，腦是假的，資料庫是暫存的）。
要先裝門口的套件（jwcrypto、segno）。"""
import asyncio
import json
import sqlite3
import threading
import time
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import httpx

import app_facts
import app_tasks
import line_authz
import xl_after
import xl_channel
import xl_host
import xl_mind
import xl_shared
import xl_turn
import xl_work
from tests.test_app1_live import OWNER
from tests.test_app2b4_live import Room


class QuietTests(Room):
    async def press(self, ident, at, until):
        self.assertEqual(await self.ask("facts", id=ident, items=[{"kind": "quiet", "at": at, "until": until}]), {"ok": True})

    async def test_she_knows_until_when(self):
        await self.opened()
        self.assertIn("quiet", await self.caps())
        now = time.time()
        for _ in range(2):   # 斷線重送也只有一筆
            await self.press("q1", now, now + 7200)
        self.assertEqual(self.count("app_notes"), 1)
        await self.settle()
        self.assertEqual((self.asked, self.chat()), ([], []))        # 不叫她、不替她說
        self.assertIn("按了「現在別吵我」，到 ", await self.told())
        self.assertNotIn("別吵我", await self.told())                 # 聊天說一次就好
        for _ in range(2):                                            # 醒來的她：還沒到點，每次都看得到
            self.assertIn("按了「現在別吵我」", app_facts.facts(self.db, now + 60, idle=True)[0])
        self.assertEqual(app_facts.facts(self.db, now + 7300, idle=True), [])

    async def test_turning_it_off(self):
        await self.opened()
        now = time.time()
        await self.press("q1", now - 60, now + 7200)
        await self.press("q2", now, 0)
        self.assertEqual(app_facts.facts(self.db, now, idle=True), [])   # 她沒看過他按，就不用跟她說關掉
        await self.press("q3", now + 1, now + 7200)
        self.assertEqual(len(app_facts.facts(self.db, now + 2, idle=True)), 1)
        await self.press("q4", now + 3, 0)
        self.assertIn("關掉了", app_facts.facts(self.db, now + 4, idle=True)[0])
        self.assertEqual(app_facts.facts(self.db, now + 5, idle=True), [])


ASK = "幫我整理一下 D:/資料 裡的報告"


class WorkRoom(Room):
    """她做到一半可以停住的腦：hold 裡有的那句，做到放行為止。"""

    def setUp(self):
        super().setUp()
        self.host.life_owner = OWNER
        self.host.turn = xl_turn.TurnFlow(db=self.hostdb, finish=lambda body, **_kw: {"text": body})
        self.hold, self.go, self.begun = "", threading.Event(), threading.Event()
        self.tools, self.result = ["pwsh"], {}
        self.addCleanup(self.go.set)
        run, case = xl_host.EchoBrain.run, self

        def busy(brain, turn):
            out = run(brain, turn)
            if case.hold and case.hold in turn["prompt"]:
                case.begun.set()
                case.go.wait(20)
            return {**out, "tools_called": list(case.tools), "ok": True, **case.result}
        # 用講的交代，要她真的動手了才列成「正在做」：問得到這一輪用過哪些工具
        for patch in (mock.patch.object(xl_host.EchoBrain, "run", busy),
                      mock.patch.object(xl_host.EchoBrain, "progress", lambda _b, _t: {"tools": list(case.tools)}, create=True),
                      mock.patch.object(xl_host.EchoBrain, "turn_state", lambda _b, _t, **_kw: {}, create=True)):
            patch.start()
            self.addCleanup(patch.stop)

    async def sends(self, text):
        ident = str(uuid.uuid4())
        self.assertTrue((await self.phone.call("messages", id=ident, text=text))[1]["ok"])
        while self.live.background:
            await asyncio.gather(*self.live.background)
        return xl_channel.rid_of(ident, "app")

    async def page(self, **want):
        return await self.ask("work", **want)

    async def rows(self):
        return (await self.page())["items"]

    async def act(self, op, work, **more):
        return await self.ask("work_act", id=more.pop("id", str(uuid.uuid4())), op=op, work=work, **more)

    async def doing(self, text=ASK):
        """她正在做這一件：回 (編號, 等她結束)。"""
        self.hold = text
        rid = await self.sends(text)
        turn = asyncio.create_task(asyncio.to_thread(self.host.process_one))
        await asyncio.to_thread(self.begun.wait, 10)

        async def end():
            self.go.set()
            await turn
            await self.settle()
        return rid, end


class WorkTests(WorkRoom):
    async def test_from_waiting_to_done(self):
        await self.opened()
        self.assertIn("work", await self.caps())
        self.assertEqual(await self.page(), {"ok": True, "items": [], "next": "", "more": False})
        rid, end = await self.doing()
        later = await self.sends("再幫我查一下除濕機的資料")
        self.assertEqual([(row["id"], row["state"], row["text"], row["from"], row["can"]) for row in await self.rows()],
                         [(rid, "doing", ASK, "app", ["cancel", "due"]), (later, "waiting", "再幫我查一下除濕機的資料", "app", ["cancel", "due"])])
        await end()
        rows = await self.rows()
        self.assertEqual([(row["id"], row["state"], row["why"], row["can"], row["steps"]) for row in rows],
                         [(later, "done", "", [], ["跑指令"]), (rid, "done", "", [], ["跑指令"])])
        self.assertEqual(rows[1]["text"], ASK)

    async def test_only_what_he_asked_for(self):
        """聊天、她自己惦記的、只翻記憶的都不在這一頁。"""
        await self.opened()
        self.tools = []
        await self.say("今天好累喔")
        self.tools = ["memory_search", "map_button"]
        await self.say("我上次說喜歡吃什麼")
        self.tools = ["pet_bubble"]   # 工作帳有這一列，但她只是說話
        await self.say("跟我說聲晚安")
        xl_mind.add(self.db, OWNER, "want", "life", "幫他查布丁怎麼做", src="test")
        self.assertEqual(await self.rows(), [])

    async def test_pages_go_from_new_to_old(self):
        await self.opened()
        for n in range(5):
            await self.say(f"幫我查一下第 {n} 份資料")
        got, before = [], ""
        for _ in range(3):
            page = await self.page(limit=2, before=before)
            got += [row["text"][7:10] for row in page["items"]]
            before = page["next"]
        self.assertEqual((got, page["more"], before), (["4 份", "3 份", "2 份", "1 份", "0 份"], False, ""))
        self.assertEqual((await self.page(before="壞的"))["items"], [])

    async def test_same_moment_is_ordered_by_who_came_first(self):
        """時鐘一格約 15 毫秒，兩件事會記成同一刻：照建立的先後排，一頁一頁翻也不漏、不重複。"""
        await self.opened()
        rids = []
        for n in range(6):
            rids.append(await self.sends(f"幫我查一下第 {n} 份資料"))
            await asyncio.to_thread(self.host.process_one)
            await self.settle()
        with self.db:
            self.db.execute("UPDATE ob_work SET updated=?", (time.time(),))
        self.assertEqual([row["id"] for row in await self.rows()], rids[::-1])
        got, before = [], ""
        for _ in range(3):
            page = await self.page(limit=2, before=before)
            got += [row["id"] for row in page["items"]]
            before = page["next"]
        self.assertEqual((got, before), (rids[::-1], ""))

    async def test_cancel_one_that_is_waiting(self):
        await self.opened()
        rid, end = await self.doing()
        later = await self.sends("再幫我查一下除濕機的資料")
        ident = str(uuid.uuid4())
        for _ in range(2):   # 斷線重送也一樣
            self.assertEqual((await self.act("cancel", later, id=ident))["say"], "取消了。")
        self.assertEqual((await self.act("cancel", later))["why"], "used")
        await end()
        rows = {row["id"]: row for row in await self.rows()}
        self.assertEqual((rows[rid]["state"], rows[later]["state"], rows[later]["text"], rows[later]["can"]),
                         ("done", "cancelled", "再幫我查一下除濕機的資料", ["retry", "due"]))
        self.assertFalse(any("除濕機" in turn["prompt"] for turn in self.asked))   # 真的沒做
        told = await self.told("晚安")
        self.assertIn("「再幫我查一下除濕機的資料」", told)                           # 她知道他交代過又取消了
        self.assertIn("你還沒開始，他就取消了", told)
        self.assertNotIn("他就取消了", await self.told("好"))
        seen = xl_shared.work(self.db, OWNER, 0, time.time() + 9)
        self.assertTrue(any("我還沒開始" in row.text and "「再幫我查一下除濕機的資料」" in row.text for row in seen), seen)

    async def test_cancel_what_she_is_doing(self):
        """停的是那一件：她說的不送出，排在後面的照做。"""
        await self.opened()
        stopped = []
        self.brain.cancel = stopped.append
        self.reply = "整理好了"
        rid, end = await self.doing()
        later = await self.sends("再幫我查一下除濕機的資料")
        self.assertIn("已經做的不會自動還原", (await self.act("cancel", rid))["say"])
        self.assertEqual([row["id"] for row in await self.rows()], [later])
        await end()
        self.assertEqual(stopped, [rid])
        rows = {row["id"]: row["state"] for row in await self.rows()}
        self.assertEqual(rows, {rid: "cancelled", later: "done"})
        self.assertEqual([text for _role, text in self.chat() if text == "整理好了"], ["整理好了"])
        self.assertEqual((await self.act("cancel", rid))["why"], "used")

    async def test_cancel_before_she_touched_anything(self):
        await self.opened()
        self.tools = []
        rid, end = await self.doing()
        await self.act("cancel", rid)
        await end()
        self.assertEqual([(row["id"], row["state"], row["text"], row["steps"]) for row in await self.rows()], [(rid, "cancelled", ASK, [])])

    async def test_things_that_are_not_there(self):
        await self.opened()
        for op, more in (("cancel", {}), ("retry", {}), ("due", {"due": 1}), ("stop", {"helper": "h"})):
            with self.subTest(op=op):
                self.assertIn((await self.act(op, "xlh-app-x", **more))["why"], ("not_found", "used"))

    async def test_failed_says_why_and_can_be_asked_again(self):
        await self.opened()
        self.result = {"ok": False, "error": "boom", "error_class": "timeout", "tools_called": []}
        self.result["tools_called"] = ["web_search"]
        await self.say(ASK)
        row = (await self.rows())[0]
        self.assertEqual((row["state"], row["why"], row["can"]), ("failed", "模型那邊等太久沒回", ["retry", "due"]))
        self.assertEqual((await self.act("due", row["id"], due=time.time() + 86400))["ok"], True)
        self.result, ident = {}, str(uuid.uuid4())
        for _ in range(2):
            self.assertTrue((await self.act("retry", row["id"], id=ident))["ok"])
        await self.settle()
        rows = await self.rows()
        self.assertEqual([(each["state"], each["text"], each["due"] > 0) for each in rows], [("done", ASK, True), ("failed", ASK, False)])
        self.assertEqual([text for role, text in self.chat() if role == "me"], [ASK, ASK])   # 等於他又說了一次
        self.assertEqual((await self.act("retry", rows[0]["id"]))["why"], "used")

    async def test_said_again_only_once(self):
        """再說一次之後，舊的那件不能再按；同時又按第二下也只送一次。"""
        await self.opened()
        self.result = {"ok": False, "error_class": "server", "tools_called": ["web_search"]}
        await self.say(ASK)
        old = (await self.rows())[0]["id"]
        self.assertTrue((await self.act("retry", old))["ok"])
        self.assertEqual((await self.act("retry", old))["why"], "used")
        await self.settle()
        new, was = await self.rows()
        self.assertEqual((was["id"], was["state"], was["why"], was["can"]), (old, "failed", app_tasks.AGAIN, []))
        self.assertEqual((new["state"], new["can"]), ("failed", ["retry", "due"]))     # 又沒成，從新的那件再說
        self.assertEqual((await self.act("retry", old))["why"], "used")
        self.assertTrue((await self.act("retry", new["id"]))["ok"])
        self.assertEqual([text for role, text in self.chat() if role == "me"], [ASK] * 3)

    async def test_could_not_send_can_be_pressed_again(self):
        await self.opened()
        self.result = {"ok": False, "error_class": "server", "tools_called": ["web_search"]}
        await self.say(ASK)
        old = (await self.rows())[0]["id"]
        with mock.patch.object(self.live, "submit", lambda *_: "busy"):
            self.assertEqual((await self.act("retry", old))["why"], "busy")
        self.assertEqual((await self.rows())[0]["can"], ["retry", "due"])
        self.assertTrue((await self.act("retry", old))["ok"])

    async def test_waiting_for_his_yes_is_not_said_again(self):
        await self.opened()
        self.result = {"ok": False, "error_class": "server", "tools_called": ["web_search"]}
        await self.say(ASK)
        rid = (await self.rows())[0]["id"]
        with self.hostdb:
            self.hostdb.execute("UPDATE ob_work SET outcome='pending', status='pending', reason='waiting' WHERE request_id=?", (rid,))
        row = (await self.rows())[0]
        self.assertEqual((row["why"], row["can"]), (app_tasks.ASKING, ["cancel", "due"]))
        self.assertEqual((await self.act("retry", rid))["why"], "used")

    async def test_said_again_is_not_a_fresh_order(self):
        """他當場打的「把某個檔改名」是交代；按「再說一次」送的同一句，她要先問他。"""
        await self.opened()
        order, seen = "把 D:/資料/舊報告.txt 改名成 新報告.txt", []
        grant = line_authz.turn_grant

        def look(db, sender, raw, source="text", approved=None, **more):
            got = grant(db, sender, raw, source, approved, **more)
            seen.append((source, got[0]["scope"]["why"]))   # 空的＝他當場打的，動他的東西前可以拿來比對
            return got
        self.result = {"ok": False, "error_class": "server", "tools_called": ["web_search"]}
        with mock.patch.object(line_authz, "turn_grant", look):
            await self.say(order)
            self.assertTrue((await self.act("retry", (await self.rows())[0]["id"]))["ok"])
            await self.settle()
            await self.say(order)
        self.assertEqual(seen, [("text", ""), ("suggestion", "suggested"), ("text", "")])

    async def test_a_long_ask_is_sent_whole_or_not_at_all(self):
        await self.opened()
        self.result = {"ok": False, "error_class": "server", "tools_called": ["web_search"]}
        long = "幫我查一下資料：\n" + "\n".join(f"第 {n} 台除濕機的耗電量" for n in range(40))
        await self.say(long)
        row = (await self.rows())[0]
        self.assertEqual(row["text"], long[:300])
        self.assertTrue((await self.act("retry", row["id"]))["ok"])
        self.assertEqual(self.db.execute("SELECT prompt FROM jobs WHERE event_id LIKE 'tap:%'").fetchone()[0], long)
        await self.settle()
        with self.db:   # 哪裡都找不到整句了
            self.db.execute("DELETE FROM app_inbox WHERE role='me'")
            self.db.execute("DELETE FROM app_again")
        row = (await self.rows())[-1]
        self.assertEqual((row["can"], row["text"][-1]), (["due"], "…"))
        self.assertEqual((await self.act("retry", row["id"]))["why"], "not_found")

    async def test_retry_is_not_his_approval(self):
        """按過「照這樣做」的那種不能用重試再送一次：那會變成他沒看就同意了。"""
        await self.opened()
        self.result = {"ok": False, "error_class": "server", "tools_called": ["web_search"]}
        self.host.receive({"channel": "app", "message_id": "a1", "sender": OWNER, "chat": "app",
                           "text": line_authz.approved_task([("刪除檔案", "舊報告.txt")])})
        await self.settle()
        row = (await self.rows())[0]
        self.assertEqual((row["text"], row["can"]), ("你按了「照這樣做」：刪除檔案 舊報告.txt", ["due"]))
        answer, asked = await self.act("retry", row["id"]), len(self.asked)
        await self.settle()
        self.assertEqual((answer["ok"], answer["say"], len(self.asked)), (False, app_tasks.SAY["approved"], asked))

    async def test_maybe_still_running_is_not_done_twice(self):
        await self.opened()
        self.result = {"ok": False, "error_class": "no_answer", "tools_called": []}
        await self.say(ASK)
        row = (await self.rows())[0]
        self.assertEqual((row["state"], row["why"], row["can"]), ("partial", "還沒拿到結果，可能還在跑", ["due"]))
        self.assertEqual((await self.act("retry", row["id"]))["why"], "used")

    async def test_files_go_along_only_when_they_are_still_there(self):
        live = await self.opened()
        files = [{"id": "f_x", "name": "a.txt", "mime": "text/plain", "size": 3}]
        live.inbox.accept("m1", "幫我整理這個檔案", files=files)
        row = xl_work.start(self.db, {"request_id": "xlh-app-m1", "channel": "app", "sender": OWNER},
                            {"ok": False, "error_class": "server", "tools_called": ["read_file"]})
        self.assertEqual((await self.rows())[0]["text"], "幫我整理這個檔案")
        prompt, said, again, note = app_tasks.Ask(self.db, None, lambda _ident: ("path", 3, "sha")).again(row)
        self.assertEqual((json.loads(prompt[len("\x01media "):]), said, again, note),
                         ({"src": "app", "caption": "幫我整理這個檔案", "items": [{"file": "f_x", "name": "a.txt", "mime": "text/plain", "size": 3}]},
                          "幫我整理這個檔案", files, ""))
        self.assertEqual((await self.act("retry", "xlh-app-m1"))["say"], app_tasks.SAY["files"])

    async def test_words_said_elsewhere_come_from_the_archive(self):
        live = await self.opened()
        archive = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(archive.close)
        archive.execute("CREATE TABLE archive (msg_id TEXT, content TEXT)")
        long = "幫我查一下資料\n" + "很長的一段話" * 60
        archive.execute("INSERT INTO archive VALUES (?, ?)", (xl_after.message_ids("xlh-discord-9")["user"], long))
        live.hooks["archive"] = lambda: archive
        self.result = {"ok": False, "error_class": "server", "tools_called": ["web_search"]}
        self.host.receive({"channel": "discord", "message_id": "9", "sender": OWNER, "chat": "c", "text": long})
        await self.settle()
        row = (await self.rows())[0]
        self.assertEqual((row["from"], row["text"], row["can"]), ("discord", long[:300], ["retry", "due"]))
        self.assertTrue((await self.act("retry", row["id"]))["ok"])
        self.assertEqual(self.chat()[-1], ("me", long))

    async def test_a_deadline_she_knows_about(self):
        await self.opened()
        rid, end = await self.doing()
        due = time.time() + 7200
        self.assertIn("記下了", (await self.act("due", rid, due=due))["say"])
        self.assertEqual((await self.rows())[0]["due"], int(due))
        self.assertIn("」他在手機上設了期限：", app_facts.facts(self.db, time.time(), idle=True)[0])   # 醒來的她
        self.assertEqual(app_facts.facts(self.db, due + 1, idle=True), [])
        await end()
        self.assertEqual(app_facts.facts(self.db, time.time(), idle=True), [])                         # 做完了就不用再看到
        self.assertNotIn("期限", await self.told())                                                      # 聊天的她也一樣
        self.assertEqual((await self.act("due", rid, due=due))["why"], "used")

    async def test_taking_the_deadline_off(self):
        await self.opened()
        self.result = {"ok": False, "error_class": "server", "tools_called": ["web_search"]}
        await self.say(ASK)
        rid = (await self.rows())[0]["id"]
        await self.act("due", rid, due=time.time() + 7200)
        self.assertEqual((await self.act("due", rid, due=None))["say"], "期限拿掉了。")
        self.assertNotIn("期限", await self.told())                                                      # 沒聽過就不用提拿掉
        await self.act("due", rid, due=time.time() + 7200)
        self.assertIn(f"「{ASK}」他在手機上設了期限：", await self.told())
        self.assertNotIn("期限", await self.told())
        await self.act("due", rid, due=time.time() + 9000)
        self.assertIn("他在手機上設了期限：", await self.told())
        await self.act("due", rid, due=None)
        self.assertIn("原本設的期限，他拿掉了", await self.told())
        self.assertNotIn("期限", await self.told())
        await self.act("due", rid, due=time.time() - 5)
        self.assertNotIn("期限", await self.told())                                                      # 過了的不提
        await self.act("due", rid, due=None)
        self.assertEqual((await self.rows())[0]["due"], 0)

    async def test_standby_shows_nothing(self):
        live = await self.opened()
        await self.say(ASK)
        with mock.patch.object(live.app, "standby_now", lambda: True), mock.patch("guard_events.note") as noted:
            for _ in range(2):
                self.assertEqual(await self.page(), {"ok": True, "items": [], "next": "", "more": False})
            self.assertEqual((await self.act("retry", "x"))["why"], "standby")
        self.assertEqual([call.args[1] for call in noted.call_args_list], ["work"])
        self.assertEqual(len(await self.rows()), 1)

    async def test_the_list_still_opens_when_the_host_is_away(self):
        live = await self.opened()
        await self.say(ASK)
        with mock.patch.object(live.channel.host, "tasks", side_effect=xl_channel.HostDown()), \
                mock.patch.object(live.channel.host, "stop_task", side_effect=xl_channel.HostDown()):
            self.assertEqual([row["state"] for row in await self.rows()], ["done"])
            self.assertEqual((await self.act("cancel", "x"))["why"], "busy")

    async def test_the_same_over_http(self):
        """正式環境 bridge 和 xl-host 是兩個行程，走帶權杖的 HTTP。"""
        await self.opened()
        rid, end = await self.doing()
        later = await self.sends("再幫我查一下除濕機的資料")
        key = Path(self.tmp.name) / "host-token"
        key.write_text("t" * 40, encoding="utf-8")
        server = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (xl_host.HostHandler,), {"host": self.host, "token": "t" * 40}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        there = xl_channel.HttpHost(url=url, token_path=key)
        self.assertEqual([row["id"] for row in await there.tasks()], [rid, later])
        self.assertEqual((await there.stop_task(later), await there.stop_task(later)), ("waiting", ""))
        self.assertEqual([row["id"] for row in await there.tasks()], [rid])
        key.write_text("x" * 40, encoding="utf-8")
        with self.assertRaises(httpx.HTTPError):   # 401，有時連線先被關掉
            await there.tasks()
        await end()


class HelperTests(WorkRoom):
    async def test_shown_with_the_work_and_one_can_be_stopped(self):
        await self.opened()
        self.assertIn("helpers", await self.caps())
        helpers = [{"id": "c1", "name": "查價錢", "doing": "查網路", "state": "doing", "can": ["stop"]}]
        turns, stopped = [], []
        self.brain.progress = lambda turn: turns.append(turn["request_id"]) or {"tools": ["web_search", "subagent"], "helpers": helpers}
        self.brain.stop_helper = lambda turn, who: stopped.append((turn["request_id"], who)) or ({"name": "查價錢"} if who == "c1" else None)
        self.brain.turn_state = lambda turn, **_more: {}
        rid, end = await self.doing()
        row = (await self.rows())[0]
        self.assertEqual((row["steps"], row["helpers"]), (["查網路", "開分身"], helpers))
        self.assertEqual((await self.act("stop", rid, helper="c1"))["say"], app_tasks.SAY["stopped"])
        self.assertEqual((await self.act("stop", rid, helper="c9"))["why"], "used")
        self.assertEqual([who for _rid, who in stopped], ["c1", "c9"])
        self.assertEqual((await self.rows())[0]["state"], "doing")   # 整件沒有停
        await end()
        self.assertEqual([(row["state"], row["helpers"]) for row in await self.rows()], [("done", [])])
        told = await self.told()
        self.assertIn("你派出去的幫手「查價錢」，他 ", told)
        self.assertIn("在手機上停掉了。", told)
        self.assertNotIn("幫手「查價錢」，他", await self.told())

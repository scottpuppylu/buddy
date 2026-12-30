"""他手機上的通知、用了哪個 App、相簿、行事曆，她都知道。真的門口、加密的假手機、假資料。"""
import asyncio
import base64
import json
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_locks  # noqa: E402
import app_phone  # noqa: E402
import guard_events  # noqa: E402
import his_acts  # noqa: E402
import line_selfmem  # noqa: E402
import line_web_panel  # noqa: E402
import mylog_mcp  # noqa: E402
import settings_doc  # noqa: E402
import xl_app_run  # noqa: E402
import xl_idle  # noqa: E402
import xl_notes  # noqa: E402
from tests.app1_phone import CAN  # noqa: E402
from tests.test_app1_run import OWNER  # noqa: E402
from tests.test_app2_live import PhoneLive  # noqa: E402

JPEG = base64.b64encode(b"\xff\xd8\xff\xe0fake photo").decode()


def notice(app, title, text, at, ident=None):
    return {"kind": "notice", "id": ident or uuid.uuid4().hex, "pkg": "fake." + app.lower(), "app": app, "title": title, "text": text, "at": at}


def using(app, start, until):
    return {"kind": "using", "pkg": "fake." + app.lower(), "app": app, "at": start, "until": until}


class Phone(PhoneLive):
    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(mylog_mcp, "owners", lambda *_: [OWNER]), mock.patch.object(mylog_mcp.xl_mind, "_is_standby", lambda _who: False),
                      mock.patch("her_log.told_standby", lambda *_: False)):
            patch.start()
            self.addCleanup(patch.stop)

    async def opened(self):
        live = await super().opened()
        xl_app_run.set_option(self.db, OWNER, "xl_app_on", "開")
        return live

    async def give(self, *items, ident=None):
        return (await self.phone.call("facts", id=ident or str(uuid.uuid4()), items=list(items)))[1]

    def chat(self, event="x"):
        """他這一則旁邊附的事。記號怎麼寫那幾行每則都附，由 xl-host 照對話拿掉（xl_notes.take_ways），這裡不算。"""
        lines = self.live.channel.human_lines({"event_id": event, "sender": OWNER, "reply": "app"})
        return xl_notes.take_ways("\n".join(line for line in lines if line), set())[0]

    def tool(self, role="chat", **args):
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        return mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": "his_phone", "arguments": args}}, path, role=role)["result"]

    def tools(self, role="chat"):
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        return [t["name"] for t in mylog_mcp.handle({"id": 1, "method": "tools/list"}, path, role=role)["result"]["tools"]]


class Told(Phone):
    async def test_notices_reach_the_chat_and_the_waking_once_each(self):
        await self.opened()
        now, ident = time.time(), str(uuid.uuid4())
        items = [notice("LINE", "小明", "晚上吃火鍋嗎", now - 60), notice("LINE", "小明", "七點公司樓下", now - 30),
                 notice("Gmail", "圖書館", "預約的書到了", now - 20)]
        self.assertEqual(await self.give(*items, ident=ident), {"ok": True})
        await self.give(*items, ident=ident)          # 斷線重送
        await self.give(*items)                       # 手機重開後再掃一次：同一則還是一則
        said = self.chat()
        self.assertIn("他手機剛收到的通知（3 則", said)
        self.assertIn("LINE｜小明：晚上吃火鍋嗎 / 七點公司樓下", said)
        self.assertIn("圖書館：預約的書到了", said)
        self.assertNotIn("火鍋", self.chat())          # 說過就不再說
        woke = "\n".join(app_phone.facts(self.db, now, OWNER, idle=True))
        self.assertIn("火鍋", woke)                    # 醒來的她另外說一次
        self.assertEqual(app_phone.facts(self.db, now, OWNER, idle=True), [])

    async def test_the_waking_reads_it(self):
        await self.opened()
        await self.give(notice("LINE", "小明", "晚上吃火鍋嗎", time.time() - 60))
        self.assertIn("app_phone.facts", Path(xl_idle.__file__).read_text(encoding="utf-8"))
        self.assertIn("火鍋", "\n".join(app_phone.facts(self.db, time.time(), OWNER, idle=True)))

    async def test_many_at_once_are_cut_and_she_can_look_up_the_rest(self):
        await self.opened()
        now = time.time()
        await self.give(*[notice("LINE", f"同學{n}", f"訊息{n}", now - 100 + n) for n in range(20)])
        said = self.chat()
        self.assertEqual(said.count("・"), 12)
        self.assertIn("更早的 8 組", said)
        self.assertIn("訊息0", self.tool(what="notices", query="同學0")["content"][0]["text"])

    async def test_a_code_never_gets_stored_even_if_the_phone_missed_it(self):
        await self.opened()
        with mock.patch.object(guard_events, "note") as note:
            await self.give(notice("簡訊", "台灣銀行", "您的驗證碼為 482913，5 分鐘內有效", time.time()),
                            notice("蝦皮", "", "訂單編號 88120456 已出貨", time.time()))
        self.assertIn(mock.call("app_notice_code", "code", "mask", "app.facts", 1), note.call_args_list)
        self.assertNotIn("482913", "\n".join(self.db.iterdump()))
        said = self.chat()
        self.assertIn(app_phone.MASKED, said)
        self.assertIn("88120456", said)

    async def test_which_app_he_is_on_and_how_long(self):
        await self.opened()
        now = time.time()
        await self.give(using("Threads", now - 1500, now - 900))
        await self.give(using("LINE", now - 840, now - 600))
        await self.give(using("LINE", now - 840, now - 20))      # 還開著，時間往後推
        said = self.chat()
        self.assertIn("LINE 14 分鐘、Threads 10 分鐘", said)
        self.assertIn("他現在手機上開著 LINE", said)
        await self.give(using("LINE", now - 840, now))
        self.assertNotIn("LINE", self.chat())                     # 同一個 App 不每句都說
        await self.give(using("地圖", now - 15, now - 5))          # 只開一下子的，問了也要說得出來
        text = self.tool(what="apps")["content"][0]["text"]
        self.assertIn("Threads 10 分鐘", text)
        self.assertRegex(text.splitlines()[1], "地圖，不到 1 分鐘$")

    async def test_it_goes_into_the_same_memory(self):
        await self.opened()
        noon = time.mktime((*time.localtime(time.time() - 86400)[:3], 12, 0, 0, 0, 0, -1))
        await self.give(notice("LINE", "小明", "晚上吃火鍋嗎", noon), using("Threads", noon, noon + 4800))
        app_phone.looked(self.db, "看了他手機的行事曆", noon)
        found = " ".join(row[2] for row in line_selfmem.facts(self.db, OWNER, noon - 3600))
        for word in ("他手機上 LINE 來了 1 則通知：小明：晚上吃火鍋嗎", "他手機用了 Threads 1 小時 20 分鐘", "我看了他手機的行事曆"):
            self.assertIn(word, found)
        (_src, _at, day, _source), = line_selfmem.day_digests(self.db, OWNER, noon - 86400, time.time())
        for word in ("他手機來了 1 則通知（LINE 1）", "他手機用了 Threads 1 小時 20 分鐘", "我看了他手機的行事曆"):
            self.assertIn(word, day)
        self.assertNotIn("火鍋", day)                             # 內容不進每日一句，要看用工具

    async def test_old_ones_go_after_the_days_he_picked(self):
        await self.opened()
        now = time.time()
        await self.give(notice("LINE", "舊", "五天前", now - 5 * 86400))
        xl_app_run.set_option(self.db, OWNER, "xl_phone_days", "3")
        await self.give(notice("LINE", "新", "剛剛", now))
        self.assertEqual([row[0] for row in self.db.execute("SELECT text FROM phone_notices")], ["剛剛"])

    async def test_nonsense_is_skipped(self):
        await self.opened()
        now = time.time()
        odd = [{"kind": "notice"}, {"kind": "notice", "id": "x", "pkg": "a", "at": now}, {"kind": "using", "pkg": "a", "at": now, "until": "x"},
               {"kind": "using", "pkg": "a", "at": now - 10, "until": True}, {"kind": "notice", "id": ["x"], "pkg": {"a": 1}, "text": "嗨"}]
        self.assertEqual(await self.give(*odd, notice("LINE", "", "好的那則", now)), {"ok": True})
        self.assertEqual([row[0] for row in self.db.execute("SELECT text FROM phone_notices")], ["好的那則"])


class Muted(Phone):
    """哪個 App 的通知不用再跟她說：她決定，他看得到、改得回。"""

    def text(self, **args):
        got = self.tool(**args)
        return got["content"][0]["text"], bool(got.get("isError"))

    async def test_she_turns_one_app_off_and_on_herself(self):
        await self.opened()
        now = time.time()
        await self.give(notice("蝦皮 購物", "", "限時特賣", now - 60), notice("LINE", "小明", "在嗎", now - 50))
        said, bad = self.text(what="mute", app="蝦皮購物")          # 空白、大小寫不同也對得上
        self.assertFalse(bad)
        self.assertIn("蝦皮 購物 的通知不再主動跟我說", said)
        self.assertIn("我都不會自己知道", said)   # 她知道關掉以後連急的也不會看到，才不會答應做不到的
        self.assertEqual(__import__("xl_work").tool_summary(["mcp__mylog__his_phone", "pwsh"]), "看手機、跑指令")
        for told in (self.chat(), "\n".join(app_phone.facts(self.db, now, OWNER, idle=True))):
            self.assertIn("在嗎", told)
            self.assertNotIn("特賣", told)                          # 聊天和醒來都不帶
        said, _ = self.text(what="notices")
        self.assertIn("限時特賣", said)                             # 還是收著、翻得到
        self.assertIn("我關掉、不主動跟我說的：蝦皮 購物", said)
        await self.give(notice("蝦皮 購物", "", "又特賣", now - 40))
        self.assertEqual(self.chat(), "")                           # 只有關掉的來，整段都不出現
        self.assertFalse(self.text(what="unmute", app="蝦皮 購物")[1])
        await self.give(notice("蝦皮 購物", "", "你的包裹到了", now - 30))
        said = self.chat()
        self.assertIn("包裹到了", said)
        self.assertNotIn("又特賣", said)                            # 關著的時候來的不補說
        self.assertIn("我決定 蝦皮 購物 的通知不用再跟我說", " ".join(row[2] for row in line_selfmem.facts(self.db, OWNER, now - 3600)))

    async def test_a_name_she_got_wrong_changes_nothing(self):
        await self.opened()
        await self.give(notice("LINE", "小明", "在嗎", time.time()))
        for args in ({"app": "賴"}, {"app": ""}, {}):
            said, bad = self.text(what="mute", **args)
            self.assertTrue(bad)
            self.assertIn("LINE", said)
        self.assertEqual(app_phone.muted(self.db), [])
        self.assertTrue(self.text(what="unmute", app="LINE")[1])
        self.assertEqual([self.text(what="mute", app="line")[1] for _ in range(2)], [False, False])   # 說兩次一樣
        self.assertEqual(len(app_phone.muted(self.db)), 1)

    async def test_he_sees_it_on_the_phone_and_gives_it_back_and_she_knows(self):
        await self.opened()
        self.assertIn("phone_muted", self.live.app.caps())
        self.assertEqual((await self.phone.call("phone_muted"))[1], {"ok": True, "apps": []})
        await self.give(notice("LINE", "小明", "在嗎", time.time()))
        self.text(what="mute", app="LINE")
        (one,) = (await self.phone.call("phone_muted"))[1]["apps"]
        self.assertEqual(one["app"], "LINE")
        for _ in range(2):   # 斷線重送：一樣
            self.assertEqual((await self.phone.call("phone_muted", back="LINE"))[1], {"ok": True, "apps": []})
        self.chat()
        await self.give(notice("LINE", "小明", "回我", time.time()))
        self.assertIn("回我", self.chat())
        woke = his_acts.facts(self.db, OWNER, time.time(), idle=True)
        self.assertEqual(sum("把手機上 LINE 的通知改回會跟你說" in line for line in woke), 1)
        self.assertEqual((await self.phone.call("phone_muted", back=["x"]))[1]["why"], "bad_request")

    async def test_only_one_person_goes_quiet(self):
        """只關一個人或群組：同一個 App 裡別人的照樣看得到。"""
        await self.opened()
        now = time.time()
        await self.give(notice("LINE", "團購 (12)", "還差兩份", now - 90), notice("LINE", "小明", "在嗎", now - 80), notice("Gmail", "團購", "信", now - 70))
        self.chat()
        said, bad = self.text(what="mute", app="line", who="團購")
        self.assertFalse(bad)
        self.assertIn("LINE 裡「團購」的通知不再主動跟我說", said)
        self.assertIn("LINE 裡別人的照樣會跟我說", said)
        await self.give(notice("LINE", "團購 (13)", "再不喊就截止", now - 60), notice("LINE", "小明", "晚上吃什麼", now - 50),
                        notice("LINE", "團購二群", "新開團", now - 45), notice("Gmail", "團購", "你的訂單", now - 40))   # 很像但不是同一個
        for told in (self.chat(), "\n".join(app_phone.facts(self.db, now, OWNER, idle=True))):
            self.assertNotIn("截止", told)
            for word in ("晚上吃什麼", "新開團", "你的訂單"):
                self.assertIn(word, told)
        self.assertIn("截止", self.text(what="notices")[0])                 # 翻得到
        (one,) = (await self.phone.call("phone_muted"))[1]["apps"]
        self.assertEqual((one["app"], one["say"]), ("LINE｜團購", "LINE 裡「團購」的通知"))
        (row,) = line_web_panel.her_life(self.db, OWNER)["hers"]
        self.assertEqual(row["label"], "你手機上 LINE 裡「團購」的通知")
        self.assertIsNone(app_locks.check(row["op"], settings_doc.known))
        self.assertEqual((await self.phone.call("phone_muted", back="LINE｜團購"))[1], {"ok": True, "apps": []})   # 他改回來
        await self.give(notice("LINE", "團購 (14)", "到貨了", now - 30))
        self.assertIn("到貨了", self.chat())

    async def test_one_person_and_the_whole_app(self):
        await self.opened()
        await self.give(notice("LINE", "小明", "在嗎", time.time()))
        said, bad = self.text(what="mute", app="LINE", who="小華")          # 名字不對：列出看過的
        self.assertTrue(bad)
        self.assertIn("LINE｜小明", said)
        self.assertFalse(self.text(what="mute", app="LINE｜小明")[1])       # 照清單整串抄也行
        self.assertFalse(self.text(what="mute", app="LINE")[1])
        self.assertIn("整個關掉的", self.text(what="unmute", app="LINE", who="小明")[0])   # 說實話：整個 App 還關著
        self.assertEqual([app for app, _at in app_phone.muted(self.db)], ["LINE"])

    async def test_he_sees_it_on_the_computers_page_too(self):
        await self.opened()
        await self.give(notice("LINE", "小明", "在嗎", time.time()))
        self.text(what="mute", app="LINE")
        (row,) = line_web_panel.her_life(self.db, OWNER)["hers"]
        self.assertEqual((row["label"], row["old"], row["new"]), ("你手機上 LINE 的通知", "跟她說", "不用跟她說"))
        self.assertIsNone(app_locks.check(row["op"], settings_doc.known))   # 從手機那一頁按也接
        said = await line_web_panel.act(self.db, None, OWNER, {"op": row["op"], "value": row["old"]}, {})
        self.assertIn("LINE 的通知之後有新的會再跟她說", said)
        self.assertEqual(line_web_panel.her_life(self.db, OWNER)["hers"], [])


class Asked(Phone):
    """她想看才看：工具（另一個行程）問 → 手機下一次收信帶走 → 回來。"""

    async def answer(self, what, reply, **args):
        """她叫工具，同時手機收信、照 reply 回。"""
        looking = asyncio.create_task(asyncio.to_thread(self.tool, what=what, **args))
        asked = []
        while not asked and not looking.done():
            _, body = await self.phone.call("events", box=self.phone.box, after=self.phone.last, addr_n=99, wait=1, can=[*CAN, "wants"])
            asked = body.get("wants", [])
        for one in asked:
            self.assertEqual((await self.phone.call("phone_answer", id=one["id"], answer=reply))[1], {"ok": True})
        return asked, await looking

    async def test_the_album_and_one_photo(self):
        await self.opened()
        asked, got = await self.answer("photos", {"ok": True, "rows": [
            {"id": "31", "name": "IMG_2001.jpg", "at": 1767000000, "album": "Camera"}]}, n=5)
        self.assertEqual([(one["what"], one["n"]) for one in asked], [("photos", 5)])
        self.assertIn("id 31｜", got["content"][0]["text"])
        asked, got = await self.answer("photo", {"ok": True, "photo": {"name": "IMG_2001.jpg", "at": 1767000000, "album": "Camera", "data": JPEG}}, id="31")
        self.assertEqual(asked[0]["photo"], "31")
        self.assertEqual(got["content"][1], {"type": "image", "data": JPEG, "mimeType": "image/jpeg"})
        self.assertNotIn(JPEG, "\n".join(self.db.iterdump()))     # 看完就不留
        self.assertIn("看了他手機相簿", "\n".join(text for _i, _at, text in app_phone.recent(self.db, 0)))

    async def test_the_calendar(self):
        await self.opened()
        asked, got = await self.answer("calendar", {"ok": True, "rows": [
            {"start": "2026-12-30 19:00", "end": "21:00", "title": "聚餐", "place": "河邊"}]}, days=3)
        self.assertEqual(asked[0]["days"], 3)
        self.assertIn("2026-12-30 19:00～21:00｜聚餐｜河邊", got["content"][0]["text"])

    async def test_no_permission_and_no_phone_say_so(self):
        await self.opened()
        _asked, got = await self.answer("calendar", {"ok": False, "why": "permission"})
        self.assertTrue(got["isError"])
        self.assertIn("還沒開這個權限", got["content"][0]["text"])
        with mock.patch.object(app_phone, "WAIT", 0.1), mock.patch.object(app_phone.tool, "__kwdefaults__", {"sees": True, "wait": 0.1}):
            got = await asyncio.to_thread(self.tool, what="photos")
        self.assertIn("沒連著", got["content"][0]["text"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM phone_asks").fetchone()[0], 0)

    async def test_an_old_phone_is_never_asked_and_late_answers_do_nothing(self):
        await self.opened()
        app_phone.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO phone_asks (id, at, ask) VALUES ('a', ?, ?)", (time.time(), json.dumps({"what": "photos"})))
        _, body = await self.phone.call("events", box=self.phone.box, after=self.phone.last, wait=0, can=CAN)
        self.assertNotIn("wants", body)
        self.assertEqual((await self.phone.call("phone_answer", id="nobody", answer={"ok": True}))[1], {"ok": True})
        self.assertEqual((await self.phone.call("phone_answer", id="a", answer="x"))[1]["why"], "bad_request")


if __name__ == "__main__":
    unittest.main()

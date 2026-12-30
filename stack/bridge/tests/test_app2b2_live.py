"""從手機的角度走一遍，對的是真的電腦端——歷史、搜尋、設定頁、我們的事、月曆、提醒的「改」、再按一次。

門口、加解密、收件匣、封存庫、設定頁的狀態和動作（app.app_panel）都是真的，資料庫是暫存的、內容是假的；只有腦是假的。
要先裝門口的套件（jwcrypto、segno）。"""
import base64
import datetime
import hashlib
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_memory_backup  # noqa: E402
import line_nightly  # noqa: E402
import line_ownlife  # noqa: E402
import line_schedule  # noqa: E402
import xl_bond  # noqa: E402
import xl_diary  # noqa: E402
from line_context import LineContext  # noqa: E402
from tests.test_app1_run import OWNER  # noqa: E402
from tests.test_app2_live import PhoneLive  # noqa: E402
from tests.test_app2_phone import NewPhone, buttons, named  # noqa: E402
from tests.test_app2b2_ours import NOON, png  # noqa: E402
from tests.test_olddel2 import FakeWebui  # noqa: E402

NEW = {"history", "search", "panel", "bond", "calendar"}


class Web(FakeWebui):
    async def call(self, *_a, **_kw):
        return []


class Second(PhoneLive):
    def setUp(self):
        super().setUp()
        folder = Path(self.tmp.name)
        self.context = LineContext(str(folder / "line_archive.sqlite3"), embedder=False)
        self.addCleanup(self.context.db.close)
        self.context.db.executescript(line_nightly.SCHEMA)
        web = Web()
        web.context = self.context
        self.host_app = types.SimpleNamespace(state=types.SimpleNamespace(webui=web, dsh=None, channels={}))
        (folder / "shots").mkdir()
        for patch in (mock.patch.object(line_memory_backup, "FOLDER", folder / "no-backups"),
                      mock.patch.object(line_ownlife, "SHOT_DIR", str(folder / "shots")),
                      mock.patch.object(app.schedule_host, "owner", lambda *_a: OWNER)):
            patch.start()
            self.addCleanup(patch.stop)

    def hooks(self):
        more = app.app_hooks(self.db, None, self.channels, self.host_app)
        return {**super().hooks(), "archive": more["archive"], "panel": more["panel"]}

    async def get(self, op, /, **body):
        status, answer = await self.phone.call(op, **body)
        self.assertEqual(status, 200, answer)
        return answer

    async def act(self, op, value, ident=None, **more):
        return await self.get("panel_act", id=ident or str(uuid.uuid4()), op=op, value=value, **more)


class Caps(Second):
    async def test_only_what_is_connected_is_promised(self):
        live = await self.opened()
        self.assertLessEqual(NEW, set((await self.get("status"))["caps"]))
        for name in ("archive", "panel"):
            without = {key: hook for key, hook in self.hooks().items() if key != name}
            with mock.patch.object(live, "hooks", without):
                asks = live.asks()
            self.assertEqual("panel_act" in asks, name != "panel")
            self.assertEqual("history" in asks, name != "archive")

    async def test_the_console_opens_the_pages_only_on_a_phone_that_can(self):
        await self.opened()
        await self.phone.poll()
        card = await self.phone.view("console")
        self.assertEqual([action["view"] for action in buttons(card) if str(action.get("view")).startswith("page:")],
                         ["page:panel", "page:panel/mem", "page:diary", "page:calendar"])


class FirstBatch(NewPhone):
    can = [word for word in NewPhone.can if word != "page"]


class OldPhone(Second):
    phone_class = FirstBatch

    async def test_a_first_batch_phone_sees_no_page_button(self):
        await self.opened()
        await self.phone.poll()
        self.assertNotIn("page:", json.dumps(await self.phone.view("console"), ensure_ascii=False))


class Talk(Second):
    def turn(self, n, said, reply):
        self.context.record_turn("main", str(uuid.uuid4()), said, str(uuid.uuid4()), reply, ts=NOON + n * 60)

    async def test_history_and_search(self):
        await self.opened()
        for n in range(8):
            self.turn(n, f"假的問題 {n}", f"假的回答 {n}")
        page = await self.get("history", limit=10)
        self.assertEqual([item["text"] for item in page["items"]][-2:], ["假的問題 7", "假的回答 7"])
        self.assertTrue(page["more"])
        older = await self.get("history", limit=10, before=page["next"])
        self.assertEqual((len(older["items"]), older["more"]), (6, False))
        found = await self.get("search", q="回答 3", limit=5)
        self.assertEqual([item["text"] for item in found["items"]], ["假的回答 3"])
        around = await self.get("history", limit=4, around=found["items"][0]["key"])
        self.assertIn("假的回答 3", [item["text"] for item in around["items"]])
        self.assertEqual((await self.get("search", q=" ", limit=5))["why"], "bad_request")

    async def test_the_archive_being_away_is_a_sentence_not_an_error(self):
        live = await self.opened()
        self.host_app.state.webui = None   # 剛開機，封存還沒接上
        self.assertEqual((live.app.caps().count("history"), (await self.get("history", limit=5))["why"]), (1, "busy"))


class Panel(Second):
    async def test_page_state_and_status(self):
        await self.opened()
        page = await self.get("panel_page", name="panel", have="")
        self.assertIn("window.xlReceive", page["html"])
        self.assertNotIn("html", await self.get("panel_page", name="panel", have=page["version"]))
        got = await self.get("panel_state")
        self.assertTrue(got["data"]["spend"])
        self.assertTrue((await self.get("panel_status"))["ok"])

    async def test_a_change_is_real_and_done_once(self):
        await self.opened()
        ident = str(uuid.uuid4())
        first = await self.act("voice", "off", ident)
        self.assertTrue(first["data"]["notice"], first)
        self.assertEqual(await self.act("voice", "off", ident), first)
        self.assertEqual(self.db.execute("SELECT count(*) FROM app_inbox WHERE key=?", ("self:" + ident,)).fetchone()[0], 0)

    async def test_diary_and_pet_chats(self):
        await self.opened()
        xl_diary.write(self.db, "2026-12-20", "假日記", now=NOON)
        got = await self.get("panel_diary", day="", version=None)
        self.assertEqual((got["data"]["day"], got["data"]["entry"]["text"]), ("2026-12-20", "假日記"))
        self.assertEqual((await self.get("panel_pet_chats", n=30, bubbles=False))["data"]["items"], [])


class Ours(Second):
    async def test_things_a_month_a_day_and_the_photo(self):
        await self.opened()
        xl_bond.add(self.db, OWNER, "us", "一起看完假的片", src="her", now=NOON)
        path = Path(line_ownlife.SHOT_DIR) / "a.png"
        path.write_bytes(png(40, 30, 700_000))
        line_ownlife._shots_init(self.db)
        with self.db:
            self.db.execute("INSERT INTO ownlife_shots (path, name, mime, size, turn_at) VALUES (?,?,?,?,?)",
                            (str(path), "a.png", "image/png", path.stat().st_size, NOON))
        self.assertEqual((await self.get("bond", limit=5))["items"][0]["text"], "一起看完假的片")
        self.assertEqual((await self.get("calendar", month="2026-12"))["days"],
                         [{"day": "2026-12-20", "diary": False, "photos": 1, "things": 1}])
        photo = (await self.get("calendar", day="2026-12-20"))["photos"][0]
        parts = [await self.get("blob_get", id=photo["id"], part=0)]
        parts += [await self.get("blob_get", id=photo["id"], part=part) for part in range(1, parts[0]["parts"])]
        data = b"".join(base64.b64decode(part["data"]) for part in parts)
        self.assertGreater(len(parts), 1)
        self.assertEqual(hashlib.sha256(data).hexdigest(), hashlib.sha256(path.read_bytes()).hexdigest())


class Remind(Second):
    async def changed(self, label, value):
        _ident, answer = await self.press(named(self.phone.cards["view:remind"], label), value)
        self.assertTrue(answer["ok"], answer)
        return self.phone.cards["view:remind"]

    def remind(self, what, hours=3):
        now = line_schedule.now_taipei()
        return line_schedule.store(self.db, "line", OWNER, what, now + datetime.timedelta(hours=hours), "none", now)

    def row(self):
        return self.db.execute("SELECT text, due, done, repeat FROM reminders").fetchone()

    async def test_words_then_time(self):
        await self.opened()
        self.remind("倒垃圾")
        card = await self.phone.view("remind")
        self.assertEqual([action["label"] for action in buttons(card)][:2], ["改", "取消"])
        await self.press(named(card, "改"))
        self.assertEqual(self.phone.cards["view:remind"]["title"], "改提醒")
        card = await self.changed("改內容", "倒垃圾-和回收")
        self.assertEqual((self.row()["text"], card["sections"][0]["title"]), ("倒垃圾-和回收",) * 2)
        self.assertIn("原本是「倒垃圾」", card["sections"][0]["lines"][1])
        old = self.row()["due"]
        for bad in ("看不懂的時間", "2001-01-01 08:00"):
            self.assertIn("沒有改", (await self.changed("改時間", bad))["sections"][0]["lines"][1])
        self.assertEqual(self.row()["due"], old)
        card = await self.changed("改時間", "2099-01-02 08：30")   # 手機鍵盤的全形冒號也看得懂
        self.assertEqual(named(card, "改時間")["value"], "2099-01-02 08:30")
        self.assertEqual(datetime.datetime.fromtimestamp(self.row()["due"], line_schedule.TAIPEI).year, 2099)
        self.assertEqual((self.chat(), self.asked), ([], []))   # 不進聊天，也不叫她

    async def test_every_week_stays_every_week(self):
        await self.opened()
        self.remind("澆花")
        with self.db:
            self.db.execute("UPDATE reminders SET repeat='weekly'")
        await self.press(named(await self.phone.view("remind"), "改"))
        self.assertIn("重複", (await self.changed("改內容", "澆水"))["sections"][0]["lines"][0])
        self.assertEqual((self.row()["text"], self.row()["repeat"]), ("澆水", "weekly"))

    async def test_gone_and_not_his(self):
        await self.opened()
        self.remind("倒垃圾")
        await self.press(named(await self.phone.view("remind"), "改"))
        with self.db:
            self.db.execute("UPDATE reminders SET done=1")
        self.assertIn("找不到", str(await self.changed("改內容", "別的")))
        self.assertEqual(self.row()["text"], "倒垃圾")
        now = line_schedule.now_taipei()
        other = line_schedule.store(self.db, "line", "someone-else", "別人的", now + datetime.timedelta(hours=1), "none", now)
        self.assertIsNone(line_schedule.waiting_one(self.db, OWNER, other["id"]))

    async def test_a_full_list_still_has_the_add_button(self):
        await self.opened()
        for n in range(9):
            self.remind(f"第 {n} 件")
        card = await self.phone.view("remind")
        self.assertEqual(sum(action["label"] == "改" for action in buttons(card)), 8)
        self.assertTrue(named(card, "新增提醒"))


class Again(Second):
    async def test_add_can_be_pressed_twice(self):
        await self.opened()
        add = named(await self.phone.view("remind"), "新增提醒")
        self.assertTrue(add["again"])
        due = (line_schedule.now_taipei() + datetime.timedelta(hours=5)).strftime("%Y-%m-%d %H:%M")
        for what in ("澆花", "倒水"):
            async def parsed(*_a, **_kw):
                return {"ok": True, "text": what, "when": due, "repeat": "none"}   # noqa: B023  # 馬上就用掉
            with mock.patch.object(line_schedule.xl_quick, "ask_json", parsed):
                self.assertTrue((await self.press(add, what))[1]["ok"])
        self.assertEqual([row[0] for row in self.db.execute("SELECT text FROM reminders ORDER BY id")], ["澆花", "倒水"])


if __name__ == "__main__":
    unittest.main()

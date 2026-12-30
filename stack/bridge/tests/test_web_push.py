"""她主動說的話、提醒、早報送到電腦上的聊天頁：頁面開著、關著、重開都一則不漏、一則不多；
有接 Discord、App 的照原本送。真的排程、收件匣、聊天頁和封存庫；Discord 和 App 的手機是假的，全部在暫存裡。"""
import asyncio
import sqlite3
import sys
import time
import types
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app
import app_inbox
import discord_outbox
import his_acts
import line_deliver
import line_idle
import line_phrases
import line_schedule
import notify_route
import web_chat
import xl_app
import xl_app_run
import xl_idle
from test_p7_notify import CHAT, NOW, FakeWebUI, LineChannel, Wire, discord_chan, discord_ready
from test_web_chat import Case, hers
import transport
import discord_routes

SAID = {"主動說的": "剛剛看到一隻貓", "提醒": "倒垃圾", "早報": "早安"}


class Push(Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.wire = Wire()
        self.discord = None
        self.net = httpx.AsyncClient(transport=httpx.MockTransport(self.wire.handler))
        for patch in (mock.patch.object(transport.DiscordTransport, "pause", mock.AsyncMock()), mock.patch.object(transport.DiscordTransport, "sleep", mock.AsyncMock()),
                      mock.patch.object(line_idle, "kick", lambda *a, **k: None), mock.patch.object(line_schedule, "_old_morning_ok", lambda *a: True),
                      mock.patch.object(line_schedule, "build_morning", mock.AsyncMock(return_value="早安，今天台北晴。")),
                      mock.patch.object(line_phrases, "phrase", lambda db, sender, kind, **values: line_phrases.TEMPLATES[kind][0].format(**values)),
                      mock.patch.object(line_deliver, "standby_on", lambda *a, **k: False)):
            patch.start()
            self.addCleanup(patch.stop)
        self.sched_on()

    async def asyncTearDown(self):
        await self.net.aclose()
        await super().asyncTearDown()

    def sched_on(self):
        web = FakeWebUI()
        web.context = self.archive
        self.sched = line_schedule.Scheduler(self.db, self.net, LineChannel(), web, lambda *a: None, discord=lambda: self.discord)
        self.sched.care.tick = mock.AsyncMock()
        self.sched.sync_archive = lambda: None

    async def restart(self):
        await self.live_off()
        self.live_on()
        self.sched_on()

    def due(self):
        with self.db:
            self.db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at, origin) VALUES ('line', ?, '倒垃圾', ?, 'none', 0, '')",
                            (self.owner, NOW.timestamp() - 30))
        line_schedule.save_morning(self.db, {"channel": "line", "sender": self.owner, "enabled": 1, "at": "09:30", "city": "台北", "watch": "[]", "last_sent": ""})

    async def tick(self, minutes=0):
        await self.sched.tick(NOW + timedelta(minutes=minutes))
        for _ in range(200):
            if not self.sched.lanes.busy(f"morning:{self.owner}"):
                return
            await asyncio.sleep(0.01)

    async def three(self):
        """每一種各一則，走真的路：她用 say_to_him 說的、到點的提醒、早報。"""
        self.due()
        self.assertEqual(await line_idle._say(self.sched, self.db, self.owner, line_schedule.now_taipei(), {"text": SAID["主動說的"]}), ("sent", self.goes))
        await self.tick()

    goes = "web"

    async def page(self):
        """打開頁面看得到的；順便按到最早。"""
        _, got = await self.ask("/talk/api/open")
        items = got["items"]
        while got["more"]:
            _, got = await self.ask("/talk/api/older", before=got["next"])
            items = got["items"] + items
        return items

    def once(self, texts):
        for name, words in SAID.items():
            self.assertEqual(sum(words in text for text in texts), 1, f"{name}：{texts}")

    def facts(self):
        return xl_idle.left_facts(self.db).get(web_chat.UNSEEN, "")

    async def seen(self, upto):
        self.assertEqual((await self.ask("/talk/api/seen", upto=upto))[0], 200)


class OnlyThePage(Push):
    async def test_page_is_open(self):
        waiting = asyncio.create_task(self.ask("/talk/api/new", after=0, wait=20))
        await asyncio.sleep(0.1)
        await self.three()
        first = (await asyncio.wait_for(waiting, 5))[1]["items"]                       # 開著的頁面馬上拿到
        rows = first + await self.rows(first[-1]["seq"])
        self.once(hers(rows))
        await self.seen(rows[-1]["seq"])
        self.assertEqual(self.facts(), "")
        self.assertIn("在電腦上的聊天頁看到你主動說的話", "\n".join(his_acts.facts(self.db, self.owner, time.time(), idle=False)))
        self.once(hers(await self.page()))
        self.assertEqual((discord_outbox.pending(self.db), self.wire.discord), (0, []))

    def act(self):
        his_acts.init(self.db)
        return "\n".join(row[0] for row in self.db.execute("SELECT what FROM his_acts").fetchall()).replace("{me}", "我")

    async def test_page_was_closed(self):
        await self.three()
        self.assertRegex(self.facts(), r"^我主動說的話有 3 則放在電腦上的聊天頁，他還沒看到：\d\d/\d\d \d\d:\d\d「剛剛看到一隻貓」")
        self.assertEqual(self.act(), "")
        rows = await self.page()
        self.once(hers(rows))
        self.assertEqual({row["kind"] for row in rows}, {"first"})
        self.assertEqual([row["at"] for row in rows], sorted(row["at"] for row in rows))
        self.assertFalse(any(row["seen"] for row in rows))
        await self.seen(rows[-1]["seq"])
        self.assertTrue(all(row["seen"] for row in await self.page()))
        self.assertEqual((self.facts(), discord_outbox.pending(self.db)), ("", 0))

    async def test_restarted_in_between(self):
        await self.three()
        await self.restart()
        await self.tick(1)                       # 重開後排程再跑一次：不再響一次
        self.once(hers(await self.page()))
        await self.restart()
        self.once(hers(await self.page()))
        self.assertEqual(discord_outbox.pending(self.db), 0)

    async def test_stopped_while_a_reminder_is_going_out(self):
        """寫到一半壞掉：那一則改天再試，補上之後也只有一則。"""
        self.due()
        real, count = web_chat.Live.tell, []

        async def broken(live, *args, **kwargs):
            await real(live, *args, **kwargs)
            count.append(1)
            if len(count) == 1:
                raise sqlite3.OperationalError("disk")
        with mock.patch.object(web_chat.Live, "tell", broken):
            await self.tick()
            self.assertEqual(self.db.execute("SELECT done FROM reminders").fetchone()[0], 0)
            await self.restart()
            await self.tick(1)
        texts = hers(await self.page())
        self.assertEqual((sum("倒垃圾" in text for text in texts), sum("早安" in text for text in texts)), (1, 1), texts)
        self.assertEqual((self.db.execute("SELECT done FROM reminders").fetchone()[0], discord_outbox.pending(self.db)), (1, 0))

    async def test_held_ones_come_after_he_speaks(self):
        """他設的間隔擋下、先存著的：以前要去 Discord 才拿得到。"""
        app.hold_answer(self.db, "discord", self.owner, "週報：這週走了三萬步")
        self.assertEqual(await discord_outbox.carry(self.sched), 0)
        await self.send("aaaa-1111", "嗨")
        await self.until(lambda rows: "好喔" in hers(rows))
        with self.db:
            self.db.execute("UPDATE jobs SET received_at=received_at+1")
        sent = 0
        for _ in range(200):                                     # 畫面先有回覆，「她回完了」的記號晚一點才寫；正式的下一輪也會再試
            sent = await discord_outbox.carry(self.sched)
            if sent:
                break
            await asyncio.sleep(0.05)
        self.assertEqual(sent, 1)
        self.assertEqual(sum("三萬步" in text for text in hers(await self.page())), 1)

    async def test_system_notice_is_not_her(self):
        await self.sched.route("line", self.owner, "備份好了", role="settings")
        row, = await self.page()
        self.assertEqual((row["kind"], row["text"], self.facts()), ("note", "備份好了", ""))

    async def test_a_month_of_unseen_words_all_show(self):
        for n in range(90):
            await self.sched.route("line", self.owner, f"第 {n:02d} 則")
        self.assertEqual(hers(await self.page()), [f"第 {n:02d} 則" for n in range(90)])
        self.assertIn("90 則", self.facts())
        self.assertLess(len(self.facts()), 400)


class WithOthers(Push):
    """有接 Discord、App 的：原本那條路的結果和沒有聊天頁時一樣，聊天頁多看到同一則。"""
    goes = "discord"

    def phone(self, paired=1, healthy=True):
        inbox = app_inbox.Inbox(self.db)
        one = xl_app.XlApp(inbox, lambda: self.owner, None, typing=None, status=None, known=None, standby_on=lambda _who: False)
        return types.SimpleNamespace(app=one, healthy=lambda: healthy, hang=lambda *_: None, unfurl=lambda *_: None, health=lambda: {"phones": paired})

    async def way(self, discord, phone, prefer):
        """→ (Discord 收到的, App 收到的, 重試的, 說去了哪邊)。"""
        if discord:
            self.discord = discord_chan()
            discord_ready(self.db)
            transport.link(self.db, self.owner, "discord", "744444444444444444")
            for name, where in (("chat", CHAT), ("settings", "722222222222222222")):
                discord_routes.set_route(self.db, self.owner, name, where)
        discord_routes.set_setting(self.db, self.owner, notify_route.SETTING, prefer)
        with mock.patch.dict(xl_app_run.RUN, {"live": self.phone() if phone else None}):
            await self.three()
        app = [row[0] for row in self.db.execute("SELECT text FROM app_inbox ORDER BY seq").fetchall()] if phone else []
        return [(where, text) for where, text, _ in self.wire.discord], app, discord_outbox.pending(self.db)

    async def check(self, *how, goes):
        self.goes = goes
        with_page = await self.way(*how)
        self.once(hers(await self.page()))
        self.assertEqual({row["kind"] for row in await self.page() if row["role"] == "her"}, {"copy"})
        self.assertEqual(self.facts(), "")                       # 別的地方有收到，不說他沒看到
        said = [row[0] for row in self.db.execute("SELECT text FROM reachout_log").fetchall()]
        self.once(said)                                          # 她記得自己說過的，一份
        words = self.archive.db.execute("SELECT count(*) FROM archive WHERE content=?", (SAID["主動說的"],)).fetchone()[0]
        self.assertEqual(words, 1)
        self.wire.discord.clear()                                # 同樣的事，沒有聊天頁再做一次
        with self.db:
            for table in ("reminders", "morning_reports", "discord_outbox", "app_inbox", "reachout_log"):
                self.db.execute(f"DELETE FROM {table}")
        await self.live_off()
        self.sched_on()
        self.assertIsNone(line_schedule._page())
        self.assertEqual(await self.way(*how), with_page)
        return with_page

    async def test_only_discord(self):
        wire, app, waiting = await self.check(True, False, "Discord＋App", goes="discord")
        self.assertEqual((len(wire), app, waiting), (3, [], 0))

    async def test_only_the_app(self):
        wire, app, waiting = await self.check(False, True, "App", goes="app")
        self.assertEqual((wire, len(app), waiting), ([], 3, 0))

    async def test_both(self):
        wire, app, waiting = await self.check(True, True, "Discord＋App", goes="discord")
        self.assertEqual((len(wire), len(app), waiting), (3, 3, 0))

    async def test_app_without_discord_does_not_retry(self):
        """設定是預設的「Discord＋App」但沒接過 Discord：App 收下就好，不排永遠送不出去的重試。"""
        wire, app, waiting = await self.way(False, True, "Discord＋App")
        self.assertEqual((wire, len(app), waiting), ([], 3, 0))

    async def test_app_with_discord_down_still_retries(self):
        self.wire.status = 500
        wire, app, waiting = await self.way(True, True, "Discord＋App")
        self.assertEqual((wire, len(app), waiting), ([], 3, 3))

    async def test_talking_on_the_page_counts_as_just_talked(self):
        import last_heard
        with self.db:
            self.db.execute("INSERT INTO jobs(event_id, sender, received_at, sent_at, channel) VALUES('w1', ?, 4000000000, 4000000000, 'web')", (self.owner,))
        self.assertEqual(last_heard.from_jobs(self.db, self.owner), 4000000000)

    async def test_discord_is_down_for_a_moment(self):
        """暫時送不出去不算沒接：照原本存著重試，不改成只送聊天頁。"""
        self.wire.status = 500
        wire, _, waiting = await self.check(True, False, "Discord", goes="discord")
        self.assertEqual((wire, waiting), ([], 3))


if __name__ == "__main__":
    unittest.main()

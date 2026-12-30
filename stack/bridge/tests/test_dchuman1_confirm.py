"""送出後 Discord 沒回應（不知道送到沒）→ 先查頻道最近訊息，有就補 id，確定沒有才重送；查不到結果就不重送。
真的 Gateway＋HumanChannel＋app.discord_xl_send＋排程的重試，只有 Discord 是假的（httpx.MockTransport）；
不連 Discord、不打模型。假的 Discord 故意「不」照 nonce 去重，才看得出我們自己有沒有送兩次。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_outbox  # noqa: E402
import guard_events  # noqa: E402
import line_deliver  # noqa: E402
import line_outbox  # noqa: E402
import line_schedule  # noqa: E402
import notify_route  # noqa: E402
import transport  # noqa: E402
import xl_channel  # noqa: E402
from test_dchuman1 import BOT, GatewayBase  # noqa: E402
from test_g3_b1_xl_channel import CHAT, LINE_OWNER, HIS_ID, TOKEN, line_chan  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

try:
    import discord_confirm
except ImportError:
    discord_confirm = None

EPOCH = 1420070400000


async def nap(*_a, **_k):
    return None


class FakeDiscord:
    """posts[n]：第 n 次 POST 怎麼了（預設 ok）。arrived＝收下了但回應逾時；lost＝沒收到、逾時。looks：ok／fail／blind（沒權限＝空的）。"""

    def __init__(self, posts=(), looks="ok", patches=()):
        self.posts, self.looks, self.patches = list(posts), looks, list(patches)
        self.store, self.posted, self.looked, self.seq = [], [], 0, 0
        self.offset = 0.0  # Discord 的鐘比這台快幾秒

    def put(self, content, author=BOT, at=None, **extra):
        self.seq += 1
        ms = int(((time.time() if at is None else at) + self.offset) * 1000)
        row = {"id": str(((ms - EPOCH) << 22) + self.seq), "content": content.strip(), "author": {"id": author, "bot": author == BOT},
               "attachments": [], "embeds": [], **extra}
        self.store.append(row)
        return row

    def texts(self):
        return [m["content"] for m in self.store if m["author"]["id"] == BOT]

    def reply(self, status, body=None):
        stamp = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() + self.offset))
        return httpx.Response(status, json=body, headers={"date": stamp})

    def handler(self, request):
        path = request.url.path
        if path.endswith("/typing"):
            return httpx.Response(204)
        if request.method == "POST" and path.endswith("/messages"):
            how = self.posts.pop(0) if self.posts else "ok"
            body = request.content
            data = json.loads(body) if body[:1] == b"{" else {"content": "", "files": True}
            self.posted.append(data.get("content", ""))
            if how == "lost":
                raise httpx.ReadTimeout("no answer")
            if how == "refused":
                return self.reply(403, {"code": 50013})
            row = self.put(data.get("content", ""), attachments=[{"filename": "a.png"}] if data.get("files") else [])
            if how == "arrived":
                raise httpx.ReadTimeout("no answer")
            return self.reply(200, row)
        if request.method == "PATCH":
            how = self.patches.pop(0) if self.patches else "ok"
            ident, data = path.rsplit("/", 1)[1], json.loads(request.content)
            row = next((m for m in self.store if m["id"] == ident), None)
            if how == "lost":
                raise httpx.ReadTimeout("no answer")
            if row is not None and "content" in data:
                row["content"] = data["content"]
            if how == "arrived":
                raise httpx.ReadTimeout("no answer")
            return self.reply(200, row or {"id": ident})
        if request.method == "GET" and "/messages" in path:
            self.looked += 1
            if self.looks == "fail":
                raise httpx.ReadTimeout("no answer")
            if self.looks == "blind":
                return self.reply(200, [])
            if not path.endswith("/messages"):
                row = next((m for m in self.store if m["id"] == path.rsplit("/", 1)[1]), None)
                return self.reply(200, row) if row else self.reply(404, {})
            rows = self.store
            after = request.url.params.get("after")
            limit = int(request.url.params.get("limit", "50"))
            if after:
                rows = [m for m in rows if int(m["id"]) > int(after)][:limit]
            return self.reply(200, list(reversed(rows[-limit:])))
        return httpx.Response(200, json={})


class ConfirmBase(GatewayBase):
    """收一句 → 假大腦回 self.reply → 真的送到假 Discord。"""

    def setUp(self):
        super().setUp()
        transport.DISCORD_RECENT.clear()
        self.xl.react = None
        channels = {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")}
        self.gateway = gw.Gateway(self.db, channels, app.enqueue, None, hooks={
            "xl_send": app.discord_xl_send, "xl_host": xl_channel.LocalHost(self.host), "fast": app.is_fast,
            "hold": self.hold})
        self.gateway.bot_id, self.gateway.typing, self.xl = int(BOT), (lambda *a, **k: None), self.gateway.xl
        self.xl.react = None
        patches = [mock.patch.object(transport.DiscordTransport, "sleep", nap)]
        if discord_confirm is not None:
            patches.append(mock.patch.object(discord_confirm, "sleep", nap))
            patches.append(mock.patch.object(discord_confirm, "ME", BOT))
            discord_confirm.CLAIMED.clear()
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        # 重試查表用：主人的 #夥伴 登記成 CHAT
        patch = mock.patch.object(notify_route, "discord_target", lambda *a, **k: CHAT)
        patch.start()
        self.addCleanup(patch.stop)

    def talk(self, dc, *replies, text="在嗎"):
        """他說幾句、她各回一句。"""
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(dc.handler)) as http:
                self.gateway.http = http
                for reply in replies:
                    self.reply = reply
                    self.turns = n = getattr(self, "turns", 0) + 1
                    event = f"m{6000 + n}"
                    dc.put(text, HIS_ID)
                    self.enqueue_(f"{text}{n}", event)
                    await self.xl.forward(self.job(f"{text}{n}", event))
                    self.think()
                    while await self.xl.pump_once(0):
                        pass
                self.gateway.http = None
        asyncio.run(go())

    def enqueue_(self, text, event):
        now = time.time()
        return app.enqueue(self.db, self.gateway.channels["discord"], [(event, LINE_OWNER, text, CHAT, int(now * 1000))], now,
                           route=self.xl.route)

    def later(self, dc, minutes=3):
        """過幾分鐘，排程的重試跑一次。"""
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(dc.handler)) as http:
                sched = line_schedule.Scheduler(self.db, http, line_chan(), None, hold=self.hold)
                sched.discord_channel = lambda: self.gateway.channels["discord"]
                return await discord_outbox.flush(sched, time.time() + minutes * 60)
        transport.DISCORD_RECENT.clear()
        return asyncio.run(go())

    def waiting(self):
        return discord_outbox.pending(self.db, LINE_OWNER)

    def states(self):
        return [r[0] for r in self.hostdb.execute("SELECT state FROM ob_outbox ORDER BY rowid")]


class ChatReply(ConfirmBase):
    def test_arrived_gets_its_id_and_is_not_sent_again(self):
        dc = FakeDiscord(["arrived"])
        self.talk(dc, "我剛剛去看了那篇")
        self.later(dc)
        self.assertEqual(dc.texts(), ["我剛剛去看了那篇"])
        self.assertEqual((self.states(), self.waiting(), self.held), (["sent"], 0, []))
        self.assertEqual(self.xl._last.ids, [dc.store[-1]["id"]])  # noqa: SLF001

    def test_lost_is_sent_again_once(self):
        dc = FakeDiscord(["lost"])
        self.talk(dc, "晚安啦")
        self.later(dc)
        self.assertEqual(dc.texts(), ["晚安啦"])
        self.assertEqual((self.states(), self.waiting()), (["sent"], 0))

    def test_lookup_failure_never_resends_and_is_looked_up_later(self):
        dc = FakeDiscord(["arrived"], looks="fail")
        with self.assertLogs("buddy", "WARNING") as logs:
            self.talk(dc, "這句不能送兩次")
            self.later(dc)
            self.later(dc, 8)
        self.assertEqual(dc.texts(), ["這句不能送兩次"])
        self.assertEqual(len(dc.posted), 1)  # 查不到結果：一次都不再送
        self.assertEqual((self.states(), self.waiting()), (["unknown"], 1))
        self.assertNotIn("這句不能送兩次", "\n".join(logs.output))
        dc.looks = "ok"  # 下次有機會：查到了，補成送到，不再送
        self.later(dc, 12)
        self.assertEqual(dc.texts(), ["這句不能送兩次"])
        self.assertEqual((self.waiting(), self.held), (0, []))

    def test_found_later_clears_the_unsure_note_she_sees(self):
        dc = FakeDiscord(["arrived"], looks="fail")
        self.talk(dc, "這句後來查到了")
        # 正式環境 bridge 和 xl-host 共用同一個資料庫；測試是兩個，把那一列搬過來
        rid = self.hostdb.execute("SELECT request_id FROM ob_outbox").fetchone()[0]
        key, = line_outbox.reserve(rid, "discord", CHAT, 1, sender=LINE_OWNER, db=self.db)
        line_outbox.mark(key, "sending", db=self.db)
        line_outbox.mark(key, "unknown", db=self.db)
        dc.looks = "ok"
        self.later(dc)
        self.assertEqual(line_outbox.state(key, db=self.db), "sent")

    def test_lookup_failure_then_really_missing_is_sent_late(self):
        dc = FakeDiscord(["lost"], looks="fail")
        self.talk(dc, "其實沒送到")
        self.assertEqual(dc.texts(), [])
        dc.looks = "ok"
        self.later(dc)
        self.assertEqual((dc.texts(), self.waiting()), (["其實沒送到"], 0))

    def test_his_same_words_are_not_hers(self):
        dc = FakeDiscord(["lost"])
        self.talk(dc, "好啊", text="好啊")
        dc2 = [m for m in dc.store if m["content"] == "好啊" and m["author"]["id"] == BOT]
        self.assertEqual(len(dc2), 1)

    def test_he_typed_the_same_words_right_after(self):
        dc = FakeDiscord(["lost"], looks="fail")
        self.talk(dc, "好啊")
        dc.put("好啊", HIS_ID)
        dc.looks = "ok"
        self.later(dc)
        self.assertEqual(dc.texts(), ["好啊"])  # 那句是他打的，她的還是要送到

    def test_she_means_it_twice(self):
        dc = FakeDiscord(["ok", "lost"])
        self.talk(dc, "哈哈哈", "哈哈哈")
        self.assertEqual(dc.texts(), ["哈哈哈", "哈哈哈"])

    def test_twice_and_the_second_arrived_without_answer(self):
        dc = FakeDiscord(["ok", "arrived"])
        self.talk(dc, "哈哈哈", "哈哈哈")
        self.later(dc)
        self.assertEqual(dc.texts(), ["哈哈哈", "哈哈哈"])

    def test_same_words_from_yesterday_do_not_count(self):
        dc = FakeDiscord(["lost"])
        dc.put("早安", at=time.time() - 600)
        self.talk(dc, "早安")
        self.assertEqual(dc.texts(), ["早安", "早安"])

    def test_bubbles_after_the_unsure_one_still_go_out_in_order(self):
        dc = FakeDiscord(["ok", "arrived", "ok"])
        self.talk(dc, "第一段在說海邊的事。\n\n第二段在說晚餐的事。\n\n第三段在說明天的事。")
        self.later(dc)
        self.assertGreater(len(dc.posted), 1)
        self.assertEqual("".join(dc.texts()), "第一段在說海邊的事。第二段在說晚餐的事。第三段在說明天的事。")

    def test_one_long_bubble_cut_half_way_only_sends_the_rest(self):
        a, b = "甲" * 1500 + "。", "乙" * 1500 + "。"
        dc = FakeDiscord(["ok", "lost", "lost", "lost", "lost"])
        job = {"reply": CHAT, "sender": LINE_OWNER, "received_at": time.time(), "event_id": "m1"}
        dc.put("在嗎", HIS_ID)

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(dc.handler)) as http:
                self.gateway.http = http
                ok, result = await self.xl._send(job, f"{a}\n\n{b}")  # noqa: SLF001
                self.assertEqual((ok, result), (False, "not_sent"))
                self.xl._retry(LINE_OWNER, [f"{a}\n\n{b}", "後面那個泡泡"], "r1")  # noqa: SLF001
                self.gateway.http = None
        asyncio.run(go())
        dc.posts = []
        self.later(dc)
        self.assertEqual(dc.texts()[:2], [a, b + "\n\n後面那個泡泡"])
        self.assertEqual("".join(dc.texts()).count("甲"), 1500)

    def test_no_permission_to_read_history_is_unsure_not_missing(self):
        dc = FakeDiscord(["arrived"], looks="blind")
        self.talk(dc, "看不到紀錄")
        self.later(dc)
        self.assertEqual((dc.texts(), len(dc.posted), self.waiting()), (["看不到紀錄"], 1, 1))

    def test_looked_up_hours_later_after_a_lot_of_talk(self):
        dc = FakeDiscord(["arrived"], looks="fail")
        self.talk(dc, "埋在很上面的那句")
        for n in range(130):
            dc.put(f"聊別的{n}", HIS_ID, at=time.time() + 5 + n)
        dc.looks = "ok"
        self.later(dc)
        self.assertEqual((dc.texts(), self.waiting()), (["埋在很上面的那句"], 0))

    def test_discord_clock_two_minutes_off(self):
        for offset in (-120.0, 120.0):
            with self.subTest(offset=offset):
                dc = FakeDiscord(["ok", "arrived"])
                dc.offset = offset
                self.talk(dc, "第一句話", "第二句話")
                self.later(dc)
                self.assertEqual(dc.texts()[-2:], ["第一句話", "第二句話"])
                self.assertEqual(len(dc.posted), 2)

    def test_plain_refusal_still_retries_without_looking(self):
        """正常反例：Discord 明白說沒收（403）→ 照原本的重試，不用查、也不會被「查不到」擋住。"""
        dc = FakeDiscord(looks="fail")
        real, dc.handler = dc.handler, lambda r: httpx.Response(403, json={}) if r.method == "POST" else real(r)
        self.talk(dc, "被退回的這句")
        dc.handler = real
        self.later(dc)
        self.assertEqual((dc.texts(), dc.looked, self.waiting()), (["被退回的這句"], 0, 0))

    def test_never_connected_still_retries_without_looking(self):
        """正常反例：根本沒連上 → 一定沒送到，照原本的重試，不查、不擋。"""
        dc = FakeDiscord(looks="fail")
        real = dc.handler

        def down(request):
            if request.method == "POST":
                raise httpx.ConnectError("down")
            return real(request)
        dc.handler = down
        self.talk(dc, "斷線時的這句")
        dc.handler = real
        self.later(dc)
        self.assertEqual((dc.texts(), dc.looked, self.waiting()), (["斷線時的這句"], 0, 0))

    def test_interim_edit_that_landed_is_not_posted_again(self):
        dc = FakeDiscord(patches=["arrived"])
        note = dc.put("處理中…")
        job = {"reply": CHAT, "sender": LINE_OWNER, "received_at": time.time(), "event_id": "m1"}

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(dc.handler)) as http:
                self.gateway.http = http
                ok, _ = await self.xl._send(job, "查好了，是明天", edit=note["id"])  # noqa: SLF001
                self.assertTrue(ok)
                self.gateway.http = None
        asyncio.run(go())
        self.assertEqual((dc.texts(), dc.posted), (["查好了，是明天"], []))


class Proactive(ConfirmBase):
    """她主動說的（不經過大腦那條）：以前逾時會被當成沒送到，幾分鐘後用新的 nonce 再送一次。"""

    def push(self, dc, text):
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(dc.handler)) as http:
                sched = line_schedule.Scheduler(self.db, http, line_chan(), None, hold=self.hold)
                sched.discord_channel = lambda: self.gateway.channels["discord"]
                sched.targets = lambda *a, **k: ("discord",)
                return await sched.route("line", LINE_OWNER, text, kind="reachout")
        dc.put("昨天那個", HIS_ID)
        return asyncio.run(go())

    def test_arrived_is_not_sent_twice(self):
        dc = FakeDiscord(["arrived"] + ["lost"] * 3)
        self.push(dc, "在忙嗎")
        self.later(dc)
        self.assertEqual((dc.texts(), self.waiting()), (["在忙嗎"], 0))

    def test_unsure_of_one_does_not_stick_to_the_next(self):
        """前一則沒有結論、也沒進佇列（例如 LINE 已經送到）；下一則根本沒送出去 → 不能被當成前一則、查到就刪掉。"""
        dc = FakeDiscord(["arrived"], looks="fail")

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(dc.handler)) as http:
                sched = line_schedule.Scheduler(self.db, http, line_chan(), None, hold=self.hold)
                sched.discord_channel = lambda: self.gateway.channels["discord"]
                sched.targets = lambda *a, **k: ("discord",)
                self.assertFalse(await sched._discord(LINE_OWNER, "chat", "第一則"))  # noqa: SLF001
                with mock.patch.object(notify_route, "discord_target", lambda *a, **k: None):
                    await sched.route("line", LINE_OWNER, "第二則")
        dc.put("昨天那個", HIS_ID)
        asyncio.run(go())
        dc.looks = "ok"
        self.later(dc)
        self.assertEqual((dc.texts(), self.waiting()), (["第一則", "第二則"], 0))

    def test_masked_text_cut_half_way_still_sends_the_rest(self):
        """原文裡有金鑰樣子的字（送出前會遮掉）：一樣對得上，後半段不會不見。"""
        key = "sk-" + "a1B2" * 12
        dc = FakeDiscord(["arrived"], looks="fail")
        self.push(dc, f"{key} " + "甲" * 1500 + "。\n\n" + "乙" * 1500 + "。")
        dc.looks = "ok"
        self.later(dc)
        self.assertEqual([("".join(dc.texts())).count(c) for c in "甲乙"], [1500, 1500])
        self.assertNotIn(key, "".join(dc.texts()))

    def test_lookup_failure_waits(self):
        dc = FakeDiscord(["arrived"], looks="fail")
        self.push(dc, "在忙嗎")
        for minutes in (3, 6, 9, 12, 15):  # 超過「重試幾次」也不會改存暫存區再帶出來（那也是送兩次）
            self.later(dc, minutes)
        self.assertEqual((dc.texts(), self.waiting(), self.held), (["在忙嗎"], 1, []))

    def test_unsure_for_a_day_is_logged_and_let_go(self):
        dc = FakeDiscord(["arrived"], looks="fail")
        self.push(dc, "在忙嗎")
        self.later(dc, 60 * 25)
        self.assertEqual((dc.texts(), self.waiting(), self.held), (["在忙嗎"], 0, []))
        self.assertIn(("discord_unsure", "gave_up", None), self.events)

    def test_really_missing_is_sent(self):
        dc = FakeDiscord(["lost"] * 8)
        self.push(dc, "在忙嗎")
        dc.posts = []
        self.later(dc)
        self.assertEqual((dc.texts(), self.waiting()), (["在忙嗎"], 0))


class OldDatabase(unittest.TestCase):
    def test_existing_queue_keeps_working(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE discord_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, "
                   "role TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, created_at REAL NOT NULL, "
                   "attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL)")
        db.execute("INSERT INTO discord_outbox (sender, role, kind, text, created_at, next_at) VALUES ('U1','chat','','舊的',1,1)")
        sent = []

        async def say(sender, role, text, kind="", **_):
            sent.append(text)
            return True
        sched = types.SimpleNamespace(db=db, hold=None, _discord=say)
        self.assertEqual(asyncio.run(discord_outbox.flush(sched, 10)), (1, 0))
        self.assertEqual((sent, discord_outbox.pending(db)), (["舊的"], 0))


class TailAfterUnsure(ConfirmBase):
    """一次說三句，第二句不知道送到沒、也查不到：第三句不能不見（xl_host._ack 把後面的交回來），順序不變、不重複。"""

    def test_third_bubble_survives(self):
        a, b, c = (f"第{n}段在說海邊的事，那天風很大，我們走了很久都沒有遇到人，後來才找到那家店坐下來休息。" for n in "一二三")
        for how in ("arrived", "lost"):
            with self.subTest(how=how):
                dc = FakeDiscord(["ok", how], looks="fail")
                self.talk(dc, f"{a}\n\n{b}\n\n{c}")
                dc.looks = "ok"
                self.later(dc)
                self.later(dc, 9)
                self.assertEqual("".join(dc.texts()).replace("\n", ""), a + b + c)


class SlowConfirm(ConfirmBase):
    """第二句確認得太久（超過 xlh_ack_timeout），背景清點先跑：三句都要在、順序對、不重複。"""

    A, B, C = (f"第{n}段在說山上的事，那天霧很大，我們走了很久都沒有遇到人，後來才找到那家店坐下來休息。" for n in "一二三")

    def slow(self, dc, *, ack_lost=False):
        """第二句送出去之後時鐘過了 90 秒、背景清點跑過，才輪到它回報。"""
        real, sends = self.xl.send, []

        async def send(job, text, **kwargs):
            sends.append(text)
            try:
                return await real(job, text, **kwargs)
            finally:
                if len(sends) == 2:
                    was, self.host.clock = self.host.clock, (lambda: time.time() + 90)
                    self.assertEqual(self.host.sweep(), 1)
                    self.host.clock = was
        with mock.patch.object(self.xl, "send", send):
            if not ack_lost:
                return self.talk(dc, f"{self.A}\n\n{self.B}\n\n{self.C}")
            ack = self.xl.host.ack

            async def lost(key, *a, **k):
                if len(sends) == 2:
                    raise httpx.ReadTimeout("ack")
                return await ack(key, *a, **k)
            with mock.patch.object(self.xl.host, "ack", lost):
                self.talk(dc, f"{self.A}\n\n{self.B}\n\n{self.C}")

    def order(self, dc):
        got = "".join(dc.texts()).replace("\n", "")
        print("泡泡：", [t[:3] for t in dc.texts()])
        self.assertEqual(got, self.A + self.B + self.C)
        self.assertEqual(self.waiting(), 0)

    def test_second_arrived_late(self):
        dc = FakeDiscord()
        self.slow(dc)
        self.order(dc)  # 不用等重試，直接接著送
        self.assertEqual(self.states(), ["sent"] * 3)

    def test_second_refused_late(self):
        dc = FakeDiscord(["ok", "refused"])
        self.slow(dc)
        self.later(dc)
        self.order(dc)

    def test_second_unsure_late(self):
        for how in ("arrived", "lost"):
            with self.subTest(how=how):
                dc = FakeDiscord(["ok", how], looks="fail")
                self.slow(dc)
                dc.looks = "ok"
                self.later(dc)
                self.later(dc, 9)
                self.order(dc)

    def test_report_never_came_back(self):
        """回報丟了：第二句不重送（不知道送到沒），第三句照樣送出來。"""
        dc = FakeDiscord()
        self.slow(dc, ack_lost=True)
        self.order(dc)
        self.assertEqual(self.states(), ["sent", "unknown", "sent"])


if __name__ == "__main__":
    unittest.main()

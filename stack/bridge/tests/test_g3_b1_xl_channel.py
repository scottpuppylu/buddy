"""Discord 接上大腦 xl-host（收發骨幹的通道半邊）。

只用假大腦（xl_host.EchoBrain）、假的 send（不連 Discord）、系統暫存區的 DB；不連 DSH、不打線上 18792、不花錢。
涵蓋：沒接收發站（LINE、沒給 xl hook）＝和舊的一模一樣、Discord 一般聊天收（文字、附件、圖片、message.txt、重送、太長、不是主人）、
送（≤5 泡泡、👍👎 只在最後一個、unknown 不重送、not_sent 交給 discord_outbox）、「處理中…」先送再改、
closed 刪「處理中…」、排滿那一句、xl-host 沒開排著說一句、兩個入口同時不回錯人、last_heard 看得到收發站、
重開那一句、/new 換主會話、確定性指令不叫大腦、custom_id ≤100、
分段貼上、圖表、native store 檢查、Discord 自己的配對碼、
會話換代 7 個觸發＋交接便條只出現一次、只送正文。"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_outbox  # noqa: E402
import discord_pair  # noqa: E402
import discord_routes  # noqa: E402
import last_heard  # noqa: E402
import line_deliver  # noqa: E402
import line_feedback  # noqa: E402
import line_menu  # noqa: E402
import transport  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
import xl_rotate  # noqa: E402
import xl_spoken  # noqa: E402
import xl_sqlite  # noqa: E402
from test_p2_discord import Wire, fake_message  # noqa: E402
from test_p4_discord import CDN, CDNWire  # noqa: E402
from test_p2_finish import CODE, LINE_OWNER, PAIR, TempDb, line_chan, line_owner_row, set_discord_code  # noqa: E402
from pacing_clock import VirtualTime, reset_pacing  # noqa: E402
from said import said  # noqa: E402

CHAT = "111111111111111111"
DM = "777777777777777777"
SETTINGS_ROOM = "222222222222222222"
HIS_ID = "998877665544332211"
STRANGER = "123456789012345678"
TOKEN = "tok-discord-b1-SECRET-0123456789"


def discord_chan():
    return app.Channel("discord", "", TOKEN, LINE_OWNER, "")


class FakeSend:
    """假的 Discord 送出：記下每一次（給誰、內容、按鈕、附件、改哪一則）；behave[n] 決定第 n 次怎麼失敗。"""

    def __init__(self, behave=None):
        self.calls, self.behave, self.next = [], dict(behave or {}), 900000000000000000

    async def __call__(self, job, text, actions=(), files=(), edit=None, humane=None):
        index = len(self.calls)
        self.calls.append({"reply": job["reply"], "text": text, "actions": list(actions), "files": list(files),
                           "edit": edit, "humane": humane})
        how = self.behave.get(index)
        if how == "false":
            return False
        if how == "unknown":
            raise RuntimeError("read timed out")  # 不知道送到沒（可能其實送到了）
        if how == "connect":
            raise httpx.ConnectError("down")
        if edit:
            return transport.Delivered(job["reply"], [edit])
        self.next += 1
        return transport.Delivered(job["reply"], [str(self.next)])

    def texts(self):
        return [call["text"] for call in self.calls]


class DownHost:
    """xl-host 沒開。"""

    async def receive(self, event):
        raise xl_channel.HostDown("ConnectError")


class Base(unittest.TestCase):
    reply = "好喔"

    def setUp(self):
        transport.forget_sent()
        self.ctx = TempDb()
        self.db = self.ctx.__enter__()
        line_owner_row(self.db)
        line_feedback.set_mode(self.db, LINE_OWNER, "all")
        self.tmp = tempfile.TemporaryDirectory(prefix="g3b1_")
        self.addCleanup(self.tmp.cleanup)
        self.hostdb = xl_sqlite.connect(os.path.join(self.tmp.name, "host.sqlite3"))
        self.addCleanup(self.hostdb.close)
        self.brain = xl_host.EchoBrain(fn=lambda turn: self.reply)
        self.host = xl_host.Host(self.brain, db=self.hostdb, owner_ids=[LINE_OWNER])
        self.host.busy_delay = 0.01
        self.addCleanup(self.host.stop)
        import xl_life  # noqa: PLC0415  # 這裡比對交給大腦的原文
        xl_life.set_option(self.hostdb, self.host.sender, "life_on", "off")
        # 擬人節奏預設是開的；這裡的機制測試關掉擬人節奏（不等真的幾秒）。新預設（全開）的收送另外測：
        # 本檔的 NewDefaults（假時鐘把等待跑完）、test_xlparity／test_reuse_dc。
        import discord_routes  # noqa: PLC0415
        import reply_pacing  # noqa: PLC0415
        for _k in ("discord_rp_timing", "discord_rp_carry", "discord_rp_typing_clean"):
            discord_routes.set_setting(self.db, LINE_OWNER, _k, "關")
        reply_pacing.set_option(self.db, LINE_OWNER, "quote_reply", "off")
        import line_authz  # noqa: PLC0415  # 這裡比對交給大腦的原文
        line_authz.set_option(self.db, LINE_OWNER, "authz_gate", "off")
        self.send = FakeSend()
        self.held, self.deleted = [], []
        self.xl = self.channel_for(xl_channel.LocalHost(self.host))

    def tearDown(self):
        transport.forget_sent()
        self.ctx.__exit__(None, None, None)

    def channel_for(self, host, **kw):
        async def delete(address, message_id):
            self.deleted.append((address, message_id))
        kw.setdefault("scene", False)  # 這裡比對交給大腦的原文
        return xl_channel.XlChannel(self.db, host, send=kw.pop("send", self.send), hold=self.hold, fast=app.is_fast,
                                    owner=lambda: LINE_OWNER, delete=delete,
                                    inbox=os.path.join(self.tmp.name, "inbox"), **kw)

    def hold(self, db, channel, sender, text):
        self.held.append((channel, sender, text))

    def enqueue(self, text, event_id="m5001", reply=CHAT, sender=LINE_OWNER, age=0.0, route=True):
        now = time.time()
        event = (event_id, sender, text, reply, int((now - age) * 1000))
        return app.enqueue(self.db, discord_chan(), [event], now, route=self.xl.route if route else None)

    def status(self, event_id="m5001"):
        row = self.db.execute("SELECT status, prompt FROM jobs WHERE channel='discord' AND event_id=?",
                              (event_id,)).fetchone()
        return tuple(row) if row else None

    def job(self, text, event_id="m5001", reply=CHAT):
        return {"event_id": event_id, "sender": LINE_OWNER, "prompt": text, "reply": reply,
                "received_at": time.time()}

    def say(self, text, event_id="m5001", reply=CHAT):
        """收一則（enqueue＋forward），讓假大腦想完，送出所有泡泡。回 forward 的結果。"""
        self.assertEqual(self.enqueue(text, event_id, reply), [event_id])

        async def go():
            result = await self.xl.forward(self.job(text, event_id, reply))
            while self.host.process_one():
                pass
            while await self.xl.pump_once(0):
                pass
            return result
        return asyncio.run(go())


# ---------- 沒接收發站（LINE、沒給 xl hook）：和舊的一模一樣 ----------
# 有接的一律走大腦，由 test_oldpath_route 驗
class NoXlHook(Base):
    def test_enqueue_without_route_stays_queued_for_the_old_worker(self):
        self.enqueue("你好", "m1", route=False)
        self.enqueue("你好", "m2", route=False)  # 舊的呼叫法（沒有 route）
        rows = [tuple(r)[1:] for r in self.db.execute(
            "SELECT event_id, sender, prompt, reply, status FROM jobs ORDER BY event_id")]
        self.assertEqual(rows, [(LINE_OWNER, "你好", CHAT, "queued")] * 2)

    def test_gateway_without_xl_hook_calls_enqueue_the_old_way(self):
        seen = []
        transport.link(self.db, LINE_OWNER, "discord", HIS_ID)
        gateway = gw.Gateway(self.db, {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")},
                             lambda db, ch, ev, now: seen.append(ev), None)
        self.assertIsNone(gateway.xl)

        async def go():
            async with Wire().client() as http:
                gateway.http = http
                await gateway.on_message(fake_message("你好", author=HIS_ID, channel=CHAT))
                await asyncio.gather(*gateway.background)
        asyncio.run(go())
        self.assertEqual(len(seen), 1)


# ---------- 收 ----------
class Receive(Base):
    def setUp(self):
        super().setUp()

    def test_text_goes_to_xl_host_and_the_answer_comes_back(self):
        self.assertEqual(self.say("你好"), "forwarded")
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "你好")
        self.assertEqual(self.brain.calls[0]["session_id"].split("~")[0], xl_host.MAIN_SESSION)
        self.assertEqual(self.send.texts(), ["好喔"])
        self.assertEqual(self.send.calls[0]["reply"], CHAT)
        self.assertEqual(self.status(), ("done", None))  # 原文送完就清
        self.assertEqual(self.xl.stats["sent"], 1)

    def test_old_worker_never_picks_up_an_xl_row(self):
        self.enqueue("你好")
        self.assertEqual(self.status(), ("xl", "你好"))
        self.assertIsNone(self.db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running')").fetchone())

    def test_late_too_long_and_not_owner_are_dropped_before_routing(self):
        self.assertEqual(self.enqueue("昨天的", "m1", age=2 * 86400), [])
        self.assertEqual(self.enqueue("x" * 20001, "m2"), [])
        self.assertEqual(self.enqueue("我是陌生人", "m3", sender="Ustranger"), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)
        self.assertEqual(self.brain.calls, [])

    def test_resent_message_is_answered_once(self):
        self.say("你好")
        self.assertEqual(self.enqueue("你好"), [])  # 同一個 event_id 再來：enqueue 擋掉

        async def again():  # 就算薄轉接層自己重送，xl-host 也認得
            return await self.xl.forward(self.job("你好"))
        self.assertEqual(asyncio.run(again()), "duplicate")
        self.assertEqual(len(self.brain.calls), 1)

    def test_queue_full_says_one_line(self):
        host = xl_host.Host(self.brain, db=None, owner_ids=[LINE_OWNER], settings={"xlh_queue_max": 1})
        self.addCleanup(host.stop)
        xl = self.channel_for(xl_channel.LocalHost(host))

        async def go():
            return [await xl.forward(self.job("一", "m1")), await xl.forward(self.job("二", "m2"))]
        self.enqueue("一", "m1")
        self.enqueue("二", "m2")
        self.assertEqual(asyncio.run(go()), ["forwarded", "queue_full"])
        self.assertEqual(self.send.texts(), [xl_host.QUEUE_FULL_LINE])
        self.assertEqual(self.status("m2"), ("done", None))

    def test_host_down_holds_the_message_and_says_one_line(self):
        """說一句「等我一下」，這則排著（xlhold）。"""
        xl = self.channel_for(DownHost())
        self.enqueue("你好")
        self.assertEqual(asyncio.run(xl.forward(self.job("你好"))), "held")
        self.assertEqual(self.status(), ("xlhold", "你好"))  # 舊 worker 不撿（不是 queued）
        self.assertEqual(self.send.texts(), [xl_channel.HOLD_LINE])

    def test_deterministic_commands_never_call_the_brain(self):
        """確定性指令（卡片、開關、查詢、👍👎）留在舊路徑的快速道，大腦呼叫次數＝0。"""
        commands = [line_menu.MENU_PANEL, "/help", "/models",
                    line_menu.NEW_CHAT, "/fb up 12", "/fb down 12"]
        for index, command in enumerate(commands):
            self.assertFalse(self.xl.route(LINE_OWNER, command, CHAT), command)
            self.assertEqual(self.enqueue(command, f"c{index}"), [], command)
        self.assertEqual(self.brain.calls, [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs WHERE status='xl'").fetchone()[0], 0)

    def test_attachments_are_moved_to_the_inbox_and_described_to_the_brain(self):
        picture = Path(self.tmp.name) / "held.png"
        picture.write_bytes(b"\x89PNG")

        async def media(job, prompt):
            return {"text": "這張是什麼", "files": [{"name": "cat.png", "mime": "image/png", "path": str(picture)}]}
        self.xl.media = media
        self.say(app.MEDIA_PREFIX + "{}")
        prompt = said(self.brain.calls[0]["prompt"])
        self.assertTrue(prompt.startswith("這張是什麼"))
        self.assertIn("cat.png", prompt)
        moved = list((Path(self.tmp.name) / "inbox").rglob("cat.png"))
        self.assertEqual(len(moved), 1)
        self.assertFalse(picture.exists())

    def test_attachment_without_caption_answers_directly_and_waits(self):
        """只傳附件沒說明 → 回「已收到」那句（不叫大腦）；下一句文字才和附件一起交給大腦。"""
        held = Path(self.tmp.name) / "doc.pdf"
        held.write_bytes(b"%PDF")

        async def media(job, prompt):
            return {"reply": "已收到 1 個附件：doc.pdf\n請接著告訴我要怎麼處理。"}
        pending = [[{"name": "doc.pdf", "mime": "application/pdf", "path": str(held)}]]
        self.xl.media = media
        self.xl.pending = lambda sender: pending.pop() if pending else []
        self.assertEqual(self.say(app.MEDIA_PREFIX + "{}", "m1"), "reply")
        self.assertEqual(self.brain.calls, [])
        self.assertTrue(self.send.texts()[0].startswith("已收到 1 個附件"))
        self.say("幫我摘要", "m2")
        self.assertIn("doc.pdf", self.brain.calls[0]["prompt"])
        self.assertTrue(said(self.brain.calls[0]["prompt"]).startswith("幫我摘要"))

    def test_message_txt_is_read_back_as_text(self):
        """Discord 把太長的貼上變成 message.txt：讀回文字，不當成檔案。"""
        pasted = Path(self.tmp.name) / "m.part"
        pasted.write_text("很長的一段貼上" * 10, encoding="utf-8")

        async def media(job, prompt):
            return {"text": "", "files": [{"name": "message.txt", "mime": "text/plain", "path": str(pasted)}]}
        self.xl.media = media
        self.say(app.MEDIA_PREFIX + "{}")
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "很長的一段貼上" * 10)
        self.assertNotIn("附件", self.brain.calls[0]["prompt"])

    def video(self, wire, size, caption="這段影片在演什麼"):
        """真的走 app.discord_xl_media（和舊路徑同一個下載流程），假 CDN。"""
        env = mock.patch.dict(os.environ, {"LINE_MEDIA_DIR": os.path.join(self.tmp.name, "media")})
        env.start()
        self.addCleanup(env.stop)
        app.clear_media(LINE_OWNER)
        self.addCleanup(app.clear_media, LINE_OWNER)
        meta = {"src": "discord", "caption": caption, "dropped": 0, "skipped": 0, "type": "file",
                "items": [{"url": f"{CDN}/clip.mp4", "name": "clip.mp4", "size": size, "mime": "video/mp4",
                           "duration": None}]}
        prompt = app.MEDIA_PREFIX + json.dumps(meta, ensure_ascii=False)
        self.assertEqual(self.enqueue(prompt), ["m5001"])

        async def go():
            async with wire.client() as http:
                async def media(job, text):
                    return await app.discord_xl_media(http, discord_chan(), job, text)
                self.xl.media = media
                await self.xl.forward(self.job(prompt))
                while self.host.process_one():
                    pass
                while await self.xl.pump_once(0):
                    pass
        asyncio.run(go())

    def test_video_with_a_caption_reaches_the_brain(self):
        """Discord 影片（mp4）＋一句話 → 下載（Discord 不用等轉檔）→ 搬進 inbox → 和那句話一起交給大腦。"""
        self.video(CDNWire({"clip.mp4": (200, b"\x00\x00\x00\x18ftypmp42", "video/mp4")}), 12)
        prompt = said(self.brain.calls[0]["prompt"])
        self.assertTrue(prompt.startswith("這段影片在演什麼"))
        self.assertIn("clip.mp4", prompt)
        (moved,) = list((Path(self.tmp.name) / "inbox").rglob("clip.mp4"))
        self.assertEqual(moved.read_bytes(), b"\x00\x00\x00\x18ftypmp42")

    def test_too_big_video_says_the_line_sentence_and_skips_the_brain(self):
        self.video(CDNWire({}), 30 * 1024 * 1024)
        self.assertEqual(self.brain.calls, [])
        (text,) = self.send.texts()
        self.assertIn("超過上限", text)  # 只傳附件時的那句，和 LINE 一樣
        self.assertIn("MB", text)

    def test_new_entrance_counts_as_him_talking_for_last_heard(self):
        """last_heard 看 jobs 的 received_at、不看狀態：收發站（status='xl'）的話一樣算他剛說過話。"""
        last_heard.configure()
        self.addCleanup(last_heard.configure)
        self.assertIsNone(last_heard.last_any(self.db, LINE_OWNER))
        self.enqueue("你好")
        self.assertAlmostEqual(last_heard.last_any(self.db, LINE_OWNER), time.time(), delta=5)
        self.say("再一句", "m2")  # 送完（status='done'）也還算
        self.assertAlmostEqual(last_heard.last_any(self.db, LINE_OWNER), time.time(), delta=5)


# ---------- 送 ----------
class Send(Base):
    reply = "一\n\n二\n\n三\n\n四\n\n五\n\n六\n\n七"

    def setUp(self):
        super().setUp()

    def test_her_own_bubbles_are_kept_and_buttons_only_on_the_last(self):  # 她分七個就是七個
        self.say("說個故事")
        self.assertEqual(self.send.texts(), ["一", "二", "三", "四", "五", "六", "七"])
        self.assertEqual([bool(call["actions"]) for call in self.send.calls], [False] * 6 + [True])
        data = [line_menu.postback_prompt(a["data"]) for a in self.send.calls[-1]["actions"]]
        self.assertTrue(data[0].startswith("/fb up ") and data[1].startswith("/fb down "))

    def test_bubbles_follow_the_same_panel_settings_as_the_old_path(self):
        """拆法和舊路徑同一套（line_deliver；設定頁「📨 送達」）：關掉就一則、有網址不拆；
        chat_parts 只管程式照句子切的最多幾則，她自己分的不管。"""
        line_deliver.set_option(self.db, LINE_OWNER, "chat_parts", "3")
        self.assertEqual(xl_host.plan_bubbles(self.reply, db=self.db, sender=LINE_OWNER),
                         ["一", "二", "三", "四", "五", "六", "七"])
        line_deliver.set_option(self.db, LINE_OWNER, "chat_split_mode", "sentence")
        long = "今天真的走了好遠的路，腳有點痠。" * 8
        cut = xl_host.plan_bubbles(long, db=self.db, sender=LINE_OWNER)
        self.assertTrue(1 < len(cut) <= 3, cut)
        self.assertEqual("".join(cut).replace("\n", ""), long)
        line_deliver.set_option(self.db, LINE_OWNER, "chat_split_mode", "self")
        self.assertEqual(len(xl_host.plan_bubbles("看這個\n\nhttps://example.com", db=self.db, sender=LINE_OWNER)), 1)
        line_deliver.set_option(self.db, LINE_OWNER, "chat_split", "off")
        self.assertEqual(xl_host.plan_bubbles(self.reply, db=self.db, sender=LINE_OWNER), [self.reply])
        self.assertEqual([len(b) for b in xl_host.plan_bubbles("字" * 4500, db=self.db, sender=LINE_OWNER)],
                         [2000, 2000, 500])  # 太長照樣硬切、不丟字

    def test_unknown_is_never_resent_and_the_rest_is_queued_once(self):
        self.send.behave = {1: "unknown"}
        with mock.patch.object(discord_outbox, "queue") as queued:
            self.say("說個故事")
        self.assertEqual(self.send.texts(), ["一", "二"])  # 第二個不知道送到沒：不重送，後面的先不送
        queued.assert_called_once()  # 後面的確定還沒送，交給重試，不再整段不見
        text = queued.call_args.args[3]
        self.assertTrue(text.startswith("三"))
        self.assertIn("七", text)
        self.assertNotIn("二", text)
        states = [r[0] for r in self.hostdb.execute("SELECT state FROM ob_outbox ORDER BY seq")]
        self.assertEqual(states, ["sent", "unknown"] + ["not_sent"] * 5)
        self.assertEqual(self.status(), ("done", None))

    def test_not_sent_goes_to_discord_outbox_retry(self):
        """確定沒送出去的交給 discord_outbox（不另開一套重試）。"""
        self.send.behave = {0: "false"}
        seen = []
        with mock.patch.object(discord_outbox, "queue", lambda sched, sender, role, text, kind="": seen.append(
                (sched.db is self.db, sender, role, text, kind))):
            self.say("說個故事")
        self.assertEqual(len(self.send.calls), 1)
        ((same_db, sender, role, text, kind),) = seen
        self.assertEqual((same_db, sender, role), (True, LINE_OWNER, "chat"))
        self.assertTrue(kind.startswith("xlwork:"))  # 重試送到／存起來時回寫交辦狀態
        self.assertTrue(text.startswith("一\n\n二"))
        self.assertIn("七", text)

    def test_real_discord_outbox_queue_is_used(self):
        self.send.behave = {0: "connect"}
        self.say("說個故事")
        self.assertEqual(discord_outbox.pending(self.db, LINE_OWNER), 1)

    def test_interim_is_sent_after_the_setting_and_the_first_bubble_edits_it(self):
        """等超過 dc_interim_after（設定頁，預設 12 秒）先送「處理中…」，第一個泡泡改進那一則。"""
        self.assertEqual(xl_host.setting(self.db, LINE_OWNER, "dc_interim_after"), "12")
        xl_host.set_option(self.db, LINE_OWNER, "dc_interim_after", "8")
        self.enqueue("想一下")

        async def go():
            job = self.job("想一下")
            await self.xl.forward(job)
            self.assertEqual(await self.xl.interim_due(job["received_at"] + 5), 0)
            self.assertEqual(await self.xl.interim_due(job["received_at"] + 9), 1)
            self.assertEqual(await self.xl.interim_due(job["received_at"] + 30), 0)  # 只送一次
            while self.host.process_one():
                pass
            while await self.xl.pump_once(0):
                pass
        asyncio.run(go())
        self.assertEqual(self.send.texts()[0], discord_routes.INTERIM)
        self.assertEqual(self.send.calls[1]["edit"], "900000000000000001")  # 「處理中…」那一則的 id
        self.assertEqual([c["edit"] for c in self.send.calls[2:]], [None] * 6)

    def _midway(self, *, interim=True, since=None):
        """她做到一半先說一句（rid~m1），再送最後的答案。"""
        self.enqueue("找一下")

        async def go():
            job = self.job("找一下")
            await self.xl.forward(job)
            if interim == "before":
                await self.xl.interim_due(job["received_at"] + 60)
            rid = next(iter(self.xl.jobs))
            with self.host._cond:  # noqa: SLF001
                self.host.reply_to[f"{rid}~m1"] = dict(self.host.reply_to[rid])
                if since:
                    self.host.reply_to[rid]["since"] = since
            if since is None:
                self.host.enqueue_reply(f"{rid}~m1", ["我找找"])
                await self.xl.pump_once(0)
            self.assertIn(rid, self.xl.jobs, "這一輪還沒完")
            await self.xl.interim_due(job["received_at"] + 90)
            self.host.queue.clear()
            self.host.enqueue_reply(rid, ["找到了"])
            while await self.xl.pump_once(0):
                pass
        asyncio.run(go())

    def test_midway_line_takes_over_the_interim_so_the_answer_stays_below(self):
        self._midway(interim="before")
        self.assertEqual(self.send.texts(), [discord_routes.INTERIM, "我找找", "找到了"])
        self.assertEqual([c["edit"] for c in self.send.calls], [None, "900000000000000001", None])

    def test_no_interim_after_she_already_said_something(self):
        self._midway(interim="after")
        self.assertEqual(self.send.texts(), ["我找找", "找到了"])

    def test_going_on_after_a_pause_does_not_edit_above_what_they_said(self):
        self._midway(interim="before", since=5.0)
        self.assertEqual(self.send.texts(), [discord_routes.INTERIM, "找到了"])
        self.assertEqual([c["edit"] for c in self.send.calls], [None, None])
        self.assertEqual(self.deleted, [(CHAT, "900000000000000001")])

    def test_silent_turn_deletes_the_interim(self):
        self.reply = "[SILENT]"
        self.enqueue("嗯")

        async def go():
            job = self.job("嗯")
            await self.xl.forward(job)
            await self.xl.interim_due(job["received_at"] + 60)
            while self.host.process_one():
                pass
            await self.xl.pump_once(0)
        asyncio.run(go())
        self.assertEqual(self.send.texts(), [discord_routes.INTERIM])
        self.assertEqual(self.deleted, [(CHAT, "900000000000000001")])
        self.assertEqual(self.status(), ("done", None))
        self.assertEqual(self.xl.jobs, {})

    def test_chart_is_drawn_locally_and_uploaded_with_the_last_bubble(self):
        """```chart 區塊在本機畫成 PNG，跟最後一個泡泡上傳；受限會話不畫。"""
        png = Path(self.tmp.name) / "chart.png"
        png.write_bytes(b"\x89PNG-chart")
        self.reply = '看這張\n```chart\n{"type":"bar","x":["a"],"series":[{"values":[1]}]}\n```'
        with mock.patch.object(xl_host.Host, "_draw", lambda _self, spec: str(png)):
            self.say("畫給我看")
        (call,) = self.send.calls
        self.assertEqual((call["text"], call["files"]), ("看這張", [str(png)]))

    def test_internal_marks_never_reach_discord(self):
        """內部記號、工具標記不出現在泡泡裡。"""
        self.reply = "<thinking>他餓了</thinking>好啊\n<tool_call>x</tool_call>"
        self.say("要不要吃宵夜")
        joined = "\n".join(self.send.texts())
        self.assertNotIn("他餓了", joined)
        self.assertNotIn("tool_call", joined)
        self.assertIn("好啊", joined)


# ---------- 兩個入口同時 ----------
class TwoEntrances(Base):
    def setUp(self):
        super().setUp()
        self.brain.fn = lambda turn: f"回：{said(turn['prompt'])}"

    def test_two_chats_at_once_each_get_their_own_answer(self):
        self.enqueue("在 #小星 說的", "m1", CHAT)
        self.enqueue("在私訊說的", "m2", DM)

        async def go():
            await asyncio.gather(self.xl.forward(self.job("在 #小星 說的", "m1", CHAT)),
                                 self.xl.forward(self.job("在私訊說的", "m2", DM)))
            # 另一個入口（桌寵）同時也來一則：Discord 的送件迴圈不該拿到它
            self.host.receive({"channel": "pet", "chat": "pet", "sender": LINE_OWNER, "message_id": "p1",
                               "text": "桌寵說的"})
            while self.host.process_one():
                pass
            while await self.xl.pump_once(0):
                pass
        asyncio.run(go())
        self.assertEqual(len(self.send.calls), 2)
        self.assertEqual(dict((c["text"], c["reply"]) for c in self.send.calls),
                         {"回：在 #小星 說的": CHAT, "回：在私訊說的": DM})
        pet = self.host.take("pet", 0)
        self.assertEqual([(i["target"], i["text"]) for i in pet], [("pet", "回：桌寵說的")])


# ---------- 全新預設 ----------
class NewDefaults(Base):
    """上面的機制測試把擬人節奏關掉；這裡用出廠預設（discord_rp_timing／carry／typing_clean 開、quote_reply 開），
    「等他講完」用假的 sleep 跑完，斷言新預設下真的收得到、送得出去（數量、內容、順序）。"""
    KEYS = ("discord_rp_timing", "discord_rp_carry", "discord_rp_typing_clean", "quote_reply")

    def setUp(self):
        super().setUp()
        reset_pacing()
        self.addCleanup(reset_pacing)
        with self.db:  # Base 關掉的那四個改回「沒設過」＝出廠預設
            self.db.execute("DELETE FROM inner_settings WHERE name IN (?,?,?,?)", self.KEYS)
        self.vt = VirtualTime()
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), sleep=self.vt.sleep, clock=self.vt.time)

    def test_factory_defaults_are_on(self):
        import reply_pacing  # noqa: PLC0415
        self.assertEqual([discord_routes.setting(self.db, LINE_OWNER, k) for k in self.KEYS[:3]], ["開"] * 3)
        self.assertEqual(reply_pacing.setting(self.db, LINE_OWNER, "quote_reply"), "on")

    def test_one_message_waits_for_him_then_is_answered(self):
        self.assertEqual(self.say("我今天好累"), "forwarded")
        self.assertEqual([said(c["prompt"]) for c in self.brain.calls], ["我今天好累"])
        self.assertEqual(self.send.texts(), ["好喔"])
        self.assertEqual(self.send.calls[0]["reply"], CHAT)
        self.assertGreaterEqual(self.vt.total(), 1.0)  # 真的有「等他講完」（不是被關掉直接過）
        humane = self.send.calls[0]["humane"]
        self.assertIsNotNone(humane)
        self.assertIsNotNone(humane.turn)  # 第一則照「讀完＋打完」的時間送（gather 記的 Turn）
        self.assertTrue(humane.clean_typing)  # 最後一則不留「輸入中」
        self.assertEqual(self.status(), ("done", None))
        self.assertEqual(self.xl.stats["sent"], 1)

    def test_bubbles_keep_order_buttons_and_clean_typing_on_the_last(self):
        self.reply = Send.reply
        self.say("說個故事")
        self.assertEqual(self.send.texts(), ["一", "二", "三", "四", "五", "六", "七"])
        self.assertEqual([bool(c["actions"]) for c in self.send.calls], [False] * 6 + [True])
        self.assertIsNotNone(self.send.calls[0]["humane"].turn)
        self.assertEqual([bool(c["humane"] and c["humane"].clean_typing) for c in self.send.calls],
                         [False] * 6 + [True])

    def test_two_messages_in_a_row_become_one_turn(self):
        """接著傳的兩則等他講完後併成一則（一行一則）交給大腦，只回一次；被併進去的那則不再另外回。"""
        self.enqueue("等一下", "m1")
        self.enqueue("我先去洗澡", "m2")

        async def go():
            out = [await self.xl.forward(self.job("等一下", "m1")),
                   await self.xl.forward(self.job("我先去洗澡", "m2"))]
            while self.host.process_one():
                pass
            while await self.xl.pump_once(0):
                pass
            return out
        results = asyncio.run(go())
        self.assertEqual(sorted(results), ["forwarded", "merged"])
        self.assertEqual([said(c["prompt"]) for c in self.brain.calls], ["等一下\n我先去洗澡"])
        self.assertEqual(self.send.texts(), ["好喔"])
        self.assertEqual(self.xl.stats["sent"], 1)

    def test_queue_full_line_still_reaches_him(self):
        host = xl_host.Host(self.brain, db=None, owner_ids=[LINE_OWNER], settings={"xlh_queue_max": 1})
        self.addCleanup(host.stop)
        xl = self.channel_for(xl_channel.LocalHost(host), sleep=self.vt.sleep, clock=self.vt.time)
        self.enqueue("一", "m1", CHAT)
        self.enqueue("二", "m2", DM)  # 不同頻道：不會被併，第二則撞到排滿

        async def go():
            return [await xl.forward(self.job("一", "m1", CHAT)), await xl.forward(self.job("二", "m2", DM))]
        self.assertEqual(asyncio.run(go()), ["forwarded", "queue_full"])
        self.assertEqual(self.send.texts(), [xl_host.QUEUE_FULL_LINE])
        self.assertEqual(self.send.calls[0]["reply"], DM)

    def test_not_sent_still_goes_to_the_retry_queue(self):
        self.reply = Send.reply
        self.send.behave = {0: "connect"}
        self.say("說個故事")
        self.assertEqual(len(self.send.calls), 1)
        self.assertEqual(discord_outbox.pending(self.db, LINE_OWNER), 1)


# ---------- 重開 ----------
class Restart(Base):
    def test_xl_host_restart_says_one_line_in_the_right_discord_room(self):
        self.host.receive({"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": "m1",
                           "text": "還沒回的"})
        self.host.receive({"channel": "discord", "chat": "999", "sender": "Ustranger", "message_id": "m2",
                           "text": "別人的"})
        again = xl_host.Host(self.brain, db=self.hostdb, owner_ids=[LINE_OWNER])
        self.addCleanup(again.stop)
        items = again.take("discord", 0)
        self.assertEqual([(i["target"], i["text"]) for i in items], [(CHAT, xl_host.RESTART_NOTE)])

    def test_bridge_restart_notes_discord_once_unless_the_new_entrance_covers_it(self):
        now = time.time()
        with self.db:
            self.db.execute("INSERT INTO jobs VALUES ('discord', 'm1', ?, '你好', ?, ?, ?, 'running')",
                            (LINE_OWNER, CHAT, now, now))
            self.db.execute("INSERT INTO jobs VALUES ('discord', 'm2', ?, '還有', ?, ?, ?, 'running')",
                            (LINE_OWNER, CHAT, now, now))
        notes = []
        with mock.patch.object(app, "hold_answer", lambda db, ch, sender, text, **kw: notes.append((ch, text))):
            app.mark_interrupted(self.db, {"line": line_chan(owner=LINE_OWNER)})
        self.assertEqual(notes, [("discord", app.RESTART_NOTE)])  # 兩則都被打斷也只說一次

        with self.db:
            self.db.execute("INSERT INTO jobs VALUES ('discord', 'm3', ?, '舊路徑', ?, ?, ?, 'running')",
                            (LINE_OWNER, CHAT, now, now))
            self.db.execute("INSERT INTO jobs VALUES ('discord', 'm4', ?, '收發站', ?, ?, ?, 'xl')",
                            (LINE_OWNER, CHAT, now, now))
        notes.clear()
        with mock.patch.object(app, "hold_answer", lambda db, ch, sender, text, **kw: notes.append((ch, text))):
            app.mark_interrupted(self.db, {"line": line_chan(owner=LINE_OWNER)})
        self.assertEqual(notes, [])  # xl-host 重開那邊會說，不說兩次
        self.assertEqual(self.status("m4"), ("done", None))  # 交給收發站的原文不留在 bridge


# ---------- 指令：/new、👍👎 custom_id ----------
class Commands(Base):
    def setUp(self):
        super().setUp()
        transport.link(self.db, LINE_OWNER, "discord", HIS_ID)

    def gateway(self, http):
        hooks = {"xl_send": lambda *a, **k: None, "xl_host": xl_channel.LocalHost(self.host), "fast": app.is_fast,
                 "hold": self.hold}
        return gw.Gateway(self.db, {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")},
                          app.enqueue, http, hooks=hooks)

    def test_new_rotates_the_shared_main_session(self):
        """/new 舊路徑照樣清暫存附件；大腦的主會話（桌寵、#夥伴、#設定 共用）也換下一代。"""
        before = self.host.rotation.generation(xl_host.MAIN_SESSION)

        async def go():
            async with Wire().client() as http:
                gateway = self.gateway(http)
                await gateway.on_message(fake_message(line_menu.NEW_CHAT, author=HIS_ID, channel=CHAT,
                                                      message_id="6001"))
                await asyncio.gather(*gateway.background)
        asyncio.run(go())
        self.assertEqual(self.status("m6001")[0], "queued")  # 舊路徑照樣處理 /new
        self.host.receive({"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": "m6002",
                           "text": "新的一天"})
        self.host.process_one()
        self.assertEqual(self.host.rotation.generation(xl_host.MAIN_SESSION), before + 1)

    def test_gateway_routes_plain_text_to_xl_host(self):
        async def go():
            async with Wire().client() as http:
                gateway = self.gateway(http)
                await gateway.on_message(fake_message("今天好累", author=HIS_ID, channel=CHAT, message_id="6101"))
                await asyncio.gather(*gateway.background)
                return gateway
        gateway = asyncio.run(go())
        self.assertEqual(self.status("m6101"), ("xl", "今天好累"))
        self.assertEqual(self.host.stats["received"], 1)
        self.assertTrue(gateway.job_open("m6101"))  # 續打「輸入中…」問收發站

    def test_feedback_custom_id_fits_discord(self):
        """👍👎 的 custom_id ≤ 100 字，只在最後一則。"""
        wire = Wire()

        async def no_wait(_self, _seconds):
            return None

        async def go():
            async with wire.client() as http:
                await app.discord_xl_send(http, discord_chan(), self.job("x"), "前面")
                return await app.discord_xl_send(http, discord_chan(), self.job("x"), "最後",
                                                 actions=line_feedback.buttons(123456789))
        with mock.patch.object(transport.DiscordTransport, "sleep", no_wait):
            asyncio.run(go())
        bodies = [json.loads(r.content) for r in wire.requests if r.method == "POST"]
        ids = [c["custom_id"] for b in bodies for row in b.get("components") or () for c in row["components"]]
        self.assertEqual(len(ids), 2)
        self.assertTrue(all(len(i) <= 100 for i in ids))
        self.assertFalse(bodies[0].get("components"))
        self.assertTrue(bodies[-1].get("components"))


# ---------- 送出的掛鉤（app 那邊） ----------
class AppHooks(Base):
    def test_chart_file_is_read_and_uploaded(self):
        png = Path(self.tmp.name) / "c.png"
        png.write_bytes(b"\x89PNG-x")
        seen = {}

        async def fake_send(http, channel, job, text, title, **kw):
            seen.update(kw, text=text)
            return transport.Delivered(CHAT, ["1"])
        with mock.patch.object(app, "send", fake_send):
            asyncio.run(app.discord_xl_send(None, discord_chan(), self.job("x"), "圖", files=[str(png), "missing.png"]))
        (attachment,) = seen["files"]
        self.assertEqual((attachment.name, attachment.mime, attachment.data), ("c.png", "image/png", b"\x89PNG-x"))
        self.assertTrue(seen["actions_last"])

    def test_interim_after_comes_from_the_panel(self):
        app.DISCORD["db"], saved = self.db, app.DISCORD.get("db")
        self.addCleanup(app.DISCORD.__setitem__, "db", saved)
        self.assertEqual(app.discord_interim_after(LINE_OWNER), 12)
        xl_host.set_option(self.db, LINE_OWNER, "dc_interim_after", "20")
        self.assertEqual(app.discord_interim_after(LINE_OWNER), 20)

    def test_media_without_caption_keeps_files_for_the_next_line(self):
        app.clear_media(LINE_OWNER)
        self.addCleanup(app.clear_media, LINE_OWNER)
        path = Path(self.tmp.name) / "a.part"
        path.write_bytes(b"x")

        async def fake_receive(http, channel, job, prompt, webui=None):
            app.PENDING_MEDIA[LINE_OWNER] = (time.time(), [{"name": "a.txt", "mime": "text/plain",
                                                            "path": str(path)}])
            return "已收到 1 個附件：a.txt"
        with mock.patch.object(app, "receive_discord_media", fake_receive):
            got = asyncio.run(app.discord_xl_media(None, discord_chan(), self.job("x"), "p"))
        self.assertEqual(got, {"reply": "已收到 1 個附件：a.txt"})
        self.assertEqual([f["name"] for f in app.discord_xl_pending(LINE_OWNER)], ["a.txt"])
        self.assertEqual(app.discord_xl_pending(LINE_OWNER), [])

    def test_caption_takes_the_held_files(self):
        app.clear_media(LINE_OWNER)
        self.addCleanup(app.clear_media, LINE_OWNER)

        async def fake_receive(http, channel, job, prompt, webui=None):
            app.PENDING_MEDIA[LINE_OWNER] = (time.time(), [{"name": "b.png", "mime": "image/png", "path": "p"}])
            out = app.MediaCaption("這是什麼")
            out.raw = "這是什麼"
            return out
        with mock.patch.object(app, "receive_discord_media", fake_receive):
            got = asyncio.run(app.discord_xl_media(None, discord_chan(), self.job("x"), "p"))
        self.assertEqual((got["text"], [f["name"] for f in got["files"]]), ("這是什麼", ["b.png"]))
        self.assertNotIn(LINE_OWNER, app.PENDING_MEDIA)


# ---------- 設定：兩個設定頁＋說明表 ----------
class Settings(unittest.TestCase):
    def test_every_new_setting_is_in_the_doc_table_with_the_same_default(self):
        import settings_doc_rows  # noqa: PLC0415
        for name in ("dc_interim_after", "ob_rotate_input", "ob_rotate_hard", "ob_rotate_quiet",
                     "ob_rotate_rounds"):
            self.assertIn(name, settings_doc_rows.ROWS)  # 預設值、範圍和程式一致由 test_settings_doc 逐列比對

    def test_the_panel_still_draws_switches_when_there_are_none(self):  # xl_route 刪了，開關清單是空的
        import line_control_page  # noqa: PLC0415
        state = xl_host.panel_state(sqlite3.connect(":memory:"), LINE_OWNER)
        self.assertEqual(state["switches"], [])
        self.assertIn("swOnOff(X[n],n)", line_control_page.PAGE)


# ---------- 分段貼上（xl-host 這邊） ----------
class PasteInHost(unittest.TestCase):
    def test_long_pieces_are_joined_into_one_turn(self):
        brain = xl_host.EchoBrain(fn=lambda turn: "收到")
        clock = [1_800_000_000.0]
        host = xl_host.Host(brain, db=None, owner_ids=[LINE_OWNER], clock=lambda: clock[0])
        self.addCleanup(host.stop)
        part = "長" * 900
        for index in range(3):
            host.receive({"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": f"m{index}",
                          "text": part})
            clock[0] += 1
        clock[0] += 100  # 他貼完了
        self.assertTrue(host.process_one())
        self.assertFalse(host.process_one())
        self.assertEqual(len(brain.calls), 1)
        self.assertEqual(said(brain.calls[0]["prompt"]), "\n\n".join([part] * 3))
        self.assertEqual(sorted(host.take_closed("discord")),
                         ["xlh-discord-m1", "xlh-discord-m2"])  # 併進去的兩則：停「輸入中…」

    def test_short_messages_are_not_held(self):
        brain = xl_host.EchoBrain()
        host = xl_host.Host(brain, db=None, owner_ids=[LINE_OWNER])
        self.addCleanup(host.stop)
        host.receive({"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": "a", "text": "嗨"})
        host.receive({"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": "b", "text": "在嗎"})
        started = time.monotonic()
        host.process_one()
        host.process_one()
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual([said(c["prompt"]) for c in brain.calls], ["嗨", "在嗎"])

    def test_paste_rules_are_shared_with_the_old_path(self):
        self.assertEqual(line_deliver.PASTE_FILE, "message.txt")
        rows = [{"at": 0.0, "t": "a"}, {"at": 3.0, "t": "b"}, {"at": 30.0, "t": "c"}]
        self.assertEqual([r["t"] for r in line_deliver.paste_run(rows, lambda r: True, lambda r: r["at"], 12)],
                         ["a", "b"])


# ---------- 啟動檢查：native store ----------
class NativeStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="g3b1_native_")
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "native"
        self.desktop = Path(self.tmp.name) / "desktop" / xl_host.NATIVE_PACKAGE

    def test_missing_package_is_reported_with_a_fix(self):
        got = xl_host.native_check(self.store, self.desktop)
        self.assertEqual((got["ok"], got["reason"], got["desktop_has_it"]), (False, "native_missing", False))
        self.desktop.mkdir(parents=True)
        (self.desktop / "package.json").write_text("{}", encoding="utf-8")
        got = xl_host.native_check(self.store, self.desktop)
        self.assertTrue(got["fix"].startswith("robocopy "))

    def test_copy_from_desktop_only_when_asked_and_never_overwrites(self):
        self.desktop.mkdir(parents=True)
        (self.desktop / "package.json").write_text('{"version":"0.2.15"}', encoding="utf-8")
        self.assertEqual(xl_host.copy_native_from_desktop(self.store, self.desktop)["copied"], True)
        self.assertTrue(xl_host.native_check(self.store, self.desktop, want="0.2.15")["ok"])
        self.assertEqual(xl_host.copy_native_from_desktop(self.store, self.desktop)["copied"], False)

    def test_check_flag_exits_3_when_missing(self):
        env = {"DSH_LINE_OB_NATIVE_STORE": str(self.store), "USERPROFILE": self.tmp.name}
        with mock.patch.dict(os.environ, env), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            self.assertEqual(xl_host.main(["--brain", "dsh", "--check"]), xl_host.EXIT_NATIVE_MISSING)
            target = self.store / "node_modules" / xl_host.NATIVE_PACKAGE
            target.mkdir(parents=True)
            (target / "package.json").write_text("{}", encoding="utf-8")
            self.assertEqual(xl_host.main(["--brain", "dsh", "--check"]), 0)


class WatchdogLaunch(unittest.TestCase):
    """看門狗用隱藏視窗起 xl-host；有旗標才管、先做 native 檢查、只起不停。"""

    def test_watchdog_launches_hidden_only_with_the_flag_after_the_native_check(self):
        text = (HERE.parents[2] / "LineWatchdog.ps1").read_text(encoding="utf-8-sig")
        body = text[text.index("function Start-XlHostIfEnabled"):]
        body = body[:body.index("\n}\n") + 3]
        self.assertIn("enabled.flag", text)
        self.assertIn("if ($state -ne 'MISSING') { return $state }", body)  # 沒旗標／已在跑／埠被佔：不動
        self.assertLess(body.index("'--check'"), body.index("(Get-XlHostArguments)"))  # 先檢查再起
        self.assertIn("return 'native-missing'", body)
        self.assertEqual(body.count("-WindowStyle Hidden"), 2)
        self.assertIn("pythonw.exe", text)
        self.assertNotIn("Stop-Process -Id $xl", text)  # 不停 xl-host
        self.assertIn("'--brain', 'dsh'", text)
        self.assertIn("'--owners-from-db'", text)

    def test_isolated_python_can_start_xl_host(self):
        """看門狗用 `python -I`：-I 不把本檔資料夾放進 sys.path，xl_host.py 要自己加，不然一 import 就掛。"""
        import subprocess  # noqa: PLC0415
        result = subprocess.run([sys.executable, "-I", "-X", "utf8", str(HERE.parent / "xl_host.py"), "--brain",
                                 "echo", "--check"], capture_output=True, text=True, encoding="utf-8", timeout=60,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertEqual(json.loads(result.stdout), {"ok": True, "brain": "echo"})


# ---------- Discord 自己的配對碼 ----------
class DiscordPairCode(unittest.TestCase):
    def setUp(self):
        self.ctx = TempDb()
        self.db = self.ctx.__enter__()
        line_owner_row(self.db)
        self.addCleanup(self.ctx.__exit__, None, None, None)

    def say(self, text, channels):
        async def go():
            async with Wire().client() as http:
                gateway = gw.Gateway(self.db, channels, lambda *a: [], http)
                await gateway.on_message(fake_message(text, author=HIS_ID))
                await asyncio.gather(*gateway.background)
        asyncio.run(go())

    def linked(self):
        return self.db.execute("SELECT count(*) FROM transports WHERE channel='discord'").fetchone()[0]

    def test_line_pair_code_no_longer_pairs_discord(self):
        set_discord_code("")
        self.say(PAIR, {"line": line_chan(pairing=CODE), "discord": app.Channel("discord", "", TOKEN, "", "")})
        self.assertEqual(self.linked(), 0)

    def test_own_code_pairs_once_and_is_burned(self):
        code = discord_pair.new()
        self.assertEqual(len(code), 36)
        self.assertEqual(discord_pair.code(), code)
        self.say(f"/pair {code}", {"line": line_chan(pairing=""), "discord": app.Channel("discord", "", TOKEN, "",
                                                                                         "")})
        self.assertEqual(self.linked(), 1)
        self.assertEqual(discord_pair.code(), "")  # 一次性

    def test_cli_prints_only_the_pair_line(self):
        with mock.patch("builtins.print") as printed:
            self.assertEqual(discord_pair.main(["--new"]), 0)
        (line,), _ = printed.call_args
        self.assertEqual(line, f"/pair {discord_pair.code()}")
        with mock.patch("builtins.print"):
            self.assertEqual(discord_pair.main(["--clear"]), 0)
            self.assertEqual(discord_pair.main(["--show"]), 1)


class Rotation(unittest.TestCase):
    """/new、中斷、滿了下一句就換。
    延續記憶只出現一次。全部在記憶體、假時鐘。"""

    BASE = "ob-xl-main"

    def setUp(self):
        self.now = [time.mktime((2026, 12, 5, 12, 0, 0, 0, 0, -1))]
        self.values = {"ob_rotate_input": 5000, "ob_rotate_hard": 8000, "ob_rotate_quiet": 30, "ob_rotate_rounds": 12}
        self.prefix = ["p1"]
        self.rot = xl_rotate.Rotation(None, clock=lambda: self.now[0], cfg=self.values.get,
                                      prefix=lambda: self.prefix[0])

    def turn(self, text="嗨", result=None):
        session, why = self.rot.session(self.BASE)
        self.rot.record(self.BASE, text, result or {"ok": True, "text": "好"})
        return session, why

    def test_fresh_session_keeps_its_name(self):
        self.assertEqual(self.turn(), (self.BASE, None))
        self.assertEqual(self.turn(), (self.BASE, None))

    def quiet(self, minutes=31, asleep=False):
        """他停下來多久；該換就像 xl_host 背景那樣備好。回背景看到的原因。"""
        self.now[0] += minutes * 60
        why = self.rot.due(self.BASE, asleep=asleep)
        if why:
            self.assertTrue(self.rot.ready(self.BASE, why, *self.rot.at(self.BASE)))
        return why

    def used(self, tokens):
        return {"ok": True, "text": "好", "usage": {"input_tokens": 1000, "cache_read_input_tokens": tokens - 1000}}

    def test_long_enough_waits_until_he_stops_talking(self):
        self.turn(result=self.used(5500))
        for _ in range(5):  # 聊到一半：一句接一句都不換
            self.now[0] += 120
            self.assertIsNone(self.rot.due(self.BASE))
            self.assertIsNone(self.turn(result=self.used(5500))[1])
        self.assertIsNone(self.quiet(29))
        self.assertEqual(self.quiet(2), "input")
        self.assertEqual(self.turn(), (f"{self.BASE}-1", "input"))
        self.assertIsNone(self.turn()[1])

    def test_he_comes_back_while_the_note_is_being_written(self):
        self.turn(result=self.used(5500))
        self.now[0] += 31 * 60
        why, at = self.rot.due(self.BASE), self.rot.at(self.BASE)
        self.rot.set_note(self.BASE, "掛著的事")
        self.assertIsNone(self.turn(result=self.used(5500))[1])  # 還沒備好：接著原來的聊
        self.assertFalse(self.rot.ready(self.BASE, why, *at))    # 那張舊了，不用
        self.assertIsNone(self.turn(result=self.used(5500))[1])

    def test_many_short_turns_or_a_new_day_do_not_rotate(self):  # 舊規則的 36 輪、累積字數、每天清晨都拿掉了
        for _ in range(60):
            self.now[0] += 60
            self.assertIsNone(self.turn("字" * 700)[1])
        self.assertIsNone(self.quiet(60 * 24))
        self.assertIsNone(self.turn()[1])

    def test_persona_changed_waits_for_quiet(self):
        self.turn()
        self.prefix[0] = "p2"
        self.assertIsNone(self.turn()[1])
        self.assertEqual(self.quiet(), "prefix")
        self.assertEqual(self.turn()[1], "prefix")

    def test_last_turn_aborted_rotates_at_once(self):
        self.turn(result={"ok": False, "aborted": True})
        self.assertEqual(self.turn()[1], "aborted")

    def test_too_full_rotates_before_the_next_line(self):
        self.turn(result=self.used(8000))
        self.assertEqual(self.turn()[1], "full")
        self.assertEqual((self.rot.log[-1]["threshold"], self.rot.log[-1]["actual"]), (8000, 8000))

    def test_going_to_bed_rotates_once_a_night(self):
        self.turn()
        self.assertIsNone(self.quiet(4, asleep=True))  # 他剛說完話
        self.assertEqual(self.quiet(2, asleep=True), "daily")
        self.assertEqual(self.turn()[1], "daily")
        self.assertIsNone(self.quiet(60, asleep=True))  # 半夜又聊兩句：同一晚不再換
        self.assertIsNone(self.quiet(60))               # 醒著、不長：不換

    def test_host_down_more_than_ten_minutes(self):
        self.turn()
        self.now[0] += xl_rotate.DOWN_ROTATE + 60
        self.rot.on_start()
        self.assertIsNone(self.turn()[1])  # 剛重開就有人說話：照接
        self.assertEqual(self.quiet(), "down")
        self.assertEqual(self.turn()[1], "down")

    def test_short_restart_keeps_the_session(self):
        self.turn()
        self.now[0] += 60
        self.rot.on_start()
        self.assertIsNone(self.turn()[1])

    def test_manual_new_rotates_even_with_no_turns(self):
        self.rot.request(self.BASE)
        self.assertEqual(self.turn(), (f"{self.BASE}-1", "manual"))

    def test_handoff_note_appears_once(self):
        self.turn("記住我喜歡無糖綠茶", {"ok": True, "text": "好，我會記得，明天提醒你喝水"})
        self.rot.request(self.BASE)
        self.rot.set_note(self.BASE, "他喜歡無糖綠茶；我答應明天提醒他喝水")  # 便條是她自己寫的（xl_host 換代前請她寫）
        self.assertEqual(self.rot.session(self.BASE)[1], "manual")
        note = self.rot.take_handoff(self.BASE)
        self.assertIn("【延續】", note)
        self.assertIn("無糖綠茶", note)
        self.assertIn("明天提醒他喝水", note)
        self.assertEqual(self.rot.take_handoff(self.BASE), "")

    def test_host_puts_the_handoff_in_one_turn_only(self):
        brain = xl_host.EchoBrain(fn=lambda turn: "好")
        host = xl_host.Host(brain, owner_ids=[LINE_OWNER])
        host.busy_delay = 0.01
        self.addCleanup(host.stop)
        for mid, text in (("r1", "記住我喜歡無糖綠茶"), ("r2", "早安"), ("r3", "在嗎")):
            if mid == "r2":
                host.rotation.request(xl_host.MAIN_SESSION)
            host.receive({"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": mid, "text": text})
            host.process_one()
        prompts = [json.dumps(turn, ensure_ascii=False) for turn in brain.calls if not xl_host.is_note_turn(turn)]
        self.assertEqual(["【延續】" in p for p in prompts], [False, True, False])
        self.assertEqual(sum(map(xl_host.is_note_turn, brain.calls)), 1)  # 換代前請她寫便條一次
        self.assertEqual(host.rotation.generation(xl_host.MAIN_SESSION), 1)


class Spoken(unittest.TestCase):
    """只送正文。[SILENT]、工具殘留、動作標記、念出內部東西的句子都不能到 Discord。"""

    def test_silent_turn_sends_nothing(self):
        self.assertEqual(xl_spoken.gate("[SILENT] 他在忙"), ("", {"silent": True, "dropped": 0, "stripped": 0}))

    def test_tool_residue_and_stage_marks_are_stripped(self):
        body, info = xl_spoken.gate("<thinking>先查一下</thinking>好啊[emo: happy]，我們晚點去吃拉麵。<|im_end|>")
        self.assertEqual(body, "好啊，我們晚點去吃拉麵。")
        self.assertEqual(info["stripped"], 3)

    def test_her_sentence_about_backstage_is_sent_as_is(self):
        """不再用字刪她的句子。"""
        text = "系統提示說你今天很累。要不要早點睡？"
        self.assertEqual(xl_spoken.gate(text), (text, {"silent": False, "dropped": 0, "stripped": 0}))

    def test_silent_inside_the_text_is_never_read_out(self):
        self.assertNotIn("SILENT", xl_spoken.gate("好喔 [SILENT] 晚安")[0])

    def test_normal_text_is_untouched(self):
        text = "今天天氣不錯，要不要出去走走？\n\n我想吃鬆餅。"
        self.assertEqual(xl_spoken.gate(text)[0], text)


class CarryWaitsForXl(unittest.TestCase):
    """收發站還在回（jobs status='xl'）時，暫存答案不能插進來補送。"""

    def db(self, rows):
        import sqlite3  # noqa: PLC0415
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE jobs (sender TEXT, channel TEXT, received_at REAL, status TEXT)")
        db.executemany("INSERT INTO jobs VALUES (?,?,?,?)", rows)
        return db

    def test_xl_row_in_flight_blocks_carry(self):
        import discord_outbox  # noqa: PLC0415
        now = time.time()
        db = self.db([("U1", "discord", now - 5, "xl")])
        self.assertFalse(discord_outbox._spoke_after(db, "U1", now - 60))  # noqa: SLF001

    def test_xl_row_done_allows_carry(self):
        import discord_outbox  # noqa: PLC0415
        now = time.time()
        db = self.db([("U1", "discord", now - 5, "done")])
        self.assertTrue(discord_outbox._spoke_after(db, "U1", now - 60))  # noqa: SLF001

    def test_stale_xl_row_does_not_block_forever(self):
        import discord_outbox  # noqa: PLC0415
        now = time.time()
        db = self.db([("U1", "discord", now - discord_outbox.XL_BUSY_WINDOW - 10, "xl")])
        self.assertTrue(discord_outbox._spoke_after(db, "U1", now - discord_outbox.XL_BUSY_WINDOW - 60))  # noqa: SLF001


if __name__ == "__main__":
    unittest.main()

"""Discord 聊天的擬人功能（xl_channel → xl_host）。

只用假大腦（xl_host.EchoBrain）、假的 Discord 送出端（FakeSend 加記 humane）、假的「輸入中＋等一下」（gap）、
系統暫存區的 DB 和資料夾；不連 Discord、不打線上埠、不花錢、不改線上設定值（設定都寫在暫存 DB）。
涵蓋：大腦連不上排著說一句、回來照順序交、等他講完併成一則、看他在打字多等、
泡泡之間照節奏等、被打斷沒講完的留到下一輪、#設定 的聊天交大腦＋短回覆清掉、
回傳檔附在最後一個泡泡、引用他那則、最後一則不留「輸入中」、【現場】從 Discord 來。"""
from __future__ import annotations

import asyncio
import os
import sqlite3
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
import discord_gateway as gw  # noqa: E402
import discord_outbox  # noqa: E402
import discord_routes  # noqa: E402
import reply_pacing  # noqa: E402
import transport  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
import xl_scene  # noqa: E402
from said import said  # noqa: E402
from test_g3_b1_xl_channel import CHAT, SETTINGS_ROOM, TOKEN, Base, FakeSend, line_chan  # noqa: E402
from test_p2_finish import LINE_OWNER  # noqa: E402


class HumaneSend(FakeSend):
    """假的 Discord 送出端，多記下 transport.Humane（第一則讀完＋打完、引用、不留輸入中）。"""

    async def __call__(self, job, text, actions=(), files=(), edit=None, humane=None):
        result = await super().__call__(job, text, actions=actions, files=files, edit=edit)
        self.calls[-1]["humane"] = humane
        return result


class FlakyHost:
    """xl-host 一下連不上、一下回來（down=True 時 receive 丟 ConnectError，和 HttpHost 一樣）。"""

    def __init__(self, inner):
        self.inner, self.down = inner, True

    async def receive(self, event):
        if self.down:
            raise httpx.ConnectError("down")
        return await self.inner.receive(event)

    async def take(self, wait):
        return await self.inner.take(wait)

    async def ack(self, key, ok, result=None, ids=None):
        return await self.inner.ack(key, ok, result, ids)


class FakeTime:
    """假時鐘：sleep 只把時間往後撥（等他講完的迴圈不用真的等）。"""

    def __init__(self):
        self.base, self.offset, self.slept = time.time(), 0.0, 0.0

    def clock(self):
        return self.base + self.offset

    async def sleep(self, seconds):
        self.offset += float(seconds)
        self.slept += float(seconds)
        await asyncio.sleep(0)


class Parity(Base):
    def setUp(self):
        super().setUp()
        self.send = HumaneSend()
        self.gaps = []
        self.xl = self.channel_for(xl_channel.LocalHost(self.host))
        reply_pacing.CARRY.clear()
        reply_pacing.TURNS.clear()
        reply_pacing.TYPING_AT.clear()
        self.addCleanup(reply_pacing.CARRY.clear)
        self.addCleanup(reply_pacing.TURNS.clear)
        self.addCleanup(reply_pacing.TYPING_AT.clear)
        self.addCleanup(transport.DISCORD_HEARD.clear)

    def setting(self, name, value):
        discord_routes.set_setting(self.db, LINE_OWNER, name, value)

    async def gap(self, address, text, pace, budget, since, state):
        self.gaps.append((address, text, budget))
        return 1.5

    def pump(self):
        async def go():
            while self.host.process_one():
                pass
            while await self.xl.pump_once(0):
                pass
        asyncio.run(go())


# ---------- 大腦連不上 → 說一句、排著、回來照順序交 ----------
class HoldAndReplay(Parity):
    def test_down_says_one_line_holds_in_order_and_replays_when_back(self):
        flaky = FlakyHost(xl_channel.LocalHost(self.host))
        xl = self.channel_for(flaky)
        self.enqueue("第一句", "m1")
        self.enqueue("第二句", "m2")

        async def down():
            return [await xl.forward(self.job("第一句", "m1")), await xl.forward(self.job("第二句", "m2"))]
        self.assertEqual(asyncio.run(down()), ["held", "held"])
        self.assertEqual(self.send.texts(), [xl_channel.HOLD_LINE])  # 一次斷線只說一次，不提技術
        self.assertNotIn("xl-host", xl_channel.HOLD_LINE)
        self.assertEqual([self.status("m1")[0], self.status("m2")[0]], ["xlhold", "xlhold"])
        self.assertFalse(xl.is_open("m1"))  # 排著的不打「輸入中」
        self.assertIsNone(self.db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running')").fetchone())

        self.assertEqual(asyncio.run(xl.flush_held(force=True)), 0)  # 還是不在：一則都不交、也不再說一次
        self.assertEqual(self.send.texts(), [xl_channel.HOLD_LINE])

        flaky.down = False
        self.assertEqual(asyncio.run(xl.flush_held(force=True)), 2)
        self.assertEqual(xl.stats["replayed"], 2)
        self.assertEqual([self.status("m1")[0], self.status("m2")[0]], ["xl", "xl"])

        async def go():
            while self.host.process_one():
                pass
            while await xl.pump_once(0):
                pass
        asyncio.run(go())
        self.assertEqual([said(call["prompt"]) for call in self.brain.calls], ["第一句", "第二句"])  # 照他傳的順序
        self.assertEqual(self.send.texts(), [xl_channel.HOLD_LINE, "好喔", "好喔"])
        self.assertEqual(self.status("m1"), ("done", None))

    def test_after_recovery_a_new_outage_says_the_line_again(self):
        flaky = FlakyHost(xl_channel.LocalHost(self.host))
        xl = self.channel_for(flaky)
        self.enqueue("一", "m1")
        asyncio.run(xl.forward(self.job("一", "m1")))
        flaky.down = False
        asyncio.run(xl.flush_held(force=True))
        flaky.down = True
        self.enqueue("二", "m2")
        self.assertEqual(asyncio.run(xl.forward(self.job("二", "m2"))), "held")
        self.assertEqual(self.send.texts().count(xl_channel.HOLD_LINE), 2)

    def test_only_unreachable_errors_hold_others_say_a_failure_line(self):
        request = httpx.Request("POST", "http://127.0.0.1/receive")
        self.assertTrue(xl_channel.host_down(xl_channel.HostDown("x")))
        self.assertTrue(xl_channel.host_down(httpx.ConnectError("x")))
        self.assertTrue(xl_channel.host_down(httpx.HTTPStatusError("x", request=request,
                                                                    response=httpx.Response(503, request=request))))
        self.assertFalse(xl_channel.host_down(httpx.HTTPStatusError("x", request=request,
                                                                     response=httpx.Response(400, request=request))))
        self.assertFalse(xl_channel.host_down(ValueError("x")))

        class Refuse:
            async def receive(self, event):
                raise httpx.HTTPStatusError("bad", request=request, response=httpx.Response(400, request=request))
        xl = self.channel_for(Refuse())
        self.enqueue("你好")
        self.assertEqual(asyncio.run(xl.forward(self.job("你好"))), "error")
        self.assertEqual(len(self.send.calls), 1)
        self.assertNotEqual(self.send.texts()[0], xl_channel.HOLD_LINE)
        self.assertEqual(self.status(), ("done", None))

    def test_held_rows_count_as_answering_and_never_type(self):
        now = time.time()
        with self.db:
            self.db.execute("INSERT INTO jobs VALUES ('discord', 'm1', ?, '排著的', ?, ?, ?, 'xlhold')",
                            (LINE_OWNER, CHAT, now, now))
        self.assertFalse(discord_outbox._spoke_after(self.db, LINE_OWNER, now - 10))  # 暫存答案不插隊
        hooks = {"xl_send": lambda *a, **k: None, "xl_host": xl_channel.LocalHost(self.host), "fast": app.is_fast,
                 "hold": self.hold}
        gateway = gw.Gateway(self.db, {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")},
                             app.enqueue, None, hooks=hooks)
        self.assertFalse(gateway.job_open("m1"))

    def test_bridge_restart_with_held_rows_notes_discord_once(self):
        now = time.time()
        with self.db:
            for event_id in ("m1", "m2"):
                self.db.execute("INSERT INTO jobs VALUES ('discord', ?, ?, '排著的', ?, ?, ?, 'xlhold')",
                                (event_id, LINE_OWNER, CHAT, now, now))
        notes = []
        with mock.patch.object(app, "hold_answer", lambda db, ch, sender, text, **kw: notes.append((ch, text))):
            app.mark_interrupted(self.db, {"line": line_chan(owner=LINE_OWNER)})
        self.assertEqual(notes, [("discord", app.RESTART_NOTE)])
        self.assertEqual(self.status("m1"), ("done", None))


# ---------- 等他講完、看他在打字多等 ----------
class GatherFirst(Parity):
    def run_two(self, fake, typing=False):
        self.enqueue("我跟你說", "m1")
        self.enqueue("今天下雨", "m2")
        self.xl.clock, self.xl.sleep = fake.clock, fake.sleep
        if typing:
            reply_pacing.note_typing(CHAT, fake.clock())

        async def go():
            return await asyncio.gather(self.xl.forward(self.job("我跟你說", "m1")),
                                        self.xl.forward(self.job("今天下雨", "m2")))
        return asyncio.run(go())

    def test_messages_sent_in_a_row_become_one_turn(self):
        self.setting("discord_rp_timing", "開")
        self.assertEqual(self.run_two(FakeTime()), ["merged", "forwarded"])
        self.pump()
        self.assertEqual(len(self.brain.calls), 1)
        self.assertEqual(said(self.brain.calls[0]["prompt"]), "我跟你說\n今天下雨")
        self.assertEqual(self.status("m1"), ("merged", None))
        self.assertEqual(self.xl.stats["merged"], 1)
        first = self.send.calls[0]["humane"]
        self.assertIsNotNone(first)  # 第一則照「讀完＋打完」的時間才送（transport 等）
        self.assertIsNotNone(first.turn)

    def test_typing_makes_her_wait_longer(self):
        self.setting("discord_rp_timing", "開")
        quiet = FakeTime()
        self.run_two(quiet)
        reply_pacing.TURNS.clear()
        with self.db:
            self.db.execute("DELETE FROM jobs")
        self.xl = self.channel_for(xl_channel.LocalHost(self.host))  # 新的一個（每次 asyncio.run 是新的事件迴圈）
        typing = FakeTime()
        self.run_two(typing, typing=True)
        self.assertGreater(typing.slept, quiet.slept)

    def test_timing_off_keeps_each_message_its_own_turn(self):
        fake = FakeTime()
        self.assertEqual(self.run_two(fake), ["forwarded", "forwarded"])
        self.assertEqual(fake.slept, 0.0)
        self.pump()
        self.assertEqual([said(call["prompt"]) for call in self.brain.calls], ["我跟你說", "今天下雨"])
        self.assertIsNone(self.send.calls[0]["humane"])  # 全部關著：送法和以前一樣


# ---------- 泡泡之間「輸入中」照字數等 ----------
class Pacing(Parity):
    def setUp(self):
        super().setUp()
        self.reply = "第一段\n\n第二段\n\n第三段"
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), gap=self.gap)

    def test_bubbles_after_the_first_wait_through_gap_with_the_reply_budget(self):
        self.say("說個故事")
        self.assertEqual(self.send.texts(), ["第一段", "第二段", "第三段"])
        self.assertEqual([(a, t) for a, t, _ in self.gaps], [(CHAT, "第二段"), (CHAT, "第三段")])
        total = discord_routes.pacing(self.db, LINE_OWNER).total_s
        self.assertEqual([b for _, _, b in self.gaps], [total, total - 1.5])  # 一輪的總預算扣掉用掉的

    def test_pace_off_sends_back_to_back(self):
        self.setting("discord_pace", "關")
        self.say("說個故事")
        self.assertEqual(self.gaps, [])
        self.assertEqual(len(self.send.calls), 3)


# ---------- 被打斷沒講完的留到下一輪 ----------
class Carry(Parity):
    def setUp(self):
        super().setUp()
        self.reply = "第一段\n\n第二段\n\n第三段"

    def interrupt_after_first(self, xl):
        self.enqueue("說個故事")

        async def go():
            await xl.forward(self.job("說個故事"))
            while self.host.process_one():
                pass
            await xl.pump_once(0)  # 第一個泡泡送出
            transport.note_incoming(CHAT, time.time() + 1)  # 他又傳了
            while await xl.pump_once(0):
                pass
        asyncio.run(go())

    def test_interrupted_reply_is_carried_into_the_next_turn(self):
        self.setting("discord_rp_carry", "開")
        xl = self.xl = self.channel_for(xl_channel.LocalHost(self.host), scene=True)
        self.interrupt_after_first(xl)
        self.assertEqual(self.send.texts(), ["第一段"])
        self.assertEqual(xl.stats["carried"], 1)
        self.assertEqual(self.host.stats["carried"], 1)
        self.assertEqual(self.status(), ("done", None))
        self.assertEqual(reply_pacing.CARRY[("discord", LINE_OWNER)][0], ["第二段", "第三段"])

        self.reply = "好喔"
        self.say("等等，先說別的", "m5002")
        prompt = self.brain.calls[1]["prompt"]
        self.assertIn("第二段 / 第三段", prompt)  # 她知道上一輪沒講完的（reply_pacing.CARRY_NOTE）
        self.assertTrue(prompt.endswith("等等，先說別的"))
        self.assertNotIn(("discord", LINE_OWNER), reply_pacing.CARRY)  # 只帶一次

    def test_carry_off_sends_everything(self):
        xl = self.channel_for(xl_channel.LocalHost(self.host))
        self.interrupt_after_first(xl)
        self.assertEqual(self.send.texts(), ["第一段", "第二段", "第三段"])
        self.assertEqual(reply_pacing.CARRY, {})

    def test_host_refuses_to_carry_bubbles_with_files(self):
        self.host.receive({"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": "m9",
                           "text": "畫圖"})
        self.host.process_one()
        (item,) = self.host.take("discord", 0)
        self.host.items[item["key"]]["files"] = ["chart.png"]
        self.assertEqual(self.host.ack(item["key"], False, xl_host.CARRIED)["error"], "has_files")


# ---------- 她交 DSH 做好的檔附在最後一個泡泡 ----------
class OutboxFiles(Parity):
    def test_files_dropped_in_the_outbox_ride_on_the_last_bubble(self):
        root = Path(self.tmp.name) / "outbox"
        xl = self.channel_for(xl_channel.LocalHost(self.host), outbox=root, scene=True)
        self.xl = xl
        seen = {}

        def brain(turn):
            (state,) = list(xl.jobs.values())
            folder = Path(state["outbox"])
            seen["folder"], seen["prompt"] = folder, turn["prompt"]
            (folder / "report.md").write_text("# 報告\n內容", encoding="utf-8")
            (folder / "evil.exe").write_bytes(b"MZ")  # 不在白名單：不送
            return "做好了\n\n檔案在這"
        self.brain.fn = brain
        self.say("幫我整理成一份報告")
        self.assertIn(f"`{seen['folder'].parent}\\<名字>`", seen["prompt"])  # 她知道要放哪（xl_skills）
        self.assertIn(f"【回傳檔案】{seen['folder'].name}", seen["prompt"])
        self.assertEqual(self.send.calls[0]["files"], [])
        (attached,) = self.send.calls[-1]["files"]
        self.assertEqual((attached["name"], attached["mime"]), ("report.md", "text/markdown"))
        self.assertIn("報告".encode(), attached["data"])
        self.assertFalse(seen["folder"].exists())  # 送完整個刪掉
        self.assertEqual(xl.stats["files"], 1)

    def test_unused_outbox_folder_is_removed(self):
        root = Path(self.tmp.name) / "outbox"
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), outbox=root, scene=True)
        self.say("你好")
        self.assertEqual(list(root.iterdir()) if root.exists() else [], [])

    def test_app_send_turns_outbox_files_into_attachments(self):
        seen = {}

        async def fake_send(http, channel, job, text, title, **kw):
            seen.update(kw)
            return True
        with mock.patch.object(app, "send", fake_send):
            asyncio.run(app.discord_xl_send(None, None, {"reply": CHAT}, "檔案在這",
                                            files=[{"name": "a.csv", "mime": "text/csv", "data": b"x,y"}]))
        (attachment,) = seen["files"]
        self.assertEqual((attachment.name, attachment.mime, attachment.data), ("a.csv", "text/csv", b"x,y"))
        self.assertIsNone(seen["humane"])


# ---------- 引用、最後一則不留「輸入中」 ----------
class QuoteAndTyping(Parity):
    def test_quote_follows_the_existing_setting(self):
        self.say("你好", "m5001")
        self.assertIsNone(self.send.calls[0]["humane"])  # 關著時不引用
        reply_pacing.set_option(self.db, LINE_OWNER, "quote_reply", "on")
        with mock.patch.object(reply_pacing.RNG, "random", return_value=0.0):
            self.say("那你呢", "m5002")
        self.assertEqual(self.send.calls[1]["humane"].quote, "5002")

    def test_last_bubble_clears_typing_when_switched_on(self):
        self.reply = "一\n\n二"
        self.setting("discord_rp_typing_clean", "開")
        self.say("嗨")
        humane = [call["humane"] for call in self.send.calls]
        self.assertIsNone(humane[0])
        self.assertTrue(humane[-1].clean_typing)


# ---------- #設定 的聊天交大腦；【現場】這輪從 Discord 來 ----------
class SettingsRoomAndScene(Parity):
    def test_settings_room_chat_goes_to_the_new_brain_and_is_cleaned_short(self):
        discord_routes.set_route(self.db, LINE_OWNER, "settings", SETTINGS_ROOM)
        self.assertTrue(self.xl.route(LINE_OWNER, "這個設定是什麼意思", SETTINGS_ROOM))
        self.assertFalse(self.xl.route(LINE_OWNER, "/help", SETTINGS_ROOM))
        self.assertEqual(self.say("這個設定是什麼意思", reply=SETTINGS_ROOM), "forwarded")
        self.assertEqual(self.send.calls[0]["reply"], SETTINGS_ROOM)
        delivered = str(self.send.next)
        row = self.db.execute("SELECT tier FROM discord_cleanup WHERE channel_id=? AND message_id=?",
                              (SETTINGS_ROOM, delivered)).fetchone()
        self.assertEqual(row[0], "short")

    def test_brain_is_told_the_turn_comes_from_discord(self):
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), scene=True)
        self.say("你好")
        prompt = self.brain.calls[0]["prompt"].split("\n\n", 1)[1]  # 第一段是會話開頭的【工具】
        self.assertTrue(prompt.startswith(xl_scene.HEADS["system"]))
        self.assertIn(xl_scene.channel_line("discord", "owner"), prompt)
        self.assertTrue(prompt.endswith("\n\n【這句】\n你好"))
        self.assertEqual(self.send.texts(), ["好喔"])

    def test_host_hint_is_text_only_capped_and_only_for_the_owner(self):
        base = {"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": "m1", "text": "嗨"}
        self.assertNotIn("hint", self.host.normalize(base))
        with self.assertRaises(ValueError):  # 不是文字：整則拒收（400），和其他欄位一樣
            self.host.normalize({**base, "hint": {"x": 1}})
        self.assertEqual(len(self.host.normalize({**base, "hint": "很" * 5000})["hint"]), xl_host.HINT_LIMIT)
        self.assertEqual(xl_host._hint_lead({}, "嗨"), "嗨")
        self.assertEqual(xl_host._hint_lead({"hint": "從 Discord 來"}, "嗨"),
                         f"{xl_scene.HEADS['system']}\n從 Discord 來\n\n嗨")


# ---------- 附帶修：xl-host 的 --log 檔真的會產生 ----------
class LogFile(unittest.TestCase):
    def setUp(self):
        import logging  # noqa: PLC0415
        import tempfile  # noqa: PLC0415
        tmp = tempfile.TemporaryDirectory(prefix="xlparity_log_")
        self.addCleanup(tmp.cleanup)  # 最後才刪（Windows：檔案要先關）
        root = logging.getLogger()
        saved, level = list(root.handlers), root.level

        def restore():
            for handler in list(root.handlers):
                root.removeHandler(handler)
                if handler not in saved:
                    handler.close()
            for handler in saved:
                root.addHandler(handler)
            root.setLevel(level)
        self.addCleanup(restore)
        self.path = Path(tmp.name) / "xl-host" / "xl-host.log"
        logging.basicConfig(level=logging.INFO)  # 和 `python xl_host.py` 一樣：__main__ 先設過 root logger

    def test_log_file_exists_with_content_after_start(self):
        import logging  # noqa: PLC0415
        server = mock.Mock(server_address=("127.0.0.1", 0), serve_forever=mock.Mock(side_effect=KeyboardInterrupt))
        with mock.patch.object(xl_host, "make_server", return_value=server), mock.patch.dict(os.environ, {"XL_RECALL_SEMANTIC": "0"}):
            xl_host.main(["--log", str(self.path), "--port", "0", "--token-file", str(self.path.with_name("token"))])
        for handler in logging.getLogger().handlers:
            handler.flush()
        self.assertTrue(self.path.exists())
        self.assertIn("xl-host starting (brain=echo)", self.path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

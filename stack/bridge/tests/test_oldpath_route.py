"""Discord 一般聊天一律走大腦（沒有切換的開關）。

只用假大腦（xl_host.EchoBrain）、假的 send、系統暫存區的 DB；不連 DSH、不打線上埠、不花錢。
涵蓋：開關從程式、設定頁、說明表都拿掉；舊 DB 留著的值（xl_route=off）不再有作用；
一般聊天一律交大腦；指令、按了按鈕在等下一句、快速道照舊留舊路徑；
#設定 打的一般的話也交大腦、xl-host 連不上那一則排著等它回來；/new 一律換大腦的主會話；LINE（沒給 xl hook）完全不受影響。"""
from __future__ import annotations

import asyncio
import inspect
import sqlite3
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_routes  # noqa: E402
import line_inner  # noqa: E402
import line_menu  # noqa: E402
import settings_doc_rows  # noqa: E402
import transport  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
from test_g3_b1_xl_channel import CHAT, HIS_ID, SETTINGS_ROOM, TOKEN, Base, DownHost, line_chan  # noqa: E402
from test_p2_discord import Wire, fake_message  # noqa: E402
from test_p2_finish import LINE_OWNER  # noqa: E402


class SwitchIsGone(unittest.TestCase):
    def test_no_xl_route_anywhere_in_code_panel_or_doc(self):
        self.assertNotIn("xl_route", xl_host.SETTINGS)
        self.assertNotIn("xl_route", xl_host.HINTS)
        self.assertNotIn("xl_route", xl_host.SWITCHES)
        self.assertNotIn("xl_route", settings_doc_rows.ROWS)
        self.assertFalse(hasattr(xl_host, "route_on"))
        state = xl_host.panel_state(sqlite3.connect(":memory:"), LINE_OWNER)
        self.assertNotIn("xl_route", state)
        self.assertNotIn("xl_route", state["labels"])

    def test_set_option_refuses_the_old_switch(self):
        self.assertEqual(xl_host.set_option(sqlite3.connect(":memory:"), LINE_OWNER, "xl_route", "off"),
                         "不認得這個設定。")

    def test_routing_code_never_reads_a_switch(self):
        source = inspect.getsource(xl_channel.XlChannel.route) + inspect.getsource(xl_channel.XlChannel.active)
        self.assertNotIn("route_on", source)
        self.assertNotIn("xl_route", source)
        self.assertNotIn("import xl_host", inspect.getsource(gw))


class AlwaysNewBrain(Base):
    def legacy_off(self):
        """舊 DB 還留著 xl_route=off 時，也不能讓聊天回到舊路徑。"""
        line_inner.set_setting(self.db, LINE_OWNER, "xl_route", "off")

    def test_plain_chat_goes_to_the_new_brain_without_any_setting(self):
        self.assertTrue(self.xl.route(LINE_OWNER, "今天好累", CHAT))
        self.enqueue("今天好累")
        self.assertEqual(self.status(), ("xl", "今天好累"))

    def test_a_leftover_off_value_is_ignored(self):
        self.legacy_off()
        self.assertTrue(self.xl.route(LINE_OWNER, "今天好累", CHAT))
        self.assertEqual(self.say("今天好累"), "forwarded")
        self.assertEqual(self.send.texts(), ["好喔"])
        self.assertTrue(self.xl.active())

    def test_commands_menus_and_fast_lane_stay_on_the_old_path(self):
        self.assertFalse(self.xl.route(LINE_OWNER, "我的提醒", CHAT))  # 指令表認得的句子
        self.assertFalse(self.xl.route(LINE_OWNER, "/help", CHAT))
        self.assertFalse(self.xl.route(LINE_OWNER, "quote 內部標記", CHAT))  # 內部標記（附件以外）
        self.xl.fast = lambda text: text == "幾點"  # 快速道（app.is_fast 認得的）
        self.assertFalse(self.xl.route(LINE_OWNER, "幾點", CHAT))
        self.xl.fast = app.is_fast
        discord_routes.set_route(self.db, LINE_OWNER, "settings", SETTINGS_ROOM)
        self.assertTrue(self.xl.route(LINE_OWNER, "今天好累", SETTINGS_ROOM))
        self.assertFalse(self.xl.route(LINE_OWNER, "/help", SETTINGS_ROOM))  # #設定 的指令照舊
        self.assertTrue(self.xl.route(LINE_OWNER, "今天好累", CHAT))

    def test_waiting_for_the_next_line_after_a_button_stays_on_the_old_path(self):
        line_menu.set_pending("discord", LINE_OWNER, "remember")
        self.addCleanup(line_menu.clear_pending, "discord", LINE_OWNER)
        self.assertFalse(self.xl.route(LINE_OWNER, "明天要繳電話費", CHAT))

    def test_host_down_never_falls_back_to_the_old_worker(self):
        """xl-host 連不上時那一則排著（xlhold），舊 worker 不撿。"""
        xl = self.channel_for(DownHost())
        self.enqueue("你好")
        self.assertEqual(asyncio.run(xl.forward(self.job("你好"))), "held")
        self.assertEqual(self.status(), ("xlhold", "你好"))

    def test_line_without_an_xl_hook_is_untouched(self):
        self.enqueue("你好", "m1", route=False)
        self.assertEqual(self.status("m1"), ("queued", "你好"))


class OldFallbackGone(unittest.TestCase):
    """xl-host 連不上時「改交舊 worker 回」那段（_requeue）刪掉了；設定頁說明也不再這樣寫。"""

    def test_nothing_hands_a_new_brain_row_back_to_the_old_worker(self):
        import line_control_page  # noqa: PLC0415
        self.assertFalse(hasattr(xl_channel.XlChannel, "_requeue"))
        self.assertNotIn("status='queued'", inspect.getsource(xl_channel))
        self.assertNotIn("改由舊路徑回", inspect.getsource(line_control_page))


class OldPathEntriesMoved(Base):
    """按了「記住」「新增提醒」之後的下一句：照樣留指令層（route 判 False、舊 worker 當場做），但舊 worker 不再對 Discord 等他講完
    。實際存進去、提醒排進去在 test_olddel2 測。"""

    def setUp(self):
        super().setUp()
        discord_routes.set_setting(self.db, LINE_OWNER, "discord_rp_timing", "開")
        self.addCleanup(line_menu.clear_pending, "discord", LINE_OWNER)

    def test_button_next_line_stays_in_the_command_layer(self):
        line_menu.set_pending("discord", LINE_OWNER, "remind")
        self.assertFalse(self.xl.route(LINE_OWNER, "明天早上 8 點繳電話費", CHAT))
        line_menu.set_pending("discord", LINE_OWNER, "task")  # 交辦工作的下一句交大腦
        self.assertTrue(self.xl.route(LINE_OWNER, "幫我整理桌面的截圖", CHAT))

    def test_remember_sentence_stays_in_the_command_layer(self):
        self.assertFalse(self.xl.route(LINE_OWNER, "記住：我不吃香菜", CHAT))
        self.assertTrue(self.xl.route(LINE_OWNER, "/deep 颱風路徑", CHAT))  # 深查交大腦

    def test_old_worker_no_longer_waits_on_discord_rows(self):
        source = inspect.getsource(app.work_one)
        self.assertIn('if channel.name == "line" and not controls', source)
        self.assertNotIn('elif channel.name == "discord" and not controls', source)


class NewAlwaysRotates(Base):
    def test_new_rotates_the_main_session_even_with_a_leftover_off_value(self):
        line_inner.set_setting(self.db, LINE_OWNER, "xl_route", "off")
        transport.link(self.db, LINE_OWNER, "discord", HIS_ID)
        hooks = {"xl_send": lambda *a, **k: None, "xl_host": xl_channel.LocalHost(self.host), "fast": app.is_fast,
                 "hold": self.hold}
        before = self.host.rotation.generation(xl_host.MAIN_SESSION)

        async def go():
            async with Wire().client() as http:
                gateway = gw.Gateway(self.db, {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")},
                                     app.enqueue, http, hooks=hooks)
                await gateway.on_message(fake_message(line_menu.NEW_CHAT, author=HIS_ID, channel=CHAT,
                                                      message_id="7001"))
                await asyncio.gather(*gateway.background)
        asyncio.run(go())
        self.host.receive({"channel": "discord", "chat": CHAT, "sender": LINE_OWNER, "message_id": "m7002",
                           "text": "新的一天"})
        self.host.process_one()
        self.assertEqual(self.host.rotation.generation(xl_host.MAIN_SESSION), before + 1)


if __name__ == "__main__":
    unittest.main()

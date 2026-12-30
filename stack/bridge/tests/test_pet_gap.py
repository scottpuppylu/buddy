"""
不連模型、不連 dsh-pet、不碰螢幕、不碰正式 DB。"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import discord_routes  # noqa: E402
import line_deliver  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_reachout  # noqa: E402
import line_web_panel  # noqa: E402
import test_pet_worker as TW  # noqa: E402
from test_pet_self_act import live  # noqa: E402

NOON = TW.NOON


def run(coro):
    return asyncio.run(coro)


def jobs(db):
    db.execute("CREATE TABLE IF NOT EXISTS jobs (sender TEXT, channel TEXT, status TEXT, received_at REAL)")
    return db


def ready(db=None):
    rt, model, _, _ = TW.runtime(db)
    run(rt.tick())
    rt.tracker.state, rt.tracker.reason = "active", "input"
    return rt, model


class ReachoutSwitch(unittest.TestCase):
    """bubble_reachout 開＝「主動找你」關掉時泡泡一起停（他自己的選擇）；關＝泡泡照冒。預設開。"""

    def test_switch_off_keeps_bubbles(self):
        rt, _ = ready()
        self.assertEqual(P.SETTINGS["bubble_reachout"][2], "on")
        P.set_option(rt.db, "owner", "bubble_reachout", "off")
        line_reachout.set_option(rt.db, "owner", "reachout", "off")
        self.assertEqual(run(rt.show_bubble("owner", "嗨，忙完了？")), "shown")

    def test_switch_on_stops_bubbles_when_reachout_off(self):
        rt, model = ready()
        P.set_option(rt.db, "owner", "bubble_reachout", "on")
        line_reachout.set_option(rt.db, "owner", "reachout", "off")
        self.assertEqual(run(rt.show_bubble("owner", "嗨，忙完了？")), "off")
        self.assertEqual(model["write"], 0)
        line_reachout.set_option(rt.db, "owner", "reachout", "heartbeat")
        self.assertEqual(run(rt.show_bubble("owner", "嗨，忙完了？")), "shown")


class DiscordActs(unittest.TestCase):
    """Discord 回話時桌寵也跟著做動作。"""

    def test_act_plan_discord(self):
        rt, _ = live()
        self.assertIsNotNone(rt.act_plan(rt.cfg(), "discord"))
        P.set_option(rt.db, "owner", "self_line", "off")
        self.assertEqual(rt.act_block(rt.cfg(), "discord"), "line-off")
        P.set_option(rt.db, "owner", "self_line", "on")
        rt.tracker.state = "nearby"
        self.assertEqual(rt.act_block(rt.cfg(), "discord"), "line-off")

    def test_standby_blocks_discord_acts(self):
        rt, _ = live()
        rt.hush = True
        self.assertEqual(rt.act_block(rt.cfg(), "discord"), "standby")


class SourceNotes(unittest.TestCase):
    """來源附註寫清楚 LINE、Discord、桌寵各自怎麼標。"""

    def test_notes(self):
        self.assertIn("桌寵", line_reachout.PET_TYPE_NOTE)
        self.assertIn(line_reachout.PET_MARK, line_reachout.MARK_NOTE)
        self.assertNotIn("LINE", line_reachout.PET_TYPE_NOTE)
        # 不用另外附 Discord 來源（Discord 聊天由大腦接，它自己知道是哪個頻道）
        self.assertFalse(hasattr(discord_routes, "VIA_DISCORD"))


class PanelSettings(unittest.TestCase):
    """新設定兩個設定頁都看得到（都從 PET_GROUPS 的「泡泡」組畫）。"""

    def test_new_settings_in_bubble_group(self):
        group = next(names for title, names, _ in line_web_panel.PET_GROUPS if title == "泡泡")
        self.assertIn("bubble_reachout", group)
        self.assertTrue(set(group) <= set(P.SETTINGS))
        self.assertNotIn("bubble_daily", P.SETTINGS)  # 只有顯示、沒有作用，拿掉了

    def test_dead_quiet_hours_are_gone(self):
        """安靜時段、心跳時段都沒有人讀：兩頁不再出現，也不說泡泡照時段。"""
        import line_control_page  # noqa: PLC0415
        page = line_control_page.PAGE
        for word in ("quiet_start", "hb_start", "安靜時段", "心跳的時段"):
            self.assertNotIn(word, page)
        self.assertIn("什麼時候冒由她自己決定", page)


if __name__ == "__main__":
    unittest.main()

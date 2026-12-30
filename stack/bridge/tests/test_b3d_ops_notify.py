"""他自己選過的照他選的。
沿用 test_g3a1_schedule_host 的假 LINE／Discord 線路，不連外。"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import unittest
from unittest import mock

import httpx

import discord_outbox
import discord_routes
import line_care
import line_inner
import notify_route
from test_g3a1_schedule_host import (CHAT, NOW, OWNER, SETTINGS, LineChannel, Wire, add_reminder, database,
                                     discord_chan, due_now, prefer, run)


class UnsetDefaultTests(unittest.TestCase):
    def test_unset_or_unreadable_is_discord(self):
        db = database()
        self.assertEqual(notify_route.preference(db, OWNER), "Discord＋App")  # App 沒開時只送 Discord
        closed = sqlite3.connect(":memory:")
        closed.close()
        self.assertEqual(notify_route.preference(closed, OWNER), "Discord＋App")

    def test_line_only_is_not_a_choice(self):
        self.assertNotIn("LINE", notify_route.CHOICES)
        db = database()
        self.assertEqual(discord_routes.set_setting(db, OWNER, notify_route.SETTING, "LINE"), "不認得這個選項。")
        self.assertEqual(notify_route.preference(db, OWNER), notify_route.DEFAULT)

    def test_reminder_goes_to_discord_with_or_without_line_token(self):
        for line in (None, LineChannel()):
            db = database(line_owner=line is not None)
            add_reminder(db, "繳電話費", due_now())
            wire, held, _ = run(db, lambda s: s.tick(NOW), line=line)
            self.assertEqual((wire.pushed, wire.channels(), held), ([], [CHAT], []))

    def test_health_alert_goes_to_discord_settings_without_line_token(self):
        wire = Wire(health=503)

        async def body(s):
            for _ in range(2):
                with mock.patch.object(line_care, "WATCHDOG_LOG", os.devnull):
                    await s.care.health(NOW)
        wire, held, _ = run(database(line_owner=False), body, wire=wire)
        self.assertEqual(len([t for t in wire.texts(SETTINGS) if "連不上" in t]), 1)  # 只剩大腦；搜尋不再是一台要檢查的服務
        self.assertEqual((wire.pushed, held, wire.texts(CHAT)), ([], [], []))

    def test_discord_unreachable_is_queued_not_sent_to_line(self):
        db = database(settings=False)
        wire, _, where = run(db, lambda s: s.notify("line", OWNER, "備份失敗"), line=LineChannel())
        self.assertEqual((where, wire.pushed), (("discord",), []))
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)


if __name__ == "__main__":
    unittest.main()

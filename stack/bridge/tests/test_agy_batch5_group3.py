"""Discord 表情回應。"""
import asyncio
import datetime
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

import httpx

TESTS_DIR = Path(__file__).resolve().parent
BRIDGE = TESTS_DIR.parent
for p in (str(TESTS_DIR), str(BRIDGE)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("LINE_SEMANTIC", "0")

import app  # noqa: E402
import discord_routes  # noqa: E402
import line_heartbeat  # noqa: E402
import line_inner  # noqa: E402
import line_ownlife  # noqa: E402
import line_reachout  # noqa: E402
import transport  # noqa: E402
import xl_reach  # noqa: E402

TAIPEI = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 9, 15, 0, tzinfo=TAIPEI)


def _bridge_db():
    db = sqlite3.connect(":memory:")
    line_inner.init(db)
    discord_routes.migrate(db)
    line_heartbeat.init(db)
    line_reachout.init(db)
    line_ownlife.init(db)
    xl_reach.init(db)
    return db


class Dg5DiscordReactionTests(unittest.TestCase):
    def setUp(self):
        self.db = _bridge_db()

    def tearDown(self):
        self.db.close()

    def test_keyword_rules_are_gone(self):
        """表情改由她自己選（test_dchuman1.HerReaction）；看關鍵字擲骰子那套刪了，舊呼叫端拿到的是「不按」。"""
        self.assertEqual(discord_routes.SETTINGS["discord_react"][2], "開")
        for gone in ("pick_reaction", "reaction_allowed", "record_reaction"):
            self.assertFalse(hasattr(discord_routes, gone))
        for gone in ("REACTION_WHITELIST", "REACTION_COOLDOWN_SEC", "REACTION_DAILY_CAP", "REACTION_PROB"):
            self.assertFalse(hasattr(discord_routes, gone), gone)

    def test_transport_add_reaction_encoding_and_error_safety(self):
        seen = []

        def handler(request):
            seen.append((request.method, str(request.url)))
            return httpx.Response(204)

        tp = transport.DiscordTransport(app.Channel("discord", "", "tok-test", "Uowner", ""))
        async def run_ok():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await tp.add_reaction(client, "123456789012345678", "998877665544332211", "🎉")

        self.assertTrue(asyncio.run(run_ok()))
        self.assertEqual(seen[0][0], "PUT")
        self.assertIn("/reactions/%F0%9F%8E%89/@me", seen[0][1])

        def fail_handler(request):
            raise httpx.ConnectError("boom", request=request)

        async def run_fail():
            async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as client:
                return await tp.add_reaction(client, "123456789012345678", "998877665544332211", "👍")

        self.assertFalse(asyncio.run(run_fail()))


if __name__ == "__main__":
    unittest.main()

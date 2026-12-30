"""The nightly run first pulls the newest chats into the archive (so last night's talk
is there for every later step), and the bridge applies the owner's settings-page values at boot (so the
nightly work does not run on the code defaults until the first reply).

Run (in stack/bridge): python -m unittest discover -s tests -p "test_g12b_nightly_settings.py"

Only fakes and temp SQLite files; nothing reaches Open WebUI or LINE.
"""

import asyncio
import inspect
import os
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_context as LC  # noqa: E402
import line_diary  # noqa: E402
import line_guard  # noqa: E402
import line_inner  # noqa: E402
import line_nightly as N  # noqa: E402
from test_line_lanes import CHANNEL, make_db  # noqa: E402
from test_mem_nightly import NOW, FakeWeb  # noqa: E402

YESTERDAY = int(NOW) - 86400 + 6 * 3600  # 昨天 10:40


class ChatWeb(FakeWeb):
    """FakeWeb plus one Open WebUI chat from yesterday that the archive has not synced yet."""

    async def call(self, method, path, json=None, **kwargs):  # noqa: A002
        if path.startswith("/api/v1/chats/list"):
            return [{"id": "chat-1", "updated_at": YESTERDAY}] if path.endswith("page=1") else []
        if path == "/api/v1/chats/chat-1":
            return {"chat": {"history": {"messages": {
                "m1": {"id": "m1", "role": "user", "content": "我在想要不要換工作", "timestamp": YESTERDAY},
                "m2": {"id": "m2", "role": "assistant", "content": "怎麼突然想換？", "timestamp": YESTERDAY + 5},
                "m3": {"id": "m3", "role": "user", "content": "主管一直值班", "timestamp": YESTERDAY + 60},
            }}}}
        return await super().call(method, path, json=json, **kwargs)


class NightlySyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_last_nights_chat_is_archived_first(self):
        asyncio.run(N.run(self.ctx, ChatWeb(), NOW))
        archived = self.ctx.db.execute("SELECT count(*) FROM archive").fetchone()[0]
        self.assertEqual(archived, 3)
        self.assertEqual(self.ctx.db.execute("SELECT count(*) FROM diary").fetchone()[0], 0)  # 夜裡不代寫日記

    def test_sync_failure_does_not_stop_the_night(self):
        web = FakeWeb()  # no chats endpoint: the sync fails quietly
        report = asyncio.run(N.run(self.ctx, web, NOW))
        self.assertIn("trash_purged", report)


GUARDED = ((N, "NIGHT_AT"), (N, "SCAN"), (N, "DUP_MERGE"), (line_diary, "WEEKLY"), (line_guard, "CUT_GUARD"),
           (line_guard, "PAST_MODE"), (line_guard, "PAST_DETAIL"),
           (LC, "CORE_MODE"),
           (LC, "CORE_TOTAL"), (LC, "CERTAINTY"))


class BootSettingsTest(unittest.TestCase):
    def setUp(self):
        self.db, self.path = make_db()
        self.saved = [(module, name, getattr(module, name)) for module, name in GUARDED]

    def tearDown(self):
        for module, name, value in self.saved:
            setattr(module, name, value)
        self.db.close()
        os.unlink(self.path)

    def test_boot_applies_the_owners_panel_values(self):
        line_inner.set_setting(self.db, "owner-1", "night_at", "03:30")
        line_inner.set_setting(self.db, "owner-1", "weekly_note", "off")
        N.NIGHT_AT, line_diary.WEEKLY = "04:30", "on"
        app.boot_settings(self.db, {"line": CHANNEL})
        self.assertEqual((N.NIGHT_AT, line_diary.WEEKLY), ("03:30", "off"))

    def test_boot_without_an_owner_keeps_defaults(self):
        channel = app.Channel("line", "secret", "token", "", "pairing-1234567890")
        N.NIGHT_AT = "04:30"
        app.boot_settings(self.db, {"line": channel})
        self.assertEqual(N.NIGHT_AT, "04:30")

    def test_lifespan_calls_it(self):
        self.assertIn("boot_settings(db, channels)", inspect.getsource(app.lifespan.__wrapped__))


if __name__ == "__main__":
    unittest.main()

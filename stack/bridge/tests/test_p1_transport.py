"""通道層介面、transports 身分對應表、按鈕清單轉成平台按鈕、Discord 空殼。"""
import asyncio
import inspect
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import app  # noqa: E402
import line_schedule  # noqa: E402
import transport  # noqa: E402


def fresh_db():
    folder = tempfile.mkdtemp(prefix="p1_transport_")
    db = sqlite3.connect(os.path.join(folder, "t.sqlite3"))
    db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT NOT NULL)")
    db.execute("CREATE TABLE chats (channel TEXT, sender TEXT, chat_id TEXT, PRIMARY KEY(channel, sender))")
    db.executemany("INSERT INTO owners VALUES (?, ?)", [("line", "Uowner"), ("ig", "17890")])
    db.execute("INSERT INTO chats VALUES ('line', 'Uowner', 'chat-1')")
    db.commit()
    return db, folder


def close(db, folder):
    db.close()
    for name in os.listdir(folder):
        os.remove(os.path.join(folder, name))
    os.rmdir(folder)


def dump(db, skip=("transports",)):
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {t: db.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in tables if t not in skip}


class Chan:
    def __init__(self, name, owner=""):
        self.name, self.owner, self.token = name, owner, "tok"


class PrincipalTable(unittest.TestCase):
    def setUp(self):
        self.db, self.folder = fresh_db()

    def tearDown(self):
        close(self.db, self.folder)

    def rows(self):
        return self.db.execute("SELECT principal, channel, address, preferred FROM transports "
                               "ORDER BY channel, address").fetchall()

    def test_existing_owners_map_to_themselves_and_rerun_is_identical(self):
        before = dump(self.db)
        transport.migrate(self.db, {"line": Chan("line", "Uowner"), "ig": Chan("ig")}, now=1.0)
        first = self.rows()
        self.assertEqual(first, [("17890", "ig", "17890", 0), ("Uowner", "line", "Uowner", 1)])
        transport.migrate(self.db, {"line": Chan("line", "Uowner")}, now=2.0)
        self.assertEqual(self.rows(), first)  # 可以重跑
        self.assertEqual(dump(self.db), before)  # 沒有搬資料、沒有改其他表
        self.assertEqual(transport.principal_for(self.db, "line", "Uowner"), "Uowner")

    def test_env_owner_counts_even_before_pairing(self):
        self.db.execute("DELETE FROM owners")
        transport.migrate(self.db, {"line": Chan("line", "Uenv")}, now=1.0)
        self.assertEqual(self.rows(), [("Uenv", "line", "Uenv", 1)])

    def test_discord_identity_follows_line_principal(self):
        transport.migrate(self.db, {}, now=1.0)
        transport.link(self.db, "Uowner", "discord", "123456789012345678", now=3.0)
        self.assertEqual(transport.principal_for(self.db, "discord", "123456789012345678"), "Uowner")
        self.assertEqual(transport.addresses(self.db, "Uowner"),
                         [("line", "Uowner", True), ("discord", "123456789012345678", False)])
        transport.link(self.db, "Uother", "discord", "123456789012345678", preferred=True, now=4.0)
        self.assertEqual(transport.principal_for(self.db, "discord", "123456789012345678"), "Uother")

    def test_unknown_address_and_missing_table_fall_back_to_address(self):
        self.assertEqual(transport.principal_for(self.db, "line", "Unobody"), "Unobody")
        self.assertEqual(transport.addresses(self.db, "Uowner"), [])
        transport.migrate(self.db, {}, now=1.0)
        self.assertEqual(transport.principal_for(self.db, "discord", "999"), "999")

    def test_unmigrate_restores_the_original_database(self):
        before = dump(self.db, skip=())
        transport.migrate(self.db, {"line": Chan("line", "Uowner")}, now=1.0)
        transport.unmigrate(self.db)
        transport.unmigrate(self.db)  # 重跑也沒事
        self.assertEqual(dump(self.db, skip=()), before)
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name IN ('transports', 'transports_principal')").fetchone())


class StandbyButtonsRender(unittest.TestCase):
    def test_neutral_buttons_render_by_kind(self):
        self.assertEqual(transport.action_of(transport.Button.command("看結果", "/result")),
                         app.line_menu.postback("看結果", "/result"))
        self.assertEqual(transport.action_of(transport.Button.link("⚙️ 設定", "https://x/panel")),
                         {"type": "uri", "label": "⚙️ 設定", "uri": "https://x/panel"})
        native = app.line_menu.postback("🔊 聽語音", "/voice")
        back = transport.Button.from_line(native)
        self.assertEqual((back.kind, back.label, back.value), ("command", "🔊 聽語音", "/voice"))
        self.assertIs(transport.action_of(back), native)


class Interface(unittest.TestCase):
    def test_channels_pick_their_transport(self):
        self.assertIsInstance(transport.for_channel(Chan("line")), transport.Nowhere)
        self.assertIsInstance(transport.for_channel(Chan("ig")), transport.IgTransport)
        self.assertIsInstance(transport.for_channel(Chan("other")), transport.Nowhere)
        self.assertEqual(transport.LINE_LIMITS.max_messages, app.line_deliver.LINE_MAX_MESSAGES)
        self.assertEqual((app.LINE_PART, app.LINE_PARTS), (4900, 4))

    def test_discord_is_an_empty_shell_and_off(self):
        source = (HERE.parent / "transport.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"^\s*(import|from)\s+discord", source, re.M))
        # 另開一個行程看：同一輪別的測試會先載入 discord，在這裡看 sys.modules 會跟著測試順序變
        code = "import sys, test_p1_transport; sys.exit('discord' in sys.modules)"
        self.assertEqual(subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=HERE.parent, capture_output=True,
                                        env={**os.environ, "PYTHONPATH": str(HERE)}, check=False).returncode, 0)
        self.assertFalse(transport.DISCORD_ENABLED)
        self.assertEqual(transport.discord_tasks(), [])
        self.assertEqual((transport.DISCORD_LIMITS.buttons, transport.DISCORD_LIMITS.row), (25, 5))
        # send 已實作（test_p2_discord 詳測）；沒有頻道 ID 時不送、回 False，不碰網路
        self.assertFalse(asyncio.run(transport.DiscordTransport(Chan("discord")).send(None, {}, "hi", "t")))
        self.assertEqual(list(app.CHANNEL_TASKS), ["discord"])
        self.assertIn("CHANNEL_TASKS", inspect.getsource(app.lifespan))
        self.assertIn("transport.migrate(db, channels)", inspect.getsource(app.lifespan))


if __name__ == "__main__":
    unittest.main()

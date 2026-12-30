"""她的改變帳在 bridge 啟動（app.open_db）就建好、被看管的表掛上 shadow trigger。

順帶抓到的缺陷：bridge 的連線是 line_sqlite.LockedConnection（不是 sqlite3.Connection），原本的
`isinstance(db, sqlite3.Connection)` 會讓每一次 begin 都直接回 None、帳一列都沒記。這裡用暫存 DB 驗：
啟動後有帳表和 trigger、上鎖的連線照樣記帳、有附理由的改動對帳是 0 告警、繞過的寫入抓得到。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_sqlite  # noqa: E402
import xl_persona  # noqa: E402
import xl_selfchange as SC  # noqa: E402


class BootTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="i0-boot-")
        self.addCleanup(self.tmp.cleanup)
        with mock.patch.dict(os.environ, {"DB_PATH": os.path.join(self.tmp.name, "bridge.sqlite3")}):
            self.db = app.open_db()
        self.addCleanup(self.db.close)

    def names(self, kind):
        return {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type=?", (kind,)).fetchall()}

    def test_open_db_creates_ledger_and_attaches_watch(self):
        tables, triggers = self.names("table"), self.names("trigger")
        for table in ("self_change_log", "self_change_ctx", "self_change_shadow", "self_change_snapshots"):
            self.assertIn(table, tables)
        self.assertIn("self_change_log_no_update", triggers)
        self.assertIn("inner_settings", tables)  # line_inner.init 在 open_db 裡建
        for op in ("insert", "update", "delete"):
            self.assertIn(f"sc_inner_settings_{op}", triggers)
        self.assertFalse(self.db.in_transaction)  # 啟動完不握著寫鎖（別的行程照樣寫得進來）
        SC.audit(self.db)
        self.assertFalse(self.db.in_transaction)  # 對帳（唯讀）也不開交易

    def test_open_db_twice_is_idempotent(self):
        before = self.names("trigger")
        with mock.patch.dict(os.environ, {"DB_PATH": os.path.join(self.tmp.name, "bridge.sqlite3")}):
            again = app.open_db()
        self.addCleanup(again.close)
        self.assertEqual(self.names("trigger"), before)

    def test_locked_connection_is_a_real_db(self):
        self.assertIsInstance(self.db, line_sqlite.LockedConnection)
        self.assertTrue(SC.is_db(self.db))
        self.assertTrue(SC.is_db(sqlite3.connect(":memory:")))
        self.assertFalse(SC.is_db(mock.MagicMock()))
        self.assertFalse(SC.is_db(None))

    def test_logged_change_on_locked_connection(self):
        with SC.change(self.db, "setting", "x", session="chat", actor="her", before="1", after="2") as cid:
            self.db.execute("INSERT INTO inner_settings (channel, sender, name, value) VALUES ('line', 'U', 'x', '2')")
        self.assertIsInstance(cid, int)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM self_change_log").fetchone()[0], 1)
        report = SC.audit(self.db)
        self.assertEqual((report["shadow_rows"], report["unlogged"], report["changes"]), (1, 0, 1))

    def test_bypassed_write_is_caught(self):
        with self.db:
            self.db.execute("INSERT INTO inner_settings (channel, sender, name, value) VALUES ('line', 'U', 'y', '1')")
        self.assertEqual(SC.audit(self.db)["unlogged_by_table"], {"inner_settings": 1})

    def test_meta_rows_not_watched(self):
        with self.db:
            self.db.execute("INSERT INTO inner_settings (channel, sender, name, value) "
                            "VALUES ('line', '__meta__', 'z', '1')")
        self.assertEqual(SC.audit(self.db)["shadow_rows"], 0)

    def test_persona_edit_on_locked_connection_snapshots_and_logs(self):
        persona = Path(self.tmp.name) / "persona.md"
        persona.write_text("## 一\n一的內容\n## 二\n二的內容\n", encoding="utf-8")
        xl_persona.seed(self.db, persona, now=1000.0)
        with self.db:
            xl_persona._snapshot(self.db, "preevo", "him", "演化前", 1000.0, locked=1)  # noqa: SLF001
        xl_persona.set_option(self.db, "U", "persona_self_write", "on")
        key = self.db.execute("SELECT key FROM persona_self ORDER BY ord LIMIT 1").fetchone()[0]
        ok, msg = xl_persona.write_section(self.db, "U", key, "## 一\n我想更直接一點\n", author="buddy",
                                           reason="想改", now=2000.0)
        self.assertTrue(ok, msg)
        row = self.db.execute("SELECT actor, snapshot_id FROM self_change_log WHERE system='persona' "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row[0], "her")
        self.assertIsNotNone(row[1])  # 改之前的快照（上鎖的連線也要存）
        self.assertEqual(SC.audit(self.db)["unlogged_by_table"].get("persona_self"), None)


if __name__ == "__main__":
    unittest.main()

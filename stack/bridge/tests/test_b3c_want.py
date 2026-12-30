"""

白名單外的鍵改不到；自己調的進改變帳、退得回去；他的原話核對（he_said）給別的工具用。一律 :memory: 或暫存 sqlite，不打 API。
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_self_mem as base  # noqa: E402  # 會把 bridge 加進 sys.path

import line_inner  # noqa: E402
import line_pet_presence  # noqa: E402
import mylog_mcp  # noqa: E402
import settings_doc  # noqa: E402
import xl_idle  # noqa: E402
import xl_life  # noqa: E402
import xl_selfchange  # noqa: E402
import xl_selfrestore  # noqa: E402
import xl_want  # noqa: E402

OWNER = base.OWNER
KEY = "pet_self_hourly"
# 永遠不給她自己調的（金鑰、花費、公開、權限、未成年檢查、工具、人設開關、模型、螢幕）
NEVER = ("spend_cap_life", "xl_idle_day_cap", "standby_on",
         "persona_self_write", "model", "ownlife_login_runs", "pet_s_ocr", "pet_chat_look", "selftune",
         "xl_want_selftune", "xl_shot_snapshot", "work", "life_flavor")


class Base(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.events = Path(tmp.name) / "guard.jsonl"
        patch = mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": str(self.events)})
        patch.start()
        self.addCleanup(patch.stop)
        self.now = 1_700_000_000.0
        self.n = 0

    def tick(self):
        self.now += 60
        return self.now

    def ask(self, what="想在桌面上多走動一點"):
        return xl_want.ask(self.db, OWNER, what, now=self.tick())

    def tune(self, key, value):
        return xl_want.tune(self.db, OWNER, key, value, reason="想多動")

    def value(self, name="self_hourly"):
        return line_pet_presence.setting(self.db, OWNER, name)

    def denied(self):
        return [json.loads(x) for x in self.events.read_text(encoding="utf-8").splitlines()] if self.events.exists() else []


class Whitelist(Base):
    def test_never_keys_cannot_be_changed(self):
        for key in NEVER:
            with self.subTest(key=key):
                self.assertNotIn(key, xl_want.WHITELIST)
                self.assertFalse(self.tune(key, "on")["ok"])
        line_inner.init(self.db)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM inner_settings WHERE sender=?", (OWNER,)).fetchone()[0], 0)
        rows = self.denied()
        self.assertEqual(len(rows), len(NEVER))
        self.assertEqual({(r["rule"], r["action"]) for r in rows}, {("SELFTUNE", "deny")})
        self.assertFalse([r for r in rows if "on" == r["type"]])

    def test_every_listed_key_is_real_and_not_a_protected_kind(self):
        bad = ("cap", "spend", "cost", "token", "model", "key", "persona", "daily_cap", "ocr", "shot", "look",
               "authz", "route", "notify", "minor", "tools")
        for key, (_kind, module, name) in xl_want.WHITELIST.items():
            with self.subTest(key=key):
                self.assertGreaterEqual(len(xl_want.spec(key)[1]), 2)
                self.assertIn(xl_want.spec(key)[2], xl_want.spec(key)[1])
                if key != "mood_wait_cap_min":
                    self.assertFalse([b for b in bad if b in key])


class Hers(Base):
    def test_she_tunes_without_asking(self):
        self.assertTrue(self.tune(KEY, "10")["ok"])
        self.assertEqual(self.value(), "10")
        self.assertFalse(self.tune(KEY, "500")["ok"])  # 設定頁沒有的值
        self.assertEqual(self.value(), "10")

    def test_master_switch(self):
        self.assertIn("關", xl_life.set_any(self.db, OWNER, "selftune", "off"))
        self.assertFalse(self.tune(KEY, "10")["ok"])
        xl_life.set_any(self.db, OWNER, "selftune", "on")
        self.assertTrue(self.tune(KEY, "10")["ok"])

    def test_switch_words_in_chinese_work(self):
        self.assertTrue(self.tune("discord_react", "關")["ok"])
        self.assertTrue(self.tune("discord_react", "開")["ok"])
        self.assertTrue(self.tune("pet_mood_idle", "關")["ok"])
        self.assertEqual(self.value("mood_idle"), "off")


class LedgerAndRollback(Base):
    def test_in_the_ledger_and_restores_to_the_snapshot(self):
        line_inner.set_setting(self.db, OWNER, KEY, "6", source="panel")
        xl_selfchange.snapshot(self.db, "manual", now=time.time())
        at = time.time()
        time.sleep(0.05)  # Windows 的時鐘一格約 16 毫秒：後面的改動要真的落在 at 之後
        sha = xl_selfchange.state_shas(xl_selfchange.state_rows(self.db))[0]["setting"]
        self.assertTrue(self.tune(KEY, "10")["ok"])
        row = self.db.execute("SELECT system, actor, reason_her FROM self_change_log WHERE system='setting' "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row, ("setting", "her", "想多動"))
        xl_selfrestore.apply(self.db, ("setting",), at, actor="him", reason="退回看看")
        self.assertEqual(self.value(), "6")
        self.assertEqual(xl_selfchange.state_shas(xl_selfchange.state_rows(self.db))[0]["setting"], sha)


class SheSeesIt(Base):
    def test_what_she_wants_is_in_her_facts(self):
        self.ask()
        self.assertIn("想在桌面上多走動一點", xl_idle.chat_facts(self.db, OWNER, self.now + 5))
        self.assertIn("想在桌面上多走動一點", xl_idle.more_facts(self.db, OWNER, self.now + 5))

    def test_nothing_wanted_adds_nothing(self):
        self.assertNotIn("我想跟他要的", xl_idle.chat_facts(self.db, OWNER, self.now))

    def test_documented_and_on_the_page(self):
        self.assertIn("selftune", settings_doc.ROWS)
        state = xl_life.panel_state(self.db, OWNER)
        self.assertEqual(state["selftune"], "on")
        self.assertIn("selftune", xl_life.settings_names())


class Tool(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "line.sqlite3"
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE owners (sender TEXT)")
        db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        db.commit()
        db.close()

    def call(self, role="chat", name="ask_him", **args):
        res = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                               self.path, role)["result"]
        return res["content"][0]["text"], res["isError"]

    def test_wanting_something(self):
        text, bad = self.call(action="ask", what="想跟他一起看海")
        self.assertFalse(bad)
        self.assertIn("#1", self.call(action="ask", what="想跟他一起看海")[0])  # 同一件不會越記越多
        self.assertIn("放下了", self.call(action="drop", id=1)[0])
        self.assertIn("想跟他一起看海", self.call(action="list")[0])
        self.assertTrue(self.call(action="ask")[1])
        for old in ("keys", "agreed", "confirmed", "tune"):
            self.assertTrue(self.call(action=old, id=1)[1], old)

    def test_the_list_shows_what_she_can_tune_and_who_moved_it(self):
        text, bad = self.call(name="my_settings")
        self.assertFalse(bad)
        for key in xl_want.WHITELIST:
            self.assertIn(xl_want.spec(key)[0], text)
        text, bad = self.call(name="my_settings", role="idle", action="set", key=KEY, value="10", why="今天想多動")
        self.assertFalse(bad, text)
        self.assertIn("→ 10", text)
        self.assertRegex(self.call(name="my_settings")[0], "我從 6 改成 10，因為今天想多動")
        self.assertTrue(self.call(name="my_settings", action="set", key="persona_self_write", value="on")[1])


if __name__ == "__main__":
    unittest.main()

"""Shared xl_mind ledger across all 6 domains: regression tests."""
from __future__ import annotations

import asyncio
import datetime
import inspect
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_audit1_work import OWNER, Clock, FixedBrain  # noqa: E402

import app  # noqa: E402
import dsh_service  # noqa: E402
import line_deliver  # noqa: E402
import line_facts  # noqa: E402
import line_heartbeat  # noqa: E402
import line_inner  # noqa: E402
import line_pet_worker  # noqa: E402
import line_selfmem  # noqa: E402
import line_usage  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_after  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_work  # noqa: E402
import xl_sqlite  # noqa: E402
from sort_rows import said_done  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 14, 30).timestamp()


class SelfMindLedgerTests(unittest.TestCase):
    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        self.standby = mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False)
        self.standby.start()
        self.addCleanup(self.standby.stop)
        self.addCleanup(self.db.close)

    def test_append_only_supersedes_and_priority(self):
        i1 = xl_mind.add(self.db, OWNER, "want", "life", "看 Polars 向量檢索教學", why="剛剛好奇", now=NOW)
        i2 = xl_mind.add(self.db, OWNER, "promise", "work", "幫他確認備份腳本", why="他叫我查", now=NOW + 10)
        self.assertIsNotNone(i1)
        self.assertIsNotNone(i2)
        items = xl_mind.active(self.db, OWNER, now=NOW + 20)
        self.assertEqual({x["id"] for x in items}, {i2, i1})  # 還沒到期的誰先誰後輪流，不偏袒

        done_id = xl_mind.transition(self.db, OWNER, i1, "done", why="讀完了還記筆記", src="test", now=NOW + 60)
        self.assertNotEqual(done_id, i1)
        # append-only：舊列留著且 state 沒被蓋寫
        old_row = self.db.execute("SELECT state, supersedes FROM xl_mind WHERE id=?", (i1,)).fetchone()
        new_row = self.db.execute("SELECT state, supersedes FROM xl_mind WHERE id=?", (done_id,)).fetchone()
        self.assertEqual(old_row, ("want", None))
        self.assertEqual(new_row, ("done", i1))
        self.assertEqual([x["id"] for x in xl_mind.active(self.db, OWNER, now=NOW + 70)], [i2])

    def test_dg3_care_dg6_later_and_dg10_uncalled_check(self):
        c1 = xl_mind.add(self.db, OWNER, "care", "reach", "他感冒還在發燒", why="早上說頭很痛", now=NOW)
        self.assertIsNotNone(c1)
        clean, mins = xl_mind.parse_later("我等一下再去查 [LATER 30] 先跟你說一聲")
        self.assertEqual(clean, "我等一下再去查先跟你說一聲")
        self.assertEqual(mins, [30])
        l1 = xl_mind.record_later(self.db, OWNER, "查 Python 3.13 更新細節", 30, now=NOW)
        self.assertEqual(self.db.execute("SELECT state FROM xl_mind WHERE id=?", (l1,)).fetchone()[0], "later")
        scheds = self.db.execute("SELECT text FROM life_sched WHERE sender=?", (OWNER,)).fetchall()
        self.assertTrue(any("Python 3.13" in r[0] for r in scheds))

        # 她自己認出「說查過、其實沒查」，工具紀錄也真的是空的 → 留一筆抽查，不記成她的待辦
        reply = "我剛剛幫你查了昨天的記錄，沒問題！"
        self.assertEqual(said_done(self.db, OWNER, reply, reply, ["mcp__mylog__my_log"]), 0)  # 翻自己的帳也是查
        self.assertEqual(said_done(self.db, OWNER, reply, reply), 1)
        self.assertEqual({r["id"] for r in xl_mind.active(self.db, OWNER, now=NOW)}, {c1, l1})

    def test_standby_isolation(self):
        # standby 開著：不寫入、也不讀出 xl_mind
        with mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: True):
            self.assertIsNone(xl_mind.add(self.db, OWNER, "want", "chat", "這時候不該記", now=NOW))
            self.assertEqual(xl_mind.scene_block(self.db, OWNER, now=NOW), "")

    def test_extract_after_turn_every_turn(self):
        calls = []

        async def fake_ask(_sys, user):
            calls.append(user)
            return json.dumps({"rows": [{"k": "我答應的", "t": "查台鐵誤點退票規定", "q": "我明天再幫你查台鐵退票規定喔"}]},
                              ensure_ascii=False)

        # 沒線索也整理（每輪都叫一次）
        r0 = asyncio.run(xl_mind.extract_after_turn(self.db, None, OWNER, "早安", "早安呀", now=NOW, ask_fn=fake_ask))
        self.assertTrue(r0["ran"])
        self.assertEqual(len(calls), 1)

        r1 = asyncio.run(xl_mind.extract_after_turn(
            self.db, None, OWNER, "退票怎麼算", "我明天再幫你查台鐵退票規定喔", now=NOW, ask_fn=fake_ask,
        ))
        self.assertTrue(r1["ran"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(r0["added"] + r1["added"], 1)  # 同一件事只記一次

        # 沒有每日次數上限：聊了一整天，後面說的也整理
        with self.db:
            self.db.executemany("INSERT INTO xl_mind_runs (owner, day, at, outcome) VALUES (?, '2026-12-09', ?, 'ok')",
                                [(OWNER, NOW)] * 60)
        late = asyncio.run(xl_mind.extract_after_turn(
            self.db, None, OWNER, "好想學喔", "我之後也想學 Rust", now=NOW, ask_fn=fake_ask,
        ))
        self.assertTrue(late["ran"])
        self.assertEqual(len(calls), 3)
        self.assertNotIn("mind_daily_cap", xl_mind.SETTINGS)

    def test_selfmem_and_memory_tools_regex(self):
        self.assertTrue(xl_work.MEMORY_TOOLS.search("mcp__mylog__mind_note"))
        self.assertTrue(xl_work.MEMORY_TOOLS.search("mcp__mylog__read_later"))
        self.assertTrue(xl_work.MEMORY_TOOLS.search("mcp__mylog__my_log"))
        self.assertEqual(xl_work.work_tools({"tools_called": ["mcp__mylog__mind_note", "mcp__mylog__read_later"]}), [])

        mid = xl_mind.add(self.db, OWNER, "want", "life", "研究 Rust Async", why="想懂 async runtime", now=NOW)
        facts = [f for f in line_selfmem.facts(self.db, OWNER, NOW - 10) if f[0].startswith("xl_mind:")]
        self.assertEqual(len(facts), 1)
        self.assertIn("心裡想著", facts[0][2])
        self.assertNotIn("做完了", facts[0][2])

        self.assertIsNotNone(mid)


class HostAndReachIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "line.sqlite3"
        self.arch_path = Path(self.tmp.name) / "line_archive.sqlite3"
        self.db = xl_sqlite.connect(str(self.db_path))
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        xl_life.set_option(self.db, OWNER, "life_on", "off")
        arch = sqlite3.connect(str(self.arch_path))
        try:
            arch.executescript(line_facts.SCHEMA)
            with arch:
                arch.execute(
                    "INSERT INTO errors_log (ts, kind, wrong, right, evidence, msg_id, said_at) VALUES (?, 'fact', ?, ?, ?, 'm', ?)",
                    (NOW, "記錯他在書店上班", "他在花店上班", "我其實在花店上班", NOW),
                )
        finally:
            arch.close()
        self.standby = mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False)
        self.standby.start()
        self.addCleanup(self.standby.stop)
        self.addCleanup(self.db.close)

    def test_host_injects_mind_and_recent_errors_strips_later_and_completes_work(self):
        xl_mind.add(self.db, OWNER, "promise", "work", "幫他整理桌面報表", why="他昨天提的", now=NOW)
        seen = []
        brain = xl_host.EchoBrain(fn=lambda turn: seen.append(turn["prompt"]) or "好的我等一下弄 [LATER 15]")
        host = xl_host.Host(brain, db=self.db, owner_ids=[OWNER], clock=Clock(NOW + 10))
        host.life_owner = OWNER
        host.archive = self.arch_path
        host.busy_delay = 0.01
        try:
            host.receive({"channel": "discord", "chat": "r1", "sender": OWNER, "message_id": "m1", "text": "開始囉"})
            self.assertTrue(host.process_one())
            bubbles = host.take("discord")
            sent = "".join(b["text"] for b in bubbles)
            self.assertEqual(sent, "好的我等一下弄")  # [LATER 15] 已剝離
        finally:
            host.stop()
        self.assertEqual(seen[0].count("[答應過・想做] 幫他整理桌面報表"), 1)  # 核心層講過了，同一件不再列一次
        self.assertIn("我心裡還掛著的事：", seen[0])
        self.assertIn("他在花店上班", seen[0])  # recent_errors 已帶入
        later_rows = [r for r in xl_mind.active(self.db, OWNER, now=NOW + 20) if r["state"] == "later"]
        self.assertFalse(later_rows)


if __name__ == "__main__":
    unittest.main()

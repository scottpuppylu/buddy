"""
暫存 DB＋固定時鐘，不碰線上資料。
"""
import datetime
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import line_inner
import xl_bond
import xl_handoff
import xl_life
import xl_links
import xl_mind
import xl_persona
import xl_selfchange as SC
import xl_selfreport
import xl_selfrestore

SENDER = "U_test"
STANDBY_ON_FOR = "U_standby_on"
BASE = datetime.datetime(2026, 12, 14, 0, 0).timestamp()  # 週一 00:00
DAY = 86400.0
PERSONA = "## 一\n一的內容\n## 二\n二的內容\n"
NEW_SYSTEMS = ("us", "him", "links", "handoff")


def day(n, hour=12):
    return BASE + n * DAY + hour * 3600


class Clock:
    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t

    def __getattr__(self, name):
        import time as _time
        return getattr(_time, name)


class NewSystemsWeek(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xl_sc55_"))
        self.db = sqlite3.connect(self.tmp / "line.sqlite3")
        self.clock = Clock(BASE - 3 * DAY)
        for p in (mock.patch.object(SC, "time", self.clock),
                  mock.patch.object(xl_mind, "_is_standby", lambda owner: owner == STANDBY_ON_FOR)):
            p.start()
            self.addCleanup(p.stop)
        (self.tmp / "persona.md").write_text(PERSONA, encoding="utf-8")
        xl_life.init(self.db)
        xl_persona.seed(self.db, self.tmp / "persona.md", now=self.clock.t)
        with self.db:  # 開放她自己改人設前要先有鎖定的「演化前」
            xl_persona._snapshot(self.db, "preevo", "him", "演化前", self.clock.t, locked=1)  # noqa: SLF001
        xl_persona.set_option(self.db, SENDER, "persona_self_write", "on")
        xl_bond.init(self.db)
        xl_links.init(self.db)
        xl_handoff.init(self.db)
        line_inner.set_setting(self.db, SENDER, "reach_quiet", "on")
        self.item1 = xl_mind.add(self.db, SENDER, "want", "life", "想去看海", now=self.clock.t)
        # 週一前就有的：一筆他區、一張便條（退回後要留著）
        self.old_him = xl_bond.add(self.db, SENDER, "him", "他在台北上班", now=self.clock.t)
        xl_handoff.add(self.db, "U_test-chat", "chat", 1, "上一代的我寫的便條", ["req:old"], now=self.clock.t)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def week(self):
        self.clock.t = BASE
        self.mon = SC.snapshot(self.db, "daily", now=BASE, out_dir=self.tmp / "snaps")
        self.clock.t = day(1)
        ok, msg = xl_persona.write_section(self.db, SENDER, "s1", "## 一\n我想更直接一點\n", author="buddy",
                                           reason="最近覺得自己講話太繞", now=day(1))
        self.assertTrue(ok, msg)
        self.clock.t = day(2)
        self.us = xl_bond.add(self.db, SENDER, "us", "週末一起去看海", mutual=True, now=day(2))
        self.him = xl_bond.fix(self.db, SENDER, self.old_him, "他在嘉義上班", now=day(2))  # 他改口
        self.clock.t = day(3)
        xl_mind.transition(self.db, SENDER, self.item1, "doing", now=day(3))
        xl_links.save(self.db, SENDER, [("mind:1", "bond:1", "看海和他說想放空是同一件事")], now=day(3))
        xl_handoff.add(self.db, "U_test-chat", "chat", 2, "他改口說在嘉義上班；週末說好看海", ["req:r3"], now=day(3))
        self.clock.t = day(4)
        xl_bond.add(self.db, STANDBY_ON_FOR, "him", "不該記的事", now=day(4))  # 不進表也不進帳

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM self_change_log").fetchone()[0]

    def test_every_new_system_write_is_one_ledger_row(self):
        self.week()
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)
        systems = [r[0] for r in self.db.execute("SELECT system FROM self_change_log WHERE at>=?", (BASE,))]
        for name in NEW_SYSTEMS + ("persona",):
            self.assertIn(name, systems)

    def test_report_rows_equal_ledger_rows(self):
        self.week()
        report = xl_selfreport.build(self.db, 0)
        self.assertEqual(len(report["changes"]), self.count())
        self.assertTrue(xl_selfreport.check_refs(xl_selfreport.render_md(report)))

    def test_nothing_is_kept_while_standby(self):
        self.week()
        rows = self.db.execute("SELECT COUNT(*) FROM xl_bond WHERE text LIKE '%不該記的%'").fetchone()[0]
        self.assertEqual(rows, 0)
        dump = json.dumps(self.db.execute("SELECT * FROM self_change_log").fetchall(), ensure_ascii=False)
        self.assertNotIn("不該記的事", dump)
        self.assertNotIn(STANDBY_ON_FOR, dump)

    def test_restore_to_monday_all_systems_match_and_both_sessions_rotate(self):
        self.week()
        before = self.count()
        mon_shas = json.loads(self.db.execute("SELECT shas FROM self_change_snapshots WHERE id=?",
                                              (self.mon,)).fetchone()[0])
        self.clock.t = day(6)
        result = xl_selfrestore.apply(self.db, xl_selfrestore.SYSTEMS_RESTORABLE, BASE + 1, actor="him",
                                      reason="你要退回", now=day(6))
        for name in xl_selfrestore.SYSTEMS_RESTORABLE:
            self.assertEqual(result["after_shas"][name], mon_shas[name], name)
        self.assertGreater(self.count(), before)  # 帳只增不減
        flag = json.loads(SC.flag(self.db, "force_rotate"))
        self.assertEqual(set(flag["sessions"]), {"chat", "idle"})
        # 退回後：週一前的他區、便條還在；週間的都失效
        him_now = [r["text"] for r in xl_bond.rows(self.db, SENDER, "him")]
        self.assertEqual(him_now, ["他在台北上班"])
        self.assertEqual(xl_bond.rows(self.db, SENDER, "us"), [])
        self.assertIn("上一代的我寫的便條", json.dumps(xl_handoff.state(self.db), ensure_ascii=False))
        self.assertNotIn("週末說好看海", json.dumps(xl_handoff.state(self.db), ensure_ascii=False))
        fact = self.db.execute("SELECT what FROM life_log WHERE source='selfchange'").fetchone()[0]
        self.assertIn("退回", fact)
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)

    def test_change_after_restore_visible(self):
        self.week()
        self.clock.t = day(6)
        xl_selfrestore.apply(self.db, xl_selfrestore.SYSTEMS_RESTORABLE, BASE + 1, actor="him", reason="退",
                             now=day(6))
        self.clock.t = day(6, 18)
        xl_bond.add(self.db, SENDER, "him", "他說下週要出差", now=day(6, 18))
        report = xl_selfreport.render_md(xl_selfreport.build(self.db, 0))
        self.assertIn("退回", report)
        self.assertIn("他說下週要出差", report)


if __name__ == "__main__":
    unittest.main()

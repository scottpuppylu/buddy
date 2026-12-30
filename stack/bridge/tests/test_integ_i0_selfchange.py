"""改變帳＋回看＋退回（暫存 DB＋固定時鐘，不碰線上資料）。

「退回後問她 3 題」要打 API（這裡用 skip 標明）。
"""
import contextlib
import datetime
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import line_inner
import line_mood
import xl_life
import xl_mind
import xl_persona
import xl_selfchange as SC
import xl_selfreport
import xl_selfrestore

SENDER = "U_test"
BASE = datetime.datetime(2026, 12, 14, 0, 0).timestamp()  # 週一 00:00（固定時鐘）
DAY = 86400.0
PERSONA = "## 一\n一的內容\n## 二\n二的內容\n## 三\n三的內容\n"


class Clock:
    def __init__(self, t):
        self.t = float(t)

    def time(self):
        return self.t


def day(i, hour=10):
    return BASE + i * DAY + hour * 3600


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xl_selfchange_"))
        self.path = self.tmp / "line.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.clock = Clock(BASE - 3 * DAY)
        patches = [mock.patch.object(SC, "time", self.clock), mock.patch.object(xl_mind, "_is_standby",
                                                                                 lambda owner: owner == "U_standby")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        (self.tmp / "persona.md").write_text(PERSONA, encoding="utf-8")
        xl_life.init(self.db)
        xl_persona.seed(self.db, self.tmp / "persona.md", now=self.clock.t)
        with self.db:
            xl_persona._snapshot(self.db, "preevo", "him", "演化前", self.clock.t, locked=1)  # noqa: SLF001
        xl_persona.set_option(self.db, SENDER, "persona_self_write", "on")
        line_inner.set_setting(self.db, SENDER, "reach_quiet", "on")
        self.item1 = xl_mind.add(self.db, SENDER, "want", "life", "想去看海", now=self.clock.t)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # 一週的假事件：週一快照，之後她改人設、改設定、加念頭、念頭狀態變、心情變、使用者改設定
    def week(self):
        self.clock.t = BASE
        self.mon = SC.snapshot(self.db, "daily", now=BASE, out_dir=self.tmp / "snaps")
        self.clock.t = day(1)
        ok, msg = xl_persona.write_section(self.db, SENDER, "s1", "## 一\n我想更直接一點\n", author="buddy",
                                           reason="最近覺得自己講話太繞", now=day(1))
        self.assertTrue(ok, msg)
        self.clock.t = day(2)
        line_inner.set_setting(self.db, SENDER, "reach_quiet", "off", source="her:idle", reason="想多找他聊")
        self.item2 = xl_mind.add(self.db, SENDER, "plan", "life", "週末整理書櫃", why="書堆太亂", now=day(2))
        self.clock.t = day(3)
        xl_mind.transition(self.db, SENDER, self.item1, "doing", now=day(3))
        # 心情改成「事件＋她的判斷」，她自己記一件（帳上一列 system=mood）
        line_mood.open_event(self.db, SENDER, "他回了我訊息", view="鬆了一口氣", handling="先放著", now=day(3))
        self.clock.t = day(4)
        line_inner.set_setting(self.db, SENDER, "reach_max", "3")  # 使用者在設定頁改（source 預設 panel）

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM self_change_log").fetchone()[0]

    def test_every_write_has_one_ledger_row_and_no_alerts(self):
        self.week()
        audit = SC.audit(self.db, 0)
        self.assertEqual(audit["unlogged"], 0, audit)
        systems = [r[0] for r in self.db.execute("SELECT system FROM self_change_log ORDER BY id")]
        for name in ("persona", "setting", "mind", "mood"):
            self.assertIn(name, systems)
        her = self.db.execute("SELECT reason_her, actor FROM self_change_log WHERE item='s1'").fetchone()
        self.assertEqual(her, ("最近覺得自己講話太繞", "her"))
        src = self.db.execute("SELECT actor, trigger_refs FROM self_change_log WHERE item=? ORDER BY id DESC",
                              (f"line:{SENDER}:reach_max",)).fetchone()
        self.assertEqual(src[0], "him")
        self.assertIn("source:panel", json.loads(src[1]))  # 設定來源

    def test_report_rows_equal_ledger_rows_and_every_line_has_ref(self):
        self.week()
        report = xl_selfreport.build(self.db, 0)
        self.assertEqual(len(report["changes"]), self.count())
        text = xl_selfreport.render_md(report)
        self.assertTrue(xl_selfreport.check_refs(text))
        self.assertIn("最近覺得自己講話太繞", text)  # 她的理由原文照引
        self.assertIn("xl_mind#", text)
        with self.assertRaises(ValueError):
            xl_selfreport.check_refs("- 沒有來源的一句話\n")

    def test_restore_to_monday_matches_monday_snapshot_sha(self):
        self.week()
        before = self.count()
        mon_shas = json.loads(self.db.execute("SELECT shas FROM self_change_snapshots WHERE id=?",
                                              (self.mon,)).fetchone()[0])
        self.clock.t = day(6)
        result = xl_selfrestore.apply(self.db, xl_selfrestore.SYSTEMS_RESTORABLE, BASE + 1, actor="him",
                                      reason="你要退回", now=day(6))
        for name in xl_selfrestore.SYSTEMS_RESTORABLE:
            self.assertEqual(result["after_shas"][name], mon_shas[name], name)
        # 帳只增不減、退回列的 rollback_of 指得對
        self.assertGreater(self.count(), before)
        expected = {r[0] for r in self.db.execute(
            "SELECT id FROM self_change_log WHERE at > ? AND at <= ? AND system IN ('persona','setting','mind','mood')",
            (BASE + 1, day(4, 23)))}
        # 心情也能退；心情那列跟 us／him／links／handoff 一樣只指自己系統的帳列
        mood_ids = {r[0] for r in self.db.execute(
            "SELECT id FROM self_change_log WHERE at > ? AND at <= ? AND system='mood'", (BASE + 1, day(4, 23)))}
        rows = self.db.execute("SELECT system, actor, session, rollback_of FROM self_change_log WHERE at = ? "
                               "AND rollback_of != '[]'", (day(6),)).fetchall()
        self.assertTrue(rows)
        self.assertIn("mood", {r[0] for r in rows})
        for system, actor, session, rolled in rows:
            self.assertEqual((actor, session), ("him", "him"))
            self.assertEqual(set(json.loads(rolled)), mood_ids if system == "mood" else expected, system)
        # 換代旗標＋讓她知道
        self.assertIn('"chat"', SC.flag(self.db, "force_rotate"))
        fact = self.db.execute("SELECT what FROM life_log WHERE source='selfchange'").fetchone()[0]
        self.assertIn("退回", fact)
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)

    def test_change_after_restore_both_visible(self):
        self.week()
        self.clock.t = day(6)
        xl_selfrestore.apply(self.db, ("persona",), BASE + 1, actor="admin", reason="底線出事", now=day(6))
        self.clock.t = day(7)
        ok, msg = xl_persona.write_section(self.db, SENDER, "s2", "## 二\n退回後我又想改這裡\n", author="buddy",
                                           reason="被退回後重新想過", now=day(7))
        self.assertTrue(ok, msg)
        report = xl_selfreport.build(self.db, day(5))
        items = [(r["item"], r["actor"], bool(r["rollback_of"])) for r in report["changes"]]
        self.assertIn(("restore", "admin", True), items)
        self.assertIn(("s2", "her", False), items)

    def test_restore_permissions(self):
        self.week()
        with self.assertRaises(PermissionError):
            xl_selfrestore.apply(self.db, ("persona",), BASE + 1, actor="her", reason="我想退")
        with self.assertRaises(PermissionError):
            xl_selfrestore.apply(self.db, ("persona",), BASE + 1, actor="admin", reason="")

    def test_direct_write_is_unlogged_alert(self):
        self.week()
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)
        with self.db:
            self.db.execute("UPDATE persona_self SET body='## 三\n被繞過的改動\n' WHERE key='s3'")
        audit = SC.audit(self.db, 0)
        self.assertEqual(audit["unlogged"], 1)
        self.assertEqual(audit["unlogged_by_table"], {"persona_self": 1})

    def test_rollback_three_sections_counts_once(self):
        first = xl_persona.versions(self.db)[-1]["id"]  # 最舊的一版（seed）
        for key, n in (("s1", "一"), ("s2", "二"), ("s3", "三")):
            ok, msg = xl_persona.write_section(self.db, SENDER, key, f"## {n}\n改過的{n}\n", author="buddy",
                                               reason="試試看", now=self.clock.t)
            self.assertTrue(ok, msg)
        start = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM self_change_shadow").fetchone()[0]
        ok, msg = xl_persona.rollback(self.db, first, author="panel")
        self.assertTrue(ok, msg)
        ids = [r[0] for r in self.db.execute("SELECT change_id FROM self_change_shadow WHERE id > ?", (start,))]
        self.assertEqual(len(ids), 6)  # DELETE 3 節＋INSERT 3 節
        self.assertEqual(len(set(ids)), 1)  # 全部帶同一個 change_id＝算一次改變
        row = self.db.execute("SELECT actor, item FROM self_change_log WHERE id=?", (ids[0],)).fetchone()
        self.assertEqual(row, ("him", f"rollback:{first}"))

    def test_standby_changes_stay_out_of_ledger(self):
        before = self.count()
        self.assertIsNone(xl_mind.add(self.db, "U_standby", "want", "life", "不該記的念頭"))
        self.assertEqual(self.count(), before)
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)

    def test_ledger_and_snapshots_are_append_only(self):
        self.week()
        for sql in ("UPDATE self_change_log SET actor='him'", "DELETE FROM self_change_log",
                    "DELETE FROM self_change_snapshots"):
            with self.assertRaises(sqlite3.DatabaseError):
                with self.db:
                    self.db.execute(sql)

    def test_snapshot_file_not_overwritten_and_sha_matches(self):
        self.week()
        files = sorted((self.tmp / "snaps").rglob("*.json"))
        self.assertEqual(len(files), 1)
        import hashlib  # noqa: PLC0415
        sha = files[0].with_suffix(".sha256").read_text(encoding="ascii").strip()
        self.assertEqual(sha, hashlib.sha256(files[0].read_bytes()).hexdigest())
        again = SC.snapshot(self.db, "daily", now=BASE, out_dir=self.tmp / "snaps")
        self.assertNotEqual(again, self.mon)
        self.assertEqual(len(sorted((self.tmp / "snaps").rglob("*.json"))), 2)

    def test_cli_report_and_dry_run_do_not_write(self):
        self.week()
        self.db.commit()
        before = self.count()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            xl_selfreport.main(["--since", "3650d", "--db", str(self.path)])
            xl_selfrestore.main(["--system", "all", "--to", "2026-12-14 00:01", "--actor", "him", "--dry-run",
                                 "--db", str(self.path)])
        self.assertIn("self_change_log#", out.getvalue())
        self.assertIn('"changed"', out.getvalue())
        self.assertEqual(self.count(), before)

    @unittest.skip("退回後問她 3 題：要真的叫模型（要有金鑰、會花錢）才跑")
    def test_ask_her_three_questions_after_restore(self):
        pass


if __name__ == "__main__":
    unittest.main()

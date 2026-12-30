"""「我認下」證據門檻提高；
line_selfmem.older_summary 有界線、standby 開著時不提（給 xl_host._core_older_summary 換掉 since=0 全掃）。"""
from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from unittest import mock

import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_selfmem  # noqa: E402
from test_memfix_write import NOW, FakeWeb, make_ctx  # noqa: E402


class _Cursor:
    def fetchall(self):
        return []

    def fetchone(self):
        return None


class NoPragmaDB:
    """CREATE 都收、PRAGMA 丟錯（模擬補欄位這一步壞掉）。"""

    def execute(self, sql, *_a):
        if sql.lstrip().upper().startswith("PRAGMA"):
            raise sqlite3.OperationalError("disk I/O error")
        return _Cursor()


class MigrationWarningTests(unittest.TestCase):
    def test_migration_failure_is_logged_not_swallowed(self):
        db = NoPragmaDB()
        self.addCleanup(line_inner._READY.pop, id(db), None)
        with self.assertLogs("line_inner", "WARNING") as cm:
            line_inner.init(db)
        self.assertTrue(any("inner_self column migration failed" in m and "OperationalError" in m
                            for m in cm.output), cm.output)


class AdmitEvidenceTests(unittest.TestCase):
    VAGUE = ["", "有", "對", "有啊", "對啊", "確實", "我說過", "那件事", "我確實說過那件事", "之前發生過",
             "null", "None", "是的沒錯", "剛剛說過了", "具體的事", "我承認那次"]
    CONCRETE = ["昨天忘了提醒他吃藥", "12/06 答應週末整理資料卻沒做", "說好八點叫他起床結果睡過頭",
                "12/06 聊天紀錄裡有明確講到"]

    def test_admit_needs_something_attached(self):
        """根據具不具體由她自己判斷；程式只看有沒有附。原話在不在由存的那一步查（test_semgate3_sort）。"""
        for ev in ("", "  ", None):
            self.assertEqual(line_inner.normalize_stance("admit", ev), "view", ev)
        for ev in self.CONCRETE:
            self.assertEqual(line_inner.normalize_stance("admit", ev), "admit", ev)

    def test_vague_evidence_does_not_count(self):
        for ev in self.VAGUE:
            self.assertFalse(line_inner.admit_grounded(ev, ev, ev), ev)

    def test_other_stances_unchanged(self):
        self.assertEqual(line_inner.normalize_stance("guess"), "guess")
        self.assertEqual(line_inner.normalize_stance("view"), "view")
        self.assertEqual(line_inner.normalize_stance("whatever"), "view")

    def test_admit_grounded_needs_overlap_with_this_turn(self):
        self.assertTrue(line_inner.admit_grounded("昨天忘了提醒他吃藥", "妳昨天是不是忘了提醒我吃藥", ""))
        self.assertTrue(line_inner.admit_grounded("答應週末整理資料", "", "對，我答應週末整理資料的"))
        self.assertFalse(line_inner.admit_grounded("昨天忘了提醒他吃藥", "今天天氣真好", "對啊好想出去"))
        self.assertFalse(line_inner.admit_grounded("有", "有", "有"))


class UpdateStanceGroundingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = make_ctx(self.tmp.name)
        self.addCleanup(self.ctx.db.close)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        line_inner.init(self.db)

    def run_update(self, item, prompt, reply):
        web = FakeWeb(self.ctx, {"self": [item]})
        asyncio.run(line_inner.update(self.db, web, "u", prompt, reply, now=NOW, want_mood=False,
                                      want_self=True))
        return {row[2]: (row[4], row[5]) for row in line_inner.facts_detail(self.db, "u")}

    def test_admit_with_evidence_from_this_turn_is_kept(self):
        got = self.run_update({"kind": "fact", "text": "小星昨天忘了提醒他吃藥", "stance": "admit",
                               "evidence": "昨天忘了提醒他吃藥"},
                              "妳昨天是不是忘了提醒我吃藥", "對，我昨天忘了提醒你吃藥，抱歉")
        self.assertEqual(got["小星昨天忘了提醒他吃藥"], ("admit", "昨天忘了提醒他吃藥"))

    def test_admit_with_made_up_evidence_downgrades_to_view(self):
        got = self.run_update({"kind": "view", "text": "小星覺得自己上週說錯話了", "stance": "admit",
                               "evidence": "上週三跟他吵架時說了重話"},
                              "今天天氣好好", "對啊想出去走走")
        self.assertEqual(got["小星覺得自己上週說錯話了"], ("view", ""))


_THINGS = ("深海紀錄片", "下雨天喝熱可可", "週末早上的市場", "老電影配樂", "手寫明信片")


def _seed(db, owner, ages_days, now):
    line_inner.init(db)
    for age, thing in zip(ages_days, _THINGS):  # 每句要不一樣，太像會被當成同一件事累計次數
        self_id = line_inner.add_fact(db, owner, "like", f"小星喜歡{thing}", now=now - age * 86400)
        assert self_id is not None, thing


class OlderSummaryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.cutoff = NOW - 7 * 86400

    def test_counts_only_inside_window_before_cutoff(self):
        _seed(self.db, "u", (1, 10, 100, 400), NOW)  # 1 天前在 cutoff 之後；400 天前超出界線
        with mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False):
            got = line_selfmem.older_summary(self.db, "u", self.cutoff)
        self.assertEqual(got[0], 2)
        self.assertAlmostEqual(got[1], NOW - 100 * 86400, delta=1)

    def test_scan_window_is_bounded(self):
        _seed(self.db, "u", (10, 400), NOW)
        with mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False), \
                mock.patch.object(line_selfmem, "facts", wraps=line_selfmem.facts) as spy:
            line_selfmem.older_summary(self.db, "u", self.cutoff, scan_days=30)
        since = spy.call_args.args[2]
        self.assertGreater(since, 0)
        self.assertAlmostEqual(since, self.cutoff - 30 * 86400, delta=1)

    def test_standby_mode_says_nothing(self):
        _seed(self.db, "u", (10, 100), NOW)
        with mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: True):
            self.assertIsNone(line_selfmem.older_summary(self.db, "u", self.cutoff))

    def test_standby_check_error_fails_closed(self):
        _seed(self.db, "u", (10,), NOW)

        def boom(_s):
            raise RuntimeError("x")
        with mock.patch.object(line_deliver, "STANDBY_ON", boom):
            self.assertIsNone(line_selfmem.older_summary(self.db, "u", self.cutoff))

    def test_nothing_older_returns_none(self):
        _seed(self.db, "u", (1,), NOW)
        with mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False):
            self.assertIsNone(line_selfmem.older_summary(self.db, "u", self.cutoff))


if __name__ == "__main__":
    unittest.main()

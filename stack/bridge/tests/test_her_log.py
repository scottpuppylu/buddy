"""她的帳（her_log）和舊資料補進帳（her_log_old）。不叫模型、不碰正式庫。"""
import asyncio
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))

import her_log  # noqa: E402
import her_log_old  # noqa: E402
import line_inner  # noqa: E402
import line_memory  # noqa: E402
import line_mood  # noqa: E402
import line_ownlife  # noqa: E402
import line_selfmem  # noqa: E402
import line_sqlite  # noqa: E402
import social_look  # noqa: E402
import xl_cabinet  # noqa: E402
import xl_diary  # noqa: E402
import xl_idle  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_reach  # noqa: E402
import xl_selfchange  # noqa: E402
import xl_shared  # noqa: E402
import xl_sqlite  # noqa: E402
import xl_work  # noqa: E402

OWNER = "U-owner"
NOW = datetime.datetime(2026, 12, 22, 15, 30).timestamp()
DAY = 86400.0
NEW = ("her_log_standby", "her_log", "her_log_shown", "mirror_log", "her_log_checks", "her_log_void", "sqlite_sequence")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "phone"
        self.dir.mkdir()
        self.audit = Path(tmp.name) / "audit"
        self.audit.mkdir()
        self.path, self.arch = self.dir / "line.sqlite3", self.dir / "line_archive.sqlite3"
        for patch in (mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": str(self.dir / "guard.jsonl"), "LINE_ARCHIVE": "",
                                                   "LINE_SELFMEM_AUDIT_DIR": str(self.audit)}),
                      mock.patch.object(her_log, "SWITCH", lambda _owner: False),
                      mock.patch.object(her_log, "_MEMORY_ERRORS", [])):
            patch.start()
            self.addCleanup(patch.stop)
        self.db = xl_sqlite.connect(str(self.path))
        self.addCleanup(self.db.close)
        her_log_old.init(self.db)

    def write(self, kind="thought", text="想看海", **kw):
        kw = {"side": "wake", "actor": "her", "at": NOW, "now": NOW, **kw}
        return her_log.write(self.db, OWNER, kind, text, **kw)

    def count(self, where="1=1", args=()):
        return self.db.execute(f"SELECT COUNT(*) FROM her_log WHERE {where}", args).fetchone()[0]

    def errors(self):
        return [r["error"] for r in her_log.errors(self.db, 0)]


class Ledger(Base):
    def test_rows_cannot_be_changed_or_deleted(self):
        n = self.write()
        for sql in ("UPDATE her_log SET text='改掉' WHERE id=?", "DELETE FROM her_log WHERE id=?"):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"), self.db:
                self.db.execute(sql, (n,))
        self.assertEqual(her_log.search(self.db, OWNER)[0]["text"], "想看海")

    def test_same_source_once(self):
        first = self.write(src_table="xl_mind", src_id=7)
        self.assertTrue(first)
        self.assertEqual(self.write(src_table="xl_mind", src_id=7), 0)
        self.assertTrue(self.write("did", src_table="xl_mind", src_id=7))  # 同一列的另一種（開始、做完）要放行
        self.assertTrue(self.write())  # 沒有來源的照樣可以一直加
        self.assertTrue(self.write())
        self.assertEqual((self.count(), self.errors()), (4, []))

    def test_bad_row_is_reported_not_swallowed(self):
        self.assertIsNone(self.write("gossip", src_table="xl_mind", src_id=9))  # 沒有這種 kind
        self.assertIsNone(self.write(text=""))  # 沒字也沒來源
        self.assertEqual((self.count(), self.errors()), (0, ["IntegrityError", "IntegrityError"]))
        log = (self.dir / her_log.ERRORS_NAME).read_text(encoding="utf-8")
        self.assertIn("xl_mind:9", log)

    def test_write_failure_shows_in_health_without_text(self):
        self.db.execute("DROP TABLE her_log")
        self.assertIsNone(self.write(text="不能外流的內容", src_table="xl_mind", src_id=3))
        got = her_log.health(self.db, NOW + 60)
        self.assertEqual((got["errors_24h"], got["last_error"]), (1, "OperationalError"))
        self.assertNotIn("不能外流", (self.dir / her_log.ERRORS_NAME).read_text(encoding="utf-8"))
        self.assertIsNone(her_log.health(self.db, NOW + 2 * DAY))  # 過一天就不再報

    def test_locked_database_is_reported(self):
        busy = xl_sqlite.connect(str(self.path), timeout=0)
        self.addCleanup(busy.close)
        with self.db:
            self.db.execute("INSERT INTO mirror_log (at, type, src_table, src_id) VALUES (1, 't', 'a', '1')")
            self.assertIsNone(her_log.write(busy, OWNER, "said", "嗨", side="chat", actor="her"))
        self.assertEqual(self.errors(), ["OperationalError"])

    def test_health_is_quiet_before_the_ledger_exists(self):
        empty = xl_sqlite.connect(":memory:")
        self.addCleanup(empty.close)
        self.assertIsNone(her_log.health(empty))

    def test_recent_new_things_only_and_says_how_many_left(self):
        self.write(text="四天前的事", at=NOW - 4 * DAY)
        self.write("want", "程式搬來的", actor="program", at=NOW - 60)
        old = self.write("want", "想吃麵", at=NOW - 50)
        self.write("changed", "改吃飯", at=NOW - 40, matter=old, supersedes=old)
        seen = self.write("said", "講過的", at=NOW - 30)
        self.write("heard", "晚點回家", side="chat", actor="him", at=NOW - 20)
        self.db.execute("INSERT INTO her_log_shown VALUES ('wake', ?, ?, 'w1')", (seen, NOW))
        rows, left = her_log.recent(self.db, OWNER, "wake", 1000, now=NOW)
        self.assertEqual(([r["text"] for r in rows], left), (["改吃飯", "晚點回家"], 0))
        rows, left = her_log.recent(self.db, OWNER, "wake", 5, now=NOW)  # 放不下就留最新的
        self.assertEqual(([r["text"] for r in rows], left), (["晚點回家"], 1))
        self.assertEqual(len(her_log.recent(self.db, OWNER, "chat", 1000, now=NOW)[0]), 3)  # 另一邊沒看過那句

    def test_search_is_by_likeness_not_age_and_tells_there_is_an_older_version(self):
        first = self.write("view", "我覺得黑咖啡太苦了", at=NOW - 300 * DAY)
        self.write("view", "黑咖啡加冰就好喝", at=NOW - DAY, matter=first, supersedes=first)
        exact = self.write("saw", "手沖黑咖啡濾杯的比較", at=NOW - 200 * DAY)
        self.write("saw", "咖啡店門口的貓", at=NOW)
        hits = her_log.search(self.db, OWNER, "手沖黑咖啡濾杯")
        self.assertEqual(hits[0]["id"], exact)  # 舊的但最像，排最前
        view = next(r for r in hits if r["matter"] == first)
        self.assertEqual((view["text"], view["earlier"]), ("黑咖啡加冰就好喝", 1))
        self.assertEqual([r["id"] for r in hits].count(view["id"]), 1)
        whole = her_log.search(self.db, OWNER, matter=first)
        self.assertEqual([r["current"] for r in whole], [False, True])
        self.assertEqual(her_log.search(self.db, OWNER, "手沖", start=NOW - DAY), [])

    def test_search_keeps_the_matching_row_and_points_to_what_happened_next(self):
        a = self.write("want", "想學吉他", at=NOW - 9)
        self.write("did", "練完第一課和弦", at=NOW - 5, matter=a)
        hit = her_log.search(self.db, OWNER, "吉他")[0]
        self.assertEqual((hit["text"], hit["latest"]["kind"]), ("想學吉他", "did"))

    def test_open_matters(self):
        mine = self.write("want", "想畫貓", at=NOW - 9)
        self.write("paused", "先放著", at=NOW - 8, matter=mine)
        done = self.write("want", "寫完日記", at=NOW - 7)
        self.write("did", "寫完了", at=NOW - 6, matter=done)
        self.write("promise", "幫他查車票", at=NOW - 5, to_him=True)
        self.write("want", "程式搬來的", actor="program", at=NOW - 4)
        self.write("felt", "開心", at=NOW - 3)
        got = her_log.open_matters(self.db, OWNER)
        self.assertEqual([(r["text"], r["to_him"]) for r in got], [("幫他查車票", True), ("先放著", False)])
        self.assertEqual(len(her_log.open_matters(self.db, OWNER, program=True)), 3)


class Standby(Base):
    def _half_written(self):
        """同一條連線上，別人寫了一半還沒提交；回一個「別的連線看不看得到那一半」的函式。"""
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS half (n)")
        self.db.execute("INSERT INTO half VALUES (1)")
        self.assertTrue(self.db.in_transaction)
        other = sqlite3.connect(str(self.path))
        self.addCleanup(other.close)
        return lambda: other.execute("SELECT COUNT(*) FROM half").fetchone()[0]

    def test_other_quick_writers_leave_it_alone_too(self):
        row = self.write()
        seen = self._half_written()
        with self.assertRaises(sqlite3.OperationalError) as got, her_log.quick(self.db):
            self.fail("別人寫到一半，不該進來")
        self.assertTrue(her_log.busy(got.exception))  # follow 認得這種，會改交給背景寫
        her_log.mark_shown(self.db, "chat", [row])  # 下次再帶一次就好
        self.assertEqual((seen(), self.db.in_transaction), (0, True))

    def test_held_for_too_long_is_reported(self):
        """一直有人寫到一半不提交：不提交他的，但要看得到。"""
        clock = [NOW]

        async def nap(seconds):
            clock[0] += seconds
            if clock[0] > NOW + 3 * her_log.STALE:
                raise asyncio.CancelledError
        self._half_written()
        with mock.patch.object(her_log.asyncio, "sleep", nap), mock.patch.object(her_log.time, "time", lambda: clock[0]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(her_log.publish_loop(self.db, lambda: OWNER))
        self.assertIn(self.errors(), (["held_too_long"], ["held_too_long"] * 2))


class OldTables(Base):
    def setUp(self):
        super().setUp()
        for module in (xl_mind, xl_diary, xl_life, xl_reach, xl_idle, xl_work, line_inner, line_mood, line_ownlife):
            module.init(self.db)
        ex = self.db.execute
        ex("CREATE TABLE IF NOT EXISTS mood_log (id INTEGER PRIMARY KEY, channel TEXT, sender TEXT, ts REAL, label TEXT, cause TEXT, source TEXT)")
        ex("CREATE TABLE xl_old_marks (id INTEGER PRIMARY KEY, tbl TEXT, row_id INTEGER, undone_at REAL)")
        mind = ("INSERT INTO xl_mind (id, owner, at, kind, domain, what, state, supersedes, src, refs) "
                "VALUES (?, ?, ?, ?, 'chat', ?, ?, ?, ?, ?)")
        for row in ((1, "want", "搬來的待辦", "want", None, "lifeself_carry", "[]"),
                    (2, "want", "想畫貓", "want", None, "mind_note", '["https://example.com/a"]'),
                    (3, "want", "想畫貓", "doing", 2, "mind_note", "[]"),
                    (4, "want", "想畫貓", "done", 3, "mind_note", "[]"),
                    (5, "promise", "幫他查車票", "want", None, "mind_note", "[]"),
                    (6, "want", "測試用", "dropped", None, "admin_test", "[]"),
                    (7, "want", "她記的但被標成舊資料", "want", None, "mind_note", "[]")):
            ex(mind, (row[0], OWNER, NOW - 50 + row[0], *row[1:]))
        ex(mind, (8, "U-other", NOW, "want", "別人的", "want", None, "mind_note", "[]"))
        for lid, kind, source in ((1, "done", "skeleton"), (2, "plan", "skeleton"), (3, "said", "chat")):
            ex("INSERT INTO life_log (id, day, at, kind, what, source, created_at) VALUES (?, '2026-12-01', ?, ?, '去市場', ?, 1)",
               (lid, NOW, kind, source))
        self.db.executemany("INSERT INTO xl_old_marks (tbl, row_id, undone_at) VALUES (?, ?, ?)",
                            [("xl_mind", 1, None), ("xl_mind", 7, None), ("xl_mind", 5, 9.0), ("life_log", 1, None)])
        ex("INSERT INTO inner_self (id, channel, sender, kind, text, at, status) VALUES (1, 'line', ?, 'like', '喜歡雨聲', ?, 'active')", (OWNER, NOW))
        ex("INSERT INTO inner_self (id, channel, sender, kind, text, at, status) VALUES (2, 'line', ?, 'promise', '每天早睡', ?, 'superseded')", (OWNER, NOW))
        ex("INSERT INTO life_sched (id, sender, kind, due, text, status, source, created_at, done_at) VALUES (1, ?, 'promise', ?, '查車票', 'done', 'xl_mind:5', ?, ?)",
           (OWNER, NOW + 9, NOW, NOW + 10))
        ex("INSERT INTO life_sched (id, sender, kind, due, text, created_at) VALUES (2, ?, 'wake', ?, '起床', ?)", (OWNER, NOW, NOW))
        for wid, outcome, note in (("w1", "did", "看了一篇"), ("w2", "nothing", ""), ("w3", "error", "壞了")):
            ex("INSERT INTO xl_wake_runs (wake_id, at, finished, outcome, note) VALUES (?, ?, 1, ?, ?)", (wid, NOW, outcome, note))
        for text in ("第一版日記", "第二版日記"):
            ex("INSERT INTO xl_diary (day, at, text) VALUES ('2026-12-21', ?, ?)", (NOW, text))
        ex("INSERT INTO ownlife_notes (day, url, title, note, at) VALUES ('2026-12-21', 'u', '海邊', '風很大', ?)", (NOW,))
        for source in ("turn", "cap"):
            ex("INSERT INTO mood_log (sender, ts, label, cause, source) VALUES (?, ?, '開心', '他回來了', ?)", (OWNER, NOW, source))
        self.db.commit()

    def rows(self, table):
        return self.db.execute("SELECT src_id, kind, actor, side FROM her_log WHERE src_table=? ORDER BY id", (table,)).fetchall()

    def old_tables(self):
        names = [r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1") if r[0] not in NEW]
        return {n: self.db.execute(f'SELECT * FROM "{n}"').fetchall() for n in names}


class OldData(OldTables):
    def test_twice_adds_nothing_and_leaves_old_tables_alone(self):
        before = self.old_tables()
        first = her_log_old.run(self.db, OWNER, now=NOW)
        again = her_log_old.run(self.db, OWNER, now=NOW)
        self.assertTrue(first["ok"] and again["ok"])
        self.assertEqual((first["added"], again["added"]), (first["expected"], 0))
        self.assertEqual(self.count(), first["expected"])
        self.assertEqual(self.count("src_table='' OR src_id=''"), 0)
        self.assertEqual(self.old_tables(), before)

    def test_who_wrote_it(self):
        her_log_old.run(self.db, OWNER, now=NOW)
        self.assertEqual(self.rows("xl_mind"), [
            ("1", "want", "program", "chat"), ("2", "want", "her", "chat"), ("3", "changed", "her", "chat"),
            ("4", "did", "her", "chat"), ("5", "promise", "her", "chat"),  # 5 的標記收回過，照算她的
            ("6", "want", "program", "chat"), ("6", "dropped", "program", "chat"), ("7", "want", "program", "chat")])
        # 標過的假行程不能變成「做過」；還沒做的不進帳
        self.assertEqual(self.rows("life_log"), [("1", "want", "program", "wake"), ("3", "said", "program", "chat")])
        self.assertEqual({r[2] for r in self.rows("inner_self")}, {"program"})
        self.assertEqual(self.rows("life_sched"), [("2", "did", "her", "wake"),  # 她自己定的下次醒來
                                                   ("1", "promise", "program", "chat"), ("1", "did", "program", "chat")])
        self.assertEqual(self.rows("xl_wake_runs"), [("w1", "thought", "her", "wake"), ("w3", "paused", "program", "wake")])
        self.assertEqual([r[2] for r in self.rows("mood_log")], ["her", "program"])

    def test_one_matter_keeps_its_history_and_sources(self):
        her_log_old.run(self.db, OWNER, now=NOW)
        hit = her_log.search(self.db, OWNER, "畫貓")[0]
        chain = her_log.search(self.db, OWNER, matter=hit["matter"])
        self.assertEqual([r["kind"] for r in chain], ["want", "changed", "did"])
        self.assertEqual(chain[0]["evidence"], [("ref", "https://example.com/a")])
        self.assertEqual([r["text"] for r in her_log.open_matters(self.db, OWNER)], ["幫他查車票"])
        diary = her_log.search(self.db, OWNER, "日記")[0]
        self.assertEqual((diary["text"], diary["earlier"]), ("第二版日記", 1))

    def test_index_rows_keep_no_copy(self):
        """他在設定頁刪掉一條「她的喜好」，帳上那列也讀不到；對帳不算錯。"""
        her_log_old.run(self.db, OWNER, now=NOW)
        self.assertEqual(self.count("text<>'' AND src_table NOT IN ('xl_mind', 'selfwork_log')"), 0)
        self.assertTrue(her_log.search(self.db, OWNER, "喜歡雨聲"))
        with self.db:
            self.db.execute("DELETE FROM inner_self WHERE id=1")
        self.assertEqual(her_log.search(self.db, OWNER, "喜歡雨聲"), [])
        got = her_log_old.run(self.db, OWNER, now=NOW)
        self.assertEqual((got["ok"], got["gone"]), (True, 1))

    def test_check_sees_missing_extra_and_changed(self):
        her_log_old.run(self.db, OWNER, now=NOW)
        with self.db:
            self.db.execute("DROP TRIGGER her_log_no_delete")
            self.db.execute("DROP TRIGGER her_log_no_update")
            self.db.execute("DELETE FROM her_log WHERE src_table='ownlife_notes'")
            self.db.execute("UPDATE her_log SET text='被改過' WHERE src_table='xl_mind' AND src_id='2'")
        self.write("did", src_table="xl_wake_runs", src_id="w1", text="")  # 不該有的一列
        got = her_log_old.compare(self.db, list(her_log_old.items(self.db, OWNER)))
        self.assertEqual({k: [i[:2] for i in v] for k, v in got.items()},
                         {"missing": [("ownlife_notes", "1")], "extra": [("xl_wake_runs", "w1")], "gone": [],
                          "changed": [("xl_mind", "2")]})
        got = her_log_old.run(self.db, OWNER, now=NOW)
        self.assertEqual((got["ok"], got["added"], got["missing"]), (False, 1, 0))
        self.assertEqual(her_log.health(self.db, NOW)["same"], False)

    def test_days_in_a_row(self):
        run = lambda day: her_log_old.run(self.db, OWNER, now=NOW + day * DAY)  # noqa: E731
        same = lambda day: her_log_old.status(self.db, NOW + day * DAY)["days_same"]  # noqa: E731
        run(0), run(1), run(2)
        self.assertEqual((same(2), same(3), same(4)), (3, 3, 0))  # 今天還沒對照昨天算；漏一天就斷
        with mock.patch.object(her_log_old, "compare", return_value={"missing": [("a", "1", "did")], "extra": [], "gone": [], "changed": []}), \
                mock.patch.object(her_log_old, "backfill", return_value=0):
            self.assertFalse(run(3)["ok"])
        self.assertTrue(run(3)["ok"])
        self.assertEqual(same(3), 0)  # 同一天有一次不一致，那天就不算
        run(4)
        self.assertEqual(her_log.health(self.db, NOW + 4 * DAY)["days_same"], 1)


class Moved(OldTables):
    """舊資料都搬好了。"""
    def setUp(self):
        super().setUp()
        for patch in (mock.patch("schedule_host.owner", return_value=OWNER),
                      mock.patch.object(xl_mind, "_is_standby", lambda _o: False)):
            patch.start()
            self.addCleanup(patch.stop)
        her_log_old.run(self.db, OWNER, now=NOW)


class Follow(Moved):
    """新的事寫完舊表就接著進帳：每一個寫舊表的地方都要，三邊同一個入口。"""
    def new(self, act):
        """做一件事，回帳上多出來的 [(kind, side, actor, 原文, 是不是接在舊的後面)]。"""
        top = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM her_log").fetchone()[0]
        got = act()
        with mock.patch.object(her_log, "taken_back", return_value=set()):  # 收回的也要看得到寫了什麼
            rows = her_log._bodies(self.db, OWNER, her_log._rows(self.db, "h.id>?", (top,)), None)
        self.assertEqual(self.errors(), [])
        self.assertEqual(her_log_old.compare(self.db, list(her_log_old.items(self.db, OWNER)))["missing"], [])
        return got, [(r["kind"], r["side"], r["actor"], r["text"], r["matter"] != r["id"]) for r in rows]

    def test_mind_and_its_schedule(self):
        mid, rows = self.new(lambda: xl_mind.add(self.db, OWNER, "want", "chat", "想學煮湯", src="mind_note", session="idle"))
        self.assertEqual(rows, [("want", "wake", "her", "想學煮湯", False)])
        _, rows = self.new(lambda: xl_mind.transition(self.db, OWNER, mid, "later", due_at=time.time() + 9000, src="mind_note"))
        self.assertEqual([r[0] for r in rows], ["paused", "promise"])
        _, rows = self.new(lambda: xl_mind.transition(self.db, OWNER, mid, "done", src="mind_note"))
        self.assertEqual([(r[0], r[4]) for r in rows], [("did", True), ("did", True)])

    def test_views_and_moods(self):
        vid, rows = self.new(lambda: xl_cabinet.think(self.db, OWNER, "雨天很好", topic="天氣", session="idle"))
        self.assertEqual([r[:3] for r in rows], [("thought", "wake", "her")])
        kid, rows = self.new(lambda: xl_cabinet.keep(self.db, OWNER, vid, because="聲音好聽"))
        self.assertEqual(rows, [("view", "chat", "her", "天氣\n雨天很好（因為聲音好聽）", True)])
        again, rows = self.new(lambda: xl_cabinet.think(self.db, OWNER, "雨天普通", item_id=kid))
        self.assertTrue(rows[0][4])  # 重新想同一件，還是同一件事
        _, rows = self.new(lambda: xl_cabinet.keep(self.db, OWNER, again))
        self.assertEqual([r["text"] for r in her_log.search(self.db, OWNER, "雨天", kinds=("view",))], ["天氣\n雨天普通"])
        _, rows = self.new(lambda: xl_cabinet.drop(self.db, OWNER, self.db.execute("SELECT MAX(id) FROM xl_cabinet").fetchone()[0]))
        self.assertEqual(rows[0][0], "dropped")
        eid, rows = self.new(lambda: line_mood.open_event(self.db, OWNER, "他忘了約好的事", view="有點失落", session="idle"))
        self.assertEqual(rows, [("felt", "wake", "her", "他忘了約好的事\n有點失落", False)])
        _, rows = self.new(lambda: line_mood.add_after(self.db, OWNER, eid, "他道歉了", session="chat"))
        self.assertEqual(rows, [("changed", "chat", "her", "他忘了約好的事\n他道歉了", True)])
        _, rows = self.new(lambda: line_mood.judge(self.db, OWNER, eid, view="沒那麼介意了"))
        self.assertEqual(rows[0][3], "他忘了約好的事\n沒那麼介意了")
        _, rows = self.new(lambda: line_mood.set_closure(self.db, OWNER, eid, "講開了", reason="聊過了"))
        self.assertEqual(rows[0][3], "他忘了約好的事\n講開了 聊過了")
        _, rows = self.new(lambda: line_mood.drop_redone(self.db, eid))
        self.assertEqual(rows[0][0], "dropped")

    def test_diary_wakes_work_schedule_and_old_facts(self):
        _, rows = self.new(lambda: xl_diary.write(self.db, "2026-12-30", "今天很安靜", session="chat", actor="her"))
        self.assertEqual(rows, [("thought", "chat", "her", "今天很安靜", False)])
        _, rows = self.new(lambda: xl_diary.write(self.db, "2026-12-30", "後來下雨", mode="append", session="idle", actor="her"))
        self.assertEqual((rows[0][1], rows[0][4]), ("wake", True))
        self.db.execute("INSERT INTO xl_wake_runs (wake_id, at) VALUES ('wk', ?)", (NOW,))
        self.db.commit()
        _, rows = self.new(lambda: xl_idle.finish_wake(self.db, "wk", outcome="did", note="看了海"))
        self.assertEqual(rows, [("thought", "wake", "her", "看了海", False)])
        _, rows = self.new(lambda: line_selfmem.record_work(self.db, OWNER, "r9", "done", ["pc_file"], "幫我找檔案", "找到了"))
        self.assertEqual([r[:3] for r in rows], [("did", "work", "her")])
        _, rows = self.new(lambda: xl_reach.add_sched(self.db, OWNER, NOW, "明天跟你說", source="chat"))
        self.assertEqual(rows[0][:3], ("promise", "chat", "program"))
        _, rows = self.new(lambda: line_inner.add_fact(self.db, OWNER, "like", "我喜歡下雨的聲音"))
        self.assertEqual(rows[0][:4], ("view", "chat", "program", "我喜歡下雨的聲音"))

    def test_a_post_she_saw_is_marked_as_someone_elses(self):
        look = lambda **kw: social_look.save_note(self.db, OWNER, "在講三十歲轉行，我覺得很勇敢",  # noqa: E731
                                                  datetime.datetime.fromtimestamp(NOW), title="Threads 動態", **kw)
        _, rows = self.new(lambda: look(url="https://threads.example/1", source="threads_login", session="idle"))
        kind, side, actor, text, _ = rows[0]
        self.assertEqual((kind, side, actor), ("saw", "wake", "her"))
        for part in ("滑到別人發的貼文", "三十歲轉行", "https://threads.example/1"):
            self.assertIn(part, text)
        said = [c for _s, _a, c, _src in line_selfmem._notes(self.db, NOW - 1)][-1]
        for part in ("別人發的貼文", "三十歲轉行", "https://threads.example/1"):
            self.assertIn(part, said)
        _, rows = self.new(lambda: look(url="https://a.example/2", source="owner_shared"))
        self.assertIn("他傳給我看的", rows[0][3])

    def test_which_turn_it_came_from_is_filled_in(self):
        self.db.execute("CREATE TABLE xl_inbox (request_id TEXT PRIMARY KEY, sender TEXT, at REAL)")
        self.db.execute("INSERT INTO xl_inbox VALUES ('req-1', ?, 1)", (OWNER,))
        self.db.execute("INSERT INTO xl_wake_runs (wake_id, at) VALUES ('wake-1', ?)", (NOW + 9,))
        self.db.commit()
        proof = lambda: json.loads(self.db.execute("SELECT evidence FROM her_log ORDER BY id DESC").fetchone()[0])  # noqa: E731
        xl_mind.add(self.db, OWNER, "want", "chat", "想學煮湯", src="mind_note", session="chat")
        self.assertEqual(proof(), [["req", "req-1"]])
        xl_mind.add(self.db, OWNER, "want", "chat", "去看夜景", src="mind_note", session="idle")
        self.assertEqual(proof(), [["wake", "wake-1"]])
        xl_mind.add(self.db, OWNER, "want", "chat", "整理照片資料夾", src="mind_note", refs=["https://a.example"], session="idle")
        self.assertEqual(proof(), [["ref", "https://a.example"]])


class Read(Moved):
    """她在哪裡看自己的事，都照同一本帳；他刪掉或撤回的哪裡都看不到，其他的照樣在。"""
    def setUp(self):
        super().setUp()
        xl_selfchange.init(self.db)
        line_selfmem.init(self.db)
        self.now = time.time()

    def seen(self, words):
        """她每一種讀法裡有沒有這幾個字：[最近, 搜尋, 還沒完的, 她的帳（my_log、每輪、醒來）]。"""
        facts = line_selfmem.facts(self.db, OWNER, 0)
        return [any(words in r["text"] for r in rows) for rows in (
            her_log.recent(self.db, OWNER, "wake", 9999)[0], her_log.search(self.db, OWNER, words),
            her_log.open_matters(self.db, OWNER))] + [any(words in f[2] for f in facts)]

    def test_changed_things_say_the_new_and_tell_the_old(self):
        mid = xl_mind.add(self.db, OWNER, "want", "chat", "想學煮湯", src="mind_note", session="idle")
        self.assertEqual(self.seen("想學煮湯"), [True] * 4)
        last = xl_mind.transition(self.db, OWNER, mid, "doing", src="mind_note")
        line = next(f[2] for f in line_selfmem.facts(self.db, OWNER, 0) if f[0] == f"xl_mind:{last}")
        self.assertRegex(line, "（以前：[0-9]{2}/[0-9]{2} 想[^「]*）$")  # 同一句只寫那時的狀態
        self.assertEqual([r["id"] for r in xl_mind._latest_rows(self.db, OWNER) if r["what"] == "想學煮湯"], [last])
        vid = xl_cabinet.keep(self.db, OWNER, xl_cabinet.think(self.db, OWNER, "雨天很吵", topic="天氣"))
        xl_cabinet.keep(self.db, OWNER, xl_cabinet.think(self.db, OWNER, "雨天很好睡", item_id=vid))
        views = [f[2] for f in line_selfmem.facts(self.db, OWNER, 0) if f[0].startswith("view:")]
        self.assertTrue(any("雨天很好睡" in v and "以前：" in v and "雨天很吵" in v for v in views), views)
        self.assertEqual(sum("雨天很好睡" in v for v in views), 1)

    def test_what_he_deleted_is_gone_everywhere_and_the_rest_stays(self):
        gone = xl_mind.add(self.db, OWNER, "want", "chat", "想買紅色雨傘", src="mind_note")
        gone = xl_mind.transition(self.db, OWNER, gone, "doing", src="mind_note")
        her_own = xl_mind.add(self.db, OWNER, "want", "chat", "想背一首詩", src="mind_note")
        xl_mind.transition(self.db, OWNER, her_own, "dropped", src="mind_note")
        xl_mind.add(self.db, OWNER, "want", "chat", "想種薄荷", src="mind_note")
        self.assertEqual(self.seen("想買紅色雨傘"), [True] * 4)
        xl_mind.transition(self.db, OWNER, gone, "dropped", src="restore")  # 他按了退回
        self.assertEqual(self.seen("想買紅色雨傘"), [False] * 4)
        self.assertEqual(self.seen("想種薄荷"), [True] * 4)
        self.assertTrue(her_log.search(self.db, OWNER, "想背一首詩"))  # 她自己放下的，查得到
        self.assertEqual(self.count("text='想買紅色雨傘'"), 3)  # 底層沒有動，讀不到而已

    def test_deleted_source_row_hides_earlier_versions_too(self):
        first = xl_mind.add(self.db, OWNER, "want", "chat", "想去看燈會", src="mind_note")
        xl_mind.transition(self.db, OWNER, first, "doing", src="mind_note")
        with self.db:
            self.db.execute("DELETE FROM xl_mind WHERE what='想去看燈會'")
            self.db.execute("DELETE FROM inner_self WHERE id=1")
        self.assertEqual(self.seen("想去看燈會"), [False] * 4)
        self.assertEqual(self.seen("喜歡雨聲"), [False] * 4)
        self.assertTrue(self.seen("每天早睡")[3])  # 她改口了、沒有新說法接手的：說得出以前
        self.assertTrue(her_log.search(self.db, OWNER, "每天早睡"))  # 只是她後來改口的，不受影響

    def test_memory_page_delete_restore_and_invalidate(self):
        ids = {"m1": self.db.execute("SELECT MIN(id) FROM ownlife_notes").fetchone()[0]}
        with self.db:
            self.db.execute("INSERT INTO ownlife_notes (day, url, title, note, at) VALUES ('2026-12-21', 'v', '山上', '霧很濃', ?)", (NOW,))
        ids["m2"] = self.db.execute("SELECT MAX(id) FROM ownlife_notes").fetchone()[0]
        her_log_old.run(self.db, OWNER, now=NOW)
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(selfmem_sync)")]
        with self.db:
            for mid, nid in ids.items():
                row = {"src": f"note:{nid}", "memory_id": mid}
                need = [c for c in cols if c in row or c in ("at", "synced_at")]
                self.db.execute(f"INSERT INTO selfmem_sync ({', '.join(need)}) VALUES ({', '.join('?' * len(need))})",
                                [row.get(c, NOW) for c in need])
        def change(mid, op):
            with mock.patch.object(line_memory, "SELF_LEDGER", self.db):
                line_memory._ledger_self(op, mid, "line/self", "x", None, "panel", None)
        pool = [{"id": "m1", "path": "line/self", "content": "海邊 風很大"}, {"id": "m2", "path": "line/self", "content": "山上 霧很濃"},
                {"id": "h1", "path": "line/profile", "content": "他住台北"}]
        view = lambda: [m["id"] for m in line_selfmem.recall_view(self.db, OWNER, pool)]  # noqa: E731
        change("m2", "invalidate")  # 標失效不是刪
        self.assertEqual(view(), ["m1", "m2", "h1"])
        change("m1", "delete")
        self.assertEqual(view(), ["m2", "h1"])
        self.assertFalse(her_log.search(self.db, OWNER, "風很大"))
        self.assertNotIn("風很大", "".join(e["note"] for e in line_ownlife._entries(self.db, None)))
        self.assertTrue(her_log.search(self.db, OWNER, "霧很濃"))
        with mock.patch.object(line_memory, "SELF_LEDGER", self.db):
            line_memory.self_restored("m1", "m9")  # 他還原了
        self.assertTrue(her_log.search(self.db, OWNER, "風很大"))
        pool[0]["id"] = "m9"
        self.assertEqual(view(), ["m9", "m2", "h1"])

    def test_recall_says_it_changed(self):
        with self.db:
            self.db.execute("INSERT INTO inner_self (id, channel, sender, kind, text, at, status) VALUES (9, 'line', ?, 'like', '後來愛聽雷聲', ?, 'active')", (OWNER, NOW))
        first = self.db.execute("SELECT id FROM her_log WHERE src_table='inner_self' AND src_id='1'").fetchone()[0]
        her_log.write(self.db, OWNER, "view", "", side="chat", actor="her", at=NOW, src_table="inner_self", src_id=9,
                      matter=first, supersedes=first)
        with self.db:
            self.db.execute("INSERT INTO selfmem_sync (src, memory_id, at) VALUES ('inner:1', 'a', 1)")
        got = line_selfmem.recall_view(self.db, OWNER, [{"id": "a", "path": "line/self", "content": "我喜歡雨聲"}])
        self.assertIn("後來變成：後來愛聽雷聲", got[0]["content"])
        self.assertEqual([r[0] for r in line_inner.facts(self.db, OWNER)], [9])  # 舊的那列還寫著 active，照帳看已經改口

    def test_switch_back_to_the_old_tables(self):
        gone = xl_mind.add(self.db, OWNER, "want", "chat", "想養一隻龜", src="mind_note")
        rows = [(gone, "想養一隻龜")]
        with self.db:
            self.db.execute("DELETE FROM xl_mind WHERE id=?", (gone,))
        self.assertEqual(her_log.standing(self.db, OWNER, "xl_mind", rows), [])
        with mock.patch("xl_shared.option", return_value="off"):
            self.assertEqual(her_log.standing(self.db, OWNER, "xl_mind", rows), rows)
            self.assertFalse(any(f[0].startswith("view:") or "以前：" in f[2] for f in line_selfmem.facts(self.db, OWNER, 0)))
        with mock.patch("xl_shared.option", side_effect=sqlite3.OperationalError("x")):  # 設定讀不到：照舊表，留一筆
            self.assertEqual(her_log.standing(self.db, OWNER, "xl_mind", rows), rows)
        self.assertEqual(self.errors(), ["OperationalError"])

    def test_wake_thoughts_are_told_once_and_only_after_the_turn_worked(self):
        with self.db:
            self.db.executemany("INSERT INTO her_log_shown VALUES ('chat', ?, 1, '')",
                                self.db.execute("SELECT id FROM her_log").fetchall())
        her_log.write(self.db, OWNER, "thought", "我在看那本小說", side="wake", actor="her", at=self.now - 60)
        her_log.write(self.db, OWNER, "want", "想把結局看完", side="wake", actor="her", at=self.now - 50)
        her_log.write(self.db, OWNER, "saw", "別人的貼文", side="wake", actor="her", at=self.now - 40)
        used = []
        got = xl_shared.wake_lines(self.db, OWNER, self.now, 1500, used=used)
        self.assertEqual((len(got), len(used)), (2, 2))
        self.assertIn("想做：想把結局看完", got[0])
        self.assertEqual(len(xl_shared.wake_lines(self.db, OWNER, self.now, 1500)), 2)  # 那一輪沒成功：再帶
        her_log.mark_shown(self.db, "chat", used, wake_id="r1")
        self.assertEqual(xl_shared.wake_lines(self.db, OWNER, self.now, 1500), [])
        self.assertEqual(len(her_log.recent(self.db, OWNER, "wake", 9999)[0]) > 0, True)  # 醒來那邊各記各的
        self.assertEqual(xl_shared.wake_lines(self.db, OWNER, self.now, 0), [])

    def test_a_fresh_conversation_gets_the_same_wake_thoughts_either_way(self):
        import xl_after  # noqa: PLC0415
        xl_after.init(self.db)
        for at, note in ((self.now - 7200, "聊之前想的"), (self.now - 600, "聊完之後想的")):
            with self.db:
                self.db.execute("INSERT INTO xl_wake_runs (wake_id, at) VALUES (?, ?)", (note, at))
            xl_idle.finish_wake(self.db, note, outcome="view", note=note, now=at)
        with self.db:  # 平常每聊一輪就留一筆；換新對話之後從那時候算起
            self.db.execute("INSERT INTO xl_after (rid, channel, chat, sender, prompt, answer, at) VALUES ('r', 'discord', '', ?, '', '', ?)",
                            (OWNER, self.now - 3600))
        for value in ("on", "off"):
            with mock.patch("xl_shared.option", return_value=value):
                got = xl_shared.wake_lines(self.db, OWNER, self.now, 1500)
            self.assertEqual((value, len(got), got[0][-6:]), (value, 1, "聊完之後想的"))


class NobodyWaits(OldTables):
    """搬舊資料、寫帳都不能讓聊天那條連線等。"""
    def chat(self):
        db = line_sqlite.connect(str(self.path))  # 跟 bridge 一樣的開法
        self.addCleanup(db.close)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def held(self, seconds):
        """別人佔著寫鎖這麼久。"""
        ready = threading.Event()

        def run():
            other = xl_sqlite.connect(str(self.path))
            with other:
                other.execute("INSERT INTO mirror_log (at, type, src_table, src_id) VALUES (1, 't', 'a', '1')")
                ready.set()
                time.sleep(seconds)
            other.close()
        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join)
        ready.wait(5)
        return thread

    def settle(self):
        until = time.monotonic() + 20
        while her_log_old._WORKER[0] is not None and time.monotonic() < until:
            time.sleep(0.02)
        self.assertIsNone(her_log_old._WORKER[0])

    def test_moving_3000_rows_lets_others_write(self):
        chat, done, waits = self.chat(), threading.Event(), []
        with chat:
            chat.executemany("INSERT INTO ownlife_notes (day, at, source, url, title, note) VALUES ('2026-12-01', ?, 'web', '', '標題', ?)",
                             [(NOW - 9e5 + n, "x" * 200) for n in range(3000)])

        def move():
            db = her_log_old._own(str(self.path))
            try:
                her_log_old.run(db, OWNER, now=NOW)
            finally:
                db.close()
                done.set()
        thread = threading.Thread(target=move)
        with mock.patch.object(her_log_old, "HOLD", 0.02):  # 分成很多批，每一批之間都要輪得到別人
            thread.start()
            while not done.is_set():
                start = time.perf_counter()
                with chat:
                    chat.execute("INSERT INTO mirror_log (at, type, src_table, src_id) VALUES (1, 't', 'a', '1')")
                waits.append(time.perf_counter() - start)
                time.sleep(0.01)
            thread.join()
        self.assertGreater(self.count("src_table='ownlife_notes'"), 3000 - 1)
        self.assertLess(max(waits), 0.5)
        self.assertEqual(self.errors(), [])

    def test_a_turn_does_not_wait_and_nothing_is_lost(self):
        her_log_old.run(self.db, OWNER, now=NOW)
        with self.db:
            self.db.execute("INSERT INTO xl_mind (at, owner, kind, domain, what, state, src) "
                            "VALUES (?, ?, 'want', 'chat', '想學溜冰', 'want', 'mind_note')", (NOW, OWNER))
        before, chat = self.count(), self.chat()
        holder = self.held(1.0)
        start = time.perf_counter()
        self.assertEqual(her_log_old.follow(chat, "xl_mind", owner=OWNER, session="chat"), 0)
        self.assertLess(time.perf_counter() - start, 0.5)
        holder.join()
        self.settle()
        self.assertEqual((self.count(), self.errors()), (before + 1, []))
        self.assertEqual(her_log_old.compare(self.db, list(her_log_old.items(self.db, OWNER)))["missing"], [])
        self.assertEqual([chat.execute(f"PRAGMA {p}").fetchone()[0] for p in ("busy_timeout", "synchronous")], [5000, 2])

    def test_a_big_backlog_goes_to_the_background(self):
        with self.db:
            self.db.executemany("INSERT INTO ownlife_notes (day, at, source, url, title, note) VALUES ('2026-12-01', ?, 'web', '', '標題', 'x')",
                                [(NOW - n,) for n in range(100)])
        self.assertEqual(her_log_old.follow(self.db, "ownlife_notes", owner=OWNER), her_log_old.FEW)
        self.settle()
        self.assertGreaterEqual(self.count("src_table='ownlife_notes'"), 100)

    def test_giving_up_is_reported(self):
        with self.db:
            self.db.execute("INSERT INTO ownlife_notes (day, at, source, url, title, note) VALUES ('2026-12-01', ?, 'web', '', '標題', 'x')", (NOW,))
        chat = self.chat()
        self.held(1.0)
        with mock.patch.object(her_log_old, "GIVE_UP", 0), mock.patch.object(
                her_log_old, "_own", lambda path: xl_sqlite.connect(path, timeout=0)):
            her_log_old.follow(chat, "ownlife_notes", owner=OWNER)
            self.settle()
        self.assertEqual(self.errors(), ["OperationalError"])


class OldJobs(Base):
    """重新配對，配不到留空、不硬配；一句只配一件。"""
    def setUp(self):
        super().setUp()
        ex = self.db.execute
        ex("CREATE TABLE selfwork_log (request_id TEXT PRIMARY KEY, sender TEXT, at REAL, outcome TEXT, tools TEXT, ask TEXT, reply TEXT)")
        ex("CREATE TABLE dsh_sessions (channel TEXT, sender TEXT, session_id TEXT)")
        ex("INSERT INTO dsh_sessions VALUES ('line', ?, 's1')", (OWNER,))
        ex("CREATE TABLE chats (channel TEXT, sender TEXT, chat_id TEXT)")
        ex("INSERT INTO chats VALUES ('line', ?, 'c1')", (OWNER,))
        start = datetime.datetime(2026, 11, 25, 12, 0, 0)
        stamps = [(start + datetime.timedelta(minutes=m)).isoformat() for m in (0, 5, 30, 60)]
        lines = [json.dumps({"ts": ts, "gen_ai.conversation.id": "s1", "tools": {"pwsh": 1}, "finish": "completed"}) for ts in stamps]
        (self.audit / "tasks-2026-11-25.jsonl").write_text("\n".join(lines), encoding="utf-8")
        for ts, ask in zip(stamps, ("", "開工前那句", "整理桌面", "很久以後那句")):
            ex("INSERT INTO selfwork_log (request_id, at, sender, ask, outcome, tools, reply) VALUES (?, ?, ?, ?, 'done', 'pwsh×1', '好')",
               (f"old:{ts}", datetime.datetime.fromisoformat(ts).timestamp(), OWNER, ask))
        self.db.commit()
        at = start.timestamp()
        with sqlite3.connect(self.arch) as conn:
            conn.execute("CREATE TABLE archive (msg_id TEXT PRIMARY KEY, chat_id TEXT, role TEXT, content TEXT, ts INTEGER)")
            for name, minute, said in (("m0", -1, "開工前那句"), ("m1", 1, "看一下用量"), ("m2", 6, "幫我關機"),
                                       ("m3", 31, "整理桌面"), ("m4", 90, "很久以後那句")):
                conn.execute("INSERT INTO archive VALUES (?, 'c1', 'user', ?, ?)", (name, said, int(at + minute * 60)))
                conn.execute("INSERT INTO archive VALUES (?, 'c1', 'assistant', '好', ?)", (name + "a", int(at + minute * 60)))
        conn.close()

    def test_pairs(self):
        pairs = her_log_old.old_pairs(self.db, OWNER)
        self.assertEqual([(p["msg"], p["was"]) for p in pairs], [("m1", "empty"), ("m2", "other"), ("m3", "same"), (None, "other")])
        table = her_log_old.pairs_table(pairs)
        for word in ("開工前", "看一下", "關機", "整理桌面", "很久以後"):
            self.assertNotIn(word, table)
        self.assertIn("新配到 1、改配 1、和原本一樣 1、配不到（原本那句不算） 1", table)

    def test_ledger_shows_the_right_words(self):
        before = self.db.execute("SELECT * FROM selfwork_log").fetchall()
        self.assertTrue(her_log_old.run(self.db, OWNER, now=NOW)["ok"])
        self.assertEqual(self.db.execute("SELECT * FROM selfwork_log").fetchall(), before)
        heard = sorted(her_log.search(self.db, OWNER, kinds=("heard",)), key=lambda r: r["at"])
        self.assertEqual([(r["text"], r["actor"]) for r in heard],
                         [("看一下用量", "him"), ("幫我關機", "him"), ("整理桌面", "him"), (her_log_old.NO_WORDS, "program")])
        both = her_log.search(self.db, OWNER, matter=heard[1]["matter"])
        self.assertEqual([r["kind"] for r in both], ["heard", "did"])
        self.assertNotIn("開工前那句", "".join(r["text"] for r in both))

    def test_audit_files_expire_but_the_pairing_stays(self):
        """稽核檔只留 60 天：配過的不重配，對帳照樣一致。"""
        her_log_old.run(self.db, OWNER, now=NOW)
        before = self.db.execute("SELECT * FROM her_log ORDER BY id").fetchall()
        for old in self.audit.iterdir():
            old.unlink()
        got = her_log_old.run(self.db, OWNER, now=NOW)
        self.assertEqual((got["ok"], got["added"]), (True, 0))
        self.assertEqual(self.db.execute("SELECT * FROM her_log ORDER BY id").fetchall(), before)

    def test_missing_audit_folder_stops(self):
        with mock.patch.dict(os.environ, {"LINE_SELFMEM_AUDIT_DIR": str(self.audit / "nope")}), self.assertRaises(OSError):
            her_log_old.run(self.db, OWNER, now=NOW)
        self.assertEqual(self.count(), 0)

    def test_unreadable_archive_is_an_error_not_no_words(self):
        """封存庫打不開時停下來，不能寫成「找不到原話」（帳只加不改，寫錯就留著了）。"""
        self.arch.write_bytes(b"this is not a database" * 200)
        with self.assertRaises(Exception):
            her_log_old.run(self.db, OWNER, now=NOW)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM her_log_checks").fetchone()[0], 0)


class Loop(Base):
    def ran(self, db, owner_of, turns=3):
        """跑幾圈；loop 自己結束就算失敗（/health 會變 503）。"""
        naps = []

        async def nap(seconds):
            naps.append(seconds)
            if len(naps) > turns:
                raise asyncio.CancelledError
        with mock.patch.object(her_log_old.asyncio, "sleep", nap), self.assertRaises(asyncio.CancelledError):
            asyncio.run(her_log_old.loop(db, owner_of))
        self.assertEqual(naps[0], her_log_old.FIRST_WAIT)

    def test_once_a_day(self):
        self.ran(self.db, lambda: OWNER)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM her_log_checks").fetchone()[0], 1)
        self.assertEqual(her_log.health(self.db)["days_same"], 1)

    def test_never_ends_and_says_so_when_broken(self):
        def boom():
            raise ValueError("x")
        self.ran(self.db, boom)
        self.assertEqual(self.errors(), ["ValueError"] * 3)
        self.assertEqual(her_log.health(self.db, time.time())["errors_24h"], 3)
        memory = xl_sqlite.connect(":memory:")
        self.addCleanup(memory.close)
        self.ran(memory, lambda: OWNER)
        self.ran(self.db, lambda: None)


if __name__ == "__main__":
    unittest.main()

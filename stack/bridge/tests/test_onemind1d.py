"""記憶合成一本：還沒完的事都在同一本、他刪掉的真的清掉、照鏡子、她自己整理。"""
import asyncio
import datetime
import json
import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_her_log as base  # noqa: E402
import test_postb3_forget as forget  # noqa: E402

import her_log  # noqa: E402
import her_log_old  # noqa: E402
import line_memcheck  # noqa: E402
import line_consolidate  # noqa: E402
import line_facts  # noqa: E402
import line_idle  # noqa: E402
import line_inner  # noqa: E402
import line_layered  # noqa: E402
import line_memory  # noqa: E402
import line_mood  # noqa: E402
import line_nightly  # noqa: E402
import line_ownlife  # noqa: E402
import line_selfmem  # noqa: E402
import mylog_mcp  # noqa: E402
import social_feed  # noqa: E402
import xl_diary  # noqa: E402
import xl_idle  # noqa: E402
import xl_life  # noqa: E402
import test_wakeself1 as wake  # noqa: E402
import schedule_host  # noqa: E402
import xl_forget  # noqa: E402
import xl_host  # noqa: E402
import xl_mind  # noqa: E402
import xl_mirror  # noqa: E402
import xl_reach  # noqa: E402
import xl_selfchange  # noqa: E402
import xl_tidy  # noqa: E402
import xl_work  # noqa: E402

OWNER = base.OWNER
OWNER_F = forget.OWNER


def xl_mind_state(action):
    return {"drop": "dropped"}.get(action, action)


class World(base.Moved):
    def setUp(self):
        super().setUp()
        xl_selfchange.init(self.db)
        line_selfmem.init(self.db)
        self.t = time.time()

    def inner(self, text, kind="promise", at=None):
        with self.db:
            fid = self.db.execute("INSERT INTO inner_self (channel, sender, kind, text, at, last_at, status) VALUES ('line', ?, ?, ?, ?, ?, 'active')",
                                  (OWNER, kind, text, at or self.t, at or self.t)).lastrowid
        her_log_old.follow(self.db, "inner_self", owner=OWNER, session="chat")
        return fid

    def mind(self, what, kind="want", **kw):
        return xl_mind.add(self.db, OWNER, kind, "chat", what, src="mind_note", session=kw.pop("session", "idle"), **kw)

    def whats(self):
        return [r["what"] for r in xl_mind.active(self.db, OWNER)]

    def item(self, what):
        return next(r for r in xl_mind.active(self.db, OWNER) if r["what"] == what)

    def raw(self, words):
        """帳上每一列（不管看不看得到）有沒有這幾個字。"""
        return self.db.execute("SELECT COUNT(*) FROM her_log WHERE instr(text, ?)", (words,)).fetchone()[0]


class OneList(World):
    """答應他的、想做的、掛在心上的是同一份，三邊讀到的一樣。"""
    def test_three_old_books_are_one_list_without_doubles(self):
        self.mind("幫他找燈泡", "promise")
        self.inner("幫他找燈泡")          # 聊天時程式又抓了一次，整句一樣：同一件
        self.inner("週末一起煮湯")        # 只有「我自己」裡有
        sid = xl_reach.add_sched(self.db, OWNER, self.t + 900, "晚點告訴他結果", kind="promise", now=self.t)
        self.assertTrue(sid)
        got = self.whats()
        for what in ("幫他找燈泡", "週末一起煮湯", "晚點告訴他結果"):
            self.assertEqual(got.count(what), 1, got)
        self.assertGreater(self.item("週末一起煮湯")["id"], xl_mind.LEDGER)
        self.assertLess(self.item("幫他找燈泡")["id"], xl_mind.LEDGER)

    def test_a_schedule_of_a_matter_is_not_a_second_matter(self):
        mid = self.mind("把書看完")
        mid = xl_mind.transition(self.db, OWNER, mid, "later", why="今天太累", due_at=self.t + 600, src="mind_note")
        self.assertEqual(self.whats().count("把書看完"), 1)
        found = her_log.unfinished(self.db, OWNER)
        self.assertEqual([len(i["also"]) for i in found if i["what"] == "把書看完"], [1])
        self.assertEqual([r["id"] for r in xl_mind.active(self.db, OWNER) if r["what"] == "把書看完"], [mid])

    def test_reminders_for_him_stay_reminders(self):
        xl_reach.add_sched(self.db, OWNER, self.t + 900, "叫他吃藥", kind="remind", now=self.t)
        self.assertNotIn("叫他吃藥", self.whats())

    def test_she_closes_moves_and_drops_with_her_own_words(self):
        for state, kind in (("done", "did"), ("dropped", "dropped"), ("later", "paused")):
            what = f"答應的事{state}"
            self.inner(what)
            due = self.t + 86400 if state == "later" else None
            xl_mind.transition(self.db, OWNER, self.item(what)["id"], state, why=f"因為{state}", due_at=due, src="mind_note")
            row = self.db.execute("SELECT kind, actor, src_table FROM her_log WHERE text=?", (f"因為{state}",)).fetchone()
            self.assertEqual(row, (kind, "her", ""))
            self.assertEqual(what in self.whats(), state == "later")
        self.assertEqual(self.item("答應的事later")["due_at"], self.t + 86400)
        # 舊表照舊：這一段不拆
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM inner_self WHERE text LIKE '答應的事%' AND status='active'").fetchone()[0], 3)

    def test_old_reading_is_the_old_table_only(self):
        self.inner("只在帳上的")
        self.mind("心事帳上的")
        with mock.patch.object(her_log, "reading", return_value=False):
            got = self.whats()
        self.assertIn("心事帳上的", got)
        self.assertNotIn("只在帳上的", got)

    def test_standby_mode_shows_no_ledger_items(self):
        self.inner("只在帳上的")
        with mock.patch.object(her_log, "SWITCH", lambda _o: True):
            self.assertNotIn("只在帳上的", self.whats())

    def test_program_does_not_close_what_she_wrote(self):
        mid = self.mind("查車票")
        self.assertIn(mid, [r["id"] for r in xl_mind.active(self.db, OWNER)])


class SayAndSettle(World):
    def due(self, what):
        mid = xl_mind.transition(self.db, OWNER, self.mind(what, "promise"), "later", why="晚點", due_at=self.t + 60, src="mind_note")
        return mid, self.due_now()

    def due_now(self, days=1):
        rows = xl_reach.due_sched(self.db, OWNER, datetime.datetime.fromtimestamp(self.t + days * 86400))
        return [r for r in rows if r[1] != "起床"]

    def test_due_line_names_the_item_and_never_disappears_by_itself(self):
        mid, rows = self.due("回他旅館的事")
        self.assertIn(f"mind_note 用 id={xl_mind.number(self.db, mid)}", line_idle._due_lines(self.db, OWNER, rows)[0])
        rows = self.due_now(5)
        self.assertEqual(len(rows), 1)  # 晚了五天也還在，收不收由她
        self.assertIn("天", line_idle._due_lines(self.db, OWNER, rows)[0])

    def test_closing_needs_a_sentence(self):
        mid = self.mind("整理書桌")
        for action in ("done", "later", "drop"):
            got = mylog_mcp._mind_move(self.db, OWNER, {"item_id": mid}, xl_mind_state(action), "chat")
            self.assertTrue(got["isError"], got)
        self.assertIn("整理書桌", self.whats())
        got = mylog_mcp._mind_move(self.db, OWNER, {"item_id": mid, "why": "都收進抽屜了"}, "done", "chat")
        self.assertFalse(got.get("isError"), got)
        self.assertNotIn("整理書桌", self.whats())

    def test_said_and_delivered_settles_only_what_she_named(self):
        mid, _ = self.due("回他旅館的事")
        other = self.mind("想看海")
        act = {"id": 7, "payload": {"settles": [mid], "settled_why": "跟他說了訂哪間"}}
        line_idle._settle_said(self.db, OWNER, act, datetime.datetime.fromtimestamp(self.t))
        self.assertNotIn("回他旅館的事", self.whats())
        self.assertIn(other, [r["id"] for r in xl_mind.active(self.db, OWNER)])
        last = self.db.execute("SELECT why, refs, state FROM xl_mind ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((last[0], json.loads(last[1]), last[2]), ("跟他說了訂哪間", ["act:7"], "done"))
        self.assertEqual(self.due_now(), [])


class HeDeleted(World):
    """他刪掉的，帳上原文真的清掉；其他一律清不掉。"""
    def remembered(self, what, mid, memory="m1", table="mind"):
        src = next(s for s, t in line_selfmem.SOURCES.items() if t == "xl_mind")
        with self.db:
            self.db.execute("INSERT INTO selfmem_sync (src, memory_id, at) VALUES (?, ?, ?)", (f"{src}:{mid}", memory, self.t))

    def press(self, memory, label="panel", op="delete"):
        with mock.patch.object(line_memory, "SELF_LEDGER", self.db):
            line_memory._ledger_self(op, memory, "line/self", "x", None, label, None)

    def test_his_delete_clears_the_words_and_keeps_number_and_time(self):
        mid = self.mind("想買紅色雨傘", why="下雨了")
        mid = xl_mind.transition(self.db, OWNER, mid, "later", why="紅色雨傘缺貨", due_at=self.t + 60, src="mind_note")
        self.mind("想種薄荷")
        self.remembered("想買紅色雨傘", mid)
        before = self.db.execute("SELECT id, at, matter, src_id FROM her_log ORDER BY id").fetchall()
        self.press("m1")
        self.assertEqual((self.raw("紅色雨傘"), self.raw("下雨了")), (0, 0))
        self.assertEqual(self.db.execute("SELECT id, at, matter, src_id FROM her_log ORDER BY id").fetchall(), before)
        self.assertEqual(her_log.search(self.db, OWNER, "紅色雨傘"), [])
        self.assertNotIn("想買紅色雨傘", self.whats())
        self.assertIn("想種薄荷", self.whats())
        self.assertEqual({r[0] for r in self.db.execute("SELECT DISTINCT by FROM her_log_erased")}, {"him"})
        self.assertEqual([r[1] for r in xl_reach.due_sched(self.db, OWNER, datetime.datetime.fromtimestamp(self.t + 99))], ["起床"])
        got = her_log_old.run(self.db, OWNER)
        self.assertEqual((got["changed"], got["missing"], self.raw("紅色雨傘")), (0, 0, 0))  # 對帳不會補回來

    def test_her_reason_goes_too_and_newer_versions_stay(self):
        fid = self.inner("要陪他看展")
        xl_mind.transition(self.db, OWNER, self.item("要陪他看展")["id"], "later", why="看展延期", due_at=self.t + 60, src="mind_note")
        self.assertEqual(self.raw("看展延期"), 1)
        self.assertIn("刪掉了", line_inner.delete_fact(self.db, OWNER, fid))
        self.assertEqual(self.raw("看展延期"), 0)
        self.assertEqual(her_log.search(self.db, OWNER, "刪掉"), [])  # 留的佔位字也不拿給她看
        self.assertNotIn("要陪他看展", self.whats())

    def test_these_are_never_cleared(self):
        her_own = self.mind("想背一首詩")
        xl_mind.transition(self.db, OWNER, her_own, "dropped", why="背不起來", src="mind_note")  # 她放下
        back = self.mind("想養金魚")
        xl_mind.transition(self.db, OWNER, back, "dropped", src="restore")                       # 他按退回，不是刪除
        moved = self.mind("想學游泳")
        self.remembered("想學游泳", moved, "m2")
        self.press("m2", label="kmerge")                                                       # 程式合併記憶
        old = self.mind("想去山上")
        self.remembered("想去山上", old, "m3")
        self.press("m3", op="invalidate")                                                      # 標失效
        her_log_old.run(self.db, OWNER)
        for words in ("想背一首詩", "背不起來", "想養金魚", "想學游泳", "想去山上"):
            self.assertGreater(self.raw(words), 0, words)

    def test_no_other_code_can_change_the_ledger(self):
        mid = self.mind("想看海")
        row = self.db.execute("SELECT id FROM her_log WHERE src_id=? AND src_table='xl_mind'", (str(mid),)).fetchone()[0]
        for sql in ("UPDATE her_log SET text='' WHERE id=?", "UPDATE her_log SET text='別的' WHERE id=?", "DELETE FROM her_log WHERE id=?"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql, (row,))
        her_log.erase(self.db, OWNER, [("xl_mind", mid)])
        for sql in ("UPDATE her_log SET text='別的' WHERE id=?", "UPDATE her_log SET at=1, text='' WHERE id=?", "DELETE FROM her_log WHERE id=?",
                    "DELETE FROM her_log_erased WHERE log_id=?"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql, (row,))
        callers = {p.name for p in Path(her_log.__file__).parent.glob("*.py") if "her_log.erase(" in p.read_text(encoding="utf-8")}
        self.assertEqual(callers, {"line_inner.py", "line_memory.py"})

    def test_an_older_ledger_gets_the_new_rule(self):
        with self.db:
            self.db.execute("DROP TRIGGER her_log_no_update")
            self.db.execute("CREATE TRIGGER her_log_no_update BEFORE UPDATE ON her_log BEGIN SELECT RAISE(ABORT, 'her_log is append-only'); END")
        mid = self.mind("想看海")
        self.assertGreater(her_log.erase(self.db, OWNER, [("xl_mind", mid)]), 0)
        self.assertEqual(self.raw("想看海"), 0)

    def test_deleted_before_it_was_copied_is_cleared_by_the_daily_check(self):
        with mock.patch.object(her_log_old, "follow", return_value=0):
            mid = self.mind("想買紅色雨傘")
            self.remembered("想買紅色雨傘", mid)
            self.press("m1")
        her_log_old.run(self.db, OWNER)
        self.assertEqual(self.raw("紅色雨傘"), 0)

    def test_restored_can_be_seen_again(self):
        mid = self.mind("想買紅色雨傘")
        self.remembered("想買紅色雨傘", mid)
        self.press("m1")
        with mock.patch.object(line_memory, "SELF_LEDGER", self.db):
            line_memory.self_restored("m1", "m9")
        self.assertTrue(her_log.search(self.db, OWNER, "紅色雨傘"))
        self.assertIn("想買紅色雨傘", self.whats())


class Mirror(World):
    """她自己說的、還沒有下文的才列；下面有 10 個不該列的例子。"""
    DAY = 86400

    def setUp(self):
        base.Base.setUp(self)  # 空的帳：一件一件自己放
        for module in (xl_mind, xl_diary, xl_life, xl_reach, xl_idle, xl_work, line_inner, line_mood, line_ownlife, xl_selfchange,
                       line_selfmem, social_feed):
            module.init(self.db)
        for patch in (mock.patch("schedule_host.owner", return_value=OWNER), mock.patch.object(xl_mind, "_is_standby", lambda _o: False)):
            patch.start()
            self.addCleanup(patch.stop)
        self.t = time.time()
        her_log_old.run(self.db, OWNER)
        self.now = datetime.datetime.combine(datetime.date.today(), datetime.time(14)).timestamp()
        self.visits = ""

    def said(self, what, days, kind="want", **kw):
        return self.mind(what, kind=kind, now=self.now - days * self.DAY, **kw)

    def wake(self, at=None, outcome="nothing", error="", note=""):
        at = self.now if at is None else at
        wid = f"w{at}"
        xl_idle.claim_wake(self.db, wid, at, "wake")
        if outcome == "error":
            xl_idle.fail_wake(self.db, wid, error=error, now=at + 5)
        else:
            xl_idle.finish_wake(self.db, wid, outcome=outcome, note=note, now=at + 30)
        return wid

    def feed(self, state, at=None, notes=0, end=None):
        at = self.now - 3600 if at is None else at
        with self.db:
            return self.db.execute("INSERT INTO social_feed_runs (day, at, state, ig, notes, detail, ended) VALUES (?,?,?,?,?,?,?)",
                                   (datetime.date.fromtimestamp(at).isoformat(), at, state, 5, notes,
                                    json.dumps({"look": {"end": end}} if end else {}), at + 60)).lastrowid

    def pick(self, now=None):
        return xl_mirror.pick(self.db, OWNER, now or self.now, self.visits)

    def show(self, now=None):
        """這次醒來真的看到了。"""
        now = now or self.now
        got = self.pick(now)
        xl_mirror.mark(self.db, got, self.wake(now), now)
        return got

    # ---- 會列的 ----
    def test_her_own_words_and_the_day(self):
        self.said("查租屋補助", 8)
        got = self.pick()
        self.assertEqual(got["type"], "own")
        self.assertIn("說要：「查租屋補助」", got["line"])
        self.assertIn(f"{datetime.date.fromtimestamp(self.now - 8 * self.DAY).month}/", got["line"])
        self.assertIn(got["line"], xl_idle.wake_facts(self.db, OWNER, self.now, mirror=got))

    def test_young_ones_wait_and_the_setting_moves_it(self):
        self.said("查租屋補助", 5)
        self.assertIsNone(self.pick())
        xl_host.set_option(self.db, OWNER, "ob_mirror_days", "3")
        self.assertIsNotNone(self.pick())
        xl_host.set_option(self.db, OWNER, "ob_mirror", "off")
        self.assertIsNone(self.pick())

    def test_promise_first_one_a_wake_once_a_day(self):
        self.said("整理書桌", 20)
        self.said("幫他找耳機", 9, kind="promise")
        self.assertIn("這件是答應他的", self.show()["line"])
        self.assertIn("整理書桌", self.show(self.now + 1800)["line"])
        self.assertIsNone(self.pick(self.now + 3600))
        self.assertIsNone(self.pick(self.now + self.DAY))        # 沒定時間的：一週才再一次
        self.assertIn("幫他找耳機", self.pick(self.now + 7 * self.DAY)["line"])

    def test_her_own_time_passed(self):
        mid = self.said("回他電影哪天看", 2, kind="promise")
        xl_mind.transition(self.db, OWNER, mid, "later", why="等場次", due_at=self.now - 7200, src="mind_note", now=self.now - self.DAY)
        got = self.show()
        self.assertIn("我說改天", got["line"])
        self.assertIsNone(self.pick(self.now + 3600))
        self.assertIsNotNone(self.pick(self.now + self.DAY))     # 定了時間的：隔天再一次

    def test_three_passes_then_the_admin_gets_a_number(self):
        mid = self.said("回他電影哪天看", 3, kind="promise")
        xl_mind.transition(self.db, OWNER, mid, "later", why="等場次", due_at=self.now - 7200, src="mind_note", now=self.now - self.DAY)
        for day in range(3):
            self.assertIsNone(xl_mirror.health(self.db, OWNER, self.now + day * self.DAY))
            self.show(self.now + day * self.DAY)
        self.assertEqual(xl_mirror.health(self.db, OWNER, self.now + 3 * self.DAY), {"promises_waiting": 1})
        self.assertIsNone(self.pick(self.now + 3 * self.DAY))    # 之後改一週一次，不增加次數
        xl_mind.transition(self.db, OWNER, mid, "doing", src="mind_note", now=self.now + 3 * self.DAY)  # 有動靜就重新算
        self.assertIsNone(xl_mirror.health(self.db, OWNER, self.now + 3 * self.DAY + 60))

    def test_a_wake_that_broke_does_not_count_as_shown(self):
        self.said("幫他找耳機", 9, kind="promise")
        got = self.pick()
        xl_mirror.mark(self.db, got, self.wake(outcome="error", error="TimeoutError"), self.now)
        self.assertEqual(xl_mirror._shown(self.db, {"matter": got["matter"], "at": 0}), [])

    def test_read_log_says_only_the_start(self):
        mid = self.said("看那篇租屋補助", 1, refs=["https://a.tw/x?utm=1"])
        xl_mind.transition(self.db, OWNER, mid, "done", why="看完了", src="mind_note", now=self.now - 3600)
        self.visits = self.pages(chars=9000, shown=900)
        got = self.show()
        self.assertEqual(got["type"], "read")
        self.assertIn("全部 9000 字，看到 900 字", got["line"])
        self.assertIsNone(self.pick(self.now + 8 * 3600))         # 說過一次就好

    def test_scrolled_and_not_a_word(self):
        self.feed("ok", self.now - 7200, end="did")
        self.wake(self.now - 7000)
        self.assertEqual(self.pick()["type"], "feed")

    def pages(self, **row):
        path = Path(self.tmp()) / "visits.jsonl"
        path.write_text(json.dumps({"at": self.now - 4000, "url": "https://a.tw/x", "title": "t", "cut": False, **row}), encoding="utf-8")
        return str(path)

    def tmp(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return folder.name

    # ---- 反例表 ----
    def test_01_he_was_gaming(self):
        self.feed("gaming")
        self.feed("busy")
        self.assertIsNone(self.pick())
        self.assertIsNone(xl_mirror.health(self.db, OWNER, self.now))

    def test_02_asleep_or_quiet_wakes_are_rest(self):
        for hour in (1, 3, 5):
            self.wake(self.now - hour * 3600)
        self.assertIsNone(self.pick())
        self.assertIsNone(xl_mirror.health(self.db, OWNER, self.now))

    def test_03_nothing_interesting_is_a_word(self):
        self.feed("ok", self.now - 7200, end="did")
        self.wake(self.now - 7000, note="今天沒什麼好看的")
        self.feed("ok", self.now - 3600, end="chose_not")
        self.wake(self.now - 3400)
        self.assertIsNone(self.pick())

    def test_04_not_doing_it_is_dropped(self):
        mid = self.said("整理書桌", 9)
        xl_mind.transition(self.db, OWNER, mid, "dropped", why="不想做了，太累", src="mind_note", now=self.now - 60)
        self.assertIsNone(self.pick())
        self.assertIn("放下「整理書桌」：不想做了，太累", xl_mirror.weekly(self.db, OWNER, self.now))

    def test_05_program_trouble_is_not_hers(self):
        self.said("整理書桌", 9)
        self.wake(self.now - 9000, outcome="error", error="TimeoutError")
        self.wake(self.now - 8000, outcome="error", error="busy")  # 正在跟他聊，不是壞掉
        for k in range(3):
            self.wake(self.now - 5000 + k * 60)
        self.feed("launch")
        self.feed("blocked")
        got = xl_mirror.health(self.db, OWNER, self.now)["faults"]
        self.assertEqual({k: v["n"] for k, v in got.items()}, {"fault_wake": 1, "fault_again": 2, "fault_scroll": 1, "fault_cut": 1})
        lines = [self.show(self.now + k * 300)["line"] for k in range(4)]
        self.assertTrue(all("是程式的問題" in x for x in lines), lines)
        self.assertEqual(len(set(lines)), 4)                       # 同一個原因一天一次
        self.assertIn("整理書桌", self.show(self.now + 1500)["line"])

    def test_06_what_the_program_moved_in(self):
        for src in ("lifeself_carry", "extract", "mood"):
            xl_mind.add(self.db, OWNER, "want", "life", f"搬來的{src}", src=src, session="idle", now=self.now - 12 * self.DAY)
        xl_mind.transition(self.db, OWNER, self.item("搬來的mood")["id"], "doing", src="mind_note", now=self.now - 10 * self.DAY)
        self.inner("程式代記的答應", at=self.now - 12 * self.DAY)
        self.assertEqual(xl_mirror.waiting(self.db, OWNER, self.now, 7), [])

    def test_07_some_other_day_without_a_day(self):
        mid = self.said("整理書桌", 9)
        with mock.patch.object(mylog_mcp.time, "time", lambda: self.now - 60):
            got = mylog_mcp._mind_move(self.db, OWNER, {"item_id": mid, "why": "改天再說"}, "later", "chat")
        self.assertFalse(got.get("isError"))
        with self.db:
            self.assertIsNone(self.db.execute("SELECT due_at FROM xl_mind ORDER BY id DESC LIMIT 1").fetchone()[0])
        at = self.item("整理書桌")["at"]
        self.assertIsNone(self.pick(at + 6 * self.DAY))
        self.assertIn("改天", self.pick(at + 7 * self.DAY + 60)["line"])

    def test_08_done_while_chatting(self):
        mid = self.said("查租屋補助", 9)
        xl_mind.transition(self.db, OWNER, mid, "done", why="跟他一起查好了", src="mind_note", now=self.now - 60, session="chat")
        self.assertIsNone(self.pick())

    def test_09_he_said_never_mind(self):
        mid = self.said("查租屋補助", 9, kind="promise")
        xl_mind.transition(self.db, OWNER, mid, "dropped", why="他說不用查了", src="mind_note", now=self.now - 60, session="chat")
        self.assertIsNone(self.pick())

    def test_10_no_record_to_compare(self):
        mid = self.said("看那篇租屋補助", 1, refs=["https://a.tw/x"])
        xl_mind.transition(self.db, OWNER, mid, "done", why="看完了", src="mind_note", now=self.now - 3600)
        other = self.said("想通那件事", 1)
        xl_mind.transition(self.db, OWNER, other, "done", why="想通了", src="mind_note", now=self.now - 3600)
        broken = Path(self.tmp()) / "v.jsonl"
        broken.write_text('{"at": 1, "url": "https://a.tw/x"\nxx\n{"url": "https://a.tw/x", "at": 2}\n', encoding="utf-8")
        for visits in ("", str(broken), str(broken) + "none", self.pages(chars=900, shown=900), self.pages(chars=0, shown=0)):
            self.visits = visits
            self.assertIsNone(self.pick(), visits)

    # ---- 週五一段 ----
    def test_weekly_counts_reasons_and_no_rate(self):
        a, b = self.said("幫他找耳機", 2, kind="promise"), self.said("幫他查店", 3, kind="promise")
        xl_mind.transition(self.db, OWNER, a, "done", why="找到了", src="mind_note", now=self.now - 60)
        xl_mind.transition(self.db, OWNER, b, "dropped", why="那家店已經收了", src="mind_note", now=self.now - 50)
        self.feed("blocked")
        text = xl_mirror.weekly(self.db, OWNER, self.now)
        self.assertIn("這週她答應你 2 件事；做到 1 件，放下 1 件", text)
        self.assertIn("那家店已經收了", text)
        self.assertIn("有 1 次是程式的問題", text)
        self.assertNotIn("%", text)
        path = xl_mirror.write_weekly(self.db, OWNER, self.tmp(), self.now)
        self.assertIn("答應你 2 件", path.read_text(encoding="utf-8"))

    def test_weekly_leaves_standby_out(self):
        self.said("幫他找耳機", 2, kind="promise")
        spans = [("on", self.now - 3 * self.DAY, self.now - self.DAY)]
        with mock.patch.object(her_log, "standby_spans", lambda *_: spans):
            self.assertNotIn("答應你", xl_mirror.weekly(self.db, OWNER, self.now))
        with mock.patch.object(her_log, "standby_state", lambda *_a, **_k: "on"):
            self.assertEqual(xl_mirror.weekly(self.db, OWNER, self.now), "")
            self.assertIsNone(self.pick())

    def test_log_keeps_no_words(self):
        self.said("查租屋補助", 8)
        self.show()
        row = self.db.execute("SELECT type, src_table, src_id, wake_id FROM mirror_log").fetchall()
        self.assertEqual(len(row), 1)
        self.assertNotIn("租屋", json.dumps([tuple(r) for r in row], ensure_ascii=False))


class MirrorWake(wake.Base):
    """整趟醒來：看到一件、只記編號；醒壞的那次不算看過；到期清單不重複。"""
    def setUp(self):
        super().setUp()
        social_feed.init(self.db)
        xl_idle.state_set(self.db, "next_at", self.clock + 1e9)
        for patch in (mock.patch.object(her_log, "SWITCH", lambda _owner: False), mock.patch.object(xl_mind, "_is_standby", lambda _o: False)):
            patch.start()
            self.addCleanup(patch.stop)
        her_log_old.init(self.db)
        self.mid = xl_mind.add(self.db, wake.OWNER, "promise", "chat", "幫他找耳機", src="mind_note", session="chat",
                               now=self.clock - 9 * 86400)
        her_log_old.run(self.db, wake.OWNER, now=self.clock)
        self.seen = []

    def wake_up(self, **out):
        xl_idle.state_set(self.db, "next_at", self.clock)
        def acts(body):
            if "現在 20" in body["facts"]:
                self.seen.append(body["facts"])
            return {**wake.OK, **out}
        return self.run_once(wake.Host(acts))

    def rows(self):
        return self.db.execute("SELECT type, src_id, wake_id FROM mirror_log").fetchall()

    def test_she_sees_it_once_and_a_number_is_kept(self):
        self.assertTrue(self.wake_up().startswith("woke"))
        self.assertIn("回頭看", self.seen[0])
        self.assertEqual(self.seen[0].count("幫他找耳機"), 1)  # 「想到的一件」和到期清單都不重複
        self.assertEqual(len(self.rows()), 1)
        self.clock += 3 * 3600
        self.wake_up()
        self.assertNotIn("回頭看", self.seen[-1])

    def test_a_broken_wake_shows_it_again(self):
        self.assertEqual(self.wake_up(ok=False, error="TimeoutError"), "error")
        self.assertEqual(self.rows(), [])

    def test_off_means_no_section(self):
        xl_host.set_option(self.db, wake.OWNER, "ob_mirror", "off")
        self.wake_up()
        self.assertNotIn("回頭看", self.seen[0])


class TidyBase(forget.Base):
    """她自己整理：真的記憶庫和封存庫，都是暫存檔。"""
    def setUp(self):
        super().setUp()
        xl_forget.init(self.db)
        xl_selfchange.init(self.db)
        her_log.init(self.db)
        line_selfmem.init(self.db)
        self.arch = self.web.context.db
        xl_tidy.ensure(self.arch)
        self.now = time.time()
        for patch in (mock.patch.object(line_memory, "SELF_LEDGER", self.db), mock.patch.object(xl_forget, "WAIT", 3.0),
                      mock.patch.object(schedule_host, "owner", lambda _db, *_a: OWNER_F),
                      mock.patch.object(her_log, "SWITCH", lambda _o: False)):
            patch.start()
            self.addCleanup(patch.stop)

    def on(self, value):
        xl_host.set_option(self.db, OWNER_F, "ob_tidy", value)

    def do(self, _now=None, **args):
        return asyncio.run(xl_tidy.run(self.web, args, now=_now or self.now))

    def refresh(self, *pairs, kind="duplicate"):
        memories = self.web.store.all()
        line_facts.mark_unsourced(self.arch, memories)
        with self.arch:
            for a, b in pairs:
                self.arch.execute("INSERT INTO memory_review (ts, kind, ids, note, status) VALUES (?, ?, ?, '', 'open')",
                                  (int(self.now), kind, json.dumps([a, b])))
        return xl_tidy.refresh(self.web.context, memories, self.now)

    def everywhere(self):
        """還查得到原文的地方：記憶庫（含封存）、出處表。"""
        got = [r[0] for r in self.web.store.store.db.execute("SELECT memory FROM memories")]
        return got + [r[0] for r in self.arch.execute("SELECT content FROM memory_validity WHERE content IS NOT NULL")]


class Tidy(TidyBase):
    def test_same_keeps_one_and_the_other_can_be_read_and_put_back(self):
        a, b = self.seed("他喜歡喝冰美式", "他愛喝冰的美式咖啡")
        self.refresh((a, b))
        text, ok = self.do(pairs=[{"ids": [a[:8], b[:8]], "how": "same", "text": "他喜歡喝冰美式咖啡"}])
        self.assertTrue(ok, text)
        self.assertEqual(self.web.texts(), ["他喜歡喝冰美式咖啡"])
        left = self.web.store.all()[0]["id"]
        gone = b if left == a else a
        self.assertIn("他愛喝冰的美式咖啡", self.do(look=left)[0])      # 從哪幾條來的看得到
        self.assertIn("他喜歡喝冰美式", self.everywhere())              # 改之前的字也還在
        self.assertLessEqual({"他喜歡喝冰美式", "他愛喝冰的美式咖啡"} - {"他喜歡喝冰美式咖啡"}, line_facts.dup_contents(self.arch))  # 不會說成「現在已經不是這樣」
        self.assertIsNotNone(self.archived(gone)["archived_at"])
        text, ok = self.do(undo=gone[:8])
        self.assertTrue(ok, text)
        self.assertEqual(sorted(self.web.texts()), sorted(["他喜歡喝冰美式", "他愛喝冰的美式咖啡"]))
        self.assertEqual(self.arch.execute("SELECT COUNT(*) FROM memory_validity WHERE invalid_at IS NULL").fetchone()[0], 2)
        self.assertFalse(self.do(undo=gone[:8])[1])                      # 已經還原過了

    def test_sources_follow_the_kept_one_and_leave_on_undo(self):
        a, b = self.seed("他週三健身", "他每週三去健身")
        self.refresh((a, b))
        versions = {m: v for m, v in self.arch.execute("SELECT memory_id, version FROM memory_validity")}
        with self.arch:
            for m in (a, b):
                self.arch.execute("INSERT INTO memory_source (memory_id, version, evidence, msg_id, speaker, ts) VALUES (?, ?, ?, ?, 'user', ?)",
                                  (m, versions[m], f"原話{m[:4]}", f"m-{m[:4]}", int(self.now)))
        before = self.arch.execute("SELECT COUNT(*) FROM memory_source").fetchone()[0]
        self.do(pairs=[{"ids": [a, b], "how": "same"}])
        left = self.web.store.all()[0]["id"]
        got = {r[0] for r in self.arch.execute("SELECT msg_id FROM memory_source WHERE memory_id=?", (left,))}
        self.assertLessEqual({f"m-{a[:4]}", f"m-{b[:4]}"}, got)
        self.do(undo=b if left == a else a)
        self.assertEqual(self.arch.execute("SELECT COUNT(*) FROM memory_source").fetchone()[0], before)

    def test_looking_at_one_shows_his_words(self):  # 取消、改變都看原話判斷；她自己說的不標成他的
        a, = self.seed("他要去京都")
        self.refresh()
        version = self.arch.execute("SELECT MAX(version) FROM memory_validity WHERE memory_id=?", (a,)).fetchone()[0]
        with self.arch:
            for said, who, day in (("京都不去了 改天再說", "user", int(self.now)), ("我覺得京都很好", "bot", int(self.now)), ("機票退了", "user", None)):
                self.arch.execute("INSERT INTO memory_source (memory_id, version, evidence, msg_id, speaker, ts, said_at) VALUES (?, ?, ?, '', ?, ?, ?)",
                                  (a, version, said, who, int(self.now), day))
        text = self.do(look=a)[0]
        self.assertIn("「京都不去了 改天再說」", text)
        self.assertIn("「機票退了」", text)
        self.assertNotIn("我覺得京都很好", text)

    def test_newer_is_known_as_before(self):
        a, b = self.seed("他在台中上班", "他換到台北上班了")
        self.refresh((a, b))
        with self.arch:
            self.arch.execute("UPDATE memory_source SET ts=ts-86400, said_at=ts-86400 WHERE memory_id=?", (a,))
        text, ok = self.do(pairs=[{"ids": [a, b], "how": "newer"}])
        self.assertTrue(ok, text)
        self.assertEqual(self.web.texts(), ["他換到台北上班了"])
        self.assertIn("他在台中上班", [r[0] for r in line_facts.past_versions(self.arch)])
        self.assertIn("以前是：", self.do(look=b)[0])

    def test_both_stays_quiet_until_one_changes(self):
        a, b = self.seed("他養了一隻貓", "他妹妹也養了一隻貓")
        self.refresh((a, b))
        self.assertEqual(self.do(pairs=[{"ids": [a, b], "how": "both"}])[1], True)
        self.assertEqual(self.refresh()["open"], 0)
        self.assertEqual(len(self.web.texts()), 2)
        asyncio.run(xl_forget._save(self.web, "update", self.web.store.all()[1], label="her", reason=None, text="他妹妹養了兩隻貓"))
        self.assertEqual(self.refresh()["open"], 1)

    def test_field_name_written_into_the_answer_still_counts(self):
        a, b, c, d = self.seed("他喜歡喝冰美式", "他愛喝冰的美式咖啡", "他養了一隻貓", "他妹妹也養了一隻貓")
        self.refresh((a, b), (c, d))
        text, ok = self.do(pairs=[{"ids": [a, b], "how": "how same"}, {"ids": [c, d], "how": "Both."}])
        self.assertTrue(ok, text)
        self.assertEqual(len(self.web.texts()), 3)
        self.assertEqual([xl_tidy._how(x) for x in ("same", "how: newer", "same 或 both", "不知道", None)], ["same", "newer", "", "", ""])

    def test_long_one_gets_short_and_comes_back(self):
        long = "他說" + "很多很多細節" * 60
        a, b = self.seed(long, "他喜歡貓")
        self.arch.execute(
            "INSERT INTO memory_review (ts, kind, ids, note, status) VALUES (1, 'too_long', ?, '', 'open')", (json.dumps([a]),))
        line_facts.mark_unsourced(self.arch, self.web.store.all())
        self.assertEqual([x[0] for x in xl_tidy._longs(self.arch, self.now, 4)], [a])
        self.assertFalse(self.do(short=[{"id": a, "text": long + "還更長"}])[1])   # 沒變短就不動
        text, ok = self.do(short=[{"id": a, "text": "他說了很多細節"}])
        self.assertTrue(ok, text)
        self.assertIn("他說了很多細節", self.web.texts())
        self.assertIn(long, self.everywhere())                                       # 原本那句還在
        self.assertIn(long, line_facts.dup_contents(self.arch))                      # 不會說成「以前是這樣」
        self.assertEqual(xl_tidy._longs(self.arch, self.now, 4), [])
        text, ok = self.do(undo=a[:8])
        self.assertTrue(ok, text)
        self.assertIn(long, self.web.texts())
        self.assertFalse(self.do(undo=a[:8])[1])

    def test_long_one_can_stay_as_it_is(self):
        a, = self.seed("他說" + "很多很多細節" * 60)
        self.arch.execute("INSERT INTO memory_review (ts, kind, ids, note, status) VALUES (1, 'too_long', ?, '', 'open')", (json.dumps([a]),))
        line_facts.mark_unsourced(self.arch, self.web.store.all())
        self.assertTrue(self.do(short=[{"id": a}])[1])
        self.assertEqual(xl_tidy._longs(self.arch, self.now + 90 * 86400, 4), [])

    def test_his_and_hers_never_become_one(self):
        a = self.seed("他喜歡下雨天")[0]
        b = self.seed("我喜歡下雨天", path="line/self")[0]
        line_facts.mark_unsourced(self.arch, self.web.store.all())
        text, ok = self.do(pairs=[{"ids": [a, b], "how": "same"}])
        self.assertFalse(ok)
        self.assertEqual(len(self.web.texts()), 2)

    def test_put_away_weight_and_bad_numbers(self):
        a, b = self.seed("他昨天吃了麵", "他對花生過敏")
        text, ok = self.do(put_away=[a[:8]], weight=[{"id": b[:8], "value": 3}])
        self.assertTrue(ok, text)
        self.assertEqual(self.web.texts(), ["他對花生過敏"])
        self.assertIn("他昨天吃了麵", self.everywhere())
        self.assertNotIn("他昨天吃了麵", [r[0] for r in line_facts.past_versions(self.arch)])  # 收起來不是「以前這樣」
        self.assertEqual(self.arch.execute("SELECT importance FROM mem_importance WHERE memory_id=?", (b,)).fetchone()[0], 3)
        for bad in ({"put_away": ["zz"]}, {"weight": [{"id": b, "value": 9}]}, {"pairs": [{"ids": [b, b], "how": "same"}]}, {"undo": b}):
            self.assertFalse(self.do(**bad)[1], bad)
        self.assertEqual(self.web.texts(), ["他對花生過敏"])
        self.assertTrue(self.do(undo=a)[1])
        self.assertEqual(len(self.web.texts()), 2)

    def test_her_log_lines_that_differ_only_in_time_are_not_pairs(self):
        a, b, c, d = self.seed("12/20 我滑了 3 篇脆", "12/21 我滑了 5 篇脆", "我在學彈吉他", "我在學彈烏克麗麗", path="line/self")
        e, f = self.seed("他 3 月生日", "他 5 月生日")  # 他的事只差數字：可能真的對不起來，要給她看
        got = self.refresh((a, b), (c, d), (e, f))
        self.assertEqual((got["open"], got["skipped"].get("times")), (2, 1))
        self.assertEqual([{r[0], r[1]} for r in xl_tidy._waiting(self.arch, self.now, 9)], [{e, f}, {c, d}])  # 他的先、她自己的後

    def test_judged_unrelated_only_when_she_looks(self):
        a, b = self.seed("他養貓", "他養魚")
        self.refresh((a, b), kind="contradiction")
        with self.arch:
            self.arch.execute("UPDATE tidy_pairs SET unlike=1")
        self.assertEqual(xl_tidy._waiting(self.arch, self.now, 1), [])
        self.assertIn("可能對不起來的一對", self.do()[0])

    def test_store_down_changes_nothing(self):
        a, b = self.seed("他喜歡貓", "他喜歡貓咪")
        self.refresh((a, b))
        self.web.refuse = True
        self.assertFalse(self.do(pairs=[{"ids": [a, b], "how": "same"}])[1])
        self.web.refuse = False
        self.assertEqual(len(self.web.texts()), 2)
        self.assertEqual(self.arch.execute("SELECT COUNT(*) FROM k_runs").fetchone()[0], 0)
        self.web.down = True
        self.assertFalse(self.do()[1])

    def test_nothing_filled_in_shows_what_is_there(self):
        a, b = self.seed("他喜歡貓", "他喜歡貓咪")
        self.refresh((a, b))
        text, ok = self.do()
        self.assertTrue(ok)
        for part in (a[:12], b[:12], "他喜歡貓咪", "有 1 對", "我還沒整理過"):
            self.assertIn(part, text)

    def test_the_tool_goes_through_the_bridge(self):
        a, b = self.seed("他喜歡貓", "他喜歡貓咪")
        self.refresh((a, b))
        box, msg = {}, {"id": 1, "method": "tools/call", "params": {"name": "tidy", "arguments": {"pairs": [{"ids": [a, b], "how": "same"}]}}}
        t = threading.Thread(target=lambda: box.update(r=mylog_mcp.handle(msg, str(self.path))["result"]))
        t.start()

        async def serve():
            while t.is_alive():
                await xl_forget.serve_once(self.db, self.web)
                await asyncio.sleep(0.02)
        asyncio.run(serve())
        self.assertFalse(box["r"]["isError"], box)
        self.assertEqual(len(self.web.texts()), 1)
        self.standby.add(OWNER_F)
        self.assertTrue(mylog_mcp.handle(msg, str(self.path))["result"]["isError"])
        self.assertTrue(xl_work.is_memory_tool("mcp__mylog__tidy"))
        self.assertNotIn("tidy", xl_work.LOOK_TOOL_NAMES)
        tool = next(t for t in mylog_mcp.TOOLS if t["name"] == "tidy")
        self.assertFalse(tool["inputSchema"]["additionalProperties"])


class HerPage(TidyBase):
    def host(self):
        return type("H", (), {"db": self.db, "archive": self.arch})()

    def test_hers_wins_until_undone_or_off(self):
        with mock.patch.object(line_layered, "active", lambda _db: {"text": "程式排的"}), \
                mock.patch.object(xl_host, "_archive_source", lambda _h: self.arch._conn if hasattr(self.arch, "_conn") else self.arch):
            source = xl_host._archive_source(None)
            if not isinstance(source, sqlite3.Connection):
                self.skipTest("wrapped connection")
            self.assertEqual(xl_host._core_memory(self.host()), "程式排的")
            self.assertTrue(self.do(core="他怕吵，喜歡下雨天。")[1])
            self.assertEqual(xl_host._core_memory(self.host()), "他怕吵，喜歡下雨天。")
            self.on("off")
            self.assertEqual(xl_host._core_memory(self.host()), "程式排的")
            self.on("on")
            self.do(core="第二版")
            self.assertTrue(self.do(undo="core")[1])
            self.assertEqual(xl_host._core_memory(self.host()), "他怕吵，喜歡下雨天。")
            self.do(undo="core")
            self.assertEqual(xl_host._core_memory(self.host()), "程式排的")

    def test_too_long_is_not_kept(self):
        self.do(core="他怕吵。")
        text, ok = self.do(core="長" * (xl_tidy.CORE_MAX + 1))
        self.assertFalse(ok)
        self.assertEqual(xl_tidy.core_text(self.arch), "他怕吵。")

    def test_lines_about_what_he_deleted_go_and_others_stay(self):
        page = ["他對花生過敏，外食要先問", "他喜歡下雨天", "他的生日是三月", "他妹妹對蝦子過敏", "他不喜歡花椰菜"]
        self.do(core="\n".join(page))
        self.assertEqual(xl_tidy.scrub(self.arch, ["他對花生過敏"]), 1)
        self.assertEqual(xl_tidy.core_text(self.arch).splitlines(), page[1:])


class HeDeletedMerged(TidyBase):
    """他刪掉一條合併過的，併進來的每一條、改過的每一版、她那一頁講到的都查不到；沒刪的都在。"""
    def delete(self, ident, content):
        return asyncio.run(line_memory._write(self.web, self.arch, "delete", {"type": "user", "path": "line/preferences"}, ident,
                                              before=content, label="panel", context=self.web.context))

    def test_every_copy_goes(self):
        a, b, c, d = self.seed("他討厭香菜", "他不吃香菜的", "他完全不碰香菜", "他喜歡九層塔")
        self.refresh((a, b), (b, c))
        self.assertTrue(self.do(pairs=[{"ids": [a, b], "how": "same", "keep": a, "text": "他討厭香菜，連聞到都不行"}])[1])
        self.assertTrue(self.do(pairs=[{"ids": [a, c], "how": "newer", "keep": c}])[1])
        self.do(core="他完全不碰香菜\n他喜歡九層塔")
        self.assertTrue(self.delete(c, "他完全不碰香菜"))
        self.assertEqual(self.web.texts(), ["他喜歡九層塔"])
        self.assertEqual([r[0] for r in self.web.store.store.db.execute("SELECT memory FROM memories")], ["他喜歡九層塔"])
        self.assertEqual([r[0] for r in line_facts.past_versions(self.arch)], [])
        self.assertEqual(xl_tidy.core_text(self.arch), "他喜歡九層塔")
        self.assertNotIn("香菜", self.do(look="香菜")[0].replace("「香菜」", ""))
        self.assertFalse(self.do(undo=a)[1])                              # 她也放不回來
        line_nightly.purge_trash(self.arch, self.now + 15 * 86400)       # 到期：出處表也清
        self.assertFalse([t for t in self.everywhere() if "香菜" in t])
        self.assertIn("他喜歡九層塔", self.everywhere())

    def test_her_own_merged_notes_are_erased_from_every_source(self):
        a, b = self.seed("我想學吉他", "我想去學彈吉他", path="line/self")
        line_facts.mark_unsourced(self.arch, self.web.store.all())
        asked = []
        with mock.patch.object(line_selfmem, "sources", lambda _db, mid: asked.append(mid) or []), \
                mock.patch.object(her_log, "erase", lambda *_a: 0):
            self.do(pairs=[{"ids": [a, b], "how": "same", "keep": a}])
            self.assertEqual(asked, [])                                  # 她自己併的不算刪
            asyncio.run(line_memory._write(self.web, self.arch, "delete", {"type": "context", "path": "line/self"}, a,
                                           before="我想學吉他", label="panel", context=self.web.context))
        self.assertEqual(sorted(asked), sorted([a, b]))
        actors = [r[0] for r in self.db.execute("SELECT actor FROM self_change_log WHERE system='selfmem' ORDER BY id")]
        self.assertEqual(actors[0], "her")
        self.assertEqual(set(actors[1:]), {"him"})

    def test_put_away_is_not_a_delete(self):
        a, b = self.seed("他昨天吃了麵", "他喜歡麵")
        self.do(put_away=[a])
        self.delete(b, "他喜歡麵")
        self.assertTrue(self.do(undo=a)[1])
        self.assertEqual(self.web.texts(), ["他昨天吃了麵"])


class TidyNight(TidyBase):
    def night(self):
        ctx = self.web.context
        ctx._sync = None
        asked = []
        real = self.web.call

        async def call(method, path, **kw):
            if path.startswith("/api/v1/memories"):
                return await real(method, path, **kw)
            asked.append(path)
            return {"choices": [{"message": {"content": "{}"}}]}
        self.web.call = call
        self.web.model = "deepseek-flash"
        report = asyncio.run(line_nightly.run(ctx, self.web, self.now, manual=True))
        return report, asked

    def test_nobody_judges_for_her(self):
        self.seed("他喜歡貓", "他喜歡貓。", "他討厭下雨")
        with mock.patch.object(line_nightly.line_aliases, "nightly", mock.AsyncMock(return_value={})):  # 稱呼候選是列給他勾的，照舊
            report, asked = self.night()
        self.assertEqual(report["pairs"]["open"], 1, report)
        for name in ("contradictions", "dup_merge", "rated", "core_version"):
            self.assertEqual(report[name], "skipped:hers", name)
        self.assertEqual(asked, [])                                      # 一次模型都沒叫
        self.assertEqual(len(self.web.texts()), 3)
        self.assertEqual(self.arch.execute("SELECT COUNT(*) FROM mem_importance").fetchone()[0], 0)

    def test_off_works_as_before(self):
        self.seed("他喜歡貓", "他喜歡貓。", "他討厭下雨")
        self.on("off")
        report, _asked = self.night()
        self.assertNotIn("pairs", report)
        self.assertNotEqual(report.get("dup_merge"), "skipped:hers")
        self.assertIn("rated", report)
        self.assertFalse({"consolidate", "episodes"} & set(report))      # 這兩步刪了，關掉也不會有人代做


class TidyWake(MirrorWake):
    """醒來一次幾對照設定（這裡設成一對）；看過才算；三天內不重複；關了就沒有；沒動也不催。"""
    def setUp(self):
        super().setUp()
        xl_host.set_option(self.db, wake.OWNER, "ob_mirror", "off")
        xl_host.set_option(self.db, wake.OWNER, "ob_tidy_pairs", "1")
        self.arch = sqlite3.connect(":memory:")
        self.addCleanup(self.arch.close)
        line_facts.ensure(self.arch) if hasattr(line_facts, "ensure") else None
        self.arch.executescript(line_facts.SCHEMA if hasattr(line_facts, "SCHEMA") else "")
        xl_tidy.ensure(self.arch)
        with self.arch:
            for n, (a, b) in enumerate((("貓一", "貓二"), ("狗一", "狗二"))):
                ids = [f"aaaa{n}00{i}-x" for i in range(2)]
                for mid, text in zip(ids, (a, b)):
                    self.arch.execute("INSERT INTO memory_validity (memory_id, content, valid_from) VALUES (?, ?, ?)", (mid, text, int(self.clock)))
                self.arch.execute("INSERT INTO tidy_pairs (old_id, new_id, digest, origin, cos, first_at) VALUES (?, ?, ?, 'duplicate', ?, ?)",
                                  (*ids, line_consolidate._digest(a, b), 0.9 - n / 10, self.clock))
        for patch in (mock.patch.object(line_idle, "_archive", lambda _s: self.arch),
                      mock.patch.object(line_idle, "_unwritten", lambda *_a: ())):
            patch.start()
            self.addCleanup(patch.stop)

    def test_she_sees_it_once_and_a_number_is_kept(self):
        self.wake_up()
        self.assertIn("貓一", self.seen[0])
        self.assertIn("貓二", self.seen[0])
        self.assertNotIn("狗一", self.seen[0])
        self.assertIn("還沒整理過", self.seen[0])
        self.clock += 3 * 3600
        self.wake_up()
        self.assertIn("狗一", self.seen[1])
        self.assertNotIn("還沒整理過", self.seen[1])                      # 狀況三天才提一次
        self.clock += 3 * 3600
        self.wake_up()
        self.assertNotIn("很像", self.seen[2])
        self.clock += 3 * 86400
        self.wake_up()
        self.assertIn("很像", self.seen[3])

    def test_usual_wake_shows_several_and_long_ones(self):
        xl_host.set_option(self.db, wake.OWNER, "ob_tidy_pairs", "6")
        with self.arch:
            self.arch.execute("CREATE TABLE IF NOT EXISTS memory_review (id INTEGER PRIMARY KEY, ts INTEGER, kind TEXT, ids TEXT, note TEXT, status TEXT)")
            for i in range(6):
                self.arch.execute("INSERT INTO memory_validity (memory_id, content, valid_from) VALUES (?, ?, ?)", (f"long00{i}-x", f"很長的第{i}條" + "字" * 320, int(self.clock)))
                self.arch.execute("INSERT INTO memory_review (ts, kind, ids, note, status) VALUES (1, 'too_long', ?, '', 'open')", (json.dumps([f"long00{i}-x"]),))
        self.wake_up()
        for text in ("貓一", "貓二", "狗一", "狗二", "很長的第0條", "很長的第3條"):
            self.assertIn(text, self.seen[0])
        self.assertNotIn("很長的第4條", self.seen[0])
        self.assertIn("字" * 320, self.seen[0])                           # 要寫短就得看得到全文
        self.clock += 3 * 3600
        self.wake_up()
        self.assertIn("很長的第4條", self.seen[1])
        self.assertNotIn("很長的第0條", self.seen[1])
        self.assertNotIn("貓一", self.seen[1])

    def test_a_broken_wake_shows_it_again(self):
        self.wake_up(ok=False, error="TimeoutError")
        self.assertEqual(self.arch.execute("SELECT SUM(shown) FROM tidy_pairs").fetchone()[0], 0)

    def test_off_means_no_section(self):
        xl_host.set_option(self.db, wake.OWNER, "ob_tidy", "off")
        self.wake_up()
        self.assertNotIn("很像", self.seen[0])


class NoGuessing(unittest.TestCase):
    """取消了沒有，不從他的字詞猜。"""

    def test_the_word_list_is_gone_from_the_page(self):
        import settings_doc_rows  # noqa: PLC0415
        self.assertNotIn("cancel", line_memcheck.WORDS)
        self.assertNotIn("memtune_cancel", str(vars(settings_doc_rows)))


class AllInTheLedger(World):
    """補上還沒接帳的寫入點、作廢寫進帳、背景寫入等落盤。"""

    def rows(self, table):
        return self.db.execute("SELECT kind, actor, side FROM her_log WHERE src_table=? ORDER BY id", (table,)).fetchall()

    def test_her_next_wake_is_in_the_ledger_and_a_change_is_the_same_matter(self):
        now, gap = self.t, 3600
        xl_idle.set_plan(self.db, OWNER, now + 2 * gap, "看完那篇", now)
        xl_idle.set_plan(self.db, OWNER, now + 3 * gap, "看完那篇", now + 1)
        got = self.db.execute("SELECT kind, actor, COALESCE(matter, id), due_at FROM her_log WHERE src_table='life_sched' AND actor='her' ORDER BY id").fetchall()[-2:]
        self.assertEqual([r[:2] for r in got], [("did", "her")] * 2)
        self.assertEqual(len({r[2] for r in got}), 1)
        self.assertIn("再醒：看完那篇", her_log.search(self.db, OWNER, "看完那篇")[0]["text"])

    def test_a_promise_with_a_time_stays_a_promise(self):  # 約了時間的以前一律變成 plan，她答應的查不到
        self.db.commit()
        with mock.patch.object(mylog_mcp, "owners", return_value=[OWNER]):
            for kind, want in (("promise", "promise"), (None, "plan"), ("亂寫", "plan")):
                args = {"action": "later", "what": f"提醒他帶安全帽 {kind}", "why": "他說的", "later_minutes": 60, **({"kind": kind} if kind else {})}
                got = mylog_mcp._mind_tool(str(self.path), "mind_note", args)  # noqa: SLF001
                self.assertFalse(got.get("isError"), got)
                self.assertEqual(self.db.execute("SELECT kind FROM xl_mind ORDER BY id DESC LIMIT 1").fetchone()[0], want)

    def test_a_wake_that_broke_is_a_program_fact(self):
        self.assertTrue(xl_idle.claim_wake(self.db, "w-broke", self.t))
        xl_idle.fail_wake(self.db, "w-broke")
        self.assertEqual(self.rows("xl_wake_runs")[-1], ("paused", "program", "wake"))

    def test_void_is_written_once_and_taken_back_when_restored(self):
        fid = self.inner("喜歡雨聲", kind="like")
        self.assertEqual(her_log.note_void(self.db, OWNER), 0)
        row = self.db.execute("SELECT * FROM inner_self WHERE id=?", (fid,)).fetchone()
        with self.db:
            self.db.execute("DELETE FROM inner_self WHERE id=?", (fid,))
        self.assertEqual((her_log.note_void(self.db, OWNER), her_log.note_void(self.db, OWNER)), (1, 0))
        self.assertEqual(her_log.voided(self.db, OWNER), {("inner_self", str(fid))})
        self.assertEqual(her_log.voided(self.db, OWNER), her_log.taken_back(self.db, OWNER))
        with self.db:
            self.db.execute(f"INSERT INTO inner_self VALUES ({','.join('?' * len(row))})", tuple(row))
        self.assertEqual((her_log.note_void(self.db, OWNER), her_log.voided(self.db, OWNER)), (1, set()))

    def test_void_waits_while_standby(self):
        fid = self.inner("喜歡雨聲", kind="like")
        with self.db:
            self.db.execute("DELETE FROM inner_self WHERE id=?", (fid,))
        with mock.patch.object(her_log, "SWITCH", lambda _o: True):
            self.assertEqual(her_log.note_void(self.db, OWNER), 0)
        self.assertEqual(her_log.note_void(self.db, OWNER), 1)

    def test_background_writes_wait_for_the_disk(self):
        own = her_log_old._own(self.path)  # noqa: SLF001
        self.addCleanup(own.close)
        self.assertEqual(own.execute("PRAGMA synchronous").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()

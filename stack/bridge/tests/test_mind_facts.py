"""心事清單每件附事實、同一件只有最新一版、程式不替她把「正在做」排第一。

她醒來常常在讀同一件舊事：清單固定把正在做的排最前面，她看不到這件誰起頭、做了幾次。
"""
import re
import sqlite3
import statistics
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import xl_after  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_reach  # noqa: E402
import xl_selfchange  # noqa: E402
import xl_shared  # noqa: E402

OWNER = "U-owner"
HOUR, DAY = 3600.0, 86400.0
NOW = time.mktime((2026, 12, 9, 15, 0, 0, 0, 0, -1))
COACH = re.compile(r"太多次|換一件|不要再|別再|先放|休息|該|建議|應該|最好")


class Base(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for init in (xl_idle.init, xl_mind.init, xl_reach.init, xl_selfchange.init, xl_after.init):
            init(self.db)

    def add(self, what, kind="want", src="mind_note", days=3.0, **kw):
        return xl_mind.add(self.db, OWNER, kind, kw.pop("domain", "life"), what, src=src, now=NOW - days * DAY, exact=True, **kw)

    def move(self, item, times, why="讀到第 {} 個檔"):
        for n in range(times):
            item = xl_mind.transition(self.db, OWNER, item, "doing", why=why.format(n + 1), src="mind_note", now=NOW - (times - n) * HOUR)
        return item

    def pile(self, n=30):
        return [self.add(f"舊事{chr(0x4e00 + i * 7)}{chr(0x5e00 + i * 11)}{chr(0x6e00 + i * 13)}", src="lifeself_carry", days=15 + i / 10) for i in range(n)]

    def on_hand(self, now=NOW):
        return xl_idle._on_hand(self.db, OWNER, now)  # noqa: SLF001

    def he_said(self, text, days):
        self.db.execute("INSERT INTO xl_after (rid,channel,chat,sender,prompt,answer,at,state) VALUES (?,'discord','x',?,?,'嗯',?,'done')",
                        (f"r{days}", OWNER, text, NOW - days * DAY))


class Facts(Base):
    def test_who_when_how_many_and_last(self):
        self.move(self.add("讀完那筆合併改了什麼", src="extract", days=6), 10)
        self.add("寫便利商店的小說", days=2)
        self.pile(1)
        text = "\n".join(xl_idle._mind_lines(self.db, OWNER, 5, stamp=NOW))  # noqa: SLF001
        self.assertIn("讀完那筆合併改了什麼（聊完背景 12/03 記的，動過 10 次，最近一次是今天下午 2 點", text)
        self.assertIn("寫便利商店的小說（我自己 12/07 記的，還沒動過", text)
        self.assertIn("（以前的程式 11/24 記的，還沒動過", text)

    def test_every_list_has_them_and_each_thing_is_one_line(self):
        self.move(self.add("讀完那筆合併改了什麼", src="extract", days=6), 10)
        for text in (xl_mind.scene_block(self.db, OWNER, now=NOW), xl_mind.core_lines(self.db, OWNER, now=NOW)[0][1],
                     "\n".join(self.on_hand()), xl_idle.more_facts(self.db, OWNER, NOW)):
            line = [x for x in text.splitlines() if "讀完那筆合併改了什麼" in x and "記的" in x]
            self.assertEqual(len(line), 1, text)
            self.assertIn("動過 10 次", line[0])
            self.assertIn("12/03 記的", line[0])

    def test_his_last_word_only_when_it_is_really_there(self):
        self.add("看完 TIDE-07 那筆的差異")
        self.add("把 Puma 那則傳給他看", days=2)
        self.add("想知道候鳥怎麼認路", days=1)
        self.he_said("欸 tide-07 那個後來怎樣", 4)
        self.he_said("TIDE-07 先放著", 2)
        self.he_said("> Puma 出新鞋\n哈哈", 1)   # 他引用別人的不算他說的
        text = "\n".join(xl_idle._mind_lines(self.db, OWNER, 5, stamp=NOW))  # noqa: SLF001
        self.assertIn("他最近一次說到「TIDE-07」是 12/07", text)
        self.assertEqual(text.count("他最近一次說到"), 1, text)

    def test_only_facts_no_advice_and_no_cap(self):
        self.move(self.add("讀完那筆合併改了什麼", src="extract", days=6), 40)
        lines = self.on_hand()
        self.assertIn("動過 40 次", lines[0])   # 做幾次都照樣看得到、還開著
        self.assertIsNone(COACH.search("\n".join(lines)))

    def test_ledger_and_old_rows_are_left_as_they_were(self):
        item = self.move(self.add("讀完那筆合併改了什麼", src="extract", days=6), 3)
        before = self.db.execute("SELECT * FROM xl_mind ORDER BY id").fetchall()
        self.on_hand(), xl_mind.scene_block(self.db, OWNER, now=NOW), xl_mind.active(self.db, OWNER, now=NOW)
        self.assertEqual(self.db.execute("SELECT * FROM xl_mind ORDER BY id").fetchall(), before)
        self.assertEqual(xl_mind._latest_row(self.db, item)["kind"], "want")  # noqa: SLF001


class NewestOnly(Base):
    def test_versions_take_one_place(self):
        item = self.move(self.add("讀完那筆合併改了什麼"), 16)
        self.add("寫便利商店的小說")
        rows = xl_mind.active(self.db, OWNER, limit=xl_mind.EVERY, now=NOW)
        self.assertEqual(sorted(r["what"] for r in rows), ["寫便利商店的小說", "讀完那筆合併改了什麼"])
        self.assertIn(item, [r["id"] for r in rows])

    def test_the_one_she_is_writing_about_is_not_listed_twice(self):
        root = self.add("讀完那筆合併改了什麼")
        self.move(root, 5)
        self.add("寫便利商店的小說")
        xl_idle.set_doing(self.db, "接著讀第 6 個檔", source_ref=f"mind:{root}", now=NOW - HOUR)
        text = "\n".join(self.on_hand())
        self.assertEqual(text.count("讀完那筆合併改了什麼"), 1)
        self.assertIn("讀完那筆合併改了什麼（我自己 12/06 記的，動過 5 次", text)
        self.assertIn("接著讀第 6 個檔", text)  # 她寫的那句跟著那一件

    def test_what_she_wrote_she_is_doing_takes_its_turn_too(self):
        root = self.add("讀完那筆合併改了什麼")
        self.move(root, 10)
        for n in range(15):
            self.add(f"她自己的第 {n} 件事")
        xl_idle.set_doing(self.db, "接著讀第 6 個檔", source_ref=f"mind:{root}", now=NOW - HOUR)
        seen = sum("讀完那筆合併改了什麼" in "\n".join(xl_idle._on_hand(self.db, OWNER, NOW + h * HOUR)) for h in range(60))  # noqa: SLF001
        self.assertTrue(8 <= seen <= 30, seen)  # 16 件擺 5 件，約三成；不是每次都在

    def test_what_she_wrote_without_an_item_is_still_there(self):
        self.add("寫便利商店的小說")
        xl_idle.set_doing(self.db, "在看窗外", now=NOW - HOUR)
        self.assertIn("我最近做的：在看窗外（", "\n".join(self.on_hand()))


class Turns(Base):
    def firsts(self, hours=400):
        return [xl_mind.active(self.db, OWNER, limit=1, now=NOW + h * HOUR, every=xl_mind.WAKE_TURN)[0]["what"] for h in range(hours)]

    def test_doing_is_not_put_first(self):
        self.move(self.add("讀完那筆合併改了什麼"), 10)
        for what in ("寫便利商店的小說", "排下雨天的歌單", "畫窗外的貓"):
            self.add(what)
        first = self.firsts()
        for what in set(first):
            self.assertTrue(60 <= first.count(what) <= 140, (what, first.count(what)))  # 四件各約四分之一
        self.assertEqual(len(set(first)), 4)

    def test_due_promise_is_first(self):
        self.pile(10)
        self.move(self.add("讀完那筆合併改了什麼"), 10)
        due = self.add("把照片的感想寫給他", kind="promise", domain="chat", state="later", due_at=NOW - HOUR)
        for h in range(30):
            self.assertEqual(xl_mind.active(self.db, OWNER, limit=1, now=NOW + h * HOUR, every=3600)[0]["id"], due)

    def test_not_yet_due_promise_is_not_pushed(self):
        self.add("寫便利商店的小說")
        self.add("下週陪他選片", kind="promise", domain="chat", due_at=NOW + 90 * DAY)
        self.assertEqual(len(set(self.firsts(60))), 2)

    def test_everything_below_the_limit_gets_its_turn(self):
        """上限之外的不會永遠看不到，而且不管隔幾小時醒一次都輪得到（固定間隔不會一直碰到同幾件）。"""
        self.pile(60)
        self.move(self.add("讀完那筆合併改了什麼", src="extract"), 10)
        everyone = {r["id"] for r in xl_mind.active(self.db, OWNER, limit=xl_mind.EVERY, now=NOW)}
        self.assertEqual(len(everyone), 61)
        for gap in (1, 3, 12):
            seen = set()
            for n in range(400):
                seen |= {r["id"] for r in xl_mind.active(self.db, OWNER, limit=5, now=NOW + n * gap * HOUR, every=xl_mind.WAKE_TURN)}
            self.assertEqual(seen, everyone, gap)

    def share(self, what, hours=600, limit=5):
        return sum(what in {r["what"] for r in xl_mind.active(self.db, OWNER, limit=limit, now=NOW + h * HOUR, every=xl_mind.WAKE_TURN)} for h in range(hours)) / hours

    def test_a_big_pile_does_not_push_out_her_own_or_his(self):
        self.pile(60)
        self.add("寫便利商店的小說")
        self.add("想問他窗簾裝了沒", kind="ask", domain="chat")
        for what in ("寫便利商店的小說", "想問他窗簾裝了沒"):  # 照件數平分只有 5/62＝8%
            self.assertGreater(self.share(what), 0.25, what)

    def test_the_only_one_of_its_pile_has_no_seat_of_its_own(self):
        """背景記的只剩一件、她又動過很多次，不能因為自成一堆就每次醒來都在。"""
        self.pile(60)
        for n in range(6):
            self.add(f"答應他的第 {n} 件", kind="promise", domain="chat")
        self.move(self.add("讀完那筆合併改了什麼", src="extract"), 16)
        self.assertLess(self.share("讀完那筆合併改了什麼"), 0.6)

    def test_the_same_day_in_chat_stays_the_same(self):
        self.pile(30)
        got = {tuple(r["id"] for r in xl_mind.active(self.db, OWNER, limit=5, now=NOW + m * 60)) for m in range(0, 180, 20)}
        self.assertEqual(len(got), 1)


class Quick(Base):
    """他最近提到哪天這一項，每輪多花的中位在 50 毫秒以內；有新訊息只讀新增的，不把整個聊天紀錄重讀一次。"""

    def test_new_words_are_found_without_reading_everything_again(self):
        for i in range(8000):  # 一般約幾百句
            self.he_said(f"第 {i} 句閒聊，今天沒什麼事，隨便講講，等一下要去吃飯", 40 - i / 250)
        for n in range(100):
            self.add(f"看完 TIDE-{n:02d} 的差異")
        ask = lambda: xl_mind.active(self.db, OWNER, limit=5, now=NOW)  # noqa: E731
        ask()
        starts, took, said_rows = [], [], xl_shared.said_rows
        with mock.patch.object(xl_shared, "said_rows", lambda db, o, start, *a: starts.append(start) or said_rows(db, o, start, *a)):
            for i in range(20):
                self.he_said(f"欸 tide-{i:02d} 後來怎樣", 0.5 - i / 1000)
                rows = [r["what"] for r in xl_mind.active(self.db, OWNER, limit=xl_mind.EVERY, now=NOW)]
                began = time.perf_counter()
                told = xl_mind.his_last(self.db, OWNER, rows, NOW)
                took.append((time.perf_counter() - began) * 1000)
                self.assertEqual(told[rows.index(f"看完 TIDE-{i:02d} 的差異")][0], f"TIDE-{i:02d}")
        self.assertTrue(all(s > NOW - 9 * DAY for s in starts), starts)  # 四十天的紀錄，只讀上次讀到的那句之後
        self.assertLess(statistics.median(took), 50)


class WhoseNote(Base):
    def wake(self, at, minutes=5):
        self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, finished, outcome, families, note) VALUES (?,?,?,'did','[]','')", (f"w{at}", at, at + minutes * 60))

    def test_the_note_says_which_time_and_when(self):
        for h in (30, 27, 24):  # 昨天 9 點、12 點、3 點
            self.wake(NOW - h * HOUR)
        xl_idle.set_plan(self.db, OWNER, NOW - HOUR, "接著讀第 6 個檔", now=NOW - 27 * HOUR + 60)
        full = xl_idle.plan_line(self.db, OWNER, NOW, full=True)
        self.assertIn("我昨天中午 12 點那次醒來（那天第 2 次）定了", full)
        self.assertIn("「接著讀第 6 個檔」", full)     # 照她寫的
        self.assertIn("（那天第 2 次）", xl_idle.plan_line(self.db, OWNER, NOW))
        self.assertIn("第 2 次）寫的）：「接著讀第 6 個檔」", xl_idle.chat_facts(self.db, OWNER, NOW))

    def test_written_while_talking(self):
        self.wake(NOW - 5 * HOUR)
        xl_idle.set_plan(self.db, OWNER, NOW + HOUR, "回來看那篇", now=NOW - 2 * HOUR)
        self.assertIn("跟他聊天的時候定了", xl_idle.plan_line(self.db, OWNER, NOW))


if __name__ == "__main__":
    unittest.main()

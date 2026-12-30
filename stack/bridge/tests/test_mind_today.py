"""聊天時看得到今天一整天做過的事（同一件一行、幾次），放下的事不再寫成正在做，在意他的事輪流。只有事實和次數。"""
import datetime
import json
import re
import sqlite3
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import line_inner  # noqa: E402
import mylog_mcp  # noqa: E402
import settings_doc_g4  # noqa: E402
import xl_after  # noqa: E402
import xl_bond  # noqa: E402
import xl_idle  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_reach  # noqa: E402
import xl_selfchange  # noqa: E402

OWNER = "U-owner"
HOUR, DAY = 3600.0, 86400.0
NOW = time.mktime((2026, 12, 9, 21, 0, 0, 0, 0, -1))
PUSH = re.compile(r"想用再用|都夠|想多看|多醒|太多次|換一件|像聊天|不要像|報告|建議|應該")


class Base(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for init in (xl_idle.init, xl_mind.init, xl_reach.init, xl_selfchange.init, xl_after.init, xl_bond.init, xl_life.init):
            init(self.db)

    def add(self, what, kind="want", src="mind_note", days=3.0, **kw):
        return xl_mind.add(self.db, OWNER, kind, "life", what, src=src, now=NOW - days * DAY, exact=True, **kw)

    def wake(self, hours, fams=(), note="", outcome="did", kind="wake"):
        at = NOW - hours * HOUR
        self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, finished, outcome, families, note, kind) VALUES (?,?,?,?,?,?,?)",
                        (f"w{at}", at, at + 300, outcome, json.dumps(list(fams)), note, kind))
        return at

    def move(self, item, at, state="doing", why="往下讀"):
        return xl_mind.transition(self.db, OWNER, item, state, why=why, src="mind_note", now=at + 60)

    def life(self):
        return xl_life.scene_block(self.db, OWNER, datetime.datetime.fromtimestamp(NOW))


class Today(Base):
    def test_the_same_thing_is_one_entry_with_how_many_times(self):
        item = self.add("讀完那筆合併改了什麼", src="extract")
        for h in range(12, 5, -1):
            item = self.move(item, self.wake(h, ["note"], "我又往下讀了兩個檔，讀到第幾個"))
        for h in (5, 4, 3):
            self.wake(h, ["social", "note"], "滑到一隻橘貓")
        self.wake(1, ["diary"], "寫好了", kind="diary")
        line = next(x for x in self.life().splitlines() if x.startswith("今天我自己做過的"))
        self.assertEqual(line, "今天我自己做過的：讀完那筆合併改了什麼 7 次、滑 IG／Threads 3 次、寫日記 1 次。")
        self.assertNotIn("往下讀了兩個檔", self.life())   # 她寫的那幾段不抄

    def test_two_notes_in_one_wake_count_once_and_yesterday_does_not(self):
        item, at = self.add("讀完那筆合併改了什麼"), self.wake(2, ["note"])
        item = self.move(self.move(item, at), at + 60)
        old = self.add("排下雨天的歌單")
        self.move(old, self.wake(30, ["note", "social"]))
        self.assertEqual(xl_idle.today_words(self.db, OWNER, NOW), "讀完那筆合併改了什麼 1 次")

    def test_only_noting_or_putting_off_is_not_doing(self):
        at = self.wake(2, ["note"])
        xl_mind.add(self.db, OWNER, "ask", "life", "想問他肩膀", src="mind_note", now=at + 30, exact=True)
        self.move(self.add("畫窗外的貓"), at, "later", "改天")
        self.move(self.add("寫便利商店的小說"), at, "dropped", "不寫了")
        self.assertEqual(xl_idle.today_words(self.db, OWNER, NOW), "")
        self.assertNotIn("今天我自己做過的", self.life())

    def test_nothing_done_says_nothing(self):
        self.wake(2, [], "他還沒回", outcome="nothing")
        self.assertNotIn("今天我自己做過的", self.life())

    def test_the_whole_day_and_how_many_more(self):
        for n in range(15):
            self.move(self.add(f"第 {n} 件自己的事"), self.wake(20 - n, ["note"]))
        words = xl_idle.today_words(self.db, OWNER, NOW)
        self.assertEqual(words.count(" 1 次"), 12)
        self.assertTrue(words.endswith("，另外還有 3 件"), words)
        lines = xl_idle._today_lines(self.db, OWNER, NOW)  # noqa: SLF001
        self.assertEqual(len(lines), 15)                  # my_log 的 life 列全天，早上的也在
        self.assertIn("第 0 件自己的事 1 次（凌晨 1 點）", lines)

    def test_a_long_day_still_fits_the_box(self):
        line_inner.init(self.db)
        xl_life.set_option(self.db, OWNER, "life_scene_chars", "600")
        for n in range(15):
            self.move(self.add(f"第 {n} 件自己的事，名字寫得很長很長很長很長很長很長"), self.wake(20 - n, ["note"]))
        block = self.life()
        self.assertLessEqual(len(block), 600)
        self.assertRegex(block, r"今天我自己做過的：.*另外還有 \d+ 件")

    def test_all_done_today_are_listed(self):
        for n in range(6):
            self.move(self.add(f"第 {n} 件做完的"), NOW - (n + 1) * HOUR, "done", "弄好了")
        self.assertEqual(xl_mind.scene_block(self.db, OWNER, now=NOW).count("件做完的"), 6)
        for n in range(6, 11):
            self.move(self.add(f"第 {n} 件做完的"), NOW - n * HOUR, "done", "弄好了")
        self.assertIn("・這一天做完的另外還有 3 件", xl_mind.scene_block(self.db, OWNER, now=NOW))

    def test_only_facts(self):
        self.move(self.add("讀完那筆合併改了什麼"), self.wake(2, ["social"]))
        self.assertNotRegex(self.life() + xl_idle.chat_facts(self.db, OWNER, NOW), PUSH)


class Doing(Base):
    def doing(self, state=None, first=False):
        item = self.add("讀完那筆合併改了什麼")
        moved = self.move(item, NOW - 6 * HOUR)
        if state and first:
            self.move(moved, NOW - 5 * HOUR, state, "先這樣")
        xl_idle.set_doing(self.db, "接著讀第 6 個檔", source_ref=f"mind:{item}", now=NOW - 4 * HOUR)
        if state and not first:
            self.move(moved, NOW - 3 * HOUR, state, "先這樣")
        return xl_idle.current_doing(self.db)["text"]

    def test_still_doing_is_said(self):
        self.assertEqual(self.doing(), "接著讀第 6 個檔")
        self.assertIn("我現在在做的", xl_idle.chat_facts(self.db, OWNER, NOW))

    def test_put_off_done_or_dropped_is_not_doing_any_more(self):
        for state in ("later", "done", "dropped"):
            with self.subTest(state):
                self.setUp()
                self.assertEqual(self.doing(state), "")
                self.assertNotIn("我現在在做的", xl_idle.chat_facts(self.db, OWNER, NOW))
                self.assertNotIn("接著讀第 6 個檔", "\n".join(xl_idle._on_hand(self.db, OWNER, NOW)).split("上次")[0])  # noqa: SLF001

    def test_said_again_after_putting_it_off_stays(self):
        self.assertEqual(self.doing("later", first=True), "接著讀第 6 個檔")

    def test_not_tied_to_anything_stays(self):
        xl_idle.set_doing(self.db, "在看窗外", now=NOW - HOUR)
        self.assertEqual(xl_idle.current_doing(self.db)["text"], "在看窗外")


class Care(Base):
    def him(self, text, days, **kw):
        return xl_bond.add(self.db, OWNER, "him", text, now=NOW - days * DAY, **kw)

    def test_her_worries_get_their_turn(self):
        for n in range(12):
            self.him(f"他這禮拜的第 {n} 件事", 1 + n / 4)
        self.add("他肩膀抬高會痠", kind="care", days=20)
        seen = sum(any("肩膀" in x for x in xl_idle.care_lines(self.db, OWNER, NOW + h * HOUR, 5)) for h in range(200)) / 200
        self.assertGreater(seen, 0.3)     # 以前是 0：掛念永遠排在 7 天內的事後面
        self.assertLess(seen, 1)

    def test_a_near_day_is_always_there(self):
        self.him("他要去看醫生", 2, day="2026-12-10")
        for n in range(12):
            self.him(f"他這禮拜的第 {n} 件事", 1 + n / 4)
        for h in range(3):
            self.assertIn("看醫生", xl_idle.care_lines(self.db, OWNER, NOW + h * 1200, 3)[0])

    def test_the_same_day_in_chat_stays_the_same(self):
        for n in range(12):
            self.him(f"他這禮拜的第 {n} 件事", 1 + n / 4)
        got = {tuple(xl_idle.care_lines(self.db, OWNER, NOW + m * 60, 3, every=86400)) for m in range(0, 120, 20)}
        self.assertEqual(len(got), 1)


class Words(Base):
    def test_once_a_day_facts_do_not_push(self):
        lines = xl_idle.day_lines(self.db, None, NOW, spent=0.1, floor=1.0)
        self.assertEqual(lines[-1], "昨天我自己的生活用了 US$0.10；他每天至少留 US$1.00 給我")
        self.assertNotRegex("\n".join(lines), PUSH)

    def test_the_list_title_names_every_kind_in_it(self):
        self.add("看他說的紀錄片", src="extract")
        text = mylog_mcp._mind_list(self.db, OWNER, {})["content"][0]["text"]  # noqa: SLF001
        self.assertIn("【答應他的、想問他的、掛念他的、聊天提過的】\n- 聊天提過的：看他說的紀錄片", text)

    def test_the_setting_says_it_counts_when_she_wakes_too(self):
        said = settings_doc_g4.__dict__
        doc = next(v["mind_scene_max"] for v in said.values() if isinstance(v, dict) and "mind_scene_max" in v)
        self.assertIn("醒來", doc[-1])


if __name__ == "__main__":
    unittest.main()

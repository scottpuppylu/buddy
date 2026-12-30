"""她看到的事實。不叫模型、不連線。

讀過的帶著她那時寫的和網址；時間講人的說法，不給字數和紀錄編號；聊天的她看得到自己排的下一次；
找聊天原話字面找不到時，用意思再找一次，不像的不帶。"""
import datetime
import re
import sqlite3
import unittest
from unittest import mock

from tests.test_shared_read import MIN, NOW, OWNER, Base

import line_ownlife
import mylog_mcp
import social_look
import xl_idle
import xl_notes
import xl_recall_sem
import xl_shared
import xl_shelf

CLOCK = re.compile(r"\d{1,2}:\d\d")


class Times(unittest.TestCase):
    def test_when(self):
        for (d, h, m), want in {(22, 13, 7): "下午 1 點", (22, 13, 48): "下午快 2 點", (21, 23, 30): "昨天晚上 11 點半",
                                (23, 9, 12): "明天早上 9 點多", (5, 9, 0): "12/5 早上 9 點"}.items():
            self.assertEqual(xl_shared.when(datetime.datetime(2026, 12, d, h, m).timestamp(), NOW), want)

    def test_ago(self):
        for seconds, want in ((30, "剛剛"), (23 * 60, "25 分鐘前"), (3.4 * 3600, "3 小時前"), (50 * 3600, "2 天前"), (-5, "剛剛")):
            self.assertEqual(xl_shared.ago(seconds), want)

    def test_exact_time_only_in_the_clock_line(self):
        """換算提醒、排時間要準：【現在時間】還是有幾點幾分，只有一處。"""
        self.assertEqual(CLOCK.findall(xl_notes.clock(NOW)), ["15:30"])


class ReadThings(Base):
    def read(self, note="老闆說他每天凌晨三點起來揉麵，因為第一批客人是下夜班的護理師", at=NOW - 90 * MIN):
        line_ownlife.init(self.db)
        self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, note, liked, at) VALUES ('2026-12-22', "
                        "'https://example.com/bun', '巷口包子店', '網頁', ?, 1, ?)", (note, at))
        self.db.commit()

    def test_what_she_wrote_comes_with_the_title(self):
        self.read()
        line = xl_shelf.read_lines(self.db, NOW)[0]
        self.assertIn("〈巷口包子店〉", line)
        self.assertIn("凌晨三點起來揉麵", line)
        self.assertIsNone(CLOCK.search(line))

    def test_my_log_gives_the_address_not_the_record_number(self):
        self.read()
        out = self.log(query="揉麵", day="today")
        self.assertIn("https://example.com/bun", out)
        self.assertNotIn("note:", out)
        self.assertNotIn("〔", out)

    def test_how_far_without_counts(self):
        for chars, shown, cut, want in ((800, 800, 0, "整頁都讀到"), (5000, 1000, 0, "只讀到前面一小部分"),
                                        (5000, 2500, 0, "只讀到前面一半左右"), (5000, 4000, 0, "只讀到大半")):
            self.assertEqual(xl_shelf.extent({"chars": chars, "shown": shown, "cut": bool(cut)}), want)


class ChatFacts(Base):
    def test_her_next_plan_is_known_while_talking(self):
        xl_idle.set_plan(self.db, OWNER, NOW + 120 * MIN, "回來把颱風那篇寫完", NOW)
        facts = xl_idle.chat_facts(self.db, OWNER, NOW)
        self.assertIn("我自己排的下一次", facts)
        self.assertIn("下午 5 點半醒來，留給那時的話（我下午 3 點半跟他聊天的時候寫的）：「回來把颱風那篇寫完」", facts)

    def test_no_plan_no_line(self):
        self.assertNotIn("我自己排的下一次", xl_idle.chat_facts(self.db, OWNER, NOW))

    def test_facts_have_no_clock_digits(self):
        self.wake("w1", NOW - 60 * MIN, "想起那隻貓")
        self.turn("r1", NOW - 80 * MIN, "我去開會", "好")
        xl_idle.set_plan(self.db, OWNER, NOW + 120 * MIN, "", NOW)
        facts = xl_idle.chat_facts(self.db, OWNER, NOW)
        self.assertIn("想起那隻貓", facts)
        self.assertIsNone(CLOCK.search(facts), facts)


class FakeMeaning:
    """意思相近＝有同一個主題詞（測試用）；shut＝有沒有關掉。"""
    GROUPS = (("狗", "吉娃娃", "柴犬"), ("牙", "蛀"))

    def __init__(self, near=3.2, far=0.4, down=False):
        self.vecs, self.near, self.far, self.down, self.shut = {}, near, far, down, False

    def seed(self, _source, _keys):
        return 0

    def warm(self, pool):
        self.vecs.update({xl_recall_sem.digest(m["content"]): 1 for m in pool})

    def scores(self, pool, query):
        if self.down:
            return None
        words = next((g for g in self.GROUPS if any(w in query for w in g)), ())
        return {m["id"]: self.near if any(w in m["content"] for w in words) else self.far for m in pool}

    def close(self):
        self.shut = True


class SameMeaning(Base):
    def setUp(self):
        super().setUp()
        self.turn("r1", NOW - 300 * MIN, "我阿姨家那隻吉娃娃很兇", "小隻的都比較敢", stored=True)
        self.turn("r2", NOW - 200 * MIN, "中午吃牛肉麵", "有加酸菜嗎")
        self.turn("r3", NOW - 100 * MIN, "高鐵票訂好了", "那要早起欸")

    def ask(self, sem, **args):
        with mock.patch.object(mylog_mcp, "MEANING", lambda: sem):
            return self.log(**{"kind": "chat", "day": "today", **args})

    def test_dog_finds_the_chihuahua_with_both_sides(self):
        sem = FakeMeaning()
        out = self.ask(sem, query="狗")
        self.assertIn("吉娃娃很兇", out)
        self.assertIn("小隻的都比較敢", out)
        self.assertNotIn("牛肉麵", out)
        self.assertIn("沒想起來有「狗」。有點像的是這幾段", out)  # 講明不是直接想起來的
        self.assertTrue(sem.shut)  # 用完就關，不留在背景佔記憶體

    def test_nothing_alike_brings_nothing(self):
        out = self.ask(FakeMeaning(), query="火山")
        self.assertIn("沒想起來", out)
        for word in ("吉娃娃", "牛肉麵", "高鐵"):
            self.assertNotIn(word, out)

    def test_words_found_do_not_start_the_model(self):
        def never():
            raise AssertionError("字面找得到就不用語意")
        with mock.patch.object(mylog_mcp, "MEANING", never):
            self.assertIn("吉娃娃很兇", self.log(kind="chat", day="today", query="吉娃娃"))
            self.assertIn("沒想起來", self.log(kind="read", day="today", query="狗"))  # 只找聊天以外的，不啟動

    def test_words_found_bring_her_own_answer_along(self):  # 他問「幫我選一個」她回「丙」，找題目要看得到「丙」
        with mock.patch.object(mylog_mcp, "MEANING", None):
            for word in ("牛肉麵", "酸菜"):  # 找他那句、找她那句，都是同一對，只算一條
                out = self.log(kind="chat", day="today", query=word)
                self.assertIn("找到 1 條", out)
                self.assertLess(out.index("牛肉麵"), out.index("酸菜"))
                self.assertNotIn("高鐵", out)

    def test_model_down_is_the_plain_answer(self):
        out = self.ask(FakeMeaning(down=True), query="狗")
        self.assertIn("沒想起來有「狗」。聊天裡也沒有", out)


class Scrolled(unittest.TestCase):
    def test_look_line_in_words(self):
        line = social_look.look_line({"at": NOW - 26 * 3600, "ig": 12, "threads": 3, "end": "", "opened": 1, "notes": 0}, NOW)
        self.assertTrue(line.startswith("昨天下午 1 點半滑了 IG 12 則"), line)
        self.assertIsNone(CLOCK.search(line))


if __name__ == "__main__":
    unittest.main()

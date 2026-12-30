"""他和我們的事，新對話開頭整份在她眼前；之後新記的補上、改過的換掉、收起來的拿掉。全部假資料。"""
from __future__ import annotations

import unittest
from unittest import mock

from test_self_mem import OWNER, Base  # noqa: E402  # 會把 bridge 加進 sys.path

import her_name  # noqa: E402
import line_deliver  # noqa: E402
import line_memory_live  # noqa: E402
import xl_bond  # noqa: E402
import xl_front  # noqa: E402
import xl_host  # noqa: E402

DAY = 86400


class FrontBase(Base):
    def setUp(self):
        super().setUp()
        xl_host.set_option(self.db, OWNER, "ob_front_chars", "40000")  # 預設 0＝不帶
        line_memory_live.init(self.archive)
        self.rows = [self.mem("k1", "使用者對鳳梨過敏", "line/preferences", 90), self.mem("k2", f"{her_name.HER}和使用者說好下雪去合歡山", "line/agreements", 60),
                     self.mem("k3", "使用者在寫一個記帳程式", "line/technical", 40), self.mem("k4", "使用者的弟弟考上消防員", "line/shared", 2),
                     self.mem("s1", "【我自己的事】我看了一篇講貓的文章", "line/self/feed", 3)]
        self.sync()
        self.turn = 0

    def mem(self, mid, content, path, days):
        at = self.now - days * DAY
        return {"id": mid, "content": content, "path": path, "created_at": at, "updated_at": at}

    def sync(self):
        line_memory_live.sync(self.archive, self.rows, now=self.now)

    def talk(self, text="嗯嗯"):
        self.turn += 1
        return self.say(text, mid=f"m{self.turn}")

    def front(self, prompt):
        """這一輪放的那一份（整份或變了的）；沒有是空字串。"""
        return next((block for block in prompt.split("\n\n") if block.startswith((xl_front.HEAD, xl_front.MOVED))), "")


class Whole(FrontBase):
    def test_everything_about_him_is_there_once(self):
        xl_bond.add(self.db, OWNER, "him", "他換到夜班", now=self.now - DAY)
        got = self.front(self.talk())
        for text in ("他對鳳梨過敏", "我和他說好下雪去合歡山", "他在寫一個記帳程式", "他的弟弟考上消防員", "他換到夜班"):
            self.assertEqual(got.count(text), 1, text)
        self.assertNotIn("講貓的文章", got)          # 她自己的事照樣用找的
        self.assertNotIn("使用者", got)
        self.assertNotIn("豆豆", got)
        self.assertLess(got.index("記帳程式"), got.index("消防員"))  # 舊的在前

    def test_quiet_when_nothing_changed(self):
        self.talk()
        for _ in range(3):
            self.assertEqual(self.front(self.talk()), "")

    def test_same_words_every_time(self):
        """同樣的記憶排出來一字不差：前面的字不動，快取才吃得到。"""
        one, two = (xl_front.whole(xl_front.gather(self.host, self.now)[0], self.now, 40000) for _ in range(2))
        self.assertEqual(one, two)

    def test_program_page_not_repeated_but_hers_stays(self):
        self.assertNotIn("豆豆", self.talk())        # 程式排的那一頁是從同一批記憶挑的
        import xl_tidy  # noqa: PLC0415
        xl_tidy.ensure(self.archive)
        self.archive.execute("INSERT INTO tidy_core (at, text) VALUES (1, '他是夜貓子')")
        self.archive.commit()
        self.db.execute("CREATE TABLE IF NOT EXISTS owners (sender TEXT PRIMARY KEY)")
        self.db.execute("INSERT OR IGNORE INTO owners (sender) VALUES (?)", (OWNER,))
        self.db.commit()
        self.host.rotate()
        self.assertIn("他是夜貓子", self.talk())

    def test_too_much_leaves_the_longest_and_says_so(self):
        items = [{"key": f"k{i}", "part": "him", "at": 1.0, "text": "字" * (10 + i)} for i in range(10)]
        items.append({"key": "m1", "part": "pact", "at": 1.0, "text": "約" * 60})
        text = xl_front.whole(items, self.now, 150)
        self.assertIn("約" * 60, text)
        self.assertIn("字" * 10 + "\n", text)
        self.assertNotIn("字" * 19, text)
        self.assertIn("條太長的沒放進來", text)

    def test_corrected_and_ended_ones(self):
        self.archive.executescript(
            "CREATE TABLE memory_validity (version INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL, content TEXT, "
            "valid_from INTEGER NOT NULL, invalid_at INTEGER, superseded_by INTEGER, reason TEXT);"
            "INSERT INTO memory_validity VALUES (1, 'k1', 'x', 1, 2, 2, 'wrong:him');"
            "INSERT INTO memory_validity VALUES (2, 'n1', '使用者對芒果過敏', 2, NULL, NULL, NULL);"
            "INSERT INTO memory_validity VALUES (3, 'k3', 'x', 1, 2, NULL, 'wrong:him');"
            "CREATE TABLE memory_status (memory_id TEXT PRIMARY KEY, status TEXT, event_date TEXT, status_at INTEGER);"
            "INSERT INTO memory_status VALUES ('k4', 'cancelled', NULL, 1);")
        got = self.front(self.talk())
        self.assertIn("他對芒果過敏", got)
        self.assertNotIn("鳳梨", got)
        self.assertNotIn("記帳程式", got)
        self.assertIn("他的弟弟考上消防員（取消了）", got)

    def test_wake_brings_it_too_and_only_once(self):
        got = self.host.wake({"wake_id": "w1", "kind": "wake", "facts": "- 現在下午"})
        self.assertTrue(got["ok"], got)
        self.assertIn("他對鳳梨過敏", self.brain.prompts[-1])
        self.assertNotIn("他對鳳梨過敏", self.front(self.talk()))


class Moved(FrontBase):
    def test_new_changed_and_put_away(self):
        self.talk()
        self.rows = [self.mem("k5", "使用者買了腳踏車", "line/shared", 0), {**self.rows[0], "content": "使用者對鳳梨和芒果過敏"}, *self.rows[1:3], self.rows[4]]
        self.sync()
        got = self.front(self.talk())
        self.assertTrue(got.startswith(xl_front.MOVED))
        self.assertIn("・新記的：他買了腳踏車", got)
        self.assertIn("・改成：他對鳳梨和芒果過敏", got)
        self.assertIn("「他的弟弟考上消防員」", got)
        self.assertIn("收起來了", got)
        self.assertNotIn("合歡山", got)              # 沒變的不再說
        self.assertEqual(self.front(self.talk()), "")

    def test_bond_fix_says_what_it_was(self):
        old = xl_bond.add(self.db, OWNER, "him", "他在早餐店打工", now=self.now - DAY)
        self.talk()
        xl_bond.fix(self.db, OWNER, old, "他換到書店打工", now=self.now)
        got = self.front(self.talk())
        self.assertIn("・改成：他換到書店打工（原本記的是：他在早餐店打工）", got)
        self.assertNotIn("不算了", got)
        xl_bond.retract(self.db, OWNER, old, now=self.now)
        self.assertIn("・不算了、收起來了：「他換到書店打工」", self.front(self.talk()))

    def test_a_failed_turn_tells_it_again(self):
        self.brain.results = None
        with mock.patch.object(self.brain, "run", return_value={"ok": False, "error": "x", "usage": {}}) as run:
            self.host.receive({"channel": "discord", "chat": "room-1", "sender": OWNER, "message_id": "f1", "text": "在嗎"})
            self.host.process_one()
            self.assertIn("鳳梨", run.call_args_list[0].args[0]["prompt"])
        self.assertIn("鳳梨", self.front(self.talk()))

    def test_unreadable_is_not_all_gone(self):
        self.talk()
        with mock.patch.object(line_memory_live, "about_him", side_effect=RuntimeError("x")):
            self.assertEqual(self.front(self.talk()), "")
        self.assertEqual(self.front(self.talk()), "")

    def test_merged_one_is_not_announced(self):
        self.archive.executescript(
            "CREATE TABLE memory_validity (version INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL, content TEXT, "
            "valid_from INTEGER NOT NULL, invalid_at INTEGER, superseded_by INTEGER, reason TEXT);"
            "INSERT INTO memory_validity VALUES (1, 'k4', 'x', 1, 2, NULL, 'dup');")
        self.talk()
        self.rows = [m for m in self.rows if m["id"] != "k4"]
        self.sync()
        self.assertEqual(self.front(self.talk()), "")

    def test_after_compaction_and_rotation_the_whole_again(self):
        self.talk()
        self.host._compacted(next(iter(self.host._carried.live)))
        self.assertTrue(self.front(self.talk()).startswith(xl_front.HEAD))
        self.host.rotate()
        self.assertTrue(self.front(self.talk()).startswith(xl_front.HEAD))


class Kept(FrontBase):
    def test_standby_brings_nothing(self):
        with mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: True):
            lead = xl_front.lead(self.host, "s", set(), self.now, fresh=True)
            self.assertEqual((lead.text, lead.on, lead.state), ("", False, ""))

    def test_broken_falls_back_to_the_old_blocks(self):
        xl_bond.add(self.db, OWNER, "him", "他換到夜班", now=self.now - DAY)
        with mock.patch.object(xl_front, "gather", side_effect=RuntimeError("x")):
            prompt = self.talk()
        self.assertIn("豆豆", prompt)
        self.assertIn("【他】", prompt)

    def test_off_with_the_core_switch(self):
        xl_host.set_option(self.db, OWNER, "ob_core_lead", "off")
        self.assertNotIn(xl_front.HEAD, self.talk())

    def test_not_there_unless_a_length_is_set(self):
        self.assertEqual(xl_host.SETTINGS["ob_front_chars"][2], "0")
        xl_host.set_option(self.db, OWNER, "ob_front_chars", "0")
        prompt = self.talk()
        self.assertNotIn(xl_front.HEAD, prompt)
        self.assertNotIn("鳳梨", prompt)

    def test_secrets_are_covered_and_only_numbers_are_kept(self):
        key = "sk-ant-" + "api03-" + "Ab1" * 20
        self.rows.append(self.mem("k9", f"使用者的金鑰是 {key}", "line/technical", 1))
        self.sync()
        self.assertNotIn(key, self.talk())
        kept = " ".join(str(r) for r in self.db.execute("SELECT * FROM xl_carried WHERE what='front'"))
        self.assertIn("k9", kept)
        self.assertNotIn("鳳梨", kept)


class Words(unittest.TestCase):
    def test_he_and_i(self):
        for text, want in ((f"使用者跟{her_name.HER}說他累了", "他跟我說他累了"), (f"使用者叫{her_name.HER}早點睡", f"他叫{her_name.HER}早點睡"),
                           ("他在改使用者介面", "他在改使用者介面"), ("其他使用者也遇到", "其他使用者也遇到"), ("「麻糬」是他取的", "「麻糬」是他取的")):
            self.assertEqual(xl_front.words(text), want)


if __name__ == "__main__":
    unittest.main()

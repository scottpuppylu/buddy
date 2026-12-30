"""

只管聊天帶不帶；資料不刪、狀態不改，醒來清單照樣看得到。假資料、記憶體資料庫。"""
import sqlite3
import sys
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import line_inner  # noqa: E402
import line_mood  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_sort  # noqa: E402

OWNER, NOW, DAY = "u1", 1_781_000_000, 86400


class DistressAge(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        xl_mind.init(self.db)
        line_inner.init(self.db)

    def say(self, text, at=NOW):
        """以前程式照字詞記下的那種列，現在不再產生新的。"""
        self.assertTrue(xl_mind.add(self.db, OWNER, "care", "reach", f"他最近不舒服：{text}", src="distress", now=at))

    def chat(self, days):
        now = NOW + days * DAY
        core = "\n".join(line for _, line in xl_mind.core_lines(self.db, OWNER, now=now))
        scene = xl_mind.scene_block(self.db, OWNER, now=now)
        self.assertEqual("他最近" in core, "他最近" in scene)
        return scene

    def test_old_one_leaves_chat_but_stays_on_file_and_in_the_wake_list(self):
        self.say("我感冒了好難受")
        self.assertNotIn("他最近", self.chat(8))
        rows = xl_mind.active(self.db, OWNER, now=NOW + 8 * DAY)
        self.assertEqual([(r["src"], r["state"]) for r in rows], [("distress", "want")])
        self.assertIn("他最近", "\n".join(xl_idle._mind_lines(self.db, OWNER, 5, stamp=NOW + 8 * DAY)))

    # 三個還沒過期、要留著的
    def test_kept_two_days_later(self):
        self.say("我感冒了好難受")
        self.assertIn("他最近", self.chat(2))

    def test_kept_the_day_before_the_limit(self):
        self.say("我今天值班到半夜好累")
        self.assertIn("他最近", self.chat(6))

    def test_kept_when_he_said_it_again(self):
        self.say("我感冒了好難受")
        with unittest.mock.patch.object(xl_mind, "_is_standby", return_value=False):  # 她聊完又記了一次：從這次算
            turn = xl_sort.Turn(self.db, OWNER, "我感冒了好難受", "多喝水", now=NOW + 6 * DAY)
            xl_sort.store(turn, [{"k": "牽掛", "t": "他最近不舒服：我感冒了好難受", "q": "多喝水", "me": "", "who": "他", "id": "",
                                  "day": "", "how": ""}])
        self.assertIn("他最近", self.chat(9))
        self.assertEqual(len(xl_mind.active(self.db, OWNER, now=NOW + 9 * DAY)), 1)

    def test_her_own_worry_and_her_own_care_never_age_out(self):
        for kind, what in (("worry", "擔心他最近睡太少"), ("care", "他朋友搬家順不順利"), ("promise", "答應他查花蓮的車票")):
            xl_mind.add(self.db, OWNER, kind, "reach", what, src="chat", now=NOW)
        text = self.chat(60)
        for word in ("睡太少", "搬家", "車票"):
            self.assertIn(word, text)

    def test_one_she_touched_is_hers(self):
        self.say("我感冒了好難受")
        item = xl_mind.active(self.db, OWNER, now=NOW)[0]["id"]
        xl_mind.transition(self.db, OWNER, item, "want", why="我想再問他一次", src="mind_note", now=NOW + DAY)
        self.assertIn("他最近", self.chat(30))

    def test_follows_the_setting(self):
        self.say("我感冒了好難受")
        line_mood_value = "5,10,21"
        line_inner.set_setting(self.db, OWNER, "mood_quiet_days", line_mood_value)
        self.assertEqual(line_mood.quiet_days(self.db, OWNER, "中"), 10)
        self.assertIn("他最近", self.chat(8))
        self.assertNotIn("他最近", self.chat(11))

    def test_old_one_does_not_take_a_seat(self):
        self.say("我感冒了好難受")
        for n, what in enumerate(("看完那篇火星的文章", "練習畫貓", "整理相簿", "問他花蓮幾號出發", "寫這週的筆記")):
            xl_mind.add(self.db, OWNER, "want", "life", what, src="chat", now=NOW + 8 * DAY + n)
        self.assertEqual(sum(line.startswith("・") for line in self.chat(9).splitlines()), 5)


if __name__ == "__main__":
    unittest.main()

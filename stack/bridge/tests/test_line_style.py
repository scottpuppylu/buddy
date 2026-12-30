"""她自己最近的回覆：口頭禪、重複開場、問句收尾、多版扣分。不打模型。"""
import sqlite3
import unittest

import line_care
import line_style as S


REPLIES = ["蛤？我幫你罵他一頓，名字報上來。", "好啦我幫你罵他，誰那麼過分？", "哼，我幫你罵他啦，快去喝水。",
           "我幫你罵他就好，你先去睡。", "嘖，我幫你罵他。", "今天天氣不錯欸。", "去吃飯啦。", "晚安，頭髮吹乾。",
           "真的假的！", "好扯喔。"]


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_care.init(db)
    return db


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.db = database()
        for index, reply in enumerate(REPLIES):
            S.record(self.db, "u", f"第{index}句", reply, now=1000 + index)

    def test_catchphrase_found_and_user_words_excluded(self):
        profile = S.recent_profile(self.db, "u")
        self.assertIn("我幫你罵他", profile["catch"])
        S.record(self.db, "v", "我幫你罵他好不好", "我幫你罵他", now=1)
        for i in range(3):
            S.record(self.db, "v", "我幫你罵他好不好", f"好，我幫你罵他{i}", now=2 + i)
        self.assertNotIn("我幫你罵他", S.recent_profile(self.db, "v")["catch"])  # 他自己說的話不算她的口頭禪

    def test_question_budget_note_and_openers(self):
        for i, reply in enumerate(["你吃了沒？", "嗯嗯，然後呢？", "嗯嗯，今天好嗎？"]):
            S.record(self.db, "q", "x", reply, now=2000 + i)
        profile = S.recent_profile(self.db, "q")
        self.assertEqual(profile["q_recent"], 3)
        self.assertIn("嗯嗯", profile["openers"])
        note = S.turn_note(profile)
        self.assertIn("不用問句", note)
        self.assertIn("開場換一種說法", note)
        self.assertNotIn("嗯嗯", note)  # 不把口頭禪寫進提示
        self.assertEqual(S.turn_note({"catch": [], "openers": [], "q_recent": 0}), "")

    def test_interjection_openers_care_and_choice(self):
        replies = ["哼，又來了。", "哼，好啦。", "哼～隨便你。", "去喝口水啦。", "先去喝水。",
                   "是累了還是我哪句惹到你？"]
        for i, reply in enumerate(replies):
            S.record(self.db, "w", "x", reply, now=3000 + i)
        profile = S.recent_profile(self.db, "w")
        self.assertIn("哼", profile["openers"])
        self.assertEqual((profile["care"], profile["choice"]), (2, 1))
        note = S.turn_note(profile)
        self.assertIn("換一種關心方式", note)
        self.assertIn("不給選項", note)
        self.assertEqual(S.repeats("哼，記得喝水，是累了還是想睡？", profile), 3)
        self.assertEqual(S.repeats("今天那個報告最後怎麼樣了", profile), 0)

    def test_question_end_ignores_followup_line(self):
        self.assertTrue(S.question_end("你吃了沒？😏"))
        self.assertFalse(S.question_end("去吃飯。\n〔追問〕吃什麼？"))

    def test_keeps_only_recent(self):
        for i in range(S.KEEP + 5):
            S.record(self.db, "k", "x", f"第{i}則", now=i)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM reply_log WHERE sender='k'").fetchone()[0], S.KEEP)


if __name__ == "__main__":
    unittest.main()

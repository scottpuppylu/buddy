"""少提、以後可以聊、改期未定、假設句，聊天時看得到話題現況。每種情形一個例句。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import line_cooldown  # noqa: E402
import line_topics as T  # noqa: E402
import test_integ_i2_bond as I2  # noqa: E402
import xl_bond  # noqa: E402

NOW = I2.BASE


class Detect(unittest.TestCase):
    def test_less(self):
        for text, topic in (("少提考試", "考試"), ("前公司少提一點", "前公司"), ("以後少提一點前公司", "前公司"),
                            ("考試的事少提一點啦", "考試"), ("拜託少跟我提考試", "考試")):
            self.assertEqual(T.detect(text), [(topic, "less")], text)

    def test_not_less(self):
        for text in ("老師很少提考試", "我爸這幾年少提前公司了", "你可以少提醒我喝水嗎", "少提那件事", "少提考試會比較好嗎？",
                     "「少提考試」是誰說的", "少提一點", "少提供資料一點", "少說話多做事"):
            self.assertNotIn("less", [s for _, s in T.detect(text)], text)

    def test_moved_without_a_date(self):
        for text in ("露營改期了，時間還沒定", "露營延期了，日期未定", "露營改期，還沒定"):
            self.assertEqual(T.detect(text), [("露營", "later")], text)

    def test_moved_to_a_date_is_not_undated(self):
        self.assertNotIn(("露營", "later"), T.detect("露營改期到下週六"))

    def test_hypothetical_is_not_a_fact(self):
        for text in ("如果露營結束了怎麼辦", "如果露營結束了，我們去看電影", "要是下大雨，露營就結束了", "萬一考試結束了你會不會無聊",
                     "露營結束的話我會難過", "劇本裡露營結束了", "「露營結束了」是什麼意思"):
            self.assertEqual(T.detect(text), [], text)

    def test_real_statements_still_count(self):
        self.assertEqual(T.detect("考試考完了，好爽"), [("考試", "done")])
        self.assertEqual(T.detect("露營結束了"), [("露營", "done")])
        self.assertEqual(T.detect("考試考完了，如果過了就請你吃飯"), [("考試", "done")])
        self.assertEqual(T.detect("小說寫完了")[0][1], "done")
        self.assertEqual(T.detect("可以的話，考試少提一點"), [("考試", "less")])  # 客氣話，不是假設
        self.assertEqual(T.detect("別再提前公司")[0], ("前公司", "hush"))
        self.assertTrue(T.mentions("墾丁衝浪", "墾丁那次去衝浪好好玩"))


class State(I2.Base):
    def hear(self, *texts):
        for i, text in enumerate(texts):
            T.observe(self.db, I2.OWNER, text, now=NOW - 100 + i)

    def states(self):
        return dict(self.db.execute("SELECT topic, state FROM topic_state"))

    def scene(self):
        return xl_bond.scene_block(self.db, I2.OWNER, now=NOW)

    def test_less_is_one_fact_and_blocks_nothing(self):
        self.hear("少提考試")
        self.assertIn("少提", self.scene())
        self.assertIn("考試", self.scene())
        self.assertEqual(T.closed(self.db, I2.OWNER, NOW), [])
        self.assertEqual(T.blocks(self.db, I2.OWNER, "考試準備得怎樣"), "")
        gate = T.gate(self.db, I2.OWNER, "晚餐吃什麼", now=NOW)
        self.assertEqual(gate.filter("- 他下週考試"), "- 他下週考試")

    def test_talkable_again(self):
        self.hear("少提考試", "以後可以聊考試")
        self.assertEqual(self.states()["考試"], "active")
        self.assertNotIn("考試", self.scene())

    def test_hush_is_lifted_by_invitation(self):
        for text in ("前公司的事以後可以聊了", "聊聊前公司"):
            self.hear("別再提前公司", text)
            self.assertEqual(self.states()["前公司"], "active", text)

    def test_short_name_reopens_only_when_unique(self):
        self.hear("少提期中考試", "以後可以聊考試")
        self.assertEqual(self.states()["期中考試"], "active")
        self.hear("少提期中考試", "少提多益考試", "以後可以聊考試")
        self.assertEqual({self.states()[t] for t in ("期中考試", "多益考試")}, {"less"})  # 兩件：不替他選，她看得到兩件自己問

    def test_moved_then_dated(self):
        self.hear("露營改期了，時間還沒定")
        self.assertIn("露營", self.scene())
        self.assertIn("還沒定", self.scene())
        self.assertEqual(T.blocks(self.db, I2.OWNER, "露營要帶什麼"), "")
        self.hear("我好期待露營")
        self.assertEqual(self.states()["露營"], "later")
        self.hear("露營改到下週六")
        self.assertEqual(self.states()["露營"], "active")
        self.assertNotIn("露營", self.scene())

    def test_less_does_not_reopen_a_finished_topic(self):
        self.hear("考試考完了", "少提考試")
        self.assertEqual(self.states()["考試"], "done")

    def test_finished_topics_are_visible_in_chat(self):
        self.hear("考試考完了，好爽", "露營結束了", "履歷先放著")
        scene = self.scene()
        for word in ("考試", "露營", "履歷", "已經結束", "先放著"):
            self.assertIn(word, scene)

    def test_visible_lines_are_capped(self):
        names = ["期中考", "露營", "履歷", "健檢", "搬家", "報稅", "聚餐", "畫展", "游泳", "衝浪", "烤肉", "簡報"]
        for i, name in enumerate(names):
            T.observe(self.db, I2.OWNER, name + "結束了", now=NOW - 100 + i)
        block = self.scene()
        self.assertEqual(sum(n in block for n in names), T.FACT_MAX)
        self.assertIn("簡報", block)

    def test_hush_already_shown_is_not_repeated(self):
        self.db.execute("DELETE FROM topic_state") if self.states_table() else None
        self.hear("別再提前公司")
        line_cooldown.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO hush_topics VALUES ('line', ?, '前公司', ?, ?)", (I2.OWNER, NOW - 5, NOW + 9999))
        self.assertNotIn("前公司", self.scene())  # 【他說過別提的】那段已經有
        self.db.execute("DELETE FROM hush_topics")
        self.assertIn("前公司", self.scene())     # 那邊過期了，這裡接著說

    def states_table(self):
        return self.db.execute("SELECT 1 FROM sqlite_master WHERE name='topic_state'").fetchone()

    def test_reading_never_creates_the_table(self):
        self.assertEqual(self.scene(), "")
        self.assertIsNone(self.states_table())

    def test_panel_can_release(self):
        self.hear("少提考試")
        self.assertEqual(T.panel_state(self.db, I2.OWNER, NOW)[0]["state"], T.LABELS["less"])
        T.release(self.db, I2.OWNER, "考試", NOW)
        self.assertEqual(self.states()["考試"], "active")


if __name__ == "__main__":
    unittest.main()

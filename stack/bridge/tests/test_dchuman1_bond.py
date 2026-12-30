"""
暫存 DB，不打模型。只看她看得到什麼，不規定她怎麼寫。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mylog_mcp  # noqa: E402
import test_integ_i2_bond as I2  # noqa: E402
import xl_bond  # noqa: E402
import xl_mind  # noqa: E402
from test_integ_i2_bond import BASE, DAY, OWNER, STANDBY  # noqa: E402

TOOLS = {tool["name"]: tool for tool in mylog_mcp.TOOLS}


class Topics(I2.Base):
    def ask(self, what, days=1, kind="ask"):
        return xl_mind.add(self.db, OWNER, kind, "chat", what, now=BASE - days * DAY)

    def test_pushed_out_question_is_still_seen(self):
        """【我心裡掛著的事】一輪只帶 5 件、每天換一批→ 沒輪到的那天，想問他的改由這一格帶，哪天都看得到、也不重複。"""
        self.ask("他爬山那天有沒有看到雲海", days=4)
        for what in ("幫他查顯卡價格", "週末一起看電影", "把歌單整理給他", "提醒他繳電話費", "寫一張生日卡片"):
            self.ask(what, kind="promise")
        out = 0
        for day in range(30):
            now = BASE + day * 86400
            mind, scene = xl_mind.scene_block(self.db, OWNER, now=now), xl_bond.scene_block(self.db, OWNER, now=now)
            self.assertNotEqual("雲海" in mind, "雲海" in scene, day)
            if "雲海" in scene:
                out += 1
                self.assertIn(f"{4 + day} 天沒動靜", scene)
        self.assertGreater(out, 0)

    def test_not_listed_twice(self):
        self.ask("他爬山那天有沒有看到雲海")
        self.assertIn("雲海", xl_mind.scene_block(self.db, OWNER, now=BASE))
        self.assertEqual(xl_bond.scene_block(self.db, OWNER, now=BASE), "")

    def test_topics_lists_open_ones_only(self):
        first, second = self.ask("他爬山那天有沒有看到雲海"), self.ask("他室友的貓後來怎樣")
        self.ask("幫他查顯卡價格", kind="promise")
        xl_mind.transition(self.db, OWNER, first, "done", now=BASE)
        self.assertEqual([r["id"] for r in xl_bond.topics(self.db, OWNER, now=BASE)], [second])

    def test_standby_mode_and_switch_off_show_nothing(self):
        self.ask("他爬山那天有沒有看到雲海")
        self.assertEqual(len(xl_bond.topics(self.db, OWNER, now=BASE)), 1)
        STANDBY.add(OWNER)
        self.assertEqual(xl_bond.topics(self.db, OWNER, now=BASE), [])
        STANDBY.clear()
        xl_mind.set_option(self.db, OWNER, "mind_on", "off")
        self.assertEqual(xl_bond.topics(self.db, OWNER, now=BASE), [])

    def test_no_new_table(self):
        before = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        xl_bond.topics(self.db, OWNER, now=BASE)
        self.assertEqual({r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}, before)


class Fixing(I2.Base):
    def test_later_changed_is_not_told_as_her_mistake(self):
        """他換了工作：以前那句當時是對的。現場不能說成「我以為」，只說哪天記的是什麼。"""
        old = xl_bond.add(self.db, OWNER, "him", "他在書店上班", now=BASE - 20 * DAY)
        xl_bond.fix(self.db, OWNER, old, "他換到花店上班了", now=BASE)
        scene = xl_bond.scene_block(self.db, OWNER, now=BASE)
        self.assertNotIn("我以為", scene)
        self.assertIn("他換到花店上班了（11/24 記的是：他在書店上班）", scene)

    def test_her_own_words_say_which_it_was(self):
        old = xl_bond.add(self.db, OWNER, "him", "他不吃香菜", now=BASE - DAY)
        xl_bond.fix(self.db, OWNER, old, "他吃香菜，是我當初記錯", now=BASE)
        self.assertIn("是我當初記錯", xl_bond.scene_block(self.db, OWNER, now=BASE))


class ToolWords(unittest.TestCase):
    def test_ask_again_and_worth_keeping_are_mentioned(self):
        note = TOOLS["bond_note"]
        self.assertIn("可以再問", note["description"])
        self.assertIn("想留著", note["description"])
        self.assertEqual(note["inputSchema"]["required"], ["zone", "text"])  # 沒有新的必填欄
        self.assertEqual(set(note["inputSchema"]["properties"]), {"zone", "text", "he_said", "mutual", "kind", "day", "yearly", "promise"})

    def test_fix_says_both_are_fine(self):
        fix = TOOLS["bond_fix"]
        self.assertIn("後來變了", fix["inputSchema"]["properties"]["text"]["description"])
        self.assertEqual(fix["inputSchema"]["required"], ["id"])


if __name__ == "__main__":
    unittest.main()

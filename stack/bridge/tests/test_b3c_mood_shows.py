"""她記下的心情會出現在看得到的地方（桌寵動作），而且跟著事件變。0 次模型、不多推任何訊息。
Discord 表情改由她自己在回覆裡選，程式不再照心情替她按。"""
import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))

import discord_routes
import line_inner
import line_mood
import line_pet_act
import line_pet_presence as presence

NOW = 1_797_600_000.0


def database():
    db = sqlite3.connect(":memory:")
    line_inner.init(db)
    discord_routes.migrate(db)
    line_mood.init(db)
    return db


class PoseTest(unittest.TestCase):
    """桌面上做哪個動作由她選（mood_note 的 pet_pose）；她自己寫的表情照存，程式不從字去猜。"""

    def view(self, **face):
        db = database()
        self.addCleanup(db.close)
        line_mood.open_event(db, "u1", "他說了一件事", pet_face=line_mood.face(**face), now=NOW)
        return line_mood.pet_view(db, "u1", NOW + 5)["category"], line_mood.events(db, "u1")[0]["pet_face"]

    def test_her_pick_is_what_the_pet_does(self):
        self.assertEqual(self.view(pose="開心", words="笑到流淚"), ("開心", "開心｜笑到流淚"))
        self.assertEqual(self.view(pose="有點悶", words="哭笑不得")[0], "有點悶")
        self.assertEqual(self.view(pose="平靜", words="不生氣了")[0], "平靜")

    def test_no_pick_stays_still(self):
        cfg = {"mood_map": presence.LISTS["mood_map"][1].splitlines()}
        for words in ("笑到流淚", "哭笑不得", "不生氣了", "笑得很開心"):
            self.assertIsNone(presence.mood_anim(cfg, self.view(pose=None, words=words)[0]), words)
        self.assertTrue(presence.mood_anim(cfg, self.view(pose=None, words="開心")[0]))  # 她寫的剛好就是那個名字（舊的也算）

    def test_every_default_animation_has_a_pose(self):
        names = [line.partition("=")[0] for line in presence.LISTS["mood_map"][1].splitlines()]
        self.assertEqual(set(names), set(line_pet_act.MOOD_LEVEL))


class PetMovesTest(unittest.TestCase):
    CFG = {"mood_map": ["開心=跳", "有點悶=嘆氣", "翻桌=翻"]}

    def test_the_animation_follows_the_event(self):
        db = database()
        self.addCleanup(db.close)
        eid = line_mood.open_event(db, "u1", "他說下週要帶我去看海", pet_face=line_mood.face("開心", "笑得很開心"), now=NOW)
        self.assertEqual(presence.mood_anim(self.CFG, line_mood.pet_view(db, "u1", NOW + 5)["reaction"]), "跳")
        line_mood.judge(db, "u1", eid, pet_face=line_mood.face("有點悶", "有點委屈"), now=NOW + 60)
        self.assertEqual(presence.mood_anim(self.CFG, line_mood.pet_view(db, "u1", NOW + 65)["reaction"]), "嘆氣")

    def test_his_own_row_in_the_table_wins(self):  # 他在設定頁自己加的字照原字比
        self.assertEqual(presence.mood_anim(self.CFG, "翻桌"), "翻")
        self.assertIsNone(presence.mood_anim(self.CFG, "發呆"))

    def test_low_mood_moves_less(self):
        self.assertLess(line_pet_act.move_chance("有點悶"), line_pet_act.move_chance("開心"))


class ToolTest(unittest.TestCase):
    def test_tool_says_which_faces_the_pet_can_do(self):
        import mylog_mcp
        text = next(t for t in mylog_mcp.SELF_TOOLS if t["name"] == "mood_note")["inputSchema"]["properties"]["pet_pose"]["enum"]
        self.assertEqual(text, list(line_pet_act.MOOD_LEVEL))


if __name__ == "__main__":
    unittest.main()

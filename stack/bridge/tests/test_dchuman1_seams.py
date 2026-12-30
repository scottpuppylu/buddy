"""各支檔接在一起的地方。"""
import sqlite3
import time
import unittest
from unittest import mock

import discord_human
import line_pet_worker
import xl_idle


class Seams(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        xl_idle.init(self.db)

    def test_wake_sees_his_reaction_once(self):
        with mock.patch.object(discord_human, "reaction_facts", side_effect=[["他對你說的「晚安」按了 ❤️。"], []]):
            self.assertIn("按了 ❤️", xl_idle.wake_facts(self.db, "U1", time.time()))
            self.assertNotIn("他按的表情", xl_idle.wake_facts(self.db, "U1", time.time()))

    def test_wake_goes_on_without_reactions(self):
        with mock.patch.object(discord_human, "reaction_facts", side_effect=RuntimeError("x")):
            self.assertIn("現在", xl_idle.wake_facts(self.db, "U1", time.time()))

    def test_his_doing_uses_the_desk_line(self):
        with mock.patch.object(xl_idle, "gaming", return_value=False), \
                mock.patch.object(line_pet_worker, "desk_fact", return_value="他現在在電腦前。正在寫程式。"):
            self.assertEqual(xl_idle.his_doing(self.db, "U1"), "他現在在電腦前。正在寫程式")

    def test_game_comes_first_and_away_falls_back(self):
        with mock.patch.object(xl_idle, "gaming", return_value=True), \
                mock.patch.object(line_pet_worker, "desk_fact", return_value="他現在在電腦前。正在寫程式。"):
            self.assertEqual(xl_idle.his_doing(self.db, "U1"), "在玩遊戲")
        with mock.patch.object(xl_idle, "gaming", return_value=False), \
                mock.patch.object(line_pet_worker, "desk_fact", return_value=""):
            self.assertEqual(xl_idle.his_doing(self.db, "U1"), "")


if __name__ == "__main__":
    unittest.main()

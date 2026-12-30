"""從手機改設定，和電腦上一樣，每一項都能改。"""
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_locks as K  # noqa: E402
import app_pages  # noqa: E402
import line_control_page as C  # noqa: E402
import settings_doc as D  # noqa: E402


class Locks(unittest.TestCase):
    def test_every_setting_on_the_computer_can_be_changed_from_the_phone(self):
        """說明表的每一個設定、每一個動作、每一個家族：鎖住的 0 項。"""
        every = [*D.ROWS, *D.ACTIONS, *(prefix + "x" for prefix in D.FAMILIES)]
        stuck = [op for op in every if K.check(op, D.known)]
        self.assertGreater(len(every), 400)
        self.assertEqual(stuck, [])

    def test_what_used_to_be_shut_is_open(self):
        for op in ("spend_cap_claude", "spend_price_haiku", "spend_release", "authz_gate", "mirror_path", "xl_app_on", "work",
                   "pet_l_never", "ownlife_login_ig", "k_rollback", "memory_del", "ob_workdir", "persona_self_write",
                   "pet_s_titles", "ownlife_ig_dm", "discord_enabled", "selftune"):
            self.assertIsNone(K.check(op, D.known), op)

    def test_every_button_on_the_page_is_known(self):
        """頁面原始碼裡直接寫名字的 act("…")、save("…")：按了不會變成「找不到」。"""
        named = {op for op in re.findall(r'\b(?:act|save)\("([a-z][a-z0-9_]+)"', app_pages.panel()) if not op.endswith("_")}
        self.assertGreater(len(named), 30)
        self.assertEqual({op for op in named if K.check(op, D.known)} - {"memreuse_alias_yes", "memreuse_alias_no", "work"}, set())

    def test_a_name_nobody_knows(self):
        self.assertEqual(K.check("no_such_thing", D.known)[0], "not_found")

    def test_the_last_door_is_a_real_setting(self):
        self.assertIn(K.LAST_DOOR, D.ROWS)
        self.assertIn("要回電腦", K.LAST_DOOR_ASK)
        self.assertIn(K.LAST_DOOR_ASK, app_pages.panel())
        self.assertNotIn(K.LAST_DOOR_ASK, C.PAGE)   # 電腦上那頁不用問


if __name__ == "__main__":
    unittest.main()

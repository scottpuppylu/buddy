import json
import unittest
import line_menu


class DeepCardTest(unittest.TestCase):
    def test_main_menu_has_deep_button(self):
        card = json.dumps(line_menu.main_menu_card(), ensure_ascii=False)
        self.assertIn("深度研究", card)

    def test_card_disabled_only_offers_switch_on(self):
        text = json.dumps(line_menu.deep_card(False), ensure_ascii=False)
        self.assertIn("開啟深度研究", text)
        self.assertNotIn("提出研究問題", text)

    def test_card_enabled_offers_ask_and_off(self):
        text = json.dumps(line_menu.deep_card(True), ensure_ascii=False)
        self.assertIn("提出研究問題", text)
        self.assertIn("關閉深度研究", text)

    def test_postbacks_allowed(self):
        for cmd in ("/deep", "/deep on", "/deep off", "/deep ask"):
            self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + cmd), cmd)

    def test_ask_pending_prompt(self):
        self.assertIn("深度研究", line_menu.pending_prompt("deep"))


if __name__ == "__main__":
    unittest.main()

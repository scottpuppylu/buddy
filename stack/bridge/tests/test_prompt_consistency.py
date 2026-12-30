"""提示和範例要前後一致：範例本身不能用被禁的客套話、猜測句、括號動作。"""
import unittest

import line_character as C


class ConsistencyTests(unittest.TestCase):
    def test_chat_note_is_phrased_positively(self):
        self.assertNotIn("不要說", C.CHAT_NOTE)
        self.assertNotIn("辛苦了", C.CHAT_NOTE)


if __name__ == "__main__":
    unittest.main()

"""通知裡的驗證碼先遮，其他照給。手機（Kotlin 的 NoticeCodeTest）和電腦看同一份例子。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_phone  # noqa: E402

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "app" / "test" / "notice_vectors.json").read_text(encoding="utf-8"))


class Masks(unittest.TestCase):
    def test_a_code_is_hidden_and_the_rest_stays(self):
        self.assertGreaterEqual(len(VECTORS["mask"]), 3)
        for one in VECTORS["mask"]:
            with self.subTest(text=one["text"]):
                title, text, n = app_phone.mask(one["title"], one["text"])
                self.assertGreaterEqual(n, 1)
                for code in one["gone"]:
                    self.assertNotIn(code, title + text)
                for kept in one["kept"]:
                    self.assertIn(kept, title + text)
                self.assertIn(app_phone.MASKED, title + text)

    def test_orders_money_phones_dates_go_through(self):
        """很像但要放行的——訂單編號、金額、電話、日期時間、朋友提到驗證碼、取件碼。"""
        self.assertGreaterEqual(len(VECTORS["keep"]), 4)
        for one in VECTORS["keep"]:
            with self.subTest(text=one["text"]):
                self.assertEqual(app_phone.mask(one["title"], one["text"]), (one["title"], one["text"], 0))


if __name__ == "__main__":
    unittest.main()

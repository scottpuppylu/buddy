"""桌寵定時 OCR 的字會進 LINE 提示詞送到雲端模型。
送出前要過 line_guard.redact；沒有關鍵字的 4–8 碼驗證碼、sk-ant- 這類金鑰形狀都要遮；設定頁說明要講實話。
全部假字串，不截圖、不跑 OCR。"""
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_desk_screen as screen  # noqa: E402
import line_pet_presence as presence  # noqa: E402

CFG = {"sensitive": ["密碼", "驗證碼"]}
FAKE_KEY = "sk-ant-api03-" + "Q" * 40  # 假金鑰形狀


class OcrRedact(unittest.TestCase):
    def test_short_codes_masked(self):
        for code in ("1234", "123456", "12345678"):
            tidy = screen.tidy_ocr(f"Your code is {code} for login", CFG)
            self.assertNotIn(code, tidy)
            self.assertIn("Your code is", tidy)
        self.assertNotIn("483920", screen.tidy_ocr("請輸入483920完成", CFG))

    def test_key_shape_masked(self):
        tidy = screen.tidy_ocr(f"export ANTHROPIC={FAKE_KEY}", CFG)
        self.assertNotIn("QQQQ", tidy)
        self.assertNotIn("sk-ant", tidy)

    def test_known_secret_masked(self):
        import line_guard
        saved = line_guard.known_secrets
        line_guard.known_secrets = lambda: ["fake-known-secret-value-0001"]
        try:
            tidy = screen.tidy_ocr("token fake-known-secret-value-0001 here", CFG)
        finally:
            line_guard.known_secrets = saved
        self.assertNotIn("fake-known-secret-value-0001", tidy)

    def test_ordinary_words_kept(self):
        tidy = screen.tidy_ocr("螢幕1：def main(x, y) 回傳 42", CFG)
        self.assertIn("def main", tidy)
        self.assertIn("42", tidy)

    def test_setting_label_tells_the_truth(self):
        label = presence.SETTINGS["ocr_on"][0]
        self.assertNotIn("不送出去", label)
        self.assertIn("雲端", label)
        self.assertEqual(presence.SETTINGS["ocr_on"][2], "on")  # 預設值不動


if __name__ == "__main__":
    unittest.main()

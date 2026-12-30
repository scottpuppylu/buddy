"""設定頁的小毛病。改早報時間不可以順便打開早報；舊頁的「核心區退回上一版」要按得動；
桌寵各組的說明要放在對的組；新頁要顯示語音最近一次錯誤；非 ASCII 金鑰回 None 不是 500；設定頁帶基本安全標頭。"""
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_control_page  # noqa: E402
import line_schedule  # noqa: E402
import line_web_panel as P  # noqa: E402
from test_line_web_panel import act, database  # noqa: E402


class MorningTimeTests(unittest.TestCase):
    def test_new_page_time_input_sends_time_not_on(self):
        self.assertNotIn('act("morning","on "+e.target.value', line_control_page.PAGE)
        self.assertIn('act("morning","time "+e.target.value', line_control_page.PAGE)

    def test_changing_time_keeps_morning_off(self):
        db = database()
        act(db, "morning", "time 08:30")
        row = line_schedule.morning_row(db, "line", "u1")
        self.assertEqual((row["enabled"], row["at"]), (0, "08:30"))


class NewPageVoiceErrorTests(unittest.TestCase):
    def test_voice_error_is_shown(self):
        self.assertIn("V.error", line_control_page.PAGE)


class KeyAndHeaderTests(unittest.TestCase):
    def test_non_ascii_key_is_rejected_not_crashed(self):
        db = database()
        P.key_for(db, "u1")
        self.assertIsNone(P.sender_for(db, "測" * 48))

    def test_panel_headers(self):
        self.assertEqual(app.NO_STORE.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(app.NO_STORE.get("X-Frame-Options"), "DENY")
        self.assertEqual(app.NO_STORE.get("Cache-Control"), "no-store")


if __name__ == "__main__":
    unittest.main()

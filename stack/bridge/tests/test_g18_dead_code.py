"""清掉確定沒人用的死碼（搜過全專案，沒有呼叫端）。
- app.drop_dsh_session：沒有任何呼叫；
- app.voice_budget＋VOICE_MARGIN：沒有任何呼叫（語音改成點「🔊 聽語音」才送，不再算時限）；
- webui.dsh：圖表一律本機畫，沒有人讀 webui.dsh。"""
import inspect
import unittest

import app


class DeadCodeTests(unittest.TestCase):
    def test_unused_helpers_are_gone(self):
        for name in ("drop_dsh_session", "voice_budget", "VOICE_MARGIN"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(app, name))

    def test_lifespan_no_longer_hands_dsh_to_webui(self):
        self.assertNotIn("webui.dsh", inspect.getsource(app.lifespan))


if __name__ == "__main__":
    unittest.main()

"""主程式兩把鎖互等時，會收不到她和他的話。假大腦、不打模型。"""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
for folder in (BRIDGE, BRIDGE / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from tests.test_integ_i2_handoff import BASE, Base, SessionBrain  # noqa: E402


class NoStandoff(Base):
    def test_minute_beat_and_note_preparing_never_wait_for_each_other(self):
        """兩把鎖互等的順序：備便條那條在換代鎖裡問設定時，每分鐘那條已經拿著主鎖、正要記「還活著」。"""
        self.make(SessionBrain())
        rotation, host = self.host.rotation, self.host
        self.assertIs(rotation._lock, host._lock)  # 又分成兩把時在這裡就紅，不讓整套測試一起卡死
        for text in ("今天好冷", "晚點吃火鍋"):  # 有聊過，due() 才會問設定
            self.say(text)
        asking, beating, real = threading.Event(), threading.Event(), rotation.cfg

        def slow_cfg(name):
            asking.set()
            beating.wait(1)  # 修好後那條進不來，等 1 秒就往下走
            return real(name)

        def beat():
            asking.wait(5)
            with host._lock:
                beating.set()
                rotation.alive()

        rotation.cfg = slow_cfg
        threads = [threading.Thread(target=lambda: rotation.due(BASE), daemon=True), threading.Thread(target=beat, daemon=True)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(8)
        self.assertTrue(asking.is_set(), "due() 沒問到設定，這條測試沒測到東西")
        self.assertEqual([t.is_alive() for t in threads], [False, False], "兩條執行緒互等")


if __name__ == "__main__":
    unittest.main()

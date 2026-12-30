"""/health 只給三個開關和最後更新時間，不含標籤、原因、數值。"""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mood_fixtures  # noqa: E402,F401  # 副作用：測試不讀真的分泡泡範例庫

import app  # noqa: E402


class Health(unittest.TestCase):
    def test_health_survives_broken_mood(self):
        state = SimpleNamespace(workers=[], db=None, dsh=None, channels={})
        with mock.patch.object(app.line_mood, "health", side_effect=RuntimeError("broken")), \
                self.assertLogs("buddy", "WARNING") as logs:
            body = asyncio.run(app.health(SimpleNamespace(app=SimpleNamespace(state=state))))
        self.assertEqual(body["status"], "ok")
        self.assertNotIn("mood", body)
        self.assertTrue(any("health mood skipped (RuntimeError)" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()

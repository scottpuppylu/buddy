"""標成錯的記憶要查得到：正式服務用的資料庫連線型別也認得。只用假資料，不叫任何模型。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_recall as R  # noqa: E402


class LiveConnection(unittest.TestCase):
    def test_live_connection_type_is_accepted(self):
        # 正式服務的 LineContext.db 是 line_sqlite.LockedConnection（不是 sqlite3.Connection）；認不得就查不到哪些標成錯的
        with tempfile.TemporaryDirectory() as tmp:
            ctx = LC.LineContext(os.path.join(tmp, "archive.sqlite3"))
            try:
                self.assertIs(R.context_db(ctx), ctx.db)
                self.assertIsNone(R.context_db(mock.Mock()))
            finally:
                ctx.db.close()


if __name__ == "__main__":
    unittest.main()

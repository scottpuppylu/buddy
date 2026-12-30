"""xl-host 打回 bridge 叫模型的路由都拆了；收尾存檔用哪個模型（app.xl_model）。"""
from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock


BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402

OWNER = "U_owner_fake_hook"
OTHER = "U_other_fake_hook"


def run(coro):
    return asyncio.run(coro)


class HookIsGone(unittest.TestCase):
    def test_no_local_model_routes_for_xl_host(self):
        """xl-host 不再叫 bridge 幫它叫模型：送出前改寫（/xl/hook）、危機判讀（/xl/crisis）都沒有了。"""
        paths = {getattr(r, "path", "") for r in app.app.routes}
        self.assertFalse({"/xl/hook", "/xl/crisis"} & paths)


if __name__ == "__main__":
    unittest.main()

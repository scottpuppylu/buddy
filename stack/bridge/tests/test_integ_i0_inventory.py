"""本機管理網址清單，和程式比對（週檢查也跑這支）。

新增路由沒更新 agent_scope_inventory.json → 紅（決定該讀還是該擋，再跑 endpoint_inventory.py --write）。
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import agent_scope  # noqa: E402


class InventoryMatchesCode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = json.loads((BRIDGE / "agent_scope_inventory.json").read_text(encoding="utf-8"))

    def test_every_rule_port_is_listed(self):
        ports = {str(port) for port, *_ in agent_scope.RULES.values()}
        more = BRIDGE / "agent_scope_inventory_more.json"   # 外掛自己的埠，有裝才有這份
        listed = set(self.saved["services"]) | set(json.loads(more.read_text(encoding="utf-8"))["services"] if more.is_file() else ())
        self.assertEqual(ports - listed, set())

    def test_writes_are_never_read(self):
        """列得出來的服務：所有 POST 都不讀。"""
        for port, service in self.saved["services"].items():
            for row in service.get("routes") or []:
                if row["method"] != "GET":
                    self.assertNotEqual(row["verdict"], "read", (port, row))

    def test_known_admin_endpoints_blocked(self):
        rows = {(p, r["method"], r["path"]): r["verdict"]
                for p, s in self.saved["services"].items() for r in s.get("routes") or []}
        for key in (("18791", "GET", "/panel/api/state"), ("18791", "GET", "/panel/api/status"),
                    ("15950", "GET", "/outbox")):
            self.assertNotEqual(rows[key], "read", key)

    def test_read_only_pages_stay_readable(self):
        """不誤擋：健康檢查、心情照讀。圖表和語音檔的網址跟著 LINE 一起拿掉了，不該再出現。"""
        rows = {(p, r["method"], r["path"]): r["verdict"]
                for p, s in self.saved["services"].items() for r in s.get("routes") or []}
        for key in (("18791", "GET", "/health"), ("18791", "GET", "/pet/mood"), ("15950", "GET", "/health")):
            self.assertEqual(rows[key], "read", key)
        self.assertFalse({("18791", "GET", "/chart/{name}"), ("18791", "GET", "/voice/{name}")} & rows.keys())


if __name__ == "__main__":
    unittest.main()

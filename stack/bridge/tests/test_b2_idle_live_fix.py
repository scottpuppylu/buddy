"""閒時醒來的兩個舊問題，回歸測試。

1. line_idle 在醒來尾段 import dsh_service；bridge 的 venv 沒有 deepseek_harness，所以每次醒來都 ModuleNotFoundError。
   全套測試抓不到，因為 test_dsh_service 會把假的 deepseek_harness 塞進 sys.modules。這裡用乾淨的子行程驗。
2. 醒來中途出錯時 next_at 沒往後排，排程每分鐘再醒一次（每次都叫模型、花錢）。出錯要往後推 FAIL_GAP_S。
"""
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent
sys.path.insert(0, str(BRIDGE))

import line_idle  # noqa: E402
import xl_idle  # noqa: E402

CHILD = r"""
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "deepseek_harness" or name.startswith("deepseek_harness."):
            raise ModuleNotFoundError("No module named 'deepseek_harness'")
        return None
sys.meta_path.insert(0, Block())
sys.path.insert(0, sys.argv[1])
import line_idle
print(line_idle.workspace())
print("dsh_service" in sys.modules)
"""


class NoDshImport(unittest.TestCase):
    def test_workspace_works_without_deepseek_harness(self):
        env = {k: v for k, v in os.environ.items() if k != "DSH_LINE_XL_WORKSPACE"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", CHILD, str(BRIDGE)],
                             capture_output=True, text=True, encoding="utf-8", timeout=120, env=env)
        self.assertEqual(out.returncode, 0, out.stderr[-800:])
        lines = out.stdout.strip().splitlines()
        self.assertEqual(Path(lines[0]), (BRIDGE.parents[1] / "runtime" / "buddy-workspace").resolve())
        self.assertEqual(lines[1], "False")

    def test_same_folder_as_dsh_service_rule(self):  # 反例：環境變數有設就跟著走（和 dsh_service 同一條規則）
        old = os.environ.get("DSH_LINE_XL_WORKSPACE")
        os.environ["DSH_LINE_XL_WORKSPACE"] = str(BRIDGE / "somewhere-else")
        try:
            self.assertEqual(line_idle.workspace(), (BRIDGE / "somewhere-else").resolve())
        finally:
            if old is None:
                os.environ.pop("DSH_LINE_XL_WORKSPACE", None)
            else:
                os.environ["DSH_LINE_XL_WORKSPACE"] = old

    def test_source_has_no_dsh_service_import(self):
        src = (BRIDGE / "line_idle.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"(?m)^\s*(import|from)\s+dsh_service\b")


class Sched:
    def __init__(self, db):
        self.db = db


class FailPushBack(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        xl_idle.init(self.db)

    def tearDown(self):
        self.db.close()

    def test_failure_pushes_next_wake_back(self):
        xl_idle.state_set(self.db, "next_at", time.time() - 60)
        line_idle._push_back(Sched(self.db), RuntimeError("x"))
        due = float(xl_idle.state_get(self.db, "next_at"))
        self.assertGreater(due, time.time() + line_idle.FAIL_GAP_S - 30)

    def test_future_wake_is_left_alone(self):  # 反例：她自己排好的下次醒來（在未來）不動
        later = time.time() + 300
        xl_idle.state_set(self.db, "next_at", later)
        line_idle._push_back(Sched(self.db), RuntimeError("x"))
        self.assertAlmostEqual(float(xl_idle.state_get(self.db, "next_at")), later, places=3)

    def test_no_db_is_fine(self):  # 反例：排程沒有 db 時不出錯
        line_idle._push_back(Sched(None), RuntimeError("x"))

    def test_job_failure_calls_push_back(self):
        import asyncio  # noqa: PLC0415
        xl_idle.state_set(self.db, "next_at", time.time() - 60)
        original = line_idle.run_once

        async def boom(_sched, _now):
            raise ModuleNotFoundError("deepseek_harness")
        line_idle.run_once = boom
        try:
            with self.assertLogs("line_idle", level="WARNING"):
                asyncio.run(line_idle._job(Sched(self.db), time.time()))
        finally:
            line_idle.run_once = original
        self.assertGreater(float(xl_idle.state_get(self.db, "next_at")), time.time() + 600)


if __name__ == "__main__":
    unittest.main()

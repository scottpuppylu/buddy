"""「現在是不是在跑測試」只有一個判斷（testmode.under_tests），而且不靠怎麼啟動。

以前三個地方各猜各的：有的看 __main__.__spec__ 是不是 unittest，有的看 sys.argv[0] 有沒有 "unittest"。
用一支 script 包一層跑全套（unittest.main／discover）時三個都猜錯，
測試就會碰到正在用的資料。

判斷方式：這個行程有沒有載入本 repo stack/ 底下的 test_*.py（或 pytest）。正式入口從不載入測試檔。

反例：
- 正式 bridge：Line.ps1 的 `python -m uvicorn app:app --host …`（-m 跑別的模組，就算載入了 unittest.mock 也一樣）；
- watchdog：LineWatchdog.ps1 的 `pythonw -I -X utf8 xl_host.py …`（-I 直接跑檔案；這裡用 python.exe 才收得到輸出）；
- 檔名含 unittest 的正式工具（舊 guard_events 會誤判）；
- 從 repo 外面載入一個叫 test_ 開頭的函式庫模組。
要算「在測試」：`-m unittest tests.x`、`-m unittest discover -s tests -t tests`、script 包 unittest.main、直接跑 tests/test_x.py。
子行程只用系統暫存資料夾，不碰線上路徑（只算路徑、不寫檔）。"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_pet_presence  # noqa: E402
import testmode  # noqa: E402

CLEAN_ENV = {k: v for k, v in os.environ.items()
             if k not in (line_pet_presence.LOG_ENV, "GUARD_EVENTS_LOG", "PYTEST_CURRENT_TEST")}

# 正式入口的樣子：import 用到判斷的模組，印出每個地方的結果（只算路徑，不寫任何檔）
PROBE = textwrap.dedent("""
    import json, sys, tempfile, time
    sys.path.insert(0, {bridge!r})
    {extra}
    import guard_events, line_pet_presence, testmode
    print(json.dumps({{"under": testmode.under_tests(), "pet_log": line_pet_presence.default_log_path() is not None}}))
""")


def run(args, cwd):
    out = subprocess.run([sys.executable, *args], cwd=cwd, env=CLEAN_ENV, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    return out


class InProcess(unittest.TestCase):
    """在這個行程裡（不管怎麼啟動）都要判斷成測試、三個地方都照測試的方式走。子行程也跑這一組。"""

    def test_this_process_is_under_tests(self):
        self.assertTrue(testmode.under_tests())


class LaunchStyles(unittest.TestCase):
    """真的開子行程，照各種啟動方式跑。"""

    probe_text, live = PROBE, {"under": False, "pet_log": True}   # 正式入口印的、該看到的
    file, ran = Path(__file__), "Ran 1 test"                      # 子行程要跑的那一組在哪個檔、有幾題

    def this(self):
        return f"tests.{self.file.stem}.InProcess"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def probe(self, args, name="probe_entry", extra=""):
        (self.dir / f"{name}.py").write_text(self.probe_text.format(bridge=str(BRIDGE), extra=extra), encoding="utf-8")
        out = run([a.replace("{script}", str(self.dir / f"{name}.py")) for a in args], cwd=self.dir)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        return json.loads(out.stdout.strip().splitlines()[-1])

    def assertProduction(self, got):
        """這裡是暫存夾裡的替身，不是真的服務，所以不看守門紀錄檔（那個只有正式服務寫）。"""
        self.assertEqual(got, self.live)

    # ---- 反例：正式入口不能被當成測試 ----
    def test_bridge_like_uvicorn_module_start_is_production(self):
        """Line.ps1：python -m uvicorn app:app --host 127.0.0.1 --port …（這裡用同樣的 -m 形狀；還載入 unittest.mock）。"""
        got = self.probe(["-X", "utf8", "-m", "probe_entry", "app:app", "--host", "127.0.0.1"],
                         extra="import unittest, unittest.mock")
        self.assertProduction(got)

    def test_watchdog_like_isolated_script_start_is_production(self):
        """LineWatchdog.ps1：pythonw -I -X utf8 xl_host.py --owners-from-db …（-I 直接跑檔案）。"""
        self.assertProduction(self.probe(["-I", "-X", "utf8", "{script}", "--owners-from-db"]))

    def test_tool_with_unittest_in_its_name_is_production(self):
        """舊 guard_events 看 argv[0] 有沒有 unittest：這種檔名會被誤判。"""
        self.assertProduction(self.probe(["-X", "utf8", "{script}"], name="not_unittest_tool"))

    def test_test_named_library_outside_repo_is_production(self):
        """repo 外面一個 test_ 開頭的函式庫模組被載入：不算測試（只認本 repo stack/ 底下的測試檔）。"""
        (self.dir / "test_helper_lib.py").write_text("X = 1\n", encoding="utf-8")
        got = self.probe(["-X", "utf8", "{script}"], extra=f"sys.path.insert(0, {str(self.dir)!r}); import test_helper_lib")
        self.assertProduction(got)

    # ---- 正例：各種跑測試的方式都要算 ----
    def assert_suite_passes(self, args, cwd=BRIDGE):
        out = run(args, cwd)
        self.assertEqual(out.returncode, 0, out.stderr[-3000:])
        self.assertIn(self.ran, out.stderr)

    def test_dash_m_unittest(self):
        self.assert_suite_passes(["-X", "utf8", "-m", "unittest", self.this()])

    def test_dash_m_unittest_discover_like_full_suite(self):
        """run_full_suite.ps1：python -m unittest discover -s tests -t tests（測試模組是頂層的 test_x）。"""
        self.assert_suite_passes(["-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-t", "tests",
                                  "-p", self.file.name, "-k", "InProcess"])

    def test_script_wrapping_unittest(self):
        """一支 script 包一層跑 unittest.main（__main__ 不是 unittest）。"""
        wrapper = self.dir / "run_suite.py"
        wrapper.write_text(textwrap.dedent(f"""
            import sys, unittest
            sys.path.insert(0, {str(BRIDGE)!r})
            unittest.main(module=None, argv=["run_suite", {self.this()!r}])
        """), encoding="utf-8")
        self.assert_suite_passes(["-X", "utf8", str(wrapper)])

    def test_running_the_test_file_directly(self):
        self.assert_suite_passes(["-X", "utf8", str(self.file), "InProcess"])


if __name__ == "__main__":
    unittest.main()

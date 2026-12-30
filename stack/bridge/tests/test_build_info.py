"""該開的外掛沒開只警告，不擋啟動。"""
from __future__ import annotations

import json
import subprocess
import threading
import types
import unittest
from unittest import mock

import test_dsh_onebrain as tob  # 先裝好 deepseek_harness 替身

import build_info
import dsh_service
import line_care
import xl_host

GOOD = """# == @deepseek-ai/dsh-base, patched by patch.yml
- id: tool-pwsh
  disabled: !!js process.platform !== 'win32'
- id: tool-bash
  disabled: !!js process.platform === 'win32'
- id: tool-fs
- id: tool-fs-search
- id: tool-jobs
- id: tool-web
- id: tool-todo
- id: tool-goal
  disabled: true
- id: settings
  disabled: !!js '!ctx.get(''profileContext'')'
- id: windows-mcp-bridge
  disabled: false
- id: mylog-mcp
- id: ghread-mcp
- id: webread-mcp
"""


class CommitTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(build_info._COMMIT, {"value": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_read_once_then_never_calls_git(self):
        head = subprocess.run(["git", "-C", str(build_info.REPO), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        found = build_info.read_commit()
        self.assertTrue(found and head.startswith(found), found)
        with mock.patch.object(build_info.subprocess, "run", side_effect=AssertionError("git again")):
            self.assertEqual(build_info.fields(), {"commit": found})
            self.assertEqual(xl_host.Host(xl_host.EchoBrain()).health()["commit"], found)

    def test_no_git_means_no_field_and_no_error(self):
        with mock.patch.object(build_info.subprocess, "run", side_effect=FileNotFoundError("git")):
            self.assertEqual(build_info.read_commit(), "")
        self.assertEqual(build_info.fields(), {})
        self.assertNotIn("commit", xl_host.Host(xl_host.EchoBrain()).health())


class CompareTests(unittest.TestCase):
    ON = ["tool-pwsh", "tool-fs", "windows-mcp-bridge", "ghread-mcp"]
    OFF = ["tool-goal", "tool-bash"]

    def test_all_as_wanted_says_nothing(self):
        self.assertEqual(build_info.compare(build_info.dump_states(GOOD), self.ON, self.OFF), [])

    def test_off_missing_and_wrongly_on_are_named(self):
        rows = build_info.dump_states(GOOD.replace("- id: ghread-mcp\n", "")
                                      .replace("- id: tool-fs\n", "- id: tool-fs\n  disabled: true\n")
                                      .replace("- id: tool-goal\n  disabled: true\n", "- id: tool-goal\n"))
        self.assertEqual(build_info.compare(rows, self.ON, self.OFF),
                         ["tool-fs 沒開", "ghread-mcp 沒開", "tool-goal 應該關卻開著"])

    def test_state_we_cannot_read_is_not_guessed(self):
        rows = build_info.dump_states(GOOD)
        self.assertEqual(build_info.compare(rows, ["settings"], ["settings", "not-there"]), [])


class RuntimeTests(tob.Base):
    """引擎開好後背景查一次；查到不合、查不到，引擎都照常。"""

    def open_main(self, dump):
        done = threading.Event()

        def fake(*args, **kwargs):
            try:
                return dump(*args, **kwargs)
            finally:
                done.set()
        ob = self.profiles()
        lines = []
        with mock.patch.object(build_info, "dump_config", fake), mock.patch.object(dsh_service, "log", lines.append):
            runtime = dsh_service.OneBrainRuntime(ob.specs["main"], ob.group_dir("main"), ob.specs, ob.groups)
            harness = runtime.ensure()
            self.assertTrue(done.wait(5))
            for thread in threading.enumerate():
                if thread.name.startswith("onebrain-plugins"):
                    thread.join(5)
        self.addCleanup(runtime.close)
        self.assertTrue(harness.started and not harness.closed)
        self.assertTrue(runtime.status()["ready"])
        ob._runtimes["main"] = runtime
        return ob, lines

    def rows(self, *off):
        spec = self.profiles().specs["main"]
        on, closed = dsh_service.ob_rows_wanted(spec, dsh_service.own_native(spec))
        return {**{row: "on" for row in on}, **{row: "off" for row in (*closed, *off)}}

    def test_everything_on_is_quiet(self):
        ob, lines = self.open_main(lambda *a, **k: self.rows())
        self.assertEqual(ob.plugins_alert(), [])
        self.assertFalse([line for line in lines if "warning" in line])

    def test_stopped_plugin_only_warns(self):
        ob, lines = self.open_main(lambda *a, **k: self.rows("ghread-mcp"))
        self.assertEqual(ob.plugins_alert(), ["main：ghread-mcp 沒開"])
        self.assertTrue([line for line in lines if "warning" in line and "ghread-mcp" in line])

    def test_check_that_cannot_run_does_not_stop_her(self):
        def broken(*_args, **_kwargs):
            raise TimeoutError("busy PC")
        ob, lines = self.open_main(broken)
        self.assertEqual(ob.plugins_alert(), [])
        self.assertTrue([line for line in lines if "plugin check skipped" in line])

    def test_turned_off_on_purpose_is_not_an_alert(self):
        """正常反例：受限 profile 本來就關、桌面工具用環境變數關掉、設定頁沒給子代理，都不算「該開沒開」。"""
        specs = self.profiles().specs
        limited, _off = dsh_service.ob_rows_wanted(specs["limited"])
        self.assertEqual(limited, [])
        with mock.patch.dict(dsh_service.os.environ, {"DSH_LINE_WINDOWS_MCP": ""}):
            self.assertNotIn("windows-mcp-bridge", dsh_service.ob_rows_wanted(specs["main"])[0])
        on, off = dsh_service.ob_rows_wanted(specs["main"])
        self.assertFalse(set(on) & set(off))
        self.assertTrue(set(dsh_service.OB_ROWS_SUBAGENT) <= set(off))


class BridgeTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(build_info.PLUGINS, {"alert": []})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_note_keeps_the_alert_logs_once_and_clears(self):
        response = types.SimpleNamespace(json=lambda: {"ok": True, "plugins_alert": ["main：ghread-mcp 沒開"]})
        with self.assertLogs(line_care.LOG, "WARNING") as seen:
            line_care.plugins_note(response)
            line_care.plugins_note(response)
        self.assertEqual(len(seen.output), 1)
        self.assertEqual(build_info.PLUGINS["alert"], ["main：ghread-mcp 沒開"])
        line_care.plugins_note(types.SimpleNamespace(json=lambda: {"ok": True}))
        self.assertEqual(build_info.PLUGINS["alert"], [])

    def test_bad_answer_is_ignored(self):
        def bad():
            raise json.JSONDecodeError("x", "", 0)
        line_care.plugins_note(types.SimpleNamespace(json=bad))
        self.assertEqual(build_info.PLUGINS["alert"], [])


if __name__ == "__main__":
    unittest.main()

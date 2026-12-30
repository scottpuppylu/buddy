"""大腦 patch 的停用列要真的有作用，limited 的 tool-agent-team 要關。

背景：DSH 回報 `patch: entry "tool-working-directory" not found`（main、limited），
limited 另有 `"windows-mcp-bridge" not found`；寫了不存在的 id 會被靜靜忽略，看 patch 檔不算數。
limited 的 tool-agent-team 實際開著（main 有 lean_agents，limited 沒有）。

離線測試：停用列一定要在 DSH 0.2.2-rc.2 sdk profile 真的有的列裡（清單＝--dump-config 匯出的 id）。
線上測試（本機有 dsh.cmd 才跑，不打模型、不讀金鑰）：把產生的 patch 丟給 `dsh --dump-config`，
stderr 不能有 not found，工具列開關要和工具表一致。
"""
from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import test_dsh_onebrain as tob  # noqa: E402  # 先裝好 deepseek_harness 替身

import dsh_service  # noqa: E402
from build_info import dump_states  # noqa: E402  # 正式的啟動檢查用同一支解析

# `dsh --profile sdk --dump-config` 匯出的列（dsh-base＋dsh-sdk-app）。
# windows-mcp-bridge／windows-mcp-plugin 只有裝了 dsh-windows-mcp 套件的 profile（main、backup）才有。
SDK_ROWS = frozenset("""
action-cards agent agent-default-model agent-instructions agent-loop agent-team approval attachment-local
authorization bash-sandbox cli-account command-compact command-feedback command-goal commands
compaction-basic config-editor connection creation-recommendations credentials deepseek-account deepseek-auth
deepseek-llm-api-extensions deliverable-file-references file-reference-local file-upload
fs-observation-policy fs-sandbox goal goal-round-driver hmr image-offload jobs llm llm-deepseek
llm-deepseek-account llm-pi-ai llm-retry mcp-resources office-kit otel permission plan-mode plugin-manager
plugin-package-inventory-deepseek plugin-recommendations present ptc-runtime pwsh-sandbox remote-access
repeat-tool-reminder sandbox sandbox-policy schedule sdk-app-startup sdk-jsonrpc-server session
session-checkpoint-policy session-log-deepseek session-persistence-jsonl session-projection
session-projection-cache session-query-sqlite session-telemetry-otel session-title session-title-llm settings
shell-env skill skill-filesystem skill-office spill-local spill-policy storage storage-domain storage-json
subagent subagent-fork-in-process subagent-spawn-in-process subprocess system-prompt time-context
timeout-policy timer token-meter tool-agent-team tool-ask-user tool-bash tool-executor-native
tool-executor-ptc tool-fs tool-fs-search tool-goal tool-jobs tool-office tool-plugin-manager tool-pwsh
tool-result-pruner tool-schedule tool-skill tool-subagent tool-subagent-control tool-subagent-fork tool-todo
tool-web tool-workflow tools typert typert-gateway typert-loader upstream-skills user-questions web
web-deepseek-api web-fetch-http web-search-deepseek workflow-ptc working-directory workspace
workspace-dependencies
""".split())
WINDOWS_ROWS = frozenset({"windows-mcp-bridge", "windows-mcp-plugin"})


class RowsOffTests(tob.Base):
    def _specs(self):
        ob = self.profiles()
        return {**ob.specs, "backup": dsh_service.backup_profile()}, ob

    def test_idle_profile_shape(self):
        """idle＝workspace-write、她的工作資料夾、bash 關、外掛管理／排程／反問關、session 前綴 obi-。"""
        specs, ob = self._specs()
        idle = specs["idle"]
        self.assertEqual(idle.mode, "workspace-write")
        self.assertEqual(idle.session_prefix, "obi-")
        self.assertFalse(idle.limited)
        self.assertFalse(idle.windows_mcp)  # 閒時不操作他的桌面（安全底線④不打斷遊戲／不搶前景）
        off = set(dsh_service.ob_rows_off(idle))
        for row in ("tool-bash", "tool-plugin-manager", "tool-schedule", "tool-ask-user"):
            self.assertIn(row, off)
        for row in ("tool-pwsh", "tool-fs", "tool-web", "tool-office"):
            self.assertNotIn(row, off)
        self.assertEqual(dsh_service.ob_cwd(idle, ob.group_dir("main")), dsh_service.XL_WORKSPACE)
        self.assertEqual(specs["main"].mode, "workspace-write")
        self.assertEqual(dsh_service.ob_cwd(specs["main"], ob.group_dir("main")), dsh_service.XL_WORKSPACE)

    def test_every_disabled_row_exists(self):
        """停用列一定要是 DSH 真的有的列（不然 DSH 只印 not found、什麼都沒關）。"""
        specs, _ob = self._specs()
        for name, spec in specs.items():
            known = SDK_ROWS | (WINDOWS_ROWS if spec.windows_mcp and not spec.limited else frozenset())
            with self.subTest(profile=name):
                self.assertEqual(set(dsh_service.ob_rows_off(spec)) - known, set())

    def test_limited_turns_agent_team_off(self):
        specs, _ob = self._specs()
        self.assertIn("tool-agent-team", dsh_service.ob_rows_off(specs["limited"]))
        self.assertIn("tool-agent-team", dsh_service.OB_ROWS_OFF_LIMITED)

    def test_limited_turns_office_and_ask_user_off(self):
        """外人對話只准查記憶：limited 的 tool-office、tool-ask-user 也關。"""
        specs, _ob = self._specs()
        off = set(dsh_service.ob_rows_off(specs["limited"]))
        for row in ("tool-office", "tool-ask-user"):
            self.assertIn(row, off)
            self.assertIn(row, dsh_service.OB_ROWS_OFF_LIMITED)
        main_off = set(dsh_service.ob_rows_off(specs["main"]))
        self.assertNotIn("tool-office", main_off)  # 聊天的她照用
        self.assertIn("tool-ask-user", main_off)  # 聊天和醒來同一份工具；要問他就直接在話裡問

    def test_limited_tool_rows_left_on_are_memory_only(self):
        """limited 還開著的 tool-* 列＝不在停用清單裡的；只剩 DSH 內部執行器，沒有會動東西的工具。"""
        specs, _ob = self._specs()
        off = set(dsh_service.ob_rows_off(specs["limited"]))
        left = {row for row in SDK_ROWS if row.startswith("tool-") and row not in off}
        self.assertEqual(left, {"tool-executor-native", "tool-executor-ptc", "tool-result-pruner"})

    def test_limited_patch_has_no_desktop_row_at_all(self):
        """拿掉停用 windows-mcp-bridge 之後，limited 照樣沒有桌面：patch 根本不放那一列（profile 也沒裝那個套件）。"""
        specs, ob = self._specs()
        for windows_mcp in (False, True):  # profiles.json 就算把 limited 設成 windows_mcp 也一樣
            spec = dataclasses.replace(specs["limited"], windows_mcp=windows_mcp)
            with mock.patch.object(dsh_service, "windows_mcp_row", return_value="- id: windows-mcp-bridge\n"):
                text = dsh_service.build_ob_patch(spec, ob.group_dir("main"))
            self.assertNotIn("windows-mcp-bridge", text)

    def test_limited_still_has_no_shell_files_web_subagents(self):
        specs, _ob = self._specs()
        off = set(dsh_service.ob_rows_off(specs["limited"]))
        for row in ("tool-bash", "tool-pwsh", "tool-fs", "tool-fs-search", "tool-jobs", "tool-web", "tool-todo",
                    "tool-subagent", "tool-subagent-fork", "tool-subagent-control", "tool-agent-team"):
            self.assertIn(row, off)

    def test_main_tools_unchanged(self):
        """main 的工具開關不因清理改變（只拿掉不存在的那一列）。"""
        specs, _ob = self._specs()
        off = set(dsh_service.ob_rows_off(specs["main"]))
        self.assertEqual(off, {
            "tool-workflow", "tool-goal", "goal-round-driver", "tool-plugin-manager", "user-questions", "plan-mode",
            "agent-instructions", "session-title-llm", "otel", "session-telemetry-otel", "tool-skill",
            "time-context", "present", "tool-schedule", "deliverable-file-references",  # 桌面介面的說明
            "tool-subagent", "tool-subagent-fork", "tool-subagent-control", "tool-agent-team",
            "tool-bash", "tool-ask-user"})  # 和醒來同一份（她用 PowerShell；要問他就直接問）


_ROOT = next((p for p in Path(__file__).resolve().parents if (p / "runtime" / "phone").is_dir()), Path(__file__).resolve().parents[3])  # 專案資料夾
DSH_CMD = Path(os.environ.get("DSH_I0_CMD", str(_ROOT / "runtime/dsh-line/.venv/Lib/site-packages/deepseek_harness_runtime/runtime/deepseek-harness-sdk-runtime-win-x64.exe")))  # 她正式用的那份；桌面版會自己更新
LIVE_HOME = Path(os.environ.get("DSH_I0_HOME", str(_ROOT / "runtime/dsh-onebrain/main/profiles")))

# 工具表（聊天＝main 現況；limited＝別人說話用）。tool-bash 在 Windows 上由 DSH 自己用平台判斷關掉（shell 走 pwsh）。
EXPECTED = {
    "main": {"tool-pwsh": "on", "tool-bash": "off", "tool-fs": "on", "tool-fs-search": "on", "tool-jobs": "on",
             "tool-office": "on", "tool-web": "on", "tool-todo": "on", "tool-ask-user": "off",
             "tool-subagent": "off", "tool-subagent-fork": "off", "tool-subagent-control": "off",
             "tool-agent-team": "off", "tool-goal": "off", "tool-workflow": "off", "tool-skill": "off",
             "tool-schedule": "off", "tool-plugin-manager": "off", "tool-executor-ptc": "off"},
    "limited": {"tool-pwsh": "off", "tool-bash": "off", "tool-fs": "off", "tool-fs-search": "off", "tool-jobs": "off",
                "tool-web": "off", "tool-todo": "off", "tool-subagent": "off", "tool-subagent-fork": "off",
                "tool-subagent-control": "off", "tool-agent-team": "off", "tool-goal": "off", "tool-workflow": "off",
                "tool-skill": "off", "tool-schedule": "off", "tool-plugin-manager": "off",
                "tool-executor-ptc": "off",
                "tool-office": "off", "tool-ask-user": "off"},
    # 閒時會話（沒人可以回答反問：ask-user 關；外掛管理、排程關；shell 只有 pwsh）
    "idle": {"tool-pwsh": "on", "tool-bash": "off", "tool-fs": "on", "tool-fs-search": "on", "tool-jobs": "on",
             "tool-office": "on", "tool-web": "on", "tool-todo": "on", "tool-ask-user": "off",
             "tool-goal": "off", "tool-workflow": "off", "tool-skill": "off", "tool-schedule": "off",
             "tool-plugin-manager": "off", "tool-executor-ptc": "off"},
}


@unittest.skipUnless(DSH_CMD.is_file() and (LIVE_HOME / "main" / "home" / "profiles" / "sdk").is_dir(),
                     "本機沒有 DSH CLI 或大腦 profile")


class DumpConfigTests(tob.Base):
    """真的叫 DSH 匯出設定（約 1 秒／profile）。profile 資料夾先複製到暫存區，不碰線上的。"""

    def dump(self, name: str) -> tuple[dict, str]:
        ob = self.profiles()
        spec = ob.specs[name]
        home = self.tmp / f"home-{name}"
        source = LIVE_HOME / name if (LIVE_HOME / name / "home" / "profiles" / "sdk").is_dir() else LIVE_HOME / "main"
        shutil.copytree(source / "home" / "profiles" / "sdk", home / "profiles" / "sdk")  # idle 還沒部署：借 main 的
        with mock.patch.object(dsh_service, "OB_OPTIONS_FILE", self.tmp / "no-options.json"):
            patch_text = dsh_service.build_ob_patch(spec, ob.group_dir("main"), cwd=self.tmp / "work")
        patch = self.tmp / f"patch-{name}.yml"
        patch.write_text(patch_text, encoding="utf-8")
        env = {**os.environ, "DSH_HOME": str(home)}
        for key in dsh_service.OB_BLANK_KEYS:
            env[key] = ""
        done = subprocess.run(["cmd", "/c", str(DSH_CMD), "--profile", "sdk", "--patch", str(patch), "--dump-config"],
                              capture_output=True, env=env, timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = done.stdout.decode("utf-8", "replace")
        err = done.stderr.decode("utf-8", "replace")
        self.assertEqual(done.returncode, 0, err[-500:])
        return dump_states(out), err

    def test_no_entry_not_found(self):
        for name in ("main", "limited", "idle"):
            with self.subTest(profile=name):
                _rows, err = self.dump(name)
                self.assertNotIn("not found", err)

    def test_tool_rows_match_table(self):
        for name, expected in EXPECTED.items():
            rows, _err = self.dump(name)
            with self.subTest(profile=name):
                self.assertEqual({row: rows.get(row) for row in expected}, expected)


if __name__ == "__main__":
    unittest.main()

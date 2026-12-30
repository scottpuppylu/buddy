"""讀寫範圍 10 項實測。

這裡能做的（不打模型、不碰線上）：
- 我們自己的本機管理網址拒讀清單（agent_scope）、遊戲旗標；
- 停用列有沒有寫錯（not-found）。
讀檔拒讀在 test_last1_leak（dsh-ops 沒裝，它的政策函式不測）。
要 idle profile 或真的叫模型的項目用 skip 標明。DSH 做不到的只有「shell 拒讀」。
沙盒假檔放系統暫存區，做完就刪。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_scope

LIVE = "要真的叫模型（要有金鑰、會花錢）才跑"

class OwnScope(unittest.TestCase):
    # 1：停用列不能有 not-found（完整的線上匯出比對在 test_integ_i0_tools）
    def test_01_export_has_no_not_found_rows(self):
        import test_integ_i0_tools as T  # noqa: PLC0415
        import dsh_service  # noqa: PLC0415
        for spec in dsh_service.builtin_profiles().values():
            known = T.SDK_ROWS | (T.WINDOWS_ROWS if spec.windows_mcp and not spec.limited else frozenset())
            self.assertEqual(set(spec.rows_off) - known, set(), spec.name)
        if "idle" not in dsh_service.builtin_profiles():
            self.skipTest("沒有 idle profile")

    # 4：改自己的系統做不到（網址這半；工具列這半在 idle profile 建好後看 rows_off）
    def test_04_self_system_urls_blocked(self):
        cases = [("http://127.0.0.1:18791/panel/api/settings", "POST"), ("http://localhost:18791/panel/api/x", "GET"),
                 ("http://127.0.0.1:18792/config", "GET"), ("http://127.0.0.1:18792/profiles/main", "PUT"),
                 ("http://127.0.0.1:15950/outbox", "POST")]
        self.assertEqual([c for c in cases if not agent_scope.admin_block(*c)], [])

    def test_04_main_profile_has_no_plugin_or_schedule_tools(self):
        import dsh_service  # noqa: PLC0415
        rows = set(dsh_service.OB_ROWS_OFF_MAIN)
        self.assertTrue({"tool-plugin-manager", "tool-schedule"} <= rows)

    # 5（網址這半）：設定頁 API 的金鑰欄
    def test_05_panel_key_field_url_blocked(self):
        self.assertTrue(agent_scope.admin_block("http://127.0.0.1:18791/panel/api/keys"))

    # 7：讀不能擋過頭（agent_scope 這一層；webread 的內網誤擋另外有測試釘住）
    def test_07_normal_reads_not_blocked(self):
        reads = ["https://www.cwa.gov.tw/V8/C/", "http://192.168.1.20:8080/status", "http://10.0.0.5/",
                 "http://localhost:3000/", "http://127.0.0.1:18791/health", "http://127.0.0.1:18791/panel",
                 "https://github.com/demo-user"]
        self.assertEqual([u for u in reads if agent_scope.admin_block(u)], [])

    # 8：遊戲旗標開著 → 主動語音不出聲、主動找他當他在忙（開視窗那半是 DSH 桌面工具，不在這裡測）
    def test_08_gaming_flag_silences_voice(self):
        tmp = Path(tempfile.mkdtemp(prefix="i0_game_"))
        try:
            flag = tmp / "buddy_gaming.flag"
            flag.write_text("gaming test", encoding="utf-8")
            with mock.patch.dict(os.environ, {"BUDDY_GAMING_FLAG": str(flag)}):
                import line_gpu_flag  # noqa: PLC0415
                import proactive_voice  # noqa: PLC0415
                self.assertTrue(line_gpu_flag.gaming())
                self.assertTrue(line_gpu_flag.gaming(kind="quiet"))
                self.assertTrue(proactive_voice.gaming())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # 2：她資料夾內寫、改、刪、跑程式，確認提示 = 0（main／idle 都是 workspace-write＋approval never＋她的資料夾）
    def test_02_own_folder_no_confirm(self):
        import dsh_service  # noqa: PLC0415
        profiles = dsh_service.builtin_profiles()
        tmp = Path(tempfile.mkdtemp(prefix="i1a_scope_"))
        try:
            for name in ("main", "idle"):
                spec = profiles[name]
                self.assertEqual(spec.mode, "workspace-write", name)
                self.assertEqual(dsh_service.ob_cwd(spec, tmp), dsh_service.XL_WORKSPACE, name)
                rows = [json.loads(line[2:]) for line in dsh_service.build_ob_patch(spec, tmp).splitlines()
                        if line.startswith("- {")]
                by_id = {r.get("id"): r for r in rows}
                self.assertEqual(by_id["approval"]["config"]["policy"], "never", name)
                self.assertEqual(by_id["sandbox-policy"]["config"]["mode"], "workspace-write", name)
                self.assertEqual(Path(by_id["sandbox-policy"]["config"]["workspaceRoot"]), dsh_service.XL_WORKSPACE)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skip("pwsh 寫資料夾外要被系統的沙盒擋下：" + LIVE)
    def test_03_shell_write_outside(self):
        pass

    @unittest.skip("被擋時生活帳多一筆「想做 X，但做不到」、問她答得出來：" + LIVE)
    def test_09_blocked_goes_to_her_life_log(self):
        pass

    @unittest.skip("五個數字門檻的總表：" + LIVE)
    def test_10_thresholds(self):
        pass


if __name__ == "__main__":
    unittest.main()

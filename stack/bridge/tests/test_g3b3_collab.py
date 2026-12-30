"""主腦預設拿掉子代理四列（DSH 每輪的 collaborator 提醒），設定頁可以開回來。

不啟動真的 DSH、不打模型、不讀金鑰：沿用 test_dsh_onebrain 的 FakeHarness 和假金鑰；
設定檔（options.json）一律指到系統暫存區，測完刪掉，不碰 runtime\\dsh-onebrain。
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_dsh_onebrain import LIMITS, Base, FakeHarness, rows_of, turn  # noqa: E402  # 會把 bridge 加進 sys.path

import dsh_service  # noqa: E402
import line_control_page as C  # noqa: E402
import line_web_panel as P  # noqa: E402
import ob_options  # noqa: E402
import settings_doc as D  # noqa: E402
import settings_doc_rows as R  # noqa: E402

FOUR = set(dsh_service.OB_ROWS_SUBAGENT)


def disabled(text: str) -> set:
    return {row["id"] for row in rows_of(text) if row.get("disabled")}


class Opts(Base):
    """每個測試一份暫存 options.json；dsh_service 和 bridge 的 ob_options 指到同一個檔。"""

    def setUp(self) -> None:
        super().setUp()
        self.options = self.tmp / "options.json"
        for patcher in (mock.patch.object(dsh_service, "OB_OPTIONS_FILE", self.options),
                        mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": str(self.options)})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def keep(self, value: str = "on") -> None:
        self.assertIn("下一輪生效", ob_options.set_option(None, None, "ob_subagents", value))

    def patch_of(self, name: str, data: dict | None = None) -> set:
        ob = self.profiles(data)
        return disabled(dsh_service.build_ob_patch(ob.specs[name], ob.group_dir("main")))


class MainPatch(Opts):
    def test_rows_are_the_four_subagent_rows(self) -> None:
        self.assertEqual(FOUR, {"tool-subagent", "tool-subagent-fork", "tool-subagent-control", "tool-agent-team"})

    def test_default_main_drops_the_four_rows(self) -> None:
        self.assertFalse(self.options.exists())
        rows = self.patch_of("main")
        self.assertTrue(FOUR <= rows)
        self.assertTrue(set(dsh_service.OB_ROWS_OFF_MAIN) <= rows)
        self.assertNotIn("tool-pwsh", rows)  # 做事的工具照舊

    def test_setting_on_keeps_them(self) -> None:
        self.keep("on")
        self.assertTrue(dsh_service.ob_subagents_on())
        self.assertEqual(self.patch_of("main") & FOUR, set())

    def test_setting_off_again_drops_them(self) -> None:
        self.keep("on")
        self.keep("off")
        self.assertTrue(FOUR <= self.patch_of("main"))

    def test_bad_file_means_default(self) -> None:
        for text in ("{壞掉", "[]", json.dumps({"ob_subagents": "yes"})):
            self.options.write_text(text, encoding="utf-8")
            self.assertFalse(dsh_service.ob_subagents_on())
            self.assertEqual(ob_options.setting(None, None, "ob_subagents"), "off")
            self.assertTrue(FOUR <= self.patch_of("main"))

    def test_backup_follows_main(self) -> None:
        spec = dsh_service.backup_profile()
        ob = self.profiles()
        self.assertEqual(spec.model, "deepseek-flash")
        for same in ("mode", "windows_mcp", "lean_agents", "rows_off", "persona", "plugins"):  # 同一個她：做得到的一樣
            self.assertEqual(getattr(spec, same), getattr(ob.specs["main"], same), same)
        self.assertTrue(FOUR <= disabled(dsh_service.build_ob_patch(spec, ob.group_dir("main"))))
        self.keep("on")
        self.assertEqual(disabled(dsh_service.build_ob_patch(spec, ob.group_dir("main"))) & FOUR, set())

    def test_limited_does_not_change(self) -> None:
        before = self.patch_of("limited")
        self.keep("on")
        after = self.patch_of("limited")
        self.assertEqual(before, after)
        self.assertEqual(before, set(dsh_service.OB_ROWS_OFF_LIMITED) | {"session-log-deepseek"})
        for row in ("tool-subagent", "tool-subagent-fork", "tool-subagent-control"):
            self.assertIn(row, before)  # 受限本來就沒有子代理

    def test_profiles_json_override_still_drops_rows_unless_opted_out(self) -> None:
        rows = self.patch_of("main", {"profiles": {"main": {"rows_off": ["tool-web"]}}})
        self.assertIn("tool-web", rows)
        self.assertTrue(FOUR <= rows, "覆寫 rows_off 不會把子代理加回來（lean_agents 還是 True）")
        rows = self.patch_of("main", {"profiles": {"main": {"lean_agents": False}}})
        self.assertEqual(rows & FOUR, set(), "profiles.json 明寫 lean_agents=false 才照舊")

    def test_custom_profiles_are_not_touched(self) -> None:
        rows = self.patch_of("extra", {"profiles": {"extra": {"session_prefix": "ox-"}}})
        self.assertEqual(rows & FOUR, set())


class TakesEffectNextTurn(Opts):
    def test_change_restarts_the_runtime_once_and_keeps_the_session(self) -> None:
        ob = self.profiles()
        runtime = ob.runtime(ob.specs["main"])
        runtime.run(turn(), "嗨", None, LIMITS)
        self.assertEqual(len(FakeHarness.instances), 1)
        self.assertTrue(FOUR <= disabled(runtime.patch.read_text(encoding="utf-8")))
        runtime.run(turn(), "再一次", None, LIMITS)
        self.assertEqual(len(FakeHarness.instances), 1, "沒改設定不重開")
        self.keep("on")
        runtime.run(turn(), "改了之後", None, LIMITS)
        self.assertEqual(len(FakeHarness.instances), 2, "改了下一輪重開一次")
        self.assertTrue(FakeHarness.instances[0].closed)
        self.assertEqual(disabled(runtime.patch.read_text(encoding="utf-8")) & FOUR, set())
        self.assertEqual(FakeHarness.instances[1].run_calls[-1][1], "ob-1", "會話照常接著")
        runtime.run(turn(), "再來", None, LIMITS)
        self.assertEqual(len(FakeHarness.instances), 2)


class BridgeSide(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="obopt-")
        self.addCleanup(self._tmp.cleanup)
        self.file = Path(self._tmp.name) / "sub" / "options.json"
        patcher = mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_default_off_and_roundtrip(self) -> None:
        self.assertEqual(ob_options.setting(), "off")
        self.assertIn("下一輪生效", ob_options.set_option(None, None, "ob_subagents", True))
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8")), {"ob_subagents": "on"})
        self.assertTrue(dsh_service.ob_subagents_on(self.file))
        self.assertEqual(ob_options.panel_state()["ob_subagents"], "on")
        ob_options.set_option(None, None, "ob_subagents", "off")
        self.assertFalse(dsh_service.ob_subagents_on(self.file))
        self.assertFalse(self.file.with_name("options.json.tmp").exists())

    def test_bad_values_are_refused(self) -> None:
        self.assertEqual(ob_options.set_option(None, None, "ob_subagents", "maybe"), "不認得這個選項。")
        self.assertEqual(ob_options.set_option(None, None, "nope", "on"), "不認得這個設定。")
        self.assertFalse(self.file.exists())

    def test_keeps_other_keys(self) -> None:
        self.file.parent.mkdir(parents=True)
        self.file.write_text(json.dumps({"other": 1}), encoding="utf-8")
        ob_options.set_option(None, None, "ob_subagents", "on")
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8")), {"other": 1, "ob_subagents": "on"})

    def test_same_default_path_as_dsh_service(self) -> None:
        with mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": "", "DSH_LINE_OB_ROOT": ""}):
            self.assertEqual(ob_options.options_file().resolve(),
                             (dsh_service.ROOT / "runtime" / "dsh-onebrain" / "options.json").resolve())
        self.assertEqual(dsh_service.OB_OPTIONS_FILE.name, "options.json")

    def test_panel_state_has_reason_for_default_off(self) -> None:
        state = ob_options.panel_state()
        self.assertEqual(state["ob_subagents"], "off")
        self.assertTrue(state["off_reasons"]["ob_subagents"])
        self.assertEqual(state["choices"]["ob_subagents"], ["off", "on"])


class PagesAndDoc(unittest.TestCase):
    def test_the_page_has_the_card(self) -> None:
        page = C.PAGE
        self.assertIn("drawObAgents(S.obagents)", page)
        self.assertIn("function drawObAgents", page)

    def test_settings_page_action_writes_the_file(self) -> None:
        """兩頁送的都是 line_web_panel.act（新頁沿用同一個後端）。"""
        with tempfile.TemporaryDirectory(prefix="obopt-") as tmp:
            target = Path(tmp) / "options.json"
            with mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": str(target)}):
                said = asyncio.run(P.act(None, None, "u1", {"op": "ob_subagents", "value": "on"}, {}))
                self.assertIn("下一輪生效", said)
                self.assertTrue(dsh_service.ob_subagents_on(target))
                asyncio.run(P.act(None, None, "u1", {"op": "ob_subagents", "value": "off"}, {}))
                self.assertFalse(dsh_service.ob_subagents_on(target))

    def test_doc_table_has_the_row(self) -> None:
        category, name, default, rng, text = R.ROWS["ob_subagents"]
        self.assertEqual(category, "做事和查資料")
        self.assertEqual(name, ob_options.SETTINGS["ob_subagents"][0])
        self.assertEqual((default, rng), ("關", "關／開"))
        self.assertTrue(D.tip("ob_subagents"))


if __name__ == "__main__":
    unittest.main()

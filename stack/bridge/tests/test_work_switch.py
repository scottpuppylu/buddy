"""工作模式這個開關：關著，聊天和醒來都沒有能動電腦的工具，也只寫得到她自己的資料夾；開著，引擎設定一個字都不變。"""
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BRIDGE), str(BRIDGE / "tests")]
import test_dsh_service  # noqa: F401  # 先裝好 deepseek_harness 替身
import dsh_service
import mylog_mcp
import work_switch

HANDS = {"tool-bash", "tool-pwsh", "tool-jobs"}   # 會跑指令的列
BRIDGE_ROW = "- id: windows-mcp-bridge\n"


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "line.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE work_preferences (channel TEXT, sender TEXT, enabled INTEGER, changed_at REAL, PRIMARY KEY(channel, sender))")
        self.db.commit()
        here = Path(sys.executable)
        for patch in (mock.patch.object(dsh_service, "shot_guard_paths", lambda: (here, Path(dsh_service.__file__), self.path)),
                      mock.patch.object(dsh_service, "windows_mcp_row", lambda **_kw: BRIDGE_ROW),
                      mock.patch.object(dsh_service, "GHREAD", here),
                      mock.patch.dict(dsh_service._OB_KEYS, {"deepseek": "x"})):  # noqa: SLF001
            patch.start()
            self.addCleanup(patch.stop)

    def press(self, on, at, sender="U-1"):
        self.db.execute("INSERT OR REPLACE INTO work_preferences VALUES ('line', ?, ?, ?)", (sender, on, at))
        self.db.commit()

    def engine(self, name):
        """(這個 profile 現在要用的設定, 引擎會拿到的整份設定)。"""
        spec = dsh_service.wanted_spec(dsh_service.builtin_profiles()[name])
        return spec, dsh_service.build_ob_patch(spec, self.home / "normal", dsh_service.own_native(spec))

    @staticmethod
    def rows(text):
        out = []
        for line in text.splitlines():
            if line.startswith("- {"):
                row = json.loads(line[2:])
                out += row.get("insert") or [row]
        return out


class OffTests(Case):
    def test_nothing_that_moves_the_computer_in_chat_or_awake(self):
        self.press(0, 1)
        for name in ("main", "idle", "backup"):
            with self.subTest(name):
                spec, text = self.engine(name)
                rows = self.rows(text)
                self.assertEqual(HANDS - {row["id"] for row in rows if row.get("disabled")}, set())
                self.assertNotIn("windows-mcp-bridge", text)
                self.assertNotIn(dsh_service.OB_WINDOWS_MCP_PACKAGE, dsh_service.ob_native_names(spec))
                sandbox = next(row["config"] for row in rows if row["id"] == "sandbox-policy")
                self.assertEqual((sandbox["mode"], sandbox["workspaceRoot"]), ("workspace-write", str(dsh_service.XL_WORKSPACE)))
                self.assertIn("--no-computer", next(row for row in rows if row["id"] == "mylog-mcp")["config"]["args"])

    def test_what_still_works(self):
        """應該放行的：查網頁、寫自己資料夾裡的檔、讀檔、翻記憶、寫日記、改自己的設定、看 GitHub。"""
        self.press(0, 1)
        for name in ("main", "idle"):
            with self.subTest(name):
                rows = {row["id"]: row for row in self.rows(self.engine(name)[1])}
                for row in ("webread-mcp", "mylog-mcp", "ghread-mcp", "tool-fs"):
                    self.assertFalse(rows[row].get("disabled"), row)
                self.assertNotIn("tool-fs-search", rows)   # 沒寫到就是引擎原本的開著
        with mock.patch.object(mylog_mcp, "COMPUTER", False):
            names = [tool["name"] for tool in mylog_mcp._tools(self.path, "both")]  # noqa: SLF001
        for name in ("my_log", "diary", "my_settings", "reminder", "mind_note", "say_to_him"):
            self.assertIn(name, names)
        self.assertEqual(set(work_switch.TOOLS) & set(names), set())

    def test_the_two_tools_are_gone_even_when_called(self):
        for on, refused in ((False, True), (True, False)):
            with mock.patch.object(mylog_mcp, "COMPUTER", on), mock.patch.object(mylog_mcp, "_his_things", lambda *_a: {"ok": 1}):
                for name in work_switch.TOOLS:
                    reply = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}}}, self.path, "chat")
                    self.assertEqual("error" in reply, refused, name)

    def test_she_is_told_once_and_only_the_fact(self):
        self.press(0, 1)
        for name in ("main", "idle"):
            self.assertEqual(self.engine(name)[1].count(work_switch.FACT), 1)
        self.press(1, 2)
        self.assertNotIn("工作模式", self.engine("main")[1])

    def test_a_folder_he_picked_does_not_widen_it(self):
        self.press(0, 1)
        spec = dsh_service.wanted_spec(dsh_service.builtin_profiles()["main"])
        with mock.patch.object(dsh_service, "ob_workdir_choice", lambda *_a: Path.home()):
            self.assertEqual(dsh_service.ob_cwd(spec, self.home, {"normal": self.home}), dsh_service.XL_WORKSPACE)

    def test_a_profile_someone_opened_wide_is_closed_too(self):
        self.press(0, 1)
        base = dsh_service.replace(dsh_service.builtin_profiles()["main"], mode="danger-full-access", native_plugins=("some-tool",), cwd="C:\\")
        spec = dsh_service.wanted_spec(base)
        self.assertEqual((spec.mode, spec.native_plugins, spec.cwd), ("workspace-write", (), str(dsh_service.XL_WORKSPACE)))


class OnTests(Case):
    def test_not_one_word_changes(self):
        """開著＝當作沒有這個開關：設定、整份引擎設定、外掛都一樣。"""
        self.press(1, 1)
        for name in dsh_service.builtin_profiles():
            with self.subTest(name):
                on = self.engine(name)
                with mock.patch.object(dsh_service, "by_work", lambda spec: spec):
                    self.assertEqual(self.engine(name), on)
                self.assertNotIn("work", on[0].public())
                self.assertNotIn("--no-computer", on[1])
        self.assertEqual(mylog_mcp._tools(self.path, "both"), mylog_mcp._all_tools(self.path, "both"))  # noqa: SLF001

    def test_people_and_deep_look_up_are_the_same_either_way(self):
        self.press(0, 1)
        off = {name: self.engine(name) for name in ("limited", "deep")}
        self.press(1, 2)
        self.assertEqual({name: self.engine(name) for name in off}, off)


class GithubTests(unittest.TestCase):
    """看 GitHub 的小程式要自己裝：沒裝，她的說明一個字都不提；裝了原樣。"""

    def test_her_words_follow_what_is_there(self):
        files = {"addendum": dsh_service.ADDENDUM, "addendum_chat": dsh_service.CHAT_ADDENDUM, "idle": dsh_service.IDLE_ADDENDUM}
        for item, path in files.items():
            spec = dsh_service.ProfileSpec(name="main", persona=(item,))
            with mock.patch.object(dsh_service, "GHREAD", Path(__file__)):
                there = dsh_service.PersonaPlugin().sections(spec, Path())[0][1]
            with mock.patch.object(dsh_service, "GHREAD", Path("no-ghread.exe")):
                gone = dsh_service.PersonaPlugin().sections(spec, Path())[0][1]
            self.assertEqual(there, dsh_service.her_name.in_file(path.read_text(encoding="utf-8")).strip(), item)
            self.assertRegex(there, "GitHub|gh_")
            self.assertNotRegex(gone, "GitHub|gh_|git_log", item)
            self.assertGreater(len(gone), len(there) * 0.9, item)


class ReadTests(Case):
    def setUp(self):
        super().setUp()
        service = mock.patch.object(work_switch.testmode, "is_service", return_value=True)
        service.start()
        self.addCleanup(service.stop)

    def test_an_exam_engine_nobody_pressed_can_work(self):
        with mock.patch.object(work_switch.testmode, "is_service", return_value=False):
            self.assertTrue(work_switch.on_at(self.path))
            self.assertTrue(work_switch.on_at(self.home / "none.sqlite3"))
            self.press(0, 1)
            self.assertFalse(work_switch.on_at(self.path))

    def test_last_press_wins_and_never_pressed_is_off(self):
        self.assertFalse(work_switch.on_at(self.path))
        self.press(1, 5)
        self.assertTrue(work_switch.on_at(self.path))
        self.press(0, 3, "U-OLD")
        self.assertTrue(work_switch.on_at(self.path))
        self.press(0, 6)
        self.assertFalse(work_switch.on_at(self.path))
        self.assertFalse(work_switch.on_at(self.home / "none.sqlite3"))

    def test_a_busy_database_keeps_what_was_read_last(self):
        self.press(1, 1)
        self.assertTrue(work_switch.on_at(self.path))
        with mock.patch.object(work_switch.sqlite3, "connect", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs(work_switch.LOG, "WARNING"):
            self.assertTrue(work_switch.on_at(self.path))
            self.assertFalse(work_switch.on_at(Path(__file__)))


class WhenTests(Case):
    """關掉：下一則就換，不等背景開好、不等她丟在背景的程式。打開：照換模型那條路，先用原本的回。"""

    def runtime(self):
        rt = dsh_service.OneBrainRuntime(dsh_service.builtin_profiles()["main"], self.home / "normal")
        rt._harness = types.SimpleNamespace(client=None)  # noqa: SLF001
        rt._switch(now=True)  # noqa: SLF001
        return rt

    def test_off_is_next_message_on_is_in_the_background(self):
        self.press(1, 1)
        rt = self.runtime()
        self.assertTrue(rt.spec.work)
        self.press(0, 2)
        with mock.patch.object(rt, "_job_holds", return_value=True):
            rt._switch()  # noqa: SLF001
        self.assertFalse(rt.spec.work)
        self.press(1, 3)
        rt._switch()  # noqa: SLF001
        self.assertFalse(rt.spec.work)
        rt._switch(now=True)  # noqa: SLF001
        self.assertTrue(rt.spec.work)


if __name__ == "__main__":
    unittest.main()

"""
dsh-pet 本身的碎碎念固定關；
只停自己的 PID；四種情境（離線）；子程式一律隱藏視窗；
逐項對照腳本（stack/evals/g3d_live_values.py）在沙盒上能抓到「值變了」。
不連模型、不連 dsh-pet、不碰螢幕、不碰正式 DB。"""
import ast
import asyncio
import copy
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
EVALS = BRIDGE.parent / "evals"
if str(EVALS) not in sys.path:
    sys.path.insert(0, str(EVALS))

import app  # noqa: E402
import line_inner  # noqa: E402
import line_pet  # noqa: E402
import line_pet_n1conf as C  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_pet_worker as W  # noqa: E402
import line_reachout  # noqa: E402
import settings_doc_rows  # noqa: E402
import test_pet_n1conf as TN  # noqa: E402
import test_pet_worker as TW  # noqa: E402

NOON = TW.NOON


def run(coro):
    return asyncio.run(coro)


def ready(**settings):
    """tick 過一次、他在電腦前。"""
    rt, model, desk, clock = TW.runtime()
    for name, value in settings.items():
        P.set_option(rt.db, "owner", name, value)
    run(rt.tick())
    rt.tracker.state, rt.tracker.reason, rt.tracker.idle = "active", "input", 60
    return rt, model


class D1DefaultsFollowLive(unittest.TestCase):
    """這四個預設都是「開」（pause_sec 預設 8），新安裝也一樣。"""
    LIVE = {"autostart": "on", "titles": "on", "bubble_pause": "on", "bubble_reachout": "on", "pause_sec": "8"}

    def test_code_defaults_equal_live(self):
        for name, value in self.LIVE.items():
            self.assertEqual(P.SETTINGS[name][2], value, name)

    def test_doc_rows_say_on(self):
        for name, value in self.LIVE.items():
            want = {"on": "開", "off": "關"}.get(value, value)
            self.assertEqual(settings_doc_rows.ROWS["pet_s_" + name][2], want, name)

    def test_both_panels_list_them(self):
        import line_web_panel
        grouped = {name for _title, options, _lists in line_web_panel.PET_GROUPS for name in options}
        for name in self.LIVE:
            self.assertIn(name, grouped, name)

    # test_fresh_install_bubble_waits_while_typing 已刪：打字中不擋她說話。
    def test_fresh_install_reachout_off_stops_bubble(self):
        rt, model = ready()
        rt.db.execute("DELETE FROM inner_settings WHERE name='pet_bubble_reachout'")  # 沒存＝預設開
        line_reachout.set_option(rt.db, "owner", "reachout", "off")
        self.assertEqual(run(rt.show_bubble("owner", "嗨")), "off")  # 他關了「主動找你」：泡泡也停（他的選擇）
        self.assertNotIn("broadcast", rt.client.names())
        self.assertEqual(model["write"], 0)

    def test_reachout_off_but_bubble_kept_when_he_says_so(self):
        rt, _ = ready(bubble_reachout="off")
        line_reachout.set_option(rt.db, "owner", "reachout", "off")
        self.assertEqual(run(rt.show_bubble("owner", "嗨")), "shown")

    def test_autostart_tries_once_per_boot(self):
        rt, _, _, _ = TW.runtime()
        rt.db.execute("DELETE FROM inner_settings WHERE name='pet_autostart'")
        starts = []
        rt.starter = lambda: starts.append(1)
        run(rt.tick())
        run(rt.tick())
        self.assertEqual(starts, [1])


class D2AutoMurmur(unittest.TestCase):
    """
    他自己在右鍵選單點的「碎碎念」照講（走大腦）。"""

    def test_auto_murmur_says_nothing_without_model(self):
        rt, model = ready()
        self.assertEqual(run(app.pet_answer(rt, "随便说一句日常碎碎念，不超过20字")), "")
        self.assertEqual(model["write"], 0)

    def test_user_clicked_murmur_not_gated(self):
        rt, model = ready()
        rt.tracker.reason = "fullscreen"
        run(rt.on_tool(W.MURMUR))
        self.assertEqual(model["write"], 1)  # 他自己點的照講
        self.assertIn(("broadcast", "嗨，忙完了？"), [c[:2] for c in rt.client.calls])

    def test_standby_mode_tool_never_calls_model(self):
        rt, model = ready()
        rt.standby = lambda sender: True
        run(rt.on_tool(W.MURMUR))
        self.assertEqual(model["write"], 0)


class D2N1WhisperPinnedOff(unittest.TestCase):
    """dsh-pet 本身的碎碎念（pets[*].whisperEnabled）固定關；本來就關的話平常不會多寫一次（不會讓桌寵重開）。"""

    def test_body_pins_off(self):
        main = copy.deepcopy(TN.MAIN)
        main["pets"][0]["whisperEnabled"] = True
        self.assertIs(C.body(main, {})["pets"][0]["whisperEnabled"], False)
        self.assertIs(main["pets"][0]["whisperEnabled"], True)  # 原本那份不動

    def test_changes_flag_only_when_on(self):
        self.assertEqual(C.changes(TN.MAIN, {}), [])
        main = copy.deepcopy(TN.MAIN)
        main["pets"][0]["whisperEnabled"] = True
        self.assertEqual(C.changes(main, {}), ["whisperEnabled"])
        del main["pets"][0]["whisperEnabled"]
        self.assertEqual(C.changes(main, {}), [])  # 沒有這個欄位＝dsh-pet 當關

    def test_sync_turns_it_back_off(self):
        main = copy.deepcopy(TN.MAIN)
        main["pets"][0]["whisperEnabled"] = True
        rt, _, clock, _ = TN.runtime(main)
        diff = TN.Sync.settle(self, rt, clock)
        self.assertEqual(diff, ["whisperEnabled"])
        self.assertIs(rt.client.main["pets"][0]["whisperEnabled"], False)

    def test_live_like_config_writes_nothing(self):
        rt, _, clock, _ = TN.runtime()
        self.assertEqual(TN.Sync.settle(self, rt, clock), [])
        self.assertEqual(rt.client.saves, [])


class D9OwnPidOnly(unittest.TestCase):
    def test_stop_skips_pid_that_is_not_our_pet(self):
        with mock.patch.object(line_pet, "_pid", return_value=4242), \
                mock.patch.object(line_pet, "_is_pet", return_value=False), \
                mock.patch.object(line_pet.subprocess, "run") as kill:
            self.assertIn("沒有開", line_pet.stop())
        kill.assert_not_called()

    def test_stop_kills_only_recorded_pid_hidden(self):
        with mock.patch.object(line_pet, "_pid", return_value=4242), \
                mock.patch.object(line_pet, "_is_pet", return_value=True), \
                mock.patch.object(line_pet.subprocess, "run") as kill, \
                mock.patch.object(line_pet, "PID_FILE", Path(__file__).with_name("no_such_pet.pid")):
            line_pet.stop()
        args, kwargs = kill.call_args
        self.assertEqual(args[0], ["taskkill", "/PID", "4242", "/T", "/F"])
        self.assertTrue(kwargs["creationflags"] & line_pet.CREATE_NO_WINDOW)

    def test_pet_ps1_stops_own_pid_only(self):
        script = (BRIDGE.parents[1] / "Pet.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("ProcessName -eq 'dsh-pet'", script)
        self.assertIn("taskkill.exe /PID $own.Id", script)
        self.assertNotIn("/IM", script)  # 不照名字整批殺
        self.assertNotIn("Stop-Process -Name", script)


class AC12Presence(unittest.TestCase):
    """離線部分：鎖螢幕、離開 20 分鐘、看全螢幕影片、只用手機傳 LINE。"""

    def state(self, seen, last_line=None, **settings):
        rt, _, desk, clock = TW.runtime()
        for name, value in settings.items():
            P.set_option(rt.db, "owner", name, value)
        desk["seen"] = seen
        rt.last_line = lambda sender: last_line
        run(rt.tick())
        return rt

    def seen(self, **over):
        base = {"idle": 0, "app": TW.SECRET_APP, "title": "", "locked": False, "saver": False, "fullscreen": False}
        base.update(over)
        return base

    def test_locked_is_away_and_no_bubble(self):
        rt = self.state(self.seen(locked=True))
        self.assertEqual(rt.tracker.state, "away")
        self.assertEqual(run(rt.show_bubble("owner", "嗨")), "held")  # 不在電腦前：收著等他回來

    def test_away_20_minutes(self):
        rt = self.state(self.seen(idle=20 * 60))
        self.assertEqual(rt.tracker.state, "away")

    def test_fullscreen_video_no_bubble(self):
        rt = self.state(self.seen(fullscreen=True, app="vlc.exe"))
        self.assertEqual(rt.tracker.reason, "fullscreen")
        rt.tracker.state = "active"
        self.assertEqual(P.quiet_reason(rt.tracker, rt.cfg()), "game")  # 全螢幕＝不打斷
        self.assertEqual(run(rt.show_bubble("owner", "嗨")), "held")

    def test_phone_only_counts_as_away(self):
        rt = self.state(self.seen(idle=6 * 60), last_line=NOON - 60)
        self.assertEqual(rt.tracker.state, "away")


class AC15NoWindows(unittest.TestCase):
    """讀程式碼部分：桌寵和桌面感知的每個子程式都帶 CREATE_NO_WINDOW（開設定窗口是他自己點的，例外）。"""
    FILES = sorted(BRIDGE.glob("line_pet*.py")) + sorted(BRIDGE.glob("line_desk_*.py"))
    CALLS = {"Popen", "run", "call", "check_call", "check_output"}

    def test_every_subprocess_hidden(self):
        found = 0
        for path in self.FILES:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in self.CALLS and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "subprocess"):
                    continue
                found += 1
                flags = [k for k in node.keywords if k.arg == "creationflags"]
                self.assertTrue(flags, f"{path.name}:{node.lineno}")
                self.assertIn("CREATE_NO_WINDOW", ast.unparse(flags[0].value), f"{path.name}:{node.lineno}")
        self.assertGreaterEqual(found, 5)

    def test_no_shell_or_system(self):
        for path in self.FILES:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("os.system(", text, path.name)
            self.assertNotIn("shell=True", text, path.name)


if __name__ == "__main__":
    unittest.main()

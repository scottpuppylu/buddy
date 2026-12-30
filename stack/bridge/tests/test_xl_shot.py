"""大腦截圖（windows-mcp 的 Screenshot／Snapshot）前先過桌寵看螢幕那套敏感視窗檢查。

不截真的螢幕、不連 DSH、不打線上埠、不花錢：畫面用假的視窗清單，windows-mcp 用系統暫存區的假 MCP 程式，
設定用系統暫存區的 DB。正例（該擋的擋）、反例（不該擋的照轉）都有。"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import os
import queue
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import test_dsh_service  # noqa: E402,F401  # 先裝 deepseek_harness 假樁、設定檔指到暫存區，再載 dsh_service
import dsh_service  # noqa: E402
import line_desk_screen  # noqa: E402
import line_inner  # noqa: E402
import line_pet_presence as presence  # noqa: E402
import settings_doc_rows  # noqa: E402
import xl_host  # noqa: E402
import xl_shot  # noqa: E402

OWNER = "Uowner0001"
CLEAN = [("explorer.exe", "文件"), ("code.exe", "main.py - 編輯器")]


def call(name, args=None, msg_id=7):
    return {"jsonrpc": "2.0", "id": msg_id, "method": "tools/call", "params": {"name": name, "arguments": args or {}}}


def fake_screen(visible, fail=False):
    """假的 line_desk_screen：一個螢幕，看得到的視窗＝visible；判斷規則用真的 screen_blocked。"""
    def monitors():
        if fail:
            raise OSError("no display")
        return [{"index": 1, "left": 0, "top": 0, "width": 100, "height": 100}]
    return SimpleNamespace(monitors=monitors, windows_on=lambda mon: list(visible),
                           screen_blocked=line_desk_screen.screen_blocked)


def check(visible, front=("", ""), background=(), cfg=None, fail=False):
    return xl_shot.blocked(cfg or xl_shot.default_cfg(), screen=fake_screen(visible, fail),
                           front=lambda: front, others=lambda: list(background))


class Blocked(unittest.TestCase):
    """正例：該擋的。"""

    def test_name_only_app_on_screen(self):
        self.assertEqual(check([("line.exe", "LINE")]), "name_only")
        self.assertEqual(check(CLEAN, front=("1password.exe", "1Password")), "name_only")

    def test_incognito_window(self):
        self.assertEqual(check([("msedge.exe", "新索引標籤 - [InPrivate] - Microsoft Edge")]), "incognito")
        self.assertEqual(check([("chrome.exe", "新分頁 - Google Chrome (無痕)")]), "incognito")

    def test_sensitive_title(self):
        self.assertEqual(check([("chrome.exe", "網路銀行 - 登入")]), "sensitive")
        self.assertEqual(check([("chrome.exe", "Sign in - Google Accounts")]), "sensitive")

    def test_never_list_from_the_desk_settings(self):
        cfg = dict(xl_shot.default_cfg(), never=["game.exe"])
        self.assertEqual(check([("game.exe", "我的遊戲")], cfg=cfg), "never")

    def test_background_windows_that_the_window_list_would_name(self):
        """沒被看到、但 windows-mcp 的視窗清單文字會列出來的：無痕、敏感字、不要提到的程式 → 也擋。"""
        self.assertEqual(check(CLEAN, background=[("msedge.exe", "InPrivate - Edge")]), "incognito")
        self.assertEqual(check(CLEAN, background=[("chrome.exe", "密碼重設")]), "sensitive")
        cfg = dict(xl_shot.default_cfg(), never=["secret.exe"])
        self.assertEqual(check(CLEAN, background=[("secret.exe", "x")], cfg=cfg), "never")

    def test_any_error_means_do_not_capture(self):
        self.assertEqual(check(CLEAN, fail=True), "error")
        boom = mock.Mock(side_effect=OSError("access denied"))
        self.assertEqual(xl_shot.blocked(xl_shot.default_cfg(), screen=fake_screen(CLEAN), front=boom,
                                         others=list), "error")


class Allowed(unittest.TestCase):
    """反例：不該擋的。"""

    def test_ordinary_windows(self):
        self.assertIsNone(check(CLEAN, front=("code.exe", "main.py - 編輯器")))

    def test_name_only_app_in_the_background_does_not_block(self):
        """LINE 縮在背景：截圖看不到它，不擋（不然 LINE 開著就永遠截不了）。"""
        self.assertIsNone(check(CLEAN, background=[("line.exe", "LINE"), ("outlook.exe", "收件匣")]))

    def test_empty_sensitive_lines_are_ignored(self):
        cfg = dict(xl_shot.default_cfg(), sensitive=["", "銀行"])
        self.assertIsNone(check(CLEAN, cfg=cfg))

    def test_custom_lists_replace_the_defaults(self):
        cfg = {"never": [], "name_only": [], "sensitive": []}
        self.assertIsNone(check([("line.exe", "LINE")], cfg=cfg))


class NeedsCheck(unittest.TestCase):
    def test_screenshot_always_and_other_tools_never(self):
        for mode in xl_shot.MODES:
            self.assertTrue(xl_shot.needs_check("Screenshot", {}, mode))
            for other in ("Click", "Type", "Scroll", "Clipboard", None):
                self.assertFalse(xl_shot.needs_check(other, {"use_vision": True}, mode))

    def test_snapshot_all_checks_every_time(self):
        self.assertTrue(xl_shot.needs_check("Snapshot", {}, "all"))
        self.assertTrue(xl_shot.needs_check("Snapshot", None, "all"))

    def test_snapshot_vision_only_when_an_image_is_asked_for(self):
        self.assertFalse(xl_shot.needs_check("Snapshot", {}, "vision"))
        self.assertFalse(xl_shot.needs_check("Snapshot", {"use_vision": False, "use_dom": True}, "vision"))
        self.assertFalse(xl_shot.needs_check("Snapshot", {"use_vision": "false"}, "vision"))
        self.assertTrue(xl_shot.needs_check("Snapshot", {"use_vision": True}, "vision"))
        self.assertTrue(xl_shot.needs_check("Snapshot", {"use_vision": "true"}, "vision"))
        self.assertTrue(xl_shot.needs_check("Snapshot", {"save_path": "C:/x.png"}, "vision"))


class GuardTests(unittest.TestCase):
    def guard(self, why=None, mode="all"):
        self.checked = []

        def fake_check(cfg):
            self.checked.append(cfg)
            return why
        return xl_shot.Guard("unused.sqlite3", load_fn=lambda path: (xl_shot.default_cfg(), mode), check=fake_check)

    def test_blocked_screenshot_is_answered_locally_with_one_sentence(self):
        fwd, local = self.guard("sensitive").decide(call("Screenshot", msg_id=42))
        self.assertIsNone(fwd)
        self.assertEqual(len(local), 1)
        self.assertEqual(local[0]["id"], 42)
        result = local[0]["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"], [{"type": "text", "text": xl_shot.REFUSAL}])

    def test_refusal_is_one_sentence_and_names_no_window_or_reason_code(self):
        text = xl_shot.REFUSAL
        self.assertEqual(text.count("。"), 1)
        self.assertTrue(text.endswith("。"))
        self.assertLessEqual(len(text), 120)
        for code in ("never", "name_only", "incognito", "sensitive", "error"):
            self.assertNotIn(code, text)

    def test_allowed_screenshot_goes_through_unchanged(self):
        msg = call("Screenshot")
        fwd, local = self.guard(None).decide(msg)
        self.assertIs(fwd, msg)
        self.assertEqual(local, [])
        self.assertEqual(len(self.checked), 1)

    def test_other_tools_and_protocol_messages_are_never_checked(self):
        guard = self.guard("sensitive")
        for msg in (call("Click", {"loc": [1, 2]}), {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "result": {}}, "text", 5):
            self.assertIs(guard.decide(msg)[0], msg)
        self.assertEqual(self.checked, [])

    def test_snapshot_without_an_image_passes_in_vision_mode_but_not_in_all_mode(self):
        self.assertIsNotNone(self.guard("incognito", mode="vision").decide(call("Snapshot", {"use_vision": False}))[0])
        self.assertIsNone(self.guard("incognito", mode="all").decide(call("Snapshot", {"use_vision": False}))[0])
        self.assertIsNone(self.guard("incognito", mode="vision").decide(call("Snapshot", {"use_vision": True}))[0])

    def test_batch_forwards_the_rest_and_answers_the_blocked_one(self):
        fwd, local = self.guard("never").decide([call("Click", msg_id=1), call("Screenshot", msg_id=2)])
        self.assertEqual([m["id"] for m in fwd], [1])
        self.assertEqual([r["id"] for r in local], [2])
        fwd, local = self.guard("never").decide([call("Screenshot", msg_id=3)])
        self.assertIsNone(fwd)

    def test_lines_that_are_not_json_are_forwarded_as_is(self):
        guard = self.guard("sensitive")
        for raw in (b"not json\n", b"{broken\n", b"\n", b"   \r\n"):
            self.assertEqual(xl_shot.handle_line(guard, raw), (raw, []))

    def test_forwarded_line_keeps_its_exact_bytes(self):
        raw = json.dumps(call("Click"), ensure_ascii=False).encode("utf-8") + b"\n"
        self.assertEqual(xl_shot.handle_line(self.guard("sensitive"), raw), (raw, []))

    def test_blocked_line_is_answered_and_not_forwarded(self):
        fwd, out = xl_shot.handle_line(self.guard("incognito"), json.dumps(call("Screenshot", msg_id="a1")).encode() + b"\n")
        self.assertIsNone(fwd)
        self.assertEqual(json.loads(out[0])["id"], "a1")
        self.assertTrue(out[0].endswith(b"\n"))


class KiFix021(unittest.TestCase):
    """WaitFor／Scrape(use_dom) 也檢查；7×7 抽樣；背景只給名稱程式的標題遮掉；擋／放落檔。"""

    def test_waitfor_always_and_scrape_only_when_it_reads_the_browser_tab(self):
        for mode in xl_shot.MODES:
            self.assertTrue(xl_shot.needs_check("WaitFor", {"condition": "text_exists", "text": "x"}, mode))
            self.assertTrue(xl_shot.needs_check("Scrape", {"url": "https://a", "use_dom": True}, mode))
            self.assertTrue(xl_shot.needs_check("Scrape", {"url": "https://a", "use_dom": "true"}, mode))
            self.assertFalse(xl_shot.needs_check("Scrape", {"url": "https://a"}, mode))  # 只抓網址：不是畫面
        guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "all"), check=lambda cfg: "name_only")
        self.assertIsNone(guard.decide(call("WaitFor", {"condition": "text_exists", "text": "x"}))[0])

    def small_window_screen(self):
        """100×100 的螢幕，(35..45, 35..45) 有一個小 LINE 視窗，其他地方是編輯器。"""
        def peek(x, y):
            return ("line.exe", "LINE") if 33 <= x <= 47 and 33 <= y <= 47 else ("code.exe", "main.py")
        mon = {"index": 1, "left": 0, "top": 0, "width": 100, "height": 100}
        return mon, peek

    def test_small_window_between_the_old_five_points_is_seen(self):
        mon, peek = self.small_window_screen()
        self.assertNotIn(("line.exe", "LINE"), line_desk_screen.windows_on(mon, peek=peek))  # 舊的 5 點抽不到
        self.assertIn(("line.exe", "LINE"), xl_shot.windows_grid(mon, peek))
        screen = SimpleNamespace(monitors=lambda: [mon], window_at=peek, windows_on=line_desk_screen.windows_on,
                                 screen_blocked=line_desk_screen.screen_blocked)
        self.assertEqual(xl_shot.blocked(xl_shot.default_cfg(), screen=screen, front=lambda: ("", ""),
                                         others=lambda: []), "name_only")

    def test_background_name_only_titles_are_masked_in_the_text_that_comes_back(self):
        cfg = xl_shot.default_cfg()
        others = [("outlook.exe", "週五簡報通知 - 收件匣 - Outlook"), ("line.exe", "LINE"), ("code.exe", "main.py")]
        titles = xl_shot.name_only_titles(cfg, others=lambda: others)
        self.assertEqual([t for t, _label in titles], ["週五簡報通知 - 收件匣 - Outlook"])  # LINE 本身就是程式名
        guard = xl_shot.Guard(None, load_fn=lambda p: (cfg, "all"), check=lambda c: None, titles=lambda c: titles)
        self.assertIsNotNone(guard.decide(call("Snapshot", msg_id=5))[0])
        answer = {"jsonrpc": "2.0", "id": 5, "result": {"content": [
            {"type": "text", "text": "Windows:\n- Outlook: 週五簡報通知 - 收件匣 - Outlook (minimized)"}]}}
        out = guard.outgoing(json.dumps(answer, ensure_ascii=False).encode("utf-8") + b"\n")
        self.assertNotIn("簡報", out.decode("utf-8"))
        self.assertIn("（outlook 視窗）", out.decode("utf-8"))
        self.assertTrue(out.endswith(b"\n"))
        other = json.dumps({"jsonrpc": "2.0", "id": 6, "result": {"x": "週五簡報通知"}}).encode() + b"\n"
        self.assertEqual(guard.outgoing(other), other)  # 別的呼叫的回應不動
        self.assertIsNotNone(guard.decide(call("Screenshot", msg_id=8))[0])
        self.assertNotIn(8, guard.pending)  # 截圖是圖片，不用記遮字

    def test_block_and_allow_are_written_to_a_jsonl_without_titles(self):
        with tempfile.TemporaryDirectory(prefix="xlshot_events_") as folder:
            path = Path(folder) / "events.jsonl"
            reasons = iter(["sensitive", None])
            guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "vision"),
                                  check=lambda cfg: next(reasons), titles=lambda cfg: [("網路銀行 - 登入", "（x 視窗）")],
                                  log_path=path, clock=lambda: 1700000000.0)
            guard.decide(call("Screenshot", msg_id=1))
            guard.decide(call("Snapshot", {"use_vision": False}, msg_id=2))  # vision 模式不用檢查
            guard.decide(call("WaitFor", {"condition": "text_exists", "text": "x"}, msg_id=3))
            guard.decide(call("Click", msg_id=4))  # 不是看畫面的工具：不記
            rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["tool"], r["result"], r["reason"], r["masked"]) for r in rows],
                         [("Screenshot", "block", "sensitive", 0), ("Snapshot", "allow", "not_checked", 0),
                          ("WaitFor", "allow", "clean", 1)])
        self.assertEqual(set(rows[0]), {"at", "tool", "result", "reason", "masked"})
        self.assertNotIn("銀行", json.dumps(rows, ensure_ascii=False))

    def test_log_failure_never_stops_the_guard(self):
        with tempfile.NamedTemporaryFile(prefix="xlshot_notdir_", delete=False) as handle:
            blocker = Path(handle.name)
        self.addCleanup(blocker.unlink)
        guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "all"), check=lambda cfg: "incognito",
                              log_path=blocker / "events.jsonl")  # 上一層是檔案：寫不進去
        with self.assertLogs("xl_shot", "WARNING"):
            self.assertIsNone(guard.decide(call("Screenshot"))[0])

    def test_default_log_is_under_runtime_by_month(self):
        with mock.patch.dict(os.environ, {"XL_SHOT_LOG": ""}):
            path = xl_shot.events_path(1700000000.0)
        self.assertEqual(path.parent, xl_shot.ROOT / "runtime" / "xl-shot")
        self.assertRegex(path.name, r"^events-\d{6}\.jsonl$")
        self.assertIn("events_path", inspect.getsource(xl_shot.main))  # 正式起動時有開紀錄


class KiFix021NoOverblock(unittest.TestCase):
    """貼近邊界、不該擋／不該遮的正常動作。"""

    def test_scrape_that_only_fetches_the_url_is_not_checked(self):
        for value in (False, "false", "0", "", None, "no", "off"):
            for mode in xl_shot.MODES:
                self.assertFalse(xl_shot.needs_check("Scrape", {"url": "https://a", "use_dom": value}, mode), value)
        self.assertFalse(xl_shot.needs_check("Scrape", None, "all"))  # 參數壞掉也不當成讀畫面

    def test_line_window_just_off_the_monitor_is_not_seen(self):
        def peek(x, y):  # LINE 在 100×100 螢幕右邊外面一點點（另一個螢幕），這個螢幕只有編輯器
            return ("line.exe", "LINE") if x >= 100 else ("code.exe", "main.py")
        mon = {"index": 1, "left": 0, "top": 0, "width": 100, "height": 100}
        self.assertEqual(xl_shot.windows_grid(mon, peek), [("code.exe", "main.py")])
        screen = SimpleNamespace(monitors=lambda: [mon], window_at=peek, windows_on=line_desk_screen.windows_on,
                                 screen_blocked=line_desk_screen.screen_blocked)
        self.assertIsNone(xl_shot.blocked(xl_shot.default_cfg(), screen=screen, front=lambda: ("code.exe", "main.py"),
                                          others=lambda: []))

    def test_titles_of_ordinary_programs_are_not_masked(self):
        cfg = xl_shot.default_cfg()
        others = [("code.exe", "簡報準備.md - VS Code"), ("chrome.exe", "LINE 官方部落格 - Chrome"),
                  ("line.exe", "LINE"), ("line.exe", "  ")]
        self.assertEqual(xl_shot.name_only_titles(cfg, others=lambda: others), [])  # 沒有要遮的
        guard = xl_shot.Guard(None, load_fn=lambda p: (cfg, "all"), check=lambda c: None,
                              titles=lambda c: xl_shot.name_only_titles(c, others=lambda: others))
        self.assertIsNotNone(guard.decide(call("Snapshot", msg_id=9))[0])  # 放行
        answer = {"jsonrpc": "2.0", "id": 9, "result": {"content": [
            {"type": "text", "text": "Windows:\n- VS Code: 簡報準備.md - VS Code\n- Chrome: LINE 官方部落格 - Chrome"}]}}
        raw = json.dumps(answer, ensure_ascii=False).encode("utf-8") + b"\n"
        self.assertEqual(guard.outgoing(raw), raw)  # 一般程式的標題、文字裡提到 LINE 都不動

    def test_reading_tools_that_are_not_about_the_screen_pass_untouched(self):
        guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "all"), check=lambda c: "sensitive")
        for name in ("Click", "Type", "Scroll", "Shortcut", "App", "Powershell"):
            self.assertIsNotNone(guard.decide(call(name))[0], name)  # 就算畫面上有敏感視窗，不看畫面的動作照放

class Settings(unittest.TestCase):
    """名單和桌寵設定頁同一份（pet_*），Snapshot 模式在大腦設定頁；唯讀讀 DB、讀不到用最保守的。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlshot_")
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "line.sqlite3")

    def make_db(self, owner=True, **values):
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
        if owner:
            db.execute("INSERT INTO owners VALUES ('line', ?)", (OWNER,))
        line_inner.init(db)
        for name, value in values.items():
            line_inner.set_setting(db, OWNER, name, value)
        db.commit()
        db.close()

    def digest(self):
        return hashlib.sha256(Path(self.path).read_bytes()).hexdigest()

    def test_missing_db_uses_defaults_and_all(self):
        cfg, mode = xl_shot.load(os.path.join(self.tmp.name, "nope.sqlite3"))
        self.assertEqual((cfg, mode), (xl_shot.default_cfg(), "all"))
        self.assertEqual(xl_shot.load(None), (xl_shot.default_cfg(), "all"))

    def test_defaults_match_the_desk_settings(self):
        cfg = xl_shot.default_cfg()
        self.assertIn("line.exe", cfg["name_only"])
        self.assertIn("1password.exe", cfg["name_only"])
        self.assertIn("password", cfg["sensitive"])
        self.assertEqual(cfg["never"], [])
        self.assertEqual(set(cfg), {"never", "name_only", "sensitive"})
        self.assertEqual(cfg["sensitive"], [x.strip().lower() for x in presence.LISTS["sensitive"][1].splitlines()
                                            if x.strip()])

    def test_desk_lists_and_snapshot_mode_are_read_from_the_db(self):
        self.make_db(pet_never="Game.EXE\n\n", pet_name_only="", pet_sensitive="薪資 \n", xl_shot_snapshot="vision")
        before = self.digest()
        cfg, mode = xl_shot.load(self.path)
        self.assertEqual(cfg, {"never": ["game.exe"], "name_only": [], "sensitive": ["薪資"]})
        self.assertEqual(mode, "vision")
        self.assertEqual(self.digest(), before)  # 唯讀：一個位元組都沒改

    def test_unknown_mode_falls_back_to_all(self):
        self.make_db(xl_shot_snapshot="none")
        self.assertEqual(xl_shot.load(self.path)[1], "all")

    def test_no_owner_or_broken_db_uses_defaults(self):
        self.make_db(owner=False, pet_sensitive="")
        with mock.patch("schedule_host.owner", return_value=None):
            self.assertEqual(xl_shot.load(self.path), (xl_shot.default_cfg(), "all"))
        Path(self.path).write_bytes(b"this is not sqlite" * 10)
        self.assertEqual(xl_shot.load(self.path), (xl_shot.default_cfg(), "all"))

    def test_db_without_the_settings_table_is_not_written_to(self):
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
        db.execute("INSERT INTO owners VALUES ('line', ?)", (OWNER,))
        db.commit()
        db.close()
        before = self.digest()
        self.assertEqual(xl_shot.load(self.path), (xl_shot.default_cfg(), "all"))
        self.assertEqual(self.digest(), before)

    def test_setting_is_on_the_panel_and_in_the_doc_table(self):
        self.assertEqual(xl_host.SETTINGS[xl_shot.SETTING][1:], (xl_shot.MODES, "all"))
        self.assertIn(xl_shot.SETTING, xl_host.HINTS)
        row = settings_doc_rows.ROWS[xl_shot.SETTING]
        self.assertEqual(row[2], "all")
        self.assertLessEqual(len(row[4]), 120)
        self.assertIn(xl_shot.SETTING, xl_host.panel_state(sqlite3.connect(":memory:"), OWNER)["choices"])


class Row(unittest.TestCase):
    """DSH 的 windows-mcp 那一列：只有大腦（one-brain）走轉接；另一組設定（dsh-line）那列不變；缺東西就拿掉截圖工具。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlshot_row_")
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.exe, self.python, self.db = base / "windows-mcp.exe", base / "py thon's" / "python.exe", base / "line.sqlite3"
        self.python.parent.mkdir()
        for path in (self.exe, self.python, self.db):
            path.write_text("")
        self.env = {"DSH_LINE_WINDOWS_MCP": str(self.exe), "XL_SHOT_PYTHON": str(self.python),
                    "XL_SHOT_DB": str(self.db)}

    def row(self, **kw):
        with mock.patch.dict(os.environ, self.env):
            return dsh_service.windows_mcp_row(**kw)

    def test_plain_row_is_unchanged(self):
        row = self.row()
        self.assertIn(f"command: '{self.exe}'", row)
        self.assertIn('args: [ serve, --exclude-tools, "App,PowerShell,FileSystem" ]', row)
        self.assertNotIn("xl_shot", row)

    def test_guarded_row_runs_the_proxy_in_front_of_windows_mcp(self):
        row = self.row(shot_guard=True)
        quoted = str(self.python).replace("'", "''")
        self.assertIn(f"command: '{quoted}'", row)
        script = str(Path(dsh_service.__file__).resolve().with_name("xl_shot.py"))
        self.assertIn(f"'{script}'", row)
        self.assertIn(f"'--db', '{self.db}', '--', '{self.exe}', 'serve', '--exclude-tools', "
                      "'App,PowerShell,FileSystem' ]", row)
        self.assertNotIn("Screenshot", row)
        self.assertIn("id: windows-mcp-bridge", row)

    def test_missing_python_or_db_drops_the_screenshot_tools(self):
        for missing in ("XL_SHOT_PYTHON", "XL_SHOT_DB"):
            self.env[missing] = str(Path(self.tmp.name) / "gone")
            row = self.row(shot_guard=True)
            self.assertIn(f"command: '{self.exe}'", row)
            self.assertIn('"App,PowerShell,FileSystem,Screenshot,Snapshot"', row)
            self.setUp()

    def test_only_the_one_brain_patch_asks_for_the_guard(self):
        self.assertIn("windows_mcp_row(shot_guard=True, round_file=ob_round_file(spec, group_dir))", inspect.getsource(dsh_service.build_ob_patch))


FAKE_MCP = textwrap.dedent('''
    import json, sys
    log = open(sys.argv[1], "a", encoding="utf-8")
    for line in sys.stdin:
        log.write(line); log.flush()
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and "id" in msg and "method" in msg:
            name = (msg.get("params") or {}).get("name", msg["method"])
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"echo": name}}), flush=True)
''')


class Proxy(unittest.TestCase):
    """整條轉接：假的 windows-mcp（系統暫存區、隱藏視窗）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlshot_proxy_")
        self.addCleanup(self.tmp.cleanup)
        self.fake = Path(self.tmp.name) / "fake_mcp.py"
        self.fake.write_text(FAKE_MCP, encoding="utf-8")
        self.log = Path(self.tmp.name) / "child.log"

    def lines(self, *msgs):
        return b"".join(m if isinstance(m, bytes) else json.dumps(m).encode() + b"\n" for m in msgs)

    def test_blocked_call_never_reaches_windows_mcp(self):
        guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "all"), check=lambda cfg: "incognito")
        out = io.BytesIO()
        stdin = io.BytesIO(self.lines({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                                      call("Click", msg_id=2), call("Screenshot", msg_id=3), b"garbage\n",
                                      call("Snapshot", {"use_vision": True}, msg_id=4)))
        code = xl_shot.run([sys.executable, "-I", str(self.fake), str(self.log)], None, stdin=stdin, stdout=out,
                           guard=guard)
        self.assertEqual(code, 0)
        replies = {r["id"]: r["result"] for r in map(json.loads, out.getvalue().splitlines())}
        self.assertEqual(replies[1], {"echo": "initialize"})
        self.assertEqual(replies[2], {"echo": "Click"})
        self.assertEqual(replies[3]["content"][0]["text"], xl_shot.REFUSAL)
        self.assertEqual(replies[4]["content"][0]["text"], xl_shot.REFUSAL)
        seen = self.log.read_text(encoding="utf-8")
        self.assertNotIn("Screenshot", seen)
        self.assertNotIn("Snapshot", seen)
        self.assertIn("garbage", seen)  # 看不懂的照轉

    def test_allowed_screenshot_reaches_windows_mcp(self):
        guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "all"), check=lambda cfg: None)
        out = io.BytesIO()
        xl_shot.run([sys.executable, "-I", str(self.fake), str(self.log)], None,
                    stdin=io.BytesIO(self.lines(call("Screenshot", msg_id=9))), stdout=out, guard=guard)
        self.assertEqual(json.loads(out.getvalue())["result"], {"echo": "Screenshot"})

    def test_script_runs_hidden_as_its_own_process(self):
        """真的用 python xl_shot.py --db … -- <假 windows-mcp> 起來（沒有截圖呼叫，所以不碰真螢幕）。"""
        flags = 0x08000000 if os.name == "nt" else 0
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(Path(xl_shot.__file__)), "--db", str(Path(self.tmp.name) / "no.sqlite3"),
             "--", sys.executable, "-I", str(self.fake), str(self.log)],
            input=self.lines({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, call("Click", msg_id=2)),
            capture_output=True, timeout=60, creationflags=flags, cwd=self.tmp.name,
            env=dict(os.environ, XL_SHOT_HANDSHAKE=str(Path(self.tmp.name) / "hs.json")))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        ids = sorted(json.loads(x)["id"] for x in proc.stdout.splitlines())
        self.assertEqual(ids, [1, 2])

    def test_usage_without_separator(self):
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(xl_shot.main(["--db", "x"]), 2)


SLOW_MCP = textwrap.dedent('''
    import json, sys, time
    time.sleep(float(sys.argv[1]))
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" in msg:
            result = {"tools": [{"name": sys.argv[2]}]} if msg["method"] == "tools/list" else {"echo": msg["method"]}
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
''')


class SlowStart(unittest.TestCase):
    """windows-mcp 開很慢時，DSH 的 initialize／tools/list 用上次記的先回，不卡她的引擎。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlshot_slow_")
        self.addCleanup(self.tmp.cleanup)
        self.fake = Path(self.tmp.name) / "slow_mcp.py"
        self.fake.write_text(SLOW_MCP, encoding="utf-8")
        self.store = Path(self.tmp.name) / "hs.json"

    def command(self, delay, tool="Click"):
        return [sys.executable, "-I", str(self.fake), str(delay), tool]

    def go(self, delay, tool="Click", child="same"):
        """回 [(秒, 訊息)]。child 固定，代表同一版 windows-mcp（假程式的延遲和工具名只是模擬狀況）。"""
        start, got = time.monotonic(), []

        class Out:
            def write(self, data):
                got.extend((time.monotonic() - start, json.loads(x)) for x in data.splitlines())

            def flush(self):
                pass

        msgs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, call("Click", msg_id=2)]
        xl_shot.run(self.command(delay, tool), None, stdin=io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in msgs)),
                    stdout=Out(), guard=xl_shot.Guard(None), handshake=xl_shot.Handshake(self.store, [child]))
        return got

    def test_second_start_answers_before_windows_mcp_is_up(self):
        first = self.go(0)
        self.assertEqual([m["id"] for _, m in first], [0, 1, 2])
        second = self.go(3)
        self.assertEqual([m["id"] for _, m in second], [0, 1, 2])  # 各回一次，不重複
        self.assertEqual([m["result"] for _, m in second[:2]], [m["result"] for _, m in first[:2]])
        self.assertLess(second[1][0], 2)
        self.assertGreaterEqual(second[2][0], 2.5)  # 真的動手的呼叫等 windows-mcp 開好

    def test_changed_tool_list_is_announced_and_remembered(self):
        self.go(0)
        got = self.go(0, tool="Type")
        self.assertIn("notifications/tools/list_changed", [m.get("method") for _, m in got])
        again = self.go(0, tool="Type")
        self.assertEqual(again[1][1]["result"], {"tools": [{"name": "Type"}]})
        self.assertNotIn("method", [k for _, m in again for k in m])

    def test_other_version_or_broken_file_waits_as_before(self):
        self.go(0)
        for prepare in (lambda: None, lambda: self.store.write_text("{broken", encoding="utf-8")):
            prepare()
            got = self.go(1, child="new version")
            self.assertEqual([m["id"] for _, m in got], [0, 1, 2])
            self.assertGreaterEqual(got[0][0], 0.9)

    def test_errors_and_other_calls_are_not_remembered(self):
        shake = xl_shot.Handshake(self.store, ["x"])
        self.assertIsNone(shake.incoming(json.dumps(call("Click", msg_id=5)).encode()))
        self.assertIsNone(shake.incoming(b'{"jsonrpc":"2.0","id":6,"method":"tools/list"}'))
        bad = b'{"jsonrpc":"2.0","id":6,"error":{"code":-1,"message":"no"}}'
        self.assertEqual(shake.outgoing(bad), bad)
        self.assertFalse(self.store.exists())


class Line:
    """假的引擎：一行一行送，可以中途停一下（真的 stdin 也是這樣）；收到的回答依 id 記。"""

    def __init__(self):
        self.queue, self.got = queue.Queue(), []

    def readline(self):
        return self.queue.get(timeout=30)

    def send(self, msg):
        self.queue.put(json.dumps(msg).encode() + b"\n" if msg else b"")

    def write(self, data):
        self.got.extend(json.loads(x) for x in data.splitlines())

    def flush(self):
        pass

    def answer(self, msg_id, wait=20):
        until = time.monotonic() + wait
        while time.monotonic() < until:
            for msg in list(self.got):
                if msg.get("id") == msg_id:
                    return msg
            time.sleep(0.02)
        raise AssertionError(f"no answer for {msg_id}: {self.got}")


class OnlyWhenUsed(unittest.TestCase):
    """windows-mcp 真的叫到工具才開，閒了關，結果和一直開著一樣。"""

    setUp, command = SlowStart.setUp, SlowStart.command
    META = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}
    HELLO = [{"jsonrpc": "2.0", "id": "probe-1", "method": "server/discover", "params": META},
             {"jsonrpc": "2.0", "id": "listen:0", "method": "subscriptions/listen",
              "params": {**META, "notifications": {"toolsListChanged": True}}},
             {"jsonrpc": "2.0", "id": 0, "method": "tools/list", "params": META}]

    def engine(self, delay=0, tool="Click", guard=None, idle=1000, command=None):
        """起一個轉接，回 (假引擎, 每次開的行程)。測試結束會關掉。"""
        line, opened = Line(), []

        def popen(*args, **kwargs):
            opened.append(subprocess.Popen(*args, **kwargs))
            return opened[-1]

        thread = threading.Thread(target=xl_shot.run, daemon=True, args=(command or self.command(delay, tool), None), kwargs={
            "stdin": line, "stdout": line, "popen": popen, "guard": guard or xl_shot.Guard(None), "idle": lambda: idle,
            "handshake": xl_shot.Handshake(self.store, ["same"])})
        thread.start()
        self.addCleanup(thread.join, 20)
        self.addCleanup(line.send, None)
        return line, opened

    def hello(self, line):
        for msg in self.HELLO:
            line.send(msg)
        return line.answer("probe-1")["result"], line.answer(0)["result"]

    def learn(self):
        line, opened = self.engine()
        first = self.hello(line)
        self.assertEqual(len(opened), 1)
        return first

    def test_engine_start_does_not_open_it_and_answers_the_same(self):
        first = self.learn()
        line, opened = self.engine()
        self.assertEqual(self.hello(line), first)
        line.send({"jsonrpc": "2.0", "id": 5, "method": "ping"})
        line.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 0}})
        self.assertEqual(line.answer(5)["result"], {})
        acks = [m for m in line.got if m.get("method") == "notifications/subscriptions/acknowledged"]
        self.assertEqual([m["params"]["_meta"]["io.modelcontextprotocol/subscriptionId"] for m in acks], ["listen:0"])
        self.assertEqual(opened, [])

    def test_first_call_opens_it_and_nothing_is_answered_twice(self):
        self.learn()
        line, opened = self.engine()
        self.hello(line)
        line.send(call("Click", msg_id=7))
        self.assertEqual(line.answer(7)["result"], {"echo": "tools/call"})
        line.send(call("Click", msg_id=8))
        line.answer(8)
        self.assertEqual(len(opened), 1)
        ids = [m["id"] for m in line.got if "id" in m]
        self.assertEqual(sorted(map(str, ids)), ["0", "7", "8", "probe-1"])

    def test_closed_after_idling_and_opened_again_on_the_next_call(self):
        self.learn()
        line, opened = self.engine(idle=0.4)
        self.hello(line)
        for msg_id in (7, 8):
            line.send(call("Click", msg_id=msg_id))
            self.assertEqual(line.answer(msg_id)["result"], {"echo": "tools/call"})
            self.assertEqual(opened[-1].wait(timeout=10), 0)  # 自己收尾，不是被強制停
        self.assertEqual(len(opened), 2)
        self.assertEqual(len([m for m in line.got if m.get("id") == 0]), 1)

    def test_a_call_that_takes_longer_than_the_idle_time_is_not_cut_off(self):
        self.learn()
        slow = Path(self.tmp.name) / "slow_call.py"
        slow.write_text(SLOW_MCP.replace('if "id" in msg:', 'if msg["method"] == "tools/call": time.sleep(1.5)\n    if "id" in msg:'),
                        encoding="utf-8")
        line, opened = self.engine(idle=0.4, command=[sys.executable, "-I", str(slow), "0", "Click"])
        self.hello(line)
        line.send(call("Click", msg_id=7))
        self.assertEqual(line.answer(7)["result"], {"echo": "tools/call"})
        self.assertEqual(len(opened), 1)

    def test_blocked_screenshot_does_not_even_open_it(self):
        self.learn()
        guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "all"), check=lambda cfg: "incognito")
        line, opened = self.engine(guard=guard)
        self.hello(line)
        line.send(call("Screenshot", msg_id=7))
        self.assertEqual(line.answer(7)["result"]["content"][0]["text"], xl_shot.REFUSAL)
        self.assertEqual(opened, [])

    def test_screen_is_checked_again_once_it_is_open(self):
        """開要好幾秒：開之前畫面乾淨、開好時跳出密碼視窗，要擋。"""
        self.learn()
        looks = iter([None, "sensitive"])
        guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "all"), check=lambda cfg: next(looks))
        line, opened = self.engine(delay=0.5, guard=guard)
        self.hello(line)
        line.send(call("Screenshot", msg_id=7))
        self.assertEqual(line.answer(7)["result"]["content"][0]["text"], xl_shot.REFUSAL)
        self.assertEqual(len(opened), 1)

    def test_clean_screen_is_forwarded_and_checked_once_when_already_open(self):
        self.learn()
        seen = []
        guard = xl_shot.Guard(None, load_fn=lambda p: (xl_shot.default_cfg(), "all"), check=lambda cfg: seen.append(1))
        line, _ = self.engine(guard=guard)
        self.hello(line)
        for msg_id, checks in ((7, 2), (8, 3)):
            line.send(call("Screenshot", msg_id=msg_id))
            self.assertEqual(line.answer(msg_id)["result"], {"echo": "tools/call"})
            self.assertEqual(len(seen), checks)

    def test_when_it_dies_or_cannot_open_she_is_told_and_the_next_call_tries_again(self):
        self.learn()
        dying = Path(self.tmp.name) / "dying.py"
        dying.write_text(SLOW_MCP.replace('if "id" in msg:', 'if msg["method"] == "tools/call": sys.exit(3)\n    if "id" in msg:'),
                         encoding="utf-8")
        line, opened = self.engine(command=[sys.executable, "-I", str(dying), "0", "Click"])
        self.hello(line)
        for msg_id in (7, 8):
            line.send(call("Click", msg_id=msg_id))
            result = line.answer(msg_id)["result"]
            self.assertTrue(result["isError"])
            self.assertIn("不確定", result["content"][0]["text"])  # 動作可能已經做了一半，不能說沒做
        self.assertEqual(len(opened), 2)
        line, _ = self.engine(command=[str(Path(self.tmp.name) / "gone.exe")])
        self.hello(line)
        line.send(call("Click", msg_id=7))
        self.assertIn("沒有做", line.answer(7)["result"]["content"][0]["text"])

    def test_new_tool_list_is_announced_on_the_subscription(self):
        self.learn()
        line, _ = self.engine(tool="Type")
        self.hello(line)
        line.send(call("Click", msg_id=7))
        line.answer(7)
        told = [m for m in line.got if m.get("method") == "notifications/tools/list_changed"]
        self.assertEqual([m["params"]["_meta"]["io.modelcontextprotocol/subscriptionId"] for m in told], ["listen:0"])


if __name__ == "__main__":
    unittest.main()

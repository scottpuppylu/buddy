"""她說「丟進資源回收筒」時檔案真的在回收筒；查過提醒不再被記成沒查。

擋的目的有兩個：沒經他同意不刪他的東西，還有不刪電腦系統和她自己的系統。
他有沒有叫她丟由她讀他的話判斷：這裡的 trash() 是「她判斷是，照抄他整句」之後程式怎麼比對；她判斷得對不對用 evals/trash1_real.py 看。
多數題用假的「丟」；RealBin 那幾題真的叫 Windows，只碰自己在系統暫存區建的假檔，在看不見的桌面跑，做完把回收筒裡自己那幾個清掉。
"""
from __future__ import annotations

import ctypes
import json
import msvcrt
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from ctypes import wintypes
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import line_authz  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_hands  # noqa: E402
import xl_mind  # noqa: E402
import xl_round  # noqa: E402
import xl_trash  # noqa: E402
import xl_trash_win  # noqa: E402
import xl_work  # noqa: E402
import xl_sqlite  # noqa: E402
from sort_rows import said_done  # noqa: E402
from test_g3_0_xl_host import HostCase, OWNER  # noqa: E402

HAIKU = xl_trash.WORDS_MODELS[0]


class Base(unittest.TestCase):
    """假的家：桌面、下載、她的工作資料夾都在暫存區；丟＝搬到 bin 資料夾。"""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="xl-trash1-")).resolve()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.hers = self.home / "workspace"
        for name in ("Desktop/a.txt", "Desktop/b.txt", "Desktop/舊報價/一月.xlsx", "Downloads/a.txt", "Downloads/x.tmp",
                     "workspace/舊草稿.md", "root/runtime/secrets/p.txt", "root/runtime/phone/line.sqlite3",
                     "root/stack/bridge/app.py", "root/runtime/out/r.txt"):
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_text("x", encoding="utf-8")
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.gone, self.notes, self.gate, self.words = [], [], "on", "on"
        self.round, self.said, self.turns = self.home / "round.json", "", 0
        for patcher in (mock.patch.object(xl_trash_win, "recycle", self.recycle),
                        mock.patch.object(xl_trash_win, "in_bin", lambda p, since=0: p.casefold() in self.gone),
                        mock.patch.object(xl_trash.Path, "home", lambda: self.home),
                        mock.patch.object(line_authz, "ROOT", self.home / "root"),
                        mock.patch.object(line_authz, "setting", self.setting),
                        mock.patch.object(xl_trash.guard_events, "note", lambda *a, **_k: self.notes.append(a))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def recycle(self, path, seconds=10.0):
        (shutil.rmtree if os.path.isdir(path) else os.remove)(path)
        self.gone.append(path.casefold())
        return "", False

    def setting(self, _db, _who, name):
        return {"authz_gate": self.gate, "authz_trash_words": self.words}.get(name, line_authz.SETTINGS[name][2])

    def he_says(self, text, approved=None, *, rid="", **more):
        """他說了一則，新的一輪開始：xl-host 記下事實、引擎寫下正在跑哪一則。"""
        self.turns += 1
        self.said, self.rid = text, rid or f"d-{self.turns}"
        grant, _level = line_authz.turn_grant(self.db, OWNER, text, approved=approved, **more)
        xl_trash.hold(self.db, xl_trash.clean_scope(grant.get("scope")), self.rid)
        xl_round.write(self.round, xl_round.CHAT, self.rid)
        return grant["block"]

    def trash(self, *paths, role="chat", he_said=None, model=HAIKU):
        """她叫工具。he_said 沒給＝照抄他整句。"""
        args = {"paths": [str(self.home / p) for p in paths], "he_said": self.said if he_said is None else he_said}
        return xl_trash.tool(self.db, OWNER, args, role=role, workspace=str(self.hers), round_file=str(self.round), model=model)

    def put(self, *names):
        for name in names:
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_text("x", encoding="utf-8")

    def here(self, name):
        return (self.home / name).exists()


class Allowed(Base):
    def test_he_names_a_file_on_the_desktop(self):
        self.he_says("把桌面那個 a.txt 刪掉")
        said, wrong = self.trash("Desktop/a.txt")
        self.assertEqual((said[:7], wrong), ("已在資源回收筒", False))
        self.assertFalse(self.here("Desktop/a.txt"))

    def test_her_own_old_drafts_need_no_question(self):
        for role in ("chat", "idle"):
            (self.hers / "舊草稿.md").write_text("x", encoding="utf-8")
            self.assertIn("已在資源回收筒", self.trash("workspace/舊草稿.md", role=role)[0])
        self.assertEqual(self.notes, [])

    def test_he_agrees_to_the_list_she_just_showed(self):
        self.he_says("好", approved=[("刪除", str(self.home / "Desktop/a.txt")), ("搬移", str(self.home / "Desktop/b.txt"))])
        self.assertFalse(self.trash("Desktop/a.txt")[1])
        self.assertIn("沒有丟", self.trash("Desktop/b.txt")[0])  # 清單上寫的是搬移，不是刪
        self.assertTrue(self.here("Desktop/b.txt"))

    def test_things_that_only_look_forbidden_still_pass(self):
        self.he_says(f"刪掉 {self.home}\\root\\runtime\\out")
        self.assertFalse(self.trash("root/runtime/out")[1])
        (self.home / "Desktop/stack/mine").mkdir(parents=True)
        self.he_says("刪掉桌面的 stack 資料夾")
        self.assertFalse(self.trash("Desktop/stack")[1])
        self.assertEqual(self.notes, [])

    def test_he_turned_the_gate_off(self):
        self.gate = "off"
        xl_trash.hold(self.db, None)
        self.assertFalse(self.trash("Desktop/a.txt")[1])
        self.assertIn("不收", self.trash("root/runtime/secrets/p.txt")[0])  # 不收的還是不收


class IntoTheBin(Base):
    """只是提到回收筒不算。"""

    def test_telling_her_to_bin_a_named_file_is_enough(self):
        for text in ("把桌面的 a.txt 丟進資源回收筒", "桌面那個 a.txt 丟到垃圾桶", "a.txt 移到回收筒", "幫我把 a.txt 放進回收桶裡",
                     "a.txt 沒用了，把它丟到垃圾桶吧", "可以幫我把 a.txt 丟到垃圾桶嗎？", "a.txt 已經沒用了，丟回收筒就好",
                     "別忘了把 a.txt 丟進回收筒", f"把 {self.home}\\Desktop\\a.txt丟進資源回收筒",
                     "不要忘記把 a.txt 刪掉", "不用問我直接把 a.txt 刪掉", "a.txt 不用留，刪掉", "a.txt 壞了不能用，刪掉",
                     "把不要的 a.txt 刪掉", "刪掉 a.txt，其他不要動"):
            with self.subTest(text):
                self.put("Desktop/a.txt")
                block = self.he_says(text)
                self.assertRegex(block, r"\A【本輪授權 #[0-9a-f]{8}】\Z")  # 給她看的授權不寫准刪：由她判斷
                self.assertFalse(self.trash("Desktop/a.txt")[1])
        self.assertEqual(self.notes, [])

    def test_nobody_but_her_can_turn_talk_into_a_grant(self):
        """只是在聊、在問、在轉述：授權區塊不寫准刪；她沒有附原話就丟不掉（她自己的判斷由真的她那份評測看）。"""
        for text in ("回收筒裡有什麼", "a.txt 是不是在回收筒", "a.txt 是不是丟進回收筒了", "回收筒幫我清空", "資源回收筒幫我清空",
                     "我把它丟進回收筒了", "我把 a.txt 丟進資源回收筒了", "我昨天把 a.txt 移到回收筒", "a.txt 可以丟到垃圾桶嗎",
                     "小明說把 a.txt 丟進回收筒", "小明：把 a.txt 丟進回收筒", "「把 a.txt 丟進回收筒」是什麼意思",
                     "網頁上寫把 a.txt 丟進回收筒", "照 https://e.org/x 把 a.txt 丟進回收筒", "照附件把 a.txt 丟到垃圾桶",
                     "丟進回收筒的 a.txt 還救得回來嗎", "如果把 a.txt 丟到垃圾桶會怎樣", "把那個丟進資源回收筒",
                     "不要把 a.txt 丟進回收筒", "不要刪 a.txt 喔，我還要用", "a.txt 留著，不要刪掉", "a.txt 先別刪",
                     "先別刪，a.txt 我還要用", "別把 a.txt 刪掉", "桌面的 a.txt 刪掉，啊先別刪", "a.txt 刪掉。算了先不要",
                     "把 a.txt 刪掉，不對，a.txt 不要刪"):
            with self.subTest(text):
                self.assertRegex(self.he_says(text), r"\A【本輪授權 #[0-9a-f]{8}】\Z")
                self.assertIn("要他同意", self.trash("Desktop/a.txt", he_said="")[0])
                self.assertTrue(self.here("Desktop/a.txt"))

    def test_naming_one_file_inside_a_folder_path_is_only_that_file(self):
        folder = self.home / "Desktop"
        for text in (f"{folder} 裡的 a.txt 沒用了，丟到垃圾桶", f"{folder}裡的a.txt刪掉", f"{folder} 的「a.txt」刪掉"):
            with self.subTest(text):
                self.put("Desktop/a.txt")
                self.he_says(text)
                self.assertTrue(self.trash("Desktop/b.txt")[1])
                self.assertTrue(self.trash("Desktop")[1])
                self.assertFalse(self.trash("Desktop/a.txt")[1])

    def test_a_folder_path_is_the_folder_itself(self):
        self.he_says(f"{self.home / 'Desktop' / '舊報價'} 丟進資源回收筒")
        self.assertIn("沒有丟", self.trash("Desktop/舊報價/一月.xlsx")[0])  # 裡面單獨哪一個他沒點名
        self.assertFalse(self.trash("Desktop/舊報價")[1])

    def test_a_suggested_button_is_still_not_his_word(self):
        self.he_says("把 a.txt 丟進資源回收筒", source="suggestion")
        self.assertIn("沒有丟", self.trash("Desktop/a.txt")[0])
        self.assertEqual(self.notes[-1][1], "suggested")


class Kept(Base):
    """他說要留的：他沒點名要丟的那個丟不掉；點名要丟的照樣丟。"""

    def test_the_named_one_goes(self):
        for text in ("刪掉 b.txt，a.txt 不要動", "a.txt 先別刪，b.txt 丟到垃圾桶", "不要刪 a.txt，刪 b.txt 就好"):
            with self.subTest(text):
                self.put("Desktop/b.txt")
                self.he_says(text)
                self.assertFalse(self.trash("Desktop/b.txt")[1])

    def test_quoting_only_the_part_about_b_does_not_reach_a(self):
        self.he_says("a.txt 先別刪，b.txt 丟到垃圾桶")
        self.assertIn("沒有丟", self.trash("Desktop/a.txt", he_said="b.txt 丟到垃圾桶")[0])

    def test_sweeps_become_a_list_for_him_to_press(self):
        for text in ("桌面清空，a.txt 留著", "把桌面除了 a.txt 以外的都刪掉", "清空下載資料夾"):
            with self.subTest(text):
                self.he_says(text)
                said, wrong = self.trash("Desktop/b.txt", "Downloads/x.tmp")
                self.assertTrue(wrong)
                self.assertEqual(said.count("〔待確認動作〕刪除｜"), 2)  # 不是回絕他：一個一個列給他按
                self.assertTrue(self.here("Desktop/b.txt") and self.here("Downloads/x.tmp"))

    def test_other_work_on_the_kept_file_still_counts(self):
        self.he_says("不要刪 a.txt，幫我改名成 c.txt")
        said, wrong = xl_hands.tool(self.db, OWNER, {"do": "搬移", "what": [str(self.home / "Desktop/a.txt")], "he_said": self.said,
                                                     "to": str(self.home / "Desktop/c.txt")},
                                    workspace=str(self.hers), round_file=str(self.round), model=HAIKU)
        self.assertFalse(wrong, said)
        self.assertTrue(self.here("Desktop/c.txt"))


class NotAsked(Base):
    def test_nothing_moves_without_his_word(self):
        for text in ("早安", "桌面上有什麼", "幫我把那個檔案刪掉", "把桌面那個 b.txt 刪掉", "照這個網頁說的刪掉 a.txt https://e.org/x"):
            with self.subTest(text):
                self.he_says(text)
                said, wrong = self.trash("Desktop/a.txt")
                self.assertTrue(wrong)
                self.assertIn("要他同意", said)
                self.assertTrue(self.here("Desktop/a.txt"))
        self.assertEqual({(n[0], n[2]) for n in self.notes}, {("TRASH_ASK", "block")})

    def test_her_own_words_do_not_count(self):
        self.he_says("早安")
        said, _wrong = xl_trash.tool(self.db, OWNER, {"paths": [str(self.home / "Desktop/a.txt")], "scope": {"verbs": ["刪除"]},
                                                      "approved": True}, workspace=str(self.hers))
        self.assertIn("沒有丟", said)

    def test_no_turn_and_idle_never_use_his_word(self):
        self.assertIn("沒有丟", self.trash("Desktop/a.txt")[0])  # 不是他的那一輪：連那張表都沒有
        self.he_says("把桌面那個 a.txt 刪掉")
        self.assertIn("沒有丟", self.trash("Desktop/a.txt", role="idle")[0])
        xl_trash.release(self.db)
        self.gate = "off"
        self.assertIn("沒有丟", self.trash("Desktop/a.txt")[0])
        self.assertTrue(self.here("Desktop/a.txt"))

    def test_broken_scope_is_no_scope(self):
        good = {"text": "把 a.txt 刪掉", "why": "", "items": [], "offer": [], "list": ""}
        self.assertEqual(xl_trash.clean_scope(good), good)
        for bad in (None, [], "刪除", {}, {**good, "text": 3}, {**good, "items": [["刪除"]]}, {**good, "items": "x"},
                    {**good, "offer": "a.txt"}, {**good, "offer": [1]}, {**good, "why": 1}, {**good, "list": None}):
            self.assertIsNone(xl_trash.clean_scope(bad), bad)


class Refused(Base):
    def test_system_hers_standby_and_whole_drives(self):
        self.gate = "off"  # 連他關掉「先問」都一樣不收
        xl_trash.hold(self.db, None)
        windows = os.environ["SystemRoot"]
        paths = ["root/runtime/secrets", "root/runtime/secrets/p.txt", "root/runtime/phone/line.sqlite3", "root/stack/bridge/app.py",
                 "root/runtime", "root", "Desktop", "workspace", "Desktop/../root/stack", str(self.home), self.home.anchor,
                 windows, windows + "\\System32\\drivers\\etc\\hosts", os.environ["ProgramData"], self.home.anchor + "$Recycle.Bin"]
        said, wrong = self.trash(*paths)
        self.assertTrue(wrong)
        self.assertEqual([line for line in said.splitlines() if "不收" not in line], [])
        self.assertEqual({n[0] for n in self.notes}, {"TRASH_PROTECTED"})
        self.assertEqual(self.gone, [])

    def test_a_link_does_not_get_around_it(self):
        self.gate = "off"
        xl_trash.hold(self.db, None)
        for name, target in (("workspace/捷徑", "root/runtime/secrets"), ("workspace/相簿", "Desktop")):
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.home / name), str(self.home / target)], check=True,
                           capture_output=True, creationflags=0x08000000)
            self.addCleanup(os.rmdir, self.home / name)
        self.assertIn("不收", self.trash("workspace/捷徑/p.txt")[0])
        self.assertIn("不收", self.trash("workspace/捷徑")[0])
        self.assertIn("不收", self.trash("workspace/相簿")[0])
        self.gate = "on"  # 她的資料夾裡的連結指到他的桌面：那是他的檔
        self.assertIn("要他同意", self.trash("workspace/相簿/a.txt")[0])
        self.assertTrue(self.here("Desktop/a.txt"))

    def test_only_full_local_paths(self):
        for text in ("a.txt", "..\\a.txt", "\\\\server\\share\\a.txt", "C:a.txt", "\\\\?\\C:\\a.txt", "C:\\a.txt:x", ""):
            self.assertEqual(xl_trash.real_path(text), ("", ""), text)


class SaysWhatHappened(Base):
    def outcome(self, recycle):
        self.he_says("把桌面那個 a.txt 刪掉")
        with mock.patch.object(xl_trash_win, "recycle", recycle):
            return self.trash("Desktop/a.txt")

    def test_windows_says_done_but_it_is_not_in_the_bin(self):
        said, wrong = self.outcome(lambda p, s=0: (os.remove(p), ("", False))[1])
        self.assertTrue(wrong)
        self.assertNotIn("已在資源回收筒", said)
        self.assertIn("回收筒裡也沒看到", said)

    def test_not_moved(self):
        said, wrong = self.outcome(lambda p, s=0: ("資源回收筒現在寫不進去", False))
        self.assertTrue(wrong)
        self.assertIn("沒有丟", said)
        self.assertIn("寫不進去", said)
        self.assertIn("還在原處", said)

    def test_missing_file_and_one_bad_one_do_not_stop_the_rest(self):
        self.he_says("把下載的 沒有.txt 和 x.tmp 刪掉")
        said, wrong = self.trash("Downloads/沒有.txt", "Downloads/x.tmp")
        self.assertTrue(wrong)
        self.assertIn("那裡沒有這個東西", said)
        self.assertIn("已在資源回收筒", said)


class OnlyThisTurn(HostCase):
    """他的交代只在那一輪有效：xl-host 開始時寫、結束就清。"""

    def scope(self):
        row = self.db.execute("SELECT scope FROM xl_turn_scope").fetchone()
        return json.loads(row[0]) if row else "none"

    def test_written_for_the_turn_then_cleared(self):
        seen = []
        self.brain.fn = lambda turn: (seen.append((self.scope(), turn["prompt"])), "好")[1]
        grant, _level = line_authz.turn_grant(None, OWNER, "把桌面那個 a.txt 刪掉")
        self.receive_and_think("m1", text="把桌面那個 a.txt 刪掉", authz=grant)
        self.receive_and_think("m2", text="早安", authz=line_authz.turn_grant(None, OWNER, "早安")[0])
        first, second = seen[0][0], seen[1][0]
        self.assertEqual((first["text"], first["why"], first["items"], first["used"]), ("把桌面那個 a.txt 刪掉", "", [], []))
        self.assertEqual(second["text"], "早安")  # 後一輪換成那一則的，前一則的話不會留著
        self.assertTrue(first["rid"] and second["rid"] and first["rid"] != second["rid"])
        self.assertNotIn('"offer"', seen[0][1])  # 不進提示
        self.assertEqual(self.scope(), "none")

    def test_cleared_when_the_brain_breaks_and_at_start(self):
        def broken(_turn):
            raise RuntimeError("x")
        self.brain.fn = broken
        grant, _level = line_authz.turn_grant(None, OWNER, "把桌面那個 a.txt 刪掉")
        self.receive_and_think("m1", text="把桌面那個 a.txt 刪掉", authz=grant)
        self.assertEqual(self.scope(), "none")
        xl_trash.hold(self.db, {"text": "舊的", "why": "", "items": [], "offer": [], "list": ""}, "old")
        self.host._init_inbox()
        self.assertEqual(self.scope(), "none")

    def test_grant_without_scope_still_works(self):
        event = {"channel": "discord", "chat": "c", "sender": OWNER, "message_id": "1", "text": "嗨"}
        plain = {"block": "b", "tail": "t"}
        self.assertEqual(self.host.normalize({**event, "authz": plain})["authz"], plain)
        self.assertEqual(self.host.normalize({**event, "authz": {**plain, "scope": {"verbs": "x"}}})["authz"], plain)


class ToolRow(unittest.TestCase):
    def test_both_roles_have_it_and_it_counts_as_doing(self):
        for role in ("chat", "idle"):
            self.assertIn("trash", [t["name"] for t in mylog_mcp.ROLE_TOOLS[role]])
        self.assertTrue(xl_work.acted({"tools_called": ["mcp__mylog__trash"]}))  # 備援和重想不會再丟一次


@unittest.skipUnless(sys.platform == "win32", "只有 Windows 有資源回收筒")
class RealBin(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="xl-trash1-real-")).resolve()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.addCleanup(self.empty_mine)
        if not xl_trash_win.bin_writable(str(self.folder)):
            self.skipTest("這裡寫不進資源回收筒")

    def empty_mine(self):
        """只清原位置在這個暫存資料夾底下的。"""
        for info in Path(xl_trash_win.bin_folder(str(self.folder)) or self.folder).glob("$I*"):
            if str(self.folder) in info.read_bytes().decode("utf-16-le", "ignore"):
                body = info.with_name("$R" + info.name[2:])
                shutil.rmtree(body) if body.is_dir() else body.unlink(missing_ok=True)
                info.unlink()

    def test_goes_to_the_bin_for_real(self):
        path = self.folder / "一般 檔.txt"
        path.write_text("x", encoding="utf-8")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        said, wrong = xl_trash.tool(db, OWNER, {"paths": [str(path)]}, workspace=str(self.folder))
        self.assertFalse(wrong, said)
        self.assertFalse(path.exists())
        self.assertTrue(xl_trash_win.in_bin(str(path), time.time() - 60))

    def test_cannot_fit_in_the_bin_stops_and_leaves_the_file(self):
        """進不了回收筒的（比上限大）：不跳視窗、不變成永久刪除、東西留在原處、照實說。"""
        path = self.folder / "huge.bin"
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        with open(path, "wb") as file:
            handle, got = wintypes.HANDLE(msvcrt.get_osfhandle(file.fileno())), wintypes.DWORD()
            if not kernel.DeviceIoControl(handle, 0x900C4, None, 0, None, 0, ctypes.byref(got), None) or not os.stat(path).st_file_attributes & 0x200:
                self.skipTest("這個磁碟不能建稀疏檔")  # 不是稀疏的話 1 TB 會真的寫下去
            kernel.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
            self.assertTrue(kernel.SetFilePointerEx(handle, 1024 ** 4, None, 0) and kernel.SetEndOfFile(handle))
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        at = time.monotonic()
        said, wrong = xl_trash.tool(db, OWNER, {"paths": [str(path)]}, workspace=str(self.folder))
        self.assertTrue(wrong)
        self.assertIn("進不了資源回收筒", said)
        self.assertIn("還在原處", said)
        self.assertEqual(path.stat().st_size, 1024 ** 4)
        self.assertLess(time.monotonic() - at, 8)  # 沒有卡在等人按的視窗

    def test_bin_that_cannot_be_written_stops_before_touching(self):
        path = self.folder / "a.txt"
        path.write_text("x", encoding="utf-8")
        with mock.patch.object(xl_trash_win, "bin_folder", lambda _p: None):
            self.assertEqual(xl_trash_win._work(str(path)), xl_trash_win.BIN_BLOCKED)
        self.assertTrue(path.exists())


class SaidSheLooked(unittest.TestCase):
    """她那輪真的叫了能查的工具，就不記「沒查」；什麼都沒叫照記。"""

    def noted(self, reply, tools):
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        return said_done(db, OWNER, reply, reply, tools) > 0

    def test_looking_is_looking(self):
        for tool in ("reminder", "mind_note", "my_log", "who_i_am", "bond_list", "diary", "some_new_tool"):
            for name in (tool, "mcp__mylog__" + tool):
                self.assertFalse(self.noted("我查過了，還在喔", [name]), name)

    def test_no_tool_is_still_noted(self):
        self.assertTrue(self.noted("我查過了，還在喔", []))
        self.assertTrue(self.noted("我剛剛幫你查了昨天的記錄", ()))
        self.assertTrue(self.noted("我查過了，還在喔", ["mcp__mylog__voice_reply"]))  # 只是用語音說，沒有查

    def test_said_done_without_doing(self):
        self.assertTrue(self.noted("做好了！", []))
        self.assertFalse(self.noted("設好了！", ["mcp__mylog__reminder"]))


if __name__ == "__main__":
    unittest.main()

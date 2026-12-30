"""搬移、改檔、關程式、安裝、改設定、傳訊息，由她讀他的原話決定；程式只核對事實。

目的：沒有他本人這一則的交代，他的檔案、程式、設定不會被動到。只用暫存資料夾、記憶體 DB、假的行程清單。
"""
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import line_authz  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_hands  # noqa: E402
import xl_outside  # noqa: E402
import xl_round  # noqa: E402
import xl_shot  # noqa: E402
import xl_trash  # noqa: E402
import xl_work  # noqa: E402
from test_trash1 import HAIKU, OWNER, Base as Files  # noqa: E402

APPS = {4120: (1, "notepad.exe"), 5210: (1, "chrome.exe"), 6100: (1, "spotify.exe"), 77: (1, "python.exe")}


class Base(Files):
    def setUp(self):
        super().setUp()
        self.outbound = "on"
        for patcher in (mock.patch.object(line_authz, "UNDO_DIR", self.home / "undo"),
                        mock.patch.object(xl_hands, "_table", lambda: APPS),
                        mock.patch.object(xl_hands, "_path_of", lambda pid: str(self.home / "root/runtime/py/python.exe") if pid == 77 else "C:\\x.exe")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def setting(self, db, who, name):
        return self.outbound if name == "authz_outbound" else super().setting(db, who, name)

    def hands(self, do, *what, he_said=None, role="chat", model=HAIKU, **more):
        what = [str(self.home / w) if do in xl_hands.FILES else w for w in what]
        more = {k: str(self.home / v) for k, v in more.items()}
        return xl_hands.tool(self.db, OWNER, {"do": do, "what": what, "he_said": self.said if he_said is None else he_said, **more},
                             role=role, workspace=str(self.hers), round_file=str(self.round), model=model)

    def desk(self, name, /, **args):
        """她用桌面工具。可以就回空字串。"""
        return xl_hands.stops(self.db, OWNER, name, args, xl_round.rid_of(self.round))

    def outside(self):
        xl_round.mark_outside(self.round)

    def read(self, name):
        return (self.home / name).read_text(encoding="utf-8")

    def codes(self):
        return [n[1] for n in self.notes]


class Move(Base):
    def test_rename_and_move_what_he_named(self):
        self.he_says("把桌面的 a.txt 改名成 記錄.txt")
        said, wrong = self.hands("搬移", "Desktop/a.txt", to="Desktop/記錄.txt")
        self.assertFalse(wrong, said)
        self.assertTrue(self.here("Desktop/記錄.txt") and not self.here("Desktop/a.txt"))
        self.he_says("桌面的 b.txt 幫我搬到下載")
        said, wrong = self.hands("搬移", "Desktop/b.txt", to="Downloads")  # 給的是資料夾就放進去
        self.assertFalse(wrong, said)
        self.assertIn(str(self.home / "Downloads" / "b.txt"), said)  # 從哪到哪都告訴他
        self.assertEqual(self.notes, [])

    def test_nothing_is_written_over(self):
        self.he_says("把桌面的 a.txt 改名成 b.txt")
        said, wrong = self.hands("搬移", "Desktop/a.txt", to="Desktop/b.txt")
        self.assertTrue(wrong and self.here("Desktop/a.txt") and self.here("Desktop/b.txt"))
        self.assertIn("同名", said)

    def test_what_he_did_not_name_stays(self):
        self.he_says("把桌面的 a.txt 搬到下載")
        said, wrong = self.hands("搬移", "Desktop/b.txt", to="Downloads")
        self.assertTrue(wrong and self.here("Desktop/b.txt"))
        self.assertIn("〔待確認動作〕搬移｜", said)
        self.assertEqual(self.codes(), ["name"])

    def test_places_that_are_never_touched(self):
        self.he_says("把 app.py 搬到桌面，a.txt 搬到 runtime 裡")
        for what, to in (("root/stack/bridge/app.py", "Desktop"), ("root/runtime/secrets/p.txt", "Desktop"), ("Desktop/a.txt", "root/runtime/secrets")):
            self.assertTrue(self.hands("搬移", what, to=to)[1], what)
        self.assertTrue(self.here("root/stack/bridge/app.py") and self.here("Desktop/a.txt"))

    def test_her_own_things(self):
        self.said = ""
        said, wrong = self.hands("搬移", "workspace/舊草稿.md", to="workspace/草稿.md")
        self.assertFalse(wrong, said)  # 自己的不用問
        self.he_says("早安")
        self.assertTrue(self.hands("搬移", "workspace/草稿.md", to="Desktop")[1])  # 放去他那邊要他說
        self.he_says("好啊你放桌面")
        self.assertFalse(self.hands("搬移", "workspace/草稿.md", to="Desktop")[1])
        self.assertTrue(self.here("Desktop/草稿.md"))


class Edit(Base):
    def test_the_old_one_is_kept(self):
        self.he_says("桌面的 a.txt 改成寫你好")
        (self.hers / "a.txt").write_text("你好", encoding="utf-8")
        said, wrong = self.hands("修改", "Desktop/a.txt", new="workspace/a.txt")
        self.assertFalse(wrong, said)
        self.assertEqual(self.read("Desktop/a.txt"), "你好")
        self.assertEqual([p.read_text(encoding="utf-8") for p in (self.home / "undo").rglob("a.txt")], ["x"])
        self.assertEqual([p.name for p in (self.home / "Desktop").iterdir() if "part" in p.name], [])

    def test_ask_first_then_read_the_file(self):
        """要動哪個在讀之前就定了：讀完再改算數；讀了才來問的，照樣要他按。"""
        self.he_says("桌面的 a.txt 最後加一行")
        self.assertIn("可以改", self.hands("修改", "Desktop/a.txt")[0])
        self.outside()
        (self.hers / "a.txt").write_text("x\ny", encoding="utf-8")
        self.assertFalse(self.hands("修改", "Desktop/a.txt", new="workspace/a.txt")[1])
        self.assertIn("外", self.hands("修改", "Desktop/b.txt")[0] + "外")
        self.he_says("桌面的 b.txt 最後加一行")
        self.outside()
        said, wrong = self.hands("修改", "Desktop/b.txt")
        self.assertTrue(wrong)
        self.assertEqual(self.codes()[-1], "outside")
        self.assertIn("〔待確認動作〕修改｜", said)

    def test_a_new_file_where_he_said(self):
        (self.hers / "清單.txt").write_text("牛奶", encoding="utf-8")
        self.he_says("寫個購物清單放桌面")
        self.assertFalse(self.hands("修改", "Desktop/買東西.txt", new="workspace/清單.txt")[1])
        self.assertTrue(self.hands("修改", "Downloads/買東西.txt", new="workspace/清單.txt")[1])
        self.assertEqual(self.codes(), ["folder"])

    def test_only_from_her_own_folder(self):
        self.he_says("把桌面的 a.txt 換掉")
        self.assertIn("還沒改", self.hands("修改", "Desktop/a.txt", new="Downloads/x.tmp")[0])
        self.assertEqual(self.read("Desktop/a.txt"), "x")


class Apps(Base):
    def test_close_what_he_named(self):
        self.he_says("幫我把記事本關掉")
        self.assertIn("可以", self.hands("關程式", "記事本（notepad.exe）")[0])
        self.assertEqual(self.desk("Process", mode="kill", name="notepad.exe"), "")
        self.assertEqual(self.desk("Process", mode="kill", pid=4120), "")
        self.assertIn("hands", self.desk("Process", mode="kill", pid=5210))  # 別的程式不行
        self.he_says("謝謝")
        self.assertIn("hands", self.desk("Process", mode="kill", name="notepad"))  # 下一輪就沒有了

    def test_a_name_without_its_exe_is_asked_again_from_her_not_him(self):
        self.he_says("幫我把記事本關掉")
        text, error = self.hands("關程式", "記事本")
        self.assertTrue(error)
        self.assertNotIn("待確認動作", text)
        self.assertIn("hands", self.desk("Process", mode="kill", name="notepad.exe"))  # 還沒登記
        self.assertFalse(self.hands("關程式", "記事本（notepad.exe）")[1])
        self.assertEqual(self.desk("Process", mode="kill", name="notepad.exe"), "")

    def test_talking_about_an_app_closes_nothing(self):
        """她沒有叫 hands，桌面工具就結束不了、改不了；只是看的照常。"""
        for text in ("我把 Chrome 關了", "先不要關 Spotify", "如果把記事本關掉會怎樣"):
            self.he_says(text)
            self.assertIn("hands", self.desk("Process", mode="kill", name="chrome.exe"))
            self.assertIn("hands", self.desk("Registry", mode="set", path="HKCU:\\x", name="a", value="1"))
        for name, args in (("Process", {"mode": "list"}), ("Registry", {"mode": "get", "path": "HKCU:\\x"}), ("Click", {"loc": [1, 2]}),
                           ("Snapshot", {})):
            self.assertEqual(self.desk(name, **args), "", name)

    def test_her_own_programs_are_never_closed(self):
        self.gate = "off"
        self.assertIn("我自己", self.desk("Process", mode="kill", name="python"))
        self.assertIn("我自己", self.desk("Process", mode="kill", pid=77))
        self.assertEqual(self.desk("Process", mode="kill", name="chrome"), "")  # 他把閘門關了，別的就不問

    def test_a_setting(self):
        self.he_says("把電腦改成深色模式")
        self.assertIn("可以", self.hands("改設定", "深色模式")[0])
        self.assertEqual(self.desk("Registry", mode="set", path="HKCU:\\x", name="AppsUseLightTheme", value="0"), "")

    def test_her_own_wording_is_sent_back_to_his_words(self):
        """他講得很清楚、只是她換了說法：告訴她照他的字再叫一次，不為了寫法請他按。"""
        for said, hers, his in (("把電腦改成深色模式", "Windows 深色模式", "深色模式（系統和應用程式）"), ("音量調小一點", "系統音量", "音量（系統）"),
                                ("把夜間模式打開", "Night light", "夜間模式（Night light）")):
            self.he_says(said)
            text, error = self.hands("改設定", hers)
            self.assertTrue(error)
            self.assertIn("換成他用的字", text)
            self.assertFalse(self.hands("改設定", his)[1])

    def test_names_that_are_not_names(self):
        self.he_says("幫我傳給他，然後把它關掉")
        for do, what in (("傳訊息", "他"), ("關程式", "它"), ("傳訊息", "阿明"), ("關程式", "Chrome（chrome.exe）")):
            self.assertIn("待確認動作", self.hands(do, what)[0], what)

    def test_sending_can_be_let_go_in_settings(self):
        self.outbound = "off"
        self.he_says("跟他說我晚點到")
        self.assertIn("可以", self.hands("傳訊息", "他")[0])
        self.assertIn("待確認動作", self.hands("安裝", "它")[0])

    def test_the_desktop_tool_really_asks(self):
        db = self.home / "line.sqlite3"
        with sqlite3.connect(db) as disk:
            self.db.backup(disk)
        disk.close()
        guard = xl_shot.Guard(str(db), load_fn=lambda _p: ({}, "all"), check=lambda _c: None, round_file=self.round)
        call = lambda name, /, **args: guard.decide({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})  # noqa: E731
        with mock.patch.object(xl_shot.guard_events, "note", lambda *a, **_k: self.notes.append(a)):
            sent, back = call("Process", mode="kill", name="notepad")
        self.assertIsNone(sent)
        self.assertIn("hands", back[0]["result"]["content"][0]["text"])
        self.assertEqual(self.notes[-1][0], "HANDS_DESK")
        self.assertIsNotNone(call("Process", mode="list")[0])


class HisWord(Base):
    """能不能拿他的話當交代：和 trash 同一套事實。"""

    def test_facts_that_stop_it(self):
        text = "把桌面的 a.txt 搬到下載"
        for why, more, call in (("voice", {"source": "voice"}, {}), ("files", {"files": True}, {}), ("not_typed", {"typed": False}, {}),
                                ("no_quote", {}, {"he_said": ""}), ("not_his", {}, {"he_said": "把桌面的 a.txt 刪掉喔"}),
                                ("model", {}, {"model": "haiku-99"}), ("idle", {}, {"role": "idle"})):
            with self.subTest(why):
                self.he_says(text, **more)
                self.assertTrue(self.hands("搬移", "Desktop/a.txt", to="Downloads/z.txt", **call)[1])
                self.assertEqual(self.codes()[-1], why)
                self.assertTrue(self.here("Desktop/a.txt"))

    def test_the_button_covers_that_kind_only(self):
        target = str(self.home / "Desktop/a.txt")
        self.he_says("按了", approved=[("改名", f"{target} → 記錄.txt"), ("關閉程式", "記事本（notepad.exe）")])
        self.assertTrue(self.hands("修改", "Desktop/a.txt")[1])
        self.assertFalse(self.hands("搬移", "Desktop/a.txt", to="Desktop/記錄.txt")[1])
        self.assertFalse(self.hands("關程式", "記事本（notepad.exe）")[1])
        self.assertTrue(self.hands("關程式", "Chrome（chrome.exe）")[1])

    def test_he_answers_the_list_in_his_own_words(self):
        nonce_turn = [("搬移", str(self.home / "Desktop/a.txt")), ("搬移", str(self.home / "Desktop/b.txt"))]
        line_authz.reset()
        self.addCleanup(line_authz.reset)
        self.he_says("先列給我看")
        button = line_authz.offer_items(self.db, OWNER, nonce_turn)
        line_authz.shown(OWNER, line_authz.action_token(button), "pet")
        block = self.he_says("第一個可以，另一個留著", assent={"where": "pet"})
        self.assertIn("你讀他的話判斷", block)
        self.assertFalse(self.hands("搬移", "Desktop/a.txt", to="Downloads/一.txt")[1])


class Wiring(unittest.TestCase):
    def test_reached_through_mylog(self):
        names = [t["name"] for t in mylog_mcp.ROLE_TOOLS["both"]]
        self.assertEqual(names.count("hands"), 1)
        got = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": "hands", "arguments": {}}}, "no-such.sqlite3")
        self.assertIn("沒有動任何東西", got["result"]["content"][0]["text"])

    def test_calling_it_is_not_reading_outside_but_counts_as_acting(self):
        for name in ("hands", "mcp__mylog__hands", "mcp__windows__Process"):
            self.assertFalse(xl_outside.reads_outside(name, {}), name)
        self.assertTrue(xl_outside.reads_outside("mcp__windows__Snapshot", {}))
        self.assertTrue(xl_work.acted({"tools_called": ["mcp__mylog__hands"]}))

    def test_the_schema_is_plain_json(self):
        json.dumps(xl_hands.SPEC)
        self.assertEqual(set(xl_hands.DOES), set(line_authz.KINDS) - {"刪除", "查看"})
        self.assertTrue(all(line_authz.kind_of(d) == d for d in xl_hands.DOES))


if __name__ == "__main__":
    unittest.main()

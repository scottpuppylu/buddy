"""人設三區（①原則唯讀 ②她自己寫的區 ③版本）。

只用記憶體 DB 和系統暫存資料夾（做完就刪），不連任何服務、不叫模型。
"""
import asyncio
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import her_name  # noqa: E402
import line_control_page  # noqa: E402
import line_web_panel  # noqa: E402
import xl_persona as XP  # noqa: E402

PERSONA = XP.PERSONA


def memdb():
    return sqlite3.connect(":memory:")


def given():
    """人設檔原文，一個字都不能差；檔案是範本（有要填的格子）的話，要先照設定填好、沒填的那幾行拿掉。"""
    text = raw(PERSONA)
    return her_name.in_file(text) if her_name.HOLE in text else text


def raw(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


class SplitTest(unittest.TestCase):
    def test_persona_split_is_byte_identical(self):
        text = raw(PERSONA)
        rows = XP.split_sections(text)
        self.assertEqual("".join(b for _k, _t, b in rows), text)
        self.assertEqual(XP.render_sections(rows).encode("utf-8"), text.encode("utf-8"))
        self.assertGreaterEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "preamble")
        self.assertTrue(all(b.startswith("## ") for _k, _t, b in rows[1:]))

    def test_seed_then_working_text_is_byte_identical(self):
        db = memdb()
        self.assertTrue(XP.seed(db))
        self.assertFalse(XP.seed(db))  # 第二次不動
        self.assertEqual(XP.working_text(db), given())
        self.assertEqual(XP.applied_text(db), given())
        self.assertEqual([v["kind"] for v in XP.versions(db)], ["seed"])

    def test_crlf_kept(self):
        text = "開頭\r\n\r\n## 甲\r\n內容一\r\n\r\n## 乙\r\n內容二\r\n"
        rows = XP.split_sections(text)
        self.assertEqual([t for _k, t, _b in rows], ["", "甲", "乙"])
        self.assertEqual(XP.render_sections(rows), text)

    def test_empty_section_skipped_when_rendering(self):
        self.assertEqual(XP.render_sections([("a", "", "x\n"), ("b", "乙", "  \n"), ("c", "丙", "## 丙\ny")]),
                         "x\n## 丙\ny")


class WriteGateTest(unittest.TestCase):
    def setUp(self):
        self.db = memdb()
        XP.seed(self.db)
        self.key, self.title, self.body = XP._rows(self.db)[1]
        self.tmp = Path(tempfile.mkdtemp(prefix="xlp-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def edited(self, extra="\r\n多一句。\r\n"):
        return self.body.rstrip("\r\n") + extra

    def test_write_off_by_default(self):
        self.assertEqual(XP.setting(self.db, "u1", "persona_self_write"), "off")
        ok, msg = XP.write_section(self.db, "u1", self.key, self.edited())
        self.assertFalse(ok)
        self.assertIn("還沒開放", msg)

    def test_cannot_turn_on_without_the_preevo_copy(self):
        self.assertIn("演化前", XP.set_option(self.db, "u1", "persona_self_write", "on"))
        self.assertEqual(XP.setting(self.db, "u1", "persona_self_write"), "off")

    def test_preevo_then_write_and_versions(self):
        ok, msg = XP.save_preevo(self.db, self.tmp / "init", git_commit="abc")
        self.assertTrue(ok, msg)
        manifest = json.loads((self.tmp / "init" / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["git_commit"], "abc")
        self.assertEqual(raw(self.tmp / "init" / "files" / "persona_self.md"), given())
        self.assertFalse(XP.save_preevo(self.db, self.tmp / "init")[0])  # 不覆蓋
        self.assertTrue(XP.evolution_saved(self.db))
        self.assertIn("開", XP.set_option(self.db, "u1", "persona_self_write", "on"))
        ok, msg = XP.write_section(self.db, "u1", self.key, self.edited(), reason="他說我太正經")
        self.assertTrue(ok, msg)
        self.assertNotEqual(XP.working_text(self.db), given())
        # 這一代還是舊的（不破快取），下一代才併進來
        self.assertEqual(XP.applied_text(self.db), given())
        self.assertEqual(XP.pending(self.db), 1)
        XP.begin_generation(self.db)
        self.assertEqual(XP.applied_text(self.db), XP.working_text(self.db))
        self.assertEqual(XP.pending(self.db), 0)
        kinds = [v["kind"] for v in XP.versions(self.db)]
        self.assertEqual(kinds, ["edit", "preevo", "seed"])
        # 退回演化前：新的一版，舊版都還在
        before = [v["id"] for v in XP.versions(self.db) if v["kind"] == "preevo"][0]
        ok, _ = XP.rollback(self.db, before)
        self.assertTrue(ok)
        self.assertEqual(XP.working_text(self.db), given())
        self.assertEqual([v["kind"] for v in XP.versions(self.db)], ["rollback", "edit", "preevo", "seed"])

    def test_formal_initial_is_the_preevo_text_not_todays(self):
        ok, _ = XP.save_preevo(self.db, self.tmp / "pre")
        self.assertTrue(ok)
        XP.set_option(self.db, "u", "persona_self_write", "on")
        ok, message = XP.write_section(self.db, "u", self.key, self.edited())
        self.assertTrue(ok, message)
        today = XP.working_text(self.db)
        ok, message = XP.save_formal_initial(self.db, self.tmp / "pre", {"model": "claude-haiku-5-5"}, self.tmp / "init")
        self.assertTrue(ok, message)
        self.assertEqual(raw(self.tmp / "init/files/persona_self.md"), raw(self.tmp / "pre/files/persona_self.md"))
        manifest = json.loads((self.tmp / "init/MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["kind"], manifest["decision"]["model"]), ("initial", "claude-haiku-5-5"))
        self.assertEqual(XP.working_text(self.db), today)  # 只存一份，她現在的樣子不動
        XP.begin_generation(self.db, sync=False)
        self.assertEqual(XP.applied_text(self.db), today)  # 下一代會話也不能退回演化前
        self.assertFalse(XP.save_formal_initial(self.db, self.tmp / "pre", {}, self.tmp / "again")[0])
        self.assertFalse((self.tmp / "again").exists())

    def test_formal_initial_refuses_a_changed_preevo(self):
        XP.save_preevo(self.db, self.tmp / "pre")
        with open(self.tmp / "pre/files/persona_self.md", "a", encoding="utf-8", newline="") as handle:
            handle.write("多一行")
        ok, _ = XP.save_formal_initial(self.db, self.tmp / "pre", {}, self.tmp / "init")
        self.assertFalse(ok)
        self.assertFalse(XP.initial_saved(self.db))

    def test_write_refusals(self):
        text = raw(PERSONA)
        if len(text) < 4000:   # 短的人設（範本）補一節，才碰得到「全部太長」
            long = self.tmp / "persona.md"
            long.write_text(text + "\n## 補長\n\n" + "字" * (4500 - len(text)) + "\n", encoding="utf-8", newline="")
            self.db = memdb()
            XP.seed(self.db, long)
        XP.save_preevo(self.db, self.tmp / "init")
        XP.set_option(self.db, "u1", "persona_self_write", "on")
        self.assertIn("標題", XP.write_section(self.db, "u1", self.key, "## 改標題\r\n內容")[1])
        self.assertIn("沒有這一節", XP.write_section(self.db, "u1", "nope", "## x\r\ny")[1])
        self.assertIn("空", XP.write_section(self.db, "u1", self.key, "  ")[1])
        self.assertIn("沒變", XP.write_section(self.db, "u1", self.key, self.body)[1])
        self.assertIn("這一節太長", XP.write_section(self.db, "u1", self.key, self.edited("字" * 1600))[1])
        XP.set_option(self.db, "u1", "persona_section_max", "3000")
        XP.set_option(self.db, "u1", "persona_total_max", "5000")
        self.assertIn("全部", XP.write_section(self.db, "u1", self.key, self.edited("字" * 1200))[1])
        self.assertEqual([v["kind"] for v in XP.versions(self.db)], ["preevo", "seed"])  # 擋下的不留版

    def test_rollback_unknown(self):
        self.assertFalse(XP.rollback(self.db, 999)[0])


class PrefixTest(unittest.TestCase):
    def test_order_and_no_volatile_bits(self):
        db = memdb()
        XP.seed(db)
        system = XP.system_prefix(db, "u1", card="他喜歡陶藝。")
        principles = XP.principles_text()
        self.assertTrue(system.startswith(principles))
        self.assertLess(system.index(principles), system.index("## 你是誰"))
        self.assertLess(system.index("## 你是誰"), system.index("他喜歡陶藝。"))
        self.assertTrue(system.endswith(XP.SEGMENT_NOTE))
        for bad in ("DeepSeek Harness", "AGENTS.md", "You are an AI agent", "第 1 版", "persona_versions"):
            self.assertNotIn(bad, system)

    def test_principles_are_the_file(self):  # 裡面寫了哪幾條：test_persona_words
        text = XP.principles_text()
        self.assertIn("誠實", text)
        self.assertEqual(text, her_name.in_file(raw(XP.PRINCIPLES)).strip())

    def test_generation_key_only_readonly_parts(self):
        db = memdb()
        XP.seed(db)
        key = XP.generation_key("原則", "卡")
        self.assertEqual(key, XP.generation_key("原則", "卡"))
        self.assertNotEqual(key, XP.generation_key("原則改了", "卡"))
        self.assertNotEqual(key, XP.generation_key("原則", "卡改了"))


class PanelTest(unittest.TestCase):
    def test_settings_ranges(self):
        db = memdb()
        state = XP.panel_state(db, "u1")
        self.assertEqual({n: state[n] for n in XP.SETTINGS},
                         {"persona_self_write": "off", "persona_section_max": "1500", "persona_total_max": "6000",
                          "persona_weekly_delta_chars": "800"})
        self.assertIn("不認得", XP.set_option(db, "u1", "persona_section_max", "99"))
        self.assertIn("不認得", XP.set_option(db, "u1", "persona_total_max", "abc"))
        self.assertIn("不認得", XP.set_option(db, "u1", "nope", "on"))
        self.assertIn("8000", XP.set_option(db, "u1", "persona_total_max", "8000"))

    def test_the_page_and_act(self):
        page = line_control_page.PAGE
        self.assertIn("drawPersona", page)
        self.assertIn("persona_self_write", page)
        self.assertIn("C.labels", page)  # 現場段的設定照 xl_scene.SETTINGS 畫出來
        db = memdb()
        msg = asyncio.run(line_web_panel.act(db, None, "u1", {"op": "persona_section_max", "value": "3000"}, {}))
        self.assertIn("3000", msg)
        self.assertEqual(XP.setting(db, "u1", "persona_section_max"), "3000")
        msg = asyncio.run(line_web_panel.act(db, None, "u1", {"op": "ob_errors_n", "value": "8"}, {}))
        self.assertIn("8", msg)
        XP.seed(db)
        msg = asyncio.run(line_web_panel.act(db, None, "u1", {"op": "persona_rollback", "value": "1"}, {}))
        self.assertIn("退回", msg)


if __name__ == "__main__":
    unittest.main()

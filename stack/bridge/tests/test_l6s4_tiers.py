"""三層分離、專家區搜尋自動展開、「只看改過的」篩選與自主生活呈現。"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import settings_doc_fixture as F  # noqa: I100, E402

import her_name  # noqa: E402
import line_control_page as C  # noqa: E402
import line_memory_backup  # noqa: E402
import panel_presets  # noqa: E402
import settings_doc  # noqa: E402

HARNESS = Path(__file__).with_name("l6s4_tiers_harness.js")


@unittest.skipUnless(F.node(), "沒有 node，跳過 L6 第四段互動測試")
class L6Stage4TierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch.object(line_memory_backup, "MIRROR", line_memory_backup.HOME_MIRROR):   # 說明表寫的預設就是這個
            pristine = F.full_state()
        if "herword" in pristine:   # 測試環境選了「她」，這裡要的是還沒選過的樣子
            pristine["herword"]["value"] = her_name.ANY
        mutated = json.loads(json.dumps(pristine, ensure_ascii=False))
        mutated["voice"] = "off"
        if pristine["evals"]:   # 沒有考題就沒有每週評測，拿同一層的另一個設定來測
            cls.sys_op, mutated["evals"]["auto"] = "eval_auto", False
        else:
            cls.sys_op, mutated["lookup"]["anchor"] = "lookup_anchor", not pristine["lookup"]["anchor"]
        mutated["deepcfg"]["recheck"] = False
        # 頁面不認得的欄位就算有資料，也不進「只看改過的」或搜尋索引
        mutated["unknown"] = {
            "ready": True, "active": False, "name": "測試",
        }
        mutated["ownlife"]["decisions"] = [
            {"id": 1, "day": "2026-12-09", "at": 1700000000.0, "hhmm": "10:15", "stage": "what_now",
             "action": "read", "label": "上網找文章或影片看", "topic": "SQLite WAL", "reason": "想了解併發機制"},
        ]
        mutated["ownlife"]["mind"] = [
            {"id": 2, "kind": "想做／想看", "domain": "life", "what": "研究 Polars 向量索引",
             "why": "早上看到的點子", "state": "想做"},
        ]
        with tempfile.TemporaryDirectory() as td:
            p_html = Path(td, "page.html")
            p_pristine = Path(td, "pristine.json")
            p_mutated = Path(td, "mutated.json")
            p_html.write_text(C.PAGE, encoding="utf-8")
            p_pristine.write_text(json.dumps(pristine, ensure_ascii=False), encoding="utf-8")
            p_mutated.write_text(json.dumps(mutated, ensure_ascii=False), encoding="utf-8")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                [F.node(), str(HARNESS), str(p_html), str(p_pristine), str(p_mutated), cls.sys_op],
                capture_output=True, text=True, encoding="utf-8", timeout=120, creationflags=flags,
            )
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout)[-2000:])
        cls.out = json.loads(res.stdout)

    def test_no_errors(self):
        self.assertNotIn("fatal", self.out)
        self.assertEqual(self.out["errors"], [])

    def test_all_six_subtabs_have_collapsed_expert_tiers(self):
        secs = self.out["exp_sections"]
        for tab in ("chat", "mem", "pet", "voice", "remind", "sys"):
            info = secs[tab]
            self.assertEqual(info["found"], 1, f"{tab} 應有 1 個 exp_{tab} 第三層摺疊")
            self.assertFalse(info["open_by_default"], f"exp_{tab} 預設應收起")
            self.assertGreaterEqual(info["tier2_cards"], 1, f"{tab} 第二層至少應有常用卡")
            self.assertGreaterEqual(info["tier3_cards"], 1, f"{tab} 第三層應收納專家卡")

    def test_search_tier3_opens_enclosing_exp_section(self):
        targets = self.out["tier3_search_targets"]
        for op, expect_tab, expect_exp in (
            ("ob_fallback_probe_min", "chat", "exp_chat"),
            ("k_sw_month_chapter", "mem", "exp_mem"),
            ("pet_s_n1_gravity", "pet", "exp_pet"),
            ("pet_s_tts_model", "voice", "exp_voice"),
            (self.sys_op, "sys", "exp_sys"),
        ):
            self.assertIsNotNone(targets[op], op)
            self.assertEqual(targets[op]["tab"], expect_tab, op)
            self.assertIn(expect_exp, targets[op]["opens"], op)
        self.assertEqual(self.out["after_jump_eval"], {"tab": "sys", "exp_sys_open": True, "sq": ""})

    def test_changed_only_filter_accurate(self):
        self.assertEqual(self.out["pristine_changed"], [])
        ops = [x["op"] for x in self.out["mutated_changed"]]
        self.assertEqual(set(ops), {"voice", self.sys_op, "deepcfg_recheck"})
        self.assertIn("只看改過的（3）", self.out["chg_btn_label"])
        self.assertEqual(self.out["go_see_count"], 3)
        self.assertIn("和預設不一樣的設定", self.out["chg_view_text"])
        self.assertIn("語音回覆", self.out["chg_view_text"])
        self.assertIn(settings_doc.ROWS[self.sys_op][1], self.out["chg_view_text"])
        self.assertIn("成稿再核對數字和否定詞", self.out["chg_view_text"])
        self.assertEqual(self.out["after_gosee"], {"tab": "sys", "chg_only": False, "exp_sys_open": True})

    def test_ownlife_decisions_mind_and_no_city_hint(self):
        self.assertIn("今天自己做的決定（1）", self.out["sys_text"])
        self.assertIn("上網找文章或影片看（SQLite WAL）", self.out["sys_text"])
        self.assertIn("想了解併發機制", self.out["sys_text"])
        self.assertIn("心裡掛著的事（1）", self.out["sys_text"])
        self.assertIn("研究 Polars 向量索引", self.out["sys_text"])
        self.assertNotIn("每天排幾段日常", self.out["chat_xllife_text"])
        self.assertIn("都是她自己決定，這裡只看不調", self.out["chat_xllife_text"])


class PanelPresetsAllDefTests(unittest.TestCase):
    def test_all_def_excludes_standby_and_dynamic(self):
        all_def = panel_presets.data()["all_def"]
        self.assertGreater(len(all_def), 360)  # 設定大多還在：拿掉沒人讀的之後約 400 個
        self.assertFalse([k for k in all_def if k.startswith("standby_")])
        for k in settings_doc.DYNAMIC:
            self.assertNotIn(k, all_def)
        # xl_scene 那一項沒人讀
        self.assertNotIn("ob_scene_handoff_chars", all_def)
        self.assertNotIn("ob_handoff_chars", all_def)
        # 不得有任何 HTML/JS 語法錯誤或寫死色碼
        self.assertNotRegex(C.PAGE, re.compile(r"\.flt\{[^}]*#[0-9A-Fa-f]{3,}"))


if __name__ == "__main__":
    unittest.main()

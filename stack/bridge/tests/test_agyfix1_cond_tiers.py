"""
ob_handoff_chars 撞名已拆成兩個鍵（xl_scene 改 ob_scene_handoff_chars），各自比對、不誤報；說明表不再有重複的字典鍵。"""
from __future__ import annotations

import ast
import collections
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import settings_doc_fixture as F  # noqa: I100, E402

import line_control_page as C  # noqa: E402
import line_memory_backup  # noqa: E402
import panel_presets  # noqa: E402

HERE = Path(__file__).resolve().parent
OPS_HARNESS = HERE / "panel_ops_harness.js"

# 跑在 node 假 DOM：每個情境一份狀態，回傳 changedItems() 的 [op, cur]；synthetic 直接塞 CIX 測 isDefMatch 邏輯
JS = r"""
"use strict";
const fs = require("fs"), vm = require("vm");
const [harness, pagePath, casesPath] = process.argv.slice(2);
const H = require(harness);
const html = fs.readFileSync(pagePath, "utf-8");
const cases = JSON.parse(fs.readFileSync(casesPath, "utf-8"));
(async () => {
  const out = { errors: H.errors, cases: {} };
  for (const [name, state, inject] of cases) {
    H.setState(state);
    const env = H.makeEnv();
    vm.runInContext(H.script(html), env.ctx, { filename: "line_control_page.js" });
    for (let i = 0; i < 5; i++) await H.tick();
    const R = c => vm.runInContext(c, env.ctx);
    R("searchIndex()");
    if (inject) R("CIX=" + JSON.stringify(inject));
    out.cases[name] = R("changedItems().map(x=>[x.op,String(x.cur)])");
  }
  process.stdout.write(JSON.stringify(out));
})().catch(e => process.stdout.write(JSON.stringify({ fatal: String(e && e.stack || e) })));
"""


def run_cases(page_html, cases):
    with tempfile.TemporaryDirectory() as td:
        p_js, p_html, p_cases = Path(td, "h.js"), Path(td, "page.html"), Path(td, "cases.json")
        p_js.write_text(JS, encoding="utf-8")
        p_html.write_text(page_html, encoding="utf-8")
        p_cases.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run([F.node(), str(p_js), str(OPS_HARNESS), str(p_html), str(p_cases)],
                             capture_output=True, text=True, encoding="utf-8", timeout=120, creationflags=flags)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout)[-2000:])
    return json.loads(res.stdout)


def build_cases():
    with mock.patch.object(line_memory_backup, "MIRROR", line_memory_backup.HOME_MIRROR):   # 說明表寫的預設就是這個；測試時的預設跟著暫存資料庫走
        base = F.full_state()
        base["herword"]["value"] = __import__("her_name").ANY

    def mut(fn):
        s = json.loads(json.dumps(base, ensure_ascii=False))
        fn(s)
        return s

    def host900(s):  # xl_host 自己那格不是預設
        s["xlhost"]["ob_handoff_missed"] = "off"

    def workdir_custom(s):
        s["obagents"]["workdir"]["value"] = r"D:\some\folder"

    split = [{"op": "reachout", "cur": "heartbeat", "tab": "chat", "path": "a", "label": "x", "opens": []},
             {"op": "reachout", "cur": "off", "tab": "sys", "path": "b", "label": "x", "opens": []}]
    same_default = [dict(split[0]), dict(split[1], cur="heartbeat")]
    return [
        ["pristine", base, None],
        ["host900", mut(host900), None],
        ["workdir_custom", mut(workdir_custom), None],
        ["split", base, split],
        ["same_default", base, same_default],
    ]


@unittest.skipUnless(F.node(), "沒有 node，跳過")
class ChangedOnlyMultiControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = run_cases(C.PAGE, build_cases())

    def ops(self, name):
        return {op: cur for op, cur in self.out["cases"][name]}

    def test_no_errors(self):
        self.assertNotIn("fatal", self.out)
        self.assertEqual(self.out["errors"], [])

    def test_pristine_has_no_false_positive(self):
        self.assertEqual(self.out["cases"]["pristine"], [])

    def test_any_control_differs_counts_as_changed(self):
        self.assertEqual(self.ops("split"), {"reachout": "off"})
        self.assertEqual(self.out["cases"]["same_default"], [])

    def test_handoff_chars_each_card_checked(self):
        self.assertEqual(self.ops("host900"), {"ob_handoff_missed": "off"})

    def test_empty_custom_input_is_not_a_signal(self):
        self.assertEqual(self.ops("workdir_custom"), {"ob_workdir": r"D:\some\folder"})


class SharedKeyDefaultsTests(unittest.TestCase):
    def test_colliding_key_split(self):
        data = panel_presets.data()
        self.assertNotIn("ob_handoff_chars", data["all_def"])  # 便條她自己寫，字數上限刪掉
        self.assertNotIn("ob_handoff_remind", data["all_def"])
        self.assertEqual(data["all_def"]["ob_handoff_missed"], "100")
        self.assertNotIn("ob_scene_handoff_chars", data["all_def"])  # 沒人讀，拿掉
        self.assertEqual(data["all_def_alt"], {})

    def test_settings_doc_rows_has_no_duplicate_dict_keys(self):
        src = (HERE.parent / "settings_doc_rows.py").read_text(encoding="utf-8")
        dups = []
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Dict):
                keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
                dups += [k for k, n in collections.Counter(keys).items() if n > 1]
        self.assertEqual(dups, [])


if __name__ == "__main__":
    unittest.main()

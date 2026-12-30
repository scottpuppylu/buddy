"""她改自己工作資料夾裡的檔之前，程式先留一份舊的；留不成就老實跟她說，不擋她動手。

外掛 xl-keep-old 用 node 實跑，檔案在系統暫存區；引擎那邊只看有沒有掛上、給的資料夾對不對。"""
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import test_dsh_onebrain as tob  # noqa: F401  # deepseek_harness 替身要先放好
import dsh_service
import line_authz
import xl_hands

PLUGIN = Path(__file__).resolve().parents[2] / "dsh-plugins" / "xl-keep-old" / "index.js"
HARNESS = r"""
import { pathToFileURL } from 'node:url';
import { readFileSync, writeFileSync } from 'node:fs';
const [plugin, plan] = process.argv.slice(2);
const { config, steps } = JSON.parse(readFileSync(plan, 'utf8'));
const mod = await import(pathToFileURL(plugin).href);
const on = {};
mod.apply({ on: (n, f) => { on[n] = f; } }, config);
const out = [];
let n = 0;
for (const { name, args, then } of steps) {
  const exec = { name, arguments: args ?? {}, callId: `c${++n}` };
  const allowed = await on['tools/pre-execute'](exec, async () => ({ kind: 'allow' }));
  for (const [path, text] of Object.entries(then ?? {})) writeFileSync(path, text);
  const after = await on['tools/post-execute'](exec, {}, async () => ({ kind: 'accept' }));
  out.push([allowed.kind, after.kind, (after.additionalContexts ?? []).map((m) => [m.role, typeof m.id, m.content[0].text])]);
}
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class KeepOld(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="keepold-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home, self.undo = self.tmp / "工作 資料夾", self.tmp / "undo"
        (self.home / "日記").mkdir(parents=True)
        self.note = self.home / "日記" / "燈塔.md"
        self.note.write_text("第一版", encoding="utf-8")

    def run_steps(self, *steps, **config):
        (self.tmp / "h.mjs").write_text(HARNESS, encoding="utf-8")
        (self.tmp / "plan.json").write_text(json.dumps({"config": {"folder": str(self.home), "undo": str(self.undo), **config}, "steps": [
            {"name": name, "args": args, "then": {str(k): v for k, v in then.items()}} for name, args, then in steps]}), encoding="utf-8")
        ran = subprocess.run(["node", str(self.tmp / "h.mjs"), str(PLUGIN), str(self.tmp / "plan.json")], capture_output=True, text=True,
                             encoding="utf-8", timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(ran.returncode, 0, ran.stderr)
        out = json.loads(ran.stdout)
        self.assertEqual({(a, b) for a, b, _n in out}, {("allow", "accept")})   # 從來不擋
        return [[text for _r, _i, text in notes] for _a, _b, notes in out]

    def old(self, name="燈塔.md"):
        return sorted(p.read_text(encoding="utf-8") for p in self.undo.rglob(name))

    def test_write_and_edit_keep_what_was_there(self):
        for tool in ("write", "edit"):
            notes = self.run_steps((tool, {"file_path": str(self.note)}, {self.note: f"{tool} 改的"}))
            self.assertEqual(notes, [[]])
        self.assertEqual(self.old(), ["write 改的", "第一版"])
        self.assertEqual(self.note.read_text(encoding="utf-8"), "edit 改的")
        kept = next(self.undo.rglob("燈塔.md")).relative_to(self.undo).parts
        self.assertRegex(kept[0], r"^\d{8}-\d{6}$")   # clean_undo 認得
        self.assertEqual(kept[1:], (self.note.drive.strip(":"), *self.note.parts[1:]))

    def test_a_command_keeps_the_whole_folder_once(self):
        other = self.home / "清單.txt"
        other.write_text("牛奶", encoding="utf-8")
        self.run_steps(("pwsh", {"command": "x"}, {self.note: "指令改的"}), ("pwsh", {"command": "Get-ChildItem"}, {}),
                       ("mcp__windows__PowerShell", {"command": "y"}, {}))
        self.assertEqual((self.old(), self.old("清單.txt")), (["指令改的", "第一版"], ["牛奶"]))   # 沒變的只有一份
        self.run_steps(("pwsh", {"command": "z"}, {}))   # 引擎重開過也不再留一次
        self.assertEqual(len(self.old("清單.txt")), 1)

    def test_only_what_changes_things_in_her_folder(self):
        his = self.tmp / "他的.txt"
        his.write_text("他的", encoding="utf-8")
        notes = self.run_steps(("read", {"file_path": str(self.note)}, {}), ("write", {"file_path": str(his)}, {}),
                               ("write", {"file_path": str(self.home / "新的.md")}, {}), ("mcp__mylog__hands", {"do": "修改"}, {}))
        self.assertEqual((notes, self.undo.exists()), ([[]] * 4, False))

    def test_says_so_when_it_could_not(self):
        big = self.home / "影片.bin"
        big.write_text("x" * 64, encoding="utf-8")
        first, again = self.run_steps(("pwsh", {}, {}), ("pwsh", {}, {}), maxFile=32)
        self.assertIn("影片.bin（太大）", first[0])
        self.assertIn("不是他說的話", first[0])
        self.assertEqual((again, self.old()), ([], ["第一版"]))   # 同一個只講一次，別的照留
        self.undo.rename(self.tmp / "gone")
        self.undo.write_text("這裡是一個檔，資料夾建不起來", encoding="utf-8")
        self.assertIn("燈塔.md（複製不成：", self.run_steps(("edit", {"file_path": str(self.note)}, {}))[0][0])

    def test_nothing_there_yet(self):
        shutil.rmtree(self.home)
        self.assertEqual(len(self.run_steps(("pwsh", {}, {}))[0]), 1)   # 資料夾不見了：說一次，不擋

    def test_old_ones_are_cleaned_by_the_same_rule(self):
        self.run_steps(("pwsh", {}, {}))
        self.assertEqual(line_authz.clean_undo(3, self.undo, now=time.time() + 4 * 86400), 1)
        self.run_steps(("pwsh", {}, {}))
        self.assertEqual(self.old(), ["第一版"])   # 舊的被清掉了，下次動手前再留


class Mounted(tob.RuntimeTests):
    def rows(self, name):
        ob = self.profiles()
        spec = ob.specs[name]
        text = dsh_service.build_ob_patch(spec, ob.group_dir("main"), dsh_service.own_native(spec), cwd=Path("D:/她的資料夾"))
        return {row["insert"][0]["id"]: row["insert"][0]["config"] for row in map(json.loads, (
            line[2:] for line in text.splitlines() if line.startswith("- {"))) if row.get("insert")}

    def test_where_it_is_mounted(self):
        self.assertEqual(self.rows("main")["xl-keep-old"], {"folder": str(Path("D:/她的資料夾")), "undo": str(dsh_service.UNDO_DIR)})
        for name in ("limited", "deep"):   # 只能讀的不用
            self.assertNotIn("xl-keep-old", self.rows(name))

    def test_the_same_place_as_hands(self):
        self.assertEqual(Path(dsh_service.UNDO_DIR), Path(line_authz.UNDO_DIR))

    def test_missing_plugin_is_not_the_end(self):
        with mock.patch.object(dsh_service, "OWN_PLUGINS", Path("D:/沒有這裡")):
            self.assertEqual(dsh_service.own_native(self.profiles().specs["main"]), [])


for _name in [n for n in dir(tob.RuntimeTests) if n.startswith("test_")]:  # 只借工具，不重跑它的題
    setattr(Mounted, _name, None)


class Told(unittest.TestCase):
    def test_she_knows_the_program_keeps_the_old_one(self):
        said = xl_hands.SPEC["description"]  # 每輪的附註不再說，工具說明本來就有
        self.assertIn("修改之前它先留一份舊的", said)
        self.assertNotIn("dsh-undo", said)   # 不叫她自己去備份區寫東西
        self.assertIn("不用自己備份", xl_hands.SPEC["description"])


if __name__ == "__main__":
    unittest.main()

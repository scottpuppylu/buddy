"""情境卡、預設組（preset_apply）、步進器、時間條、「改過」記號、搜尋。

- 第一層和預設組只用說明表（settings_doc.ROWS）已經有的鍵，不新增鍵；預設組的值在各鍵原本的範圍內。
- preset_apply 後端：只收白名單鍵、最多 8 項；逐項走原本的動作；部分失敗回報「失敗」；子動作丟錯算失敗不整包壞。
- 控制頁才有第一層；舊頁不受影響。
- 用 node 真的把首頁畫出來按按鈕（l6s3_scenes_harness.js），看送給後端的 {op, value}。
"""
import asyncio
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import line_control_page as C  # noqa: E402
import line_web_panel as P  # noqa: E402
import panel_presets  # noqa: E402
import settings_doc  # noqa: E402
import settings_doc_fixture as F  # noqa: E402
from test_line_web_panel import Hooks, act, database  # noqa: E402

HARNESS = Path(__file__).with_name("l6s3_scenes_harness.js")


def _range_ok(op, value):
    """預設組的值要落在說明表寫的範圍裡（數字看最小～最大；開關看 on/off）。"""
    row = settings_doc.ROWS[op]
    rng = str(row[3])
    nums = [int(x) for x in re.findall(r"\d+", rng)]
    if value in ("on", "off"):
        return "開" in rng or "關" in rng or "on" in rng or not nums
    if value.isdigit() and len(nums) >= 2:
        return nums[0] <= int(value) <= nums[-1]
    return True


class Layer1DataTests(unittest.TestCase):
    def test_layer1_and_preset_ops_exist(self):
        for op in panel_presets.layer1_ops():
            self.assertIn(op, settings_doc.ROWS, op)
        for op in panel_presets.allowed_ops():
            self.assertIn(op, settings_doc.ROWS, op)

    def test_six_scenes_about_25_controls(self):
        self.assertEqual(len(panel_presets.SCENES), 6)
        self.assertTrue(18 <= len(panel_presets.layer1_ops()) <= 30, len(panel_presets.layer1_ops()))

    def test_reach_presets_only_quiet_has_numbers(self):
        """傳幾則由她自己決定；0 寫成「不限」不寫「0 則」。"""
        levels = {row[0]: row[3] for row in panel_presets.PRESETS["reach"][1]}
        self.assertEqual((levels["quiet"]["dlv_proactive_daily"], levels["quiet"]["dlv_proactive_gap"]), ("1", "240"))
        self.assertEqual(set(levels), {"quiet", "normal"})  # 「多一點」和「平常」只差沒人讀的間隔，已拿掉
        said = panel_presets.describe(levels["normal"])
        self.assertIn("不限", said)
        self.assertNotIn(" 0 ", said)

    def test_preset_values_in_range(self):
        for pid, (_title, levels) in panel_presets.PRESETS.items():
            self.assertIn(len(levels), (2, 3), pid)
            ops = {tuple(sorted(values)) for *_x, values in levels}
            self.assertEqual(len(ops), 1, f"{pid} 每一檔要改同一組鍵")
            for _k, _emoji, _label, values in levels:
                for op, v in values.items():
                    self.assertIsInstance(v, str)
                    self.assertTrue(_range_ok(op, v), f"{pid} {op}={v} 超出 {settings_doc.ROWS[op][3]}")

    def test_l1_only_in_control_page(self):
        self.assertIn("const L1=", C.PAGE)
        self.assertNotIn("/*L1_META*/", C.PAGE)
        meta = json.loads(panel_presets.page_js().removeprefix("const L1=").rstrip().rstrip(";"))
        self.assertEqual([s[0] for s in meta["scenes"]], ["talk", "reach", "work", "mem", "spend", "life"])
        self.assertTrue(all(":" not in k for k in meta["names"]))


class ParseTests(unittest.TestCase):
    def test_accepts_whitelisted(self):
        label, items = panel_presets.parse({"label": " 安靜 一點 ", "items": [["dlv_proactive_daily", 1], ["dlv_chat_split", "on"]]})
        self.assertEqual(label, "安靜 一點")
        self.assertEqual(items, [("dlv_proactive_daily", "1"), ("dlv_chat_split", "on")])

    def test_rejects(self):
        bad = [
            None, "x", {"items": "x"}, {"items": []},
            {"items": [["dlv_proactive_daily", "1"]] * 9},
            {"items": [["model", "x"]]},  # 不在白名單
            {"items": [["preset_apply", {"items": []}]]},  # 不能巢狀
            {"items": [["no_such_name", "x"]]},
            {"items": [["dlv_chat_split", True]]},  # bool 不收
            {"items": [["dlv_chat_split", "on"], ["dlv_chat_split", "off"]]},  # 重複
            {"items": [["dlv_chat_split", "x" * 21]]},
            {"items": [["dlv_chat_split"]]},
            {"items": [{"op": "dlv_chat_split"}]},
        ]
        for value in bad:
            out = panel_presets.parse(value)
            self.assertIsInstance(out, str, value)
            self.assertTrue(panel_presets.failed(out), out)

    def test_summary_words(self):
        ok = panel_presets.summary("平常", [("dlv_chat_split", "好")], [])
        self.assertFalse(panel_presets.failed(ok), ok)
        part = panel_presets.summary("平常", [("dlv_chat_split", "好")], [("dlv_proactive_gap", "不能小於 30")])
        self.assertIn("失敗", part)
        self.assertIn("其他 1 項改好了", part)


class PresetActTests(unittest.TestCase):
    """preset_apply 逐項呼叫原本的 act（patch 掉子動作，只看流程）。"""

    def setUp(self):
        self.db = database()
        self.orig = P.act
        self.calls = []

    def tearDown(self):
        P.act = self.orig

    def _patch(self, answer):
        orig, calls = self.orig, self.calls

        async def fake(db, webui, sender, body, hooks):
            if body.get("op") == "preset_apply":
                return await orig(db, webui, sender, body, hooks)
            calls.append((body["op"], body["value"]))
            return answer(body["op"], body["value"])
        P.act = fake

    def _run(self, items, label="試試"):
        return asyncio.run(P.act(self.db, None, "u1", {"op": "preset_apply", "value": {"label": label, "items": items}},
                                 Hooks()))

    def test_all_ok(self):
        self._patch(lambda op, v: f"{op} 改成 {v}。")
        said = self._run([["dlv_proactive_daily", "1"], ["dlv_proactive_gap", "240"], ["dlv_chat_split", "on"]])
        self.assertEqual(self.calls, [("dlv_proactive_daily", "1"), ("dlv_proactive_gap", "240"), ("dlv_chat_split", "on")])
        self.assertEqual(said, "已套用「試試」：改了 3 項。")

    def test_partial_failure(self):
        self._patch(lambda op, v: "不能小於 30 分鐘。" if op == "dlv_proactive_gap" else "好。")
        said = self._run([["dlv_proactive_daily", "1"], ["dlv_proactive_gap", "240"], ["dlv_chat_split", "on"]])
        self.assertEqual(len(self.calls), 3)
        self.assertIn("失敗", said)
        self.assertIn("其他 2 項改好了", said)

    def test_exception_counts_as_failed(self):
        def boom(op, v):
            if op == "discord_rp_timing":
                raise ValueError("bad")
            return "好。"
        self._patch(boom)
        said = self._run([["dlv_chat_split", "on"], ["discord_rp_timing", "開"], ["rp_quote_reply", "on"]])
        self.assertEqual(len(self.calls), 3, "丟錯的那一項之後還要繼續")
        self.assertIn("1 項失敗", said)

    def test_bad_value_never_calls_sub_act(self):
        self._patch(lambda op, v: "好。")
        said = self._run([["model", "x"]])
        self.assertEqual(self.calls, [])
        self.assertTrue(panel_presets.failed(said))


class PresetRealDbTests(unittest.TestCase):
    """不 patch：每一檔預設組的值，原本的動作都收（真的寫進記憶體 DB）。"""

    def test_every_level_accepted(self):
        import discord_routes  # noqa: PLC0415
        for pid, (_title, levels) in panel_presets.PRESETS.items():
            for k, _emoji, label, values in levels:
                db = database()

                async def discord_op(op, value, db=db):  # 跟 app.discord_op 同一個寫法，只是不看 Discord 有沒有開
                    return discord_routes.set_setting(db, "u1", op, value)
                said = act(db, "preset_apply", {"label": label, "items": [[op, v] for op, v in values.items()]},
                           {"discord_op": discord_op})
                self.assertFalse(panel_presets.failed(said), f"{pid}/{k}: {said}")
                self.assertIn(f"改了 {len(values)} 項", said)


@unittest.skipUnless(F.node(), "沒有 node")
class ScenesHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        state = F.full_state()
        state["voice"] = "off"  # 讓「她怎麼說話」那張卡有一個改過的鍵
        with tempfile.TemporaryDirectory() as tmp:
            page, st = Path(tmp, "page.html"), Path(tmp, "state.json")
            page.write_text(C.PAGE, encoding="utf-8")
            st.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.run([F.node(), str(HARNESS), str(page), str(st)], capture_output=True, text=True,
                                 encoding="utf-8", timeout=120, creationflags=flags)
        if out.returncode != 0:
            raise RuntimeError(out.stderr[-2000:])
        cls.out = json.loads(out.stdout)

    def test_no_errors(self):
        self.assertNotIn("fatal", self.out)
        self.assertEqual(self.out["errors"], [])

    def test_six_cards_in_order(self):
        names = ["她怎麼說話", "她多常找你", "做事和工具", "她記多少", "花多少錢", "她自己的生活"]
        self.assertEqual(len(self.out["scenes"]), 6)
        for got, want in zip(self.out["scenes"], names):
            self.assertIn(want, got)
        for more in self.out["scene_more"]:
            self.assertIn("細調", more)

    def test_quick_card_no_duplicates(self):
        for word in ("語音", "工作模式", "深度"):
            self.assertNotIn(word, self.out["quick"])

    def test_changed_dot_and_reset(self):
        self.assertTrue(self.out["voice_dot"])
        self.assertEqual(self.out["dots"], ["改過"])
        self.assertEqual(self.out["reset_sent"], [{"op": "voice", "value": settings_doc.ROWS["voice"][2]}])

    def test_steppers(self):
        self.assertEqual(self.out["step_ops"], ["spend_cap_claude", "spend_cap_deepseek"])
        minus, plus = self.out["step_sent"]
        self.assertEqual(minus, [{"op": "spend_cap_claude", "value": "19"}])
        self.assertEqual(plus, [{"op": "spend_cap_claude", "value": "21"}])

    def test_preset_confirm_apply_undo(self):
        self.assertEqual(self.out["after_pick_sent"], [], "選一檔只出確認，不送")
        self.assertEqual(len(self.out["confirm"]), 2)
        self.assertTrue(any("→" in line for line in self.out["confirm"]))
        (applied,) = self.out["apply_sent"]
        self.assertEqual(applied["op"], "preset_apply")
        self.assertEqual(applied["value"]["label"], "安靜一點")
        self.assertEqual(dict(applied["value"]["items"]),
                         panel_presets.PRESETS["reach"][1][0][3])
        self.assertIn("復原", self.out["undo_text"])
        (undo,) = self.out["undo_sent"]
        self.assertEqual(undo["value"]["label"], "復原")
        self.assertEqual({op for op, _v in undo["value"]["items"]}, set(dict(applied["value"]["items"])))
        self.assertFalse(self.out["undo_after"])

    def test_search(self):
        self.assertGreater(self.out["search_n"], 0)
        self.assertTrue(all(x["label"] and x["path"] for x in self.out["search"]))
        self.assertGreater(self.out["search_index_n"], 300)
        self.assertIn("找不到", self.out["search_empty"])
        self.assertEqual(self.out["jump"], {"tab": "voice", "sq": ""})


if __name__ == "__main__":
    unittest.main()

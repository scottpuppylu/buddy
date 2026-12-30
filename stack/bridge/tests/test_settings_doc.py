"""設定說明表（settings_doc_rows.py）和兩個設定頁一致：少一個、多一個、預設值不同都要紅。

失敗時照訊息改 stack/bridge/settings_doc_rows.py（新參數：跑 python -X utf8 settings_doc.py --todo 拿骨架）。
只用沙盒假資料；兩頁用 node 假 DOM 真的畫一次（沒有 node 就 skip 那幾項）。
"""
import json
import re
import unittest
from unittest import mock

import settings_doc_fixture as F  # noqa: I100  # 會把 bridge 加進 sys.path

import line_control_page as C
import line_memcheck
import line_style
import settings_doc as D
import settings_doc_rows as R

HOW = "（改 stack/bridge/settings_doc_rows.py；新參數跑 python -X utf8 settings_doc.py --todo 拿骨架）"


class TableVsCode(unittest.TestCase):
    """說明表 vs 各模組自己的設定表（SETTINGS、NUMBERS、SWITCHES…）。"""

    @classmethod
    def setUpClass(cls):
        cls.state = F.full_state()

    def problems(self):
        return D.check(self.state)

    def test_table_matches_code(self):
        self.assertEqual(self.problems(), [], HOW)

    def test_missing_row_is_red(self):
        op = "memtune_" + next(iter(line_memcheck.NUMBERS))
        rows = dict(R.ROWS)
        del rows[op]
        with mock.patch.object(D, "ROWS", rows):
            self.assertTrue(any(op in p and "少了" in p for p in self.problems()))
            self.assertIn(repr(op), D.skeleton(self.state))  # --todo 會印出這一列的骨架

    def test_new_param_in_module_is_red(self):
        with mock.patch.dict(line_style.SETTINGS, {"zz_new": ("新的參數", ("on", "off"), "on")}):
            self.assertTrue(any("style_zz_new" in p and "少了" in p for p in self.problems()))

    def test_extra_row_is_red(self):
        rows = {**R.ROWS, "style_gone": ("她怎麼說話", "已經拿掉的參數", "開", "開／關", "說明")}
        with mock.patch.object(D, "ROWS", rows):
            self.assertTrue(any("style_gone" in p and "多了" in p for p in self.problems()))

    def test_default_changed_in_code_is_red(self):
        key, (label, default, lo, hi) = next(iter(line_memcheck.NUMBERS.items()))
        changed = hi if default != hi else lo
        with mock.patch.dict(line_memcheck.NUMBERS, {key: (label, changed, lo, hi)}):
            self.assertTrue(any(f"memtune_{key} 預設值不同" in p for p in self.problems()))

    def test_default_changed_in_table_is_red(self):
        op = "style_" + next(iter(line_style.SETTINGS))
        category, name, default, rng, text = R.ROWS[op]
        rows = {**R.ROWS, op: (category, name, default + "x", rng, text)}
        with mock.patch.object(D, "ROWS", rows):
            self.assertTrue(any(f"{op} 預設值不同" in p for p in self.problems()))

    def test_range_and_name_changes_are_red(self):
        op = "style_" + next(iter(line_style.SETTINGS))
        category, name, default, rng, text = R.ROWS[op]
        rows = {**R.ROWS, op: (category, name + "x", default, rng + "x", text)}
        with mock.patch.object(D, "ROWS", rows):
            found = self.problems()
        self.assertTrue(any(f"{op} 範圍不同" in p for p in found))
        self.assertTrue(any(f"{op} 名稱不同" in p for p in found))

    def test_category_and_text_are_checked(self):
        op = next(iter(R.ROWS))
        category, name, default, rng, text = R.ROWS[op]
        rows = {**R.ROWS, op: ("不存在的類別", name, default, rng, "TODO 白話說明")}
        with mock.patch.object(D, "ROWS", rows):
            found = self.problems()
        self.assertTrue(any("不在 CATEGORIES" in p for p in found))
        self.assertTrue(any("還沒有白話說明" in p for p in found))

    def test_rows_are_plain_language(self):
        """每列都有類別、名稱、說明；說明不要太長、不要程式名詞。"""
        jargon = re.compile(r"\b(op|key|prompt|regex|json|api)\b", re.I)
        for op, (category, name, _d, _r, text) in {**R.ROWS, **R.FAMILIES}.items():
            self.assertIn(category, R.CATEGORIES, op)
            self.assertTrue(name.strip() and text.strip(), op)
            self.assertLessEqual(len(text), 120, op)
            self.assertIsNone(jargon.search(text), f"{op} 說明有程式名詞：{text}")

    def test_actions_list_is_not_stale(self):
        """按鈕多半要有資料才畫得出來（記憶、提醒…），所以看頁面原始碼裡還有沒有這個名字。"""
        stale = sorted(op for op in D.ACTIONS if op not in C.PAGE)
        self.assertEqual(stale, [], "頁面沒有這些按鈕了，請從 settings_doc.ACTIONS 拿掉")

    def test_actions_and_rows_do_not_overlap(self):
        self.assertEqual(sorted(D.ACTIONS & set(R.ROWS)), [])


class PageReadsTheTable(unittest.TestCase):
    """設定頁嵌的就是這份說明表。"""

    def embedded(self, page):
        self.assertNotIn("/*SETTINGS_DOC*/", page)
        m = re.search(r"const SETTINGS_DOC=(\{.*?\});\n", page)
        self.assertIsNotNone(m)
        return json.loads(m.group(1).replace("<\\/", "</"))

    def test_the_page_embeds_the_table(self):
        new = self.embedded(C.PAGE)
        self.assertEqual(set(new), set(R.ROWS) | {prefix + "*" for prefix in R.FAMILIES})
        for op, text in new.items():
            self.assertEqual(text, D.tip(op if not op.endswith("*") else op[:-1] + "x"))

    def test_tip_has_name_text_default_and_range(self):
        op = "style_" + next(iter(line_style.SETTINGS))
        category, name, default, rng, text = R.ROWS[op]
        tip = D.tip(op)
        for part in (name, text, default, rng):
            self.assertIn(part, tip)
        self.assertEqual(D.tip("no_such_op"), "")


@unittest.skipUnless(F.node(), "沒有 node，跳過實際渲染")
class RenderedPage(unittest.TestCase):
    """用 node 真的把設定頁畫一次（多種狀態），收集它會送給後端的名字，和說明表對帳。"""

    @classmethod
    def setUpClass(cls):
        cls.state = F.full_state()
        cls.live = D.live(cls.state)
        cls.got = F.rendered_ops(F.variants(cls.state))

    def test_render_has_no_errors(self):
        self.assertEqual(self.got["errors"], [])

    def test_every_control_is_in_the_table(self):
        self.assertEqual(sorted(op for op in self.got["ops"] if not D.known(op)), [], f"有說明表不認得的參數 {HOW}")

    def test_every_table_row_is_on_the_page(self):
        self.assertEqual(sorted(set(self.live) - self.got["ops"]), [], "頁面少了這些參數")

    def test_controls_get_the_table_tip(self):
        docs = self.got["docs"]
        self.assertGreater(len(docs), 300)
        for op in sorted(docs):
            if op in R.ROWS or D.family_of(op):
                self.assertEqual(self.got["titles"].get(op), D.tip(op), op)


if __name__ == "__main__":
    unittest.main()

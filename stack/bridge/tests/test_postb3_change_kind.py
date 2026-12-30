"""他改變了，還是記錯了。每種情形一個例句；假資料、暫存資料庫、不叫模型。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import line_facts  # noqa: E402
import line_memory  # noqa: E402
import line_memview  # noqa: E402
import mylog_mcp  # noqa: E402
import need  # noqa: E402
import test_integ_i2_bond as I2  # noqa: E402
import test_integ_i2_extract_bond as X  # noqa: E402
import test_memfix_slots_step6 as M  # noqa: E402
import xl_bond  # noqa: E402
import xl_sort  # noqa: E402


class Fields(M.Base):
    """改口、更正、記錯都由她標（change_kind）：下面每句以前靠「搬到、你記錯了、不對」這類字詞猜。"""

    def go(self, said, new, **extra):
        web = M.FakeWeb(self.ctx)
        self.seed(web, "m1", "每天早上喝有糖豆漿")
        self.run_review(web, [M.msg("u1", "user", said, M.NOW)], [
            {"type": "user", "content": new, "evidence": said, "replace_id": "m1", **extra}])
        why = [r[0] for r in self.ctx.db.execute(
            "SELECT reason FROM memory_validity WHERE memory_id='m1' AND invalid_at IS NOT NULL")]
        self.ctx.db.execute("DELETE FROM memory_validity")
        return [m["content"] for m in web.items.values()], why

    def test_she_says_mistake(self):
        for said in ("你記錯了，我是喝無糖豆漿", "不對，我是說無糖那種", "我剛剛說錯了，是無糖", "欸我從來沒喝過有糖的"):
            with self.subTest(said):
                self.assertEqual(self.go(said, "喝無糖豆漿", change_kind="correction_of_error"), (["喝無糖豆漿"], ["mistake"]))

    def test_she_says_changed(self):
        for said in ("我改喝無糖的了", "最近開始控糖，豆漿都點無糖", "醫生叫我別喝甜的"):
            with self.subTest(said):
                self.assertEqual(self.go(said, "改喝無糖豆漿", change_kind="new_current_value"), (["改喝無糖豆漿"], ["review"]))

    def test_words_alone_change_nothing(self):
        """很像在更正、其實沒有：她沒標，舊的就留著。"""
        for said in ("別記錯了，我明天要去看牙", "不對勁，今天怪怪的", "以前的照片現在看好好笑", "這樣不對嗎"):
            with self.subTest(said):
                contents, why = self.go(said, "他說：" + said)
                self.assertIn("每天早上喝有糖豆漿", contents)
                self.assertEqual(why, [])


class LongTerm(M.Base):
    def go(self, old, said, new, **extra):
        web = M.FakeWeb(self.ctx)
        self.seed(web, "m1", old)
        self.run_review(web, [M.msg("u1", "user", said, M.NOW)], [
            {"type": "user", "content": new, "evidence": said, "replace_id": "m1", "stance": "affirmed", **extra}])
        return web

    def why(self):
        return [r[0] for r in self.ctx.db.execute(
            "SELECT reason FROM memory_validity WHERE memory_id='m1' AND invalid_at IS NOT NULL")]

    def test_mistake_leaves_no_false_past(self):
        web = self.go("喜歡喝有糖豆漿", "你記錯了，我是喝無糖豆漿", "喝無糖豆漿", change_kind="correction_of_error")
        self.assertEqual([m["content"] for m in web.items.values()], ["喝無糖豆漿"])
        self.assertEqual(self.why(), ["mistake"])
        self.assertEqual(self.ctx.past_block("我以前喜歡喝什麼豆漿"), "")
        self.assertEqual(line_facts.invalid_facts(self.ctx.db), [])
        self.assertEqual(line_facts.history(self.ctx.db, "m1")[0]["content"], "喜歡喝有糖豆漿")  # 原文還在，可退回
        self.assertIn("mistake", line_memview.REASON_LABELS)

    def test_no_field_means_both_are_kept(self):
        """她沒說要換（欄位沒填、內容也沒保留舊的）：兩筆並存，舊的不消失。"""
        web = self.go("喜歡喝有糖豆漿", "你記錯了，我都喝無糖的", "都點無糖飲料")
        self.assertEqual(sorted(m["content"] for m in web.items.values()), ["喜歡喝有糖豆漿", "都點無糖飲料"])
        self.assertEqual(self.why(), [])

    def test_real_change_keeps_the_past(self):
        web = self.go("喜歡喝咖啡", "我以前喜歡喝咖啡現在不喝了", "以前喜歡喝咖啡，11/20 說現在不喝了",
                      change_kind="new_current_value")
        self.assertEqual(len(web.items), 1)
        self.assertEqual(self.why(), ["review"])
        self.assertIn("喜歡喝咖啡", self.ctx.past_block("我以前喜歡喝什麼"))

    @need.dictionary
    def test_moved_is_a_change(self):
        self.go("住在嘉義市區", "我搬到桃園了", "住在嘉義市區，11/20 搬到桃園了", change_kind="new_current_value")
        self.assertEqual(self.why(), ["review"])
        self.assertIn("住在嘉義市區", self.ctx.past_block("我以前是不是住嘉義"))

    def test_wrong_label_can_be_undone(self):
        """她亂標「記錯」蓋到另一件事：原文留在版本裡，查得到、退得回（程式不再用字詞猜他有沒有在更正）。"""
        self.go("養的柴犬叫麻糬", "麻糬去打預防針超勇敢", "麻糬打了預防針很勇敢", change_kind="correction_of_error")
        self.assertEqual(line_facts.history(self.ctx.db, "m1")[0]["content"], "養的柴犬叫麻糬")

    def test_unrelated_event_without_a_label_adds_a_row(self):
        web = self.go("養的柴犬叫麻糬", "麻糬去打預防針超勇敢", "麻糬打了預防針很勇敢")
        self.assertIn("養的柴犬叫麻糬", [m["content"] for m in web.items.values()])

    def test_prompt_asks_for_it(self):
        for prompt in (line_memory.EXTRACT_PROMPT, line_memory.review_prompt()):
            self.assertIn("correction_of_error", prompt)
            self.assertIn("new_current_value", prompt)
        self.assertIn("「變了」", xl_sort.SYSTEM)  # 聊完整理那張表用她的話問：變了／記錯
        self.assertIn("「記錯」", xl_sort.SYSTEM)


class Bond(I2.Base):
    def fixed(self, said, new, **extra):
        old = xl_bond.add(self.db, X.OWNER, "him", "他喝有糖豆漿", now=X.NOW - 5 * X.DAY)
        ask, _ = X.asker(X.bond("him", new, fix_of=old, **extra))
        X.run(self.db, said, "好喔", ask)
        return old, xl_bond.scene_block(self.db, X.OWNER, now=X.NOW)

    def test_mistake(self):
        old, scene = self.fixed("你記錯了，我是喝無糖豆漿", "他喝無糖豆漿", change_kind="correction_of_error")
        self.assertIn("他喝無糖豆漿", scene)
        self.assertNotIn("有糖豆漿）", scene)
        self.assertNotIn("記的是", scene)
        self.assertIn("記錯", scene)
        self.assertEqual(xl_bond.get(self.db, old)["text"], "他喝有糖豆漿")

    def test_change(self):
        _, scene = self.fixed("我改成喝無糖豆漿了", "他改喝無糖豆漿", change_kind="new_current_value")
        self.assertIn("記的是：他喝有糖豆漿", scene)
        self.assertNotIn("記錯", scene)

    def test_old_table_without_the_column(self):
        self.db.execute("CREATE TABLE xl_bond (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, "
                        "zone TEXT NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', "
                        "mutual INTEGER NOT NULL DEFAULT 0, source_refs TEXT NOT NULL DEFAULT '[]', at REAL NOT NULL, "
                        "invalid_at REAL, superseded_by INTEGER, src TEXT NOT NULL DEFAULT '')")
        with self.db:
            self.db.execute("INSERT INTO xl_bond (owner, zone, text, at, invalid_at, superseded_by) "
                            "VALUES (?, 'him', '舊的', 1, 2, 2)", (X.OWNER,))
            self.db.execute("INSERT INTO xl_bond (owner, zone, text, at) VALUES (?, 'him', '新的', 2)", (X.OWNER,))
        self.assertIn("記的是：舊的", xl_bond.scene_block(self.db, X.OWNER, now=X.NOW))
        self.assertTrue(xl_bond.fix(self.db, X.OWNER, 2, "更新的", mistake=True, now=X.NOW))
        self.assertIn("記錯", xl_bond.scene_block(self.db, X.OWNER, now=X.NOW))

    def test_her_own_tool_can_say_which(self):
        tool = next(t for t in mylog_mcp.TOOLS if t["name"] == "bond_fix")
        self.assertEqual(tool["inputSchema"]["properties"]["change_kind"]["enum"],
                         ["new_current_value", "correction_of_error"])


if __name__ == "__main__":
    unittest.main()

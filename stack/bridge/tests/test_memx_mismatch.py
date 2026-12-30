"""同一份錯配題組，寫入檢查和評測判分都要過。不連模型。"""
import json
import sys
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
EVALS = BRIDGE.parent / "evals"
for path in (BRIDGE, EVALS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import line_memcheck  # noqa: E402

DATA = json.loads((Path(__file__).parent / "fixtures" / "mismatch_cases.json").read_text(encoding="utf-8"))
SAID_AT = time.mktime(time.strptime(DATA["said_at"], "%Y-%m-%d %H:%M"))


class WriteSide(unittest.TestCase):
    def test_every_category_is_covered(self):
        self.assertTrue({"negation", "subject", "date", "inference", "version"} <=
                        {case["category"] for case in DATA["cases"]})

    def test_no_quote_is_vetoed_by_its_words(self):
        """原話真的在就存，不再看有沒有「不、沒、我室友、如果」。
        寫反、寫錯人由她自己分（真模型考題在 evals/mem_write_eval.py，這批句子都在裡面）。"""
        import test_memx_write as W
        case = W.Base()
        case.setUp()
        self.addCleanup(case.doCleanups)
        for row in DATA["cases"]:
            with self.subTest(row["id"]):
                right = "他說：" + row["quote"][:40]  # 她照他的話寫
                web = case.run_review([row["quote"]], [{"type": "context", "content": right, "evidence": row["quote"]}])
                self.assertEqual(len(web.items), 1)
        self.assertEqual(W.line_facts.held(case.ctx.db), [])

    def test_dates_are_made_absolute(self):
        for case in DATA["cases"]:
            if "dated" in case:
                with self.subTest(case["id"]):
                    self.assertEqual(line_memcheck.absolutize(case["memory"], SAID_AT),
                                     (case["dated"], case["event_date"]))

    def test_a_not_a_question_is_not_a_negation(self):
        self.assertEqual(line_memcheck.negations("要不要換工作"), 0)
        self.assertEqual(line_memcheck.negations("你有沒有吃飯"), 0)
        self.assertEqual(line_memcheck.negations("我不要換工作"), 1)


if __name__ == "__main__":
    unittest.main()

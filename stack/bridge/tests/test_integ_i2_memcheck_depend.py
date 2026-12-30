"""

擋什麼：他沒說過的事被記成他的（真的否定、主詞是別人、假設、已取消）。
目的：「沒 X 活不下去／沒有 X 不行／不能沒有 X」是在說他很需要 X，記成「他每天早上喝咖啡」不算編造。
反例（照記）≥3、該擋（照擋）≥3，被擋留 guard_events（規則名＋類型，不含內容）。

暫存 DB、假整理員，不打 API、不碰線上資料。
"""
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from test_integ_i2_bond import Base  # noqa: E402
from test_integ_i2_extract_bond import asker, bond, run  # noqa: E402

import line_inner  # noqa: E402
import line_memcheck  # noqa: E402

COFFEE = "他每天早上喝咖啡"


class DependencyIsNotNegation(unittest.TestCase):
    """數否定詞（line_memcheck.negations，評測判分和她自己的事用）：強調依賴不是否定；寫入記憶時不再用它擋。"""

    def test_needing_it_is_not_negation(self):
        for text in ("早上沒咖啡活不下去", "早上沒有咖啡不行", "我不能沒有咖啡", "沒咖啡我會死", "沒咖啡真的撐不下去"):
            self.assertEqual(line_memcheck.negations(text) % 2, 0, text)

    def test_real_negation(self):
        for text in ("我早上沒喝咖啡", "我不喝咖啡", "今天早上沒咖啡"):
            self.assertEqual(line_memcheck.negations(text) % 2, 1, text)

    # ---- 其他呼叫端：她自己的否定判斷（line_inner）維持 ----
    def test_inner_negated_keeps_plain_negation(self):
        self.assertTrue(line_inner._negated("我不喝咖啡"))
        self.assertFalse(line_inner._negated("沒咖啡我會死"))


class DependencyThroughBond(Base):
    """經過她聊完整理寫「他的事」：照她寫的存，字詞不再否決。"""

    def _try(self, prompt, text):
        ask, _ = asker(bond("him", text))
        return run(self.db, prompt, "嗯嗯", ask)["bond"]

    def test_dependency_recorded(self):
        self.assertEqual(self._try("早上沒咖啡活不下去", COFFEE), 1)
        self.assertEqual(self.events, [])

    def test_not_drinking_is_recorded_as_not_drinking(self):
        self.assertEqual(self._try("我早上沒喝咖啡", "他今天早上沒喝咖啡"), 1)
        self.assertEqual(self._try("我不喝咖啡", "他不喝咖啡"), 1)
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()

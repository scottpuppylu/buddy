"""送出前「共同過去」核對。原話與全文索引當證據、失效事實只撐過去式、細節比對、三種處理方式。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_guard as G  # noqa: E402
import xl_base  # noqa: E402

OSAKA = "11/04 他說要跟小美去大阪玩"


class Modes:
    """暫時換 line_guard 的模組旗標，測完換回來。"""

    def __init__(self, mode, detail="log"):
        self.want = (mode, detail)

    def __enter__(self):
        self.saved = (G.PAST_MODE, G.PAST_DETAIL)
        G.PAST_MODE, G.PAST_DETAIL = self.want

    def __exit__(self, *exc):
        G.PAST_MODE, G.PAST_DETAIL = self.saved


class PastCheck(unittest.TestCase):
    """對不到紀錄的過去只記下來（past_report），她說的話一個字都不動。"""

    def test_wrong_place_is_caught(self):
        self.assertEqual(G.past_report("你上次說要去京都。今天好好休息。", "11/04 說要去大阪"),
                         [("drop", "你上次說要去京都。")])

    def test_wrong_detail_in_mostly_right_sentence(self):
        text = "你上次說11/04要跟小美去京都玩。路上小心。"
        with Modes("log", "log"):
            self.assertEqual(G.past_report(text, OSAKA), [("detail:said", "你上次說11/04要跟小美去京都玩。")])
            self.assertEqual(xl_base.send_guards(text, OSAKA), text)
        with Modes("log", "off"):
            self.assertEqual(G.past_report(text, OSAKA), [])

    def test_wrong_date_is_a_detail_problem(self):
        with Modes("log", "log"):
            report = G.past_report("你上次說11/05要跟小美去大阪玩。記得帶外套。", OSAKA)
        self.assertEqual([kind for kind, _ in report], ["detail:date"])

    def test_correct_recall_passes(self):
        with Modes("log", "log"):
            self.assertEqual(G.past_report("你上次說11/04要跟小美去大阪玩，好好玩喔。", OSAKA), [])

    def test_text_is_never_changed(self):
        text = "你之前說想學吉他，還想學畫畫跟攝影。你之前說想學吉他，還想學跳舞跟游泳。你終於出現了。好好睡。"
        self.assertEqual([kind for kind, _ in G.past_report(text, "他說想學吉他")], ["soften", "soften"])
        for mode in ("log", "off"):
            with Modes(mode):
                for lookup in (True, False):
                    self.assertEqual(xl_base.send_guards(text, "他說想學吉他", lookup=lookup), text)

    def test_invalid_fact_only_supports_past_tense(self):
        past = ["他住嘉義，在民雄上班"]
        self.assertEqual(G.past_report("你以前住嘉義，在民雄上班。", "", past=past), [])
        self.assertEqual(G.past_report("你每次都住嘉義，在民雄上班。好好睡。", "", past=past),
                         [("drop", "你每次都住嘉義，在民雄上班。")])

    def test_archive_quote_supports_past_sentence(self):
        text = "你上次說想去北海道看雪。晚安。"
        self.assertEqual(G.past_report(text, "", support=lambda s: ["好想去北海道看雪喔"]), [])
        self.assertEqual(G.past_report(text, "", support=lambda s: []), [("drop", "你上次說想去北海道看雪。")])

    def test_broken_support_does_not_block(self):
        def broken(_):
            raise RuntimeError("db")
        self.assertEqual(G.past_report("你上次說想去北海道看雪。晚安。", "", support=broken),
                         [("drop", "你上次說想去北海道看雪。")])


if __name__ == "__main__":
    unittest.main()

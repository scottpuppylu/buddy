"""檢查三件事：程式的預設值、刪掉的開關真的不見、「她說過的話」門檻預設開也不會誤擋。

預設值寫死在 LIVE。
空 DB 讀回的預設要等於它，說明表（settings_doc_rows）也要一致。
"""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_care  # noqa: E402
import line_control_page  # noqa: E402
import line_deliver  # noqa: E402
import line_inner as I  # noqa: E402
import line_memcheck  # noqa: E402
import line_memreuse as MR  # noqa: E402
import line_style  # noqa: E402
import settings_doc_rows  # noqa: E402
import xl_host  # noqa: E402

# 預設值寫死在這裡
LIVE_MR = {"alias_suggest": True, "episodes": True,
           "version_mark": True, "emotion_anchor": True}  # 記憶（consolidate_dry 刪掉了，見 test_reuse_mem.test_nobody_decides_for_her）
ROW = {True: "開", False: "關", "on": "開", "off": "關"}


def empty_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    I.init(db)
    line_care.init(db)
    return db


class DefaultsMatchLive(unittest.TestCase):
    """空 DB 讀回的預設＝寫死的值，說明表的預設欄也一樣。"""

    def setUp(self):
        self.db = empty_db()
        self.addCleanup(self.db.close)

    def test_memreuse_switches_a1_to_a6(self):
        with mock.patch.dict(MR._on, {}, clear=True):
            MR.apply(self.db, "fresh-user")
            for name, live in LIVE_MR.items():
                self.assertEqual(MR.on(name), live, name)
                self.assertEqual(settings_doc_rows.ROWS[f"memreuse_sw_{name}"][2], ROW[live], name)

    def test_inner_hybrid_a7(self):
        self.assertEqual(line_memcheck.NUMBERS["search_inner_hybrid"][1], 1)
        self.assertEqual(settings_doc_rows.ROWS["memtune_search_inner_hybrid"][2], "1")

    def test_dead_style_switches_gone(self):
        # 這些開關已經從程式、設定頁、說明表一起拿掉
        for name in ("ex_mood", "ex_chat", "ex_character", "liked_examples", "liked_min", "history_scrub",
                     "note_voice", "ability_note", "ex_anchor", "ex_gap", "gap_note_when", "reply_recheck", "rate_guard",
                     "style_guard"):  # style_guard：上一句改用 line_topics 的 topic_prev
            self.assertNotIn(name, line_style.SETTINGS)
            self.assertNotIn(f"style_{name}", settings_doc_rows.ROWS)
            self.assertEqual(line_style.set_option(self.db, "u", name, "on"), "不認得這個設定。")
            page = line_control_page.PAGE
            self.assertNotIn(f"style_{name}", page)
        self.assertNotIn("character", settings_doc_rows.ROWS)
        page = line_control_page.PAGE
        self.assertNotIn("S.characters", page)


class RemovedSwitches(unittest.TestCase):
    """刪掉的開關不留在程式、設定頁、說明表。"""

    def test_topic_expiry_c3(self):
        self.assertNotIn("topic_expiry", MR.SWITCHES)
        self.assertNotIn("topic_days", MR.NUMBERS)
        self.assertNotIn("memreuse_sw_topic_expiry", settings_doc_rows.ROWS)
        self.assertNotIn("memreuse_n_topic_days", settings_doc_rows.ROWS)

    def test_burst_merge_c1(self):
        for name in ("burst_merge", "burst_wait"):
            self.assertNotIn(name, line_deliver.SETTINGS)
            self.assertNotIn(f"dlv_{name}", settings_doc_rows.ROWS)
            self.assertNotIn(f'"dlv_{name}"', line_control_page.PAGE)
        self.assertFalse(hasattr(line_deliver, "should_burst"))
        self.assertIn("paste_merge", line_deliver.SETTINGS)  # 分段貼上（另一個功能）照舊

    def test_lex_backing_c2(self):
        for name in ("search_lex_backing", "search_lex_back_z10"):
            self.assertNotIn(name, line_memcheck.NUMBERS)
            self.assertNotIn(f"memtune_{name}", settings_doc_rows.ROWS)
        self.assertIn("search_inner_hybrid", line_memcheck.NUMBERS)  # 大腦在用的 line_memcheck 不受影響
        self.assertIn("search_lex_need2", line_memcheck.NUMBERS)


FILLER = ["小星覺得早上喝咖啡很重要", "小星喜歡貓咪", "小星常常熬夜追劇", "小星不太會游泳", "小星想學吉他"]


class HerWordsAreSortedNotBlocked(unittest.TestCase):
    """她說過的話：他主要在講那件事的照常帶；一長串閒聊碰巧撞到一個詞的不擋掉，另列在「只是有同樣的字」底下。"""

    def setUp(self):
        self.db = empty_db()
        self.addCleanup(self.db.close)
        for text in FILLER:
            I.add_fact(self.db, "u", "fact", text)

    def picked(self, fact, prompt):
        I.add_fact(self.db, "u", "like", fact)
        return [row[1] for row in I.relevant(self.db, "u", prompt, limit=3)]

    def lines(self, prompt):
        I.set_setting(self.db, "u", "selfmem", "on")
        return xl_host._selfmem_lines(self.db, "u", prompt, 0)

    def test_short_question_about_the_thing_coriander(self):
        self.assertIn("小星現在覺得香菜還可以", self.picked("小星現在覺得香菜還可以", "要不要加香菜"))

    def test_short_question_about_the_thing_ramen(self):
        self.assertIn("小星最喜歡吃拉麵", self.picked("小星最喜歡吃拉麵", "要不要吃拉麵"))

    def test_one_word_pizza(self):
        self.assertIn("小星最愛吃披薩", self.picked("小星最愛吃披薩", "披薩"))

    def test_dinner_pizza(self):
        self.assertIn("小星最愛吃披薩", self.picked("小星最愛吃披薩", "晚餐吃披薩好不好"))

    def test_rain(self):
        self.assertIn("小星喜歡下雨天待在家", self.picked("小星喜歡下雨天待在家", "今天下雨耶"))

    def test_taipei_variant_fold(self):
        self.assertIn("小星覺得臺北很好玩", self.picked("小星覺得臺北很好玩", "台北好玩嗎"))

    LONG = {"小星喜歡下雨天待在家": "今天上班好累喔老闆又一直叫我改報告改到快瘋掉回家路上還下雨我真的覺得好煩想快點睡覺",
            "小星現在覺得香菜還可以": "我跟同事中午去吃越南河粉結果湯太鹹又加了一堆香菜下午開會一直想睡覺被主管念了一頓"}

    def test_one_word_in_a_long_chat_is_shown_apart(self):
        for fact, prompt in self.LONG.items():
            with self.subTest(fact):
                self.assertNotIn(fact, self.picked(fact, prompt))
                got = self.lines(prompt)
                self.assertIn(xl_host.LOOSE_HEAD, got)
                self.assertTrue(any(fact[2:] in line for line in got[got.index(xl_host.LOOSE_HEAD) + 1:]), got)

    def test_only_a_couple_and_only_when_a_word_matches(self):
        for fact in ("小星在下雨的夜晚會把舊照片翻出來一張一張重新整理排好", "小星認為衣服晾在外面遇到下雨就等於白洗了還要再烘一次",
                     "小星聽說山上民宿的木頭屋頂碰到下雨會有很清脆的滴答聲"):
            I.add_fact(self.db, "u", "view", fact)
        self.assertEqual(self.lines("哈哈哈笑死"), [])
        got = self.lines(next(iter(self.LONG.values())))
        self.assertEqual((got[0], len(got)), (xl_host.LOOSE_HEAD, 1 + I.LOOSE_MOST))

    def test_the_old_switch_and_numbers_are_gone_and_old_values_do_no_harm(self):
        for name, value in (("mr_sw_inner_gate", "on"), ("mr_n_inner_cover_pct", "50")):
            I.set_setting(self.db, "u", name, value)
        MR.apply(self.db, "u")
        self.assertNotIn("inner_gate", MR.SWITCHES)
        self.assertEqual([key for key in settings_doc_rows.ROWS if key.startswith("memreuse") and "_inner_" in key], [])
        self.assertIn("小星最愛吃披薩", self.picked("小星最愛吃披薩", "披薩"))


if __name__ == "__main__":
    unittest.main()

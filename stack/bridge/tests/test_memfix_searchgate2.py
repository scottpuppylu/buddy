"""找記憶的門檻、招呼語、回憶意圖的回歸測試。

每個測試都先在修正前的程式上跑過、確認會失敗。
"""
import os
import sys
import unittest

BRIDGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BRIDGE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import line_context  # noqa: E402
import line_control_page  # noqa: E402
import line_facts  # noqa: E402
import line_guard  # noqa: E402
import line_memcheck  # noqa: E402
import need  # noqa: E402
from test_memfix_history_batch import NOW, Memories  # noqa: E402
from test_memfix_recall_fix import DAY, _FixBase  # noqa: E402


class _Base(_FixBase):
    def setUp(self):
        super().setUp()
        self._saved_extra = line_context.CERTAINTY
        self._saved_guard = line_guard.PAST_DETAIL
        line_guard.PAST_DETAIL = "log"

    def tearDown(self):
        line_context.CERTAINTY = self._saved_extra
        line_guard.PAST_DETAIL = self._saved_guard
        super().tearDown()

# ---- RECALL_CUE 收窄 ----------------------------------------------------------
class RecallCueTests(unittest.TestCase):
    def test_non_recall_sentences_are_not_recall_n2(self):
        for text in ("記得明天提醒我帶傘", "以前的我很胖", "之前那家店倒了好可惜", "那天好冷喔",
                     "記得帶外套", "記得要吃早餐喔"):
            recall, _ = line_context.LineContext._gate_queries(text)
            self.assertFalse(recall, text)

    def test_recall_questions_stay_recall_n2(self):
        for text in ("你還記得我在大阪吃了什麼嗎", "你記得我養的狗叫什麼嗎", "還記得那次去墾丁嗎",
                     "以前那家拉麵店叫什麼", "上次說的那本書是哪一本", "之前那家店在哪裡？",
                     "那天我們吃了什麼", "記不記得我的生日",
                     "你還記得我在大阪吃了什麼嗎\n那邊的市場也超好逛的"):
            recall, _ = line_context.LineContext._gate_queries(text)
            self.assertTrue(recall, text)


# ---- 回憶意圖下，封存路徑用 recall_lex_pct，不受 search_strong_lex_pct 影響 -------
class RecallThresholdTests(_Base):
    def test_strong_lex_50_does_not_break_single_entity_recall_n4(self):
        mems = self._osaka_world()
        line_memcheck.set_number("search_strong_lex_pct", 50)
        _core, _tech, related = self._build(Memories(mems), "你還記得我在大阪吃了什麼嗎")
        self.assertIn("章魚燒", related)

    def test_strong_lex_50_still_applies_without_recall_intent_n4(self):
        mems = self._osaka_world()
        line_memcheck.set_number("search_strong_lex_pct", 50)
        _core, _tech, related = self._build(Memories(mems), "下個月又要去大阪出差了")
        self.assertNotIn("章魚燒", related)

    def test_panel_label_says_recall_is_not_affected_n4(self):
        label = line_memcheck.NUMBERS["search_strong_lex_pct"][0]
        self.assertIn("還記得", label)
        self.assertIn("回憶題的字面門檻", label)  # 設定頁不寫代號，寫那一格的名字
        self.assertIn("回憶題的字面門檻", line_memcheck.NUMBERS["recall_lex_pct"][0])


# ---- 招呼語＋帶虛字的內容不能整句清空 ----------------------------------------------
class GreetingTokenTests(unittest.TestCase):
    def test_greeting_with_content_keeps_tokens(self):
        toks = line_facts.query_tokens("早安，我的貓呢")
        self.assertTrue({"的貓", "貓呢"} & set(toks), toks)
        toks = line_facts.query_tokens("哈哈 你的狗呢")
        self.assertTrue({"的狗", "狗呢"} & set(toks), toks)

    def test_greeting_only_still_empty(self):
        for text in ("晚安啦", "哈哈哈", "早安", "早安！", "掰掰囉"):
            self.assertEqual(line_facts.query_tokens(text), [], text)


# ---- s_lex 和語料規模的關係（文件化性質）＋和規模無關的 need2 開關 ------------------
class LexScaleTests(unittest.TestCase):
    def test_single_rare_word_scores_high_in_big_corpus(self):
        """只對到一個詞、df=1 時，s_lex 只看 df/n：n=2,000 時 ≥0.5，所以 50 擋不住大語料的單詞命中。"""
        texts = {"t": "客廳電視櫃下面放著遊戲機"}
        s_lex, hits = line_context.lex_scores("我在看電視", texts, corpus_n=2000, df_override={"電視": 1})[ "t"]
        self.assertEqual(hits, 1)
        self.assertGreaterEqual(s_lex, 0.5)
        small, _ = line_context.lex_scores("我在看電視", texts, corpus_n=20, df_override={"電視": 1})["t"]
        self.assertLess(small, 0.42)
        self.assertGreater(s_lex - small, 0.2)

    @need.dictionary
    def test_boundary_words_drop_cross_word_bigrams(self):
        self.assertNotIn("床頭", line_context.boundary_words("剛起床頭好暈"))
        self.assertNotIn("要去", line_context.boundary_words("我要去"))
        self.assertNotIn("天工", line_context.boundary_words("今天工作好累喔"))
        self.assertIn("工作", line_context.boundary_words("今天工作好累喔"))
        self.assertEqual(line_context.boundary_words("小婷目前在哪裡工作"), ["小婷", "工作"])
        self.assertIn("電視", line_context.boundary_words("我在看電視"))
        self.assertEqual(line_context.boundary_words("我在大阪吃了章魚燒"), ["大阪", "章魚燒"])  # jieba 整詞

    def test_need2_rule(self):
        ok = line_context.lex_need2_ok
        self.assertFalse(ok("我在看電視", "客廳電視櫃下面放著遊戲機", recall=False))
        self.assertTrue(ok("我在看電視", "客廳電視櫃下面放著遊戲機", recall=True))
        self.assertTrue(ok("台北有推薦的涼麵嗎", "臺北市巷口那間涼麵", recall=False))
        self.assertFalse(ok("剛起床頭好暈", "床頭櫃上放著鬧鐘", recall=False))
        self.assertTrue(ok("小婷最近好嗎", "大學社團學妹小婷在民雄上班", recall=False))  # 暱稱
        self.assertTrue(ok("麻糬有沒有變胖", "家裡的橘貓取名叫麻糬", recall=False))  # 記憶裡寫明的名字


class Need2SwitchTests(_Base):
    def _memories(self):
        return [self._mem("tv", "客廳電視櫃下面放著兩台遊戲機", 5),
                self._mem("tp", "去年搬到臺北市信義區，工作離捷運站很近", 5),
                self._mem("xc", "絕對不吃香菜，買麵都要特別提醒老闆", 4)]

    def test_need2_default_off_and_on_the_panel(self):
        self.assertIn("search_lex_need2", line_memcheck.NUMBERS)
        self.assertEqual(line_memcheck.NUMBERS["search_lex_need2"][1], 0)
        names = [r[0] for r in line_memcheck.panel_state(self.ctx.db, "panel-test")["numbers"]]
        self.assertIn("search_lex_need2", names)

    def test_need2_on_blocks_single_word_casual_hit(self):
        mems = self._memories()
        self.assertIn("電視櫃", self.ctx.recall_block(mems, "我在看電視", ""))
        line_memcheck.set_number("search_lex_need2", 1)
        self.assertEqual(self.ctx.recall_block(mems, "我在看電視", ""), "")
        self.assertIn("電視櫃", self.ctx.recall_block(mems, "你還記得我客廳電視櫃放了什麼嗎", ""))

    def test_need2_on_blocks_single_word_archive_hit(self):
        self._seed_archive([("u-tv", "user", "客廳電視櫃下面放著兩台遊戲機", NOW - 30 * DAY),
                            ("a-tv", "assistant", "好多遊戲", NOW - 30 * DAY + 1)]
                           + [(f"u-n{i}", "user", f"第{i}天整理房間順便倒垃圾", NOW - (20 - i) * DAY)
                              for i in range(12)])
        self.assertIn("電視櫃", self.ctx.related("我在看電視", set()))
        line_memcheck.set_number("search_lex_need2", 1)
        self.assertNotIn("電視櫃", self.ctx.related("我在看電視", set()))
        self.assertIn("電視櫃", self.ctx.related("你還記得我的電視櫃放了什麼嗎", set()))


class LabelTests(unittest.TestCase):
    def test_strong_lex_sem_label_is_honest_n1d(self):
        label = line_memcheck.NUMBERS["search_strong_lex_sem_pct"][0]
        self.assertNotIn("至少對到兩個詞", label)
        self.assertIn("少見", label)

    def test_docstring_says_downgrade_first(self):
        self.assertIn("要退回沒有 zh_bigram 的舊版，\n先執行 downgrade()", line_facts.__doc__)

    def test_new_settings_render_on_the_panel(self):
        page = line_control_page.PAGE
        self.assertIn("memtune", page)


if __name__ == "__main__":
    unittest.main()

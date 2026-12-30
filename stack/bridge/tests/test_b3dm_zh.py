"""

「准備、复習、一只、钟表、吹干、軟件、視頻」→ 準備、複習、一隻、鐘錶、吹乾、軟體、影片；
normalize_zh「头发」＝「頭髮」、「后來」＝「後來」、「週末」＝「周末」，台／臺折成同一個字。
不誤擋：繁體原文、他打的「台北」「周末」、引號裡他的原話都不改。
一對一表（line_facts._fold_pairs）不加變體折疊。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context  # noqa: E402
import line_facts  # noqa: E402
import line_inner  # noqa: E402
import line_memreuse  # noqa: E402
import line_style  # noqa: E402
import line_zh  # noqa: E402


class ToHant(unittest.TestCase):
    def test_acceptance_words(self):
        self.assertEqual(line_zh.to_hant("准備、复習、一只、钟表、吹干、軟件、視頻"),
                         "準備、複習、一隻、鐘錶、吹乾、軟體、影片")

    def test_sentences(self):
        cases = {
            "你这么晚还没睡，为什么？以后早点睡，头发会掉。": "你這麼晚還沒睡，為什麼？以後早點睡，頭髮會掉。",
            "这个软件怎么样": "這個軟體怎麼樣",
            "他在银行窗口排了很久的队。": "他在銀行窗口排了很久的隊。",  # s2twp 例外詞，窗口不改成視窗
        }
        for simp, hant in cases.items():
            self.assertEqual(line_zh.to_hant(simp), hant, simp)

    def test_his_taiwan_spellings_kept(self):
        self.assertEqual(line_zh.to_hant("这个台北的周末"), "這個台北的周末")
        self.assertEqual(line_zh.to_hant("皇后、公里、只有、台北、面子、發現"), "皇后、公里、只有、台北、面子、發現")

    def test_style_guard_still_protects_quotes_and_code(self):
        said = "我妈说这个周末要来"
        out = line_style.to_traditional(f"你说「{said}」喔？那你还不快去打扫。\n```\nprint('这个')\n```\n", said)
        self.assertEqual(out, f"你說「{said}」喔？那你還不快去打掃。\n```\nprint('这个')\n```\n")

    def test_trigger_counterexamples_untouched(self):  # 不誤擋：繁體、只有一個簡體字、只有繁體也寫的異體字
        for text in ("你這麼晚還沒睡喔，么妹也睡了。", "卻是萬一，黃色的。", "今天好冷，晚点再說", "台北週末很塞，裏面也很擠"):
            self.assertEqual(line_style.to_traditional(text), text, text)
        self.assertEqual(line_style.to_traditional("这两个字"), "這兩個字")


class Normalize(unittest.TestCase):
    def test_acceptance_pairs(self):
        for a, b in (("头发", "頭髮"), ("后來", "後來"), ("週末", "周末"), ("台北", "臺北"), ("姊姊", "姐姐"),
                     ("僞造", "偽造"), ("瞭解", "了解")):
            self.assertEqual(line_zh.normalize_zh(a), line_zh.normalize_zh(b), (a, b))
            self.assertEqual(line_facts.normalize_zh(a), line_facts.normalize_zh(b), (a, b))

    def test_length_preserved(self):
        for text in ("头发 Café 週末", "ｉＰｈｏｎｅ１５ 臺北", "麵包"):
            self.assertEqual(len(line_zh.normalize_zh(text)), len(text))

    def test_every_copy_uses_the_same_fold(self):
        self.assertEqual(line_context.key_text("头发，週末！"), line_context.key_text("頭髮 周末"))
        self.assertEqual(line_context.bigrams("后來去台北"), line_context.bigrams("後來去臺北"))
        self.assertEqual(line_memreuse._grams("我姊姊"), line_memreuse._grams("我姐姐"))  # noqa: SLF001
        self.assertEqual(line_inner._fold("週末"), line_inner._fold("周末"))  # noqa: SLF001

    def test_different_words_still_differ(self):  # 不誤合：折疊只合同一個字的寫法
        for a, b in (("頭髮", "頭痛"), ("週末", "月底"), ("台北", "台南")):
            self.assertNotEqual(line_zh.normalize_zh(a), line_zh.normalize_zh(b))

    def test_the_one_to_one_table_does_not_get_variant_merges(self):
        pairs = dict(line_facts._fold_pairs(True))  # noqa: SLF001
        for char in ("髮", "週", "后", "乾", "姊"):
            self.assertNotIn(char, pairs)

    def test_switch_off_uses_hand_table_only(self):
        self.addCleanup(line_facts.set_opencc, True)
        line_facts.set_opencc(False)
        self.assertNotEqual(line_zh.normalize_zh("週末"), line_zh.normalize_zh("周末"))
        self.assertEqual(line_zh.normalize_zh("臺北"), line_zh.normalize_zh("台北"))
        line_facts.set_opencc(True)
        self.assertEqual(line_zh.normalize_zh("週末"), line_zh.normalize_zh("周末"))

    def test_tokenizer_version_bumped(self):
        self.assertEqual(line_facts.TOKENIZER_OPENCC, 4)
        self.assertEqual(line_facts.bigram_tokens("头发"), line_facts.bigram_tokens("頭髮"))

    def test_jieba_paths_use_first_layer_only(self):
        """jieba 切詞只折一對一簡繁：「涼麵」「頭髮」不被折成字典切不好的「涼面」「頭發」；兩邊同一層，比對照樣成立。"""
        import line_context
        import line_memory
        self.assertEqual(line_zh.normalize_zh("头发 涼麵", merge=False), "頭发 涼麵")
        self.assertIn("涼麵", line_context.boundary_words("台北有推薦的涼麵嗎"))
        self.assertTrue(line_context.lex_need2_ok("台北有推薦的涼麵嗎", "上次在台北吃的涼麵很好吃"))
        words = line_memory.memory_words("我剪了頭髮")
        if words is not None:
            self.assertIn("頭髮", words)


if __name__ == "__main__":
    unittest.main()

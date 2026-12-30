"""送出前檢查以前有過的幾個毛病。
例句都是編的。假模型，不花 API。"""
import asyncio
import unittest

import line_control_page
import line_style
import xl_base


def run(coro):
    return asyncio.run(coro)


class Modes:
    """暫時改 line_style 的模組旗標，離開就還原。"""
    def __init__(self, hant=True):
        self.hant = hant

    def __enter__(self):
        self.saved_hant = line_style.HANT_ON
        line_style.HANT_ON = self.hant

    def __exit__(self, *exc):
        line_style.HANT_ON = self.saved_hant


# ---------- 晚回改寫被 max_tokens 切斷 ----------


# ---------- 刪句後留下接不上的殘句 ----------


# ---------- HUMAN_CLAIM 安全層和忌口分開 ----------


# ---------- 簡體字轉繁體 ----------
class Traditional(unittest.TestCase):
    def guard(self, text, *evidence):
        with Modes():
            return xl_base.send_guards(text, *evidence)

    def test_simplified_replies_converted(self):
        # 回到一半變成簡體的兩種樣子
        self.assertEqual(self.guard("還好喔？这两个字我可不信，你说「還好」的时候通常都不好。", "還好"),
                         "還好喔？這兩個字我可不信，你說「還好」的時候通常都不好。")
        self.assertEqual(self.guard("掰掰掰喔？连再见都要说三次，是怕我没听到哦 😏 好啦，听到了，快去坐车。明天见。", "掰掰掰"),
                         "掰掰掰喔？連再見都要說三次，是怕我沒聽到哦 😏 好啦，聽到了，快去坐車。明天見。")

    def test_word_rules_for_ambiguous_characters(self):
        self.assertEqual(line_style.to_traditional("你这么晚还没睡，为什么？以后早点睡，头发会掉。"),
                         "你這麼晚還沒睡，為什麼？以後早點睡，頭髮會掉。")

    def test_traditional_text_untouched(self):
        for text in ("你這麼晚還沒睡喔，么妹也睡了。", "卻是萬一，黃色的。", "皇后、公里、只有、台北、面子、發現"):
            self.assertEqual(line_style.to_traditional(text), text)

    def test_quotes_code_urls_and_his_words_kept(self):
        said = "我妈说这个周末要来"
        out = line_style.to_traditional(f"你说「{said}」喔？那你还不快去打扫。\n```\nprint('这个')\n```\n"
                                        "看 `这里` 和 https://example.com/这个\n> 原文：这是网页写的", said)
        self.assertEqual(out, f"你說「{said}」喔？那你還不快去打掃。\n```\nprint('这个')\n```\n"
                              "看 `这里` 和 https://example.com/这个\n> 原文：这是网页写的")

    def test_source_sentence_kept_in_lookup_turn(self):
        source = "据报道，这项政策将于明年实施"
        out = self.guard(f"新聞是這樣寫的：{source}。我觉得还要再观察。", source)
        self.assertEqual(out, f"新聞是這樣寫的：{source}。我覺得還要再觀察。")

    def test_own_switch_off_keeps_simplified(self):
        with Modes(hant=False):
            self.assertEqual(xl_base.send_guards("这两个字我可不信"), "这两个字我可不信")
        with Modes():
            self.assertEqual(xl_base.send_guards("这两个字我可不信"), "這兩個字我可不信")

    def test_panel_switch(self):
        import sqlite3
        import line_inner
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_inner.init(db)
        saved = line_style.HANT_ON
        try:
            self.assertEqual(line_style.setting(db, "u", "to_traditional"), "on")
            self.assertEqual(line_style.panel_state(db, "u")["style"]["to_traditional"], "on")
            self.assertIn("關掉", line_style.set_option(db, "u", "to_traditional", "off"))
            self.assertFalse(line_style.HANT_ON)  # 改了馬上生效
            line_style.set_option(db, "u", "to_traditional", "on")
            self.assertTrue(line_style.HANT_ON)
        finally:
            line_style.HANT_ON = saved
        self.assertIn('["to_traditional","style_to_traditional"]', line_control_page.PAGE)


# ---------- strip_stage 漏攔的旁白、刪括號只刪一半 ----------


if __name__ == "__main__":
    unittest.main()

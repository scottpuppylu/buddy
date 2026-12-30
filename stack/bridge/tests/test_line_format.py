import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app  # noqa: E402
import line_text  # noqa: E402


class ReflowTests(unittest.TestCase):
    def test_hard_wrapped_sentence_is_rejoined(self):
        text = "這是一段被模型硬折行的文字，因為它很長所以在中間\n被斷成了兩行，手機上看起來很奇怪。"
        self.assertEqual(line_text.for_line(text), text.replace("\n", ""))

    def test_short_lines_and_sentences_keep_their_breaks(self):
        text = "第一行很短\n第二行。\n這一行結尾有句號所以不會被接上，而且它夠長夠長夠長。\n下一行"
        self.assertEqual(line_text.for_line(text), text)

    def test_blank_lines_between_list_items_collapse(self):
        out = line_text.for_line("清單：\n\n- 甲\n\n- 乙\n\n- 丙\n\n結尾")
        self.assertEqual(out, "清單：\n\n• 甲\n• 乙\n• 丙\n\n結尾")

    def test_code_fence_is_untouched(self):
        text = "範例：\n\n```\n" + "x" * 40 + "\n" + "y" * 40 + "\n```"
        self.assertIn("x" * 40 + "\n" + "y" * 40, line_text.for_line(text))


class MessagePartsTests(unittest.TestCase):
    def test_chinese_reply_under_limit_is_one_bubble(self):
        text = "這是很長的一段中文。" * 400  # 4000 字、12000 bytes
        self.assertEqual(len(app.message_parts(text, 4900, "T", "utf16")), 1)

    def test_split_prefers_paragraph_boundaries(self):
        text = ("這是一個很長的句子，用來測試分段。" * 60 + "\n\n") * 8
        parts = app.message_parts(text, 4900, "T", "utf16")
        self.assertGreater(len(parts), 1)
        for part in parts[:-1]:
            self.assertTrue(part.endswith("分段。"))
        for part in parts:
            self.assertLessEqual(len(part.encode("utf-16-le")) // 2, 4900)

    def test_instagram_still_counts_bytes(self):
        parts = app.message_parts("字" * 2000, 950, "T")
        self.assertTrue(all(len(part.encode("utf-8")) <= 950 for part in parts))


class StripToolMarkupTest(unittest.TestCase):
    def test_dsml_block_removed(self):
        raw = "<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name=\"fetch_url\">\n</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>"
        self.assertEqual(line_text.for_line(raw), "")

    def test_text_before_dsml_kept(self):
        out = line_text.for_line("先說結論\n<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name=\"x\">")
        self.assertEqual(out, "先說結論")


if __name__ == "__main__":
    unittest.main()

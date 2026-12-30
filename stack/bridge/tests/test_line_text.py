"""stack/bridge/line_text.py 的單元測試。

執行（在 repo 根）：

    python -I -m unittest discover -s stack/bridge/tests -p "test_line_text.py"

只匯入 line_text 與標準庫。
"""

import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_text  # noqa: E402

TICK = chr(96)
FENCE = TICK * 3


class FormatTest(unittest.TestCase):
    def test_plain_text_unchanged(self):
        text = "今天天氣很好，適合出門走走。"
        self.assertEqual(line_text.for_line(text), text)

    def test_none_and_blank_return_empty(self):
        self.assertEqual(line_text.for_line(None), "")
        self.assertEqual(line_text.for_line(""), "")
        self.assertEqual(line_text.for_line("   \n\t "), "")

    def test_non_string_returns_empty(self):
        for value in (123, 4.5, [], {}, b"bytes", object()):
            self.assertEqual(line_text.for_line(value), "")

    def test_emphasis_marks_removed(self):
        result = line_text.for_line("這是**粗體**、*斜體*、__底線__、~~刪除~~。")
        self.assertEqual(result, "這是粗體、斜體、底線、刪除。")
        for mark in ("**", "__", "~~"):
            self.assertNotIn(mark, result)

    def test_italic_adjacent_to_chinese(self):
        result = line_text.for_line("這是*斜體*文字")
        self.assertEqual(result, "這是斜體文字")

    def test_headings_and_quote(self):
        result = line_text.for_line("# 大標題\n## 次標題\n###### 小標題\n> 引言")
        self.assertEqual(result, "大標題\n次標題\n小標題\n引言")

    def test_inline_code_marks_removed(self):
        result = line_text.for_line("請用 " + TICK + "for_line" + TICK + " 轉換。")
        self.assertEqual(result, "請用 for_line 轉換。")

    def test_code_fence_removed_content_kept(self):
        source = FENCE + "python\nprint(1)\nprint(2)\n" + FENCE
        result = line_text.for_line(source)
        self.assertIn("print(1)", result)
        self.assertIn("print(2)", result)
        self.assertNotIn(FENCE, result)

    def test_unclosed_fence_line_removed(self):
        result = line_text.for_line(FENCE + "text\n內容")
        self.assertNotIn(FENCE, result)
        self.assertIn("內容", result)

    def test_table_becomes_readable_rows(self):
        source = "| 項目 | 內容 |\n| --- | --- |\n| 天氣 | 晴 |\n| 溫度 | 28 度 |"
        result = line_text.for_line(source)
        self.assertNotIn("|", result.replace("｜", ""))
        self.assertNotIn("---", result)
        self.assertIn("項目 ｜ 內容", result)
        self.assertIn("天氣 ｜ 晴", result)
        self.assertIn("溫度 ｜ 28 度", result)
        for line in result.splitlines():
            self.assertTrue(line.startswith("- "))

    def test_pipe_text_without_separator_kept(self):
        text = "a | b 只是一般文字"
        self.assertEqual(line_text.for_line(text), text)

    def test_links_become_text_and_url(self):
        result = line_text.for_line("詳見[維基](https://example.com/wiki)或 https://example.org/bare。")
        self.assertIn("維基（https://example.com/wiki）", result)
        self.assertIn("https://example.org/bare", result)
        self.assertNotIn("](", result)

    def test_bullets(self):
        result = line_text.for_line("- 第一\n* 第二\n- 第三")
        self.assertEqual(result, "• 第一\n• 第二\n• 第三")

    def test_blank_lines_collapsed(self):
        self.assertEqual(line_text.for_line("a\n\n\n\nb\n\n\nc"), "a\n\nb\n\nc")

    def test_math_not_broken(self):
        text = "算式是 3 * 4 * 5 = 60，不是強調。"
        self.assertEqual(line_text.for_line(text), text)

    def test_table_row_capped(self):
        cells = "|".join("欄位" + str(index) for index in range(200))
        source = "| " + cells + " |\n| --- |\n| 值 |"
        result = line_text.for_line(source)
        for line in result.splitlines():
            self.assertLessEqual(len(line), line_text.MAX_TABLE_ROW)


class SourceTest(unittest.TestCase):
    def test_no_sources_no_heading(self):
        self.assertEqual(line_text.for_line("答案。"), "答案。")
        self.assertEqual(line_text.for_line("答案。", []), "答案。")
        self.assertEqual(line_text.for_line("答案。", None), "答案。")

    def test_dict_sources_listed(self):
        result = line_text.for_line("答案。", [
            {"title": "中央氣象署", "url": "https://www.cwa.gov.tw/"},
            {"name": "維基百科", "link": "https://zh.wikipedia.org/"},
        ])
        self.assertIn("來源：", result)
        self.assertIn("1. 中央氣象署 — https://www.cwa.gov.tw/", result)
        self.assertIn("2. 維基百科 — https://zh.wikipedia.org/", result)

    def test_string_url_source(self):
        result = line_text.for_line("答案。", ["https://example.com/a"])
        self.assertIn("來源：", result)
        self.assertIn("1. https://example.com/a", result)

    def test_duplicate_urls_removed(self):
        result = line_text.for_line("答案。", [
            {"title": "A", "url": "https://example.com/x"},
            {"title": "B", "url": "https://example.com/x"},
        ])
        self.assertEqual(result.count("https://example.com/x"), 1)
        self.assertIn("1. A — https://example.com/x", result)
        self.assertNotIn("2. ", result)

    def test_invalid_sources_skipped(self):
        result = line_text.for_line("答案。", [None, 3, "", {"title": None}, {"foo": "bar"}, b"x"])
        self.assertEqual(result, "答案。")

    def test_max_eight_sources(self):
        sources = [{"title": str(index), "url": "https://e.com/" + str(index)} for index in range(12)]
        result = line_text.for_line("答案。", sources)
        self.assertIn("8. ", result)
        self.assertNotIn("9. ", result)

    def test_source_with_title_only(self):
        result = line_text.for_line("答案。", [{"title": "只有標題"}])
        self.assertIn("1. 只有標題", result)
        self.assertNotIn("None", result)

    def test_existing_source_section_deduplicated(self):
        content = "答案。\n\n來源：\n1. 舊聞 — https://old.example.com/a"
        result = line_text.for_line(content, [
            {"title": "舊聞", "url": "https://old.example.com/a"},
            {"title": "新訊", "url": "https://new.example.com/b"},
        ])
        self.assertEqual(result.count("https://old.example.com/a"), 1)
        self.assertIn("https://new.example.com/b", result)

    def test_sources_do_not_touch_header(self):
        result = line_text.for_line("答案。", [{"title": "標題", "url": "https://example.com/"}])
        self.assertTrue(result.startswith("答案。\n\n來源："))


class OwuiSourceTest(unittest.TestCase):
    """Open WebUI 實際 sources 形狀：list[dict]，含 source／document／metadata。"""

    DOCUMENT = "這是一整頁很長的網頁全文，絕對不該出現在 LINE 回覆裡。" * 5

    def test_owui_nested_shape(self):
        url = "https://www.ventusky.com/taipei"
        sources = [{
            "source": {"name": url, "id": url},
            "document": [self.DOCUMENT],
            "metadata": [{"source": url, "name": url, "url": url}],
        }]
        result = line_text.for_line("台北天氣晴。", sources)
        self.assertIn("來源：", result)
        self.assertIn("1. " + url, result)
        self.assertEqual(result.count(url), 1)
        self.assertNotIn(self.DOCUMENT, result)

    def test_source_name_is_url(self):
        result = line_text.for_line("答案。", [
            {"source": {"name": "https://example.com/a", "id": "doc-1"}},
        ])
        self.assertIn("1. https://example.com/a", result)
        self.assertNotIn("doc-1", result)

    def test_metadata_title_and_url(self):
        result = line_text.for_line("答案。", [{
            "metadata": [{"source": "https://x.example/1", "name": "維基百科", "url": "https://x.example/1"}],
            "document": ["內文不該出現"],
        }])
        self.assertIn("1. 維基百科 — https://x.example/1", result)
        self.assertNotIn("內文不該出現", result)

    def test_metadata_without_url_falls_back_to_top_level(self):
        result = line_text.for_line("答案。", [{
            "metadata": [{"foo": "bar"}],
            "title": "頂層標題",
            "url": "https://example.com/top",
        }])
        self.assertIn("1. 頂層標題 — https://example.com/top", result)

    def test_duplicate_urls_casefolded_and_bracket_trimmed(self):
        result = line_text.for_line("答案。", [
            {"title": "A", "url": "https://Example.com/A"},
            {"title": "B", "url": "https://example.com/a）"},
        ])
        self.assertEqual(result.casefold().count("https://example.com/a"), 1)
        self.assertNotIn("2. ", result)

    def test_none_title_never_shown(self):
        result = line_text.for_line("答案。", [{"title": "None", "url": "https://example.com/none"}])
        self.assertNotIn("None", result)
        self.assertIn("1. https://example.com/none", result)

    def test_document_never_leaks(self):
        result = line_text.for_line("答案。", [
            {"document": [self.DOCUMENT], "metadata": [{"url": "https://example.com/d"}]},
        ])
        self.assertIn("https://example.com/d", result)
        self.assertNotIn(self.DOCUMENT, result)


class TruncationTest(unittest.TestCase):
    def test_truncated_to_limit_with_ellipsis(self):
        result = line_text.for_line("台北" * 100, limit=30)
        self.assertLessEqual(len(result), 30)
        self.assertTrue(result.endswith("…"))

    def test_zero_limit(self):
        self.assertEqual(line_text.for_line("abc", limit=0), "")

    def test_url_not_cut(self):
        url = "https://example.com/very/long/path?query=1&x=2"
        result = line_text.for_line("請看 " + url + " 的說明", limit=12)
        self.assertLessEqual(len(result), 12)
        self.assertNotIn("https://", result)

    def test_url_at_start_not_cut(self):
        url = "https://example.com/very/long/path?query=1&x=2"
        result = line_text.for_line(url + " 說明", limit=10)
        self.assertLessEqual(len(result), 10)
        self.assertNotIn("https://", result)

    def test_short_text_not_truncated(self):
        self.assertEqual(line_text.for_line("短句", limit=100), "短句")

    def test_cjk_not_corrupted(self):
        result = line_text.for_line("資料" * 50, limit=41)
        self.assertLessEqual(len(result), 41)
        self.assertTrue(result.endswith("…"))
        for char in result:
            self.assertTrue(("\u4e00" <= char <= "\u9fff") or char == "…")

    def test_weird_sources_never_raise(self):
        for sources in (object(), 3, "字串", {"title": "單一 dict"}, [{"url": None}], [{}]):
            line_text.for_line("答案。", sources)
        line_text.for_line(None, [{"title": "x"}])


class Rev3RegressionTest(unittest.TestCase):
    """回歸測試（每個案例都先重現過 FAIL）。"""

    def test_plain_multiplication_stars_kept(self):
        for text in ("2*3*4=24", "3*4*5", "10*20*30", "a*b*c"):
            self.assertEqual(line_text.for_line(text), text)

    def test_url_with_asterisk_kept(self):
        text = "https://e.com/a*b*c"
        self.assertEqual(line_text.for_line(text), text)

    def test_url_with_asterisk_inside_sentence_kept(self):
        text = "請看 https://e.com/a*b*c 的說明"
        self.assertIn("https://e.com/a*b*c", line_text.for_line(text))

    def test_dunder_identifiers_kept(self):
        for text in ("__init__", "在 __init__ 裡", "file__name"):
            self.assertEqual(line_text.for_line(text), text)

    def test_url_with_dunder_kept(self):
        text = "https://example.com/a__b__c"
        self.assertEqual(line_text.for_line(text), text)

    def test_underline_with_chinese_still_converted(self):
        self.assertEqual(line_text.for_line("這是 __粗體__ 測試"), "這是 粗體 測試")

    def test_wiki_link_with_parentheses(self):
        result = line_text.for_line("[維基](https://en.wikipedia.org/wiki/Foo_(bar))")
        self.assertEqual(result, "維基（https://en.wikipedia.org/wiki/Foo_(bar)）")

    def test_link_with_title_keeps_no_markdown(self):
        result = line_text.for_line("[官網](https://example.com/x \"標題\")")
        self.assertEqual(result, "官網（https://example.com/x）")
        self.assertNotIn("](", result)
        self.assertNotIn("標題", result)

    def test_image_link_has_no_exclamation(self):
        result = line_text.for_line("![圖](https://example.com/y.png)")
        self.assertEqual(result, "圖（https://example.com/y.png）")
        self.assertFalse(result.startswith("!"))

    def test_what_he_asked_her_to_write_long_is_not_cut(self):
        """他要一篇很長的：全文送到切則、附全文檔那一步，不在這裡先截掉。"""
        text = "\n".join(f"第 {n} 行，寫給你的。" for n in range(2000))
        self.assertGreater(len(text), 20_000)
        self.assertEqual(line_text.for_line(text), text)

    def test_sources_survive_long_body(self):
        sources = [{"title": "中央氣象署", "url": "https://www.cwa.gov.tw/"}]
        top = line_text.DEFAULT_LIMIT
        for size in (4460, 6000, top - 40, top - 30, top, top + 100, top + 1500):
            result = line_text.for_line("長" * size, sources)
            self.assertLessEqual(len(result), line_text.DEFAULT_LIMIT)
            self.assertIn("來源：", result)
            self.assertIn("1. 中央氣象署 — https://www.cwa.gov.tw/", result)

    def test_metadata_uses_every_candidate_dict(self):
        result = line_text.for_line("答案", [{
            "metadata": [{}, {"name": "N2", "url": "https://e.com/2"}],
        }])
        self.assertIn("1. N2 — https://e.com/2", result)

    def test_metadata_merges_title_and_url_from_different_dicts(self):
        result = line_text.for_line("答案", [{
            "metadata": [{"title": "合併標題"}, {"url": "https://e.com/2"}],
        }])
        self.assertIn("1. 合併標題 — https://e.com/2", result)

    def test_trailing_slash_deduped(self):
        result = line_text.for_line("答案", [
            {"title": "A", "url": "https://e.com/a"},
            {"title": "A2", "url": "https://e.com/a/"},
        ])
        self.assertEqual(result.count("https://e.com/a"), 1)
        self.assertNotIn("2. ", result)

    def test_index_dict_sources(self):
        result = line_text.for_line("答案", {
            "0": {"title": "S0", "url": "https://e.com/0"},
            "1": {"title": "S1", "url": "https://e.com/1"},
        })
        self.assertIn("1. S0 — https://e.com/0", result)
        self.assertIn("2. S1 — https://e.com/1", result)

    def test_sources_never_dropped_by_limit(self):
        sources = [{"title": "中央氣象署", "url": "https://www.cwa.gov.tw/"}]
        result = line_text.for_line("長" * 6000, sources, limit=60)
        self.assertLessEqual(len(result), 60)
        self.assertIn("中央氣象署", result)


class ReflowKeepsRecordLinesTest(unittest.TestCase):
    """路徑、標籤、冒號結尾的行不要被接到下一行。"""

    def test_path_lines_stay_separate(self):
        text = "執行結果 D:/a/app.py\n檔案 D:/b.txt"
        self.assertEqual(line_text._reflow(text), text)
        self.assertEqual(line_text.for_line(text).split("\n"), ["執行結果 D:/a/app.py", "檔案 D:/b.txt"])

    def test_long_path_line_is_not_joined(self):
        text = "這次的執行結果已經整理完成並且寫入到 D:/work/output/app.py\n下一步會檢查檔案內容是否正確無誤"
        self.assertEqual(line_text._reflow(text), text)
        backslash = "這次的執行結果已經整理完成並且寫入到資料夾 C:\\Users\\me\\out\n接著會跑測試確認沒有任何問題"
        self.assertEqual(line_text._reflow(backslash), backslash)

    def test_label_and_colon_lines_are_not_joined(self):
        label = "狀態：所有的工作都已經完成而且沒有發現任何錯誤或警告訊息\n下一步是請你確認結果"
        self.assertEqual(line_text._reflow(label), label)
        colon = "以下是這次整理出來的重點項目以及後續需要處理的事情清單如下:\n第一件事是備份"
        self.assertEqual(line_text._reflow(colon), colon)

    def test_real_hard_wrap_still_joined(self):
        text = "模型有時候會把同一句話硬生生地折成兩行顯示出來而且沒有標點\n這一行應該接回去"
        self.assertEqual(line_text._reflow(text).count("\n"), 0)


if __name__ == "__main__":
    unittest.main()

"""深查引文驗證（不連網、不打模型）。"""
import asyncio
import json
import tempfile
import unittest

import deep_verify as V

PAGE = ("<html><head><title>主計總處新聞稿</title></head><body><p>115年10月消費者物價指數(CPI)年增率為"
        "2.33%，\n主因外食費與房租上漲。</p><p>核心 CPI 年增 1.98%。</p></body></html>")
TEXT = "115年10月消費者物價指數(CPI)年增率為2.33%，\n主因外食費與房租上漲。核心 CPI 年增 1.98%。發布日期 2026-11-05"


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.page = V.normalize(TEXT)

    def test_exact_ignores_width_spaces_and_quote_marks(self):
        self.assertEqual(V.quote_match("「消費者物價指數（CPI）年增率為２.３３％，主因外食費」", self.page), "exact")

    def test_one_changed_character_is_near_but_wrong_number_fails(self):
        self.assertEqual(V.quote_match("消費者物價指數(CPI)年增率為2.33%，主因外食費與房價上漲", self.page), "near")
        self.assertIsNone(V.quote_match("失業率為3.36%，創下二十五年新低紀錄", self.page))
        self.assertIsNone(V.quote_match("年增率", self.page))  # 太短不算
        self.assertIsNone(V.quote_match("消費者物價指數(CPI)年增率為2.35%，主因外食費與房租上漲", self.page))

    def test_numbers_must_be_in_quote(self):
        quote = "消費者物價指數(CPI)年增率為2.33%"
        self.assertTrue(V.numbers_supported("2026 年 10 月 CPI 年增 2.33%", quote, self.page))
        self.assertFalse(V.numbers_supported("CPI 年增 2.5%", quote, self.page))


class ClaimTests(unittest.TestCase):
    def test_verify_keeps_only_supported_claims(self):
        data = V.parse_result("```json\n" + json.dumps({"claims": [
            {"id": "c1", "text": "10 月 CPI 年增 2.33%", "sources": [
                {"url": "https://stat.gov.tw/a", "quote": "消費者物價指數(CPI)年增率為2.33%"}]},
            {"id": "c2", "text": "核心 CPI 年增 2.5%", "sources": [
                {"url": "https://stat.gov.tw/a", "quote": "核心 CPI 年增 1.98%"}]},
            {"id": "c3", "text": "沒抓過的頁面", "sources": [{"url": "https://x.example", "quote": "隨便一句很長的話"}]},
        ]}, ensure_ascii=False) + "\n```")
        result = V.verify_claims(data, {"https://stat.gov.tw/a": TEXT})
        self.assertEqual([c["id"] for c in result["claims"]], ["c1"])
        self.assertEqual(result["claims"][0]["sources"][0]["match"], "exact")
        self.assertEqual(result["status"], "weak")  # 1/3 < 0.5
        self.assertEqual(V.verify_claims({"claims": []}, {})["status"], "none")
        with self.assertRaises(ValueError):
            V.parse_result("我查不到")


FINDINGS = [{"sub_question": "CPI", "findings": (
    "發現：\n- 10 月 CPI 年增 2.33%（https://stat.gov.tw/a，2026-11-05）\n"
    "  原文：「消費者物價指數(CPI)年增率為2.33%」\n"
    "- 房租漲很多（https://blog.example/b，日期不明）\n  原文：房租創下歷史新高漲幅達百分之十\n"
    "- 有人說會降息（https://news.example/c）\n  原文：無原文")}]


class CacheTests(unittest.TestCase):
    def test_cache_hit_needs_no_http(self):
        with tempfile.TemporaryDirectory() as cache:
            V.cache_file(cache, "https://stat.gov.tw/a").write_text(
                json.dumps({"url": "https://stat.gov.tw/a", "text": TEXT}, ensure_ascii=False), encoding="utf-8")
            pages = asyncio.run(V.load_pages(None, ["https://stat.gov.tw/a", "https://miss.example"], cache))
        self.assertEqual(list(pages), ["https://stat.gov.tw/a"])


if __name__ == "__main__":
    unittest.main()

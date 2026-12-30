"""全部用假資料，不連網、不打模型。"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import deep_verify as V  # noqa: E402
import line_guard  # noqa: E402
import web_boost  # noqa: E402
import webread_mcp  # noqa: E402


class Item1QuoteMatchNumberSubstringTests(unittest.TestCase):
    """1. quote_match 近似比對時數字用子字串：引句 2.3% 會被網頁上的 2.33% 放行。"""

    PAGE = V.normalize("115年10月消費者物價指數(CPI)年增率為2.33%，主因外食費與房租上漲。")

    def test_truncated_number_is_not_near(self):
        self.assertIsNone(V.quote_match("消費者物價指數(CPI)年增率為2.3%，主因外食費與房租上漲", self.PAGE))

    def test_same_number_with_small_wording_change_is_still_near(self):
        self.assertEqual(V.quote_match("消費者物價指數(CPI)年增率為2.33%，主因外食費與房價上漲", self.PAGE), "near")

    def test_thousands_separator_on_page_still_counts(self):
        page = V.normalize("勞動部公告每月基本工資調整為29,500元，明年一月一日起實施。")
        self.assertEqual(V.quote_match("勞動部公告每月基本工資調整為29500元，明年一月起實施", page), "near")


PACK = ("【橋接先替你查好的資料（台北時間 2026-11-16 10:00 查詢）】\n<<資料-t>>\n■ 網路搜尋整理\n"
        "[1] 基本工資｜mol.gov.tw｜2026-10-01\nhttps://mol.gov.tw/a\n內文摘錄：月薪 29,500 元，時薪 196 元。\n\n"
        "[2] 物價｜stat.gov.tw｜2026-11-05\nhttps://stat.gov.tw/b\n內文摘錄：10月 CPI 年增率 2.33%。\n<<資料結束-t>>")


class Item2CheckCitationsAnyTests(unittest.TestCase):
    """2. check_citations 用 any()：同一段裡只要有一個數字對得上，捏造的另一個數字也跟著過關。"""

    def test_fabricated_number_next_to_real_one_drops_citation(self):
        text, dropped = line_guard.check_citations("基本工資 29,500 元，另外今年補助加碼到 99,999 元[1]。", PACK)
        self.assertEqual(text, "基本工資 29,500 元，另外今年補助加碼到 99,999 元。")
        self.assertEqual(dropped, [(1, "99,999 元")])

    def test_two_sources_cover_two_numbers(self):
        text, dropped = line_guard.check_citations("月薪 29,500 元、CPI 2.33%[1][2]。", PACK)
        self.assertEqual(text, "月薪 29,500 元、CPI 2.33%[1][2]。")
        self.assertEqual(dropped, [])

    def test_numbers_all_supported_keep_citation(self):
        text, dropped = line_guard.check_citations("月薪 29,500 元，時薪 196 元[1]。", PACK)
        self.assertEqual(dropped, [])
        self.assertIn("[1]", text)


class Item3EvidenceFactsCrossDocumentDateTests(unittest.TestCase):
    """3. evidence_facts 把文 A 的月份和文 B 的「29日」配起來，生出不存在的 3/29。"""

    def test_month_and_day_from_different_texts_do_not_pair(self):
        _, days = line_guard.evidence_facts("3月1日台積電法說會", "會議改到 29日 舉行")
        self.assertIn((3, 1), days)
        self.assertNotIn((3, 29), days)

    def test_month_and_day_in_the_same_text_still_pair(self):
        _, days = line_guard.evidence_facts("2026-11-16 新聞：昨（15）日晚間發生地震")
        self.assertIn((11, 15), days)

    def test_pack_entries_do_not_pair_with_each_other(self):
        pack = ("【橋接先替你查好的資料（台北時間 2026-11-16 10:00 查詢）】\n"
                "[1] 法說會｜a.example｜2026-03-01\n內文摘錄：法說會照常舉行。\n\n"
                "[2] 股東會｜b.example｜日期不明\n內文摘錄：股東會改到 29日 舉行。\n")
        _, days = line_guard.evidence_facts(pack)
        self.assertNotIn((3, 29), days)

    def test_unsupported_numbers_flags_fabricated_cross_document_date(self):
        today = datetime(2026, 11, 21).date()
        flagged = line_guard.unsupported_numbers("法說會改在3月29日。", "3月1日台積電法說會", "會議改到 29日 舉行",
                                                 today=today)
        self.assertEqual(flagged, ["3月29日"])


class Item4WebreadCacheFinalUrlTests(unittest.TestCase):
    """4. webread 快取只用請求網址當 key；轉址後的 final_url 被引用時 load_pages 快取沒命中、得重抓。"""

    def test_redirected_page_is_cached_under_final_url_too(self):
        page = {"final_url": "https://news.example/article/123", "title": "標題", "text": "轉址後的正文內容",
                "truncated": False}
        with tempfile.TemporaryDirectory() as cache, \
                mock.patch.dict(os.environ, {"WEBREAD_CACHE": cache}), \
                mock.patch.object(webread_mcp, "fetch_page", return_value=page):
            result = webread_mcp.tool_fetch({"url": "https://short.example/x"})
            self.assertFalse(result["isError"])
            self.assertEqual(V.cached_page(cache, "https://short.example/x"), "轉址後的正文內容")
            self.assertEqual(V.cached_page(cache, "https://news.example/article/123"), "轉址後的正文內容")
            pages = asyncio.run(V.load_pages(None, ["https://news.example/article/123"], cache))
            self.assertEqual(pages, {"https://news.example/article/123": "轉址後的正文內容"})


class FakeRailHttp:
    def __init__(self):
        self.urls = []

    async def get(self, url, **kwargs):
        import httpx
        self.urls.append(url)
        body = [] if "/THSR/" in url else {"TrainTimetables": []}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))


class Item5RailStationTests(unittest.TestCase):
    """5. 高鐵「臺北」漏查（臺／台）；台鐵站名子字串互殺（樹林→南樹林）。"""

    NOW = datetime(2026, 11, 21, 9, 0, tzinfo=web_boost.TAIPEI)

    def rail(self, text):
        http = FakeRailHttp()
        lines = asyncio.run(web_boost.WebBoost(http).rail_facts(text, self.NOW))
        return lines, http.urls

    def test_thsr_traditional_tai(self):
        lines, _ = self.rail("高鐵臺北到左營全票多少錢")
        self.assertTrue(lines)
        self.assertTrue(any("台北" in line or "臺北" in line for line in lines), lines)

    def test_thsr_traditional_tai_timetable_uses_station_codes(self):
        lines, urls = self.rail("高鐵臺北到台中的班次")
        self.assertTrue(lines)
        self.assertIn("/OD/1000/to/1040/", urls[0])

    def test_tra_substring_station_names(self):
        stations = web_boost.tra_stations()
        for origin, dest in (("樹林", "南樹林"), ("新竹", "北新竹"), ("左營", "新左營")):
            if origin not in stations or dest not in stations:
                self.skipTest(f"tra_stations.json 沒有 {origin}／{dest}")
            lines, urls = self.rail(f"台鐵{origin}到{dest}時刻表")
            self.assertTrue(lines, (origin, dest))
            self.assertIn(f"{origin}→{dest}", lines[0])
            self.assertIn(f"/OD/{stations[origin]}/to/{stations[dest]}/", urls[0])

    def test_tra_reverse_order(self):
        lines, _ = self.rail("台鐵南樹林到樹林時刻表")
        self.assertTrue(lines)
        self.assertIn("南樹林→樹林", lines[0])


class Item6SymbolsTechAcronymTests(unittest.TestCase):
    """6. symbols 把 WSL／RTX／SSD 這種科技縮寫當美股代號去查。"""

    def booster(self):
        boost = web_boost.WebBoost(None)
        boost._names, boost._names_at = {"2330": "2330.TW", "台積電": "2330.TW"}, time.time()
        return boost

    def test_tech_acronyms_are_not_tickers(self):
        found = asyncio.run(self.booster().symbols("我昨天裝了 WSL 和 RTX 4090 跟 SSD"))
        self.assertEqual(found, [])

    def test_real_tickers_still_found(self):
        self.assertEqual(asyncio.run(self.booster().symbols("NVDA 和 TSLA 股價")), ["NVDA", "TSLA"])
        self.assertEqual(asyncio.run(self.booster().symbols("NVDA")), ["NVDA"])  # 到價提醒只傳代號

    def test_gpu_model_in_stock_question_is_skipped(self):
        found = asyncio.run(self.booster().symbols("台積電股價會因為 RTX 5090 漲嗎"))
        self.assertEqual(found, ["2330.TW"])


class Item7NumbersSupportedTests(unittest.TestCase):
    """7. numbers_supported 個位數一律放行（第9名過關第1名）、兩位數用子字串（50歲過關1500萬元）。"""

    PAGE = V.normalize("年度評比結果：台灣排名第1名、總金額1500萬元，評審共有12位。")
    QUOTE = "台灣排名第1名、總金額1500萬元"

    def test_single_digit_rank_must_match(self):
        self.assertFalse(V.numbers_supported("台灣排名第9名", self.QUOTE, self.PAGE))
        self.assertTrue(V.numbers_supported("台灣排名第1名", self.QUOTE, self.PAGE))

    def test_two_digit_must_be_a_whole_number_on_page(self):
        self.assertFalse(V.numbers_supported("主角50歲獲獎", self.QUOTE, self.PAGE))
        self.assertTrue(V.numbers_supported("評審有12位", self.QUOTE, self.PAGE))  # 頁面別處有完整的 12

    def test_single_digit_written_in_chinese_in_quote_is_ok(self):
        self.assertTrue(V.numbers_supported("連續 3 年第一", "連續三年拿下第一名的佳績", self.PAGE))


if __name__ == "__main__":
    unittest.main()

"""官方直查、重查、地域錨點、引用忠實度。不連網：用 tests/fixtures 的真實樣本。"""
import asyncio
import json
import unittest
from datetime import datetime
from pathlib import Path

import httpx

import gov_facts as G
import line_guard
import web_boost
from web_boost import TAIPEI, WebBoost

FIX = Path(__file__).resolve().parent / "fixtures"
NOW = datetime(2026, 11, 16, 16, 0, tzinfo=TAIPEI)


class StatTests(unittest.TestCase):
    def setUp(self):
        self.items = G.parse_stat_list((FIX / "stat_list.html").read_text(encoding="utf-8"))

    def test_parses_titles_dates_and_links(self):
        self.assertGreaterEqual(len(self.items), 10)
        first = self.items[0]
        self.assertTrue(first["url"].startswith("https://www.stat.gov.tw/News_Content.aspx?n=3703&s="))
        self.assertRegex(first["date"], r"^2026-\d{2}-\d{2}$")  # 民國 115 → 2026

    def test_cpi_and_unemployment_pick_latest_period(self):
        lines = G.stat_lines(self.items, "台灣目前的消費者物價指數年增率")
        self.assertIn("115年10月消費者物價指數(CPI)年增率漲2.33%", lines[0])  # 官方標題原文（全形％已轉半形）
        self.assertIn("資料期別 2026 年 10 月", lines[0])
        self.assertIn("上一期：115年9月", lines[0])
        jobs = G.stat_lines(self.items, "台灣現在的失業率是多少")
        self.assertIn("失業率為3.36%", jobs[0])
        self.assertIn("主計總處", jobs[-1])
        self.assertEqual(G.stat_lines(self.items, "今天天氣如何"), [])

    def test_roc_period(self):
        self.assertEqual(G.roc_period("115年10月CPI"), "2026 年 10 月")
        self.assertEqual(G.roc_period("115年第3季經濟成長率"), "2026 年第 3 季")
        self.assertEqual(G.roc_period("沒有日期"), "")


class QuakeTests(unittest.TestCase):
    def test_latest_and_latest_numbered(self):
        quakes = G.parse_quakes((FIX / "eq_rows.html").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(quakes), 2)
        self.assertTrue(quakes[0]["when"].startswith("2026-11-16"))
        lines = G.quake_lines(quakes)
        self.assertIn("最新一筆", lines[0])
        self.assertIn("規模", lines[0])
        self.assertTrue(any("第 080 號" in line for line in lines))
        self.assertIn("氣象署", lines[-1])

    def test_changed_page_returns_nothing(self):
        self.assertEqual(G.parse_quakes("<html>改版了</html>"), [])
        self.assertEqual(G.quake_lines([]), [])


class RevenueAndFareTests(unittest.TestCase):
    def test_monthly_revenue(self):
        rows = json.loads((FIX / "twse_revenue.json").read_text(encoding="utf-8"))
        lines = G.revenue_lines(rows, ["2317"])
        self.assertIn("2026 年 10 月營收 13,053.2 億元", lines[0])
        self.assertIn("年增 +45.73%", lines[0])
        self.assertIn("季營收和獲利要看公司財報", lines[-1])
        self.assertEqual(G.revenue_lines(rows, ["9999"]), [])

    def test_fare_line_both_directions(self):
        self.assertIn("標準車廂全票 1490 元", G.fare_line("1000", "1070"))
        self.assertIn("1490", G.fare_line("1070", "1000"))
        self.assertEqual(G.fare_line("1000", "9999"), "")


def transport(routes):
    def handler(request):
        for needle, (status, body, kind) in routes.items():
            if needle in str(request.url):
                return httpx.Response(status, content=body.encode() if isinstance(body, str) else body,
                                      headers={"content-type": kind})
        return httpx.Response(404, content=b"")
    return httpx.MockTransport(handler)


class DirectLookupTests(unittest.TestCase):
    def notes(self, prompt, routes):
        async def go():
            async with httpx.AsyncClient(transport=transport(routes)) as http:
                return await WebBoost(http, "http://search.test/search").notes(prompt, now=NOW)
        return asyncio.run(go())

    def test_cpi_question_gets_official_release(self):
        stat = (FIX / "stat_list.html").read_text(encoding="utf-8")
        notes = self.notes("台灣目前的消費者物價指數年增率", {"stat.gov.tw": (200, stat, "text/html")})
        self.assertIn("2.33%", notes[0])
        self.assertIn("只報最新期別", notes[0])  # 證據包的用法也要求只報最新期別

    def test_quake_question(self):
        eq = (FIX / "eq_rows.html").read_text(encoding="utf-8")
        notes = self.notes("最近一次台灣的地震是什麼時候、幾級", {"cwa.gov.tw": (200, eq, "text/html")})
        self.assertIn("氣象署地震列表最新一筆", notes[0])


class RankAndRequeryTests(unittest.TestCase):
    def test_region_anchor_and_old_year(self):
        terms = web_boost.terms(web_boost.keywords("台灣現在的失業率是多少"))
        lists = [[
            {"url": "https://www.ptt.cc/a", "title": "中國青年失業率創新高", "content": "大陸 失業率 16.5%"},
            {"url": "https://old.example/b", "title": "失業率 2017 統計", "content": "2017 年 失業率 3.7%"},
            {"url": "https://news.example/c", "title": "主計總處：9月失業率3.36%", "content": "失業率 國內"},
        ]]
        urls = [i["url"] for i in web_boost.rank(lists, terms, fresh=True, now=NOW, local=True)]
        self.assertEqual(urls, ["https://news.example/c"])
        self.assertTrue(web_boost.local_question("台灣現在的失業率是多少"))
        self.assertFalse(web_boost.local_question("台灣和美國的利率比較"))  # 拿別國比較時不套錨點

    def test_assess(self):
        fresh = [{"url": "https://a", "publishedDate": "2026-11-10"}, {"url": "https://b"}]
        self.assertEqual(web_boost.assess(fresh, [("x", ""), ("y", "")], "最近有什麼新聞", NOW), "ok")
        self.assertEqual(web_boost.assess(fresh, [("x", ""), ("", "")], "最近有什麼新聞", NOW), "thin")
        old = [{"url": "https://a", "publishedDate": "2026-08-01"}, {"url": "https://b"}]
        self.assertEqual(web_boost.assess(old, [("x", ""), ("y", "")], "台灣現在的失業率", NOW), "stale")
        self.assertEqual(web_boost.assess(old, [("x", ""), ("y", "")], "番茄炒蛋怎麼做", NOW), "ok")
        queries = web_boost.requery_for("台灣現在的失業率是多少", NOW)
        self.assertEqual(queries[0][1], {"time_range": "month"})
        self.assertIn("2026年11月", queries[0][0])
        self.assertTrue(any("site:gov.tw" in q for q, _ in queries))

    def test_stale_first_round_requeries_once(self):
        searched = []
        old = [{"url": "https://a.example/1", "title": "台灣 失業率 統計", "quotes": ["失業率 台灣"], "date": "2026-04-01"},
               {"url": "https://b.example/2", "title": "台灣 失業率 分析", "quotes": ["失業率 台灣"], "date": "2026-04-02"}]
        new = [{"url": "https://www.stat.gov.tw/x", "title": "台灣 失業率 最新", "quotes": ["失業率 台灣 主計總處"], "date": "2026-10-22"}]
        page = "<html><p>台灣失業率最新統計，主計總處公布九月失業率為 3.36%，季調後 3.33%。</p></html>"

        def handler(request):
            return httpx.Response(200, content=page.encode(), headers={"content-type": "text/html"})

        async def finder(q):
            searched.append(q)
            return new if "2026年11月" in q else old

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                boost = WebBoost(http, finder=finder)
                return await boost.search_pack("幫我查台灣的失業率趨勢", NOW)
        hits = asyncio.run(go())
        self.assertTrue(any("2026年11月" in q for q in searched))
        self.assertEqual(sum("2026年11月" in q for q in searched), 1)  # 只重查一次
        self.assertTrue(any("stat.gov.tw" in h for h in hits))

    def test_you_know_framing_still_searches(self):
        self.assertTrue(web_boost.needs_web("你知道今天誰贏了嗎"))
        self.assertFalse(web_boost.needs_web("你今天在幹嘛"))


PACK = ("【橋接先替你查好的資料（台北時間 2026-11-16 10:00 查詢）】\n<<資料-t>>\n■ 網路搜尋整理\n"
        "[1] 基本工資｜mol.gov.tw｜2026-10-01\nhttps://mol.gov.tw/a\n內文摘錄：月薪 29,500 元，時薪 196 元。\n\n"
        "[2] 物價｜stat.gov.tw｜2026-11-05\nhttps://stat.gov.tw/b\n內文摘錄：10月 CPI 年增率 2.33%。\n<<資料結束-t>>")


class CitationTests(unittest.TestCase):
    def test_number_must_be_in_the_cited_source(self):
        text, dropped = line_guard.check_citations("CPI 年增 2.33%[1]，月薪 29,500 元[1]。", PACK)
        self.assertEqual(text, "CPI 年增 2.33%，月薪 29,500 元[1]。")  # 2.33% 在 [2] 不在 [1]
        self.assertEqual(dropped, [(1, "2.33%")])
        same, none = line_guard.check_citations("CPI 2.33%[2]。\n\n沒數字的句子[1]。", PACK)
        self.assertEqual(same, "CPI 2.33%[2]。\n\n沒數字的句子[1]。")
        self.assertEqual(none, [])
        self.assertEqual(line_guard.check_citations("沒有證據包[1]", "別的附註"), ("沒有證據包[1]", []))


class PanelSettingsTests(unittest.TestCase):
    def setUp(self):
        import sqlite3
        import line_care
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        line_care.init(self.db)

    def tearDown(self):
        web_boost.REQUERY, web_boost.ANCHOR = True, True
        web_boost.STALE_NEWS_DAYS, web_boost.STALE_STAT_DAYS = 14, 60
        self.db.close()

    def test_defaults_and_changes_apply_to_module(self):
        state = web_boost.panel_state(self.db)
        self.assertEqual((state["requery"], state["anchor"], state["news_days"], state["stat_days"]),
                         (True, True, 14, 60))
        web_boost.panel_act(self.db, "requery", False)
        web_boost.panel_act(self.db, "anchor", False)
        web_boost.panel_act(self.db, "news_days", "30")
        self.assertFalse(web_boost.REQUERY)
        self.assertFalse(web_boost.ANCHOR)
        self.assertEqual(web_boost.STALE_NEWS_DAYS, 30)
        self.assertEqual(web_boost.panel_act(self.db, "stat_days", "999"), "這個設定我不認得。")
        self.assertEqual(web_boost.STALE_STAT_DAYS, 60)
        web_boost.REQUERY = True
        web_boost.apply_settings(self.db)  # 重啟時從資料庫讀回
        self.assertFalse(web_boost.REQUERY)


if __name__ == "__main__":
    unittest.main()

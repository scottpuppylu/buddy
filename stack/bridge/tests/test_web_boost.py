"""The bridge pre-searches for light default models: triggers, ranking, page excerpts, direct lookups."""
import asyncio
import json
import unittest
from datetime import datetime

import httpx

import her_name
import web_boost
from web_boost import WebBoost, TAIPEI

NOW = datetime(2026, 11, 15, 10, 0, tzinfo=TAIPEI)


class TriggerTests(unittest.TestCase):
    def test_world_questions_trigger(self):
        for text in ("台積電現在股價多少？", "今天美元兌台幣匯率多少", "台北明天會下雨嗎", "最近有什麼電影",
                     "2026 世界盃足球賽冠軍是誰", "幫我查一下 iPhone 18 發表日"):
            self.assertTrue(web_boost.needs_web(text), text)

    def test_chitchat_does_not(self):
        for text in ("你現在在幹嘛", "嗨", "我今天好累喔", "你最近好嗎", "/deep on", "晚安小星",
                     "今天好累喔", "最近好忙", "今天好冷喔", "昨天睡超晚", "剛剛吃飽了", "這週報表交完了"):
            self.assertFalse(web_boost.needs_web(text), text)

    def test_time_word_questions_still_trigger(self):
        for text in ("現在幾點", "今天是幾號", "最近有什麼好看的劇", "今天的比賽結果", "這週有哪些新片",
                     "明天會不會很冷", "目前的狀況怎樣"):
            self.assertTrue(web_boost.needs_web(text), text)

    def test_complex_questions(self):
        self.assertTrue(web_boost.is_complex("幫我比較台灣三大電信的 5G 資費、各自優缺點，再建議學生該選哪家"))
        self.assertTrue(web_boost.is_complex("電動車補助取消對車市有什麼影響？為什麼政府要這樣做？"))
        self.assertFalse(web_boost.is_complex("台積電股價多少"))
        self.assertFalse(web_boost.is_complex("你建議我吃什麼"))

    def test_nothing_recommends_deep_research(self):
        # 深度研究保留、預設關，她聊天中不主動建議
        for note in (web_boost.COMPLEX_NOTE, web_boost.NO_EVIDENCE, web_boost.PACK_USAGE):
            for word in ("/deep", "深查", "深度研究"):
                self.assertNotIn(word, note)

    def test_queries_add_keywords_year_and_news_category(self):
        queries = web_boost.queries_for(her_name.HER + "幫我查最近台灣有什麼重大新聞？", NOW)
        self.assertEqual(queries[0], ("最近台灣有什麼重大新聞", {}))
        self.assertEqual(queries[1], ("台灣 重大新聞 2026", {"time_range": "year"}))
        self.assertEqual(queries[2], ("台灣 重大新聞", {"categories": "news", "time_range": "month"}))
        plain = web_boost.queries_for("2026 年世界盃足球賽冠軍是哪一隊？", NOW)
        self.assertEqual([q for q, _ in plain], ["2026 年世界盃足球賽冠軍是哪一隊", "2026 年世界盃足球賽冠軍"])


class RankTests(unittest.TestCase):
    def test_drops_unrelated_and_prefers_official(self):
        terms = web_boost.terms("台積電 股價")
        lists = [[
            {"url": "https://en.wikipedia.org/wiki/2026", "title": "2026 - Wikipedia", "content": "2026 events"},
            {"url": "https://vietnam.travel/dishes", "title": "21 must-try Vietnamese dishes", "content": "pho"},
            {"url": "https://kknews.cc/a", "title": "台積電股價大解析", "content": "台積電 股價"},
            {"url": "https://tw.stock.yahoo.com/quote/2330.TW", "title": "台積電(2330.TW) 走勢圖", "content": "股價"},
        ], [
            {"url": "https://www.tw.stock.yahoo.com/quote/2330.TW/", "title": "台積電", "content": "台積電 股價 走勢"},
        ]]
        ranked = web_boost.rank(lists, terms)
        urls = [item["url"] for item in ranked]
        self.assertNotIn("https://vietnam.travel/dishes", urls)
        self.assertNotIn("https://en.wikipedia.org/wiki/2026", urls)
        self.assertTrue(urls[0].startswith("https://tw.stock.yahoo.com"))
        self.assertEqual(len(urls), 2)  # yahoo deduped across queries

    def test_page_text_skips_boilerplate_and_picks_relevant(self):
        raw = ("<html><title>t</title><nav>首頁 新聞 股價 登入登入登入登入</nav><script>var x='台積電股價';</script>"
               "<p>台積電今日股價收在 1,050 元，較前一日上漲 2%，成交量放大。</p>"
               "<p>本網站使用 cookie 以提供更好的瀏覽體驗，繼續瀏覽代表同意。</p></html>")
        title, lines = web_boost.page_text(raw)
        self.assertEqual(title, "t")
        self.assertFalse(any("var x" in line for line in lines))
        excerpt = web_boost.best_passages(lines, web_boost.terms("台積電 股價"))
        self.assertIn("1,050", excerpt)
        self.assertNotIn("cookie", excerpt)


def transport(routes):
    def handler(request):
        for needle, reply in routes.items():
            if needle in str(request.url):
                status, body, kind = reply
                return httpx.Response(status, content=body.encode() if isinstance(body, str) else body,
                                      headers={"content-type": kind})
        return httpx.Response(404, content=b"")
    return httpx.MockTransport(handler)


def chart(price, closes, currency="TWD", name="TSMC"):
    return json.dumps({"chart": {"result": [{
        "meta": {"regularMarketPrice": price, "currency": currency, "longName": name,
                 "regularMarketTime": 1794547804, "regularMarketDayHigh": price + 5, "regularMarketDayLow": price - 5},
        "indicators": {"quote": [{"close": closes}]}}]}})


def finder(routes):
    """搜尋那一端（claude_search.rows 的樣子）：routes 裡 search.test 那份假結果。"""
    async def find(_query):
        rows = json.loads(routes.get("search.test", (200, '{"results": []}'))[1])["results"]
        return [{"title": r["title"], "url": r["url"], "date": str(r.get("publishedDate") or "")[:10], "quotes": [r.get("content") or ""]} for r in rows]
    return find


class BoostTests(unittest.TestCase):
    def run_notes(self, routes, prompt):
        async def go():
            async with httpx.AsyncClient(transport=transport(routes)) as http:
                return await WebBoost(http, finder=finder(routes)).notes(prompt, now=NOW)
        return asyncio.run(go())

    def test_stock_question_uses_direct_quote(self):
        names = json.dumps([{"Code": "2330", "Name": "台積電"}])
        notes = self.run_notes({
            "STOCK_DAY_ALL": (200, names, "application/json"),
            "tpex_mainboard": (200, "[]", "application/json"),
            "chart/2330.TW": (200, chart(1050.0, [1000.0, 1030.0, 1050.0]), "application/json"),
        }, "台積電現在股價多少？")
        self.assertEqual(len(notes), 1)
        self.assertIn("台積電（2330.TW）：最新價 1050 TWD", notes[0])
        self.assertIn("前一交易日收盤 1030", notes[0])
        self.assertNotIn("網路搜尋整理", notes[0])  # short direct question: no search needed

    def test_fx_and_weather(self):
        meteo = json.dumps({"current": {"temperature_2m": 21.5, "apparent_temperature": 20.0, "weather_code": 3},
                            "daily": {"time": ["2026-11-15", "2026-11-16"], "weather_code": [3, 61],
                                      "temperature_2m_max": [24, 22], "temperature_2m_min": [18, 17],
                                      "precipitation_probability_max": [20, 80]}})
        notes = self.run_notes({
            "chart/JPYTWD=X": (200, chart(0.2051, [0.205, 0.2051], "TWD", "JPY/TWD"), "application/json"),
            "open-meteo": (200, meteo, "application/json"),
        }, "日圓現在換台幣多少？順便問台北明天天氣")
        self.assertIn("1 JPY ≈ 0.2051 新台幣", notes[0])
        self.assertIn("100 JPY 約 20.51 台幣", notes[0])
        self.assertIn("台北明天（11/16 週一）：小雨", notes[0])
        self.assertIn("降雨機率 80%", notes[0])

    def test_index_and_warnings_and_no_deep_for_live_weather(self):
        names = json.dumps([{"Code": "2330", "Name": "台積電"}])
        notes = self.run_notes({
            "STOCK_DAY_ALL": (200, names, "application/json"),
            "tpex_mainboard": (200, "[]", "application/json"),
            "chart/^TWII": (200, chart(28100.5, [27900.0, 28100.5], "TWD", "TSEC weighted index"), "application/json"),
        }, "今天台股加權指數收盤多少")
        self.assertIn("台股加權指數（^TWII）：最新價 28100.5", notes[0])
        rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>警報</title></channel></rss>')
        quiet = self.run_notes({"cwa_warning": (200, rss, "application/xml")}, "現在有颱風要來嗎")
        self.assertIn("目前沒有發布任何警報或特報", quiet[0])
        self.assertEqual(quiet.escalate, "")  # 即時天氣不算不夠
        busy = rss.replace("</title>", "</title><item><title><![CDATA[陸上颱風警報]]></title>"
                           "<pubDate>Mon, 16 Nov 2026 08:30:00 GMT</pubDate></item>", 1)
        self.assertIn("陸上颱風警報", self.run_notes({"cwa_warning": (200, busy, "application/xml")}, "颱風警報發布了嗎")[0])

    def test_next_invoice_draw(self):
        self.assertEqual(web_boost.next_invoice_draw(datetime(2026, 11, 16)), "2026-11-25（115 年 9～10 月期）")
        self.assertEqual(web_boost.next_invoice_draw(datetime(2026, 11, 26)), "2027-01-25（115 年 11～12 月期）")
        self.assertEqual(web_boost.next_invoice_draw(datetime(2026, 12, 3)), "2027-01-25（115 年 11～12 月期）")
        self.assertEqual(web_boost.next_invoice_draw(datetime(2026, 2, 1)), "2026-03-25（115 年 1～2 月期）")
        self.assertTrue(web_boost.next_invoice_draw(datetime(2026, 11, 25)).startswith("今天2026-11-25"))

    def test_calendar_questions_search_and_are_not_stale(self):  # sf-03、sf-05
        self.assertTrue(web_boost.needs_web("明年農曆春節是幾月幾號"))
        old = [{"url": "https://a", "publishedDate": "2026-03-01"}, {"url": "https://b"}]
        self.assertEqual(web_boost.assess(old, [("x", ""), ("y", "")], "今年中秋節是幾月幾號", NOW), "ok")
        self.assertEqual(web_boost.assess(old, [("x", ""), ("y", "")], "今年最新的新聞", NOW), "stale")

    def test_search_pack_with_page_excerpt(self):
        results = json.dumps({"results": [
            {"url": "https://zh.wikipedia.org/news/1", "title": "2026 世界盃足球賽決賽 冠軍出爐", "content": "冠軍 世足",
             "engines": ["bing", "brave"], "publishedDate": "2026-11-02T00:00:00"},
            {"url": "https://travel.example/pho", "title": "Vietnamese dishes", "content": "pho"},
        ]})
        page = "<html><p>2026 年世界盃足球賽決賽，阿根廷以二比一拿下冠軍。</p><p>本站使用 cookie 提升體驗。</p></html>"
        notes = self.run_notes({
            "search.test": (200, results, "application/json"),
            "zh.wikipedia.org": (200, page, "text/html; charset=utf-8"),
        }, "2026 年世界盃足球賽冠軍是哪一隊？")
        self.assertEqual(len(notes), 1)
        self.assertIn("[1] 2026 世界盃足球賽決賽 冠軍出爐｜zh.wikipedia.org｜2026-11-02", notes[0])
        self.assertIn("阿根廷以二比一", notes[0])
        self.assertNotIn("travel.example", notes[0])

    def test_page_date_and_snippet_only_results_are_leads(self):
        title, lines, date = web_boost.page_info(
            '<html><head><meta property="article:published_time" content="2026-11-10T08:00:00+08:00">'
            '</head><p>世界盃足球賽決賽今晚登場，門票已經售完。</p></html>')
        self.assertEqual(date, "2026-11-10")
        _, _, ld = web_boost.page_info('<script type="application/ld+json">{"datePublished": "2025-03-04"}</script>')
        self.assertEqual(ld, "2025-03-04")
        results = json.dumps({"results": [
            {"url": "https://zh.wikipedia.org/news/1", "title": "世界盃足球賽 決賽", "content": "冠軍 世足"},
            {"url": "https://www.ltn.com.tw/news/2", "title": "世界盃足球賽 售票", "content": "冠軍 世足 門票"},
        ]})
        page = ('<html><meta name="pubdate" content="2026-11-12"><p>世界盃足球賽決賽今晚登場，'
                '雙方先發名單都已公布。</p></html>')
        notes = self.run_notes({
            "search.test": (200, results, "application/json"),
            "zh.wikipedia.org": (200, page, "text/html; charset=utf-8"),
        }, "幫我查世界盃足球賽決賽")
        self.assertIn("[1] 世界盃足球賽 決賽｜zh.wikipedia.org｜2026-11-12", notes[0])
        self.assertNotIn("[2]", notes[0])
        self.assertIn("只當線索", notes[0])
        self.assertIn("ltn.com.tw", notes[0])

    def test_complex_question_gets_its_note_and_failures_stay_quiet(self):
        notes = self.run_notes({}, "幫我比較台灣三大電信的 5G 資費、各自優缺點，再建議學生該選哪家")
        self.assertEqual(len(notes), 1)  # no lookup needed: only the hint
        self.assertEqual(notes[0], web_boost.COMPLEX_NOTE)

    def test_lookup_that_finds_nothing_says_so(self):
        # 查不到也要附註：不准憑印象補具體數字
        notes = self.run_notes({}, "幫我查板南線捷運全票多少錢")
        self.assertEqual(notes, [web_boost.NO_EVIDENCE])
        self.assertEqual(notes.escalate, "no-evidence")  # 快查沒證據（評測看分流準不準）
        self.assertEqual(self.run_notes({}, "你現在在幹嘛").escalate, "")
        complex_notes = self.run_notes({}, "幫我比較台灣三大電信的 5G 資費、各自優缺點，再建議學生該選哪家")
        self.assertEqual(complex_notes.escalate, "complex")

    def test_rules_and_rates_count_as_lookups(self):
        for prompt in ("勞保老年年金請領年齡是幾歲", "台灣電價夏月和非夏月差多少"):
            self.assertTrue(web_boost.needs_web(prompt), prompt)

    def test_chitchat_adds_nothing(self):
        self.assertEqual(self.run_notes({}, "你現在在幹嘛"), [])

    def test_pack_usage_asks_for_named_sources_no_extra_numbers_and_chat_tone(self):
        # 查完資料的回覆也不可以變成報告。
        pack = web_boost.build_pack(["- 台北明天：多雲，降雨機率 30%。資料源：Open-Meteo"], [], NOW, tag="t1")
        self.assertIn(web_boost.PACK_USAGE, pack)
        for rule in ("點名它的出處", "一則至少一次", "記得的數字也等查到再講", "下一次的日期", "時程、慣例和走勢",
                     "挑一兩個重點講", "串成一兩段口語", "自己的猜測"):
            self.assertIn(rule, pack)
        self.assertTrue(pack.endswith("<<資料結束-t1>>"))
        self.assertIn("票價", web_boost.NO_EVIDENCE)

    def test_notes_do_not_teach_backstage_words(self):
        for note in (web_boost.PACK_USAGE, web_boost.NO_EVIDENCE, web_boost.COMPLEX_NOTE):
            for word in ("這包資料", "耗 token", "token", "老實說", "沒驗證", "念出來"):
                self.assertNotIn(word, note)
        self.assertIn("查到再講", web_boost.NO_EVIDENCE)  # 查證要求還在
        self.assertIn("官方網站", web_boost.NO_EVIDENCE)

    def test_thsr_fare_from_table_without_calling_tdx(self):
        # 票價表從 TDX ODFare 匯出成 assets/thsr_fares.json，只問票價時不打 TDX。
        calls = []

        def counting(routes):
            inner = transport(routes)

            def handler(request):
                calls.append(str(request.url))
                return inner.handle_request(request)
            return httpx.MockTransport(handler)

        async def go(prompt, routes):
            async with httpx.AsyncClient(transport=counting(routes)) as http:
                return await WebBoost(http, finder=finder(routes)).notes(prompt, now=NOW)

        notes = asyncio.run(go("高鐵台北到左營全票多少錢", {}))
        self.assertIn("標準車廂全票 1490 元", notes[0])
        self.assertIn("自由座 1445 元", notes[0])
        self.assertFalse(any("tdx" in url for url in calls))
        rows = json.dumps([{"OriginStopTime": {"DepartureTime": "11:00"}, "DestinationStopTime": {"ArrivalTime": "12:35"},
                            "DailyTrainInfo": {"TrainNo": "0123"}}])
        notes = asyncio.run(go("高鐵台北到左營明天早上11點有哪些班次",
                               {"THSR/DailyTimetable": (200, rows, "application/json")}))
        self.assertIn("11:00 開 → 12:35 到", notes[0])
        self.assertIn("1490 元", notes[0])
        self.assertNotIn("沒有票價", notes[0])


class FollowupAndSuggestionTests(unittest.TestCase):
    def test_followup_merges_previous_question(self):
        self.assertEqual(web_boost.followup_query("那鴻海呢？", "台積電現在股價多少？"), "那鴻海呢？ 台積電現在股價多少？")
        self.assertEqual(web_boost.followup_query("那 2025 年呢？", "2026 年世界盃足球賽冠軍是哪一隊？"),
                         "那 2025 年呢？ 世界盃足球賽冠軍是哪一隊？")
        self.assertEqual(web_boost.followup_query("那你呢", "你今天好嗎"), "那你呢")
        self.assertEqual(web_boost.followup_query("台積電股價", "天氣如何"), "台積電股價")


class RerankTests(unittest.TestCase):
    def test_semantic_rerank_moves_relevant_up(self):
        class Emb:
            def available(self):
                return True

            def embed(self, texts, kind):
                # query and "relevant" texts point the same way, others orthogonal
                return [[1.0, 0.0] if ("牙醫" in t or kind == "query") else [0.0, 1.0] for t in texts]

        boost = WebBoost()
        boost.embedder = Emb()
        items = [{"title": f"無關{i}", "content": ""} for i in range(5)] + [{"title": "牙醫診所", "content": ""}]
        out = boost.rerank("牙醫", items)
        self.assertEqual(out[0]["title"], "牙醫診所")
        boost.embedder = None
        self.assertEqual(boost.rerank("牙醫", items), items)


if __name__ == "__main__":
    unittest.main()

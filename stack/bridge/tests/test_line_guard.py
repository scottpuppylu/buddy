"""送 LINE 前的確定性檢查：網址核對、機密遮蔽、tunnel 路徑白名單、設定頁金鑰輪換。"""
import sqlite3
import unittest
from unittest import mock

import line_guard as G


def found(text, *evidence, **kw):
    """對不到紀錄的「共同過去」句子（只記錄，文字不動）。"""
    return [sentence for _, sentence in G.past_report(text, *evidence, **kw)]


class PastClaimRound3Tests(unittest.TestCase):
    def test_quotes_stay_in_one_sentence(self):
        self.assertEqual(found("他說：「貓啊，這還用問。你上次也這樣說。」我會不好意思。", "你喜歡什麼動物"),
                         ["他說：「貓啊，這還用問。你上次也這樣說。」"])
        self.assertEqual(found("「貓啊，這還用問。」你上次也這樣說。", "你喜歡什麼動物"), ["你上次也這樣說。"])

    def test_made_up_people_are_recorded(self):
        self.assertEqual(found("你室友又偷吃你布丁了吧。今天報告順利嗎？", "今天報告"), ["你室友又偷吃你布丁了吧。"])
        self.assertEqual(found("我就說你可以吧，嘴上說沒把握。恭喜！", "我考過了"), ["我就說你可以吧，嘴上說沒把握。"])

    def test_ordinary_lines_are_not_recorded(self):
        for text, said in (("你室友又偷吃你布丁了吧。", "我室友昨天偷吃我的布丁"), ("你總算記得敲我了喔？先講講你那邊。", "嗨"),
                           ("你總算冒出來了！午休過得怎樣？", "嗨"), ("我也好想吃甜的。你吃了沒？", "好累"),
                           ("連我都不想動了。快去躺。", "好累"), ("你朋友說得對，先休息。", "我朋友叫我先休息"),
                           ("那次的照片我翻不到欸，你再傳一次？", "你記得那次去海邊嗎")):
            self.assertEqual(found(text, said), [], text)


class UrlCheckTests(unittest.TestCase):
    def test_unknown_urls_are_flagged(self):
        allowed = G.urls_in("[1] 中央氣象署 https://www.cwa.gov.tw/V8/C/W/County/index.html")
        text = ("明天會下雨 https://www.cwa.gov.tw/V8/C/W/County/index.html 。"
                "另外看 https://cwa.gov.tw 首頁，還有 https://fake.example.com/news/123")
        out = G.mark_unverified(text, allowed)
        self.assertIn("index.html 。", out)
        self.assertIn("https://cwa.gov.tw 首頁", out)
        self.assertIn("https://fake.example.com/news/123" + G.UNVERIFIED, out)
        self.assertEqual(out.count(G.UNVERIFIED), 1)

    def test_sources_structure(self):
        found = G.source_urls([{"source": {"name": "x"}, "metadata": [{"source": "https://a.tw/b/"}]}])
        self.assertEqual(found, {"a.tw/b"})
        self.assertEqual(G.mark_unverified("沒有網址", set()), "沒有網址")


PACK = ("■ 網路搜尋整理\n[1] 基本工資審議結果｜mol.gov.tw｜2026-09-03\nhttps://www.mol.gov.tw/news/1\n摘要：…\n\n"
        "[2] 最低工資新聞｜cna.com.tw\nhttps://www.cna.com.tw/news/2\n摘要：…")


class CitationTests(unittest.TestCase):
    def test_pack_numbers_become_site_names_and_sources(self):
        refs = G.pack_refs("無關", PACK)
        text, cited = G.resolve_citations("月薪 29,500 元[1][2]，2027 年再調[2]。另有[9]。", refs)
        self.assertEqual(text, "月薪 29,500 元（mol.gov.tw、cna.com.tw），2027 年再調（cna.com.tw）。另有。")
        self.assertEqual([c["url"] for c in cited], ["https://www.mol.gov.tw/news/1", "https://www.cna.com.tw/news/2"])

    def test_made_up_numbers_dropped_when_pack_has_no_items(self):
        text, cited = G.resolve_citations("台積電 2350 元[1]。", {}, pack_present=True)
        self.assertEqual((text, cited), ("台積電 2350 元。", []))
        self.assertTrue(G.has_pack("【橋接先替你查好的資料（台北時間 2026-11-15 22:00 查詢）】"))

    def test_without_pack_nothing_changes(self):
        self.assertEqual(G.resolve_citations("見[1]", {}), ("見[1]", []))

    def test_markdown_link_text_is_left_alone(self):
        text, _ = G.resolve_citations("看[1](https://x.test)", G.pack_refs(PACK))
        self.assertEqual(text, "看[1](https://x.test)")


TODAY = __import__("datetime").date(2026, 11, 15)
RAIL_PACK = ("【橋接先替你查好的資料（台北時間 2026-11-15 23:10 查詢）】\n■ 直查資料源\n"
             "- 高鐵 台北→左營（11/15）23:10 之後沒有班次了。（這份只有時刻、沒有票價，票價要看高鐵官網。）")


class UnsupportedNumberTests(unittest.TestCase):
    """發票下一期開獎日也是自己推的。"""

    def test_made_up_fares_get_a_reminder(self):
        reply = "標準車廂全票 1,490 元，自由座 1,445 元，商務艙 2,440 元左右。今天 11/15 的末班車已經過了啦。"
        text, flagged = G.flag_unsupported(reply, RAIL_PACK, "高鐵台北到左營全票多少錢", today=TODAY)
        self.assertEqual(flagged, ["1,490 元", "1,445 元", "2,440 元"])
        self.assertTrue(text.startswith(reply))
        self.assertIn("1,490 元、1,445 元、2,440 元 不在這次查到的資料裡", text)

    def test_made_up_far_dates_are_caught_but_near_ones_pass(self):
        pack = "115年07-08月 統一發票：特別獎 89996565（1000 萬）"
        reply = "特別獎 89996565，一千萬。9～10 月那期 11/25 才開獎，明天 11/16 先別急，2026-12-25 再說。"
        self.assertEqual(G.unsupported_numbers(reply, pack, today=TODAY), ["11/25", "2026-12-25"])

    def test_numbers_from_the_pack_pass_even_when_rounded_or_rescaled(self):
        pack = ("- 台積電（2330.TW）：最新價 2350 TWD（成交時間 2026-11-13 13:30），前一交易日收盤 2340，"
                "漲跌 +10.00（+0.43%）。- 1 USD ≈ 32.8750 新台幣。月薪2萬9500元，合併營收 3.02兆元，費率 5.17%。")
        reply = ("台積電上週五（11/13）收 2,350 元，漲 10 塊、0.43%；美元大概 32.88 台幣，約 33 元。"
                 "基本工資 29,500 元（2.95 萬元、2萬9500元），營收 3.02 兆元、約 3 兆元，費率 5.17%。")
        self.assertEqual(G.unsupported_numbers(reply, pack, today=TODAY), [])

    def test_user_numbers_common_sense_and_shown_arithmetic_are_left_alone(self):
        question = "我月薪 42,000 元，扣 12% 之後剩多少"
        reply = "42,000 元扣 12% 是 36,960 元，100% 確定。現在 23:10，你 65 歲才能領，一天 24 小時。"
        self.assertEqual(G.unsupported_numbers(reply, question, today=TODAY), [])
        self.assertEqual(G.unsupported_numbers("今天 2026 年天氣不錯", today=TODAY), [])
        pack = "最新價 2350，前一交易日收盤 2340"
        self.assertEqual(G.unsupported_numbers("收 2,350 元，比前一天 2,340 元漲 10 塊、0.43%。", pack, today=TODAY), [])
        # 沒寫運算元的數字照樣要有根據
        self.assertEqual(G.unsupported_numbers("勞保每月自付 1,050 元。", question, today=TODAY), ["1,050 元"])

    def test_chinese_numerals_and_news_style_days_count_as_evidence(self):
        pack = ("[1] 東部海域地震｜pts.org.tw｜2026-08-16\n昨（15）日晚間發生規模5.2的地震。"
                "廿至廿四歲失業率仍高於百分之十，整體約百分之三。")
        reply = "8/15 晚上規模 5.2，年輕人失業率超過 10%，整體大約 3%。"
        self.assertEqual(G.unsupported_numbers(reply, pack, today=TODAY), [])
        self.assertEqual(G.unsupported_numbers("9/15 那次", pack, today=TODAY), ["9/15"])  # 月份對不上照標
        english = "摘要：Aug 16, 2026 · 台灣東部海域，昨（15）日晚間發生規模5.2的地震。"
        self.assertEqual(G.unsupported_numbers("8/15 晚上規模 5.2", english, today=TODAY), [])
        self.assertIsNone(G._cn_number("百"))

    def test_numbers_inside_urls_do_not_count(self):
        self.assertEqual(G.unsupported_numbers("看 https://x.test/p/1490 這篇", today=TODAY), [])
        self.assertEqual(G.unsupported_numbers("1,490 元", "https://x.test/fare/1490", today=TODAY), ["1,490 元"])

    def test_no_claims_means_no_change(self):
        self.assertEqual(G.flag_unsupported("查不到票價，去高鐵官網看", RAIL_PACK, today=TODAY),
                         ("查不到票價，去高鐵官網看", []))
        self.assertEqual(G.flag_unsupported(None, RAIL_PACK), (None, []))

    def test_long_lists_are_shortened(self):
        reply = "。".join(f"第 {i} 項 {n} 元" for i, n in enumerate((1237, 5821, 9377, 2903, 7451, 6089), 1))
        text, flagged = G.flag_unsupported(reply, today=TODAY)
        self.assertEqual(len(flagged), 6)
        self.assertIn("2903 元等 不在", text)


class ToolMarkupTests(unittest.TestCase):
    def test_tool_call_text_never_reaches_line(self):
        import line_text
        raw = '好喔\n<tool_call>{"name": "web_search", "arguments": {"queries": ["勞保"]}}</tool_call>'
        self.assertEqual(line_text.for_line(raw), "好喔")
        self.assertEqual(line_text.for_line('<tool_call>{"name": "x"}</tool_call>'), "")


class RedactTests(unittest.TestCase):
    def test_known_and_pattern_secrets(self):
        text, hits = G.redact("token 是 abcdefghijklmnop1234，另一把 sk-" + "A" * 30, ["abcdefghijklmnop1234"])
        self.assertEqual(hits, 2)
        self.assertNotIn("abcdefghijklmnop1234", text)
        self.assertNotIn("sk-AAAA", text)

    def test_outgoing_keeps_subclass_attributes(self):
        class Rich(str):
            pass
        value = Rich("key sk-" + "B" * 30)
        value.suggestions = ("a",)
        with mock.patch.object(G, "known_secrets", return_value=[]):
            out = G.redact_outgoing([value, "平常的話"])
        self.assertIsInstance(out[0], Rich)
        self.assertEqual(out[0].suggestions, ("a",))
        self.assertIn(G.MASK, out[0])
        self.assertEqual(out[1], "平常的話")

    def test_env_secrets_are_known(self):
        with mock.patch.dict("os.environ", {"LINE_CHANNEL_TOKEN": "x" * 40, "HOME_DIR": "y" * 40}):
            secrets = G.known_secrets()
        self.assertIn("x" * 40, secrets)
        self.assertNotIn("y" * 40, secrets)


class PanelKeyTests(unittest.TestCase):
    def test_key_rotates_after_30_days(self):
        import line_web_panel as P
        db = sqlite3.connect(":memory:")
        P.init(db)
        first = P.key_for(db, "U1", now=1000)
        self.assertEqual(P.key_for(db, "U1", now=1000 + 29 * 86400), first)
        second = P.key_for(db, "U1", now=1000 + 31 * 86400)
        self.assertNotEqual(first, second)
        self.assertEqual(P.sender_for(db, second, now=1000 + 31 * 86400), "U1")
        self.assertIsNone(P.sender_for(db, first, now=1000 + 31 * 86400))


class TunnelPathTests(unittest.TestCase):
    def test_only_public_paths_through_tunnel(self):
        import asyncio
        import app
        from starlette.requests import Request

        def request(path, cf):
            headers = ([(b"cf-ray", b"abc")] if cf else []) + [(b"host", b"127.0.0.1:18791")]
            return Request({"type": "http", "method": "GET", "path": path, "headers": headers,
                            "query_string": b"", "server": ("x", 80), "scheme": "http", "root_path": ""})

        async def ok(_):
            return "passed"

        self.assertEqual(asyncio.run(app.public_paths_only(request("/health", False), ok)), "passed")
        self.assertEqual(asyncio.run(app.public_paths_only(request("/panel", True), ok)), "passed")
        self.assertEqual(asyncio.run(app.public_paths_only(request("/webhooks/line", True), ok)).status_code, 404)
        blocked = asyncio.run(app.public_paths_only(request("/health", True), ok))
        self.assertEqual(blocked.status_code, 404)


if __name__ == "__main__":
    unittest.main()

"""讀網頁改用 trafilatura 抽正文＋WHATWG／charset_normalizer 解編碼。
全部用合成網頁（照 CNA、LTN、ASP.NET、Big5／GBK 頁的版型寫），不連網。"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web_boost  # noqa: E402
import webread_mcp as W

ARTICLE = ("台北市政府今天宣布，明年起捷運票價維持不變，並擴大學生定期票的適用範圍。"
           "交通局長表示，這項政策預計讓二十萬名學生受惠，每年補貼金額約三億元。"
           "市議員則提醒，捷運公司的財務狀況仍需持續追蹤，避免虧損擴大影響服務品質。")
ARTICLE2 = "交通局也說，明年第二季會再檢討公車轉乘優惠，並在各站加裝更多電子看板，方便民眾查詢到站時間。"

# CNA 型：頁面最上面是隱私權／Cookie 聲明，接著才是新聞
CNA = f"""<html><head><title>捷運票價明年不漲 | 中央社 CNA</title>
<meta property="article:published_time" content="2026-12-10T10:00:00+08:00"></head><body>
<div class="privacy-notice"><p>本網站使用 Cookie 及相關技術提供更好的服務，繼續瀏覽即表示您同意我們的隱私權政策與使用條款，詳細內容請參閱隱私權聲明。</p>
<a href="/privacy">了解更多</a> <a href="#">我知道了</a></div>
<div class="wrap"><h1>捷運票價明年不漲</h1><div class="updatetime">2026/12/10 10:00</div>
<article class="paragraph"><p>{ARTICLE}</p><p>{ARTICLE2}</p></article></div>
<div class="footer-like">中央通訊社 版權所有 未經授權不得轉載 Copyright © 2026 CNA</div></body></html>"""

# LTN 型：沒有 <nav>，開頭是一大串 <ul> 選單字
MENU = "".join(f"<li><a href='/c/{i}'>{w}</a></li>" for i, w in enumerate(
    "首頁 即時 熱門 政治 社會 生活 健康 國際 地方 蒐奇 影音 財經 娛樂 汽車 時尚 體育 3C 評論 玩咖 食譜 "
    "地產 專區 服務 自由電子報 自由財經 自由娛樂 自由體育 自由評論 訂閱 粉絲團 客服 APP".split()))
LTN = f"""<html><head><title>捷運票價明年不漲 - 生活 - 自由時報電子報</title></head><body>
<div class="topmenu"><ul>{MENU}</ul></div>
<div class="whitecon"><h1>捷運票價明年不漲</h1><div class="text"><p>{ARTICLE}</p><p>{ARTICLE2}</p></div></div>
<div class="menu-bottom"><ul>{MENU}</ul></div></body></html>"""

# ASP.NET WebForms：整頁包在 <form runat=server>，舊版 web_boost 跳過 form 讀到 0 行
ASPX = f"""<html><head><title>最新消息 - 行政院主計總處</title></head><body>
<form method="post" action="./News_Content.aspx?n=1&amp;s=2" id="form1">
<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="dDwtMTA4MTY3NTk1Mjs7Pg==" />
<div class="area-essay"><h2>115年11月消費者物價指數</h2>
<p>115年11月消費者物價指數（CPI）較上年同月漲1.52%，主因蔬菜價格上漲及外食費持續走高；扣除蔬果及能源後之核心CPI年增1.61%。</p>
<p>累計1至11月CPI平均較上年同期漲1.73%，核心CPI漲1.82%。躉售物價指數（WPI）年減0.85%。</p></div>
</form></body></html>"""

# 不誤擋反例：短新聞（只有一段）、純表格頁、單段公告
SHORT_NEWS = """<html><head><title>快訊</title></head><body><article>
<p>台鐵今天上午八點因號誌故障，北上列車延誤約二十分鐘，目前已恢復正常行駛。</p></article></body></html>"""
TABLE_PAGE = """<html><head><title>匯率表</title></head><body><table>
<tr><th>幣別</th><th>現金買入</th><th>現金賣出</th></tr>
<tr><td>美金 (USD)</td><td>31.85</td><td>32.52</td></tr>
<tr><td>日圓 (JPY)</td><td>0.2041</td><td>0.2169</td></tr>
<tr><td>歐元 (EUR)</td><td>33.12</td><td>34.46</td></tr></table></body></html>"""
NOTICE = """<html><head><title>公告</title></head><body><div class="notice">
<p>本館將於十二月二十日（星期六）進行電力設備檢修，當日全日休館一天，造成不便敬請見諒。</p></div></body></html>"""


def _lines(text):
    return [line for line in text.split("\n") if line.strip()]


class MainTextTests(unittest.TestCase):
    def test_cna_privacy_notice_not_first(self):
        title, text = W.html_to_text(CNA, "https://www.cna.com.tw/news/a.aspx")
        self.assertEqual(title, "捷運票價明年不漲 | 中央社 CNA")
        self.assertNotIn("Cookie", text)
        self.assertTrue(_lines(text)[0].startswith(("捷運票價明年不漲", "台北市政府")), _lines(text)[:2])
        self.assertIn("二十萬名學生", text)

    def test_ltn_menu_words_dropped(self):
        _, text = W.html_to_text(LTN, "https://news.ltn.com.tw/news/life/1")
        self.assertNotIn("自由體育", text)
        self.assertNotIn("粉絲團", text)
        self.assertIn("二十萬名學生", text)
        self.assertLess(len(_lines(text)), 6)

    def test_aspnet_form_page_reads_body(self):
        _, text = W.html_to_text(ASPX, "https://www.dgbas.gov.tw/News_Content.aspx?n=1")
        self.assertIn("核心CPI年增1.61%", text)
        _, lines, _ = web_boost.page_info(ASPX, "https://www.dgbas.gov.tw/News_Content.aspx?n=1")
        self.assertTrue(any("1.52%" in line for line in lines), lines)

    def test_web_boost_page_info_uses_main_text(self):
        _, lines, date = web_boost.page_info(LTN, "https://news.ltn.com.tw/news/life/1")
        self.assertFalse(any("自由體育" in line for line in lines), lines)
        self.assertTrue(any("二十萬名學生" in line for line in lines))
        _, _, date = web_boost.page_info(CNA)
        self.assertEqual(date, "2026-12-10")

    def test_no_false_block_short_table_notice(self):
        """短新聞、純表格、單段公告：照用 trafilatura 的結果，不退回、不留退回紀錄。"""
        for page, needle in ((SHORT_NEWS, "號誌故障"), (TABLE_PAGE, "31.85"), (NOTICE, "全日休館")):
            with self.assertNoLogs("webread", "INFO"):
                text, why = W.main_text(page, "https://example.tw/a")
            self.assertEqual(why, "")
            self.assertIn(needle, text)
            _, text2 = W.html_to_text(page, "https://example.tw/a")
            self.assertIn(needle, text2)
        _, lines, _ = web_boost.page_info(TABLE_PAGE)
        self.assertTrue(any("31.85" in line for line in lines), lines)
        self.assertFalse(any(set(line) <= set("|-: ") for line in lines), lines)

    def test_fallback_logs_host_and_reason(self):
        page = "<html><head><title>t</title></head><body><div>只有一行很短</div></body></html>"
        with mock.patch.object(W, "main_text", return_value=("", "empty")), self.assertLogs("webread", "INFO") as logs:
            _, text = W.html_to_text(page, "https://www.example.gov.tw/x")
        self.assertIn("只有一行很短", text)  # 退回整頁轉文字，不回空白
        self.assertIn("www.example.gov.tw (empty)", logs.output[0])
        broken = mock.Mock(extract=mock.Mock(side_effect=ValueError("boom")))
        with mock.patch.object(W, "_TRAFILATURA", broken), self.assertLogs("webread", "INFO") as logs:
            _, text = W.html_to_text(CNA, "https://www.cna.com.tw/x")
        self.assertIn("二十萬名學生", text)
        self.assertIn("error:ValueError", logs.output[0])
        with mock.patch.object(W, "_TRAFILATURA", broken), self.assertLogs("web_boost", "INFO") as logs:
            _, lines, _ = web_boost.page_info(CNA, "https://www.cna.com.tw/x")
        self.assertTrue(any("二十萬名學生" in line for line in lines))
        self.assertIn("cna.com.tw (error:ValueError)", logs.output[0])

    def test_trafilatura_missing_uses_old_parser(self):
        with mock.patch.object(W, "_TRAFILATURA", None), mock.patch.dict("sys.modules", {"trafilatura": None}):
            _, text = W.html_to_text(ASPX)
        self.assertIn("1.52%", text)
        W._TRAFILATURA = None  # 讓後面的測試重新載入

    def test_stray_nul_byte_does_not_lose_page(self):
        """頁面夾一個 NUL：lxml 會整頁拒收；先去掉控制字元，照樣抽到正文。"""
        page = LTN.replace("二十萬名學生", "二十萬名\x00學生")
        text, why = W.main_text(page, "https://news.ltn.com.tw/x")
        self.assertEqual(why, "")
        self.assertIn("二十萬名學生", text)
        self.assertNotIn("自由體育", text)


class DecodeTests(unittest.TestCase):
    TEXT_TW = "行政院主計總處今天公布物價指數，蔬菜價格上漲，外食費持續走高，民眾感受明顯。" * 3
    TEXT_CN = "国家统计局今天公布物价指数，蔬菜价格上涨，镕基外食费用持续走高。" * 3

    def test_gb2312_label_with_gbk_chars(self):
        body = b'<html><head><meta charset="gb2312"></head><body>' + self.TEXT_CN.encode("gbk") + b"</body></html>"
        self.assertIn("镕基", W.decode_html(body))
        self.assertIn("镕基", W.decode_html(self.TEXT_CN.encode("gbk"), "GB2312"))

    def test_big5_labels_and_unlabeled(self):
        body = self.TEXT_TW.encode("cp950")
        self.assertEqual(W.decode_html(body, "big5"), self.TEXT_TW)
        self.assertEqual(W.decode_html(body), self.TEXT_TW)  # 沒標：charset_normalizer 猜
        self.assertEqual(W.decode_html(self.TEXT_CN.encode("gbk")), self.TEXT_CN)
        meta = b'<meta http-equiv="Content-Type" content="text/html; charset=big5">' + body
        self.assertIn(self.TEXT_TW, W.decode_html(meta))

    def test_utf8_bom_latin1_and_truncated(self):
        self.assertEqual(W.decode_html(b"\xef\xbb\xbf" + "中文".encode()), "中文")
        self.assertEqual(W.decode_html("café".encode("latin1"), "iso-8859-1"), "café")
        self.assertEqual(W.decode_html(("中文" * 50).encode()[:-1]), "中文" * 49 + "中")
        # 標了 utf-8 但夾一個壞位元組：照 utf-8 解、壞字換掉，不整頁改成別的編碼
        text = W.decode_html(("正常的中文內容" * 30).encode() + b"\xff" + "結尾".encode(), "utf-8")
        self.assertTrue(text.startswith("正常的中文內容") and text.endswith("結尾"))

    def test_web_boost_fetch_decodes_big5_without_charset(self):
        page = ("<html><head><title>公告</title></head><body><p>" + self.TEXT_TW + "</p></body></html>").encode("cp950")

        class Resp:
            status_code = 200
            headers = {"content-type": "text/html"}
            charset_encoding = None
            encoding = "utf-8"

            async def aclose(self):
                pass

        async def run():
            boost = web_boost.WebBoost.__new__(web_boost.WebBoost)
            boost.http = object()
            with mock.patch.object(boost, "_get_public", mock.AsyncMock(return_value=Resp()), create=True), \
                    mock.patch.object(web_boost, "read_capped", mock.AsyncMock(return_value=page)), \
                    mock.patch.object(web_boost, "SKIP_FETCH", mock.Mock(search=lambda _h: None)):
                return await boost.fetch("https://www.example.gov.tw/a", {"物價", "蔬菜", "外食"})
        passage, _ = asyncio.run(run())
        self.assertIn("蔬菜價格上漲", passage)


if __name__ == "__main__":
    unittest.main()

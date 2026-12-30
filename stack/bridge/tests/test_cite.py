"""
一筆壞日期不影響其他結果；只有摘要日期的來源不算新鮮證據；網址去重只丟追蹤參數；
深查成稿再核對：正文沒有的數字標估計、肯定否定翻轉的句子拿掉；零合計圓餅不出圖、改文字。"""
import sqlite3
import sys
import unittest
from datetime import datetime
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import deep_dsh  # noqa: E402
import deep_verify  # noqa: E402
import line_care  # noqa: E402
import line_chart  # noqa: E402
import web_boost  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=TAIPEI)


def item(url, date="", title="台灣失業率最新統計", content="主計總處公布台灣失業率"):
    return {"url": url, "title": title, "content": content, "publishedDate": date}


class BadDate(unittest.TestCase):
    def test_bad_date_is_just_no_date(self):
        self.assertIsNone(web_boost.published({"publishedDate": "2026-13-45"}))
        self.assertIsNone(web_boost.published({"publishedDate": "2026-02-30T10:00"}))
        self.assertEqual(web_boost.published({"publishedDate": "2026-11-18"}).day, 18)

    def test_one_bad_date_does_not_sink_the_batch(self):
        lists = [[item("https://a.gov.tw/x", "2026-13-45"), item("https://b.com.tw/y", "2026-11-18")]]
        ranked = web_boost.rank(lists, web_boost.terms("台灣失業率"), fresh=True, now=NOW)
        self.assertEqual({r["url"] for r in ranked}, {"https://a.gov.tw/x", "https://b.com.tw/y"})
        pages = [("內文一", "2026-99-99"), ("內文二", "")]
        self.assertEqual(web_boost.assess(ranked, pages, "台灣現在的失業率", NOW), "ok")


class Freshness(unittest.TestCase):
    def test_snippet_date_without_body_is_not_fresh_evidence(self):
        ranked = [item("https://new.com/a", "2026-11-19"), item("https://old.com/b", "2020-01-01"),
                  item("https://old.com/c", "2020-01-01")]
        pages = [("", ""), ("舊內文", ""), ("舊內文二", "")]  # 最新那筆沒讀到正文
        self.assertEqual(web_boost.assess(ranked, pages, "台灣現在的失業率", NOW), "stale")

    def test_read_page_date_counts(self):
        ranked = [item("https://a.com/a"), item("https://b.com/b", "2020-01-01")]
        pages = [("正文", "2026-11-18"), ("正文二", "")]  # 摘要沒日期，讀到的網頁本身有
        self.assertEqual(web_boost.assess(ranked, pages, "台灣現在的失業率", NOW), "ok")

    def test_page_date_wins_over_snippet_date(self):
        ranked = [item("https://a.com/a", "2026-11-19"), item("https://b.com/b", "2020-01-01")]
        pages = [("正文", "2019-05-01"), ("正文二", "")]  # 網頁本身其實是舊文
        self.assertEqual(web_boost.assess(ranked, pages, "台灣現在的失業率", NOW), "stale")


class NormUrl(unittest.TestCase):
    def test_keeps_meaningful_params(self):
        key = web_boost.norm_url("https://www.x.com/news?id=123&utm_source=x&fbclid=abc")
        self.assertEqual(key, "x.com/news?id=123")
        self.assertNotEqual(key, web_boost.norm_url("https://x.com/news?id=124"))
        self.assertEqual(key, web_boost.norm_url("http://x.com/news/?gclid=1&id=123"))

    def test_plain_and_broken(self):
        self.assertEqual(web_boost.norm_url("https://www.X.com/a/"), "x.com/a")
        self.assertIsInstance(web_boost.norm_url("http://[::1"), str)  # 壞網址不丟例外

    def test_rank_keeps_distinct_ids(self):
        lists = [[item("https://x.com/news?id=1"), item("https://x.com/news?id=2"),
                  item("https://x.com/news?id=1&utm_medium=social")]]
        ranked = web_boost.rank(lists, web_boost.terms("台灣失業率"), now=NOW)
        self.assertEqual(len(ranked), 2)


PAGES = {"https://stat.gov.tw/a": "主計總處今天公布，十月失業率為 3.38%，與上月持平。"
                                  "根據海關統計，今年前十個月台灣出口並沒有衰退。"}


class Recheck(unittest.TestCase):
    def test_unknown_number_marked_as_estimate(self):
        report = "十月失業率是 3.38%。專家說明年失業率會到 4.75%。"
        out, stats = deep_verify.recheck_report(report, PAGES)
        self.assertEqual(stats["numbers"], 1)
        self.assertIn("十月失業率是 3.38%。", out)  # 對得上的不動
        self.assertIn("4.75%" + deep_verify.NUMBER_NOTE + "。", out)

    def test_flipped_negation_removed(self):
        report = "根據海關統計，今年前十個月台灣出口已經衰退。\n其他部分照常。"
        out, stats = deep_verify.recheck_report(report, PAGES)
        self.assertEqual(stats["flips"], 1)
        self.assertNotIn("衰退", out)
        self.assertIn("其他部分照常", out)

    def test_matching_sentence_kept(self):
        report = "根據海關統計，今年前十個月台灣出口並沒有衰退。"
        out, stats = deep_verify.recheck_report(report, PAGES)
        self.assertEqual((out, stats["flips"], stats["numbers"]), (report, 0, 0))

    def test_numbers_from_question_years_and_urls_pass(self):
        report = "你問的 1234 元方案，2025 年起適用（https://stat.gov.tw/a?id=98765）。"
        out, stats = deep_verify.recheck_report(report, PAGES, allowed="1234 元的方案划算嗎")
        self.assertEqual((out, stats["numbers"]), (report, 0))

    def test_no_pages_returns_untouched(self):
        out, stats = deep_verify.recheck_report("失業率 9.99%。", {})
        self.assertEqual(out, "失業率 9.99%。")
        self.assertTrue(stats["skipped"])
        self.assertEqual(deep_verify.recheck_note(stats), "")

    def test_footnotes_mention_recheck(self):
        note = deep_dsh.footnote({"claims": 2, "kept": 2, "status": "ok",
                                  "recheck": {"sentences": 3, "numbers": 2, "flips": 1}})
        self.assertIn("2 個數字在來源正文找不到", note)
        self.assertIn("1 句肯定／否定跟來源相反", note)
        self.assertIn("成稿再對一次已讀到的正文", note)

    def test_setting_switch(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_care.init(db)
        self.assertTrue(deep_dsh.settings(db)["recheck"])
        self.assertIn("不再", deep_dsh.panel_act(db, "recheck", False))
        self.assertFalse(deep_dsh.settings(db)["recheck"])
        self.assertIn("deepcfg_recheck", Path(BRIDGE / "line_control_page.py").read_text(encoding="utf-8"))


class ZeroPie(unittest.TestCase):
    def test_zero_total_pie_becomes_text(self):
        text = ('前面的說明\n```chart\n{"type":"pie","title":"占比","x":["甲","乙"],'
                '"series":[{"name":"n","values":[0,0]}],"unit":"人"}\n```\n後面')
        body, specs = line_chart.extract(text)
        self.assertEqual(specs, [])
        self.assertIn("甲 0人、乙 0人", body)
        self.assertIn("全部加起來是 0", body)
        self.assertTrue(body.startswith("前面的說明") and body.endswith("後面"))

    def test_normal_pie_still_drawn(self):
        text = '```chart\n{"type":"pie","x":["甲","乙"],"series":[{"values":[1,3]}]}\n```'
        _, specs = line_chart.extract(text)
        self.assertEqual(len(specs), 1)


if __name__ == "__main__":
    unittest.main()

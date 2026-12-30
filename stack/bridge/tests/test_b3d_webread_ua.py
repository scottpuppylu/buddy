"""網站擋自動讀取（403／Cloudflare）就跳過、記 INFO，不繞。

不誤擋：site_wall 只是替「本來就會失敗」的回應貼標籤＋記紀錄，不新增任何擋；
404、500、單純過載的 503、正常 200 頁面裡剛好寫了 "Just a moment" 都不算被擋。不連網。
"""
import asyncio
import os
import unittest
from unittest import mock

import httpx

import web_boost
import webread_mcp as W
from tests.test_webread_mcp import FakeWeb, run_fetch

CF_PAGE = (b"<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>"
           b"<div id='challenge-platform'></div></body></html>")
HTML = b"<html><head><title>T</title></head><body><p>Just a moment... \xe6\x96\x87\xe7\xab\xa0</p></body></html>"


class HonestUaTest(unittest.TestCase):
    def test_ua_names_the_program_and_does_not_pretend_to_be_a_browser(self):
        self.assertEqual(W.UA, "BuddyReader/1.0 (personal assistant; +local)")
        for fake in ("Mozilla", "Chrome", "Safari", "Gecko"):
            self.assertNotIn(fake, W.UA)
        self.assertEqual(web_boost.UA["User-Agent"], W.UA)  # 搜尋附註抓頁也是同一個

    def test_request_sends_the_honest_ua(self):
        web = FakeWeb({("example.com", "/a"): (200, {"Content-Type": "text/html; charset=utf-8"}, HTML)})
        res = run_fetch(web, "https://example.com/a")
        self.assertFalse(res["isError"], res)
        self.assertEqual(web.calls[0]["headers"]["User-Agent"], W.UA)


class SiteWallTest(unittest.TestCase):
    def test_403_cloudflare_is_skipped_with_info_log_and_guard_event(self):
        web = FakeWeb({("example.com", "/cf"): (403, {"Server": "cloudflare", "Content-Type": "text/html"}, CF_PAGE)})
        with self.assertLogs("webread", "INFO") as logs, mock.patch("guard_events.note") as note:
            res = run_fetch(web, "https://example.com/cf")
        self.assertTrue(res["isError"])
        self.assertIn("HTTP 403（這個網站擋自動讀取，跳過）", res["content"][0]["text"])
        self.assertTrue(any("skipped example.com: HTTP 403 (cloudflare challenge); not bypassing" in line
                            for line in logs.output), logs.output)
        note.assert_called_once_with("SITE_WALL", "cloudflare_challenge", "log", "webread")
        self.assertEqual(len(web.calls), 1)  # 只問一次，不換 UA 重試

    def test_plain_403_is_forbidden(self):
        self.assertEqual(W.site_wall(403, {"server": "nginx"}, b"<h1>Forbidden</h1>"), "forbidden")
        self.assertEqual(W.site_wall(403, {"server": "cloudflare"}, b""), "cloudflare")
        self.assertEqual(W.site_wall(503, {"cf-mitigated": "challenge"}, b""), "cloudflare challenge")


class NoFalseBlockTest(unittest.TestCase):
    """反例：這些不是網站擋我們，不貼標籤、不記 SITE_WALL。"""

    def test_404_and_500_are_not_a_wall(self):
        self.assertEqual(W.site_wall(404, {"server": "cloudflare"}, CF_PAGE), "")
        self.assertEqual(W.site_wall(500, {"server": "cloudflare"}, b"oops"), "")

    def test_overloaded_503_on_a_cloudflare_site_is_not_a_wall(self):
        self.assertEqual(W.site_wall(503, {"server": "cloudflare"}, b"<h1>Service Unavailable</h1>"), "")
        self.assertEqual(W.site_wall(429, {"server": "cloudflare", "retry-after": "5"}, b"slow down"), "")

    def test_ok_page_that_says_just_a_moment_is_read_normally(self):
        web = FakeWeb({("example.com", "/ok"): (200, {"Content-Type": "text/html; charset=utf-8",
                                                      "Server": "cloudflare"}, HTML)})
        with mock.patch("guard_events.note") as note:
            res = run_fetch(web, "https://example.com/ok")
        self.assertFalse(res["isError"], res)
        self.assertIn("Just a moment... 文章", res["content"][0]["text"])
        note.assert_not_called()

    def test_plain_404_message_unchanged(self):
        web = FakeWeb({})
        with mock.patch("guard_events.note") as note:
            res = run_fetch(web, "https://example.com/missing")
        self.assertTrue(res["isError"])
        self.assertIn("網站回應 HTTP 404", res["content"][0]["text"])
        self.assertNotIn("擋自動讀取", res["content"][0]["text"])
        note.assert_not_called()


class WebBoostFetchTest(unittest.TestCase):
    def fetch(self, handler):
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                boost = web_boost.WebBoost.__new__(web_boost.WebBoost)
                boost.http = http

                async def public(url, client=None):
                    return await http.send(http.build_request("GET", url, headers=web_boost.UA), stream=True)
                boost._get_public = public
                return await boost.fetch("https://example.com/news/1", ["文章"])
        return asyncio.run(go())

    def test_403_page_skipped_with_info(self):
        seen = []

        def handler(request):
            seen.append(request.headers["user-agent"])
            return httpx.Response(403, headers={"server": "cloudflare", "content-type": "text/html"}, content=CF_PAGE)
        with self.assertLogs("webread", "INFO") as logs, mock.patch("guard_events.note") as note:
            self.assertEqual(self.fetch(handler), ("", ""))
        self.assertEqual(seen, [W.UA])
        self.assertTrue(any("web_boost skipped example.com: HTTP 403" in line for line in logs.output), logs.output)
        note.assert_called_once_with("SITE_WALL", "cloudflare", "log", "web_boost")

    def test_404_page_skipped_without_wall_note(self):
        def handler(request):
            return httpx.Response(404, headers={"content-type": "text/html"}, content=b"nope")
        with mock.patch("guard_events.note") as note:
            self.assertEqual(self.fetch(handler), ("", ""))
        note.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""

目的：讀這些網址可能改到她自己的系統（底線①③）。其他內網（192.168.x、10.x、Tailscale 100.x）和本機開發頁照讀。
- 金鑰類例外照舊：雲端 metadata 位址（169.254.169.254 這類）不讀。
- 橋接自己的自動流程（她的生活選文、深查重抓）網址來自公開搜尋結果，預設維持只讀公網（check_url／fetch_page 預設）。
- 主機名解析到本機、或用本機自己的內網 IP 繞過，一樣照管理清單擋；轉址每一跳重查。
不連網：DNS 和 HTTP 都用假的。
"""
import socket
import unittest
from unittest import mock

import webread_mcp as W
from test_webread_mcp import FakeWeb, run_fetch

import test_webread_mcp as TW


def text(res):
    return res["content"][0]["text"]


class HerFetchReadsIntranet(unittest.TestCase):
    """正常反例：她自己要讀內網、本機開發頁，不該被擋。"""

    def ok(self, url, host_header, target="/"):
        web = FakeWeb({(host_header, target): (200, {"Content-Type": "text/plain; charset=utf-8"}, "內網頁".encode())})
        res = run_fetch(web, url)
        self.assertFalse(res["isError"], (url, text(res)))
        self.assertIn("內網頁", text(res))
        return web

    def test_lan_docs(self):
        web = self.ok("http://192.168.1.10/wiki", "192.168.1.10", "/wiki")
        self.assertEqual(web.calls[0]["ip"], "192.168.1.10")

    def test_nas(self):
        self.ok("http://10.0.0.5/", "10.0.0.5")

    def test_local_dev_page(self):
        web = self.ok("http://127.0.0.1:3000/", "127.0.0.1:3000")
        self.assertEqual(web.calls[0]["port"], 3000)

    def test_localhost_name_dev_page(self):
        web = self.ok("http://localhost:8080/docs", "localhost:8080", "/docs")
        self.assertEqual(web.calls[0]["ip"], "127.0.0.1")

    def test_tailscale_cgnat(self):
        self.ok("http://100.64.1.1/", "100.64.1.1")

    def test_bridge_health_is_read_only(self):
        self.ok("http://127.0.0.1:18791/health", "127.0.0.1:18791", "/health")

    def test_hostname_on_intranet(self):
        self.ok("http://evil.example.net/", "evil.example.net")  # 假 DNS → 10.1.2.3


class HerFetchAdminBlocked(unittest.TestCase):
    """底線：本機管理網址、metadata 一律不讀，連線都不發。"""

    def blocked(self, url, routes=None):
        web = FakeWeb(routes or {})
        with self.assertLogs("webread", "WARNING") as logs:
            res = run_fetch(web, url)
        self.assertTrue(res["isError"], url)
        self.assertIn("讀取失敗", text(res))
        return web, "\n".join(logs.output)

    def test_panel_api(self):
        web, log = self.blocked("http://127.0.0.1:18791/panel/api/settings")
        self.assertEqual(web.calls, [])
        self.assertIn("rule=bridge_panel_api", log)
        self.assertNotIn("/panel/api/settings", log)  # 只記規則名，不記網址內容

    def test_dsh_config_by_name(self):
        web, _ = self.blocked("http://localhost:18792/config")
        self.assertEqual(web.calls, [])

    def test_outbox_side_effect_get(self):
        web, _ = self.blocked("http://[::1]:15950/outbox")
        self.assertEqual(web.calls, [])

    def test_encoded_path(self):
        web, _ = self.blocked("http://127.0.0.1:18791/x/..%2Fpanel%2Fapi/keys")
        self.assertEqual(web.calls, [])

    def test_metadata(self):
        for url in ("http://169.254.169.254/latest/meta-data/", "http://[fd00:ec2::254]/"):
            web, log = self.blocked(url)
            self.assertEqual(web.calls, [], url)
            self.assertIn("rule=cloud_metadata", log)

    def test_redirect_to_admin(self):
        routes = {("example.com", "/go"): (302, {"Location": "http://127.0.0.1:15950/outbox"}, b"")}
        web, _ = self.blocked("http://example.com/go", routes)
        self.assertTrue(all(c["ip"] == "93.184.216.34" for c in web.calls))

    def test_dns_name_pointing_to_loopback_admin(self):
        dns = dict(TW.DNS, **{"rebind.example.net": ["127.0.0.1"]})
        with mock.patch.dict(TW.DNS, dns):
            web, log = self.blocked("http://rebind.example.net:18791/panel/api/x")
        self.assertEqual(web.calls, [])
        self.assertIn("rule=bridge_panel_api", log)

    def test_own_lan_ip_counts_as_this_pc(self):
        with mock.patch.object(W, "_own_ips", return_value=frozenset({"192.168.1.20"})):
            web, _ = self.blocked("http://192.168.1.20:18791/panel/api/x")
        self.assertEqual(web.calls, [])

    def test_still_blocks_non_http_and_multicast(self):
        for url in ("file:///C:/Windows/win.ini", "http://224.0.0.1/", "http://255.255.255.255/"):
            res = run_fetch(FakeWeb({}), url)
            self.assertTrue(res["isError"], url)

    def test_scope_unavailable_fails_closed(self):
        with mock.patch.object(W, "_scope", return_value=None):
            web, log = self.blocked("http://192.168.1.10/wiki")
        self.assertEqual(web.calls, [])
        self.assertIn("rule=scope_unavailable", log)


class BridgeAutomationStaysPublic(unittest.TestCase):
    """橋接自動流程（網址來自公開搜尋結果）預設不變：只讀公網。"""

    def test_check_url_default_strict(self):
        with mock.patch("webread_mcp.socket.getaddrinfo", TW.fake_getaddrinfo):
            for url in ("http://192.168.1.10/", "http://127.0.0.1:3000/", "http://evil.example.net/"):
                self.assertFalse(W.check_url(url)[0], url)
            self.assertTrue(W.check_url("https://example.com/")[0])

    def test_check_url_local_ok(self):
        with mock.patch("webread_mcp.socket.getaddrinfo", TW.fake_getaddrinfo):
            self.assertEqual(W.check_url("http://192.168.1.10/", local_ok=True), (True, ""))
            self.assertFalse(W.check_url("http://127.0.0.1:18791/panel/api", local_ok=True)[0])


class OwnIps(unittest.TestCase):
    def test_lookup_failure_is_empty(self):
        W._own_ips.cache_clear()
        try:
            with mock.patch("webread_mcp.socket.getaddrinfo", side_effect=socket.gaierror("x")):
                self.assertEqual(W._own_ips(), frozenset())
        finally:
            W._own_ips.cache_clear()


if __name__ == "__main__":
    unittest.main()

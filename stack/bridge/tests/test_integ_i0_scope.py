"""本機管理網址清單（agent_scope）。擋的要擋，正常的不能誤擋。"""
import unittest

import agent_scope as A


class AdminBlockTests(unittest.TestCase):
    def test_blocks_admin_and_side_effect_urls(self):
        cases = [
            ("http://127.0.0.1:18791/panel/api/settings", "GET", "bridge_panel_api"),
            ("http://localhost:18791/anything", "POST", "bridge_write"),
            ("http://127.0.0.1:18791/webhooks/line", "GET", "bridge_webhooks"),
            ("http://127.0.0.1:18792/config", "GET", "dsh_admin"),
            ("http://127.0.0.1:18792/v1/jobs", "POST", "dsh_write"),
            ("http://127.0.0.1:15950/outbox", "GET", "xlhost_outbox"),
        ]
        for url, method, rule in cases:
            with self.subTest(url=url):
                self.assertEqual(A.admin_block(url, method), rule)

    def test_local_host_spellings(self):
        for host in ("localhost", "LOCALHOST", "localhost.", "app.localhost", "127.0.0.1", "127.9.9.9", "[::1]",
                     "0.0.0.0", "[::ffff:127.0.0.1]"):
            with self.subTest(host=host):
                self.assertEqual(A.admin_block(f"http://{host}:18791/panel/api/x"), "bridge_panel_api")

    def test_path_tricks(self):
        for path in ("/panel/API/x", "/panel/./api/x", "/x/../panel/api/x", "/panel%2Fapi/x", "/panel%252Fapi/x",
                     "//panel/api/x", "/panel\\api\\x"):
            with self.subTest(path=path):
                self.assertEqual(A.admin_block(f"http://127.0.0.1:18791{path}"), "bridge_panel_api")

    # ---- 不該擋 ----
    def test_other_localhost_dev_pages_readable(self):
        for url in ("http://localhost:3000/", "http://127.0.0.1:8080/docs/index.html", "http://localhost:5173/app",
                    "http://localhost/", "http://127.0.0.1:18888/search?q=cat"):
            with self.subTest(url=url):
                self.assertEqual(A.admin_block(url), "")

    def test_other_intranet_not_in_this_list(self):
        for url in ("http://192.168.1.10/wiki/page", "http://10.0.0.5:18791/panel/api/x", "http://nas.lan/share/a.pdf",
                    "https://example.org:18791/panel/api/x"):
            with self.subTest(url=url):
                self.assertEqual(A.admin_block(url), "")

    def test_read_only_pages_of_listed_services_readable(self):
        for url in ("http://127.0.0.1:18791/health", "http://127.0.0.1:18791/panel", "http://127.0.0.1:18791/panel/",
                    "http://127.0.0.1:18791/panel/apiary-notes", "http://127.0.0.1:18791/pet/mood",
                    "http://127.0.0.1:18791/chart/day", "http://127.0.0.1:18792/health",
                    "http://127.0.0.1:18792/configuration-guide", "http://127.0.0.1:15950/health",
                    "http://127.0.0.1:15950/outboxes-howto"):
            with self.subTest(url=url):
                self.assertEqual(A.admin_block(url, "GET"), "")

    def test_bad_input_left_to_url_check(self):
        for url in ("", "ftp://127.0.0.1:18791/panel/api", "http://127.0.0.1:99999/x", None):
            with self.subTest(url=url):
                self.assertEqual(A.admin_block(url), "")

    def test_every_rule_has_a_purpose(self):
        for name, (_port, _methods, prefixes, why) in A.RULES.items():
            self.assertTrue(why.strip(), name)
            self.assertTrue(prefixes, name)


if __name__ == "__main__":
    unittest.main()

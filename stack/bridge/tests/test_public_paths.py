"""從外面（經 Cloudflare 進來的）只看得到 /panel，其他都是 404；本機照常。"""
import unittest
from unittest import mock

import app as A
import panel_tunnel
from tests.test_g19_http_smoke import OWNER, ManualStateMixin, client
from tests.test_g19_http_smoke import setUpModule, tearDownModule  # noqa: F401  # 排程開關跑完還原

import asyncio
import line_web_panel

OUTSIDE = {"cf-ray": "x"}


class Paths(ManualStateMixin, unittest.TestCase):
    def ask(self, method, path, **headers):
        async def go():
            async with client() as c:
                return await c.request(method, path, headers=headers)
        return asyncio.run(go())

    def test_outside_every_route_but_the_settings_page_is_404(self):
        seen = 0
        for route in A.app.routes:
            path = route.path.replace("{name}", "line").replace("{token}", "a" * 24)
            for method in (getattr(route, "methods", None) or {"GET"}) - {"HEAD"}:
                if A.public_path(path):
                    continue
                seen += 1
                for header in ({"cf-ray": "x"}, {"cf-connecting-ip": "203.0.113.5"}):
                    self.assertEqual(self.ask(method, path, **header).status_code, 404, (method, path))
        self.assertGreaterEqual(seen, 9)

    def test_old_line_addresses_are_404_from_outside(self):
        for method, path in (("POST", "/webhooks/line"), ("POST", "/webhooks/ig"), ("GET", "/webhooks/ig"),
                             ("GET", f"/chart/{'a' * 24}.png"), ("GET", f"/voice/{'a' * 24}.m4a"), ("GET", "/health"),
                             ("GET", "/"), ("GET", "/panelx"), ("GET", "/panel/../health"), ("GET", "/panel/%2e%2e/health")):
            self.assertEqual(self.ask(method, path, **OUTSIDE).status_code, 404, path)

    def test_a_refusal_is_noted_without_the_address(self):
        with mock.patch.object(A.guard_events, "note") as note:
            self.ask("GET", "/health", **OUTSIDE)
            self.ask("GET", "/panel", **OUTSIDE)
        note.assert_called_once_with("PUBLIC_PATH", "outside", "block", "bridge")

    def test_the_settings_page_still_opens_from_outside_with_the_key(self):
        """像但該放行的：頁面本身、帶鑰匙的狀態、子頁。"""
        key = line_web_panel.key_for(self.db, OWNER)
        self.assertEqual(self.ask("GET", "/panel", **OUTSIDE).status_code, 200)
        self.assertEqual(self.ask("GET", "/panel/diary", **OUTSIDE).status_code, 200)
        self.assertEqual(self.ask("GET", "/panel/api/state", **OUTSIDE, **{"x-panel-key": key}).status_code, 200)
        self.assertEqual(self.ask("GET", "/panel/api/state", **OUTSIDE).status_code, 403)

    def test_this_computer_still_reaches_everything(self):
        self.assertNotEqual(self.ask("GET", "/health").status_code, 404)
        self.assertEqual(self.ask("GET", "/panel").status_code, 200)

    def test_only_a_real_use_from_outside_keeps_the_door_open(self):
        key = {"x-panel-key": line_web_panel.key_for(self.db, OWNER)}
        for path, headers, want in (("/panel/api/state", {**OUTSIDE, **key}, 1), ("/panel/api/state", key, 0),
                                    ("/panel/api/state", OUTSIDE, 0), ("/panel", OUTSIDE, 0),
                                    ("/panel/api/status", {**OUTSIDE, **key}, 0)):  # 開著的分頁自己更新，不算有人在用
            with mock.patch.object(panel_tunnel, "touch") as touch:
                self.ask("GET", path, **headers)
            self.assertEqual(touch.call_count, want, (path, sorted(headers)))


if __name__ == "__main__":
    unittest.main()

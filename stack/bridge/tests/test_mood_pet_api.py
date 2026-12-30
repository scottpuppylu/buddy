"""給桌寵的 GET /pet/mood。只給表情、有沒有還沒收尾的事、時間；不含事件內容，只限本機。
"""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mood_fixtures import T0, memdb  # noqa: E402

import line_mood as M  # noqa: E402

KEYS = {"category", "level", "at", "decays_at", "on", "reaction", "reaction_at"}  # 即時反應（只有標籤和時間）


def fake_request(db, owner="u", path="/pet/mood", cf=False, standby_on=False, host=b"127.0.0.1:18791"):
    from starlette.requests import Request

    headers = ([(b"cf-ray", b"abc")] if cf else []) + [(b"host", host)]
    request = Request({"type": "http", "method": "GET", "path": path, "headers": headers,
                       "query_string": b"", "server": ("x", 80), "scheme": "http", "root_path": ""})
    store = SimpleNamespace(active=lambda sender, now=None: standby_on)
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        db=db, channels={"line": SimpleNamespace(owner=owner)},
        webui=SimpleNamespace(standby=SimpleNamespace(store=store))))
    return request


class PetView(unittest.TestCase):
    def setUp(self):
        self.db = memdb()

    def test_calm_has_no_decay_time(self):
        view = M.pet_view(self.db, "u", T0)
        self.assertEqual((view["category"], view["level"], view["decays_at"]), (None, 0, None))

    def test_no_owner_says_off(self):
        self.assertFalse(M.pet_view(self.db, None, T0)["on"])

    def test_shape_and_no_content(self):
        M.open_event(self.db, "u", "被他誇可愛", view="好開心", pet_face="害羞", now=T0)
        view = M.pet_view(self.db, "u", T0 + 10)
        self.assertEqual(set(view), KEYS)
        self.assertEqual((view["category"], view["level"], view["reaction"]), ("害羞", 1, "害羞"))
        self.assertNotIn("可愛", repr(view))
        self.assertNotIn("開心", repr(view))


class Route(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        self.db = memdb()
        M.open_event(self.db, "u", "被他誇可愛", pet_face="害羞", now=T0)

    def test_route_returns_view_without_content(self):
        body = asyncio.run(self.app.pet_mood(fake_request(self.db)))
        self.assertEqual(set(body), KEYS)
        self.assertNotIn("可愛", repr(body))

    def test_standby_mode_does_not_change_answer(self):
        # 固定時鐘：兩次都讀真實時鐘時，跨過「剛記下的反應」秒數邊界就會不一樣（偶發失敗）
        with mock.patch.object(M.time, "time", return_value=T0 + 60):
            off = asyncio.run(self.app.pet_mood(fake_request(self.db, standby_on=False)))
            on = asyncio.run(self.app.pet_mood(fake_request(self.db, standby_on=True)))
        self.assertEqual(on, off)

    def test_tunnel_gets_404(self):
        async def ok(_):
            return "passed"

        blocked = asyncio.run(self.app.public_paths_only(fake_request(self.db, cf=True), ok))
        self.assertEqual(blocked.status_code, 404)
        self.assertEqual(asyncio.run(self.app.public_paths_only(fake_request(self.db), ok)), "passed")
        self.assertFalse(self.app.public_path("/pet/mood"))

    def test_rebound_host_gets_404(self):  # 壞網頁把自己的網域指到 127.0.0.1 也讀不到
        async def ok(_):
            return "passed"

        for host in (b"evil.example:18791", b"evil.example", b"127.0.0.1.evil.example", b""):
            blocked = asyncio.run(self.app.public_paths_only(fake_request(self.db, host=host), ok))
            self.assertEqual(blocked.status_code, 404, host)
        for host in (b"localhost:18791", b"[::1]:18791", b"127.0.0.1"):
            self.assertEqual(asyncio.run(self.app.public_paths_only(fake_request(self.db, host=host), ok)), "passed")
        panel = fake_request(self.db, path="/panel", host=b"evil.example")  # 公開的路照舊交給各自的金鑰檢查
        self.assertEqual(asyncio.run(self.app.public_paths_only(panel, ok)), "passed")


if __name__ == "__main__":
    unittest.main()

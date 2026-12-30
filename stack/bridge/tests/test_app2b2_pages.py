"""手機 App 裡的設定頁和小日記（app_pages）。

用 node 把 App 版頁面真的畫出來：分頁和電腦上一樣，每一個控制項都按得動；關 App 自己的開關前會先問一句。"""
import asyncio
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app_locks  # noqa: E402
import app_pages  # noqa: E402
import line_control_page  # noqa: E402
import settings_doc  # noqa: E402
from tests import settings_doc_fixture as fixture  # noqa: E402

STATE = {}


def states():
    if not STATE:
        STATE["all"] = fixture.variants(fixture.full_state())
    return STATE["all"]


class Page(unittest.TestCase):
    def test_the_web_page_is_not_touched(self):
        before = line_control_page.PAGE, line_control_page.DIARY_PAGE
        app_pages.panel(), app_pages.diary()
        self.assertEqual(before, (line_control_page.PAGE, line_control_page.DIARY_PAGE))
        self.assertIn("X-Panel-Key", line_control_page.PAGE)

    def test_a_changed_page_fails_loudly(self):
        """設定頁改了 App 版要換的那一句：寧可測試紅，也不要送半套的頁面。"""
        for name, build in (("PAGE", app_pages.panel), ("DIARY_PAGE", app_pages.diary)):
            changed = getattr(line_control_page, name).replace("const key=new URLSearchParams", "const kkey=new URLSearchParams")
            with mock.patch.object(line_control_page, name, changed), self.assertRaises(ValueError):
                build()


@unittest.skipUnless(fixture.node(), "沒有 node")
class Drawn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            page, answers = Path(tmp, "page.html"), Path(tmp, "answers.json")
            page.write_text(app_pages.panel(), encoding="utf-8")
            answers.write_text(json.dumps([{"data": state}
                                           for state in states()], ensure_ascii=False), encoding="utf-8")
            out = subprocess.run([fixture.node(), str(BRIDGE / "tests" / "app_page_harness.js"), str(page), str(answers)],
                                 capture_output=True, text=True, encoding="utf-8", timeout=120,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.returncode:
            raise RuntimeError(out.stderr[-2000:])
        got = json.loads(out.stdout)
        cls.errors, cls.out = got["errors"], got["out"]
        cls.live = [(op, value) for one in cls.out for op, value in one["live"]]
        cls.shut = {op for one in cls.out for op in one["shut"]}
        cls.words = {word for one in cls.out for word in one["words"]}

    def test_every_tab_draws(self):
        self.assertEqual(self.errors, [])
        for one in self.out:
            self.assertEqual(set(one["tabs"]), set(re.findall(r'\["(\w+)","[^"]+"\]', line_control_page.PAGE.split("const PAGES=")[1].split("];")[0])))
            self.assertGreater(sorted(one["tabs"].values())[1], 50)   # 預設收著的那一頁（有的話）本來就短
            self.assertFalse(any("讀不到，稍後再試" in word for word in one["words"]))

    def test_everything_can_be_pressed(self):
        """和電腦上那一頁一樣：沒有一個是灰的，設定頁認得的都在手機上按得動。"""
        self.assertEqual(self.shut, set())
        self.assertFalse([word for word in self.words if "要在電腦前" in str(word) or "從手機" in str(word)])
        pressed = {op for op, _value in self.live}
        self.assertGreater(len(pressed), 350)
        missing = [op for op in fixture.rendered_ops(states())["ops"] if op not in pressed]
        self.assertEqual(missing, [])
        self.assertIn(("work", True), self.live)

    def test_closing_the_app_itself_asks_first(self):
        """關之前問一句；說不要就不送，說要就照送；打開、關別的都不問。"""
        for one in self.out:
            self.assertEqual(one["door"], {"asked": [app_locks.LAST_DOOR_ASK] * 2, "sent": [["xl_app_on", "off"], ["xl_app_on", "on"], ["voice", "off"]]})


    def test_opened_while_offline_it_says_so_and_one_tap_brings_it_back(self):
        self.assertEqual([one["recovered"] for one in self.out], [True] * len(self.out))

    def test_her_diary_opens_inside_the_settings_page(self):
        self.assertEqual([one["diary"] for one in self.out], [True] * len(self.out))

    def test_nothing_cut_out_of_the_web_page_is_still_used(self):
        def script(html):
            return "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))

        def names(js):
            found = set(re.findall(r"^\s?(?:async )?function (\w+)", js, re.M))
            for line in re.findall(r"^(?:const|let) (.*)$", js, re.M):
                found |= set(re.findall(r"(?:^|,)\s*([A-Za-z_$][\w$]*)\s*(?==[^=]|,|;|$)", line))
            return found

        app = script(app_pages.panel())
        gone = names(script(line_control_page.PAGE)) - names(app)
        self.assertGreater(len(gone), 1)
        self.assertEqual([name for name in sorted(gone) if re.search(r"(?<![\w.$\"'])" + re.escape(name) + r"(?![\w$\"':])", app)], [])

    def test_search_results_start_at_the_top(self):
        self.assertEqual([one["searchedAt"] for one in self.out], [0] * len(self.out))


class Six(unittest.TestCase):
    """panel_* 六支，後面接假的設定頁。"""

    def setUp(self):
        self.did, self.broken = [], False

        async def state():
            if self.broken:
                raise RuntimeError("讀不到")
            return {"voice": "auto"}

        async def status():
            return {"at": 1}

        async def act(op, value):
            if value == "壞":
                raise ValueError(op)
            self.did.append((op, value))
            return "改好了。"
        self.pages = app_pages.Pages({
            "state": state, "status": status, "act": act, "diary": lambda day, version: {"ok": True, "day": day, "version": version},
            "pet_chats": lambda n, bubbles: {"ok": True, "items": [], "n": n, "bubbles": bubbles},
            "known": settings_doc.known})

    def act(self, op, value):
        return asyncio.run(self.pages.panel_act({"id": "a", "op": op, "value": value}))

    def test_the_page_is_sent_once(self):
        got = asyncio.run(self.pages.panel_page({"name": "panel", "have": ""}))
        self.assertTrue(got["html"].startswith("<!doctype html>"))
        self.assertEqual(asyncio.run(self.pages.panel_page({"name": "panel", "have": got["version"]})), {"version": got["version"]})
        self.assertNotEqual(asyncio.run(self.pages.panel_page({"name": "diary", "have": ""}))["version"], got["version"])

    def test_done_but_the_state_could_not_be_read(self):
        """已經改了：不能回失敗，手機會再送一次。"""
        self.broken = True
        self.assertEqual(self.act("voice", "off"), {"data": {"state": None, "notice": "改好了。"}})

    def test_diary_and_pet_chats(self):
        self.assertEqual(asyncio.run(self.pages.panel_diary({"day": "2026-12-20", "version": 3}))["data"]["version"], 3)
        self.assertEqual(asyncio.run(self.pages.panel_pet_chats({"n": 5, "bubbles": True}))["data"]["n"], 5)


if __name__ == "__main__":
    unittest.main()

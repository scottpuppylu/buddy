"""要按的按鈕被別的東西蓋住：還沒按就等它讓開（最多 COVERED_S），一直蓋著就不按；按過的不再按。
記下蓋住的是什麼，不記訊息。假的 IG，一個請求都不出去；設 SOCIAL_LIVE_CHROME=1 時同樣幾題用真的 Chrome（headless、暫存設定檔）再跑一次。"""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for folder in (HERE, HERE.parent):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import social_cli  # noqa: E402
import social_feed as SF  # noqa: E402
import social_hand as SH  # noqa: E402
import test_social_dm as T  # noqa: E402
from fake_social_private import PlainPrivate  # noqa: E402
from fake_social_site import Browser, Site  # noqa: E402

SECRET = "假訊息晚上七點老地方見"
WHAT = "div role=button in dialog aria-label=開啟通知"
WHY = "那個按鈕被別的東西蓋住了，沒有按"
# 蓋住的東西：通知對話框（裡面有一段訊息）、或訊息列（aria-label 就是訊息）。什麼時候蓋：他打完字、按下去之後
COVER = """
const cover = () => {
  const up = document.createElement('div');
  up.style.cssText = 'position:fixed;inset:0;z-index:99;background:#fff';
  up.innerHTML = %(inside)s;
  document.body.append(up);
  if (%(secs)s) setTimeout(() => up.remove(), %(secs)s * 1000);
};
if (%(when)s === 'typed') box.addEventListener('input', () => cover(), {once: true});
if (%(when)s === 'pressed') send.addEventListener('click', () => cover());
"""
FULL = "position:absolute;inset:0"
NOTICE = f'<div role="dialog" aria-label="開啟通知" style="{FULL}"><div role="button" style="{FULL}">{SECRET}</div></div>'
ROW = f'<div role="dialog" aria-label="{SECRET}" style="{FULL}"><div role="row" aria-label="{SECRET}" style="{FULL}">{SECRET}</div></div>'


class Covered(PlainPrivate):
    """不開瀏覽器的那一份：照 cover 說的時間蓋住傳送鍵。"""
    cover = ("", 0, "")
    since, presses = None, 0

    def up(self):
        return self.since is not None and (not self.cover[1] or time.monotonic() - self.since < self.cover[1])

    async def type(self, text, *, replace=False):
        await super().type(text, replace=replace)
        if self.cover[0] == "typed":
            self.since = time.monotonic()

    async def button(self, words, code="", menu=False, *, like="", links=False):
        got = await super().button(words, code, menu, like=like, links=links)
        if got and self.up():
            got = {**got, "clear": False, "over": WHAT}
        return got and {**got, "again": lambda: self.button(words, code, menu, like=like, links=links)}

    async def click(self, spot):
        assert spot["clear"]
        await super().click(spot)
        if spot["does"] == "傳送":
            self.presses += 1
            if self.cover[0] == "pressed":
                self.since = time.monotonic()


class SendCovered(T.Case):
    """她回他的那一句。"""
    cover = ("", 0, NOTICE)

    async def launch(self):
        browser = await super().launch()
        if not self.LIVE:
            browser.__class__, browser.cover = Covered, self.cover
        return browser

    def page(self, when, secs=0, inside=NOTICE):
        self.cover = (when, secs, inside)
        if self.LIVE:
            page, script = type(self.site).page.__get__(self.site), COVER % {"when": json.dumps(when), "secs": secs, "inside": json.dumps(inside)}

            def covered(platform, path, query):
                html = page(platform, path, query)
                return html.replace("</script></body>", script + "</script></body>") if path.startswith("/direct/t/") else html
            self.site.page = covered

    def noted(self):
        path = SF.base_dir() / "covered.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    async def test_covered_for_a_second_then_sent_once(self):
        self.page("typed", 1)
        self.assertTrue(await self.say("晚安"))
        self.assertEqual((self.site.sent, self.kept()), ([("600", "晚安")], ("sent", "")))
        self.assertEqual([(row["over"], row["cleared"]) for row in self.noted()], [(WHAT, True)])

    async def test_covered_all_along_is_not_pressed(self):
        self.page("typed")
        began = time.monotonic()
        with mock.patch.object(SH, "COVERED_S", 1.0):
            self.assertFalse(await self.say("晚安"))
        self.assertLess(time.monotonic() - began, 12)
        self.assertEqual((self.site.sent, self.kept()[1]), ([], WHY))
        self.assertEqual([(row["over"], row["cleared"]) for row in self.noted()], [(WHAT, False)])

    async def test_covered_after_the_press_is_not_pressed_again(self):
        self.page("pressed")
        self.assertTrue(await self.say("晚安"))
        self.assertEqual((self.site.sent, self.noted()), ([("600", "晚安")], []))

    async def test_no_answer_and_then_covered_is_not_pressed_again(self):
        self.page("pressed")
        self.site.no_answer = True
        with self.assertRaises(social_cli.Lost):  # 不知道送到沒：照實說，不重送
            await self.say("晚安")
        self.assertLessEqual(len(self.site.sent), 1)
        if not self.LIVE:
            self.assertEqual(self.browsers[0].presses, 1)

    async def test_nothing_over_it(self):
        self.page("")
        self.assertTrue(await self.say("晚安"))
        self.assertEqual((self.site.sent, self.noted()), ([("600", "晚安")], []))

    async def test_the_note_has_no_message_in_it(self):
        for inside in (NOTICE, ROW):
            self.page("typed", 0, inside)
            with mock.patch.object(SH, "COVERED_S", 0.3), self.assertLogs("line", "DEBUG") as logs:
                SF.LOG.debug("-")
                await self.say("我也想你", key=inside[:60])
            await self.phone.close()
        kept = json.dumps([self.noted(), logs.output, [list(row) for row in self.db.execute("SELECT why FROM ig_dm_sent")]], ensure_ascii=False)
        self.assertEqual((len(self.noted()), kept.count(SECRET), kept.count("我也想你")), (2, 0, 0))
        self.assertTrue(all(len(row["over"]) <= 80 for row in self.noted()))


@unittest.skipUnless(os.getenv("SOCIAL_LIVE_CHROME") == "1", "要開真的 Chrome")
class ChromeSendCovered(SendCovered):
    LIVE = True


class Tap(unittest.IsolatedAsyncioTestCase):
    """讚、收藏、追蹤、限動也走 tap：一樣等，一樣最多按一次。"""

    async def asyncSetUp(self):
        self.pressed, self.notes = [], []
        note = mock.patch.object(SF, "log_block", lambda entry, name="": self.notes.append((name, entry)))
        note.start()
        self.addCleanup(note.stop)
        self.phone = SH.Phone()
        self.phone.browser = mock.Mock(permit=mock.Mock(used=False))

        async def click(spot):
            self.pressed.append(spot["x"])
        self.phone.browser.click = click

    def spot(self, *later):
        """第一眼被蓋住；之後每看一次照 later 給（最後一個一直用）。"""
        rest = list(later)

        async def again():
            got = rest.pop(0) if len(rest) > 1 else rest[0]
            return got() if callable(got) else got
        return {"x": 1, "clear": False, "over": "div", "again": again}

    async def test_the_new_place_is_pressed(self):
        await self.phone.tap(self.spot({"x": 1, "clear": False}, None, {"x": 7, "clear": True}))
        self.assertEqual((self.pressed, self.notes[0][0], self.notes[0][1]["cleared"]), ([7], "covered.jsonl", True))

    async def test_already_sent_while_waiting(self):
        """前一下已經送出去了（確認視窗還蓋著）：不再按，也不說成沒按。"""
        def sent():
            self.phone.browser.permit.used = True
            return {"x": 1, "clear": False}
        await self.phone.tap(self.spot(sent))
        self.assertEqual(self.pressed, [])

    async def test_nothing_to_look_for_again(self):
        with self.assertRaises(social_cli.Sorry):
            await self.phone.tap({"x": 1, "clear": False})
        self.assertEqual(self.pressed, [])


@unittest.skipUnless(os.getenv("SOCIAL_LIVE_CHROME") == "1", "要開真的 Chrome")
class ChromeLikeCovered(T.Case):
    """真的 Chrome：讚的按鈕被蓋一秒 → 按一次；一直蓋 → 沒按。"""
    LIVE = True

    async def like(self, secs):
        self.site = Site({"ig": [{"author": "igcat", "text": "貓"}], "threads": []})
        page = self.site.page
        script = ("<script>window.addEventListener('load', () => { const up = document.createElement('div'); up.style.cssText = 'position:fixed;inset:0;z-index:99';"
                  f"document.body.append(up); if ({secs}) setTimeout(() => up.remove(), {secs} * 1000); }});</script></body>")
        self.site.page = lambda *a: page(*a).replace("</body>", script)
        got = await SH.do(self.db, T.OWNER, self.phone, "ig", "like", {"url": "https://www.instagram.com/p/IGpost0000/"})
        await self.phone.close()
        return got["ok"], [w for w in self.site.writes]

    async def launch(self):
        browser = Browser(self.site, T.tempfile.mkdtemp(dir=self.folder))
        self.browsers.append(browser)
        await browser.start()
        return browser

    async def test_like(self):
        with mock.patch.object(SH, "COVERED_S", 3):
            ok, writes = await self.like(2)
            self.assertEqual((ok, len(writes)), (True, 1))
            ok, writes = await self.like(0)
            self.assertEqual((ok, len(writes)), (False, 0))


if __name__ == "__main__":
    unittest.main()

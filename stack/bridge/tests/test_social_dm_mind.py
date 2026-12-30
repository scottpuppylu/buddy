"""IG 是同一段主對話的另一個入口：真的 Gateway、真的 xl-host、假大腦、假 IG 頁面。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import app  # noqa: E402
import line_authz  # noqa: E402
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import social_dm as DM  # noqa: E402
import social_feed as SF  # noqa: E402
import social_hand as SH  # noqa: E402
import social_look as SL  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
from fake_social_private import HIM, HIS_NAME, PlainPrivate, PrivateSite, said  # noqa: E402
from test_dchuman1 import Seen, fake_message  # noqa: E402
from test_g3_b1_xl_channel import CHAT, LINE_OWNER, HIS_ID, Wire  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class Case(Seen):
    def setUp(self):
        super().setUp()
        box = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(box.cleanup)
        self.private = False
        for p in (mock.patch.dict(os.environ, {"SOCIAL_DIR": box.name, "BUDDY_GAMING_FLAG": os.path.join(box.name, "g.flag")}),
                  mock.patch.object(SF, "ENABLED", True), mock.patch.object(SH, "SETTLE", 0), mock.patch.object(SH, "PRESS_S", 0.3),
                  mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: self.private),
                  mock.patch.object(SL, "FETCH", lambda _u: ("image/png", PNG)), mock.patch.dict(DM.HOOKS, clear=True),
                  mock.patch.dict(DM.LIVE, {"channel": None, "tasks": []}), mock.patch.object(DM.xl_channel, "INBOX", Path(box.name) / "inbox")):
            p.start()
            self.addCleanup(p.stop)
        for key, value in (("src_social_login", "on"), ("ig_dm", "on"), ("ig_name", HIS_NAME)):
            line_inner.set_setting(self.db, LINE_OWNER, f"ownlife_{key}", value)
        DM.know(self.db, "ig", HIS_NAME, HIM, HIS_NAME)
        DM.init(self.db)
        self.site, self.browser = PrivateSite(), None
        self.brain.run = lambda turn: (self.seen.append(dict(turn)), {"ok": True, "text": self.reply_to(turn)})[1]

        async def launch():
            self.browser = PlainPrivate(self.site)
            return self.browser
        launcher = mock.patch.object(SH, "LAUNCHER", launch)
        launcher.start()
        self.addCleanup(launcher.stop)

    def reply_to(self, turn):
        return "IG 這邊回" if "IG 私訊" in turn["prompt"] else "DC 這邊回"

    def he(self, text, number=None, **more):
        rows = self.site.threads["600"]["items"]
        rows.append(said(number or 100 + len(rows), HIM, text, time.time() - 5 + len(rows) / 100, **more))

    def go(self, *steps, looks=1):
        """開一次橋接：看幾次收件匣、同時收 Discord 的 steps、讓她想完、全部送出去。"""
        async def run():
            phone = self.phone = SH.Phone()
            phone.loop = asyncio.get_running_loop()
            DM.LIVE["tasks"] = []
            DM.HOOKS.update(enqueue=app.enqueue, channel=lambda owner: app.Channel("ig", "", "", owner, ""), owner=lambda: LINE_OWNER,
                            host=xl_channel.LocalHost(self.host))

            async def send(job, text, **more):
                return await DM.push(self.db, LINE_OWNER, phone, job, text, files=more.get("files") or ())
            channel = DM.LIVE["channel"] = DM.IgChannel(self.db, DM.HOOKS["host"], send, owner=DM.HOOKS["owner"])
            async with Wire().client() as http:
                self.gateway.http = http
                for message in steps:
                    await self.gateway.on_message(message)
                for _ in range(looks):
                    async with phone.hand:
                        await DM.check(self.db, LINE_OWNER, phone)
                        await DM.hand_over(self.db, LINE_OWNER)  # social_hand 每分鐘也叫一次
                    await asyncio.gather(*DM.LIVE["tasks"], *list(self.gateway.background))
                self.think()
                for one in (channel, self.xl):
                    while await one.pump_once(0):
                        pass
                self.gateway.http = None
            await phone.close()
        asyncio.run(run())


class OneMindTest(Case):
    def test_ig_goes_into_the_main_talk_and_the_answer_goes_back_to_ig(self):
        self.he("今天好累")
        self.go()
        self.assertEqual(self.site.sent, [("600", "IG 這邊回")])
        self.assertEqual(self.send.texts(), [])  # Discord 沒收到
        turn = self.seen[-1]
        self.assertIn("今天好累", turn["prompt"])
        self.assertIn("他在 IG 私訊傳的", turn["prompt"])
        self.assertTrue(turn["session_id"].startswith(xl_host.MAIN_SESSION))
        self.assertEqual(turn["author"], "owner")

    def test_both_at_once_each_goes_back_where_it_came_from(self):
        self.he("IG 這句")
        self.go(fake_message("DC 這句", author=HIS_ID, channel=CHAT, message_id=5001))
        self.assertEqual(self.site.sent, [("600", "IG 這邊回")])
        self.assertEqual(self.send.texts(), ["DC 這邊回"])
        self.assertEqual(len({t["session_id"] for t in self.seen}), 1)  # 同一段對話
        self.assertEqual(len(self.seen), 2)

    def test_the_same_message_is_taken_once_even_after_a_restart(self):
        self.he("在嗎", 100)
        self.go(looks=3)
        self.go()  # 程式重開
        self.assertEqual((len(self.seen), len(self.site.sent)), (1, 1))
        self.he("第二句", 101)
        self.go()
        self.assertEqual((len(self.seen), len(self.site.sent)), (2, 2))
        self.assertNotIn("在嗎", self.seen[-1]["prompt"].partition("他在 IG 私訊傳的")[2])

    def test_a_crash_before_the_brain_took_it_does_not_lose_it(self):
        self.he("在嗎", 100)
        with mock.patch.object(xl_channel.LocalHost, "receive", side_effect=xl_channel.HostDown("x")):
            self.go()
        self.assertEqual((self.seen, self.site.sent), ([], []))  # 也沒在 IG 傳「等我一下」
        self.go()
        self.assertEqual((len(self.seen), len(self.site.sent)), (1, 1))

    def test_several_messages_and_a_picture_come_as_one(self):
        self.he("你看", 100)
        self.he("", 101, media={"image_versions2": {"candidates": [{"url": "https://x.cdninstagram.com/a.jpg"}]}})
        self.go()
        self.assertEqual(len(self.seen), 1)
        self.assertIn("你看", self.seen[0]["prompt"])
        self.assertIn("傳來 1 張圖", self.seen[0]["prompt"])
        self.assertIn("ig-1.png", str(self.seen[0]))
        self.assertFalse([p for p in Path(tempfile.gettempdir()).glob("xl-ig-*") if time.time() - p.stat().st_mtime < 5])  # 抓圖的暫存沒留著

    async def closed(self):
        return {"why": SH.closed_because(self.db, LINE_OWNER, "ig", "message")}

    def test_what_failed_is_told_next_time(self):
        self.he("在嗎", 100)
        self.site.private["ig"] = False
        self.go()
        self.assertEqual(self.site.sent, [])
        self.site.private["ig"] = True
        self.he("人呢", 101)
        self.go()
        self.assertIn("沒有送出去：我的IG帳號是公開的", self.seen[-1]["prompt"].replace(" ", ""))

    def test_other_people_never_reach_her(self):
        self.go()
        self.assertEqual(self.seen, [])
        self.assertEqual(self.db.execute("SELECT others FROM ig_dm_looks").fetchone()[0], 2)

    def test_things_that_need_his_yes_go_to_discord_buttons(self):
        line_authz.set_option(self.db, LINE_OWNER, "authz_gate", "on")
        asked = []

        async def approve(text, action):
            asked.append((text, action))
        self.he("幫我把桌面清一清")
        self.brain.run = lambda turn: (self.seen.append(dict(turn)), {"ok": True, "text": "我先列給你\n〔待確認動作〕\n1. 刪掉桌面的暫存檔｜C:\\Users\\me\\Desktop\\tmp"})[1]
        with mock.patch.dict(DM.HOOKS, approve=approve):
            self.go()
        self.assertEqual(len(self.site.sent), 1)
        self.assertEqual(len(asked), 1, self.site.sent)


if __name__ == "__main__":
    unittest.main()

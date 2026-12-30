"""手機掉了，從 Discord 的「主動通知 → 配對的手機」解除配對。門口、金鑰都是真的。"""
import json
import unittest

import line_menu
import line_panels
from tests.test_app1_live import OWNER, LiveCase
from tests.test_line_panels import commands


class UnpairTests(LiveCase):
    async def card(self, prompt, sender=OWNER):
        made = await line_panels.handle(self.db, None, "discord", sender, prompt)
        return json.dumps(made, ensure_ascii=False), commands(made)

    async def test_the_lost_phone_is_shut_out_at_once(self):
        await self.opened()
        phone = self.devices.list()[0]
        self.assertIn("/ui phone", (await self.card("/ui notify"))[1])
        words, buttons = await self.card("/ui phone")
        self.assertIn(phone["name"], words)
        self.assertIn(f"/ui phone ask {phone['id']}", buttons)
        for button in buttons:   # 按鈕按下去都認得
            self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + button), button)
        words, buttons = await self.card(f"/ui phone ask {phone['id']}")   # 先問一次，還沒解除
        self.assertEqual(len(self.devices.ids()), 1)
        self.assertIn(f"/ui phone drop {phone['id']}", buttons)
        self.assertEqual((await self.phone.call("status"))[0], 200)
        words, _ = await self.card(f"/ui phone drop {phone['id']}")
        self.assertIn("解除配對了", words)
        self.assertEqual((self.devices.ids(), self.live.healthy()), ([], False))
        self.assertEqual((await self.phone.call("status"))[0], 401)
        self.assertEqual(self.db.execute("SELECT count(*) FROM app_cursor").fetchone()[0], 0)
        self.assertIn("已經不在", (await self.card(f"/ui phone drop {phone['id']}"))[0])   # 再按一次舊卡
        self.assertNotIn("/ui phone", (await self.card("/ui notify"))[1])

    async def test_someone_else_sees_and_drops_nothing(self):
        await self.opened()
        phone = self.devices.list()[0]
        self.assertNotIn("/ui phone", (await self.card("/ui notify", "stranger"))[1])
        await self.card(f"/ui phone drop {phone['id']}", "stranger")
        self.assertEqual(self.devices.ids(), [phone["id"]])

    async def test_app_off(self):
        self.assertNotIn("/ui phone", (await self.card("/ui notify"))[1])
        self.assertIn("現在沒有配對的手機", (await self.card("/ui phone"))[0])


if __name__ == "__main__":
    unittest.main()

"""手機掉了，在 Discord 按卡片上的按鈕解除配對。按鈕走真的 Discord 收件（on_interaction），門口、金鑰、手機也是真的。
解除本身的細節（先問一次、再按舊卡、App 關著）在 test_app2b5_unpair。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app_phone  # noqa: E402
import discord_gateway as gw  # noqa: E402
import line_menu  # noqa: E402
import line_panels  # noqa: E402
import transport  # noqa: E402
from test_p3_discord import CHAT, HIM, STRANGER  # noqa: E402
from test_p5_discord import press  # noqa: E402
from tests.test_app1_live import OWNER, LiveCase  # noqa: E402


class PressedInDiscord(LiveCase):
    async def pressed(self, prompt, user):
        """在 Discord 按那顆按鈕。回有沒有當成主人說的收下；收下的就照平常那條路處理。"""
        got = []
        gateway = gw.Gateway(self.db, {}, None, None)
        with mock.patch.object(gateway, "accept", got.append):
            await gateway.on_interaction(press(prompt, user=user, channel=CHAT))
        for event in got:
            await line_panels.handle(self.db, None, "discord", gateway.principal(event[1]), event[2])
        return len(got)

    async def test_only_he_can_and_the_phone_is_out_at_once(self):
        await self.opened()
        transport.link(self.db, OWNER, "discord", HIM)
        (phone,) = self.devices.list()
        drop = line_menu.POSTBACK_PREFIX + f"/ui phone drop {phone['id']}"
        self.assertIsNotNone(transport.DiscordTransport.resolve_custom_id(drop))
        self.assertEqual(await self.pressed(drop, STRANGER), 0)      # 別人按：收都不收
        self.assertEqual((self.devices.ids(), (await self.phone.call("status"))[0]), ([phone["id"]], 200))
        self.assertEqual(await self.pressed(drop, HIM), 1)
        self.assertEqual(self.devices.ids(), [])
        for op in ("status", "events", "messages"):                  # 他的手機（或撿到的人）什麼都連不上
            self.assertEqual((await self.phone.call(op))[0], 401, op)

    async def test_she_can_tell_him_where_it_is(self):
        """他跟她說手機掉了，她知道有這顆按鈕；她自己沒有解除的工具。"""
        self.assertIn("配對的手機", app_phone.SPEC["description"])
        self.assertNotIn("unpair", app_phone.SPEC["inputSchema"]["properties"]["what"]["enum"])


if __name__ == "__main__":
    unittest.main()

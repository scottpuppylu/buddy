"""顯卡開關（旗標檔）、Discord #設定 控制台按鈕、bot 狀態欄、兩個設定頁 parity。
改成三段（我在玩遊戲／平常／強制可用）；舊的兩段 API（set_gaming、op gpu_gaming）照舊能用。

旗標檔一律用 BUDDY_GAMING_FLAG 指到系統暫存區的暫存資料夾（做完整個刪掉）；真的 %TEMP%\\buddy_gaming.flag
只檢查「測試前後狀態一樣」，絕不建立或刪除。不連 Discord、不打 Discord API（httpx.MockTransport）。"""
import asyncio
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import line_control_page as C  # noqa: E402
import line_gpu_flag as G  # noqa: E402
import line_web_panel as W  # noqa: E402
import transport  # noqa: E402
import ui_discord  # noqa: E402
from test_p2_discord import FakeDiscord  # noqa: E402
from test_p3_discord import SETTINGS, STRANGER, SeqWire, run  # noqa: E402
from test_p5_discord import P5Base, callbacks, press  # noqa: E402

REAL_FLAG = Path(os.environ.get("TEMP") or tempfile.gettempdir()) / G.NAME  # 只看，不動


class FakeActivity:
    def __init__(self, name):
        self.name = name


class PresenceClient:
    def __init__(self, ready=True, fail=False):
        self.ready, self.fail, self.seen = ready, fail, []

    def is_ready(self):
        return self.ready

    async def change_presence(self, *, activity=None, status=None):
        if self.fail:
            raise RuntimeError("gateway down")
        self.seen.append(activity.name)


FAKE_DISCORD = types.SimpleNamespace(CustomActivity=FakeActivity)


class FlagMixin:
    def isolate_flag(self):
        self.real_before = REAL_FLAG.exists()
        self.tmp = tempfile.TemporaryDirectory(prefix="gpu01_")
        self.flag = Path(self.tmp.name) / G.NAME
        self.free = Path(self.tmp.name) / G.FREE_NAME
        env = mock.patch.dict(os.environ, {G.ENV: str(self.flag)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.check_real_flag)

    def check_real_flag(self):
        self.assertEqual(REAL_FLAG.exists(), self.real_before, "真的旗標檔被動到了")


# ---------- 模組 ----------

class FlagModule(FlagMixin, unittest.TestCase):
    def setUp(self):
        self.isolate_flag()

    def test_env_override_is_used(self):
        self.assertEqual(G.path(), self.flag)
        self.assertNotEqual(G.path(), REAL_FLAG)

    def test_default_path_is_temp(self):
        with mock.patch.dict(os.environ, {G.ENV: "", "TEMP": self.tmp.name}):
            self.assertEqual(G.path(), Path(self.tmp.name) / "buddy_gaming.flag")

    def test_default_is_free(self):
        self.assertFalse(G.gaming())
        self.assertEqual(G.label(), "顯卡：可用")
        self.assertEqual(G.panel_state(), {"gaming": False, "label": "顯卡：可用", "mode": "auto"})
        self.assertEqual(G.free_path(), self.free)  # 強制可用旗標、狀態檔跟著測試的暫存資料夾
        self.assertEqual(G.state_path().parent, Path(self.tmp.name))

    def test_on_then_off(self):
        result = G.set_gaming(True, source="test")
        self.assertEqual(result, {"ok": True, "gaming": True, "error": ""})
        self.assertTrue(self.flag.exists())
        self.assertIn("via test", self.flag.read_text(encoding="utf-8"))
        self.assertEqual(G.label(), "顯卡：遊戲中（讓出）")
        self.assertEqual(G.said(result), G.SAID_GAMING)
        self.assertEqual(G.set_gaming(True)["gaming"], True)  # 再按一次：照樣成功（覆寫）
        result = G.set_gaming(False)
        self.assertEqual(result, {"ok": True, "gaming": False, "error": ""})
        self.assertFalse(self.flag.exists())
        self.assertEqual(G.said(result), G.SAID_AUTO.format(label="顯卡：可用"))

    def test_off_when_already_off_is_ok(self):
        self.assertEqual(G.set_gaming(False), {"ok": True, "gaming": False, "error": ""})

    def test_write_is_atomic_and_leaves_no_temp_files(self):
        G.set_gaming(True)
        G.set_gaming(True)
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), [G.NAME])

    def test_failure_reports_instead_of_raising(self):
        blocker = Path(self.tmp.name) / "a-file"
        blocker.write_text("x", encoding="utf-8")
        with mock.patch.dict(os.environ, {G.ENV: str(blocker / G.NAME)}):
            result = G.set_gaming(True)
            self.assertFalse(result["ok"])
            self.assertFalse(result["gaming"])
            self.assertTrue(result["error"])
            self.assertIn("沒切成功", G.said(result))
            self.assertIn("顯卡：可用", G.said(result))

    def test_panel_act_values(self):
        self.assertEqual(G.panel_act(True), G.SAID_GAMING)
        self.assertTrue(G.gaming())
        back = G.SAID_AUTO.format(label="顯卡：可用")
        self.assertEqual(G.panel_act("false"), back)
        self.assertFalse(G.gaming())
        self.assertEqual(G.panel_act("on"), G.SAID_GAMING)
        self.assertEqual(G.panel_act(0), back)

    def test_three_modes_round_trip(self):
        self.assertEqual(G.panel_mode("free"), G.SAID_FREE)
        self.assertEqual((G.mode(), G.label()), ("free", "顯卡：強制可用"))
        self.assertTrue(self.free.exists())
        self.assertEqual(G.panel_mode("yield"), G.SAID_GAMING)  # 讓出時把強制可用拿掉
        self.assertEqual((G.mode(), self.free.exists(), self.flag.exists()), ("yield", False, True))
        self.assertIn("顯卡：可用", G.panel_mode("auto"))
        self.assertEqual((G.mode(), self.free.exists(), self.flag.exists()), ("auto", False, False))
        self.assertIn("只能選", G.panel_mode("bogus"))
        self.assertEqual(G.mode(), "auto")


# ---------- Discord 按鈕＋狀態欄 ----------

class DiscordButtons(FlagMixin, P5Base):
    def setUp(self):
        super().setUp()
        self.isolate_flag()

    def press_gpu(self, custom_id, *, user=None, client=None):
        log, wire = [], SeqWire()
        holder = {}

        async def go(http):
            gateway = self.gateway(http)
            gateway.client, gateway.discord = client, FAKE_DISCORD
            holder["gw"] = gateway
            kwargs = {"log": log} if user is None else {"log": log, "user": user}
            await gateway.on_interaction(press(custom_id, **kwargs))
            await asyncio.gather(*gateway.background)
        run(go, wire)
        return wire, log, holder["gw"]

    def test_console_has_the_three_buttons_whitelisted_and_direct(self):
        labels = {value: label for label, _kind, value in ui_discord.CONSOLE_BUTTONS}
        self.assertEqual(labels[ui_discord.GPU_GAME], "🎮 我在玩遊戲（顯卡讓出）")
        self.assertEqual(labels[ui_discord.GPU_FREE], "🖥️ 顯卡可以用")
        self.assertEqual(labels[ui_discord.GPU_FORCE], "📌 顯卡強制可用")
        rows = self.tp().components(app.discord_console_buttons())
        ids = [item["custom_id"] for row in rows for item in row["components"]]
        for custom_id in ui_discord.GPU_MODES:
            self.assertIn(custom_id, ids)
        for custom_id in ui_discord.GPU_MODES:
            self.assertIn(custom_id, ui_discord.CONSOLE_IDS)
            self.assertIsNone(transport.DiscordTransport.resolve_custom_id(custom_id))  # 直接回，不排隊

    def test_game_button_sets_flag_replies_and_updates_presence(self):
        client = PresenceClient()
        wire, log, gateway = self.press_gpu(ui_discord.GPU_GAME, client=client)
        self.assertTrue(self.flag.exists())
        ((_m, _p, body),) = callbacks(wire)
        self.assertEqual((body["type"], body["data"]["flags"]), (4, 64))
        self.assertEqual(body["data"]["content"], G.SAID_GAMING)
        self.assertEqual(client.seen, ["顯卡：遊戲中（讓出）"])
        self.assertEqual(gateway.presence_shown, "顯卡：遊戲中（讓出）")
        self.assertEqual(log, [])  # 已經用 ephemeral 回了，不再 defer
        self.assertEqual([c for c in wire.calls() if c[1].startswith("/channels/")], [])  # 不發公開訊息

    def test_free_button_removes_flag(self):
        G.set_gaming(True)
        client = PresenceClient()
        wire, _log, gateway = self.press_gpu(ui_discord.GPU_FREE, client=client)
        self.assertFalse(self.flag.exists())
        ((_m, _p, body),) = callbacks(wire)
        self.assertEqual(body["data"]["content"], G.SAID_AUTO.format(label="顯卡：可用"))
        self.assertEqual(client.seen, ["顯卡：可用"])
        self.assertEqual(gateway.presence_shown, "顯卡：可用")

    def test_force_button_sets_free_flag(self):
        G.set_gaming(True)
        client = PresenceClient()
        wire, _log, gateway = self.press_gpu(ui_discord.GPU_FORCE, client=client)
        self.assertFalse(self.flag.exists())
        self.assertTrue(self.free.exists())
        self.assertEqual(callbacks(wire)[0][2]["data"]["content"], G.SAID_FREE)
        self.assertEqual(client.seen, ["顯卡：強制可用"])
        self.assertEqual(gateway.presence_shown, "顯卡：強制可用")

    def test_stranger_changes_nothing(self):
        wire, log, _gateway = self.press_gpu(ui_discord.GPU_GAME, user=STRANGER, client=PresenceClient())
        self.assertFalse(self.flag.exists())
        self.assertEqual(wire.calls(), [])
        self.assertEqual([entry[0] for entry in log], ["defer"])

    def test_presence_failure_does_not_break_the_switch(self):
        client = PresenceClient(fail=True)
        wire, _log, gateway = self.press_gpu(ui_discord.GPU_GAME, client=client)
        self.assertTrue(self.flag.exists())
        self.assertEqual(callbacks(wire)[0][2]["data"]["content"], G.SAID_GAMING)
        self.assertIsNone(gateway.presence_shown)

    def test_client_not_ready_or_missing_skips_presence(self):
        client = PresenceClient(ready=False)
        wire, _log, _gateway = self.press_gpu(ui_discord.GPU_GAME, client=client)
        self.assertEqual(client.seen, [])
        self.assertEqual(len(callbacks(wire)), 1)
        wire, _log, _gateway = self.press_gpu(ui_discord.GPU_FREE, client=None)
        self.assertFalse(self.flag.exists())
        self.assertEqual(len(callbacks(wire)), 1)

    def test_on_ready_sets_presence_from_flag(self):
        G.set_gaming(True)

        class PresenceDiscord(FakeDiscord):
            CustomActivity = FakeActivity

            class Client(FakeDiscord.Client):
                def is_ready(self):
                    return True

                async def change_presence(self, *, activity=None, status=None):
                    self.presence = activity.name

        async def go(http):
            gateway = self.gateway(http)
            client = gw.build_client(PresenceDiscord, gateway)
            await client.events["on_ready"]()
            await asyncio.gather(*gateway.background)
            return client.presence, gateway.presence_shown
        self.assertEqual(run(go, SeqWire()), ("顯卡：遊戲中（讓出）", "顯卡：遊戲中（讓出）"))

    def test_watch_follows_an_outside_change(self):
        client = PresenceClient()
        calls = {"n": 0}

        async def sleep(_seconds):
            calls["n"] += 1
            if calls["n"] > 2:
                raise asyncio.CancelledError

        async def go(http):
            gateway = self.gateway(http)
            gateway.client, gateway.discord = client, FAKE_DISCORD
            await gateway.sync_presence(force=True)  # 連上時：可用
            G.set_gaming(True)                        # 別的地方建了旗標
            try:
                await gw.gpu_watch(gateway, every=0, sleep=sleep)
            except asyncio.CancelledError:
                pass
            return gateway.presence_shown
        self.assertEqual(run(go, SeqWire()), "顯卡：遊戲中（讓出）")
        self.assertEqual(client.seen, ["顯卡：可用", "顯卡：遊戲中（讓出）"])  # 第二輪一樣：不重送

    def test_real_custom_activity_shape(self):
        with mock.patch.dict(sys.modules):  # 測完把 discord 移出 sys.modules，不汙染「LINE 不 import discord」的測試
            try:
                import discord  # noqa: PLC0415
            except Exception:  # noqa: BLE001
                self.skipTest("沒裝 discord.py")
            activity = discord.CustomActivity(name=G.label(True))
            self.assertEqual(activity.to_dict()["state"], "顯卡：遊戲中（讓出）")

    def test_panel_switch_pokes_the_running_gateway(self):
        seen = []

        class Fake:
            async def gpu_changed(self):
                seen.append("poked")
                return True
        with mock.patch.dict(gw.CURRENT, {"gateway": Fake()}):
            self.assertTrue(asyncio.run(app.discord_gpu_changed()))
        with mock.patch.dict(gw.CURRENT, {"gateway": None}):
            self.assertFalse(asyncio.run(app.discord_gpu_changed()))
        self.assertEqual(seen, ["poked"])


# ---------- 兩個設定頁 parity＋後端 op ----------

class PanelParity(FlagMixin, unittest.TestCase):
    def setUp(self):
        self.isolate_flag()

    def test_the_page_has_the_same_switch(self):
        page = C.PAGE
        self.assertIn('"gpu_mode"', page)
        self.assertIn("顯卡怎麼決定", page)
        self.assertIn("開了以後偵測到遊戲會自動讓出顯卡；預設關，由你自己決定", page)
        self.assertIn("S.gpu", page)

    def test_state_and_hook_are_wired(self):
        source = (HERE.parent / "line_web_panel.py").read_text(encoding="utf-8")
        self.assertIn('"gpu": line_gpu_guard.panel_state(db, sender)', source)
        self.assertIn("discord_gpu_changed", (HERE.parent / "app.py").read_text(encoding="utf-8"))

    def test_act_toggles_flag_and_updates_discord(self):
        poked = []

        async def changed():
            poked.append(G.gaming())
            return True
        hooks = {"gpu_changed": changed}
        said = asyncio.run(W.act(None, None, "u1", {"op": "gpu_gaming", "value": True}, hooks))
        self.assertEqual(said, G.SAID_GAMING)
        self.assertTrue(self.flag.exists())
        said = asyncio.run(W.act(None, None, "u1", {"op": "gpu_gaming", "value": False}, hooks))
        self.assertEqual(said, G.SAID_AUTO.format(label="顯卡：可用"))
        self.assertFalse(self.flag.exists())
        self.assertEqual(poked, [True, False])
        # 沒有 Discord（沒 hook）也照樣能切
        self.assertEqual(asyncio.run(W.act(None, None, "u1", {"op": "gpu_gaming", "value": True}, {})), G.SAID_GAMING)

    def test_act_mode_op_three_states(self):
        poked = []

        async def changed():
            poked.append(G.mode())
            return True
        hooks = {"gpu_changed": changed}
        for value in ("free", "yield", "auto"):
            asyncio.run(W.act(None, None, "u1", {"op": "gpu_mode", "value": value}, hooks))
        self.assertEqual(poked, ["free", "yield", "auto"])


if __name__ == "__main__":
    unittest.main()

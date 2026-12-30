"""用 LINE 的配對碼登記 Discord 帳號、設定頁的 Discord 開關（當場起／停，環境變數可覆寫）、
/health 的 Discord 欄位（關著時完全不變、絕不含 token）、/webhooks/discord 一律 404、旗標開著時 LINE 快照照樣逐 byte 相同。
全部用假物件（假的 discord 模組、httpx.MockTransport），不連 Discord Gateway、不打 Discord API。"""
import asyncio
import json
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import her_name  # noqa: E402
import line_care  # noqa: E402
import line_web_panel  # noqa: E402
import transport  # noqa: E402
from test_p2_discord import FakeDiscord, Wire, fake_interaction, fake_message  # noqa: E402

CODE = "0123456789abcdef0123456789abcdef0123"  # 和 Line.ps1 New-PairCode 一樣長（36 個 hex）
PAIR = f"/pair {CODE}"
LINE_OWNER = "Uowner-line"
HIS_ID = "998877665544332211"
STRANGER = "123456789012345678"
CHANNEL_ID = "112233445566778899"
TOKEN = "tok-discord-finish-SECRET-0123456789"


def line_chan(owner="", pairing=CODE):
    return app.Channel("line", "secret", "tok-line", owner, pairing)


def discord_chan(token=TOKEN):
    return app.Channel("discord", "", token, "", "")


def set_discord_code(code):
    """寫 Discord 配對碼檔（DISCORD_PAIR_FILE）；空字串＝刪掉（沒有碼）。"""
    target = os.environ["DISCORD_PAIR_FILE"]
    if code:
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(code)
    elif os.path.exists(target):
        os.remove(target)


class TempDb:
    """真的 app.open_db()（有 owners、jobs、care_marks、transports），放在暫存資料夾。"""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="p2_finish_")
        self.pair_file = os.path.join(self.tmp.name, "pair-code.txt")
        self.env = mock.patch.dict(os.environ, {"DB_PATH": os.path.join(self.tmp.name, "bridge.sqlite3"),
                                                "DISCORD_PAIR_FILE": self.pair_file})
        self.env.start()
        set_discord_code(CODE)  # Discord 自己的配對碼（不再借 LINE_PAIR）
        self.db = app.open_db()
        transport.migrate(self.db, {})
        return self.db

    def __exit__(self, *exc):
        self.db.close()
        self.env.stop()
        self.tmp.cleanup()


def line_owner_row(db, sender=LINE_OWNER):
    with db:
        db.execute("INSERT OR REPLACE INTO owners VALUES ('line', ?)", (sender,))


def discord_rows(db):
    return [tuple(r) for r in db.execute("SELECT principal, address FROM transports WHERE channel='discord'")]


class Pairing(unittest.TestCase):
    def setUp(self):
        self.ctx = TempDb()
        self.db = self.ctx.__enter__()
        line_owner_row(self.db)
        self.calls = []
        self.channels = {"line": line_chan(), "discord": discord_chan()}
        self.wire = Wire()

    def tearDown(self):
        self.ctx.__exit__(None, None, None)

    def gateway(self, http=None, enqueue=None):
        return gw.Gateway(self.db, self.channels, enqueue or (lambda db, ch, ev, now: self.calls.append(ev)), http)

    def say(self, *messages, enqueue=None):
        async def go():
            async with self.wire.client() as http:
                gateway = self.gateway(http, enqueue)
                for message in messages:
                    await gateway.on_message(message)
                await asyncio.gather(*gateway.background)
        asyncio.run(go())

    def test_right_code_links_owner_to_the_line_owner_and_replies_neutrally(self):
        self.say(fake_message(PAIR, author=HIS_ID))
        self.assertEqual(discord_rows(self.db), [(LINE_OWNER, HIS_ID)])
        self.assertEqual(self.calls, [])  # 配對那則本身不進 enqueue
        (request,) = self.wire.requests
        self.assertEqual(str(request.url), f"https://discord.com/api/v10/channels/{CHANNEL_ID}/messages")
        body = json.loads(request.content)
        self.assertEqual(body["content"], gw.PAIRED)
        self.assertNotIn(CODE, request.content.decode())
        self.assertNotIn(LINE_OWNER, request.content.decode())  # 確認訊息不帶任何身分

    def test_dm_pairing_works_the_same(self):
        dm = fake_message(PAIR, author=HIS_ID, channel="223344556677889900")
        self.say(dm)
        self.assertEqual(discord_rows(self.db), [(LINE_OWNER, HIS_ID)])
        self.assertTrue(str(self.wire.requests[0].url).endswith("/channels/223344556677889900/messages"))

    def test_after_pairing_ordinary_messages_reach_enqueue_as_the_principal(self):
        self.say(fake_message(PAIR, author=HIS_ID, message_id="7001"), fake_message("你好", author=HIS_ID, message_id="7002"))
        (events,) = self.calls
        self.assertEqual(events[0][:4], ("m7002", LINE_OWNER, "你好", CHANNEL_ID))
        self.assertEqual(self.channels["discord"].owner, LINE_OWNER)

    def test_only_exact_code_pairs(self):
        for text in (f"/pair {CODE[:-1]}x", f"/pair  {CODE}", f"/pair {CODE}extra", f"pair {CODE}", CODE,
                     "/pair", "你好", f"/PAIR {CODE}", f"/pair {CODE.upper()}"):
            with self.subTest(text):
                self.say(fake_message(text, author=STRANGER))
                self.assertEqual(discord_rows(self.db), [])
                self.assertEqual(self.wire.requests, [])  # 不回應、連「輸入中」都沒有
                self.assertEqual(self.calls, [])

    def test_once_registered_pairing_is_closed_even_with_the_right_code(self):
        self.say(fake_message(PAIR, author=HIS_ID))
        self.wire.requests.clear()
        self.say(fake_message(PAIR, author=STRANGER, message_id="5009"))
        self.assertEqual(discord_rows(self.db), [(LINE_OWNER, HIS_ID)])
        self.assertEqual(self.wire.requests, [])
        self.assertEqual(self.calls, [])

    def test_registered_owner_sending_the_code_again_is_dropped_by_enqueue(self):
        self.say(fake_message(PAIR, author=HIS_ID))
        self.wire.requests.clear()
        self.say(fake_message(PAIR, author=HIS_ID, message_id="5010"), enqueue=app.enqueue)
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)  # 和 LINE 一樣丟掉 /pair
        self.assertEqual(discord_rows(self.db), [(LINE_OWNER, HIS_ID)])

    def test_no_pairing_without_line_owner_or_code(self):
        with self.db:
            self.db.execute("DELETE FROM owners")
        self.say(fake_message(PAIR, author=HIS_ID))
        self.assertEqual((discord_rows(self.db), self.wire.requests), ([], []))
        line_owner_row(self.db)
        for pairing in ("", "short-code"):
            set_discord_code(pairing)
            self.say(fake_message(f"/pair {pairing}", author=HIS_ID))
            self.assertEqual((discord_rows(self.db), self.wire.requests), ([], []))

    def test_line_owner_env_is_the_principal_when_set(self):
        self.channels["line"] = line_chan(owner="Uenv-owner")
        self.say(fake_message(PAIR, author=HIS_ID))
        self.assertEqual(discord_rows(self.db), [("Uenv-owner", HIS_ID)])

    def test_age_restricted_channel_and_bots_cannot_pair(self):
        self.say(fake_message(PAIR, author=HIS_ID, nsfw=True), fake_message(PAIR, author=HIS_ID, bot=True),
                 fake_message(PAIR, author=HIS_ID, webhook=77))
        self.assertEqual((discord_rows(self.db), self.wire.requests), ([], []))

    def test_buttons_from_strangers_never_pair_or_answer(self):
        log = []
        asyncio.run(self.gateway().on_interaction(fake_interaction("say:" + PAIR[:90], user=HIS_ID, log=log)))
        # 每個按鈕互動都要在 3 秒內 ack（陌生人也是，靜靜 defer，不回任何字、不配對、不排隊）
        self.assertEqual((log, discord_rows(self.db), self.calls), ([("defer", {})], [], []))

    def test_pairing_reply_failure_still_registers(self):
        self.wire.responses = [httpx.Response(500)] * 4
        async def no_wait(_self, _seconds):
            return None
        with mock.patch.object(transport.DiscordTransport, "sleep", no_wait):
            self.say(fake_message(PAIR, author=HIS_ID))
        self.assertEqual(discord_rows(self.db), [(LINE_OWNER, HIS_ID)])

    def test_logs_never_hold_the_code_or_the_ids(self):
        with self.assertLogs("buddy.discord", "INFO") as logs:
            self.say(fake_message(f"/pair {CODE[:-1]}0", author=STRANGER), fake_message(PAIR, author=HIS_ID))
            logging.getLogger("buddy.discord").info("end")
        text = "\n".join(logs.output)
        for secret in (CODE, HIS_ID, STRANGER, LINE_OWNER, TOKEN):
            self.assertNotIn(secret, text)
        self.assertIn("discord owner paired", text)

    def test_real_enqueue_after_pairing(self):
        self.say(fake_message(PAIR, author=HIS_ID, message_id="8001"),
                 fake_message("今天天氣如何", author=HIS_ID, message_id="8002"),
                 fake_message("陌生人", author=STRANGER, message_id="8003"), enqueue=app.enqueue)
        rows = [tuple(r) for r in self.db.execute("SELECT channel, event_id, sender, prompt, reply, status FROM jobs")]
        self.assertEqual(rows, [("discord", "m8002", LINE_OWNER, "今天天氣如何", CHANNEL_ID, "queued")])


class StartupWithPairing(unittest.TestCase):
    def setUp(self):
        self.ctx = TempDb()
        self.db = self.ctx.__enter__()
        gw.STATUS.update(state="off", error="")

    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        gw.STATUS.update(state="off", error="")

    def start(self, channels):
        async def go():
            started = gw.tasks(self.db, None, channels, app.enqueue, loader=lambda: FakeDiscord)
            for task in started:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            return len(started)
        return asyncio.run(go())

    def test_gateway_starts_to_listen_for_the_code_when_nobody_is_registered(self):
        line_owner_row(self.db)
        self.assertEqual(self.start({"line": line_chan(), "discord": discord_chan()}), 1)

    def test_stays_off_when_pairing_is_impossible(self):
        self.assertEqual(self.start({"line": line_chan(), "discord": discord_chan()}), 0)  # LINE 主人還沒配對
        self.assertEqual(gw.STATUS["state"], "no_owner")
        line_owner_row(self.db)
        set_discord_code("")  # 沒有 Discord 自己的碼（LINE 的碼有也不算）
        self.assertEqual(self.start({"line": line_chan(), "discord": discord_chan()}), 0)
        self.assertEqual(gw.STATUS["state"], "no_owner")

    def test_pairable_closes_once_registered(self):
        line_owner_row(self.db)
        channels = {"line": line_chan()}
        self.assertTrue(gw.pairable(self.db, channels))
        transport.link(self.db, LINE_OWNER, "discord", HIS_ID)
        self.assertFalse(gw.pairable(self.db, channels))


class Setting(unittest.TestCase):
    def setUp(self):
        self.ctx = TempDb()
        self.db = self.ctx.__enter__()
        self.saved_env = transport.DISCORD_ENV

    def tearDown(self):
        transport.DISCORD_ENV = self.saved_env
        self.ctx.__exit__(None, None, None)

    def test_default_off_and_panel_value_turns_it_on(self):
        transport.DISCORD_ENV = ""
        self.assertFalse(transport.discord_enabled(self.db))
        self.assertFalse(transport.discord_enabled(None))
        self.assertEqual(sorted(app.channel_settings(self.db)), ["ig", "line"])
        line_care.mark(self.db, transport.DISCORD_MARK, "1")
        self.assertTrue(transport.discord_enabled(self.db))
        self.assertEqual(sorted(app.channel_settings(self.db)), ["discord", "ig", "line"])
        self.assertEqual(app.channel_settings(self.db)["discord"].pairing, "")  # enqueue 的 owners 配對永遠走不到
        line_care.mark(self.db, transport.DISCORD_MARK, "0")
        self.assertFalse(transport.discord_enabled(self.db))

    def test_environment_overrides_the_panel(self):
        line_care.mark(self.db, transport.DISCORD_MARK, "1")
        transport.DISCORD_ENV = "0"
        self.assertTrue(transport.discord_locked())
        self.assertFalse(transport.discord_enabled(self.db))
        line_care.mark(self.db, transport.DISCORD_MARK, "0")
        transport.DISCORD_ENV = "1"
        self.assertTrue(transport.discord_enabled(self.db))
        self.assertTrue(transport.discord_enabled(None))
        transport.DISCORD_ENV = "yes"  # 不是 0／1 就不算覆寫
        self.assertFalse(transport.discord_locked())
        self.assertFalse(transport.discord_enabled(self.db))

    def test_missing_table_is_off(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        transport.DISCORD_ENV = ""
        self.assertFalse(transport.discord_enabled(db))
        db.close()


class PanelSwitch(unittest.TestCase):
    """設定頁 act／state 走真的 line_web_panel.act 和 app.panel_hooks；Gateway 用假的 discord 模組。"""

    def setUp(self):
        self.ctx = TempDb()
        self.db = self.ctx.__enter__()
        line_owner_row(self.db)
        self.saved = dict(app.DISCORD), transport.DISCORD_ENV
        transport.DISCORD_ENV = ""
        self.channels = {"line": line_chan(), "discord": discord_chan()}
        gw.STATUS.update(state="off", error="")

    def tearDown(self):
        app.DISCORD.clear()
        app.DISCORD.update(self.saved[0])
        transport.DISCORD_ENV = self.saved[1]
        gw.STATUS.update(state="off", error="")
        self.ctx.__exit__(None, None, None)

    def act(self, value):
        return line_web_panel.act(self.db, None, LINE_OWNER, {"op": "discord_enabled", "value": value},
                                  app.panel_hooks(self.db, None, None))

    def state(self):
        return app.panel_hooks(self.db, None, None)["discord_state"]()

    def test_switch_on_and_off_without_restart(self):
        async def go():
            app.DISCORD.update(db=self.db, http=None, channels=self.channels, app=None, task=None)
            with mock.patch.object(gw, "load", lambda: FakeDiscord):
                said_on = await self.act(True)
                await asyncio.sleep(0)
                running = app.discord_running()
                state_on = await self.state()
                said_off = await self.act("false")
                state_off = await self.state()
            return said_on, running, state_on, said_off, state_off
        said_on, running, state_on, said_off, state_off = asyncio.run(go())
        self.assertIn("不用重啟", said_on)
        self.assertIn("配對碼", said_on)  # 還沒登記：告訴他怎麼登記
        self.assertTrue(running)
        self.assertEqual(line_care.mark(self.db, transport.DISCORD_MARK), "0")
        self.assertTrue(state_on["on"] and state_on["saved"] and not state_on["registered"])
        self.assertEqual(state_on["state"], "starting")
        self.assertIn("關了", said_off)
        self.assertFalse(app.discord_running())
        self.assertEqual((state_off["on"], state_off["state"]), (False, "off"))
        self.assertNotIn(TOKEN, json.dumps([state_on, state_off], ensure_ascii=False))

    def test_switch_without_running_bridge_says_restart(self):
        app.DISCORD.update(db=None, channels=None, task=None)
        said = asyncio.run(self.act(True))
        self.assertIn("重啟", said)
        self.assertEqual(line_care.mark(self.db, transport.DISCORD_MARK), "1")

    def test_switch_on_explains_why_it_did_not_connect(self):
        async def go(channels, loader):
            app.DISCORD.update(db=self.db, http=None, channels=channels, app=None, task=None)
            with mock.patch.object(gw, "load", loader):
                return await self.act(True)
        self.assertIn("token", asyncio.run(go({"line": line_chan(), "discord": discord_chan(token="")}, lambda: FakeDiscord)))
        self.assertIn("discord.py", asyncio.run(go(dict(self.channels), lambda: None)))
        with self.db:
            self.db.execute("DELETE FROM owners")
        self.assertIn("資料庫裡還沒有主人", asyncio.run(go(dict(self.channels), lambda: FakeDiscord)))

    def test_hot_start_adds_the_discord_channel_from_env(self):
        channels = {"line": line_chan()}

        async def go():
            app.DISCORD.update(db=self.db, http=None, channels=channels, app=None, task=None)
            with mock.patch.dict(os.environ, {"DISCORD_TOKEN": TOKEN}), mock.patch.object(gw, "load", lambda: FakeDiscord):
                await self.act(True)
                await app.discord_stop()
        asyncio.run(go())
        self.assertEqual(channels["discord"].token, TOKEN)

    def test_env_lock_keeps_the_panel_from_changing_it(self):
        transport.DISCORD_ENV = "0"
        said = asyncio.run(self.act(True))
        self.assertIn("DISCORD_ENABLED=0", said)
        self.assertEqual(line_care.mark(self.db, transport.DISCORD_MARK), "")
        state = asyncio.run(self.state())
        self.assertEqual((state["locked"], state["env"], state["on"]), (True, "0", False))

    def test_panel_state_carries_discord(self):
        class Web:
            context = None

        hooks = {**app.panel_hooks(self.db, None, None), "research_on": lambda s: False, "work_on": lambda s: False}
        state = asyncio.run(line_web_panel.state(self.db, None, LINE_OWNER, hooks))
        self.assertEqual(set(state["discord"]), {"on", "saved", "locked", "env", "state", "state_label", "connected",
                                                 "registered", "live"})


class Health(unittest.TestCase):
    def setUp(self):
        self.ctx = TempDb()
        self.db = self.ctx.__enter__()
        self.saved = dict(app.DISCORD), transport.DISCORD_ENV, dict(gw.STATUS)
        transport.DISCORD_ENV = ""

    def tearDown(self):
        app.DISCORD.clear()
        app.DISCORD.update(self.saved[0])
        transport.DISCORD_ENV = self.saved[1]
        gw.STATUS.clear()
        gw.STATUS.update(self.saved[2])
        self.ctx.__exit__(None, None, None)

    def health(self):
        state = types.SimpleNamespace(workers=[], db=self.db, channels={"line": line_chan(owner=LINE_OWNER)}, dsh=None)
        return asyncio.run(app.health(types.SimpleNamespace(app=types.SimpleNamespace(state=state))))

    def test_off_means_health_is_unchanged(self):
        body = self.health()
        self.assertNotIn("discord", body)
        self.assertEqual(body["status"], "ok")

    def test_on_shows_only_four_fields_and_never_the_token(self):
        line_care.mark(self.db, transport.DISCORD_MARK, "1")
        gw.STATUS.update(state="no_token", error="")
        body = self.health()
        self.assertEqual(body["discord"], {"enabled": True, "connected": False, "registered": False,
                                           "last_error": "no_token"})
        transport.link(self.db, LINE_OWNER, "discord", HIS_ID)
        gw.STATUS.update(state="stopped", error="LoginFailure" + "x" * 300 + TOKEN)
        with mock.patch.dict(os.environ, {"DISCORD_TOKEN": TOKEN}):
            body = self.health()
        self.assertTrue(body["discord"]["registered"])
        self.assertLessEqual(len(body["discord"]["last_error"]), 120)
        self.assertNotIn(TOKEN, json.dumps(body))
        self.assertNotIn(HIS_ID, json.dumps(body))

    def test_connected_when_the_gateway_is_up(self):
        line_care.mark(self.db, transport.DISCORD_MARK, "1")

        async def go():
            app.DISCORD["task"] = asyncio.get_running_loop().create_task(asyncio.Event().wait())
            gw.STATUS.update(state="connected", error="")
            await asyncio.sleep(0)
            state = types.SimpleNamespace(workers=[], db=self.db, channels={"line": line_chan()}, dsh=None)
            body = await app.health(types.SimpleNamespace(app=types.SimpleNamespace(state=state)))
            app.DISCORD["task"].cancel()
            return body
        body = asyncio.run(go())
        self.assertEqual(body["discord"], {"enabled": True, "connected": True, "registered": False, "last_error": ""})


class Lifespan(unittest.TestCase):
    """真的 lifespan：設定頁開著時 Gateway 起來，但不在 workers 裡（Discord 壞掉不會讓 /health 503），收尾時取消。"""

    def test_gateway_runs_beside_workers_and_stops_with_the_bridge(self):
        import test_g19_http_smoke as g19
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
                "DB_PATH": os.path.join(tmp, "bridge.sqlite3"), "LINE_MEDIA_DIR": os.path.join(tmp, "media"),
                "XL_DEFAULT_MODEL": "", "DSH_URL": "", "LINE_TOKEN": "", "LINE_SECRET": "",
                "LINE_OWNER": "", "IG_TOKEN": "", "IG_APP_SECRET": "", "LINE_PET": "0",
                "LINE_VOICE": "0",
                "DISCORD_TOKEN": TOKEN, "LINE_PAIR": CODE,
                "DISCORD_PAIR_FILE": os.path.join(tmp, "pair-code.txt")}):
            set_discord_code(CODE)
            db = app.open_db()
            line_owner_row(db)
            line_care.mark(db, transport.DISCORD_MARK, "1")
            db.close()
            saved_state, saved_discord, saved_env = dict(app.app.state._state), dict(app.DISCORD), transport.DISCORD_ENV
            transport.DISCORD_ENV = ""
            seen = {}

            async def scenario():
                with mock.patch.object(app, "setup_logging"), mock.patch.object(gw, "load", lambda: FakeDiscord):
                    async with app.app.router.lifespan_context(app.app):
                        task = app.DISCORD["task"]
                        seen["running"] = bool(task and not task.done())
                        seen["in_workers"] = task in app.app.state.workers
                        seen["channels"] = sorted(app.app.state.channels)
                        async with g19.client() as c:
                            seen["health"] = (await c.get("/health")).json()
                            seen["hook"] = (await c.post("/webhooks/discord", content=b"{}")).status_code
                        task.cancel()  # Discord 自己停了：/health 照樣 200
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                        async with g19.client() as c:
                            seen["after"] = (await c.get("/health")).status_code
                        seen["task"] = task
            try:
                asyncio.run(scenario())
            finally:
                app.app.state._state.clear()
                app.app.state._state.update(saved_state)
                app.DISCORD.clear()
                app.DISCORD.update(saved_discord)
                transport.DISCORD_ENV = saved_env
                gw.STATUS.update(state="off", error="")
        self.assertTrue(seen["running"])
        self.assertFalse(seen["in_workers"])
        self.assertEqual(seen["channels"], ["discord", "ig", "line", *(["web"] if her_name.OPEN else [])])  # 有聊天頁就多一條
        self.assertEqual(seen["health"]["discord"], {"enabled": True, "connected": False, "registered": False,
                                                     "last_error": ""})
        self.assertNotIn(TOKEN, json.dumps(seen["health"]))
        self.assertEqual(seen["hook"], 404)  # Discord 沒有 webhook：空金鑰的簽章不能拿來塞訊息
        self.assertEqual(seen["after"], 200)


class Webhook(unittest.TestCase):
    def test_discord_webhook_is_always_404(self):
        import hashlib
        import hmac
        body = json.dumps({"object": "instagram", "entry": []}).encode()
        signature = "sha256=" + hmac.digest(b"", body, hashlib.sha256).hex()  # 空金鑰誰都算得出來
        state = types.SimpleNamespace(channels={"discord": discord_chan()}, db=None)

        class Req:
            app = types.SimpleNamespace(state=state)
            headers = {"x-hub-signature-256": signature}

            async def stream(self):
                yield body
        with self.assertRaises(app.HTTPException) as caught:
            asyncio.run(app.webhook("discord", Req()))
        self.assertEqual(caught.exception.status_code, 404)


class MoodClock(unittest.TestCase):
    def test_flaky_mood_test_now_uses_a_fixed_clock(self):
        source = (HERE / "test_mood_pet_api.py").read_text(encoding="utf-8")
        block = source[source.index("def test_standby_mode_does_not_change_answer"):]
        block = block[:block.index("\n    def ", 10)]
        self.assertIn('mock.patch.object(M.time, "time"', block)


from sched_flags import setUpModule, tearDownModule  # noqa: E402,F401  # 排程模組開關跑完還原


if __name__ == "__main__":
    unittest.main()

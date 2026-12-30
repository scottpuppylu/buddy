"""Discord：#設定 置頂控制台（白名單按鈕、重啟後照樣能按）、Modal（3 秒內 type 9、送出照「等下一句」走）、
卡片 embed＋模型清單 select（≤25、分頁）、設定頁連結只用 ephemeral（flags 64）、心情和狀態卡（只放白名單欄位、
放 #設定）、「輸入中…」續打（答案送出／出錯／到上限就停、不留孤兒 task）。
全部用假 ID、httpx.MockTransport：不連 Discord、不打 Discord API。"""
import asyncio
import datetime
import json
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_routes as routes  # noqa: E402
import ui_discord  # noqa: E402
import line_menu  # noqa: E402
import ob_brain  # noqa: E402
import transport  # noqa: E402
from test_p2_discord import FakeResponse  # noqa: E402
from test_p2_finish import LINE_OWNER, line_chan  # noqa: E402
from test_p3_discord import (CHAT, GUILD, HIM, SETTINGS, STRANGER, T0, Base, SeqWire, components,  # noqa: E402
                             discord_chan, run)

ITOKEN = "interaction-token-FAKE"


def press(custom_id, *, user=HIM, channel=SETTINGS, kind=3, component=2, values=None, data=None, log=None,
          interaction_id=7001):
    body = {"custom_id": custom_id, "component_type": component} if data is None else data
    if values is not None:
        body["values"] = values
    return types.SimpleNamespace(
        id=interaction_id, token=ITOKEN, type=kind, user=types.SimpleNamespace(id=int(user), bot=False),
        channel_id=int(channel), guild_id=int(GUILD), channel=types.SimpleNamespace(id=int(channel)),
        message=types.SimpleNamespace(id=900000000000000077), data=body,
        created_at=datetime.datetime.now(datetime.timezone.utc), response=FakeResponse([] if log is None else log),
        application_id=int(APP_ID))


def callbacks(wire):
    return [c for c in wire.calls() if c[1].startswith("/interactions/")]


class P5Base(Base):
    def setUp(self):
        super().setUp()
        transport.SAY_CACHE.clear()
        transport.SAY_DB["db"] = None
        transport.TYPING_STOP.clear()
        line_menu.reset_pending()
        routes.ALERTS.clear()
        self.addCleanup(routes.ALERTS.clear)
        self.both_routes()
        transport.link(self.db, LINE_OWNER, "discord", HIM)
        self.channels = {"line": line_chan(), "discord": discord_chan()}

    def tearDown(self):
        transport.SAY_CACHE.clear()
        transport.SAY_DB["db"] = None
        transport.TYPING_STOP.clear()
        line_menu.reset_pending()
        super().tearDown()

    def gateway(self, http, **hooks):
        return gw.Gateway(self.db, self.channels, app.enqueue, http, hooks=hooks)


# ---------- 控制台 ----------

class Console(P5Base):
    def test_console_custom_ids_are_short_and_whitelisted(self):
        rows = self.tp().components(app.discord_console_buttons())
        ids = [item["custom_id"] for row in rows for item in row["components"]]
        self.assertEqual(len(ids), 9)
        for custom_id in ids:
            self.assertLessEqual(len(custom_id), 100)
            self.assertTrue(custom_id in ui_discord.CONSOLE_IDS or ui_discord.modal_action(custom_id), custom_id)
        self.assertEqual(ids[:2], ["modal:remind", "modal:remember"])
        # 不在白名單的 con: 不畫、收到也不排隊
        self.assertIsNone(transport.DiscordTransport.custom_id(transport.Button("console", "x", "con:evil")))
        self.assertIsNone(transport.DiscordTransport.resolve_custom_id("con:evil"))
        self.assertEqual(transport.DiscordTransport.resolve_custom_id("con:menu"), line_menu.MENU_PANEL)
        self.assertEqual(transport.DiscordTransport.resolve_custom_id("con:work"), line_menu.DSH_PANEL)
        for direct in ("con:mood", "con:panel", "modal:remember"):
            self.assertIsNone(transport.DiscordTransport.resolve_custom_id(direct))  # 直接回，不排隊

    def test_missing_console_is_posted_as_an_embed_and_pinned_once(self):
        routes.save_pin(self.db, LINE_OWNER, "status", SETTINGS, "900000000000000010", T0)
        routes.save_pin(self.db, LINE_OWNER, "settings", SETTINGS, "900000000000000011", T0)
        wire = SeqWire()
        run(lambda http: app.discord_refresh_pins(self.db, http, self.tp(), LINE_OWNER, now=T0 + 60), wire)
        posts = [c for c in wire.calls() if c[0] == "POST"]
        self.assertEqual(len(posts), 1)
        body = posts[0][2]
        self.assertEqual(posts[0][1], f"/channels/{SETTINGS}/messages")
        self.assertEqual(body["embeds"][0]["title"], "🎛 控制台")
        self.assertEqual(body["content"], "")
        self.assertNotIn("http", json.dumps(body, ensure_ascii=False))  # 沒有設定頁網址
        self.assertIn(("PUT", f"/channels/{SETTINGS}/pins/900000000000000001"),
                      [c[:2] for c in wire.calls()])
        self.assertEqual(routes.pin_of(self.db, LINE_OWNER, "console"), (SETTINGS, "900000000000000001"))
        self.assertIn("900000000000000001", routes.pinned_ids(self.db, LINE_OWNER))  # 清理不碰
        # 已經在：下一輪不再發
        wire = SeqWire()
        run(lambda http: app.discord_refresh_pins(self.db, http, self.tp(), LINE_OWNER, now=T0 + 120), wire)
        self.assertNotIn("POST", [c[0] for c in wire.calls()])

    def test_say_cache_survives_a_restart(self):
        transport.bind_say_cache(self.db)
        long_text = "請幫我把這一段很長很長的建議問題記下來" * 8
        model = "/model " + "vendor/" + "x" * 120
        say_key = transport.DiscordTransport.custom_id(transport.Button.say(long_text))
        cmd_key = transport.DiscordTransport.custom_id(transport.Button.command("選擇模型", model))
        self.assertTrue(say_key.startswith("say#") and cmd_key.startswith("cmd#"))
        self.assertLessEqual(max(len(say_key), len(cmd_key)), 100)
        transport.SAY_CACHE.clear()  # 重啟：記憶體那份沒了
        self.assertEqual(transport.DiscordTransport.resolve_custom_id(say_key), long_text)
        self.assertEqual(transport.DiscordTransport.resolve_custom_id(cmd_key), model)
        rows = self.db.execute("SELECT count(*) FROM discord_say_cache").fetchone()[0]
        self.assertEqual(rows, 2)

    def test_say_cache_keeps_at_most_the_cap(self):
        transport.bind_say_cache(self.db)
        with mock.patch.object(transport, "SAY_CACHE_SIZE", 3):
            for i in range(6):
                transport.cache_put(f"say#{i}", f"v{i}")
        self.assertEqual(self.db.execute("SELECT count(*) FROM discord_say_cache").fetchone()[0], 3)


# ---------- Modal ----------

class Modals(P5Base):
    def test_modal_button_answers_type_9_within_3_seconds(self):
        log, wire = [], SeqWire()

        async def go(http):
            gateway = self.gateway(http)
            started = time.monotonic()
            await gateway.on_interaction(press("modal:remember", log=log))
            return time.monotonic() - started
        elapsed = run(go, wire)
        self.assertLess(elapsed, 3)
        ((method, path, body),) = wire.calls()
        self.assertEqual((method, path), ("POST", f"/interactions/7001/{ITOKEN}/callback"))
        self.assertEqual(body["type"], 9)
        self.assertEqual(body["data"]["custom_id"], "modal:remember")
        field = body["data"]["components"][0]["components"][0]
        self.assertEqual((field["type"], field["custom_id"]), (4, ui_discord.MODAL_FIELD))
        self.assertEqual(log, [])  # 沒先 defer（defer 了就不能再跳 Modal）
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_strangers_and_unknown_modals_get_a_silent_ack(self):
        for custom_id, user in (("modal:remember", STRANGER), ("modal:evil", HIM)):
            log, wire = [], SeqWire()
            run(lambda http, c=custom_id, u=user, lg=log: self.gateway(http).on_interaction(press(c, user=u, log=lg)),
                wire)
            self.assertEqual(callbacks(wire), [])
            self.assertEqual([entry[0] for entry in log], ["defer"])

    def test_wait_for_next_sentence_buttons_become_modals(self):
        for command, action in ui_discord.MODAL_COMMANDS.items():
            self.assertEqual(transport.DiscordTransport.custom_id(transport.Button.command("x", command)),
                             "modal:" + action)
            payload = ui_discord.modal_payload(action)
            self.assertLessEqual(len(payload["data"]["title"]), 45)

    def test_submitted_modal_is_queued_and_runs_the_pending_flow(self):
        log, wire = [], SeqWire()
        data = {"custom_id": "modal:remember", "components": [
            {"type": 1, "components": [{"type": 4, "custom_id": ui_discord.MODAL_FIELD, "value": "我不吃香菜"}]}]}

        async def go(http):
            gateway = self.gateway(http)
            await gateway.on_interaction(press("", kind=5, data=data, log=log, channel=CHAT))
            for task in list(gateway.keepers):
                task.cancel()
        run(go, wire)
        self.assertEqual([entry[0] for entry in log], ["defer"])
        row = self.db.execute("SELECT rowid AS rid, * FROM jobs").fetchone()
        self.assertTrue(row["prompt"].startswith(ui_discord.MODAL_JOB))
        self.assertEqual(row["event_id"], "i7001")
        job = ui_discord.unwrap_job(row)
        self.assertEqual(job["prompt"], "我不吃香菜")
        self.assertEqual(line_menu.pop_pending("discord", LINE_OWNER), "remember")

    def test_label_shaped_submit_and_broken_jobs(self):
        data = {"components": [{"type": 18, "component": {"type": 4, "custom_id": "text", "value": "東京"}}]}
        self.assertEqual(ui_discord.modal_text(data), "東京")
        bad = {"channel": "discord", "sender": LINE_OWNER, "prompt": ui_discord.MODAL_JOB + "{not json"}
        self.assertIsNone(ui_discord.unwrap_job(bad))
        forged = {"channel": "discord", "sender": LINE_OWNER,
                  "prompt": ui_discord.modal_job("evil", "x")}
        self.assertIsNone(ui_discord.unwrap_job(forged))
        plain = {"channel": "discord", "sender": LINE_OWNER, "prompt": "嗨"}
        self.assertIs(ui_discord.unwrap_job(plain), plain)
        self.assertIsNone(ui_discord.unwrap_job(None))


# ---------- embed＋select ----------

class Cards(P5Base):
    @staticmethod
    def rows_card(n, chosen=1):
        """每一列都能按的卡（管理記憶那種）：Discord 畫成 select。"""
        rows = [{"type": "box", "layout": "vertical", "action": line_menu.postback("選這條", f"/memory item-{i:03d}"),
                 "contents": [{"type": "text", "text": ("✓ " if i == chosen else "") + f"item-{i:03d}"}]} for i in range(n)]
        return {"type": "flex", "altText": "清單", "contents": {"type": "bubble", "body": {
            "type": "box", "layout": "vertical", "contents": [{"type": "text", "text": "清單", "size": "xl", "weight": "bold"}, *rows]},
            "footer": {"type": "box", "layout": "horizontal", "contents": [
                {"type": "button", "action": line_menu.postback("下一頁", "/memory list 2")}]}}}

    def test_brain_card_is_buttons_on_discord(self):
        """模型卡在 Discord 是按鈕，三個模型、三個程度都在，每列最多 5 顆。"""
        ((payload, _files),) = self.tp().messages(line_menu.brain_card(ob_brain.panel_state({"deepseek": False})), "t")
        self.assertTrue(all(len(row["components"]) <= 5 for row in payload["components"]))
        labels = [item.get("label") for row in payload["components"] for item in row["components"]]
        for label in ("✓ Claude Haiku 5.5", "Claude Sonnet 5.6", "DeepSeek V4.1 Flash（要先存金鑰）",
                      "思考低", "思考中", "✓ 思考高", "工作模式"):
            self.assertIn(label, labels)

    def test_clickable_rows_are_a_select_with_at_most_25_options(self):
        card = self.rows_card(25)
        ((payload, _files),) = self.tp().messages(card, "t")
        selects = [item for row in payload["components"] for item in row["components"] if item["type"] == 3]
        self.assertEqual(len(selects), 1)
        self.assertEqual(len(selects[0]["options"]), 25)
        self.assertLessEqual(len(payload["components"]), 5)
        self.assertTrue(all(len(item["components"]) <= 5 for item in payload["components"]))
        chosen = [o for o in selects[0]["options"] if o.get("default")]
        self.assertEqual([o["label"] for o in chosen], ["item-001"])
        self.assertTrue(all(len(o["value"]) <= 100 and len(o["label"]) <= 100 for o in selects[0]["options"]))
        labels = [item.get("label") for row in payload["components"] for item in row["components"]]
        self.assertIn("下一頁", labels)  # 超過 25 個：分頁按鈕
        self.assertEqual(payload["embeds"][0]["title"], "清單")
        self.assertTrue(ui_discord.fits(payload["embeds"][0]))

    def test_many_options_split_into_selects_of_25(self):
        options = [transport.Button.command(f"m{i}", f"/model m{i}") for i in range(60)]
        rows = transport.DiscordTransport.select_rows(options)
        self.assertEqual([len(r["components"][0]["options"]) for r in rows], [25, 25, 10])
        self.assertEqual([r["components"][0]["custom_id"] for r in rows], ["pick:0", "pick:1", "pick:2"])

    def test_choosing_from_the_select_queues_the_model_command(self):
        value = transport.DiscordTransport.custom_id(transport.Button.command("x", "/model vendor/model-007"))
        event = gw.interaction_event(press("pick:0", component=3, values=[value], channel=SETTINGS))
        self.assertEqual(event[2], "/model vendor/model-007")
        # 偽造的選項值：白名單照樣擋
        self.assertIsNone(gw.interaction_event(press("pick:0", component=3, values=["buddy:/evil"])))
        self.assertIsNone(gw.interaction_event(press("other", component=3, values=[value])))

    def test_pressed_select_is_not_given_a_style(self):
        rows = transport.DiscordTransport.select_rows([transport.Button.command("a", "/model a")])
        out = transport.disabled_rows(rows, "pick:0")
        self.assertNotIn("style", out[0]["components"][0])


# ---------- 設定頁連結（ephemeral） ----------

APP_ID = "766666666666666666"
LINK = "https://abc.trycloudflare.com/panel#k=PANELKEY"


def edits(wire):
    return [c for c in wire.calls() if c[0] == "PATCH"]


class PanelLink(P5Base):
    """連線按了才開。開得快直接給；要等的先回「正在開」，好了改同一則。都只有他看得到。"""

    def press_panel(self, answer, wire, *, wait=0.05, presses=1):
        async def go(http):
            gateway = self.gateway(http, panel_url=answer)
            await asyncio.gather(*(gateway.on_interaction(press("con:panel")) for _ in range(presses)))
        with mock.patch.object(gw, "PANEL_WAIT", wait):
            run(go, wire)

    def test_panel_link_is_ephemeral(self):
        wire = SeqWire()
        self.press_panel(mock.AsyncMock(return_value=LINK), wire)
        ((_m, _p, body),) = callbacks(wire)
        self.assertEqual((body["type"], body["data"]["flags"]), (4, 64))
        self.assertEqual(components(body["data"])[0]["url"], LINK)
        self.assertIn("30 分鐘沒用會自己關", body["data"]["content"])
        self.assertEqual(len(wire.calls()), 1)  # 沒有別的訊息、不發公開訊息

    def slow(self, url):
        async def answer(_db, _principal):
            await asyncio.sleep(0.2)
            return url
        return answer

    def test_slow_one_says_opening_then_the_same_message_becomes_the_link(self):
        wire = SeqWire()
        with self.assertNoLogs(level="WARNING"):
            self.press_panel(self.slow(LINK), wire)
        ((_m, _p, first),) = callbacks(wire)
        self.assertEqual((first["data"]["flags"], first["data"]["content"]), (64, ui_discord.PANEL_OPENING))
        ((_m, path, body),) = edits(wire)
        self.assertRegex(path, rf"^/webhooks/{APP_ID}/[^/]+/messages/@original$")
        self.assertEqual(components(body)[0]["url"], LINK)
        self.assertNotIn(LINK, body["content"])  # 鑰匙只在按鈕裡
        self.assertEqual(len(wire.calls()), 2)

    def test_cannot_open_says_so_and_what_to_do(self):
        for answer, slow in ((mock.AsyncMock(return_value=None), False), (self.slow(None), True),
                             (mock.AsyncMock(side_effect=OSError("no")), False)):
            wire = SeqWire()
            self.press_panel(answer, wire)
            data = edits(wire)[0][2] if slow else callbacks(wire)[0][2]["data"]
            self.assertEqual((data["content"], data.get("components") or []), (ui_discord.PANEL_NONE, []))
        self.assertIn("再按一次", ui_discord.PANEL_NONE)
        self.assertIn("桌寵", ui_discord.PANEL_NONE)

    def test_link_edit_is_tried_again_once(self):
        tried = []

        def route(request):
            if request.method == "PATCH":
                tried.append(1)
                return httpx.Response(500, json={}) if len(tried) == 1 else None
            return None
        self.press_panel(self.slow(LINK), SeqWire(route=route))
        self.assertEqual(len(tried), 2)

    def test_stranger_gets_nothing(self):
        log, wire = [], SeqWire()
        run(lambda http: self.gateway(http, panel_url=mock.AsyncMock(return_value="https://x")).on_interaction(
            press("con:panel", user=STRANGER, log=log)), wire)
        self.assertEqual(wire.calls(), [])
        self.assertEqual([entry[0] for entry in log], ["defer"])


# ---------- 心情和狀態卡 ----------

INNER = "其實我有點想他但不想說"
VIEW = {
    "mood": {"emoji": "🙂", "headline": "開心", "level_text": "有一點", "since": "2 小時", "fades": "晚上回平常",
             "reason": INNER, "inner": INNER},
    "lights": [{"name": "LINE", "level": "ok", "text": "正常"}, {"name": "花費", "level": "warn", "text": "快到上限"}],
    "facts": [["你現在", "在用電腦"]],
    "timeline": [{"text": INNER}, {"text": "主動訊息原句：想你了"}],
    "spend": {"detail": "Claude $12.34"},
    "checked": "11/28 09:30",
}


class StatusCard(P5Base):
    def press_mood(self, channel):
        wire, log = SeqWire(), []
        run(lambda http: self.gateway(http, status=lambda db, p: VIEW).on_interaction(
            press("con:mood", channel=channel, log=log)), wire)
        return wire, log

    def test_card_goes_to_settings_without_inner_text(self):
        wire, log = self.press_mood(SETTINGS)
        self.assertEqual([entry[0] for entry in log], ["defer"])
        ((method, path, body),) = [c for c in wire.calls() if c[1].startswith("/channels/")]
        self.assertEqual((method, path), ("POST", f"/channels/{SETTINGS}/messages"))
        text = json.dumps(body, ensure_ascii=False)
        for secret in (INNER, "想你了", "$12.34"):
            self.assertNotIn(secret, text)
        self.assertIn("開心", text)
        self.assertIn("快到上限", text)
        self.assertTrue(ui_discord.fits(body["embeds"][0]))
        rows = [tuple(r) for r in self.db.execute("SELECT channel_id, tier FROM discord_cleanup")]
        self.assertEqual(rows, [(SETTINGS, "notice")])

    def test_pressed_in_chat_only_gets_one_ephemeral_line(self):
        wire, _log = self.press_mood(CHAT)
        ((_m, _p, reply),) = callbacks(wire)
        self.assertEqual((reply["type"], reply["data"]["flags"], reply["data"]["content"]),
                         (4, 64, ui_discord.STATUS_MOVED))
        posted = [c for c in wire.calls() if c[1].startswith("/channels/")]
        self.assertEqual([c[1] for c in posted], [f"/channels/{SETTINGS}/messages"])  # #夥伴 什麼都不發
        self.assertNotIn(INNER, json.dumps(wire.calls(), ensure_ascii=False))

    # 再按一次是原地更新同一張，不是又發一張；被刪了才重發；被拒（403）要提醒
    def mood_calls(self, wire):
        return [c[:2] for c in wire.calls() if c[1].startswith("/channels/")]

    def test_pressing_again_edits_the_same_card(self):
        first, _log = self.press_mood(SETTINGS)
        self.assertEqual(self.mood_calls(first), [("POST", f"/channels/{SETTINGS}/messages")])
        second, _log = self.press_mood(CHAT)
        third, _log = self.press_mood(SETTINGS)
        for wire in (second, third):
            self.assertEqual(self.mood_calls(wire), [("PATCH", f"/channels/{SETTINGS}/messages/900000000000000001")])
            self.assertIn("開心", json.dumps(wire.calls()[-1][2], ensure_ascii=False))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM discord_cleanup").fetchone()[0], 1)

    def test_deleted_card_is_posted_again(self):
        self.press_mood(SETTINGS)
        wire, log = SeqWire(lambda r: httpx.Response(404) if r.method == "PATCH" else None, start=900000000000000010), []
        run(lambda http: self.gateway(http, status=lambda db, p: VIEW).on_interaction(
            press("con:mood", channel=SETTINGS, log=log)), wire)
        self.assertEqual(self.mood_calls(wire), [("PATCH", f"/channels/{SETTINGS}/messages/900000000000000001"),
                                                 ("POST", f"/channels/{SETTINGS}/messages")])
        wire, _log = self.press_mood(SETTINGS)
        self.assertEqual(self.mood_calls(wire), [("PATCH", f"/channels/{SETTINGS}/messages/900000000000000011")])

    def test_rejected_card_is_alerted_not_silent(self):
        self.press_mood(SETTINGS)
        wire, log = SeqWire(lambda r: httpx.Response(403, json={"code": 50013}) if r.method == "PATCH" else None), []
        with self.assertLogs("buddy.discord", "WARNING") as logs:
            run(lambda http: self.gateway(http, status=lambda db, p: VIEW).on_interaction(
                press("con:mood", channel=SETTINGS, log=log)), wire)
        self.assertTrue(any("403" in line for line in logs.output))
        self.assertIn("card_rejected", routes.alerts())
        self.press_mood(SETTINGS)  # 恢復了就不再掛警示
        self.assertNotIn("card_rejected", routes.alerts())


# ---------- 續打「輸入中…」 ----------

class TypingKeeper(P5Base):
    def typing_calls(self, wire):
        return sum(1 for c in wire.calls() if c[1].endswith("/typing"))

    def start(self, http, every=0.02, longest=5.0):
        gateway = self.gateway(http)
        gateway.typing_floor = 0.001
        gateway.typing_plan = lambda principal: (every, longest)
        self.assertTrue(gateway.accept(("m6001", HIM, "嗨", CHAT, int(time.time() * 1000))))
        return gateway

    def test_default_plan_is_8_seconds_for_15_minutes(self):
        self.assertEqual(routes.typing_plan(self.db, LINE_OWNER), (8.0, 900.0))
        routes.set_setting(self.db, LINE_OWNER, "discord_typing_every", "5")
        self.assertEqual(routes.typing_plan(self.db, LINE_OWNER)[0], 5.0)
        self.assertIn("discord_typing_max", routes.panel_settings(self.db, LINE_OWNER)["choices"])

    def test_stops_when_the_answer_is_sent(self):
        wire = SeqWire()

        async def go(http):
            gateway = self.start(http)
            await asyncio.sleep(0.15)
            before = self.typing_calls(wire)
            self.assertTrue(transport.typing_stop("m6001"))
            await asyncio.sleep(0.1)
            return gateway, before
        gateway, before = run(go, wire)
        self.assertGreaterEqual(before, 3)
        self.assertEqual(self.typing_calls(wire), before)
        self.assertEqual(gateway.keepers, set())
        self.assertEqual(transport.TYPING_STOP, {})

    def test_stops_when_the_job_fails(self):
        wire = SeqWire()

        async def go(http):
            gateway = self.start(http)
            await asyncio.sleep(0.08)
            with self.db:
                self.db.execute("UPDATE jobs SET status='failed' WHERE event_id='m6001'")
            await asyncio.sleep(0.08)
            count = self.typing_calls(wire)
            await asyncio.sleep(0.1)
            return gateway, count
        gateway, count = run(go, wire)
        self.assertEqual(self.typing_calls(wire), count)
        self.assertEqual(gateway.keepers, set())
        self.assertEqual(transport.TYPING_STOP, {})

    def test_stops_at_the_cap(self):
        wire = SeqWire()

        async def go(http):
            gateway = self.start(http, every=0.02, longest=0.1)
            await asyncio.sleep(0.3)
            return gateway
        gateway = run(go, wire)
        self.assertLessEqual(self.typing_calls(wire), 7)
        self.assertEqual(gateway.keepers, set())
        self.assertEqual(transport.TYPING_STOP, {})

    def test_zero_minutes_types_once(self):
        wire = SeqWire()

        async def go(http):
            gateway = self.start(http, longest=0)
            await asyncio.gather(*gateway.background)
            await asyncio.sleep(0.05)
            return gateway
        gateway = run(go, wire)
        self.assertEqual(self.typing_calls(wire), 1)
        self.assertEqual(gateway.keepers, set())
        self.assertEqual(transport.TYPING_STOP, {})

    def test_supervise_cancels_keepers(self):
        wire = SeqWire()

        class Client:
            async def start(self, token):
                await asyncio.sleep(0.05)
                raise RuntimeError("stopped")

            async def close(self):
                return None

        async def go(http):
            gateway = self.start(http, every=0.02, longest=60)
            await asyncio.sleep(0.03)
            self.assertTrue(gateway.keepers)
            with mock.patch.object(gw, "cleaner", lambda g: asyncio.sleep(3600)):
                await gw.supervise(Client(), "tok", gateway)
            return gateway
        gateway = run(go, wire)
        self.assertEqual(gateway.keepers, set())
        self.assertEqual(transport.TYPING_STOP, {})

    def test_deliver_stops_typing_before_sending(self):
        seen = []

        async def fake(*args, **kwargs):
            seen.append(dict(transport.TYPING_STOP))
            return "done"
        stop = transport.typing_watch("m6002")
        job = {"event_id": "m6002", "sender": LINE_OWNER, "prompt": "嗨", "reply": CHAT}
        with mock.patch.object(app, "deliver_discord", fake):
            self.assertEqual(asyncio.run(app.deliver(self.db, None, discord_chan(), job, "嗨", "t", None, "done")),
                             "done")
        self.assertTrue(stop.is_set())
        self.assertEqual(seen, [{}])

    def test_line_deliver_never_touches_typing(self):
        stop = transport.typing_watch("m6003")
        with mock.patch.object(app, "deliver_discord", side_effect=AssertionError):
            try:
                asyncio.run(app.deliver(self.db, None, line_chan(), {"event_id": "m6003", "sender": LINE_OWNER,
                                                                    "prompt": "嗨", "reply": ""}, "嗨", "t", None,
                                        "done"))
            except Exception:  # noqa: BLE001 - LINE 這條路在這裡沒有真的 http；只看有沒有碰到 typing
                pass
        self.assertFalse(stop.is_set())


if __name__ == "__main__":
    unittest.main()

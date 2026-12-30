"""Discord：能力宣告、home_key、頻道分工（#夥伴／#設定）與退回、卡片轉文字加按鈕、停用舊按鈕、
「處理中…」改成答案、#設定 清理（短回覆 10 分鐘、通知 3 天、重複合併、/pair 立刻刪、釘選不碰）、
按鈕配對（nonce、5 分鐘、只能按一次、頻道／伺服器要對）、設定頁的 Discord 卡、Discord 請求快照。
全部用假 ID、假的 discord 模組、httpx.MockTransport：不連 Discord、不打 Discord API。"""
import asyncio
import datetime
import json
import os
import sys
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
import discord_routes as routes  # noqa: E402
import her_name  # noqa: E402
import line_menu  # noqa: E402
import line_schedule  # noqa: E402
import line_web_panel  # noqa: E402
import transport  # noqa: E402
from test_p2_discord import FakeDiscord, FakeResponse  # noqa: E402
from test_p2_finish import LINE_OWNER, TempDb, line_chan, line_owner_row  # noqa: E402

# 假 ID（17～20 位數字）：真的頻道、伺服器 ID 只放正式 DB，程式和測試都不寫
CHAT = "111111111111111111"
SETTINGS = "222222222222222222"
GUILD = "333333333333333333"
HIM = "444444444444444444"
STRANGER = "555555555555555555"
OTHER = "666666666666666666"
TOKEN = "tok-discord-p3-SECRET-0123456789"
API = "/api/v10"
FIXTURE = HERE / "fixtures" / "discord_wire.json"
FIXED_NOW = datetime.datetime(2026, 11, 28, 9, 30, tzinfo=routes.TAIPEI)
T0 = 1_800_000_000.0


def discord_chan(owner=LINE_OWNER):
    return app.Channel("discord", "", TOKEN, owner, "")


class SeqWire:
    """假 Discord REST：POST 回遞增的訊息 ID、PATCH 回原 ID、PUT／DELETE 回 204、GET 頻道回假伺服器 ID。
    route(request) 回 Response 就用它（測錯誤碼用）。"""

    def __init__(self, route=None, start=900000000000000000):
        self.requests, self.route, self.next = [], route, start

    def handler(self, request):
        self.requests.append(request)
        if self.route is not None:
            response = self.route(request)
            if response is not None:
                return response
        if request.method in ("PUT", "DELETE"):
            return httpx.Response(204)
        if request.method == "GET":
            if request.url.path.endswith("/pins"):
                return httpx.Response(200, json=[])
            if "/guilds/" in request.url.path:
                return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[-1], "owner_id": HIM})
            return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[-1], "guild_id": GUILD})
        if request.method == "PATCH":
            return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[-1]})
        self.next += 1
        return httpx.Response(200, json={"id": str(self.next)})

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def calls(self):
        out = []
        for request in self.requests:
            if request.headers.get("content-type", "").startswith("multipart/"):
                body = multipart_view(request)
            else:
                try:
                    body = json.loads(request.content) if request.content else None
                except ValueError:
                    body = "<unknown>"
            out.append((request.method, request.url.path.removeprefix(API), body))
        return out


def multipart_view(request):
    """multipart 請求（上傳附件）→ {"payload_json": …, "files": [[欄位, 檔名, content-type, bytes 數, sha256 前 12 碼]]}。"""
    import hashlib  # noqa: PLC0415
    import re  # noqa: PLC0415
    boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
    view = {"payload_json": None, "files": []}
    for part in request.content.split(b"--" + boundary)[1:-1]:
        head, _, data = part[2:-2].partition(b"\r\n\r\n")
        head = head.decode("utf-8")
        field = re.search(r'name="([^"]*)"', head).group(1)
        if field == "payload_json":
            view["payload_json"] = json.loads(data)
            continue
        filename = re.search(r'filename="([^"]*)"', head).group(1)
        ctype = re.search(r"Content-Type: (\S+)", head, re.I).group(1)
        view["files"].append([field, filename, ctype, len(data), hashlib.sha256(data).hexdigest()[:12]])
    return view


async def no_wait(_self, _seconds):
    return None


def run(coro_factory, wire):
    async def go():
        async with wire.client() as http:
            return await coro_factory(http)
    with mock.patch.object(transport.DiscordTransport, "sleep", no_wait):
        return asyncio.run(go())


def job(prompt="你好", reply=CHAT, event_id="m5001", sender=LINE_OWNER):
    return {"event_id": event_id, "sender": sender, "prompt": prompt, "reply": reply, "received_at": 0, "sent_at": 0}


def components(body):
    return [item for row in (body or {}).get("components") or () for item in row["components"]]


class Base(unittest.TestCase):
    def setUp(self):
        transport.forget_sent()
        self.ctx = TempDb()
        self.db = self.ctx.__enter__()
        line_owner_row(self.db)
        self.channel = discord_chan()
        gw.STATUS.update(state="connected", error="")
        clock = mock.patch.object(line_schedule, "now_taipei", lambda: FIXED_NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def tearDown(self):
        gw.STATUS.update(state="off", error="")
        transport.forget_sent()
        self.ctx.__exit__(None, None, None)

    def tp(self):
        return transport.DiscordTransport(self.channel)

    def both_routes(self, guild=GUILD):
        self.assertEqual(routes.set_route(self.db, LINE_OWNER, "chat", CHAT, guild), "")
        self.assertEqual(routes.set_route(self.db, LINE_OWNER, "settings", SETTINGS, guild), "")

# ---------- 能力宣告、home_key ----------


class Capabilities(unittest.TestCase):
    def test_line_keeps_its_old_shape_and_discord_declares_what_it_can(self):
        self.assertEqual(transport.caps("line"), transport.Caps(controls=True))
        self.assertEqual(transport.caps("discord"),
                         transport.Caps(controls=True, cards=False, edit=True, home="line", routes=True, brain=True))
        self.assertEqual(transport.caps("ig"), transport.Caps())
        self.assertEqual(transport.caps("whatever"), transport.Caps())

    def test_home_key_maps_discord_to_the_line_copy(self):
        self.assertEqual(app.home(discord_chan()), "line")
        self.assertEqual(app.home(line_chan()), "line")
        self.assertEqual(app.home("ig"), "ig")
        self.assertTrue(app.has_controls(discord_chan()))
        self.assertFalse(app.has_controls("ig"))

    def test_fast_lane_covers_the_channels_with_controls_only(self):
        self.assertEqual(app.CONTROL_CHANNELS, ("line", "discord", "app", "web"))  # 手機 App 也是操作頻道；電腦上的聊天頁也是
        self.assertEqual(app.FAST_JOB, "channel IN ('line', 'discord', 'app', 'web') AND line_fast(prompt)")

# ---------- 卡片 → 文字加按鈕、文案 ----------


class Cards(unittest.TestCase):
    def test_main_menu_becomes_text_plus_whitelisted_buttons(self):
        text, buttons = transport.card_parts(line_menu.main_menu_card())
        self.assertTrue(text.startswith(her_name.HER + "的全部功能"))
        values = [b.value for b in buttons]
        self.assertIn("/models", values)
        self.assertEqual(len(values), len(set(values)))
        self.assertTrue(all(b.kind == "command" for b in buttons))

    def test_text_with_quick_reply_keeps_text_and_dedupes_buttons(self):
        action = line_menu.postback("看結果", line_menu.RESULT_COMMAND)
        message = {"type": "text", "text": "還在跑", "pinnedQuickReply": {"type": "action", "action": action},
                   "quickReply": {"items": [{"type": "action", "action": action}]}}
        text, buttons = transport.card_parts(message)
        self.assertEqual((text, [b.value for b in buttons]), ("還在跑", [line_menu.RESULT_COMMAND]))
        self.assertEqual(transport.card_parts("純文字"), ("純文字", []))

    def test_card_buttons_go_into_components_first(self):
        tp = transport.DiscordTransport(discord_chan())
        parts = tp.messages(line_menu.main_menu_card(), routes.TITLE, buttons=[transport.Button.say("再說一次")])
        labels = [item["label"] for item in components(parts[-1][0])]
        self.assertEqual(labels[0], "⏰ 提醒")
        self.assertEqual(labels[-1], "再說一次")
        self.assertLessEqual(len(labels), 25)

    def test_copy_strips_line_wording_and_command_hints(self):
        self.assertEqual(routes.copy("傳 /models 查看清單，或傳 /model - 恢復預設。"), "按 #設定 的「她的大腦」。")
        self.assertEqual(routes.copy("請傳 /deep 開深度研究。"), "按 #設定 的按鈕。")
        self.assertEqual(routes.copy("點「☰ 功能」看看"), "點#設定 的按鈕看看")
        same = app.Suggested("沒有 LINE 字眼")
        self.assertIs(routes.copy(same), same)

    def test_copy_only_touches_real_line_menu_command_names(self):
        # 路徑、副檔名、不存在的指令一字不改
        for text in ("打 /usr/bin/python3 試試", "傳 /models.json 給我", "傳 /model-x 看看", "請傳 /remind 明天 9 點",
                     "輸入 /menu/more", "傳 /deep_dive"):
            self.assertEqual(routes.copy(text), text)
        names = routes.command_names()
        self.assertIn("/models", names)
        self.assertIn("/deep", names)
        self.assertNotIn("/remind", names)
        self.assertEqual(names, sorted(names, key=lambda n: (-len(n), n)))  # 長的先比，/models 不會被 /model 吃掉
        self.assertEqual(routes.copy("傳 /help"), "按 #設定 的按鈕")

    def test_copy_keeps_the_subclass_and_its_buttons(self):
        answer = app.Suggested("從「☰ 功能」打開")
        answer.suggestions = ["下一步"]
        out = routes.copy(answer)
        self.assertEqual((str(out), type(out), out.suggestions), ("從#設定 的按鈕打開", app.Suggested, ["下一步"]))

    def test_help_points_to_buttons_not_commands(self):
        text = routes.help_text()
        self.assertIn("#設定 的按鈕", text)
        for line_only in ("☰ 功能", "聊天室下方的選單", "LINE 每月的推播額度", "傳 /", "原本的指令"):
            self.assertNotIn(line_only, text)

# ---------- 頻道分工 ----------


class Routing(Base):
    def test_chat_stays_in_origin_settings_go_to_settings_channel(self):
        self.both_routes()
        self.assertEqual(routes.route_for(self.db, LINE_OWNER, "chat", OTHER), (OTHER, False))
        self.assertEqual(routes.route_for(self.db, LINE_OWNER, "settings", CHAT), (SETTINGS, False))
        self.assertEqual(routes.route_for(self.db, LINE_OWNER, "notice", CHAT), (SETTINGS, False))

    def test_without_settings_channel_falls_back_to_origin(self):
        # 卡片和 notice 一樣退回原頻道（不再先退 #夥伴）
        routes.set_route(self.db, LINE_OWNER, "chat", CHAT)
        self.assertEqual(routes.route_for(self.db, LINE_OWNER, "settings", OTHER), (OTHER, True))
        self.assertEqual(routes.route_for(self.db, LINE_OWNER, "notice", OTHER), (OTHER, True))
        routes.remove_route(self.db, LINE_OWNER, "chat")
        self.assertEqual(routes.route_for(self.db, LINE_OWNER, "notice", OTHER), (OTHER, True))

    def test_jump_link_needs_a_known_guild(self):
        routes.set_route(self.db, LINE_OWNER, "settings", SETTINGS)
        self.assertEqual(routes.jump_link(self.db, LINE_OWNER, SETTINGS, "900"), "")
        routes.learn_guild(self.db, LINE_OWNER, OTHER, GUILD)  # 沒登記的頻道不記
        self.assertEqual(routes.routes(self.db, LINE_OWNER)["settings"]["guild_id"], "")
        routes.learn_guild(self.db, LINE_OWNER, SETTINGS, GUILD)
        self.assertEqual(routes.jump_link(self.db, LINE_OWNER, SETTINGS, "900"),
                         f"https://discord.com/channels/{GUILD}/{SETTINGS}/900")

# ---------- 舊按鈕、泡泡、長 custom_id ----------


class EditsAndButtons(Base):
    def send(self, http, body, *, buttons=(), edit=None, reply=CHAT):
        return self.tp().send(http, job(reply=reply), body, routes.TITLE, buttons=buttons, edit=edit)

    def test_b7_interim_message_is_edited_into_the_answer(self):
        wire = SeqWire()
        sent = run(lambda http: self.send(http, "答案", edit="900000000000000007"), wire)
        ((method, path, body),) = wire.calls()
        self.assertEqual((method, path, body["content"]), ("PATCH", f"/channels/{CHAT}/messages/900000000000000007",
                                                           "答案"))
        self.assertEqual((bool(sent), sent.ids), (True, ["900000000000000007"]))

    def test_b7_edit_rejected_posts_instead(self):
        wire = SeqWire(lambda r: httpx.Response(404) if r.method == "PATCH" else None)
        sent = run(lambda http: self.send(http, "答案", edit="900000000000000007"), wire)
        self.assertEqual([c[0] for c in wire.calls()], ["PATCH", "POST"])
        self.assertEqual(sent.ids, ["900000000000000001"])

    def test_s3_next_chat_message_disables_the_previous_buttons(self):
        wire = SeqWire()

        async def go(http):
            await self.send(http, "第一則", buttons=[transport.Button.say("再說一次")])
            await self.send(http, "第二則", buttons=[transport.Button.say("下一步")])
        run(go, wire)
        calls = wire.calls()
        self.assertEqual([c[:2] for c in calls], [
            ("POST", f"/channels/{CHAT}/messages"), ("POST", f"/channels/{CHAT}/messages"),
            ("PATCH", f"/channels/{CHAT}/messages/900000000000000001")])
        self.assertTrue(all(item["disabled"] for item in components(calls[2][2])))

    def test_s3_cards_and_other_channels_are_left_alone(self):
        wire = SeqWire()

        async def go(http):
            await self.send(http, line_menu.main_menu_card())
            await self.send(http, "聊天", buttons=[transport.Button.say("好")])
            await self.send(http, "別的頻道", buttons=[transport.Button.say("好")], reply=OTHER)
        run(go, wire)
        self.assertEqual([c[0] for c in wire.calls()], ["POST", "POST", "POST"])

    def test_s4_pressed_button_turns_green_chat_rest_disabled_card_rest_kept(self):
        wire = SeqWire()

        async def go(http):
            tp = self.tp()
            await self.send(http, "聊天", buttons=[transport.Button.say("甲"), transport.Button.say("乙")])
            await self.send(http, line_menu.main_menu_card(), reply=SETTINGS)
            chat = await tp.mark_pressed(http, CHAT, "900000000000000001", "say:甲")
            card_id = components(wire.calls()[1][2])[0]["custom_id"]
            card = await tp.mark_pressed(http, SETTINGS, "900000000000000002", card_id)
            again = await tp.mark_pressed(http, CHAT, "900000000000000001", "say:乙")  # 用掉了：不再動
            unknown = await tp.mark_pressed(http, CHAT, "123456789012345678", "say:甲")
            return chat, card, again, unknown
        self.assertEqual(run(go, wire), (True, True, False, False))
        chat_rows, card_rows = components(wire.calls()[2][2]), components(wire.calls()[3][2])
        self.assertEqual([(i.get("style"), i.get("disabled")) for i in chat_rows], [(3, True), (2, True)])
        self.assertEqual(card_rows[0]["style"], 3)
        self.assertFalse(any(i.get("disabled") for i in card_rows))
        self.assertEqual(len(wire.calls()), 4)

    def test_bubbles_are_one_message_each(self):
        wire = SeqWire()
        run(lambda http: self.send(http, transport.Bubbles(["第一段", "第二段", "第三段"])), wire)
        self.assertEqual([c[2]["content"] for c in wire.calls()], ["第一段", "第二段", "第三段"])

    def test_long_whitelisted_postback_gets_a_short_cmd_key(self):
        model = "/model " + "very-long-model-id/" * 6
        data = line_menu.POSTBACK_PREFIX + model
        tp = self.tp()
        key = tp.custom_id(transport.Button.command("長模型", model))
        self.assertTrue(key.startswith("cmd#") and len(key) <= 100, key)
        self.assertEqual(tp.resolve_custom_id(key), model)
        self.assertIsNone(tp.custom_id(transport.Button.command("不在白名單", "/rm -rf " + "x" * 120)))
        self.assertIsNone(tp.resolve_custom_id("cmd#" + "0" * 32))
        self.assertGreater(len(data), 100)

# ---------- #設定 清理 ----------


class Cleanup(Base):
    def setUp(self):
        super().setUp()
        self.both_routes()

    def test_tiers_short_ten_minutes_notice_three_days(self):
        routes.record(self.db, SETTINGS, "900000000000000001", "short", T0)
        routes.record(self.db, SETTINGS, "900000000000000002", "notice", T0)
        self.assertEqual(routes.due(self.db, LINE_OWNER, T0 + 9 * 60), [])
        self.assertEqual(routes.due(self.db, LINE_OWNER, T0 + 10 * 60), [(SETTINGS, "900000000000000001")])
        self.assertEqual(sorted(routes.due(self.db, LINE_OWNER, T0 + 3 * 86400)),
                         [(SETTINGS, "900000000000000001"), (SETTINGS, "900000000000000002")])

    def test_zero_means_never_and_bad_values_are_refused(self):
        self.assertIn("不認得", routes.set_setting(self.db, LINE_OWNER, "discord_short_minutes", "11"))
        self.assertEqual(routes.set_setting(self.db, LINE_OWNER, "discord_short_minutes", "0"),
                         "#設定 短回覆保留分鐘：0。")
        routes.set_setting(self.db, LINE_OWNER, "discord_notice_days", "0")
        routes.record(self.db, SETTINGS, "900000000000000001", "short", T0)
        routes.record(self.db, SETTINGS, "900000000000000002", "notice", T0)
        self.assertEqual(routes.due(self.db, LINE_OWNER, T0 + 365 * 86400), [])
        self.assertEqual(routes.panel_settings(self.db, LINE_OWNER)["discord_short_minutes"], "0")

    def test_pins_and_other_channels_and_unrecorded_messages_are_never_touched(self):
        routes.save_pin(self.db, LINE_OWNER, "status", SETTINGS, "900000000000000001", T0)
        routes.record(self.db, SETTINGS, "900000000000000001", "short", T0)
        routes.record(self.db, CHAT, "900000000000000003", "short", T0)
        routes.record(self.db, SETTINGS, "not-a-number", "short", T0)
        self.assertEqual(routes.due(self.db, LINE_OWNER, T0 + 86400 * 30), [])

    def test_cleanup_deletes_and_forgets_404_drops_record_500_keeps_it(self):
        for n in (1, 2, 3):
            routes.record(self.db, SETTINGS, f"90000000000000000{n}", "short", T0)

        def route(request):
            if request.url.path.endswith("2"):
                return httpx.Response(404)
            if request.url.path.endswith("3"):
                return httpx.Response(500)
            return None
        wire = SeqWire(route)
        removed = run(lambda http: routes.cleanup(self.db, http, self.tp(), LINE_OWNER, T0 + 3600), wire)
        self.assertEqual(removed, 2)
        # 每輪先讀一次 #設定 的釘選，再刪
        self.assertEqual([c[:2] for c in wire.calls()][0], ("GET", f"/channels/{SETTINGS}/pins"))
        self.assertEqual({c[0] for c in wire.calls()[1:]}, {"DELETE"})
        self.assertEqual(routes.due(self.db, LINE_OWNER, T0 + 3600), [(SETTINGS, "900000000000000003")])

    def test_cleanup_skips_messages_the_owner_pinned_by_hand(self):
        for n in (1, 2):
            routes.record(self.db, SETTINGS, f"90000000000000000{n}", "short", T0)

        def route(request):
            if request.method == "GET" and request.url.path.endswith("/pins"):
                return httpx.Response(200, json=[{"id": "900000000000000002"}])
            return None
        wire = SeqWire(route)
        removed = run(lambda http: routes.cleanup(self.db, http, self.tp(), LINE_OWNER, T0 + 3600), wire)
        self.assertEqual(removed, 1)
        self.assertEqual([c[:2] for c in wire.calls()], [("GET", f"/channels/{SETTINGS}/pins"),
                                                         ("DELETE", f"/channels/{SETTINGS}/messages/900000000000000001")])
        self.assertEqual(routes.due(self.db, LINE_OWNER, T0 + 3600), [(SETTINGS, "900000000000000002")])  # 紀錄留著

    def test_cleanup_reads_the_new_pins_shape_too(self):
        routes.record(self.db, SETTINGS, "900000000000000001", "short", T0)
        shape = {"items": [{"pinned_at": "x", "message": {"id": "900000000000000001"}}], "has_more": False}
        wire = SeqWire(lambda r: httpx.Response(200, json=shape) if r.method == "GET" else None)
        self.assertEqual(run(lambda http: routes.cleanup(self.db, http, self.tp(), LINE_OWNER, T0 + 3600), wire), 0)
        self.assertEqual([c[0] for c in wire.calls()], ["GET"])

    def test_cleanup_skips_the_whole_round_when_pins_cannot_be_read(self):
        routes.record(self.db, SETTINGS, "900000000000000001", "short", T0)
        for answer in (lambda r: httpx.Response(403), lambda r: httpx.Response(200, json={"oops": 1}),
                       lambda r: httpx.Response(200, json={"items": [], "has_more": True}),
                       lambda r: httpx.Response(200, text="not json"),
                       lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("x"))):
            wire = SeqWire(lambda r, answer=answer: answer(r) if r.method == "GET" else None)
            self.assertEqual(run(lambda http: routes.cleanup(self.db, http, self.tp(), LINE_OWNER, T0 + 3600),
                                 wire), 0)
            self.assertNotIn("DELETE", [c[0] for c in wire.calls()])
            self.assertEqual(routes.due(self.db, LINE_OWNER, T0 + 3600), [(SETTINGS, "900000000000000001")])

    def test_cleanup_with_nothing_due_reads_nothing(self):
        wire = SeqWire()
        self.assertEqual(run(lambda http: routes.cleanup(self.db, http, self.tp(), LINE_OWNER, T0 + 3600), wire), 0)
        self.assertEqual(wire.requests, [])

    def test_cleanup_waits_out_429_then_deletes(self):
        routes.record(self.db, SETTINGS, "900000000000000001", "short", T0)
        answers = [httpx.Response(429, json={"retry_after": 0.5})]
        wire = SeqWire(lambda r: answers.pop(0) if answers and r.method == "DELETE" else None)
        slept = []

        async def remember(_self, seconds):
            slept.append(seconds)

        async def go():
            async with wire.client() as http:
                return await routes.cleanup(self.db, http, self.tp(), LINE_OWNER, T0 + 3600)
        with mock.patch.object(transport.DiscordTransport, "sleep", remember):
            self.assertEqual(asyncio.run(go()), 1)
        self.assertEqual((slept, [r.method for r in wire.requests]), ([0.5], ["GET", "DELETE", "DELETE"]))

    def test_no_token_no_cleanup(self):
        routes.record(self.db, SETTINGS, "900000000000000001", "short", T0)
        self.channel = app.Channel("discord", "", "", LINE_OWNER, "")
        wire = SeqWire()
        self.assertEqual(run(lambda http: routes.cleanup(self.db, http, self.tp(), LINE_OWNER, T0 + 3600), wire), 0)
        self.assertEqual(wire.requests, [])

    def test_duplicate_error_within_an_hour_edits_the_first_notice(self):
        wire = SeqWire()

        async def go(http):
            first = await app.discord_notice(self.db, http, self.channel, job(), "剛剛有一則沒做完", dedupe="failed:X")
            second = await app.discord_notice(self.db, http, self.channel, job(), "剛剛有一則沒做完", dedupe="failed:X")
            third = await app.discord_notice(self.db, http, self.channel, job(), "剛剛有一則沒做完", dedupe="failed:X")
            return first, second, third
        self.assertEqual(run(go, wire), (True, True, True))
        calls = wire.calls()
        self.assertEqual([c[:2] for c in calls], [("POST", f"/channels/{SETTINGS}/messages"),
                                                  ("PATCH", f"/channels/{SETTINGS}/messages/900000000000000001"),
                                                  ("PATCH", f"/channels/{SETTINGS}/messages/900000000000000001")])
        self.assertRegex(calls[2][2]["content"], r"^剛剛有一則沒做完\n（又發生 2 次，最後一次 \d\d:\d\d）$")
        with self.db:  # 1 小時以後再發生：另發一則
            self.db.execute("UPDATE discord_cleanup SET updated_at=updated_at-3601")
        run(lambda http: app.discord_notice(self.db, http, self.channel, job(), "剛剛有一則沒做完",
                                            dedupe="failed:X"), wire)
        self.assertEqual(wire.calls()[-1][:2], ("POST", f"/channels/{SETTINGS}/messages"))

    def test_notice_has_a_copy_for_the_app(self):
        """App 的「系統」多一份；同一種錯誤一小時一則。"""
        copies = []
        with mock.patch.object(app.xl_app_say, "system", lambda _db, who, text, key="": copies.append((who, text, key))):
            for dedupe in ("failed:X", "failed:X", ""):
                run(lambda http, dedupe=dedupe: app.discord_notice(self.db, http, self.channel, job(), "沒做完",
                                                                   dedupe=dedupe), SeqWire())
        self.assertEqual([text for _who, text, _key in copies], ["沒做完"] * 3)
        self.assertEqual((copies[0], copies[2][2]), (copies[1], ""))

    def test_notice_without_settings_goes_to_origin_with_a_note_and_is_not_recorded(self):
        routes.remove_route(self.db, LINE_OWNER, "settings")
        wire = SeqWire()
        run(lambda http: app.discord_notice(self.db, http, self.channel, job(), "做完了"), wire)
        ((method, path, body),) = wire.calls()
        self.assertEqual((method, path, body["content"]), ("POST", f"/channels/{CHAT}/messages",
                                                           "做完了\n" + routes.FALLBACK_NOTE))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM discord_cleanup").fetchone()[0], 0)

    def test_notice_without_settings_goes_to_the_origin_not_the_chat_channel(self):
        # 和卡片一致，退回原頻道（#夥伴 登記了也一樣）
        routes.remove_route(self.db, LINE_OWNER, "settings")
        wire = SeqWire()
        run(lambda http: app.discord_notice(self.db, http, self.channel, job(reply=OTHER), "做完了"), wire)
        ((method, path, body),) = wire.calls()
        self.assertEqual((method, path, body["content"]), ("POST", f"/channels/{OTHER}/messages",
                                                           "做完了\n" + routes.FALLBACK_NOTE))

    def test_notice_never_raises(self):
        wire = SeqWire(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("x")))
        self.assertFalse(run(lambda http: app.discord_notice(self.db, http, self.channel, job(), "x"), wire))

# ---------- Gateway：/pair 那則立刻刪、#設定 的字記短回覆、清理工作只在連著時跑 ----------


def message(content, author=HIM, channel=SETTINGS, message_id="5001", guild=GUILD):
    ch = types.SimpleNamespace(id=int(channel))
    return types.SimpleNamespace(id=int(message_id), author=types.SimpleNamespace(id=int(author), bot=False),
                                 content=content, channel=ch, type=types.SimpleNamespace(value=0), webhook_id=None,
                                 created_at=datetime.datetime.now(datetime.timezone.utc), attachments=[],
                                 guild=types.SimpleNamespace(id=int(guild)) if guild else None)


class GatewayMessages(Base):
    CODE = "0123456789abcdef0123456789abcdef0123"

    def setUp(self):
        super().setUp()
        routes.set_route(self.db, LINE_OWNER, "settings", SETTINGS)
        self.channels = {"line": line_chan(pairing=self.CODE), "discord": discord_chan()}
        self.calls = []

    def say(self, *messages, route=None):
        wire = SeqWire(route)

        async def go(http):
            gateway = gw.Gateway(self.db, self.channels, lambda db, ch, ev, now: self.calls.append(ev), http)
            for item in messages:
                await gateway.on_message(item)
            await asyncio.gather(*gateway.background)
        run(go, wire)
        return wire

    def test_pair_message_in_settings_is_deleted_right_away(self):
        wire = self.say(message(f"/pair {self.CODE}", message_id="5001"))
        self.assertIn(("DELETE", f"/channels/{SETTINGS}/messages/5001", None), wire.calls())
        self.assertEqual(routes.routes(self.db, LINE_OWNER)["settings"]["guild_id"], GUILD)  # 順便學到伺服器

    def test_wrong_pair_code_is_deleted_too_but_pair_elsewhere_is_not(self):
        wire = self.say(message("/PAIR nope", author=STRANGER, message_id="5002"),
                        message(f"/pair {self.CODE}", author=STRANGER, channel=CHAT, message_id="5003"))
        deletes = [c for c in wire.calls() if c[0] == "DELETE"]
        self.assertEqual(deletes, [("DELETE", f"/channels/{SETTINGS}/messages/5002", None)])

    def test_pair_delete_failure_is_logged_not_retried_not_recorded(self):
        with self.assertLogs("buddy.discord", "INFO") as logs:
            wire = self.say(message(f"/pair {self.CODE}", message_id="5001"),
                            route=lambda r: httpx.Response(403) if r.method == "DELETE" else None)
        self.assertEqual(len([c for c in wire.calls() if c[0] == "DELETE"]), 1)
        self.assertTrue(any("not deleted (403)" in line for line in logs.output))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM discord_cleanup WHERE message_id='5001'")
                         .fetchone()[0], 0)

    def test_owner_text_in_settings_is_recorded_as_short_and_still_answered(self):
        transport.link(self.db, LINE_OWNER, "discord", HIM)
        self.say(message("/models", message_id="5004"))
        self.assertEqual([event[0] for events in self.calls for event in events], ["m5004"])
        tiers = self.db.execute("SELECT message_id, tier FROM discord_cleanup").fetchall()
        self.assertEqual([tuple(t) for t in tiers], [("5004", "short")])


class Cleaner(unittest.TestCase):
    def loop(self, state):
        gw.STATUS.update(state=state, error="")
        sleeps, cleans = [], []

        class Fake:
            async def clean(self):
                cleans.append(1)

        async def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 3:
                raise asyncio.CancelledError

        async def go():
            with self.assertRaises(asyncio.CancelledError):
                await gw.cleaner(Fake(), sleep=sleep)
        asyncio.run(go())
        gw.STATUS.update(state="off", error="")
        return sleeps, cleans

    def test_runs_about_a_minute_after_connect_then_hourly(self):
        self.assertEqual(self.loop("connected"), ([60, 3600, 3600], [1, 1]))

    def test_does_nothing_while_disconnected(self):
        self.assertEqual(self.loop("disconnected"), ([60, 3600, 3600], []))


class ClientEvents(Base):
    def test_disconnect_and_resume_show_up_in_status(self):
        pins = []

        async def hook(db, http, tp, principal, *, reset=False):
            pins.append((principal, reset))

        async def go(http):
            gateway = gw.Gateway(self.db, {"line": line_chan(), "discord": discord_chan()}, app.enqueue, http,
                                 hooks={"pins": hook})
            client = gw.build_client(FakeDiscord, gateway)
            transport.DISCORD_SENT["1"] = {"address": CHAT, "rows": [], "card": False}
            await client.events["on_ready"]()
            await asyncio.gather(*gateway.background)
            ready = (gw.STATUS["state"], dict(transport.DISCORD_SENT))
            await client.events["on_disconnect"]()
            down = gw.STATUS["state"]
            await client.events["on_resumed"]()
            return ready, down, gw.STATUS["state"]
        self.assertEqual(run(go, SeqWire()), (("connected", {}), "disconnected", "connected"))
        self.assertEqual(pins, [(LINE_OWNER, True)])
        self.assertEqual(app.DISCORD_STATES["disconnected"], "斷線了（自動重連中）")
        self.assertIn("disconnected", app.DISCORD_ERRORS)

# ---------- 按鈕配對 ----------


def pair_press(nonce, *, user=HIM, channel=SETTINGS, guild=GUILD, message_id="900000000000000050", log=None):
    return types.SimpleNamespace(
        id=7001, type=3, user=types.SimpleNamespace(id=int(user), bot=False), channel_id=int(channel),
        guild_id=int(guild) if guild else None, message=types.SimpleNamespace(id=int(message_id)),
        channel=types.SimpleNamespace(id=int(channel)), data={"custom_id": routes.PAIR_PREFIX + nonce,
                                                              "component_type": 2},
        created_at=datetime.datetime.now(datetime.timezone.utc), response=FakeResponse([] if log is None else log))


class ButtonPairing(Base):
    NONCE = "n0nce-AAAAAAAAAAAAAAAAAAAAAAAA"

    def setUp(self):
        super().setUp()
        routes.set_route(self.db, LINE_OWNER, "settings", SETTINGS, GUILD)
        routes.save_offer(self.db, self.NONCE, LINE_OWNER, SETTINGS, GUILD, now=T0)
        routes.offer_message(self.db, self.NONCE, "900000000000000050")
        self.channels = {"line": line_chan(pairing=""), "discord": discord_chan()}
        self.now = T0 + 10

    def press(self, *presses):
        wire = SeqWire()

        async def go(http):
            gateway = gw.Gateway(self.db, self.channels, app.enqueue, http, clock=lambda: self.now)
            for item in presses:
                await gateway.on_interaction(item)
            await asyncio.gather(*gateway.background)
        run(go, wire)
        return wire

    def owners(self):
        return [tuple(r) for r in self.db.execute("SELECT principal, address FROM transports WHERE channel='discord'")]

    def test_right_press_makes_the_presser_the_owner_and_closes_the_card(self):
        log = []
        wire = self.press(pair_press(self.NONCE, log=log))
        self.assertEqual(log, [("defer", {})])
        self.assertEqual(self.owners(), [(LINE_OWNER, HIM)])
        (guild, (method, path, body)) = wire.calls()
        self.assertEqual(guild, ("GET", f"/guilds/{GUILD}", None))  # 先問伺服器擁有者是誰
        self.assertEqual((method, path, body), ("PATCH", f"/channels/{SETTINGS}/messages/900000000000000050",
                                                {"content": routes.PAIR_DONE, "components": [],
                                                 "allowed_mentions": {"parse": []}}))
        self.assertIsNone(routes.open_offer(self.db, self.now))

    def test_only_the_server_owner_can_claim_others_are_silently_ignored(self):
        log = []
        with self.assertLogs("buddy.discord", "INFO") as logs:
            wire = self.press(pair_press(self.NONCE, user=STRANGER, log=log))
        self.assertEqual(log, [("defer", {})])  # 照樣 3 秒內 ack，不回任何字
        self.assertEqual(wire.calls(), [("GET", f"/guilds/{GUILD}", None)])  # 沒有 PATCH
        self.assertEqual(self.owners(), [])
        self.assertIsNotNone(routes.open_offer(self.db, self.now))  # 卡片還能用
        self.assertTrue(any("not the server owner" in line for line in logs.output))
        self.assertFalse(any(STRANGER in line or GUILD in line for line in logs.output))
        wire = self.press(pair_press(self.NONCE))  # 擁有者接著按：成功
        self.assertEqual(self.owners(), [(LINE_OWNER, HIM)])
        self.assertEqual(wire.calls()[-1][2]["content"], routes.PAIR_DONE)

    def test_unreadable_guild_owner_pairs_nobody_and_keeps_the_card(self):
        for answer in (httpx.Response(403), httpx.Response(200, json={"id": GUILD}),
                       httpx.Response(200, json={"id": GUILD, "owner_id": None})):
            wire = SeqWire(lambda r, answer=answer: answer if "/guilds/" in r.url.path else None)

            async def go(http):
                gateway = gw.Gateway(self.db, self.channels, app.enqueue, http, clock=lambda: self.now)
                await gateway.on_interaction(pair_press(self.NONCE))
                await asyncio.gather(*gateway.background)
            run(go, wire)
            self.assertEqual([c[0] for c in wire.calls()], ["GET"])
            self.assertEqual(self.owners(), [])
            self.assertIsNotNone(routes.open_offer(self.db, self.now))

    def test_guild_owner_read_failure_does_not_raise(self):
        wire = SeqWire(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("x")) if "/guilds/" in r.url.path else None)

        async def go(http):
            gateway = gw.Gateway(self.db, self.channels, app.enqueue, http, clock=lambda: self.now)
            return await gateway.guild_owner(GUILD), await gateway.guild_owner("not-a-guild")
        self.assertEqual(run(go, wire), ("", ""))
        self.assertEqual(len(wire.requests), 1)  # 不是數字的伺服器 ID 不送出

    def test_expired_card_says_so_and_pairs_nobody(self):
        self.now = T0 + routes.PAIR_TTL + 1
        wire = self.press(pair_press(self.NONCE))
        self.assertEqual(self.owners(), [])
        self.assertEqual(wire.calls()[0][2]["content"], routes.PAIR_EXPIRED)

    def test_second_press_is_used_up(self):
        wire = self.press(pair_press(self.NONCE), pair_press(self.NONCE, user=STRANGER))
        self.assertEqual(self.owners(), [(LINE_OWNER, HIM)])
        self.assertEqual([c[2]["content"] for c in wire.calls() if c[0] == "PATCH"],
                         [routes.PAIR_DONE, routes.PAIR_EXPIRED])
        self.assertEqual([c[0] for c in wire.calls()], ["GET", "PATCH", "PATCH"])  # 用掉的卡不必再問擁有者

    def test_wrong_nonce_channel_or_guild_gets_no_answer(self):
        wire = self.press(pair_press("n0nce-AAAAAAAAAAAAAAAAAAAAAAAB"), pair_press(self.NONCE, channel=CHAT),
                          pair_press(self.NONCE, guild=OTHER), pair_press(self.NONCE, guild=None),
                          pair_press(self.NONCE, message_id="900000000000000099"))
        self.assertEqual((self.owners(), wire.calls()), ([], []))
        self.assertIsNotNone(routes.open_offer(self.db, self.now))  # 卡片還能用

    def test_card_moved_away_from_registered_settings_is_wrong(self):
        routes.set_route(self.db, LINE_OWNER, "settings", OTHER, GUILD)
        self.assertEqual(self.press(pair_press(self.NONCE)).calls(), [])
        self.assertEqual(self.owners(), [])

    def test_already_registered_closes_the_card_without_changing_owner(self):
        transport.link(self.db, LINE_OWNER, "discord", STRANGER)
        wire = self.press(pair_press(self.NONCE))
        self.assertEqual(self.owners(), [(LINE_OWNER, STRANGER)])
        self.assertEqual(wire.calls()[-1][2]["content"], routes.PAIR_EXPIRED)

    def test_a_new_offer_voids_the_old_one(self):
        routes.save_offer(self.db, "n0nce-new", LINE_OWNER, SETTINGS, GUILD, now=T0 + 5)
        wire = self.press(pair_press(self.NONCE))
        self.assertEqual(wire.calls()[0][2]["content"], routes.PAIR_EXPIRED)

    def test_stranger_other_buttons_are_silently_deferred(self):
        log = []
        press = pair_press(self.NONCE, user=STRANGER, log=log)
        press.data = {"custom_id": "say:你好", "component_type": 2}
        wire = self.press(press)
        self.assertEqual((log, wire.calls(), self.owners()), ([("defer", {})], [], []))

    def test_slash_commands_are_not_handled(self):
        log = []
        press = pair_press(self.NONCE, log=log)
        press.type = 2
        self.assertEqual(self.press(press).calls(), [])
        self.assertEqual(log, [])

    def test_gateway_starts_for_button_pairing_once_settings_is_registered(self):
        channels = {"line": line_chan(pairing=""), "discord": discord_chan()}
        self.assertTrue(gw.can_pair_by_button(self.db, channels))
        routes.remove_route(self.db, LINE_OWNER, "settings")
        self.assertFalse(gw.can_pair_by_button(self.db, channels))

# ---------- 送出：設定卡進 #設定、短回覆、聊天、退回 ----------


class Deliver(Base):
    def deliver(self, wire, answer, **kw):
        return run(lambda http: app.deliver(self.db, http, self.channel, job(**kw), answer, routes.TITLE,
                                            kw.pop("interim", False) if False else self.interim, "done"), wire)

    interim = False

    def test_card_typed_in_chat_lands_in_settings_pin_with_a_jump_note(self):
        self.both_routes()
        wire = SeqWire()
        self.assertEqual(self.deliver(wire, line_menu.main_menu_card(), prompt="/menu"), "done")
        calls = wire.calls()
        self.assertEqual([c[:2] for c in calls], [
            ("POST", f"/channels/{SETTINGS}/messages"), ("PUT", f"/channels/{SETTINGS}/pins/900000000000000001"),
            ("POST", f"/channels/{CHAT}/messages"),
            ("POST", f"/channels/{SETTINGS}/messages"), ("PUT", f"/channels/{SETTINGS}/pins/900000000000000003")])
        self.assertEqual(calls[2][2]["content"],
                         f"{routes.MOVED} https://discord.com/channels/{GUILD}/{SETTINGS}/900000000000000001")
        # 狀態欄改成 embed，content 清空，標題是第一行
        self.assertEqual(calls[3][2]["content"], "")
        self.assertEqual(calls[3][2]["embeds"][0]["title"], f"📌 {her_name.HER}狀態")
        self.assertTrue(calls[3][2]["embeds"][0]["description"].startswith("連線：已連線"))
        self.assertEqual(routes.pin_of(self.db, LINE_OWNER, "settings"), (SETTINGS, "900000000000000001"))
        # 第二張卡：原地改那一則，不另發、不再釘
        wire2 = SeqWire()
        self.deliver(wire2, line_menu.main_menu_card(), prompt="/menu", reply=SETTINGS)
        self.assertEqual([c[:2] for c in wire2.calls()], [
            ("PATCH", f"/channels/{SETTINGS}/messages/900000000000000001"),
            ("PATCH", f"/channels/{SETTINGS}/messages/900000000000000003")])

    def test_sub_card_gets_a_back_to_menu_button(self):
        self.both_routes()
        wire = SeqWire()
        self.deliver(wire, line_menu.deep_card(False), prompt="/deep", reply=SETTINGS)
        ids = [i.get("custom_id") for i in components(wire.calls()[0][2])]
        self.assertEqual(ids.count(line_menu.POSTBACK_PREFIX + line_menu.MENU_PANEL), 1)  # 卡上已有就不重複加
        card = {"type": "text", "text": "子頁", "quickReply": {"items": [
            {"type": "action", "action": line_menu.postback("看結果", line_menu.RESULT_COMMAND)}]}}
        wire = SeqWire()
        self.deliver(wire, card, prompt="/deep", reply=SETTINGS)
        self.assertEqual(components(wire.calls()[0][2])[-1]["label"], "↩ 主選單")

    def test_pin_deleted_by_hand_is_reposted_and_repinned(self):
        self.both_routes()
        routes.save_pin(self.db, LINE_OWNER, "settings", SETTINGS, "900000000000000077")
        wire = SeqWire(lambda r: httpx.Response(404) if r.method == "PATCH" and r.url.path.endswith("77") else None)
        self.deliver(wire, line_menu.main_menu_card(), prompt="/menu", reply=SETTINGS)
        self.assertEqual([c[:2] for c in wire.calls()][:3], [
            ("PATCH", f"/channels/{SETTINGS}/messages/900000000000000077"),
            ("POST", f"/channels/{SETTINGS}/messages"), ("PUT", f"/channels/{SETTINGS}/pins/900000000000000001")])
        self.assertEqual(routes.pin_of(self.db, LINE_OWNER, "settings"), (SETTINGS, "900000000000000001"))

    def test_pin_refused_403_tells_the_owner_once(self):
        """重發的卡釘不上（Discord 把「釘選訊息」拆成獨立權限）不能只記 log：#設定 發一句提醒、/health 掛警示。"""
        routes.ALERTS.clear()
        self.addCleanup(routes.ALERTS.clear)
        self.both_routes()
        refuse = SeqWire(lambda r: httpx.Response(403, json={"code": 50013}) if r.method == "PUT" else None)
        with self.assertLogs("buddy.discord", "WARNING"):
            self.deliver(refuse, line_menu.main_menu_card(), prompt="/menu", reply=SETTINGS)
        notes = [c for c in refuse.calls() if c[0] == "POST" and "釘選訊息" in json.dumps(c[2], ensure_ascii=False)]
        self.assertEqual(len(notes), 1)
        self.assertIn("pin_forbidden", routes.alerts())
        routes.save_pin(self.db, LINE_OWNER, "settings", SETTINGS, "900000000000000099")
        again = SeqWire(lambda r: (httpx.Response(404) if r.method == "PATCH" else
                                   httpx.Response(403) if r.method == "PUT" else None))
        self.deliver(again, line_menu.main_menu_card(), prompt="/menu", reply=SETTINGS)
        self.assertFalse([c for c in again.calls() if "釘選訊息" in json.dumps(c[2], ensure_ascii=False)])  # 一小時內不重複提醒
        with mock.patch.object(transport, "discord_enabled", return_value=True):
            self.assertIn("pin_forbidden", app.discord_health(self.db).get("alert", []))
        routes.save_pin(self.db, LINE_OWNER, "settings", SETTINGS, "900000000000000098")
        fine = SeqWire(lambda r: httpx.Response(404) if r.method == "PATCH" else None)
        self.deliver(fine, line_menu.main_menu_card(), prompt="/menu", reply=SETTINGS)
        self.assertNotIn("pin_forbidden", routes.alerts())  # 之後釘上了（使用者給了權限）警示就收掉

    def test_card_without_settings_channel_falls_back_with_a_note(self):
        routes.set_route(self.db, LINE_OWNER, "chat", CHAT)
        wire = SeqWire()
        self.deliver(wire, line_menu.main_menu_card(), prompt="/menu")
        ((method, path, body),) = wire.calls()
        self.assertEqual((method, path), ("POST", f"/channels/{CHAT}/messages"))
        self.assertTrue(body["embeds"][0]["description"].endswith(routes.FALLBACK_NOTE))  # 卡片是 embed
        self.assertTrue(components(body))

    def test_short_settings_reply_typed_in_chat_goes_to_settings_and_is_recorded(self):
        self.both_routes()
        wire = SeqWire()
        self.deliver(wire, "已切換模型。", prompt="/model gpt-x")
        calls = wire.calls()
        self.assertEqual(calls[0][:2], ("POST", f"/channels/{SETTINGS}/messages"))
        self.assertEqual(calls[1][:2], ("POST", f"/channels/{CHAT}/messages"))
        self.assertTrue(calls[1][2]["content"].startswith(routes.MOVED))
        rows = [tuple(r) for r in self.db.execute("SELECT channel_id, message_id, tier FROM discord_cleanup")]
        self.assertEqual(rows, [(SETTINGS, "900000000000000001", "short")])

    def test_button_pressed_on_a_chat_message_answers_in_place(self):
        self.both_routes()
        wire = SeqWire()
        self.deliver(wire, "👍 收到", prompt="/model gpt-x", event_id="i7001")
        ((method, path, _body),) = wire.calls()
        self.assertEqual((method, path), ("POST", f"/channels/{CHAT}/messages"))

    def test_chat_answer_edits_the_interim_and_carries_no_settings_button(self):
        self.both_routes()
        self.interim = transport.Delivered(CHAT, ["900000000000000042"])
        wire = SeqWire()
        self.deliver(wire, app.Suggested("你好呀"), prompt="嗨")
        ((method, path, body),) = wire.calls()
        self.assertEqual((method, path, body["content"]), ("PATCH", f"/channels/{CHAT}/messages/900000000000000042",
                                                           "你好呀"))
        self.assertNotIn("⚙️", json.dumps(body, ensure_ascii=False))
        self.assertNotIn("☰", json.dumps(body, ensure_ascii=False))

    def test_card_without_settings_falls_back_to_the_origin_not_the_chat_channel(self):
        routes.set_route(self.db, LINE_OWNER, "chat", CHAT)
        wire = SeqWire()
        self.deliver(wire, line_menu.main_menu_card(), prompt="/menu", reply=OTHER)
        ((method, path, body),) = wire.calls()
        self.assertEqual((method, path), ("POST", f"/channels/{OTHER}/messages"))
        self.assertTrue(body["embeds"][0]["description"].endswith(routes.FALLBACK_NOTE))  # 卡片是 embed

    def test_model_and_dsh_answers_are_sent_verbatim(self):
        # 模型／DSH 的答案不套 copy()，路徑、指令名、LINE 字眼都原樣
        self.both_routes()
        raw = "請傳 /models 看看，或打 /usr/bin/python3 -V；LINE 不提供這個。"
        for answer in (raw, app.Suggested(raw)):
            transport.DISCORD_RECENT.clear()  # 8 秒內同一句只送一次；這裡刻意連送兩次
            wire = SeqWire()
            self.deliver(wire, answer, prompt="python 在哪")
            ((method, path, body),) = wire.calls()
            self.assertEqual((method, path, body["content"]), ("POST", f"/channels/{CHAT}/messages", raw))

    def interim_at(self, channel):
        self.interim = transport.Delivered(channel, ["900000000000000042"])

    def test_card_typed_in_chat_turns_the_interim_into_the_moved_note(self):
        # 「處理中…」那則改成「已放到 #設定」，不另發
        self.both_routes()
        self.interim_at(CHAT)
        wire = SeqWire()
        self.deliver(wire, line_menu.main_menu_card(), prompt="/menu")
        calls = wire.calls()
        self.assertEqual([c[:2] for c in calls][:3], [
            ("POST", f"/channels/{SETTINGS}/messages"), ("PUT", f"/channels/{SETTINGS}/pins/900000000000000001"),
            ("PATCH", f"/channels/{CHAT}/messages/900000000000000042")])
        self.assertEqual(calls[2][2]["content"],
                         f"{routes.MOVED} https://discord.com/channels/{GUILD}/{SETTINGS}/900000000000000001")
        self.assertEqual(calls[2][2]["components"], [])
        self.assertNotIn(("POST", f"/channels/{CHAT}/messages"), [c[:2] for c in calls])

    def test_short_reply_typed_in_chat_turns_the_interim_into_the_moved_note(self):
        self.both_routes()
        self.interim_at(CHAT)
        wire = SeqWire()
        self.deliver(wire, "已切換模型。", prompt="/model gpt-x")
        calls = wire.calls()
        self.assertEqual([c[:2] for c in calls][:2], [("POST", f"/channels/{SETTINGS}/messages"),
                                                      ("PATCH", f"/channels/{CHAT}/messages/900000000000000042")])
        self.assertTrue(calls[1][2]["content"].startswith(routes.MOVED))
        self.assertNotIn(("POST", f"/channels/{CHAT}/messages"), [c[:2] for c in calls])
        rows = [tuple(r) for r in self.db.execute("SELECT channel_id, message_id FROM discord_cleanup")]
        self.assertEqual(rows, [(SETTINGS, "900000000000000001")])  # #夥伴 那一行不進清理

    def test_moved_note_falls_back_to_a_new_message_when_the_interim_cannot_be_edited(self):
        self.both_routes()
        self.interim_at(CHAT)
        wire = SeqWire(lambda r: httpx.Response(404) if r.method == "PATCH" and r.url.path.endswith("42") else None)
        self.deliver(wire, "已切換模型。", prompt="/model gpt-x")
        self.assertEqual([c[:2] for c in wire.calls()][:3], [
            ("POST", f"/channels/{SETTINGS}/messages"), ("PATCH", f"/channels/{CHAT}/messages/900000000000000042"),
            ("POST", f"/channels/{CHAT}/messages")])

    def test_short_reply_typed_in_settings_edits_the_interim_into_the_answer(self):
        self.both_routes()
        self.interim_at(SETTINGS)
        wire = SeqWire()
        self.deliver(wire, "已切換模型。", prompt="/model gpt-x", reply=SETTINGS)
        calls = wire.calls()
        self.assertEqual(calls[0][:2], ("PATCH", f"/channels/{SETTINGS}/messages/900000000000000042"))
        self.assertEqual(calls[0][2]["content"], "已切換模型。")
        self.assertNotIn(("POST", f"/channels/{SETTINGS}/messages"), [c[:2] for c in calls][:1])
        self.assertFalse(any(c[2] and str(c[2].get("content", "")).startswith(routes.MOVED) for c in calls))

    def test_card_typed_in_settings_turns_the_interim_into_the_note_and_cleans_it(self):
        self.both_routes()
        self.interim_at(SETTINGS)
        wire = SeqWire()
        self.deliver(wire, line_menu.main_menu_card(), prompt="/menu", reply=SETTINGS)
        calls = wire.calls()
        self.assertEqual(calls[2][:2], ("PATCH", f"/channels/{SETTINGS}/messages/900000000000000042"))
        self.assertTrue(calls[2][2]["content"].startswith(routes.MOVED))
        rows = [tuple(r) for r in self.db.execute("SELECT message_id, tier FROM discord_cleanup")]
        self.assertIn(("900000000000000042", "short"), rows)

    def test_button_pressed_in_chat_with_an_interim_answers_in_place(self):
        self.both_routes()
        self.interim_at(CHAT)
        wire = SeqWire()
        self.deliver(wire, "👍 收到", prompt="/model gpt-x", event_id="i7001")
        ((method, path, body),) = wire.calls()
        self.assertEqual((method, path, body["content"]), ("PATCH", f"/channels/{CHAT}/messages/900000000000000042",
                                                           "👍 收到"))

    def test_interim_in_another_channel_is_left_alone(self):
        self.both_routes()
        self.interim_at(OTHER)
        wire = SeqWire()
        self.deliver(wire, "已切換模型。", prompt="/model gpt-x")
        self.assertNotIn("PATCH", [c[0] for c in wire.calls()][:2])

    def test_chat_in_settings_channel_is_cleaned_like_short_replies(self):
        self.both_routes()
        wire = SeqWire()
        self.deliver(wire, "好啊", prompt="聊聊", reply=SETTINGS)
        rows = [tuple(r) for r in self.db.execute("SELECT message_id, tier FROM discord_cleanup")]
        self.assertEqual(rows, [("900000000000000001", "short")])


class RefreshPins(Base):
    def test_idle_card_goes_back_to_main_menu_but_fresh_card_is_left(self):
        self.both_routes()
        routes.save_pin(self.db, LINE_OWNER, "status", SETTINGS, "900000000000000010", T0)
        routes.save_pin(self.db, LINE_OWNER, "settings", SETTINGS, "900000000000000011", T0)
        routes.save_pin(self.db, LINE_OWNER, "console", SETTINGS, "900000000000000012", T0)  # 控制台已在
        wire = SeqWire()
        run(lambda http: app.discord_refresh_pins(self.db, http, self.tp(), LINE_OWNER, now=T0 + 60), wire)
        self.assertEqual([c[1] for c in wire.calls()], [f"/channels/{SETTINGS}/messages/900000000000000010"])
        wire = SeqWire()
        run(lambda http: app.discord_refresh_pins(self.db, http, self.tp(), LINE_OWNER,
                                                  now=T0 + app.DISCORD_CARD_IDLE + 1), wire)
        self.assertEqual([c[1] for c in wire.calls()], [f"/channels/{SETTINGS}/messages/900000000000000010",
                                                        f"/channels/{SETTINGS}/messages/900000000000000011"])
        self.assertTrue(wire.calls()[1][2]["embeds"][0]["title"].startswith(her_name.HER + "的全部功能"))  # embed

    def test_nothing_without_settings_channel(self):
        wire = SeqWire()
        run(lambda http: app.discord_refresh_pins(self.db, http, self.tp(), LINE_OWNER, reset=True), wire)
        self.assertEqual(wire.requests, [])

    def test_status_bar_has_the_settings_page_button_but_no_link(self):
        # 連線按了才開，所以狀態欄放按鈕（回只有他看得到的連結），不放會過期的網址
        self.both_routes()
        routes.save_pin(self.db, LINE_OWNER, "status", SETTINGS, "900000000000000010", T0)
        wire = SeqWire()
        run(lambda http: app.discord_refresh_status(self.db, http, self.tp(), LINE_OWNER), wire)
        shown = json.dumps(wire.calls()[0][2], ensure_ascii=False)
        self.assertEqual([c for c in components(wire.calls()[0][2]) if c.get("style") == 5], [])
        (button,) = [c for c in components(wire.calls()[0][2]) if c.get("label") == "⚙️ 網頁設定頁"]
        self.assertTrue(button["custom_id"].endswith("con:panel"), button)
        self.assertNotIn("trycloudflare", shown)
        self.assertNotIn(line_web_panel.key_for(self.db, LINE_OWNER), shown)

    def test_status_bar_holds_no_ids_or_token(self):
        self.both_routes()
        text = app.discord_status_text(self.db, LINE_OWNER)
        for secret in (CHAT, SETTINGS, GUILD, HIM, TOKEN, LINE_OWNER):
            self.assertNotIn(secret, text)
        self.assertIn("更新：11/28 09:30", text)

# ---------- 設定頁：頻道 ID、保留時間、配對 Discord、取消登記 ----------


class Panel(Base):
    def setUp(self):
        super().setUp()
        self.saved = dict(app.DISCORD), transport.DISCORD_ENV
        transport.DISCORD_ENV = "1"
        app.DISCORD.update(channels={"line": line_chan(), "discord": self.channel}, http=None, task=None)

    def tearDown(self):
        app.DISCORD.clear()
        app.DISCORD.update(self.saved[0])
        transport.DISCORD_ENV = self.saved[1]
        super().tearDown()

    def act(self, op, value):
        hooks = app.panel_hooks(self.db, None, None)

        async def go():
            notice = await line_web_panel.act(self.db, None, LINE_OWNER, {"op": op, "value": value}, hooks)
            return {"notice": notice, "state": await line_web_panel.state(self.db, None, LINE_OWNER, hooks)}
        with mock.patch.object(app, "discord_start", lambda: False):
            return asyncio.run(go())

    def test_route_ids_set_clear_and_refuse_bad_ones(self):
        self.assertIn("17～20 位數字", self.act("discord_route_settings", "abc")["notice"])
        self.assertEqual(self.act("discord_route_settings", SETTINGS)["notice"], "#設定 登記好了。")
        out = self.act("discord_route_chat", f'"{CHAT}"')
        self.assertEqual(out["notice"], f"#{her_name.HER} 登記好了。")
        state = out["state"]["discord_routes"]
        self.assertEqual((state["chat"], state["settings"], state["registered"]), (CHAT, SETTINGS, False))
        self.assertEqual(self.act("discord_route_chat", "")["notice"], f"#{her_name.HER} 的頻道清掉了。")

    def test_retention_choices_and_labels(self):
        out = self.act("discord_short_minutes", "30")
        self.assertEqual(out["notice"], "#設定 短回覆保留分鐘：30。")
        state = out["state"]["discord_routes"]
        self.assertEqual((state["discord_short_minutes"], state["discord_notice_days"]), ("30", "3"))
        self.assertEqual(state["choices"]["discord_notice_days"], ["0", "1", "3", "7", "14"])
        self.assertIn("0＝不刪", state["labels"]["discord_notice_days"])

    def test_pair_button_needs_a_running_gateway_and_settings_channel(self):
        self.assertIn("還沒連線", self.act("discord_pair", 1)["notice"])
        self.assertFalse(self.act("discord_route_settings", SETTINGS)["state"]["discord_routes"]["can_pair"])

    def test_pair_offer_posts_a_single_use_card_into_settings(self):
        routes.set_route(self.db, LINE_OWNER, "settings", SETTINGS)
        wire = SeqWire()

        async def go(http):
            app.DISCORD["http"] = http
            with mock.patch.object(app, "discord_running", lambda: True), \
                    mock.patch.object(app.secrets, "token_urlsafe", lambda n: "N" * 24):
                return await app.discord_pair_offer(self.db)
        self.assertIn("5 分鐘內", run(go, wire))
        calls = wire.calls()
        self.assertEqual([c[:2] for c in calls], [("GET", f"/channels/{SETTINGS}"),
                                                  ("POST", f"/channels/{SETTINGS}/messages")])
        self.assertEqual(components(calls[1][2])[0]["custom_id"], routes.PAIR_PREFIX + "N" * 24)
        self.assertEqual(routes.open_offer(self.db), (SETTINGS, "900000000000000001"))
        self.assertEqual(routes.routes(self.db, LINE_OWNER)["settings"]["guild_id"], GUILD)
        tiers = [tuple(r) for r in self.db.execute("SELECT message_id, tier FROM discord_cleanup")]
        self.assertEqual(tiers, [("900000000000000001", "short")])

    def test_pair_offer_refused_once_registered_and_unregister_reopens(self):
        transport.link(self.db, LINE_OWNER, "discord", HIM)
        with mock.patch.object(app, "discord_running", lambda: True):
            self.assertIn("已經登記過", asyncio.run(app.discord_pair_offer(self.db)))
        out = self.act("discord_unregister", 1)
        self.assertIn("已取消登記", out["notice"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM transports WHERE channel='discord'").fetchone()[0], 0)

    def test_routes_state_is_absent_when_discord_is_off(self):
        transport.DISCORD_ENV = "0"
        self.assertIsNone(app.discord_routes_state(self.db))

    def test_discord_off_takes_no_panel_ops_and_creates_no_tables(self):
        # 旗標關著 → 不收、不寫 DB、不建表
        transport.DISCORD_ENV = "0"
        tables = lambda: {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("discord_routes", tables())
        for op, value in (("discord_route_chat", CHAT), ("discord_route_settings", SETTINGS),
                          ("discord_short_minutes", "30"), ("discord_pair", 1), ("discord_unregister", 1)):
            self.assertEqual(asyncio.run(app.discord_op(self.db, op, value)), "Discord 沒有打開，先在上面打開 Discord。")
        self.assertFalse({"discord_routes", "discord_pins", "discord_cleanup", "discord_pair_offers"} & tables())

    def test_unknown_discord_op(self):
        self.assertEqual(self.act("discord_whatever", 1)["notice"], "不認得這個 Discord 設定。")

    def test_the_page_draw_the_new_controls(self):
        import line_control_page  # noqa: PLC0415
        page = line_control_page.PAGE
        for needle in ("discord_route_", "dc_", "discord_short_minutes", "discord_notice_days",
                       "配對 Discord", "取消登記 Discord", "在 #設定 貼上 /pair 那行"):
            self.assertIn(needle, page)
        self.assertNotIn("在 Discord 私訊 bot", page)

# ---------- Discord 請求快照 ----------


def wire_snapshot():
    """固定 ID、固定時間下，各種送出動作打出去的 Discord 請求（method、path、body）。"""
    transport.forget_sent()
    out = {}
    with TempDb() as db, mock.patch.object(line_schedule, "now_taipei", lambda: FIXED_NOW), \
            mock.patch.object(app.secrets, "token_urlsafe", lambda n: "N" * 24), \
            mock.patch.object(transport.secrets, "token_hex", lambda n: "ab" * n), \
            mock.patch.object(app, "discord_running", lambda: True), \
            mock.patch.object(transport, "DISCORD_ENV", "1"):
        line_owner_row(db)
        routes.set_route(db, LINE_OWNER, "chat", CHAT, GUILD)
        routes.set_route(db, LINE_OWNER, "settings", SETTINGS, GUILD)
        channel = discord_chan()
        tp = transport.DiscordTransport(channel)
        saved = dict(app.DISCORD)
        gw.STATUS.update(state="connected", error="")

        def case(name, factory, route=None):
            # 每個情境的訊息 ID 接著往下編（真的 Discord 不會重複給 ID）
            wire = SeqWire(route=route, start=900000000000000000 + 100 * len(out))
            run(factory, wire)
            out[name] = [list(call) for call in wire.calls()]

        try:
            app.DISCORD.update(channels={"line": line_chan(), "discord": channel})
            case("chat_with_buttons", lambda http: app.send(http, channel, job(), "第一則", routes.TITLE,
                                                            suggestions=["下一步"]))
            case("chat_retires_previous", lambda http: app.send(http, channel, job(), "第二則", routes.TITLE,
                                                                suggestions=["再一個"]))
            case("pressed", lambda http: tp.mark_pressed(http, CHAT, "900000000000000101", "say:再一個"))
            case("interim_edit", lambda http: app.deliver(db, http, channel, job("嗨"), "答案", routes.TITLE,
                                                          transport.Delivered(CHAT, ["900000000000000009"]), "done"))
            case("bubbles", lambda http: tp.send(http, job(), transport.Bubbles(["一", "二"]), routes.TITLE))
            case("menu_card", lambda http: app.deliver(db, http, channel, job("/menu"), line_menu.main_menu_card(),
                                                       routes.TITLE, False, "done"))
            case("short_reply", lambda http: app.deliver(db, http, channel, job("/model gpt-x"), "好了",
                                                         routes.TITLE, False, "done"))

            async def notices(http):
                await app.discord_notice(db, http, channel, job(), "出錯了", dedupe="failed:X")
                await app.discord_notice(db, http, channel, job(), "出錯了", dedupe="failed:X")
            case("notice_merge", notices)

            async def offer(http):
                app.DISCORD["http"] = http
                await app.discord_pair_offer(db)
            case("pair_offer", offer)
            p4_upload_cases(case, channel)
        finally:
            app.DISCORD.clear()
            app.DISCORD.update(saved)
            gw.STATUS.update(state="off", error="")
            transport.forget_sent()
    text = json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True)
    # 「最後一次 HH:MM」是當下時間：快照裡換成固定字
    import re  # noqa: PLC0415
    text = re.sub(r"(/panel#k=)[0-9a-f]{48}", r"\1PANELKEY", text)  # 設定頁金鑰每次隨機：快照裡換成固定字
    return json.loads(re.sub(r"最後一次 \d\d:\d\d", "最後一次 HH:MM", text))


def p4_upload_cases(case, channel):
    """上傳附件的情境：沒有公開網址時圖表／語音上傳本機檔、長答案前 3 則＋answer.md、深查報告附 .md、
    DSH 回傳檔、413 改送純文字。本機檔內容固定（快照記 bytes 數和 sha256 前 12 碼）。"""
    import tempfile  # noqa: PLC0415
    import line_chart  # noqa: PLC0415
    import line_voice  # noqa: PLC0415
    chart_ref, voice_ref = "/chart/" + "c" * 24 + ".png", "/voice/" + "v" * 24 + ".m4a"
    with tempfile.TemporaryDirectory(prefix="p4_wire_") as tmp:
        chart, voice = Path(tmp, "c.png"), Path(tmp, "v.m4a")
        chart.write_bytes(b"\x89PNG\r\n\x1a\n-p4-chart")
        voice.write_bytes(b"\x00\x00\x00\x18ftypM4A -p4-voice")
        with mock.patch.object(line_chart, "file_for", lambda token: str(chart)), \
                mock.patch.object(line_voice, "file_for", lambda token: str(voice)):

            case("p4_chart_upload_local", lambda http: app.send(http, channel, job(), "圖在這", routes.TITLE, images=[chart_ref]))
            case("p4_voice_upload", lambda http: app.send(http, channel, job(), "🔊 語音版", routes.TITLE,
                                                          voice=(voice_ref, 1500)))
            long_text = "\n\n".join(f"第{i}段。" + "內容" * 900 for i in range(12))
            case("p4_long_answer_md", lambda http: app.send(http, channel, job(), long_text, routes.TITLE))
            report = transport.DeepAnswer("# 深查報告\n結論：可以。\n\n[1] https://example.org/a")
            case("p4_deep_report_md", lambda http: app.send(http, channel, job(), report, routes.TITLE))
            files = [transport.Attachment("file", "", name="summary.md", mime="text/markdown", data="# 摘要".encode()),
                     transport.Attachment("file", "", name="data.csv", mime="text/csv", data=b"a,b\n1,2\n")]
            case("p4_outbox_files", lambda http: app.send(http, channel, job(), "附上兩個檔", routes.TITLE,
                                                          files=files))

            def too_large(request):
                if request.headers.get("content-type", "").startswith("multipart/"):
                    return httpx.Response(413, json={"message": "Request entity too large", "code": 40005})
                return None
            case("p4_too_large_413", lambda http: app.send(http, channel, job(), "圖在這", routes.TITLE,
                                                                 images=[chart_ref]), route=too_large)


class WireSnapshot(unittest.TestCase):
    def test_discord_requests_match_the_fixture(self):
        got = wire_snapshot()
        if os.environ.get("DISCORD_WIRE_WRITE") == "1":
            FIXTURE.write_text(json.dumps(got, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                               encoding="utf-8")
        self.assertEqual(got, json.loads(FIXTURE.read_text(encoding="utf-8").replace("小星", her_name.HER)))

    def test_fixture_holds_only_fake_ids_and_no_token(self):
        text = FIXTURE.read_text(encoding="utf-8")
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("Bot ", text)
        import re  # noqa: PLC0415
        ids = set(re.findall(r"\d{17,20}", text))
        allowed = {CHAT, SETTINGS, GUILD}
        self.assertTrue(all(i in allowed or i.startswith("900000000000000") for i in ids), ids - allowed)


if __name__ == "__main__":
    unittest.main()

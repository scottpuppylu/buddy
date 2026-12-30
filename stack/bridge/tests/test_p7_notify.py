"""主動訊息、提醒、系統通知走 Discord（notify_route＋Scheduler.route）。

- 通道選擇（設定「主動訊息和通知送哪邊」：Discord／兩邊都送，預設 Discord）。
- Discord 送不了（沒開、沒 token、沒配對、#夥伴／#設定 沒登記、回 5xx）：先存著重試；選兩邊都送時只剩 LINE 那份。
- 分頻道：她主動說的話 → #夥伴；系統通知 → #設定（記進清理表）。
- 提醒不管在哪裡設的，到點都在 Discord 響。
- Discord 不吃 LINE 推播額度；冷卻、每天上限兩邊共用；standby 開著先 hold。
- LINE 設定卡、網頁設定頁的選項；桌寵要同意的動作送 #夥伴（附按鈕）。
全部用 :memory: 資料庫、假 ID、httpx.MockTransport：不連 LINE、不打 Discord API。"""
import asyncio
import json
import sqlite3
import sys
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import discord_outbox  # noqa: E402
import discord_routes  # noqa: E402
import line_care  # noqa: E402
import line_deliver  # noqa: E402
import line_panels  # noqa: E402
import line_reachout  # noqa: E402
import line_schedule  # noqa: E402
import notify_route  # noqa: E402
import transport  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

OWNER = "Uowner-p7"
CHAT = "711111111111111111"
SETTINGS = "722222222222222222"
HIM = "744444444444444444"
NOW = datetime(2026, 11, 28, 10, 0, tzinfo=TAIPEI)


class LineChannel:
    token = "tok-line"


class FakeWebUI:
    model = "deepseek-flash"
    booster = None
    url = "http://owui"

    def __init__(self, reply=None):
        self.reply = reply or {}
        self.http = None

    async def call(self, method, path, **kwargs):
        return {"choices": [{"message": {"content": json.dumps(self.reply, ensure_ascii=False)}}]}


def discord_chan():
    return types.SimpleNamespace(name="discord", token="tok-discord-p7-SECRET")


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
    db.execute("INSERT INTO owners VALUES ('line', ?)", (OWNER,))
    return db


def discord_ready(db, *, enabled=True, paired=True, chat=True, settings=True):
    if enabled:
        line_care.mark(db, transport.DISCORD_MARK, "1")
    if paired:
        transport.link(db, OWNER, "discord", HIM)
    if chat:
        discord_routes.set_route(db, OWNER, "chat", CHAT)
    if settings:
        discord_routes.set_route(db, OWNER, "settings", SETTINGS)


def prefer(db, value):
    discord_routes.set_setting(db, OWNER, notify_route.SETTING, value)


def add_reminder(db, text, origin=""):
    with db:
        db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at, origin) "
                   "VALUES (?,?,?,?,?,?,?)", ("line", OWNER, text, NOW.timestamp() - 30, "none", 0, origin))


class Wire:
    """假的 LINE＋Discord：記下 LINE push、Discord 送出的訊息（頻道 ID、內容）。"""

    def __init__(self, discord_status=200):
        self.pushed, self.discord, self.typing, self.status = [], [], [], discord_status
        self.next = 900000000000000000

    def handler(self, request):
        path = request.url.path
        if path.endswith("/push"):
            self.pushed.append(json.loads(request.content))
            return httpx.Response(200, json={})
        if path.endswith(("/quota", "/consumption")):
            return httpx.Response(200, json={"type": "none", "totalUsage": 1})
        if "/channels/" in path and path.endswith("/typing"):
            self.typing.append(path)
            return httpx.Response(204)
        if "/channels/" in path and path.endswith("/messages") and request.method == "POST":
            if self.status >= 400:
                return httpx.Response(self.status, json={})
            self.next += 1
            body = json.loads(request.content)
            self.discord.append((path.split("/channels/")[1].split("/")[0], body.get("content", ""),
                                 body.get("components") or []))
            return httpx.Response(200, json={"id": str(self.next)})
        return httpx.Response(200, json={})

    def line_texts(self):
        return [message["text"] for push in self.pushed for message in push["messages"]]

    def channels(self):
        return [channel for channel, _, _ in self.discord]


def run(db, body, *, wire=None, discord=True, web=None):
    """在假 LINE／Discord 上跑 body(scheduler)；回傳 (wire, held, result)。"""
    wire = wire or Wire()
    held = []
    chan = discord_chan() if discord else None

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(wire.handler)) as http:
            scheduler = line_schedule.Scheduler(db, http, LineChannel(), web or FakeWebUI(),
                                                lambda db, c, s, text: held.append(text),
                                                discord=(lambda: chan))
            scheduler.care.tick = mock.AsyncMock()
            return await body(scheduler)
    with mock.patch.object(transport.DiscordTransport, "pause", mock.AsyncMock()), \
            mock.patch.object(transport.DiscordTransport, "sleep", mock.AsyncMock()):
        result = asyncio.run(go())
    return wire, held, result


async def tick(s):
    await s.tick(NOW)


def push_count(db):
    row = db.execute("SELECT count FROM push_usage WHERE month=?", (f"{line_schedule.now_taipei():%Y-%m}",)).fetchone()
    return row[0] if row else 0


class SettingTests(unittest.TestCase):
    def test_setting_name_choices_and_default(self):
        spec = discord_routes.SETTINGS["notify_channel"]
        self.assertEqual(spec[:2], ("主動訊息和通知送哪邊", ("Discord＋App", "Discord", "App")))
        db = database()
        self.assertEqual(notify_route.preference(db, OWNER), "Discord＋App")  # App 沒開時等於 Discord
        for gone in ("兩邊都送", "LINE"):
            self.assertEqual(discord_routes.set_setting(db, OWNER, "notify_channel", gone), "不認得這個選項。")
        self.assertEqual(discord_routes.set_setting(db, OWNER, "notify_channel", "IG"), "不認得這個選項。")

class ReminderTests(unittest.TestCase):
    def test_no_discord_connection_is_kept_for_retry(self):
        # 設定「只送 Discord」時，這台 bridge 沒有 Discord 連線也不退回 LINE：進重試佇列（不會消失）
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        add_reminder(db, "倒垃圾")
        wire, held, _ = run(db, tick, discord=False)
        self.assertEqual(wire.pushed, [])
        self.assertEqual(wire.discord, [])
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)

    def test_reminder_set_on_discord_rings_on_discord(self):
        """修之前：Discord 的 job sender 是 LINE 主人、home 是 line，存成 channel='line'，到點在 LINE 響。
        修之後記住 origin='discord'：到點送 #夥伴，不推 LINE、不吃推播額度。"""
        db = database()
        discord_ready(db)
        reply = {"ok": True, "when": "2026-11-28 10:30", "repeat": "none", "text": "開會"}
        token = line_schedule.ORIGIN.set("discord")
        try:
            asyncio.run(line_schedule.handle(db, FakeWebUI(reply), "line", OWNER, "/提醒 10:30 開會", now=NOW))
        finally:
            line_schedule.ORIGIN.reset(token)
        row = db.execute("SELECT channel, origin FROM reminders").fetchone()
        self.assertEqual((row["channel"], row["origin"]), ("line", "discord"))
        later = NOW.replace(minute=31)
        wire, _, _ = run(db, lambda s: s.tick(later))
        self.assertEqual(wire.pushed, [])
        self.assertEqual(wire.channels(), [CHAT])
        self.assertIn("開會", wire.discord[0][1])
        self.assertEqual(push_count(db), 0)

    def test_reminder_set_on_line_stores_empty_origin(self):
        db = database()
        reply = {"ok": True, "when": "2026-11-28 10:30", "repeat": "none", "text": "開會"}
        asyncio.run(line_schedule.handle(db, FakeWebUI(reply), "line", OWNER, "/提醒 10:30 開會", now=NOW))
        self.assertEqual(db.execute("SELECT origin FROM reminders").fetchone()[0], "")

    def test_preference_discord_sends_reminder_to_chat_channel(self):
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        add_reminder(db, "吃藥")
        wire, held, _ = run(db, tick)
        self.assertEqual(wire.pushed, [])
        self.assertEqual(wire.channels(), [CHAT])
        self.assertEqual(held, [])
        self.assertEqual(db.execute("SELECT done FROM reminders").fetchone()[0], 1)

    def test_discord_error_queues_for_retry_not_line(self):
        """只送 Discord 時 Discord 送不出去，不退回 LINE，放進重試佇列（舊版是退回 LINE）。"""
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        add_reminder(db, "吃藥")
        wire, held, _ = run(db, tick, wire=Wire(discord_status=500))
        self.assertEqual(wire.pushed, [])
        self.assertEqual(held, [])
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)

    def test_morning_report_follows_preference(self):
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        with db:
            db.execute("INSERT INTO morning_reports VALUES ('line', ?, 1, '09:30', '台北', '[]', '')", (OWNER,))
        import xl_life  # noqa: PLC0415  # 這裡測舊早報的送法
        xl_life.set_any(db, OWNER, "life_morning_mode", "old_report")

        async def body(s):
            with mock.patch.object(line_schedule, "build_morning", mock.AsyncMock(return_value="☀️ 早安報告")):
                await s.tick(NOW)
        wire, _, _ = run(db, body)
        self.assertEqual(wire.pushed, [])
        self.assertEqual([(c, t) for c, t, _ in wire.discord], [(CHAT, "☀️ 早安報告")])


class CareTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(line_deliver, "STANDBY_ON", None))

    def test_system_notice_goes_to_settings_and_is_cleaned_later(self):
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        wire, held, _ = run(db, lambda s: s.care.notice(OWNER, "⚠️ 服務連續 20 分鐘連不上"))
        self.assertEqual(wire.pushed, [])
        self.assertEqual(wire.channels(), [SETTINGS])
        rows = db.execute("SELECT channel_id, tier FROM discord_cleanup").fetchall()
        self.assertEqual([tuple(row) for row in rows], [(SETTINGS, "notice")])

    def test_notice_without_settings_channel_is_kept_for_retry(self):
        # 只送 Discord、#設定 沒登記：不退回 LINE，進重試佇列（等他登記 #設定 後重送）
        db = database()
        discord_ready(db, settings=False)
        prefer(db, "Discord")
        wire, _, _ = run(db, lambda s: s.care.notice(OWNER, "週報"))
        self.assertEqual(wire.line_texts(), [])
        self.assertEqual(wire.discord, [])
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)

    def test_standby_mode_holds_on_both_channels(self):
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        line_deliver.STANDBY_ON = lambda sender: True
        wire, held, _ = run(db, lambda s: s.care.notice(OWNER, "週報"))
        self.assertEqual((wire.pushed, wire.discord), ([], []))
        self.assertEqual(held, ["週報"])

        async def occasion(s):
            await s.care.proactive(OWNER, "🎉 生日快樂", "occasion")
        wire, held, _ = run(db, occasion)
        self.assertEqual((wire.pushed, wire.discord), ([], []))
        self.assertEqual(held, ["🎉 生日快樂"])

    def test_proactive_goes_to_chat_in_bubbles_and_throttle_is_shared(self):
        db = database()
        discord_ready(db)
        line_deliver.set_option(db, OWNER, "proactive_gap", "120")  # 預設不限；他自己選了間隔才擋（兩邊共用）
        prefer(db, "Discord")
        text = "🎉 今天是你的生日耶！\n\n祝你今天超順利，想吃什麼都去吃。\n\n晚上記得早點休息喔。"

        async def body(s):
            await s.care.proactive(OWNER, text, "occasion")
            await s.care.proactive(OWNER, "🗂 每月記憶回顧", "review")  # 間隔不夠：兩邊共用的冷卻擋下
        wire, held, _ = run(db, body)
        self.assertEqual(wire.pushed, [])
        self.assertEqual(set(wire.channels()), {CHAT})
        self.assertGreater(len(wire.discord), 1)  # 照聊天分段一則一則送
        self.assertEqual([t for _, t, _ in wire.discord], text.split("\n\n"))
        self.assertEqual(held, ["🗂 每月記憶回顧"])
        log = db.execute("SELECT channel, kind FROM proactive_log").fetchall()
        self.assertEqual([tuple(row) for row in log], [("discord", "occasion")])  # 記實際送的通道（冷卻照樣兩邊共用）

    def test_throttle_counts_line_and_discord_together(self):
        db = database()
        discord_ready(db)
        line_deliver.record_proactive(db, OWNER, "reachout")  # 剛在 LINE 主動傳過一則
        line_deliver.set_option(db, OWNER, "proactive_gap", "120")  # 預設不限；他自己選了間隔才擋（兩邊共用）
        prefer(db, "Discord")
        wire, held, _ = run(db, lambda s: s.care.proactive(OWNER, "🎉 紀念日", "occasion"))
        self.assertEqual((wire.pushed, wire.discord), ([], []))
        self.assertEqual(held, ["🎉 紀念日"])

    def test_backup_and_eval_alerts_use_settings_channel(self):
        db = database()
        discord_ready(db)
        prefer(db, "Discord")

        async def body(s):
            await s.notify("line", OWNER, "💾 備份有狀況")
        wire, _, _ = run(db, body)
        self.assertEqual(wire.channels(), [SETTINGS])
        import line_evals  # noqa: PLC0415
        seen = {}

        def start(db_, **kwargs):
            seen.update(kwargs)
            return True
        scheduler = types.SimpleNamespace(db=db, deliver="deliver", notify="notify")
        with mock.patch.object(line_evals, "start", start), mock.patch.object(line_evals, "ENABLED", True), \
                mock.patch.object(line_evals, "SUITES", {"search": ("a.py", "搜尋查證")}), \
                mock.patch.object(line_evals, "settings", lambda db_: {"auto": True, "day": NOW.weekday(),
                                                                         "model": "m"}):
            line_evals.maybe_run(scheduler, OWNER, NOW.replace(hour=23))
        self.assertEqual(seen.get("deliver"), "notify")

    def test_a_key_in_a_reminder_never_leaves_and_the_rest_does(self):
        key = "sk-" + "a" * 40
        db = database()
        discord_ready(db)
        wire, _, _ = run(db, lambda s: s.route("line", OWNER, f"記得換掉 {key} 這把"))
        sent = "".join(text for _, text, _ in wire.discord)
        self.assertNotIn(key, sent)
        self.assertIn("記得換掉", sent)

    def test_discord_copy_drops_line_words_for_notices(self):
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        wire, _, _ = run(db, lambda s: s.care.notice(OWNER, "從「☰ 功能」打開"))
        self.assertIn("#設定 的按鈕", wire.discord[0][1])


class ReachoutTests(unittest.TestCase):
    def test_send_proactive_goes_to_discord(self):
        db = database()
        discord_ready(db)
        prefer(db, "Discord")

        async def body(s):
            return await s.send_proactive(OWNER, "在幹嘛～剛剛想到你說的那家拉麵。")
        wire, _, ok = run(db, body)
        self.assertTrue(ok)
        self.assertEqual(wire.pushed, [])
        self.assertEqual(set(wire.channels()), {CHAT})
        self.assertEqual(push_count(db), 0)

    def test_send_proactive_queues_when_discord_fails(self):
        """Discord 送不出去不退回 LINE，放進重試佇列（舊版是退回 LINE）。"""
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        wire, _, ok = run(db, lambda s: s.send_proactive(OWNER, "在幹嘛～"), wire=Wire(discord_status=503))
        self.assertEqual(ok, ("discord",))
        self.assertEqual(wire.line_texts(), [])
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)


class PanelTests(unittest.TestCase):
    def test_line_card_unchanged_when_discord_off(self):
        db = database()
        card = line_panels.notify_card(db, "line", OWNER)
        self.assertNotIn("notify route", json.dumps(card, ensure_ascii=False))
        self.assertNotIn("送哪邊", json.dumps(card, ensure_ascii=False))

    def test_line_card_route_buttons_when_discord_on(self):
        db = database()
        discord_ready(db)
        card = json.dumps(line_panels.notify_card(db, "line", OWNER), ensure_ascii=False)
        self.assertIn("主動訊息和通知送哪邊", card)
        for key in ("with_app", "discord", "app"):
            self.assertIn(f"/ui notify route {key}", card)
        self.assertNotIn("/ui notify route line", card)
        self.assertNotIn("/ui notify route both", card)
        result = asyncio.run(line_panels.handle(db, FakeWebUI(), "line", OWNER, "/ui notify route discord"))
        self.assertEqual(notify_route.preference(db, OWNER), "Discord")
        self.assertIn("主動訊息和通知送哪邊：Discord", json.dumps(result, ensure_ascii=False))
        asyncio.run(line_panels.handle(db, FakeWebUI(), "line", OWNER, "/ui notify route both"))  # 舊訊息上的按鈕
        self.assertEqual(notify_route.preference(db, OWNER), "Discord")

    def test_line_card_route_refused_when_discord_off(self):
        db = database()
        prefer(db, "App")
        self.assertIn("Discord 沒有打開", line_panels.route_command(db, OWNER, "discord"))
        self.assertEqual(notify_route.preference(db, OWNER), "App")  # 沒有被改掉

    def test_web_panels_show_the_setting(self):
        import line_control_page  # noqa: PLC0415
        self.assertIn('keep("notify_channel")', line_control_page.PAGE)
        page = line_control_page.PAGE
        self.assertNotIn("到 80% LINE 提醒一次", page)
        self.assertNotIn("掉分就用 LINE 通知你", page)

    def test_web_panel_op_reaches_discord_op(self):
        import line_web_panel  # noqa: PLC0415
        calls = []

        async def discord_op(op, value):
            calls.append((op, value))
            return "ok"
        result = asyncio.run(line_web_panel.act(database(), None, OWNER, {"op": "notify_channel", "value": "Discord"},
                                                {"discord_op": discord_op}))
        self.assertEqual(calls, [("notify_channel", "Discord")])
        self.assertEqual(result, "ok")

    def test_spend_label_is_channel_neutral(self):
        import line_spend  # noqa: PLC0415
        self.assertNotIn("LINE", line_spend.SWITCH_LABELS["warn"])

    def test_discord_copy_and_help_point_to_the_setting(self):
        self.assertNotIn("目前從 LINE 送", "".join(new for _, new in discord_routes.COPY))
        self.assertNotIn("還是從 LINE 送", discord_routes.help_text())


if __name__ == "__main__":
    unittest.main()

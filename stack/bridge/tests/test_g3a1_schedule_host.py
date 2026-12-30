"""排程宿主：排程不再掛在 LINE 底下（schedule_host）。

必測：
- 沒有 LINE token、只有 Discord 主人：提醒（新增／刪除／觸發）、到價、生日、健康警示、看門狗、備份、
  改檔備份清理、social_feed 都會觸發；她的生活、主動找你照樣被叫到。
- 只有 LINE：行為和現在一樣（送 LINE、暫存在 LINE、通道選擇和 notify_route 一模一樣）。
- 兩個都有：宿主只有一個，不會重複推。
- 每週提醒（在 Discord 設的）會送到 Discord #夥伴，下一次排到下一週。
全部用 :memory: 資料庫、假 ID、httpx.MockTransport：不連 LINE、不打 Discord API、不讀線上資料庫。"""
import asyncio
import inspect
import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_routes  # noqa: E402
import line_inner  # noqa: E402
import line_authz  # noqa: E402
import line_care  # noqa: E402
import line_deliver  # noqa: E402
import line_evals  # noqa: E402
import line_memory  # noqa: E402
import xl_quick  # noqa: E402
import line_memory_backup  # noqa: E402
import line_idle  # noqa: E402
import line_ownlife  # noqa: E402
import line_schedule  # noqa: E402
import notify_route  # noqa: E402
import schedule_host  # noqa: E402
import social_feed  # noqa: E402
import transport  # noqa: E402
import xl_host  # noqa: E402
from test_line_care import CareWeb, FakeBooster  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

OWNER = "Uowner-g3a1"
CHAT = "731111111111111111"
SETTINGS = "732222222222222222"
HIM = "734444444444444444"
NOW = datetime(2026, 11, 15, 10, 0, tzinfo=TAIPEI)


class LineChannel:
    name = "line"

    def __init__(self, token="tok-line", owner=""):
        self.token, self.owner = token, owner


def discord_chan():
    return types.SimpleNamespace(name="discord", token="tok-discord-g3a1-SECRET")


def database(*, line_owner=True, discord=True, settings=True):
    """line_owner：owners 表有 LINE 主人；discord：Discord 已開、已配對、#夥伴／#設定 已登記。"""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
    if line_owner:
        db.execute("INSERT INTO owners VALUES ('line', ?)", (OWNER,))
    if discord:
        line_care.mark(db, transport.DISCORD_MARK, "1")
        transport.link(db, OWNER, "discord", HIM)
        discord_routes.set_route(db, OWNER, "chat", CHAT)
        if settings:
            discord_routes.set_route(db, OWNER, "settings", SETTINGS)
    return db


def prefer(db, value):
    discord_routes.set_setting(db, OWNER, notify_route.SETTING, value)


def add_reminder(db, text, due, repeat="none", origin=""):
    with db:
        return db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at, origin) "
                          "VALUES (?,?,?,?,?,?,?)", ("line", OWNER, text, due, repeat, 0, origin)).lastrowid


class Wire:
    """假的 LINE＋Discord＋健康檢查：記下 LINE push、Discord 送出的訊息（頻道 ID、內容）。"""

    def __init__(self, health=200):
        self.pushed, self.discord, self.health = [], [], health
        self.next = 900000000000000000

    def handler(self, request):
        path = request.url.path
        if path.endswith("/push"):
            self.pushed.append(json.loads(request.content))
            return httpx.Response(200, json={})
        if path.endswith(("/quota", "/consumption")):
            return httpx.Response(200, json={"type": "none", "totalUsage": 1})
        if "/channels/" in path and path.endswith("/typing"):
            return httpx.Response(204)
        if "/channels/" in path and path.endswith("/messages") and request.method == "POST":
            self.next += 1
            body = json.loads(request.content)
            self.discord.append((path.split("/channels/")[1].split("/")[0], body.get("content", "")))
            return httpx.Response(200, json={"id": str(self.next)})
        if path.endswith(("/health", "/healthz")):
            return httpx.Response(self.health)
        return httpx.Response(200, json={})

    def line_texts(self):
        return [message["text"] for push in self.pushed for message in push["messages"]]

    def channels(self):
        return [channel for channel, _ in self.discord]

    def texts(self, channel=None):
        return [text for chan, text in self.discord if channel is None or chan == channel]


def run(db, body, *, line=None, discord=True, web=None, wire=None, quiet=True):
    """在假 LINE／Discord 上建排程跑 body(scheduler)；回傳 (wire, held, result)。
    line=None：沒有 LINE token（LINE 拿掉）；quiet：care／reachout 的 tick 換成假的（只測提醒、route）。"""
    transport.DISCORD_RECENT.clear()  # 8 秒內同文去重是模組層級的：每個測試各自乾淨
    wire = wire or Wire()
    held = []
    chan = discord_chan() if discord else None

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(wire.handler)) as http:
            scheduler = line_schedule.Scheduler(db, http, line or LineChannel(token=""), web or CareWeb(),
                                                lambda db_, c, s, text: held.append((c, text)),
                                                discord=(lambda: chan))
            if quiet:
                scheduler.care.tick = mock.AsyncMock()
            return await body(scheduler)
    with mock.patch.object(transport.DiscordTransport, "pause", mock.AsyncMock()), \
            mock.patch.object(transport.DiscordTransport, "sleep", mock.AsyncMock()):
        result = asyncio.run(go())
    return wire, held, result


def due_now(now=NOW):
    return now.timestamp() - 30


class OwnerTests(unittest.TestCase):
    def test_discord_owner_first(self):
        db = database(line_owner=False)
        self.assertEqual(schedule_host.owner(db), OWNER)
        self.assertIsNone(schedule_host.owner(database(line_owner=False, discord=False)))

    def test_line_owner_when_no_discord(self):
        db = database(discord=False)
        self.assertEqual(schedule_host.owner(db), OWNER)
        self.assertEqual(schedule_host.owner(db, LineChannel(owner="Uenv")), "Uenv")  # LINE_OWNER 設定值優先（同以前）

    def test_same_principal_both_ways_and_settings_unchanged(self):
        """現有資料：Discord 身分對到的 principal 就是 LINE 主人 ID，設定讀到的是同一份（channel='line'）。"""
        db = database()
        line_authz.set_option(db, OWNER, "dsh_undo_days", "7")
        line_only = database(discord=False)
        line_authz.set_option(line_only, OWNER, "dsh_undo_days", "7")
        self.assertEqual(schedule_host.owner(db), schedule_host.owner(line_only))
        self.assertEqual(line_authz.setting(db, schedule_host.owner(db), "dsh_undo_days"), "7")
        rows = db.execute("SELECT channel, sender FROM inner_settings WHERE name='dsh_undo_days'").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("line", OWNER)])

    def test_many_discord_principals_prefers_registered_owner(self):
        db = database()
        transport.link(db, "Uother", "discord", "799999999999999999", now=time.time() + 10)
        self.assertEqual(schedule_host.owner(db), OWNER)

    def test_no_tables_is_none(self):
        db = sqlite3.connect(":memory:")
        self.assertIsNone(schedule_host.owner(db))

    def test_care_owner_uses_host(self):
        db = database(line_owner=False)
        _, _, owner = run(db, lambda s: asyncio.sleep(0, s.care.owner()))
        self.assertEqual(owner, OWNER)


class HostWiringTests(unittest.TestCase):
    # schedule_host.start 會依環境變數打開三個模組旗標；測完一定要還原，
    # 否則後面的測試（例如 test_line_care）會真的去跑每週評測而卡住。
    def setUp(self):
        for mod in (line_evals, line_ownlife, social_feed):
            patcher = mock.patch.object(mod, "ENABLED", mod.ENABLED)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_start_without_line_token_builds_one_scheduler(self):
        state = types.SimpleNamespace()
        fake_app = types.SimpleNamespace(state=state)
        db = database()
        tasks = schedule_host.start(fake_app, db, None, {"line": LineChannel(token="")}, CareWeb(), None,
                                    hold=lambda *a: None, discord=lambda: discord_chan(), run=False)
        self.assertEqual(tasks, [])
        self.assertIsInstance(state.scheduler, line_schedule.Scheduler)

    def test_start_without_line_channel_at_all(self):
        state = types.SimpleNamespace()
        schedule_host.start(types.SimpleNamespace(state=state), database(), None, {}, CareWeb(), None,
                            hold=lambda *a: None, discord=lambda: discord_chan(), run=False)
        self.assertIsNone(state.scheduler.channel)

    def test_no_webui_still_builds_scheduler(self):
        """沒有 Open WebUI 也建排程宿主（以前這裡斷言「不建」，現在是相反的行為）。"""
        import last_heard
        import xl_base
        saved = (last_heard.ARCHIVE, last_heard.OWNER, last_heard.BRIDGE)
        self.addCleanup(lambda: last_heard.configure(*saved))
        state = types.SimpleNamespace()
        self.assertEqual(schedule_host.start(types.SimpleNamespace(state=state), database(), None, {}, None, None,
                                             hold=None, discord=None, run=False), [])
        self.assertIsInstance(state.scheduler.webui, xl_base.Host)

    def test_lifespan_starts_host_once(self):
        source = inspect.getsource(app.lifespan)
        self.assertEqual(source.count("schedule_host_tasks("), 1)
        self.assertNotIn("line_schedule.Scheduler(", inspect.getsource(app))
        self.assertIn("schedule_host.owner(db, channels.get(\"line\"))", source)  # 改檔備份清理不再用 LINE 通道

class DiscordOnlyReminderTests(unittest.TestCase):
    """沒有 LINE token、只有 Discord 主人（owners 表沒有 LINE 主人）。"""

    def test_reminder_fires_on_discord_chat_even_with_line_preference(self):
        db = database(line_owner=False)
        add_reminder(db, "繳電話費", due_now())
        wire, held, _ = run(db, lambda s: s.tick(NOW))
        self.assertEqual(wire.pushed, [])
        self.assertEqual(wire.channels(), [CHAT])
        self.assertIn("繳電話費", wire.texts()[0])
        self.assertEqual(held, [])
        self.assertEqual(db.execute("SELECT done FROM reminders").fetchone()[0], 1)

    def test_add_and_cancel_reminder_through_discord(self):
        db = database(line_owner=False)
        web = CareWeb()
        parsed = {"ok": True, "when": "2026-11-15 18:00", "repeat": "none", "text": "倒垃圾"}

        async def body(s):
            token = line_schedule.ORIGIN.set("discord")
            try:
                with mock.patch.object(xl_quick, "ask_json", mock.AsyncMock(return_value=parsed)):
                    added = await line_schedule.handle(db, web, "line", OWNER, "/提醒 晚上六點 倒垃圾", now=NOW)
            finally:
                line_schedule.ORIGIN.reset(token)
            row = db.execute("SELECT id, origin, done FROM reminders").fetchone()
            listed = line_schedule.list_reminders(db, "line", OWNER)
            cancelled = await line_schedule.handle(db, web, "line", OWNER, f"取消提醒 {row['id']}", now=NOW)
            return added, tuple(row), listed, cancelled
        _, _, (added, row, listed, cancelled) = run(db, body)
        self.assertIn("記下來了", added)
        self.assertEqual(row[1:], ("discord", 0))
        self.assertIn("倒垃圾", listed)
        self.assertEqual(db.execute("SELECT done FROM reminders").fetchone()[0], 1)
        self.assertTrue(cancelled)

    def test_weekly_reminder_set_in_discord(self):
        """每週一 09:00 倒垃圾（在 Discord 設的）→ 送 Discord #夥伴，下一次排到下週一 09:00。"""
        db = database(line_owner=False)
        monday = datetime(2026, 12, 14, 9, 0, tzinfo=TAIPEI)
        self.assertEqual(monday.weekday(), 0)
        add_reminder(db, "倒垃圾", monday.timestamp(), repeat="weekly", origin="discord")
        wire, held, _ = run(db, lambda s: s.tick(monday + timedelta(seconds=30)))
        self.assertEqual(wire.channels(), [CHAT])
        self.assertIn("倒垃圾", wire.texts()[0])
        self.assertEqual((wire.pushed, held), ([], []))
        row = db.execute("SELECT due, done FROM reminders").fetchone()
        self.assertEqual(row["done"], 0)
        self.assertEqual(datetime.fromtimestamp(row["due"], TAIPEI), monday + timedelta(days=7))

    def test_weekly_reminder_goes_to_discord_with_line_too(self):
        """LINE 還在時：在 Discord 設的提醒送 Discord，不送 LINE。"""
        db = database()
        monday = datetime(2026, 12, 14, 9, 0, tzinfo=TAIPEI)
        add_reminder(db, "倒垃圾", monday.timestamp(), repeat="weekly", origin="discord")
        wire, _, _ = run(db, lambda s: s.tick(monday + timedelta(seconds=30)), line=LineChannel())
        self.assertEqual(wire.channels(), [CHAT])
        self.assertEqual(wire.pushed, [])

    def test_morning_report_tick_not_broken(self):
        """早報不搬：宿主 tick 照樣跑早報那段，沒有早報設定時不出錯、後面照跑。"""
        db = database(line_owner=False)
        wire, _, _ = run(db, lambda s: s.tick(NOW))
        self.assertEqual((wire.pushed, wire.discord), ([], []))


class DiscordOnlyCareTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(line_deliver, "STANDBY_ON", None))

    def tick_care(self, db, web, *, now=NOW, ticks=1, wire=None):
        async def body(s):
            for _ in range(ticks):
                s.care._last_health = time.time()  # 這裡只看到價和紀念日
                s.care._last_alert = 0
                s.care._last_spend = time.time()
                s.care.start_daily = lambda *a: None
                with mock.patch("line_evals.maybe_run", lambda *a: None):
                    await s.care.tick(now)
        return run(db, body, web=web, wire=wire, quiet=False)

    def test_price_alert_fires_once_on_discord(self):
        db = database(line_owner=False)
        with db:
            db.execute("INSERT INTO price_alerts (channel, sender, symbol, label, op, target, created_at) "
                       "VALUES ('line',?,'2330.TW','台積電','above',1400,0)", (OWNER,))
        wire, held, _ = self.tick_care(db, CareWeb(FakeBooster(1450)), ticks=2)
        alerts = [t for t in wire.texts(CHAT) if "台積電" in t]
        self.assertEqual(len(alerts), 1)
        self.assertEqual((wire.pushed, held), ([], []))

    def test_birthday_is_a_fact_for_her_not_a_ready_made_greeting(self):
        db = database(line_owner=False)
        import xl_bond  # noqa: PLC0415
        xl_bond.add(db, OWNER, "him", "使用者的生日是 11 月 15 日", day="2026-11-15", yearly=True, check_standby=False)
        web = CareWeb(memories=[])
        wire, held, _ = self.tick_care(db, web, ticks=2)
        self.assertEqual(wire.texts(CHAT), [])
        self.assertIn("使用者的生日是 11 月 15 日", db.execute("SELECT value FROM xl_idle_state WHERE key='occasions'").fetchone()[0])
        self.assertEqual(wire.pushed, [])
        self.assertEqual(line_care.mark(db, "occasions"), "2026-11-15")

    def test_health_alert_goes_to_settings_channel(self):
        db = database(line_owner=False)
        state = {"health": 503}
        wire = Wire()
        wire_handler = wire.handler

        def handler(request):
            if request.url.path.endswith(("/health", "/healthz")):
                return httpx.Response(state["health"], json={"ok": state["health"] == 200})
            return wire_handler(request)
        wire.handler = handler
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        token = Path(folder.name) / "host-token.txt"
        token.write_text("t" * 40, encoding="utf-8")

        async def body(s):
            for health in (503, 503, 503, 200):
                state["health"] = health
                with mock.patch.object(line_care, "WATCHDOG_LOG", os.devnull), \
                        mock.patch.object(xl_host, "TOKEN_PATH", token):
                    await s.care.health(NOW)
        wire, held, _ = run(db, body, wire=wire)
        down = [t for t in wire.texts(SETTINGS) if "連不上" in t]
        back = [t for t in wire.texts(SETTINGS) if "恢復正常" in t]
        self.assertEqual((len(down), len(back)), (1, 1))  # 大腦（xl-host）一次；搜尋不再是一台要檢查的服務
        self.assertEqual(wire.texts(CHAT), [])
        self.assertEqual((wire.pushed, held), ([], []))

    def test_watchdog_three_restarts_notice_to_settings(self):
        db = database(line_owner=False)
        now = datetime.now(TAIPEI)
        folder = tempfile.mkdtemp(prefix="g3a1_wd_")
        log = os.path.join(folder, "watchdog.log")
        with open(log, "w", encoding="utf-8") as handle:
            for minutes in (40, 25, 5):
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now.timestamp() - minutes * 60))
                handle.write(f"{stamp} bridge=down action=restart(bridge)\n")
        try:
            with mock.patch.object(line_care, "WATCHDOG_LOG", log):
                wire, held, _ = run(db, lambda s: s.care.watchdog_alert(now))
        finally:
            os.remove(log)
            os.rmdir(folder)
        self.assertEqual(wire.channels(), [SETTINGS])
        self.assertIn("看門狗重新啟動了 3 次", wire.texts()[0])
        self.assertEqual((wire.pushed, held), ([], []))

    def test_standby_mode_holds_notice_on_discord(self):
        db = database(line_owner=False)
        line_deliver.STANDBY_ON = lambda sender: True
        wire, held, _ = run(db, lambda s: s.care.notice(OWNER, "⚠️ 服務連不上"))
        self.assertEqual((wire.pushed, wire.discord), ([], []))
        self.assertEqual(held, [("discord", "⚠️ 服務連不上")])

    def test_backup_runs_for_discord_owner_and_alerts_settings(self):
        """每日備份用 Discord 主人跑；有項目放棄、記憶驟減的通知送 #設定。"""
        db = database(line_owner=False)
        seen = {}

        async def run_item(db_, webui, item, day):
            seen.setdefault("items", []).append(item)
            if item == "memories":
                return True, (100, 10)  # 記憶從 100 條變 10 條
            return False, None

        async def body(s):
            with mock.patch.object(line_memory_backup, "run_item", run_item), \
                    mock.patch.object(line_memory_backup, "TRIES", 1):
                s.care.start_daily(s.care.owner(), NOW.replace(hour=5))
                await s.care._daily
        with mock.patch.object(line_care.Care, "spend_stopped", lambda *a: True):
            wire, held, _ = run(db, body)
        self.assertIn("memories", seen["items"])
        settings = wire.texts(SETTINGS)
        self.assertTrue(any("備份有狀況" in t for t in settings))
        self.assertTrue(any("記憶數量從 100 條變成 10 條" in t for t in settings))
        self.assertEqual((wire.pushed, held), ([], []))

    def test_backup_daily_gets_principal_owner(self):
        db = database(line_owner=False)
        daily = mock.AsyncMock(return_value=None)

        async def body(s):
            with mock.patch.object(line_memory_backup, "daily", daily):
                await s.care.daily(s.care.owner(), NOW.replace(hour=2))
        run(db, body, web=types.SimpleNamespace(model="m", url="http://owui", booster=None, http=None))
        self.assertEqual(daily.call_args.args[1], OWNER)


class DiscordOnlyHostTickTests(unittest.TestCase):
    def test_full_tick_calls_every_part_with_discord_owner(self):
        """宿主一輪：提醒 → 早報 → care（到價、健康、每日、評測、紀念日…）→ 閒時的她（line_idle）→ social_feed，主人都是 Discord 主人。"""
        db = database(line_owner=False)
        calls = {}

        async def body(s):
            s.care.price_alerts = mock.AsyncMock()
            s.care.health = mock.AsyncMock()
            s.care.start_daily = lambda owner, now: calls.setdefault("daily", owner)
            s.care.spend_warn = mock.AsyncMock()
            with mock.patch("line_evals.maybe_run", lambda sched, owner, now: calls.setdefault("evals", owner)), \
                    mock.patch.object(line_idle, "kick", lambda sched, now: calls.setdefault("idle", sched)), \
                    mock.patch.object(social_feed, "kick", lambda sched, now: calls.setdefault("social", sched)):
                await s.tick(NOW)
            calls["price"] = s.care.price_alerts.await_count
            calls["health"] = s.care.health.await_count
            calls["spend"] = s.care.spend_warn.call_args.args[0]
            return s
        _, _, scheduler = run(db, body, quiet=False)
        self.assertEqual((calls["daily"], calls["evals"], calls["spend"]), (OWNER,) * 3)
        self.assertEqual((calls["price"], calls["health"]), (1, 1))
        self.assertIs(calls["idle"], scheduler)
        self.assertIs(calls["social"], scheduler)

    def test_social_feed_kick_runs_for_discord_owner(self):
        db = database(line_owner=False)
        run_once = mock.AsyncMock()

        async def body(s):
            with mock.patch.object(social_feed, "ENABLED", True), \
                    mock.patch.object(social_feed, "run_once", run_once), \
                    mock.patch.object(social_feed, "gaming", lambda: False), \
                    mock.patch.object(social_feed, "due", lambda *a: True), \
                    mock.patch.object(line_ownlife, "is_on", lambda *a: True):
                social_feed.kick(s, NOW)
                await social_feed._TASK
        try:
            run(db, body)
        finally:
            social_feed._TASK = None
        self.assertEqual(run_once.call_args.args[2], OWNER)

    def test_undo_cleaner_reads_discord_owner_setting(self):
        db = database(line_owner=False)
        line_authz.set_option(db, OWNER, "dsh_undo_days", "9")
        seen = []

        async def stop(_):
            raise asyncio.CancelledError

        async def go():
            with mock.patch.object(line_authz, "clean_undo_daily", lambda days: seen.append(days) or 0), \
                    mock.patch.object(app.asyncio, "sleep", stop):
                with self.assertRaises(asyncio.CancelledError):
                    await app.undo_cleaner(db, lambda: schedule_host.owner(db, None))
        asyncio.run(go())
        self.assertEqual(seen, [9])

    def test_undo_cleaner_old_call_with_line_channel_still_works(self):
        db = database(discord=False)
        line_authz.set_option(db, OWNER, "dsh_undo_days", "5")
        seen = []

        async def stop(_):
            raise asyncio.CancelledError

        async def go():
            with mock.patch.object(line_authz, "clean_undo_daily", lambda days: seen.append(days) or 0), \
                    mock.patch.object(app.asyncio, "sleep", stop):
                with self.assertRaises(asyncio.CancelledError):
                    await app.undo_cleaner(db, LineChannel())
        asyncio.run(go())
        self.assertEqual(seen, [5])


class OwnerUnchangedTests(unittest.TestCase):
    """主人的代號還是那一列 LINE 的（owners 表），和送去哪裡無關。"""

    def test_standby_hold_is_kept_for_discord(self):
        db = database(discord=False)
        with mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: True):
            _, held, _ = run(db, lambda s: s.care.notice(OWNER, "週報"), line=LineChannel(), discord=False)
        self.assertEqual(held, [("discord", "週報")])

    def test_care_owner_same_as_before(self):
        db = database(discord=False)
        _, _, owner = run(db, lambda s: asyncio.sleep(0, s.care.owner()), line=LineChannel(), discord=False)
        self.assertEqual(owner, OWNER)
        _, _, owner = run(db, lambda s: asyncio.sleep(0, s.care.owner()), line=LineChannel(owner="Uenv"),
                          discord=False)
        self.assertEqual(owner, "Uenv")

    def test_restart_note_still_held_for_line_owner(self):
        src = inspect.getsource(app.mark_interrupted)
        self.assertIn("schedule_host.owner(db, channels.get(\"line\"))", src)


class BothChannelsNoDuplicateTests(unittest.TestCase):
    def test_preference_discord_sends_only_discord(self):
        db = database()
        prefer(db, "Discord")
        add_reminder(db, "繳電話費", due_now())

        async def body(s):
            await s.tick(NOW)
            await s.tick(NOW + timedelta(seconds=30))
        wire, held, _ = run(db, body, line=LineChannel())
        self.assertEqual(wire.channels(), [CHAT])
        self.assertEqual((wire.pushed, held), ([], []))

    def test_old_line_only_value_sends_only_discord(self):
        db = database()
        line_inner.set_setting(db, OWNER, notify_route.SETTING, "LINE")  # 以前存的值讀到當 Discord
        add_reminder(db, "繳電話費", due_now())

        async def body(s):
            await s.tick(NOW)
            await s.tick(NOW + timedelta(seconds=30))
        wire, held, _ = run(db, body, line=LineChannel())
        self.assertEqual(wire.channels(), [CHAT])
        self.assertEqual((wire.pushed, held), ([], []))

    def test_notice_both_present_goes_once(self):
        db = database()
        prefer(db, "Discord")
        wire, _, _ = run(db, lambda s: s.notify("line", OWNER, "💾 備份有狀況"), line=LineChannel())
        self.assertEqual(wire.channels(), [SETTINGS])
        self.assertEqual(wire.pushed, [])


from sched_flags import setUpModule, tearDownModule  # noqa: E402,F401  # 排程模組開關跑完還原


if __name__ == "__main__":
    unittest.main()

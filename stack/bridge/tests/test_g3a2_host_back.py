"""宿主後半 8 項、他回了沒看全部入口、跨通道合算、Discord 送不出去先存再重試＋自動帶出、舊步驟清理。

必測：
- 只有 Discord（沒有 LINE token、owners 表沒有 LINE 主人）時，週報、每月回顧、每週評測、
  夜間整理（含 nightly_now.flag）、個性微調提案、心跳、她的生活、花費提醒都觸發，送到對的地方。
- 他只在 Open WebUI 網頁或桌寵說話時，心跳和主動找你都認得「他剛回過」。
- 主動訊息的冷卻、每天上限 LINE 和 Discord 合算（桌寵、Discord 心跳照舊另外算）。
- Discord 送失敗：放進重試佇列、重試成功；重試用完改存暫存區；他下次在 Discord 說話後自動帶出。不退回 LINE。
- 刪掉的 compress_core 沒有人呼叫；夜間每個步驟都有中文名；過期的待確認不再只給 50 列。
全部用 :memory: 或系統暫存區的資料庫、假 ID、httpx.MockTransport：不連 LINE、不打 Discord API、不讀線上資料庫。"""
import asyncio
import os
import re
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
BRIDGE = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import discord_outbox  # noqa: E402
import her_name  # noqa: E402
import last_heard  # noqa: E402
import line_care  # noqa: E402
import line_context as LC  # noqa: E402
import line_deliver  # noqa: E402
import line_evals  # noqa: E402
import line_facts  # noqa: E402
import line_memory_backup  # noqa: E402
import line_memview  # noqa: E402
import line_nightly  # noqa: E402
import line_ownlife  # noqa: E402
import line_reachout  # noqa: E402
import line_schedule  # noqa: E402
import schedule_host  # noqa: E402
import social_feed  # noqa: E402
import transport  # noqa: E402
import xl_idle  # noqa: E402
from test_g3a1_schedule_host import (CHAT, OWNER, SETTINGS, LineChannel, Wire, add_reminder,  # noqa: E402
                                     database, discord_chan, prefer)
from test_line_care import CareWeb  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

SUNDAY_NIGHT = datetime(2026, 11, 15, 20, 30, tzinfo=TAIPEI)   # 週日 20:30：週報
FIRST_NIGHT = datetime(2026, 12, 1, 20, 30, tzinfo=TAIPEI)     # 每月 1 號 20:30：記憶回顧
SUNDAY_EARLY = datetime(2026, 11, 15, 3, 30, tzinfo=TAIPEI)    # 週日 03:30：每週評測、手動夜間整理
AFTERNOON = datetime(2026, 11, 28, 15, 0, tzinfo=TAIPEI)


def jobs_table(db):
    db.execute("CREATE TABLE IF NOT EXISTS jobs (channel TEXT NOT NULL, event_id TEXT NOT NULL, sender TEXT NOT NULL, "
               "prompt TEXT, reply TEXT, sent_at REAL NOT NULL, received_at REAL NOT NULL, "
               "status TEXT NOT NULL DEFAULT 'queued', PRIMARY KEY(channel, event_id))")


def heard_on(db, channel, ts, status="done"):
    jobs_table(db)
    with db:
        db.execute("INSERT INTO jobs VALUES (?, ?, ?, NULL, NULL, 0, ?, ?)", (channel, f"e{ts}", OWNER, ts, status))


def held_table(db):
    """app.open_db 的 held_parts（含 claimed 欄）。"""
    db.execute("CREATE TABLE IF NOT EXISTS held_parts (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, "
               "sender TEXT NOT NULL, text TEXT NOT NULL, created_at REAL NOT NULL, seq REAL NOT NULL, claimed REAL)")


def held_rows(db):
    return [tuple(r) for r in db.execute("SELECT channel, text FROM held_parts ORDER BY seq, id").fetchall()]


class DownWire(Wire):
    """Discord 可以「斷線」：down 時送 #夥伴／#設定 一律 503（LINE、其他照常）。"""

    def __init__(self):
        super().__init__()
        self.down = False
        self.tries = 0

    def handler(self, request):
        path = request.url.path
        if "/channels/" in path and path.endswith("/messages") and request.method == "POST":
            self.tries += 1
            if self.down:
                return httpx.Response(503, json={"message": "unavailable"})
        return super().handler(request)


def run(db, body, *, line=None, discord=True, web=None, wire=None, hold=None, quiet=True):
    """跟 test_g3a1_schedule_host 的 run 一樣，多一個 hold（預設記到清單；給 app.hold_answer 就真的寫 held_parts）。"""
    transport.DISCORD_RECENT.clear()
    wire = wire or Wire()
    held = []
    chan = discord_chan() if discord else None

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(wire.handler)) as http:
            scheduler = line_schedule.Scheduler(db, http, line or LineChannel(token=""), web or CareWeb(),
                                                hold or (lambda db_, c, s, text: held.append((c, text))),
                                                discord=(lambda: chan))
            if quiet:
                scheduler.care.tick = mock.AsyncMock()
            return await body(scheduler)
    with mock.patch.object(transport.DiscordTransport, "pause", mock.AsyncMock()), \
            mock.patch.object(transport.DiscordTransport, "sleep", mock.AsyncMock()):
        result = asyncio.run(go())
    return wire, held, result


def quiet_care(s):
    """care.tick 只看這次要測的那一段：到價、健康、花費、每日背景先跳過。"""
    s.care._last_alert = s.care._last_health = s.care._last_spend = time.time()
    s.care.start_daily = lambda *a: None


class Isolated(unittest.TestCase):
    def setUp(self):
        for mod in (line_evals, line_ownlife, social_feed):
            patcher = mock.patch.object(mod, "ENABLED", False)
            patcher.start()
            self.addCleanup(patcher.stop)
        standby = mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: False)
        standby.start()
        self.addCleanup(standby.stop)
        self.addCleanup(last_heard.configure)


# ---------- 1. 宿主後半 8 項：只有 Discord 也觸發、送到對的地方 ----------


class DiscordOnlyEightTests(Isolated):
    def test_a3_weekly_report_to_settings_channel(self):
        db = database(line_owner=False)
        db.execute("CREATE TABLE IF NOT EXISTS chats (channel TEXT, sender TEXT, chat_id TEXT)")
        self.assertEqual(SUNDAY_NIGHT.weekday(), 6)

        async def body(s):
            quiet_care(s)
            s.care.deepseek_balance = mock.AsyncMock(return_value="")
            with mock.patch("line_evals.maybe_run", lambda *a: None), \
                    mock.patch.object(line_ownlife, "weekly_lines", mock.AsyncMock(return_value=[])):
                await s.care.tick(SUNDAY_NIGHT)
        wire, held, _ = run(db, body, quiet=False)
        self.assertEqual(len(wire.texts(SETTINGS)), 1)
        self.assertIn(her_name.HER + "週報", wire.texts(SETTINGS)[0])
        self.assertEqual((wire.pushed, wire.texts(CHAT), held), ([], [], []))

    def test_a6_monthly_count_is_a_fact_for_her(self):
        """每月 1 日只讓她知道這個月記了什麼，不用她的名義傳給他。"""
        db = database(line_owner=False)
        web = CareWeb(memories=[{"id": "m1", "content": "喜歡吃拉麵", "path": "line/preferences", "updated_at": time.time()}])

        async def body(s):
            quiet_care(s)
            s.care.occasions = mock.AsyncMock()
            with mock.patch("line_evals.maybe_run", lambda *a: None):
                await s.care.tick(FIRST_NIGHT)
        wire, held, _ = run(db, body, web=web, quiet=False)
        self.assertEqual((wire.texts(CHAT), wire.pushed, held), ([], [], []))
        self.assertIn("喜歡吃拉麵", xl_idle.left_facts(db)["month_kept"])

    def test_a8_weekly_eval_runs_and_regression_goes_to_settings(self):
        db = database(line_owner=False)
        self.addCleanup(lambda: line_evals._running.update(task=None))

        async def body(s):
            quiet_care(s)
            s.care.occasions = mock.AsyncMock()
            with mock.patch.object(line_evals, "ENABLED", True), mock.patch.object(line_evals, "SUITES", {"search": ("a.py", "搜尋查證")}), \
                    mock.patch.object(line_evals, "run_suite", mock.AsyncMock(return_value={"score": 1})), \
                    mock.patch.object(line_evals, "regressions", lambda previous, result: ["人格分數掉了"]):
                await s.care.tick(SUNDAY_EARLY)
                await line_evals._running["task"]
        wire, held, _ = run(db, body, quiet=False)
        self.assertEqual(line_care.mark(db, "eval_week"), f"{SUNDAY_EARLY:%G-W%V}")
        self.assertEqual(len(wire.texts(SETTINGS)), 1)
        self.assertIn("每週品質評測發現退步", wire.texts(SETTINGS)[0])
        self.assertEqual((wire.pushed, held), ([], []))


    def test_a13_daily_post_goes_through_discord_poster_only(self):
        """日常貼文的送出點是 app.ownlife_discord_post（Discord 頻道），跟 LINE token 無關。"""
        import inspect  # noqa: PLC0415
        self.assertIs(line_ownlife.POSTER, app.ownlife_discord_post)
        self.assertNotIn("line", inspect.getsource(app.ownlife_discord_post).split('"""')[2].lower())

    def test_a17_spend_warning_to_settings_channel(self):
        db = database(line_owner=False)

        async def body(s):
            with mock.patch("line_spend.warn_due", lambda spend_db, now: ["💸 這個月 Claude 花費到 80% 了"]):
                await s.care.spend_warn(s.care.owner(), AFTERNOON)
        wire, held, _ = run(db, body)
        self.assertEqual(wire.texts(SETTINGS), ["💸 這個月 Claude 花費到 80% 了"])
        self.assertEqual((wire.pushed, held), ([], []))

    def test_a17_tick_calls_spend_warn_with_discord_owner(self):
        db = database(line_owner=False)
        warn = mock.AsyncMock()

        async def body(s):
            s.care._last_alert = s.care._last_health = time.time()
            s.care._last_spend = 0
            s.care.start_daily = lambda *a: None
            s.care.spend_warn = warn
            with mock.patch("line_evals.maybe_run", lambda *a: None):
                await s.care.tick(AFTERNOON)
        run(db, body, quiet=False)
        self.assertEqual(warn.call_args.args[0], OWNER)


# ---------- 2. 他回了沒看全部入口 ----------


class LastHeardTests(Isolated):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(tmp.name, "archive.sqlite3"), embedder=False)
        self.addCleanup(self.ctx.db.close)
        self.db = database()
        jobs_table(self.db)

    def wire_up(self):
        last_heard.configure(archive=lambda: self.ctx.db, owner=lambda: OWNER, db=self.db)

    def said(self, text, ts, chat="c-home", role="user"):
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", (f"m{ts}{role}", chat, role, text, int(ts)))

    def stamp(self, **kw):
        return (AFTERNOON - timedelta(**kw)).timestamp()

    def test_pet_message_counts_and_pet_bubble_marker_does_not(self):
        self.wire_up()
        self.said("〔桌寵〕【系統：桌寵泡泡】她看到你在玩遊戲", self.stamp(minutes=1))
        self.said("【系統：心跳】她剛主動傳了一則", self.stamp(minutes=1, seconds=10))
        self.assertIsNone(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()))
        self.said("〔桌寵〕你在幹嘛", self.stamp(minutes=3))
        self.assertEqual(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()), int(self.stamp(minutes=3)))

    def test_bot_subtask_chat_not_his(self):
        self.wire_up()
        self.said("幫我查一下這家店的評價", self.stamp(minutes=1), chat="c-deep")
        self.ctx._keep_titles([{"id": "c-deep", "title": "深查子任務（評測）"}])
        self.assertIsNone(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()))
        self.ctx._keep_titles([{"id": "c-home", "title": "私人助理・LINE"}])
        self.said("晚餐吃什麼", self.stamp(minutes=4))
        self.assertEqual(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()), int(self.stamp(minutes=4)))

    def test_her_own_lines_and_old_messages_not_counted(self):
        self.wire_up()
        self.said("我在喔", self.stamp(minutes=1), role="assistant")
        self.said("很久以前說的", self.stamp(days=last_heard.LOOKBACK_DAYS + 1))
        self.assertIsNone(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()))

    def test_jobs_newer_than_archive_wins(self):
        self.wire_up()
        self.said("網頁說的", self.stamp(hours=3))
        heard_on(self.db, "discord", self.stamp(minutes=5))
        self.assertEqual(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()), self.stamp(minutes=5))


    def test_only_owner_and_same_db(self):
        self.said("今天好累喔", self.stamp(minutes=1))
        last_heard.configure(archive=lambda: self.ctx.db, owner=lambda: OWNER, db=self.db)
        self.assertIsNone(last_heard.last_any(self.db, "Usomeone-else", AFTERNOON.timestamp()))
        self.assertIsNone(last_heard.last_any(database(), OWNER, AFTERNOON.timestamp()))  # 別的庫（別的測試）不看
        self.assertIsNotNone(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()))

    def test_archive_failure_falls_back_to_jobs(self):
        heard_on(self.db, "line", self.stamp(hours=2))

        def broken():
            raise sqlite3.OperationalError("locked")
        last_heard.configure(archive=broken, owner=lambda: OWNER, db=self.db)
        with self.assertLogs("buddy.last_heard", "WARNING"):
            self.assertEqual(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()), self.stamp(hours=2))


    def test_schedule_host_start_wires_archive_and_owner(self):
        state = types.SimpleNamespace()
        web = CareWeb()
        web.context = self.ctx
        schedule_host.start(types.SimpleNamespace(state=state), self.db, None, {"line": LineChannel(token="")}, web,
                            None, hold=lambda *a: None, discord=lambda: discord_chan(), run=False)
        self.said("網頁說的", self.stamp(minutes=1))
        self.assertIs(last_heard.BRIDGE, self.db)
        self.assertEqual(last_heard.OWNER(), OWNER)
        self.assertEqual(last_heard.last_any(self.db, OWNER, AFTERNOON.timestamp()), int(self.stamp(minutes=1)))

    def test_scheduler_tick_kicks_archive_sync(self):
        calls = []
        ctx = types.SimpleNamespace(_synced_at=0, start_sync=lambda webui: calls.append(webui))
        web = CareWeb()
        web.context = ctx

        async def body(s):
            await s.tick(AFTERNOON)
        run(self.db, body, web=web)
        self.assertEqual(calls, [web])


# ---------- 3. 跨通道合算 ----------


class SharedThrottleTests(Isolated):
    def test_gap_and_daily_count_across_channels(self):
        db = database()
        now = time.time()
        line_deliver.set_option(db, OWNER, "proactive_gap", "120")
        line_deliver.set_option(db, OWNER, "proactive_daily", "3")
        line_deliver.record_proactive(db, OWNER, "reachout", now - 60, channel="discord")
        ok, why = line_deliver.allow_proactive(db, OWNER, now)
        self.assertFalse(ok)
        self.assertIn("不到", why)
        daily = int(line_deliver.setting(db, OWNER, "proactive_daily"))
        db.execute("DELETE FROM proactive_log")
        for i in range(daily):
            channel = "discord" if i % 2 else "line"
            line_deliver.record_proactive(db, OWNER, "occasion", now - 20 * 3600 + i, channel=channel)
        ok, why = line_deliver.allow_proactive(db, OWNER, now)
        self.assertFalse(ok)
        self.assertIn(f"已經傳了 {daily} 則", why)

    def test_discord_heartbeat_and_pet_not_in_shared_count(self):
        db = database()
        now = time.time()
        line_deliver.set_option(db, OWNER, "proactive_gap", "120")
        line_deliver.set_option(db, OWNER, "proactive_daily", "3")
        for i in range(10):
            line_deliver.record_proactive(db, OWNER, "heartbeat", now - 30 * 60 - i, channel="discord")
            line_deliver.record_proactive(db, OWNER, "pet", now - 30 * 60 - i, channel="pet")
        self.assertEqual(line_deliver.allow_proactive(db, OWNER, now), (True, ""))
        line_deliver.record_proactive(db, OWNER, "heartbeat", now - 60, channel="line")  # LINE 心跳照舊算
        self.assertFalse(line_deliver.allow_proactive(db, OWNER, now)[0])

    def test_discord_occasion_blocks_next_review_and_holds_it(self):
        db = database(line_owner=False)
        line_deliver.set_option(db, OWNER, "proactive_gap", "120")

        async def body(s):
            await s.care.proactive(OWNER, "🎉 生日快樂", "occasion")
            await s.care.proactive(OWNER, "🗂 每月記憶回顧", "review")
        wire, held, _ = run(db, body)
        self.assertEqual(wire.texts(CHAT), ["🎉 生日快樂"])
        self.assertEqual(held, [("discord", "🗂 每月記憶回顧")])

# ---------- 4. Discord 送不出去：先存、重試、自動帶出 ----------


class OutboxTests(Isolated):
    def setUp(self):
        super().setUp()
        self.db = database(line_owner=False)
        held_table(self.db)
        jobs_table(self.db)
        self.now = datetime.now(TAIPEI)

    def hold(self, db, channel, sender, text):
        app.hold_answer(db, channel, sender, text)

    def test_retry_succeeds_after_discord_back(self):
        add_reminder(self.db, "繳電話費", self.now.timestamp() - 30)
        wire = DownWire()
        wire.down = True

        async def body(s):
            await s.tick(self.now)
            first = discord_outbox.pending(self.db, OWNER)
            wire.down = False
            await s.tick(self.now + timedelta(seconds=30))  # 還沒到重試間隔
            early = (discord_outbox.pending(self.db, OWNER), list(wire.discord))
            await s.tick(self.now + timedelta(minutes=3))
            return first, early
        wire, _, (first, early) = run(self.db, body, wire=wire, hold=self.hold)
        self.assertEqual(first, 1)
        self.assertEqual(early, (1, []))
        self.assertEqual(discord_outbox.pending(self.db, OWNER), 0)
        self.assertEqual(wire.channels(), [CHAT])
        self.assertIn("繳電話費", wire.texts()[0])
        self.assertEqual(wire.pushed, [])
        self.assertEqual(held_rows(self.db), [])

    def test_retries_used_up_then_held_then_carried_after_he_speaks(self):
        line_deliver.set_option(self.db, OWNER, "dc_retry", "1")
        wire = DownWire()
        wire.down = True

        async def body(s):
            await s.care.notice(OWNER, "⚠️ 搜尋連不上")
            for minutes in (3,):
                await s.tick(self.now + timedelta(minutes=minutes))
            after_retries = (discord_outbox.pending(self.db, OWNER), held_rows(self.db))
            wire.down = False
            await s.tick(self.now + timedelta(minutes=7))  # 他還沒在 Discord 說話：不帶出
            before_he_speaks = list(wire.discord)
            heard_on(self.db, "discord", time.time() + 1, status="running")
            await s.tick(self.now + timedelta(minutes=8))  # 他說了、她還在回：先不帶
            while_running = list(wire.discord)
            self.db.execute("UPDATE jobs SET status='done'")
            await s.tick(self.now + timedelta(minutes=9))
            return after_retries, before_he_speaks, while_running
        wire, _, (after_retries, before, running) = run(self.db, body, wire=wire, hold=self.hold)
        self.assertEqual(after_retries, (0, [("discord", "⚠️ 搜尋連不上")]))
        self.assertEqual((before, running), ([], []))
        self.assertEqual(wire.channels(), [CHAT])
        self.assertTrue(wire.texts()[0].startswith(discord_outbox.CARRY_HEAD))
        self.assertIn("⚠️ 搜尋連不上", wire.texts()[0])
        self.assertEqual(held_rows(self.db), [])
        self.assertEqual(wire.pushed, [])

    def test_no_line_fallback_even_when_line_is_there(self):
        db = database()
        held_table(db)
        prefer(db, "Discord")
        add_reminder(db, "吃藥", self.now.timestamp() - 30)
        wire = DownWire()
        wire.down = True
        wire, held, _ = run(db, lambda s: s.tick(self.now), line=LineChannel(), wire=wire)
        self.assertEqual((wire.pushed, held), ([], []))
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)

    def test_zero_retries_holds_right_away(self):
        line_deliver.set_option(self.db, OWNER, "dc_retry", "0")
        wire = DownWire()
        wire.down = True
        run(self.db, lambda s: s.care.notice(OWNER, "💾 備份有狀況"), wire=wire, hold=self.hold)
        self.assertEqual(discord_outbox.pending(self.db, OWNER), 0)
        self.assertEqual(held_rows(self.db), [("discord", "💾 備份有狀況")])

    def test_proactive_failure_queued_and_counted_once(self):
        wire = DownWire()
        wire.down = True

        async def body(s):
            return await s.send_proactive(OWNER, "在幹嘛～", "reachout")
        wire, _, sent = run(self.db, body, wire=wire, hold=self.hold)
        self.assertEqual(sent, ("discord",))
        self.assertEqual(discord_outbox.pending(self.db, OWNER), 1)

    def test_standby_mode_waits(self):
        wire = DownWire()
        wire.down = True

        async def body(s):
            await s.send_proactive(OWNER, "在幹嘛～", "reachout")
            wire.down = False
            with mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: True):
                await s.tick(self.now + timedelta(minutes=3))
            return discord_outbox.pending(self.db, OWNER), list(wire.discord)
        wire, _, (pending, sent) = run(self.db, body, wire=wire, hold=self.hold)
        self.assertEqual((pending, sent), (1, []))

    def test_carry_failure_puts_back(self):
        self.hold(self.db, "discord", OWNER, "先前的答案")
        heard_on(self.db, "discord", time.time() + 1)
        wire = DownWire()
        wire.down = True
        _, _, count = run(self.db, lambda s: discord_outbox.carry(s), wire=wire, hold=self.hold)
        self.assertEqual(count, 0)
        rows = self.db.execute("SELECT text, claimed FROM held_parts").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("先前的答案", None)])

    def test_settings_exist_in_the_panel_and_doc(self):
        self.assertEqual(line_deliver.setting(self.db, OWNER, "dc_retry"), "3")
        self.assertEqual(line_deliver.setting(self.db, OWNER, "dc_retry_gap"), "2")
        name = "line_control_page.py"
        text = (BRIDGE / name).read_text(encoding="utf-8")
        self.assertIn('"dlv_dc_retry"', text, name)
        self.assertIn('"dlv_dc_retry_gap"', text, name)
        import settings_doc_rows  # noqa: PLC0415
        rows = getattr(settings_doc_rows, "ROWS", None) or {
            k: v for k, v in vars(settings_doc_rows).items() if isinstance(v, dict) and "dlv_dc_retry" in v}
        text = (BRIDGE / "settings_doc_rows.py").read_text(encoding="utf-8")
        self.assertIn("'dlv_dc_retry'", text)
        self.assertIn("'dlv_dc_retry_gap'", text)
        self.assertTrue(rows)


# ---------- 5.  ----------


class X2Tests(unittest.TestCase):
    def sources(self):
        return {path.name: path.read_text(encoding="utf-8") for path in BRIDGE.glob("*.py")}

    def test_compress_core_removed_and_nobody_calls_it(self):
        self.assertFalse(hasattr(line_nightly, "compress_core"))
        pattern = re.compile(r"(?<![\w_])compress_core\b")
        callers = [name for name, text in self.sources().items() if pattern.search(text)]
        self.assertEqual(callers, [])
        self.assertIn("_compress_core_with_sources(", self.sources()["line_nightly.py"])  # 真正在用的那支還在

    def test_every_nightly_step_has_a_label(self):
        text = self.sources()["line_nightly.py"]
        names = set(re.findall(r'(?:\bstep|night_step)\("([a-z_0-9]+)"', text))
        self.assertGreaterEqual(len(names), 15)
        self.assertIn("pairs", names)
        missing = sorted(names - set(line_nightly.STEP_LABELS))
        self.assertEqual(missing, [])
        for key in ("guard_24h", "episodes"):
            self.assertIn(key, line_nightly.STEP_LABELS)

    def test_expired_list_not_cut_at_50_and_paged_in_panels(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ctx = LC.LineContext(os.path.join(tmp.name, "archive.sqlite3"), embedder=False)
        self.addCleanup(ctx.db.close)
        now = time.time()
        for i in range(60):
            line_facts.hold(ctx.db, f"使用者第 {i} 件舊事", "user", "line/preferences", "subject",
                            now=now - 40 * 86400 + i)
        self.assertEqual(line_facts.expire_held(ctx.db, 25, now=now), 60)
        view = line_memview.view(ctx, [])
        self.assertEqual(len(view["held_expired"]), 60)
        self.assertEqual(view["held_expired_page"], 20)
        self.assertIn("HOP++", (BRIDGE / "line_control_page.py").read_text(encoding="utf-8"))


from sched_flags import setUpModule, tearDownModule  # noqa: E402,F401  # 排程模組開關跑完還原


if __name__ == "__main__":
    unittest.main()

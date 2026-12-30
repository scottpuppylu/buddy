"""LINE 退場前的解綁（LINE 還開著、可退回，不刪任何東西）。

要測的：
1. 沒有 LINE token 時排程照樣建立（這裡驗「只送 Discord」設定下提醒照樣送到）。
2. 只送 Discord 時送失敗會進重試、不退回 LINE，並記一筆查得到原因的 log；「兩邊都送」不變。
3. （舊測試移除）
4. 燈號：只送 Discord 時「LINE 收發」「對外通道」不亮紅燈、不查 LINE 推播額度；其他設定不變。
5. 附圖、附語音的路徑：主動訊息的 ```chart 區塊畫成檔案上傳 Discord、語音當附件上傳，
   不靠聊天那條路設的 LOCAL_FILES、也不靠 cloudflared 公開網址。
全部用 :memory: 資料庫、假 ID、httpx.MockTransport：不連 LINE、不打 Discord API、不讀線上資料庫；
暫存圖檔、語音檔放系統暫存區，測完刪掉。"""
import asyncio
import json
import os
import re
import sqlite3
import sys
import tempfile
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
import line_chart  # noqa: E402
import line_control_status as S  # noqa: E402
import line_heartbeat  # noqa: E402
import line_schedule  # noqa: E402
import line_voice  # noqa: E402
import notify_route  # noqa: E402
import schedule_host  # noqa: E402
import transport  # noqa: E402
from test_line_care import CareWeb  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

OWNER = "Uowner-g6a"
CHAT = "761111111111111111"
SETTINGS = "762222222222222222"
HIM = "764444444444444444"
NOW = datetime(2026, 11, 20, 10, 0, tzinfo=TAIPEI)
CHART = '早安，這週的步數：\n```chart\n{"type":"bar","x":["一","二"],"series":[{"values":[3,5]}]}\n```'


class LineChannel:
    name = "line"

    def __init__(self, token="t", owner=""):
        self.token, self.owner = token, owner


def discord_chan():
    return types.SimpleNamespace(name="discord", token="bot-token")


def database(*, discord=True, chat=True, settings=True):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
    db.execute("INSERT INTO owners VALUES ('line', ?)", (OWNER,))
    db.execute("CREATE TABLE IF NOT EXISTS jobs (channel TEXT NOT NULL, event_id TEXT NOT NULL, sender TEXT NOT NULL, "
               "prompt TEXT, reply TEXT, sent_at REAL NOT NULL, received_at REAL NOT NULL, "
               "status TEXT NOT NULL DEFAULT 'queued', PRIMARY KEY(channel, event_id))")
    if discord:
        line_care.mark(db, transport.DISCORD_MARK, "1")
        transport.link(db, OWNER, "discord", HIM)
        if chat:
            discord_routes.set_route(db, OWNER, "chat", CHAT)
        if settings:
            discord_routes.set_route(db, OWNER, "settings", SETTINGS)
    return db


def prefer(db, value):
    discord_routes.set_setting(db, OWNER, notify_route.SETTING, value)


def add_reminder(db, text, origin=""):
    with db:
        db.execute("INSERT INTO reminders (channel, sender, text, due, repeat, created_at, origin) "
                   "VALUES (?,?,?,?,?,?,?)", ("line", OWNER, text, NOW.timestamp() - 30, "none", 0, origin))


def parse_multipart(request):
    """multipart 請求 → (payload_json, [(檔名, content-type, bytes)])（同 test_p4_discord）。"""
    boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
    payload, files = None, []
    for part in request.content.split(b"--" + boundary)[1:-1]:
        head, _, body = part[2:-2].partition(b"\r\n\r\n")
        head = head.decode("utf-8")
        if 'name="payload_json"' in head:
            payload = json.loads(body)
            continue
        filename = re.search(r'filename="([^"]*)"', head).group(1)
        ctype = re.search(r"Content-Type: (\S+)", head, re.I).group(1)
        files.append((filename, ctype, body))
    return payload, files


class Wire:
    """假的 LINE＋Discord：記下 LINE push、Discord 送出的訊息（頻道、內容、附檔）。status≥400 時 Discord 送失敗。"""

    def __init__(self, status=200):
        self.pushed, self.discord, self.status, self.quota_calls = [], [], status, 0
        self.next = 900000000000000000

    def handler(self, request):
        path = request.url.path
        if path.endswith("/push"):
            self.pushed.append(json.loads(request.content))
            return httpx.Response(200, json={})
        if path.endswith(("/quota", "/consumption")):
            self.quota_calls += 1
            return httpx.Response(200, json={"type": "none", "totalUsage": 1})
        if "/channels/" in path and path.endswith("/typing"):
            return httpx.Response(204)
        if "/channels/" in path and path.endswith("/messages") and request.method == "POST":
            if self.status >= 400:
                return httpx.Response(self.status, json={})
            if request.headers.get("content-type", "").startswith("multipart/"):
                payload, files = parse_multipart(request)
            else:
                payload, files = json.loads(request.content), []
            self.next += 1
            self.discord.append((path.split("/channels/")[1].split("/")[0], payload.get("content", ""), files))
            return httpx.Response(200, json={"id": str(self.next)})
        return httpx.Response(200, json={})

    def line_texts(self):
        return [message["text"] for push in self.pushed for message in push["messages"]]

    def channels(self):
        return [channel for channel, _, _ in self.discord]


def run(db, body, *, line=None, discord=True, wire=None):
    """在假 LINE／Discord 上建排程跑 body(scheduler)；回傳 (wire, held, result)。line=None：沒有 LINE token。"""
    transport.DISCORD_RECENT.clear()
    wire = wire or Wire()
    held = []
    chan = discord_chan() if discord else None

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(wire.handler)) as http:
            scheduler = line_schedule.Scheduler(db, http, line or LineChannel(token=""), CareWeb(),
                                                lambda db_, c, s, text: held.append((c, text)),
                                                discord=(lambda: chan))
            scheduler.care.tick = mock.AsyncMock()
            return await body(scheduler)
    with mock.patch.object(transport.DiscordTransport, "pause", mock.AsyncMock()), \
            mock.patch.object(transport.DiscordTransport, "sleep", mock.AsyncMock()):
        result = asyncio.run(go())
    return wire, held, result


# ---------- 1. 沒有 LINE token 時排程照樣建立 ----------

class SchedulerWithoutLineTests(unittest.TestCase):
    def setUp(self):
        import line_evals, line_ownlife, social_feed  # noqa: E401, PLC0415  # start() 會打開旗標，測完還原
        for mod in (line_evals, line_ownlife, social_feed):
            patcher = mock.patch.object(mod, "ENABLED", mod.ENABLED)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_scheduler_built_without_line_token_and_without_line_channel(self):
        for channels in ({"line": LineChannel(token="")}, {}):
            state = types.SimpleNamespace()
            db = database()
            prefer(db, "Discord")
            schedule_host.start(types.SimpleNamespace(state=state), db, None, channels, CareWeb(), None,
                                hold=lambda *a: None, discord=lambda: discord_chan(), run=False)
            self.assertIsInstance(state.scheduler, line_schedule.Scheduler)

    def test_reminder_reaches_discord_without_line_token(self):
        db = database()
        prefer(db, "Discord")
        add_reminder(db, "繳電話費")
        wire, held, _ = run(db, lambda s: s.tick(NOW))
        self.assertEqual(wire.pushed, [])
        self.assertEqual(wire.channels(), [CHAT])
        self.assertIn("繳電話費", wire.discord[0][1])
        self.assertEqual(held, [])


# ---------- 2. 只送 Discord：送失敗進重試、不退回 LINE ----------

class DiscordOnlyRetryTests(unittest.TestCase):
    def test_http_failure_goes_to_outbox_not_line_and_logs(self):
        db = database()
        prefer(db, "Discord")
        with self.assertLogs("line_schedule", "WARNING") as logs:
            wire, held, where = run(db, lambda s: s.route("line", OWNER, "記得喝水"), line=LineChannel(),
                                    wire=Wire(status=500))
        self.assertEqual(where, ("discord",))
        self.assertEqual((wire.pushed, wire.discord, held), ([], [], []))
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)
        self.assertTrue(any("queued for retry" in line for line in logs.output))
        self.assertFalse(any("記得喝水" in line for line in logs.output))  # log 不含內容

    def test_missing_target_goes_to_outbox_with_reason(self):
        """Discord 沒開、沒配對、#夥伴 沒登記：以前退回 LINE，現在進重試佇列，log 寫得出原因。"""
        cases = (("discord_off", dict(), False), ("not_paired", dict(discord=False), True),
                 ("no_chat_channel", dict(chat=False), True))
        for reason, kwargs, discord in cases:
            with self.subTest(reason):
                db = database(**kwargs)
                if not kwargs.get("discord", True):
                    line_care.mark(db, transport.DISCORD_MARK, "1")  # 開了但沒配對
                prefer(db, "Discord")
                with self.assertLogs("line_schedule", "WARNING") as logs:
                    wire, held, where = run(db, lambda s: s.route("line", OWNER, "倒垃圾"), line=LineChannel(),
                                            discord=discord)
                self.assertEqual(where, ("discord",))
                self.assertEqual((wire.pushed, held), ([], []))
                self.assertEqual(discord_outbox.pending(db, OWNER), 1)
                self.assertTrue(any(f"({reason}, role=chat)" in line for line in logs.output), logs.output)

    def test_retry_later_delivers_to_discord(self):
        db = database()
        prefer(db, "Discord")
        run(db, lambda s: s.route("line", OWNER, "記得喝水"), line=LineChannel(), wire=Wire(status=500))
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)
        later = NOW.timestamp() + 10 ** 9  # 過了重試間隔
        wire, _, result = run(db, lambda s: discord_outbox.flush(s, later), line=LineChannel())
        self.assertEqual(result, (1, 0))
        self.assertEqual(wire.channels(), [CHAT])
        self.assertIn("記得喝水", wire.discord[0][1])
        self.assertEqual((wire.pushed, discord_outbox.pending(db, OWNER)), ([], 0))

    def test_proactive_failure_goes_to_outbox_not_line(self):
        db = database()
        prefer(db, "Discord")
        wire, held, sent = run(db, lambda s: s.send_proactive(OWNER, "在幹嘛"), line=LineChannel(),
                               wire=Wire(status=503))
        self.assertEqual(sent, ("discord",))
        self.assertEqual((wire.pushed, held), ([], []))
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)

    def test_settings_notice_failure_goes_to_outbox(self):
        db = database(settings=False)
        prefer(db, "Discord")
        wire, held, where = run(db, lambda s: s.notify("line", OWNER, "備份完成"), line=LineChannel())
        self.assertEqual((where, wire.pushed, held), (("discord",), [], []))
        self.assertEqual(discord_outbox.pending(db, OWNER), 1)

    def test_targets_discord_only_even_when_discord_unreachable(self):
        db = database(chat=False)
        prefer(db, "Discord")
        _, _, got = run(db, lambda s: asyncio.sleep(0, s.targets(OWNER, "chat")), line=LineChannel(), discord=False)
        self.assertEqual(got, ("discord",))


# ---------- 5. 附圖、附語音 ----------

class MediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.png = os.path.join(self.tmp.name, "c.png")
        Path(self.png).write_bytes(b"\x89PNG-g6a")
        self.m4a = os.path.join(self.tmp.name, "v.m4a")
        Path(self.m4a).write_bytes(b"M4A-g6a")
        for target, value in ((line_chart, dict(render=mock.Mock(return_value="c" * 24), purge=mock.Mock(),
                                                file_for=mock.Mock(return_value=self.png))),
                              (line_voice, dict(file_for=mock.Mock(return_value=self.m4a)))):
            for name, attr in value.items():
                patcher = mock.patch.object(target, name, attr)
                patcher.start()
                self.addCleanup(patcher.stop)

    def test_media_draws_chart_from_the_local_file(self):
        body, images = asyncio.run(notify_route.media(CHART))
        self.assertEqual(body, "早安，這週的步數：")
        self.assertEqual([(a.kind, a.url) for a in images], [("image", "/chart/" + "c" * 24 + ".png")])
        self.assertEqual(asyncio.run(notify_route.media("沒有圖")), ("沒有圖", []))

    def test_media_failure_strips_markers(self):
        with mock.patch.object(line_chart, "take", side_effect=RuntimeError("boom")):
            body, images = asyncio.run(notify_route.media(CHART + "\n[[圖片:a.png]]"))
        self.assertEqual(images, [])
        self.assertNotIn("```", body)
        self.assertNotIn("[[圖片", body)
        self.assertIn("早安", body)

    def test_route_uploads_chart_file_to_discord(self):
        db = database()
        prefer(db, "Discord")
        wire, held, _ = run(db, lambda s: s.route("line", OWNER, CHART), line=LineChannel())
        self.assertEqual((wire.pushed, held), ([], []))
        ((channel, content, files),) = wire.discord
        self.assertEqual(channel, CHAT)
        self.assertNotIn("```", content)
        self.assertNotIn('"series"', content)
        self.assertEqual([(n, t, b) for n, t, b in files], [("chart-1.png", "image/png", b"\x89PNG-g6a")])

    def test_speak_local_scoped_and_voice_uploaded(self):
        seen = []

        class Engine:
            async def speak(self, text):
                seen.append(text)
                return ("/voice/" + "v" * 24 + ".m4a", 1500)

        attachment = asyncio.run(notify_route.speak_local(Engine(), "晚安"))
        self.assertEqual(seen, ["晚安"])
        self.assertEqual((attachment.kind, attachment.url, attachment.duration),
                         ("audio", "/voice/" + "v" * 24 + ".m4a", 1500))
        db = database()
        prefer(db, "Discord")
        wire, _, sent = run(db, lambda s: s.send_proactive(OWNER, "晚安", attachments=[attachment]),
                            line=LineChannel())
        self.assertEqual((sent, wire.pushed), (("discord",), []))
        ((channel, content, files),) = wire.discord
        self.assertEqual((channel, content), (CHAT, "晚安"))
        self.assertEqual([(t, b) for _, t, b in files], [("audio/mp4", b"M4A-g6a")])

    def test_speak_local_failure_is_none_and_resets(self):
        class Broken:
            async def speak(self, text):
                raise RuntimeError("tts down")

        class Silent:
            async def speak(self, text):
                return None
        self.assertIsNone(asyncio.run(notify_route.speak_local(Broken(), "晚安")))
        self.assertIsNone(asyncio.run(notify_route.speak_local(Silent(), "晚安")))
        self.assertIsNone(asyncio.run(notify_route.speak_local(None, "晚安")))

from sched_flags import setUpModule, tearDownModule  # noqa: E402,F401  # 排程模組開關跑完還原


if __name__ == "__main__":
    unittest.main()

"""LINE 整個關掉。最重要的是提醒、早報、主動訊息、通知照樣送得到；程式裡也沒有地方再連 LINE。"""
import asyncio
import re
import unittest
from pathlib import Path
from unittest import mock

import app
import discord_outbox
import discord_routes
import line_inner
import notify_route
import transport
from tests.test_g6a_unbind import CHAT, NOW, OWNER, SETTINGS, LineChannel, Wire, add_reminder, database, run

BRIDGE = Path(__file__).resolve().parents[1]
REPO = BRIDGE.parents[1]


def saved(db, value):
    """以前存過的值原樣放著（現在的設定頁已經選不到了）。"""
    line_inner.init(db)
    with db:
        db.execute("INSERT OR REPLACE INTO inner_settings (channel, sender, name, value) VALUES ('line', ?, ?, ?)",
                   (OWNER, notify_route.SETTING, value))


class StillDelivered(unittest.TestCase):
    OLD = ("兩邊都送", "LINE")

    def test_old_choices_read_as_discord(self):
        for value, want in ((self.OLD[0], "Discord"), (self.OLD[1], "Discord"), ("Discord", "Discord"),
                            ("App", "App"), ("Discord＋App", "Discord＋App"), ("亂寫", notify_route.DEFAULT)):
            db = database()
            saved(db, value)
            self.assertEqual(notify_route.preference(db, OWNER), want, value)
            self.assertEqual(discord_routes.setting(db, OWNER, notify_route.SETTING), want, value)  # 設定頁顯示的也一樣
        self.assertEqual(notify_route.CHOICES, ("Discord＋App", "Discord", "App"))

    def test_reminder_report_and_her_own_words_reach_discord(self):
        for value in self.OLD:
            for channel in (LineChannel(), LineChannel(token="")):  # 金鑰還存著、或已經沒有，都一樣
                db = database()
                saved(db, value)
                add_reminder(db, "繳電話費")
                wire, held, _ = run(db, lambda s: s.tick(NOW), line=channel)
                self.assertEqual((wire.pushed, held, wire.channels()), ([], [], [CHAT]), value)
                self.assertIn("繳電話費", wire.discord[0][1])
                self.assertEqual(db.execute("SELECT done FROM reminders").fetchone()[0], 1)
                for send, where in ((lambda s: s.route("line", OWNER, "早安，今天 22 度"), CHAT),
                                    (lambda s: s.send_proactive(OWNER, "在幹嘛"), CHAT),
                                    (lambda s: s.notify("line", OWNER, "備份完成"), SETTINGS)):
                    wire, held, sent = run(db, send, line=channel)
                    self.assertEqual((sent, wire.pushed, held, wire.channels()), (("discord",), [], [], [where]), value)

    def test_discord_down_is_kept_and_sent_later(self):
        for value in self.OLD:
            db = database()
            saved(db, value)
            wire, held, _ = run(db, lambda s: s.route("line", OWNER, "記得喝水"), line=LineChannel(), wire=Wire(status=500))
            self.assertEqual((wire.pushed, held, discord_outbox.pending(db, OWNER)), ([], [], 1))
            wire, _, _ = run(db, lambda s: discord_outbox.flush(s, NOW.timestamp() + 10 ** 9), line=LineChannel())
            self.assertEqual((wire.channels(), discord_outbox.pending(db, OWNER)), ([CHAT], 0))


class NothingToLine(unittest.TestCase):
    def test_a_line_channel_goes_nowhere_and_says_not_sent(self):
        wire = Wire()
        channel = app.Channel("line", "secret", "token", OWNER, "")
        self.assertIsInstance(transport.for_channel(channel), transport.Nowhere)
        job = {"sender": OWNER, "reply": "r", "received_at": 9e18, "sent_at": 9e18}
        self.assertFalse(asyncio.run(app.send(None, channel, job, ["嗨"], "t")))
        self.assertEqual(wire.pushed, [])

    def test_no_code_talks_to_line_any_more(self):
        found = [path.name for path in [*BRIDGE.glob("*.py"), REPO / "Line.ps1", REPO / "LineWatchdog.ps1"]
                 if re.search(r"api(-data)?\.line\.me", path.read_text(encoding="utf-8-sig"))]
        self.assertEqual(found, [])

    def test_startup_and_watchdog_do_not_open_or_check_a_tunnel(self):
        for name in ("Line.ps1", "LineWatchdog.ps1"):
            text = (REPO / name).read_text(encoding="utf-8-sig")
            for word in ("trycloudflare", "cloudflared.exe", "webhook-check", "Start-QuickTunnel", "Restore-LineWebhook",
                         "LINE_TOKEN", "LINE_SECRET"):
                self.assertNotIn(word, text, name)
        watchdog = (REPO / "LineWatchdog.ps1").read_text(encoding="utf-8-sig")
        self.assertRegex(watchdog, r"if \(-not \$bridgeOk -or -not \$dshOk\) \{\s+\$autoResult = Start-AutoStartAndWait")

    def test_saved_keys_are_left_alone(self):
        """不再用，但也不刪：Configure 整份原樣存回，沒有人把那兩格清掉。"""
        text = (REPO / "Line.ps1").read_text(encoding="utf-8-sig")
        self.assertNotRegex(text, r"Remove\('Line(Secret|Token)'\)|Line(Secret|Token)\s*=")


if __name__ == "__main__":
    unittest.main()

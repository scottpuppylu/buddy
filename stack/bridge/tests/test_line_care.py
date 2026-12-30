"""夥伴主動關心：到價通知、/通知 開關、生日祝賀、健康警示、旁白過濾、語音轉文字。

只用假物件與 httpx.MockTransport，不連 LINE、不連 Open WebUI。
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_care  # noqa: E402
import line_inner  # noqa: E402
from tests import chat_stub  # noqa: E402
import line_schedule  # noqa: E402
import xl_host  # noqa: E402
from test_task_flow import FakeDB, FakeDsh, FakeWebUI  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

NOW = datetime(2026, 11, 15, 10, 0, tzinfo=TAIPEI)


def database(owner="u1"):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
    db.execute("INSERT INTO owners VALUES ('line', ?)", (owner,))
    line_inner.set_setting(db, owner, "notify_channel", "兩邊都送")  # 測 LINE 推送那條路：選兩邊都送、Discord 沒接上就只剩 LINE
    return db


class FakeBooster:
    def __init__(self, price):
        self.price = price

    async def symbols(self, text):
        return ["2330.TW"] if "台積電" in text or "2330" in text else []

    async def stock_names(self):
        return {"台積電": "2330.TW", "2330": "2330.TW"}

    async def quote(self, symbol, label=None):
        return {"price": self.price, "currency": "TWD", "when": NOW}


class CareWeb:
    model = "deepseek-flash"
    url = "http://owui"

    def __init__(self, booster=None, memories=()):
        self.booster = booster
        self.memories = list(memories)
        self.http = None

    async def call(self, method, path, **kwargs):
        if path.startswith("/api/v1/memories"):
            return self.memories
        return {"choices": [{"message": {"content": "生日快樂呀～"}}]}


class Channel:
    token = "t"


class AlertCommandTests(unittest.TestCase):
    def test_detection_does_not_steal_time_reminders(self):
        self.assertFalse(line_care.is_care_command("台積電漲到2400通知我"))  # 用講的由她用 reminder 工具設
        self.assertTrue(line_care.is_care_command("我的到價"))
        self.assertTrue(line_care.is_care_command("取消到價 2"))
        self.assertTrue(line_care.is_care_command("/通知"))
        self.assertFalse(line_care.is_care_command("明天早上8點提醒我繳電話費"))
        self.assertFalse(line_care.is_care_command("我走到10點叫我"))

    def test_add_list_cancel(self):
        db = database()
        web = CareWeb(FakeBooster(1450))
        reply = asyncio.run(line_care.add_alert(db, web, "line", "u1", "台積電", "above", 2400.0))
        self.assertIn("台積電 漲到 2400", reply)
        self.assertIn("現在 1450", reply)
        self.assertIn("#1 台積電 ≥ 2400", asyncio.run(line_care.handle(db, web, "line", "u1", "我的到價")))
        self.assertIn("取消了", asyncio.run(line_care.handle(db, web, "line", "u1", "取消到價 1")))
        self.assertIn("沒有到價", asyncio.run(line_care.handle(db, web, "line", "u1", "我的到價")))

    def test_plain_to_picks_direction_from_current_price(self):
        db = database()
        asyncio.run(line_care.add_alert(db, CareWeb(FakeBooster(1450)), "line", "u1", "台積電", "", 1200.0))
        self.assertEqual(db.execute("SELECT op FROM price_alerts").fetchone()[0], "below")

    def test_unknown_name_falls_through(self):
        db = database()
        self.assertIsNone(asyncio.run(line_care.add_alert(db, CareWeb(FakeBooster(1)), "line", "u1", "小狗", "above", 3.0)))

    def test_notify_switches(self):
        db = database()
        self.assertIn("週報：開", line_care.notify_command(db, "line", "u1", ""))
        self.assertIn("關掉", line_care.notify_command(db, "line", "u1", "週報 關"))
        self.assertFalse(line_care.enabled(db, "line", "u1", "weekly"))
        self.assertTrue(line_care.enabled(db, "line", "u1", "birthday"))


class CareTickTests(unittest.TestCase):
    def run_tick(self, db, web, now=NOW, health=200, ticks=1):
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(health))) as http:
                scheduler = line_schedule.Scheduler(db, http, Channel(), web, lambda *a: None)
                for _ in range(ticks):
                    scheduler.care._last_health = 0
                    scheduler.care._last_alert = 0
                    await scheduler.tick(now)
        asyncio.run(go())
        return chat_stub.waiting(db)

    def test_alert_fires_once(self):
        db = database()
        with db:
            db.execute("INSERT INTO price_alerts (channel, sender, symbol, label, op, target, created_at) "
                       "VALUES ('line','u1','2330.TW','台積電','above',1400,0)")
        pushed = self.run_tick(db, CareWeb(FakeBooster(1450)), ticks=2)
        alerts = [p for p in pushed if "到價通知" in p]
        self.assertEqual(len(alerts), 1)
        self.assertIn("台積電 漲到 1400", alerts[0])

    def test_birthday_is_a_fact_for_her_not_a_greeting_sent_for_her(self):
        db = database()
        import xl_bond
        owner = db.execute("SELECT sender FROM owners").fetchone()[0]
        xl_bond.add(db, owner, "him", "他的生日是 11 月 15 日", day="2026-11-15", yearly=True, check_standby=False)
        web = CareWeb(memories=[{"id": "m1", "content": "使用者說生日快到了，11 月 15 日前要交報告"},
                                {"id": "m2", "content": "使用者喜歡拉麵"}])
        pushed = self.run_tick(db, web, ticks=2)
        self.assertFalse(any("生日" in p or "🎉" in p for p in pushed))  # 祝不祝、怎麼祝由她自己決定
        texts = json.loads(db.execute("SELECT value FROM xl_idle_state WHERE key='occasions'").fetchone()[0])["texts"]
        self.assertEqual(texts, ["他的生日是 11 月 15 日"])  # 看她標的「每年」，不看句子裡有沒有「生日」

    def test_health_alert_after_two_failures_then_recovery(self):
        db = database()
        web = CareWeb()
        down = self.run_tick(db, web, health=503, ticks=1)
        self.assertFalse(any("連不上" in p for p in down))

        def handler(request):
            return httpx.Response(state["health"], json={"ok": state["health"] == 200})

        state = {"health": 503}

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                scheduler = line_schedule.Scheduler(db, http, Channel(), web, lambda *a: None)
                for health in (503, 503, 503, 200):
                    state["health"] = health
                    scheduler.care._last_health = 0
                    await scheduler.care.health(NOW)
        with tempfile.TemporaryDirectory() as folder:
            token = Path(folder) / "host-token.txt"
            token.write_text("t" * 40, encoding="utf-8")
            with mock.patch.object(xl_host, "TOKEN_PATH", token):
                asyncio.run(go())
        pushed = chat_stub.waiting(db)
        self.assertEqual(sum("連不上" in p for p in pushed), 1)  # 大腦（xl-host）一次，不重複；搜尋不再是一台要檢查的服務
        self.assertEqual(sum("恢復正常" in p for p in pushed), 1)


if __name__ == "__main__":
    unittest.main()

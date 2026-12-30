"""夥伴功能卡（/ui）：每個功能都能用按鈕操作，按完回傳更新過的卡片。不連 LINE、不連模型。"""
import asyncio
import json
import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_care  # noqa: E402
import line_menu  # noqa: E402
import line_panels  # noqa: E402
import line_schedule  # noqa: E402
import line_voice  # noqa: E402
from test_line_care import CareWeb, FakeBooster  # noqa: E402


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    line_voice.init(db)
    return db


def run(db, prompt, web=None, **kwargs):
    return asyncio.run(line_panels.handle(db, web or CareWeb(FakeBooster(1450)), "line", "u1", prompt, **kwargs))


def commands(card):
    found = []

    def walk(node):
        if isinstance(node, dict):
            action = node.get("action")
            if isinstance(action, dict) and action.get("type") == "postback":
                found.append(action["data"].removeprefix(line_menu.POSTBACK_PREFIX))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(card)
    return found


def dumped(card):
    return json.dumps(card, ensure_ascii=False)


class PanelTests(unittest.TestCase):
    def setUp(self):
        line_menu.reset_pending()

    def tearDown(self):
        line_menu.reset_pending()

    def test_every_button_is_whitelisted(self):
        db = database()
        for panel in line_panels.CARDS:
            card = run(db, f"/ui {panel}")
            self.assertEqual(card["type"], "flex", panel)
            self.assertLessEqual(len(dumped(card).encode("utf-8")), 30000)
            for command in commands(card):
                self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + command), command)

    def test_reminder_cancel_button(self):
        db = database()
        with db:
            db.execute("INSERT INTO reminders (channel, sender, text, due, created_at) "
                       "VALUES ('line','u1','繳電話費',4102444800,0)")
        card = run(db, "/ui remind")
        self.assertIn("繳電話費", dumped(card))
        self.assertIn("/ui remind del 1", commands(card))
        card = run(db, "/ui remind del 1")
        self.assertIn("取消了", dumped(card))
        self.assertIn("目前沒有提醒", dumped(card))

    def test_add_buttons_ask_for_content_once(self):
        db = database()
        reply = run(db, "/ui remind add")
        self.assertIn("直接輸入", reply)
        self.assertEqual(line_menu.pop_pending("line", "u1"), "remind")
        run(db, "/ui alert add")
        self.assertEqual(line_menu.peek_pending("line", "u1"), "alert")

    def test_alert_added_from_short_input(self):
        db = database()
        self.assertEqual(line_panels.alert_fields("日圓低於 0.2"), ("日圓", "below", 0.2))
        card = asyncio.run(line_panels.finish_input(db, CareWeb(FakeBooster(1450)), "line", "u1", "alert",
                                                    "台積電 2400"))
        self.assertIn("台積電 漲到 2400", dumped(card))
        self.assertIn("/ui alert del 1", commands(card))
        unknown = asyncio.run(line_panels.finish_input(db, CareWeb(FakeBooster(1)), "line", "u1", "alert",
                                                       "小狗 3"))
        self.assertIn("認不出", unknown)

    def test_morning_time_city_and_off(self):
        db = database()
        card = run(db, "/ui morning on 07:00")
        self.assertIn("每天 07:00", dumped(card))
        self.assertTrue(line_schedule.morning_row(db, "line", "u1")["enabled"])
        run(db, "/ui morning city 高雄")
        self.assertEqual(line_schedule.morning_row(db, "line", "u1")["city"], "高雄")
        card = asyncio.run(line_panels.finish_input(db, CareWeb(), "line", "u1", "watch", "2330 美元"))
        self.assertIn("2330 美元", dumped(card))
        card = run(db, "/ui morning off")
        self.assertIn("開啟早報", dumped(card))
        self.assertFalse(line_schedule.morning_row(db, "line", "u1")["enabled"])

    def test_voice_buttons_switch_mode(self):
        db = database()
        card = run(db, "/ui voice auto")
        self.assertEqual(line_voice.mode(db, "line", "u1"), "auto")
        self.assertIn("✓ 可以用，由她決定", dumped(card))
        run(db, "/ui voice off")
        self.assertEqual(line_voice.mode(db, "line", "u1"), "off")

    def test_notify_toggle(self):
        db = database()
        card = run(db, "/ui notify")
        self.assertIn("/ui notify 週報 off", commands(card))
        card = run(db, "/ui notify 週報 off")
        self.assertFalse(line_care.enabled(db, "line", "u1", "weekly"))
        self.assertIn("/ui notify 週報 on", commands(card))

    def test_unknown_panel_shows_all_features(self):
        self.assertIn("全部功能", dumped(run(database(), "/ui nope")))


if __name__ == "__main__":
    unittest.main()

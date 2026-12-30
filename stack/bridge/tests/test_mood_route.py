"""

只用假物件與記憶體 DB，不連 18791／18792／18300、不呼叫 LINE API、不碰正式 DB。
"""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import dsh as dsh_module  # noqa: E402
import line_inner  # noqa: E402
import line_menu  # noqa: E402
from test_task_flow import FakeDB, FakeDsh, FakeWebUI  # noqa: E402


class RouteBase(unittest.IsolatedAsyncioTestCase):
    work = None  # None = 工作模式關

    def setUp(self):
        line_menu.reset_pending()
        app.PENDING_MEDIA.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.db, self.webui, self.dsh = FakeDB(), FakeWebUI(), FakeDsh()
        if self.work is not None:
            self.db.work[("line", "u1")] = self.work
        self.channel = app.Channel("line", "secret", "token", "owner-1", "pairing-1234567890")
        self.turns = []
        inner = mock.patch.object(line_inner, "after_turn",
                                  side_effect=lambda db, sender, prompt, answer: self.turns.append(prompt))
        inner.start()
        self.addCleanup(inner.stop)

    def tearDown(self):
        app.PENDING_MEDIA.clear()
        line_menu.reset_pending()
        self.tmp.cleanup()

    def job(self, prompt):
        now = time.time()
        return {"sender": "u1", "prompt": prompt, "sent_at": now, "received_at": now, "reply": "r",
                "event_id": "e1"}

    async def run_process(self, prompt):
        return await app.process(self.db, None, self.webui, self.dsh, self.channel, self.job(prompt), "t")

    def hold(self, name, mime, data=b"hello"):
        path = os.path.join(self.tmp.name, name)
        Path(path).write_bytes(data)
        app.PENDING_MEDIA["u1"] = (time.time(), [{"name": name, "mime": mime, "path": path}])
        return path


class LineChatOffTest(RouteBase):
    """舊大腦刪了，LINE 的一般聊天、交辦都只回一句「到 Discord 找我」，不碰 DSH、不碰舊聊天。"""
    work = 1

    async def test_chat_and_tasks_point_to_discord(self):
        for prompt in ("今天好累喔", "幫我整理桌面上的檔案", "/dsh 列出下載區", "/hello 你在嗎"):
            self.assertEqual(await self.run_process(prompt), app.LINE_CHAT_OFF, prompt)
        line_menu.set_pending("line", "u1", "task")
        self.assertEqual(await self.run_process("今天天氣如何"), app.LINE_CHAT_OFF)
        self.assertEqual((self.dsh.calls, self.webui.answers, self.turns), ([], [], []))

    async def test_attachment_with_words_points_to_discord_too(self):
        self.hold("a.png", "image/png")
        self.assertEqual(await self.run_process("這張圖是什麼"), app.LINE_CHAT_OFF)
        self.assertEqual(self.dsh.calls, [])


class WorkOffTest(RouteBase):

    async def test_e_work_card_still_works(self):
        class CardDsh(FakeDsh):
            async def health(self):
                return {"ready": True, "model": "deepseek-flash", "effort": "low"}

            async def config(self):
                return {"models": [], "efforts": []}
        self.dsh = CardDsh()
        reply = await self.run_process(line_menu.DSH_PANEL)
        self.assertNotIsInstance(reply, str)  # 卡片（Flex），不是錯誤字串
        self.assertEqual(self.dsh.calls, [])


class SwitchOrderTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE work_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL,
            enabled INTEGER NOT NULL, changed_at REAL NOT NULL, PRIMARY KEY(channel, sender))""")

    def state(self):
        return self.db.execute("SELECT enabled FROM work_preferences").fetchone()["enabled"]

    def test_late_old_on_cannot_override_newer_off(self):
        app.apply_work_switch(self.db, "u1", line_menu.DSH_OFF, 200.0)
        app.apply_work_switch(self.db, "u1", line_menu.DSH_ON, 100.0)
        self.assertEqual(self.state(), 0)

    def test_same_time_off_wins(self):
        app.apply_work_switch(self.db, "u1", line_menu.DSH_ON, 100.0)
        app.apply_work_switch(self.db, "u1", line_menu.DSH_OFF, 100.0)
        app.apply_work_switch(self.db, "u1", line_menu.DSH_ON, 100.0)
        self.assertEqual(self.state(), 0)

    def test_newer_event_applies(self):
        app.apply_work_switch(self.db, "u1", line_menu.DSH_OFF, 100.0)
        app.apply_work_switch(self.db, "u1", line_menu.DSH_ON, 101.0)
        self.assertEqual(self.state(), 1)


class RemovedSettingsTest(unittest.TestCase):
    """整則交給 DSH 的舊路線、和只有它在用的兩個設定（交辦附幾輪、要不要動電腦的判斷）都刪了。
    資料庫裡以前存的值留著不動；讀到、收到不認得的名字都不能丟例外。"""
    GONE = {"reply_route": "old", "dsh_context_turns": "5", "dsh_judge": "rule"}

    def test_gone_from_both_pages_and_docs(self):
        import line_control_page
        import line_spend
        import settings_doc
        import settings_doc_rows
        for page in (line_control_page.PAGE, str(settings_doc_rows.__dict__)):
            for name in (*self.GONE, "S.route", "新路線", "要不要動電腦", "spend_hk_task_route"):
                self.assertNotIn(name, page)
        for name in self.GONE:
            self.assertFalse(settings_doc.known(name), name)
        self.assertNotIn("route", line_spend.STEP_LABELS)

    def test_old_values_stay_and_nothing_raises(self):
        import asyncio
        import json

        import line_spend
        import line_usage
        import line_web_panel
        import settings_doc
        import settings_doc_fixture as fixture
        from test_line_care import CareWeb
        from test_line_web_panel import Hooks, database, keep_flags
        keep_flags(self)
        db = database()
        for name, value in self.GONE.items():
            line_inner.set_setting(db, "u1", name, value)
        old_rows = "SELECT name, value FROM inner_settings WHERE name IN (?,?,?) ORDER BY name"
        before = [tuple(row) for row in db.execute(old_rows, tuple(self.GONE))]
        self.assertEqual(dict(before), self.GONE)
        state = asyncio.run(line_web_panel.state(db, CareWeb(), "u1", Hooks()))
        self.assertNotIn("route", state)
        for name in self.GONE:  # 舊頁面還開著、按了舊按鈕：回一句不認得，不丟例外、不寫資料庫
            said = asyncio.run(line_web_panel.act(db, CareWeb(), "u1", {"op": name, "value": "assist"}, Hooks()))
            self.assertIn("不認得", said, name)
            self.assertEqual(settings_doc.tip(name), "")
        preset = asyncio.run(line_web_panel.act(db, CareWeb(), "u1", {
            "op": "preset_apply", "value": {"label": "x", "items": [["dsh_judge", "rule"]]}}, Hooks()))
        self.assertIn("不認得", preset)
        self.assertEqual([tuple(row) for row in db.execute(old_rows, tuple(self.GONE))], before)
        self.assertEqual(settings_doc.check(fixture.full_state()), [])
        # 以前存的「每件背景工作各自選的模型」：沒有人讀，按舊按鈕也不認得；舊用量紀錄還叫得出名字
        meta = sqlite3.connect(":memory:")
        line_spend._set(meta, "hk_tasks", json.dumps({"route": "deepseek-flash", "inner": "claude-sonnet-5-5"}))
        self.assertNotIn("hk", line_spend.panel_state(meta))
        self.assertIn("不認得", line_spend.panel_act(meta, "hk_task_route", "deepseek-flash"))
        self.assertEqual(line_usage.LABELS["route"], "判斷要不要用電腦")


if __name__ == "__main__":
    unittest.main()

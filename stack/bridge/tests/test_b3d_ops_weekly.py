"""
回覆數數封存庫（不分通道）、DeepSeek 餘額用直連那把金鑰、LINE 那兩行只在有 LINE token 時出現。全部離線。"""
from __future__ import annotations

import asyncio
import sqlite3
import types
import unittest
from unittest import mock

import httpx

import line_care
import xl_quick
from test_g3a1_schedule_host import NOW, OWNER, SETTINGS, Wire, database, prefer, run
from test_line_care import CareWeb

KEY = "sk-test-ds-0123456789"


def archive(rows):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE archive (msg_id TEXT PRIMARY KEY, chat_id TEXT, role TEXT, content TEXT, ts INTEGER)")
    db.executemany("INSERT INTO archive VALUES (?,?,?,?,?)", rows)
    return db


class Web(CareWeb):
    """碰到 Open WebUI 的任何一條路都算失敗。"""

    def __init__(self, rows=()):
        super().__init__()
        self.context = types.SimpleNamespace(db=archive(rows)) if rows is not None else None

    async def call(self, method, path, **kwargs):
        raise AssertionError(f"Open WebUI touched: {method} {path}")


class WeeklyTests(unittest.TestCase):
    def report(self, web, *, line=None, balance=""):
        db = database(line_owner=line is not None)
        if line:
            prefer(db, "兩邊都送")
        with mock.patch.object(line_care, "deepseek_balance", mock.AsyncMock(return_value=balance)):
            wire, _, _ = run(db, lambda s: s.care.weekly(OWNER, NOW), web=web, line=line)
        return (wire.line_texts() if line else wire.texts(SETTINGS))[0]

    def test_replies_come_from_the_archive_of_every_channel(self):
        now = int(NOW.timestamp())
        rows = [("a1", "line-chat", "assistant", "x", now - 60), ("a2", "dc-chat", "assistant", "x", now - 86400),
                ("a3", None, "assistant", "x", now - 6 * 86400), ("u1", "dc-chat", "user", "x", now - 60),
                ("old", "line-chat", "assistant", "x", now - 8 * 86400)]
        self.assertIn("這週一共回了 3 則。", self.report(Web(rows), balance="8.2 USD"))

    def test_without_line_token_no_line_rows(self):
        text = self.report(Web(()), balance="8.2 USD")
        self.assertNotIn("LINE 主動推播", text)
        self.assertNotIn("LINE 本月訊息額度", text)
        self.assertIn("備援帳戶餘額（DeepSeek）：8.2 USD", text)

    def test_unreadable_archive_is_left_out_not_zero(self):
        broken = Web(())
        broken.context.db.execute("DROP TABLE archive")
        for web in (Web(None), broken):
            text = self.report(web)
            self.assertNotIn("這週一共回了", text)
            self.assertIn("還在排隊的提醒", text)


class BalanceTests(unittest.TestCase):
    def ask(self, owner, keys=None, status=200):
        seen = []

        def handler(request):
            seen.append((str(request.url), request.headers.get("authorization")))
            return httpx.Response(status, json={"balance_infos": [{"total_balance": "8.20", "currency": "USD"}]}
                                  if status == 200 else {})

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                with mock.patch.dict(xl_quick._KEYS, keys or {"deepseek": ""}):
                    return await line_care.deepseek_balance(owner, http)
        return asyncio.run(go()), seen

    def test_key_from_the_direct_client(self):
        owner = Web(())
        owner.quick_client = xl_quick.Direct(None, keys={"deepseek": KEY})
        text, seen = self.ask(owner)
        self.assertEqual(text, "8.20 USD")
        self.assertEqual(seen, [("https://api.deepseek.com/user/balance", "Bearer " + KEY)])

    def test_falls_back_to_the_process_keys(self):
        self.assertEqual(self.ask(Web(()), {"deepseek": KEY})[0], "8.20 USD")
        self.assertEqual(self.ask(None, {"deepseek": KEY})[0], "8.20 USD")

    def test_no_key_or_error_is_skipped_quietly(self):
        self.assertEqual(self.ask(Web(())), ("", []))
        with self.assertLogs("line_care", "INFO") as logs:
            import logging
            logging.getLogger("line_care").info("marker")
            text, _ = self.ask(Web(()), {"deepseek": KEY}, status=500)
        self.assertEqual(text, "")
        self.assertNotIn(KEY, "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()

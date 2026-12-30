"""到價提醒由她用 reminder 工具設（說話一律是聊天，沒有句型規則）。
只用假報價、暫存資料庫，不連網、不叫模型。她聽不聽得懂用真模型測（stack/evals/tools2_real.py）。"""
import asyncio
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import line_care  # noqa: E402
import line_panels  # noqa: E402
import mylog_mcp  # noqa: E402
from test_line_care import CareWeb, FakeBooster, NOW, database  # noqa: E402

CHAT = ("台積電漲到2400通知我", "日圓低於0.2提醒我", "台積電到1200跟我說", "台積電到 2400 了耶", "我朋友說比特幣跌到 90000 會通知我",
        "火星幣到 100 通知我")


class Slow(FakeBooster):
    async def symbols(self, text):
        await asyncio.sleep(5)


class EverySentenceIsChat(unittest.TestCase):
    def test_no_sentence_is_taken_away_from_her(self):
        db = database()
        for text in CHAT:
            self.assertFalse(line_care.is_care_command(text), text)
            self.assertIsNone(asyncio.run(line_care.handle(db, CareWeb(FakeBooster(1)), "line", "u1", text)), text)
        self.assertFalse(hasattr(line_care, "ALERT_RE"))
        for text in ("我的到價", "取消到價 3", "/通知 到價 關"):
            self.assertTrue(line_care.is_care_command(text), text)


class Tool(unittest.TestCase):
    def setUp(self):
        self.db = database()
        self.addCleanup(self.db.close)

    def use(self, _error=False, _price=1450, _booster=None, **args):
        text, error = asyncio.run(line_care.alert_tool(self.db, "u1", args, _booster or FakeBooster(_price)))
        self.assertEqual(error, _error, text)
        return text

    def rows(self):
        return [tuple(r) for r in self.db.execute("SELECT symbol, label, op, target, done FROM price_alerts ORDER BY id")]

    def test_add_says_what_was_stored(self):
        said = self.use(action="add", text="台積電", price=">=2400")
        self.assertIn("到價 #P1 台積電 漲到 2400", said)
        self.assertIn("現在 1450", said)
        self.assertEqual(self.rows(), [("2330.TW", "台積電", "above", 2400.0, 0)])

    def test_no_side_follows_the_current_price(self):
        self.use(action="add", text="台積電", price=1200)
        self.assertEqual(self.rows()[0][2], "below")

    def test_currency_and_already_reached(self):
        said = self.use(action="add", text="日圓", price="<=0.2", _price=0.19)
        self.assertEqual(self.rows(), [("JPYTWD=X", "日圓", "below", 0.2, 0)])
        self.assertIn("已經到了", said)

    def test_nothing_is_stored_when_it_cannot_be(self):
        self.assertIn("認不得", self.use(True, action="add", text="小狗", price=3))
        self.assertIn("price", self.use(True, action="add", text="台積電"))
        with mock.patch.object(line_care, "ALERT_LOOKUP", 0.05):
            self.assertIn("沒存", self.use(True, _booster=Slow(1), action="add", text="台積電", price=3))
        self.assertEqual(self.rows(), [])

    def test_same_one_is_not_added_twice(self):
        self.use(action="add", text="台積電", price=2400)
        self.assertIn("本來就有", self.use(action="add", text="台積電", price=2400))
        self.assertEqual(len(self.rows()), 1)

    def test_old_rows_can_be_changed_and_cancelled(self):
        """以前句型規則存的（可能掛在他另一個身分底下）照樣列得出、改得了、取消得了。"""
        self.db.execute("INSERT INTO owners VALUES ('discord', 'd9')")
        self.db.execute("INSERT INTO price_alerts (channel, sender, symbol, label, op, target, created_at) "
                        "VALUES ('line','d9','2330.TW','台積電','above',2400,1)")
        self.assertIn("到價 #P1 台積電 漲到 2400", self.use(action="list"))
        said = self.use(action="change", id="P1", price=1000)
        self.assertIn("到價 #P1 台積電 跌到 1000", said)
        self.assertIn("原本是：到價 #P1 台積電 漲到 2400", said)
        self.assertIn("取消了：到價 #P1", self.use(action="cancel", id="P1"))
        self.assertIn("沒有這個編號", self.use(True, action="cancel", id="P1"))

    def test_a_tool_alert_is_checked_and_shown_like_before(self):
        self.use(action="add", text="台積電", price=2400)
        listed = asyncio.run(line_care.handle(self.db, None, "line", "u1", "我的到價"))
        self.assertIn("#1 台積電 ≥ 2400", listed)
        sent = []

        class S:
            db, webui, channel = self.db, CareWeb(FakeBooster(2405)), None
        care = line_care.Care(S())

        async def send(channel, sender, said, *_a, **_k):
            sent.append((channel, sender, said))
            return True
        care.send = send
        asyncio.run(care.price_alerts())
        self.assertEqual(len(sent), 1, sent)
        self.assertEqual(sent[0][:2], ("line", "u1"))
        self.assertIn("台積電", sent[0][2])
        self.assertEqual(self.rows()[0][-1], 1)


class ThroughTheServer(unittest.TestCase):
    def test_reminder_tool_reaches_price_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "x.sqlite3")
            source, target = database(), sqlite3.connect(path)
            source.backup(target)
            target.close()

            def call(**args):
                reply = mylog_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "reminder", "arguments": args}}, path)
                return reply["result"]["content"][0]["text"], reply["result"].get("isError")
            with mock.patch.object(mylog_mcp, "_booster", lambda: FakeBooster(1450)):
                said, error = call(action="add", text="台積電", price=">=2400")
                self.assertFalse(error, said)
                self.assertIn("到價 #P1", said)
                call(action="add", text="繳費", when="2099-01-01 08:00")
                both, _ = call(action="list")
                self.assertIn("到價 #P1 台積電", both)
                self.assertIn("繳費", both)
                self.assertIn("不用【本輪授權】", both)  # 真模型：看到授權「無」就不敢取消自己的提醒
                said, _ = call(action="cancel", id=1)  # 沒有 P＝時間那種，不會誤刪到價
                self.assertIn("繳費", said)
                self.assertIn("到價 #P1", call(action="list")[0])
                self.assertIn("取消了：到價 #P1", call(action="cancel", id="#P1")[0])


class Form(unittest.TestCase):
    """設定面板那一格是表單（按了「新增到價」才問），只拆欄位。"""
    def test_fields(self):
        for text, want in (("台積電 2400", ("台積電", "", 2400.0)), ("日圓低於 0.2", ("日圓", "below", 0.2)),
                           ("比特幣跌到 90000", ("比特幣", "below", 90000.0)), ("台積電漲到2400通知我", ("台積電", "above", 2400.0)),
                           ("2330 2400", ("2330", "", 2400.0)), ("台積電", None)):
            self.assertEqual(line_panels.alert_fields(text), want, text)


if __name__ == "__main__":
    unittest.main()

"""指令表（xl_commands）每一條、快速道不叫大腦、和舊 app.is_fast 同一組判斷。
全部用記憶體 sqlite、假大腦、假 id；不連 DSH、Discord、LINE。"""
from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import her_name  # noqa: E402
import xl_commands as X  # noqa: E402
import xl_host  # noqa: E402
import xl_turn  # noqa: E402
import xl_sqlite  # noqa: E402

OWNER = "U_owner_fake_b2"
OTHER = "U_other_fake_b2"


def msg(message_id, text, *, sender=OWNER, chat="room-b2", channel="discord", **extra):
    return {"channel": channel, "chat": chat, "sender": sender, "message_id": message_id, "text": text, **extra}


class TableShape(unittest.TestCase):
    def test_every_entry_has_samples_legacy_and_legal_kind(self):
        ids = set()
        for command in X.TABLE:
            self.assertIn(command.kind, X.KINDS, command.id)
            self.assertTrue(command.samples, f"{command.id} 沒有代表句")
            self.assertTrue(command.legacy, command.id)
            self.assertRegex(command.parity, r"^C([1-9]|1\d|2[0-2])$")
            self.assertIn(command.room, (her_name.HER, "設定"))
            self.assertNotIn(command.id, ids)
            ids.add(command.id)

    def test_every_sample_matches_its_own_entry(self):
        for command in X.TABLE:
            for sample in command.samples:
                with self.subTest(command=command.id, sample=sample):
                    found = X.match(sample)
                    self.assertIsNotNone(found)
                    self.assertEqual(found.id, command.id)
                    self.assertEqual(X.kind_of(sample, owner=True), command.kind)

    def test_plain_chat_and_others_go_to_brain(self):
        for text in ("今天好累", "你覺得要不要買那台相機", "/不存在的指令", ""):
            self.assertIsNone(X.match(text))
            self.assertEqual(X.kind_of(text, owner=True), X.BRAIN)
        for command in X.TABLE:  # 別人沒有指令可用
            for sample in command.samples:
                self.assertEqual(X.kind_of(sample, owner=False), X.BRAIN)

    def test_whitelisted_postback_normalizes_to_command(self):
        import line_menu
        data = line_menu.POSTBACK_PREFIX + line_menu.MENU_PANEL
        if line_menu.postback_prompt(data) is None:
            self.skipTest("白名單格式不同")
        self.assertEqual(X.match(data).id, "menu")

    def test_dsh_work_strips_prefix_and_cancel_words(self):
        self.assertEqual(X.strip_work_prefix("/dsh 幫我整理桌面"), "幫我整理桌面")
        self.assertEqual(X.strip_work_prefix("/dsh on"), "on")  # 只在 brain 道用到；/dsh on 本身是 fast
        self.assertEqual(X.kind_of("/dsh on"), X.FAST)
        self.assertEqual(X.strip_work_prefix("今天好累"), "今天好累")
        for word in ("算了", "算了啦", "不用了。", "取消", "停！"):
            self.assertTrue(X.is_cancel(word), word)
        for word in ("算了吧我們去吃飯", "取消到價 3", ""):
            self.assertFalse(X.is_cancel(word), word)


class LegacyParity(unittest.TestCase):
    """舊路徑 app.is_fast 認的快速指令，新表一定也認（新表多認的：care／schedule／記住：等確定性指令）。"""

    @classmethod
    def setUpClass(cls):
        import app
        cls.app = app

    def test_legacy_fast_is_subset(self):
        app = self.app
        texts = sorted(app.FAST_EXACT) + [f"{head} 參數" for head in sorted(app.FAST_HEADS)] + sorted(app.FAST_HEADS)
        texts += ["/deep", "/deep on", "/deep off", "/deep ask"]
        for text in texts:
            if app.is_fast(text):
                with self.subTest(text=text):
                    self.assertTrue(X.is_fast(text), X.kind_of(text))

    def test_long_running_are_not_fast(self):
        for text in ("/dsh 幫我整理桌面", "/deep 台灣電價怎麼算", "今天好累"):
            self.assertFalse(self.app.is_fast(text))
            self.assertFalse(X.is_fast(text))


class FastLaneNoBrain(unittest.TestCase):
    """快速道（fast、helper）不叫大腦、不排隊；runner 拿到原句和對到的指令。"""

    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.brain = xl_host.EchoBrain()
        self.runs = []

        def runner(item, command, text):
            self.runs.append((command.id if command else None, text))
            return {"altText": "卡片", "type": "flex"} if command and command.room == "設定" else f"好，{text}"

        self.turn = xl_turn.TurnFlow(db=self.db, runner=runner, finish=lambda text, **kw: {"bubbles": [text]})
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], turn=self.turn)

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def test_every_fast_and_helper_sample_skips_brain(self):
        n = 0
        for command in X.TABLE:
            if command.kind not in (X.FAST, X.HELPER):
                continue
            for sample in command.samples:
                n += 1
                with self.subTest(command=command.id, sample=sample):
                    out = self.host.receive(msg(f"m{n}", sample))
                    self.assertTrue(out.get("fast"), out)
                    self.assertEqual(len(self.host.queue), 0)
                    self.assertEqual(self.runs[-1][0], command.id)
        self.assertFalse(self.host.process_one())  # 佇列是空的
        self.assertEqual(self.brain.calls, [])
        self.assertGreaterEqual(n, 30)
        self.assertTrue(self.turn.cards)  # 設定頻道的卡片留給薄轉接層畫

    def test_brain_samples_are_queued(self):
        for i, command in enumerate(c for c in X.TABLE if c.kind == X.BRAIN):
            out = self.host.receive(msg(f"q{i}", command.samples[0]))
            self.assertIn("queued", out)
        self.assertEqual(self.runs, [])

    def test_other_people_never_use_fast_lane(self):
        out = self.host.receive(msg("o1", "/menu", sender=OTHER))
        self.assertIn("queued", out)
        self.assertEqual(self.runs, [])

    def test_fast_reply_goes_to_outbox_in_order(self):
        self.host.receive(msg("f1", "/result"))
        sent = self.host.take("discord")
        self.assertEqual([s["text"] for s in sent], ["好，/result"])

    def test_runner_error_answers_short_message(self):
        self.turn.runner = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
        self.host.receive(msg("e1", "/pc"))
        self.assertIn("出錯", self.host.take("discord")[0]["text"])

    def test_fast_lane_ignores_queue_full(self):
        self.host._settings_override["xlh_queue_max"] = 1
        self.host.receive(msg("b1", "聊天一"))
        with self.assertRaises(xl_host.QueueFull):
            self.host.receive(msg("b2", "聊天二"))
        self.assertTrue(self.host.receive(msg("b3", "/help")).get("fast"))  # 指令不被排滿擋住


if __name__ == "__main__":
    unittest.main()

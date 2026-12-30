"""送出帳 ob_outbox。
全部用記憶體或系統暫存區的 sqlite、假 id；不連 LINE／Discord。"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_outbox  # noqa: E402
import line_sqlite  # noqa: E402

HIM = "U_owner_fake"
ROOM = "dc_channel_fake"


class OutboxTestCase(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        line_outbox.bind(self.db)

    def tearDown(self):
        line_outbox.bind(None)
        self.db.close()


class ReserveTests(OutboxTestCase):
    def test_reserve_returns_one_key_per_bubble(self):
        keys = line_outbox.reserve("req-1", "line", HIM, 3)
        self.assertEqual(keys, ["ob:req-1:0", "ob:req-1:1", "ob:req-1:2"])
        for key in keys:
            self.assertEqual(line_outbox.state(key), "pending")

    def test_reserve_twice_is_idempotent(self):
        first = line_outbox.reserve("req-1", "line", HIM, 2)
        line_outbox.mark(first[0], "sending")
        line_outbox.mark(first[0], "sent")
        again = line_outbox.reserve("req-1", "line", HIM, 2)
        self.assertEqual(first, again)
        self.assertEqual(line_outbox.state(first[0]), "sent")  # 不會被重設成 pending
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ob_outbox").fetchone()[0], 2)

    def test_reserve_zero(self):
        self.assertEqual(line_outbox.reserve("req-0", "line", HIM, 0), [])

    def test_reserve_without_database_still_gives_keys(self):
        line_outbox.bind(None)
        self.assertEqual(line_outbox.reserve("req-9", "line", HIM, 2), ["ob:req-9:0", "ob:req-9:1"])


class StateMachineTests(OutboxTestCase):
    """送出帳的六種狀態：只能照規定的順序換。"""

    def test_happy_path(self):
        key = line_outbox.reserve("req-1", "line", HIM, 1)[0]
        self.assertTrue(line_outbox.mark(key, "sending"))
        self.assertEqual(line_outbox.state(key), "sending")
        self.assertTrue(line_outbox.mark(key, "sent"))
        self.assertEqual(line_outbox.state(key), "sent")

    def test_timeout_is_unknown(self):
        key = line_outbox.reserve("req-2", "line", HIM, 1)[0]
        line_outbox.mark(key, "sending")
        self.assertTrue(line_outbox.mark(key, "unknown"))
        self.assertEqual(line_outbox.state(key), "unknown")

    def test_4xx_is_not_sent_and_may_retry(self):
        key = line_outbox.reserve("req-3", "line", HIM, 1)[0]
        line_outbox.mark(key, "sending")
        self.assertTrue(line_outbox.mark(key, "not_sent"))
        self.assertEqual(line_outbox.state(key), "not_sent")
        self.assertTrue(line_outbox.mark(key, "sending"))  # 確定沒送出去，可以走退路再送

    def test_guard_refusal_is_blocked(self):
        key = line_outbox.reserve("req-4", "line", HIM, 1)[0]
        self.assertTrue(line_outbox.mark(key, "blocked"))
        self.assertEqual(line_outbox.state(key), "blocked")
        self.assertFalse(line_outbox.mark(key, "sending"))

    def test_sent_is_never_sent_again(self):
        key = line_outbox.reserve("req-5", "line", HIM, 1)[0]
        line_outbox.mark(key, "sending")
        line_outbox.mark(key, "sent")
        self.assertFalse(line_outbox.mark(key, "sending"))
        self.assertFalse(line_outbox.mark(key, "unknown"))
        self.assertEqual(line_outbox.state(key), "sent")

    def test_unknown_is_never_resent(self):
        key = line_outbox.reserve("req-6", "line", HIM, 1)[0]
        line_outbox.mark(key, "sending")
        line_outbox.mark(key, "unknown")
        self.assertFalse(line_outbox.mark(key, "sending"))
        self.assertEqual(line_outbox.state(key), "unknown")

    def test_late_answer_can_settle_unknown(self):
        key = line_outbox.reserve("req-7", "line", HIM, 1)[0]
        line_outbox.mark(key, "sending")
        line_outbox.mark(key, "unknown")
        self.assertTrue(line_outbox.mark(key, "sent"))

    def test_two_senders_cannot_both_claim(self):
        key = line_outbox.reserve("req-8", "line", HIM, 1)[0]
        self.assertTrue(line_outbox.mark(key, "sending"))
        self.assertFalse(line_outbox.mark(key, "sending"))

    def test_design_spellings_are_accepted(self):
        a, b = line_outbox.reserve("req-9", "line", HIM, 2)
        line_outbox.mark(a, "sending")
        self.assertTrue(line_outbox.mark(a, "notsent"))
        self.assertEqual(line_outbox.state(a), "not_sent")
        self.assertTrue(line_outbox.mark(b, "refused"))
        self.assertEqual(line_outbox.state(b), "blocked")

    def test_unknown_state_name_raises(self):
        key = line_outbox.reserve("req-10", "line", HIM, 1)[0]
        with self.assertRaises(ValueError):
            line_outbox.mark(key, "delivered")

    def test_mark_unreserved_key(self):
        self.assertFalse(line_outbox.mark("ob:nope:0", "sent"))
        self.assertIsNone(line_outbox.state("ob:nope:0"))

    def test_without_database_sending_is_allowed(self):
        # 帳壞掉不能讓這一輪的回覆送不出去（fish-sessionless：帳本錯誤不影響這一輪）
        line_outbox.bind(None)
        self.assertTrue(line_outbox.mark("ob:req:0", "sending"))
        self.assertFalse(line_outbox.mark("ob:req:0", "sent"))


class RecoveryTests(unittest.TestCase):
    """重啟時 sending 一律改 unknown、不重送；下一輪拿得到一次。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "bridge.sqlite3")

    def tearDown(self):
        line_outbox.bind(None)
        self.tmp.cleanup()

    def test_restart_turns_sending_into_unknown(self):
        db = line_sqlite.connect(self.path)
        line_outbox.bind(db)
        keys = line_outbox.reserve("req-1", "line", HIM, 3)
        line_outbox.mark(keys[0], "sending")
        line_outbox.mark(keys[0], "sent")
        line_outbox.mark(keys[1], "sending")  # 程序在這裡當掉
        db.close()

        db = line_sqlite.connect(self.path)  # 重啟
        line_outbox.bind(db)
        self.assertEqual(line_outbox.recover_on_start(), 1)
        self.assertEqual(line_outbox.state(keys[0]), "sent")
        self.assertEqual(line_outbox.state(keys[1]), "unknown")
        self.assertEqual(line_outbox.state(keys[2]), "pending")
        self.assertFalse(line_outbox.mark(keys[1], "sending"))  # 不重送
        self.assertEqual(line_outbox.recover_on_start(), 0)

        rows = line_outbox.pending_unknown(HIM)
        self.assertEqual([row["key"] for row in rows], [keys[1]])
        self.assertEqual(rows[0]["channel"], "line")
        self.assertEqual(rows[0]["seq"], 1)
        self.assertEqual(rows[0]["total"], 3)
        self.assertEqual(len(line_outbox.pending_unknown(HIM)), 1)  # 她還沒聽到就還在
        line_outbox.mark_told([keys[1]])
        self.assertEqual(line_outbox.pending_unknown(HIM), [])  # 說過就不再說
        db.close()

    def test_note_for_next_turn(self):
        db = sqlite3.connect(":memory:")
        line_outbox.bind(db)
        key = line_outbox.reserve("req-2", "line", HIM, 1)[0]
        line_outbox.mark(key, "sending")
        line_outbox.mark(key, "unknown")
        rows = line_outbox.pending_unknown(HIM)
        note = line_outbox.unknown_note(rows, {key: "今天晚上要不要一起看那部電影，我已經查好場次了喔，也幫你看了停車場和附近的餐廳，七點半那場"})
        self.assertIn("可能沒送到", note)
        self.assertIn("今天晚上要不要一起看", note)
        self.assertNotIn("七點半那場", note)  # 只帶前 40 字
        self.assertEqual(line_outbox.unknown_note([]), "")
        self.assertIn("可能沒送到", line_outbox.unknown_note(rows))  # 沒有原文也有一句
        db.close()

    def test_pending_unknown_by_sender_not_target(self):
        db = sqlite3.connect(":memory:")
        line_outbox.bind(db)
        key = line_outbox.reserve("req-3", "discord", ROOM, 1, sender=HIM)[0]
        line_outbox.mark(key, "sending")
        line_outbox.mark(key, "unknown")
        self.assertEqual(line_outbox.pending_unknown("someone_else"), [])
        self.assertEqual([row["key"] for row in line_outbox.pending_unknown(HIM)], [key])
        db.close()

    def test_recover_without_database(self):
        line_outbox.bind(None)
        self.assertEqual(line_outbox.recover_on_start(), 0)
        self.assertEqual(line_outbox.pending_unknown(HIM), [])


class BridgeConnectionTests(unittest.TestCase):
    """bridge 的連線是 LockedConnection＋sqlite3.Row（app.open_db），兩邊都要能用。"""

    def test_locked_connection_with_row_factory(self):
        db = line_sqlite.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_outbox.bind(db)
        try:
            key = line_outbox.reserve("req-r", "line", HIM, 1)[0]
            self.assertTrue(line_outbox.mark(key, "sending"))
            self.assertTrue(line_outbox.mark(key, "unknown"))
            self.assertEqual(line_outbox.state(key), "unknown")
            self.assertEqual([row["key"] for row in line_outbox.pending_unknown(HIM)], [key])
        finally:
            line_outbox.bind(None)
            db.close()


class NoContentTests(OutboxTestCase):
    """帳只記狀態、通道、長度、時間，不記內容。"""

    def test_outbox_keeps_no_text(self):
        text = "這是一段不該進帳本的回覆內容"
        key = line_outbox.reserve("req-1", "line", HIM, 1)[0]
        line_outbox.mark(key, "sending", length=len(text))
        line_outbox.mark(key, "sent")
        dump = json.dumps(self.db.execute("SELECT * FROM ob_outbox").fetchall(), ensure_ascii=False)
        self.assertNotIn(text, dump)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(ob_outbox)").fetchall()}
        self.assertFalse(columns & {"text", "prompt", "reply", "content", "message", "payload"})
        self.assertEqual(self.db.execute("SELECT length FROM ob_outbox").fetchone()[0], len(text))

    def test_old_settled_rows_are_pruned(self):
        key = line_outbox.reserve("req-old", "line", HIM, 1)[0]
        line_outbox.mark(key, "sending")
        line_outbox.mark(key, "sent")
        self.db.execute("UPDATE ob_outbox SET updated=updated-?", (line_outbox.KEEP_DAYS * 86400 + 60,))
        line_outbox.reserve("req-new", "line", HIM, 1)
        self.assertIsNone(line_outbox.state(key))


if __name__ == "__main__":
    unittest.main()

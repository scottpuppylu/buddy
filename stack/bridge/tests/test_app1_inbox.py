"""收件匣。"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

import app_inbox


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.sqlite3"
        self.now = 1_800_000_000.0
        self.inbox = self.open()

    def open(self):
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        return app_inbox.Inbox(db, clock=lambda: self.now)

    def texts(self, after, inbox=None):
        return [item["text"] for item in (inbox or self.inbox).page(after)[0]]

    def test_reopen_before_ack_keeps_everything_once_in_order(self):
        self.inbox.join("d1")
        for n in range(5):
            self.inbox.put(f"k{n}", f"第 {n} 則")
        self.inbox.ack("d1", self.inbox.box, 2)
        self.inbox.db.close()  # 重開 bridge
        again = self.open()
        self.assertEqual(again.box, self.inbox.box)
        self.assertEqual(again.put("k3", "第 3 則"), 4)  # 重開後又交來同一個泡泡
        self.assertEqual(self.texts(again.start("d1", again.box, 2), again), ["第 2 則", "第 3 則", "第 4 則"])

    def test_same_key_is_one_row(self):
        self.assertEqual(self.inbox.put("k", "一"), self.inbox.put("k", "一"))
        self.assertEqual(self.texts(0), ["一"])

    def test_failed_write_raises_and_leaves_nothing(self):
        self.inbox.db.execute("PRAGMA query_only=ON")
        with self.assertRaises(sqlite3.Error):
            self.inbox.put("k", "寫不進去")
        self.inbox.db.execute("PRAGMA query_only=OFF")
        self.assertEqual(self.texts(0), [])

    def test_pages_cover_everything_without_gap(self):
        for n in range(120):
            self.inbox.put(f"k{n}", "長" * (9000 if n % 7 == 0 else 10))
        self.inbox.put("big", "大" * (app_inbox.PAGE_CHARS + 5))
        self.inbox.put("tail", "尾")
        after, seen, more = 0, [], True
        while more:
            items, more, after = self.inbox.page(after)
            self.assertTrue(items)
            seen += [item["seq"] for item in items]
        self.assertEqual(seen, list(range(1, 123)))

    def test_ack_only_moves_forward_and_not_past_the_end(self):
        self.inbox.put("a", "一")
        self.inbox.put("b", "二")
        self.assertTrue(self.inbox.ack("d1", self.inbox.box, 999))
        self.assertEqual(self.inbox.acked("d1"), 2)
        self.inbox.ack("d1", self.inbox.box, 1)
        self.assertEqual(self.inbox.acked("d1"), 2)
        self.assertFalse(self.inbox.ack("d1", "other", 2))

    def test_rebuilt_or_rolled_back_inbox_does_not_lose_messages(self):
        self.inbox.put("a", "一")
        self.assertEqual(self.inbox.start("d1", "old-box", 500), 0)
        self.assertEqual(self.inbox.start("d1", self.inbox.box, 500), 0)
        self.assertEqual(self.inbox.start("d1", self.inbox.box, 1), 1)

    def test_start_is_kept_when_everything_acked_was_pruned(self):
        self.inbox.join("d1")
        self.inbox.put("a", "一")
        self.inbox.ack("d1", self.inbox.box, 1)
        self.now += app_inbox.KEEP + 1
        self.assertEqual(self.inbox.prune(), 1)
        self.assertEqual(self.inbox.start("d1", self.inbox.box, 1), 1)
        self.assertEqual(self.inbox.put("b", "二"), 2)  # 編號不回頭
        self.assertEqual(self.texts(1), ["二"])

    def test_prune_waits_for_every_phone(self):
        self.inbox.join("d1")
        self.inbox.join("d2")
        self.inbox.put("a", "一")
        self.inbox.ack("d1", self.inbox.box, 1)
        self.now += app_inbox.KEEP + 1
        self.assertEqual(self.inbox.prune(), 0)
        self.inbox.keep_only(["d1"])
        self.assertEqual(self.inbox.prune(), 1)

    def test_new_phone_gets_only_what_nobody_received(self):
        self.inbox.join("old")
        self.inbox.put("a", "收過")
        self.inbox.ack("old", self.inbox.box, 1)
        self.inbox.put("b", "還沒收")
        self.inbox.keep_only([])
        self.assertEqual(self.texts(self.inbox.join("new")), ["還沒收"])

    def test_accept_once(self):
        self.assertEqual(self.inbox.accepted("u1"), (False, None))
        seq = self.inbox.accept("u1", "嗨")
        self.assertEqual(self.inbox.accepted("u1"), (True, seq))
        item = self.inbox.page(0)[0][0]
        self.assertEqual((item["key"], item["role"], item["kind"]), ("self:u1", "me", "self"))
        self.inbox.accept("approve:1")
        self.assertEqual(self.inbox.accepted("approve:1"), (True, None))

    def test_waiting_messages_are_released_in_order_once(self):
        self.inbox.wait("p1", "proactive", "早安")
        self.inbox.wait("p2", "proactive", "吃飯沒")
        self.inbox.wait("p2", "proactive", "吃飯沒")
        self.assertEqual(self.texts(0), [])
        self.assertEqual(self.inbox.release(), 2)
        self.assertEqual(self.inbox.release(), 0)
        self.assertEqual(self.texts(0), ["早安", "吃飯沒"])

    def test_address_number_only_grows(self):
        self.assertIsNone(self.inbox.address())
        self.assertEqual(self.inbox.set_address("https://a.test"), {"url": "https://a.test", "n": 1})
        self.assertEqual(self.inbox.set_address("https://a.test")["n"], 1)
        self.assertEqual(self.open().set_address("https://b.test")["n"], 2)


if __name__ == "__main__":
    unittest.main()

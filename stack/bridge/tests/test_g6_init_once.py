"""line_inner 每讀一次設定都重跑 3 個 CREATE＋PRAGMA；送 LINE 前每個卡片字串都重讀一次金鑰清單。
改成：建表每條連線只跑一次；遮蔽金鑰在最外層取一次清單往下傳。"""
import sqlite3
import unittest
from unittest import mock

import line_guard
import line_inner


class InitOnceTests(unittest.TestCase):
    def test_tables_are_created_once_per_connection(self):
        db = sqlite3.connect(":memory:")  # 真的 sqlite3 連線（不能弱參照，也不能掛屬性）
        sql = []
        db.set_trace_callback(sql.append)
        for _ in range(5):
            line_inner.setting(db, "u", "mood")
        creates = [s for s in sql if s.startswith("CREATE TABLE")]
        # 每張表只建一次
        self.assertEqual(len(creates), len(set(creates)))
        self.assertEqual(len(creates), 4)
        self.assertTrue(any("inner_settings_log" in s for s in creates))
        self.assertEqual(len([s for s in sql if s.startswith("SELECT value")]), 5)
        db.close()

    def test_each_new_connection_still_gets_its_tables(self):
        for _ in range(line_inner.READY_MAX + 3):
            db = sqlite3.connect(":memory:")
            line_inner.set_setting(db, "u", "mood", "off")
            self.assertEqual(line_inner.setting(db, "u", "mood"), "off")
            db.close()
        self.assertLessEqual(len(line_inner._READY), line_inner.READY_MAX)


class SecretsOnceTests(unittest.TestCase):
    def test_card_reads_the_secret_list_once(self):
        card = {"type": "bubble", "body": {"contents": [{"type": "text", "text": f"第 {i} 行"} for i in range(50)]}}
        with mock.patch.object(line_guard, "known_secrets", return_value=["s" * 20]) as known:
            line_guard.redact_outgoing(card)
        self.assertEqual(known.call_count, 1)

    def test_secret_in_a_nested_leaf_is_still_masked(self):
        secret = "k" * 24
        card = {"body": {"contents": [{"text": "ok"}, {"text": f"金鑰 {secret}"}]}, "alt": [secret]}
        with mock.patch.object(line_guard, "known_secrets", return_value=[secret]):
            out = line_guard.redact_outgoing(card)
        self.assertNotIn(secret, str(out))
        self.assertEqual(out["body"]["contents"][0]["text"], "ok")


if __name__ == "__main__":
    unittest.main()

"""中文搜尋：
二字中文與異體字 FTS5、不走 LIKE 全表掃描、VACUUM 與舊 trigram 自動重建、
移除 5,000 對排除與 >600 字置中片段、背景錨點 z_null 校準、凸組合混合排序與設定頁參數。
"""
import math
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402

NOW = 1_800_000_000.0


class BigramFtsTests(unittest.TestCase):
    """archive_fts 改 unicode61 + bigram、異體折疊、不掃表、VACUUM 與自動遷移。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "a.sqlite3")
        self.ctx = LC.LineContext(self.db_path)
        self.addCleanup(self.ctx.db.close)

    def _seed(self, rows):
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)

    def test_two_char_chinese_variants_and_user_lines_t35_v4(self):
        self._seed([
            ("m1", "c1", "user", "我完全不吃香菜，但喜歡加蔥花", NOW - 400),
            ("m2", "c1", "user", "去年冬天跟小婷去大阪逛黑門市場", NOW - 300),
            ("m3", "c1", "user", "臺北市大安區那家牛肉麵超好吃", NOW - 200),
            ("m4", "c1", "user", "週末跟阿哲在台中公園慢跑", NOW - 100),
            ("m5", "c1", "user", "我查過 sqlite 的設定方法了", NOW - 50),
        ])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "香菜")], ["m1"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "大阪")], ["m2"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "小婷")], ["m2"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "台北")], ["m3"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "臺中")], ["m4"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "sqlite")], ["m5"])

        self.assertEqual([r[0] for r in line_facts.user_lines(self.ctx.db, "上次說的香菜")], ["m1"])
        self.assertEqual([r[0] for r in line_facts.user_lines(self.ctx.db, "大阪那次")], ["m2"])
        self.assertEqual([r[0] for r in line_facts.user_lines(self.ctx.db, "你記得小婷嗎")], ["m2"])
        self.assertEqual([r[0] for r in line_facts.user_lines(self.ctx.db, "台北")], ["m3"])
        self.assertEqual([r[0] for r in line_facts.user_lines(self.ctx.db, "阿哲")], ["m4"])
        self.assertTrue(any("香菜" in s for s in line_facts.support(self.ctx.db, "你之前說不吃香菜")))

    def test_two_char_search_uses_fts_match_never_like_v5(self):
        self._seed([
            ("m1", "c1", "user", "我最喜歡喝香菜檸檬汁", NOW - 10),
            ("m2", "c1", "user", "臺北市信義區看夜景", NOW - 5),
        ])
        seen_sql = []
        raw_conn = self.ctx.db._conn
        raw_conn.set_trace_callback(seen_sql.append)
        self.addCleanup(raw_conn.set_trace_callback, None)

        res = line_facts.search(self.ctx.db, "香菜 台北")
        self.assertEqual(res, [])  # 兩者在不同列，AND 不該誤中
        res2 = line_facts.search(self.ctx.db, "香菜")
        self.assertEqual([r["msg_id"] for r in res2], ["m1"])

        search_sqls = [s for s in seen_sql if "archive_fts" in s]
        self.assertTrue(any("MATCH" in s for s in search_sqls), search_sqls)
        self.assertFalse(any(" LIKE " in s.upper() for s in search_sqls), search_sqls)

    def test_vacuum_safe_triggers_and_legacy_trigram_auto_migration_v6(self):
        # 1) VACUUM 後更新／刪除不誤刪別列，總筆數始終一致
        self._seed([
            ("m1", "c1", "user", "原本愛吃香菜", NOW - 20),
            ("m2", "c1", "user", "去年去大阪旅遊", NOW - 10),
        ])
        self.ctx.db.execute("VACUUM")
        with self.ctx.db:
            self.ctx.db.execute("UPDATE archive SET content='現在改吃九層塔' WHERE msg_id='m1'")
            self.ctx.db.execute("DELETE FROM archive WHERE msg_id='m2'")
        self.assertEqual(line_facts.search(self.ctx.db, "香菜"), [])
        self.assertEqual(line_facts.search(self.ctx.db, "大阪"), [])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "九層塔")], ["m1"])
        for tbl in ("archive", "archive_fts", "archive_fts_map"):
            self.assertEqual(self.ctx.db.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0], 1, tbl)

        # 2) 舊版 trigram 索引庫啟動時自動偵測並升級重建成 bigram FTS5
        legacy_path = os.path.join(self.tmp.name, "legacy.sqlite3")
        raw = sqlite3.connect(legacy_path)
        raw.executescript("""
            CREATE TABLE archive (msg_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, role TEXT NOT NULL,
                content TEXT NOT NULL, ts INTEGER NOT NULL);
            CREATE VIRTUAL TABLE archive_fts USING fts5(content, msg_id UNINDEXED, tokenize='trigram');
            CREATE TRIGGER archive_fts_ai AFTER INSERT ON archive BEGIN
                INSERT INTO archive_fts(rowid, content, msg_id) VALUES (new.rowid, new.content, new.msg_id); END;
            INSERT INTO archive VALUES ('o1', 'c1', 'user', '去大阪吃香菜鍋', 1000);
        """)
        self.assertEqual(raw.execute("SELECT msg_id FROM archive_fts WHERE archive_fts MATCH '大阪'").fetchall(), [])
        raw.close()

        migrated = LC.LineContext(legacy_path)
        self.addCleanup(migrated.db.close)
        ddl = migrated.db.execute("SELECT sql FROM sqlite_master WHERE name='archive_fts'").fetchone()[0]
        self.assertIn("unicode61", ddl)
        self.assertEqual([r["msg_id"] for r in line_facts.search(migrated.db, "大阪")], ["o1"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(migrated.db, "香菜")], ["o1"])
        self.assertEqual([r[0] for r in line_facts.user_lines(migrated.db, "大阪那次")], ["o1"])


class RecentLongArchiveAndCalibrationTests(unittest.TestCase):
    """z_null 校準、凸組合排序、設定頁參數。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "ctx.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_recent_long_message_beyond_600_chars_found_in_related_v3_t35(self):
        long_msg = "今天工作超累聊了很多雜事" + "哈" * 680 + "，下個月決定跟小婷一起去大阪吃大阪燒！"
        with self.ctx.db:
            self.ctx.db.executemany(
                "INSERT INTO archive VALUES (?, 'c1', ?, ?, ?)",
                [
                    ("u1", "user", "早安今天天氣不錯", int(NOW) - 400),
                    ("a1", "assistant", "早安呀。", int(NOW) - 399),
                    ("u2", "user", long_msg, int(NOW) - 200),
                    ("a2", "assistant", "聽起來很棒耶。", int(NOW) - 199),
                ],
            )
        self.ctx._build_units()
        self.assertEqual(len(self.ctx._units), 2)  # 確實在最新 5,000 組內（舊版會被 _fts_units 排除）
        rel = self.ctx.related("大阪那次跟誰去", set())
        self.assertIn("大阪", rel)
        self.assertIn("小婷", rel)

    def test_null_anchor_z_fixes_small_n_and_blocks_casual_queries(self):
        class FakeEmbed:
            def available(self):
                return True

            def embed(self, texts, kind="passage"):
                out = []
                for t in texts:
                    if ("舊球鞋" in t or "寬楦" in t) and ("橘貓" not in t):
                        out.append([0.96, 0.28])
                    else:
                        out.append([0.28, 0.96])
                return out

        self.ctx.embedder = FakeEmbed()
        memories = [
            {"id": "target", "content": "慢跑鞋的鞋底磨平了，前腳掌會卡，有考慮換成寬楦的", "type": "user",
             "path": "line/preferences", "created_at": int(NOW) - 86400 * 10},
        ] + [
            {"id": f"m{i}", "content": f"第{i}條平常紀錄：喜歡週三晚上整理書桌與聽音樂", "type": "user",
             "path": "line/preferences", "created_at": int(NOW) - 86400 * (20 + i)}
            for i in range(7)  # N=8：舊版樣本 z 最大只能 sqrt(7)≈2.646 < 3.0，數學無解
        ]
        sim = self.ctx.similarity(memories, "我這雙舊球鞋好像越來越磨腳", "")
        self.assertIsNotNone(sim)
        self.assertGreater(sim["target"], 3.0)

        saved_mode = LC.CORE_MODE
        LC.CORE_MODE = "sections"
        self.addCleanup(setattr, LC, "CORE_MODE", saved_mode)
        out = self.ctx.recall_block(memories, "我這雙舊球鞋好像越來越磨腳", "", sim)
        self.assertIn("寬楦", out)

        for casual in ("今天好累", "早安"):
            c_sim = self.ctx.similarity(memories, casual, "")
            self.assertEqual(self.ctx.recall_block(memories, casual, "", c_sim), "", casual)


if __name__ == "__main__":
    unittest.main()

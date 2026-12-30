"""讀過的下次醒來看得到、記帳、社群停著。0 次模型、0 次連網。

書架（程式找標題擺在她手邊）拿掉了；社群的次數和間隔見 test_social_own_scroll.py。"""
import datetime
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import line_ownlife
import mylog_mcp
import social_feed
import xl_idle
import xl_mind
import xl_shelf

NOW = time.mktime((2026, 12, 18, 14, 0, 0, 0, 0, -1))


def book():
    db = sqlite3.connect(":memory:")
    xl_idle.init(db)
    xl_mind.init(db)
    line_ownlife.init(db)
    return db


class TodayTest(unittest.TestCase):
    def test_today_lists_what_she_did(self):
        db = book()
        xl_idle.claim_wake(db, "w1", NOW - 3600, "wake")
        xl_idle.finish_wake(db, "w1", outcome="did", fams=["read", "diary"], tools=2, note="", now=NOW - 3500)
        self.assertIn("- 看文章 1 次（下午 1 點）\n- 寫日記 1 次（下午 1 點）", xl_idle.more_facts(db, "o", NOW))
        self.assertIn("我下午 1 點醒來：看文章、寫日記", xl_idle.wake_facts(db, "o", NOW))


class KnowsWhatSheDidTest(unittest.TestCase):
    """每次醒來是新會話，上一次讀了什麼、做了什麼、說了什麼、想做什麼，下一次的事實裡看得到。"""

    def settle(self, db, rows, now=NOW):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "v.jsonl"
            log.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows) + "壞行\n", encoding="utf-8")
            return xl_shelf.settle(db, log, now)

    def test_next_wake_sees_what_the_last_one_read_did_said_and_wants(self):
        db = book()
        xl_idle.claim_wake(db, "w1", NOW - 3600, "wake")
        xl_mind.add(db, "o", "want", "life", "查水母會不會睡覺", now=NOW - 3400)
        xl_idle.finish_wake(db, "w1", outcome="did", fams=["read"], tools=2, note="讀完章魚那篇，覺得牠三顆心臟很誇張",
                            now=NOW - 3300)
        self.settle(db, [{"at": NOW - 3500, "url": "https://example.org/octopus", "title": "章魚為什麼有三顆心臟"}])
        text = xl_idle.wake_facts(db, "o", NOW)
        self.assertIn("看過〈章魚為什麼有三顆心臟〉", xl_idle.more_facts(db, "o", NOW))  # 讀了哪篇（她自己找來的，不在架上）
        self.assertIn("我下午 1 點醒來：看文章", text)         # 做了什麼；那次自己寫的不抄
        self.assertNotIn("讀完章魚那篇", text)
        self.assertIn("查水母會不會睡覺", text)                        # 想做什麼

    def test_idle_wakes_are_not_listed(self):
        db = book()
        xl_idle.claim_wake(db, "w1", NOW - 3600, "wake")
        xl_idle.finish_wake(db, "w1", outcome="nothing", fams=[], note="這次先休息", now=NOW - 3500)
        self.assertNotIn("先休息", xl_idle.wake_facts(db, "o", NOW) + xl_idle.more_facts(db, "o", NOW))

    def test_old_visits_and_repeats_do_not_pile_up(self):
        db = book()
        rows = [{"at": NOW - 5 * 86400, "url": "https://example.org/old", "title": "很久以前"},
                {"at": NOW - 60, "url": "https://example.org/n", "title": "剛剛"}]
        self.settle(db, rows)
        self.settle(db, rows)
        self.assertEqual([r[0] for r in db.execute("SELECT title FROM xl_shelf")], ["剛剛"])

    def test_old_shelf_row_she_reads_later_is_noted(self):
        """舊書架留下的「沒看過」那列，她後來自己找來讀：照樣知道讀過（網址相同不會撞到）。"""
        db = book()
        xl_shelf.init(db)
        db.execute("INSERT INTO xl_shelf (at, url, title, source, topic) VALUES (?, 'https://example.org/a1', '舊標題', 'web', 'x')",
                   (NOW - 86400,))
        self.assertNotIn("舊標題", xl_idle.more_facts(db, "o", NOW))   # 沒看過的標題不擺出來
        self.assertEqual(self.settle(db, [{"at": NOW - 60, "url": "https://example.org/a1", "title": "新標題"}]), 1)
        self.assertIn("看過〈新標題〉", xl_idle.more_facts(db, "o", NOW))


if __name__ == "__main__":
    unittest.main()

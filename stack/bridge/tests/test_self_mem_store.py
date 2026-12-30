"""她自己的帳寫進使用者用的同一個記憶庫（path line/self）。
假 webui、:memory: sqlite，不打 API。"""
from __future__ import annotations

import asyncio
import sqlite3
import time
import unittest
from unittest import mock

from test_audit1_work import OWNER  # noqa: E402  # 會把 bridge 加進 sys.path

import line_memory  # noqa: E402
import xl_quick  # noqa: E402
import line_ownlife  # noqa: E402
import line_reachout  # noqa: E402
import line_selfmem  # noqa: E402

NOW = time.time()


class FakeWebUI:
    def __init__(self, fail=False):
        self.saved, self.fail = [], fail

    async def call(self, method, path, json=None):
        if self.fail:
            return None
        self.saved.append(dict(json or {}, _path=path))
        return {"id": f"m{len(self.saved)}", **(json or {})}


def run(coro):
    return asyncio.run(coro)


class SelfMemStore(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        line_reachout.said(self.db, OWNER, "早安，今天記得帶傘", "said:brief", at=NOW - 3600)
        line_reachout.said(self.db, OWNER, "我把「台積電」查完整理成報告傳給他了，開頭是：先進封裝", "said:deep",
                           at=NOW - 1800)
        line_reachout.said(self.db, "U_other", "別人的", "said:brief", at=NOW - 1000)
        line_ownlife.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, note, liked, at) "
                            "VALUES ('2026-12-05', 'u', 'Polars 入門', 'Threads', '查詢很快', 1, ?)", (NOW - 7200,))
            self.db.execute("INSERT INTO ownlife_days (day, post_at, post_status, post_text) "
                            "VALUES ('2026-12-04', ?, 'sent', '今天下雨窩著看書')", (NOW - 90000,))
            self.db.execute("INSERT INTO ownlife_days (day, post_at, post_status, post_text) "
                            "VALUES ('2026-12-03', ?, 'draft', '沒發出去的')", (NOW - 170000,))

    def tearDown(self):
        self.db.close()

    def test_first_person_facts_in_order(self):
        rows = line_selfmem.facts(self.db, OWNER, NOW - 30 * 86400)
        texts = [r[2] for r in rows]
        self.assertTrue(all(t.startswith("【我自己的事】") for t in texts))
        self.assertTrue(any("我傳早報給他：「早安，今天記得帶傘」" in t for t in texts))
        self.assertTrue(any("我把「台積電」查完整理成報告傳給他了" in t and "我主動" not in t for t in texts))
        self.assertTrue(any("我在Threads看了〈Polars 入門〉，很喜歡，我的筆記：查詢很快" in t for t in texts))
        self.assertTrue(any("我發了一則日常：「今天下雨窩著看書」" in t for t in texts))
        self.assertFalse(any("沒發出去的" in t or "別人的" in t for t in texts))
        self.assertEqual([r[1] for r in rows], sorted(r[1] for r in rows))

    def test_sync_writes_same_store_once(self):
        web = FakeWebUI()
        with mock.patch.object(line_memory, "_log_event", return_value=True):
            self.assertEqual(run(line_selfmem.sync(web, self.db, OWNER, NOW)), 4)
            self.assertEqual(run(line_selfmem.sync(web, self.db, OWNER, NOW)), 0)  # 同一筆不重寫
        self.assertEqual({s["path"] for s in web.saved}, {"line/self"})
        self.assertEqual({s["_path"] for s in web.saved}, {"/api/v1/memories/add"})
        self.assertTrue(line_selfmem.is_self(web.saved[0]))
        self.assertFalse(line_memory._replaceable(web.saved[0]))  # 記憶審查不會把她的事改成他的

    def test_old_path_keeps_her_things_apart(self):
        import line_context  # noqa: PLC0415
        mine = {"id": "s1", "path": "line/self", "type": "context", "content": "【我自己的事】我看了一篇文章"}
        self.assertEqual(line_context.kind(mine), "self")
        self.assertIn("self", [k for _, k, _ in line_context.SECTIONS])
        self.assertEqual(line_context.kind({"id": "a", "path": "line/agreements", "content": "他要早睡"}), "agreement")

    def test_failed_write_retried_later(self):
        with mock.patch.object(line_memory, "_log_event", return_value=True):
            self.assertEqual(run(line_selfmem.sync(FakeWebUI(fail=True), self.db, OWNER, NOW)), 0)
            self.assertEqual(run(line_selfmem.sync(FakeWebUI(), self.db, OWNER, NOW)), 4)

    def test_broken_source_does_not_block_others(self):
        with mock.patch.object(line_selfmem, "_notes", side_effect=RuntimeError("x")):
            texts = [r[2] for r in line_selfmem.facts(self.db, OWNER, NOW - 30 * 86400)]
        self.assertTrue(any("早報" in t for t in texts))

    def test_batch_limit_and_lookback(self):
        for i in range(5):
            line_reachout.said(self.db, OWNER, f"很久以前{i}", "pet", at=NOW - 60 * 86400)
        with mock.patch.object(line_memory, "_log_event", return_value=True):
            self.assertEqual(run(line_selfmem.sync(FakeWebUI(), self.db, OWNER, NOW, limit=2)), 2)
        self.assertFalse(any("很久以前" in r[2] for r in line_selfmem.pending(self.db, OWNER, NOW)))

    def test_mood_events_and_her_own_words(self):
        # 心情是她自己記的事件＋她自己改的收尾（不再有「心情變成開心」這種標籤）
        import line_mood  # noqa: PLC0415
        first = line_mood.open_event(self.db, OWNER, "他說我今天的照片很好看", view="有點得意", now=NOW - 5000)
        line_mood.open_event(self.db, OWNER, "他晚上沒回訊息", view="有點在意", now=NOW - 4900)
        line_mood.set_closure(self.db, OWNER, first, "放下了", actor="her", now=NOW - 4800)
        line_mood.open_event(self.db, "U_other", "生氣的事", now=NOW - 4000)
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS inner_self (id INTEGER PRIMARY KEY, channel TEXT, "
                            "sender TEXT, kind TEXT, text TEXT, at REAL, status TEXT)")
            for kind, text, status in (("promise", "下週陪他看展", "active"), ("like", "雨天", "active"),
                                       ("view", "還沒確認的", "pending"), ("promise", "改口前的", "superseded")):
                self.db.execute("INSERT INTO inner_self (channel, sender, kind, text, at, status) VALUES ('line', ?, ?, ?, ?, ?)",
                                (OWNER, kind, text, NOW - 3000, status))
        texts = [r[2] for r in line_selfmem.facts(self.db, OWNER, NOW - 30 * 86400)]
        moods = [t for t in texts if "我心裡記了一件事" in t]
        self.assertEqual(len(moods), 2)
        self.assertTrue(any("我心裡記了一件事：他晚上沒回訊息" in t for t in moods))
        self.assertTrue(any("「他說我今天的照片很好看」這件事，我覺得放下了" in t for t in texts))
        self.assertFalse(any("生氣" in t for t in texts))  # 別人的事件不進她跟他的記憶
        self.assertFalse(any("有點在意" in t or "有點得意" in t for t in texts))  # 不搬她當時的看法（迴聲室）
        self.assertTrue(any("我答應過他：下週陪他看展" in t for t in texts))
        self.assertTrue(any("我說過我喜歡：雨天" in t for t in texts))
        self.assertFalse(any("還沒確認的" in t for t in texts))
        self.assertTrue(any("我以前我答應過他：改口前的（後來改口了，現在不算）" in t for t in texts))

    def test_month_chapter_sees_her_own_days(self):
        import line_month  # noqa: PLC0415
        from datetime import datetime as dt  # noqa: PLC0415
        ledger = sqlite3.connect(":memory:")
        ledger.execute("CREATE TABLE diary (day TEXT, text TEXT)")
        ledger.execute("CREATE TABLE diary_week (week TEXT, text TEXT, days TEXT)")
        ledger.execute("INSERT INTO diary VALUES ('2026-11-03', '他去爬山')")
        at3, at5 = dt(2026, 11, 3, 20).timestamp(), dt(2026, 11, 5, 9).timestamp()
        line_selfmem.record_fact(ledger, "note:1", at3, "【我自己的事】2026-11-03 我看了〈Polars 入門〉")
        line_selfmem.record_fact(ledger, "post:2026-11-05", at5, "【我自己的事】2026-11-05 我發了一則日常")
        line_selfmem.record_fact(ledger, "note:9", dt(2026, 12, 1, 9).timestamp(), "【我自己的事】下個月的")
        diaries, _weeks = line_month.sources(ledger, line_month.month_key(2026, 11))
        self.assertEqual(list(diaries), ["2026-11-03", "2026-11-05"])
        self.assertTrue(diaries["2026-11-03"].startswith("他去爬山\n【我自己的事】"))
        self.assertNotIn("下個月的", "".join(diaries.values()))

    def test_week_note_gets_her_own_week(self):
        import own_writing  # noqa: PLC0415
        from datetime import datetime as dt  # noqa: PLC0415
        now = dt(2026, 11, 11, 4).timestamp()
        ledger, main = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
        ledger.execute("CREATE TABLE diary (day TEXT, text TEXT)")
        ledger.execute("CREATE TABLE memory_validity (version INTEGER, superseded_by INTEGER, invalid_at INTEGER, "
                       "content TEXT)")
        ledger.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        at = dt(2026, 11, 3, 1).timestamp()
        line_selfmem.record_fact(ledger, "note:1", at, "【我自己的事】我看了〈Polars 入門〉")
        text, bad = own_writing.look_back(main, ledger, OWNER, {"kind": "week"}, now)
        self.assertFalse(bad)
        self.assertIn("我看了〈Polars 入門〉", text)


if __name__ == "__main__":
    unittest.main()

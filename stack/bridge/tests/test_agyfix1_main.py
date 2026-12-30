"""決定細帳、讀過沒讀過、沒做完的事、心裡掛著的事：回歸測試。"""
from __future__ import annotations

import asyncio
import datetime
import json
import sqlite3
import unittest
from unittest import mock

import line_deliver  # noqa: E402
import line_selfmem  # noqa: E402
import xl_mind  # noqa: E402
import xl_sqlite  # noqa: E402

OWNER = "U-agyfix1"


def _ts(y, m, d, hh=12, mm=0):
    return datetime.datetime(y, m, d, hh, mm).timestamp()


class SelfmemLedgerOnlyTests(unittest.TestCase):
    """決定細帳與心裡的事每次變化不逐筆進記憶庫，只寫過完那天的一句彙總。"""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = None
        self.addCleanup(self.db.close)
        standby = mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False)
        standby.start()
        self.addCleanup(standby.stop)
        line_selfmem.init(self.db)
        xl_mind.init(self.db)
        self.db.execute("CREATE TABLE ownlife_decisions (id INTEGER PRIMARY KEY, day TEXT, at REAL, stage TEXT, "
                        "action TEXT, topic TEXT, reason TEXT)")
        for n in range(150):  # 一天 150 筆「下一步做什麼」
            at = _ts(2026, 12, 10, 8) + n * 300
            self.db.execute("INSERT INTO ownlife_decisions (day, at, stage, action, topic, reason) "
                            "VALUES ('2026-12-10', ?, 'what_now', ?, '', '想看看')", (at, "read" if n % 3 else "social"))
        first = xl_mind.add(self.db, OWNER, "want", "chat", "幫他查週末天氣", now=_ts(2026, 12, 10, 9))
        xl_mind.transition(self.db, OWNER, first, "done", src="test", now=_ts(2026, 12, 10, 10))
        xl_mind.add(self.db, OWNER, "want", "life", "想看完那篇 SQLite 文章", now=_ts(2026, 12, 10, 11))
        # 今天（還沒過完）的決定
        self.db.execute("INSERT INTO ownlife_decisions (day, at, stage, action, topic, reason) "
                        "VALUES ('2026-12-11', ?, 'what_now', 'read', '', '')", (_ts(2026, 12, 11, 9),))
        self.now = _ts(2026, 12, 11, 15)

    def test_granular_rows_stay_in_ledger_not_pending(self):
        facts = line_selfmem.facts(self.db, OWNER, 0.0)
        self.assertGreaterEqual(sum(1 for f in facts if f[0].startswith("ownlife_decide:")), 151)  # my_log 照樣查得到
        self.assertTrue(any(f[0].startswith("xl_mind:") for f in facts))
        pend = line_selfmem.pending(self.db, OWNER, self.now)
        self.assertFalse([p for p in pend if line_selfmem.ledger_only(p[0])])
        digests = [p for p in pend if p[0].startswith("selfday:")]
        self.assertEqual([p[0] for p in digests], ["selfday:2026-12-10"])  # 今天還沒過完：不寫
        text = digests[0][2]
        self.assertIn("決定了 150 次", text)
        self.assertIn("做完 1 件", text)
        self.assertIn("幫他查週末天氣", text)

    def test_days_already_synced_row_by_row_get_no_second_copy(self):
        self.db.execute("INSERT INTO selfmem_sync (src, memory_id, at) VALUES ('ownlife_decide:1', 'm1', 0)")
        pend = line_selfmem.pending(self.db, OWNER, self.now)
        self.assertFalse([p for p in pend if p[0].startswith("selfday:")])

    def test_sync_writes_one_digest_per_day(self):
        written = []

        async def fake_write(webui, ledger, op, body, *_a, **_k):
            written.append(body["content"])
            return {"id": f"m{len(written)}"}

        import line_memory
        with mock.patch.object(line_memory, "_write", fake_write), \
                mock.patch.object(line_memory, "_facts_db", lambda _w: None), \
                mock.patch.object(line_selfmem, "record_fact", lambda *a, **k: None):
            n = asyncio.run(line_selfmem.sync(object(), self.db, OWNER, self.now))
            again = asyncio.run(line_selfmem.sync(object(), self.db, OWNER, self.now))
        self.assertEqual(n, 1)
        self.assertEqual(again, 0)
        self.assertTrue(written[0].startswith("【我自己的事】2026-12-10 這天"))


import line_ownlife as OL  # noqa: E402
import line_spend as SP  # noqa: E402
import test_ownlife as TO  # noqa: E402
import xl_life  # noqa: E402

DAY = "2026-11-18"
LIFE_OWNER = TO.OWNER


class SaidDoneTests(unittest.TestCase):
    """字詞清單量過不準，拿掉了；下面這個還在。"""

    def test_dg10_this_article_recorded(self):
        """他剛丟來的文章，她沒叫工具就說「我讀過這篇了」要留抽查；真的叫了讀網頁的工具就不記。"""
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        for reply in ("我讀過這篇了，蠻有道理的", "我看過這篇，寫得很好", "我看過那篇了，以前就看過"):
            self.assertEqual(said_done(db, OWNER, reply, reply), 1)
            self.assertEqual(said_done(db, OWNER, reply, reply, ["fetch_url"]), 0)


import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

import line_heartbeat  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_host  # noqa: E402
from test_audit1_work import OWNER as HOST_OWNER, Clock  # noqa: E402

MIND_NOW = datetime.datetime(2026, 12, 11, 14, 0).timestamp()


class MindLedgerTests(unittest.TestCase):
    """沒做完的事不能被記成做完、新事不能被吞掉、[LATER n] 要真的能用。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "line.sqlite3"
        self.db = xl_sqlite.connect(str(self.db_path))
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES (?)", (HOST_OWNER,))
        self.db.commit()
        xl_life.set_option(self.db, HOST_OWNER, "life_on", "off")
        standby = mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False)
        standby.start()
        self.addCleanup(standby.stop)
        xl_mind.init(self.db)

    def _open(self):
        return {r["id"]: r for r in xl_mind.active(self.db, HOST_OWNER, limit=50, now=MIND_NOW + 999)}

    def test_6a_work_done_closes_only_its_own_request(self):
        promise = xl_mind.add(self.db, HOST_OWNER, "promise", "work", "幫他整理桌面報表", now=MIND_NOW)
        mine = xl_mind.add(self.db, HOST_OWNER, "plan", "work", "整理報表的欄位順序", refs=["req:r-1"], state="later",
                           now=MIND_NOW)
        host = xl_host.Host(xl_host.EchoBrain(fn=lambda turn: "好"), db=self.db, owner_ids=[HOST_OWNER],
                            clock=Clock(MIND_NOW + 10))
        host.life_owner = HOST_OWNER
        self.addCleanup(host.stop)
        work = {"request_id": "r-1", "outcome": "done", "status": "pending", "tools": ["fs"]}
        with mock.patch.object(xl_host.xl_work, "start", return_value=work), \
                mock.patch.object(xl_host.line_selfmem, "record_work", return_value=None):
            host._task_status({"author": "owner", "request_id": "r-1", "text": "幫我整理桌面報表"},  # noqa: SLF001
                              {"text": "桌面報表整理好了"})
        still = self._open()
        self.assertIn(promise, still)  # 修之前：字面相似（整理／報表）就一起被結案
        self.assertNotIn(mine, still)


    def _mind_note(self, **args):
        res = mylog_mcp.handle({"id": 1, "method": "tools/call",
                                "params": {"name": "mind_note", "arguments": args}}, self.db_path)
        return res["result"]["isError"], res["result"]["content"][0]["text"]

    def test_6c_done_without_open_item_is_refused(self):
        err, text = self._mind_note(action="done", what="幫他把相簿備份到雲端")
        self.assertTrue(err)
        self.assertIn("沒標做完", text)
        done_rows = self.db.execute("SELECT COUNT(*) FROM xl_mind WHERE state='done'").fetchone()[0]
        self.assertEqual(done_rows, 0)  # 修之前：直接新增一列 done，selfcheck 再拿它放行「我做完了」
        xl_mind.add(self.db, HOST_OWNER, "promise", "work", "幫他把相簿備份到雲端", now=MIND_NOW)
        self.db.commit()
        err, text = self._mind_note(action="done", what="幫他把相簿備份到雲端", why="備份好了")
        self.assertFalse(err)
        self.assertIn("標記做完了", text)

    def test_6d_different_items_not_swallowed(self):
        a = xl_mind.add(self.db, HOST_OWNER, "promise", "chat", "幫他查天氣", now=MIND_NOW)
        b = xl_mind.add(self.db, HOST_OWNER, "promise", "chat", "幫他查股價", now=MIND_NOW + 1)
        self.assertNotEqual(a, b)  # 修之前：b 直接回 a 的 id
        self.db.commit()
        err, text = self._mind_note(action="add", what="幫他查匯率", kind="promise")
        self.assertFalse(err)
        self.assertIn("記進心裡掛著的事了", text)
        err, text = self._mind_note(action="add", what="幫他查天氣", kind="promise")
        self.assertIn("之前就記著了", text)  # 真的重複：照實說是舊的那件，不說「記好了」
        self.assertNotIn("記進心裡", text)
        # 做完「查天氣」不能把「查股價」也關掉
        xl_mind.transition(self.db, HOST_OWNER, a, "done", now=MIND_NOW + 5)
        whats = {r["what"] for r in self._open().values()}
        self.assertIn("幫他查股價", whats)
        self.assertNotIn("幫他查天氣", whats)

    def test_7_later_tag_end_to_end(self):
        seen = []
        brain = xl_host.EchoBrain(fn=lambda turn: seen.append(turn["prompt"]) or "我先去翻一下，晚點回你 [LATER 30]")
        host = xl_host.Host(brain, db=self.db, owner_ids=[HOST_OWNER], clock=Clock(MIND_NOW))
        host.life_owner = HOST_OWNER
        host.busy_delay = 0.01
        try:
            host.receive({"channel": "discord", "chat": "r1", "sender": HOST_OWNER, "message_id": "m1",
                          "text": "幫我找上次那份合約"})
            self.assertTrue(host.process_one())
            sent = "".join(b["text"] for b in host.take("discord"))
        finally:
            host.stop()
        # 晚點要回頭做的事她用 mind_note（action=later、later_minutes）自己記
        self.assertNotIn("[LATER 分鐘數]", seen[0])
        self.assertEqual(sent, "我先去翻一下，晚點回你")
        later = [r for r in xl_mind.active(self.db, HOST_OWNER, now=MIND_NOW + 1) if r["state"] == "later"]
        self.assertEqual(later, [])


import line_nightly  # noqa: E402
import line_usage  # noqa: E402
from sort_rows import said_done  # noqa: E402


class MindRunsAndScanTests(unittest.TestCase):
    """LINE 路徑也整理心裡掛著的事；矛盾掃描被單步配額停下時報告寫進度，不寫 skipped。"""

    def test_contradiction_report_progress_not_skipped(self):
        class Meter:
            tokens = 0
            limit_tokens = 0

            def __init__(self):
                self.events = []
                self.contradict_progress = None

            def note(self, step, reason):
                self.events.append((step, reason))

        meter = Meter()

        async def fake_ask(*_a, **_k):
            meter.tokens += 600
            return {"pairs": []}

        memories = [{"id": f"m{n}", "content": f"記憶 {n}"} for n in range(40)]
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with mock.patch.object(line_usage, "night", return_value=meter),                 mock.patch.object(line_nightly.xl_quick, "ask_json", fake_ask):
            asyncio.run(line_nightly.scan_contradictions(None, memories, limit=10, db=db, max_calls=20, max_tokens=1000))
        prog = meter.contradict_progress
        self.assertIsInstance(prog, dict)  # 修之前：只有 events 裡一筆 step_cap，報告寫成 skipped:step_cap
        self.assertEqual(prog["stopped"], "step_cap")
        self.assertEqual(prog["pairs_done"], 2)
        self.assertGreater(prog["pairs_total"], prog["pairs_done"])
        self.assertEqual(prog["next_cursor"], 2)
        self.assertIn(("contradictions", "step_cap"), meter.events)


if __name__ == "__main__":
    unittest.main()

"""使用者刪掉的記憶過了 14 天，purge_trash 也要清掉 memory_outbox、memory_pending、core_versions 裡的原文。
只用系統暫存區的假 DB、假字串。"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts as F  # noqa: E402
import line_nightly as N  # noqa: E402

DAY = 86400
NOW = time.mktime((2026, 11, 18, 4, 40, 0, 0, 0, -1))
GONE = "他以前很怕打雷（假）"
FRESH = "他最近開始學吉他（假）"
KEEP = "他喜歡藍色（假）"


class PurgeEverywhere(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        db = self.ctx.db
        self.ctx.log_memory_event("add", "old", None, GONE, now=NOW - 30 * DAY)
        self.ctx.log_memory_event("delete", "old", GONE, None, source="panel", now=NOW - 15 * DAY)
        self.ctx.log_memory_event("add", "new", None, FRESH, now=NOW - 10 * DAY)
        self.ctx.log_memory_event("delete", "new", FRESH, None, source="forget", now=NOW - 3 * DAY)
        # outbox：寫入那條、刪除那條（before 帶原文）、沒有 id 的 pending 新增、還沒滿 14 天的那條
        F.outbox_mark(db, F.outbox_begin(db, "add", GONE, "context", "line/x", now=NOW - 30 * DAY),
                      "committed", "old", now=NOW - 30 * DAY)
        F.outbox_begin(db, "delete", None, "context", "line/x", memory_id="old", before=GONE, now=NOW - 15 * DAY)
        F.outbox_begin(db, "add", GONE, "context", "line/x", now=NOW - 29 * DAY)
        F.outbox_mark(db, F.outbox_begin(db, "add", FRESH, "context", "line/x", now=NOW - 10 * DAY),
                      "committed", "new", now=NOW - 10 * DAY)
        F.hold(db, GONE, "context", "line/x", "test", now=NOW - 31 * DAY)
        F.settle_held(db, 1, "kept")
        F.hold(db, KEEP, "context", "line/x", "test", now=NOW - 31 * DAY)
        N.save_core(db, f"## 偏好\n- {GONE}\n- {KEEP}", ["old", "keep"], "rules", NOW - 20 * DAY)
        N.save_core(db, f"## 偏好\n- {KEEP}", ["keep"], "rules", NOW - 1 * DAY)

    def test_text_gone_from_outbox_pending_core_versions(self):
        db = self.ctx.db
        self.assertEqual(N.purge_trash(db, NOW), 1)
        outbox = " ".join(str(v) for row in db.execute("SELECT content, before FROM memory_outbox") for v in row)
        self.assertNotIn(GONE, outbox)
        self.assertIn(FRESH, outbox)  # 14 天內的還救得回來，不清
        self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_outbox WHERE state IN ('pending','sent')").fetchone()[0], 0)
        pending = [r[0] for r in db.execute("SELECT content FROM memory_pending")]
        self.assertNotIn(GONE, pending)
        self.assertIn(KEEP, pending)
        core = [(r[0], r[1]) for r in db.execute("SELECT text, active FROM core_versions")]
        self.assertFalse(any(GONE in text for text, _ in core))
        self.assertEqual([a for _, a in core], [1])  # 目前這版留著、還是 active
        self.assertEqual(N.purge_trash(db, NOW), 0)  # 第二次不重算

    def test_old_already_purged_memory_still_scrubbed_by_id(self):
        """修正前已經清過 memory_validity 的舊資料：靠 memory_id 也要把 outbox／核心區清掉。"""
        db = self.ctx.db
        with db:
            db.execute("UPDATE memory_validity SET content=NULL WHERE memory_id='old'")
        N.purge_trash(db, NOW)
        rows = db.execute("SELECT content, before FROM memory_outbox WHERE memory_id='old'").fetchall()
        self.assertTrue(rows and all(c is None and b is None for c, b in rows))
        ids = [json.loads(r[0]) for r in db.execute("SELECT ids FROM core_versions")]
        self.assertFalse(any("old" in i for i in ids))


if __name__ == "__main__":
    unittest.main()

"""

不叫模型、不連外網、不讀線上 DB：全部用 :memory: 或系統暫存區。假資料都是編的句子。
"""
import datetime
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(BRIDGE))
import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import xl_diary  # noqa: E402
import xl_idle  # noqa: E402
import xl_selfchange  # noqa: E402

OWNER = "U-owner"
DAY = "2026-12-10"
NOON = datetime.datetime(2026, 12, 10, 12, 0).timestamp()
NIGHT = datetime.datetime(2026, 12, 10, 22, 5).timestamp()
YESTERDAY_NOON = NOON - 86400


def seed_day(db, stamp=NOON, *, tag=""):
    """一天裡她做過、他說過、兩個人約過的事（假資料）。回各表新增的 id。"""
    import xl_life  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    xl_life.init(db)
    xl_mind.init(db)
    xl_idle.init(db)
    db.execute("CREATE TABLE IF NOT EXISTS xl_inbox (request_id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
               "target TEXT NOT NULL, sender TEXT NOT NULL, author TEXT NOT NULL, at REAL NOT NULL)")
    day = xl_diary.day_of(stamp)
    ids = {}
    ids["life"] = db.execute(
        "INSERT INTO life_log (day, at, kind, what, source, created_at) VALUES (?, ?, 'done', ?, 'her', ?)",
        (day, stamp, f"看完一部貓的紀錄片{tag}", stamp)).lastrowid
    ids["mind"] = db.execute(
        "INSERT INTO xl_mind (owner, at, kind, domain, what, day) VALUES (?, ?, 'want', 'self', ?, ?)",
        (OWNER, stamp + 10, f"想學做布丁{tag}", day)).lastrowid
    ids["said"] = db.execute(
        "INSERT INTO xl_idle_acts (at, wake_id, kind, payload, state) VALUES (?, 'w-old', 'say', ?, 'sent')",
        (stamp + 20, json.dumps({"text": "我剛看完紀錄片"}, ensure_ascii=False))).lastrowid
    ids["invite"] = db.execute(
        "INSERT INTO xl_invites (at, direction, channel, accepted) VALUES (?, 'her', 'line', 1)", (stamp + 30,)).lastrowid
    db.execute("INSERT INTO xl_inbox VALUES (?, 'line', 'U-owner', 'U-owner', 'U-owner', ?)", (f"r{tag}1", stamp + 40))
    xl_idle.set_doing(db, f"在整理書桌{tag}", now=stamp + 50)
    ids["doing"] = db.execute("SELECT MAX(id) FROM xl_doing_events").fetchone()[0]
    db.commit()
    return ids


def ledger_refs(db):
    rows = db.execute("SELECT trigger_refs FROM self_change_log WHERE system='diary' ORDER BY id").fetchall()
    return [json.loads(r[0]) for r in rows]


def fresh_db():
    db = sqlite3.connect(":memory:")
    xl_selfchange.init(db)
    xl_diary.init(db)
    xl_idle.init(db)
    return db


# ---------- 日記寫進去時，程式自動在改變帳記下這篇的來源 ----------
class DiaryRefs(unittest.TestCase):
    def setUp(self):
        self.db = fresh_db()
        self.tmp = tempfile.mkdtemp(prefix="i6c_refs_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.visits = Path(self.tmp) / "visits.jsonl"
        self.visits.write_text(
            json.dumps({"at": NOON + 60, "url": "https://example.org/typhoon", "title": "颱風假查詢"},
                       ensure_ascii=False) + "\n"
            + json.dumps({"at": YESTERDAY_NOON, "url": "https://example.org/old", "title": "昨天的"},
                         ensure_ascii=False) + "\n", encoding="utf-8")

    def test_write_records_refs_from_that_day(self):
        ids = seed_day(self.db)
        self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, kind) VALUES ('w-night', ?, 'diary')", (NIGHT - 5,))
        self.db.commit()
        xl_diary.write(self.db, DAY, "今天看完貓的紀錄片，還跟他說了", now=NIGHT, visits=str(self.visits))
        refs = ledger_refs(self.db)[-1]
        for want in (f"life:{ids['life']}", f"mind:{ids['mind']}", f"said:{ids['said']}", f"invite:{ids['invite']}",
                     f"doing:{ids['doing']}", "req:r1", "wake:w-night", "visit:1"):
            self.assertIn(want, refs)
        self.assertNotIn("visit:2", refs)  # 昨天讀的網頁不算今天的來源

    def test_other_days_not_included(self):
        old = seed_day(self.db, YESTERDAY_NOON, tag="昨")
        xl_diary.write(self.db, DAY, "今天沒什麼事", now=NIGHT)
        refs = ledger_refs(self.db)[-1]
        self.assertNotIn(f"life:{old['life']}", refs)
        self.assertNotIn("req:r昨1", refs)

    def test_finished_wake_is_not_the_current_one(self):
        self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, finished, kind) VALUES ('w-done', ?, ?, 'wake')",
                        (NIGHT - 600, NIGHT - 500))
        self.db.commit()
        xl_diary.write(self.db, DAY, "隨手記", now=NIGHT)
        self.assertNotIn("wake:w-done", ledger_refs(self.db)[-1])

    def test_her_side_and_us_side_are_split(self):  # 她單方面做的和兩個人之間的分開
        sides = xl_diary.ref_sides(["life:1", "said:2", "visit:3", "doing:4", "mind:5", "wake:w", "req:r1",
                                    "invite:6", "odd:7"])
        self.assertEqual(sides["her"], ["life:1", "said:2", "visit:3", "doing:4", "mind:5", "wake:w"])
        self.assertEqual(sides["us"], ["req:r1", "invite:6"])
        self.assertEqual(sides["other"], ["odd:7"])

    def test_empty_db_still_writes(self):  # 來源查不到不能擋她寫
        db = sqlite3.connect(":memory:")
        xl_selfchange.init(db)
        vid = xl_diary.write(db, DAY, "什麼表都沒有也照寫", now=NIGHT, visits=str(Path(self.tmp) / "none.jsonl"))
        self.assertEqual(xl_diary.current(db, DAY)["id"], vid)
        self.assertEqual(ledger_refs(db)[-1], [])

    def test_refs_are_capped(self):
        import xl_life  # noqa: PLC0415
        xl_life.init(self.db)
        for i in range(60):
            self.db.execute("INSERT INTO life_log (day, at, kind, what, source, created_at) "
                            "VALUES (?, ?, 'done', ?, 'her', ?)", (DAY, NOON + i, f"小事{i}", NOON))
        self.db.commit()
        xl_diary.write(self.db, DAY, "很忙的一天", now=NIGHT)
        refs = ledger_refs(self.db)[-1]
        self.assertLessEqual(len(refs), xl_diary.REF_CAP)
        self.assertIn("life:60", refs)  # 最新的留著

    def test_explicit_refs_win(self):
        seed_day(self.db)
        xl_diary.write(self.db, DAY, "退回時照給的", now=NIGHT, trigger_refs=["req:given"])
        self.assertEqual(ledger_refs(self.db)[-1], ["req:given"])

    def test_text_stays_verbatim(self):  # 只是多記來源，內容照存
        seed_day(self.db)
        xl_diary.write(self.db, DAY, "  原樣\n保留  ", now=NIGHT)
        self.assertEqual(xl_diary.current(self.db, DAY)["text"], "  原樣\n保留  ")


class DiaryToolRefs(unittest.TestCase):
    """mylog 的 diary 工具（她寫日記只走這裡）把讀過的網頁也算進來源。"""

    def setUp(self):
        import mylog_mcp  # noqa: PLC0415
        self.mylog = mylog_mcp
        self.tmp = tempfile.mkdtemp(prefix="i6c_tool_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "line.sqlite3")
        db = sqlite3.connect(self.path)
        xl_selfchange.init(db)
        db.execute("CREATE TABLE owners (sender TEXT PRIMARY KEY)")
        db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        db.commit()
        db.close()
        self.visits = Path(self.tmp) / "visits.jsonl"
        import time  # noqa: PLC0415
        self.visits.write_text(json.dumps({"at": time.time() - 30, "url": "https://example.org/a", "title": "A"})
                               + "\n", encoding="utf-8")
        patcher = mock.patch.object(mylog_mcp, "VISITS", str(self.visits))
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, args, standby=False):
        import xl_mind  # noqa: PLC0415
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "diary", "arguments": args}}
        with mock.patch.object(xl_mind, "_is_standby", return_value=standby):
            return self.mylog.handle(msg, self.path, role="idle")["result"]["content"][0]["text"]

    def counts(self):
        db = sqlite3.connect(self.path)
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            diary = db.execute("SELECT COUNT(*) FROM xl_diary").fetchone()[0] if "xl_diary" in tables else 0
            ledger = db.execute("SELECT COUNT(*) FROM self_change_log WHERE system='diary'").fetchone()[0]
            refs = [json.loads(r[0]) for r in db.execute("SELECT trigger_refs FROM self_change_log")]
        finally:
            db.close()
        return diary, ledger, refs

    def test_tool_write_carries_visit_ref(self):
        self.call({"action": "write", "text": "今天讀了 A"})
        diary, ledger, refs = self.counts()
        self.assertEqual((diary, ledger), (1, 1))
        self.assertIn("visit:1", refs[-1])

    def test_counter_standby_off_reads_and_appends(self):  # 反例：standby 關著，讀、補寫都照常
        self.call({"action": "write", "text": "第一段"})
        self.call({"action": "append", "text": "第二段"})
        self.assertIn("第一段\n第二段", self.call({"action": "read"}))
        self.assertEqual(self.counts()[:2], (2, 2))


if __name__ == "__main__":
    unittest.main()

"""xl-host 共用 sqlite 連線上鎖（xl_sqlite），多條執行緒同時用不再丟
`SystemError: error return without exception set`。壓力測試 200 次；全部記憶體 sqlite、假大腦。"""
from __future__ import annotations

import collections
import logging
import re
import sqlite3
import sys
import threading
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_host  # noqa: E402
import xl_sqlite  # noqa: E402

ROUNDS = 200
OWNER = "U-u17fix2-sqlite"


def hammer(db, threads=4, ops=60):
    """幾條執行緒同時對同一條連線混著做 with db:／execute／commit／fetch（和 xl-host 的用法一樣）。"""
    errors = collections.Counter()
    db.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v INTEGER)")
    db.executemany("INSERT INTO t VALUES (?, 0)", [(i,) for i in range(20)])
    db.commit()

    def worker(seed):
        for i in range(ops):
            try:
                if (i + seed) % 3 == 0:
                    with db:
                        db.execute("UPDATE t SET v=v+1 WHERE k=?", (i % 20,))
                elif (i + seed) % 3 == 1:
                    db.execute("INSERT OR REPLACE INTO t VALUES (?, ?)", (100 + seed, i))
                    db.commit()
                else:
                    db.execute("SELECT count(*), sum(v) FROM t").fetchone()
                    list(db.execute("SELECT k FROM t LIMIT 5"))
            except Exception as exc:  # noqa: BLE001 - 要數出所有種類的錯
                errors[f"{type(exc).__name__}: {str(exc)[:60]}"] += 1

    pool = [threading.Thread(target=worker, args=(seed,)) for seed in range(threads)]
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join(30)
    return errors


class SafeConnectionTests(unittest.TestCase):
    def test_types(self):
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        self.assertIsInstance(db, xl_sqlite.SafeConnection)
        self.assertIsInstance(db.cursor(), xl_sqlite.SafeCursor)
        self.assertIsInstance(db.execute("SELECT 1"), xl_sqlite.SafeCursor)

    def test_still_behaves_like_sqlite(self):
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("CREATE TABLE a (x INTEGER); INSERT INTO a VALUES (1);")
        with self.assertRaises(ZeroDivisionError):
            with db:
                db.execute("INSERT INTO a VALUES (2)")
                raise ZeroDivisionError
        self.assertEqual([row["x"] for row in db.execute("SELECT x FROM a")], [1])  # with 出錯會 rollback
        with db:
            db.executemany("INSERT INTO a VALUES (?)", [(3,), (4,)])
        cursor = db.execute("SELECT x FROM a ORDER BY x")
        self.assertEqual(cursor.fetchone()["x"], 1)
        self.assertEqual([row["x"] for row in cursor.fetchmany(2)], [3, 4])
        self.assertEqual(cursor.fetchall(), [])

    def test_used_by_xl_host_main(self):
        source = (BRIDGE / "xl_host.py").read_text(encoding="utf-8")
        self.assertIn("xl_sqlite.connect(args.db)", source)
        self.assertNotIn("sqlite3.connect(args.db", source)

    def test_stress_200_rounds_no_errors(self):
        total = collections.Counter()
        for _ in range(ROUNDS):
            db = xl_sqlite.connect(":memory:")
            try:
                total.update(hammer(db))
            finally:
                db.close()
        self.assertEqual(dict(total), {})


class ErrorLog(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.records = []

    def emit(self, record):
        self.records.append(record)


class HostStressTests(unittest.TestCase):
    """真的 xl_host.Host：大腦那條、兩條假轉接層 take／ack、一條一直 sweep／health，同一條連線，200 則。"""

    def test_200_messages_all_sent_no_errors(self):
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        log = ErrorLog()
        logger = logging.getLogger("line.xl_host")
        logger.addHandler(log)
        self.addCleanup(logger.removeHandler, log)
        host = xl_host.Host(xl_host.EchoBrain(), db=db, owner_ids=[OWNER], settings={"ob_rotate_hour": "off"})
        host.busy_delay = 0.01
        self.addCleanup(host.stop)
        host.start()
        stop = threading.Event()
        sent, failures = set(), []

        def adapter():
            while not stop.is_set():
                try:
                    for item in host.take(None, wait=0.2):
                        host.ack(item["key"], True)
                        if item["seq"] == item["total"] - 1:
                            sent.add(item["request_id"])
                except Exception as exc:  # noqa: BLE001
                    failures.append(repr(exc))

        def poker():
            while not stop.is_set():
                try:
                    host.sweep()
                    host.health()
                    db.execute("SELECT count(*) FROM ob_outbox").fetchone()
                except Exception as exc:  # noqa: BLE001
                    failures.append(repr(exc))

        def sender(start):
            for index in range(start, ROUNDS, 2):
                for _attempt in range(500):  # 排滿了就等一下再送（薄轉接層也是這樣）
                    try:
                        host.receive({"channel": "discord", "chat": "c1", "sender": OWNER,
                                      "message_id": f"s{index}", "text": f"第 {index} 句"})
                        break
                    except xl_host.QueueFull:
                        stop.wait(0.01)
                    except Exception as exc:  # noqa: BLE001
                        failures.append(repr(exc))
                        break
                else:
                    failures.append(f"queue_full {index}")

        workers = [threading.Thread(target=adapter), threading.Thread(target=adapter), threading.Thread(target=poker)]
        for thread in workers:
            thread.start()
        senders = [threading.Thread(target=sender, args=(n,)) for n in (0, 1)]
        for thread in senders:
            thread.start()
        for thread in senders:
            thread.join(30)
        deadline = threading.Event()
        for _ in range(600):
            if len(sent) >= ROUNDS:
                break
            deadline.wait(0.1)
        stop.set()
        for thread in workers:
            thread.join(10)
        self.assertEqual(failures, [])
        self.assertEqual(len(sent), ROUNDS)
        self.assertEqual([r.getMessage() for r in log.records if r.levelno >= logging.ERROR], [])
        states = collections.Counter(row[0] for row in db.execute("SELECT state FROM ob_outbox"))
        self.assertEqual(set(states), {"sent"})


class NoBareSharedConnection(unittest.TestCase):
    """測試裡同一種裸連線讓 Python 整個當掉（0xc0000005）。"""
    OWN_LOCK = {"line_sqlite.py", "xl_sqlite.py", "xl_mem_server.py",  # 這幾個自己有鎖
                "xl_test_inbound.py"}  # 測試工具，不在她身上跑

    def test_every_connection_shared_by_threads_is_locked(self):
        bridge = Path(__file__).resolve().parents[1]
        bare = [p.name for p in bridge.glob("*.py") if p.name not in self.OWN_LOCK
                and re.search(r"connect\([^\n]*check_same_thread=False", p.read_text(encoding="utf-8"))]
        self.assertEqual(bare, [])


if __name__ == "__main__":
    unittest.main()

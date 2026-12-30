"""

以前鎖只包單一呼叫：甲執行緒在 `with db:` 裡改了送出帳還沒 commit，乙執行緒的 rollback 會把甲的改動一起丟掉。
暫存庫放系統暫存區，測完就刪。
"""
import os
import sqlite3
import tempfile
import threading
import unittest

import line_outbox
import xl_sqlite


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="b3d_sqlite_")
        self.path = os.path.join(self.tmp.name, "line.db")
        self.db = xl_sqlite.connect(self.path, timeout=2)
        with self.db:
            line_outbox._init(self.db)  # 真的送出帳表
        self.add("a", "b")

    def add(self, *keys):
        with self.db:
            self.db.executemany(
                "INSERT INTO ob_outbox (key, request_id, seq, total, channel, target, sender, state, created, updated) "
                "VALUES (?, 'r', 0, 1, 'discord', 't', 's', 'sending', 0, 0)", [(k,) for k in keys])

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def state(self, key):
        return self.db.execute("SELECT state FROM ob_outbox WHERE key=?", (key,)).fetchone()[0]


class InterleavedTransactions(Base):
    def test_other_threads_rollback_does_not_drop_my_update(self):
        """甲：`with db:` 把 a 改 sent，交易還沒結束；乙這時 `with db:` 改 b 然後出錯 rollback。
        a 要是 sent（甲的改動沒被乙的 rollback 帶走），b 要是 sending（乙自己的被丟掉）。"""
        a_inside, b_done = threading.Event(), threading.Event()
        errors = []

        def writer_a():
            try:
                with self.db:
                    self.db.execute("UPDATE ob_outbox SET state='sent' WHERE key='a'")
                    a_inside.set()
                    b_done.wait(0.5)  # 舊版：乙會在這段時間 rollback；新版：乙在鎖外面等
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        def writer_b():
            a_inside.wait(2)
            try:
                with self.db:
                    self.db.execute("UPDATE ob_outbox SET state='not_sent' WHERE key='b'")
                    raise RuntimeError("乙這一輪失敗")
            except RuntimeError:
                pass
            finally:
                b_done.set()

        threads = [threading.Thread(target=writer_a), threading.Thread(target=writer_b)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(self.state("a"), "sent")
        self.assertEqual(self.state("b"), "sending")

    def test_many_threads_mark_outbox_no_state_lost(self):
        """多條執行緒同時用 line_outbox.mark（每次一個 `with db:`）＋另一條一直 rollback：每把鍵最後都是 sent。"""
        keys = [f"k{i}" for i in range(40)]
        self.add(*keys)
        stop = threading.Event()

        def roller():
            while not stop.is_set():
                try:
                    with self.db:
                        self.db.execute("UPDATE ob_outbox SET state='unknown' WHERE key='a'")
                        raise RuntimeError
                except RuntimeError:
                    pass

        def marker(part):
            for key in part:
                line_outbox.mark(key, "sent", db=self.db)

        rolling = threading.Thread(target=roller)
        rolling.start()
        workers = [threading.Thread(target=marker, args=(keys[i::4],)) for i in range(4)]
        for thread in workers:
            thread.start()
        for thread in workers:
            thread.join(10)
        stop.set()
        rolling.join(5)
        states = dict(self.db.execute("SELECT key, state FROM ob_outbox").fetchall())
        self.assertEqual([k for k in keys if states[k] != "sent"], [])
        self.assertEqual(states["a"], "sending")  # 一直 rollback 的那條，自己的改動沒留下來

    def test_hold_makes_read_modify_write_atomic(self):
        """xl_host.ack 的 xl_work.on_ack 是先讀再寫：包在 hold(db) 裡，兩條執行緒各加 100 次＝200。"""
        with self.db:
            self.db.execute("CREATE TABLE n (v INTEGER)")
            self.db.execute("INSERT INTO n VALUES (0)")

        def bump():
            for _ in range(100):
                with xl_sqlite.hold(self.db):
                    value = self.db.execute("SELECT v FROM n").fetchone()[0]
                    with self.db:  # 裡面再開交易（可重入）
                        self.db.execute("UPDATE n SET v=?", (value + 1,))

        threads = [threading.Thread(target=bump) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(self.db.execute("SELECT v FROM n").fetchone()[0], 200)


class ImmediateWriteLock(Base):
    def test_with_block_takes_write_lock_at_start(self):
        """進 `with db:` 就拿寫鎖：另一個行程（另一條連線）這時寫，立刻 database is locked，而不是我們寫到一半才撞。"""
        other = sqlite3.connect(self.path, timeout=0)
        try:
            with self.db:
                self.assertTrue(self.db.in_transaction)
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute("UPDATE ob_outbox SET state='x' WHERE key='b'")
            other.execute("UPDATE ob_outbox SET state='x' WHERE key='b'")  # 交易結束就放掉
            other.commit()
        finally:
            other.close()
        self.assertEqual(self.state("b"), "x")

    def test_read_only_connection_does_not_take_write_lock(self):
        ro = xl_sqlite.connect("file:" + self.path.replace("\\", "/") + "?mode=ro", uri=True, timeout=1)
        try:
            self.assertFalse(ro._xl_immediate)
            with ro:
                self.assertEqual(ro.execute("SELECT COUNT(*) FROM ob_outbox").fetchone()[0], 2)
                self.db.execute("UPDATE ob_outbox SET state='sent' WHERE key='a'")  # 唯讀那條不擋別人寫
                self.db.commit()
        finally:
            ro.close()

    def test_error_inside_with_rolls_back_and_releases_lock(self):
        with self.assertRaises(ValueError):
            with self.db:
                self.db.execute("UPDATE ob_outbox SET state='sent' WHERE key='a'")
                raise ValueError
        self.assertEqual(self.state("a"), "sending")
        done = threading.Event()
        threading.Thread(target=lambda: (self.db.execute("SELECT 1").fetchone(), done.set())).start()
        self.assertTrue(done.wait(2))  # 鎖有放掉，別的執行緒進得來

    def test_hold_on_other_connections(self):
        self.assertIsNotNone(xl_sqlite.hold(None).__enter__.__call__)  # None：不用鎖也不出錯
        with xl_sqlite.hold(sqlite3.connect(":memory:")):
            pass


if __name__ == "__main__":
    unittest.main()

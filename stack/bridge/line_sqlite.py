"""一條 SQLite 連線給很多執行緒共用時的鎖。

sqlite3 的同一條連線不保證多執行緒同時呼叫安全（cursor 互相踩、
`with db:` 交易被別的執行緒的寫入混進來）。LockedConnection 把每次 execute 和整個
`with db:` 交易都包在同一把 RLock 裡，查詢結果在鎖內一次讀完再交出去。

用法和 sqlite3.Connection 一樣：db.execute(...).fetchone()/.fetchall()/.lastrowid/.rowcount、
for row in db.execute(...)、with db: ...、db.backup(target)、db.row_factory = sqlite3.Row。
"""
import sqlite3
import threading


class Result:
    """execute() 的結果：已經在鎖內讀完的資料列，介面跟 cursor 一樣。"""

    def __init__(self, cursor):
        self.rows = cursor.fetchall() if cursor.description is not None else []
        self.description = cursor.description
        self.lastrowid = cursor.lastrowid
        self.rowcount = cursor.rowcount
        self._at = 0

    def fetchone(self):
        if self._at >= len(self.rows):
            return None
        self._at += 1
        return self.rows[self._at - 1]

    def fetchall(self):
        rest, self._at = self.rows[self._at:], len(self.rows)
        return rest

    def fetchmany(self, size=1):
        part = self.rows[self._at:self._at + size]
        self._at += len(part)
        return part

    def __iter__(self):
        return iter(self.fetchall())


class LockedConnection:
    def __init__(self, conn):
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "lock", threading.RLock())

    def execute(self, sql, params=()):
        with self.lock:
            return Result(self._conn.execute(sql, params))

    def executemany(self, sql, rows):
        with self.lock:
            return Result(self._conn.executemany(sql, rows))

    def executescript(self, script):
        with self.lock:
            return Result(self._conn.executescript(script))

    def backup(self, target, *args, **kwargs):
        with self.lock:
            return self._conn.backup(getattr(target, "_conn", target), *args, **kwargs)

    def close(self):
        with self.lock:
            return self._conn.close()

    def __enter__(self):
        self.lock.acquire()
        try:
            self._conn.__enter__()
        except BaseException:
            self.lock.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            return self._conn.__exit__(*exc)
        finally:
            self.lock.release()

    def __getattr__(self, name):  # row_factory、in_transaction、commit… 照原本的連線
        return getattr(self._conn, name)

    def __setattr__(self, name, value):
        setattr(self._conn, name, value)


def connect(path, **kwargs):
    """sqlite3.connect(path, check_same_thread=False) 再包上鎖。"""
    kwargs.setdefault("check_same_thread", False)
    return LockedConnection(sqlite3.connect(path, **kwargs))

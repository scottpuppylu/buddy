"""xl-host 共用的 sqlite 連線：多條執行緒同時用也不會弄壞。

為什麼要這個：xl-host 一條連線給大腦那條執行緒（Host 收尾的 _inbox、換代記帳 xl_rotate、記帳 xl_turn、交件匣 xl_after）、
HTTP 那幾條（take／ack 的 line_outbox.mark）、背景掃描那條一起用；各自有自己的鎖，彼此不互斥。
CPython 的 sqlite3 連線物件不是執行緒安全的（check_same_thread=False 只是不檢查），兩條同時 commit／execute
偶爾會丟 `SystemError: error return without exception set`。

做法：連線和游標的每一個 C 呼叫（execute／fetch／commit／rollback）都包在同一把可重入鎖裡。
以前只包單一呼叫：甲執行緒 `with db:` 寫到一半，乙執行緒的 commit／rollback 會把甲的
半套一起送出或丟掉（送出帳 ob_outbox 的狀態就這樣不見）。讀-改-寫要整段不被插隊的（xl_host.ack 的 xl_work.on_ack）
用 `with hold(db):`。
不會死結的理由：各模組的 `with db:` 裡面沒有再拿別的鎖或 await（xl_host 會 import 的模組都查過），
所以順序永遠是「模組自己的鎖 → 連線鎖」，不會反過來。
沒用「每條執行緒一條連線」：`:memory:` 的測試庫每條連線各是一個空庫，而且同一輪的帳要在同一條連線上才看得到彼此沒 commit 的寫入。

抄誰：Python 文件 sqlite3「check_same_thread=False 時，寫入要由使用者自己序列化」的說法（PSF License）；
做法（Connection／Cursor 子類別＋factory）是標準庫本來就支援的 `sqlite3.connect(factory=...)`。程式自己寫。
"""
from __future__ import annotations

import contextlib
import sqlite3
import threading


# -wal 檔重新從頭寫時，比這個大的部分還給硬碟。sqlite 預設不縮：有人讀很久時它可能長到幾十 MB，之後一直佔著。
# 平常寫滿 1000 頁（約 4 MB）就會自己搬回主檔，留兩倍，不會每次都縮了又長
WAL_KEEP = 8 * 1024 * 1024


class SafeCursor(sqlite3.Cursor):
    """每個會碰到底層的呼叫都拿連線的鎖。"""

    def _guard(self):
        return self.connection._xl_lock

    def execute(self, *args, **kwargs):
        with self._guard():
            return super().execute(*args, **kwargs)

    def executemany(self, *args, **kwargs):
        with self._guard():
            return super().executemany(*args, **kwargs)

    def executescript(self, *args, **kwargs):
        with self._guard():
            return super().executescript(*args, **kwargs)

    def fetchone(self):
        with self._guard():
            return super().fetchone()

    def fetchmany(self, *args, **kwargs):
        with self._guard():
            return super().fetchmany(*args, **kwargs)

    def fetchall(self):
        with self._guard():
            return super().fetchall()

    def __next__(self):
        with self._guard():
            return super().__next__()

    def close(self):
        with self._guard():
            return super().close()


class SafeConnection(sqlite3.Connection):
    """sqlite3.Connection，但同一時間只有一條執行緒在動它（用 connect() 建）。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._xl_lock = threading.RLock()
        self._xl_immediate = True  # 唯讀連線（mode=ro）不用拿寫鎖；connect() 會改成 False

    def cursor(self, factory=SafeCursor):
        with self._xl_lock:
            return super().cursor(factory)

    def execute(self, sql, parameters=(), /):
        with self._xl_lock:
            return self.cursor().execute(sql, parameters)

    def executemany(self, sql, parameters, /):
        with self._xl_lock:
            return self.cursor().executemany(sql, parameters)

    def executescript(self, script, /):
        with self._xl_lock:
            return self.cursor().executescript(script)

    def commit(self):
        with self._xl_lock:
            return super().commit()

    def rollback(self):
        with self._xl_lock:
            return super().rollback()

    def close(self):
        with self._xl_lock:
            return super().close()

    def __enter__(self):
        self._xl_lock.acquire()
        try:
            if self._xl_immediate and not self.in_transaction:
                super().execute("BEGIN IMMEDIATE")  # 寫交易一開始就拿寫鎖（sqlite 官方建議，避免中途升級失敗）
            return super().__enter__()
        except BaseException:
            self._xl_lock.release()
            raise

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self._xl_lock.release()

    def hold(self):
        """讀-改-寫整段不被別的執行緒插隊：`with db.hold(): ...`（可重入，裡面可以再 `with db:`）。"""
        return self._xl_lock


def connect(path, **kwargs):
    """xl-host 用的連線：可以跨執行緒用（check_same_thread=False），每個呼叫和每個 `with db:` 交易都上鎖。"""
    kwargs.setdefault("check_same_thread", False)
    conn = sqlite3.connect(path, factory=SafeConnection, **kwargs)
    conn._xl_immediate = "mode=ro" not in str(path)
    if conn._xl_immediate:
        conn.execute(f"PRAGMA journal_size_limit={WAL_KEEP}")  # 只記在這條連線上，不寫檔、不拿鎖
    return conn


def hold(db):
    """任何連線都可以用的「整段上鎖」：SafeConnection 用它自己的鎖、line_sqlite.LockedConnection 用 .lock，
    其他（一般 sqlite3 連線、None）不用鎖。"""
    if isinstance(db, SafeConnection):
        return db.hold()
    lock = getattr(db, "lock", None) if db is not None else None
    if lock is not None and hasattr(lock, "acquire") and hasattr(lock, "release"):
        return lock
    return contextlib.nullcontext()

"""

為什麼：大腦（xl_host）每輪撈相關記憶。讀每日備份的話，當天剛記的事要隔天才召回得到，
所以 bridge 維護一張即時表，放在封存庫（line_archive.sqlite3，xl_host._archive_source 指的同一個檔），
xl_host 每輪唯讀查這張表。

- 來源：webui.memories()，也就是本機記憶庫 line_xl_store（XlStore.all() 只回沒封存的）。
- 什麼時候同步：排程每 SYNC_EVERY 秒整份對一次（app.py 起 loop）；line_memory._write 寫成功後立刻補那一筆
  （after_write），不用等排程。
- 來源裡消失的列只標 gone_at，不刪（不硬刪）；又出現（還原、封存取回）就清掉 gone_at。
- webui.memories() 失敗（None／例外）不當成空庫，不標任何列消失。
- 第一次啟動、表還是空的：先從最新一份讀得開的每日備份種一次，避免第一次同步前召回是空的。

抄誰：整份對帳的做法照 mem0 的 sync／Letta archival memory 的「外部庫→本機索引」（只抄做法、不抄碼）；
專案內的備份讀法用 line_memory_backup.read，連線用 xl_sqlite。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

import xl_sqlite

LOG = logging.getLogger("line_memory_live")
TABLE = "xl_memory_live"
DDL = ("CREATE TABLE IF NOT EXISTS xl_memory_live (id TEXT PRIMARY KEY, content TEXT NOT NULL, "
       "path TEXT NOT NULL DEFAULT '', created_at REAL, updated_at REAL, gone_at REAL)")
SYNC_EVERY = 180  # 秒：整份對一次（讀本機記憶庫，不叫模型）
_LOCK = threading.Lock()  # 同一條連線上排程和寫入後補記不交錯成同一個交易
_TARGET = {"webui": None, "conn": None, "path": None}


def init(conn):
    conn.execute(DDL)
    conn.commit()


def open_db(path):
    conn = xl_sqlite.connect(str(path), timeout=5)
    init(conn)
    return conn


def _num(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clean(memory, now):
    """一條記憶 → (id, content, path, created_at, updated_at)；沒有 id 或沒有內容回 None。"""
    if not isinstance(memory, dict):
        return None
    mid, content = str(memory.get("id") or "").strip(), str(memory.get("content") or "")
    if not mid or not content.strip():
        return None
    created = _num(memory.get("created_at"), now)
    return mid, content, str(memory.get("path") or ""), created, _num(memory.get("updated_at"), created)


def upsert(conn, memories, now=None, *, mark_gone=False):
    """寫進即時表；mark_gone＝這份是整份來源（排程對帳），表裡有、來源沒有的標 gone_at。回傳各種變化的筆數。"""
    now = time.time() if now is None else float(now)
    counts = {"added": 0, "changed": 0, "revived": 0, "gone": 0}
    with _LOCK:
        old = {r[0]: r[1:] for r in conn.execute(f"SELECT id, content, path, updated_at, gone_at FROM {TABLE}")}
        seen = set()
        with conn:
            for memory in memories or ():
                row = _clean(memory, now)
                if row is None or row[0] in seen:
                    continue
                mid, content, path, created, updated = row
                seen.add(mid)
                before = old.get(mid)
                if before is None:
                    counts["added"] += 1
                elif before[3] is not None:
                    counts["revived"] += 1
                elif tuple(before[:3]) != (content, path, updated):
                    counts["changed"] += 1
                else:
                    continue
                conn.execute(f"INSERT INTO {TABLE} (id, content, path, created_at, updated_at, gone_at) "
                             "VALUES (?, ?, ?, ?, ?, NULL) ON CONFLICT(id) DO UPDATE SET content=excluded.content, "
                             "path=excluded.path, created_at=excluded.created_at, updated_at=excluded.updated_at, "
                             "gone_at=NULL", (mid, content, path, created, updated))
            if mark_gone:
                gone = [mid for mid, before in old.items() if mid not in seen and before[3] is None]
                conn.executemany(f"UPDATE {TABLE} SET gone_at=? WHERE id=?", [(now, mid) for mid in gone])
                counts["gone"] = len(gone)
    return counts


def sync(conn, memories, now=None):
    """整份對帳。memories 不是 list（讀失敗）就什麼都不做、回 None：讀不到不等於記憶全沒了。"""
    if not isinstance(memories, list):
        return None
    return upsert(conn, memories, now, mark_gone=True)


def mark_gone(conn, ids, now=None):
    now = time.time() if now is None else float(now)
    with _LOCK, conn:
        conn.executemany(f"UPDATE {TABLE} SET gone_at=? WHERE id=? AND gone_at IS NULL",
                         [(now, str(mid)) for mid in ids if mid])


def seed(conn, folder=None):
    """表是空的才種：最新一份讀得開的每日備份（壞檔往前找）。回傳種了幾條。"""
    if conn.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]:
        return 0
    import line_memory_backup  # noqa: PLC0415 - 只有種的時候用（它引用 line_care，開機時才載）
    folder = Path(folder) if folder else line_memory_backup.FOLDER
    for path in reversed(sorted(folder.glob("memories-*.json.gz")) if folder.is_dir() else []):
        try:
            rows = line_memory_backup.read(path)
        except (OSError, ValueError, EOFError, TypeError) as exc:
            LOG.warning("live seed: skipping unreadable backup %s (%s)", path.name, type(exc).__name__)
            continue
        return upsert(conn, rows if isinstance(rows, list) else [])["added"]
    return 0


def read(conn):
    """召回池：([{id, content, path, created_at, updated_at}]（gone_at 是空的），被標消失的筆數)。還沒有表回 ([], 0)。"""
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone()
    if not exists:
        return [], 0
    rows = [{"id": r[0], "content": r[1], "path": r[2], "created_at": r[3], "updated_at": r[4]}
            for r in conn.execute(f"SELECT id, content, path, created_at, updated_at FROM {TABLE} "
                                  "WHERE gone_at IS NULL ORDER BY created_at, id")]
    gone = conn.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE gone_at IS NOT NULL").fetchone()[0]
    return rows, int(gone)


def about_him(conn):
    """不是她自己的那些（他的、兩人的）：現在還在的，舊的在前。還沒有表回 []。"""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
        return []
    return [dict(zip(("id", "content", "path", "created_at", "updated_at"), r)) for r in conn.execute(
        f"SELECT id, content, path, created_at, updated_at FROM {TABLE} WHERE gone_at IS NULL AND path NOT LIKE 'line/self%' "
        "ORDER BY created_at, id")]


# ---------- bridge 端：哪個 WebUI 寫進哪張表 ----------
def attach(webui, path):
    """WebUI 和它的封存庫；只有這一個的寫入會補進即時表。"""
    detach()
    conn = open_db(path)
    _TARGET.update(webui=webui, conn=conn, path=str(path))
    return conn


def detach():
    conn = _TARGET.get("conn")
    _TARGET.update(webui=None, conn=None, path=None)
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _after_write(conn, op, memory_id, saved, fields):
    if op == "delete":
        mark_gone(conn, [memory_id])
        return
    row = dict(saved) if isinstance(saved, dict) and str(saved.get("content") or "").strip() else {}
    row.setdefault("id", memory_id)
    if not str(row.get("content") or "").strip():
        row.update(content=(fields or {}).get("content"), path=(fields or {}).get("path"))
    if not row.get("path") and (fields or {}).get("path"):
        row["path"] = fields["path"]
    if op == "update" and not row.get("path"):  # 只改內容的更新：路徑沿用表裡那一列
        found = conn.execute(f"SELECT path FROM {TABLE} WHERE id=?", (str(memory_id),)).fetchone()
        row["path"] = found[0] if found else ""
    row.setdefault("updated_at", time.time())
    upsert(conn, [row])


async def after_write(webui, op, memory_id, saved, fields):
    """line_memory._write 寫成功後呼叫：那一筆立刻進即時表。不是那個 WebUI、沒接上、失敗都不擋寫入。"""
    conn = _TARGET.get("conn")
    if conn is None or webui is not _TARGET.get("webui") or not memory_id:
        return
    try:
        await asyncio.to_thread(_after_write, conn, op, str(memory_id), saved, fields)
    except Exception as exc:  # noqa: BLE001 - 下一次排程對帳會補上
        LOG.warning("live memory after-write skipped (%s)", type(exc).__name__)


async def loop(webui, archive_path, every=SYNC_EVERY, backups=False):
    """排程：接上即時表、表空就從備份種一次，之後每 every 秒整份對一次。這個迴圈不能結束。
    backups：備份資料夾；False＝line_memory_backup.FOLDER，None＝不種（測試）。"""
    conn = attach(webui, archive_path)
    if backups is not None:
        try:
            seeded = await asyncio.to_thread(seed, conn, backups or None)
            if seeded:
                LOG.info("live memory: seeded %d rows from the latest daily backup", seeded)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("live memory seed skipped (%s)", type(exc).__name__)
    try:
        while True:
            try:
                memories = await webui.memories()
                counts = await asyncio.to_thread(sync, conn, memories)
                if counts and any(counts.values()):
                    LOG.info("live memory sync %s", " ".join(f"{k}={v}" for k, v in counts.items()))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 這次讀不到下次再對
                LOG.warning("live memory sync skipped (%s)", type(exc).__name__)
            await asyncio.sleep(every)
    finally:  # 服務關閉（工作被取消）：放掉連線，不留檔案鎖；之後有人重新 attach 的就不動它
        if _TARGET.get("conn") is conn:
            detach()


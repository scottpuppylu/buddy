"""記憶存在本機記憶庫（xl_mem_server 的 Store），注入方式照舊（只有這一個地方）。

橋接對 /api/v1/memories* 的讀寫全部走這裡（同一個 SQLite 檔，不另開服務、不開埠）。回傳的格式跟 Open WebUI 一樣
（id、content、type、path、created_at／updated_at 是秒數），所以 LineContext、夜間整理、記憶頁都不用改。

- 只有列出、新增、修改、收起來／放回。每輪找記憶不在這裡（xl_recall_*、line_context，向量存在封存庫的 mem_vec）。

- 刪除：DELETE 帶 `?reason=`（line_memory._write 帶上）。他明說要刪（deleted:panel／forget／user）
  照舊硬刪；其他（夜間整理、網頁副本、退回、沒帶理由）只封存，不進列表和召回，Store.restore 找得回。
  改內容會留舊版（Store.versions）。

存放、去重
整個用 xl_mem_server.Store（逐字存、同字不重存）。
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import xl_mem_server as X

LOG = logging.getLogger("line_xl_store")
USER = "general"          # 記憶庫裡唯一的 user_id（不放真名）
FILENAME = "xl_memory.sqlite3"


def _epoch(stamp):
    try:
        return int(datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return 0


def _shape(row):
    """xl 的一列 → Open WebUI 記憶的樣子。"""
    meta = row.get("metadata") or {}
    out = {"id": row["id"], "content": row.get("memory") or "", "created_at": _epoch(row.get("created_at")),
           "updated_at": _epoch(row.get("updated_at"))}
    for key in ("type", "path"):
        if meta.get(key):
            out[key] = meta[key]
    return out


class Missing(httpx.HTTPStatusError):
    """跟 Open WebUI 回 404 一樣：呼叫端當成「那條不在了」。"""

    def __init__(self, memory_id):
        request = httpx.Request("GET", f"http://xl.local/api/v1/memories/{memory_id}")
        super().__init__("not found", request=request, response=httpx.Response(404, request=request))


class XlStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = X.Store(self.path)

    def close(self):
        with self.store.lock:
            self.store.db.close()

    # ---- 基本 ----
    def count(self):
        """含封存、舊版的列數：判斷「記憶庫是不是全新的」和搬家對帳用。"""
        with self.store.lock:
            return self.store.db.execute("SELECT COUNT(*) FROM memories WHERE user_id=?", (USER,)).fetchone()[0]

    def all(self):
        with self.store.lock:
            rows = self.store.db.execute(f"SELECT * FROM memories WHERE user_id=? AND {X.ACTIVE} "
                                         "ORDER BY created_at, rowid", (USER,)).fetchall()
        return [_shape(self.store._row(r)) for r in rows]

    def add(self, content, type=None, path=None, *, memory_id=None, created_at=None):
        meta = {k: v for k, v in (("type", type), ("path", path)) if v}
        new_id, _event = self.store.insert(USER, content or "", metadata=meta, memory_id=memory_id,
                                           created_at=created_at)
        return _shape(self.store.get(new_id, [USER]))

    def update(self, memory_id, content=None, type=None, path=None):
        current = self.store.get(memory_id, [USER])
        if not current:
            raise Missing(memory_id)
        meta = {k: v for k, v in (("type", type), ("path", path)) if v is not None}
        self.store.update(memory_id, content if content is not None else current["memory"], [USER], meta)
        return _shape(self.store.get(memory_id, [USER]))

    def delete(self, memory_id, reason=None):
        if not self.store.delete(memory_id, [USER], reason=reason):
            raise Missing(memory_id)
        return True

    def restore(self, memory_id):
        """收起來（封存）的放回來，編號不變。"""
        if not self.store.restore(memory_id, [USER]):
            raise Missing(memory_id)
        row = self.store.get(memory_id, [USER])
        if not row:  # 同一句已經有別條現行的
            raise Missing(memory_id)
        return _shape(row)

    # ---- 跟 WebUI.call 一樣的入口 ----
    def call(self, method, path, body):
        parts = [p for p in path.split("?")[0].split("/") if p][3:]  # api v1 memories <id> <update>
        body = body or {}
        if method == "GET" and not parts:
            return self.all()
        if method == "POST" and parts == ["add"]:
            return self.add(body.get("content", ""), body.get("type"), body.get("path"))
        if method == "POST" and len(parts) == 2 and parts[1] == "update":
            return self.update(parts[0], **{k: body.get(k) for k in ("content", "type", "path")})
        if method == "POST" and len(parts) == 2 and parts[1] == "restore":
            return self.restore(parts[0])
        if method == "DELETE" and len(parts) == 1:
            query = parse_qs(path.split("?", 1)[1]) if "?" in path else {}
            return self.delete(parts[0], (query.get("reason") or [None])[0])
        raise PermissionError(f"xl memory backend does not support {method} {path}")


def default_path(archive_path=None):
    if os.getenv("XL_MEM_DB"):
        return Path(os.environ["XL_MEM_DB"])
    if archive_path:
        return Path(archive_path).resolve().parent / FILENAME
    return Path(os.getenv("DB_PATH", "bridge.sqlite3")).resolve().parent / FILENAME


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="記憶庫：看筆數（只讀，不寫 Open WebUI）")
    parser.add_argument("--db", default=None)
    args = parser.parse_args()
    target = Path(args.db) if args.db else default_path()
    print(json.dumps({"path": str(target), "count": XlStore(target).count() if target.exists() else 0},
                     ensure_ascii=False))

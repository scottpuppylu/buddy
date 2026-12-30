"""「工作模式」那個開關：關著時她不能動他的電腦。

開關存在 bridge 的資料庫（work_preferences），設定頁、Discord、App 按的都是同一格。大腦服務是另一個行程，
開引擎前唯讀看這一格（dsh_service.by_work）：關著就不給動電腦的工具，也只能寫她自己的工作資料夾；
開著一個字都不變。變了引擎自己重開，和換模型同一條路。只用標準庫。"""
import contextlib
import logging
import sqlite3
from pathlib import Path

import testmode

LOG = logging.getLogger(__name__)
FACT = "工作模式關著，現在不能動電腦。"
ROWS = ("tool-bash", "tool-pwsh", "tool-jobs")   # 引擎內建、會跑指令的那幾列
TOOLS = ("trash", "hands")                       # mylog_mcp 裡在沙盒外動他檔案和程式的兩個
_SEEN = {}                                       # 每個資料庫最後一次讀到的，忙不過來時照它


def on_at(path):
    """只有資料庫路徑的行程用；唯讀。還沒有資料庫、沒按過就是關（和設定頁顯示的一樣）；
    評測和測試自己開的引擎沒有人按過，量的是平常能做事的她，當作開著。"""
    path, unset = Path(path or ""), not testmode.is_service()
    if not path.is_file():
        return unset
    try:
        with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            row = db.execute("SELECT enabled FROM work_preferences ORDER BY changed_at DESC, enabled LIMIT 1").fetchone()
        _SEEN[str(path)] = bool(row[0]) if row else unset
    except sqlite3.Error as exc:
        LOG.warning("work switch unreadable (%s)", type(exc).__name__)
    return _SEEN.get(str(path), unset)

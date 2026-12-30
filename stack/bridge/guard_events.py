"""閘門事件紀錄。

每次閘門擋下、改寫或「只記錄不動」時記一筆：規則名、類型、動作、在哪一段、次數。

做法照 xl_shot 的事件檔（一行一筆 jsonl、按月分檔）、OPA decision log 的欄位精神。
寫檔失敗一律吞掉，不能因為記紀錄而影響她說話。

- 檔案：ROOT/runtime/guard-events/events-YYYYMM.jsonl；環境變數 GUARD_EVENTS_LOG 可改路徑（測試用）。
- 誰會寫這個檔：只有正式服務（testmode.is_service）。測試、評測、臨時腳本不寫，要看就自己指定 GUARD_EVENTS_LOG。
- action：block（真的擋／丟掉）、rewrite（改了她的話）、log（只記錄、原文照送）、mask（遮掉金鑰）、
  observe、deny。
"""
import json
import logging
import os
import threading
import time
from pathlib import Path

import testmode

LOG = logging.getLogger("guard_events")
ROOT = Path(__file__).resolve().parents[2]
# mask＝遮掉金鑰（xl_redact）
ACTIONS = ("block", "rewrite", "log", "mask", "observe", "deny")
_LOCK = threading.Lock()


def _path(now):
    """寫哪個檔；None＝不寫檔（只留 log）。測試、評測、臨時腳本沒指定 GUARD_EVENTS_LOG 就不寫，免得混進真的統計。"""
    custom = os.environ.get("GUARD_EVENTS_LOG")
    if custom:
        return None if custom.lower() == "off" else Path(custom)
    if testmode.under_tests() or not testmode.is_service():  # 不管怎麼啟動測試都不寫真的統計
        return None
    return ROOT / "runtime" / "guard-events" / time.strftime("events-%Y%m.jsonl", time.localtime(now))


def _clean(value, limit=60):
    return str(value or "")[:limit].replace("\n", " ")


def note(rule, kind, action="log", where="", count=1, now=None):
    """記一筆閘門事件；只收規則名／類型／動作／位置／次數，沒有內容欄位。回傳寫進去的那筆（測試用）。"""
    try:
        count = int(count)
    except (TypeError, ValueError):
        count = 1
    if count <= 0:
        return None
    now = time.time() if now is None else now
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "rule": _clean(rule),
           "type": _clean(kind, 30), "action": action if action in ACTIONS else "log",
           "where": _clean(where, 40), "count": count}
    LOG.info("guard-event rule=%s type=%s action=%s where=%s count=%d",
             row["rule"], row["type"], row["action"], row["where"], count)
    try:
        path = _path(now)
        if path is None:
            return row
        path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK, open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001  紀錄寫不進去不影響送出
        LOG.debug("guard-event write failed", exc_info=True)
    return row


def counts(since, now=None):
    """這段時間每條規則記了幾次（{規則名: 次數}）；讀不到、沒有回空的。跨月時上個月那個檔也看。"""
    out, now = {}, time.time() if now is None else now
    start = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(since))
    for path in dict.fromkeys(p for p in (_path(since), _path(now)) if p is not None):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
                if row["ts"] >= start:
                    out[row["rule"]] = out.get(row["rule"], 0) + int(row["count"])
            except (ValueError, KeyError, TypeError):  # 寫到一半的行跳過
                continue
    return out


def note_many(rules, kind, action="log", where=""):
    """一次記多條（同名合併計數）。rules 可以是字串或 (規則名, 原因) 這種 tuple，只取規則名。"""
    counts = {}
    for item in rules or ():
        name = item[0] if isinstance(item, (tuple, list)) else item
        if name:
            counts[name] = counts.get(name, 0) + 1
    return [note(name, kind, action, where, n) for name, n in counts.items()]

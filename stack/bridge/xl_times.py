"""他每則訊息的時間花在哪，一則一列（和用量同一個庫 line_archive.sqlite3 的 turn_times）。

只有時間（秒，time.time）、長度、則數、編號，沒有內容。
一輪走完（最後一泡有結果，或不會再有）才寫一次，走用量那條不等鎖的寫法（xl_host.ArchiveUsageSink），不拖住回話。留 90 天。

欄位照先後：received 他這輪第一則到、last_in 最後一則到、gathered 湊齊、got 進 xl-host、begun 輪到它、
recall_from／recall_to 找記憶開始和結束（先跑的會早於 gathered）、sent 送引擎、first 引擎吐出第一點東西（包括心裡想的）、
word 第一個字、ended 引擎結束、queued 第一泡進佇列、said 每泡送到的時間（JSON）。
另外幾欄是秒數：held 刻意等他講完、paced 刻意的讀和打字、recall_held 找記憶真的讓他多等的。
"""
from __future__ import annotations

import collections
import json
import logging
import sqlite3
import threading

LOG = logging.getLogger("line.xl_times")
KEEP_DAYS = 90
OPEN_MAX = 200
STAMPS = ("received", "last_in", "gathered", "got", "begun", "recall_from", "recall_to", "sent", "first", "word", "ended", "queued")
SECONDS = ("held", "paced", "recall_held")
COUNTS = ("parts", "chars_in", "chars_out")
WORDS = ("channel", "kind", "early")  # kind：空＝平常、more＝接著做、backup＝備援、failed；early：used／stale／none
COLUMNS = ("rid", *WORDS, *COUNTS, *STAMPS, *SECONDS, "said")
_TYPES = {**{c: "REAL" for c in STAMPS + SECONDS}, **{c: "INTEGER" for c in COUNTS}}


class Row(tuple):
    """要寫進 turn_times 的一列（和用量的列分得出來）。"""


def write(db, row):
    """寫一列、順手丟掉過期的。鎖住照原樣丟出（呼叫端排隊補寫）。呼叫端包交易。"""
    db.execute("CREATE TABLE IF NOT EXISTS turn_times (rid TEXT PRIMARY KEY, "
               + ", ".join(f"{c} {_TYPES.get(c, 'TEXT')}" for c in COLUMNS[1:]) + ")")
    db.execute(f"INSERT OR REPLACE INTO turn_times ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})", tuple(row))
    at = row[COLUMNS.index("received")]
    if at:
        db.execute("DELETE FROM turn_times WHERE received < ?", (at - KEEP_DAYS * 86400,))


def turn_of(request_id):
    """中途說的那幾泡（…~m1）算在同一則裡。"""
    return str(request_id or "").partition("~m")[0]


class Times:
    """走到一半的都在記憶體；put(Row) 寫進庫。沒有 open() 過的一律不理。"""

    def __init__(self, put):
        self.put, self.lock, self.live = put, threading.Lock(), collections.OrderedDict()

    def open(self, rid, **values):
        with self.lock:
            self.live[rid] = {"said": [], **values}
            while len(self.live) > OPEN_MAX:
                self.live.popitem(last=False)

    def mark(self, rid, **values):
        """記下；已經有的蓋掉（None 不算）。"""
        with self.lock:
            row = self.live.get(turn_of(rid))
            if row is not None:
                row.update({k: v for k, v in values.items() if v is not None})

    def once(self, rid, **values):
        """記第一次的；已經有的不動。"""
        with self.lock:
            row = self.live.get(turn_of(rid))
            for k, v in values.items() if row is not None else ():
                if v is not None:
                    row.setdefault(k, v)

    def add(self, rid, **values):
        with self.lock:
            row = self.live.get(turn_of(rid))
            for k, v in values.items() if row is not None else ():
                row[k] = (row.get(k) or 0) + (v or 0)

    def spoke(self, rid, at, chars=0, paced=0.0):
        """一泡送到了。"""
        with self.lock:
            row = self.live.get(turn_of(rid))
            if row is not None:
                row["said"].append(round(at, 3))
        self.add(rid, chars_out=chars, paced=paced)

    def merged(self, rid, others):
        """others 併進 rid 了：算同一則；最後一則到的時間跟著往後。"""
        with self.lock:
            gone = [row for row in (self.live.pop(other, None) for other in others if other != rid) if row]
            row = self.live.get(rid)
            if row is not None and gone:
                row["parts"] = sum(int(x.get("parts") or 1) for x in (row, *gone))
                row["last_in"] = max(x.get("last_in") or 0 for x in (row, *gone)) or None
                row["received"] = min(x["received"] for x in (row, *gone) if x.get("received"))

    def finish(self, going=lambda rid: False):
        """走完的寫出去。going(rid)＝還在排、在想、或還有泡泡沒送完。"""
        with self.lock:
            waiting = list(self.live)
        over = [rid for rid in waiting if not going(rid)]
        for rid in over:
            with self.lock:
                row = self.live.pop(rid, None)
            if row is None or not row.get("begun"):  # 還沒輪到就被取消的：沒有東西可看
                continue
            values = {**row, "rid": rid, "said": json.dumps(row["said"])}
            try:
                self.put(Row(values.get(c, "" if c in WORDS else None) for c in COLUMNS))
            except Exception as exc:  # noqa: BLE001 - 少一列不影響回話
                LOG.warning("xl_times: row lost (%s)", type(exc).__name__)


# ---------- 設定頁看的 ----------
STAGES = (  # (代號, 給人看的, 從哪一列的時間, 到哪一列)
    ("wait", "等你講完（刻意的）", "last_in", "gathered"),
    ("recall", "想起以前的事（多等的）", None, "recall_held"),
    ("prepare", "整理要給她看的", "gathered", "sent"),
    ("start", "模型開始動", "sent", "first"),
    ("think", "她在想、查東西", "first", "word"),
    ("write", "寫出來", "word", "ended"),
    ("send", "打字、送出第一泡", "ended", "said1"),
    ("total", "你說完到第一泡", "last_in", "said1"),
)


def spans(row):
    """一列 → {代號: 秒}；缺哪個時間就沒有那一段。整理的那段扣掉找記憶，兩段不重複算。"""
    said = json.loads(row.get("said") or "[]")
    at = {**row, "said1": said[0] if said else None}
    out = {}
    for code, _label, start, end in STAGES:
        if start is None:
            value = at.get(end)
        else:
            value = at[end] - at[start] if at.get(start) and at.get(end) else None
        if code == "prepare" and value is not None:
            value -= at.get("recall_held") or 0.0
        if value is not None:
            out[code] = max(0.0, value)
    return out


def at_rank(values, share):
    values = sorted(values)
    return round(values[min(len(values) - 1, int(len(values) * share))], 2) if values else None


def summary(db, now, days=7):
    """最近幾天平常的那幾則：每一段的中位和最慢一成（第 90 百分位）。沒有資料回 {"n": 0}。"""
    try:
        rows = db.execute(f"SELECT {', '.join(COLUMNS)} FROM turn_times WHERE received >= ? AND kind=''",
                          (now - days * 86400,)).fetchall() if db is not None else []
    except sqlite3.Error:  # 還沒有這張表、或剛好鎖住：設定頁照開
        rows = []
    parts = [spans(dict(zip(COLUMNS, row))) for row in rows]
    parts = [p for p in parts if "total" in p]
    stages = [{"label": label, "n": len(values), "p50": at_rank(values, 0.5), "p90": at_rank(values, 0.9)}
              for code, label, _a, _b in STAGES for values in [[p[code] for p in parts if code in p]] if values]
    return {"n": len(parts), "days": days, "stages": stages}

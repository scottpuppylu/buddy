"""日子換算：這週、下週、月底是幾月幾日，程式算好給她看，她不用自己數。

看不看得出他在講哪一天由她；這裡只給一張固定的對照表，不去讀他的話。聊天那一輪放在【現在時間】後面（xl_notes.clock），
聊完整理那一步放在事實裡（xl_sort）。一週從星期一開始。
"""
from __future__ import annotations

import datetime
import re

NAMES = "一二三四五六日"


def _md(day):
    return f"{day.month}/{day.day}"


def _month_end(day):
    return (day.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)


def table(now):
    """今天前後的對照表（一行）。"""
    today = datetime.date.fromtimestamp(float(now))
    monday = today - datetime.timedelta(days=today.weekday())

    def week(n):
        return "、".join(f"週{NAMES[i]} {_md(monday + datetime.timedelta(days=7 * n + i))}" for i in range(7))
    end = _month_end(today)
    nxt = end + datetime.timedelta(days=1)
    near = "、".join(f"{word} {_md(today + datetime.timedelta(days=n))}（{NAMES[(today.weekday() + n) % 7]}）"
                    for word, n in (("昨天", -1), ("今天", 0), ("明天", 1), ("後天", 2)))
    return (f"日子對照：{near}；這週＝{week(0)}；下週＝{week(1)}；這個月底 {_md(end)}；"
            f"下個月＝{_md(nxt)}～{_md(_month_end(nxt))}")


def stamp(text, now, hour=10):
    """她填的日子（MM/DD、YYYY-MM-DD，可加 HH:MM）→ 時間；沒寫幾點就早上 hour 點。只有月日時挑還沒過的那一年
    （上個月以內的算今年剛過）。看不懂回 None，不猜。"""
    text = str(text or "").strip()
    hit = re.fullmatch(r"(?:(\d{4})[/-])?(\d{1,2})[/-](\d{1,2})(?:[ T]*(\d{1,2}):(\d{2}))?", text)
    if not hit:
        return None
    today = datetime.datetime.fromtimestamp(float(now))
    year, month, day, hh, mm = (int(x) if x else None for x in hit.groups())
    try:
        when = datetime.datetime(year or today.year, month, day, hour if hh is None else hh, mm or 0)
        if year is None and when < today - datetime.timedelta(days=31):
            when = when.replace(year=today.year + 1)
    except ValueError:
        return None
    return when.timestamp()

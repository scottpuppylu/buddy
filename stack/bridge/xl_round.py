"""這一輪是哪一種：他在跟她說話（chat），還是她自己醒來（wake）。

聊天和醒來用同一個引擎、同一份工具清單（前文一個字都不差，快取和對話才接得起來）。有幾支工具要看現在是哪一種：
醒來不碰他的桌面（xl_shot）、聊天中不用「主動傳訊息」（mylog_mcp）、日記和改人設記哪一種時候寫的。
dsh_service 拿到那一輪的鎖之後寫這個檔，工具行程每次被叫時讀；忙線時輪不到的人不會寫到。

讀不到＝chat（平常的樣子）。醒來那輪寫不進去就不開始，見 OneBrainRuntime.run。

旁邊另有一個 round.json.outside：這一輪她用工具看過外面的內容（網頁、信件、別處的檔案，見 xl_outside）。
有它在，trash 就不拿他這一則的話當交代，要他按一次按鈕。每輪開始拿掉；同一則重跑（同一個 id 加尾碼）留著。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

CHAT, WAKE = "chat", "wake"
KINDS = (CHAT, WAKE)
NAME = "round.json"


_AGAIN = re.compile(r"(?:-[a-z]{1,2}\d*)+")  # 同一則重跑時加的尾碼：-r1、-e1、-y2、-bk（xl_host.resend_id、xl_guard）


def same_round(rid, first) -> bool:
    """rid 是不是 first 那一則（本身，或它加了重跑的尾碼）。有一邊是空的＝不能證明＝不是。長的 id 加尾碼時會截到 124 字。"""
    rid, first = str(rid or ""), str(first or "")
    if not rid or not first:
        return False
    if len(first) > 120:
        return rid.startswith(first[:120])
    return rid == first or (rid.startswith(first) and _AGAIN.fullmatch(rid[len(first):]) is not None)


def outside_file(path) -> Path:
    path = Path(path)
    return path.with_name(path.name + ".outside")


def mark_outside(path) -> bool:
    """這一輪看過外面的內容。記不下來就把 round.json 拿掉：工具讀不到是哪一輪，也會要他按一次。"""
    if not path:
        return False
    try:
        outside_file(path).write_text("", encoding="utf-8")
        return True
    except OSError:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass
        return False


def saw_outside(path) -> bool:
    """這一輪看過外面的內容嗎。查不出來就當看過。"""
    try:
        return outside_file(path).exists()
    except (OSError, ValueError):
        return True


def rid_of(path) -> str:
    """正在跑的是哪一則；讀不到回 ""。"""
    if not path:
        return ""
    try:
        return str(json.loads(Path(path).read_text(encoding="utf-8")).get("rid") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def write(path, kind, rid="", *, tries=5, pause=0.05) -> bool:
    """整個檔換掉；工具剛好在讀時 Windows 會擋一下，隔一下再試。寫成了回 True。"""
    path = Path(path)
    if not same_round(rid, rid_of(path)):
        try:
            outside_file(path).unlink(missing_ok=True)
        except OSError:
            pass  # 拿不掉就留著：這一輪丟他的檔要他按一次，不會多放行
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    for left in range(tries, 0, -1):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps({"kind": kind, "rid": str(rid or ""), "at": time.time()}), encoding="utf-8")
            os.replace(temp, path)
            return True
        except OSError:
            if left > 1:
                time.sleep(pause)
    return False


def read(path) -> str:
    if not path:
        return CHAT
    try:
        kind = json.loads(Path(path).read_text(encoding="utf-8")).get("kind")
    except (OSError, ValueError, AttributeError):
        return CHAT
    return kind if kind in KINDS else CHAT

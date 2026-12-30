"""這一次工具呼叫，會不會讓她看到「外面的內容」。

目的：不讓網頁、信件、別人檔案裡寫的字借他的話去動他的檔。看過外面的內容那一輪，丟他的東西一律要他按按鈕
（xl_trash 看 round.json.outside）；她自己工作資料夾裡的不受影響。
原則參考 camel-prompt-injection（Apache-2.0）：使用者的指令和讀進來的資料分開，讀過外部資料後要動手得另外核准。

只看工具名、路徑和指令名，不看內容在講什麼。看得懂而且確定沒有把別處內容帶進來的才算沒有：列檔名、她自己的紀錄、
她工作資料夾裡的檔、動手類的工具。其他的（網頁、搜尋、桌面畫面、別處的檔、不認得的、分身）都算看過。
"""
from __future__ import annotations

import os
import re

_PREFIX = re.compile(r"^mcp__([a-z0-9_-]+?)__", re.I)
OWN_SERVERS = frozenset({"mylog"})  # 別的伺服器的 list、recall 可能是信箱或雲端的，不能只看工具名
SHELLS = frozenset({"pwsh", "bash", "shell", "powershell"})
# 只列名字，或只是把她要寫的東西寫出去，或她自己的紀錄（mylog_mcp）
QUIET = frozenset(
    "ls list list_dir glob trash hands skill todo todo_write update_plan write write_file mkdir wait "
    "memory_search search_memory recall_memories memory_recall recall memory_list memory_change "
    "mind_note mood_note bond_note bond_fix bond_list now_doing diary name_map who_i_am my_views voice_reply map_button desk "
    "send_card reminder say_to_him ask_him my_settings plan_next tidy pet_bubble".split())
READS = frozenset("read read_file read_image grep edit edit_file apply_patch patch".split())  # 在她自己的工作資料夾裡就不算
_PATHS = ("path", "file", "file_path", "filepath", "filename", "directory", "dir", "target")
LOG_KINDS_OUTSIDE = ("read", "feed", "all", "")  # my_log 這幾種會帶到她讀過的網頁

# 指令列：每一段的第一個字都要在這裡面，才算只列名字
_NAMES_ONLY = frozenset(
    "get-childitem gci ls dir tree get-item gi test-path resolve-path join-path split-path get-location gl pwd set-location sl cd "
    "get-date date select-object select where-object where ? foreach-object % foreach sort-object sort measure-object measure "
    "format-table ft format-list fl format-wide write-output write-host echo out-string out-null out-host if else elseif try catch "
    "finally return exit true false".split())
_CALLS = frozenset("getfolderpath tostring contains startswith endswith tolower toupper replace trim split".split())


def _names_only(command) -> bool:
    text = str(command or "")
    if not text.strip() or "$(" in re.sub(r"'[^'\n]*'", "", text) or "`" in text:
        return False
    text = re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", " Q ", text).replace("2>&1", " ")
    if any(m.lower() not in _NAMES_ONLY for m in re.findall(r"(?<![\w\-.\\/:])[A-Za-z]+-[A-Za-z]+\b", text)):
        return False
    if any(m.lower() != "[environment]::getfolderpath" and m.lower() != "[system.environment]::getfolderpath"
           for m in re.findall(r"\S*::\w*", text.replace("(", " "))):
        return False
    if re.search(r"(?<!&)&(?!&)|(?:^|[;|\n{(])\s*\.\s|<", text):
        return False  # 呼叫別的程式（& 'x.exe'、. script）、從檔案讀進來
    if any(m.lower() not in _CALLS for m in re.findall(r"(?:\.|::)\s*(\w+)\s*\(", text)):
        return False
    for part in re.split(r"[;|&\n{}()]+", text):
        part = part.strip()
        while (left := re.match(r"(?:\$[\w:.]+|\w+)\s*\+?=\s*", part)):
            part = part[left.end():].strip()
        if not part or part == "@" or re.match(r"[$\-,\[\d@]|Q\b", part):
            continue
        if part.split()[0].lower() not in _NAMES_ONLY:
            return False
    return True


def _inside(path, workspace) -> bool:
    text = os.path.expandvars(os.path.expanduser(str(path or "").strip().strip("\"'")))
    if not text or not workspace:
        return False
    try:
        real = os.path.normcase(os.path.realpath(os.path.join(str(workspace), text)))
        home = os.path.normcase(os.path.realpath(str(workspace)))
    except (OSError, ValueError):
        return False
    return real == home or real.startswith(home.rstrip("\\/") + os.sep)


def reads_outside(tool, args=None, workspace="") -> bool:
    """這次呼叫會不會帶進外面的內容。不確定就回 True。"""
    args = args if isinstance(args, dict) else {}
    name = str(tool or "").strip()
    server = _PREFIX.match(name)
    if name.lower() == "mcp__windows__process":
        return False  # 只列執行檔的名字，或結束一個程式
    if server and server[1].lower() not in OWN_SERVERS:
        return True
    name = _PREFIX.sub("", name).lower()
    if name in QUIET:
        return False
    if name == "my_log":
        return str(args.get("kind") or "").strip().lower() in LOG_KINDS_OUTSIDE
    if name in READS:
        paths = [args[k] for k in _PATHS if isinstance(args.get(k), str) and args[k].strip()]
        return not paths or not all(_inside(p, workspace) for p in paths)
    if name in SHELLS:
        return not _names_only(next((args[k] for k in ("command", "cmd", "script") if isinstance(args.get(k), str)), ""))
    return True

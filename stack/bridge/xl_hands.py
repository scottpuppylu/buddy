"""她動他東西的手：搬移、改檔、關程式、安裝、改設定、git、傳訊息。丟檔案另有 xl_trash。

他有沒有叫她做，由她讀他這一則的原文判斷，把他那句原話放在 he_said。這裡和 xl_trash 同一套，只查事實：那句話真的在他這一則
自己打的字裡、她要動的東西他真的講到（或在他同意的清單裡）、是正在跑的這一輪、之前沒看過外面的內容。查不過不是回絕他，
是請她列〔待確認動作〕讓他按一次。

- 搬移、修改由這支程式做：她的指令列在引擎沙盒裡，寫不進他的檔。搬移不蓋掉別的檔；改檔先把舊的複製到 dsh-undo 再換上。
- 其他的程式做不了，查過了就記下來（xl_hands_ok），她再用桌面工具動手。結束程式、改登錄檔兩支工具看得出動的是什麼，
  沒記下來的由 xl_shot 擋住；滑鼠鍵盤點下去的每一下看不出在做什麼，不在那裡猜。
- 先記下來、後來才讀網頁或檔案的，照樣算數：要動的東西在讀之前就定了，讀到的字換不掉它。
  原則同 xl_outside（camel-prompt-injection，Apache-2.0：先照使用者的話決定要做什麼，再去碰外面的資料）。
"""
from __future__ import annotations

import filecmp
import logging
import os
import re
import shutil
import time
from pathlib import Path

import guard_events
import line_authz
import xl_round
import xl_trash

LOG = logging.getLogger("xl_hands")
TOOL = "hands"
MOVE, EDIT, CLOSE, SETTING, SEND = "搬移", "修改", "關程式", "改設定", "傳訊息"
DOES = (MOVE, EDIT, CLOSE, "安裝", SETTING, "git", SEND)
FILES = (MOVE, EDIT)
FAR_MOST = 300 * 1024 * 1024  # 搬到別的磁碟要整份複製，引擎等一次工具最多 15 秒；更大的請他自己搬
SPEC = {
    "name": TOOL,
    "description": ("動他的東西之前先叫這個（丟檔案用 trash；我自己工作資料夾裡的不用）。先讀他這一則是不是真的在叫我現在做這件事："
                    "是，就在 he_said 照抄他那句原話。他只是在問、在抱怨、在講自己做的或別人、網頁說的，或說晚點、先別弄，都不是，不要叫。"
                    "搬移和修改它會直接幫我做好，修改之前它先留一份舊的（我自己工作資料夾裡的檔，我一動手程式也會先留），不用自己備份；其他的它說可以，我才用桌面工具動手。"
                    "要看網頁、信件、他的檔案內容才能做的，先叫這個、再去看。結果照它回的說。"),
    "inputSchema": {"type": "object", "properties": {
        "do": {"type": "string", "enum": list(DOES), "description": "搬移包括改名；修改包括蓋掉、存成他資料夾裡的新檔"},
        "what": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": xl_trash.MAX_PATHS,
                 "description": "搬移、修改：檔案的完整路徑。其他的：哪個程式、設定、專案或收件人，照抄他話裡的那幾個字，補充寫在後面的括號裡，像 記事本（notepad.exe）、深色模式（系統和應用程式）"},
        "to": {"type": "string", "description": "搬移：搬到哪，新的完整路徑（改名就換檔名）"},
        "new": {"type": "string", "description": "修改：我改好的那份的完整路徑，要在我的工作資料夾裡。還沒改好就先不填，它會先告訴我能不能改"},
        "he_said": {"type": "string", "description": "他這一則裡叫我做這件事的那句原話，一個字都不改"}},
        "required": ["do", "what"], "additionalProperties": False},
}


# ---------- 這一輪他同意過什麼（xl_shot 在另一個行程讀） ----------
def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_hands_ok (rid TEXT NOT NULL, do TEXT NOT NULL, what TEXT NOT NULL, at REAL NOT NULL)")


def _remember(db, rid, do, what):
    init(db)
    with db:
        db.execute("DELETE FROM xl_hands_ok WHERE at<?", (time.time() - xl_trash.HOLD_SECONDS,))
        db.execute("INSERT INTO xl_hands_ok VALUES (?, ?, ?, ?)", (str(rid), do, what, time.time()))


def remembered(db, rid, do):
    """這一輪（同一則重跑也算）查過可以的 do 有哪些東西。"""
    try:
        rows = db.execute("SELECT rid, what FROM xl_hands_ok WHERE do=? AND at>?", (do, time.time() - xl_trash.HOLD_SECONDS)).fetchall()
    except Exception:  # noqa: BLE001 - 還沒有這張表：這一輪沒查過
        return []
    return [what for first, what in rows if xl_round.same_round(rid, first) or xl_round.same_round(first, rid)]


# ---------- 他講到的是不是這一個（程式、設定、收件人；檔案用 xl_trash.named） ----------
_AFTER = re.compile(r"[（(：:].*$", re.S)


def _core(what):
    """「記事本（notepad.exe）」→「記事本」；「chrome.exe」→「chrome」。"""
    return re.sub(r"\.exe$", "", _AFTER.sub("", what).strip(), flags=re.I) if "://" not in what else what.strip()


def _in(text, what, spans=None):
    """他的話裡有沒有這個名字。一個字的（他、它、我）到處都有，不算講到。空白、寬窄、大小寫不計。"""
    core = _core(what)
    if len(re.sub(r"\W", "", core)) < 2:
        return False
    found = xl_trash.quoted_at(text, core)
    return any(a <= start and end <= b for start, end in found for a, b in spans) if spans is not None else bool(found)


def _agreed_thing(db, owner, do, what, turn):
    scope, why = xl_trash.his_turn(db, owner, turn)
    if scope is None or scope == "off":
        return why
    if any(line_authz.kind_of(verb) == do and _in(target, what) for verb, target in scope.get("items") or ()):
        return ""
    text, spans, why = xl_trash.his_word(scope, turn)
    if why:
        return why
    if any(line_authz.kind_of(verb) == do and _in(target, what) for verb, target in scope.get("offer") or ()):
        return xl_trash.use_list(db, scope)
    return "" if _in(text, what, spans) else "name"


# ---------- 搬移、改檔 ----------
def _size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    return sum(os.path.getsize(os.path.join(root, name)) for root, _, names in os.walk(path) for name in names)


def _target(real, to, workspace):
    """搬到哪：給的是現成的資料夾就放進去。回 (照寫的, 真實路徑, 不行的原因)。"""
    given, dest = xl_trash.real_path(to)
    if not given:
        return "", "", "to 要給完整路徑，像 D:\\資料夾\\檔名"
    same = os.path.normcase(dest) == os.path.normcase(real)
    if os.path.isdir(dest) and not same:
        given, dest = os.path.join(given, os.path.basename(real)), os.path.join(os.path.realpath(dest), os.path.basename(real))
    if why := xl_trash.refused(dest, workspace):
        return given, dest, f"{why}，不能放那裡"
    if not os.path.isdir(os.path.dirname(dest)):
        return given, dest, "那個資料夾不存在"
    if os.path.lexists(dest) and not same:  # 只改大小寫的改名不算撞名
        return given, dest, "那裡已經有同名的，搬過去會蓋掉它"
    if xl_trash.inside(os.path.normcase(dest), os.path.normcase(real)) and not same:
        return given, dest, "不能搬進它自己裡面"
    return given, dest, ""


def _move(given, real, given_to, dest):
    if os.path.splitdrive(real)[0].casefold() != os.path.splitdrive(dest)[0].casefold() and _size(real) > FAR_MOST:
        return f"沒有搬：{given}（要搬到別的磁碟、檔案太大，這個工具來不及，請他自己搬）", False
    shutil.move(real, dest)
    if os.path.lexists(dest) and (os.path.normcase(dest) == os.path.normcase(real) or not os.path.lexists(real)):
        return f"搬好了：{given} → {given_to}", True
    return f"不確定：{given} 搬到 {given_to} 沒有全部成功，兩邊都去看一下", False


def _backup(real):
    """舊的先複製到 dsh-undo\\<時間>\\，照原本的路徑放（line_authz.clean_undo 照時間清）。回備份在哪。"""
    drive, rest = os.path.splitdrive(real)
    kept = Path(line_authz.UNDO_DIR) / time.strftime("%Y%m%d-%H%M%S") / drive.strip(":\\/").replace("\\", "_") / rest.strip("\\/")
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(real, kept)
    if not filecmp.cmp(real, kept, shallow=False):
        raise OSError("backup differs")
    return kept


def _edit(given, real, new, workspace):
    _, mine = xl_trash.real_path(new)
    if not mine or not xl_trash.inside(os.path.normcase(os.path.realpath(mine)), xl_trash.key(workspace)) or not os.path.isfile(mine):
        return f"還沒改：{given}（new 要是我工作資料夾 {workspace} 裡改好的那份檔案）", False
    kept = _backup(real) if os.path.lexists(real) else None
    part = f"{real}.{os.getpid()}.part"
    try:
        shutil.copyfile(mine, part)
        os.replace(part, real)
    finally:
        if os.path.lexists(part):
            os.remove(part)
    if not filecmp.cmp(mine, real, shallow=False):
        return f"不確定：{given} 寫進去的和我改好的不一樣，去看一下" + (f"（舊的在 {kept}）" if kept else ""), False
    return (f"改好了：{given}（舊的備份在 {kept}）" if kept else f"存好了：{given}（新的檔案）"), True


def _agreed_file(db, owner, do, path, turn, new=False):
    """他同意動這個檔嗎；原因代號同 xl_trash.agreed。new：她要在他的資料夾裡放一個新的，檔名是她取的，他講到那個資料夾就算。"""
    why = "idle" if turn["role"] == "idle" else xl_trash.agreed(
        db, owner, path, turn, lambda verb: line_authz.kind_of(verb) == do)
    if why != "name" or not new:
        return why
    scope, _ = xl_trash.his_turn(db, owner, turn)
    text, spans, why = xl_trash.his_word(scope, turn)
    folder = os.path.basename(os.path.dirname(path[0]))
    names = next((g for g in line_authz.PLACES if folder.casefold() in [w.casefold() for w in g]), (folder,))
    return why or ("" if any(_in(text, name, spans) for name in names) else "folder")


def _file(db, owner, do, text, args, turn, workspace):
    """搬或改一個檔。回 (跟她說的一行, 有沒有成)。"""
    act = "搬" if do == MOVE else "改"
    given, real = xl_trash.real_path(text)
    if not given:
        return f"沒有{act}：{text}（要給完整路徑，像 D:\\資料夾\\檔名）", False
    if why := xl_trash.refused(real, workspace) or xl_trash.refused(os.path.realpath(real), workspace):
        guard_events.note("HANDS_PROTECTED", do, "block", "mylog.hands")
        return f"沒有{act}：{given}（{why}，這個工具不動）", False
    there = os.path.lexists(real)
    if not there and (do == MOVE or not os.path.isdir(os.path.dirname(real))):
        return f"沒有{act}：{given}（那裡沒有這個東西）", False
    if there and (xl_trash.is_link(real) or (do == EDIT and not os.path.isfile(real))):
        return f"沒有{act}：{given}（這是{'連到別處的連結' if xl_trash.is_link(real) else '資料夾'}，這個工具不收）", False
    home, new = xl_trash.key(workspace), not there
    ask_for, ask_real = given, real  # 要他同意的是哪一個：我自己的東西搬去他那邊，看的是放去哪
    if do == MOVE:
        given_to, dest, why = _target(real, args.get("to"), workspace)
        if why:
            return f"沒有搬：{given}（{why}）", False
        if xl_trash.inside(os.path.normcase(real), home):
            ask_for, ask_real, new = given_to, dest, True
    if not xl_trash.inside(os.path.normcase(ask_real), home) \
            and not (turn["rid"] and os.path.normcase(ask_real) in remembered(db, turn["rid"], do)):
        if why := _agreed_file(db, owner, do, (ask_for, ask_real), turn, new):
            return _no(do, why, ask_for, f"沒有{act}：{ask_for}", act)
        _remember(db, turn["rid"], do, os.path.normcase(ask_real))
    if do == MOVE:
        return _move(given, real, given_to, dest)
    if not str(args.get("new") or "").strip():
        return f"可以改：{given}。改好的那份先存在我的工作資料夾，再叫一次，new 給它的完整路徑", True
    return _edit(given, real, args["new"], workspace)


def _no(do, why, given, head, act):
    guard_events.note("HANDS_ASK", why, "block", "mylog.hands")
    return f"{head}（{xl_trash.ask(why, given, do, act)}先不要用別的方法做）", False


def _thing(db, owner, do, what, turn):
    if do == SEND and line_authz.setting(db, owner, "authz_outbound") != "on":
        return f"可以：{do}｜{what}", True  # 他在設定頁關掉「往外傳也要明確說」
    why = "idle" if turn["role"] == "idle" else _agreed_thing(db, owner, do, what, turn)
    if why == "name":  # 名字是她換過說法的：告訴她照他的字再叫一次，不必為了寫法去問他
        guard_events.note("HANDS_ASK", why, "block", "mylog.hands")
        return (f"還不行：{do}｜{what}（他的話裡沒有「{_core(what)}」這幾個字。他講的就是這個，what 換成他用的字再叫一次；他沒講到是哪個，"
                f"就在回覆最後另起一行寫〔待確認動作〕{do}｜{what}，他按了再做。先不要用別的方法做）"), False
    if why:
        return _no(do, why, what, f"還不行：{do}｜{what}", "做")
    if do == CLOSE and not re.search(r"[A-Za-z]{2}", what):  # 只有中文名：等等關的時候認不出是哪個執行檔
        return f"他有叫我關{what}。what 後面用括號補上執行檔再叫一次（像 {what}（notepad.exe），看一下程式清單就知道），不用問他", False
    _remember(db, turn["rid"], do, what)
    return f"可以：{do}｜{what}。只做這一件，做完看一下真的成了再跟他說", True


def tool(db, owner, args, *, role="chat", workspace="", round_file="", model=""):
    """hands 工具。回 (文字, 是不是錯誤)。參數意思同 xl_trash.tool。"""
    args = args if isinstance(args, dict) else {}
    do, asked = args.get("do"), args.get("what")
    asked = [asked] if isinstance(asked, str) else asked
    if do not in DOES or not isinstance(asked, list) or not all(isinstance(x, str) and x.strip() for x in asked) or not asked:
        return f"do 要是 {'、'.join(DOES)} 其中一個，what 寫要動的是哪個。沒有動任何東西。", True
    if do == MOVE and (len(asked) > 1 and not os.path.isdir(xl_trash.real_path(args.get("to"))[1] or "?")):
        return "一次搬好幾個，to 要給一個現成的資料夾。沒有動任何東西。", True
    if do == EDIT and len(asked) > 1:
        return "修改一次一個檔。沒有動任何東西。", True
    turn = {"said": str(args.get("he_said") or ""), "rid": xl_round.rid_of(round_file), "model": model, "role": role,
            "outside": xl_round.saw_outside(round_file) if round_file else False}
    workspace, until, lines = workspace or line_authz.WORKSPACE, time.monotonic() + xl_trash.BUDGET, []
    for text in asked[:xl_trash.MAX_PATHS]:
        if time.monotonic() > until:
            lines.append((f"還沒動：{text}（這次時間不夠，再叫一次）", False))
            continue
        try:
            lines.append(_file(db, owner, do, text, args, turn, workspace) if do in FILES
                         else _thing(db, owner, do, text.strip()[:200], turn))
        except Exception as exc:  # noqa: BLE001 - 一個出錯，其他的結果還是要讓她知道
            LOG.warning("hands failed (%s)", type(exc).__name__)
            lines.append((f"沒有成：{text}（Windows 不讓動，可能正開著或沒有權限：{type(exc).__name__}），去看一下還在不在原處", False))
    if len(asked) > xl_trash.MAX_PATHS:
        lines.append((f"後面 {len(asked) - xl_trash.MAX_PATHS} 個還沒動，再叫一次。", False))
    return "\n".join(line for line, _ in lines), not all(ok for _, ok in lines)


# ---------- 桌面工具裡看得出動的是什麼的兩支（xl_shot 每次轉給 windows-mcp 前問） ----------
def stops(db, owner, name, args, rid):
    """結束程式、改登錄檔：這一輪 hands 查過可以的才放。回要跟她說的話；可以就回 ""。讀不到帳就請她先叫 hands。"""
    args = args if isinstance(args, dict) else {}
    mode = str(args.get("mode") or "").lower()
    if not ((name == "Process" and mode == "kill") or (name == "Registry" and mode in ("set", "delete"))):
        return ""
    if name == "Process" and _ours(_pids(args)):
        return "沒有關：那是我自己在跑的程式，關掉我就不見了。"
    if db is not None and line_authz.setting(db, owner, "authz_gate") == "off":
        return ""
    do = CLOSE if name == "Process" else SETTING
    known = remembered(db, rid, do) if db is not None and rid else []
    if name == "Registry" and known:
        return ""
    if name == "Process":
        names = {_stem(exe) for _, exe in _pids(args)} or {_stem(args.get("name"))}
        if known and names and all(any(n and n in what.casefold() for what in known) for n in names):
            return ""
    return (f"這次沒有做：要先叫 hands，do 寫「{do}」" + ("，what 寫他講的程式名、後面括號寫執行檔" if do == CLOSE else "") +
            "，he_said 照抄他叫我做的那句；它說可以再來。他沒有叫我做就不要動。")


def _stem(exe):
    return re.sub(r"\.exe$", "", str(exe or "").strip().casefold())


def _table():
    import line_gpu_guard  # noqa: PLC0415 - 行程清單現成的讀法
    return line_gpu_guard.WindowsProbes().processes() or {}


def _pids(args):
    """這次要結束的是哪幾個：[(pid, 執行檔名)]。"""
    table = _table()
    try:
        pid = int(args.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    if pid:
        return [(pid, table[pid][1])] if pid in table else []
    want = _stem(args.get("name"))
    return [(p, exe) for p, (_, exe) in table.items() if want and _stem(exe) == want]


def _path_of(pid):
    import ctypes  # noqa: PLC0415
    import line_pet_presence  # noqa: PLC0415
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype, kernel32.CloseHandle.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
    kernel32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_void_p]
    return line_pet_presence.process_path(kernel32, pid)


def _ours(found):
    """裡面有沒有她自己在跑的程式：正在用的這支和開它的那幾層、執行檔在她的系統資料夾裡的，或那裡的 venv 開出來的（上一層同名）。"""
    if not found:
        return False
    table, root, mine, pid = _table(), xl_trash.key(line_authz.ROOT), set(), os.getpid()
    while pid in table and pid not in mine:
        mine.add(pid)
        pid = table[pid][0]
    for pid, exe in found:
        parent = table.get(pid, (0, ""))[0]
        near = (pid, *([parent] if table.get(parent, (0, ""))[1] == exe else []))
        if pid in mine or any(p and xl_trash.inside(os.path.normcase(p), root) for p in map(_path_of, near)):
            return True
    return False

"""大腦（dsh_service 的 main／backup）要不要給子代理工具；快取留多久、讀檔一次看多少也放這裡。

dsh_service 是另一個行程，看不到 bridge 的 sqlite，所以這個設定只存一個小檔：
runtime/dsh-onebrain/options.json（環境變數 DSH_LINE_OB_OPTIONS 可以換，和 dsh_service 同一個名字）。
設定頁讀寫的就是這個檔，dsh_service 每輪建 patch 時讀同一個檔（dsh_service.ob_subagents_on），
所以頁面上看到的就是大腦實際用的。讀不到、值不對一律用預設（不給）。

生效：下一輪。dsh_service 每輪 ensure() 重算 patch，patch 變了就自己重開那個 profile 的 runtime 一次
（log「settings changed, starting again」），會話照常接著（_run_resuming），只是那一輪快取重建。
不重啟 dsh_service、不動 profiles.json。

大腦的工作資料夾（ob_workdir）也存在這個檔。值是 workspace（預設，她自己的工作區）、home（你的使用者
資料夾），或一個本機資料夾的完整路徑。只能是本機路徑；不准是 runtime\\phone（金鑰）、大腦自己的
狀態資料夾（記憶）、系統資料夾（Windows、Program Files、ProgramData、整個 Users、磁碟根目錄），
包含這些資料夾的上層也不行。dsh_service 每輪 ensure() 用同一組檢查（workdir_resolve）重算，工作資料夾變了
patch 的 workspaceRoot 跟著變，runtime 自己重開一次（下一輪生效）。檢查不過一律退回預設工作區、記 log。
這支只用標準庫：dsh_service（另一個 venv）也 import 它，檢查只有一份。
"""
from __future__ import annotations

import json
import ntpath
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SETTINGS = {
    "ob_subagents": ("給她子代理（分身）工具", ("off", "on"), "off"),
    # 這兩個也要在引擎那邊生效，所以放同一個檔
    "ob_cache_ttl": ("聊過的內容在供應商那邊留多久", ("5m", "1h"), "1h"),
    "ob_read_kb": ("讀檔案一次最多看多少（KB）", ("24", "36", "50"), "24"),
    # 她上網搜尋（webread 的 search；dsh_service.webread_rows 帶進去）
    "search_primary": ("上網搜尋主要用哪一個", ("claude", "deepseek"), "claude"),
    "search_backup": ("主要的搜尋用不了時換另一家", ("off", "on"), "on"),
    "search_uses": ("Claude 搜尋一次最多搜幾次", ("1", "3", "8"), "1"),
    "search_results": ("搜尋一次給她看幾筆", ("5", "8", "10"), "8"),
}
WORDS = {"on": "開", "off": "關", "5m": "五分鐘", "1h": "一小時", "claude": "Claude 官方搜尋", "deepseek": "DeepSeek 搜尋"}
HINTS = {
    "ob_cache_ttl": "隔一陣子才回她時，前面聊過的不用整段重算。一小時：存的時候貴一點（輸入價兩倍），一小時內接著聊就便宜；"
                    "五分鐘：存的時候便宜，隔超過五分鐘就整段重算。只有 Claude 有差。改了下一輪生效",
    "ob_read_kb": "檔案太長時先看前面這麼多，她會知道看到第幾行、怎麼接著往下看。調大一次看比較多，但一段對話會比較快滿",
}
HINTS |= {
    "search_primary": "兩家她答對的題數差不多。DeepSeek 搜尋不到 1 秒、一次 US$0.00075。Claude 官方搜尋比較常直接看到答案，一次大約 US$0.012、要 5～8 秒。都算進本月花費。改了下一輪生效",
    "search_backup": "主要那家出錯，或本月花費到上限時，改用另一家，她會知道這次用的是備援。關掉就直接跟她說現在搜不了",
    "search_uses": "這是上限，實際搜幾次由搜尋的模型看結果決定。試過最多 8 次，9 題都只搜 1 次、結果一樣；她覺得不夠會自己換關鍵字再搜",
    "search_results": "多幾筆比較不會漏，但對話比較快滿。沒列出來的會跟她說還有幾筆",
    "ob_subagents": "開了她可以開分身平行做事，但每輪都會多帶一段協作提醒（約 1.5k token）；"
                    "目前沒有功能靠分身（深查的協定寫明不用分身）。改了下一輪生效",
}
OFF_REASONS = {
    "ob_subagents": "拿掉以後快取讀得少，每輪省約 1.5k token；沒有功能需要它",
}


# 工作資料夾（不是開關，另外放；設定頁畫成三選一＋自訂路徑）
PATHS = {
    "ob_workdir": ("大腦的工作資料夾", ("workspace", "home", "本機資料夾路徑"), "workspace"),
}
PATH_HINTS = {  # 這支只用標準庫
    "ob_workdir": "她用電腦做事時一開始站在哪個資料夾（指令、相對路徑都從這裡算）。只能選本機資料夾；"
                  "金鑰、系統資料夾不能選。改了下一輪生效，大腦會自己重開一次",
}
PATH_REASONS = {
    "ob_workdir": "預設用她自己的工作區（runtime\\dsh-onebrain\\main\\profiles\\main\\workspace）：原本就是這樣，"
                  "她做事一開始不會站在你的檔案裡，要動你的檔案得寫完整路徑；要她直接在某個資料夾做事再改",
}
WORKDIR_WORDS = {"workspace": "她自己的工作區", "home": "你的使用者資料夾"}


def options_file() -> Path:
    default = ROOT / "runtime" / "dsh-onebrain" / "options.json"
    folder = os.environ.get("DSH_LINE_OB_ROOT", "").strip()
    if folder:
        default = Path(folder) / "options.json"
    return Path(os.environ.get("DSH_LINE_OB_OPTIONS", "").strip() or default)


def _read() -> dict:
    try:
        data = json.loads(options_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _norm(path) -> str:
    return os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")


def _inside(child, parent) -> bool:
    """child 等於 parent、或在 parent 裡面（Windows 不分大小寫）。"""
    a, b = _norm(child), _norm(parent)
    return bool(b) and (a == b or a.startswith(b + os.sep))


def ob_root() -> Path:
    folder = os.environ.get("DSH_LINE_OB_ROOT", "").strip()
    return Path(folder) if folder else ROOT / "runtime" / "dsh-onebrain"


def forbidden_dirs(extra=()) -> list:
    """(資料夾, 理由, 連裡面也不行)。連裡面也不行＝系統、金鑰、大腦狀態；
    整個 Users 只擋它本身和上層（每個人自己的使用者資料夾可以選）。"""
    env = os.environ
    out = [(ROOT / "runtime" / "phone", "金鑰和連線設定", True),
           (ob_root(), "大腦自己的記憶和狀態", True)]
    out += [(Path(p), "大腦別組設定的資料", True) for p in extra or () if p]
    for name in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
        if env.get(name):
            out.append((Path(env[name]), "系統資料夾", True))
    drive = env.get("SystemDrive") or "C:"
    out += [(Path(drive + "\\Windows"), "系統資料夾", True), (Path(drive + "\\Program Files"), "系統資料夾", True),
            (Path(drive + "\\Program Files (x86)"), "系統資料夾", True), (Path(drive + "\\ProgramData"), "系統資料夾", True),
            (Path(drive + "\\Users"), "所有使用者的上層資料夾", False)]
    return out


def _remote_drive(path: Path) -> bool:
    """對應到網路磁碟機的代號（Z: 之類）也算網路路徑。不是 Windows 或查不到就當本機。"""
    drive = ntpath.splitdrive(str(path))[0]
    if os.name != "nt" or len(drive) != 2:
        return False
    try:
        import ctypes  # noqa: PLC0415
        return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4  # DRIVE_REMOTE
    except Exception:  # noqa: BLE001
        return False


def workdir_check(raw, *, extra=()):
    """一個資料夾路徑能不能當工作資料夾。回 (完整路徑, "") 或 (None, 白話理由)。"""
    text = str(raw or "").strip().strip('"')
    if not text:
        return None, "沒有填路徑。"
    if text.startswith(("\\\\", "//")):
        return None, "只能是這台電腦上的資料夾，不能是網路路徑。"
    path = Path(os.path.expandvars(os.path.expanduser(text)))
    if not path.is_absolute() or not ntpath.splitdrive(str(path))[0] and os.name == "nt":
        return None, "要填完整路徑（例如 D:\\工作\\{her}）。"  # 這支只用標準庫，名字由設定頁那邊填
    try:
        path = path.resolve()
    except (OSError, RuntimeError):
        return None, "這個路徑讀不到。"
    if str(path).startswith(("\\\\", "//")) or _remote_drive(path):
        return None, "只能是這台電腦上的資料夾，不能是網路路徑。"
    if path.parent == path:
        return None, "不能選整個磁碟，請選裡面的一個資料夾。"
    for folder, why, deep in forbidden_dirs(extra):
        try:
            folder = folder.resolve()
        except (OSError, RuntimeError):
            pass
        if _inside(folder, path) or (deep and _inside(path, folder)):
            return None, f"不能選這裡：會碰到{why}（{folder}）。"
    if not path.is_dir():
        return None, "找不到這個資料夾（要先建好）。"
    return path, ""


def workdir_value() -> str:
    value = _read().get("ob_workdir", PATHS["ob_workdir"][2])
    return str(value).strip() if isinstance(value, str) and str(value).strip() else PATHS["ob_workdir"][2]


def workdir_resolve(value=None, *, extra=()):
    """設定值 → (實際的工作資料夾或 None＝預設工作區, 退回預設的理由)。dsh_service 每輪用這個。"""
    value = workdir_value() if value is None else str(value or "").strip()
    if value in ("", "workspace"):
        return None, ""
    path, problem = workdir_check(str(Path.home()) if value == "home" else value, extra=extra)
    return path, problem


def set_workdir(value) -> str:
    value = "" if value is None else str(value).strip().strip('"')
    if value not in ("workspace", "home"):
        path, problem = workdir_check(value)
        if path is None:
            return problem + "工作資料夾沒有改。"
        value = str(path)
    else:
        _path, problem = workdir_resolve(value)
        if problem:
            return problem + "工作資料夾沒有改。"
    saved = _write("ob_workdir", value)
    if saved:
        return saved
    return f"大腦的工作資料夾：{WORKDIR_WORDS.get(value, value)}（下一輪生效）。"


def _write(name, value, drop=()) -> str:
    """drop＝順便刪掉的舊鍵（改了名字的設定）。"""
    data = {key: item for key, item in _read().items() if key not in drop}
    data[name] = value
    path = options_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    except OSError as exc:
        return f"沒有存成功（{type(exc).__name__}），大腦照原本的設定。"
    return ""


def workdir_state() -> dict:
    value = workdir_value()
    path, problem = workdir_resolve(value)
    default = ob_root() / "main" / "profiles" / "main" / "workspace"
    return {"value": value, "label": PATHS["ob_workdir"][0], "hint": PATH_HINTS["ob_workdir"],
            "reason": PATH_REASONS["ob_workdir"], "choices": list(PATHS["ob_workdir"][1][:2]),
            "words": dict(WORKDIR_WORDS), "effective": str(path or default), "problem": problem}


def setting(db=None, sender=None, name="ob_subagents"):
    """db／sender 只是為了跟其他設定模組同一個樣子；值在 options.json（全服務一份）。"""
    spec = SETTINGS[name]
    value = str(_read().get(name, spec[2]))
    return value if value in spec[1] else spec[2]


def set_option(db, sender, name, value):
    if name in PATHS:
        return set_workdir(value)
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip().strip('"')
    value = {"True": "on", "true": "on", "False": "off", "false": "off"}.get(value, value)
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    saved = _write(name, value)
    if saved:
        return saved
    label = SETTINGS[name][0]
    return f"{label}：{WORDS.get(value, value)}（下一輪生效）。"


def panel_state(db=None, sender=None):
    return {name: setting(db, sender, name) for name in SETTINGS} | {
        "labels": {name: spec[0] for name, spec in SETTINGS.items()},
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items()},
        "words": dict(WORDS), "hints": dict(HINTS), "off_reasons": dict(OFF_REASONS), "workdir": workdir_state()}

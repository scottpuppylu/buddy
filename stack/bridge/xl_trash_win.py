"""把一個檔案或資料夾丟進 Windows 資源回收筒；進不了就中止、東西留在原處，螢幕上不會出現任何視窗。

抄誰：https://github.com/arsenetar/send2trash（a0b1625，BSD-3-Clause，見 stack/third_party/NOTICES.md）的
send2trash/win/modern.py 和 IFileOperationProgressSink.py：IFileOperation＋進度回呼，回呼說「這個會永久刪除」就中止。
原本靠 pywin32，這裡換成標準庫的 ctypes（mylog_mcp 用 python -I 跑，沒有裝 pywin32）。
自己加的兩件事：
- 回收筒寫不進去（例如在引擎沙盒裡）：動手前先試寫一次。
- 比回收筒上限還大的檔：加 FOF_WANTNUKEWARNING，Windows 就會先跳視窗問。那個視窗「不出視窗」的旗標壓不住，
  所以真正動手的是另一個行程，放在看不見的獨立桌面上；那裡一有視窗冒出來就收掉它＝中止，檔案還在。

recycle(path) 給 xl_trash 用；python -I -X utf8 xl_trash_win.py <絕對路徑> 是那個動手的行程，結果用結束代碼交回來。
"""
import ctypes
import os
import subprocess
import sys
import time
import uuid
from ctypes import POINTER, WINFUNCTYPE, byref, c_long, c_uint, c_void_p, c_wchar_p, wintypes

HRESULT = c_long
E_FAIL, E_NOINTERFACE = -2147467259, -2147467262
CLSID_FILE_OPERATION = "3AD05575-8857-4850-9277-11B85BDB8E09"
IID_FILE_OPERATION = "947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8"
IID_SHELL_ITEM = "43826D1E-E718-42EE-BC55-A1E261C37BFE"
IID_SINK = "04B0F1A7-9490-44BC-96E1-4296A31252E2"
IID_UNKNOWN = "00000000-0000-0000-C000-000000000046"
# FOF_SILENT｜FOF_NOCONFIRMATION｜FOF_ALLOWUNDO｜FOF_NOCONFIRMMKDIR｜FOF_NOERRORUI｜FOF_WANTNUKEWARNING、
# FOFX_RECYCLEONDELETE｜FOFX_EARLYFAILURE｜FOFX_ADDUNDORECORD
FLAGS = 0x4 | 0x10 | 0x40 | 0x200 | 0x400 | 0x4000 | 0x80000 | 0x100000 | 0x20000000
# 動手的行程的結束代碼（其他非 0 的＝Windows 的錯誤碼）
BIN_BLOCKED, WOULD_NUKE, STOPPED = 0x20000001, 0x20000002, 0x20000003
WHY = {BIN_BLOCKED: "資源回收筒現在寫不進去", WOULD_NUKE: "這個進不了資源回收筒（可能太大，或那個磁碟沒有回收筒），再刪就是永久刪除",
       STOPPED: "Windows 中途停下來了"}
TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80


def _guid(text):
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _call(this, index, *args):
    """叫 COM 物件的第 index 個方法。args＝(型別, 值)…"""
    table = ctypes.cast(this, POINTER(POINTER(c_void_p))).contents
    return WINFUNCTYPE(HRESULT, c_void_p, *(kind for kind, _ in args))(table[index])(this, *(value for _, value in args))


class Sink:
    """IFileOperationProgressSink：每一個要刪之前 Windows 會來問，不是進回收筒的一律說不行。"""

    def __init__(self):
        self.nuke = False
        known = {uuid.UUID(IID_SINK).bytes_le, uuid.UUID(IID_UNKNOWN).bytes_le}

        def query(this, iid, out):
            found = ctypes.string_at(iid, 16) in known
            out[0] = this if found else None
            return 0 if found else E_NOINTERFACE

        def before_delete(_this, flags, _item):
            if flags & TSF_DELETE_RECYCLE_IF_POSSIBLE:
                return 0
            self.nuke = True
            return E_FAIL
        p, u, s = c_void_p, c_uint, c_wchar_p
        spec = [((p, POINTER(p)), query), ((), None), ((), None),  # QueryInterface、AddRef、Release
                ((), None), ((HRESULT,), None),  # Start、Finish
                ((u, p, s), None), ((u, p, s, HRESULT, p), None),  # Rename 前、後
                ((u, p, p, s), None), ((u, p, p, s, HRESULT, p), None),  # Move
                ((u, p, p, s), None), ((u, p, p, s, HRESULT, p), None),  # Copy
                ((u, p), before_delete), ((u, p, HRESULT, p), None),  # Delete
                ((u, p, s), None), ((u, p, s, s, u, HRESULT, p), None),  # New
                ((u, u), None), ((), None), ((), None), ((), None)]  # UpdateProgress、計時器
        self._keep = [WINFUNCTYPE(HRESULT, p, *kinds)(todo or (lambda *_a: 0)) for kinds, todo in spec]
        self._keep[1] = self._keep[2] = WINFUNCTYPE(HRESULT, p)(lambda _this: 1)  # 這一份活到程式結束
        self._table = (p * len(self._keep))(*(ctypes.cast(f, p) for f in self._keep))
        self._object = (p * 1)(ctypes.addressof(self._table))
        self.pointer = c_void_p(ctypes.addressof(self._object))


def bin_folder(path):
    """這個檔所在磁碟、目前這個使用者的回收筒資料夾；沒有就回 None。"""
    root = os.path.join(os.path.splitdrive(path)[0] + os.sep, "$RECYCLE.BIN")
    try:
        folders = [e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return None
    for folder in folders:
        try:
            os.scandir(folder).close()  # 別人的打不開
            return folder
        except OSError:
            continue
    return None


def bin_writable(path):
    folder = bin_folder(path)
    if folder is None:
        return False
    probe = os.path.join(folder, f"xl-{os.getpid()}.tmp")
    try:
        with open(probe, "x"):
            pass
        os.remove(probe)
    except OSError:
        return False
    return True


def in_bin(path, since=0.0):
    """回收筒裡有沒有從 path 丟進來的東西（since 之後的）：看 $I 記錄檔寫的原位置，而且本體 $R 還在。"""
    folder = bin_folder(path)
    for entry in os.listdir(folder) if folder else ():
        if not entry.startswith("$I"):
            continue
        info = os.path.join(folder, entry)
        try:
            if os.stat(info).st_mtime < since:
                continue
            with open(info, "rb") as file:
                raw = file.read()
        except OSError:
            continue
        name = raw[24 if raw[:1] == b"\x01" else 28:].decode("utf-16-le", "ignore").split("\0")[0]  # 第 1 版沒有長度那 4 個位元組
        if name.casefold() == path.casefold() and os.path.lexists(os.path.join(folder, "$R" + entry[2:])):
            return True
    return False


def _work(path):
    """動手的行程：回結束代碼，0＝Windows 說做完了。"""
    if not bin_writable(path):
        return BIN_BLOCKED
    ole, shell = ctypes.WinDLL("ole32"), ctypes.WinDLL("shell32")
    ole.CoInitializeEx(None, 0x2 | 0x4)
    operation, item, sink, aborted = c_void_p(), c_void_p(), Sink(), c_long()
    code = ole.CoCreateInstance(_guid(CLSID_FILE_OPERATION), None, 1, _guid(IID_FILE_OPERATION), byref(operation))
    code = code or shell.SHCreateItemFromParsingName(c_wchar_p(path), None, _guid(IID_SHELL_ITEM), byref(item))
    code = code or _call(operation, 5, (c_uint, FLAGS))
    code = code or _call(operation, 18, (c_void_p, item), (c_void_p, sink.pointer))
    code = code or _call(operation, 21)
    if sink.nuke:
        return WOULD_NUKE
    if not code:
        _call(operation, 22, (POINTER(c_long), byref(aborted)))
    return code & 0xFFFFFFFF or (STOPPED if aborted.value else 0)


class _Startup(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR), ("title", wintypes.LPWSTR),
                *((name, wintypes.DWORD) for name in ("x", "y", "xs", "ys", "xc", "yc", "fill", "flags")),
                ("show", wintypes.WORD), ("cb2", wintypes.WORD), ("reserved2", c_void_p),
                ("stdin", wintypes.HANDLE), ("stdout", wintypes.HANDLE), ("stderr", wintypes.HANDLE)]


class _Process(ctypes.Structure):
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]


def on_hidden_desktop(argv, seconds, stop_on_window=True, security=None):
    """在看不見的獨立桌面上跑一支程式。回 (結束代碼, 跳過的視窗標題, 沒跑起來的原因)；停下來的沒有結束代碼（None）。
    security＝桌面的 SECURITY_ATTRIBUTES（評測要讓引擎沙盒裡的 shell 也開得起來才給；平常不給）。"""
    user, kernel = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.CreateDesktopW.argtypes = [c_wchar_p, c_void_p, c_void_p, wintypes.DWORD, wintypes.DWORD, c_void_p]
    seen_type = WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumDesktopWindows.argtypes = [wintypes.HANDLE, seen_type, wintypes.LPARAM]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.IsWindowVisible.argtypes, user.CloseDesktop.argtypes = [wintypes.HWND], [wintypes.HANDLE]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.GetExitCodeProcess.argtypes, kernel.CloseHandle.argtypes = [wintypes.HANDLE, c_void_p], [wintypes.HANDLE]
    name = f"xl-trash-{os.getpid()}-{time.monotonic_ns()}"
    desktop = user.CreateDesktopW(name, None, None, 0, 0x10000000, security)
    if not desktop:
        return None, [], "開不了背景桌面，所以沒有動手"
    windows = {}

    def seen(window, _param):
        if user.IsWindowVisible(window):
            title = ctypes.create_unicode_buffer(200)
            user.GetWindowTextW(window, title, 200)
            windows[window] = title.value
        return True
    look = seen_type(seen)
    try:
        start, made = _Startup(desktop="winsta0\\" + name), _Process()
        start.cb = ctypes.sizeof(start)
        if not kernel.CreateProcessW(None, ctypes.create_unicode_buffer(subprocess.list2cmdline(argv)), None, None, False,
                                     0x08000000, None, None, byref(start), byref(made)):
            return None, [], f"動手的程式開不起來（{ctypes.get_last_error()}）"
        try:
            until = time.monotonic() + seconds
            while kernel.WaitForSingleObject(made.process, 100):
                user.EnumDesktopWindows(desktop, look, 0)
                if (windows and stop_on_window) or time.monotonic() > until:
                    kernel.TerminateProcess(made.process, STOPPED)
                    kernel.WaitForSingleObject(made.process, 5000)
                    return None, list(windows.values()), ""
            code = wintypes.DWORD()
            kernel.GetExitCodeProcess(made.process, byref(code))
            return code.value, list(windows.values()), ""
        finally:
            kernel.CloseHandle(made.thread)
            kernel.CloseHandle(made.process)
    finally:
        user.CloseDesktop(desktop)


def recycle(path, seconds=10.0):
    """丟進回收筒。回 (錯誤說明, 有沒有逾時)；錯誤空的＝Windows 說做完了（在不在回收筒由呼叫的人用 in_bin 再看）。
    開不了看不見的桌面就不做，不退回會跳視窗的做法。"""
    # sys._base_executable：venv 的 python.exe 只是啟動器，會再開一個行程；要拿得到、收得掉真正動手的那一個
    code, windows, broken = on_hidden_desktop([getattr(sys, "_base_executable", None) or sys.executable, "-I", "-X", "utf8",
                                               os.path.abspath(__file__), path], seconds)
    if broken:
        return broken, False
    if code is None:
        return (WHY[WOULD_NUKE], False) if windows else ("Windows 太久沒有反應，先停下來了", True)
    if not code:
        return "", False
    return WHY.get(code) or f"Windows 不讓刪（0x{code:08X} {ctypes.FormatError(c_long(code).value).strip()}）", False


if __name__ == "__main__":
    os._exit(c_long(_work(sys.argv[1])).value)  # 結束代碼要有號的，不然 Windows 的錯誤碼會變成 1

"""bridge 自己的 Windows 優先順序。

為什麼：看門狗是工作排程器開的，排程工作預設優先順序 7＝BELOW_NORMAL，行程樹往下都繼承，所以 bridge 一直比一般程式低一級。
CPU 被別的程式占滿時，LINE／Discord 會十幾分鐘沒回應。bridge 平常幾乎不吃 CPU，高一級只是搶得到輪次，不會拖慢別人。
- 只有 Line.ps1 'Run' 設了 BRIDGE_PRIORITY=above_normal 才動作；測試、評測匯入 app 不受影響。
- ABOVE_NORMAL 不會傳給子行程（子行程回到 NORMAL），向量、語音這些吃重的子行程不會跟著變高。
抄誰：Win32 官方文件 https://learn.microsoft.com/windows/win32/procthread/scheduling-priorities 、
https://learn.microsoft.com/windows/win32/procthread/inheritance（繼承規則）、
https://learn.microsoft.com/windows/win32/taskschd/tasksettings-priority（排程工作預設 7）；psutil 的 nice() 同一支 API，不為此多裝套件。
"""
import os
import sys

CLASSES = {0x40: "idle", 0x4000: "below_normal", 0x20: "normal", 0x8000: "above_normal", 0x80: "high", 0x100: "realtime"}


def _kernel32():
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.GetPriorityClass.argtypes, k.GetPriorityClass.restype = [wintypes.HANDLE], wintypes.DWORD
    k.SetPriorityClass.argtypes, k.SetPriorityClass.restype = [wintypes.HANDLE, wintypes.DWORD], wintypes.BOOL
    return k


def current():
    k = _kernel32()
    return CLASSES.get(k.GetPriorityClass(k.GetCurrentProcess()), "unknown")


def apply():
    """照 BRIDGE_PRIORITY 設一次（讀完就拿掉，子行程不會再看到）。設不成照常啟動。"""
    want = os.environ.pop("BRIDGE_PRIORITY", "")
    if want != "above_normal" or sys.platform != "win32":
        return False
    try:
        k = _kernel32()
        return bool(k.SetPriorityClass(k.GetCurrentProcess(), 0x8000))
    except OSError:
        return False

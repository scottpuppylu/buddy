"""全域快捷鍵：bridge 程序裡一條背景執行緒 RegisterHotKey＋訊息迴圈，不開任何視窗、不搶前景。

- 預設 Ctrl+Alt+L（不撞 VS Code、瀏覽器、遊戲），設定頁可改（Ctrl／Alt／Shift／Win＋一個鍵）。改了就把舊的註銷、重新註冊。
- 被別的程式占走（RegisterHotKey 失敗）時記原因代碼，設定頁顯示「還沒註冊」。
"""
import ctypes
import ctypes.wintypes as wt
import logging
import os
import threading
import time

LOG = logging.getLogger("line_desk")
MODS = {"ctrl": 0x2, "control": 0x2, "alt": 0x1, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
NAMED = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "home": 0x24, "end": 0x23, "insert": 0x2D,
         "pause": 0x13, "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE,
         ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC}
HOTKEY_ID = 0x584C  # "XL"
RETRY_SEC = 300  # 被占用時多久再試一次（不要每輪都試、都記 log）


def parse(text):
    """'Ctrl+Shift+P' → (修飾鍵, 虛擬鍵碼)；看不懂或沒有修飾鍵回 None（單鍵會吃掉他平常打字）。"""
    parts = [p.strip().lower() for p in (text or "").replace("＋", "+").split("+") if p.strip()]
    if len(parts) < 2:
        return None
    mods = 0
    for part in parts[:-1]:
        if part not in MODS:
            return None
        mods |= MODS[part]
    key = parts[-1]
    if len(key) == 1 and key.isalnum() and key.isascii():
        vk = ord(key.upper())
    elif key in NAMED:
        vk = NAMED[key]
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x6F + int(key[1:])
    else:
        return None
    return mods, vk


def label(text):
    """設定頁顯示用：'ctrl+shift+p' → 'Ctrl+Shift+P'。"""
    parsed = parse(text)
    if not parsed:
        return ""
    return "+".join(p.strip().capitalize() if len(p.strip()) > 1 else p.strip().upper()
                    for p in text.replace("＋", "+").split("+"))


class Hotkey:
    """set(組合) 換鍵；on_press 在快捷鍵執行緒裡被呼叫（要自己轉回 asyncio 迴圈）。"""

    def __init__(self, on_press):
        self.on_press = on_press
        self.combo = None
        self.registered = ""
        self.thread = None
        self.thread_id = None
        self.ready = threading.Event()
        self.errors = {}
        self.tried = float("-inf")  # 還沒試過（monotonic 從開機算起，不能寫 0）

    def set(self, text):
        parsed = parse(text)
        if parsed == self.combo and (self.thread and self.thread.is_alive()):
            return bool(self.registered)
        if parsed == self.combo and time.monotonic() - self.tried < RETRY_SEC:
            return False  # 同一組剛失敗過：等一下再試
        self.stop()
        self.combo = parsed
        self.tried = time.monotonic()
        if not parsed or os.name != "nt":
            self._fail("bad-combo" if not parsed else "not-windows")
            return False
        self.ready.clear()
        self.thread = threading.Thread(target=self._run, args=(parsed, label(text)), name="xl-hotkey", daemon=True)
        self.thread.start()
        self.ready.wait(3)
        return bool(self.registered)

    def stop(self):
        if self.thread and self.thread.is_alive() and self.thread_id:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
            self.thread.join(3)
        self.thread = self.thread_id = self.combo = None
        self.registered = ""

    def _fail(self, why):
        self.errors[why] = self.errors.get(why, 0) + 1
        LOG.info("desk hotkey not registered (%s)", why)

    def _run(self, combo, name):
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        self.thread_id = kernel32.GetCurrentThreadId()
        mods, vk = combo
        if not user32.RegisterHotKey(None, HOTKEY_ID, mods | MOD_NOREPEAT, vk):
            self._fail("taken")
            self.ready.set()
            return
        self.registered = name
        self.ready.set()
        msg = wt.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    try:
                        self.on_press()
                    except Exception as exc:  # noqa: BLE001 - 迴圈不能死
                        self._fail(type(exc).__name__)
        finally:
            user32.UnregisterHotKey(None, HOTKEY_ID)
            self.registered = ""

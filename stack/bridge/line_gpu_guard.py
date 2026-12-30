"""玩遊戲時自動讓出顯卡（偵測＋遲滯＋讓出時的善後）。

自己開關比較好預期，自動讓路（gpu_auto）預設關；
主要控制還是手動三段（line_gpu_flag：平常／我在玩遊戲／強制可用）。關著時不偵測（不花任何成本），
但手動「我在玩遊戲」時的善後（停掉顯卡向量子程序、收掉本機語音）照做。

判斷：每 gpu_poll_s 秒一次，全部本機 API、0 次模型呼叫。
  別的程式 3D 引擎占用 ≥ gpu_3d_pct，連續 gpu_3d_hold_s 秒             → "3d"
  別的程式專用顯存 ≥ gpu_proc_vram_mb                                    → "vram"
  整卡可用顯存（加回自己占的）< gpu_min_free_mb                           → "free"
  前景全螢幕，而且前景程式不是自己、不在忽略名單（gpu_fullscreen）          → "fullscreen"
  遊戲名單上的程式在跑（gpu_game_list；gpu_windows_games 再加 Windows 遊戲清單）→ "list"
  PDH 和 NVML 都量不到 → 當作有人在用                                         → "unknown"
  「別的程式」排除：自己和自己的子孫行程（向量子程序、本機語音）、忽略名單（gpu_ignore_list）。
進得快、出得慢：一成立就讓出；連續 gpu_cooldown_min 分鐘都沒成立才用回顯卡。
gpu_dry_run：照判斷、照寫 log，但狀態檔寫「不讓」（除錯用，預設關）。

隱私：不讀視窗標題；程式名稱只在記憶體裡拿來比對名單，不存、不寫 log。log 只記 PID 和數字。
Windows 的量法都用 ctypes（bridge 的 venv 沒有 pywin32／psutil）：
  PDH「GPU Engine」「GPU Process Memory」計數器（工作管理員同一組數字）、驅動附的 nvml.dll、
  Toolhelp32 行程清單、line_pet_presence 的全螢幕判斷。
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import re
import time
from ctypes import wintypes
from pathlib import Path

import line_gpu_flag

LOG = logging.getLogger("line_gpu_guard")

# 設定頁的參數（op 名＝inner_settings 裡的名字）。各項＋總開關。
SWITCHES = {
    "gpu_auto": ("自動讓路：偵測到在玩遊戲就自動讓出顯卡", False),
    "gpu_dry_run": ("只記錄、不真的切換（試跑，除錯用）", False),
    "gpu_fullscreen": ("前景全螢幕也算在玩", True),
    "gpu_windows_games": ("也參考 Windows 自己記的遊戲清單", False),
    "gpu_defer_batch": ("遊戲中把大量重算延到玩完", True),
    "gpu_auto_quiet": ("自動偵測到在玩，也算「你在打遊戲」（少傳主動訊息、不滑社群）", True),
}
NUMBERS = {
    "gpu_poll_s": ("每幾秒看一次", 5, 2, 30),
    "gpu_3d_pct": ("別的程式顯卡占用到幾 % 算在玩", 20, 5, 80),
    "gpu_3d_hold_s": ("要持續幾秒才算", 10, 5, 60),
    "gpu_proc_vram_mb": ("別的程式占用顯存超過多少 MB 算在玩", 1500, 500, 6000),
    "gpu_min_free_mb": ("顯卡剩多少 MB 以下就讓出（防爆顯存）", 1536, 512, 4096),
    "gpu_cooldown_min": ("不玩之後等幾分鐘才用回顯卡", 5, 1, 30),
}
WORDS = {
    "gpu_game_list": ("遊戲程式名單（exe 檔名，逗號或換行分開）", ""),
    "gpu_ignore_list": ("這些程式用顯卡不算（exe 檔名，逗號或換行分開）", "dwm.exe,dsh-pet.exe,explorer.exe"),
}
OPS = frozenset(SWITCHES) | frozenset(NUMBERS) | frozenset(WORDS)
REASON_TEXT = {"3d": "別的程式在用顯卡", "vram": "別的程式占了很多顯存", "free": "顯存快不夠",
               "fullscreen": "前景全螢幕", "list": "遊戲名單上的程式在跑", "unknown": "量不到（保守當作在用）"}
LOG_MAX = 512 * 1024
WINDOWS_GAMES_EVERY = 600  # Windows 遊戲清單（登錄檔）10 分鐘讀一次


# ---- 設定 ------------------------------------------------------------------------------------
def split_words(text):
    """名單：逗號、頓號、換行、空白都可以分開；一律小寫比對。"""
    return [w for w in re.split(r"[,，、;\s]+", str(text or "").strip().lower()) if w]


def defaults():
    cfg = {k: default for k, (_l, default) in SWITCHES.items()}
    cfg.update({k: default for k, (_l, default, _lo, _hi) in NUMBERS.items()})
    cfg.update({k: split_words(default) for k, (_l, default) in WORDS.items()})
    return cfg


def settings(db, sender):
    """從 inner_settings 讀回設定（主人名下）；沒主人或讀不到就用預設。在事件迴圈的執行緒叫（SQLite）。"""
    cfg = defaults()
    if db is None or not sender:
        return cfg
    import line_inner
    for key, (_l, default) in SWITCHES.items():
        cfg[key] = line_inner.setting(db, sender, key, "on" if default else "off") == "on"
    for key, (_l, default, low, high) in NUMBERS.items():
        try:
            value = int(float(str(line_inner.setting(db, sender, key, default))))
        except (TypeError, ValueError):
            value = default
        cfg[key] = value if low <= value <= high else default
    for key, (_l, default) in WORDS.items():
        cfg[key] = split_words(line_inner.setting(db, sender, key, default)) or split_words(default)
    return cfg


def set_option(db, sender, op, value):
    """設定頁：開關、數字、名單。回一句給使用者看的話。"""
    import line_inner
    if op in SWITCHES:
        flag = value in (True, "true", "on", 1, "1")
        line_inner.set_setting(db, sender, op, "on" if flag else "off")
        return f"{SWITCHES[op][0].split('：')[0]}{'打開' if flag else '關掉'}了。"
    if op in NUMBERS:
        label, default, low, high = NUMBERS[op]
        try:
            got = default if value in (None, "", "default") else int(float(str(value).strip()))
        except (TypeError, ValueError):
            got = None
        if got is None or not low <= got <= high:
            return f"{label}：要填 {low}～{high} 的整數。"
        line_inner.set_setting(db, sender, op, str(got))
        return f"{label}：存好了（{got}）。"
    if op in WORDS:
        label, default = WORDS[op]
        items = split_words(default if value in (None, "", "default") else value)[:100]
        line_inner.set_setting(db, sender, op, ",".join(items))
        return f"{label}：存好了（{len(items)} 個）。"
    return "不認得這個顯卡設定。"


def auto_text(cfg=None, state=None):
    """設定頁上的一句：自動讓路現在在做什麼。"""
    current = line_gpu_flag.mode()
    if current == line_gpu_flag.YIELD:
        return "現在是「我在玩遊戲」：她想說的話等你玩完再傳，也先不自己醒來、不滑社群。玩完記得按「🖥️ 平常」。"
    if current == line_gpu_flag.FREE:
        return "現在是「強制可用」：就算偵測到在玩也照用顯卡。"
    if cfg is not None and not cfg.get("gpu_auto"):
        return "自動讓路關著（預設，由你自己按「我在玩遊戲」）。打開後，偵測到在玩遊戲會自動讓出顯卡。"
    state = line_gpu_flag.auto_state() if state is None else state
    if not state:
        return "自動讓路開著，但還沒有偵測結果（bridge 剛開或偵測停了）。"
    reasons = "、".join(REASON_TEXT.get(r.split(":")[0], r) for r in state.get("reasons") or [])
    if state.get("auto_yield"):
        head = "偵測到在玩（只記錄，沒有真的讓出）" if state.get("dry_run") else "偵測到在玩，已讓出顯卡"
        return head + (f"：{reasons}" if reasons else "（等沒在玩一陣子才用回顯卡）")
    return "自動讓路開著：目前沒偵測到在玩，顯卡照常用。"


def panel_state(db, sender):
    cfg = settings(db, sender)
    base = line_gpu_flag.panel_state()
    show = {k: "\n".join(v) for k, v in cfg.items() if k in WORDS}
    return {**base,
            "modes": [[m, line_gpu_flag.MODE_LABELS[m]] for m in line_gpu_flag.MODES],
            "auto_on": bool(cfg["gpu_auto"]),
            "auto_text": auto_text(cfg),
            "switches": [[k, label, bool(cfg[k])] for k, (label, _d) in SWITCHES.items()],
            "numbers": [[k, label, cfg[k], lo, hi] for k, (label, _d, lo, hi) in NUMBERS.items()],
            "words": [[k, label, show[k]] for k, (label, _d) in WORDS.items()]}


# ---- Windows 量法（ctypes） --------------------------------------------------------------------
class _FmtValue(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("longValue", ctypes.c_long), ("doubleValue", ctypes.c_double),
                    ("largeValue", ctypes.c_longlong), ("str", ctypes.c_void_p)]
    _anonymous_ = ("u",)
    _fields_ = [("CStatus", wintypes.DWORD), ("u", _U)]


class _FmtItem(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _FmtValue)]


class _Entry32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


class _NvMem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


PDH_FMT_DOUBLE, PDH_FMT_LARGE, PDH_FMT_NOCAP100 = 0x200, 0x400, 0x8000
PDH_MORE_DATA = 0x800007D2
COUNTER_3D = r"\GPU Engine(*engtype_3D)\Utilization Percentage"
COUNTER_MEM = r"\GPU Process Memory(*)\Dedicated Usage"


def _pid_of(instance):
    """PDH 實例名稱 pid_1234_luid_..._engtype_3D → 1234。"""
    match = re.match(r"pid_(\d+)_", instance or "")
    return int(match.group(1)) if match else None


class WindowsProbes:
    """真的量法。每個方法失敗回 None（呼叫端當作量不到）。只在背景執行緒用。"""

    def __init__(self):
        self._pdh = self._query = self._c3d = self._cmem = None
        self._nvml = self._nvdev = None
        self._games, self._games_at = set(), 0.0

    # PDH：每個行程的 3D 占用（%）和專用顯存（MB）
    def _open_pdh(self):
        pdh = ctypes.WinDLL("pdh")
        pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_size_t,
                                              ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                                     ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        for fn in (pdh.PdhOpenQueryW, pdh.PdhAddEnglishCounterW, pdh.PdhCollectQueryData,
                   pdh.PdhGetFormattedCounterArrayW, pdh.PdhCloseQuery):
            fn.restype = wintypes.DWORD
        query, c3d, cmem = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)):
            raise OSError("PdhOpenQuery")
        if (pdh.PdhAddEnglishCounterW(query, COUNTER_3D, 0, ctypes.byref(c3d))
                or pdh.PdhAddEnglishCounterW(query, COUNTER_MEM, 0, ctypes.byref(cmem))):
            pdh.PdhCloseQuery(query)
            raise OSError("PdhAddCounter")
        pdh.PdhCollectQueryData(query)  # 占用率要兩次取樣才算得出來：先收一次
        self._pdh, self._query, self._c3d, self._cmem = pdh, query, c3d, cmem

    def _array(self, counter, fmt):
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        status = self._pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size), ctypes.byref(count), None)
        if status != PDH_MORE_DATA or not size.value:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        if self._pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size), ctypes.byref(count), buf):
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(_FmtItem))
        out = {}
        for i in range(count.value):
            item = items[i]
            if item.FmtValue.CStatus not in (0, 1):  # PDH_CSTATUS_VALID_DATA／NEW_DATA
                continue
            pid = _pid_of(item.szName)
            if pid is None:
                continue
            value = item.FmtValue.doubleValue if fmt & PDH_FMT_DOUBLE else item.FmtValue.largeValue
            out[pid] = out.get(pid, 0) + value
        return out

    def gpu(self):
        try:
            if self._pdh is None:
                self._open_pdh()
            if self._pdh.PdhCollectQueryData(self._query):
                return None
            util = self._array(self._c3d, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100)
            mem = self._array(self._cmem, PDH_FMT_LARGE)
        except (OSError, AttributeError, ValueError) as exc:
            LOG.debug("pdh unavailable (%s)", type(exc).__name__)
            self._close_pdh()
            return None
        return {"util": util, "mem": {pid: value / 1048576 for pid, value in mem.items()}}

    def _close_pdh(self):
        if self._pdh is not None and self._query:
            try:
                self._pdh.PdhCloseQuery(self._query)
            except OSError:
                pass
        self._pdh = self._query = None

    # NVML：整卡剩多少顯存（MB）
    def nvml(self):
        try:
            if self._nvml is None:
                lib = ctypes.WinDLL(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"))
                if lib.nvmlInit_v2() != 0:
                    return None
                dev = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev)) != 0:
                    lib.nvmlShutdown()
                    return None
                self._nvml, self._nvdev = lib, dev
            mem = _NvMem()
            if self._nvml.nvmlDeviceGetMemoryInfo(self._nvdev, ctypes.byref(mem)) != 0:
                return None
            return {"free_mb": mem.free / 1048576, "total_mb": mem.total / 1048576}
        except (OSError, AttributeError) as exc:
            LOG.debug("nvml unavailable (%s)", type(exc).__name__)
            self._nvml = None
            return None

    # 前景：全螢幕嗎、前景程式的 PID（不讀標題）
    def foreground(self):
        try:
            import line_pet_presence
            user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return {"fullscreen": False, "fg_pid": 0}
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return {"fullscreen": bool(line_pet_presence._fullscreen(user32, shell32, hwnd)), "fg_pid": pid.value}
        except (OSError, AttributeError) as exc:
            LOG.debug("foreground unavailable (%s)", type(exc).__name__)
            return None

    # 行程清單：{pid: (ppid, exe 小寫)}（只在記憶體裡比對名單）
    def processes(self):
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
            kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Entry32)]
            kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Entry32)]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
            if not snap or snap == ctypes.c_void_p(-1).value:
                return None
            out = {}
            try:
                entry = _Entry32()
                entry.dwSize = ctypes.sizeof(_Entry32)
                ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
                while ok:
                    out[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile.lower())
                    ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
            finally:
                kernel32.CloseHandle(snap)
            return out
        except (OSError, AttributeError) as exc:
            LOG.debug("process list unavailable (%s)", type(exc).__name__)
            return None

    # Windows 自己記的遊戲清單（HKCU\System\GameConfigStore\Children\*\MatchedExeFullPath；沒有正式文件）
    def windows_games(self, now=None):
        now = time.time() if now is None else now
        if now - self._games_at < WINDOWS_GAMES_EVERY:
            return self._games
        games = set()
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"System\GameConfigStore\Children") as root:
                for i in range(4096):
                    try:
                        child = winreg.EnumKey(root, i)
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root, child) as key:
                            exe, _ = winreg.QueryValueEx(key, "MatchedExeFullPath")
                    except OSError:
                        continue
                    if exe:
                        games.add(os.path.basename(str(exe)).lower())
        except (OSError, ImportError):
            pass
        self._games, self._games_at = games, now
        return games

    def close(self):
        self._close_pdh()
        if self._nvml is not None:
            try:
                self._nvml.nvmlShutdown()
            except OSError:
                pass
            self._nvml = None


# ---- 判斷（純邏輯，測試用假探針） ---------------------------------------------------------------
def _family(procs, root):
    """root 和它的子孫行程。"""
    if not procs:
        return {root}
    kids = {}
    for pid, (ppid, _exe) in procs.items():
        if pid != ppid:
            kids.setdefault(ppid, []).append(pid)
    out, todo = set(), [root]
    while todo:
        pid = todo.pop()
        if pid in out:
            continue
        out.add(pid)
        todo.extend(kids.get(pid, ()))
    return out


class Guard:
    """probes：有 gpu()、nvml()、foreground()、processes()、windows_games() 的物件（測試給假的）。
    tick(cfg, now) 量一次、判斷、寫狀態檔和 log；回傳這一輪的結果（dict）。"""

    def __init__(self, probes=None, *, log_path=None, self_pid=None):
        self.probes = probes if probes is not None else WindowsProbes()
        self.log_path = Path(log_path) if log_path else None
        self.self_pid = os.getpid() if self_pid is None else self_pid
        self.auto_yield = False      # 遲滯後的判斷（不看 dry_run）
        self.last_busy = None        # 上次判斷「有人在用」的時間
        self.e1_since = None         # 3D 占用開始超過門檻的時間
        self.last_reasons = ()
        self.last_logged = None

    def sample(self, cfg, now):
        gpu = self.probes.gpu()
        nv = self.probes.nvml()
        procs = self.probes.processes()
        fg = self.probes.foreground() if cfg["gpu_fullscreen"] else None
        games = set(cfg["gpu_game_list"])
        if cfg["gpu_windows_games"]:
            games |= set(self.probes.windows_games(now) or ())
        return {"gpu": gpu, "nvml": nv, "procs": procs, "fg": fg, "games": games}

    def decide(self, cfg, sample, now):
        """回傳 (busy, reasons, numbers)。reasons 只有代號和 PID。"""
        gpu, nv, procs = sample["gpu"], sample["nvml"], sample["procs"]
        ignore = set(cfg["gpu_ignore_list"])
        own = _family(procs, self.self_pid)

        def other(pid):
            if pid in own:
                return False
            exe = (procs or {}).get(pid, (0, ""))[1]
            return exe not in ignore

        reasons, nums = [], {}
        if gpu is None and nv is None:
            reasons.append("unknown")
        if gpu is not None:
            util = {pid: pct for pid, pct in (gpu.get("util") or {}).items() if other(pid)}
            top = max(util.items(), key=lambda kv: kv[1], default=(None, 0.0))
            nums["3d_pct"] = round(top[1], 1)
            if top[0] is not None and top[1] >= cfg["gpu_3d_pct"]:
                self.e1_since = now if self.e1_since is None else self.e1_since
                if now - self.e1_since >= cfg["gpu_3d_hold_s"]:
                    reasons.append(f"3d:pid{top[0]}")
            else:
                self.e1_since = None
            mem = {pid: mb for pid, mb in (gpu.get("mem") or {}).items() if other(pid)}
            big = max(mem.items(), key=lambda kv: kv[1], default=(None, 0.0))
            nums["proc_vram_mb"] = round(big[1])
            if big[0] is not None and big[1] >= cfg["gpu_proc_vram_mb"]:
                reasons.append(f"vram:pid{big[0]}")
        else:
            self.e1_since = None
        if nv is not None:
            mine = sum(mb for pid, mb in ((gpu or {}).get("mem") or {}).items() if pid in own)
            free = nv["free_mb"] + mine  # 自己占的（向量子程序）加回去，免得自己把自己判成在玩
            nums["free_mb"] = round(free)
            if free < cfg["gpu_min_free_mb"]:
                reasons.append("free")
        fg = sample.get("fg")
        if fg and fg.get("fullscreen") and fg.get("fg_pid") and other(fg["fg_pid"]):
            reasons.append(f"fullscreen:pid{fg['fg_pid']}")
        if procs and sample.get("games"):
            hit = next((pid for pid, (_pp, exe) in procs.items() if exe in sample["games"] and pid not in own), None)
            if hit is not None:
                reasons.append(f"list:pid{hit}")
        return bool(reasons), reasons, nums

    def tick(self, cfg, now=None):
        now = time.time() if now is None else now
        if not cfg["gpu_auto"]:  # 預設關。關著不偵測，狀態一律「不讓」，手動按鈕照常
            if self.auto_yield:
                self._log(now, "exit", ["auto-off"], {}, cfg)
            self.auto_yield, self.last_busy, self.e1_since, self.last_reasons = False, None, None, ()
            result = {"busy": False, "reasons": [], "numbers": {}}
        else:
            busy, reasons, nums = self.decide(cfg, self.sample(cfg, now), now)
            was = self.auto_yield
            if busy:
                self.last_busy = now
                self.auto_yield = True
            elif self.auto_yield and (self.last_busy is None or now - self.last_busy >= cfg["gpu_cooldown_min"] * 60):
                self.auto_yield = False
            kinds = tuple(sorted({r.split(":")[0] for r in reasons}))
            if self.auto_yield != was:
                self._log(now, "enter" if self.auto_yield else "exit", reasons, nums, cfg)
            elif busy and kinds != self.last_reasons:
                self._log(now, "still", reasons, nums, cfg)  # 原因換了（例如從全螢幕變成顯存）
            if busy:
                self.last_reasons = kinds
            elif not self.auto_yield:
                self.last_reasons = ()
            result = {"busy": busy, "reasons": reasons, "numbers": nums}
        effective = self.auto_yield and not cfg["gpu_dry_run"]
        state = {"ts": now, "poll": cfg["gpu_poll_s"], "auto_on": bool(cfg["gpu_auto"]), "busy": result["busy"],
                 "auto_yield": self.auto_yield, "yield": effective, "quiet": effective and bool(cfg["gpu_auto_quiet"]),
                 "dry_run": bool(cfg["gpu_dry_run"]), "defer_on": bool(cfg["gpu_defer_batch"]),
                 "reasons": result["reasons"],
                 "numbers": result["numbers"], "pid": self.self_pid}
        line_gpu_flag.write_state(state)
        return state

    def _log(self, now, what, reasons, nums, cfg):
        """切換 log：時間、方向、原因代號（含 PID）、數字。不記程式名稱、不記視窗標題。"""
        line = (f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))} {what}"
                f" reasons={','.join(reasons) or '-'}"
                + "".join(f" {k}={v}" for k, v in sorted(nums.items()))
                + f" dry_run={int(bool(cfg['gpu_dry_run']))} mode={line_gpu_flag.mode()}")
        LOG.info("gpu guard %s", line)
        self.last_logged = line
        write_log(self.log_path, line)


def write_log(log_path, line):
    if log_path is None:
        return
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists() and log_path.stat().st_size > LOG_MAX:
            os.replace(log_path, log_path.with_name(log_path.name + ".1"))
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


# ---- 背景迴圈 ----------------------------------------------------------------------
async def loop(read_settings, *, log_path=None, probes=None, sleep=asyncio.sleep,
               rounds=None):
    """bridge 背景工作。read_settings() 在事件迴圈執行緒讀設定（SQLite），量測放背景執行緒。
    rounds 只給測試用。"""
    guard = None
    effective = False
    n = 0
    try:
        while rounds is None or n < rounds:
            n += 1
            try:
                cfg = read_settings()
            except Exception as exc:  # noqa: BLE001 - 讀不到設定就用預設
                LOG.info("gpu guard settings failed (%s)", type(exc).__name__)
                cfg = defaults()
            try:
                if guard is None:
                    guard = Guard(probes, log_path=log_path)
                await asyncio.to_thread(guard.tick, cfg)
                now_yield = line_gpu_flag.gaming()
                if now_yield and not effective:
                    write_log(guard.log_path, f"{time.strftime('%Y-%m-%d %H:%M:%S')} yield mode={line_gpu_flag.mode()}")
                elif effective and not now_yield:
                    write_log(guard.log_path, f"{time.strftime('%Y-%m-%d %H:%M:%S')} back mode={line_gpu_flag.mode()}")
                effective = now_yield
            except Exception as exc:  # noqa: BLE001 - 這一輪失敗，下一輪再來
                LOG.info("gpu guard round failed (%s)", type(exc).__name__)
            await sleep(cfg.get("gpu_poll_s", 5))
    finally:
        if guard is not None and hasattr(guard.probes, "close"):
            guard.probes.close()

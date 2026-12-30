"""看螢幕：GDI 截圖、Windows 內建文字辨識、每個螢幕各自的隱私判斷、「他在做什麼」一行。

- 截圖：ctypes GDI（BitBlt／StretchBlt），這條執行緒設成「每個螢幕各自 DPI」，每個螢幕分開截。
  PNG 用標準庫 zlib 自己包，不裝任何套件。截圖只在記憶體；要給 OCR 時才寫到系統暫存區，讀完馬上刪。
- OCR：PowerShell 呼叫 Windows.Media.Ocr（zh-Hant-TW、en-US），隱藏視窗、CREATE_NO_WINDOW。
- 平常定時讀字前，每個螢幕先過隱私：那個螢幕上的視窗是「不要提到／只給名稱」名單、無痕視窗、標題有敏感字
  就整個螢幕這輪跳過。快捷鍵（他自己叫她看）不管這些。
- 讀到的字只在本機整理成一行（不叫模型），只放記憶體；log 只記次數和原因代碼。
"""
import ctypes
import ctypes.wintypes as wt
import logging
import os
import re
import struct
import subprocess
import tempfile
import zlib

from her_name import HER
import line_guard
import line_pet_presence as presence

LOG = logging.getLogger("line_desk")
CREATE_NO_WINDOW = 0x08000000
MODEL_SIDE = 1568  # 給模型看的圖：長邊上限（再大也只會被縮）
OCR_SIDE = 2560
OCR_TIMEOUT = 40
OCR_LANGS = "zh-Hant-TW,en-US"
OCR_SCRIPT = r"""
param([string]$Path, [string]$Langs)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $null = $task.Wait(-1); $task.Result }
$file = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Wait-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Wait-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $engine = $null
    foreach ($tag in $Langs.Split(',')) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($tag))
        if ($engine) { break }
    }
    if (-not $engine) { exit 3 }
    $result = Wait-Op ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $lines = $result.Lines | ForEach-Object { $_.Text }
    [Console]::OutputEncoding = [Text.Encoding]::UTF8
    [Console]::Out.Write(($lines -join "`n"))
} finally { $stream.Dispose() }
"""


# ---------- 螢幕 ----------

class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def dpi_aware():
    """這條執行緒改成「每個螢幕各自 DPI」（座標＝實際像素）；舊 Windows 退回整個程序 DPI aware。"""
    user32 = ctypes.windll.user32
    try:
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        if user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return True
    except (AttributeError, OSError):
        pass
    try:
        return ctypes.windll.shcore.SetProcessDpiAwareness(2) in (0, -2147024891)  # 已設過也算
    except (AttributeError, OSError):
        return False


def monitors():
    """[{index, left, top, width, height, work: (l, t, r, b), primary}]，主螢幕排第一（index 從 1 開始）。"""
    if os.name != "nt":
        return []
    dpi_aware()
    user32 = ctypes.windll.user32
    found = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wt.RECT), ctypes.c_void_p)

    def each(handle, hdc, rect, data):
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if user32.GetMonitorInfoW(ctypes.c_void_p(handle), ctypes.byref(info)):
            m, w = info.rcMonitor, info.rcWork
            found.append({"left": m.left, "top": m.top, "width": m.right - m.left, "height": m.bottom - m.top,
                          "work": (w.left, w.top, w.right, w.bottom), "primary": bool(info.dwFlags & 1)})
        return 1

    user32.EnumDisplayMonitors.argtypes = (ctypes.c_void_p, ctypes.c_void_p, proc, ctypes.c_void_p)
    user32.EnumDisplayMonitors(None, None, proc(each), None)
    found.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
    for index, mon in enumerate(found, 1):
        mon["index"] = index
    return found


def foreground_index(screens):
    """前景視窗（例如全螢幕遊戲）在哪個螢幕：回 index；讀不到回主螢幕。"""
    if os.name != "nt" or not screens:
        return screens[0]["index"] if screens else 1
    dpi_aware()
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    rect = wt.RECT()
    hwnd = user32.GetForegroundWindow()
    if hwnd and user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
        x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
        for mon in screens:
            if mon["left"] <= x < mon["left"] + mon["width"] and mon["top"] <= y < mon["top"] + mon["height"]:
                return mon["index"]
    return screens[0]["index"]


def pick(screens, choice):
    """設定頁「讀哪幾個螢幕」：all／1／2。"""
    if choice in ("1", "2"):
        return [m for m in screens if m["index"] == int(choice)]
    return list(screens)


def fit(width, height, side):
    scale = min(1.0, side / float(max(width, height) or 1))
    return max(1, int(width * scale)), max(1, int(height * scale))


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


def capture(mon, side=MODEL_SIDE):
    """截一個螢幕，縮到長邊 side；回 (寬, 高, BGRA 位元組) 或 None。"""
    if os.name != "nt":
        return None
    dpi_aware()
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    for fn in (gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap, gdi32.SelectObject, user32.GetDC):
        fn.restype = ctypes.c_void_p
    gdi32.CreateCompatibleDC.argtypes = (ctypes.c_void_p,)
    gdi32.CreateCompatibleBitmap.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int)
    gdi32.SelectObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    gdi32.StretchBlt.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD)
    gdi32.SetStretchBltMode.argtypes = (ctypes.c_void_p, ctypes.c_int)
    gdi32.GetDIBits.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                                ctypes.c_void_p, ctypes.c_uint)
    gdi32.DeleteObject.argtypes = (ctypes.c_void_p,)
    gdi32.DeleteDC.argtypes = (ctypes.c_void_p,)
    user32.ReleaseDC.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    width, height = fit(mon["width"], mon["height"], side)
    screen = user32.GetDC(None)
    memdc = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    try:
        old = gdi32.SelectObject(memdc, bitmap)
        gdi32.SetStretchBltMode(memdc, 4)  # HALFTONE：縮小也看得清字
        ok = gdi32.StretchBlt(memdc, 0, 0, width, height, screen, mon["left"], mon["top"], mon["width"],
                              mon["height"], 0x00CC0020 | 0x40000000)  # SRCCOPY | CAPTUREBLT
        gdi32.SelectObject(memdc, old)
        if not ok:
            return None
        header = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        pixels = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(memdc, bitmap, 0, height, pixels, ctypes.byref(header), 0):
            return None
        return width, height, pixels.raw
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memdc)
        user32.ReleaseDC(None, screen)


def png(width, height, bgra):
    """BGRA → PNG（RGB，標準庫 zlib）。"""
    stride = width * 4
    rows = bytearray()
    for y in range(height):
        row = bgra[y * stride:(y + 1) * stride]
        rgb = bytearray(width * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = row[2::4], row[1::4], row[0::4]
        rows += b"\x00" + rgb

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


def black(bgra):
    """全黑（遊戲獨佔全螢幕常常截到黑畫面）：抽樣看。"""
    return not any(bgra[0::4093])  # 4093 ≡ 1 (mod 4)：輪流抽到 B、G、R（和 alpha，GDI 給 0）


def dhash(width, height, bgra):
    """畫面指紋（抄 MerZlin pet/proactive 的 dHash，MIT，見 NOTICES）：灰階 L＝(R×299＋G×587＋B×114)／1000，
    最近鄰縮成 9×8，每列左邊比右邊亮記 1 → 64 位元整數。只在記憶體。"""
    if width <= 0 or height <= 0:
        return 0
    value = 0
    for row in range(8):
        y = min(height - 1, row * height // 8)
        gray = []
        for col in range(9):
            x = min(width - 1, col * width // 9)
            i = (y * width + x) * 4
            b, g, r = bgra[i], bgra[i + 1], bgra[i + 2]
            gray.append((r * 299 + g * 587 + b * 114) // 1000)
        for col in range(8):
            value = (value << 1) | (1 if gray[col] > gray[col + 1] else 0)
    return value


def hamming(a, b):
    """兩個指紋差幾格（0～64）。"""
    return bin((a or 0) ^ (b or 0)).count("1")


def shots(screens, side=MODEL_SIDE, grab=capture):
    """給模型看的截圖：[(螢幕編號, PNG 位元組)]，只在記憶體。黑畫面、截不到的跳過。"""
    out = []
    for mon in screens:
        try:
            got = grab(mon, side)
        except (OSError, ValueError, AttributeError):
            got = None
        if not got or black(got[2]):
            continue
        out.append((mon["index"], png(*got)))
    return out


# ---------- OCR ----------

def ocr_png(data, runner=None):
    """PNG → 文字（Windows 內建 OCR）。暫存檔放系統暫存區，讀完就刪；失敗回 ""。"""
    runner = runner or _run_powershell
    folder = tempfile.mkdtemp(prefix="xl-ocr-")
    path, script = os.path.join(folder, "screen.png"), os.path.join(folder, "ocr.ps1")
    try:
        with open(path, "wb") as sink:
            sink.write(data)
        with open(script, "w", encoding="utf-8-sig") as sink:
            sink.write(OCR_SCRIPT)
        return runner(script, path)
    finally:
        for name in (path, script):
            try:
                os.remove(name)
            except OSError:
                pass
        try:
            os.rmdir(folder)
        except OSError:
            pass


def _run_powershell(script, path):
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                       "powershell.exe")
    startup = subprocess.STARTUPINFO() if os.name == "nt" else None
    if startup is not None:
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0  # SW_HIDE
    try:
        done = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-WindowStyle", "Hidden", "-File", script, "-Path", path, "-Langs", OCR_LANGS],
                              capture_output=True, timeout=OCR_TIMEOUT, stdin=subprocess.DEVNULL,
                              creationflags=CREATE_NO_WINDOW, startupinfo=startup)
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.info("desk ocr failed (%s)", type(exc).__name__)
        return ""
    if done.returncode != 0:
        LOG.info("desk ocr failed (exit-%s)", done.returncode)
        return ""
    return done.stdout.decode("utf-8", "replace")


# ---------- 每個螢幕的隱私 ----------

def window_at(x, y):
    """(程式名, 標題) 或 ("", "")：螢幕上那一點最上層的視窗。標題只回給呼叫端記憶體。"""
    if os.name != "nt":
        return "", ""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.WindowFromPoint.restype = ctypes.c_void_p
    user32.WindowFromPoint.argtypes = (wt.POINT,)
    user32.GetAncestor.restype = ctypes.c_void_p
    user32.GetAncestor.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    hwnd = user32.GetAncestor(user32.WindowFromPoint(wt.POINT(int(x), int(y))), 2)  # GA_ROOT
    if not hwnd:
        return "", ""
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    app = presence._process_name(kernel32, pid.value) if pid.value else ""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, 256)
    return app, buf.value


# 影音網站分頁（標題某一段剛好是站名）和影音播放程式不是這類視窗，片名有「密碼」「銀行」照看。
# 只看站名「整段相等」（「YouTube 密碼重設 - Google 帳戶」不算）；無痕、never、name_only 不受影響。
MEDIA_SITES = frozenset({"youtube", "netflix", "twitch", "bilibili", "哔哩哔哩", "嗶哩嗶哩", "disney+",
                         "prime video", "spotify", "kkbox"})


def media_window(app, title_low) -> bool:
    if app in {x.strip().lower() for x in presence.LISTS["watch"][1].splitlines() if x.strip()}:
        return True
    segments = [seg.strip() for part in title_low.split(" - ") for seg in part.split("_")]
    return any(seg in MEDIA_SITES for seg in segments[1:])


def screen_blocked(cfg, windows):
    """這個螢幕這輪能不能讀字：windows＝[(程式名, 標題)]（中間、四個角落、前景視窗在這個螢幕上時也算）。
    回原因代碼或 None。"""
    never, name_only = set(cfg.get("never", ())), set(cfg.get("name_only", ()))
    sensitive = [w for w in cfg.get("sensitive", ()) if w]
    for app, title in windows:
        app, low = (app or "").lower(), (title or "").lower()
        if app in never:
            return "never"
        if app in name_only:
            return "name_only"
        if any(mark in low for mark in presence.INNER_MARKS):
            return "incognito"
        if any(word in low for word in sensitive) and not media_window(app, low):
            return "sensitive"
    return None


def windows_on(mon, peek=window_at):
    left, top, w, h = mon["left"], mon["top"], mon["width"], mon["height"]
    points = ((left + w // 2, top + h // 2), (left + w // 5, top + h // 5), (left + 4 * w // 5, top + h // 5),
              (left + w // 5, top + 4 * h // 5), (left + 4 * w // 5, top + 4 * h // 5))
    seen = []
    for x, y in points:
        got = peek(x, y)
        if got[0] and got not in seen:
            seen.append(got)
    return seen


# ---------- 讀到的字 → 一行 ----------

DIGITS_RE = re.compile(r"\d[\d\s\-]{5,}\d")
CODE_RE = re.compile(r"(?<![0-9A-Za-z])\d{4,8}(?![0-9A-Za-z])")  # 沒有關鍵字的 4–8 碼驗證碼也遮
KEY_RE = re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{12,}")  # sk-ant-… 金鑰形狀（OCR 可能切短）
CJK_GAP_RE = re.compile(r"(?<=[　-鿿＀-￯])\s+(?=[　-鿿＀-￯])")
NOISE_RE = re.compile(r"^[\W_\d]+$")


def tidy_ocr(text, cfg, limit=80):
    """OCR 文字在本機整理：拿掉敏感字那行、長串數字（帳號、電話）、太短的雜訊；留前面幾段。
    整理後的字會放進 LINE 提示詞送到雲端模型，所以金鑰、token、4–8 碼驗證碼一律先遮。"""
    sensitive = [w for w in cfg.get("sensitive", ()) if w]
    kept = []
    for line in (text or "").splitlines():
        line = CJK_GAP_RE.sub("", " ".join(line.split()))  # 中文 OCR 每個字中間會多一個空白
        low = line.lower()
        if len(line) < 4 or NOISE_RE.match(line) or any(word in low for word in sensitive):
            continue
        line = KEY_RE.sub(line_guard.MASK, line_guard.redact(line)[0])
        line = CODE_RE.sub("…", DIGITS_RE.sub("…", line))
        if line not in kept:
            kept.append(line)
    joined = "／".join(kept)
    return joined[:limit] + ("…" if len(joined) > limit else "")


def screen_line(cfg, index, app, title, words):
    """一個螢幕的一句話：程式（活動類別）＋畫面上的字。"""
    kind = presence.activity(cfg, app, title) if app else None
    who = f"{app}" + (f"（{kind}）" if kind else "") if app else ""
    parts = [p for p in (who, f"畫面上有「{words}」" if words else "") if p]
    return f"螢幕{index}：" + "，".join(parts) if parts else ""


def activity_line(lines):
    lines = [line for line in lines if line]
    return ("他電腦螢幕上（本機讀字整理，可能不準）：" + "；".join(lines) + "。") if lines else ""


class Digest:
    """每天她看到的（只記活動類別和程式名，不記畫面上的字）：{日期: {類別或程式: 分鐘}}。"""

    def __init__(self):
        self.day, self.minutes = None, {}

    def add(self, day, label, minutes):
        if self.day != day:
            finished = (self.day, dict(self.minutes)) if self.day and self.minutes else None
            self.day, self.minutes = day, {}
        else:
            finished = None
        if label:
            self.minutes[label] = self.minutes.get(label, 0) + minutes
        return finished

    @staticmethod
    def summary(day, minutes, top=4):
        if not minutes:
            return ""
        ranked = sorted(minutes.items(), key=lambda kv: -kv[1])[:top]
        parts = [f"{label}約 {int(m) // 60} 小時 {int(m) % 60} 分" if m >= 60 else f"{label}約 {int(m)} 分鐘"
                 for label, m in ranked if m >= 10]
        if not parts:
            return ""
        return f"{day[5:7]}/{day[8:10]} 他在電腦上：" + "、".join(parts) + f"（{HER}看桌面整理的）"

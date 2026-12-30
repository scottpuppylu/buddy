"""桌寵：他在不在電腦前、在用哪個程式、什麼時候可以冒泡泡。

這裡全部是本機程式判斷，0 次模型呼叫。視窗標題只留在記憶體：不寫 log、不進資料庫。
- 三種狀態：active 在用／nearby 在旁邊但沒動（或不確定，一律當安靜）／away 不在。
- 優先順序：勿擾、全螢幕 > 手動（「我離開一下」）> 推測（鍵鼠閒置、鎖定、最近有沒有傳訊息）。
- 視窗標題預設關；開的時候只在本機轉成活動類別（看影片、寫程式…），原標題不送模型。
- 狀態（或原因）切換、冒泡泡、開視窗各追加一行到 runtime\\pet\\presence_log.jsonl（事後查）。
  只記時間、狀態、原因、前景程式名（「讀前景程式名稱」關著或在「不要提到」名單裡就不記），不記標題、不記任何訊息內容。
"""
import ctypes
import datetime
import json
import logging
import os
import re
import time
from pathlib import Path

import line_fish
import line_voice
import testmode

LOG = logging.getLogger("line_pet_presence")
CHANNEL = "line"
ON_OFF = ("on", "off")
HOURS = tuple(str(h) for h in range(24))

# name: (設定頁標籤, 選項, 預設)
SETTINGS = {
    "pet_on": ("桌寵總開關", ON_OFF, "on"),
    # 預設開
    "autostart": ("開機自動啟動桌寵", ON_OFF, "on"),
    # 右鍵「開始用電腦／結束用電腦」切這個；關＝什麼都不讀、不推測、不冒泡泡，桌寵睡著，直到他按「開始用電腦」
    "using": ("我在用電腦（關＝她完全不看電腦；右鍵「開始／結束用電腦」也會切）", ON_OFF, "on"),
    "apps": ("讀前景程式名稱", ON_OFF, "on"),
    "poll": ("每幾秒看一次", ("10", "30", "60"), "30"),
    "titles": ("讀視窗標題（只在本機轉成活動類別）", ON_OFF, "on"),
    "idle_min": ("幾分鐘沒動算不在", ("5", "10", "15", "30"), "15"),
    "phone": ("剛用手機傳訊息也算不在電腦前", ON_OFF, "on"),
    "phone_recent": ("幾分鐘內傳過訊息", ("5", "10", "20"), "10"),
    "phone_idle": ("而且電腦閒置超過幾分鐘", ("3", "5", "10"), "5"),
    "back_after": ("離開多久回來才算「回來」", ("10", "20", "30", "60"), "20"),
    "bubble": ("主動冒泡泡", ON_OFF, "on"),
    "busy_min": ("同一個程式忙多久才算一段", ("30", "45", "60", "90"), "45"),
    # 泡泡另外記（channel='pet'），不算進 LINE／Discord 主動訊息的次數。泡泡一律記進對話
    # 「主動找你」關掉時泡泡也停
    "bubble_reachout": ("「主動找你」關掉時，桌寵泡泡也一起停", ON_OFF, "on"),
    "bubble_dismiss": ("泡泡沒人理幾分鐘收起", ("1", "3", "5", "10"), "5"),
    # （抄 MerZlin QuietState）勿擾、玩遊戲（全螢幕）時本來想冒的泡泡先記著（只在記憶體），結束後挑一件補講一句
    "bubble_hold": ("勿擾／玩遊戲時想說的話先記著，結束後補講一句", ON_OFF, "on"),
    "hold_max": ("最多先記幾件（超過丟最舊的）", ("3", "5", "10"), "5"),
    "bubble_pause": ("你正在打字、動滑鼠時先不冒，停手一下才冒（打字中想說的先記著）", ON_OFF, "on"),
    "pause_sec": ("停手幾秒才算停下來", ("5", "8", "15", "30"), "8"),
    # 桌面對話固定讀共享記憶、和聊天同一段對話（桌寵就是夥伴本體），不是選項
    "mood_anim": ("動作跟著她的心情換", ON_OFF, "on"),
    "status_anim": ("動作看得出她在想、在做事、等你核准、出錯", ON_OFF, "on"),
    "mood_stay": ("同一個心情至少停幾分鐘才換動作", ("5", "10", "20", "30"), "10"),
    "mood_react": ("聊完當下的反應（害羞、擔心你…）馬上做一次動作", ON_OFF, "on"),
    "touch_say": ("碰她、拖她、甩她的時候，她馬上用自己先寫好的話回一句（個性有變才重寫）", ON_OFF, "on"),
    # 語音＋看螢幕：快捷鍵＝聽他說＋看螢幕；平常定時本機讀字（不花錢）
    "voice_on": ("語音和看螢幕總開關（快捷鍵、念出來、定時讀字）", ON_OFF, "on"),
    "tts_model": ("Fish 聲音模型", line_fish.TTS_MODELS, "s2.1-pro"),
    "tts_latency": ("Fish 念語音的模式（balanced＝比較快、同價；normal＝比較穩）", line_fish.LATENCIES, "balanced"),
    "tts_speed": ("語速（1.0＝原本的速度）", line_fish.SPEEDS, "1.0"),
    "tts_timeout": ("念語音最多等幾秒（Fish 沒回就只給文字；連不上會自動重試一次）", line_fish.TIMEOUTS, "20"),
    "asr_on": ("聽寫用 Fish（語音訊息、快捷鍵；關＝兩個都聽不懂）", ON_OFF, "on"),
    "asr_model": ("Fish 聽寫模型", line_fish.ASR_MODELS, "transcribe-1-pro"),
    "asr_timeout": ("聽寫最多等幾秒（Fish 沒回就當沒聽清楚；連不上會自動重試一次）", line_fish.TIMEOUTS, "15"),
    "speak_pc": ("桌寵回話時在電腦上念出來", ON_OFF, "on"),
    # 「🔊 聽語音」念的長度；超過切在句尾，只念前面一段
    "line_speak_max": ("「🔊 聽語音」最多念幾個字（超過切在句尾、只念前面一段）",
                       line_voice.SPEAK_CHOICES, str(line_voice.SPEAK_CHARS)),
    # 太長只念前一兩句（切在句尾，數字、括號裡不切），其他的放泡泡；泡泡永遠是完整回覆
    "speak_max": ("語音回覆最多念幾個字（超過只念前一兩句、其他放泡泡；0＝全部念）",
                  ("80", "120", "160", "200", "300", "0"), "0"),
    "chat_hint": ("桌面對話她想超過 3 秒，先冒泡泡說她在想", ON_OFF, "on"),
    "silence_ms": ("說完停多久算講完（毫秒）", ("700", "1000", "1500", "2000"), "1000"),
    "listen_max": ("一次最多聽幾秒", ("15", "30", "60"), "30"),
    "look_on_hotkey": ("按快捷鍵時把螢幕截圖給她看（兩個螢幕＝兩張）", ON_OFF, "on"),
    "model_side": ("截圖給模型看的解析度（長邊；1024 比較省 token、小字比較看不清）", ("1568", "1024"), "1568"),
    "ocr_on": ("平常定時在本機讀螢幕上的字（Windows 內建、不花錢；讀到的字會放進提示詞、送到雲端模型，"
               "金鑰和驗證碼會先遮掉）", ON_OFF, "on"),
    "ocr_every": ("每幾分鐘讀一次", ("1", "2", "5", "10"), "2"),
    # （抄 MerZlin dHash）截圖縮成 9×8 比指紋，跟上次差不多就沿用上次讀到的字，不再跑 OCR
    "ocr_same": ("畫面沒變就不重讀（沿用上次讀到的字，省電）", ON_OFF, "on"),
    "ocr_same_diff": ("畫面差多少才算有變（64 格裡幾格不一樣；越小越敏感）", ("4", "8", "12"), "8"),
    "screens": ("讀哪幾個螢幕", ("all", "1", "2"), "all"),
    "shot_daily": ("每天最多送幾次截圖給模型（0＝不限）", ("0", "10", "30", "100"), "0"),
    "voice_daily": ("每天最多念幾則語音（0＝不限；聊天和桌寵合計；桌寵的聽寫也算一則）", ("0", "50", "100", "200"), "0"),
    "daily_note": ("每天把她看到的整理成一筆記進長期記憶（本機整理）", ON_OFF, "on"),
    "game_corner": ("玩遊戲（全螢幕）時她躲到螢幕下方角落", ON_OFF, "on"),
    "voice_move": ("可以用說的叫她移動（例：去左下角）", ON_OFF, "on"),
    "line_activity": ("Discord 回話也知道你現在在電腦上做什麼", ON_OFF, "on"),
    # 桌寵自己動
    "chat_look": ("在對話框跟她說話時，每一句都附螢幕截圖給她看（她睡著時不截）", ON_OFF, "on"),
    "self_act": ("回話時她可以自己選一個動作做", ON_OFF, "on"),
    "self_move": ("回話時她可以自己走到螢幕角落或邊緣", ON_OFF, "on"),
    "self_line": ("Discord 回話時桌寵也跟著做動作（你在電腦前才會）", ON_OFF, "on"),
    "self_idle": ("閒著時她照自己寫的「小日常」找事做", ON_OFF, "on"),
    "self_every": ("閒著時大約幾分鐘自己做一件事", ("10", "20", "30", "60"), "20"),
    # 照自己訂的份量抽（line_pet_act.SHARE；吃飯時間、季節、早上、節日越近越常做）；關＝每個一樣常被挑到（原本的做法）
    "idle_weights": ("閒著挑動作照權重（吃飯時間吃東西、夏天搧扇子、節日越近越常做）", ON_OFF, "on"),
    # （學 DyberPet 做法）沒精神時比較少動、挑安靜的；開心時挑活潑的
    "mood_idle": ("心情影響閒著的動作（沒精神時比較少動、挑安靜的）", ON_OFF, "on"),
    "self_hourly": ("她自己動每小時最多幾次（回話＋閒著合計）", ("3", "6", "10", "20"), "6"),
    # 原本 dsh-pet 右鍵「桌寵設置」頁的外觀／手感；背景工作寫回 dsh-pet，改了桌寵會閃一下重開
    "n1_size": ("桌寵大小（畫框像素）", ("200", "250", "300", "350", "400", "500"), "300"),
    "n1_corner": ("平常待在螢幕哪個角落", ("bottom-right", "bottom-left", "top-right", "top-left"), "bottom-right"),
    "n1_margin_x": ("離左右邊多遠（像素）", ("0", "24", "60", "120"), "24"),
    "n1_margin_y": ("離上下邊多遠（像素）", ("0", "40", "80", "120"), "80"),
    "n1_fixed": ("固定不動（不自己走、不能拖）", ON_OFF, "off"),
    "n1_walk": ("平常走來走去的頻率", ("less", "normal", "more"), "normal"),
    "n1_font": ("泡泡字大小", ("16", "18", "21", "24", "28"), "21"),
    "n1_font_follow": ("泡泡字跟著桌寵大小縮放", ON_OFF, "on"),
    "n1_click_sound": ("點她有音效", ON_OFF, "on"),
    "n1_confine": ("只在目前這個螢幕活動", ON_OFF, "on"),
    "n1_tray": ("系統匣顯示桌寵圖示", ON_OFF, "on"),
    "n1_throw": ("丟她的力道", ("0.5", "1", "1.5", "2"), "1"),
    "n1_bounce": ("撞到邊緣彈回來的程度", ("0.3", "0.5", "0.78", "0.9"), "0.78"),
    "n1_gravity": ("重力（越大掉越快）", ("800", "1400", "2000", "3000"), "1400"),
    "n1_friction": ("落地後滑多遠（越大越快停）", ("1", "2.5", "5", "10"), "2.5"),
    "n1_ceiling": ("撞到螢幕頂端會彈回來", ON_OFF, "on"),
}

# 清單類設定：一行一個（程式名比對不分大小寫；說法比對整句）
LISTS = {
    "never": ("不要提到的程式（名稱和標題都不用）", ""),
    "name_only": ("只給程式名、不讀標題", "line.exe\noutlook.exe\nolk.exe\nthunderbird.exe\nhxoutlook.exe\n"
                                          "1password.exe\nbitwarden.exe\nkeepass.exe\nkeepassxc.exe"),
    "sensitive": ("標題有這些字就不讀標題", "密碼\npassword\n登入\nsign in\nlog in\nlogin\n驗證碼\n銀行\nbank\n證券\n網銀"),
    "watch": ("看東西名單（沒動也算在旁邊）", "vlc.exe\nmpv.exe\nmpc-hc64.exe\nmpc-be64.exe\npotplayermini64.exe\n"
                                            "potplayer.exe\nwmplayer.exe\nmicrosoft.media.player.exe\nvideo.ui.exe"),
    "voice_id": ("Fish 聲音 ID", line_fish.VOICE_ID),
    "hotkey": ("快捷鍵（例：Ctrl+Alt+L；Ctrl／Alt／Shift／Win＋一個鍵）", "Ctrl+Alt+L"),
    "mood_map": ("心情 → 動作（一行一個：心情=動作名；空白＝待機）",
                 "開心=点击回应-开心跃动\n得意=轻快摇摆舞\n調皮=点击回应-挠痒咯咯笑\n害羞=点击回应-害羞惊讶\n"
                 "溫柔=悠闲哼歌\n驚訝=被吓一跳\n思考=工作状态-思考冒泡\n擔心他=东张西望\n賭氣=点击回应-傲娇生气\n"
                 "有點悶=工作状态-垂头叹气冒汗\n睏=哈欠连天\n平靜="),
}
INNER_MARKS = ("inprivate", "incognito", "無痕", "隱私瀏覽", "私密瀏覽")
TITLE_MAX = 60
ACTIVE_SEC = 120  # 2 分鐘內有鍵鼠＝在用
DND_RE = re.compile(r"^勿擾\s*(\d{1,2})\s*(?:個)?\s*(?:小時|hr|h)?$", re.I)
PUNCT = " 　。．.!！~～…,，"

# 活動類別：程式名或標題關鍵字 → 一個詞（只有類別會進提示詞）
ACTIVITY = (
    ("看影片", ("youtube", "netflix", "bilibili", "twitch", "disney+", "影片", "vlc.exe", "mpv.exe", "potplayer")),
    ("寫程式", ("code.exe", "visual studio", "pycharm", "idea64.exe", "github", ".py", ".js", ".ts", "terminal")),
    ("處理文件", ("winword.exe", "excel.exe", "powerpnt.exe", ".docx", ".xlsx", ".pptx", ".pdf", "notion")),
    ("聊天", ("discord", "telegram", "messenger", "line.exe", "slack")),
    ("玩遊戲", ("steam", "valorant", "league of legends", "riotclient", "genshin", "minecraft")),
)
BROWSERS = ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe")


# ---------- 設定 ----------

def setting(db, sender, name):
    import line_inner  # noqa: PLC0415 - 共用 inner_settings 表
    if name in LISTS:
        return str(line_inner.setting(db, sender, "pet_" + name, LISTS[name][1]))
    value = str(line_inner.setting(db, sender, "pet_" + name, SETTINGS[name][2]))
    return value if value in SETTINGS[name][1] else SETTINGS[name][2]


def items(db, sender, name):
    return [line.strip().lower() for line in setting(db, sender, name).splitlines() if line.strip()]


def settings(db, sender):
    return {name: setting(db, sender, name) for name in SETTINGS} | {name: items(db, sender, name) for name in LISTS}


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    value = "" if value is None else str(value)
    if name in LISTS:
        lines = [line.strip()[:80] for line in value.replace("，", "\n").replace(",", "\n").splitlines()]
        line_inner.set_setting(db, sender, "pet_" + name, "\n".join(x for x in lines if x)[:2000])
        return f"{LISTS[name][0]}：已存。"
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = {"True": "on", "true": "on", "False": "off", "false": "off"}.get(value.strip(), value.strip())
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, "pet_" + name, value)
    label = SETTINGS[name][0]
    return f"{label}：{'開' if value == 'on' else '關'}。" if value in ON_OFF else f"{label}：{value}。"


# ---------- 視窗標題 → 活動類別（標題本身不離開這個函式） ----------

def title_allowed(cfg, app, title):
    """可以讀這個標題嗎：開關開、不在兩份名單、不是無痕視窗、沒有敏感字。"""
    if cfg.get("titles") != "on" or not title:
        return False
    app = (app or "").lower()
    if app in cfg.get("never", ()) or app in cfg.get("name_only", ()):
        return False
    low = title.lower()
    if any(mark in low for mark in INNER_MARKS):
        return False
    return not any(word and word in low for word in cfg.get("sensitive", ()))


def activity(cfg, app, title):
    """他在做什麼：一個類別詞或 None。標題只在允許時拿來比對（最多 60 字），不回傳標題本身。"""
    app = (app or "").lower()
    if not app or app in cfg.get("never", ()):
        return None
    text = app + " " + (title[:TITLE_MAX].lower() if title_allowed(cfg, app, title) else "")
    for label, words in ACTIVITY:
        if any(word in text for word in words):
            return label
    return "看網頁" if app in BROWSERS else None


def prompt_line(cfg, app, title, minutes=None, previous=None):
    """泡泡和桌面對話提示詞裡唯一的一行「他在幹嘛」；「不要提到」的程式連這行都不放。"""
    app = (app or "").lower()
    if cfg.get("apps") != "on" or not app or app in cfg.get("never", ()):
        return ""
    kind = activity(cfg, app, title)
    what = f"{app}" + (f"（{kind}）" if kind else "")
    if previous and previous.lower() not in cfg.get("never", ()):
        stay = f"，在上一個程式待了 {int(minutes)} 分鐘" if minutes else ""
        return f"他剛從 {previous.lower()} 切到 {what}{stay}。"
    return f"他現在在用 {what}。"


# ---------- 手動告知 ----------

def match_phrase(text):
    """整句命令「勿擾 2 小時」：('dnd', 小時) 或 None。他用講的（我出門了、這兩小時別吵我）由她聽懂（工具 desk、xl_sort）。"""
    text = (text or "").strip().strip(PUNCT)
    match = DND_RE.match(text)
    if match and 1 <= int(match.group(1)) <= 12:
        return ("dnd", int(match.group(1)))
    return None


# ---------- 讀 Windows 狀態（ctypes，只用內建 API） ----------

class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


class _Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("rcMonitor", _Rect), ("rcWork", _Rect), ("dwFlags", ctypes.c_uint)]


def _idle_seconds(user32, kernel32):
    info = _LastInput(ctypes.sizeof(_LastInput), 0)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    return max(0, (kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000


def _process_name(kernel32, pid):
    return os.path.basename(process_path(kernel32, pid)).lower()


def process_path(kernel32, pid):
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(520), ctypes.c_uint(520)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _fullscreen(user32, shell32, hwnd):
    state = ctypes.c_int(0)
    try:
        if shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in (3, 4):
            return True  # D3D 全螢幕、簡報模式。2（BUSY）會被覆蓋層程式一直點亮，改看前景視窗本身
    except (AttributeError, OSError):
        pass
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, cls, 64)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
        return False
    rect, info = _Rect(), _MonitorInfo(ctypes.sizeof(_MonitorInfo))
    monitor = user32.MonitorFromWindow(hwnd, 2)
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)) or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return False
    m = info.rcMonitor
    return rect.left <= m.left and rect.top <= m.top and rect.right >= m.right and rect.bottom >= m.bottom


def probe(read_title=False):
    """讀一次桌面狀態；不是 Windows 或讀失敗回 None。標題只有 read_title=True 才讀，而且只回傳給呼叫端的記憶體。"""
    if os.name != "nt":
        return None
    try:
        user32, kernel32, shell32 = ctypes.windll.user32, ctypes.windll.kernel32, ctypes.windll.shell32
        idle = _idle_seconds(user32, kernel32)
        saver = ctypes.c_int(0)
        user32.SystemParametersInfoW(0x0072, 0, ctypes.byref(saver), 0)  # SPI_GETSCREENSAVERRUNNING
        desk = user32.OpenInputDesktop(0, False, 0x0100)  # 鎖定時一般程式打不開輸入桌面
        if desk:
            user32.CloseDesktop(desk)
        hwnd = user32.GetForegroundWindow()
        pid = ctypes.c_ulong(0)
        if hwnd:
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app = _process_name(kernel32, pid.value) if pid.value else ""
        title = ""
        if read_title and hwnd:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            title = buf.value[:TITLE_MAX]
        return {"idle": idle, "saver": bool(saver.value), "locked": not desk or app == "logonui.exe",
                "app": app, "title": title, "fullscreen": bool(hwnd) and _fullscreen(user32, shell32, hwnd)}
    except (AttributeError, OSError, ValueError):
        return None


# ---------- 狀態判斷 ----------

def infer(cfg, seen, now, last_line=None, slept=False):
    """只看自動訊號：(狀態, 原因)。不確定的時候一律 nearby（安靜）。"""
    if seen is None:
        return "nearby", "unknown"
    idle = seen.get("idle")
    if slept or seen.get("locked") or seen.get("saver"):
        return "away", "locked" if seen.get("locked") else ("asleep" if slept else "screensaver")
    if idle is None:
        return "nearby", "unknown"
    if seen.get("fullscreen"):
        return "nearby", "fullscreen"
    if cfg.get("phone") == "on" and last_line and now - last_line <= int(cfg["phone_recent"]) * 60 \
            and idle >= int(cfg["phone_idle"]) * 60:
        return "away", "phone"
    if (seen.get("app") or "").lower() in cfg.get("watch", ()):
        return ("nearby", "watching") if idle >= ACTIVE_SEC else ("active", "input")
    if idle >= int(cfg["idle_min"]) * 60:
        return "away", "idle"
    if idle < ACTIVE_SEC:
        return "active", "input"
    return "nearby", "still"


# ---------- 狀態切換紀錄 ----------
LOG_ENV = "BUDDY_PET_PRESENCE_LOG"  # 換路徑；"off" 關掉
LOG_PATH = Path(__file__).resolve().parents[2] / "runtime" / "pet" / "presence_log.jsonl"
LOG_MAX_BYTES = 2 * 1024 * 1024  # 超過就把舊檔改名成 .1（只留一份舊檔）
_log_warned = set()  # 寫失敗只記一行 warning，寫成功一次後再失敗才會再記


def default_log_path():
    """紀錄檔路徑：環境變數 BUDDY_PET_PRESENCE_LOG（"off"＝不記）；沒設就用 runtime\\pet\\presence_log.jsonl；
    跑測試時沒設就不記（不碰正式紀錄）。"""
    value = os.environ.get(LOG_ENV, "").strip()
    if value.lower() in ("off", "0", "none"):
        return None
    if value:
        return Path(value)
    return None if testmode.under_tests() else LOG_PATH  # 跑測試不碰正式紀錄


def log_event(path, event, now=None, max_bytes=None, **fields):
    """追加一行 JSONL。path 是 None 就不記。任何失敗都吞掉，只記一行 warning（不影響桌寵）。回傳有沒有寫進去。"""
    if not path:
        return False
    now = time.time() if now is None else float(now)
    try:
        stamp = datetime.datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")
        row = {"ts": stamp, "at": round(now, 1), "event": str(event), **fields}
        line = json.dumps(row, ensure_ascii=False) + "\n"
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        limit = LOG_MAX_BYTES if max_bytes is None else int(max_bytes)
        try:
            if path.stat().st_size + len(line.encode("utf-8")) > limit:
                os.replace(path, path.with_name(path.name + ".1"))
        except FileNotFoundError:
            pass
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
    except Exception as exc:  # noqa: BLE001 - 紀錄寫不進去不能讓桌寵停
        key = str(path)
        if key not in _log_warned:
            _log_warned.add(key)
            LOG.warning("pet presence log write failed (%s)", type(exc).__name__)
        return False
    _log_warned.discard(str(path))
    return True


def log_app(cfg, seen):
    """紀錄裡的前景程式名：「讀前景程式名稱」開著、不在「不要提到」名單才記；標題一律不記。"""
    app = ((seen or {}).get("app") or "").lower()
    if not app or (cfg or {}).get("apps") != "on" or app in (cfg or {}).get("never", ()):
        return ""
    return app[:80]


class Tracker:
    """記憶體裡的狀態機：手動狀態、目前狀態、目前程式從什麼時候開始。update() 回傳這一輪發生的事件。
    狀態或原因一變，就追加一行到紀錄檔（log_path；None＝照 default_log_path()，False＝不記）。"""

    def __init__(self, log_path=None):
        self.state, self.reason, self.since = "nearby", "start", time.time()
        self.manual = {"mode": "auto", "until": None, "asked": False}
        self.app, self.app_since = "", None
        self.away_since = None
        self.last_tick = None
        self.switches = 0  # log 只記次數
        self.idle = None  # 最近一次讀到的「幾秒沒碰鍵鼠」（泡泡等他停手用）
        self.fullscreen = False  # 最近一次讀到的全螢幕旗標（紀錄用）
        self.log_path = default_log_path() if log_path is None else (log_path or None)

    def note(self, event, now=None, **fields):
        """記一筆泡泡／開視窗事件（附上當下狀態、原因、全螢幕旗標）。不記文字內容。"""
        return log_event(self.log_path, event, now, state=self.state, reason=self.reason,
                         fullscreen=bool(self.fullscreen), manual=self.manual.get("mode"), **fields)

    def set_manual(self, mode, now, hours=None):
        if mode == "auto":
            self.manual = {"mode": "auto", "until": None, "asked": False}
        elif mode == "dnd":
            self.manual = {"mode": "dnd", "until": now + int(hours or 1) * 3600, "asked": False}
        elif mode in ("away", "here"):
            self.manual = {"mode": mode, "until": None, "asked": False}

    def manual_view(self, now):
        mode, until = self.manual["mode"], self.manual["until"]
        left = max(0, int((until - now) / 60)) if until else None
        return {"mode": mode, "minutes_left": left}

    def decide(self, cfg, seen, now, last_line=None, slept=False):
        """(狀態, 原因)：結束用電腦 > 勿擾、全螢幕 > 手動 > 推測。"""
        if cfg.get("using") == "off":
            return "away", "off"
        if self.manual["mode"] == "dnd" and self.manual["until"] and now >= self.manual["until"]:
            self.set_manual("auto", now)
        state, reason = infer(cfg, seen, now, last_line, slept)
        mode = self.manual["mode"]
        if mode == "dnd":
            return ("away", "dnd") if state == "away" else ("nearby", "dnd")
        if reason == "fullscreen":
            return state, reason
        if mode == "away":
            return "away", "manual"
        if mode == "here":
            return ("away", reason) if reason in ("locked", "asleep") else ("active", "manual")
        return state, reason

    def update(self, cfg, seen, now, last_line=None):
        """跑一輪；回傳事件 [(名稱, 資料)]：sleep、wake、back（離開秒數）、segment（上個程式, 分鐘, 新程式）、ask_back。"""
        poll = int(cfg.get("poll") or 30)
        prev = self.last_tick
        slept = prev is not None and now - prev > max(180, poll * 4)  # 電腦睡過一覺
        self.last_tick = now
        events = []
        if self.manual["mode"] == "away" and not self.manual["asked"] and seen and \
                not seen.get("locked") and (seen.get("idle") or 1e9) < poll:
            self.manual["asked"] = True
            events.append(("ask_back", None))
        state, reason = self.decide(cfg, seen, now, last_line, slept)
        self.fullscreen = bool((seen or {}).get("fullscreen"))
        if state != self.state or reason != self.reason:
            idle = (seen or {}).get("idle")
            try:
                idle_min = int(cfg.get("idle_min") or 0)
            except (TypeError, ValueError):
                idle_min = None
            log_event(self.log_path, "state", now, **{
                "from": self.state, "to": state, "prev_reason": self.reason, "reason": reason,
                "app": log_app(cfg, seen), "fullscreen": self.fullscreen,
                "idle": None if idle is None else int(idle), "idle_min": idle_min,
                "manual": self.manual.get("mode")})
        if state != self.state:
            self.switches += 1
            if state == "away":
                # 離開的起點：睡過一覺＝上一輪；閒置／手機訊號＝最後一次鍵鼠（不然要多離開 idle_min 才算回來）
                idle = (seen or {}).get("idle") or 0
                self.away_since = prev if slept else now - (idle if reason in ("idle", "phone") else 0)
                events.append(("sleep", None))
            elif self.state == "away":
                gone = now - (self.away_since or now)
                events.append(("wake", None))
                if state == "active" and gone >= int(cfg["back_after"]) * 60:
                    events.append(("back", int(gone)))
            self.state, self.reason, self.since = state, reason, now
        self.reason = reason
        self.idle = (seen or {}).get("idle")
        events += self._track_app(cfg, seen, now)
        return events

    def _track_app(self, cfg, seen, now):
        if self.state != "active" or not seen or cfg.get("apps") != "on":
            self.app, self.app_since = "", None
            return []
        app = (seen.get("app") or "").lower()
        if not app or app == self.app:
            return []
        out = []
        if self.app and self.app_since and now - self.app_since >= int(cfg["busy_min"]) * 60:
            out.append(("segment", (self.app, int((now - self.app_since) / 60), app)))
        self.app, self.app_since = app, now
        return out


# ---------- 小日常（舊那批寫好的 routine，idle_tick 照用） ----------

POOL_KEY = "pet_murmur_pool"  # inner_settings：{"at": 秒, "whisper": [...], "dream": [...]}


def pool(db, sender):
    """夥伴寫好的那批碎碎念／夢話；沒有或壞掉回 {}。"""
    import json
    import line_inner  # noqa: PLC0415
    try:
        data = json.loads(line_inner.setting(db, sender, POOL_KEY, "") or "{}")
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


# ---------- 勿擾／玩遊戲時先記著，結束後補講（學 MerZlin pet/proactive QuietState，MIT，見 NOTICES；記著的是她決定要說的那句，
# 由 PetRuntime.hold／hold_tick 管） ----------
HOLD_TTL = 2 * 3600  # 勿擾結束後兩小時內沒講出來就丟掉（太舊了）


def typing(cfg, tracker):
    """設定「停手一下才冒」開著、而且他幾秒內還在打字／動滑鼠（學 Bai-Cute：使用者停手 8 秒後才開口）。
    讀不到閒置秒數就不擋。"""
    idle = getattr(tracker, "idle", None)
    if (cfg or {}).get("bubble_pause", "off") != "on" or idle is None:
        return False
    return idle < int(cfg.get("pause_sec") or 8)


def quiet_reason(tracker, cfg=None):
    """現在是勿擾（dnd）、玩遊戲（game，全螢幕）還是正在打字（typing，要開「停手一下才冒」）；都不是回 None。"""
    if tracker.manual.get("mode") == "dnd" or tracker.reason == "dnd":
        return "dnd"
    if tracker.reason == "fullscreen":
        return "game"
    if typing(cfg, tracker):
        return "typing"
    return None


SAID_KEEP = 30  # 桌寵記最近冒過的幾句（只在記憶體，health 看得到）


# ---------- 今天主動了幾次（面板顯示） ----------

def quota_today(db, sender, now):
    """今天 Discord 主動訊息幾則、桌寵泡泡幾次；主動訊息共用冷卻幾分鐘、還要等幾分鐘。只讀次數，不設上限。"""
    import math  # noqa: PLC0415
    import line_deliver  # noqa: PLC0415
    start = line_deliver.day_start(now)
    out = {"discord": line_deliver.proactive_count(db, sender, "discord", start, line_deliver.HEARTBEAT_KIND),
           "app": line_deliver.proactive_count(db, sender, "app", start, line_deliver.HEARTBEAT_KIND),
           "web": line_deliver.proactive_count(db, sender, "web", start, line_deliver.HEARTBEAT_KIND),
           "pet": line_deliver.proactive_count(db, sender, line_deliver.PET_CHANNEL, start)}
    gap = int(line_deliver.setting(db, sender, "proactive_gap"))
    last = db.execute("SELECT max(at) FROM proactive_log WHERE sender=?", (sender,)).fetchone()[0]
    if not out["web"]:  # 聊天頁沒送過就不列
        del out["web"]
    out["gap"] = gap
    out["wait"] = max(0, math.ceil((last + gap * 60 - now) / 60)) if last is not None else 0
    out["text"] = quota_text(out)
    return out


def quota_text(quota):
    if quota["gap"]:
        wait = f"（還要等 {quota['wait']} 分）" if quota.get("wait") else "（現在可以）"
        rest = f"主動訊息至少隔 {quota['gap']} 分{wait}"
    else:
        rest = "主動訊息間隔不限"
    app = f"、App 訊息 {quota['app']} 則" if quota.get("app") else ""
    app += f"、聊天頁訊息 {quota['web']} 則" if quota.get("web") else ""
    return f"今天她主動：Discord 訊息 {quota['discord']} 則{app}、桌寵泡泡 {quota['pet']} 次；{rest}"


# ---------- 心情 → 動作 ----------

def mood_anim(cfg, category):
    """對照表找動作名；沒有或空白回 None（只留待機）。先照原字比（他可以在表裡自己加字），
    她沒選動作（mood_note 的 pet_pose）就待機，不從她寫的字去猜。"""
    table = {name.strip(): anim.strip() for name, _, anim in
             (line.partition("=") for line in reversed(tuple(cfg.get("mood_map", ()))))}
    return table.get(category) or None

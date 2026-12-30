"""通道層：上層只講「文字、按鈕清單、附件、輸入中」，每個平台怎麼送在這裡。

- Button／Attachment／Limits：和平台無關的資料形狀。
- IgTransport：原本 send() 的 Instagram 分支（純文字、卡片轉文字）。
- DiscordTransport：送出用現有 httpx 打 Discord REST；收訊在 discord_gateway.py。這裡不 import discord，
  預設關（設定頁「系統和花費」的開關，環境變數 DISCORD_ENABLED 可覆寫）；沒有 DISCORD_TOKEN 就 disabled。
- transports 表：一個主人（principal）可以有 LINE 身分、之後的 Discord 身分；記憶和設定跟著 principal 走。
  既有資料全部對到 LINE 身分（principal＝現在的 LINE 主人 ID），不搬資料、不改主鍵。
  migrate() 可以重跑（INSERT OR IGNORE）；unmigrate() 刪掉這張表就回到原狀（沒有別的表被動過）。
"""
import array
import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import random
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass

import httpx

import ui_discord
import line_menu
import reply_pacing

LOG = logging.getLogger("buddy.transport")  # 往上傳到 buddy（line-app.log）
DAY = 24 * 60 * 60
DISCORD_ENABLED = os.getenv("DISCORD_ENABLED", "0") == "1"  # 環境變數硬開（覆寫設定頁）；預設關
DISCORD_ENV = os.getenv("DISCORD_ENABLED", "").strip()       # "1"／"0"＝環境變數覆寫；沒設就照設定頁
DISCORD_MARK = "discord_enabled"                             # 設定頁開關存在 care_marks（和評測等全域開關同一張表）


def discord_locked():
    """環境變數有設 DISCORD_ENABLED=0/1 時，設定頁的開關改不動（照環境變數）。"""
    return DISCORD_ENV in ("0", "1")


def discord_setting(db):
    """設定頁存的 Discord 開關（沒存過、沒有表、db 是 None 都是關）。"""
    if db is None:
        return False
    try:
        row = db.execute("SELECT value FROM care_marks WHERE name=?", (DISCORD_MARK,)).fetchone()
    except Exception:  # noqa: BLE001 - 還沒建表（測試用的小資料庫）：當關
        return False
    return bool(row) and str(row[0]) == "1"


def discord_enabled(db=None):
    """Discord 這次要不要開：環境變數覆寫優先，否則照設定頁；預設關。開了 app 才延後 import discord_gateway。"""
    if discord_locked():
        return DISCORD_ENV == "1"
    return discord_setting(db)


# ---------- 文字切段（LINE、Discord 以 UTF-16 單位、IG 以 UTF-8 位元組） ----------

def _size(text, unit):
    # LINE 以 UTF-16 單位計算 5000 字上限；Instagram 以 UTF-8 位元組計算。
    return len(text.encode("utf-16-le")) // 2 if unit == "utf16" else len(text.encode("utf-8"))


def _fit(text, budget, unit):
    """回傳 text 開頭在 budget 內的最長片段（不拆開字元）。"""
    if _size(text, unit) <= budget:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if _size(text[:mid], unit) <= budget:
            low = mid
        else:
            high = mid - 1
    return text[:low]


def _split_point(head):
    """在後半段找自然的斷點：空行 > 換行 > 句末標點 > 空白；找不到回 -1。"""
    half = len(head) // 2
    for pattern in ("\n\n", "\n"):
        index = head.rfind(pattern)
        if index >= half:
            return index
    best = max((head.rfind(mark) for mark in "。！？；!?;"), default=-1)
    if best >= half:
        return best + 1
    index = head.rfind(" ")
    return index if index >= half else -1


URL_SPAN = re.compile(r"https?://[^\s<>「」『』（）()]+")


def _outside_url(text, cut):
    """斷點落在網址中間（網址裡的 ? 或硬切）就往前移到網址開頭，網址整條留到下一段；網址本身比一段還長才只好切。"""
    for match in URL_SPAN.finditer(text, 0, cut + 2048):
        if match.start() < cut < match.end() and match.start() > 0:
            return match.start()
    return cut


def split_parts(text, limit, unit="bytes", max_parts=4, reserve=0):
    """切成最多 max_parts 段（每段 ≤ limit - reserve），回傳 (parts, 放不下的剩餘文字)。"""
    parts = []
    remaining = text.strip()
    while remaining and len(parts) < max_parts:
        head = _fit(remaining, limit - reserve, unit)
        if len(head) == len(remaining):
            parts.append(head)
            return parts, ""
        point = _split_point(head)
        cut = _outside_url(remaining, point if point > 0 else len(head))
        head = head[:cut]
        parts.append(head.rstrip())
        remaining = remaining[len(head):].lstrip()
    return parts, remaining


CUT_NOTE = "\n\n（太長了，後面先省略。）"


def message_parts(text, limit, chat_title, unit="bytes"):
    """一次送完的版本（IG）：超過 4 段時最後一段註明後面省略了；chat_title=None（深度研究報告）不加。"""
    tail = CUT_NOTE if chat_title else ""
    parts, rest = split_parts(text, limit, unit)
    if not rest:
        return parts
    parts, _ = split_parts(text, limit, unit, reserve=_size(tail, unit))
    if tail:
        parts[-1] = parts[-1] + tail
    return parts


class DeepAnswer(str):
    """深度研究結果：一定要給完整版（Discord 太長改附檔），不加「後面省略」。"""


class Bubbles(list):
    """聊天泡泡（Discord）：每段送成一則訊息，不合成一則。LINE 不用這個（LINE 的段落 list 本來就一段一則）。"""


def card_text(message):
    """卡片錯過 reply 時間時的文字版：保留標題、內文與按鈕名稱（按鈕本身已失效）。"""
    if not isinstance(message, dict):
        return str(message or "")
    if message.get("type") == "text":
        return message.get("text") or ""
    lines = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                lines.append(node["text"])
            elif node.get("type") == "button":
                label = (node.get("action") or {}).get("label")
                if label:
                    lines.append(f"・{label}")
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(message.get("contents"))
    body = "\n".join(line for line in lines if line.strip())
    head = message.get("altText") or "卡片"
    return f"{head}\n{body}\n（卡片按鈕已失效，請再點一次「選單」開新的。）".strip() if body else \
        f"{head}\n（卡片已過期，請再點一次「選單」開新的。）"


class SenderName(str):
    """LINE sender：名字本身是字串，icon 是頭像網址（只收 https，空白＝用官方帳號的頭像）。"""
    icon = ""

    def payload(self):
        return {"name": str(self), **({"iconUrl": self.icon} if self.icon else {})}


def sender_label(name):
    """LINE 訊息的 sender.name：最多 20 字、不能含「LINE」字樣；不合格就不換名字（頭像也不換）。"""
    icon = str(getattr(name, "icon", "") or "")
    name = " ".join(str(name or "").split())[:20]
    if not name or "line" in name.lower():
        return ""
    out = SenderName(name)
    out.icon = icon if icon.startswith("https://") and len(icon) <= 2000 and not any(c.isspace() for c in icon) else ""
    return out


# ---------- 和平台無關的形狀 ----------

@dataclass(frozen=True)
class Button:
    """kind：say＝按了就當成使用者打了 value；command＝送回白名單指令 value（LINE postback／Discord custom_id）；
    link＝開網址 value。native：從 LINE 動作轉來的就留著原樣，LINE 送出時原封不動（逐 byte 相同）。"""
    kind: str
    label: str
    value: str
    native: object = None

    @classmethod
    def say(cls, text):
        return cls("say", text, text)

    @classmethod
    def command(cls, label, command):
        return cls("command", label, command)

    @classmethod
    def link(cls, label, url):
        return cls("link", label, url)

    @classmethod
    def from_line(cls, action):
        """LINE 的 action dict（line_menu.postback、message、uri）→ Button，保留原樣。"""
        kind = action.get("type")
        if kind == "postback":
            data = str(action.get("data") or "")
            value = data.removeprefix(line_menu.POSTBACK_PREFIX)
            return cls("command", action.get("label", ""), value, action)
        if kind == "uri":
            return cls("link", action.get("label", ""), action.get("uri", ""), action)
        return cls("say", action.get("label", ""), action.get("text", ""), action)


@dataclass(frozen=True)
class Attachment:
    kind: str  # audio／image／file（file 只有 Discord 送：DSH 回傳的檔案、長答案的 .md，LINE 不理）
    url: str
    duration: int = 0  # 音訊毫秒（LINE 要）
    name: str = ""     # file：附件檔名（已過濾路徑字元）
    mime: str = ""     # file：MIME
    data: bytes = b""  # file：內容（Discord 直接上傳）


@dataclass(frozen=True)
class Limits:
    part: int           # 每則文字上限
    unit: str           # utf16／bytes
    parts: int          # 一次回覆的文字段數（LINE 留一則給語音或圖）
    max_messages: int   # 一次最多幾則（0＝不限）
    buttons: int        # 每則最多幾顆按鈕（0＝沒有按鈕）
    row: int = 0        # 每列幾顆（Discord）


LINE_LIMITS = Limits(part=4900, unit="utf16", parts=4, max_messages=5, buttons=13)  # 看結果、舊答案切段還照這個
IG_LIMITS = Limits(part=950, unit="bytes", parts=4, max_messages=0, buttons=0)
# Discord 每則 2000 字：用 UTF-16 單位算（emoji 算 2），比 Discord 自己的算法保守，一定不會超過
DISCORD_LIMITS = Limits(part=2000, unit="utf16", parts=0, max_messages=0, buttons=25, row=5)
APP_LIMITS = Limits(part=20000, unit="utf16", parts=0, max_messages=0, buttons=25)  # 按鈕由 xl_app 換成一次性代號


@dataclass(frozen=True)
class Caps:
    """平台能力宣告：app 看能力、不看平台名稱。LINE 的分支照舊，只是放寬到同樣有這個能力的平台。"""
    controls: bool = False      # 選單、卡片、快速道、看結果、工作模式、回饋等控制功能
    cards: bool = True          # 原生卡片（LINE Flex）；False 的話卡片轉成文字＋按鈕
    edit: bool = False          # 能改已送出的訊息（處理中→答案、停用舊按鈕、標出按了哪顆）
    home: str = ""              # 設定、對話共用哪個通道的那一份（Discord 對到 LINE 主人）
    routes: bool = False        # 設定卡、系統通知送另一個頻道（Discord #設定）
    brain: bool = False         # 指令層沒接住的一般的話交大腦


HOME = "line"  # 主人的設定、對話、提醒存在哪個名下（資料庫裡現有的列都是這個名字；LINE 退場也不改，只是個鑰匙）

CAPS = {
    "line": Caps(controls=True),
    "ig": Caps(),
    "discord": Caps(controls=True, cards=False, edit=True, home=HOME, routes=True, brain=True),
    "app": Caps(controls=True, cards=False, home=HOME, brain=True),  # 手機 App，和 Discord 同一份設定、同一個腦
    "web": Caps(controls=True, cards=False, home=HOME, brain=True),  # 電腦上的聊天網頁：和 App 一樣
    "pet": Caps(home=HOME),  # 桌寵是她的身體，設定、對話和 Discord／LINE 同一份
}


def caps(name):
    """平台名稱 → 能力；不認得的當最小能力（IG 那樣只收發文字）。"""
    return CAPS.get(getattr(name, "name", name), Caps())


def home_name(name):
    """home_key 用的通道名：Discord → line（同一份設定、工作模式、語音、模型、對話）；其他照自己。"""
    name = getattr(name, "name", name)
    return caps(name).home or name


def card_parts(message):
    """LINE 卡片（Flex／帶 quickReply 的文字）→ (文字, [Button])：給沒有原生卡片的平台畫成文字加按鈕。
    文字照卡片裡的順序；按鈕：卡片內的 button、quickReply、pinnedQuickReply（看結果），重複的只留一顆。"""
    if not isinstance(message, dict):
        return str(message or ""), []
    lines, buttons, seen = [], [], set()

    def add(action):
        if not isinstance(action, dict) or not action.get("label"):
            return
        button = Button.from_line(action)
        key = (button.kind, button.value)
        if key in seen or not str(button.value or "").strip():
            return
        seen.add(key)
        buttons.append(button)

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                lines.append(node["text"])
            elif node.get("type") == "button":
                add(node.get("action"))
            for key, value in node.items():
                if key != "action" and isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    pinned = (message.get("pinnedQuickReply") or {}).get("action")
    if pinned:
        add(pinned)
    if message.get("type") == "text":
        text = message.get("text") or ""
    else:
        walk(message.get("contents"))
        text = "\n".join(line for line in lines if line.strip()) or (message.get("altText") or "")
    for item in (message.get("quickReply") or {}).get("items") or ():
        add((item or {}).get("action"))
    return text, buttons


class Transport:
    """平台介面。上層呼叫 send()（文字、按鈕、附件、名字）與 typing()；其他平台細節不往上漏。"""
    name = ""
    limits = None

    def __init__(self, channel):
        self.channel = channel

    def headers(self):
        return {"Authorization": f"Bearer {self.channel.token}"}

    async def send(self, http, job, body, title, **kwargs):
        raise NotImplementedError

    async def typing(self, http, address):
        return None


# ---------- 按鈕在卡片裡的樣子（卡片格式沿用 LINE 的，App 照這個畫） ----------

def action_of(button):
    if button.native is not None:
        return button.native
    if button.kind == "command":
        return line_menu.postback(button.label, button.value)
    if button.kind == "link":
        return {"type": "uri", "label": button.label, "uri": button.value}
    return {"type": "message", "label": button.label[:20], "text": button.value[:300]}


def item_of(button):
    return {"type": "action", "action": action_of(button)}


class Nowhere(Transport):
    """LINE 整個關掉了；認不得的通道也在這裡：不連任何地方，回 False＝沒送到，呼叫的人照舊暫存。"""
    limits = LINE_LIMITS

    async def send(self, http, job, body, title, **_):
        LOG.warning("nothing to send to on %s", getattr(self.channel, "name", "?"))
        return False


# ---------- Instagram ----------

class IgTransport(Transport):
    name = "ig"
    limits = IG_LIMITS

    async def send(self, http, job, body, title, **_):
        """IG 只送純文字：段落接回一段、卡片轉文字；24 小時窗外不送。按鈕、附件、名字都不支援。"""
        if time.time() >= job["sent_at"] + DAY - 60:
            return False
        endpoint = f"https://graph.instagram.com/{self.channel.version}/{self.channel.account}/messages"
        text = body
        if isinstance(text, list):
            text = "\n".join(text)
        elif isinstance(text, dict):
            text = card_text(text)
        headers = self.headers()
        for part in message_parts(text, self.limits.part, None if isinstance(text, DeepAnswer) else title):
            response = await http.post(endpoint, headers=headers, json={
                "recipient": {"id": job["sender"]}, "message": {"text": part},
            })
            response.raise_for_status()
        return True


# ---------- Discord（前置：送出走 REST，收訊在 discord_gateway.py） ----------

DISCORD_API = "https://discord.com/api/v10"
DISCORD_AGENT = "DiscordBot (https://localhost, 1.0)"  # Discord 要求 User-Agent 是 DiscordBot (網址, 版本) 格式
DISCORD_MAX_PARTS = 10   # 一次回覆最多切幾則（Discord 沒有則數上限，這裡防止超長答案洗版）
DISCORD_MAX_FILES = 10   # 每則訊息最多 10 個附件
DISCORD_ID_LIMIT = 100   # custom_id 上限 100 字
DISCORD_LABEL = 80       # 按鈕文字上限 80 字
SAY_CACHE_SIZE = 500
SAY_CACHE = {}           # 太長放不進 custom_id 的按鈕：短 key → 原句／指令。記憶體一份，sqlite 一份（重啟後照樣能按）
SAY_DB = {"db": None}    # bind_say_cache 綁的 DB（line_archive 那個）；沒綁就只有記憶體
SAY_TABLE = """CREATE TABLE IF NOT EXISTS discord_say_cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    created_at REAL NOT NULL)"""
TYPING_STOP = {}         # event_id → asyncio.Event（答案送出時 typing_stop 叫停續打的「輸入中…」）
DISCORD_FILES = {"image": ("chart", ".png", "image/png"), "audio": ("voice", ".m4a", "audio/mp4")}
DISCORD_LONG_HEAD = 3    # 超過 DISCORD_MAX_PARTS 則的長答案只貼前 3 則，完整內容附 .md
DISCORD_LONG_NOTE = "\n\n（內容很長，先貼前面一段；完整內容在附件「{name}」。）"
DISCORD_DOC_NAMES = ("answer.md", "deep-research.md")
DISCORD_TOO_LARGE = "（附件太大，Discord 收不下，這次只送文字。）"
DISCORD_SENT_SIZE = 200  # 記住最近幾則帶按鈕的訊息（停用舊按鈕、標出按了哪顆用；只在這個程序裡）
DISCORD_SENT = {}        # message_id → {"address", "rows", "card"}
DISCORD_LAST = {}        # 頻道 ID → 最後一則帶按鈕的聊天訊息 ID（下一則送出後把它的按鈕停用）
DISCORD_COUNT = {}       # 頻道 ID → 她在這個頻道送了幾則，只增不清（他回「好」時比對：上一則是不是那張清單）
PRESSED_STYLE = 3        # 按過的那顆標綠色（Discord 沒有 LINE 的 displayText）
# 分段節奏：泡泡一則一則送，中間先送「輸入中…」再等一下（越長等越久）。數值都從設定頁來（discord_routes.pacing）
PACE_JITTER = 0.1          # 每則的等待再上下浮動 10%（不要每則都一樣久）；設定頁 discord_pace_jitter 的預設
PACE_TYPING_TIMEOUT = 2.0  # 「輸入中」最多等這麼久；超過就不等它（訊息照送）
PACE_RANDOM = random.Random()
DISCORD_HEARD = {}         # 頻道 ID → 主人最後一次在這個頻道傳訊息（或按按鈕）的時間（time.time）
DISCORD_WAITING = {}       # 頻道 ID → 有幾個 send 在排隊等這個頻道
DISCORD_WAKE = {}          # 頻道 ID → 正在等的 asyncio.Event（新訊息進來就叫醒，剩下的不再等）
_LANES = {}                # 頻道 ID → (event loop, asyncio.Lock)：同一個頻道一次只有一個 send 在送，不會穿插
# 防重送。nonce＋enforce_nonce（openclaw）：同一則重送時 Discord 回原本那則，不會發兩次；
# 另外同一個頻道 8 秒內內容一樣的純文字（≥10 字）只送一次（dsh-qq-waifu 的出站去重）
DISCORD_DEDUPE_WINDOW = 8.0
DISCORD_DEDUPE_MIN = 10
DISCORD_RECENT = {}        # 頻道 ID → [(送出時間, 內容指紋, 訊息 ID, 哪一次 send)]
# 打字殘影。還在路上的「輸入中」請求，最後一則送出前先等它們落地；最後一則送出後到他下一則之前不再打
TYPING_INFLIGHT = {}       # 頻道 ID → {asyncio.Future}
TYPING_HUSH = {}           # 頻道 ID → 最後一則送出的時間（time.time）；這之後不再送「輸入中」，直到他又傳訊息
TYPING_SETTLE = 3.0        # 最後一則前最多等在路上的「輸入中」幾秒
TYPING_HUSH_MAX = 60.0     # 最多安靜這麼久（保險：之後的回覆照常能打）
# Discord 原生語音訊息（flags 8192＝IS_VOICE_MESSAGE；ogg/opus 48kHz＋波形）
VOICE_FLAG = 8192
SILENT_FLAG = 4096  # SUPPRESS_NOTIFICATIONS：訊息照樣在，不推播、不出聲
VOICE_NAME = "voice-message.ogg"
VOICE_WAVEFORM = 256       # 波形最多 256 個 byte（openclaw WAVEFORM_SAMPLES）


def _waveform(samples):
    """openclaw generateWaveformFromPcm：分成 256 段，每段平均絕對值換成 0～255，base64。沒有樣本就給一條假的波。"""
    import math  # noqa: PLC0415
    if not samples:
        return base64.b64encode(bytes(round(128 + 64 * math.sin(i / VOICE_WAVEFORM * math.pi * 8))
                                      for i in range(VOICE_WAVEFORM))).decode()
    step = max(1, len(samples) // VOICE_WAVEFORM)
    out = []
    for i in range(min(VOICE_WAVEFORM, len(samples))):
        chunk = samples[i * step:(i + 1) * step]
        avg = sum(abs(v) for v in chunk) / len(chunk) if chunk else 0
        out.append(min(255, round(avg / 32767 * 255)))
    return base64.b64encode(bytes(out)).decode()


def ogg_voice(path):
    """m4a → Discord 語音訊息要的 ogg/opus 48kHz（ffmpeg 的 libopus，不開視窗）＋秒數＋波形。
    暫存放系統暫存區、用完就刪。做不到回 None（呼叫的人退回 m4a 附件）。"""
    import line_voice  # noqa: PLC0415 - 和 LINE 語音共用同一個 ffmpeg
    exe = line_voice.ffmpeg()
    if not path or not exe:
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with tempfile.TemporaryDirectory(prefix="xl-dcvoice-") as folder:
            target = os.path.join(folder, VOICE_NAME)
            subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path), "-vn", "-sn", "-dn",
                            "-ar", "48000", "-c:a", "libopus", "-b:a", "64k", "-f", "ogg", target],
                           check=True, capture_output=True, timeout=60, creationflags=flags)
            pcm = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-i", str(path), "-vn",
                                  "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", "8000", "pipe:1"],
                                 check=True, capture_output=True, timeout=60, creationflags=flags).stdout
            with open(target, "rb") as handle:
                data = handle.read()
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.info("discord voice convert failed (%s)", type(exc).__name__)
        return None
    if not data:
        return None
    samples = array.array("h")
    samples.frombytes(pcm[:len(pcm) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    duration = round(len(samples) / 8000, 2) if samples else 1.0
    return data, max(duration, 0.1), _waveform(samples)


@dataclass(frozen=True)
class Humane:
    """一次聊天回覆的擬人選項（全部預設關＝跟以前一樣）。
    quote：Discord＝要引用的訊息 ID、LINE＝quoteToken；turn：reply_pacing.Turn（第一則最早什麼時候送）；
    carry：被打斷時剩下的泡泡不送、留給下一輪；clean_typing：最後一則送出後不留「輸入中」；voice_native：語音用原生語音訊息；
    silent：Discord 這則不響通知。"""
    quote: str = ""
    turn: object = None
    carry: bool = False
    clean_typing: bool = False
    voice_native: bool = False
    silent: bool = False


@dataclass(frozen=True)
class Pacing:
    """一次回覆的節奏。delay＝字數 × ms_per_char，夾在 [min_s, max_s]，再加 ±jitter；全部加起來不超過 total_s。"""
    ms_per_char: float = 60
    min_s: float = 0.8
    max_s: float = 4.0
    total_s: float = 10.0
    jitter: float = PACE_JITTER

    def delay(self, text, rng=None):
        low = max(0.0, float(self.min_s))
        high = max(low, float(self.max_s))
        base = min(max(len(str(text or "").strip()) * max(0.0, float(self.ms_per_char)) / 1000.0, low), high)
        swing = max(0.0, float(self.jitter))
        if swing:
            base *= 1 + (rng or PACE_RANDOM).uniform(-swing, swing)
        return max(0.0, base)


def note_incoming(address, now=None):
    """主人在這個頻道傳了新訊息（或按了按鈕）：正在分段送的回覆不再等，剩下的直接送完。"""
    address = str(address or "")
    if not address:
        return
    DISCORD_HEARD[address] = time.time() if now is None else now
    TYPING_HUSH.pop(address, None)  # 他又傳了：新的回覆照常顯示「輸入中」
    _wake(address)


def _wake(address):
    for event in list(DISCORD_WAKE.get(address) or ()):
        event.set()


def interrupted(address, since):
    """主人在這則問題之後又傳了東西（只看他，不看排隊的別的回覆）：「沒講完的留到下一輪」用。"""
    heard = DISCORD_HEARD.get(str(address or ""))
    try:
        return heard is not None and float(heard) > float(since or 0)
    except (TypeError, ValueError):
        return False


def _fingerprint(text):
    text = str(text or "")
    return f"{len(text)}:{text[:40]}:{text[-40:]}"  # dsh-qq-waifu 的 key：長度＋頭 40＋尾 40


def recent_duplicate(address, payload, now=None, batch=None):
    """這則純文字 8 秒內是不是剛送過一樣的（重送、上層重跑）；是就回之前那則的訊息 ID，不是回 ""。
    同一次 send（batch 一樣）裡的泡泡不互相比：同一則回覆裡兩個泡泡內容一樣是她自己要講的，不是重送。"""
    if set(payload) - {"content", "allowed_mentions", "nonce", "enforce_nonce"}:
        return ""  # 帶按鈕、附件、embed、引用的不去重（內容一樣也可能是故意的）
    text = str(payload.get("content") or "")
    if len(text.strip()) < DISCORD_DEDUPE_MIN:
        return ""
    now = time.time() if now is None else now
    key = _fingerprint(text)
    for at, seen, message_id, sent_in in DISCORD_RECENT.get(str(address), ()):
        if seen == key and now - at <= DISCORD_DEDUPE_WINDOW and (batch is None or sent_in != batch):
            return message_id or "dup"
    return ""


def note_sent(address, payload, message_id, now=None, batch=None):
    now = time.time() if now is None else now
    rows = [row for row in DISCORD_RECENT.get(str(address), ()) if now - row[0] <= DISCORD_DEDUPE_WINDOW]
    if "content" in payload:
        rows.append((now, _fingerprint(payload.get("content")), str(message_id or ""), batch))
    DISCORD_RECENT[str(address)] = rows[-20:]


def typing_hushed(address, now=None):
    at = TYPING_HUSH.get(str(address or ""))
    if at is None:
        return False
    if (time.time() if now is None else now) - at > TYPING_HUSH_MAX:
        TYPING_HUSH.pop(str(address or ""), None)
        return False
    return True


def _track_typing(address, future):
    pending = TYPING_INFLIGHT.setdefault(str(address), set())
    pending.add(future)

    def done(fut):
        pending.discard(fut)
        if not pending and TYPING_INFLIGHT.get(str(address)) is pending:
            TYPING_INFLIGHT.pop(str(address), None)
        if not fut.cancelled():
            fut.exception()  # 取出例外，不留「Task exception was never retrieved」

    future.add_done_callback(done)
    return future


async def settle_typing(address, limit=TYPING_SETTLE):
    """等還在路上的「輸入中」落地（最多 limit 秒）：落在最後一則之後就會多顯示 10 秒。"""
    pending = [fut for fut in TYPING_INFLIGHT.get(str(address), ()) if not fut.done()]
    if pending:
        await asyncio.wait(pending, timeout=limit)


def hurried(address, since):
    """這次回覆要不要趕快送完：主人在這則問題之後又傳了東西，或有別的訊息在排隊等這個頻道。"""
    heard = DISCORD_HEARD.get(address)
    try:
        newer = heard is not None and float(heard) > float(since or 0)
    except (TypeError, ValueError):
        newer = False
    return newer or DISCORD_WAITING.get(address, 0) > 0


@contextlib.asynccontextmanager
async def lane(address):
    """同一個頻道一次只送一份回覆（分段送到一半時，別的回覆排在後面，不會穿插）。
    有人在排隊就叫醒正在等的那份，讓它不再等、趕快送完。鎖跟著 event loop（測試每次 asyncio.run 都是新的）。"""
    loop = asyncio.get_running_loop()
    entry = _LANES.get(address)
    if entry is None or entry[0] is not loop:
        entry = _LANES[address] = (loop, asyncio.Lock())
    lock = entry[1]
    if lock.locked():
        DISCORD_WAITING[address] = DISCORD_WAITING.get(address, 0) + 1
        _wake(address)
        try:
            await lock.acquire()
        finally:
            left = DISCORD_WAITING.get(address, 1) - 1
            if left > 0:
                DISCORD_WAITING[address] = left
            else:
                DISCORD_WAITING.pop(address, None)
    else:
        await lock.acquire()
    try:
        yield
    finally:
        lock.release()


class Delivered:
    """DiscordTransport.send 的回傳：當 True 用（和 LINE 的 bool 一樣），另外帶送出的訊息 ID（跳轉連結、改訊息用）。
    unsent：被打斷時沒送出去的泡泡文字（Humane.carry 開著才會有）。"""

    def __init__(self, address, ids, unsent=()):
        self.address, self.ids, self.unsent = address, list(ids), list(unsent)

    def __bool__(self):
        return True

    @property
    def last(self):
        return self.ids[-1] if self.ids else ""


def _remember(message_id, address, rows, card):
    if not message_id or not rows:
        return
    DISCORD_SENT.pop(message_id, None)
    DISCORD_SENT[message_id] = {"address": address, "rows": rows, "card": card}
    while len(DISCORD_SENT) > DISCORD_SENT_SIZE:
        DISCORD_SENT.pop(next(iter(DISCORD_SENT)))


def forget_sent():
    """清掉這個程序記得的 Discord 按鈕訊息（重新連線、測試用）。"""
    DISCORD_SENT.clear()
    DISCORD_LAST.clear()
    DISCORD_HEARD.clear()
    DISCORD_RECENT.clear()
    TYPING_HUSH.clear()


def bind_say_cache(db):
    """太長的按鈕 key 也存進 sqlite（discord_say_cache 表），重啟後舊訊息上的按鈕照樣能按。建表失敗就只用記憶體。"""
    try:
        with db:
            db.execute(SAY_TABLE)
    except Exception as exc:  # noqa: BLE001 - DB 不能寫：退回只用記憶體
        LOG.info("discord say cache not persisted (%s)", type(exc).__name__)
        return False
    SAY_DB["db"] = db
    return True


def cache_put(key, value):
    SAY_CACHE.pop(key, None)
    SAY_CACHE[key] = value
    while len(SAY_CACHE) > SAY_CACHE_SIZE:
        SAY_CACHE.pop(next(iter(SAY_CACHE)))
    db = SAY_DB["db"]
    if db is None:
        return
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO discord_say_cache VALUES (?, ?, ?)", (key, value, time.time()))
            db.execute("""DELETE FROM discord_say_cache WHERE key NOT IN
                          (SELECT key FROM discord_say_cache ORDER BY created_at DESC LIMIT ?)""", (SAY_CACHE_SIZE,))
    except Exception as exc:  # noqa: BLE001 - 存不進去：這個程序裡還是能按
        LOG.info("discord say cache write skipped (%s)", type(exc).__name__)


def cache_get(key):
    value = SAY_CACHE.get(key)
    if value is not None or SAY_DB["db"] is None:
        return value
    try:
        row = SAY_DB["db"].execute("SELECT value FROM discord_say_cache WHERE key=?", (key,)).fetchone()
    except Exception:  # noqa: BLE001 - 還沒建表、DB 壞了：當不認得
        return None
    return row[0] if row else None


def typing_watch(event_id):
    """登記一個續打的「輸入中…」；回傳叫停用的 Event（同一個 event_id 再登記就換掉舊的、舊的也停）。"""
    event_id = str(event_id or "")
    event = asyncio.Event()
    if event_id:
        old = TYPING_STOP.pop(event_id, None)
        if old is not None:
            old.set()
        TYPING_STOP[event_id] = event
    return event


def typing_stop(event_id):
    """答案要送出了（或這筆結束了）：叫停這筆的續打。沒登記過就什麼都不做。"""
    event = TYPING_STOP.pop(str(event_id or ""), None)
    if event is not None:
        event.set()
    return event is not None


def typing_release(event_id, event):
    """續打結束（任何原因）：登記拿掉（只拿掉自己那個，換過的不動）。"""
    event_id = str(event_id or "")
    if TYPING_STOP.get(event_id) is event:
        TYPING_STOP.pop(event_id, None)


def card_select(message):
    """卡片裡掛在列上的 postback（模型清單）→ [Button]（command，原本選的那個 native 帶 {"default": True}）。"""
    return [Button("command", label, command, {"default": True} if chosen else None)
            for label, command, chosen in ui_discord.select_items(message)]


def disabled_rows(rows, pressed=None, *, keep=False):
    """components 換成停用版；pressed（custom_id）那顆標綠。keep＝卡片：只標綠，其他照樣能按。"""
    out = []
    for row in rows or ():
        items = []
        for item in row.get("components") or ():
            item = dict(item)
            if pressed is not None and item.get("custom_id") == pressed and item.get("type") == 2:
                item["style"] = PRESSED_STYLE  # select（type 3）沒有 style
            if not keep and item.get("style") != 5:  # 連結按鈕不會過期，留著
                item["disabled"] = True
            items.append(item)
        out.append({"type": 1, "components": items})
    return out


class DiscordRateLimits:
    """Discord REST 照 route 限速。抄 discord.py 2.7.1 `discord/http.py` 的做法
    （https://github.com/Rapptz/discord.py ，MIT；Route.key＋major_parameters、Ratelimit.update、_bucket_hashes、
    global 429）：每個「method＋路徑樣板＋頻道」一桶，讀 X-RateLimit-Remaining／Reset-After／Bucket；
    桶用完（Remaining=0）先等到重置再送，不是送了吃 429 才等；全域 429 時所有請求一起等。
    不直接用它的 HTTPClient：那個綁 aiohttp 和它自己的登入流程，這裡的送出、nonce、測試都是 httpx。
要等超過 max_wait 就不先等、照送，交給 429 那一段（照舊放棄、交給上層）。"""

    _SNOWFLAKE = re.compile(r"/\d{15,22}(?=/|$)")
    _CHANNEL = re.compile(r"/channels/(\d{15,22})")

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.hashes = {}   # route key → Discord 給的 X-RateLimit-Bucket
        self.buckets = {}  # bucket key → (remaining, 重置的 clock 時間)
        self.global_until = 0.0

    @classmethod
    def route(cls, method, url):
        """('POST /channels/{id}/messages', '<頻道 ID>')：路徑裡的 ID 換成樣板，頻道 ID 是 major parameter。"""
        path = urllib.parse.urlsplit(str(url)).path
        major = cls._CHANNEL.search(path)
        return f"{method.upper()} {cls._SNOWFLAKE.sub('/{id}', path)}", major.group(1) if major else ""

    def key(self, method, url):
        route, major = self.route(method, url)
        return f"{self.hashes.get(route, route)}:{major}"

    def wait(self, method, url) -> float:
        """送之前要先等幾秒（0＝不用等）。"""
        now = self.clock()
        wait = max(0.0, self.global_until - now)
        remaining, reset_at = self.buckets.get(self.key(method, url), (None, 0.0))
        if remaining is not None and remaining <= 0 and reset_at > now:
            wait = max(wait, reset_at - now)
        return wait

    def update(self, method, url, response):
        headers = getattr(response, "headers", None) or {}
        route, major = self.route(method, url)
        bucket = headers.get("x-ratelimit-bucket")
        if bucket:
            self.hashes[route] = bucket
        now = self.clock()
        if response.status_code == 429:  # 全域的另外記；這一桶自己的重置照下面的 header（Discord 的 429 也帶）
            after = DiscordTransport.retry_after(response)
            body_global = False
            try:
                body_global = bool(response.json().get("global"))
            except Exception:  # noqa: BLE001 - body 不是 JSON
                pass
            if body_global or str(headers.get("x-ratelimit-global", "")).lower() == "true" \
                    or headers.get("x-ratelimit-scope") == "global":
                self.global_until = max(self.global_until, now + after)
        remaining = headers.get("x-ratelimit-remaining")
        reset_after = headers.get("x-ratelimit-reset-after")
        if remaining is None or reset_after is None:
            return
        try:
            self.buckets[self.key(method, url)] = (int(float(remaining)), now + float(reset_after))
        except ValueError:
            return


DISCORD_RATE = DiscordRateLimits()  # 同一個 bot token 一份（整個程序共用）


def _job_field(job, key):
    try:
        return job[key]
    except (KeyError, IndexError, TypeError):
        return None


class DiscordTransport(Transport):
    """Discord 送出（REST，用現有的 httpx）：文字照 2000 字切段、Button → components、附件走 multipart、typing、
    429 照 retry_after 重試、5xx 有限重試。job["reply"] 放的是要回的 Discord 頻道 ID（收訊時由 discord_gateway 填）。
    沒有 token 就 disabled：send 回 False、typing 什麼都不做，不報錯、不影響 LINE。這裡不 import discord。"""
    name = "discord"
    limits = DISCORD_LIMITS
    retries = 3        # 5xx、連不上：最多再試 3 次
    rate_retries = 5   # 429：最多再等 5 次
    max_wait = 60.0    # retry_after 超過這個秒數就不等了（交給上層記失敗）
    backoff_cap = 8.0  # 5xx、連不上的退避上限（秒）
    rate = DISCORD_RATE  # 照 route 的限速桶（測試換一份新的）
    rand = staticmethod(random.random)  # full jitter 用（測試換成固定值）

    async def sleep(self, seconds):  # 測試換成假的
        await asyncio.sleep(seconds)

    def backoff(self, attempt):
        """5xx、連不上的退避：AWS「Exponential Backoff And Jitter」的 full jitter，
        random(0, min(cap, 2**(n-1)))，多個請求同時失敗時不會同一秒一起重打。"""
        return self.rand() * min(self.backoff_cap, 2 ** (attempt - 1))

    @property
    def enabled(self):
        return bool(getattr(self.channel, "token", ""))

    def headers(self):
        return {"Authorization": f"Bot {self.channel.token}", "User-Agent": DISCORD_AGENT}

    # ----- 按鈕 -----

    @staticmethod
    def custom_id(button):
        """command → LINE 同一套 postback data（buddy:…，收到時走同一份白名單）；
        say → "say:" + 原句（放不下 100 字就存雜湊）；link 沒有 custom_id。"""
        if button.kind == "console":  # 控制台：固定的白名單字串
            return button.value if button.value in ui_discord.CONSOLE_IDS else None
        if button.kind == "command":
            native = button.native if isinstance(button.native, dict) else {}
            data = native.get("data") or line_menu.POSTBACK_PREFIX + button.value
            action = ui_discord.modal_command(data.removeprefix(line_menu.POSTBACK_PREFIX))
            if action:  # 「等下一句」的按鈕改成跳 Modal（gateway 3 秒內直接回 type 9）
                return ui_discord.MODAL_PREFIX + action
            if len(data) <= DISCORD_ID_LIMIT:
                return data
            if line_menu.postback_prompt(data) is None:
                return None  # 白名單外的不放（收到時一樣會擋）
            key = "cmd#" + hashlib.sha256(data.encode("utf-8")).hexdigest()[:32]  # 模型 ID 太長：短 key
            cache_put(key, data)
            return key
        if button.kind == "say":
            value = str(button.value or "")
            if not value.strip():
                return None
            if len("say:" + value) <= DISCORD_ID_LIMIT:
                return "say:" + value
            key = "say#" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]
            cache_put(key, value)
            return key
        return None

    @staticmethod
    def resolve_custom_id(custom_id):
        """按鈕的 custom_id → 當成使用者送出的 prompt；不認得、不在白名單回 None（偽造的一律擋掉）。"""
        if not isinstance(custom_id, str) or not custom_id or len(custom_id) > DISCORD_ID_LIMIT:
            return None
        if custom_id.startswith("say:"):
            text = custom_id[4:]
        elif custom_id.startswith("say#"):
            text = cache_get(custom_id)
        elif custom_id.startswith("cmd#"):
            data = cache_get(custom_id)
            return line_menu.postback_prompt(data) if isinstance(data, str) else None
        elif custom_id.startswith((ui_discord.CONSOLE_PREFIX, ui_discord.MODAL_PREFIX)):
            return ui_discord.CONSOLE_PROMPTS.get(custom_id)  # modal:、con:mood／panel 由 gateway 直接回，不排隊
        else:
            prompt = line_menu.postback_prompt(custom_id)
            if prompt is None:
                import line_authz  # 延後 import：和 app 的 import 順序無關
                prompt = line_authz.approval_prompt(custom_id)  # 「✅ 照這樣做」
            return prompt
        if not isinstance(text, str) or not text.strip() or text.lstrip().startswith("\x01"):
            return None  # \x01 開頭是橋接內部指令，按鈕的 say 不能假冒
        return text

    @classmethod
    def component(cls, button):
        label = " ".join(str(button.label or "").split())[:DISCORD_LABEL] or "…"
        if button.kind == "link":
            url = str(button.value or "")
            if not url.startswith(("https://", "http://")) or len(url) > 512:
                return None
            return {"type": 2, "style": 5, "label": label, "url": url}
        custom_id = cls.custom_id(button)
        if custom_id is None:
            return None
        return {"type": 2, "style": 1 if button.kind in ("command", "console") else 2, "label": label,
                "custom_id": custom_id}

    @classmethod
    def select_rows(cls, options, rows=4):
        """一串 command 選項 → select menu 的 action row；每個最多 25 個選項，最多 rows 個（剩下的列給按鈕）。
        選項的 value 和按鈕的 custom_id 一樣（太長就是短 key）；select 自己的 custom_id 是 pick:<序號>。"""
        items = []
        for button in options or ():
            value = cls.custom_id(button)
            if value is None or value.startswith(ui_discord.MODAL_PREFIX):
                continue
            label = " ".join(str(button.label or "").split())[:ui_discord.SELECT_LABEL] or "…"
            option = {"label": label, "value": value}
            if isinstance(button.native, dict) and button.native.get("default"):
                option["default"] = True
            if all(item["value"] != value for item in items):
                items.append(option)
        out = []
        for index in range(0, len(items), ui_discord.SELECT_MAX):
            if len(out) >= rows:
                break
            chunk = items[index:index + ui_discord.SELECT_MAX]
            out.append({"type": 1, "components": [{
                "type": 3, "custom_id": f"{ui_discord.SELECT_PREFIX}{len(out)}",
                "placeholder": "選一個…" if not out else f"選一個…（第 {len(out) + 1} 組）",
                "min_values": 1, "max_values": 1, "options": chunk}]})
        return out

    def components(self, buttons=(), pin=None, settings=None, cap=None):
        """順序和 LINE 一樣：pin（看結果）最前、按鈕、settings（⚙️ 設定／☰ 功能）最後。
        每列 5 顆、最多 5 列（25 顆）；放不下時 settings 仍留在最後。同一則訊息裡 custom_id 不能重複。"""
        cap = self.limits.buttons if cap is None else max(0, cap)
        rendered, seen = [], set()
        ordered = ([pin] if pin is not None else []) + list(buttons or ())
        tail = self.component(settings) if settings is not None else None
        for button in ordered:
            item = self.component(button)
            if item is None:
                continue
            key = item.get("custom_id") or ("url", item.get("url"), item["label"])
            if key in seen:
                continue
            seen.add(key)
            rendered.append(item)
        if tail is not None and (tail.get("custom_id") or ("url", tail.get("url"), tail["label"])) not in seen:
            rendered = rendered[:cap - 1] + [tail]
        rendered = rendered[:cap]
        row = self.limits.row
        return [{"type": 1, "components": rendered[i:i + row]} for i in range(0, len(rendered), row)]

    # ----- 文字與附件 -----

    @staticmethod
    def labelled(pieces, names=()):
        """每段前面加上來源名稱（粗體）；空段原樣留著。"""
        out = []
        for index, piece in enumerate(pieces):
            name = " ".join(str(names[index] if index < len(names or ()) else "").split())[:32]
            out.append(f"**{name}**\n{piece}" if name and piece.strip() else piece)
        return out

    def joined(self, body, names=()):
        pieces = [str(part) for part in body] if isinstance(body, list) else [str(body or "")]
        return "\n\n".join(piece.strip() for piece in self.labelled(pieces, names) if piece.strip())

    def document(self, body, names=()):
        """長答案（切起來超過 DISCORD_MAX_PARTS 則）或深度研究報告 → (.md 檔, 是不是太長)；其他回 (None, False)。
        .md 是送出去的全文（已經過 app.send 的金鑰遮蔽），檔名固定，不含任何使用者內容。"""
        if isinstance(body, dict):
            return None, False
        text = self.joined(body, names)
        if not text:
            return None, False
        deep = isinstance(body, DeepAnswer)
        _, rest = split_parts(text, self.limits.part, self.limits.unit, max_parts=DISCORD_MAX_PARTS)
        if not rest and not deep:
            return None, False
        return (DISCORD_DOC_NAMES[1 if deep else 0], (text + "\n").encode("utf-8"), "text/markdown"), bool(rest)

    def head(self, body, names, doc_name):
        """太長的答案：只貼前 DISCORD_LONG_HEAD 則，最後一則附「完整內容在附件」。"""
        text = self.joined(body, names)
        note = DISCORD_LONG_NOTE.format(name=doc_name)
        parts, _ = split_parts(text, self.limits.part, self.limits.unit, max_parts=DISCORD_LONG_HEAD,
                               reserve=_size(note, self.limits.unit))
        parts[-1] += note
        return parts

    def texts(self, body, title, names=()):
        """body（字串、LINE 已切好的段落 list、或卡片 dict）→ 每則 ≤ 2000 字的文字。卡片先轉文字，embed 由 messages() 做。"""
        if isinstance(body, dict):
            pieces = [card_parts(body)[0]]  # 卡片：文字照留，按鈕由 messages() 接到 components
        elif isinstance(body, list):
            pieces = [str(part) for part in body]
        else:
            pieces = [str(body or "")]
        labelled = self.labelled(pieces, names)
        limit, unit = self.limits.part, self.limits.unit
        if isinstance(body, Bubbles):  # 泡泡：每段一則；太長的那段自己再切，總數最多 DISCORD_MAX_PARTS
            out = []
            for piece in (piece.strip() for piece in labelled):
                if piece:
                    out.extend(split_parts(piece, limit, unit, max_parts=DISCORD_MAX_PARTS)[0])
            if len(out) <= DISCORD_MAX_PARTS:
                return out  # 放不下就照一般長文合起來切（下面），不丟字
        text = "\n\n".join(piece.strip() for piece in labelled if piece.strip())
        if not text:
            return []
        parts, rest = split_parts(text, limit, unit, max_parts=DISCORD_MAX_PARTS)
        if rest:  # 太長：最後一則註明後面省略了（和 IG／LINE 一樣）
            tail = "" if isinstance(body, DeepAnswer) or not title else CUT_NOTE
            parts, _ = split_parts(text, limit, unit, max_parts=DISCORD_MAX_PARTS, reserve=_size(tail, unit))
            parts[-1] += tail
        return parts

    @staticmethod
    def local_file(attachment):
        """圖表／語音的公開網址（/chart/<token>.png、/voice/<token>.m4a）→ 本機檔案路徑；不是本機產生的回 None。"""
        match = re.search(r"/(chart|voice)/([A-Za-z0-9_-]{1,128})\.(png|m4a)(?:\?|$)", str(attachment.url or ""))
        if not match:
            return None
        try:
            if match.group(1) == "chart" and match.group(3) == "png":
                import line_chart
                return line_chart.file_for(match.group(2))
            if match.group(1) == "voice" and match.group(3) == "m4a":
                import line_voice
                return line_voice.file_for(match.group(2))
        except Exception as exc:  # noqa: BLE001 - 找不到檔就改附網址
            LOG.info("discord attachment lookup failed (%s)", type(exc).__name__)
        return None

    def files(self, attachments=()):
        """附件 → ([(檔名, bytes, MIME)], [讀不到本機檔、改成貼網址的 URL])。語音排第一個（和 LINE 一樣先聽），
        再來圖片，最後是 kind="file" 的檔案（bytes 已經在 attachment.data，檔名由橋接整理過）。"""
        order = {"audio": 0, "image": 1, "file": 2}
        ordered = sorted(attachments or (), key=lambda a: order.get(a.kind, 3))
        out, links, used = [], [], set()
        for attachment in ordered:
            if attachment.kind == "file":
                data = attachment.data
                if not isinstance(data, (bytes, bytearray)) or not data or len(out) >= DISCORD_MAX_FILES:
                    continue
                name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", str(attachment.name or "")).strip(" .")[:120]
                name = name or f"file-{len(out) + 1}"
                stem, dot, ext = name.rpartition(".")
                base, count = (stem, f".{ext}") if dot and stem else (name, ""), 2
                while name.lower() in used:
                    name = f"{base[0]}-{count}{base[1]}"
                    count += 1
                used.add(name.lower())
                out.append((name, bytes(data), str(attachment.mime or "") or "application/octet-stream"))
                continue
            spec = DISCORD_FILES.get(attachment.kind)
            if spec is None:
                continue
            path = self.local_file(attachment)
            data = None
            if path:
                try:
                    with open(path, "rb") as handle:
                        data = handle.read()
                except OSError:
                    data = None
            if data is None or len(out) >= DISCORD_MAX_FILES:
                if str(attachment.url or "").startswith("https://"):
                    links.append(attachment.url)
                continue
            name = f"{spec[0]}-{len(out) + 1}{spec[1]}"
            used.add(name.lower())
            out.append((name, data, spec[2]))
        return out, links

    def messages(self, body, title, *, buttons=(), pin=None, settings=None, attachments=(), names=(), embed=False,
                 selects=()):
        """組出要 POST 的每一則：[(payload dict, files list)]。按鈕和附件都放在最後一則。
        卡片 dict：卡片裡的按鈕排在前面，再接 buttons。卡片 dict 或 embed=True 的卡片文字畫成一則 embed
        （第一行標題、其他描述），按鈕接在下面；selects（模型清單）畫成 select menu，排在按鈕上面。"""
        if isinstance(body, dict):
            selects = list(selects or ()) or card_select(body)
            buttons = card_parts(body)[1] + list(buttons or ())
        flex = isinstance(body, dict) and body.get("type") != "text"  # 帶 quickReply 的一般回答照舊是文字
        if (embed or flex) and not attachments and not isinstance(body, list):
            text = card_parts(body)[0] if isinstance(body, dict) else str(body or "")
            menus = self.select_rows(selects)
            rows = self.components(buttons, pin, settings, cap=(5 - len(menus)) * self.limits.row)
            payload = {"embeds": [ui_discord.embed(text)], "allowed_mentions": {"parse": []}}
            if menus or rows:
                payload["components"] = menus + rows
            return [(payload, [])]
        doc, too_long = self.document(body, names)
        files, links = self.files(attachments)
        if doc is not None:  # 全文 .md 一定要附上；附件滿了就讓出最後一個位置；和 DSH 回傳的檔同名就換個名字
            taken = {name.lower() for name, _, _ in files[:DISCORD_MAX_FILES - 1]}
            if doc[0] in taken:
                doc = ("full-" + doc[0],) + doc[1:]
            files = files[:DISCORD_MAX_FILES - 1] + [doc]
        texts = self.head(body, names, doc[0]) if too_long else self.texts(body, title, names)
        if links:
            texts = texts or [""]
            joined = "\n".join(links)
            if len(texts[-1]) + 1 + len(joined) <= self.limits.part:
                texts[-1] = (texts[-1] + "\n" + joined).strip()
            else:
                texts.append(joined[:self.limits.part])
        rows = self.components(buttons, pin, settings)
        if not texts and (files or rows):
            texts = [""]
        out = []
        for index, text in enumerate(texts):
            payload = {"content": text, "allowed_mentions": {"parse": []}}  # 模型輸出不能 @everyone
            last = index == len(texts) - 1
            attached = files if last else []
            if last and rows:
                payload["components"] = rows
            if attached:
                payload["attachments"] = [{"id": i, "filename": name} for i, (name, _, _) in enumerate(attached)]
            if not payload["content"]:
                del payload["content"]
            out.append((payload, attached))
        return out

    # ----- HTTP -----

    async def request(self, http, method, url, *, safe_retry=False, **kwargs):
        """送一次 REST：429 照 retry_after 等（不超過 max_wait），5xx 和連不上最多再試 retries 次。
        讀取逾時這類「可能已送出」的錯誤不重試，交給上層（避免重複發同一則）；
        safe_retry（訊息帶了 nonce＋enforce_nonce）時才重試：Discord 認得同一個 nonce，送過就回原本那則。"""
        attempts = limits = 0
        waited = False  # 剛照 429 的 retry_after 等過：這一圈不再照桶等一次
        while True:
            ahead = 0.0 if waited else self.rate.wait(method, url)
            waited = False
            if 0 < ahead <= self.max_wait:  # 這一桶用完了（或全域 429）：先等到重置再送，不連打
                LOG.info("discord %s bucket empty; waiting %.1fs", method, ahead)
                await self.sleep(ahead)
            try:
                response = await http.request(method, url, headers=self.headers(), **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if attempts >= self.retries:
                    raise
                attempts += 1
                LOG.info("discord %s not connected (%s); retry %d", method, type(exc).__name__, attempts)
                await self.sleep(self.backoff(attempts))
                continue
            except (httpx.ReadTimeout, httpx.RemoteProtocolError) as exc:
                if not safe_retry or attempts >= self.retries:
                    raise
                attempts += 1
                LOG.info("discord %s no answer (%s); retry %d with the same nonce", method, type(exc).__name__,
                         attempts)
                await self.sleep(self.backoff(attempts))
                continue
            self.rate.update(method, url, response)
            if response.status_code == 429:
                wait = self.retry_after(response)
                if limits >= self.rate_retries or wait > self.max_wait:
                    LOG.warning("discord rate limited (%.1fs); giving up", wait)
                    return response
                limits += 1
                await self.sleep(wait)
                waited = True
                continue
            if 500 <= response.status_code < 600 and attempts < self.retries:
                attempts += 1
                LOG.info("discord %s %s; retry %d", method, response.status_code, attempts)
                await self.sleep(self.backoff(attempts))
                continue
            return response

    @staticmethod
    def retry_after(response):
        """429 要等幾秒：body 的 retry_after（秒，可有小數）優先，沒有就看 Retry-After header，都沒有等 1 秒。"""
        try:
            value = float(response.json().get("retry_after"))
        except Exception:  # noqa: BLE001 - body 不是 JSON 或沒有欄位
            try:
                value = float(response.headers.get("retry-after", "1"))
            except ValueError:
                value = 1.0
        return max(value, 0.0)

    async def post_message(self, http, address, payload, files=()):
        """發一則。"""
        url = f"{DISCORD_API}/channels/{address}/messages"
        if "nonce" not in payload:
            payload = {**payload, "nonce": secrets.token_hex(12), "enforce_nonce": True}  # 最多 25 字
        if files:
            parts = [(f"files[{i}]", (name, data, mime)) for i, (name, data, mime) in enumerate(files)]
            return await self.request(http, "POST", url, data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                                      files=parts, timeout=60, safe_retry=True)
        return await self.request(http, "POST", url, json=payload, timeout=25, safe_retry=True)

    def without_files(self, payload):
        """413 退回純文字：拿掉 attachments，內文後面接 DISCORD_TOO_LARGE（整則仍在 2000 字內）。nonce 換一把新的。"""
        plain = {key: value for key, value in payload.items() if key not in ("attachments", "nonce", "enforce_nonce")}
        note = DISCORD_TOO_LARGE
        content = str(plain.get("content") or "")
        if content:
            note = "\n\n" + note
            content = _fit(content, self.limits.part - _size(note, self.limits.unit), self.limits.unit)
        plain["content"] = content + note
        return plain

    async def patch_message(self, http, address, message_id, payload):
        url = f"{DISCORD_API}/channels/{address}/messages/{message_id}"
        return await self.request(http, "PATCH", url, json=payload, timeout=25)

    async def add_reaction(self, http, address, message_id, emoji) -> bool:
        """最佳努力對一則 Discord 訊息加上表情符號；失敗只記型別、不丟例外。"""
        if (not self.enabled or http is None or not emoji
                or not str(address or "").isdecimal() or not str(message_id or "").isdecimal()):
            return False
        encoded = urllib.parse.quote(str(emoji), safe="")
        url = f"{DISCORD_API}/channels/{address}/messages/{message_id}/reactions/{encoded}/@me"
        try:
            response = await self.request(http, "PUT", url, timeout=10)
            return 200 <= getattr(response, "status_code", 0) < 300
        except Exception as exc:  # noqa: BLE001 - 表情失敗不影響聊天回覆
            LOG.info("discord reaction skipped (%s)", type(exc).__name__)
            return False

    async def send(self, http, job, body, title, *, buttons=(), pin=None, settings=None, attachments=(),
                   names=(), edit=None, pace=None, embed=False, selects=(), humane=None, **_):
        """送到 job["reply"]（Discord 頻道 ID）。沒有 token 或沒有頻道就回 False（呼叫的人照「沒送到」處理）。
        push_fallback／reply_window 這些 LINE 參數 Discord 用不到，收下不理。非 2xx 會 raise（log 只記狀態碼）。
        edit：先送出的「處理中…」訊息 ID：第一則（沒有附件時）直接改成答案，不另發；改不了就照常發。
        pace（Pacing）：body 是泡泡（Bubbles）時，第一則馬上送，之後每則先送「輸入中…」再等一下才送。
        同一個頻道一次只送一份回覆（lane）；主人又傳了訊息、或有別的回覆在排隊，剩下的就不再等、直接送完。
        送出後把這個頻道上一則聊天訊息的按鈕停用（跟 LINE quick reply 一樣，舊的不能再按）。
        回傳 Delivered（當 True 用，帶訊息 ID）。
        humane：第一則最早什麼時候送、引用哪一則、
        被打斷時剩下的留給下一輪、最後一則後不留「輸入中」、語音改原生語音訊息。"""
        address = str(_job_field(job, "reply") or "")
        if not self.enabled or not address.isdecimal():
            return False
        async with lane(address):
            return await self._send(http, job, address, body, title, buttons=buttons, pin=pin, settings=settings,
                                    attachments=attachments, names=names, edit=edit,
                                    pace=pace if isinstance(body, Bubbles) else None, embed=embed, selects=selects,
                                    humane=humane)

    async def _send(self, http, job, address, body, title, *, buttons, pin, settings, attachments, names, edit,
                    pace, embed=False, selects=(), humane=None):
        card = isinstance(body, dict) or bool(embed)
        ids, unsent = [], []
        batch = object()  # 這一次 send 的記號：同一次裡的泡泡不互相去重
        since = _job_field(job, "received_at") or 0
        budget = float(pace.total_s) if pace is not None else 0.0
        state = {"typing": True}
        humane = humane or Humane()
        quote = str(humane.quote or "") if str(humane.quote or "").isdecimal() else ""
        plan = self.messages(body, title, buttons=buttons, pin=pin, settings=settings, attachments=attachments,
                             names=names, embed=embed, selects=selects)
        if humane.turn is not None:  # 讀完＋打完第一則才送（模型時間抵掉）
            first = next((p.get("content", "") for p, _ in plan if p.get("content")), "")
            wait = reply_pacing.floor_wait(reply_pacing.first_at(humane.turn, first))
            if wait > 0 and not interrupted(address, since):
                started = self.clock()
                if not typing_hushed(address):
                    await self.typing_pulse(http, address, min(wait, PACE_TYPING_TIMEOUT))
                left = wait - max(0.0, self.clock() - started)
                if left > 0:
                    await self.pause(address, left)
                reply_pacing.held(_job_field(job, "event_id"), self.clock() - started)
        if humane.voice_native:  # 語音先試原生語音訊息；成功就不再附 m4a，失敗照舊
            voice = next((a for a in attachments or () if a.kind == "audio"), None)
            voice_id = await self.voice_message(http, address, voice, quote) if voice is not None else ""
            if voice_id:
                ids.append(voice_id)
                quote = ""  # 引用已經掛在語音上
                attachments = [a for a in attachments if a is not voice]
                plan = self.messages(body, title, buttons=buttons, pin=pin, settings=settings,
                                     attachments=attachments, names=names, embed=embed, selects=selects)
        last_index = len(plan) - 1
        for index, (payload, files) in enumerate(plan):
            if index and humane.carry and interrupted(address, since):
                # 他又傳了，剩下沒講的不一次全送，留到下一輪；附件和按鈕還是送出去（不能丟）
                unsent = [p.get("content", "") for p, _ in plan[index:] if p.get("content")]
                tail_payload, tail_files = plan[-1]
                tail = {key: value for key, value in tail_payload.items() if key != "content"}
                LOG.info("discord reply interrupted; %d bubble(s) carried to the next turn", len(unsent))
                if not (tail_files or tail.get("components")):
                    break
                payload, files, last_index = tail, tail_files, index
            elif index and pace is not None:
                budget -= await self.pace_gap(http, address, payload.get("content", ""), pace, budget, since, state)
            if index == last_index and humane.clean_typing:
                await settle_typing(address)  # 還在路上的「輸入中」先落地，不然會落在最後一則之後
            response = None
            if index == 0 and edit and str(edit).isdecimal() and not files:
                patched = dict(payload)
                patched.setdefault("content", "")
                patched.setdefault("components", [])
                try:
                    response = await self.patch_message(http, address, str(edit), patched)
                    if response.status_code >= 400:
                        LOG.info("discord edit rejected (%s); posting instead", response.status_code)
                        response = None
                except httpx.HTTPError as exc:
                    LOG.info("discord edit failed (%s); posting instead", type(exc).__name__)
                    response = None
            if response is None:
                duplicate = recent_duplicate(address, payload, batch=batch) if not files else ""
                if duplicate:  # 8 秒內一樣的內容剛送過（上層重跑）：不再發一次
                    LOG.info("discord duplicate text skipped")
                    ids.append("" if duplicate == "dup" else duplicate)
                    if index == last_index:
                        break
                    continue
                if quote:
                    payload = {**payload, "message_reference": {"message_id": quote, "fail_if_not_exists": False}}
                    quote = ""  # 只有第一則引用
                if getattr(humane, "silent", False):
                    payload = {**payload, "flags": payload.get("flags", 0) | SILENT_FLAG}
                response = await self.post_message(http, address, payload, files)
                if response.status_code == 413 and files:  # 附件太大：改送純文字，附一句說明
                    LOG.warning("discord attachments too large (413); sending text only")
                    payload = self.without_files(payload)
                    response = await self.post_message(http, address, payload)
            if response.status_code >= 400:
                LOG.warning("discord send rejected (%s)", response.status_code)  # 回應可能回顯內容，只記狀態碼
            response.raise_for_status()
            message_id = self.message_id(response) or (str(edit) if index == 0 and edit else "")
            ids.append(message_id)
            note_sent(address, payload, message_id, batch=batch)
            DISCORD_COUNT[address] = DISCORD_COUNT.get(address, 0) + 1
            _remember(message_id, address, payload.get("components"), card)
            if index == last_index:
                break
        if humane.clean_typing:
            TYPING_HUSH[address] = time.time()  # 最後一則送出了：他下一則之前不再打「輸入中」
        await self.retire(http, address, ids, card)
        return Delivered(address, ids, unsent)

    async def send_voice(self, http, job, attachment, *, native=True):
        """文字送完之後單獨補一則語音（原生語音訊息；不行就附 m4a）。
        不走 send()：那條會把上一則聊天訊息的按鈕停用，可是語音就是同一則回話。"""
        address = str(_job_field(job, "reply") or "")
        if not self.enabled or not address.isdecimal():
            return False
        async with lane(address):
            message_id = await self.voice_message(http, address, attachment) if native else ""
            if not message_id:
                files, _ = self.files([attachment])
                if not files:
                    return False
                payload, files = self.messages("", "", attachments=[attachment])[0]
                response = await self.post_message(http, address, payload, files)
                response.raise_for_status()
                message_id = self.message_id(response)
        return Delivered(address, [message_id])

    async def voice_message(self, http, address, attachment, quote=""):
        """原生語音訊息（openclaw sendDiscordVoiceMessage 的流程）：轉 ogg/opus → 跟 Discord 要上傳網址 → PUT 檔案 →
        發一則 flags=8192 的訊息（不能帶文字）。任何一步失敗回 ""（呼叫的人照舊附 m4a）。需要 SEND_VOICE_MESSAGES 權限。"""
        path = self.local_file(attachment)
        if not path:
            return ""
        try:
            converted = await asyncio.to_thread(ogg_voice, path)
            if not converted:
                return ""
            data, duration, waveform = converted
            response = await self.request(http, "POST", f"{DISCORD_API}/channels/{address}/attachments", json={
                "files": [{"filename": VOICE_NAME, "file_size": len(data), "id": "0"}]}, timeout=25)
            if response.status_code >= 400:
                LOG.info("discord voice upload slot rejected (%s)", response.status_code)
                return ""
            slot = (response.json().get("attachments") or [{}])[0]
            upload_url, uploaded = str(slot.get("upload_url") or ""), str(slot.get("upload_filename") or "")
            if not upload_url.startswith("https://") or not uploaded:
                return ""
            put = await http.request("PUT", upload_url, content=data, headers={"Content-Type": "audio/ogg"},
                                     timeout=60)  # 預先簽好的上傳網址：不帶 Bot token
            if put.status_code >= 400:
                LOG.info("discord voice upload rejected (%s)", put.status_code)
                return ""
            payload = {"flags": VOICE_FLAG, "attachments": [{
                "id": "0", "filename": VOICE_NAME, "uploaded_filename": uploaded,
                "duration_secs": duration, "waveform": waveform}]}
            if quote:
                payload["message_reference"] = {"message_id": quote, "fail_if_not_exists": False}
            response = await self.post_message(http, address, payload)
            if response.status_code >= 400:
                LOG.info("discord voice message rejected (%s); sending m4a", response.status_code)
                return ""
            return self.message_id(response) or "voice"
        except Exception as exc:  # noqa: BLE001 - 原生語音只是加分，失敗就退回 m4a
            LOG.info("discord voice message failed (%s); sending m4a", type(exc).__name__)
            return ""

    # ----- 分段節奏 -----

    @staticmethod
    def clock():  # 測試換成假的
        return time.monotonic()

    async def pace_gap(self, http, address, text, pace, budget, since, state):
        """下一則泡泡送出前：「輸入中…」→ 等 delay 秒。回傳這次用掉多少秒（從 budget 扣）。
        主人又傳了訊息、有別的回覆在排隊、或 budget 用完：不送輸入中、不等，回 0。"""
        if budget <= 0 or hurried(address, since):
            return 0.0
        delay = min(pace.delay(text), budget)
        if delay <= 0:
            return 0.0
        started = self.clock()
        if state.get("typing"):
            state["typing"] = await self.typing_pulse(http, address, min(delay, PACE_TYPING_TIMEOUT))
        left = delay - max(0.0, self.clock() - started)
        if left > 0 and not hurried(address, since):
            await self.pause(address, left)
        return delay

    async def typing_pulse(self, http, address, timeout=PACE_TYPING_TIMEOUT):
        """分段用的「輸入中」：只送一次、不重試、不照 429 的 retry_after 等。任何失敗都吞掉、訊息照送。
        回傳這份回覆之後還要不要再送輸入中（429、401／403 就不再送；其他錯誤下一則再試）。"""
        if typing_hushed(address):
            return True  # 最後一則送出後到他下一則之前不打
        try:
            response = await _track_typing(address, asyncio.ensure_future(asyncio.wait_for(
                http.request("POST", f"{DISCORD_API}/channels/{address}/typing", headers=self.headers(),
                             timeout=max(0.1, timeout)),
                timeout=max(0.1, timeout))))
        except (asyncio.TimeoutError, httpx.HTTPError) as exc:
            LOG.info("discord pace typing skipped (%s)", type(exc).__name__)
            return True
        except Exception as exc:  # noqa: BLE001 - 只是外觀，絕不擋訊息
            LOG.info("discord pace typing skipped (%s)", type(exc).__name__)
            return True
        status = getattr(response, "status_code", 0)
        if status in (401, 403, 429):
            LOG.info("discord pace typing stopped (%s)", status)
            return False
        return True

    async def pause(self, address, seconds):
        """等 seconds 秒；主人在這個頻道傳了新訊息（note_incoming）或有別的回覆在排隊就提早醒來。不卡事件迴圈。"""
        if seconds <= 0:
            return
        event = asyncio.Event()
        waiters = DISCORD_WAKE.setdefault(address, set())
        waiters.add(event)
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        finally:
            waiters.discard(event)
            if not waiters:
                DISCORD_WAKE.pop(address, None)

    @staticmethod
    def message_id(response):
        try:
            value = response.json().get("id")
        except Exception:  # noqa: BLE001 - 沒有 body 就不記
            return ""
        return str(value) if value is not None and str(value).isdecimal() else ""

    async def retire(self, http, address, ids, card):
        """這個頻道上一則聊天訊息的按鈕改成停用（卡片不動：#設定 的卡片要能一直按）。失敗只記型別。"""
        if card:
            return
        previous = DISCORD_LAST.get(address)
        last = next((i for i in reversed(ids) if i and i in DISCORD_SENT), "")
        if last:
            DISCORD_LAST[address] = last
        if not previous or previous in ids or previous not in DISCORD_SENT:
            return
        info = DISCORD_SENT.pop(previous)
        if not last and DISCORD_LAST.get(address) == previous:
            DISCORD_LAST.pop(address, None)
        try:
            response = await self.patch_message(http, address, previous,
                                                {"components": disabled_rows(info["rows"])})
            if response.status_code >= 400:
                LOG.info("discord retire rejected (%s)", response.status_code)
        except httpx.HTTPError as exc:
            LOG.info("discord retire failed (%s)", type(exc).__name__)

    async def mark_pressed(self, http, address, message_id, custom_id):
        """按了按鈕之後，原訊息上那顆標綠；聊天訊息的其他按鈕一起停用，卡片的其他按鈕照樣能按。
        不是這個程序送出的訊息（重啟前的）就不動。"""
        message_id, address = str(message_id or ""), str(address or "")
        info = DISCORD_SENT.get(message_id)
        if not self.enabled or not info or info["address"] != address:
            return False
        rows = disabled_rows(info["rows"], custom_id, keep=info["card"])
        response = await self.patch_message(http, address, message_id, {"components": rows})
        if response.status_code >= 400:
            LOG.info("discord mark rejected (%s)", response.status_code)
            return False
        if not info["card"]:
            DISCORD_SENT.pop(message_id, None)
            if DISCORD_LAST.get(address) == message_id:
                DISCORD_LAST.pop(address, None)
        return True

    async def typing(self, http, address):
        """「輸入中」（約 10 秒，送出訊息就消失）；沒有 token 就不做。例外交給呼叫的人（只是外觀）。"""
        address = str(address or "")
        if not self.enabled or not address.isdecimal() or typing_hushed(address):
            return None
        response = await _track_typing(address, asyncio.ensure_future(
            self.request(http, "POST", f"{DISCORD_API}/channels/{address}/typing", timeout=5)))
        response.raise_for_status()
        return None


APP_SINK = {"send": None}  # App 開著時 xl_app_live 接上：async (job, body, text, attachments) → Delivered／False
WEB_SINK = {"send": None}  # 電腦上的聊天頁開著時 web_chat 接上，同一個樣子


class AppTransport(Transport):
    """手機 App。送出＝寫進收件匣（app_inbox），寫成功才算；App 沒開就是沒送到，不會落到 LINE。"""
    name = "app"
    limits, sink = APP_LIMITS, APP_SINK

    @staticmethod
    def whole(body, names=()):
        """長答案、深查報告的全文檔，和 Discord 附的那一份同一個規則。字在 App 不會切，這份是讓他存、轉給別人。"""
        doc, _ = DiscordTransport(None).document(body, names)
        return (Attachment("file", "", name=doc[0], mime=doc[2], data=doc[1]),) if doc else ()

    async def send(self, http, job, body, title, *, buttons=(), pin=None, attachments=(), names=(), **_):
        """text 是純文字版（舊手機只看這個）；按鈕、卡片照 LINE 的樣子放在 body，xl_app 再轉成 App 的。"""
        sink = self.sink["send"]
        attachments = (*(attachments or ()), *self.whole(body, names))
        text = card_parts(body)[0] if isinstance(body, dict) else "\n".join(body) if isinstance(body, list) else str(body or "")
        body = dict(body) if isinstance(body, dict) else {"type": "text", "text": text}
        items = [item_of(button) for button in buttons or ()]
        if items:
            body["quickReply"] = {"items": items + list((body.get("quickReply") or {}).get("items") or ())}
        if pin is not None:
            body["pinnedQuickReply"] = item_of(pin)
        if not sink or not (text or attachments):
            return False
        return await sink(job, body, text, **({"attachments": attachments} if attachments else {}))


class WebTransport(AppTransport):
    """電腦上的聊天頁。和 App 同一套，寫進那一頁。"""
    name = "web"
    sink = WEB_SINK


TRANSPORTS = {"ig": IgTransport, "discord": DiscordTransport, "app": AppTransport, "web": WebTransport}


def for_channel(channel):
    """依 channel.name 選平台；LINE 和不認得的都沒有地方送（Nowhere）。"""
    return TRANSPORTS.get(getattr(channel, "name", ""), Nowhere)(channel)


def discord_tasks(**_):
    """DISCORD_ENABLED 關著時 lifespan 的 Discord 位置：什麼都不起。開著時 app 改叫 discord_gateway.tasks()。"""
    return []


# ---------- 身分對應：transports 表 ----------

SCHEMA = """CREATE TABLE IF NOT EXISTS transports (
    principal TEXT NOT NULL,      -- 內部主人身分（現在一律是 LINE 主人 ID；設定、記憶都用它當主鍵）
    channel TEXT NOT NULL,        -- line／ig／discord
    address TEXT NOT NULL,        -- 這個平台上的 ID（LINE userId、之後 Discord 的頻道或使用者 ID）
    preferred INTEGER NOT NULL DEFAULT 0 CHECK (preferred IN (0, 1)),  -- 主動訊息優先走哪邊
    added_at REAL NOT NULL,
    PRIMARY KEY (channel, address))"""


def migrate(db, channels=None, now=None):
    """建表、把既有主人對到自己（principal＝原本的 sender，LINE 是主身分）。只新增，不改、不刪別的表；重跑結果一樣。"""
    now = time.time() if now is None else now
    with db:
        db.execute(SCHEMA)
        db.execute("CREATE INDEX IF NOT EXISTS transports_principal ON transports (principal, channel)")
        rows = [(row[0], row[1]) for row in db.execute("SELECT channel, sender FROM owners")]
        for channel in (channels or {}).values():
            if getattr(channel, "owner", "") and channel.name not in ("discord", "app", "web"):
                rows.append((channel.name, channel.owner))  # LINE_OWNER／IG_OWNER 設定值
        for name, sender in rows:
            db.execute("INSERT OR IGNORE INTO transports VALUES (?, ?, ?, ?, ?)",
                       (sender, name, sender, 1 if name == "line" else 0, now))


def unmigrate(db):
    """回退：刪掉 transports 表。其他表從沒被改過，所以刪了就是原狀。"""
    with db:
        db.execute("DROP TABLE IF EXISTS transports")


def link(db, principal, channel, address, preferred=False, now=None):
    """把一個平台身分對到 principal（配對 Discord 時用）；同一個平台身分重配會改指過去。"""
    with db:
        db.execute(SCHEMA)
        db.execute("""INSERT INTO transports VALUES (?, ?, ?, ?, ?)
                      ON CONFLICT(channel, address) DO UPDATE SET principal=excluded.principal,
                      preferred=excluded.preferred""",
                   (principal, channel, address, int(bool(preferred)), time.time() if now is None else now))


def _has_table(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transports'").fetchone())


def principal_for(db, channel, address):
    """平台身分 → principal；沒對應（或還沒 migrate）就是 address 自己（＝原本的行為）。"""
    if address and _has_table(db):
        row = db.execute("SELECT principal FROM transports WHERE channel=? AND address=?",
                         (channel, address)).fetchone()
        if row:
            return row[0]
    return address


def addresses(db, principal):
    """principal 在各平台的身分：[(channel, address, preferred)]，preferred 的排前面。"""
    if not _has_table(db):
        return []
    return [(row[0], row[1], bool(row[2])) for row in db.execute(
        "SELECT channel, address, preferred FROM transports WHERE principal=? ORDER BY preferred DESC, channel",
        (principal,))]

"""Fish Audio：夥伴的聲音（TTS）和聽寫（ASR），LINE「🔊 聽語音」和桌寵共用同一家、同一個聲音。

- 金鑰只從環境變數 FISH_AUDIO_KEY 讀（Line.ps1 從 line.clixml 解出來放進 bridge 這個程序）；不印、不寫 log。
- 每次呼叫記用量（TTS 算 UTF-8 位元組、ASR 算音檔秒數）在 fish_usage 表，設定頁和「查看餘額」換算成美元。
- 聽寫結果去掉 <|speaker:0|> 和 [愉悦] 這類標記（情緒標記另外回傳，不進大腦），再用 Windows 內建
  LCMapStringEx 轉成繁體（不用裝任何套件）。
- 失敗一律回 None、記原因代碼次數；log 不記文字內容。
- 互動用的逾時、Fish 念語音的 latency 和語速都從設定頁來（tuning()）；連線錯誤或 5xx 重試一次
  （4xx 不重試；402＝額度用完，last_error() 給設定頁和 LINE 看）。重試只在成功那一次記用量。
"""
import ctypes
import io
import logging
import os
import re
import secrets
import time
import wave
from email.parser import BytesParser
from email.policy import HTTP

import httpx

LOG = logging.getLogger("line_fish")
API = "https://api.fish.audio"
VOICE_ID = ""
TTS_MODELS = ("s2.1-pro", "s2.1-pro-free", "drama-3", "s2-pro", "s1")
ASR_MODELS = ("transcribe-1-pro", "transcribe-1")
# 美元／百萬 UTF-8 位元組（官方價目表 2026-11）；drama-3 到 11/30 是推廣價 10，之後 50
TTS_PRICE = {"s2.1-pro": 15.0, "s2.1-pro-free": 0.0, "drama-3": 50.0, "s2-pro": 15.0, "s1": 15.0}
PROMO = {"drama-3": ("2026-11-30", 10.0)}
ASR_PRICE_HOUR = 0.36  # 美元／音檔小時（transcribe-1 和 -pro 同價）
# 互動用（桌寵快捷鍵、LINE 🔊）：等太久不如先回文字。設定頁「語音＋看螢幕」可改（tts_timeout／asr_timeout）。
TTS_TIMEOUT = 20
ASR_TIMEOUT = 15
TIMEOUTS = ("10", "15", "20", "30", "60")
LATENCIES = ("balanced", "normal")  # balanced 比較快（同價）；normal 比較穩
SPEEDS = ("0.9", "0.95", "1.0", "1.05", "1.1")  # prosody.speed
TTS_LATENCY = "balanced"
TTS_SPEED = 1.0
# 只重試「沒送到／連不上」和 5xx；讀取逾時不重試（Fish 可能已經在念，重來只會多等一倍）
RETRY_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError, httpx.ReadError,
                httpx.WriteError, httpx.PoolTimeout)
ERROR_TEXT = {"no-credit": "Fish 額度用完了（402），要到 Fish 儲值後才能再念或聽寫",
              "no-key": "還沒有 Fish 金鑰", "no-voice": "還沒有填聲音 ID", "http-401": "Fish 金鑰被拒（401）", "http-403": "Fish 金鑰沒有權限（403）"}
_last = {"why": "", "at": 0.0}
TAG_RE = re.compile(r"<\|[^|>]{0,40}\|>")
EMOTION_RE = re.compile(r"[\[【(（]([^\[\]【】()（）\d]{1,8})[\]】)）]")
LCMAP_TRADITIONAL_CHINESE = 0x04000000
EXTRA_TRADITIONAL = str.maketrans({"么": "麼"})  # LCMapStringEx 沒轉到的常見字
# LCMapStringEx 是一字對一字，一簡多繁的字常轉錯（實測：游戲、之后、這周）。只修常見、不會誤傷的。
# 后：除了皇后這類，一律是「後」。里：除了公里這類，一律是「裡」。
HOU_RE = re.compile(r"(?<![皇王太天影歌母])后(?!羿)")
LI_RE = re.compile(r"(?<![公英海千萬鄰故華])里(?![長程民])")
ZHOU_RE = re.compile(r"(?<=[這上下每本一兩幾整隔前])周|周(?=[末一二三四五六日報記年休])")
PHRASE_TRADITIONAL = (
    ("游戲", "遊戲"), ("旅游", "旅遊"), ("游玩", "遊玩"), ("游客", "遊客"), ("導游", "導遊"), ("手游", "手遊"),
    ("網游", "網遊"), ("桌游", "桌遊"), ("頭發", "頭髮"), ("發型", "髮型"), ("理發", "理髮"), ("剪發", "剪髮"),
    ("染發", "染髮"), ("洗發", "洗髮"), ("吹發", "吹髮"), ("白發", "白髮"), ("面條", "麵條"), ("泡面", "泡麵"),
    ("拉面", "拉麵"), ("炒面", "炒麵"), ("面包", "麵包"), ("面粉", "麵粉"), ("吃面", "吃麵"), ("煮面", "煮麵"),
    ("肉面", "肉麵"), ("干凈", "乾淨"), ("干嘛", "幹嘛"), ("干什麼", "幹什麼"), ("干麼", "幹麼"), ("能干", "能幹"),
    ("餅干", "餅乾"), ("干燥", "乾燥"), ("吹干", "吹乾"), ("曬干", "曬乾"), ("擦干", "擦乾"), ("干杯", "乾杯"),
    ("干脆", "乾脆"), ("干活", "幹活"), ("沖突", "衝突"), ("沖動", "衝動"), ("沖刺", "衝刺"), ("沖浪", "衝浪"),
    ("沖過", "衝過"), ("沖出", "衝出"), ("手表", "手錶"), ("鐘表", "鐘錶"), ("表帶", "錶帶"), ("放松", "放鬆"),
    ("輕松", "輕鬆"), ("松了", "鬆了"), ("松口氣", "鬆口氣"), ("松開", "鬆開"), ("寬松", "寬鬆"), ("關系", "關係"),
    ("余額", "餘額"), ("剩余", "剩餘"), ("其余", "其餘"), ("多余", "多餘"), ("業余", "業餘"), ("借口", "藉口"),
    ("注冊", "註冊"), ("咨詢", "諮詢"), ("采訪", "採訪"), ("采購", "採購"), ("一只", "一隻"), ("兩只", "兩隻"),
    ("幾只", "幾隻"), ("臺", "台"),  # 口語用「台」
)


def fix_phrases(text):
    """LCMapStringEx 轉完再修一簡多繁：后→後、里→裡、周→週（看前後字）、再加常見詞。"""
    text = HOU_RE.sub("後", text)
    text = LI_RE.sub("裡", text)
    text = ZHOU_RE.sub("週", text)
    for wrong, right in PHRASE_TRADITIONAL:
        text = text.replace(wrong, right)
    return text


def key():
    return (os.getenv("FISH_AUDIO_KEY") or "").strip()


# ---------- 用量與花費 ----------

def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS fish_usage (day TEXT NOT NULL, kind TEXT NOT NULL, model TEXT NOT NULL, "
               "purpose TEXT NOT NULL, count INTEGER NOT NULL, units REAL NOT NULL, "
               "PRIMARY KEY(day, kind, model, purpose))")


def tts_rate(model, day):
    promo = PROMO.get(model)
    if promo and day <= promo[0]:
        return promo[1]
    return TTS_PRICE.get(model, TTS_PRICE["s2.1-pro"])


def cost(kind, model, units, day):
    """美元：tts 的 units 是位元組，asr 是秒。"""
    if kind == "tts":
        return units / 1_000_000 * tts_rate(model, day)
    return units / 3600 * ASR_PRICE_HOUR


def record(db, kind, model, units, purpose="", now=None):
    if db is None:
        return
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    try:
        init(db)
        with db:
            db.execute("INSERT INTO fish_usage VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT(day, kind, model, purpose) "
                       "DO UPDATE SET count=count+1, units=units+excluded.units",
                       (day, kind, model, purpose or "", float(units)))
    except Exception as exc:  # noqa: BLE001 - 記不到用量不影響說話
        LOG.warning("fish usage not recorded (%s)", type(exc).__name__)


def summary(db, prefix):
    """回 {tts:{count,bytes}, asr:{count,seconds}, usd}。"""
    out = {"tts": {"count": 0, "bytes": 0}, "asr": {"count": 0, "seconds": 0.0}, "usd": 0.0}
    if db is None:
        return out
    try:
        init(db)
        rows = db.execute("SELECT day, kind, model, count, units FROM fish_usage WHERE day LIKE ?",
                          (prefix + "%",)).fetchall()
    except Exception:  # noqa: BLE001
        return out
    for day, kind, model, count, units in rows:
        if kind == "tts":
            out["tts"]["count"] += count
            out["tts"]["bytes"] += int(units)
        else:
            out["asr"]["count"] += count
            out["asr"]["seconds"] += float(units)
        out["usd"] += cost(kind, model, units, day)
    out["usd"] = round(out["usd"], 4)
    return out


def today(db, now=None):
    return summary(db, time.strftime("%Y-%m-%d", time.localtime(now or time.time())))


def month(db, now=None):
    return summary(db, time.strftime("%Y-%m", time.localtime(now or time.time())))


def usage_text(db, now=None):
    """「查看餘額」和設定頁用的一行：本月 Fish 用量和花費。"""
    m = month(db, now)
    return (f"本月 Fish 語音 {m['tts']['count']} 次（{m['tts']['bytes']:,} 位元組）、聽寫 {m['asr']['count']} 次"
            f"（{m['asr']['seconds'] / 60:.1f} 分鐘），約 US${m['usd']:.2f}")


# ---------- 聽寫結果整理 ----------

def to_traditional(text):
    """Windows 內建 LCMapStringEx 簡轉繁；不是 Windows 或失敗就原樣回傳。"""
    if not text or os.name != "nt":
        return text or ""
    try:
        fn = ctypes.windll.kernel32.LCMapStringEx
        fn.argtypes = (ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_wchar_p,
                       ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        fn.restype = ctypes.c_int
        size = fn("zh-TW", LCMAP_TRADITIONAL_CHINESE, text, len(text), None, 0, None, None, None)
        if size <= 0:
            return text
        buf = ctypes.create_unicode_buffer(size + 1)
        done = fn("zh-TW", LCMAP_TRADITIONAL_CHINESE, text, len(text), buf, size, None, None, None)
        return fix_phrases((buf.value[:done] if done > 0 else text).translate(EXTRA_TRADITIONAL))
    except (AttributeError, OSError, ValueError):
        return text


def clean_transcript(text):
    """(給大腦的文字, 情緒標記)。<|speaker:0|> 這類標記直接丟；[愉悦] 這類情緒標記拿出來另外回傳。"""
    text = TAG_RE.sub("", text or "")
    tags = [to_traditional(m.group(1).strip()) for m in EMOTION_RE.finditer(text)]
    text = EMOTION_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return to_traditional(text), tags


# ---------- 音檔小工具 ----------

def fix_wav(data):
    """Fish 串流回來的 wav 標頭長度是假的（0x7FFFFFFF）：找 data 區塊重包一次。回 (wav, 毫秒) 或 (b"", 0)。"""
    if not data or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return b"", 0
    pos, fmt = 12, None
    while pos + 8 <= len(data):
        cid, size = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "little")
        if cid == b"fmt ":
            body = data[pos + 8:pos + 8 + 16]
            fmt = (int.from_bytes(body[2:4], "little"), int.from_bytes(body[4:8], "little"),
                   int.from_bytes(body[14:16], "little"))
        elif cid == b"data":
            if not fmt:
                return b"", 0
            channels, rate, bits = fmt
            frame = max(1, channels * bits // 8)
            pcm = data[pos + 8:]
            pcm = pcm[:len(pcm) - len(pcm) % frame]
            return pcm_to_wav(pcm, rate, channels, bits // 8), int(len(pcm) / frame / rate * 1000) if rate else 0
        pos += 8 + size + (size & 1)
    return b"", 0


def pcm_to_wav(pcm, rate, channels=1, width=2):
    sink = io.BytesIO()
    with wave.open(sink, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(pcm)
    return sink.getvalue()


def wav_seconds(data):
    try:
        with wave.open(io.BytesIO(data)) as w:
            frames = w.getnframes()
            if frames >= 0x7FFF0000:  # 串流標頭
                raise wave.Error
            return frames / float(w.getframerate() or 1)
    except (wave.Error, EOFError, ValueError):
        return len(data) / 32000.0  # 猜 16kHz 16-bit 單聲道


def multipart(fields, files):
    """(本體, Content-Type)。files: [(欄位, 檔名, 型別, 位元組)]。"""
    boundary = "xl" + secrets.token_hex(12)
    parts = []
    for name, value in fields:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for name, filename, mime, data in files:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                     f"Content-Type: {mime}\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def parse_multipart(body, content_type):
    """bridge 沒有 python-multipart：用標準庫 email 解析。回 {欄位: (檔名, 型別, 位元組)}。"""
    if not body or "multipart/form-data" not in (content_type or "").lower():
        return {}
    try:
        message = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + content_type.encode("latin-1")
                                                      + b"\r\n\r\n" + body)
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for part in message.iter_parts() if message.is_multipart() else ():
        name = part.get_param("name", header="content-disposition")
        if name:
            out[name] = (part.get_filename() or "", part.get_content_type(), part.get_payload(decode=True) or b"")
    return out


# ---------- 用戶端 ----------

def last_error(within=6 * 3600, now=None):
    """最近一次失敗的說明（給設定頁和 LINE 看）；太久以前的、或之後成功過，就不提。"""
    if not _last["why"] or (now or time.time()) - _last["at"] > within:
        return ""
    why = _last["why"]
    if why in ERROR_TEXT:
        return ERROR_TEXT[why]
    if why.startswith("http-5") or "Timeout" in why or "Connect" in why or why in ("ReadError", "WriteError"):
        return f"Fish 暫時連不上或太慢（{why}）"
    return f"Fish 呼叫失敗（{why}）"


def _number(value, default, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if low <= number <= high else default


class Fish:
    """Fish Audio 用戶端。db 給了才記用量；allowed() 回 False 時一律不呼叫（設定頁關掉或超過每日上限）。"""

    def __init__(self, http, db=None, *, api=API, key_source=key, tuning=None):
        self.http, self.db, self.api, self.key_source = http, db, api, key_source
        self.tuning = tuning or dict  # 設定頁：tts_timeout／asr_timeout／tts_latency／tts_speed
        self.errors = {}

    def ready(self):
        return bool(self.key_source())

    def _tune(self):
        try:
            return dict(self.tuning() or {})
        except Exception:  # noqa: BLE001 - 設定讀不到就用預設
            return {}

    def _fail(self, why):
        self.errors[why] = self.errors.get(why, 0) + 1
        _last.update(why="no-credit" if why == "http-402" else why, at=time.time())
        if why == "http-402":
            LOG.warning("fish call failed (http-402: Fish credit used up)")
        else:
            LOG.warning("fish call failed (%s)", why)
        return None

    @staticmethod
    def _ok():
        _last.update(why="", at=0.0)

    async def _post(self, url, **kw):
        """POST；連不上或 5xx 再試一次（4xx、讀取逾時不重試）。回 (response, None) 或 (None, 原因)。"""
        response = None
        for attempt in (0, 1):
            try:
                response = await self.http.post(url, **kw)
            except RETRY_ERRORS as exc:
                if attempt == 0:
                    LOG.info("fish retry once (%s)", type(exc).__name__)
                    continue
                return None, type(exc).__name__
            except httpx.HTTPError as exc:
                return None, type(exc).__name__
            if response.status_code >= 500 and attempt == 0:
                LOG.info("fish retry once (http-%s)", response.status_code)
                continue
            break
        return response, None

    def _headers(self, model=None):
        headers = {"Authorization": "Bearer " + self.key_source()}
        if model:
            headers["model"] = model
        return headers

    async def tts(self, text, *, model="s2.1-pro", voice="", purpose="pet", fmt="wav", latency=None,
                  speed=None, timeout=None):
        """回 (wav 位元組, 毫秒) 或 None。fmt 目前只用 wav（PC 播放和轉 m4a 都從 wav 開始）。
        latency／speed／timeout 沒給就用設定頁的（預設 balanced、1.0 倍、20 秒）。"""
        text = (text or "").strip()
        if not text or not self.ready():
            return self._fail("no-key") if text else None
        if not (voice or VOICE_ID):  # 沒有預設的聲音、設定頁也沒填：不念，不隨便用別人的聲音
            return self._fail("no-voice")
        model = model if model in TTS_MODELS else TTS_MODELS[0]
        tune = self._tune()
        latency = latency or tune.get("tts_latency") or TTS_LATENCY
        latency = latency if latency in LATENCIES else TTS_LATENCY
        speed = _number(speed if speed is not None else tune.get("tts_speed"), TTS_SPEED, 0.5, 2.0)
        timeout = _number(timeout if timeout is not None else tune.get("tts_timeout"), TTS_TIMEOUT, 1, 300)
        body = {"text": text, "reference_id": voice or VOICE_ID, "format": fmt, "sample_rate": 24000,
                "latency": latency, "normalize": True, "prosody": {"speed": speed}}
        response, why = await self._post(f"{self.api}/v1/tts", headers=self._headers(model), json=body,
                                         timeout=timeout)
        if response is None:
            return self._fail(why)
        if response.status_code != 200:
            return self._fail(f"http-{response.status_code}")
        wav, ms = fix_wav(response.content)
        if not wav or ms <= 0:
            return self._fail("bad-audio")
        record(self.db, "tts", model, len(text.encode("utf-8")), purpose)  # 只記成功的那一次
        self._ok()
        return wav, ms

    async def asr(self, audio, *, model="transcribe-1-pro", filename="speech.wav", mime="audio/wav",
                  purpose="pet", seconds=None, timeout=None):
        """回 {'text', 'tags', 'seconds'} 或 None。text 已去標記、轉繁體。timeout 沒給用設定頁的（預設 15 秒）。"""
        if not audio or not self.ready():
            return self._fail("no-key") if audio else None
        model = model if model in ASR_MODELS else ASR_MODELS[0]
        timeout = _number(timeout if timeout is not None else self._tune().get("asr_timeout"), ASR_TIMEOUT, 1, 300)
        body, ctype = multipart((("language", "zh"), ("ignore_timestamps", "true")),
                                (("audio", filename, mime, audio),))
        response, why = await self._post(f"{self.api}/v1/asr", headers={**self._headers(model),
                                                                          "Content-Type": ctype},
                                         content=body, timeout=timeout)
        if response is None:
            return self._fail(why)
        if response.status_code != 200:
            return self._fail(f"http-{response.status_code}")
        try:
            data = response.json()
        except ValueError:
            return self._fail("bad-json")
        if not isinstance(data, dict):
            return self._fail("bad-json")
        try:
            used = float(data.get("duration") or 0) or float(seconds or 0)
        except (TypeError, ValueError):
            used = float(seconds or 0)
        record(self.db, "asr", model, used, purpose)  # 只記成功的那一次
        self._ok()
        text, tags = clean_transcript(str(data.get("text") or ""))
        return {"text": text, "tags": tags, "seconds": used}

    async def credit(self):
        """Fish 帳戶剩餘額度（美元）；查不到回 None。"""
        if not self.ready():
            return None
        try:
            response = await self.http.get(f"{self.api}/wallet/self/api-credit", headers=self._headers(),
                                           timeout=15)
            if response.status_code != 200:
                return self._fail(f"http-{response.status_code}")
            return float(response.json().get("credit"))
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            return self._fail(type(exc).__name__)

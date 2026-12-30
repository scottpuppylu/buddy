"""桌面語音＋看螢幕：快捷鍵叫她、她聽、看螢幕、回話、念出來；平常定時在本機讀螢幕上的字。

- 快捷鍵（預設 Ctrl+Alt+L）：按下那一刻截圖（每個螢幕一張；不看隱私名單，是他叫她的）→
  泡泡「在聽…」→ 錄音到他說完（安靜約 1 秒；先送聽寫、麥克風再多聽一下，他只是想一下就接著錄）→ Fish 聽寫 → 「去左下角」這類移動指令直接移（不叫模型）→
  其他交給夥伴回話（同一套人設和記憶，圖片給預設回話模型看）→ 泡泡顯示＋電腦念出來
  （長回覆切段：第一段合成好先播，後面邊播邊備；他再按一次就停、後面不再合成）。
- 回合編號：再按一次＝新的一輪。舊的錄音、回話、播放全部作廢，舊回合的聲音一律不播。
- 定時讀字（預設每 2 分鐘）：本機截圖＋Windows 內建 OCR，整理成一行「他在做什麼」只放記憶體；
  螢幕上有隱私名單的程式、無痕視窗、敏感字就整個螢幕跳過；全螢幕遊戲、不在、結束用電腦時不讀。
- 每天一筆：只記活動類別和程式名（不記畫面上的字），隔天整理成一句寫進長期記憶，不花 API。
- 玩遊戲（全螢幕）時桌寵移到那個螢幕的右下角，結束後回原位。
- log 只記次數和原因代碼；他說的話、畫面上的字、視窗標題都不寫 log、不進資料庫。
"""
import asyncio
import base64
import collections
import logging
import os
import re
import tempfile
import threading
import time

import line_desk_audio as audio
import line_desk_hotkey as hotkey
import line_desk_screen as screen
import line_fish
import line_pet_act
import line_pet_presence as presence
from line_pet_worker import SLEEP_TALK
from line_voice import prepare_for_tts

LOG = logging.getLogger("line_desk")
LOOP_SEC = 15
LISTENING = "在聽…（說完停一下就好）"
THINKING = "……"
MARGIN = 110  # 移到角落時離工作區邊緣幾個像素（寵物中心）
SAY = {
    "none": "沒聽到聲音耶，再按一次說說看？",
    "mic": "麥克風打不開（Windows 設定 → 隱私權 → 麥克風，要允許桌面應用程式使用）。",
    "asr": "我沒聽清楚，再說一次？",
    "no-asr": "聽寫沒開或還沒有 Fish 金鑰，先用打字的跟我說？",
    "move": "好，我過去～",
    "limit": "今天的語音額度用完了，先用打字的跟我說？（設定頁可以調）",
}
LAT_KEEP = 50  # 最近幾輪的各段耗時（只在記憶體，只有毫秒數）
LAT_STAGES = (("asr", "rec", "asr"), ("brain", "asr", "brain"), ("tts", "brain", "tts"), ("total", "rec", "play"))
EARLY_MAX = 4  # 一句話裡最多先送幾次聽寫（每次都算一則語音），之後等他真的講完再送
SPEAK_SHORT = 40  # 這個字數以內整則一次合成（切開只會讓語氣斷掉，也早不了多少）
SPEAK_SIZES = (8, 30, 60)  # 第 1 段、第 2 段、之後每段至少幾個字（第一段短＝早出聲，第二段中等＝接得上）
SPEAK_MOST = 200  # 一段最多幾個字
SPEAK_AHEAD = 2  # 還沒播到的最多先備幾段（合成中＋排隊中）；他說停的時候最多白做這幾段
SPEAK_POLL = 0.1  # 等合成或等播放的時候，多久看一次他有沒有說停
TAG_KINDS = 30  # 聽寫情緒標記最多記幾種（只記次數）


def percentile(values, pct):
    """最近值的第 pct 百分位（最近排名法）；沒有資料回 None。"""
    ordered = sorted(values)
    if not ordered:
        return None
    rank = max(1, -(-len(ordered) * pct // 100))
    return ordered[int(rank) - 1]


class Quota:
    """每日語音上限先佔名額再打 Fish，失敗就還回去（兩輪同時進來不會一起超過上限）。
    已用＝今天 Fish 念＋聽寫次數（資料庫，LINE 和桌寵合計）＋還在路上的。打完不管成敗都 release：
    成功的那次 line_fish 已經記進資料庫，失敗的就等於退回。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.held = 0

    def take(self, db, limit, now=None):
        limit = int(limit or 0)
        with self.lock:
            if limit:
                day = line_fish.today(db, now)
                if day["tts"]["count"] + day["asr"]["count"] + self.held >= limit:
                    return False
            self.held += 1
            return True

    def release(self):
        with self.lock:
            self.held = max(0, self.held - 1)


QUOTA = Quota()
# 截圖只是讓她知道他在看什麼。先回他說的那句，不要一開口就描述畫面（「我看到你開著…」）。
SHOT_NOTE = ("這一則附了他按快捷鍵當下的螢幕截圖（{n} 張，每個螢幕一張），是讓你知道他現在在看什麼的背景。"
             "直接回他說的那句話，不要從描述畫面開口；他問到畫面上的東西、或圖能幫你回答時才講圖上的內容，"
             "講也只講跟他問的有關的那一點。圖上的私人資訊不要唸出來。")
# 在對話框打字時每一句都附截圖（隱私檢查擋下的螢幕不截）
CHAT_SHOT_NOTE = ("這一則附了他打字當下的螢幕截圖（{n} 張），是讓你知道他現在在看什麼的背景。"
                  "直接回他說的那句話，不要從描述畫面開口；他問到畫面上的東西、或圖能幫你回答時才講圖上的內容，"
                  "講也只講跟他問的有關的那一點。圖上的私人資訊不要唸出來。")

# 「去左下角」「躲到右邊」「移到螢幕2的中間」：動詞＋（螢幕）＋位置，整句要短，問句不算
SPOTS = {"左上": (0.0, 0.0), "右上": (1.0, 0.0), "左下": (0.0, 1.0), "右下": (1.0, 1.0),
         "正中間": (0.5, 0.5), "中間": (0.5, 0.5), "中央": (0.5, 0.5), "左邊": (0.0, 0.5), "右邊": (1.0, 0.5),
         "上面": (0.5, 0.0), "下面": (0.5, 1.0)}
OTHER = line_pet_act.OTHER
MOVE_RE = re.compile(r"(?:去|到|移到|移去|跑到|跑去|躲到|躲去|站到|待到|閃到|過去)\s*"
                     r"(?P<screen>主螢幕|副螢幕|另一個螢幕|第[一二12]個螢幕|螢幕\s*[一二12])?\s*的?\s*"
                     r"(?P<spot>" + "|".join(sorted(SPOTS, key=len, reverse=True)) + r")(?:角落?|那邊)?")

# 語音回覆太長只念前一兩句，其他放泡泡（泡泡照樣是完整的回覆）；念完補一句輪流換的提示
SPEAK_MORE = ("其他的我放泡泡給你看喔", "剩下的我寫在泡泡裡了～", "後面的看泡泡就好囉", "細節在泡泡裡，慢慢看～")
SPEAK_ENDS = "。！？!?～~…"
OPENERS, CLOSERS = "（(「『【[〔《", "）)」』】]〕》"


def sentences(text):
    """切成句子（含句尾標點）。括號、引號裡面不切；數字中間的標點（3.5、1～2）不切；連續的句尾標點算同一句。"""
    out, start, depth = [], 0, 0
    for index, char in enumerate(text):
        if char in OPENERS:
            depth += 1
        elif char in CLOSERS:
            depth = max(0, depth - 1)
            prev = text[index - 1] if index else ""
            if depth == 0 and prev in SPEAK_ENDS and text[index + 1:index + 2] not in SPEAK_ENDS + CLOSERS:
                out.append(text[start:index + 1])
                start = index + 1
        elif char in SPEAK_ENDS and depth == 0:
            nxt = text[index + 1:index + 2]
            prev = text[index - 1] if index else ""
            if nxt and (nxt in SPEAK_ENDS or nxt in CLOSERS):
                continue
            if prev.isdigit() and nxt.isdigit():
                continue
            out.append(text[start:index + 1])
            start = index + 1
    if text[start:].strip():
        out.append(text[start:])
    return [part.strip() for part in out if part.strip()]


def _clause_cut(text, limit):
    """一句就超過上限很多：切在上限內最後一個逗號（括號、數字裡不切），切不到就整句念。"""
    depth, best = 0, 0
    for index, char in enumerate(text[:limit]):
        if char in OPENERS:
            depth += 1
        elif char in CLOSERS:
            depth = max(0, depth - 1)
        elif char in "，、；;,：:" and depth == 0 and not (text[index - 1:index].isdigit()
                                                         and text[index + 1:index + 2].isdigit()):
            best = index
    return text[:best] + "。" if best >= limit // 3 else text


# ---------- 切段 ----------
# 抄 DSH Go app/lib/speech/speech_out.dart 的 SpeechChunker（AGPL-3.0，
# https://github.com/ccch1mneyyy/dsh-Go commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356）：第一段在最早的停頓就切，
# 後面到夠長的句尾才切，超長就退到最後一個停頓。改過：我們拿到的是整篇，所以短回覆不切、尾巴太短併進前一段、
# 第二段用中等長度；數字中間（3.5、1,200）和括號裡面不切。
CHUNK_ENDS = SPEAK_ENDS + "；;"
CHUNK_PAUSES = "，,、：:"


def _stops(text):
    """可以切的地方：[(切點, 是不是句尾)]。數字中間、英文字中間、括號引號裡面不算。"""
    out, depth = [], 0
    for index, char in enumerate(text):
        prev, nxt = text[index - 1:index], text[index + 1:index + 2]
        if char in OPENERS:
            depth += 1
        elif char in CLOSERS:
            depth = max(0, depth - 1)
            if depth == 0 and prev and prev in CHUNK_ENDS and nxt not in tuple(CHUNK_ENDS + CLOSERS):
                out.append((index + 1, True))
        elif depth or (nxt and nxt in CHUNK_ENDS + CLOSERS) or (prev.isdigit() and nxt.isdigit()):
            continue
        elif char in CHUNK_ENDS or (char == "." and nxt.isspace()):
            out.append((index + 1, True))
        elif char in CHUNK_PAUSES and (char not in ",:" or nxt.isspace()):
            out.append((index + 1, False))
    return out


def _has_words(text):
    return any(char.isalnum() for char in text)


def speech_chunks(text):
    """把要念的整篇切成一段一段，順序不變、一個字都不少。"""
    rest, out = (text or "").strip(), []
    if len(rest) <= SPEAK_SHORT:
        return [rest] if rest else []
    while rest:
        want, stops = SPEAK_SIZES[min(len(out), len(SPEAK_SIZES) - 1)], _stops(rest)
        cut = next((end for end, full in stops if end >= want and (full or not out)), None)
        if cut is None or cut > SPEAK_MOST:
            cut = len(rest)
            if cut > SPEAK_MOST:
                near = [(full, end) for end, full in stops if SPEAK_SIZES[0] <= end <= SPEAK_MOST]
                cut = max(near)[1] if near else SPEAK_MOST
                while not near and cut > 1 and rest[cut - 1].isascii() and rest[cut].isascii() \
                        and not rest[cut - 1].isspace():
                    cut -= 1  # 沒有標點的長串：至少不要切在數字或英文字中間
                cut = cut if cut > 1 else SPEAK_MOST
        if len(rest) - cut < SPEAK_SIZES[0]:
            cut = len(rest)
        piece, rest = rest[:cut].strip(), rest[cut:].strip()
        if _has_words(piece):
            out.append(piece)
        elif piece and out:
            out[-1] += piece
    return out


def speak_cut(text, limit, more=SPEAK_MORE[0]):
    """念的版本。超過 limit 字只念前 1～2 句再補一句提示。
    limit 0＝不限長度。回 (要念的字, 有沒有剪短)。"""
    text = (text or "").strip()
    if not text:
        return "", False
    limit = int(limit or 0)
    if not limit or len(text) <= limit:
        return text, False
    parts = sentences(text)
    head = parts[0] if parts else text
    if len(head) > limit * 2:
        head = _clause_cut(head, limit)
    elif len(parts) > 1 and len(head) + len(parts[1]) <= limit:
        head += parts[1]
    if head.strip() == text:
        return text, False
    return head.rstrip() + more, True


def parse_move(text):
    """('spot' 座標, 螢幕編號、OTHER 或 None) 或 None。只認整句就是在叫她換位置的；其他說法由她聽懂（工具 desk）。"""
    text = (text or "").strip().strip(presence.PUNCT)
    match = MOVE_RE.fullmatch(text)
    if not match:
        return None
    which = match.group("screen") or ""
    index = OTHER if which == OTHER else 2 if any(mark in which for mark in ("副", "二", "2")) else (1 if which else None)
    return SPOTS[match.group("spot")], index


def pet_place(screens, pose):
    """桌寵現在在哪個螢幕、在那個螢幕的哪裡 → (螢幕編號, (0～1, 0～1))；讀不到位置回 (None, None)。"""
    if not screens or not isinstance(pose, dict) or not pose.get("ok", True) or "x" not in pose or "y" not in pose:
        return None, None
    ul, ut, ur, ub = union(screens)
    px, py = ul + float(pose["x"]) * (ur - ul), ut + float(pose["y"]) * (ub - ut)

    def off(mon):
        left, top, right, bottom = mon["work"]
        return max(left - px, 0, px - right) + max(top - py, 0, py - bottom)
    mon = min(screens, key=off)
    left, top, right, bottom = mon["work"]
    return mon["index"], (min(1.0, max(0.0, (px - left) / max(1, right - left))), min(1.0, max(0.0, (py - top) / max(1, bottom - top))))


def union(screens):
    rects = [m["work"] for m in screens]
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def spot_xy(screens, index, spot, margin=MARGIN):
    """某個螢幕工作區裡的位置 → dsh-pet 用的 0～1（所有螢幕工作區合起來）。"""
    if not screens:
        return None
    mon = next((m for m in screens if m["index"] == index), screens[0])
    left, top, right, bottom = mon["work"]
    width, height = max(1, right - left - 2 * margin), max(1, bottom - top - 2 * margin)
    px, py = left + margin + spot[0] * width, top + margin + spot[1] * height
    ul, ut, ur, ub = union(screens)
    return round((px - ul) / max(1, ur - ul), 4), round((py - ut) / max(1, ub - ut), 4)


def model_side(cfg):
    """設定頁「截圖給模型看的解析度」：長邊 1568（預設）或 1024 像素。"""
    value = str((cfg or {}).get("model_side", screen.MODEL_SIDE))
    return int(value) if value in presence.SETTINGS["model_side"][1] else screen.MODEL_SIDE


def speak_limit(cfg):
    """設定頁「語音回覆最多念幾個字」：預設 0＝念完整篇；他選過的照他的。"""
    _, options, default = presence.SETTINGS["speak_max"]
    value = str((cfg or {}).get("speak_max", default))
    return int(value if value in options else default)


def data_url(png):
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


class DailyNote(str):
    """看螢幕的每日一筆：字串本身是給人看的摘要；observed＝原始觀察紀錄（日期＋每類分鐘），
    寫進記憶時當出處（speaker＝observation），不拿她自己的摘要當證據。said＝他真的說過的話（有才填）。"""
    observed = ""
    said = ""

    @staticmethod
    def raw(day, minutes):
        ranked = sorted((minutes or {}).items(), key=lambda kv: -kv[1])
        return f"{day} 桌面觀察（類別／分鐘）：" + "、".join(f"{label} {int(m)} 分" for label, m in ranked)


class Desk:
    """runtime＝line_pet_worker.PetRuntime。其餘外部依賴都可注入（測試用假的錄音、截圖、Fish、播放）。"""

    def __init__(self, runtime, fish, db, *, remember=None, standby=None, record=None, player=None,
                 screens=None, keys=None, clock=time.time):
        self.runtime, self.fish, self.db = runtime, fish, db
        self.remember = remember  # async (文字) -> 寫進長期記憶
        self.standby = standby or (lambda: False)  # standby 開著：不記每天那一筆
        self.record = record or audio.record
        self.player = player or audio.Player()
        self.screen = screens or screen
        self.keys = keys or hotkey.Hotkey(self.on_hotkey)
        self.clock = clock
        self.loop = None
        self.turn = 0
        self.task = None
        self.cancel = threading.Event()
        self.activity = None  # (時間, 一行)：只在記憶體
        self.digest = screen.Digest()
        self.last_ocr = 0.0
        self.corner = None  # 躲到角落前的位置 {"x","y"}；None＝沒在躲
        self.day = None
        self.counts = {"shots": 0, "reads": 0, "turns": 0, "moves": 0, "spoken": 0, "errors": 0, "cut": 0}
        self.skips = {}
        self.same = {}  # 螢幕編號 → (畫面指紋, 上次讀到的字)；只在記憶體（畫面沒變就不重跑 OCR）
        self.more = 0  # 輪流換的「其他的看泡泡」
        self.quota = QUOTA
        self.mouth = asyncio.Lock()  # 一次只念一則：長回覆切段播，別則（電腦工作做完了）不會插到中間
        self.sound_until = 0.0  # 排好的聲音大概播到什麼時候（time.monotonic）
        self.ticks = time.monotonic
        self.lat = {name: collections.deque(maxlen=LAT_KEEP) for name, _, _ in LAT_STAGES}
        self.tags = {}  # 聽寫的情緒標記次數（只進統計，不碰心情、不進 prompt）

    # ---------- 狀態 ----------
    def cfg(self):
        return self.runtime.cfg()

    def _today(self):
        day = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        if self.day != day:
            self.day = day
            self.counts.update(shots=0, reads=0)
        return day

    def stats(self):
        self._today()
        return {"shots": self.counts["shots"], "reads": self.counts["reads"], "hotkey": self.keys.registered,
                "turns": self.counts["turns"], "skips": dict(self.skips), "cut": self.counts["cut"],
                "latency": self.latency(), "tags": dict(self.tags)}

    def latency(self):
        """最近 LAT_KEEP 輪各段的 P50／P90（毫秒）：聽寫、想回話、合成語音、錄完到開始播。"""
        return {name: {"n": len(vals), "p50": percentile(vals, 50), "p90": percentile(vals, 90)}
                for name, vals in self.lat.items()}

    def mark(self, marks, stage):
        if marks is not None:
            marks[stage] = self.ticks()

    def record_latency(self, marks):
        got = {}
        for name, start, end in LAT_STAGES:
            if start in marks and end in marks:
                got[name] = int((marks[end] - marks[start]) * 1000)
                self.lat[name].append(got[name])
        if got:  # 只有毫秒數，沒有對話內容
            LOG.info("desk voice latency %s", " ".join(f"{k}={v}ms" for k, v in got.items()))
        return got

    def count_tags(self, heard):
        for tag in (heard or {}).get("tags") or ():
            tag = str(tag).strip()[:20]
            if tag and (tag in self.tags or len(self.tags) < TAG_KINDS):
                self.tags[tag] = self.tags.get(tag, 0) + 1

    def skip(self, why):
        self.skips[why] = self.skips.get(why, 0) + 1
        return why

    def shot_room(self, cfg):
        self._today()
        limit = int(cfg["shot_daily"])
        return not limit or self.counts["shots"] < limit

    def voice_room(self, cfg, need=1):
        """還有沒有 need 則語音名額（只看、不佔）。真的要打 Fish 用 take_voice，打完 quota.release。"""
        limit = int(cfg["voice_daily"])
        if not limit:
            return True
        day = line_fish.today(self.db, self.clock())
        return day["tts"]["count"] + day["asr"]["count"] + self.quota.held + need <= limit

    def take_voice(self, cfg):
        return self.quota.take(self.db, cfg["voice_daily"], self.clock())

    def activity_text(self, cfg):
        """給桌面對話和 LINE 回話的一行（太舊、關掉、結束用電腦就不給）。"""
        if not self.activity or cfg.get("using") == "off" or cfg.get("voice_on") != "on" \
                or cfg.get("ocr_on") != "on":
            return ""
        at, line = self.activity
        if self.clock() - at > (int(cfg["ocr_every"]) * 2 + 1) * 60:
            return ""
        return line

    # ---------- 快捷鍵 ----------
    def hotkey_wanted(self, cfg=None):
        """要註冊哪一組（None＝不要）。會讀 db，要在主迴圈這條執行緒呼叫：
        bridge 的主 db 是 check_same_thread 連線，放進 to_thread 會每輪 ProgrammingError、快捷鍵永遠註冊不上。"""
        cfg = cfg or self.cfg()
        if cfg["voice_on"] != "on" or cfg["pet_on"] != "on":
            return None
        return presence.setting(self.db, self.runtime.owner(), "hotkey")

    def set_hotkey(self, wanted):
        """真正註冊／取消（最多等 3 秒，所以 tick 放到執行緒做）；這裡不碰 db。"""
        if wanted is None:
            if self.keys.registered:
                self.keys.stop()
            return False
        return self.keys.set(wanted)

    def apply_hotkey(self, cfg=None):
        """設定頁改了快捷鍵或開關：重新註冊（同一組不重來）。"""
        return self.set_hotkey(self.hotkey_wanted(cfg))

    def on_hotkey(self):
        """快捷鍵執行緒呼叫：轉回 asyncio 迴圈。"""
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self.press)

    def press(self):
        """新的一輪：舊的錄音停、舊的回話作廢、舊的聲音停掉。"""
        self.turn += 1
        self.cancel.set()
        if self.task and not self.task.done():
            self.task.cancel()
        self.player.stop(self.turn)
        self.sound_until = 0.0
        self.cancel = threading.Event()
        self.task = asyncio.ensure_future(self.voice_turn(self.turn, self.cancel))
        return self.turn

    def hushed(self):
        """standby 開著（桌寵睡覺）。判斷不了就當開著。"""
        try:
            check = getattr(self.runtime, "hushed", None)
            return bool(self.standby() or (check() if callable(check) else False))
        except Exception:  # noqa: BLE001
            return True

    def stale(self, turn):
        return turn != self.turn

    async def bubble(self, text, ms=60000):
        try:
            say = getattr(self.runtime, "say", None)  # 經過 say 才會記一筆 bubble
            if callable(say) and asyncio.iscoroutinefunction(say):
                await say(str(text)[:300], ms, "desk")
            else:
                await asyncio.to_thread(self.runtime.client.broadcast, str(text)[:300], ms)
        except Exception as exc:  # noqa: BLE001
            self.counts["errors"] += 1
            LOG.info("desk bubble failed (%s)", type(exc).__name__)

    def _grab(self, cfg):
        mons = self.screen.pick(self.screen.monitors(), cfg["screens"])
        return self.screen.shots(mons, side=model_side(cfg))

    def chat_block(self, cfg):
        """打字對話附截圖之前的閘門。回原因或 None。"""
        tracker = self.runtime.tracker
        if cfg.get("chat_look", "on") != "on":
            return "off"
        if cfg["voice_on"] != "on" or cfg["pet_on"] != "on":
            return "desk-off"
        if self.hushed() or getattr(self.runtime, "hush", False):
            return "standby"
        if cfg["using"] == "off":
            return "not-using"
        if tracker.state == "away":  # 她睡著了（他不在電腦前）
            return "asleep"
        if not self.shot_room(cfg):
            return "limit"
        return None

    def _chat_grab(self, cfg):
        """（背景執行緒）每個螢幕先過隱私檢查才截；黑畫面跳過。只在記憶體。"""
        out = []
        for mon in self.screen.pick(self.screen.monitors(), cfg["screens"]):
            if self.screen.screen_blocked(cfg, self.screen.windows_on(mon)):
                continue
            try:
                got = self.screen.capture(mon, model_side(cfg))
            except (OSError, ValueError, AttributeError):
                got = None
            if not got or self.screen.black(got[2]):
                continue
            out.append(data_url(self.screen.png(*got)))
        return out

    async def chat_shots(self, cfg=None):
        """打字對話的截圖：回 (data URL 清單, 給她的附註)。不截就回 ([], "")。"""
        cfg = cfg or self.cfg()
        why = self.chat_block(cfg)
        if why:
            self.skip(f"chat-{why}")
            return [], ""
        try:
            images = await asyncio.to_thread(self._chat_grab, cfg)
        except Exception as exc:  # noqa: BLE001 - 截不到就照常回話
            self.counts["errors"] += 1
            LOG.info("desk chat shot failed (%s)", type(exc).__name__)
            return [], ""
        if not images:
            return [], ""
        self.counts["shots"] += 1
        return images, CHAT_SHOT_NOTE.format(n=len(images))

    async def voice_turn(self, turn, cancel):
        """一輪：截圖 → 聽 → 聽寫 → 移動或回話 → 泡泡＋念出來。回結果代碼（測試用）。"""
        try:
            return await self._voice_turn(turn, cancel)
        except asyncio.CancelledError:
            return "cancelled"
        except Exception as exc:  # noqa: BLE001 - 一輪壞掉不影響下一輪
            self.counts["errors"] += 1
            LOG.warning("desk voice turn failed (%s)", type(exc).__name__)
            return "error"

    async def _voice_turn(self, turn, cancel):
        cfg = self.cfg()
        if cfg["voice_on"] != "on" or cfg["pet_on"] != "on":
            return self.skip("off")
        if self.hushed():  # standby 開著：桌寵在睡覺，不截圖、不錄音、不念
            await self.bubble(SLEEP_TALK)
            return self.skip("standby")
        self.counts["turns"] += 1
        if cfg["asr_on"] != "on" or not self.fish or not self.fish.ready():
            await self.bubble(SAY["no-asr"])
            return self.skip("no-asr")
        images = []
        if cfg["look_on_hotkey"] == "on" and cfg["using"] != "off" and self.shot_room(cfg):
            shots = await asyncio.to_thread(self._grab, cfg)
            images = [data_url(png) for _, png in shots]
            if images:
                self.counts["shots"] += 1
        if not self.voice_room(cfg):  # 聽寫也算一則：額度滿了不錄
            await self.bubble(SAY["limit"])
            return self.skip("voice-limit")
        await self.bubble(LISTENING)
        marks, early = {}, {}
        try:
            wav, why = await self._listen(cfg, cancel, early)
            if self.stale(turn):
                return "stale"
            if not wav:
                if why in ("none", "mic", "timeout"):
                    await self.bubble(SAY["mic" if why == "mic" else "none"])
                return self.skip(why)
            if early and why == "done":  # 停下來那一刻就先送了，他也沒有再開口：直接用那一份
                marks["rec"] = early["at"]
                room, heard = await early["task"]
            else:
                self.mark(marks, "rec")
                room, heard = await self._hear(wav, cfg)
        finally:
            self._drop(early)
        if not room:  # 錄音中間別的地方用掉了最後一則
            await self.bubble(SAY["limit"])
            return self.skip("voice-limit")
        del wav
        self.mark(marks, "asr")
        if self.stale(turn):
            return "stale"
        self.count_tags(heard)
        text = (heard or {}).get("text", "").strip()
        if not text:
            await self.bubble(SAY["asr"])
            return self.skip("asr")
        move = parse_move(text) if cfg["voice_move"] == "on" else None
        if move:
            try:
                reply = SAY["move"] if await self.move(*move) else "我現在動不了耶（桌寵沒連上？）"
            except line_pet_act.OneScreen:
                reply = "現在只有一個螢幕耶"
            self.counts["moves"] += 1
        else:
            await self.bubble(THINKING)
            note = SHOT_NOTE.format(n=len(images)) if images else ""
            reply = await self.runtime.reply(text, images=images, note=note, voice=True)
            self.mark(marks, "brain")
            if self.stale(turn):
                return "stale"
        # 泡泡和合成語音同時做（泡泡是完整回覆，念的可能剪短）
        await asyncio.gather(self.bubble(reply, max(60000, int(cfg["bubble_dismiss"]) * 60000)),
                             self.speak(reply, turn, cfg, None if move else marks))
        if not move:
            self.record_latency(marks)
        return "move" if move else "reply"

    async def _hear(self, wav, cfg):
        """聽寫一段：先佔名額、打完歸還。回 (有沒有名額, Fish 的結果)。"""
        if not self.take_voice(cfg):
            return False, None
        try:
            return True, await self.fish.asr(wav, model=cfg["asr_model"], purpose="pet",
                                             seconds=line_fish.wav_seconds(wav))
        finally:
            self.quota.release()

    @staticmethod
    def _drop(early):
        """作廢先送出去的那份聽寫。"""
        task = early.pop("task", None)
        early.clear()
        if task and not task.done():
            task.cancel()

    async def _listen(self, cfg, cancel, early):
        """錄一句。他停下來就先送聽寫（放進 early），麥克風再多聽一下；他又開口就作廢，
        最後整句重新聽寫。短句不多等：多聽的這一下和聽寫同時進行。"""
        args = (int(cfg["silence_ms"]), int(cfg["listen_max"]), cancel)
        if not getattr(self.record, "can_pause", False):
            return await asyncio.to_thread(self.record, *args)
        loop, sent = asyncio.get_running_loop(), []

        def paused(wav):
            self._drop(early)
            # 名額只剩最後一則就不先送：留給整句，不然前半句用掉、後半句沒得聽
            if wav and not cancel.is_set() and len(sent) < EARLY_MAX and self.voice_room(cfg, 2):
                sent.append(1)
                task = asyncio.ensure_future(self._hear(wav, cfg))
                task.add_done_callback(lambda done: done.cancelled() or done.exception())
                early.update(task=task, at=self.ticks())

        return await asyncio.to_thread(self.record, *args,
                                       pause=lambda wav: loop.call_soon_threadsafe(paused, wav))

    async def speak(self, text, turn, cfg, marks=None):
        """在電腦上念出來（Fish）。超過每日上限、關掉、舊回合就不念。有念到任何一段回 True。"""
        if cfg["speak_pc"] != "on":
            return False
        # 被輸出上限切斷的尾巴送出前就剪過了（xl_finish）；這裡不再看句尾猜，念的和泡泡是同一段話
        text = prepare_for_tts(text)  # 念的版本拿掉 Markdown、括號動作、表情、網址
        if not text:
            return False
        async with self.mouth:
            text, cut = speak_cut(text, speak_limit(cfg), SPEAK_MORE[self.more % len(SPEAK_MORE)])
            if self.stale(turn) or not self.take_voice(cfg):  # 先佔名額，失敗退回
                return False
            if cut:
                self.more += 1
                self.counts["cut"] += 1
            return await self._read_aloud(speech_chunks(text), turn, cfg, marks if marks is not None else {})

    async def _read_aloud(self, pieces, turn, cfg, marks):
        """一段一段合成、照順序排進播放。最多先備 SPEAK_AHEAD 段。
        一段失敗就跳過念下一段（同 DSH Go）；連兩段失敗當 Fish 不通，不再打。進來前已佔一則名額。"""
        voice = presence.setting(self.db, self.runtime.owner(), "voice_id") or line_fish.VOICE_ID
        counted, spoken, bad, making, starts = [], False, 0, collections.deque(), []

        async def make(piece):
            made = await self.fish.tts(piece, model=cfg["tts_model"], voice=voice, purpose="pet")
            if made and counted:
                self._same_reply(cfg["tts_model"])
            elif made:  # 這一則已經記進用量：名額還回去
                counted.append(1)
                self.quota.release()
            return made

        def stop():
            return self.stale(turn) or self.hushed()

        pieces = collections.deque(pieces)
        try:
            while (pieces or making) and bad < 2:
                waiting = sum(1 for at in starts if at > time.monotonic())  # 排好了、還沒播到的
                while pieces and len(making) + waiting < SPEAK_AHEAD and not (bad and making):
                    if stop():
                        return spoken
                    making.append(asyncio.ensure_future(make(pieces.popleft())))
                if not making:
                    if self.stale(turn):
                        return spoken
                    await asyncio.sleep(SPEAK_POLL)
                    continue
                while not making[0].done():
                    await asyncio.wait({making[0]}, timeout=SPEAK_POLL)
                    if self.stale(turn):
                        return spoken
                made = making.popleft().result()
                if "tts" not in marks:
                    self.mark(marks, "tts")
                if stop():  # 合成回來已經是舊回合：不寫檔、不播
                    return spoken
                if not made:
                    bad += 1
                    continue
                bad = 0
                handle, path = tempfile.mkstemp(prefix="xl-say-", suffix=".wav")
                with os.fdopen(handle, "wb") as sink:
                    sink.write(made[0])
                self.player.play(path, turn)  # 播完（或被新的一輪停掉）播放執行緒會刪掉
                starts.append(max(time.monotonic(), self.sound_until))
                self.sound_until = starts[-1] + made[1] / 1000
                if not spoken:
                    spoken = True
                    self.mark(marks, "play")
                    self.counts["spoken"] += 1
            return spoken
        finally:
            for task in making:
                task.add_done_callback(lambda done: done.cancelled() or done.exception())
                task.cancel()
            if not counted:
                self.quota.release()

    def _same_reply(self, model):
        """同一則回覆的第 2 段以後：每日「則」數不多算（字數花費照實記，Fish.tts 已經記了）。"""
        day = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        try:
            with self.db:
                self.db.execute("UPDATE fish_usage SET count=count-1 WHERE day=? AND kind='tts' AND model=? "
                                "AND purpose='pet' AND count>1", (day, model))
        except Exception as exc:  # noqa: BLE001 - 多算一則不影響說話
            LOG.info("voice count not merged (%s)", type(exc).__name__)

    async def move(self, spot, index=None):
        """spot＝那個螢幕上的位置；None＝照她現在的位置。index＝哪個螢幕；OTHER＝她現在不在的那個。只有一個螢幕就丟 line_pet_act.OneScreen。"""
        mons = await asyncio.to_thread(self.screen.monitors)
        if len(mons) == 1 and index not in (None, mons[0]["index"]):
            raise line_pet_act.OneScreen
        if index == OTHER:
            here, at = pet_place(mons, await asyncio.to_thread(self.runtime.client.pose))
            if here is None:  # 讀不到她在哪：當成在他正在用的那個螢幕
                here = await asyncio.to_thread(self.screen.foreground_index, mons)
            order = [m["index"] for m in mons]
            index = order[(order.index(here) + 1) % len(order)] if here in order else order[0]
            spot = spot or at or SPOTS["右下"]
        if index is None:
            index = await asyncio.to_thread(self.screen.foreground_index, mons)
        where = spot_xy(mons, index, spot)
        if not where:
            return False
        result = await asyncio.to_thread(self.runtime.client.position, *where)
        self.corner = None  # 他叫她去的地方就是新的家，玩完遊戲不要再搬回舊位置
        return bool(isinstance(result, dict) and result.get("ok", True))

    async def move_to(self, name):
        """她自己選的位置（line_pet_act.SPOTS 的名字）。在躲遊戲時不動。"""
        if self.corner is not None or name not in line_pet_act.SPOTS:
            return False
        return await self.move(None, OTHER) if name == OTHER else await self.move(SPOTS[name])

    # ---------- 定時讀字 ----------
    def ocr_block(self, cfg):
        tracker = self.runtime.tracker
        if cfg["voice_on"] != "on" or cfg["ocr_on"] != "on":
            return "ocr-off"
        if cfg["using"] == "off" or not self.runtime.on or not self.runtime.connected:  # 桌寵沒開（或沒裝）：不看他的螢幕
            return "not-using"
        if self.hushed():
            return "standby"
        if tracker.state == "away":
            return "away"
        if tracker.reason == "fullscreen":
            return "game"
        return None

    def read_screens(self, cfg):
        """（背景執行緒）每個螢幕：隱私檢查 → 截圖 → OCR → 一行。回 (行, 每天那筆的類別, 跳過原因)。
        截圖只在記憶體；OCR 的暫存 PNG 在 ocr_png 裡用完就刪。"""
        mons = self.screen.pick(self.screen.monitors(), cfg["screens"])
        lines, label, skipped = [], None, []
        for mon in mons:
            wins = self.screen.windows_on(mon)
            why = self.screen.screen_blocked(cfg, wins)
            if why:
                skipped.append(why)
                continue
            got = self.screen.capture(mon, self.screen.OCR_SIDE)
            if not got or self.screen.black(got[2]):
                skipped.append("black")
                continue
            mark = self.screen.dhash(*got)
            last = self.same.get(mon["index"])
            same_on = cfg.get("ocr_same", "on") == "on"
            if same_on and last and self.screen.hamming(mark, last[0]) < int(cfg.get("ocr_same_diff") or 8):
                words = last[1]  # 畫面跟上次差不多：沿用上次讀到的字，不再跑 OCR
                skipped.append("same")
            else:
                words = self.screen.tidy_ocr(self.screen.ocr_png(self.screen.png(*got)), cfg)
                self.same[mon["index"]] = (mark, words)  # 只有真的跑了 OCR 才換基準
            del got
            app, title = wins[0] if wins else ("", "")
            line = self.screen.screen_line(cfg, mon["index"], app, title, words)
            if line:
                lines.append(line)
            if label is None and app:
                label = presence.activity(cfg, app, title) or app.lower()
        return lines, label, skipped

    async def ocr_tick(self, cfg, now):
        if now - self.last_ocr < int(cfg["ocr_every"]) * 60 - 5:
            return None
        why = self.ocr_block(cfg)
        if why:
            if why in ("not-using", "away", "standby"):
                self.activity = None  # 不在電腦前：舊的那行不要再給
            return self.skip(why)
        self.last_ocr = now
        lines, label, skipped = await asyncio.to_thread(self.read_screens, cfg)
        for why in skipped:
            self.skip(why)
        self._today()
        self.counts["reads"] += 1
        self.activity = (now, screen.activity_line(lines)) if lines else None
        if not self.standby():
            await self.add_digest(cfg, now, label)
        return "read"

    async def add_digest(self, cfg, now, label):
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        finished = self.digest.add(day, label, int(cfg["ocr_every"]))
        if not finished or cfg["daily_note"] != "on" or not self.remember:
            return None
        text = screen.Digest.summary(*finished)
        if not text:
            return None
        note = DailyNote(text)
        note.observed = DailyNote.raw(*finished)
        try:
            await self.remember(note)
        except Exception as exc:  # noqa: BLE001
            self.counts["errors"] += 1
            LOG.info("desk daily note failed (%s)", type(exc).__name__)
            return None
        LOG.info("desk daily note saved")
        return text

    # ---------- 玩遊戲時躲角落 ----------
    async def corner_tick(self, cfg):
        runtime = self.runtime
        gaming = (cfg["game_corner"] == "on" and runtime.on and runtime.connected and cfg["using"] != "off"
                  and runtime.tracker.reason == "fullscreen")
        if gaming and self.corner is None:
            pose = await asyncio.to_thread(runtime.client.pose)
            mons = await asyncio.to_thread(self.screen.monitors)
            index = await asyncio.to_thread(self.screen.foreground_index, mons)
            where = spot_xy(mons, index, (1.0, 1.0))
            if not where:
                return None
            ok = isinstance(pose, dict) and pose.get("ok", True) and "x" in pose and "y" in pose
            self.corner = {"x": pose["x"], "y": pose["y"]} if ok else {}
            await asyncio.to_thread(runtime.client.position, *where)
            return "hide"
        if not gaming and self.corner is not None:
            back, self.corner = self.corner, None
            if back:
                await asyncio.to_thread(runtime.client.position, back["x"], back["y"])
            return "back"
        return None

    # ---------- 主迴圈 ----------
    async def tick(self):
        cfg = self.cfg()
        await asyncio.to_thread(self.set_hotkey, self.hotkey_wanted(cfg))  # 讀設定在這條執行緒，註冊才丟出去
        await self.corner_tick(cfg)
        return await self.ocr_tick(cfg, self.clock())

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.player.start()
        try:
            while True:
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 這個工作不能結束
                    self.counts["errors"] += 1
                    LOG.warning("desk tick error (%s)", type(exc).__name__)
                await asyncio.sleep(LOOP_SEC)
        finally:
            self.keys.stop()
            self.turn += 1  # 還在念的長回覆：後面的不再合成
            self.player.close()

"""夥伴用語音回覆：把答案念成 m4a，由 transport 當檔案上傳到 Discord／App。

- 用 Fish Audio（跟桌寵同一家、同一個聲音；設定頁「語音＋看螢幕」可換模型、語速、逾時）：
  拿 wav 回來，本機 ffmpeg 轉成 m4a（不開視窗）。
- 音檔放在 runtime/phone/voice-out，檔名是 32 位隨機碼，1 小時後刪掉。
- 「/語音」設定：自動（預設）＝可以用，由她決定（Discord：他傳語音來她預設用語音回，其他時候她自己選）；關＝只回文字。
  開：和自動一樣。
- 念之前 prepare_for_tts 拿掉表格／程式碼／Markdown／表情／網址，並把 18~23、50%、°C、3/4 這類寫法換成好念的說法（不改數值）。
"""
import asyncio
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time

from her_name import HER

LOG = logging.getLogger("line_voice")
KEEP = 3600
SPEAK_CHARS = 160  # 預設；設定頁「語音＋看螢幕」的 line_speak_max 可改
SPEAK_CHOICES = ("80", "120", "160", "200", "300")
TOKEN_RE = re.compile(r"[0-9a-f]{32}")
MODES = {"自動": "auto", "auto": "auto", "開": "on", "on": "on", "關": "off", "off": "off"}
COMMANDS = ("/語音", "/voice")


def out_dir():
    return os.getenv("LINE_VOICE_DIR") or os.path.join(
        os.path.dirname(os.path.abspath(os.getenv("DB_PATH", "bridge.sqlite3"))), "voice-out")


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS voice_settings (channel TEXT NOT NULL, sender TEXT NOT NULL, "
               "mode TEXT NOT NULL, PRIMARY KEY(channel, sender))")


USABLE = "可以用，由她決定"
LABELS = {"off": "關", "auto": USABLE, "on": USABLE}
CHANGED = {"off": "語音關了，只回文字。",
           "auto": f"語音可以用了：你傳語音來，{HER}預設用語音回；其他時候要不要用由她決定。文字一律先到。"}
CHANGED["on"] = CHANGED["auto"]


def mode(db, channel, sender):
    try:
        row = db.execute("SELECT mode FROM voice_settings WHERE channel=? AND sender=?", (channel, sender)).fetchone()
    except Exception:  # noqa: BLE001 - 測試用的假 DB 或還沒建表
        return "off"
    return row[0] if row else "auto"  # 沒設過＝可以用，由她決定


def is_command(text):
    parts = (text or "").split()
    return bool(parts) and parts[0].lower() in COMMANDS


def command(db, channel, sender, text):
    parts = (text or "").split()
    if len(parts) >= 2 and parts[1] in MODES:
        with db:
            db.execute("INSERT OR REPLACE INTO voice_settings VALUES (?, ?, ?)", (channel, sender, MODES[parts[1]]))
        return CHANGED[MODES[parts[1]]]
    current = LABELS[mode(db, channel, sender)]
    return f"語音回覆現在是：{current}\n切換：/語音 自動、/語音 關" + ""


EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")


# （笑）(歪頭) *伸懶腰*：念出來很怪。只看純中文的短括號，(AI)、（約 30 度）這種不動。
STAGE_RE = re.compile(r"[（(]([一-鿿、，～…\s]{1,12})[）)]|(?<!\*)\*([一-鿿、，～…\s]{1,12})\*(?!\*)")
# 只有整段都是表情／動作詞才算舞台動作，拿掉；（週一休館）（不含停車）（如果下雨）這種有資訊的留字、去括號。
STAGE_WORDS = sorted((
    "笑", "微笑", "偷笑", "苦笑", "大笑", "傻笑", "壞笑", "竊笑", "憋笑", "笑笑", "嘻嘻", "哈哈", "呵呵", "嘿嘿",
    "揮手", "揮揮手", "嘆氣", "嘆", "歪頭", "小聲", "小小聲", "輕聲", "低聲", "眨眼", "眨眨眼", "點頭", "搖頭",
    "吐舌", "吐舌頭", "聳肩", "伸懶腰", "打哈欠", "打呵欠", "撇嘴", "噘嘴", "嘟嘴", "臉紅", "害羞", "哼", "抱胸",
    "攤手", "捂臉", "扶額", "摸頭", "摸摸頭", "拍拍", "拍手", "鼓掌", "戳戳", "比讚", "撒嬌", "翻白眼", "白眼",
    "偷看", "偷瞄", "碎念", "嘀咕", "嘟囔", "歡呼", "得意", "無奈", "驚訝", "愣住", "發呆", "抱抱", "跺腳", "轉圈",
    "揉眼睛", "咳咳", "咳", "清喉嚨", "想了想", "沉默", "停頓", "瞇眼", "挑眉", "皺眉", "鬆口氣", "鬆了口氣",
    "深呼吸", "托腮", "抓頭", "搔頭", "低頭", "抬頭", "轉頭", "別過頭", "伸手", "比心", "眨眼睛",
), key=len, reverse=True)
STAGE_FILLER = re.compile("|".join(map(re.escape, STAGE_WORDS)) + r"|輕輕地?|偷偷地?|一下|一聲|[地著了、，～…\s]")


def _stage(match):
    inner = match.group(1) if match.group(1) is not None else match.group(2)
    if not STAGE_FILLER.sub("", inner):
        return ""  # 全是動作／表情詞
    words = inner.strip(" 、，")
    return f"，{words}，" if match.group(1) is not None else words  # 括號換成停頓；*強調* 只留字
BULLET_RE = re.compile(r"^(?:[-*+・•]|\d{1,2}[.)、])\s+")

# ---------- 念前的數字與符號：只動寫法明確的，拿不準就原樣；數值一律不改 ----------
NUM = r"\d+(?:\.\d+)?"
FULL_DATE_RE = re.compile(r"(?<![\d/.\-])((?:19|20)\d{2})([/\-.])(\d{1,2})\2(\d{1,2})(?![\d/.\-])")
RANGE_RE = re.compile(rf"(?<![\d.])({NUM}(?:°C|°c|℃|°|%|％|度)?)\s*[~～〜]\s*(?=[-−]?\d)")
DIGIT_DASH_RE = re.compile(r"(?<=\d)\s*[—–―]\s*(?=\d)")
# 「2-3%」「18-23°C」：連字號只有後面緊接單位才當範圍（電話、編號、日期不動）
HYPHEN_RANGE_RE = re.compile(rf"(?<![\d.\-/])({NUM})\s?-\s?({NUM})(?=\s*(?:%|％|°|℃|度))")
PERCENT_RANGE_RE = re.compile(rf"({NUM})\s*到\s*({NUM})\s*[%％]")
SIGNED_PERCENT_RE = re.compile(rf"(?<![\dA-Za-z.])([+＋]|[-−])\s?({NUM})\s*[%％]")
PERCENT_RE = re.compile(rf"({NUM})\s*[%％]")
BELOW_ZERO_RE = re.compile(rf"(?<![\dA-Za-z.])[-−]({NUM})\s*(?=°C|°c|℃|°(?![Ff])|度)")
CELSIUS_RE = re.compile(rf"({NUM})\s*(?:°C|°c|℃|°(?![CFcf]))")
FAHRENHEIT_RE = re.compile(rf"({NUM})\s*(?:°F|°f|℉)")
PAUSE_DASH_RE = re.compile(r"\s*(?:—{1,3}|―{1,3}|─{2,3})\s*")
# 「3/4」可能是四分之三：只有旁邊明顯是日期的才換成「3月4日」（後面接星期／時段／時間／到，或前面是從／到／日期）
MONTH_DAY_RE = re.compile(r"(?<![\d/.:：%])(\d{1,2})/(\d{1,2})(?![\d/.:：%])")
DATE_AFTER = re.compile(r"\s*(?:[（(][一二三四五六日天][）)]|週|周|星期|禮拜|早上|上午|中午|下午|晚上|傍晚|凌晨|半夜|"
                        r"\d{1,2}\s*[:：點]|到|~|～|起|開始|截止|當天|那天|號)")
WEEKDAY_RE = re.compile(r"(\d{1,2}月\d{1,2}日)\s*[（(]([一二三四五六日天])[）)]")
DATE_BEFORE = re.compile(r"(?:從|到|在|於|日期|截止|期限|預計|改到|延到)\s*$")


def _date(match):
    year, _, month, day = match.groups()
    if not (1 <= int(month) <= 12 and 1 <= int(day) <= 31):
        return match.group(0)
    return f"{year}年{int(month)}月{int(day)}日"


def _after_number(match):
    """「18 - 23°C」的減號前面是數字：那是減號或範圍，不是零下／負號，拿不準就不動。"""
    return match.string[:match.start()].rstrip()[-1:].isdigit()


def _month_day(match):
    month, day = int(match.group(1)), int(match.group(2))
    text = match.string
    dated = DATE_AFTER.match(text, match.end()) or DATE_BEFORE.search(text, 0, match.start())
    if not (1 <= month <= 12 and 1 <= day <= 31) or not dated:
        return match.group(0)
    return f"{month}月{day}日"


def spoken_numbers(text):
    """18~23 → 18到23、50% → 百分之50、-3°C → 零下3度、2026/11/21 → 2026年11月21日、——→停頓。
    只換寫法，數字本身一個都不改；看不出是日期的「3/4」原樣留著。"""
    text = FULL_DATE_RE.sub(_date, text)
    text = RANGE_RE.sub(r"\1到", text)
    text = DIGIT_DASH_RE.sub("到", text)
    text = HYPHEN_RANGE_RE.sub(r"\1到\2", text)
    text = MONTH_DAY_RE.sub(_month_day, text)
    text = PERCENT_RANGE_RE.sub(r"百分之\1到\2", text)
    text = SIGNED_PERCENT_RE.sub(lambda m: m.group(0) if _after_number(m) else
                                 ("正" if m.group(1) in "+＋" else "負") + f"百分之{m.group(2)}", text)
    text = PERCENT_RE.sub(r"百分之\1", text)
    text = BELOW_ZERO_RE.sub(lambda m: m.group(0) if _after_number(m) else f"零下{m.group(1)}", text)
    text = re.sub(r"華氏\s*華氏", "華氏", FAHRENHEIT_RE.sub(r"華氏\1度", text))
    text = WEEKDAY_RE.sub(r"\1星期\2", text)  # 3月4日（五）→ 3月4日星期五（不然括號會被當成動作念成停頓）
    text = CELSIUS_RE.sub(r"\1度", text)
    text = re.sub(r"(\d)\s*度[Cc](?![a-zA-Z])", r"\1度", text)
    text = PAUSE_DASH_RE.sub("，", text)
    return text


# ---------- 表格和程式碼不念 ----------
# 做法抄 DSH Go app/lib/speech/speech_out.dart 的 _fence／_tableRow／_rule（AGPL-3.0，
# https://github.com/ccch1mneyyy/dsh-Go commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356）。改過：
# 它看到「|…|」整行、沒頭沒尾的 ``` 就拿掉；這裡只認真的 Markdown 表格（有分隔列，或連續兩列以上的 |…|）
# 和圍欄程式碼（``` 後面要換行），正常說話裡的 A|B、`pip`、```ls```、---我先去洗澡 都照念。
FENCE_RE = re.compile(r"```[^\n`]*\n[\s\S]*?(?:```|\Z)")
RULE_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
TABLE_SPLIT_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")


def _cells(line):
    return len(line.strip().strip("|").split("|"))


def drop_tables_and_code(text):
    """拿掉圍欄程式碼、Markdown 表格、整行的分隔線；其他一個字都不動。"""
    lines = FENCE_RE.sub("\n", (text or "").replace("\r\n", "\n")).split("\n")
    out, index = [], 0
    while index < len(lines):
        line, after = lines[index], lines[index + 1] if index + 1 < len(lines) else ""
        boxed = line.lstrip().startswith("|")
        if "|" in line and "|" in after and TABLE_SPLIT_RE.match(after) and _cells(line) == _cells(after):
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].lstrip().startswith("|") == boxed:
                index += 1
        elif TABLE_ROW_RE.match(line) and TABLE_ROW_RE.match(after):  # 沒有分隔列的表格（模型偶爾漏掉）
            while index < len(lines) and TABLE_ROW_RE.match(lines[index]):
                index += 1
        else:
            if not RULE_RE.match(line):
                out.append(line)
            index += 1
    return "\n".join(out)


def prepare_for_tts(text):
    """念出來之前：拿掉表格、程式碼、Markdown、條列符號、括號動作、表情符號、引號、網址和來源；
    Discord 語音和桌寵共用。整則只有表格或程式碼就回空字串（呼叫端不出聲，字照樣看得到）。"""
    text = drop_tables_and_code(text)
    lines = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or re.match(r"^(來源|資料來源|參考|出處|Sources?)[:：]?", stripped) or re.match(r"^\[\d+\]", stripped):
            continue
        stripped = re.sub(r"^#{1,6}\s*", "", stripped)
        stripped = BULLET_RE.sub("", stripped)
        lines.append(stripped)
    spoken = " ".join(lines)
    spoken = re.sub(r"\[([^\]\n]+)\]\((?:https?://)?[^)\s]+\)", r"\1", spoken)  # [字](網址) 只念字
    spoken = re.sub(r"https?://\S+", "", spoken)
    spoken = spoken.replace("**", "").replace("__", "")
    spoken = spoken_numbers(spoken)  # 要在括號動作之前：「3/4（五）」的（五）是星期，不是動作
    spoken = STAGE_RE.sub(_stage, spoken)
    spoken = re.sub(r"\s*，\s*(?=[，。！？!?；;：:、])", "", spoken)  # 括號換成的停頓遇到原本的標點就併掉
    spoken = re.sub(r"(?<=[。！？!?；;：:、])\s*，\s*", "", spoken)
    spoken = re.sub("[「」『』“”\"]", "", spoken)
    spoken = re.sub(r"\[(\d+)\]|〔追問〕.*$", "", spoken)
    spoken = re.sub(r"[*_`#>|]+", "", spoken)
    spoken = EMOJI_RE.sub("", spoken)
    # EMOJI_RE 沒涵蓋的圖形符號：⏰⌛（2300–23FF）、■▶●（25A0–25FF）、⭐⬆（2B00–2BFF）、數字鍵帽、〰〽㊗㊙
    spoken = re.sub("[⌀-⏿■-◿⬀-⯿⃣〰〽㊗㊙]", "", spoken)
    spoken = re.sub(r"\s*[・•]\s*", "，", spoken)
    return re.sub(r"\s+", " ", spoken).strip(" ，")


def speak_chars(plan):
    """設定頁的語音字數上限；不在選項裡就用預設。"""
    value = str((plan or {}).get("speak_chars", SPEAK_CHARS))
    return int(value) if value in SPEAK_CHOICES else SPEAK_CHARS


def speakable(text, limit=SPEAK_CHARS):
    """拿掉網址、來源、Markdown、表情符號；太長就切在句尾，只念前面一段（limit 個字以內）。"""
    spoken = prepare_for_tts(text)
    if len(spoken) <= limit:
        return spoken
    head = spoken[:limit]
    cut = max(head.rfind(mark) for mark in "。！？!?～")
    return head[:cut + 1] if cut >= limit // 3 else head.rstrip("，、 ") + "……"


def purge():
    folder = out_dir()
    now = time.time()
    for name in os.listdir(folder) if os.path.isdir(folder) else ():
        path = os.path.join(folder, name)
        try:
            if now - os.path.getmtime(path) > KEEP:
                os.remove(path)
        except OSError:
            pass


def file_for(token):
    if not TOKEN_RE.fullmatch(token or ""):
        return None
    path = os.path.join(out_dir(), token + ".m4a")
    try:
        fresh = time.time() - os.path.getmtime(path) <= KEEP  # 過期的不給（purge 還沒清到也一樣）
    except OSError:
        return None
    return path if fresh and os.path.isfile(path) else None


def ffmpeg():
    return os.getenv("FFMPEG") or shutil.which("ffmpeg") or ""


def to_m4a(wav):
    """wav → 聊天軟體要的 m4a（ffmpeg，不開視窗）；暫存放系統暫存區、用完就刪。做不到回 None。"""
    exe = ffmpeg()
    if not wav or not exe:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="xl-voice-") as folder:
            target = os.path.join(folder, "voice.m4a")  # m4a 的 moov 要回頭寫，不能直接寫到 pipe
            subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-f", "wav", "-i", "pipe:0",
                            "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", target],
                           input=wav, capture_output=True, check=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            with open(target, "rb") as handle:
                return handle.read()
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning("voice m4a convert failed (%s)", type(exc).__name__)
        return None


def file_to_m4a(source, target):
    """收到的錄音檔（Discord 語音訊息是 ogg/opus）→ m4a（聽寫那段送的格式）。ffmpeg 不開視窗、60 秒逾時。
    成功回 True；沒有 ffmpeg 或轉不了回 False（target 不留半個檔）。"""
    exe = ffmpeg()
    if not source or not exe:
        return False
    try:
        subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(source), "-vn",
                        "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", "-f", "mp4", str(target)],
                       capture_output=True, check=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return os.path.isfile(target) and os.path.getsize(target) > 0
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning("received audio convert failed (%s)", type(exc).__name__)
        try:
            os.remove(target)
        except OSError:
            pass
        return False


class Voice:
    """fish：line_fish.Fish；choose()：{'model', 'voice', 'allowed', …}（設定頁）。沒金鑰就只回文字。"""

    def __init__(self, fish=None, choose=None):
        self.fish = fish
        self.choose = choose or dict

    def plan(self):
        try:
            return dict(self.choose() or {})
        except Exception:  # noqa: BLE001 - 設定讀不到就用預設
            return {}

    def ready(self):
        return bool(self.fish and self.fish.ready())

    async def alive(self):
        """聲音準備好了沒（設定頁、/控制 的燈號）：看金鑰在不在。"""
        return self.ready()

    async def speak(self, text):
        """回傳 (本機代號 /voice/<token>.m4a, 長度毫秒)；做不到回 None（只回文字，不影響正常回覆）。"""
        plan = self.plan()
        spoken = speakable(text, speak_chars(plan))
        if not spoken:
            return None
        if not self.ready():
            return None  # 沒金鑰：只回文字
        return await self._speak_fish(spoken, plan)

    async def _speak_fish(self, spoken, plan):
        if plan.get("allowed") is False:  # 超過每日語音上限
            return None
        made = await self.fish.tts(spoken, model=plan.get("model") or "s2.1-pro", voice=plan.get("voice"),
                                   purpose="line")
        if not made:
            return None
        wav, duration = made
        m4a = await asyncio.to_thread(to_m4a, wav)
        if not m4a:
            return None
        return self._save(m4a, duration)

    def _save(self, data, duration):
        os.makedirs(out_dir(), exist_ok=True)
        purge()
        token = secrets.token_hex(16)
        with open(os.path.join(out_dir(), token + ".m4a"), "wb") as sink:
            sink.write(data)
        return f"/voice/{token}.m4a", duration

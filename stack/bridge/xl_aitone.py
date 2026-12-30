"""

用法：
    hits = detect(text)            # 一則回覆 → {類別: [命中的原文片段]}
    table = tally(replies)         # 一串回覆 → 每類幾則命中、命中次數、例句；加上整段才看得出來的指標
類別（KINDS）：中文聊天裡常見的 AI 腔。

抄誰：
- humanizer-zh（op7418/Humanizer-zh，MIT，Copyright (c) 2026 歸藏）：
  SKILL.md 的模式清單——1「不是 X，而是 Y」、7 句式開頭複讀、12 AI 高頻詞、19／20 粗體與標題、
  22 客服腔、27「進行＋動詞」、31 套話收尾。只抄分類和判斷原則（「只用於抬高語氣的假對比才算」），
  例句和詞表是自己寫的台灣口語版；那份是寫文章用的，聊天另加：句尾句號、每則都問、條列、套話共情。
- OpenCC（BYVoid，Apache-2.0，已在 NOTICES）：stack/third_party/opencc/TWPhrases.txt 的「大陸詞→台灣詞」
  對照拿來找中國用語（只用兩邊不同、2 字以上的詞）；聊天常見、TWPhrases 沒收的詞自己補一小表（CN_CHAT）。
- line_style（本專案）：opener（開頭語）、question_end（問句收尾）、EMOJI。
- shuorenhua（MrGeDiao/shuorenhua，MIT）：「過度接住／心理判斷腔」這一類（OVERCATCH）和「受保護片段不動」
  （引用、程式碼、網址）。詞是自己寫的台灣聊天版，沒抄詞表。
"""
from __future__ import annotations

import re
import statistics
from collections import Counter
from pathlib import Path

import line_style

ROOT = Path(__file__).resolve().parents[2]
TWPHRASES = ROOT / "stack" / "third_party" / "opencc" / "TWPhrases.txt"

KINDS = {
    "not_but": "「不是…而是」類假對比",
    "listing": "條列／小標／粗體",
    "empathy": "套話共情（我能理解你的感受…）",
    "ask_end": "句尾又丟問題",
    "period_end": "句尾句號",
    "written": "書面詞（進行、針對、此外…）",
    "offer": "結尾提議幫忙（要不要我…）",
    "emoji_many": "emoji 一則兩個以上",
    "cn_terms": "中國用語",
    "opener_repeat": "跟最近幾則同一個開頭",
    "overcatch": "過度接住（我都在／我在這裡／接住你）",
    "recap": "把之前三件以上的事整串重講",
    "self_repeat": "跟前三則重複同一句（口頭禪）",
}

# --- 1. 假對比 -------------------------------------------------------------------------------------
# humanizer-zh #1：兩半都有資訊的保留。聊天裡最常見的 AI 腔是「不是 A，是 B／而是 B」「與其說…不如說」
# 「不只是…更是」。「是不是」「不是嗎」「也不是不行」這類口語不算。
NOT_BUT = re.compile(
    r"(?<![是也就還倒])不是[^，。！？!?\n]{1,24}[，,、]\s*(?:而是|是|更是|只是)[^，。！？!?\n]{1,30}"
    r"|與其說[^。！？!?\n]{1,30}不如說"
    r"|不(?:只|僅|單)是[^。！？!?\n]{1,30}(?:更是|也是|而是)"
    r"|(?<![是也就還倒])不是因為[^。！？!?\n]{1,24}而是")
NOT_BUT_SKIP = re.compile(r"不是[嗎吧啦喔耶欸啊呀]|是不是|不是不")

# --- 2. 條列／小標／粗體 ------------------------------------------------------------------------------
LIST_LINE = re.compile(r"^\s*(?:[-*•・●▪︎◦]\s+|\d{1,2}[.)、．]\s*|[①-⑩]|[一二三四五六七八九十][、.．]|#{1,6}\s)", re.M)
BOLD = re.compile(r"\*\*[^*\n]{1,40}\*\*")
SEQ_WORDS = re.compile(r"首先[，,].{0,80}?(?:其次|再來|接著|然後|最後)")

# --- 3. 套話共情（同理是不是套話；persona 已寫「不要說『我聽你講』這種空話」） -------------------
EMPATHY = re.compile(
    r"我(?:能|可以|完全|很能)?(?:夠)?理解(?:你|妳)(?:的)?(?:感受|心情|感覺|想法)?"
    r"|(?:你|妳)的(?:感受|心情|情緒|感覺)(?:是|很)?(?:很)?(?:正常|合理|重要|被看見|值得)"
    r"|這(?:種感覺|樣的感受|些情緒|很)?(?:是)?很正常的"
    r"|聽起來(?:你|妳)(?:真的|好像|似乎)?"
    r"|謝謝(?:你|妳)(?:願意)?(?:跟我|和我)?分享"
    r"|(?:你|妳)並不孤單"
    r"|(?:你|妳)已經做得很好了|給自己一點(?:時間|空間)"
    r"|照顧好自己|允許自己")

# --- 4. 書面詞（humanizer-zh #12、#27 的台灣聊天版；聊天裡幾乎不會講） ----------------------------------
WRITTEN = re.compile(
    r"進行|針對|此外|然而|因此|總而言之|總之|綜上|首先|其次|值得一提|需要注意的是|具體來說|以下是|是否"
    r"|以及|並且|從而|予以|亦即|有助於|旨在|對此|鑑於|基於此|換言之|一方面|另一方面")

# --- 5. 結尾提議幫忙（LLM 不讓對話停下來，最常見的就是「要不要我…」） -------------------
# 只算「幫他做事」的提議。陪伴句（要不要我陪你、想聊再丟一句）朋友也會講，有這類句子的回覆
# 沒有比較差，而且提醒句「別主動說要幫他查、幫他做」本來就不是講陪伴。
OFFER = re.compile(
    r"要不要我(?:幫你|幫妳|來|先|去)(?!陪)|需要我(?:幫|再幫)|我可以(?:幫你|幫妳)|有(?:什麼|任何)(?:需要|問題)(?:的話)?(?:再|隨時|都)"
    r"|隨時(?:跟我說|告訴我|叫我)|希望(?:這|對你|對妳|能)(?:有)?(?:幫助|幫上)")

# --- 5b. 過度接住（shuorenhua「過度接住／心理判斷腔」的台灣聊天版，MIT）：一直保證「我都在」、替對方下心理結論。
# 「我都在家」「我一直在想」不算（在後面接別的字）。
OVERCATCH = re.compile(
    r"我(?:都|也|會|一直|隨時|隨時都|會一直|一直都)?在(?:這裡|這邊)?(?:陪(?:著)?(?:你|妳))?(?=[，。！～、\s喔啦呢唷]|$)"
    r"|我有在聽|(?:接住|接著)(?:你|妳)(?![們])|不用(?:向|跟)我解釋"
    r"|(?:你|妳)(?:只是|不是)(?:想太多|太敏感|敏感|矯情|玻璃心)")

# --- 5c. 重講前情、自我重複：要對話脈絡，偵測器吃 earlier（之前使用者講過的話）、recent（她前幾則）
STOP_GRAMS = set("""今天 明天 昨天 一個 什麼 沒有 覺得 真的 不是 我們 你們 可以 這樣 那個 這個 就是 自己 而且 一直 好像
有點 不想 想要 要不 不要 時候 所以 因為 但是 還是 然後 已經 一下 一點 知道 現在 怎麼 不會 我的 你的 我在 你在 也是 就好
一樣 喜歡 不用 不過 其實 大家 感覺 為什 這麼 那麼 很多 一起 這種 那種 這些 那些 還有 的話 起來 下來 出來 過去 我也 你也
看看 說說 說話 跟你 跟我 給你 給我 我要 你要 想說 欸我 有沒 好啦 算了""".split())
_CJK = re.compile(r"[一-鿿]+")
# 含這些字的雙字詞多半是虛詞組合（得很、說要、你今、個月），算「重講前情」時不當關鍵詞
FUNC_CHARS = set("你妳我他她它們的了是很得說要在個也都就還會能可一不這那有沒嗎呢吧啦喔欸哦嗯好太最再又才把被讓給跟和與到去來"
                 "上下過著今天明昨近直接點些麼什怎樣種多少想覺真")


def _grams(text, n):
    out = set()
    for run in _CJK.findall(plain(text)):
        out.update(run[i:i + n] for i in range(len(run) - n + 1))
    return out


def recap(text, earlier):
    """這則回覆把幾則「之前」（不含這輪和上一輪）使用者講過的事又講一遍：回被點到的那幾則的共同詞。
    AI 愛把整段對話摘要重播（「今天你從早餐、天氣、影集到貓…」），真人只接眼前這句。"""
    def keys(t):
        return {g for g in _grams(t, 2) - STOP_GRAMS if not (set(g) & FUNC_CHARS)}
    mine = keys(text)
    called = []
    for old in earlier:
        shared = sorted((mine & keys(old)) - set(called))
        if shared:
            called.append(shared[0])
    return called


def self_repeat(text, recent, prompt=""):
    """跟她前三則重複的片段：4 字以上任何位置，或 3 字在泡泡開頭／結尾（口頭禪位置，像每則都「去睡吧」）。
    使用者講過的字不算（接話會重複對方的詞）；prompt 可以是這輪的話，或到這輪為止使用者講過的全部。"""
    said = "\n".join(prompt) if isinstance(prompt, (list, tuple)) else str(prompt or "")
    echo = _grams(said, 3) | _grams(said, 4)
    before4 = set().union(*[_grams(r, 4) for r in recent[-3:]]) if recent else set()
    found = sorted((_grams(text, 4) & before4) - echo)

    def edges(t):
        out = set()
        for line in str(t or "").splitlines():
            runs = _CJK.findall(plain(line))
            if runs:
                out.update({runs[0][:3], runs[-1][-3:]})
        return {g for g in out if len(g) == 3}
    before3 = set().union(*[edges(r) for r in recent[-3:]]) if recent else set()
    found += sorted((edges(text) & before3) - echo - STOP_GRAMS)
    # 片段裡有他講過的話題詞（剛看完的影集、那隻貓、現在用的手機…）是在接同一個話題，不算口頭禪；
    # 只留叮嚀／套話這種跟話題無關的重複（慢慢呼吸、洗個熱水澡、辛苦你了）。
    topic = {g for g in _grams(said, 2) - STOP_GRAMS if not (set(g) <= FUNC_CHARS)}
    body = plain(text)
    marks = [False] * len(body)  # 她這則裡蓋到話題詞的字
    for i in range(len(body) - 1):
        if body[i:i + 2] in topic:
            marks[i] = marks[i + 1] = True

    def on_topic(g):
        start = body.find(g)
        while start >= 0:
            if any(marks[start:start + len(g)]):
                return True
            start = body.find(g, start + 1)
        return False
    found = [g for g in found if not on_topic(g)]
    merged = []
    for g in found:  # 疊在一起的 4-gram 只留一個代表
        if not any(g in m or m in g for m in merged):
            merged.append(g)
    return merged


# --- 6. 中國用語 -----------------------------------------------------------------------------------
# 聊天常見、TWPhrases 沒收的（自己整理；都是台灣口語不會這樣講、或台灣有固定說法的）
CN_CHAT = {
    "視頻": "影片", "質量": "品質", "信息": "訊息", "網絡": "網路", "軟件": "軟體", "外賣": "外送", "地鐵": "捷運",
    "酸奶": "優格", "點贊": "按讚", "靠譜": "可靠", "給力": "厲害", "小夥伴": "朋友", "咱們": "我們", "咋": "怎麼",
    "挺好": "蠻好", "挺不錯": "蠻不錯", "挺好的": "蠻好的", "打車": "叫車", "早上好": "早安", "晚上好": "晚安",
    "老鐵": "朋友", "走心": "用心", "接地氣": "親民", "宅家": "待在家", "好滴": "好的", "嗯呢": "嗯嗯",
    "回頭見": "再見", "這會兒": "現在", "一會兒": "等一下", "待會兒": "等一下",
    "沒事兒": "沒事", "哪兒": "哪裡", "這兒": "這裡", "那兒": "那裡", "公交": "公車", "出租車": "計程車",
    "高鐵票": "", "手機號": "手機號碼", "激活": "啟用", "優化": "", "登錄": "登入", "賬號": "帳號", "帳戶": "",
    "屏幕": "螢幕", "鼠標": "滑鼠", "鏈接": "連結", "文件夾": "資料夾", "博主": "部落客", "網紅": "",
}
CN_SKIP_LIST = {k for k, v in CN_CHAT.items() if not v}  # 空值＝台灣也講，不算
# TWPhrases 裡台灣日常也常講的（「對象」是交往對象、「好消息」「打開」「類型」…），不算中國用語
CN_SKIP_LIST |= set("保存 交互 局部 循環 查看 打開 消息 項目 文件 實例 聯繫 性能 智能 審覈 對象 數據 發送 截取 設置 創建 映射 "
                    "打印 呼出 拷貝 類型 概率 圖像 連接 運行 通信 集成 屏蔽 禁用 掛斷 添加 觸摸 相冊 註銷 聲明 調用 圖庫 "
                    "在線 優化 公元 咖喱 塑料 低級 高端 高清 冰棍 奶酪 免提 刷新 導入 導出 擴展 搜索 批量 文檔 "
                    "幾率 屏幕截圖 涼菜 錄像 實時 激光 信號 存儲 存盤 復印 複印 盤片 黑客 博客 壁紙 外置 內置 "
                    "設備 視圖 菜單 窗口 用戶 界面".split())
_CN_EXTRA = None


def _tw_phrases():
    """TWPhrases.txt 的 key（大陸說法，已是繁體字形）→ 台灣說法；只收兩邊不同、2 字以上、純中文的。"""
    global _CN_EXTRA
    if _CN_EXTRA is None:
        table = {}
        try:
            for line in TWPHRASES.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith("#") or "\t" not in line:
                    continue
                key, values = line.split("\t", 1)
                first = values.split()[0] if values.split() else ""
                if len(key) >= 2 and first and key != first and re.fullmatch(r"[一-鿿]+", key):
                    table[key] = first
        except OSError:
            table = {}
        _CN_EXTRA = table
    return _CN_EXTRA


def cn_table():
    table = dict(_tw_phrases())
    table.update({k: v for k, v in CN_CHAT.items() if v})
    return table


_CN_RE = None


def _cn_re():
    global _CN_RE
    if _CN_RE is None:
        words = sorted(cn_table(), key=len, reverse=True)
        _CN_RE = re.compile("|".join(map(re.escape, words))) if words else re.compile(r"(?!x)x")
    return _CN_RE


# --- 不檢查的地方：網址、程式碼、引用（引號裡可能是他說的話或查到的原文） ---------------------------------
KEEP = re.compile(r"```.*?(?:```|\Z)|`[^`\n]+`|https?://\S+|^[ \t]*>.*$|「[^「」\n]*」|『[^『』\n]*』|“[^“”\n]*”",
                  re.S | re.M)


def plain(text):
    """拿掉網址、程式碼、引用、引號內的字（換成空白，保留長度不重要）。"""
    return KEEP.sub(" ", str(text or ""))


def _last_line(text):
    lines = [ln.strip() for ln in str(text or "").strip().splitlines() if ln.strip()]
    return lines[-1] if lines else ""


TAIL_JUNK = re.compile(r"[\s" + "".join(sorted(set("😏😌😤🥺😂🤣❤️👍👎~～"))) + r"]+$")


def period_end(text):
    """泡泡（每一行）用「。」結尾的行數。簡訊句尾句號看起來比較不真誠。"""
    count = 0
    for line in str(text or "").splitlines():
        body = line_style.EMOJI.sub("", line).strip()
        if body.endswith("。"):
            count += 1
    return count


def detect(text, *, recent=(), earlier=(), prompt=""):
    """一則回覆 → {類別: [命中片段]}（沒命中的類別不放）。recent：這一則之前幾則她的回覆（算重複開頭、口頭禪）；
    earlier：這輪之前使用者講過的話（照順序；算重講前情時不看最後一則，上一輪接著講是正常的）；prompt：這輪的話。"""
    raw = str(text or "")
    body = plain(raw)
    hits: dict[str, list] = {}

    def add(kind, items):
        items = [str(i).strip() for i in items if str(i).strip()]
        if items:
            hits.setdefault(kind, []).extend(items)

    add("not_but", [m.group(0) for m in NOT_BUT.finditer(body) if not NOT_BUT_SKIP.match(m.group(0))])
    add("listing", [m.group(0) for m in LIST_LINE.finditer(raw)] + BOLD.findall(raw)
        + [m.group(0)[:20] for m in SEQ_WORDS.finditer(body)])
    add("empathy", [m.group(0) for m in EMPATHY.finditer(body)])
    if line_style.question_end(raw):
        add("ask_end", [_last_line(raw)[-20:]])
    ends = period_end(raw)
    if ends:
        add("period_end", [ln.strip()[-12:] for ln in raw.splitlines() if line_style.EMOJI.sub("", ln).strip()
                           .endswith("。")])
    add("written", WRITTEN.findall(body))
    add("offer", [m.group(0) for m in OFFER.finditer(body)])
    emojis = line_style._emojis(raw)
    if len(emojis) >= 2:
        add("emoji_many", ["".join(emojis)])
    add("cn_terms", [w for w in _cn_re().findall(body) if w not in CN_SKIP_LIST])
    head = line_style.opener(raw)
    if head and any(line_style.opener(r) == head for r in list(recent)[-5:]):
        add("opener_repeat", [head])
    add("overcatch", [m.group(0) for m in OVERCATCH.finditer(body)])
    called = recap(raw, list(earlier)[:-1])
    if len(called) >= 3:
        add("recap", ["、".join(called[:5])])
    add("self_repeat", self_repeat(raw, list(recent), list(earlier) + [prompt]))
    return hits


def tally(replies, *, prompts=None):
    """一串回覆（同一段對話照順序）→ 每類：幾則命中（replies）、命中次數（hits）、例句（最多 3）；
    外加整段的數字：回覆長度平均／標準差、純短回（≤6 字）比例、問句收尾率、句號收尾泡泡數。"""
    rows = [str(r or "") for r in replies]
    asks = [str(p or "") for p in (prompts or [])]
    per = {k: {"replies": 0, "hits": 0, "examples": []} for k in KINDS}
    details = []
    for index, reply in enumerate(rows):
        found = detect(reply, recent=rows[max(0, index - 5):index], earlier=asks[:index],
                       prompt=asks[index] if index < len(asks) else "")
        details.append(found)
        for kind, items in found.items():
            per[kind]["replies"] += 1
            per[kind]["hits"] += len(items)
            if len(per[kind]["examples"]) < 3:
                per[kind]["examples"].append({"n": index + 1, "hit": items[0][:30], "reply": reply[:120]})
    lengths = [len(re.sub(r"\s", "", r)) for r in rows if r.strip()]
    lines = [ln for r in rows for ln in r.splitlines() if ln.strip()]
    whole = {
        "replies": len(rows),
        "len_mean": round(statistics.mean(lengths), 1) if lengths else 0,
        "len_sd": round(statistics.pstdev(lengths), 1) if len(lengths) > 1 else 0,
        "short_rate": round(sum(1 for n in lengths if n <= 6) / len(lengths), 3) if lengths else 0,
        "ask_rate": round(per["ask_end"]["replies"] / len(rows), 3) if rows else 0,
        "bubbles": len(lines),
        "period_bubbles": sum(period_end(r) for r in rows),
        "any_hit_rate": round(sum(1 for d in details if d) / len(rows), 3) if rows else 0,
    }
    return {"kinds": per, "whole": whole, "details": details}


def compare(before, after):
    """兩次 tally 的每類命中則數對照：{kind: (前, 後)}。"""
    return {k: (before["kinds"][k]["replies"], after["kinds"][k]["replies"]) for k in KINDS}


def counts(table):
    return Counter({k: v["replies"] for k, v in table["kinds"].items()})

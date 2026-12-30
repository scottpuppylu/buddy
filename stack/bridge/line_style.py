"""她自己最近的回覆帳本：抓口頭禪、重複的開場、太常用問句收尾。

為什麼：她會在不同回覆裡一再用同一個片語，幾乎每則都用問句收尾；line_pick 只拿回覆跟固定範例比，從不比她自己最近說過的話。
對標：
- Antislop（Paech et al., ICLR 2026, arXiv 2510.15061）：統計出現次數遠高於基準的片語（slop profile）再避開；
  拿不到 logits，所以在回覆層做：統計 → 附註 → 多版挑選時扣分。
- 跨輸出的 self-repetition（Salkar et al. 2022, arXiv 2210.08145）：不同輸出之間重複的 n-gram，比單則內的重複更容易被察覺。
- distinct-n（Li et al. 2016, arXiv 1510.03055）。
附註只用正面說法、不把口頭禪寫進提示（寫進去反而提醒她）。
正式程式不再寫 reply_log；
正式資料庫裡的舊表留著不刪。帳本和口頭禪統計（record、recent_profile、turn_note、repeats）只有 stack/evals（含 line_pick 扣分）在用。
"""
from __future__ import annotations

import re
import time
from collections import Counter

from her_name import HER

CHANNEL = "line"
KEEP = 200            # 每人保留幾則
STYLE_WINDOW = 30     # 看最近幾則
CATCH_MIN = 3         # 4～6 字片語在幾則不同回覆裡出現就算口頭禪
OPENER_WINDOW = 10
Q_WINDOW = 3          # 最近 3 則有 2 則以上問句收尾，這一則就不問
Q_BUDGET = 2
PUNCT = re.compile(r"[\s，。！？、～~…,.!?;；:：「」『』（）()\[\]【】\"'😏😌😤🥺😂🤣❤️👍👎]+")
# 很常見、本來就會一直出現的字串，不算口頭禪
COMMON = ("你今天", "我覺得", "是不是", "怎麼了", "有沒有", "什麼時候", "不要", "可以", "好啦", "真的", "就是", "這樣")


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS reply_log (channel TEXT NOT NULL, sender TEXT NOT NULL, at REAL NOT NULL, "
               "prompt TEXT NOT NULL, text TEXT NOT NULL, opener TEXT NOT NULL, q_end INTEGER NOT NULL)")


def squash(text):
    return PUNCT.sub("", text or "")


INTERJECTIONS = "哼欸哈蛤嘖唉喔嗯齁吼噗呵嘿哇啊耶"
CARE = re.compile(r"喝(?:口)?水|吃(?:了)?沒|吃飯|去睡|早點睡|去躺|躺著|我(?:在這邊|在這)?等你|我等你")
# 沒有「？」結尾的二選一（「是累了還是又被誰氣到了吧」）也要算
CHOICE = re.compile(r"還是[^。！？!?\n]{1,30}(?:[？?]|嗎|呢|吧)")
CARE_WINDOW = 6
CARE_BUDGET = 2


def opener(text):
    body = (text or "").strip()
    lead = re.match(f"[{INTERJECTIONS}]+", body)
    if lead:  # 「哼，…」「嗯嗯～」：開頭的語氣詞本身就是開場（很常用「哼」）
        return lead.group(0)[:5]
    first = re.split(r"[，。！？!?,~～…\n]", body, maxsplit=1)[0]
    return squash(first)[:5]


def question_end(text):
    body = re.sub(r"[\s😏😌😤🥺😂🤣]+$", "", (text or "").strip())
    lines = [line for line in body.splitlines() if line.strip() and not line.lstrip().startswith("〔")]
    return bool(lines) and bool(re.search(r"[？?][」』）)]?$", lines[-1].strip()))


def record(db, sender, prompt, reply, now=None):
    text = str(reply or "").strip()
    if not text:
        return
    init(db)
    with db:
        db.execute("INSERT INTO reply_log VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (CHANNEL, sender, now or time.time(), str(prompt or "")[:500], text[:600],
                    opener(text), int(question_end(text))))
        db.execute("DELETE FROM reply_log WHERE channel=? AND sender=? AND rowid NOT IN (SELECT rowid FROM reply_log "
                   "WHERE channel=? AND sender=? ORDER BY at DESC LIMIT ?)", (CHANNEL, sender, CHANNEL, sender, KEEP))


def _grams(text, sizes=(4, 5, 6)):
    body = squash(text)
    return {body[i:i + n] for n in sizes for i in range(len(body) - n + 1)}


def catchphrases(texts, prompts=()):
    """在 ≥CATCH_MIN 則不同回覆裡出現的 4～6 字片語（扣掉使用者原話裡就有的、常見字串；只留最長的）。"""
    said = squash("".join(prompts))
    counts = Counter(g for text in texts for g in _grams(text))
    found = {g for g, c in counts.items() if c >= CATCH_MIN and g not in said
             and not any(word in g and len(g) - len(word) <= 1 for word in COMMON)}
    return sorted((g for g in found if not any(g != other and g in other for other in found)), key=len, reverse=True)


def recent_profile(db, sender):
    init(db)
    rows = db.execute("SELECT prompt, text, opener, q_end FROM reply_log WHERE channel=? AND sender=? "
                      "ORDER BY at DESC LIMIT ?", (CHANNEL, sender, STYLE_WINDOW)).fetchall()
    texts = [row[1] for row in rows]
    openers = Counter(opener(row[1]) for row in rows[:OPENER_WINDOW])
    openers = {o: c for o, c in openers.items() if len(o) >= 2 or (o in INTERJECTIONS and c >= 3)}
    catch = catchphrases(texts, [row[0] for row in rows])
    catch += [g for g in disliked_grams(db, sender) if any(g in squash(t) for t in texts) and g not in catch]
    recent = texts[:CARE_WINDOW]
    return {"catch": catch,
            "openers": sorted(o for o, c in openers.items() if c >= 2),
            "q_recent": sum(row[3] for row in rows[:Q_WINDOW]),
            "care": sum(bool(CARE.search(t)) for t in recent),
            "choice": sum(bool(CHOICE.search(t)) for t in recent)}


DISLIKE_DAYS = 14
DISLIKE_REASONS = (f"不像{HER}", "太客套", "太重複")


def disliked_grams(db, sender, now=None):
    """他按 👎（不像夥伴／太客套／太重複）的回覆裡的 5 字片語，14 天內也當成要避開的說法。"""
    try:
        rows = db.execute("SELECT reply FROM feedback WHERE channel=? AND sender=? AND rating=-1 AND at>=? AND reason IN "
                          f"({','.join('?' * len(DISLIKE_REASONS))})",
                          (CHANNEL, sender, (now or time.time()) - DISLIKE_DAYS * 86400, *DISLIKE_REASONS)).fetchall()
    except Exception:  # noqa: BLE001 - 還沒有 feedback 表
        return []
    return sorted({g for row in rows for g in _grams(row[0], (5,))})


def turn_note(profile):
    """這一輪的正面提示（不點名口頭禪）。沒事就回空字串。"""
    parts = []
    if profile["q_recent"] >= Q_BUDGET:
        parts.append("這一則用你的反應或一句叮嚀收尾，不用問句。")
    if profile["openers"]:
        parts.append("開場換一種說法，跟前幾則的第一句不一樣。")
    if profile["catch"]:
        parts.append("用這一刻才會說的新說法，不要用你最近常講的那幾句。")
    if profile.get("care", 0) >= CARE_BUDGET:
        parts.append("這一則換一種關心方式，吃喝睡的叮嚀最近講過了。")
    if profile.get("choice", 0) >= 1:
        parts.append("要問就直接問一件事，不給選項。")
    return ("【這一則的節奏】" + "".join(parts)) if parts else ""


# ---------- 設定頁（存在 line_inner 的 inner_settings；送出前的檢查旗標每輪套到 line_guard） ----------
SETTINGS = {
    "cut_guard": ("回覆斷在半句就剪回完整句", ("on", "off"), "on"),
    "to_traditional": ("她的回覆裡的簡體字轉成繁體（你的原話、引文、程式碼不動）", ("on", "off"), "on"),
    "core_mode": ("長期記憶怎麼帶", ("all", "sections", "small", "layered"), "layered"),
    "core_total": ("全部帶的字數上限", ("12000", "24000", "36000"), "24000"),
    # 「只帶最重要的」時常駐幾條、約多少 token、每輪再按需撈幾條
    "core_items": ("常駐記憶條數（只帶最重要的）", ("8", "12", "15"), "12"),
    "core_tokens": ("常駐記憶 token 上限（只帶最重要的）", ("600", "900", "1200"), "1200"),
    "small_recall": ("每輪按需再撈幾條（只帶最重要的）", ("0", "1", "2", "3", "4"), "4"),
    # 模型看的前情和 LINE 上看到的分開
    "history_mode": ("她看多少前情", ("all", "recent", "batch"), "all"),
    "history_turns": ("只看最近幾回合", ("8", "10", "12"), "10"),
    "history_tokens": ("最近前情 token 上限", ("3000", "4000", "5000"), "4000"),
    # 話題狀態（先放著、結束、不用管）不自己勾回來
    "topic_gate": ("讓她看到哪些事先放著、已經結束", ("on", "off"), "on"),
    # 話題狀態不照時間失效（不模擬遺忘），原本的「話題狀態記幾天」topic_days 已拿掉
    "review_closed": ("整理摘要時把已結束的事標成「勿再主動提」", ("on", "off"), "on"),
    "certainty": ("每條記憶標「記得多清楚」", ("on", "off"), "on"),
    "night_at": ("每晚整理記憶的時間", ("03:30", "04:30", "05:30"), "05:30"),
    "nightly_scan": ("每晚體檢記憶（重複、超長、像密碼、互相矛盾）", ("on", "off"), "on"),
    "dup_merge": ("一字不差的重複記憶", ("source", "log", "on"), "source"),
    "weekly_note": (f"{HER}每週寫「{HER}這一週」", ("on", "off"), "on"),
}
DUP_LABELS = {"source": "加出處合併（內容不改、只標失效，可整晚回滾）", "log": "只列進待確認（第一週）",
              "on": "自動合併（只標失效，原文留著）"}
CORE_LABELS = {"all": "全部有效記憶都帶（超過上限才挑）", "sections": "分塊挑著帶",
               "small": "只帶最重要的幾條，其他按需撈",
               "layered": "分層：固定一小份核心（每天最多換一版），其他按需撈（試用中）"}
HISTORY_LABELS = {
    "all": "整段對話（很長才壓成摘要）",
    "recent": "只看最近幾回合，更早的看摘要",
    "batch": "批次截斷（16→8 回合，保住快取）",
}


def setting(db, sender, name):
    import line_inner
    value = line_inner.setting(db, sender, name, SETTINGS[name][2])
    return value if value in SETTINGS[name][1] else SETTINGS[name][2]


def set_option(db, sender, name, value):
    import line_inner
    if name not in SETTINGS or str(value) not in SETTINGS[name][1]:
        return "不認得這個設定。"
    line_inner.set_setting(db, sender, name, str(value))
    apply_guards(db, sender)  # 設定頁改了馬上生效，不用等下一輪
    label = SETTINGS[name][0]
    if name == "core_mode":
        return f"{label}：{CORE_LABELS[str(value)]}。"
    if name == "core_total":
        return f"{label}：{int(value):,} 字。"
    if name == "history_mode":
        return f"{label}：{HISTORY_LABELS[str(value)]}。"
    if name in ("core_items", "small_recall"):
        return f"{label}：{value} 條。"
    if name == "history_turns":
        return f"{label}：{value} 回合。"
    if name in ("core_tokens", "history_tokens"):
        return f"{label}：約 {int(value):,} token。"
    if name == "night_at":
        return f"{label}：每天 {value} 以後。"
    if name == "dup_merge":
        return f"{label}：{DUP_LABELS[str(value)]}。"
    return f"{label}{'打開' if value == 'on' else '關掉'}了。"


def apply_guards(db, sender):
    """把這個人的送出前檢查設定套到 line_guard（模組旗標；橋接一次只服務一位主人）。"""
    import line_guard
    line_guard.CUT_GUARD = setting(db, sender, "cut_guard") == "on"
    global HANT_ON
    HANT_ON = setting(db, sender, "to_traditional") == "on"
    import line_context
    line_context.CORE_MODE = setting(db, sender, "core_mode")
    line_context.CORE_TOTAL = int(setting(db, sender, "core_total"))
    line_context.CERTAINTY = setting(db, sender, "certainty") == "on"
    line_context.CORE_ITEMS = int(setting(db, sender, "core_items"))
    line_context.CORE_TOKENS = int(setting(db, sender, "core_tokens"))
    line_context.SMALL_RECALL = int(setting(db, sender, "small_recall"))
    import line_memory
    line_memory.HISTORY_MODE = setting(db, sender, "history_mode")
    line_memory.HISTORY_TURNS = int(setting(db, sender, "history_turns"))
    line_memory.HISTORY_TOKENS = int(setting(db, sender, "history_tokens"))
    line_memory.REVIEW_CLOSED = setting(db, sender, "review_closed") == "on"
    import line_topics
    line_topics.GATE = setting(db, sender, "topic_gate") == "on"
    import line_diary
    import line_nightly
    line_nightly.NIGHT_AT = setting(db, sender, "night_at")
    line_nightly.SCAN = setting(db, sender, "nightly_scan")
    line_nightly.DUP_MERGE = setting(db, sender, "dup_merge")
    line_diary.WEEKLY = setting(db, sender, "weekly_note")
    import line_memcheck
    line_memcheck.apply(db, sender)  # 記憶寫入檢查的詞表、改口詞
    import line_slots
    line_slots.apply(db, sender)  # 單值狀態槽、雙邊抽取、過期行程的開關和槽清單
    import line_layered
    line_layered.apply(db, sender)  # L2 槽區塊、hub 升級、id 去重的開關
    import line_month
    line_month.apply(db, sender)  # 月度章節開關（觸發詞、字數在 line_memcheck）
    import line_memreuse
    line_memreuse.apply(db, sender)  # 拿現成開源零件的記憶開關、閾值、稱呼對照表


def panel_state(db, sender):
    return {"style": {name: setting(db, sender, name) for name in SETTINGS},
            "style_labels": {name: spec[0] for name, spec in SETTINGS.items()},
            "core_modes": list(CORE_LABELS.items()), "core_totals": list(SETTINGS["core_total"][1]),
            "core_items": list(SETTINGS["core_items"][1]), "core_tokens": list(SETTINGS["core_tokens"][1]),
            "small_recalls": list(SETTINGS["small_recall"][1]), "history_modes": list(HISTORY_LABELS.items()),
            "history_turns": list(SETTINGS["history_turns"][1]), "history_tokens": list(SETTINGS["history_tokens"][1]),
            "night_ats": list(SETTINGS["night_at"][1]), "dup_merges": list(DUP_LABELS.items())}


# ---------- 標點、表情、稱呼的小毛病 ----------
# 「——」破折號很像翻譯腔、同一個表情一直用、「你／妳」混著叫他：多版挑選扣分（line_pick.faults）。
# 送出前不改她的話。
HANT_ON = True  # 簡體轉繁體（設定頁 to_traditional）
DASH =re.compile(r"[ \t　]*[—―]+[ \t　]*")
EMOJI = re.compile(r"([\U0001F000-\U0001FAFF☀-➿⬀-⯿])️?")


def _emojis(text):
    return [m.group(1) for m in EMOJI.finditer(text or "")]


def mark_faults(text):
    """回覆裡有幾種小毛病：破折號、同一個表情出現兩次以上、用「妳」叫他。"""
    body = text or ""
    found = Counter(_emojis(body))
    return int(bool(DASH.search(body))) + int(any(c >= 2 for c in found.values())) + int("妳" in body)


# ---------- 簡體字轉繁體 ----------
# 為什麼：模型偶爾會整段用簡體回。
# 至少 2 個不同的「只會出現在簡體」的字才動手（line_zh.SIMP_ONLY；繁體裡偶爾出現的異體字 HANT_WEAK 不算，不會觸發）。
# 不動：``` 程式碼、`行內程式碼`、網址、> 引用行，以及引號裡、句子裡跟證據（他說的話、查到的原文）一模一樣的部分。
HANT_WEAK = set("却万体价须宁黄着闲适")  # 繁體文章偶爾也寫的異體字：照轉，但不算「這段是簡體」的證據
HANT_KEEP = re.compile(r"```.*?(?:```|\Z)|`[^`\n]+`|https?://\S+|^[ \t]*>.*$", re.S | re.M)
HANT_QUOTE = re.compile(r"「([^「」\n]+)」|『([^『』\n]+)』|“([^“”\n]+)”")
HANT_CLAUSE = (re.compile(r"[^，,。！？!?、；;：:\n「」『』“”]{6,}"),  # 跟證據一模一樣的子句（6 字以上）
               re.compile(r"[^。！？!?；;：:\n「」『』“”]{4,}"))  # 跟證據一模一樣的整句（可以含逗號）


def _hant_plain(text):
    import line_zh  # noqa: PLC0415
    return line_zh.to_hant(text)


def looks_simplified(text):
    """至少 2 個不同的「只會出現在簡體」的字（HANT_WEAK 不算）。"""
    import line_zh  # noqa: PLC0415
    return isinstance(text, str) and len(line_zh.simplified_chars(text) - HANT_WEAK) >= 2


def to_traditional(text, *evidence):
    """夥伴的回覆裡的簡體字轉繁體；evidence：他說的話、對話、查到的原文（跟這些一模一樣的引號內容、句子不轉）。"""
    if not looks_simplified(text):
        return text
    said = "\n".join(str(item) for item in evidence if isinstance(item, str) and item)
    keep = [False] * len(text)

    def protect(start, end):
        for index in range(start, end):
            keep[index] = True

    for match in HANT_KEEP.finditer(text):
        protect(match.start(), match.end())
    for match in HANT_QUOTE.finditer(text):
        inner = next(group for group in match.groups() if group)
        if inner in said:
            protect(match.start(), match.end())
    for pattern in HANT_CLAUSE:
        for match in pattern.finditer(text):
            if match.group(0).strip() in said:
                protect(match.start(), match.end())
    out, start = [], 0
    for index in range(1, len(text) + 1):
        if index == len(text) or keep[index] != keep[start]:
            segment = text[start:index]
            out.append(segment if keep[start] else _hant_plain(segment))
            start = index
    return "".join(out)


def repeats(text, profile):
    """這則回覆用了幾個近期口頭禪或重複開場（給多版挑選扣分）。"""
    body = squash(text)
    count = sum(1 for phrase in profile.get("catch", ()) if phrase in body)
    if opener(text) in profile.get("openers", ()):
        count += 1
    if profile.get("care", 0) >= CARE_BUDGET and CARE.search(text or ""):
        count += 1  # 最近已經叮嚀過吃喝睡，這一版又叮嚀
    if profile.get("choice", 0) >= 1 and CHOICE.search(text or ""):
        count += 1  # 最近問過「A 還是 B？」，這一版又給選項
    return count

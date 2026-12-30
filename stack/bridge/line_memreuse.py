"""記憶拿現成開源零件（Ombre-Brain、hindsight、ReMe、graphiti、mem0、memory-palace、
deepseek-desktop-pet、memory_companion、OpenCC、kiwi-mem、ebbingflow）。出處和授權見 stack/third_party/NOTICES.md。

這個模組只放設定（每項一個開關、閾值和天數）和不依賴帳本的小工具；真正接上的地方：
- 佐證回報行號（evidence_lines，預設開）：line_memory.review 給每則對話編號，整理器回報 evidence_lines，
   照行號取他的原話；行號對不上才用舊的逐字比對（後備）。
- 很像的兩條配成一對給她自己看（line_consolidate、xl_tidy）；以前代做的夜間整併拿掉了，舊紀錄還能整晚回滾。
- 稱呼對照表（alias）預設關，查詢拆句（query_split）預設開：
   line_context.recall_block／_gate_lex。
- 關鍵事實不淘汰（critical_keep，預設開）：
   補在 line_context.certainty() 和核心區挑選上，不另做一套。
- OpenCC 字表（opencc_fold，預設開）：line_facts.set_opencc。
- 情緒錨點（emotion_anchor，預設開）：EMOTION_RULE 一直接在提示詞後面，有沒有那麼強的情緒由整理的她判斷。

設定存 inner_settings（line_style.apply_guards 每輪套進模組變數），兩個面板都有（memreuse_ 開頭的 op）。

"""
from __future__ import annotations

import re

from her_name import HER

PREFIX = "mr"

# name: (設定頁標題, 預設)
SWITCHES = {
    "evidence_lines": ("佐證回報行號：整理器只說原話在第幾則，系統照編號取你的原話（對不上才用舊的逐字比對）", True),
    "opencc_fold": ("簡體字折疊用 OpenCC 字表：搜尋時簡體、繁體當同一個字（只收一個簡體對一個繁體的字）", True),
    # 預設開；開新頻道、換 Discord 身分、重置設定時行為才不會變
    "query_split": ("查詢拆句：一句話拆成整句、去掉「你還記得」的精簡句、話題詞、長句分段，各自找記憶取最高分", True),  # 只多算字面，不多打語意
    "alias": ("稱呼對照表：你用其中一個叫法時，找記憶也用同一組的其他叫法（不改你的原話、不改記憶）", False),
    "critical_keep": ("關鍵事實不淘汰：她標成最重要的（健康、身分、重要的人，忘了會出事）一定放進核心區", True),  # 記憶很多時，沒開會把關鍵事實擠掉
    "emotion_anchor": ("情緒錨點：你情緒很強的那一刻（很難過、很開心、崩潰）記成一條經歷，寫出感受和起因", True),
    "version_mark": ("新舊說法標清楚：同一件事有前後兩種說法時，帶記憶會標出哪條比較新、哪條是以前的說法", True),
    "episodes": ("情節層：以前整理好的「那天」小卡，你問起那天才帶（不再寫新的，那天的事她寫在自己的日記）", True),
    "alias_suggest": ("每晚找可能是同一個人／東西的不同叫法，列在下面讓你勾（勾了才放進稱呼對照表，不會自己生效）", True),
}
# name: (設定頁標題, 預設, 最小, 最大)
NUMBERS = {
    "emotion_weight": ("情緒錨點：整理器給的情緒強度（1～10）到這個就把重要度拉到 3", 8, 5, 10),
    # version_cos 跟著向量模型走，換模型就重跑 stack/evals/near_dup_calib.py
    "version_cos": ("新舊說法：兩條至少多像才拿去問是不是前後說法（千分比；不相干的兩條多半在 830 以下）", 850, 500, 999),
    "version_top": ("新舊說法：每條只跟最像的幾條比（越多越抓得到、整理越久）", 6, 1, 20),
    "episode_top": ("情節層：一次最多帶幾張「那天」小卡", 2, 1, 5),
    "episode_chars": ("情節層：一張「那天」小卡帶進去最多幾個字（存的是完整的，帶的時候在句子結尾截）", 400, 150, 1500),
    # 原本寫死在 line_embed.TIMEOUT＝20
    "embed_timeout": ("語意模型多久沒回就放棄（秒；放棄後先用字面找）", 20, 5, 120),
}
# name: (設定頁標題, 預設（逗號分隔）)
WORDS = {
    "recall_noise": ("查詢拆句：要拿掉的套話",
                     "你還記不記得,你記不記得,還記不記得,記不記得,你還記得,還記得,你記得,記得嗎,我們之前聊過的,"
                     "之前聊過的,之前說過的,我之前說過,我跟你說過,你忘了嗎,有印象嗎"),
}
# 稱呼對照表：一行一組、同組用「、」隔開（memory-palace 的格式）；單字叫法不收（太容易誤認）
ALIAS_DEFAULT = ""
ALIAS_MAX_GROUPS = 100

_on = {name: default for name, (_, default) in SWITCHES.items()}
_numbers = {name: default for name, (_, default, _lo, _hi) in NUMBERS.items()}
_words = {name: [w for w in default.split(",") if w] for name, (_, default) in WORDS.items()}
_aliases: list[list[str]] = []


def on(name):
    return bool(_on.get(name, SWITCHES[name][1]))


def number(name):
    return _numbers.get(name, NUMBERS[name][1])


def words(name):
    return list(_words.get(name) or ())


def aliases():
    return [list(g) for g in _aliases]


def _split_words(value):
    return [w.strip() for w in str(value or "").replace("，", ",").replace("、", ",").replace("\n", ",").split(",")
            if w.strip()]


def parse_aliases(text):
    """一行一組，同組用「、」「,」隔開；單字、重複的叫法拿掉，一組至少兩個叫法。"""
    groups, seen = [], set()
    for line in str(text or "").splitlines():
        names = []
        for name in re.split(r"[、,，/／|｜]", line):
            name = name.strip()
            if len(name) < 2 or name in names:
                continue
            names.append(name[:20])
        names = [n for n in names if n not in seen]
        if len(names) >= 2:
            groups.append(names)
            seen.update(names)
        if len(groups) >= ALIAS_MAX_GROUPS:
            break
    return groups


def _apply_embed_timeout():
    """設定頁的等待秒數套到 line_embed（每批都用它；開模型另有 START_SECONDS）。"""
    import line_embed
    line_embed.TIMEOUT = number("embed_timeout")


def apply(db, sender):
    """從 inner_settings 讀回開關、數字、詞表、稱呼對照表（line_style.apply_guards 每輪會叫）。"""
    import line_facts
    import line_inner
    for name, (_, default) in SWITCHES.items():
        value = line_inner.setting(db, sender, f"{PREFIX}_sw_{name}", "on" if default else "off")
        _on[name] = value == "on"
    for name, (_, default, low, high) in NUMBERS.items():
        try:
            value = int(float(str(line_inner.setting(db, sender, f"{PREFIX}_n_{name}", default))))
        except (TypeError, ValueError):
            value = default
        _numbers[name] = value if low <= value <= high else default
    _apply_embed_timeout()
    for name, (_, default) in WORDS.items():
        items = _split_words(line_inner.setting(db, sender, f"{PREFIX}_w_{name}", default))
        _words[name] = items or [w for w in default.split(",") if w]
    global _aliases
    _aliases = parse_aliases(line_inner.setting(db, sender, f"{PREFIX}_alias", ALIAS_DEFAULT))
    line_facts.set_opencc(_on["opencc_fold"])  # 字表換了，下一次搜尋前 check_version 會重建索引


def set_option(db, sender, name, value, *, source=None, session=None, reason=""):
    """設定頁：sw_<開關>、n_<數字>、w_<詞表>、alias。回傳給使用者看的一句話。"""
    import line_facts
    import line_inner
    if name.startswith("sw_") and name[3:] in SWITCHES:
        key = name[3:]
        flag = value in (True, "true", "on", 1, "1")
        _on[key] = flag
        line_inner.set_setting(db, sender, f"{PREFIX}_sw_{key}", "on" if flag else "off")
        if key == "opencc_fold":
            line_facts.set_opencc(flag)
        return f"{SWITCHES[key][0].split('：')[0]}{'打開' if flag else '關掉'}了。"
    if name.startswith("n_") and name[2:] in NUMBERS:
        key = name[2:]
        label, default, low, high = NUMBERS[key]
        try:
            got = default if value in (None, "", "default") else int(float(str(value).strip()))
        except (TypeError, ValueError):
            got = None
        if got is None or not low <= got <= high:
            return f"{label}：要填 {low}～{high} 的整數。"
        _numbers[key] = got
        line_inner.set_setting(db, sender, f"{PREFIX}_n_{key}", str(got))
        if key == "embed_timeout":
            _apply_embed_timeout()
        return f"{label}：存好了（{got}）。"
    if name.startswith("w_") and name[2:] in WORDS:
        key = name[2:]
        if value in (None, "", "default"):
            value = WORDS[key][1]
        items = list(dict.fromkeys(w[:12] for w in _split_words(value)))[:200]
        if not items:
            return "至少要留一個詞。"
        _words[key] = items
        line_inner.set_setting(db, sender, f"{PREFIX}_w_{key}", ",".join(items))
        return f"{WORDS[key][0]}：存好了（{len(items)} 個）。"
    if name == "alias":
        global _aliases
        text = "" if value in (None, "default") else str(value)
        groups = parse_aliases(text)
        _aliases = groups
        line_inner.set_setting(db, sender, f"{PREFIX}_alias", "\n".join("、".join(g) for g in groups),
                               source, session=session, reason=reason)
        return f"稱呼對照表存好了（{len(groups)} 組）。" if groups else "稱呼對照表清空了。"
    return "不認得這個設定。"


# ---- 1. 佐證回報行號（Ombre-Brain：模型回報行號、系統取原文） --------------------------------------
EVIDENCE_LINES_RULE = """
messages 每則有編號 n。每條 memories（和 corrections）多填 evidence_lines：證據是哪幾則（n 的數字陣列，只能填 role 是 user 的那幾則，最多 3 個）；
evidence 照樣抄他原話的一小段（抄不準沒關係，系統會照編號取原文）。
""".strip()

_FUNCTION_CHARS = set("我你妳他她的了是在有就也都很嗎呢吧啊喔哦耶欸啦呀嘛和跟與及或這那個些什麼怎麼")


def _grams(text):
    import line_zh  # noqa: PLC0415
    return line_zh.grams(text, 2)


def _content_grams(text):
    return {g for g in _grams(text) if not set(g) <= _FUNCTION_CHARS}


def resolve_evidence(item, numbered, user_lines):
    """照 evidence_lines 取原話。numbered＝{n: (role, content)}；user_lines＝可當證據的他那幾則內容（已排除按鈕標記）。
    回傳取到的原話（一則的全文），或 None（行號沒填、對不上、指到夥伴的話、跟內容一個詞都沒重疊 → 交給舊的逐字比對）。"""
    raw = item.get("evidence_lines")
    if isinstance(raw, int) and not isinstance(raw, bool):
        raw = [raw]
    if not isinstance(raw, list):
        return None
    allowed = set(user_lines)
    picked = []
    for n in raw[:3]:
        if isinstance(n, bool) or not isinstance(n, int):
            continue
        role, text = numbered.get(n, (None, None))
        if role != "user" or text not in allowed or text in picked:
            continue
        picked.append(text)
    if not picked:
        return None
    evidence = item.get("evidence").strip() if isinstance(item.get("evidence"), str) else ""
    if len(evidence) >= 4:
        for text in picked:
            if evidence in text:
                return evidence  # 抄得一字不差：用他抄的那一段（跟舊路徑一樣）
    content = item.get("content") if isinstance(item.get("content"), str) else ""
    want = _content_grams(content) | _content_grams(evidence)
    best, best_hits = None, 0
    for text in picked:
        hits = len(want & _content_grams(text))
        if hits > best_hits:
            best, best_hits = text, hits
    return best[:300] if best is not None else None


# ---- 7. 情緒錨點（kiwi-mem 的強情緒時刻做法，自己的中文寫法） ------------------------------------------
EMOTION_RULE = f"""
他這批話裡要是有情緒很強烈的一刻（難過、害怕、生氣、開心都算；開玩笑的誇張說法不算），把最強的那一刻記成一條 episode，沒有就不用記：寫出日期、發生什麼事、他的感受（用他自己的說法）、起因或轉折，
不誇大、不幫他下結論；這條多填 emotional_weight（1–10，10 最強；一般心情起伏 5 以下不用記）。
這條只記他這一方（他說的、他的感受）：{HER}的回應（安慰他、陪他、回他的話）不要寫進這條；{HER}的感受也不要寫成他的。
""".strip()

def emotion_importance(item, importance):
    """情緒強度到門檻就把重要度拉到 3；其他照原本。"""
    weight = item.get("emotional_weight")
    if isinstance(weight, (int, float)) and not isinstance(weight, bool) and weight >= number("emotion_weight"):
        return 3
    return importance


# ---- 4. 查詢拆句、稱呼對照表（memory-palace） ----------------------------------------------------------
_TOPIC_PATTERNS = (
    re.compile(r"(?:還記得|記不記得|記得)(?:我們|我)?(?:之前|上次|以前)?(?:說的|聊的|講的|提的)?(.{2,20}?)(?:嗎|嘛|不|沒|？|\?|$)"),
    re.compile(r"(?:關於|有關)(.{2,16}?)(?:的事|的事情|[，,。！!？?]|$)"),
    re.compile(r"我(?:的|家的?)(.{2,12}?)(?:[，,。！!？?嗎呢]|$)"),
)
_PUNCT = re.compile(r"[，,。！!？?；;～~\n]+")
LONG_QUERY = 40


def recall_topic(text):
    """「還記得 X 嗎」「關於 X」「我的 X」裡的 X（沒有就空字串）。"""
    text = (text or "").strip()
    for pattern in _TOPIC_PATTERNS:
        m = pattern.search(text)
        if m:
            topic = re.sub(r"^[的那個這個一下]+|[的了啦呀喔]+$", "", m.group(1).strip(" ，,。"))
            if len(topic) >= 2:
                return topic
    return ""


def split_query(query):
    """整句＋精簡句（拿掉套話）＋話題詞＋長句（超過 40 字）照標點分段。開關關著時只有整句。"""
    query = str(query or "").strip()
    if not query:
        return []
    out = [query]
    if not on("query_split"):
        return out
    lines = [line.strip() for line in query.split("\n") if line.strip()]
    latest = lines[-1] if lines else query
    clean = latest
    for noise in sorted(words("recall_noise"), key=len, reverse=True):
        clean = clean.replace(noise, " ")
    clean = " ".join(clean.split())
    topic = recall_topic(latest)
    parts = [p.strip() for p in _PUNCT.split(latest) if len(p.strip()) >= 2] if len(latest) > LONG_QUERY else []
    for q in [clean, topic, *parts]:
        if q and q not in out:
            out.append(q)
    return out[:8]


def expand_aliases(text):
    """稱呼對照表：句子裡出現某組的叫法，就在後面括號帶上同組其他叫法（只給檢索用，不改原話）。"""
    if not on("alias") or not text or not _aliases:
        return text
    out = text
    for group in _aliases:
        hit = next((name for name in group if name in text), None)
        if hit:
            others = [n for n in group if n != hit]
            out = out.replace(hit, f"{hit}（{'、'.join(others)}）", 1)
    return out


def names_in(db, sender, text):
    """他這句提到的人或東西，在稱呼對照表裡同一組的全部叫法；沒提到、開關關著回 []。
    直接讀設定庫：xl-host 是另一個行程，那邊沒有 apply()，設定頁一改下一句就生效。"""
    import line_inner
    if db is None or not text or line_inner.setting(db, sender, f"{PREFIX}_sw_alias", "on" if SWITCHES["alias"][1] else "off") != "on":
        return []
    said = str(text).casefold()
    return [name for group in parse_aliases(line_inner.setting(db, sender, f"{PREFIX}_alias", ALIAS_DEFAULT))
            if any(n.casefold() in said for n in group) for name in group]


def queries(query):
    """recall_block／_gate_lex 用：拆句後每句再套稱呼對照表。兩個開關都關時回 [query]（跟舊行為一樣）。"""
    if not on("query_split") and not on("alias"):
        return [query]
    out = []
    for q in split_query(query) or [query]:
        q = expand_aliases(q)
        if q not in out:
            out.append(q)
    return out


# ---- 5. 關鍵事實（deepseek-desktop-pet） ---------
# 能記就記，不模擬遺忘——分類遺忘速度（decay_by_kind）整個拿掉，久了不會變成「大概記得」。


def is_critical(importance):
    """整理時她標成最重要的（3：忘了會出事或讓他難過）。看她標的，不看內容有哪些字；她用 tidy 的 weight 也改得到。"""
    return on("critical_keep") and importance == 3


def panel_state(db, sender, context=None):
    apply(db, sender)
    import line_aliases
    import line_consolidate
    import line_episodes
    return {"switches": [[k, label, _on[k]] for k, (label, _d) in SWITCHES.items()],
            "numbers": [[k, label, number(k), lo, hi] for k, (label, _d, lo, hi) in NUMBERS.items()],
            "words": [[k, label, "、".join(words(k))] for k, (label, _d) in WORDS.items()],
            "alias": "\n".join("、".join(g) for g in _aliases),
            "consolidate": line_consolidate.panel_state(context),
            "alias_suggest": line_aliases.panel_state(context),
            "episodes": line_episodes.panel_state(context)}


def panel_act(db, sender, context, name, value):
    """memreuse_<name>：開關、數字、詞表、選項（c_）、稱呼對照表；revert（整併回滾一晚）；alias_yes／alias_no（稱呼候選）。"""
    if name == "revert":
        import line_consolidate
        return line_consolidate.panel_act(context, "revert", value)
    if name in ("alias_yes", "alias_no"):  # 稱呼候選勾選（勾了才進對照表）
        import line_aliases
        store = getattr(context, "db", None)
        if store is None:
            return "記憶系統沒有連上。"
        return line_aliases.decide(store, db, sender, value, name == "alias_yes")
    return set_option(db, sender, name, value)

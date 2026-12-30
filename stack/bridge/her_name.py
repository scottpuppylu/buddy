"""她叫什麼名字。所有程式只從這裡拿，不把名字寫死。

從哪裡來（前面的有就用前面的）：
1. 設定頁「她的名字」，存在 options.json（和 ob_options 同一個檔：bridge 和 dsh_service 兩個行程都讀得到）。
2. 人設檔 stack/persona.md 開頭寫的「你叫…」。
3. 都沒有：中性的「夥伴」。不會是空白。

名字在程式啟動時讀一次，跑到一半不換：提示詞、選單、設定頁都是啟動時組好的，換一半會有兩個名字。改名重開後生效。
只用標準庫（xl_persona 也是）：dsh_service 在另一個 venv 也匯入它。

「她、他、TA」也在這裡設（有 stack/personas 才開）：程式裡照舊寫「她」，載入時由 her_word 換掉，見那一支開頭。一樣重開後生效。

用法：
- f"跟{HER}說"：一般的字。
- fill("…{her}…")：字裡本來就有大括號（JSON、JS、之後還要 .format 的提示詞）。
- page("…{her}…")、HER_HTML：網頁。名字有 & 或引號也不會弄壞頁面。
- SELVES、NAME_RE、CALL_RE、as_me()：拿名字去比對的地方。名字已經 re.escape，「A+米」不會弄壞正則。
"""
from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import her_word

ROOT = Path(__file__).resolve().parents[2]
NEUTRAL = "夥伴"
HOLE = "〔夥伴的名字〕"  # 人設範本裡留給名字的格子
CALL_HOLE = "〔填：怎麼叫你〕"  # 人設範本裡留給他的稱呼的格子
BLANK = "〔填："  # 範本裡其他的格子都這樣開頭；沒填的那一行不送給模型
SHORTEST, LONGEST = 2, 12  # 一個字的名字會在別的詞裡認錯（「米」和「米飯」）
FORBIDDEN = "<>`\\{}@#|〔〕「」『』【】:："  # 會弄壞提示詞格式、Discord 標記的字；& 和引號可以用，頁面用 page()、HER_HTML

# 人設開頭那段怎麼寫名字
NAME_CHARS = r"[^\s，。,、「」『』！!？?（）()：:【】\[\]*]{1,8}"
NAME_RULES = (re.compile(rf"你叫「?({NAME_CHARS})」?"),                       # 你叫X，…
              re.compile(r"(?:以前|原本|之前|舊名|本名)叫「([^」\s]{1,8})」"),  # 以前叫「Y」
              re.compile(rf"自稱「?({NAME_CHARS})」?"))                       # 一律自稱X


def options_file() -> Path:
    """同 ob_options.options_file（它有一長串檢查要用的東西，這裡只要路徑）。"""
    folder = os.environ.get("DSH_LINE_OB_ROOT", "").strip()
    default = Path(folder) / "options.json" if folder else ROOT / "runtime" / "dsh-onebrain" / "options.json"
    return Path(os.environ.get("DSH_LINE_OB_OPTIONS", "").strip() or default)


def _options() -> dict:
    try:
        data = json.loads(options_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# ---------- 怎麼稱呼這個夥伴 ----------
OPEN = (ROOT / "stack" / "personas").is_dir()   # 有個性範本才讓人選（同 xl_persona.PICKS）；沒有就一律「她」
WORDS = ("她", "他", "TA")
GROWN = {"她": "成年女生", "他": "成年男生", "TA": "成年人"}
ABOUT_MAX = 200                                 # 「關於你」最多幾個字
ANY = "TA"                                      # 還沒選的時候


def word(options=None) -> str:
    """存著的稱呼。HER_WORD 環境變數先看（跑測試時用）。"""
    saved = os.environ.get("HER_WORD", "").strip() or (_options() if options is None else options).get("her_word")
    return (saved if saved in WORDS else ANY) if OPEN else "她"


THEY = word()
her_word.start(THEY)       # 之後載入的程式才換得到，所以在下面這行前面
import xl_persona  # noqa: E402  # 人設檔只有那一支讀；它用到這裡時才匯入，不會互相等


def problem(name, what="名字", shortest=SHORTEST) -> str:
    """這個名字為什麼不能用；可以用就回空字串。他的稱呼也用這一支（一個字的可以）。"""
    if not isinstance(name, str) or not name.strip():
        return f"{what}不能空白。"
    if any(not char.isprintable() for char in name):  # 換行、控制字元、看不見的字
        return f"{what}裡不能有換行或看不見的字。"
    if name != name.strip():
        return f"{what}前後不能有空白。"
    if not shortest <= len(name) <= LONGEST:
        return f"{what}要 {shortest}～{LONGEST} 個字{'（一個字容易和別的詞搞混）' if shortest > 1 else ''}。"
    bad = [char for char in FORBIDDEN if char in name]
    if bad:
        return f"{what}裡不能用這些符號：" + " ".join(bad)
    if not any(char.isalnum() for char in name):
        return f"{what}裡至少要有一個字或數字。"
    return ""


def written(path=None) -> tuple:
    """人設檔寫的（現在的名字, 以前的名字…）；沒寫、讀不到回 ("",)。先看標題前那段，沒有再看第一節（範本寫在「## 你是誰」）。"""
    try:
        parts = ("\n" + xl_persona._read(path or xl_persona.persona_file())).split("\n## ")  # noqa: SLF001
    except (OSError, ValueError):
        return ("",)
    for part in parts[:2]:
        now, before, said = ([hit.strip() for hit in rule.findall(part) if not problem(hit.strip())] for rule in NAME_RULES)
        if now or said:
            name = (now + said)[0]
            return (name, *(old for old in dict.fromkeys(before) if old != name))
    return ("",)


def load(options=None, persona=None):
    """(名字, 人設檔寫的名字, 改名前用過的, 全部的舊名字)。"""
    data = _options() if options is None else options
    home, *older = written(persona)
    saved = data.get("her_name")
    name = saved if not problem(saved) else home or NEUTRAL
    kept = data.get("her_old_names")
    was = [old for old in (*(kept if isinstance(kept, list) else ()), home) if not problem(old) and old != name]
    return name, home, tuple(dict.fromkeys(was)), tuple(old for old in dict.fromkeys((*was, *older)) if old != name)


HER, HOME, WAS, OLD = load()
AKA = f"（舊名{'、'.join(OLD)}）" if OLD else ""
OLD_NOTE = f"舊紀錄裡的{''.join(f'「{old}」' for old in OLD)}就是{HER}。" if OLD else ""
ALIAS_EXAMPLE = "、".join((*OLD, HER)) if OLD else "捷運、MRT"  # 設定頁「稱呼對照表」的例子


def either(names, end="") -> str:
    """放進正則的一段：這幾個名字的任何一個（後面可以接 end）。長的先比；超過一個就包起來，放哪裡都不會和旁邊的混。"""
    words = [re.escape(name) + end for name in sorted(names, key=len, reverse=True)]
    return words[0] if len(words) == 1 else f"(?:{'|'.join(words)})"


SELVES = (HER, *WAS)              # 她寫的紀錄怎麼叫自己：現在的名字，和改名前的（舊紀錄不改）
NAME_RE = either(SELVES)
CALL_RE = either((HER, *OLD))     # 他會怎麼叫她：再加上更早的舊名
_START = re.compile(rf"^{NAME_RE}")
_WRITTEN_CHARS = "".join(char for name in SELVES for char in name if "\u4e00" <= char <= "\u9fff")


def fill(text: str) -> str:
    """把 {her}（和對照表的例子 {alias}）換掉；其他大括號不動。"""
    return text.replace("{her}", HER).replace("{alias}", ALIAS_EXAMPLE)


HER_HTML = html.escape(HER)


def page(text: str) -> str:
    """整份網頁的 {her}、{alias}：<script> 裡面照 JS 字串的寫法跳脫，外面照 HTML。"""
    def one(part):
        script = part.startswith("<script")
        safe = (lambda word: json.dumps(word, ensure_ascii=False)[1:-1].replace("'", "\\u0027")) if script else html.escape
        return part.replace("{her}", safe(HER)).replace("{alias}", safe(ALIAS_EXAMPLE))
    return "".join(one(part) for part in re.split(r"(<script\b.*?</script>)", text, flags=re.S))


def call() -> str:
    """她怎麼叫他（第一次設定頁填的）；沒填回空字串。"""
    saved = _options().get("your_name")
    return "" if problem(saved, "稱呼", 1) else saved


def about() -> str:
    """他介紹自己的那一行（第一次設定頁填的，原文）；沒填回空字串。"""
    saved = _options().get("about_you") if OPEN else ""
    return " ".join(saved.split())[:ABOUT_MAX] if isinstance(saved, str) else ""


def own_note() -> str:
    """他在設定頁自己填的事實，接在他的資料卡後面給她看；都沒填就是空的。"""
    said, chosen = about(), OPEN and THEY != ANY and _options().get("her_word") == THEY
    rows = ([f"- 他這樣介紹自己（他自己寫的，原文）：{said}"] if said else []) + ([f"- 提到你的時候，他選的字是「{THEY}」。"] if chosen else [])
    return "\n".join(("## 他在設定頁填的", "", *rows)) if rows else ""


def without_blanks(text: str) -> str:
    """範本裡沒填的那幾行拿掉；一節只剩標題就整節拿掉。沒有格子的一個字都不動。"""
    if BLANK not in text:
        return text
    kept = [part for part in re.split(r"(?m)^(?=## )", "\n".join(line for line in text.splitlines() if BLANK not in line))
            if not part.startswith("## ") or part.partition("\n")[2].strip()]
    return re.sub(r"\n{3,}", "\n\n", "".join(kept)).strip() + "\n"


def in_file(text: str) -> str:
    """stack 裡的人設檔、附加說明送出去之前：檔案寫的名字換成現在的名字，範本的格子（{her}、{root} 專案資料夾）填好。沒改名就一個字都不動。"""
    text = text.replace(HOLE, HER).replace("{root}", str(ROOT))
    if BLANK in text:  # 只有範本有格子
        text = without_blanks(text.replace(CALL_HOLE, call() or CALL_HOLE))
    return fill(text if HOME in ("", HER) else text.replace(HOME, HER))


def as_me(text: str) -> str:
    """她的紀錄是第三人稱寫的（「小雨喜歡下雨天」），給她自己看時開頭換成「我」。"""
    return _START.sub("我", text)


def without(text: str, more: str = "") -> str:
    """比兩句像不像之前拿掉名字和標點。more：另外要拿掉的字（正則字元組裡的寫法）。"""
    return re.sub(rf"{NAME_RE}|[{more}{re.escape(_WRITTEN_CHARS)}]", "", text)


# ---------- 設定頁 ----------
LABEL = f"{THEY}的名字"
RANGE = f"{SHORTEST}～{LONGEST} 個字"
DEFAULT = HOME or NEUTRAL
HINT = (f"{THEY}說話、記憶、畫面都用這個名字。改了要重開{THEY}的服務（或重開電腦）才會換，手機要重新配對。"
        f"舊的紀錄和{THEY}自己改過的人設裡還是舊名字，{THEY}知道那也是{THEY}。")
WORD_LABEL = "怎麼稱呼這個夥伴"
WORD_HINT = f"畫面、通知、提示都用這個字。改了要重開{THEY}的服務（或重開電腦）才會換。你說過的話、記憶和{THEY}自己寫的字不會動。"


def panel_state() -> dict:
    saved = load()[0]
    return {"value": saved, "label": LABEL, "hint": HINT, "max": LONGEST, "now": HER, "waiting": saved != HER}


def set_name(value) -> str:
    """存新名字，舊的那個記下來。"""
    name = str("" if value is None else value).strip()
    why = problem(name)
    if why:
        return why + "名字沒有改。"
    data = _options()
    before, _home, was, _old = load(data)
    if name == before:
        return f"{THEY}的名字：{name}。" + ("" if name == HER else f"重開{THEY}的服務後生效。")
    data["her_name"] = name
    data["her_old_names"] = [old for old in dict.fromkeys((*was, before)) if old not in (name, NEUTRAL)]
    if why := _save(data):
        return f"沒有存成功（{why}），名字沒有改。"
    return f"{THEY}的名字：{name}。重開{THEY}的服務後生效。"


def word_state() -> dict:
    saved = word()
    return {"value": saved, "label": WORD_LABEL, "hint": WORD_HINT, "words": list(WORDS), "now": THEY, "waiting": saved != THEY}


def set_word(value) -> str:
    if not OPEN or value not in WORDS:
        return "沒有這個選項。稱呼沒有改。"
    if why := _save(_options() | {"her_word": value}):
        return f"沒有存成功（{why}），稱呼沒有改。"
    return f"{WORD_LABEL}：{value}。" + ("" if value == THEY else f"重開{THEY}的服務後生效。")


def _save(data) -> str:
    """寫 options.json。存好回空字串，不然回錯誤的名稱。"""
    path = options_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    except OSError as exc:
        return type(exc).__name__
    return ""

"""中文正規化與簡轉繁：全 bridge 共用這一份。

以前有 5 份各自的比對正規化（line_facts.normalize_zh、line_context.key_text、line_inner._fold、line_recall._bigrams、
line_memreuse._grams）和一張手寫簡轉繁表（line_style.HANT_PAIRS），字表各不相同，「頭髮／头发」「週末／周末」有的對得上、有的對不上。

1. normalize_zh(text)：比對、索引用。NFKC 小寫、拉丁字母去重音，再分兩層折疊（長度不變，_hit 用位置切原文）：
   a. 簡→繁一對一（手寫表 _HAND_PAIRS 優先＋OpenCC 一對一字表 line_fold_data.PAIRS；設定頁 mr_sw_opencc_fold 關掉時只用手寫表）。
   b. 變體折疊（line_fold_data.MERGE）：OpenCC 一對多的字（发→發／髮、后→後／后、台→臺／檯／颱）和台灣兩種都寫的字
      （週／周、瞭／了、姊／姐）、TWVariants（僞→偽）一律折成同一個代表字。只給比對用：不拿來轉繁體，
      也不進 line_facts._fold_pairs 那張一對一的表。
2. to_hant(text)：送出前的簡轉繁，照 OpenCC s2twp（stack/third_party/opencc：STPhrases＋STCharacters → TWPhrases → TWVariants，
   最長詞優先）。他已經打成繁體的字不改：單字只轉「只會出現在簡體」的字；詞表命中時「台」「周」照原樣留著（臺北、週末不改）。
   要不要動手（至少 2 個簡體字）、保護引號／程式碼／他的原話，在 line_style.to_traditional。
3. simplified_chars(text)：這段有哪些「只會出現在簡體」的字（line_fold_data.SIMP_ONLY）。

用法：比對用 normalize_zh，要轉成繁體顯示用 to_hant。
資料出處：OpenCC（https://github.com/BYVoid/OpenCC，Apache-2.0），見 stack/third_party/NOTICES.md。
"""
import importlib.util
import logging
import re
import threading
import unicodedata
from pathlib import Path

LOG = logging.getLogger("buddy.line-zh")
OPENCC_DIR = Path(__file__).resolve().parent.parent / "third_party" / "opencc"

# 手寫的台灣高頻異體與無歧義簡繁（OpenCC 字表關掉時只用這張，打開時這張優先）。
# 原本在 line_facts.py；stack/third_party/opencc/gen_fold.py 從這裡讀。
_HAND_PAIRS = (
    ("臺", "台"), ("裏", "裡"), ("着", "著"), ("綫", "線"), ("衆", "眾"), ("羣", "群"),
    ("峯", "峰"), ("敍", "敘"), ("眞", "真"), ("敎", "教"), ("硏", "研"), ("强", "強"),
    ("説", "說"), ("爲", "為"),
    ("为", "為"), ("线", "線"), ("体", "體"), ("国", "國"), ("学", "學"), ("爱", "愛"),
    ("说", "說"), ("听", "聽"), ("会", "會"), ("来", "來"), ("这", "這"), ("么", "麼"),
    ("个", "個"), ("们", "們"), ("点", "點"), ("东", "東"), ("车", "車"), ("买", "買"),
    ("卖", "賣"), ("电", "電"), ("话", "話"), ("时", "時"), ("间", "間"), ("过", "過"),
    ("还", "還"), ("进", "進"), ("开", "開"), ("关", "關"), ("门", "門"), ("问", "問"),
    ("题", "題"), ("气", "氣"), ("没", "沒"), ("觉", "覺"), ("现", "現"), ("见", "見"),
    ("书", "書"), ("画", "畫"), ("猫", "貓"), ("鱼", "魚"), ("鸟", "鳥"), ("马", "馬"),
    ("鸡", "雞"), ("饭", "飯"), ("馆", "館"), ("饮", "飲"), ("铁", "鐵"), ("药", "藥"),
    ("医", "醫"), ("园", "園"), ("场", "場"), ("广", "廣"), ("厂", "廠"), ("处", "處"),
    ("号", "號"), ("区", "區"), ("县", "縣"), ("乡", "鄉"), ("湾", "灣"), ("汉", "漢"),
    ("语", "語"), ("乐", "樂"), ("机", "機"), ("脑", "腦"), ("网", "網"), ("页", "頁"),
    ("记", "記"), ("忆", "憶"), ("录", "錄"), ("检", "檢"), ("验", "驗"), ("试", "試"),
    ("证", "證"), ("计", "計"), ("办", "辦"), ("务", "務"), ("经", "經"), ("济", "濟"),
    ("钱", "錢"), ("银", "銀"), ("价", "價"), ("费", "費"), ("约", "約"), ("给", "給"),
    ("帮", "幫"), ("让", "讓"), ("对", "對"), ("错", "錯"), ("难", "難"), ("简", "簡"),
    ("单", "單"), ("总", "總"), ("结", "結"), ("终", "終"), ("断", "斷"), ("离", "離"),
    ("欢", "歡"), ("厌", "厭"), ("讨", "討"), ("烦", "煩"), ("懒", "懶"), ("饿", "餓"),
    ("饱", "飽"), ("热", "熱"), ("湿", "濕"), ("净", "淨"), ("脏", "髒"), ("旧", "舊"),
    ("长", "長"), ("远", "遠"), ("轻", "輕"), ("动", "動"), ("静", "靜"), ("运", "運"),
    ("戏", "戲"), ("剧", "劇"), ("视", "視"), ("频", "頻"), ("声", "聲"), ("响", "響"),
    ("写", "寫"), ("读", "讀"), ("选", "選"), ("换", "換"), ("补", "補"), ("删", "刪"),
    ("档", "檔"), ("备", "備"), ("岁", "歲"), ("节", "節"), ("礼", "禮"), ("钟", "鐘"),
    ("万", "萬"), ("亿", "億"), ("两", "兩"), ("几", "幾"), ("双", "雙"), ("条", "條"),
    ("张", "張"), ("块", "塊"), ("颗", "顆"), ("辆", "輛"), ("栋", "棟"), ("层", "層"),
    ("楼", "樓"), ("厅", "廳"), ("厨", "廚"), ("卫", "衛"), ("厕", "廁"), ("灯", "燈"),
    ("镜", "鏡"), ("钥", "鑰"), ("伞", "傘"), ("裤", "褲"), ("袜", "襪"), ("盘", "盤"),
    ("锅", "鍋"), ("炉", "爐"), ("调", "調"), ("扫", "掃"), ("晒", "曬"), ("炖", "燉"),
    ("卤", "滷"), ("酱", "醬"), ("盐", "鹽"), ("咸", "鹹"), ("鲜", "鮮"), ("猪", "豬"),
    ("鸭", "鴨"), ("鹅", "鵝"), ("虾", "蝦"), ("贝", "貝"),
)


def _load_data():
    """line_fold_data.py（gen_fold.py 產生）：一對一字表、變體折疊、只會出現在簡體的字。檔案不在就空的。"""
    try:
        import line_fold_data
    except ImportError:
        return (), (), frozenset()

    def pairs(name):
        text = "".join(getattr(line_fold_data, name, ()))
        return tuple((text[i], text[i + 1]) for i in range(0, len(text) - 1, 2))

    return pairs("PAIRS"), pairs("MERGE"), frozenset("".join(getattr(line_fold_data, "SIMP_ONLY", ())))


_OPENCC_PAIRS, _MERGE_PAIRS, SIMP_ONLY = _load_data()


def fold_pairs(opencc):
    """簡→繁一對一的折疊對（手寫表優先）。opencc=False 只用手寫表。line_facts._fold_pairs 就是這個。"""
    if not opencc:
        return _HAND_PAIRS
    hand = {a for a, _ in _HAND_PAIRS}
    return _HAND_PAIRS + tuple(pair for pair in _OPENCC_PAIRS if pair[0] not in hand)


def _build_map(opencc):
    table = {a: b for a, b in fold_pairs(opencc)}
    if opencc:
        merge = dict(_MERGE_PAIRS)
        for a, b in table.items():  # 一對一折完的字如果是變體，再折到代表字（gen_fold 已經避開手寫表的目標字）
            table[a] = merge.get(b, b)
        for a, b in merge.items():
            table.setdefault(a, b)
    return str.maketrans(table)


def _build_maps(opencc):
    """(第一層＋第二層, 只有第一層)。第一層＝一對一簡繁（＋手寫表），第二層＝一對多／台灣異體折到代表字。"""
    return _build_map(opencc), str.maketrans(dict(fold_pairs(opencc)))


OPENCC_FOLD = bool(_OPENCC_PAIRS)
_FOLD_MAP, _FOLD_MAP1 = _build_maps(OPENCC_FOLD)
_LATIN_MARKED = re.compile(r"[\u00c0-\u024f\u1e00-\u1eff]")
_COMBINING = re.compile(r"[\u0300-\u036f]")


def set_opencc(flag):
    """設定頁切換 OpenCC 字表（line_facts.set_opencc 轉過來）。回傳實際用的值。"""
    global OPENCC_FOLD, _FOLD_MAP, _FOLD_MAP1
    flag = bool(flag) and bool(_OPENCC_PAIRS)
    if flag != OPENCC_FOLD:
        OPENCC_FOLD = flag
        _FOLD_MAP, _FOLD_MAP1 = _build_maps(flag)
    return OPENCC_FOLD


def normalize_zh(text, merge=True):
    """NFKC 小寫＋拉丁字母去重音＋簡繁、台灣異體、一對多變體折疊（原文保留，只供索引與比對；長度不變）。
    merge=False 只做第一層（一對一簡繁）：jieba 切詞用（「頭髮」折成「頭發」、「涼麵」折成「涼面」字典切不好），
    兩邊都用同一層比，結果一致；字面、雙字、FTS 照預設兩層。"""
    text = unicodedata.normalize("NFKC", text or "").lower()
    if _LATIN_MARKED.search(text):  # 去重音只在有帶重音拉丁字母時做；預組字去掉重音長度不變（_hit 用位置切原文）
        text = unicodedata.normalize("NFC", _COMBINING.sub("", unicodedata.normalize("NFD", text)))
    return text.translate(_FOLD_MAP if merge else _FOLD_MAP1)


def key_text(text):
    """比對用的字串：normalize_zh 之後只留字母、數字、漢字（去掉空白和標點）。"""
    return "".join(c for c in normalize_zh(str(text or "")) if c.isalnum())


def grams(text, size=2):
    """key_text 之後切 size 字一組（集合）。"""
    key = key_text(text)
    return {key[i:i + size] for i in range(len(key) - size + 1)}


def simplified_chars(text):
    """這段裡「只會出現在簡體」的字（集合）。"""
    return {char for char in str(text or "") if char in SIMP_ONLY}


# ---------- 簡轉繁（OpenCC s2twp） ----------
KEEP_PAIRS = {("台", "臺"), ("周", "週")}  # 他打「台北」「周末」：台灣兩種都寫，詞表換成「臺」「週」反而不像台灣人寫的
_TABLES = None
_TABLES_LOCK = threading.Lock()


def _s2twp():
    """載入 stack/third_party/opencc/s2twp.py（用它的讀檔、最長詞比對和例外詞）；不在就 None。"""
    path = OPENCC_DIR / "s2twp.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location("opencc_s2twp", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tables():
    global _TABLES
    if _TABLES is None:
        with _TABLES_LOCK:
            if _TABLES is None:
                try:
                    mod = _s2twp()
                except Exception as exc:  # noqa: BLE001 - 讀不到 OpenCC 詞表就只轉單字
                    LOG.warning("opencc s2twp unavailable (%s)", type(exc).__name__)
                    mod = None
                if mod is None:
                    _TABLES = {}
                else:
                    st = mod._read("STCharacters.txt")  # noqa: SLF001
                    st.update(mod._read("STPhrases.txt"))  # noqa: SLF001
                    ts = {k: v for k, v in mod._read("TSCharacters.txt").items() if len(k) == 1 and len(v) == 1}  # noqa: SLF001
                    _TABLES = {"st": st, "ts": ts, "longest": max(len(k) for k in st),
                               "tw": mod._Longest(mod._read("TWPhrases.txt")),  # noqa: SLF001
                               "var": mod._Longest(mod._read("TWVariants.txt")),  # noqa: SLF001
                               "exc": dict(mod.EXCEPTIONS), "exc_longest": max(len(k) for k in mod.EXCEPTIONS)}
    return _TABLES


_ONE = dict(fold_pairs(True))


def _single(char, tables):
    """一個字：只轉「只會出現在簡體」的字；他已經打成繁體（或兩邊都寫）的字不動。"""
    if char not in SIMP_ONLY:
        return char
    return _ONE.get(char) or tables.get("st", {}).get(char) or char


def _stage_st(text, tables):
    """簡→繁（詞優先）。比對時把繁體字先換回簡體再查（「准備」「复習」這種混著打的也查得到詞），輸出照原文：
    單字命中只轉只會出現在簡體的字；詞命中照詞表，但「台」「周」不換成「臺」「週」。回傳 [(片段, 是否已定稿)]。"""
    st, ts, exc = tables["st"], tables["ts"], tables["exc"]
    key = "".join(ts.get(char, char) for char in text)
    out, buf, i, n = [], [], 0, len(text)
    while i < n:
        for size in range(min(tables["exc_longest"], n - i), 1, -1):
            hit = exc.get(key[i:i + size])
            if hit is not None:
                out.append(("".join(buf), False))
                out.append((hit, True))
                buf, i = [], i + size
                break
        else:
            for size in range(min(tables["longest"], n - i), 0, -1):
                piece = key[i:i + size]
                hit = st.get(piece)
                if hit is None:
                    continue
                if size == 1:
                    buf.append(_single(text[i], tables))
                elif len(hit) == size:
                    buf.extend(src if (src, dst) in KEEP_PAIRS else dst for src, dst in zip(text[i:i + size], hit))
                else:
                    buf.append(hit)
                i += size
                break
            else:
                buf.append(text[i])
                i += 1
    out.append(("".join(buf), False))
    return out


def to_hant(text):
    """簡體 → 繁體（台灣用語）。不判斷要不要轉、不保護引號（那些在 line_style.to_traditional）。"""
    if not isinstance(text, str) or not text:
        return text
    tables = _tables()
    if not tables:
        return "".join(_single(char, {}) for char in text)
    out = []
    for piece, final in _stage_st(text, tables):
        if not final and piece:
            piece = tables["var"](tables["tw"](piece))
        out.append(piece)
    return "".join(out)

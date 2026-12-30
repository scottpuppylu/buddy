"""記憶共用的小工具：相對時間換成具體日期、空內容、否定詞比對，和設定頁上的數字。

記什麼、怎麼寫由整理的她決定：程式不再拿否定、主詞、假設的字詞否決她寫的記憶，
只查事實（原話真的在不在，line_memory.review）。這裡留下的否定詞比對只給兩個地方用：晚到的舊說法會不會讓失效的事實復活
（line_facts.resurrects）、叫她忘掉時像不像同一件事（xl_forget）；詞表是固定的，設定頁沒有。
設定頁可以改的詞表只剩月度章節那三組（month_*），存在 inner_settings。
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
import re
import sqlite3
import time

import her_name
import line_cn_num
import line_when

LOG = logging.getLogger(__name__)

# name: (設定頁標題, 預設值（逗號分隔）)
WORDS = {
    # 月度章節的觸發詞（設定頁放在「月度章節」那張卡）。保守：只認明確指向過去某段時間的說法
    "month_last": ("月度章節：指「上個月」的說法（前面每多一個「上」就再往前一個月，例：上上個月）", "上個月"),
    "month_vague": ("月度章節：指過去一段時間的模糊說法（帶最近幾個月的章節）",
                    "那陣子,前陣子,前一陣子,那段時間,那段日子,前幾個月,那幾個月,這幾個月"),
    "month_suffix": ("月度章節：「○月」後面接這些才算問到那個月（例：十月的時候、3月底、去年八月那陣子）",
                     "的時候,那時候,那時,那陣子,那段,的事,初,中,底,份"),
}
# 否定詞比對用的固定詞表（不在設定頁；舊的 mc_negation、mc_not_negation 設定值不再讀）
_NEGATION = tuple("不是,沒有,不,沒,別,無,未,非".split(","))
_NOT_NEGATION = tuple(("不錯,不過是,不然,不久,不少,不只,不斷,不得了,不好意思,不客氣,"
                     "不僅,不妨,不要緊,不愧,不至於,"
                     "沒關係,沒想到,沒多久,沒事,沒錯,沒問題,沒差,"
                     "特別,分別,區別,個別,差別,性別,類別,級別,派別,辨別,識別,告別,道別,離別,訣別,久別,臨別,別人,別的,"
                     "無糖,無冰,無辣,無鹽,無油,無奶,無毒,無害,無痛,無痕,無印,無線,無聊,無奈,無辜,無趣,無味,無敵,無限,無數,無比,無雙,無妨,無誤,無異,無意,無心,無形,無縫,無名,無所謂,無條件,無障礙,無咖啡因,無酒精,無麩質,無添加,"
                     "無論,非常,非洲,是非,未知,未免,未成年,未來,不管,不一定,差不多").split(","))
# 數字設定：name: (設定頁標題, 預設, 最小, 最大)
NUMBERS = {
    "focus_days": ("近期生活焦點：往後看幾天（0＝不放）", 14, 0, 60),
    "focus_chars": ("近期生活焦點：最多幾個字", 300, 50, 1000),
    "diary_hours": ("每輪帶最近幾小時的日記（0＝不帶）", 48, 0, 168),
    "diary_chars": ("最近的日記：最多幾個字", 800, 100, 2000),
    "pending_days": ("待確認的記憶放幾天沒處理就移到「過期的」清單", 7, 1, 60),
    "self_prompt_limit": ("自我記憶更新時最多參考幾條（含相關＋最近）", 40, 10, 100),
    "contradict_batch": ("夜間矛盾掃描每批最多幾條", 200, 50, 300),
    "contradict_calls": ("夜間矛盾掃描每晚最多問幾次（超過就分幾晚輪流掃完）", 10, 1, 100),
    "contradict_token_pct": ("夜間矛盾掃描最多佔每晚額度上限的幾 %（留額度給後段整理）", 45, 10, 100),
    "compress_batch": ("核心區壓縮每批最多幾條", 60, 20, 200),
    "night_llm_calls": ("夜間整理：每晚最多叫幾次模型（週記、矛盾掃描、補重要度、核心區壓縮合計；"
                        "超過就跳過後面的，明晚接著做）", 30, 0, 500),
    "night_tokens": ("夜間整理：每晚最多用多少 tokens（輸入＋輸出合計）", 150000, 0, 5000000),
    "k_window_end": ("夜間整理：要叫模型的步驟只在設定的時間到幾點之間跑（時；白天重啟只做不叫模型的步驟）",
                     10, 5, 24),
    "resurrect_pct": ("防止舊事實復活的重疊門檻（%）", 80, 50, 100),
    # 晚到的舊消息。原話比那條記憶現行版本的原話還早、整理器又指向那條（不是 KEEP）：
    # 只記成已失效的舊說法（設定頁「失效」看得到），不當現在的事（對標 Graphiti expire-on-arrival）
    "late_guard": ("晚到的舊消息：原話比那條記憶現在的說法還早、整理器又指成同一件事（不是「兩個都留」），"
                   "就只記成以前的說法、不當現在（1＝開，0＝關）", 1, 0, 1),
    "topic_max_chars": ("話題偵測字數上限", 2000, 200, 5000),
    "search_lex_pct": ("混合搜尋詞法權重（%，其餘為語意）", 55, 10, 90),
    "search_floor_pct": ("搜尋最低相關門檻（%，低於不硬撈）", 36, 10, 80),
    "search_sem_z10": ("語意校準觸發門檻（z×10，例 35＝3.5）", 35, 10, 45),
    "search_strong_lex_pct": ("搜尋：沒有語意分數時，只靠字面就保留的門檻（%，原本寫死 38；"
                              "你在問「還記得嗎」時，封存改看「回憶題的字面門檻」，不受這格影響）", 38, 20, 80),
    "search_strong_lex_sem_pct": ("搜尋：有語意分數但語意不支持時，只靠字面就保留的門檻（%，38＝舊版；"
                                  "分數看對到的詞有多少見，語料越大，只對到一個少見詞的分數也越高，不等於對到幾個詞，預設 38）",
                                  38, 20, 80),
    "search_lex_need2": ("搜尋：不是回憶題時，字面至少要對到 2 個不同的詞才算命中（1＝開，0＝關；"
                         "回憶題、暱稱或記憶裡寫明的名字只要對到 1 個）", 0, 0, 1),
    "search_sem_grace10": ("搜尋：語意候選寬限（z×10，例 5＝觸發門檻再低 0.5 也先列為候選）", 5, 0, 15),
    "search_rescue_rel10": ("搜尋：零字面重疊的語意補救，池內相對 z 門檻（z×10；0＝關閉）", 30, 0, 60),
    # 預設開
    "search_inner_hybrid": ("「她說過的話」也改用新版字面排序（1＝開，0＝舊版）", 1, 0, 1),
    "search_crowd_guard": ("搜尋：人群門檻（1＝開，0＝關）。記憶或舊對話很多時，閒聊常同時跟一大群內容「有點像」或"
                           "共用一個常見詞；開了以後，命中要明顯比池內第 k 名突出才算，回憶題不受影響", 1, 0, 1),
    "search_crowd_k": ("人群門檻：跟池內第幾名比（k）", 4, 2, 24),
    "search_crowd_gap10": ("人群門檻：語意要比第 k 名高出多少（z×10，例 6＝0.6）", 6, 1, 30),
    "search_crowd_lex_gap": ("人群門檻：字面分數要比第 k 名高出多少（%）", 5, 1, 30),
    "search_crowd_min_pool": ("人群門檻：池子至少幾條才套用（小池子不會有人群）", 20, 8, 2000),
    "search_hub_norm": ("搜尋：hub 記憶抑制（1＝開，0＝關）。有些記憶或舊對話跟什麼閒聊都「有點像」（例：「我心情不好」"
                        "對上「不太喜歡下雨天」）；開了以後，語意分數也要比它平常跟 360 句閒聊句的相似度突出才算", 1, 0, 1),
    "search_hub_pct": ("hub 記憶抑制：扣分比例（%，100＝取兩種分數較低的那個，50＝扣一半）", 100, 10, 100),
    "search_hub_qgate": ("hub 記憶抑制：只在「這句話本身很像閒聊」時才做（問句跟閒聊句庫最像的 5 句平均 cos×1000，"
                         "到這個值才抑制；0＝每句都做）", 790, 0, 999),
    # 原名 use_gate_recall_pct；舊名照 RENAMED 讀、線上舊值照用
    "recall_lex_pct": ("回憶題的字面門檻（%）：你在問「還記得嗎」時，搜尋保留看這格", 38, 25, 90),
    "history_batch_low": ("批次前情截斷：保留底線回合數", 8, 4, 20),
    "history_batch_high": ("批次前情截斷：觸發截斷上限回合數", 16, 8, 40),
    # layered 核心（L2）。設定頁放在「分層核心（L2）」那張卡，不在記憶微調清單
    "l2_tokens": ("L2 核心：最多幾個 token（估算；裝滿就停，放不下的每輪照話題撈）", 1500, 300, 6000),
    "l2_min_sources": ("L2 核心：約定與偏好至少在幾個不同的日子說過才放進「約定與偏好」段", 1, 1, 5),
    "l2_ident_pct": ("L2 核心：「關於你（固定資料與界線）」段最多佔幾 %（放不下的身分資料照重要度跟其他記憶一起補；"
                     "「現在的狀態」那幾行一定留位子）", 50, 10, 100),
    "l2_hub_mu": ("L2 hub 升級門檻：跟閒聊句庫平均向量的相似度（cos×1000）到這個值才算「很像閒聊、平常撈不到」"
                  "（暫定，先看影子名單再調；跟搜尋的 790 是兩回事）", 780, 0, 999),
    "l2_hub_items": ("L2 hub 升級：最多放幾條（0＝不放，只記名單）", 5, 0, 20),
    # 月度章節。設定頁放在「月度章節」那張卡，不在記憶微調清單
    "month_chars": ("月度章節：聊天裡一份最多帶幾個字（她寫多長都整份存著）", 400, 100, 1000),
    "month_inject": ("月度章節：一輪最多帶幾個月的章節", 2, 1, 6),
}
FOCUS_BACK_DAYS = 2  # 剛過去的也帶（昨天看牙→今天可以問還痛不痛）
STANCES = ("affirmed", "negated", "reported", "hypothetical", "cancelled")
SUBJECTS = ("self", "other", "both")
REASON_LABELS = {
    # 前六個和 from_web 是舊的（以前的檢查留下、還在待確認清單裡的），現在不會再新增
    "negation": "否定詞對不上原話（例：原話「不過敏」、記成「過敏」）",
    "subject": "原話講的是別人，記成你本人的事",
    "hypothetical": "原話是假設，記成確定的事",
    "cancelled": "整理時判斷已經取消，內容沒寫",
    "model_hypothetical": "整理器自己標成假設",
    "model_subject": "整理器標成別人的事，卻放在你的偏好",
    "from_attachment": "從附件或檔案內容整理出來的，不是你自己說的",
    "from_forward": "轉傳或引用別人的話，不是你自己說的",
    "from_web": "跟網址或網頁內容一起貼上來的",
    "from_screen": "從螢幕上的字（OCR）整理出來的",
    "inferred": "整理器推論出來的，你沒有明說（等你自己說或按記下）",
    "slot_locked": "這個狀態是你在設定頁手動設的，背景整理不能改（按記下才換成這個新說法）",
}

# 舊參數名 → 新名。number／set_option 收舊名；apply 先讀新 key，沒存過才讀舊 key（線上值不搬、不改）。
RENAMED = {"use_gate_recall_pct": "recall_lex_pct"}

# 詞表和數字依使用者隔離（ContextVar + per-user 容器）；未進 for_user() 時讀寫 _DEFAULT_USER 維持單主人呼叫相容。
_DEFAULT_USER = "__default__"
_CURRENT_USER: contextvars.ContextVar[str | None] = contextvars.ContextVar("line_memcheck_user", default=None)


def _default_words_bucket():
    return {name: [w for w in default.split(",") if w] for name, (_, default) in WORDS.items()}


def _default_numbers_bucket():
    return {name: default for name, (_, default, _lo, _hi) in NUMBERS.items()}


_USER_WORDS: dict[str, dict[str, list[str]]] = {_DEFAULT_USER: _default_words_bucket()}
_USER_NUMBERS: dict[str, dict[str, int]] = {_DEFAULT_USER: _default_numbers_bucket()}
_state = _USER_WORDS[_DEFAULT_USER]
_numbers = _USER_NUMBERS[_DEFAULT_USER]


def _resolve_user(user=None):
    return str(user) if user else (_CURRENT_USER.get() or _DEFAULT_USER)


# 每人桶不清理會一直長（訪客、群組 id）；超過上限就丟最舊的（預設桶不丟；丟掉的人下次 apply 會從 DB 讀回）。
MAX_USER_BUCKETS = 64


def _trim_buckets(store, keep):
    while len(store) > MAX_USER_BUCKETS + 1:
        oldest = next((k for k in store if k not in (_DEFAULT_USER, keep)), None)
        if oldest is None:
            break
        store.pop(oldest, None)


def _bucket_words(user=None):
    key = _resolve_user(user)
    bucket = _USER_WORDS.get(key)
    if bucket is None:
        bucket = _default_words_bucket()
        _USER_WORDS[key] = bucket
        _trim_buckets(_USER_WORDS, key)
    return bucket


def _bucket_numbers(user=None):
    key = _resolve_user(user)
    bucket = _USER_NUMBERS.get(key)
    if bucket is None:
        bucket = _default_numbers_bucket()
        _USER_NUMBERS[key] = bucket
        _trim_buckets(_USER_NUMBERS, key)
    return bucket


@contextlib.contextmanager
def for_user(sender):
    """暫時切換 line_memcheck 目前讀寫的使用者設定桶（支援多使用者與非同步併發隔離）。"""
    if not sender:
        yield
        return
    token = _CURRENT_USER.set(str(sender))
    try:
        yield
    finally:
        _CURRENT_USER.reset(token)


_LOADED: set[str] = set()  # 這個行程已經從設定讀回過的人（scope() 第一次碰到才讀）


@contextlib.contextmanager
def scope(db, sender):
    """這個行程第一次碰到這個人時先從設定讀回來（沒讀過就會是程式預設）。"""
    if not sender:
        yield
        return
    with for_user(sender):
        if db is not None and str(sender) not in _LOADED:
            try:
                apply(db, sender)
            except Exception as exc:  # noqa: BLE001 - 讀不到設定就用這個人目前的桶，不擋這一輪
                LOG.warning("memcheck scope: apply failed (%s)", type(exc).__name__)
        yield


def _owners(db):
    """設定頁的主人（owners 表）。表不存在或讀不到回空集合（＝不知道主人是誰）。"""
    try:
        rows = db.execute("SELECT sender FROM owners WHERE channel='line'").fetchall()
    except (sqlite3.Error, AttributeError):
        return set()
    return {str(row[0]) for row in rows if row[0]}


def _feeds_default(db, sender, scoped):
    """預設桶給沒有 sender 的背景工作（夜間整理等）讀，只收主人的設定：別人套設定不會蓋掉主人的值。
    查不到主人時照舊（沒在 for_user 裡才寫，單主人相容）。"""
    owners = _owners(db)
    if owners:
        return str(sender) in owners
    return not scoped


def reset_user(sender=None):
    """重置指定使用者的詞表與數字暫存；sender 為 None 時清空所有額外使用者並還原預設桶。"""
    if sender is None:
        _LOADED.clear()
    else:
        _LOADED.discard(str(sender))
    if sender is not None:
        key = str(sender)
        if key == _DEFAULT_USER:
            _state.update(_default_words_bucket())
            _numbers.update(_default_numbers_bucket())
        else:
            _USER_WORDS.pop(key, None)
            _USER_NUMBERS.pop(key, None)
        return
    for key in list(_USER_WORDS):
        if key != _DEFAULT_USER:
            _USER_WORDS.pop(key, None)
    for key in list(_USER_NUMBERS):
        if key != _DEFAULT_USER:
            _USER_NUMBERS.pop(key, None)
    _state.update(_default_words_bucket())
    _numbers.update(_default_numbers_bucket())
A_NOT_A = re.compile(r"((?![不沒])[一-鿿])[不沒]\1|((?![不沒])[一-鿿]{2})[不沒]\2")  # 要不要、有沒有、喜不喜歡、喜歡不喜歡：問句，不是否定
_STRUCTURAL_NON_NEG = (
    r"[特分區個差性類級派辨識告道離訣久臨]別",
    r"別[的人處墅名稱針緻扭有具]",
    r"無(?:條件|障礙|咖啡因|酒精|麩質|添加|所謂|[糖冰辣鹽油奶毒害痛痕印線聊奈辜趣味敵限數比雙妨誤異意心形縫名])",
    r"沒[事錯差]",
    r"沒問題",
    r"非洲|是非",
    r"未知|未免|未成年",
)
_STRUCTURAL_RE = re.compile("|".join(_STRUCTURAL_NON_NEG))
# 目的只放過這種依賴句型：X 裡有「了／過／完」（「沒寫完不行」＝還沒寫完）或另一個否定詞就不算，照舊當否定。
_DEPEND_RE = re.compile(
    r"(沒有|沒)[^，。！？；,.!?;\n不沒別無未非也了過完]{1,8}?"
    r"(?:我|人)?(?:就|會|真的|根本|簡直|都|真)*"
    r"(活不下去|活不了|不能活|撐不下去|撐不住|過不下去|受不了|不行|會死)")
_SUBCLAUSE = re.compile(
    r"(?:但是|可是|但|卻|只是|而是|反而|而且|並且|所以|因此|然後|結果|雖然|[、；;]"
    r"|(?<=.)不過(?=[，,\s]|[^敏度去來])"
    r"|(?<=.)(?=也[不沒別無未非]|又[不沒別無未非]|只(?:想|愛|吃|喝|去|要|會|能|好)))"
)
_CONJUNCTION_GAP = re.compile(r"但是|可是|但|卻|只是|而是|反而|而且|並且|所以|因此|然後|結果|(?<![敏度去來])不過(?=[，,\s]|[^敏度去來])|雖然|[、；;]")
_SUBJECT_GAP = re.compile(r"(?<![讓叫要給對跟被把])[我你他她它]")


def words(name, user=None):
    return list(_bucket_words(user).get(name) or ())


def number(name, user=None):
    name = RENAMED.get(name, name)
    return _bucket_numbers(user).get(name, NUMBERS[name][1])


def _set_number(name, value, user=None):
    name = RENAMED.get(name, name)
    _, default, low, high = NUMBERS[name]
    try:
        value = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None
    if not low <= value <= high:
        return None
    _bucket_numbers(user)[name] = value
    return value


set_number = _set_number


def set_words(name, items, user=None):
    clean = [w.strip()[:12] for w in items if isinstance(w, str) and w.strip()]
    _bucket_words(user)[name] = list(dict.fromkeys(clean))[:200]


# ---- 設定頁 ----------------------------------------------------------------------
def _key(name):
    return f"mc_{name}"


def apply(db, sender):
    """從 inner_settings 讀回詞表並寫入 sender 專屬桶。預設桶（背景工作讀的）只收主人的值（_feeds_default）。"""
    import line_inner
    feed = _feeds_default(db, sender, _CURRENT_USER.get() is not None)
    if sender:
        _LOADED.add(str(sender))
    with for_user(sender):
        for name, (_, default) in WORDS.items():
            value = line_inner.setting(db, sender, _key(name), default)
            set_words(name, str(value or "").replace("，", ",").replace("、", ",").split(","))
            if feed:
                _state[name] = list(words(name))
        old_names = {new: old for old, new in RENAMED.items()}
        for name, (_, default, _lo, _hi) in NUMBERS.items():
            value = line_inner.setting(db, sender, _key(name), None)
            if value is None and name in old_names:  # 改名前存的值照用
                value = line_inner.setting(db, sender, _key(old_names[name]), None)
            if _set_number(name, default if value is None else value) is None:
                _bucket_numbers()[name] = default
            if feed:
                _numbers[name] = number(name)


def set_option(db, sender, name, value):
    import line_inner
    feed = _feeds_default(db, sender, _CURRENT_USER.get() is not None)
    name = RENAMED.get(name, name)
    with for_user(sender):
        if name in NUMBERS:
            label, default, low, high = NUMBERS[name]
            if value in (None, "", "default"):
                value = default
            nums = _bucket_numbers()
            before = nums.get(name)
            got = _set_number(name, value)
            if got is None:
                return f"{label}：要填 {low}～{high} 的整數。"
            # 批次截斷的保留底線一定要小於觸發上限
            bad = None
            if name == "history_batch_low" and got >= number("history_batch_high"):
                bad = f"{label}：要小於觸發截斷上限（{number('history_batch_high')}）。"
            elif name == "history_batch_high" and got <= number("history_batch_low"):
                bad = f"{label}：要大於保留底線（{number('history_batch_low')}）。"
            if bad:
                if before is None:
                    nums.pop(name, None)
                else:
                    nums[name] = before
                return bad
            line_inner.set_setting(db, sender, _key(name), str(got))
            if feed:
                _numbers[name] = got
            return f"{label}：存好了（{got}）。"
        if name not in WORDS:
            return "不認得這個設定。"
        if value in (None, "", "default"):
            value = WORDS[name][1]
        items = [w for w in str(value).replace("，", ",").replace("、", ",").replace("\n", ",").split(",") if w.strip()]
        if not items:
            return "至少要留一個詞。"
        set_words(name, items)
        saved = words(name)
        line_inner.set_setting(db, sender, _key(name), ",".join(saved))
        if feed:
            _state[name] = list(saved)
        return f"{WORDS[name][0]}：存好了（{len(saved)} 個）。"


def panel_state(db, sender):
    # 只套進個人桶的話，開完設定頁全域值還停在上一個人；所以沒進 for_user 時套全域。
    apply(db, sender)
    with for_user(sender):
        return {"words": [[name, label, "、".join(words(name)), "、".join(default.split(","))]
                          for name, (label, default) in WORDS.items()],
                "numbers": [[name, label, number(name), low, high] for name, (label, _d, low, high) in NUMBERS.items()]}


# 後來變了，還是一開始就記錯（記錯的不留成「以前」）。做法出處：DSH Go
# （github.com/ccch1mneyyy/dsh-Go，b3922cc，AGPL-3.0）companion_memory_rules.dart 的 change_kind，改寫成 Python 和繁體。
CHANGE_KINDS = ("new_current_value", "correction_of_error")


# ---- 否定 --------------------------------------------------------
def _grams(text):
    body = "".join(c for c in (text or "") if c.isalnum())
    return {body[i:i + 2] for i in range(len(body) - 1)}


def _mask_non_negation(text):
    """把「不錯、特別、無糖、沒事、喜不喜歡、句首不過、沒咖啡活不下去」換成等長空白，保留字元位置做作用域比對。"""
    chars = list(text or "")
    src = "".join(chars)
    for m in re.finditer(r"(^|[，。！？；,.!?;\s])(不過)(?=[，,\s]|[^敏度去來])", src):
        for i in range(m.start(2), m.end(2)):
            chars[i] = " "
    for m in A_NOT_A.finditer(src):
        for i in range(m.start(), m.end()):
            chars[i] = " "
    for m in re.finditer(r"(非)[^，。！？；,.!?;\n]{1,10}(不可)", src):
        for g in (1, 2):
            for i in range(m.start(g), m.end(g)):
                chars[i] = " "
    for m in _STRUCTURAL_RE.finditer(src):
        for i in range(m.start(), m.end()):
            chars[i] = " "
    for m in _DEPEND_RE.finditer(src):
        for g in (1, 2):
            for i in range(m.start(g), m.end(g)):
                chars[i] = " "
    for phrase in sorted(_NOT_NEGATION, key=len, reverse=True):
        if not phrase:
            continue
        start = 0
        cur = "".join(chars)
        while True:
            idx = cur.find(phrase, start)
            if idx < 0:
                break
            for i in range(idx, idx + len(phrase)):
                chars[i] = " "
            start = idx + len(phrase)
    return "".join(chars)


def _neg_spans(masked):
    """在已遮罩字串上找出所有否定詞 (start, end)，長詞優先、不重疊。"""
    pattern = "|".join(re.escape(w) for w in sorted(_NEGATION, key=len, reverse=True))
    return [(m.start(), m.end()) for m in re.finditer(pattern, masked)]


def negations(text):
    """否定詞個數（先遮罩「不錯、特別、無糖、沒事、喜不喜歡」這種不是否定的詞；句首的「不過」是轉折）。"""
    return len(_neg_spans(_mask_non_negation(text)))


def _strip_neg_chars(text):
    """去掉否定詞與標點空白，只留內容字元，用來對齊主幹詞彙。"""
    chars = list(_mask_non_negation(text))
    for s, e in _neg_spans("".join(chars)):
        for i in range(s, e):
            chars[i] = " "
    return "".join(c for c in chars if c.isalnum())


def _cjk_chars(text):
    return {c for c in _strip_neg_chars(text) if "\u4e00" <= c <= "\u9fff"}


def _anchor_span(masked_ev, content):
    """找出 content 核心詞在 masked_ev 裡最緊密對應的 [start, end) 區間，找不到回 None。"""
    c_clean = _strip_neg_chars(content)
    c_grams = [c_clean[i:i + 2] for i in range(len(c_clean) - 1)]
    # 建出 masked_ev 每個保留 alnum 字元回對原字串索引的對照表
    neg_idx = {i for s, e in _neg_spans(masked_ev) for i in range(s, e)}
    kept = [(i, ch) for i, ch in enumerate(masked_ev) if i not in neg_idx and ch.isalnum()]
    ev_clean = "".join(ch for _, ch in kept)
    if c_grams:
        hits = {}
        for g in dict.fromkeys(c_grams):
            pos = []
            at = 0
            while True:
                idx = ev_clean.find(g, at)
                if idx < 0:
                    break
                pos.append((kept[idx][0], kept[idx + 1][0] + 1))
                at = idx + 1
            if pos:
                hits[g] = pos
        if hits:
            # 找覆蓋最多不同 bigram、且跨度最短的視窗
            all_occ = sorted((s, e, g) for g, plist in hits.items() for s, e in plist)
            best = None
            for i in range(len(all_occ)):
                covered = set()
                s0 = all_occ[i][0]
                max_e = all_occ[i][1]
                for j in range(i, len(all_occ)):
                    covered.add(all_occ[j][2])
                    max_e = max(max_e, all_occ[j][1])
                    if max_e - s0 > 24 and len(covered) == 1:
                        continue
                    cand = (-len(covered), max_e - s0, s0, max_e)
                    if best is None or cand < best:
                        best = cand
            if best is not None:
                s_best, e_best = best[2], best[3]
                if len(hits) < len(set(c_grams)):
                    matched_chars = {c for g in hits for c in g}
                    extra = {c for c in c_clean if "\u4e00" <= c <= "\u9fff" and c not in matched_chars
                             and c not in "我你他她它的是有在和也都就還很太超最"}
                    if extra:
                        tail_limit = min(len(masked_ev), e_best + 6)
                        for idx, ch in kept:
                            if e_best <= idx < tail_limit and ch in extra and not _CONJUNCTION_GAP.search(masked_ev[e_best:idx]):
                                e_best = idx + 1
                return s_best, e_best
    # 沒有二字詞重合時，用單一實詞漢字找最近重合
    c_chars = [c for c in c_clean if "\u4e00" <= c <= "\u9fff" and c not in "我你他她它的是有在和也都就還很太超最"]
    positions = [kept[idx][0] for idx, ch in enumerate(ev_clean) if ch in c_chars]
    if positions:
        return min(positions), max(positions) + 1
    return None


def _scoped_neg_count(text, counterpart):
    masked = _mask_non_negation(text)
    spans = _neg_spans(masked)
    if not spans:
        return 0
    anchor = _anchor_span(masked, counterpart)
    if anchor is None:
        return len(spans)
    a_start, a_end = anchor
    count = 0
    for n_start, n_end in spans:
        if n_start >= a_end:
            continue  # 否定詞落在目標謂語之後，不修飾目標
        if n_end <= a_start:
            gap = masked[n_end:a_start]
            if _CONJUNCTION_GAP.search(gap) or _SUBJECT_GAP.search(gap):
                continue
            if len(gap.strip()) > 10 and not re.match(r"^(?:[跟對向給把連在]|一點|完全|那麼|這麼|怎麼)", gap.strip()):
                continue
        count += 1
    return count


def _pick_subclause(clause, content):
    subs = [s.strip() for s in _SUBCLAUSE.split(clause or "") if s.strip()]
    if len(subs) <= 1:
        return (clause or "").strip()
    mine_g = _grams(_strip_neg_chars(content))
    mine_c = _cjk_chars(content)
    tail = _strip_neg_chars(content)[-1:] if _strip_neg_chars(content) else ""

    def score(sub):
        stripped = _strip_neg_chars(sub)
        sg = _grams(stripped)
        sc = _cjk_chars(sub)
        return (len(mine_g & sg) * 2 + (1 if tail and tail in stripped else 0),
                len(mine_c & sc), -subs.index(sub))

    return max(subs, key=score)


def negation_flipped(evidence_clause, content) -> bool:
    """比較證據子句與記憶內容在目標謂語上的否定極性是否反轉（True＝相反）。"""
    ev = (evidence_clause or "").strip()
    ct = (content or "").strip()
    sub = _pick_subclause(ev, ct)
    return (_scoped_neg_count(sub, ct) % 2) != (_scoped_neg_count(ct, sub) % 2)


# ---- 相對時間轉具體日期 ------------------------------------------------------------
_DAYS = {"今天": 0, "今日": 0, "明天": 1, "明日": 1, "後天": 2, "大後天": 3, "昨天": -1, "前天": -2}
_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_RELATIVE = re.compile(r"(去年|前年)(?:的)?(?:今天|今日|這天|這一天)"
                       r"|([一二兩三四五六七八九十廿卅\d]{1,3})\s*(天|週|周|個禮拜|禮拜|個星期|星期|個月|年)\s*(前|後|之前|之後|以前|以後)"
                       r"|(大後天|後天|明天|明日|今天|今日|昨天|前天)|(下下|下|這|本|上)(?:個)?(?:週|禮拜|星期)([一二三四五六日天])"
                       r"|(下個月|上個月)")
_DUP_DATE = re.compile(r"((?:\d{4}/)?\d{1,2}/\d{1,2}|\d{4}年\d{1,2}月)\s*[（(]\1[)）]")
# 和 line_context 共用 line_cn_num（以前兩份，這份空字串會丟 IndexError）
_cn_int = line_cn_num.cn_int


def _shift_months(base, months):
    """base（struct_time）往前／後 N 個月的中午；月底超過就落在那個月最後一天。"""
    total = base.tm_year * 12 + base.tm_mon - 1 + months
    year, month = divmod(total, 12)
    month += 1
    for dom in range(base.tm_mday, 27, -1):
        ts = time.mktime((year, month, dom, 12, 0, 0, 0, 0, -1))
        if time.localtime(ts).tm_mon == month:
            return ts
    return time.mktime((year, month, min(base.tm_mday, 28), 12, 0, 0, 0, 0, -1))
_QUOTED_TITLE = re.compile(r"「[^」]*」|『[^』]*』|〈[^〉]*〉|《[^》]*》|\"[^\"]*\"|'[^']*'")
_FIXED_TITLES = re.compile(r"明天會更好|明天過後|明日邊界|明日世界|明日之星|昨日重現|昨天再見|今天不回家|今天你要嫁給我|昨日之歌|今日事今日畢")
_MEDIA_BEFORE = re.compile(r"(?:聽|唱|播|點|放|看|讀|買|寫)(?:過|完|這首|那首|一部|一本)?\s*$")
_ACTION_AFTER = re.compile(r"^\s*(?:[，。！？,\n]|早上|上午|中午|下午|晚上|晚間|凌晨|半夜|要去|會去|要|會|去|開|看|吃|買|回|出|來|見|考|面|飛|搬|請|有)")


def _md(ts, base_year=None):
    moment = time.localtime(ts)
    if base_year is not None and moment.tm_year != base_year:
        return f"{moment.tm_year}/{moment.tm_mon}/{moment.tm_mday}"
    return f"{moment.tm_mon}/{moment.tm_mday}"


def absolutize(content, said_at):
    """把「明天、下週三、下個月」換成那句話說的當下算出的具體日期。回傳 (新內容, 最早的未來日期 YYYY-MM-DD 或 None)。"""
    if not isinstance(content, str) or not said_at:
        return content, None
    ts_sec = said_at / 1000.0 if said_at > 1e11 else said_at
    base = time.localtime(ts_sec)
    midnight = time.mktime((base.tm_year, base.tm_mon, base.tm_mday, 12, 0, 0, 0, 0, -1))
    skip_spans = [(m.start(), m.end()) for m in _QUOTED_TITLE.finditer(content)]
    skip_spans += [(m.start(), m.end()) for m in _FIXED_TITLES.finditer(content)]
    future = []

    def day(offset):
        ts = midnight + offset * 86400
        if offset > 0:
            future.append(ts)
        return ts

    def swap(match):
        s, e = match.start(), match.end()
        if any(a <= s and e <= b for a, b in skip_spans):
            return match.group(0)
        if match.group(1):  # 去年今天、前年今天
            return _md(_shift_months(base, -12 if match.group(1) == "去年" else -24), base.tm_year)
        if match.group(2):  # N 天／週／個月／年 前或後
            count, unit = _cn_int(match.group(2)), match.group(3)
            sign = -1 if match.group(4) in ("前", "之前", "以前") else 1
            if not 1 <= count <= 99:
                return match.group(0)
            if unit in ("個月", "年"):  # 本來就是大約的說法：保留原詞，括號補大約日期，不假裝精準
                months = count * (12 if unit == "年" else 1) * sign
                ts = _shift_months(base, months)
                if sign > 0:
                    future.append(ts)
                return f"{match.group(0)}（約{_md(ts, base.tm_year)}）"
            days = count * (1 if unit == "天" else 7)
            return _md(day(sign * days), base.tm_year)
        if match.group(5) and _MEDIA_BEFORE.search(content[:s]) and not _ACTION_AFTER.match(content[e:]):
            return match.group(0)
        if match.group(5):
            return _md(day(_DAYS[match.group(5)]), base.tm_year)
        if match.group(8):
            year, month = base.tm_year, base.tm_mon + (1 if match.group(8) == "下個月" else -1)
            year, month = (year + 1, 1) if month > 12 else (year - 1, 12) if month < 1 else (year, month)
            return f"{year}年{month}月"
        weeks = {"下下": 2, "下": 1, "這": 0, "本": 0, "上": -1}[match.group(6)]
        offset = weeks * 7 + _WEEKDAY[match.group(7)] - base.tm_wday
        return _md(day(offset), base.tm_year)

    out = _RELATIVE.sub(swap, content)
    # 只往回看的模糊說法（前幾天、前陣子、半個月前）保留原詞，括號補 line_when 算的大約範圍
    vague_skip = [(m.start(), m.end()) for m in _QUOTED_TITLE.finditer(out)]

    def vague(match):
        if any(a <= match.start() and match.end() <= b for a, b in vague_skip) or out[match.end():].startswith("（約"):
            return match.group(0)
        start, end = line_when.vague_past(match.group(0), ts_sec)
        return f"{match.group(0)}（約{_md(start, base.tm_year)}～{_md(end - 1, base.tm_year)}）"

    out = line_when.VAGUE_PAST.sub(vague, out)
    # 整理器常寫成「下週六」，換完變「11/28」：同一個日期緊接著括號重複就留一個
    out = _DUP_DATE.sub(r"\1", out)
    first = min(future) if future else None
    return out, (time.strftime("%Y-%m-%d", time.localtime(first)) if first else None)


# 空的（空字串、只有空白、字面 None／null、只剩 [REDACTED]／【標題】這種標籤）一律不放進注入段、
# 不出現在記憶工具的回傳；查無內容時就跟「沒有這筆」一樣。只是不顯示：資料庫的列不刪、不改（不模擬遺忘）。
_BLANK_TAGS = re.compile(r"\[[^\[\]\n]{0,40}\]|【[^【】\n]{0,20}】")
_BLANK_LABEL = re.compile(rf"(?:他以前說|他說|你說|{her_name.either(her_name.SELVES, '說')}|他|你|{her_name.NAME_RE}|使用者|user|assistant)\s*[:：]", re.I)
_BLANK_NULL = re.compile(r"(?<![A-Za-z])(?:None|null|undefined|NaN)(?![A-Za-z])")
_LINE_HEAD = re.compile(r"^\s*-\s*(?:\d{4}-\d{1,2}-\d{1,2}\s*[:：])?")
_LINE_DATE = re.compile(r"[（(]\s*(?:\d{2,4}[/-])?\d{1,2}[/-]\d{1,2}\s*[）)]")


def blank(text) -> bool:
    """這條記憶的內容是不是空的（沒有任何可以講的字）。標籤和說話者標頭拿掉之後，連一個字母、數字、漢字都沒有就算空。
    「【生日】3/14」「他說：我對花生過敏」這種有內容的不算。"""
    if text is None:
        return True
    body = _BLANK_NULL.sub("", _BLANK_LABEL.sub("", _BLANK_TAGS.sub("", str(text))))
    return not any(ch.isalnum() for ch in body)


def blank_line(line) -> bool:
    """注入段的一行（「- 內容 [大概記得]」）是不是只剩外框、內容是空的。不是「- 」開頭的行（段標題、說明）一律不算。"""
    text = str(line or "")
    if not text.lstrip().startswith("-"):
        return False
    return blank(_LINE_DATE.sub("", _LINE_HEAD.sub("", text, count=1)))


def drop_blank(memories, key="content"):
    """記憶清單（Open WebUI 的 content／xl 的 memory）拿掉內容是空的；None 照樣回 None，不是 list 的原樣回。"""
    if not isinstance(memories, list):
        return memories
    return [m for m in memories if not (isinstance(m, dict) and blank(m.get(key)))]


def drop_blank_lines(text):
    """已經組好的記憶段落，拿掉內容是空的「- 」行；沒有空行就原字串回（核心區要逐字不變，快取才不會壞）。"""
    if not text or "-" not in text:
        return text
    lines = text.split("\n")
    kept = [line for line in lines if not blank_line(line)]
    if len(kept) == len(lines):
        return text
    # 整段都空掉的「## 標題」也拿掉（不然只剩一個空標題，她一樣會說「那段是空的」）
    out = []
    for index, line in enumerate(kept):
        if line.startswith("## "):
            rest = next((later for later in kept[index + 1:] if later.strip()), "")
            if not rest or rest.startswith("## "):
                continue
        out.append(line)
    return "\n".join(out).strip("\n")

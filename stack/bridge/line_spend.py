"""本月花費和每月上限。0 次 LLM：只讀用量表和評測用量檔。

- 帳戶：Claude（Haiku 5.5 等 Claude 模型）、DeepSeek（deepseek-flash 等）。
  認不出來的模型列「未分類」：照樣列出來，不算進上限（面板可以把它歸到某個帳戶）。
- 月份照本地時間（每月 1 日 00:00 起）。
- 評測（purpose=eval、評測腳本寫的 eval_usage.jsonl）照記、分開顯示，不算進上限。
- 快到上限（八成；用 Sonnet 的月份看自己設的金額）：每個帳戶每個月提醒一次（spend_warn 開著才發，固定文字只有數字）。
- 到 100%：背景工作（夜間整理、深度研究）停，大腦的每一輪（聊天、做事、醒來）也由 turn_gate 擋（到上限只擋）；
  被擋下的記 skipped:spend_cap；面板可「這個月先放行」；換月自動解除（旗標都帶月份）。

設定和旗標都放封存資料庫（line_context）的 meta 表，鍵都是 spend_ 開頭。
"""
from __future__ import annotations

import datetime
import json
import logging
import math
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import line_sqlite
import line_usage

LOG = logging.getLogger("line_spend")
ROOT = Path(__file__).resolve().parents[2]
ACCOUNTS = ("claude", "deepseek")
ACCOUNT_LABELS = {"claude": "Claude", "deepseek": "DeepSeek"}
OTHER_LABEL = "未分類"
EVAL_LABEL = "評測（不算上限）"

# 價目表：美元／每百萬 tokens。[輸入, 快取命中的輸入, 輸出, 長輸入門檻, 長輸入倍率]
# 單次輸入（含快取）超過門檻，整次呼叫 × 倍率；門檻 0＝不套。
PRICE_FIELDS = ("in", "cached", "out", "long_tokens", "long_mult")
PRICE_LABELS = ("輸入", "快取命中", "輸出", "長輸入門檻（tokens，0＝不套）", "長輸入倍率")
DEFAULT_PRICES = {
    "claude": [0.10, 0.01, 0.50, 100000, 5],   # Claude Haiku 5.5：快取讀取＝輸入的 10%；單次輸入 >100k 整次 ×5
    "deepseek": [0.30, 0.006, 1.2, 0, 1],      # DeepSeek Flash：cache miss 0.30、cache hit 0.006、輸出 1.2
    # Claude Sonnet 5.5：要列，不然會被當成 Haiku 價算，少算很多。
    # 輸入 2.00、快取讀取 0.10、輸出 10.00；1M context、沒有長輸入加價。
    "claude-sonnet-5-5": [2.00, 0.10, 10.00, 0, 1],
    # Claude Sonnet 5.6：
    # 和 5.5 同價。5.5 那列留著算舊帳和背景整理。
    "claude-sonnet-5-6": [2.00, 0.10, 10.00, 0, 1],
    # Claude Opus 5.5：要列，不然會被當成 Haiku 價算，少算很多。
    # 官方價：輸入 4.00、快取讀取 0.20、輸出 20.00；1M context、沒有長輸入加價。
    "claude-opus-5-5": [4.00, 0.20, 20.00, 0, 1],
    # Claude Opus 5.6：
    # 輸入 4.00、快取讀取 0.20（輸入的 0.05 倍）、輸出 20.00；1M context、沒有長輸入加價。5.5 那列留著算舊帳。
    "claude-opus-5-6": [4.00, 0.20, 20.00, 0, 1],
    # Claude 官方搜尋：
    # 每千次 US$10。帳本只記 token，所以一次搜尋記成輸入 1000 個（claude_search.UNIT）；讀結果的 token 另外照 Haiku 記。
    "claude-web-search": [10.0, 0, 0, 0, 1],
    # DeepSeek 搜尋 API：每千次 US$0.75，沒有離峰折扣。
    "deepseek-web-search": [0.75, 0, 0, 0, 1],
}
SEARCH_UNITS = {"claude": "claude-web-search", "deepseek": "deepseek-web-search"}  # 一次搜尋記成輸入 1000 個（claude_search.UNIT）
PRICE_NAMES = {"claude": "Claude Haiku 5.5", "deepseek": "DeepSeek Flash", "claude-sonnet-5-5": "Claude Sonnet 5.5",
               "claude-sonnet-5-6": "Claude Sonnet 5.6", "claude-opus-5-5": "Claude Opus 5.5", "claude-opus-5-6": "Claude Opus 5.6",
               "claude-web-search": "Claude 官方搜尋（一次記 1000 個）",
               "deepseek-web-search": "DeepSeek 搜尋（一次記 1000 個）"}
# 同一家族的模型名稱（例如 anthropic.claude-sonnet-5-5、帶日期的版本）沒有自己的價錢時，照這個家族的價錢算。
# 由上往下比對：帶前綴／日期的 Opus 5.5 先認出來、照 5.5 那列（舊帳照舊價），其餘 Opus 照 5.6
PRICE_FAMILIES = (("sonnet-5-6", "claude-sonnet-5-6"), ("sonnet", "claude-sonnet-5-5"), ("opus-5-5", "claude-opus-5-5"), ("opus", "claude-opus-5-6"))
PRICE_LIMITS = ((0, 1000), (0, 1000), (0, 1000), (0, 10_000_000), (1, 100))

# DeepSeek 上面記的是尖峰價；離峰一半。中國國定假日整天離峰，這裡沒有假日表，會高估那幾天。
# 每月上限、每天的帳和選模型的估計都照每一筆發生的時間算；事前估最多花多少的照尖峰價（寧可高估）。
DEEPSEEK_OFF_PEAK = 0.5


def deepseek_peak(ts) -> bool:
    at = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
    return at.weekday() < 5 and (1 <= at.hour < 4 or 6 <= at.hour < 10)


def time_rate(acct, ts, model=""):
    """這一筆照發生的時間打幾折：DeepSeek 模型離峰一半，其他（含 DeepSeek 搜尋）都原價。"""
    off = acct == "deepseek" and model != SEARCH_UNITS["deepseek"] and ts and not deepseek_peak(ts)
    return DEEPSEEK_OFF_PEAK if off else 1.0


# 參數：(標籤, 預設, 最小, 最大)；0＝這個帳戶不設上限
CAPS = {"claude": ("Claude 每月上限（美元）", 20.0, 0, 1000), "deepseek": ("DeepSeek 每月上限（美元）", 10.0, 0, 1000)}
# Sonnet 比 Haiku 貴十幾倍：這個月用過 Sonnet（或現在選它），Claude 那個帳戶就看這兩個數字。
# 月中換回 Haiku 也看到月底，不然已經花的錢會馬上超過 Haiku 那個上限、一換就停。
SONNET_CAP = ("用 Sonnet 的月份，Claude 每月上限（美元）", 60.0, 0, 1000)
SONNET_WARN = ("用 Sonnet 的月份，花到多少先提醒（美元）", 50.0, 0, 1000)
WARN_PCT = 80
STOP_PCT = 100
SWITCH_LABELS = {"warn": "快到上限時提醒一次"}

# 被擋下的背景工作（面板和報告用的名稱）
# 主動訊息（reachout）不在這裡：整月上限不擋主動訊息（照實記在各自的用途、
# 算進月總額、80% 照提醒）。
STOPPED_WORK = {"nightly": "夜間整理", "research": "深度研究", "mind": "聊完後的整理（她掛著的事、他的事）",
                "onebrain": "她的回覆和電腦工作"}
DEEP_STOPPED = ("💰 這個月的花費到上限了，深度研究先不開始。"
                "要繼續可以到設定頁「💰 本月花費」按「這個月先放行」。")
_SAFE = re.compile(r"[^A-Za-z0-9_.:/\-]")


# ---- meta 表 ---------------------------------------------------------------------------
_CONN = (sqlite3.Connection, line_sqlite.LockedConnection)


def _db(target):
    """接受 sqlite 連線，或有 .db 的物件（line_context.Context、webui.context）；其他（假物件）當沒有。"""
    if isinstance(target, _CONN):
        return target
    if target is None:
        return None
    db = getattr(target, "db", None)
    if isinstance(db, _CONN):
        return db
    db = getattr(getattr(target, "context", None), "db", None)
    return db if isinstance(db, _CONN) else None


def _get(db, key, default=""):
    try:
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return row[0] if row else default


def _set(db, key, value):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))


def _del(db, key):
    try:
        with db:
            db.execute("DELETE FROM meta WHERE key=?", (key,))
    except sqlite3.Error:
        pass


# ---- 月份 ------------------------------------------------------------------------------
def _local(now):
    if now is None:
        return datetime.datetime.now()
    if isinstance(now, datetime.datetime):
        return now
    return datetime.datetime.fromtimestamp(float(now))


def month_key(now=None):
    return f"{_local(now):%Y-%m}"


def month_bounds(now=None):
    """(這個月 1 日 00:00, 下個月 1 日 00:00) 的 epoch 秒，照本地時間（帶時區的 now 照它的時區）。"""
    local = _local(now)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    nxt = (start + datetime.timedelta(days=32)).replace(day=1)
    return start.timestamp(), nxt.timestamp()


# ---- 設定 ------------------------------------------------------------------------------
def _finite(values):
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values)


def prices(db):
    """{帳戶或模型名稱: [輸入, 快取, 輸出, 長輸入門檻, 倍率]}：兩個帳戶一定有；面板可加單一模型的價錢。"""
    out = {k: list(v) for k, v in DEFAULT_PRICES.items()}
    try:
        data = json.loads(_get(db, "spend_prices") or "{}")
    except ValueError:
        data = {}
    for key, row in (data.items() if isinstance(data, dict) else []):
        if isinstance(row, list) and len(row) == len(PRICE_FIELDS) and _finite(row):
            out[str(key)] = [float(v) for v in row]
    return out


def _raw_prices(db):
    try:
        data = json.loads(_get(db, "spend_prices") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def model_map(db):
    """面板指定的「這個模型算哪個帳戶」（給未分類的模型用）。"""
    try:
        data = json.loads(_get(db, "spend_models") or "{}")
    except ValueError:
        return {}
    return {str(k): v for k, v in (data.items() if isinstance(data, dict) else []) if v in ACCOUNTS}


def _amount(db, name, spec):
    _label, default, lo, hi = spec
    try:
        value = float(_get(db, name, "") or default)
    except ValueError:
        return default
    return value if math.isfinite(value) and lo <= value <= hi else default


def sonnet_month(db, now=None, model=""):
    """這個月的 Claude 上限要不要看 Sonnet 那一組：這一次要用、現在選的、或這個月用過（評測不算）。"""
    import ob_brain  # noqa: PLC0415 - 只有這裡要知道她現在用哪個模型
    if "sonnet" in str(model or "").lower() or "sonnet" in ob_brain.model():
        return True
    start, end = month_bounds(now)
    try:
        rows = db.execute("SELECT DISTINCT purpose FROM usage WHERE ts >= ? AND ts < ? AND lower(model) LIKE '%sonnet%'",
                          (int(start), int(end))).fetchall()
    except sqlite3.Error:
        return False
    return any(not is_eval(row[0]) for row in rows)


def cap(db, account, now=None, model=""):
    if account == "claude" and sonnet_month(db, now, model):
        return _amount(db, "spend_cap_claude_sonnet", SONNET_CAP)
    return _amount(db, f"spend_cap_{account}", CAPS[account])


def warn_at(db, account, limit, now=None):
    """花到多少美元提醒一次；0＝不提醒。Sonnet 那一組自己有數字，其他是上限的八成。"""
    if account == "claude" and sonnet_month(db, now):
        at = _amount(db, "spend_warn_claude_sonnet", SONNET_WARN)
        return min(at, limit) if limit else at
    return limit * WARN_PCT / 100


def warn_on(db):
    return _get(db, "spend_warn", "1") != "0"


def released(db, account, now=None):
    return _get(db, f"spend_release:{month_key(now)}:{account}") == "1"


def warned(db, account, now=None):
    return bool(_get(db, f"spend_warned:{month_key(now)}:{account}"))


# ---- 分類和計價 ----------------------------------------------------------------------------
def account(model, mapping=None, purpose=""):
    """"claude"／"deepseek"／""（未分類）。"""
    name = str(model or "")
    if mapping and name in mapping:
        return mapping[name]
    low = name.lower()
    if re.search(r"claude|haiku|sonnet|opus|anthropic", low):
        return "claude"
    if "deepseek" in low:
        return "deepseek"
    return ""


def is_eval(purpose):
    return str(purpose or "").startswith("eval")


def price_of(table, model, acct):
    """這個模型的價錢：自己有一列就用自己的；沒有就看家族（Sonnet）；都沒有用帳戶的價錢。"""
    name = str(model or "")
    if name in table:
        return table[name]
    low = name.lower()
    for word, key in PRICE_FAMILIES:
        if word in low and key in table:
            return table[key]
    return table[acct]


def cost(price, prompt, cached, completion):
    """一次呼叫的美元。prompt 含快取命中的部分（跟 record_usage 一樣），cached 只算一次便宜價。"""
    rate_in, rate_cached, rate_out, long_tokens, long_mult = price
    prompt, completion = max(0, int(prompt or 0)), max(0, int(completion or 0))
    cached = min(max(0, int(cached or 0)), prompt)
    usd = ((prompt - cached) * rate_in + cached * rate_cached + completion * rate_out) / 1e6
    if long_tokens and prompt > long_tokens:
        usd *= long_mult
    return usd


# 計價用下面的 builtin_step_usd（和 cost() 同一套分段價）；這裡只負責把每一步的用量一步一步丟給計價器。
_STEP_CALC = []  # [計價器]；測試可用 set_step_calc 換成替身


def builtin_step_usd(price, step, model=""):
    """既有算法算一步：[輸入（含快取）, 快取命中, 快取寫入, 輸出（, 其中寫進一小時快取的）]；五分鐘快取寫入多收輸入價 25%、
    一小時的多收 100%（和 call_usd 同一套）。
    這一步超過長輸入門檻時，快取寫入多收的那 25% 也照長輸入價（Anthropic 長上下文價目：快取寫入＝長輸入價 ×1.25）。"""
    prompt, cached, writes, completion, *rest = (max(0, int(v or 0)) for v in step)
    hour = min(rest[0], writes) if rest else 0
    long_mult = price[4] if price[3] and prompt > price[3] else 1
    extra = (writes - hour) * CACHE_WRITE_EXTRA + hour * CACHE_WRITE_EXTRA_1H
    return cost(price, prompt, cached, completion) + extra * price[0] * long_mult / 1e6


def step_calc():
    """目前用的單步計價器 fn(price, step, model) -> 美元；沒換過就是 builtin_step_usd。"""
    return _STEP_CALC[0] if _STEP_CALC else builtin_step_usd


def set_step_calc(calc=None):
    """測試用：換單步計價器；None＝回到 builtin_step_usd。"""
    _STEP_CALC.clear()
    if calc is not None:
        _STEP_CALC.append(calc)


def parse_steps(raw):
    """用量表 steps 欄（JSON）或 usage["per_step"] → [[輸入（含快取）, 快取命中, 快取寫入, 輸出], ...]；沒有或壞掉回 []。
    用一小時快取的那幾步多第五個數字：寫入裡有多少是一小時的（舊資料四個數字，照五分鐘算）。"""
    if isinstance(raw, str):
        if not raw:
            return []
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) not in (4, 5) or not _finite(item) or min(item) < 0:
            return []
        out.append([int(v) for v in item])
    return out


def row_usd(price, prompt, cached, completion, writes=0, steps=None, model=""):
    """一筆用量的美元：有每步明細就一步一步交給計價器；沒有（舊資料、單次呼叫）照原本整筆算。"""
    steps = parse_steps(steps) if steps else []
    if steps:
        calc = step_calc()
        return sum(calc(price, step, model) for step in steps)
    return cost(price, prompt, cached, completion) + max(0, int(writes or 0)) * price[0] * CACHE_WRITE_EXTRA / 1e6


def is_long(price, prompt, steps=None):
    """有沒有哪一次呼叫的輸入超過長輸入門檻（有每步明細就看單步）。"""
    if not price[3]:
        return False
    steps = parse_steps(steps) if steps else []
    if steps:
        return any(step[0] > price[3] for step in steps)
    return int(prompt or 0) > price[3]


# ---- 評測用量檔 -----------------------------------------------------------------------------
def eval_path():
    return Path(os.environ.get("LINE_EVAL_USAGE", str(ROOT / "runtime" / "usage" / "eval_usage.jsonl")))


def _int(value):
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else 0


def record_eval(model, usage, label="", path=None, now=None):
    """評測腳本每次模型呼叫記一行：只有時間、模型代號、tokens 數字和標籤，不存題目、回覆或任何內容。
    不寫正式的 sqlite。寫不進去就算了（評測照跑）。"""
    if not isinstance(usage, dict):
        return False
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached is None:
        cached = usage.get("prompt_cache_hit_tokens", usage.get("cache_read_input_tokens"))
    row = {"ts": int(now if now is not None else time.time()),
           "model": _SAFE.sub("", str(model or ""))[:80],
           "prompt_tokens": _int(usage.get("prompt_tokens", usage.get("input_tokens"))),
           "completion_tokens": _int(usage.get("completion_tokens", usage.get("output_tokens"))),
           "cached_tokens": _int(cached),
           "label": _SAFE.sub("", str(label or ""))[:40]}
    if not row["prompt_tokens"] and not row["completion_tokens"]:
        return False
    target = Path(path) if path else eval_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=True) + "\n")
    except OSError:
        return False
    return True


def eval_rows(start, end, path=None):
    """這個月評測用量檔的 (模型, 輸入, 快取, 輸出)。"""
    target = Path(path) if path else eval_path()
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not start <= _int(row.get("ts")) < end:
            continue
        out.append((str(row.get("model") or ""), _int(row.get("prompt_tokens")),
                    _int(row.get("cached_tokens")), _int(row.get("completion_tokens"))))
    return out


# ---- 本月花費 ------------------------------------------------------------------------------
def _usage_steps(db, start, end):
    """_usage 再加 steps 欄和 ts；舊表沒有 steps 就當空字串、ts 當 0（照尖峰價）。"""
    try:
        return db.execute("SELECT model, purpose, prompt, cached, completion, cache_write, task, steps, ts FROM usage "
                          "WHERE ts >= ? AND ts < ?", (int(start), int(end))).fetchall()
    except sqlite3.Error:
        return [(*row, "", 0) for row in _usage(db, start, end)]


def _usage(db, start, end):
    """(model, purpose, prompt, cached, completion, cache_write, task)；舊表沒有 cache_write／task 欄就當 0／空字串。"""
    try:
        return db.execute("SELECT model, purpose, prompt, cached, completion, cache_write, task FROM usage "
                          "WHERE ts >= ? AND ts < ?", (int(start), int(end))).fetchall()
    except sqlite3.Error:
        pass
    try:
        return [(*row, "") for row in db.execute("SELECT model, purpose, prompt, cached, completion, cache_write "
                                                 "FROM usage WHERE ts >= ? AND ts < ?",
                                                 (int(start), int(end))).fetchall()]
    except sqlite3.Error:
        pass
    try:
        return [(*row, 0, "") for row in db.execute("SELECT model, purpose, prompt, cached, completion FROM usage "
                                                    "WHERE ts >= ? AND ts < ?", (int(start), int(end))).fetchall()]
    except sqlite3.Error:
        return []


# 用量紀錄 task 欄的顯示名稱（背景整理呼叫的 task，和夜間步驟名）
STEP_LABELS = {
    "extract": "記憶抽取", "rate": "重要度評分", "aliases": "稱呼候選", "compress": "核心摘要壓縮",
    "contradict": "矛盾檢查", "inner": "她說過的話",
    "recall": "找記憶",
    "week": "每週回顧", "month": "每月回顧",  # 以前另外叫一個模型代寫的，給舊用量看名稱
    "diaries": "每日摘要", "diary": "每日摘要",  # 已退場，留著給以前的用量看名稱
    "weekly": "每週回顧", "review_added": "矛盾檢查", "merged": "合併重複",
    "consolidate": "整併判斷", "episodes": "情節小卡", "alias_suggest": "稱呼候選", "rated": "重要度評分",
    "month_chapter": "每月回顧", "core_version": "核心摘要壓縮", "dsh": "DSH", "dsh_estimated": "DSH（字數估算）",
    "owui": "網頁版", "owui_estimated": "網頁版（字數估算）",  # Open WebUI 網頁直接用的 DSH
}


def usage_label(purpose, task=""):
    """設定頁「本月花費」的用途名稱：用途＋「・工作」（例如「夜間整理・情節小卡」）；沒有 task 就只有用途。"""
    label = line_usage.LABELS.get(purpose or "", purpose or "")
    task = str(task or "")
    if not task or task == purpose:
        return label
    return f"{label}・{STEP_LABELS.get(task, task)}"


def month_spend(target, now=None, path=None, include_eval=True):
    """這個月每個帳戶的花費（美元）。target＝一般封存資料庫（或 Context／webui）。
    include_eval=False：不讀評測用量檔（擋背景工作、80% 提醒用；評測本來就不算上限）。"""
    db = _db(target)
    start, end = month_bounds(now)
    table = prices(db) if db is not None else {k: list(v) for k, v in DEFAULT_PRICES.items()}
    mapping = model_map(db) if db is not None else {}
    accts = {a: {"usd": 0.0, "calls": 0, "tokens": 0, "long_calls": 0, "eval_usd": 0.0, "eval_calls": 0,
                 "purposes": {}} for a in ACCOUNTS}
    other = {}

    def add(model, purpose, prompt, cached, completion, writes=0, task="", steps="", ts=0):
        acct = account(model, mapping, purpose)
        if not acct:
            row = other.setdefault(model or "（沒有模型名稱）", [0, 0])
            row[0] += 1
            row[1] += int(prompt or 0) + int(completion or 0)
            return
        price = price_of(table, model, acct)
        # 快取寫入：多收輸入價的 25%（和每日帳 call_usd 同一套，兩本帳對得起來）
        # 有每步明細（DSH 工作輪）就一步一步算，長輸入加價只套在真的超過門檻的那一步
        usd = row_usd(price, prompt, cached, completion, writes, steps, model) * time_rate(acct, ts, model)
        bucket = accts[acct]
        if is_eval(purpose):
            bucket["eval_usd"] += usd
            bucket["eval_calls"] += 1
            return
        bucket["usd"] += usd
        bucket["calls"] += 1
        bucket["tokens"] += int(prompt or 0) + int(completion or 0)
        if is_long(price, prompt, steps):
            bucket["long_calls"] += 1
        label = usage_label(purpose, task)
        slot = bucket["purposes"].setdefault(label, [0, 0.0])
        slot[0] += 1
        slot[1] += usd

    if db is not None:
        for model, purpose, prompt, cached, completion, writes, task, steps, ts in _usage_steps(db, start, end):
            add(model, purpose, prompt, cached, completion, writes, task, steps, ts)
    for model, prompt, cached, completion in (eval_rows(start, end, path) if include_eval else ()):
        add(model, "eval", prompt, cached, completion)
    out = {"month": month_key(now), "accounts": {}, "other": sorted(([m, c, t] for m, (c, t) in other.items()),
                                                                     key=lambda r: -r[2])}
    for acct, bucket in accts.items():
        limit = cap(db, acct, now) if db is not None else CAPS[acct][1]
        pct = (bucket["usd"] * 100 / limit) if limit else 0.0
        out["accounts"][acct] = {
            **bucket, "usd": round(bucket["usd"], 6), "eval_usd": round(bucket["eval_usd"], 6),
            "purposes": sorted(([k, c, round(u, 6)] for k, (c, u) in bucket["purposes"].items()), key=lambda r: -r[2]),
            "cap": limit, "pct": round(pct, 1)}
    return out


def _over(info, pct):
    return bool(info["cap"]) and info["usd"] >= info["cap"] * pct / 100


PROJECT_AFTER_DAYS = 5  # 月初這幾天花費太少、推估會亂跳，不推估


def month_projection(target, now=None):
    """照這個月到現在的花法，月底 Claude 大約會花多少（美元）；月初 5 天、讀不到帳回 None。
    ＝本月已花 ÷ 已過天數 × 當月天數。
    做法參考 LiteLLM 的 _project_to_month_end（MIT，只看做法），天數改用含時分的小數。"""
    db = _db(target)
    local = _local(now)
    if db is None or local.day <= PROJECT_AFTER_DAYS:
        return None
    start, end = month_bounds(local)
    used = month_spend(db, local, include_eval=False)["accounts"]["claude"]["usd"]
    return used * (end - start) / (local.timestamp() - start)


def stopped_accounts(target, now=None, spend=None):
    """到 100%、這個月沒按放行的帳戶。"""
    db = _db(target)
    if db is None:
        return []
    spend = spend or month_spend(db, now, include_eval=False)
    return [a for a, info in spend["accounts"].items() if _over(info, STOP_PCT) and not released(db, a, now)]


def stopped(target, model=None, now=None):
    """背景工作要不要停（True＝停）。知道模型就看那個帳戶；不知道或未分類就看任一帳戶。
    讀不到資料庫或算錯都不停（寧可多花一點，不讓整個背景壞掉）。"""
    db = _db(target)
    if db is None:
        return False
    try:
        acct = account(model, model_map(db)) if model else ""
        hit = stopped_accounts(db, now)
        return (acct in hit) if acct else bool(hit)
    except Exception:  # noqa: BLE001
        return False


# ---- 大腦每輪送出前的上限閘門 -----------------------
# 到上限只擋：不換便宜模型、也不照樣送。DeepSeek 只在主腦（Claude）呼叫失敗時備援，不管上限。
# 抄 dsh-budget（Apache-2.0）的做法：在 llm/stream 前檢查、只能擋不能換模型；預扣抄 vtuber 的「估最多花多少」。
CAP_BLOCKED = ("💰 這個月 {label} 的花費到上限了（US${usd:.2f}／US${cap:g}），這件先不做。"
               "要繼續可以到設定頁「💰 本月花費」按「這個月先放行」或調高上限。")


def turn_gate(target, model, est_usd=0.0, now=None):
    """(ok, action, note)。action：pass（放行）／block（擋）。
    看 model 屬於哪個帳戶（Claude／DeepSeek），本月已花＋這輪估計 ≥ 上限就擋；上限 0（不設）或這個月按過放行就放。

    讀不到資料庫或算錯：放行並寫 warning（和 stopped() 一樣，寧可多花一點、不讓整個大腦停擺），
    warning 同時進 line-app.log 和 line-error.log（見 fail_open_warning）。"""
    db = _db(target)
    if db is None:
        return True, "pass", ""
    try:
        acct = account(model, model_map(db))
        if acct not in ACCOUNTS:
            return True, "pass", ""
        limit = cap(db, acct, now, model)
        if not limit or released(db, acct, now):
            return True, "pass", ""
        info = month_spend(db, now, include_eval=False)["accounts"][acct]
        est = max(0.0, float(est_usd or 0.0))
        if not math.isfinite(est):
            est = 0.0
        if info["usd"] + est >= limit:
            return False, "block", CAP_BLOCKED.format(label=ACCOUNT_LABELS[acct], usd=info["usd"], cap=limit)
        return True, "pass", ""
    except Exception as exc:  # noqa: BLE001
        fail_open_warning(exc)
        return True, "pass", ""


def fail_open_warning(exc, stream=None):
    """帳本讀不到、放行時的 warning。
    LOG 進 line-app.log；line-error.log 是 bridge 的 stderr（Line.ps1 導向），而 line_spend 接上 line-app.log 之後
    logging 不會再往 stderr 印，所以另外直接寫一行到 stderr。只寫錯誤型別，不寫內容（避免帶出使用者資料或金鑰）。"""
    msg = f"turn_gate failed open ({type(exc).__name__}): spend ledger unreadable, turn allowed without cap check"
    LOG.warning(msg)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        print(f"{stamp} WARNING line_spend {msg}", file=stream or sys.stderr, flush=True)
    except (OSError, ValueError):
        pass
    return msg


def note_skip(target, work, now=None):
    """記一次被上限擋下的背景工作（這個月的次數，面板看得到）。"""
    db = _db(target)
    if db is None:
        return
    key = f"spend_skips:{month_key(now)}"
    try:
        data = json.loads(_get(db, key) or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data[work] = int(data.get(work) or 0) + 1
    try:
        _set(db, key, json.dumps(data, ensure_ascii=False))
    except sqlite3.Error:
        pass


def skips(db, now=None):
    try:
        data = json.loads(_get(db, f"spend_skips:{month_key(now)}") or "{}")
    except ValueError:
        return {}
    return {str(k): int(v) for k, v in data.items()} if isinstance(data, dict) else {}


def night_gate(target, now=None):
    """夜間整理的 NightBudget 用：gate(model) 回 True 就記 skipped:spend_cap。"""
    db = _db(target)
    if db is None:
        return None
    noted = []

    def gate(model):
        hit = stopped(db, model, now)
        if hit and not noted:
            noted.append(1)
            note_skip(db, "nightly", now)
        return hit
    return gate


# ---- 每天額度 ---------------------------------------------------------
# 「她自己的生活」固定每天 US$1（設定頁可調），跟月度規則脫鉤：月度 80%／100% 都不擋它，當天用完就停、隔天 00:00 重算。
# 生活兩個用途（ownlife_read、ownlife_post）照樣記進 usage 表、算進每月總額（設定頁看得到），只是背景工作不問 stopped()。
# 主動訊息（reachout）不設每天上限（跟聊天一樣），這裡只記它每天花多少（心跳要用），不擋。
# 每次叫完照實際用量記一筆到 daily_spend（日期、帳本、用途、模型、美元）；價錢照叫的當下算，之後改價目表不回頭改。
# 閒時會話（ownlife_idle）的花費全部算進她自己的生活那本（ownlife_day_cap）
DAY_BOOKS = {"ownlife": ("ownlife_read", "ownlife_post", "ownlife_life", "ownlife_decide", "ownlife_idle"),
             "reachout": ("reachout",)}
DAY_BOOK_LABELS = {"ownlife": "她自己的生活", "reachout": "主動訊息"}
# 不受月度 stopped() 擋的用途（她自己的生活、主動訊息）
MONTH_EXEMPT = DAY_BOOKS["ownlife"] + DAY_BOOKS["reachout"]


def book_of(purpose):
    return next((book for book, purposes in DAY_BOOKS.items() if purpose in purposes), "")


def day_key(now=None):
    return f"{_local(now):%Y-%m-%d}"


def _day_init(db):
    db.execute("CREATE TABLE IF NOT EXISTS daily_spend (day TEXT NOT NULL, book TEXT NOT NULL, purpose TEXT NOT NULL, "
               "model TEXT NOT NULL, usd REAL NOT NULL, ts REAL NOT NULL)")


def _usage_numbers(usage):
    """(輸入含快取, 快取命中, 輸出)，跟 line_context.record_usage 同一套讀法。"""
    if not isinstance(usage, dict):
        return 0, 0, 0
    prompt = _int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    details = usage.get("prompt_tokens_details")
    cached = None
    for cand in (details.get("cached_tokens") if isinstance(details, dict) else None,
                 usage.get("prompt_cache_hit_tokens"), usage.get("cache_read_input_tokens")):
        if cand is not None:
            cached = cand
            break
    completion = _int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return prompt, min(_int(cached or 0), prompt), completion


CACHE_WRITE_EXTRA = 0.25  # Anthropic 5 分鐘快取寫入＝輸入價 ×1.25（每日帳、每月總帳都照這個算）
CACHE_WRITE_EXTRA_1H = 1.0  # 1 小時快取寫入＝輸入價 ×2（每步明細有第五個數字的才用，見 parse_steps）


def call_usd(target, model, usage, now=None):
    """一次呼叫的美元（照現在的價目表、這個時間的折扣）。"""
    db = _db(target)
    table = prices(db) if db is not None else {k: list(v) for k, v in DEFAULT_PRICES.items()}
    acct = account(model, model_map(db) if db is not None else {})
    if acct not in ACCOUNTS:
        return 0.0
    price = price_of(table, model, acct)
    # 快取寫入（pipe 每次都標快取；生活一篇只讀一次、寫了不會再讀）：5 分鐘快取寫入多收輸入價的 25%
    writes = _int(usage.get("cache_creation_input_tokens") or 0) if isinstance(usage, dict) else 0
    steps = usage.get("per_step") if isinstance(usage, dict) else None  # 有每步明細就逐步算
    return row_usd(price, *_usage_numbers(usage), writes, steps, model) * time_rate(acct, _stamp(now), model)


def _stamp(now=None):
    return time.time() if now is None else (now.timestamp() if isinstance(now, datetime.datetime) else float(now))


def estimate_usd(target, model, input_tokens, output_cap, hour=False):
    """叫之前估最多花多少：輸入全部照沒快取的價錢、輸出照上限（思考也算在輸出裡）。認不出的模型照 Sonnet 估（保守）。"""
    db = _db(target)
    table = prices(db) if db is not None else {k: list(v) for k, v in DEFAULT_PRICES.items()}
    acct = account(model, model_map(db) if db is not None else {})
    price = price_of(table, model, acct) if acct in ACCOUNTS else table["claude-sonnet-5-6"]
    # 輸入照「全部寫進快取」估（多 25%；hour＝存一小時的，多 100%），輸出照上限
    return (cost(price, max(0, int(input_tokens)), 0, max(0, int(output_cap)))
            + max(0, int(input_tokens)) * price[0] * (CACHE_WRITE_EXTRA_1H if hour else CACHE_WRITE_EXTRA) / 1e6)


def day_record(target, purpose, model, usage, now=None):
    """叫完照實際用量記一筆每日帳；回傳這次的美元。不是有每日帳本的用途、或記不進去就回 0／照算不記。"""
    db = _db(target)
    book = book_of(purpose)
    ts = _stamp(now)
    usd = call_usd(db, model, usage, ts)
    if db is None or not book or usd <= 0:
        return usd
    try:
        with db:
            _day_init(db)
            db.execute("INSERT INTO daily_spend VALUES (?, ?, ?, ?, ?, ?)",
                       (day_key(now), book, str(purpose), _SAFE.sub("", str(model or ""))[:80], float(usd), ts))
    except sqlite3.Error:
        pass
    return usd


def day_spent(target, book, now=None):
    """{"total": 美元, 用途: 美元…}：今天（本地時間）這本帳花了多少。"""
    db = _db(target)
    out = {"total": 0.0}
    if db is None:
        return out
    try:
        rows = db.execute("SELECT purpose, SUM(usd) FROM daily_spend WHERE day=? AND book=? GROUP BY purpose",
                          (day_key(now), book)).fetchall()
    except sqlite3.Error:
        return out
    for purpose, usd in rows:
        out[str(purpose)] = round(float(usd or 0), 6)
        out["total"] += float(usd or 0)
    out["total"] = round(out["total"], 6)
    return out


def days_spent(target, book, days):
    """{"total": 美元, 用途: 美元…}：這幾天（day_key 字串）這本帳一共花多少；和 day_spent 同一張 daily_spend 表（週報用）。"""
    db = _db(target)
    out = {"total": 0.0}
    days = [str(d) for d in days]
    if db is None or not days:
        return out
    try:
        rows = db.execute(f"SELECT purpose, SUM(usd) FROM daily_spend WHERE book=? AND day IN ({','.join('?' * len(days))}) "
                          "GROUP BY purpose", (book, *days)).fetchall()
    except sqlite3.Error:
        return out
    for purpose, usd in rows:
        out[str(purpose)] = round(float(usd or 0), 6)
        out["total"] += float(usd or 0)
    out["total"] = round(out["total"], 6)
    return out


def day_gate(target, book, cap, estimate=0.0, now=None):
    """(可以叫, 原因)。今天已花＋這次最多會花 > 上限就不叫（cap 0＝這本帳今天一律不叫；None＝不設上限）。
    讀不到資料庫：不叫（寧可少看一篇，不讓她的生活花超過）。"""
    if cap is None:
        return True, ""
    db = _db(target)
    if db is None:
        return False, "讀不到花費資料庫"
    spent = day_spent(db, book, now)["total"]
    if spent >= cap:
        return False, f"今天的額度用完了（US${spent:.3f}／US${cap:g}）"
    if spent + max(0.0, float(estimate or 0)) > cap:
        return False, f"這次最多要 US${estimate:.3f}，加上今天已花 US${spent:.3f} 會超過 US${cap:g}"
    return True, ""


def month_report(target, now=None, path=None):
    """每月花費回報的文字（每月 1 號那份回報、命令列用）：每個帳戶一行。只讀。"""
    spend = month_spend(target, now, path)
    lines = [f"# {spend['month']} 花費"]
    for acct in ACCOUNTS:
        info = spend["accounts"][acct]
        limit = f"US${info['cap']:g}（{info['pct']}%）" if info["cap"] else "不設上限"
        lines.append(f"- {ACCOUNT_LABELS[acct]}：US${info['usd']:.4f}，{info['calls']} 次，上限 {limit}"
                     + (f"；評測另計 US${info['eval_usd']:.4f}（{info['eval_calls']} 次）" if info["eval_calls"] else ""))
    lines += [f"- 未分類 {m}：{c} 次" for m, c, _ in spend["other"]]
    return "\n".join(lines)


# ---- 80% 提醒 ----------------------------------------------------------------------------
def warn_text(acct, info):
    if not info["cap"]:
        return f"💰 本月 {ACCOUNT_LABELS[acct]} 花到 US${info['usd']:.2f} 了（沒有設上限，不會停）。"
    return (f"💰 本月 {ACCOUNT_LABELS[acct]} 花費到上限的 {int(info['pct'])}%："
            f"US${info['usd']:.2f}／US${info['cap']:g}。"
            f"到 100% 會先停：聊天、做事、她自己醒來，還有夜間整理和深度研究；"
            f"不會換成比較便宜的模型。要繼續可以到設定頁「💰 本月花費」按「這個月先放行」。")


def warn_due(target, now=None):
    """該發的花費提醒（每個帳戶每個月一次）：先記 meta 再回傳文字，發不出去也不會重發。"""
    db = _db(target)
    if db is None or not warn_on(db):
        return []
    spend = month_spend(db, now, include_eval=False)
    out = []
    for acct, info in spend["accounts"].items():
        at = warn_at(db, acct, info["cap"], now)
        if at and info["usd"] >= at and not warned(db, acct, now):
            _set(db, f"spend_warned:{month_key(now)}:{acct}", int(time.time()))
            out.append(warn_text(acct, info))
    return out


# ---- 面板 ------------------------------------------------------------------------------------
def panel_state(target, now=None):
    db = _db(target)
    if db is None:
        return None
    spend = month_spend(db, now)
    table = prices(db)
    stop = stopped_accounts(db, now, spend)
    accounts = []
    sonnet = sonnet_month(db, now)
    for acct in ACCOUNTS:
        info = spend["accounts"][acct]
        accounts.append({"key": acct, "label": ACCOUNT_LABELS[acct], "usd": round(info["usd"], 4),
                         "cap": info["cap"], "pct": info["pct"], "calls": info["calls"], "tokens": info["tokens"],
                         "long_calls": info["long_calls"],
                         "eval_usd": round(info["eval_usd"], 4), "eval_calls": info["eval_calls"],
                         "purposes": [[k, c, round(u, 4)] for k, c, u in info["purposes"]],
                         "warned": warned(db, acct, now), "released": released(db, acct, now),
                         "over": _over(info, STOP_PCT), "stopped": acct in stop,
                         "cap_key": "claude_sonnet" if acct == "claude" and sonnet else acct,
                         "cap_lo": CAPS[acct][2], "cap_hi": CAPS[acct][3],
                         "caps": [[f"cap_{acct}", *_field(db, f"spend_cap_{acct}", CAPS[acct])]] + ([
                             ["cap_claude_sonnet", *_field(db, "spend_cap_claude_sonnet", SONNET_CAP)],
                             ["warn_claude_sonnet", *_field(db, "spend_warn_claude_sonnet", SONNET_WARN)]] if acct == "claude" else [])})
    rows = [[k, PRICE_NAMES.get(k, k), *table[k]] for k in ACCOUNTS]
    rows += [[k, PRICE_NAMES.get(k, k), *v] for k, v in table.items() if k not in ACCOUNTS]
    return {"month": spend["month"], "accounts": accounts, "other": spend["other"][:20],
            "prices": rows, "price_labels": list(PRICE_LABELS), "warn": warn_on(db),
            "warn_label": SWITCH_LABELS["warn"], "stopped": bool(stop),
            "stopped_work": list(STOPPED_WORK.values()),
            "skips": [[STOPPED_WORK.get(k, k), v] for k, v in skips(db, now).items()],
            "models": model_map(db)}


def _field(db, name, spec):
    return [spec[0], spec[2], spec[3], _amount(db, name, spec)]


def _numbers(value):
    if isinstance(value, (list, tuple)):
        parts = [str(v) for v in value]
    else:
        parts = re.split(r"[\s,，、／/]+", str(value or "").strip())
    return [p for p in parts if p != ""]


def panel_act(target, op, value, now=None):
    """面板動作（op 已去掉 spend_ 前綴）。回傳一句話；改完下次讀狀態就照新設定重算。"""
    db = _db(target)
    if db is None:
        return "讀不到資料庫，現在不能改。"
    fields = {**{f"cap_{acct}": spec for acct, spec in CAPS.items()}, "cap_claude_sonnet": SONNET_CAP, "warn_claude_sonnet": SONNET_WARN}
    if op in fields:
        label, _default, lo, hi = fields[op]
        try:
            number = float(str(value).strip())
        except ValueError:
            return f"{label}要是數字（{lo}～{hi}）。"
        if not math.isfinite(number) or not lo <= number <= hi:
            return f"{label}要在 {lo}～{hi} 之間（0＝不設）。"
        _set(db, f"spend_{op}", f"{number:g}")
        return f"{label}改成 {number:g}。" if number else f"{label}：不設了。"
    if op == "warn":
        on = value is True or str(value).lower() in ("1", "true", "on")
        _set(db, "spend_warn", "1" if on else "0")
        return "快到上限時會提醒一次。" if on else "快到上限時不提醒了（到上限照樣停背景工作）。"
    if op == "release":
        acct = str(value or "")
        targets = list(ACCOUNTS) if acct in ("", "all") else [acct]
        if any(a not in ACCOUNTS for a in targets):
            return "不認得這個帳戶。"
        for a in targets:
            _set(db, f"spend_release:{month_key(now)}:{a}", "1")
        return f"這個月先放行了（{month_key(now)}），背景工作恢復；下個月自動回到上限。"
    if op == "unrelease":
        for a in ACCOUNTS:
            _del(db, f"spend_release:{month_key(now)}:{a}")
        return "取消放行：到上限就照樣停背景工作。"
    if op.startswith("price_"):
        key = op.removeprefix("price_")
        if isinstance(value, dict) and value.get("model"):
            key = str(value.get("model")).strip()[:120]
            value = [value.get(k, "") for k in PRICE_FIELDS]
        if not key:
            return "要有帳戶或模型名稱。"
        if str(value).strip() == "default":
            table = _raw_prices(db)
            table.pop(key, None)
            _set(db, "spend_prices", json.dumps(table, ensure_ascii=False))
            return "改回預設價錢了。" if key in DEFAULT_PRICES else f"{key} 的價錢清掉了，改用帳戶的價錢。"
        parts = _numbers(value)
        base = prices(db).get(key) or DEFAULT_PRICES.get(account(key) or "", DEFAULT_PRICES["claude"])
        if len(parts) == 3:
            parts += [base[3], base[4]]
        try:
            row = [float(p) for p in parts]
        except (TypeError, ValueError):
            return "價錢要是數字：輸入 快取 輸出［長輸入門檻 倍率］（美元／每百萬 tokens）。"
        if len(row) != len(PRICE_FIELDS) or not _finite(row) or any(
                not lo <= v <= hi for v, (lo, hi) in zip(row, PRICE_LIMITS)):
            return "價錢格式不對：輸入 快取 輸出 各 0～1000；長輸入門檻 0～10000000；倍率 1～100。"
        if key not in DEFAULT_PRICES and not account(key) and key not in model_map(db):
            return "這個模型認不出是哪個帳戶，先用「歸到帳戶」指定。"
        table = _raw_prices(db)
        table[key] = row
        _set(db, "spend_prices", json.dumps(table, ensure_ascii=False))
        return f"{PRICE_NAMES.get(key, key)} 的價錢存好了，本月花費已重算。"
    if op == "model":
        if not isinstance(value, dict) or not str(value.get("model") or "").strip():
            return "要有模型名稱。"
        model, acct = str(value["model"]).strip()[:120], str(value.get("account") or "")
        mapping = model_map(db)
        if acct in ACCOUNTS:
            mapping[model] = acct
        else:
            mapping.pop(model, None)
        _set(db, "spend_models", json.dumps(mapping, ensure_ascii=False))
        return f"{model} 算進 {ACCOUNT_LABELS[acct]} 了。" if acct in ACCOUNTS else f"{model} 改回未分類。"
    return "不認得這個動作。"


if __name__ == "__main__":  # 每月花費回報：python line_spend.py [資料庫路徑] [YYYY-MM]；資料庫唯讀開
    import sys
    _path = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "runtime" / "phone" / "line_archive.sqlite3")
    _when = datetime.datetime.strptime(sys.argv[2] + "-15", "%Y-%m-%d") if len(sys.argv) > 2 else None
    _ro = sqlite3.connect(Path(_path).resolve().as_uri() + "?mode=ro", uri=True)
    print(month_report(_ro, _when))

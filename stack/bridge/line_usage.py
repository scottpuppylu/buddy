"""用量的「用途」標籤。

聊天、心情、主動訊息這些呼叫自己會記用量；記憶整理、夜間日記、深查、語音校對、提醒解析這類
「家務」呼叫走 xl_quick.ask_json／ask_text，以前都沒記。這裡用 contextvar 標用途：
外層函式掛 @tagged("nightly")，裡面經 WebUI.call 打 /api/chat/completions 的回應就照這個用途記一筆。
自己會記用量的呼叫包在 untagged() 裡，同一次呼叫不會記兩次。這個模組不 import 專案其他模組，誰都能用。
"""
import contextlib
import contextvars
import functools
import json


_PURPOSE = contextvars.ContextVar("line_usage_purpose", default="")
# 同一個用途底下再分「哪個工作」（夜間的 episodes、consolidate、aliases…；DSH 回覆記 dsh）。
# 抄 Langfuse 的 trace／observation：purpose 是大類（決定上限、分組、每日帳本），task 是細項，另存一欄。
_TASK = contextvars.ContextVar("line_usage_task", default="")

# 設定頁顯示用的名稱；沒列到的用途照原字顯示
LABELS = {
    "chat": "聊天", "relay": "轉述電腦結果", "ack": "先回一句", "pick": "挑回覆", "gap": "晚回檢查", "recheck": "回完重寫", "tone": "改口氣",
    "mood": "心情", "self": "記得自己說的話", "mood+self": "心情＋自己說的話",
    "reachout": "主動訊息", "memory": "記憶整理", "nightly": "夜間整理",
    "research": "深度研究", "deep": "電腦深查", "voice": "語音校對", "remind": "提醒解析",
    "occasion": "節日祝賀", "persona": "人設調整",
    "ownlife_read": "她的生活：讀和記筆記", "ownlife_post": "她的生活：日常貼文", "ownlife_life": "她的生活：今天的細節",
    "ownlife_decide": "她的生活：決定接下來做什麼", "ownlife_idle": "她的生活：自己醒來（閒時會話）", "xl_mind_extract": "心裡掛著的事整理", "dsh": "電腦工作（DSH）",
    "pet": "桌寵冒泡泡", "pet_chat": "桌寵對話", "route": "判斷要不要用電腦",
    # 大腦的用途名；主腦失敗換 DeepSeek 備援記 ob-backup，花費照模型分到 DeepSeek 帳戶
    "ob-chat": "回覆", "ob-recall": "開口前想一想", "ob-sub": "子代理", "ob-est": "大腦（字數估算）", "ob-deep": "深查", "ob-backup": "備援（DeepSeek）",
    "search": "上網搜尋",
    "": "未標用途",
}


def current():
    return _PURPOSE.get()


@contextlib.contextmanager
def purpose(name):
    token = _PURPOSE.set(str(name or ""))
    try:
        yield
    finally:
        _PURPOSE.reset(token)


def current_task():
    return _TASK.get()


@contextlib.contextmanager
def task(name):
    """標記細項工作（例如 ask_json 的 task="episodes"）；空字串就沿用外層的。"""
    if not name:
        yield
        return
    token = _TASK.set(str(name))
    try:
        yield
    finally:
        _TASK.reset(token)


def dsh_usage(usage):
    """DSH /task 回的 usage（input／output／cache_read／cache_write，input 不含快取）轉成 record_usage 吃的格式。
    沒有數字就 None。estimated＝DSH 自己用字數估的（provider 沒回 usage）。"""
    if not isinstance(usage, dict):
        return None
    fresh = _count(usage.get("input")) or 0
    read = _count(usage.get("cache_read")) or 0
    write = _count(usage.get("cache_write")) or 0
    out = _count(usage.get("output")) or 0
    if not (fresh or read or write or out):
        return None
    out_usage = {"prompt_tokens": fresh + read + write, "completion_tokens": out,
                 "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
                 "estimated": bool(usage.get("estimated"))}
    steps = dsh_steps(usage.get("per_step"), (fresh, read, write, out))
    if steps:
        out_usage["per_step"] = steps
    return out_usage


def dsh_steps(raw, totals=None):
    """DSH usage.per_step（每一次 API 呼叫的 [input, cache_read, cache_write, output]，input 不含快取）
    轉成帳本存的 [輸入（含快取）, 快取命中, 快取寫入, 輸出]；用一小時快取的多第五個數字（寫入裡有多少是一小時的），原樣帶著。格式不對、或加起來和整輪總數對不上就回 []（帳本退回整輪算法）。"""
    if not isinstance(raw, list) or not raw:
        return []
    rows = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) not in (4, 5):
            return []
        nums = [_count(value) for value in item]
        if any(value is None or value < 0 for value in nums):
            return []
        fresh, read, write, out = nums[:4]
        rows.append([fresh + read + write, read, write, out, *nums[4:]])
    if totals is not None:
        sums = (sum(r[0] - r[1] - r[2] for r in rows), sum(r[1] for r in rows), sum(r[2] for r in rows),
                sum(r[3] for r in rows))
        if tuple(sums) != tuple(totals):
            return []
    return rows


def untagged():
    """呼叫端自己會記用量：裡面的呼叫不要再由 WebUI.call 記一次。"""
    return purpose("")


def tagged(name):
    """裝飾 async 函式：函式裡經 WebUI.call 的模型呼叫都記成這個用途。"""
    def wrap(fn):
        @functools.wraps(fn)
        async def run(*args, **kwargs):
            with purpose(name):
                return await fn(*args, **kwargs)
        return run
    return wrap


# ---- 夜間 LLM 上限 ------------------------------------------
# 一次夜間流程掛一份 NightBudget。
# 家務呼叫的總入口 xl_quick.ask_json／ask_text 送出前先問 check()：超過次數或 tokens 上限、
# 或不在補跑時段，就丟 NightSkip、不送出；送出後用 charge() 記這次的次數和 tokens。
# 沒掛 NightBudget（白天聊天、記憶整理）時 check／charge 什麼都不做。
_NIGHT = contextvars.ContextVar("line_usage_night", default=None)
_STEP = contextvars.ContextVar("line_usage_night_step", default="")


class NightSkip(Exception):
    """夜間 LLM 呼叫被擋下：reason 是 "budget"（超過上限）、"window"（不在補跑時段）或
    "spend_cap"（這個月花費到上限，line_spend）。不算失敗。"""

    def __init__(self, reason, step=""):
        super().__init__(reason)
        self.reason = reason
        self.step = step


class NightBudget:
    def __init__(self, calls, tokens, window_open=True, label=""):
        self.limit_calls = max(0, int(calls))
        self.limit_tokens = max(0, int(tokens))
        self.window_open = bool(window_open)
        self.label = label
        self.calls = 0
        self.tokens = 0
        self.estimated = 0  # 回應沒帶 usage、改用字數估的次數
        self.skipped = {}   # 步驟名稱 → "budget"／"window"（整份上限的合計）
        self.events = []    # 每次擋下的 (步驟, 原因)
        self.spend_gate = None  # gate(模型) 回 True＝這個月花費到上限（line_spend.night_gate）

    def blocked(self, model=None, estimate=0):
        """estimate＝這次呼叫預估會用的 tokens。只看「已經用了多少」的話，
        快到上限時還會放行一次大的，送出後才記帳就超過了；所以送出前先算「已用＋這次預估」，會超過就不送。"""
        if self.spend_gate is not None:
            try:
                if self.spend_gate(model):
                    return "spend_cap"
            except Exception:  # noqa: BLE001 - 算花費出錯不擋夜間整理
                pass
        if not self.window_open:
            return "window"
        if self.calls >= self.limit_calls or self.tokens >= self.limit_tokens:
            return "budget"
        if estimate and self.tokens + max(0, int(estimate)) > self.limit_tokens:
            return "budget"
        return None

    def note(self, step, reason):
        if step:
            self.skipped.setdefault(step, reason)
            self.events.append((step, reason))

    def summary(self):
        return {"calls": self.calls, "tokens": self.tokens, "limit_calls": self.limit_calls,
                "limit_tokens": self.limit_tokens, "estimated": self.estimated,
                "window": "open" if self.window_open else "closed", "skipped": dict(self.skipped)}


def night():
    """目前掛著的 NightBudget；沒有就 None。"""
    return _NIGHT.get()


@contextlib.contextmanager
def night_budget(calls, tokens, window_open=True, label=""):
    """掛一份夜間上限；外層已經掛了就沿用外層那份。"""
    outer = _NIGHT.get()
    if outer is not None:
        yield outer
        return
    meter = NightBudget(calls, tokens, window_open, label)
    token = _NIGHT.set(meter)
    try:
        yield meter
    finally:
        _NIGHT.reset(token)


night_meter = night


@contextlib.contextmanager
def night_step(name):
    """標記現在跑的是哪一個夜間步驟；被擋下時記在這個名字底下。"""
    token = _STEP.set(str(name or ""))
    try:
        yield
    finally:
        _STEP.reset(token)


def blocked(model=None, estimate=0):
    """目前會不會被擋："budget"／"window"／"spend_cap"／None（沒掛上限也是 None）。"""
    meter = _NIGHT.get()
    return meter.blocked(model, estimate) if meter is not None else None


def check(model=None, estimate=0):
    """送出 LLM 呼叫之前問：被擋就把目前步驟記下來、丟 NightSkip。model＝這次要叫的模型（算花費上限用）；
    estimate＝這次預估的 tokens（estimate_call），已用＋預估超過每晚上限也擋。"""
    meter = _NIGHT.get()
    if meter is None:
        return
    reason = meter.blocked(model, estimate)
    if reason:
        step = _STEP.get()
        meter.note(step, reason)
        raise NightSkip(reason, step)


def _count(value):
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def charge(usage, sent_chars=0, reply_chars=0):
    """記一次夜間 LLM 呼叫：有 usage 就用（輸入＋輸出）；沒有就用字數估（中文約一字一 token，偏保守）。"""
    meter = _NIGHT.get()
    if meter is None:
        return
    meter.calls += 1
    used = 0
    if isinstance(usage, dict):
        prompt = _count(usage.get("prompt_tokens"))
        prompt = prompt if prompt is not None else _count(usage.get("input_tokens"))
        completion = _count(usage.get("completion_tokens"))
        completion = completion if completion is not None else _count(usage.get("output_tokens"))
        used = (prompt or 0) + (completion or 0)
    if used <= 0:
        used = int(sent_chars or 0) + int(reply_chars or 0)
        meter.estimated += 1
    meter.tokens += max(0, used)


LLM_PATH = "/api/chat/completions"
OUTPUT_GUESS = 1000  # 請求沒寫 max_tokens 時，輸出先估這麼多


def estimate_call(body):
    """送出前估這次呼叫的 tokens：輸入用字數估（中日韓字一字算一個、其他字三個算一個，偏保守），
    輸出用請求的 max_tokens（回覆最多就這麼長）；沒寫就估 OUTPUT_GUESS。"""
    if not isinstance(body, dict):
        return 0
    text = "".join(str(m.get("content") or "") for m in body.get("messages") or [] if isinstance(m, dict))
    wide = sum(1 for ch in text if ord(ch) >= 0x2E80)
    prompt = wide + -(-(len(text) - wide) // 3)
    out = _count(body.get("max_tokens"))
    return prompt + (out if out is not None and out > 0 else OUTPUT_GUESS)


class Metered:
    """夜間流程拿到的 webui 外面包一層：每次 POST /api/chat/completions 先 check() 再送，回來 charge()。
    其他屬性和呼叫原樣轉給裡面那個。"""

    def __init__(self, inner):
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_inner"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_inner"), name, value)

    async def call(self, method, path, **kwargs):
        inner = object.__getattribute__(self, "_inner")
        if not (method == "POST" and path == LLM_PATH):
            return await inner.call(method, path, **kwargs)
        body = kwargs.get("json") if isinstance(kwargs.get("json"), dict) else {}
        check(body.get("model"), estimate_call(body))
        result = await inner.call(method, path, **kwargs)
        charge_reply(body, result)
        return result


def charge_reply(body, result):
    """一次 completions 回來之後記夜間額度（Metered.call 和 xl_quick 直連共用）。"""
    body = body if isinstance(body, dict) else {}
    sent = sum(len(str(m.get("content") or "")) for m in body.get("messages") or [] if isinstance(m, dict))
    reply, usage = 0, None
    if isinstance(result, dict):
        usage = result.get("usage")
        try:
            reply = len(str(result["choices"][0]["message"].get("content") or ""))
        except (KeyError, IndexError, TypeError, AttributeError):
            reply = 0
    charge(usage, sent, reply)


def metered(webui):
    """包一層 Metered；已經包過就不再包。"""
    if webui is None or isinstance(webui, Metered):
        return webui
    return Metered(webui)


def steps_text(usage):
    """用量表 steps 欄要存的字串（每步明細 JSON）；沒有就空字串。"""
    steps = usage.get("per_step") if isinstance(usage, dict) else None
    if not isinstance(steps, list) or not steps:
        return ""
    try:
        return json.dumps(steps, separators=(",", ":"))
    except (TypeError, ValueError):
        return ""


USAGE_INSERTS = (  # 新到舊：欄位沒補上（唯讀舊庫）就少記幾欄，帳照記
    ("ts, model, prompt, cached, completion, purpose, cached_known, cache_write, task, steps", 10),
    ("ts, model, prompt, cached, completion, purpose, cached_known, cache_write, task", 9),
    ("ts, model, prompt, cached, completion, purpose, cached_known, cache_write", 8),
    ("ts, model, prompt, cached, completion, purpose, cached_known", 7),
)


def schema_error(exc):
    """只有「欄位不存在」才值得換少一點欄位重試；database is locked／busy 不是欄位問題。"""
    text = str(exc).lower()
    return "no such column" in text or "no column named" in text


def busy_error(exc):
    """鎖住／忙碌（另一個連線正在寫）：等一下再寫就好，不是資料問題。"""
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def insert_usage(db, values):
    """values＝10 欄（ts, model, prompt, cached, completion, purpose, cached_known, cache_write, task, steps）。
    欄位不存在就往舊格式退；鎖住或其他錯誤原樣丟出（由呼叫端決定要不要排隊補寫）。"""
    last = None
    for columns, count in USAGE_INSERTS:
        try:
            db.execute(f"INSERT INTO usage ({columns}) VALUES ({', '.join('?' * count)})", tuple(values[:count]))
            return
        except Exception as exc:  # noqa: BLE001 - 只吞「欄位不存在」，其餘原樣丟出
            if not schema_error(exc):
                raise
            last = exc
    raise last

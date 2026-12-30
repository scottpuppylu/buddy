"""模型呼叫的錯誤分類＋重試節奏：dsh_service、xl_quick、xl_guard 共用這一份。

為什麼：以前分類全靠在錯誤文字裡找數字（\\b500\\b），回覆內容剛好有「500」就被當成伺服器錯；529／overloaded 一次就換
DeepSeek，其實等一下再送就好了。

做法（抄 Anthropic Python SDK 的重試規則，https://github.com/anthropics/anthropic-sdk-python
src/anthropic/_base_client.py `_should_retry`／`_calculate_retry_timeout`，Apache-2.0；tenacity 的 wait_random_exponential
概念，https://github.com/jd/tenacity ，Apache-2.0；都沒有安裝，只照抄規則）：
- 先看狀態碼和 error.type（結構化的），最後才用文字找關鍵字；文字裡只認「HTTP 529」「status 500」「Error code: 429」
  這種明寫的狀態碼，不認句子裡隨便出現的數字。
- 可以重試的：408、409、429、5xx、529／overloaded_error、rate_limit_error、api_error。最多重試 2 次（SDK 預設
  max_retries=2）；有 retry-after（秒或 retry-after-ms）就照它（超過 60 秒不照，同 SDK），沒有就 0.5 秒起跳、
  每次加倍、上限 8 秒、乘上 0.75～1 的抖動。
- 提示太長（prompt is too long）不是重試同一份，是截短再送一次（呼叫端用 truncate_text）。

重試完還是失敗才照原本的規則換備援。
這支只用標準函式庫、沒有副作用（dsh_service 在另一個行程也 import 得到）。
"""
from __future__ import annotations

import json
import random
import re

# 備援（DeepSeek）的模型，和它看不看得到圖：dsh_service（送什麼給它）和 host（要不要跟她說這張圖現在看不到）看同一個。
# 型號照官方價目頁 https://api-docs.deepseek.com/quick_start/pricing 。用真金鑰、自己畫的兩張圖試過，形狀、顏色、數量都對。
BACKUP_MODEL = "deepseek-flash"
BACKUP_SEES_IMAGES = True

MAX_RETRIES = 2
INITIAL_DELAY = 0.5
MAX_DELAY = 8.0
MAX_RETRY_AFTER = 60.0

# error.type（Anthropic／OpenAI 相容的錯誤本體）→ 分類
TYPE_CLASS = {
    "overloaded_error": "server", "api_error": "server", "server_error": "server",
    "rate_limit_error": "rate_limit", "rate_limit_exceeded": "rate_limit",
    "billing_error": "billing", "insufficient_quota": "quota",
    "authentication_error": "auth", "permission_error": "auth", "invalid_api_key": "auth",
    "timeout_error": "timeout",
    "invalid_request_error": "invalid", "not_found_error": "invalid", "request_too_large": "too_long",
    "context_length_exceeded": "too_long",
    # DSH runtime 自己的代碼（turn/end 的 error.code；清單見 dsh-llm-fallbacks docs/configuration.md）
    "auth": "auth", "invalid_credential": "auth", "missing_credential": "nokey", "no_credential_store": "nokey",
    "quota": "quota", "rate_limit": "rate_limit", "timeout": "timeout", "transport": "network",
    "invalid_request": "invalid", "context_window_exceeded": "too_long",
}
# 包了一層、沒說原因的代碼（DSH 的 llm-pi-ai 轉接層）：原因在訊息裡；訊息也看不出來就當伺服器錯
WRAPPER_CODE = "pi_ai_error"


def status_class(status):
    try:
        status = int(status)
    except (TypeError, ValueError):
        return ""
    if status == 402:
        return "billing"
    if status == 429:
        return "rate_limit"
    if status == 408:
        return "timeout"
    if status in (401, 403):
        return "auth"
    if status == 413:
        return "too_long"
    if status in (400, 404, 422):
        return "invalid"
    if status == 529 or 500 <= status <= 599:
        return "server"
    return ""


# 最後才用的關鍵字（不含任何裸數字）
_KEYWORDS = tuple((name, re.compile(pattern, re.I)) for name, pattern in (
    # DSH 引擎自己重試 6 次還是一個字都沒有：model "…" returned a completed response with no content
    ("empty", r"returned a completed response with no content"),
    ("too_long", r"prompt is too long|context.?length|maximum context|too many tokens|request_too_large"),
    ("quota", r"spend.?limit|usage limit|quota"),
    ("billing", r"billing_error|credit balance|insufficient[ _](credit|balance|funds)|payment required"),
    ("rate_limit", r"rate.?limit|too many requests"),
    ("server", r"overloaded|api_error|internal server error|bad gateway|service unavailable|gateway time"),
    ("timeout", r"time.?out|timed out|deadline"),
    ("network", r"econnrefused|econnreset|enotfound|eai_again|fetch failed|socket hang up|network|connection error"),
    ("auth", r"authentication_error|permission_error|invalid x-api-key|unauthorized|forbidden"),
    ("invalid", r"invalid_request_error|not_found_error"),
))
# 文字裡明寫的狀態碼：「HTTP 529」「status 500」「status_code=429」「Error code: 529」「code 503」，
# 或開頭就是狀態碼再接英文字（「529 overloaded_error」「402 Payment Required」）。「回覆裡有 500 元」不算。
_STATUS_TEXT = re.compile(r"(?i)(?:\bhttp(?:/\d(?:\.\d)?)?|\bstatus(?:[ _]?code)?|\berror[ _]code|\bcode)\s*[:=]?\s*"
                          r"\"?(?P<a>[1-5]\d\d)\b|^\s*(?P<b>[1-5]\d\d)\s+(?=[A-Za-z_])")
_TYPE_TEXT = re.compile(r"\"type\"\s*:\s*\"(?P<t>[a-z_]+_error|[a-z_]+_exceeded|insufficient_quota|invalid_api_key)\"")
_RETRY_AFTER_TEXT = re.compile(r"(?i)retry[-_ ]after(?P<ms>[-_]ms)?\"?\s*[:=]\s*\"?(?P<v>\d+(?:\.\d+)?)")


def _fields(error):
    """從 dict／例外／文字拿出 (狀態碼, error.type, 文字)。"""
    status, etype, text = None, "", ""
    if isinstance(error, BaseException):
        response = getattr(error, "response", None)
        status = getattr(error, "status_code", None) or getattr(error, "status", None) \
            or getattr(response, "status_code", None)
        etype = getattr(error, "type", "") if isinstance(getattr(error, "type", ""), str) else ""
        body = getattr(error, "body", None)
        if isinstance(body, dict):
            inner = body.get("error") if isinstance(body.get("error"), dict) else body
            etype = etype or str(inner.get("type") or "")
        text = f"{type(error).__name__}: {error}"
        if response is not None:
            try:  # httpx：錯誤本體（{"type":"error","error":{"type":"overloaded_error"}}）在 response.text
                body_text = str(response.text)[:2000]
            except Exception:  # noqa: BLE001 - 讀不到本體就只用例外文字
                body_text = ""
            parsed = parse_json_error(body_text)
            if isinstance(parsed, dict) and not etype:
                inner = parsed.get("error") if isinstance(parsed.get("error"), dict) else parsed
                etype = str(inner.get("type") or inner.get("code") or "")
                text += " " + str(inner.get("message") or "")
            elif body_text:
                text += " " + body_text
    elif isinstance(error, dict):
        inner = error.get("error") if isinstance(error.get("error"), dict) else error
        status = error.get("status") or error.get("status_code") or error.get("statusCode") \
            or inner.get("status") or inner.get("status_code")
        code = inner.get("code") if inner.get("code") is not None else error.get("code")
        if status is None and isinstance(code, int):
            status = code
        if status is None and isinstance(code, str) and code.isdigit() and len(code) == 3:
            status = int(code)
        etype = str(inner.get("type") or (code if isinstance(code, str) and not code.isdigit() else "") or "")
        text = str(inner.get("message") or error.get("message") or "")
    else:
        text = str(error or "")
    return status, etype, text


def classify_error(error, *, status=None, etype=None) -> str:
    """錯誤 → 分類（billing／quota／rate_limit／server／timeout／network／auth／nokey／invalid／too_long／other）。
    只分類、不切換：要不要換備援是呼叫端的事。順序：狀態碼 → error.type → 文字裡明寫的狀態碼／type → 關鍵字。
    status 是 2xx（請求本身成功、只是內容怪）就不看文字裡的數字。"""
    got_status, got_type, text = _fields(error)
    status = status if status is not None else got_status
    etype = (etype or got_type or "").strip().lower()
    message = text or ""
    kind = _classify(status, etype, message)
    wrapped = etype == WRAPPER_CODE or WRAPPER_CODE in message.lower()
    return "server" if kind == "other" and wrapped else kind


def _classify(status, etype, message) -> str:
    if etype in TYPE_CLASS:
        return _refine(TYPE_CLASS[etype], message)
    kind = status_class(status)
    if kind:
        return _refine(kind, message)
    ok_status = isinstance(status, int) and 200 <= status < 300
    if not message.strip():
        return "other"
    match = _TYPE_TEXT.search(message)
    if match and match.group("t") in TYPE_CLASS:
        return _refine(TYPE_CLASS[match.group("t")], message)
    if not ok_status:
        match = _STATUS_TEXT.search(message)
        if match:
            kind = status_class(match.group("a") or match.group("b"))
            if kind:
                return _refine(kind, message)
    for name, pattern in _KEYWORDS:
        if pattern.search(message):
            return name
    return "other"


_REFINE = ("too_long", "quota", "billing")


def _refine(kind, message):
    """Anthropic 的額度用完、餘額不足、提示太長都是 400 invalid_request_error，要再看訊息才分得出來。"""
    if kind != "invalid" or not message:
        return kind
    for name, pattern in _KEYWORDS:
        if name in _REFINE and pattern.search(message):
            return name
    return kind


RETRY_CLASSES = frozenset({"rate_limit", "server"})


def retryable(error, *, status=None, etype=None) -> bool:
    """同 SDK _should_retry：408／409／429／5xx（含 529 overloaded）可以重送；其他（帳單、權限、格式）重送也一樣。"""
    got_status, _type, _text = _fields(error)
    status = status if status is not None else got_status
    try:
        if int(status) in (408, 409):
            return True
    except (TypeError, ValueError):
        pass
    return classify_error(error, status=status, etype=etype) in RETRY_CLASSES


def retry_after(error=None, headers=None):
    """伺服器說要等多久（秒）；沒說、說了奇怪的值、或超過 60 秒（SDK 規則：太久就不照）回 None。"""
    values = []
    if headers is not None:
        try:
            ms = headers.get("retry-after-ms")
            if ms is not None:
                values.append(float(ms) / 1000)
            sec = headers.get("retry-after")
            if sec is not None:
                values.append(float(sec))
        except (TypeError, ValueError, AttributeError):
            pass
    if not values and error is not None:
        if isinstance(error, dict):
            for key in ("retry_after", "retryAfter"):
                if isinstance(error.get(key), (int, float)):
                    values.append(float(error[key]))
        elif getattr(error, "retry_after", None) is not None:
            try:
                values.append(float(error.retry_after))
            except (TypeError, ValueError):
                pass
        if not values:
            match = _RETRY_AFTER_TEXT.search(_fields(error)[2] if not isinstance(error, str) else error)
            if match:
                value = float(match.group("v"))
                values.append(value / 1000 if match.group("ms") else value)
    for value in values:
        if 0 <= value <= MAX_RETRY_AFTER:
            return value
    return None


def backoff(attempt, *, after=None, rand=random.random):
    """第 attempt 次重試（0 起算）前要等幾秒：有 retry-after 照它；沒有就 0.5×2^n，上限 8 秒，乘 0.75～1 抖動。"""
    if after is not None:
        return float(after)
    delay = min(INITIAL_DELAY * (2 ** attempt), MAX_DELAY)
    return delay * (1 - 0.25 * rand())


# ---- 提示太長：截短再送一次 ----
CUT_NOTE = "\n…（中間太長，先省略）…\n"
_TOKEN_NUMBERS = re.compile(r"(?P<have>\d[\d,]*)\s*tokens?\s*>\s*(?P<max>\d[\d,]*)")


def shrink_ratio(error, default=0.6):
    """錯誤訊息有「215000 tokens > 200000 maximum」就照比例（再留 10% 空間），沒有就用 default。"""
    text = _fields(error)[2] if not isinstance(error, str) else error
    match = _TOKEN_NUMBERS.search(text or "")
    if match:
        try:
            have = int(match.group("have").replace(",", ""))
            limit = int(match.group("max").replace(",", ""))
            if have > 0 and limit > 0:
                return max(0.2, min(0.9, limit / have * 0.9))
        except ValueError:
            pass
    return default


def truncate_text(text, ratio):
    """留前 1/3、後 2/3（最近的內容比較重要），中間換成一行說明。"""
    text = str(text or "")
    keep = int(len(text) * ratio)
    if keep >= len(text) or keep <= len(CUT_NOTE):
        return text
    head = keep // 3
    tail = keep - head
    return text[:head] + CUT_NOTE + text[-tail:]


def truncate_messages(messages, ratio):
    """OpenAI 格式的 messages：最長的那段文字截短（system 不動；圖片不動）。回新的 list，原本的不改。"""
    best, where = -1, None
    for index, message in enumerate(messages or []):
        if not isinstance(message, dict) or message.get("role") == "system":
            continue
        content = message.get("content")
        if isinstance(content, str) and len(content) > best:
            best, where = len(content), (index, None)
        elif isinstance(content, list):
            for part_index, part in enumerate(content):
                value = part.get("text") if isinstance(part, dict) else None
                if isinstance(value, str) and len(value) > best:
                    best, where = len(value), (index, part_index)
    if where is None:
        return list(messages or [])
    out = [dict(m) if isinstance(m, dict) else m for m in messages]
    index, part_index = where
    if part_index is None:
        out[index]["content"] = truncate_text(out[index]["content"], ratio)
    else:
        parts = [dict(p) if isinstance(p, dict) else p for p in out[index]["content"]]
        parts[part_index]["text"] = truncate_text(parts[part_index]["text"], ratio)
        out[index]["content"] = parts
    return out


def short(error) -> str:
    """給 log 的短說明（不含內容）：分類＋狀態碼。"""
    status, etype, _text = _fields(error)
    return f"{classify_error(error)} status={status or '-'} type={etype or '-'}"


def parse_json_error(text):
    """回覆本體是 JSON 錯誤時拿出 dict（給 classify_error）；不是就回原文。"""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return text
    return data if isinstance(data, dict) else text

"""bridge 自己的模型快捷呼叫（取代 line_memory._complete／_quick_once／ask_*，和心跳、主動找你、
她自己的生活直接打 Open WebUI /api/chat/completions 的那幾處）。

為什麼：以前所有背景整理、即時輔助判斷、心跳、主動訊息都借 Open WebUI 當模型閘道；Open WebUI 一停，20 多個功能一起停。現在直接打供應商：
- claude-*：Anthropic 原生 Messages API（https://api.anthropic.com/v1/messages）。請求／回覆的轉換照抄 haiku_effort_pipe.py
  （以前在 Open WebUI 裡用的，沒有放進這個專案）：system 分出來、圖片轉 image block、1 小時／5 分鐘快取、
  effort。回覆轉回 OpenAI 格式（choices／usage），呼叫端一行都不用改。
- deepseek-*：DeepSeek 官方 OpenAI 相容端點（https://api.deepseek.com/v1/chat/completions）。Open WebUI 以前做的事
  （params.custom_params 攤平到最上層）這裡做。

- 沒有掛直連客戶端的物件（測試的假 webui）照舊走 owner.call，用量、上限的規則不變。

金鑰：Line.ps1 'Run' 從 line.clixml 讀 AnthropicKey／DeepSeekKey 放進 bridge 行程的環境變數
XL_QUICK_ANTHROPIC_KEY／XL_QUICK_DEEPSEEK_KEY；這個模組 import 時就把它們從 os.environ 拿掉（跟 dsh_service 一樣），
只放在 Direct 物件裡、只放進 header，不記 log、不回傳。

記帳介面不變（line_usage）：tagged 用途照記（規則同以前的 WebUI._tagged_usage）、Metered（夜間上限）照 check／charge；
白天的花費閘門（line_spend.day_gate）照舊由呼叫端自己做。

抄誰：本專案 haiku_effort_pipe.py（Anthropic 原生轉換）、本檔原本在 line_memory 的模型選擇／備案邏輯（原樣搬過來）、
httpx 官方 AsyncClient／MockTransport（https://www.python-httpx.org/advanced/transports/）。
LiteLLM router（https://github.com/BerriAI/litellm）、openai-python（https://github.com/openai/openai-python）、
anthropic-sdk-python（https://github.com/anthropics/anthropic-sdk-python）評估後不引入。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time

import httpx

import line_spend
import line_usage
import ob_brain
import xl_errors

LOG = logging.getLogger("buddy.xl-quick")

LLM_PATH = line_usage.LLM_PATH
COMPACT_SECONDS = 150

# ---------- 模型選擇：一律用她現在的模型（ob_brain，設定頁選的那一個） ----------

BACKUP = "deepseek-flash"  # 她的模型呼叫失敗時換這個；她的模型本來就是 DeepSeek 時換 Haiku
DEEPSEEK_JSON = {"deepseek-flash", "deepseek-v4-pro"}
QUICK_SECONDS = 10  # 沒給時限時的預設
QUICK_BACKUP_LEFT = 2.0  # 主要模型失敗後剩不到這麼多秒就不換備案（不把呼叫端的時限拖長）
THINK_FLOOR = 4000  # Claude 會先想：想的也算在 max_tokens 裡，至少留這麼多，不然想完就沒字可回
# 一次比一長串記憶（找矛盾、找不同叫法）：答案只有幾百 token，其餘都是在想，條數越多想越久。只是上限，沒用到不收錢。
THINK_LONG = 16000
# 關不掉思考的模型（送 disabled 回 400；想少一點用 effort low）：Sonnet 5.6、Opus，見
# https://platform.claude.com/docs/en/build-with-claude/effort
_ALWAYS_THINKS = {"claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-6"}
_clock = time.monotonic  # 測試換掉這個（不動全域的 time.monotonic，asyncio 自己也在用）


def least_thinking(model):
    """這個模型「盡量不想」要送的 params；不認得的模型回 {}。"""
    model = canonical(model)
    if model in _ALWAYS_THINKS:
        return {"reasoning_effort": "low"}
    if model in DEEPSEEK_JSON or model.startswith("claude-"):
        return {"custom_params": {"thinking": {"type": "disabled"}}}
    return {}


def full_thinking(model):
    """要她好好想的短呼叫（聊完回頭看那一次）：照設定頁選的思考程度，DeepSeek 打開思考。"""
    model = canonical(model)
    if model in DEEPSEEK_JSON:
        return {"custom_params": {"thinking": {"type": "enabled"}}}
    chosen, effort = ob_brain.effective()
    return {"reasoning_effort": effort if model == chosen and effort in EFFORTS else "high"} if model.startswith("claude-") else {}


def her_thinking(owner, model):
    """她的模型就照設定頁選的思考程度；DeepSeek 只有關掉思考才穩定回 JSON。"""
    if canonical(model) in DEEPSEEK_JSON:
        return least_thinking(model)
    if _own_model(owner) or not canonical(model).startswith("claude-"):
        return {}
    chosen, effort = ob_brain.effective()
    return {"reasoning_effort": effort} if canonical(model) == chosen and effort in EFFORTS else {}


def answer_room(model, max_tokens):
    return max(max_tokens, THINK_FLOOR) if canonical(model).startswith("claude-") else max_tokens


# 錯誤分類：狀態碼、error.type 先看，文字關鍵字最後。和 dsh_service 共用 xl_errors 一份（不再各抄一份）。
classify_error = xl_errors.classify_error


def _own_model(owner):
    return bool(getattr(owner, "own_model", False))


SEARCH_MODEL = "claude-haiku-5-5"  # 代送 Claude 官方搜尋用的（claude_search）：只送關鍵字、挑引文，想和判斷是她自己的事，跟設定頁選的大腦無關


def housekeeping_model(owner, model, cheap=False, task=None):
    """cheap=True（記憶抽取、整併、小卡這類背景整理）：她現在的模型。其他照呼叫端給的，沒給也是她現在的模型。
"""
    if _own_model(owner):
        return getattr(owner, "model", None) or model
    return ob_brain.model() if cheap or not model else model


def housekeeping_backup(owner, model):
    """模型呼叫失敗時改用哪個。"""
    if _own_model(owner):
        return None
    return ob_brain.DEFAULT[0] if canonical(model) == BACKUP else BACKUP


class ReplyError(Exception):
    """模型這一輪沒有回答（HTTP 200 但只有 error、沒有 choices）。"""


class QuickError(httpx.HTTPError):
    """直連送不出去（沒有金鑰、認不得的模型）：算 HTTP 錯誤，呼叫端原本的備案／except 照樣接得住。"""


def _failure(exc):
    """呼叫失敗 → (錯誤種類, 短說明)。"""
    if isinstance(exc, httpx.HTTPStatusError):
        text = f"HTTP {exc.response.status_code} {exc.response.text[:500]}"
    elif isinstance(exc, httpx.TimeoutException):
        text = f"timeout {type(exc).__name__}"
    elif isinstance(exc, httpx.TransportError):
        text = f"network {type(exc).__name__} {exc}"
    else:
        text = str(exc)
    kind = classify_error(exc) if isinstance(exc, httpx.HTTPStatusError) else classify_error(text)
    if kind == "other" and isinstance(exc, httpx.TimeoutException):
        kind = "timeout"
    return kind, re.sub(r"\s+", " ", text)[:160]


# ---------- 直連供應商 ----------

ANTHROPIC_URL = os.environ.get("XL_QUICK_ANTHROPIC_URL", "https://api.anthropic.com/v1").strip().rstrip("/")
DEEPSEEK_URL = os.environ.get("XL_QUICK_DEEPSEEK_URL", "https://api.deepseek.com/v1").strip().rstrip("/")
# 金鑰 import 時就從環境拿掉（子行程拿不到；log、/health 都看不到）
_KEYS = {"anthropic": os.environ.pop("XL_QUICK_ANTHROPIC_KEY", "").strip(),
         "deepseek": os.environ.pop("XL_QUICK_DEEPSEEK_KEY", "").strip()}
ANTHROPIC_VERSION = "2023-06-01"
EFFORT_PIPE = "buddy_haiku_effort"  # Open WebUI 裡那個 pipe 的 id；呼叫端的 body 還會帶它＋buddy_native_model（格式不變）
# Open WebUI 專用、供應商不收的欄位：直連時拿掉
OWUI_ONLY = ("chat_id", "id", "session_id", "features", "tool_ids", "files", "metadata", "variables",
             "background_tasks", "params", "buddy_native_model", "buddy_cache_ttl", "buddy_note_voice")
# 以下照抄已刪的 haiku_effort_pipe.py（同一份轉換，在 Open WebUI 裡跑了好幾週）
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
CLAUDE_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
CLAUDE_MEDIUM_DEFAULT = {"claude-opus-5-6"}
LONG_CACHE = {"type": "ephemeral", "ttl": "1h"}
SHORT_CACHE = {"type": "ephemeral"}
SYSTEM_HEAD = "【系統提示】"
INNER_HEAD = "（背景資料，我自己知道就好，不是他說的話）"


def canonical(model):
    """供應商自己的模型名字：設定裡可能還存著 Open WebUI 的 id（前面多一段，例如 anthropic.claude-haiku-5-5）。"""
    model = str(model or "")
    for prefix in ("anthropic.", "deepseek."):
        if model.startswith(prefix):
            return model[len(prefix):]
    return model


def provider_of(model):
    """模型 → 供應商；None＝這裡不會直連。別家也有 deepseek- 開頭的模型，DeepSeek 官方沒有，不送。"""
    model = canonical(model)
    if model.startswith("claude-"):
        return "anthropic"
    if model.startswith("deepseek-"):
        return "deepseek"
    return None


def _content_blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and part.get("text"):
            blocks.append({"type": "text", "text": part["text"]})
        elif part.get("type") == "image_url":
            url = (part.get("image_url") or {}).get("url") or ""
            if url.startswith("data:"):
                media, _, data = url[5:].partition(";base64,")
                source = {"type": "base64", "media_type": media, "data": data}
            else:
                source = {"type": "url", "url": url}
            blocks.append({"type": "image", "source": source})
    return blocks


def _mark_history(messages, cache):
    """同 haiku_effort_pipe.mark_history：最新那則他的話前面那則回覆掛快取點。"""
    newest = next((i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "user"), None)
    if newest is None:
        return
    for message in reversed(messages[:newest]):
        if message["role"] != "assistant":
            continue
        block = message["content"][-1]
        if block["type"] == "text":
            message["content"][-1] = {**block, "cache_control": cache}
        return


def _custom(body):
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    custom = params.get("custom_params") if isinstance(params.get("custom_params"), dict) else {}
    return params, custom


def native_model(body):
    """這一次真的要用的模型：pipe 名稱換成 buddy_native_model（沒有就她現在的模型）。"""
    _, custom = _custom(body)
    model = custom.get("buddy_native_model") or body.get("buddy_native_model") or body.get("model")
    if model == EFFORT_PIPE:
        model = ob_brain.model()
    return model


def anthropic_payload(body, model):
    """OpenAI 格式 → Anthropic Messages（照 haiku_effort_pipe.native_payload，沒有工具這段）。"""
    params, custom = _custom(body)
    voice = "inner" if (custom.get("buddy_note_voice") or body.get("buddy_note_voice")) == "inner" else "system"
    head = INNER_HEAD if voice == "inner" else SYSTEM_HEAD
    system, messages = [], []
    for item in body.get("messages") or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = _content_blocks(item.get("content"))
        if role in ("system", "developer"):
            text = [block for block in content if block["type"] == "text"]
            if not messages:
                system.extend(text)
                continue
            role, content = "user", [{"type": "text", "text": f"{head}\n{block['text']}"} for block in text]
        elif role != "assistant":
            role = "user"
        if not content:
            continue
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(content)
        else:
            messages.append({"role": role, "content": content})
    payload = {"model": model, "messages": messages,
               "max_tokens": body.get("max_completion_tokens") or body.get("max_tokens") or 16384}
    ttl = custom.get("buddy_cache_ttl") or body.get("buddy_cache_ttl")
    via_pipe = bool(custom.get("buddy_native_model")) or body.get("model") == EFFORT_PIPE
    # 快取照 pipe 的規則：走 pipe 的呼叫沒寫就是 1 小時、"off" 不掛；以前直接送原生模型的呼叫本來就沒快取，照舊不掛
    if ttl != "off" and (ttl in ("1h", "5m") or via_pipe):
        cache = SHORT_CACHE if ttl == "5m" else LONG_CACHE
        if system:
            system[-1] = {**system[-1], "cache_control": cache}
        if custom.get("buddy_cache_only") != "system":  # "system"：後面每次都不一樣，寫了下次也讀不到，寫入還比一般輸入貴
            _mark_history(messages, cache)
            payload["cache_control"] = {"type": "ephemeral"}
    if system:
        payload["system"] = system
    thinking = custom.get("thinking") or body.get("thinking")
    if isinstance(thinking, dict):
        payload["thinking"] = thinking
    effort = params.get("reasoning_effort") or body.get("reasoning_effort")
    if effort in EFFORTS:
        payload["output_config"] = {"effort": effort}
    for key in ("temperature", "top_p", "stop_sequences"):
        if key in body:
            payload[key] = body[key]
    return payload


def anthropic_reply(result):
    """Anthropic Messages 回覆 → OpenAI 格式（同 haiku_effort_pipe 非串流那段；思考區塊不給呼叫端）。"""
    text = "".join(block.get("text") or "" for block in result.get("content") or []
                   if isinstance(block, dict) and block.get("type") == "text")
    finish = {"tool_use": "tool_calls", "max_tokens": "length", "refusal": "content_filter"}.get(
        result.get("stop_reason"), "stop")
    usage = result.get("usage") or {}
    prompt = sum(usage.get(key) or 0 for key in ("input_tokens", "cache_read_input_tokens",
                                                   "cache_creation_input_tokens"))
    completion = usage.get("output_tokens") or 0
    usage = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion,
             "prompt_tokens_details": {"cached_tokens": usage.get("cache_read_input_tokens") or 0},
             "cache_read_input_tokens": usage.get("cache_read_input_tokens") or 0,
             "cache_creation_input_tokens": usage.get("cache_creation_input_tokens") or 0}
    return {"id": result.get("id"), "model": result.get("model"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": finish}],
            "usage": usage}


def openai_payload(body, model):
    """DeepSeek：Open WebUI 以前做的事——params（含 custom_params）攤平到最上層，拿掉 Open WebUI 專用欄位。"""
    params, custom = _custom(body)
    payload = {key: value for key, value in body.items() if key not in OWUI_ONLY}
    payload["model"] = model
    for key, value in params.items():
        if key != "custom_params":
            payload.setdefault(key, value)
    for key, value in custom.items():
        if not str(key).startswith("buddy_"):
            payload[key] = value
    payload["stream"] = False
    return payload


class Direct:
    """直連供應商的客戶端（bridge 開機時掛在 webui／Offline 上：owner.quick_client）。金鑰只在這個物件裡。"""

    def __init__(self, http, *, keys=None, anthropic_url=None, deepseek_url=None):
        self.http = http
        self._keys = dict(_KEYS if keys is None else keys)
        self.anthropic_url = (anthropic_url or ANTHROPIC_URL).rstrip("/")
        self.deepseek_url = (deepseek_url or DEEPSEEK_URL).rstrip("/")
        self._effort = {}
        self._warned = set()

    def __repr__(self):  # 不讓金鑰出現在任何 repr／log
        return f"<xl_quick.Direct providers={sorted(k for k, v in self._keys.items() if v)}>"

    def has(self, provider):
        return bool(self._keys.get(provider))

    def route(self, body):
        """(供應商, 模型)。認不得的模型（Open WebUI 專屬的 pipe、其他供應商）改用她現在的模型，記一行 log。"""
        model = canonical(native_model(body))
        provider = provider_of(model)
        if provider is None:
            if model not in self._warned:
                self._warned.add(model)
                LOG.warning("xl_quick: model %s has no direct route; using %s", str(model)[:60], ob_brain.model())
            model = ob_brain.model()
            provider = provider_of(model)
        return provider, model

    async def send(self, body, timeout, *, sleep=None):
        """送一次；供應商說忙（429／529／overloaded／5xx）或連線斷掉就等一下再送，最多 2 次（retry-after 照它，
        沒有就 0.5 秒起跳加倍、上限 8 秒、帶抖動；抄 Anthropic SDK 的規則），等不起（呼叫端的時限快到了）就不等；
        提示太長就把最長那段截短再送一次。都不行才丟出去，由呼叫端照原本的規則換備案。"""
        sleep = sleep or asyncio.sleep
        deadline = _clock() + timeout
        attempt, shrunk = 0, False
        while True:
            try:
                return await self._send_once(body, max(1.0, deadline - _clock()))
            except (httpx.HTTPStatusError, httpx.TransportError) as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                kind = classify_error(exc) if status else "network"
                if kind == "too_long" and not shrunk and isinstance(body.get("messages"), list):
                    ratio = xl_errors.shrink_ratio(exc)
                    body = {**body, "messages": xl_errors.truncate_messages(body["messages"], ratio)}
                    shrunk = True
                    LOG.warning("xl_quick: prompt too long; retrying once shortened to %.0f%%", ratio * 100)
                    continue
                again = kind == "network" or xl_errors.retryable(exc)
                if not again or attempt >= xl_errors.MAX_RETRIES:
                    raise
                headers = exc.response.headers if status else None
                delay = xl_errors.backoff(attempt, after=xl_errors.retry_after(exc, headers))
                if _clock() + delay + 1.0 > deadline:
                    raise
                attempt += 1
                LOG.warning("xl_quick: %s; retry %d/%d in %.1fs", xl_errors.short(exc) if status else kind,
                            attempt, xl_errors.MAX_RETRIES, delay)
                await sleep(delay)

    async def _send_once(self, body, timeout):
        provider, model = self.route(body)
        key = self._keys.get(provider)
        if not key:
            raise QuickError(f"no {provider} key for direct call (unauthorized 401)")
        if provider == "anthropic":
            response = await self.http.post(
                f"{self.anthropic_url}/messages", json=anthropic_payload(body, model), timeout=timeout,
                headers={"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION})
            response.raise_for_status()
            return model, anthropic_reply(response.json())
        response = await self.http.post(
            f"{self.deepseek_url}/chat/completions", json=openai_payload(body, model), timeout=timeout,
            headers={"Authorization": f"Bearer {key}"})
        response.raise_for_status()
        return model, response.json()

    async def native(self, body, timeout):
        """照 Anthropic 原生格式送一次、原樣拿回來（Claude 官方搜尋用：它的結果格式 send 的轉換裝不下）。不重試：呼叫端有備援。"""
        response = await self.http.post(
            f"{self.anthropic_url}/messages", json=body, timeout=timeout, headers=self._claude_headers())
        response.raise_for_status()
        return response.json()

    async def deepseek_search(self, body, timeout):
        """DeepSeek 搜尋 API 送一次、原樣拿回來（deepseek_search）。不重試。"""
        response = await self.http.post(f"{self.deepseek_url}/tools/search", json=body, timeout=timeout,
                                        headers={"Authorization": f"Bearer {self._keys['deepseek']}"})
        response.raise_for_status()
        return response.json()

    def _claude_headers(self):
        return {"x-api-key": self._keys["anthropic"], "anthropic-version": ANTHROPIC_VERSION}

    async def reasoning_options(self, model):
        """這個模型可以選哪些思考深度：Claude 直接問 Anthropic 支援哪些 effort（5 分鐘快取）；其他回空的。"""
        import xl_base  # noqa: PLC0415 - xl_base → line_memory → 這裡，放函式裡避免循環
        model = canonical(model)
        if provider_of(model) != "anthropic" or not self.has("anthropic"):
            return xl_base.ReasoningOptions()
        cached = self._effort.get(model)
        if cached and time.monotonic() < cached[0]:
            return cached[1]
        response = await self.http.get(
            f"{self.anthropic_url}/models/{model}", timeout=8,
            headers={"x-api-key": self._keys["anthropic"], "anthropic-version": ANTHROPIC_VERSION})
        response.raise_for_status()
        metadata = response.json()
        effort = (metadata.get("capabilities") or {}).get("effort") or {}
        levels = tuple(level for level in CLAUDE_EFFORT_LEVELS
                       if effort.get("supported") and (effort.get(level) or {}).get("supported"))
        default = "medium" if metadata.get("id") in CLAUDE_MEDIUM_DEFAULT else "high"
        options = xl_base.ReasoningOptions(levels, default if default in levels else None,
                                                request_model=EFFORT_PIPE, native_model=model)
        self._effort[model] = (time.monotonic() + 300, options)
        return options


def direct_of(owner):
    """這個 owner 掛的直連客戶端。"""
    if owner is None or _own_model(owner):
        return None
    client = getattr(owner, "quick_client", None)
    return client if isinstance(client, Direct) else None


def _record_tagged(owner, body, model, data):
    """同以前的 WebUI._tagged_usage：外層用 line_usage.tagged 標了用途才記（帶 chat_id 的不記）。"""
    purpose = line_usage.current()
    context = getattr(owner, "context", None)
    if not purpose or context is None or not isinstance(data, dict) or body.get("chat_id"):
        return
    try:
        task = line_usage.current_task()
        extra = {"task": task} if task else {}
        context.record_usage(model, data.get("usage"), purpose=purpose, **extra)
    except Exception as exc:  # noqa: BLE001 - 用量只是統計
        LOG.warning("tagged usage record failed (%s)", type(exc).__name__)


async def complete(owner, body, *, timeout=COMPACT_SECONDS):
    """送一次 completions（OpenAI 格式的 body），回 OpenAI 格式的 dict。
    有直連客戶端：直接打供應商（夜間 Metered 照 check／charge、tagged 用途照記）；沒有：owner.call。"""
    client = direct_of(owner)
    if client is None:
        return await owner.call("POST", LLM_PATH, json=body, timeout=timeout)
    metered = isinstance(owner, line_usage.Metered)
    if metered:
        line_usage.check(client.route(body)[1], line_usage.estimate_call(body))
    model, data = await client.send(body, timeout)
    if metered:
        line_usage.charge_reply(body, data)
    _record_tagged(owner, body, model, data)
    return data


async def reasoning_options(owner, model):
    """心跳、主動找你、她自己的生活選 effort 用：有直連問 Anthropic，沒有照舊問 owner（測試的假 webui）。"""
    client = direct_of(owner)
    if client is not None:
        return await client.reasoning_options(model)
    return await owner.reasoning_options(model)


# ---------- 三種呼叫（原樣從 line_memory 搬過來，送出改走 complete） ----------

def _json_body(owner, model, system, payload, max_tokens, own_effort=""):
    body = {
        "model": model, "stream": False, "max_tokens": answer_room(model, max_tokens),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    params = her_thinking(owner, model)
    if params:
        body["params"] = params
    if canonical(model) in DEEPSEEK_JSON:
        body["response_format"] = {"type": "json_object"}
    if own_effort:  # 那邊不收時轉送器會拿掉再送
        body["reasoning_effort"] = own_effort
    return body


async def _choice(owner, body, timeout=COMPACT_SECONDS):
    response = await complete(owner, body, timeout=timeout)
    try:
        return response["choices"][0]
    except (KeyError, IndexError, TypeError) as exc:
        error = response.get("error") if isinstance(response, dict) else None
        detail = error.get("message") if isinstance(error, dict) else error
        raise ReplyError(str(detail or "no choices in reply")[:500]) from exc


async def _housekeeping_choice(owner, model, system, payload, max_tokens, cheap, task=None, own_effort=""):
    """送一次；cheap=True 的背景整理呼叫失敗（額度、錯誤、逾時）就改用備案再送一次，log 記這一次換了。
    夜間上限、月花費上限擋下（line_usage.NightSkip）不算失敗：照現有規則停，不換備案。"""
    try:
        return await _choice(owner, _json_body(owner, model, system, payload, max_tokens, own_effort))
    except (httpx.HTTPError, ReplyError) as exc:
        backup = housekeeping_backup(owner, model) if cheap else None
        if not backup:
            raise
        kind, _detail = _failure(exc)
        LOG.warning("LINE housekeeping %s failed (%s, purpose=%s, task=%s); retrying on %s", model, kind,
                    line_usage.current() or "", task or "-", backup)
        try:
            return await _choice(owner, _json_body(owner, backup, system, payload, max_tokens))
        except (httpx.HTTPError, ReplyError) as again:
            LOG.warning("LINE housekeeping backup %s failed too (%s)", backup, _failure(again)[0])
            raise


async def _quick_once(owner, model, messages, max_tokens, timeout, think=least_thinking):
    params = think(model)
    room = answer_room(model, max_tokens) if "reasoning_effort" in params else max_tokens
    body = {"model": model, "stream": False, "max_tokens": room, "messages": messages}
    if params:
        body["params"] = params
    reply = await complete(owner, body, timeout=timeout)
    try:
        choice = reply["choices"][0]
        text = (choice.get("message") or {}).get("content")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        error = reply.get("error") if isinstance(reply, dict) else None
        detail = error.get("message") if isinstance(error, dict) else error
        raise ReplyError(str(detail or "no choices in reply")[:500]) from exc
    if not str(text or "").strip():
        raise ReplyError("empty reply")
    return reply, choice


def _record(owner, model, reply, purpose, task):
    context = getattr(owner, "context", None)
    if context is None:
        return
    try:
        try:
            context.record_usage(model, reply.get("usage"), purpose=purpose, task=task)
        except TypeError:  # 舊的假 context 沒有 task 參數
            context.record_usage(model, reply.get("usage"), purpose=purpose)
    except Exception:  # noqa: BLE001 - 用量只是統計
        pass


async def ask_quick(owner, task, messages, max_tokens, *, timeout=QUICK_SECONDS, purpose="", model=None, think=least_thinking):
    """短呼叫（每輪聊完整理她說過的話）送一次，回傳 choice：她現在的模型、盡量不想（只留幾百字的時間和輸出）。
    失敗（HTTP 錯誤、逾時、空回覆）而且還有時間，就改用備案再送一次；備案也失敗就丟原本的例外種類。
    purpose 有給：自己記用量（記真的用到的那個模型、task 欄寫這個工作），外層不會再記一次；
    沒給：交給外層 line_usage.tagged 的用途，由 complete 記（task 欄一樣是這個工作）。
    think：平常盡量不想；要她好好想的給 full_thinking（max_tokens 和 timeout 也要跟著放寬）。"""
    model = model or housekeeping_model(owner, None, True, task)
    start = _clock()
    scope = line_usage.untagged() if purpose else contextlib.nullcontext()
    with scope, line_usage.task(task):
        try:
            reply, choice = await _quick_once(owner, model, messages, max_tokens, timeout, think)
            used = model
        except (httpx.HTTPError, ReplyError) as exc:
            backup = housekeeping_backup(owner, model)
            left = timeout - (_clock() - start)
            if not backup or left < QUICK_BACKUP_LEFT:
                raise
            kind, _detail = _failure(exc)
            LOG.warning("LINE quick %s %s failed (%s); retrying on %s", task, model, kind, backup)
            reply, choice = await _quick_once(owner, backup, messages, max_tokens, left, think)
            used = backup
    if purpose:
        _record(owner, used, reply, purpose, task)
    return choice


_THINK = re.compile(r"<think>.*?</think>|<details[^>]*>.*?</details>", re.S | re.I)


def _visible(text):
    """拿掉混在內容裡的思考區塊（<think>、OWUI 的 <details type="reasoning">）和 code fence 標記。"""
    text = text or ""
    if "</think>" in text:  # 有的模型只吐結尾標記
        text = text.rsplit("</think>", 1)[1]
    return re.sub(r"```(?:json)?", "", _THINK.sub("", text)).strip()


def json_object(text):
    """從回覆挑出 JSON 物件：容許散文、code fence、思考區塊；有好幾個時取最後一個。找不到丟 ValueError。"""
    text = _visible(text)
    first, last = text.find("{"), text.rfind("}")
    if first < 0 or last < first:
        raise ValueError("memory model reply is not JSON")
    try:
        result = json.loads(text[first:last + 1])
    except ValueError:
        result = None
    if isinstance(result, dict):
        return result
    decoder, found, i = json.JSONDecoder(), None, first
    while i >= 0:
        try:
            obj, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(obj, dict):
            found = obj
        i = text.find("{", end)
    if found is None:
        raise ValueError("memory model reply is not an object" if result is not None else "memory model reply is not JSON")
    return found


async def ask_json(owner, model, system, payload, max_tokens, *, cheap=False, empty=None, need=None, task=None,
                   own_effort=""):
    """One housekeeping call on her current model; returns the JSON object it answers with.

    empty：回覆是空的或完全沒有 JSON時改回傳這個預設值；
    None＝照舊丟 ValueError。
    task：背景工作的名字（line_spend.STEP_LABELS），用量紀錄看得到是哪一件。
    empty 裡有清單的欄位（{"pairs": []}）時，回覆被切斷一律丟 ValueError：空清單的意思是「看完了，沒有」，
    沒寫完不能當成沒有，下次重做（會先想的模型常常想到上限、一個字都還沒答）。
    最後一個參數＝這一次想多深（low／high／max），只有自己接的模型會帶，其他的照設定頁。沒給就照那一家的預設（高）：
    比對一整串記憶時會想到上限、一個字都還沒答。其他時候照設定頁。
    need：{欄位: 型別}，有給就不用 empty：回覆被截斷、空的、或少了這些欄位都丟 ValueError（呼叫端記成失敗、下次重試）。
    No `tools` field on purpose: Claude and some DeepSeek routes reject `tools: []` with HTTP 400."""
    model = housekeeping_model(owner, model, cheap, task)
    # 用量紀錄的 task 欄寫這個工作（主要模型和換備案的那次都各記一筆，model 欄是那次真的用的）
    with line_usage.task(task):
        choice = await _housekeeping_choice(owner, model, system, payload, max_tokens, cheap, task,
                                            **({"own_effort": own_effort} if own_effort and _own_model(owner) else {}))
    text = (choice["message"].get("content") or "").strip()
    if need:
        # 要的欄位一定要在。回覆被截斷（finish=length）時 json_object 會撿到裡面某個完整的小物件
        # （例如一張卡），看起來像「沒有東西」；空回覆也一樣。這兩種都算失敗，不能當成「做完了、沒東西」。
        if choice.get("finish_reason") == "length":
            raise ValueError("memory model reply truncated")
        result = json_object(text)
        for key, kind in need.items():
            if not isinstance(result.get(key), kind):
                raise ValueError(f"memory model reply missing {key}")
        return result
    if choice.get("finish_reason") == "length" and any(isinstance(value, list) for value in (empty or {}).values()):
        LOG.warning("LINE housekeeping reply cut (task=%s, cap=%s); counted as failed", task or "-", max_tokens)
        raise ValueError("memory model reply truncated")
    # Models without a JSON mode may wrap the object in prose or a code fence.
    if empty is not None and "{" not in _visible(text):
        return dict(empty)
    return json_object(text)


async def ask_text(owner, model, system, user, max_tokens, *, timeout=COMPACT_SECONDS):
    """One plain completion (no tools, no search) on the given model; returns the reply text.

    Same conventions as ask_json: no `tools` field (Claude and some DeepSeek routes reject an empty list)."""
    model = housekeeping_model(owner, model)
    body = {
        "model": model, "stream": False, "max_tokens": answer_room(model, max_tokens),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    params = her_thinking(owner, model)
    if params:
        body["params"] = params
    response = await complete(owner, body, timeout=timeout)
    text = (response["choices"][0]["message"].get("content") or "").strip()
    if not text:
        raise ValueError("model returned an empty reply")
    return text

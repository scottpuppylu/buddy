"""Async client for the loopback DSH agent service (dsh_service.py).

The service requires "Authorization: Bearer <pipe token>" for every POST and every
GET except /health, and Content-Type application/json for every POST. The token
lives in runtime/dsh-line/pipe-token.txt (override with DSH_LINE_TOKEN_FILE);
read_pipe_token() reads it, and Dsh reads it on every request unless a token is
given explicitly, so a token created after the bridge started is still picked up.
"""
import logging
import os
from pathlib import Path

import httpx

from her_name import HER
import line_usage
import ob_brain

LOG = logging.getLogger("buddy.dsh")

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TOKEN_FILE = ROOT / "runtime" / "dsh-line" / "pipe-token.txt"
BUSY_MESSAGE = f"{HER}正在做另一件電腦工作，等它做完再試一次。"
STARTING_MESSAGE = f"{HER}的電腦工作引擎正在啟動或切換設定，請稍等一下再試。"
UNAUTHORIZED_MESSAGE = "DSH 工作引擎拒絕連線（連線權杖不符或讀不到 pipe-token.txt）"


class DshResult(str):
    """DSH 的回覆文字，另外帶 finish_reason：limit（被上限停下）時夥伴要說「做到一半」，不能當完成。"""
    finish_reason = ""
    limit = ""  # finish_reason 是 limit 時：撞到哪個上限（服務端的 error 說明）
    # 一個大腦介面；舊服務沒回這些欄位時就是這些預設值
    usage = {}
    model = ""
    tools_called = []
    duplicate = False
    aborted = False
    profile = ""

    @property
    def partial(self):
        return self.finish_reason in ("limit", "length", "max_tokens", "max-tokens", "max_turns")


class DshError(RuntimeError):
    """The DSH service could not start or finish the task.

    error_class / fallback come from the one-brain path: fallback True means the
    caller may answer with DeepSeek instead (billing, quota, 429, 5xx, timeout, network, no key)."""
    error_class = ""
    fallback = False
    rotate = False
    usage = {}
    profile = ""
    tool_calls = None  # 這輪失敗前呼叫了幾次工具（None＝服務沒說）
    retry_after = None  # 服務轉來的 retry-after 秒數


class DshRotate(DshError):
    """HTTP 410: this one-brain session was aborted earlier; start a new session_id."""
    rotate = True


class DshBusy(DshError):
    """The DSH service is running another task (HTTP 409); nothing was started."""


class DshCapped(DshError):
    """這個月的花費到上限：送出前就擋下，什麼都沒送。fallback 一定是 False——到上限只擋，不換便宜模型。"""
    error_class = "cap"


# ---- 用量 ---------------------------------------------------------------
# DSH 服務的 /task 回應本來就帶 usage 和 model（dsh_service._usage_fields），以前沒有人記。
# bridge 啟動時用 set_usage_sink 接到封存的 record_usage；每一次 /task 回來（成功、做到一半、
# 失敗但服務有回用量）都記一筆。抄 LiteLLM：在唯一出口記、每次嘗試各一筆、記實際模型。
_USAGE_SINK = None
# 花費閘門看的帳：預設跟著 sink 走——sink 是 Context.record_usage 時，它的 Context 就是封存。
# 這樣不用動 app.py lifespan（只有那裡接 sink）；測試或別的呼叫端可以用 set_spend_target 另外指定。
_SPEND_TARGET = None
# 每個服務網址＋profile 上一次回報的實際模型：下一次送出前用它判斷算哪個帳戶。還沒回報過就用 DEFAULT_GATE_MODEL。
_LAST_MODEL = {}
DEFAULT_GATE_MODEL = "claude-haiku-5-5"  # 同 ob_brain.DEFAULT；backup profile 是 DeepSeek
BACKUP_GATE_MODEL = "deepseek-flash"
GATE_OUTPUT_TOKENS = 2000  # 估這一輪最多花多少：輸出照 2000 tokens 估
GATE_TOOLS_TOKENS = 8000   # 工具說明（dsh_service ProfileSpec.est_tools_tokens 預設）


def set_usage_sink(sink):
    """sink(model, usage, purpose=..., task=...)；None＝不記（測試、沒有封存）。
    sink 是某個物件的方法（Context.record_usage）時，花費閘門也跟著看那個物件的帳。"""
    global _USAGE_SINK, _SPEND_TARGET
    _USAGE_SINK = sink
    _SPEND_TARGET = getattr(sink, "__self__", None) if sink is not None else None


def set_spend_target(target):
    """花費閘門看哪本帳（一般封存資料庫、Context 或 webui）；None＝不擋。"""
    global _SPEND_TARGET
    _SPEND_TARGET = target


def gate_model(url, profile=None):
    """這一次送出大概會用哪個模型（判斷算 Claude 還是 DeepSeek 的帳）。他在設定頁選過模型就照選的。"""
    if profile == "backup":
        return BACKUP_GATE_MODEL
    if ob_brain.picked():
        return ob_brain.model()
    return _LAST_MODEL.get((url, profile or "")) or DEFAULT_GATE_MODEL


def brain_fields(profile):
    """/task 要多帶的欄位：新選的模型不能用時會退回上一個，但上一個的帳戶這個月到上限了就不准退（brain_back=False），
    免得繞過上限。"""
    if profile == "backup" or _SPEND_TARGET is None or not ob_brain.picked():
        return {}
    import line_spend  # noqa: PLC0415
    old = (ob_brain.good() or ob_brain.DEFAULT)[0]
    return {} if line_spend.turn_gate(_SPEND_TARGET, old)[0] else {"brain_back": False}


def cap_check(url, prompt, context=None, profile=None, est_tools_tokens=None, now=None):
    """送出前的花費閘門：回 None＝放行，回文字＝擋（DshCapped 的訊息）。
    估法：輸入字數 ×1 token＋工具說明，輸出照 GATE_OUTPUT_TOKENS。"""
    target = _SPEND_TARGET
    if target is None:
        return None
    import line_spend  # noqa: PLC0415 - 只有接了帳才需要

    model = gate_model(url, profile)
    tokens = len(prompt or "") + len(context or "") + int(est_tools_tokens or GATE_TOOLS_TOKENS)
    try:
        import ob_options  # noqa: PLC0415
        hour = profile in (None, "", "main") and ob_options.setting(name="ob_cache_ttl") == "1h"  # 聊天那段快取存一小時
        est = line_spend.estimate_usd(target, model, tokens, GATE_OUTPUT_TOKENS, hour=hour)
    except Exception:  # noqa: BLE001 - 估不出來就只看已花的
        est = 0.0
    ok, _action, note = line_spend.turn_gate(target, model, est, now)
    if ok:
        return None
    try:
        line_spend.note_skip(target, "onebrain", now)
    except Exception:  # noqa: BLE001 - 記次數只是統計
        pass
    return note or "這個月的花費到上限了，這件先不做。"


def report_usage(payload):
    """把一次 /task 回應的用量交給 sink。用途照外層標籤（深查是 deep），沒標就是 dsh；
同一個 request_id 重送回來的（duplicate）是同一次工作，不重複記。"""
    sink = _USAGE_SINK
    if sink is None or not isinstance(payload, dict) or payload.get("duplicate"):
        return
    usage = line_usage.dsh_usage(payload.get("usage"))
    purpose = line_usage.current() or "dsh"
    if usage is None:
        return
    task = "dsh_estimated" if usage.get("estimated") else "dsh"
    try:
        sink(str(payload.get("model") or ""), usage, purpose=purpose, task=task)
    except Exception as exc:  # noqa: BLE001 - 用量只是統計
        LOG.warning("dsh usage record failed (%s)", type(exc).__name__)


def token_file_path():
    return Path(os.getenv("DSH_LINE_TOKEN_FILE") or DEFAULT_TOKEN_FILE)


def read_pipe_token(path=None):
    """Return the DSH bearer token, or None when the file is missing/unreadable/too short."""
    path = Path(path) if path is not None else token_file_path()
    try:
        token = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return token if len(token) >= 32 else None


class Dsh:
    def __init__(self, http, url, *, token=None, token_file=None):
        self.http = http
        self.url = url.rstrip("/")
        self._token = token
        self._token_file = token_file

    def _headers(self):
        token = self._token if self._token is not None else read_pipe_token(self._token_file)
        return {"Authorization": f"Bearer {token}"} if token else {}

    @staticmethod
    def _error(response, payload):
        if response.status_code == 409:
            reason = payload.get("reason") if isinstance(payload, dict) else None
            return DshBusy(STARTING_MESSAGE if reason == "starting" else BUSY_MESSAGE)
        if response.status_code == 401:
            return DshError(UNAUTHORIZED_MESSAGE)
        detail = (payload.get("error") if isinstance(payload, dict) else None) or f"HTTP {response.status_code}"
        detail = " ".join(str(detail).split())
        error = (DshRotate if response.status_code == 410 else DshError)(detail[:600])
        if isinstance(payload, dict):
            if isinstance(payload.get("error_class"), str):
                error.error_class = payload["error_class"]
            error.fallback = bool(payload.get("fallback"))
            if isinstance(payload.get("usage"), dict):
                error.usage = payload["usage"]
            if isinstance(payload.get("profile"), str):
                error.profile = payload["profile"]
            # xl_guard 判斷能不能重送（這輪沒動到工具才重送）、要等多久
            if isinstance(payload.get("tool_calls"), int):
                error.tool_calls = payload["tool_calls"]
            if isinstance(payload.get("retry_after"), (int, float)):
                error.retry_after = float(payload["retry_after"])
        return error

    async def health(self):
        try:
            response = await self.http.get(f"{self.url}/health", headers=self._headers(), timeout=3)
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            return None
        try:
            value = response.json()
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    async def config(self):
        """GET /config：目前模型／努力與引擎狀態；失敗一律回 None（與 health 一致）。"""
        try:
            response = await self.http.get(f"{self.url}/config", headers=self._headers(), timeout=5)
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            return None
        try:
            value = response.json()
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    async def profile(self, name="main"):
        """GET /profiles 裡一個 profile 的設定（ProfileSpec.public()：model、effort…，不含金鑰）；失敗一律回 None。
        她聊天真正用哪個模型看 main 這一份。"""
        try:
            response = await self.http.get(f"{self.url}/profiles", headers=self._headers(), timeout=5)
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            return None
        try:
            value = response.json()
        except ValueError:
            return None
        value = (value.get("profiles") or {}).get(name) if isinstance(value, dict) else None
        return value if isinstance(value, dict) else None

    async def keys(self):
        """GET /profiles 的 keys：哪些帳戶有存金鑰（{"anthropic": bool, "deepseek": bool}，只有有沒有）。讀不到回 None。"""
        try:
            response = await self.http.get(f"{self.url}/profiles", headers=self._headers(), timeout=5)
            value = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None
        keys = value.get("keys") if isinstance(value, dict) else None
        return keys if isinstance(keys, dict) else None

    async def reload(self):
        try:
            response = await self.http.post(f"{self.url}/reload", json={},
                                             headers=self._headers(), timeout=5)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise DshError(f"重新載入 DSH 失敗（{type(exc).__name__}）") from exc

    @staticmethod
    def _annotate(result, payload):
        result.finish_reason = str(payload.get("finishReason") or "")
        if isinstance(payload.get("usage"), dict):
            result.usage = payload["usage"]
        if isinstance(payload.get("model"), str):
            result.model = payload["model"]
        if isinstance(payload.get("tools_called"), list):
            result.tools_called = payload["tools_called"]
        result.duplicate = bool(payload.get("duplicate"))
        result.aborted = bool(payload.get("aborted"))
        if isinstance(payload.get("profile"), str):
            result.profile = payload["profile"]
        return result

    async def task(self, prompt, session_id, *, context=None, files=None, timeout=900,
                   max_seconds=None, max_tools=None, profile=None, request_id=None, author=None,
                   long_guard_tokens=None, est_tools_tokens=None, brain_back=None):
        """profile 有給才走一個大腦（另一個 runtime）；沒給時送出的 body 和以前完全一樣。
        送出前先過花費閘門：這個月到上限就丟 DshCapped，不送、不換模型。"""
        blocked = cap_check(self.url, prompt, context, profile, est_tools_tokens)
        if blocked:
            raise DshCapped(blocked)
        body = {"prompt": prompt, "session_id": session_id}
        if context:
            body["context"] = context
        if files:
            body["files"] = files
        if max_seconds is not None:  # 服務端只會調低，不會超過它自己的上限
            body["max_seconds"] = max_seconds
        if max_tools is not None:
            body["max_tools"] = max_tools
        for name, value in (("profile", profile), ("request_id", request_id), ("author", author),
                            ("long_guard_tokens", long_guard_tokens), ("est_tools_tokens", est_tools_tokens),
                            ("brain_back", brain_back)):
            if value is not None:
                body[name] = value
        try:
            response = await self.http.post(f"{self.url}/task", json=body,
                                             headers=self._headers(), timeout=timeout)
        except httpx.HTTPError as exc:
            raise DshError(f"連不上 DSH 工作引擎（{type(exc).__name__}）") from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise DshError("DSH 工作引擎回傳了無法解析的內容") from exc
        if not isinstance(payload, dict):
            raise DshError("DSH 工作引擎回傳了無法解析的內容")
        report_usage(payload)
        if isinstance(payload.get("model"), str) and payload["model"]:
            _LAST_MODEL[(self.url, profile or "")] = payload["model"]
        text = payload.get("text")
        if payload.get("finishReason") == "limit" and isinstance(text, str) and text.strip():
            # 被上限停下（服務端回 500）：做到一半的進度和說明照樣交回去，標成 partial，不要當成整個失敗丟掉
            result = self._annotate(DshResult(text.strip()), payload)
            result.finish_reason = "limit"
            result.limit = " ".join(str(payload.get("error") or "").split())[:600]
            return result
        if response.status_code != 200 or not payload.get("ok"):
            raise self._error(response, payload)
        if not isinstance(text, str) or not text.strip():
            raise DshError("DSH 完成了工作但沒有回覆內容")
        return self._annotate(DshResult(text.strip()), payload)

    async def shutdown(self):
        try:
            await self.http.post(f"{self.url}/shutdown", json={}, headers=self._headers(), timeout=5)
        except httpx.HTTPError:
            pass

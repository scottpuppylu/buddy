"""她的功能宿主 Host ＋ 送出前的共用檢查。

- 模型呼叫走 xl_quick 直連（同一本用量帳、同樣的上限）；
- 記憶走本機記憶庫 line_xl_store；
- 其他舊的 Open WebUI 路徑不送，丟 OfflineError（httpx.TransportError，呼叫端原本接「服務停了」的 try/except 都接得住），
  每條路徑第一次留一行 log、之後只計數。
抄誰：Null Object 模式（https://en.wikipedia.org/wiki/Null_object_pattern）；錯誤型別沿用 httpx 官方例外階層
（https://www.python-httpx.org/exceptions/）。
"""
import asyncio
import collections
import contextlib
import logging
from dataclasses import dataclass

import httpx
import line_usage
import line_memory
import ob_brain
import xl_quick
import line_xl_store
import line_guard
import line_text

LOG = logging.getLogger("buddy.xl-base")
DEEPSEEK_MODELS = {"deepseek-flash", "deepseek-v4-pro"}


def _note_event(rule, kind, action, where, count=1):
    try:
        import guard_events
        guard_events.note(rule, kind, action, where, count)
    except Exception:  # noqa: BLE001  紀錄失敗不影響送出
        LOG.debug("guard event not recorded", exc_info=True)


def send_guards(text, *evidence, lookup=False, context=None, finish="", speakers=None):
    """送出前的檢查。她說什麼不刪、不改、不重寫，也不用字詞猜她說得對不對：
    她說做了其實沒做的，聊完整理時由她自己認，程式核對工具紀錄（xl_sort）。
    會動到文字的只有格式：標點整理、簡體轉繁體、被輸出上限切斷的尾巴。
    finish：引擎回報的停止原因；是「寫到輸出上限」才剪掉斷在半句的尾巴（line_guard.was_cut），不看句尾猜。
    lookup、context、speakers：呼叫端還會帶，這裡不用。"""
    if not isinstance(text, str) or not text.strip():
        return text
    import line_style
    if line_style.HANT_ON:
        # 簡體字轉繁體（查資料回合也轉；跟證據一模一樣的引號、句子、程式碼、網址不動；設定頁 to_traditional 可關）
        hant = line_style.to_traditional(text, *evidence)
        if hant != text:
            LOG.info("send guard: simplified characters converted")
            text = hant
    if line_guard.CUT_GUARD and line_guard.was_cut(finish):
        trimmed = line_guard.trim_cut(text)
        LOG.info("send guard: reply hit the output limit (%s)", "trimmed" if trimmed != text else "kept")
        if trimmed != text:
            _note_event("CUT_TAIL", "format", "rewrite", "send_guards")
        text = trimmed
    return text


async def finish_core(body_text, *, guard=True, guard_evidence=(), guard_kw=None,
                      prompt="", memory_context="", real_notes=(), said_turns=()):
    """送出前清理。回 (正文, 送出的文字)。

    guard：要不要跑 send_guards（裸答、/test 不跑）。全部是確定性規則，不叫模型，也不重寫她的話。
    順序：send_guards → 轉 LINE 格式 → 沒核對過的網址標「未核對」。"""
    if guard:
        body_text = send_guards(body_text, *guard_evidence, **(guard_kw or {}))
    text = line_text.for_line(body_text)
    # 回覆裡的網址要出現在這一輪的證據或對話裡，否則標「未核對」（不花 token 的確定性檢查）。
    known = line_guard.urls_in(prompt, memory_context, *real_notes, *said_turns)
    text = line_guard.mark_unverified(text, known)
    return body_text, text


class Suggested(str):
    """LINE 答案；suggestions 是模型附的建議追問（變成快速回覆按鈕），charts 是附圖的網址。"""
    suggestions = ()
    charts = ()


@dataclass(frozen=True)
class ReasoningOptions:
    levels: tuple[str, ...] = ()
    default: str | None = None
    deepseek: bool = False
    request_model: str | None = None
    native_model: str | None = None

    def params(self, level):
        if level not in self.levels:
            return {}
        params = {"reasoning_effort": level}
        if self.deepseek:
            params["custom_params"] = {"thinking": {"type": "disabled" if level == "none" else "enabled"}}
        if self.native_model:
            params["custom_params"] = {"buddy_native_model": self.native_model}
        return params


def with_images(text, images):
    """OpenAI 格式的多模態內容：文字＋圖（data URL 或網址）。"""
    return [{"type": "text", "text": text}, *({"type": "image_url", "image_url": {"url": str(url)}}
                                              for url in images if url)]


class OfflineError(httpx.TransportError):
    """這個路徑沒有服務在接（舊的 Open WebUI API）：跳過。"""


def _route(path):
    parts = [p for p in str(path or "").split("?")[0].split("/") if p]
    return "/" + "/".join(parts[:3])


class Host:
    """功能宿主（見檔頭）。context 是 LineContext（有封存路徑才有），quick 是 xl_quick.Direct。"""

    online = False  # 沒有自己的對話清單可以同步進封存（她的對話本來就直接寫封存）。

    def __init__(self, http, *, context=None, quick=None, model=None):
        self.http = http
        self.model = model or ""
        self.context = context
        self.quick_client = quick
        self.booster = None  # web_boost.WebBoost（查資料），app 開機時掛上
        self.skips = collections.Counter()
        self._background = set()
        self._xl = None  # line_xl_store.XlStore：第一次讀寫記憶才開
        self._xl_lock = asyncio.Lock()
        self._xl_opening = None

    @property
    def model(self):
        """她現在用的模型（設定頁選的那一個）。"""
        return self._model or ob_brain.model()

    @model.setter
    def model(self, value):
        self._model = value

    @line_usage.tagged("memory")
    async def _review_memory(self, model, recent):
        await line_memory.extract_recent(self, model, recent)

    async def call(self, method, path, **kwargs):
        if method == "POST" and path == line_usage.LLM_PATH:
            if xl_quick.direct_of(self) is None:
                raise OfflineError("no direct model client")
            return await xl_quick.complete(self, kwargs.get("json") or {}, timeout=kwargs.get("timeout") or 150)
        if path.startswith("/api/v1/memories"):
            return await self._xl_call(method, path, kwargs.get("json"))
        route = _route(path)
        self.skips[route] += 1
        if self.skips[route] == 1:
            LOG.info("skip %s %s: Open WebUI is retired", method, route)
        raise OfflineError(f"Open WebUI is retired: {method} {route}")

    async def _xl_call(self, method, path, body):
        """記憶的讀寫都走本機記憶庫 line_xl_store。"""
        async with self._xl_lock:
            if self._xl is None:
                # 開庫自己一個 task：呼叫的人中途被取消（關服務），開到一半的連線不會沒人收（close 會等它）
                task = self._xl_opening
                if task is None or task.cancelled() or (task.done() and task.exception()):
                    self._xl_opening = asyncio.create_task(self._xl_open())
                self._xl = await asyncio.shield(self._xl_opening)
                self._xl_opening = None
            store = self._xl
        return await asyncio.to_thread(store.call, method, path, body)

    async def _xl_open(self):
        archive = getattr(self.context, "folder", None)
        return await asyncio.to_thread(
            line_xl_store.XlStore, line_xl_store.default_path(archive and f"{archive}/line_archive.sqlite3"))

    async def close(self):
        """關服務：放掉本機記憶庫的連線，不留檔案鎖。"""
        async with self._xl_lock:
            store, self._xl = self._xl, None
            opening, self._xl_opening = self._xl_opening, None
            if store is None and opening is not None:  # 開到一半，等的人已經被取消
                with contextlib.suppress(Exception):
                    store = await opening
        if store is not None:
            await asyncio.to_thread(store.close)

    async def memories(self):
        return await self.call("GET", "/api/v1/memories/")

    async def add_memory(self, content, *, type="context", path="line/preferences"):
        return await self.call("POST", "/api/v1/memories/add", json={
            "content": content, "type": type, "path": path,
        })

    async def update_memory(self, memory_id, *, content=None, type=None, path=None):
        fields = {name: value for name, value in
                  (("content", content), ("type", type), ("path", path)) if value is not None}
        return await self.call("POST", f"/api/v1/memories/{memory_id}/update", json=fields)

    async def delete_memory(self, memory_id):
        return await self.call("DELETE", f"/api/v1/memories/{memory_id}")

    async def reasoning_options(self, model, *, refresh=False):
        client = xl_quick.direct_of(self)
        if client is None:
            return ReasoningOptions()
        return await client.reasoning_options(model)

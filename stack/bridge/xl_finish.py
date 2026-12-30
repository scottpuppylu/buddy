"""

順序（和舊路徑一樣，只多了前後兩關）：
1. 說話閘門：xl_spoken.gate（只看格式，她的句子不刪；見 NOTICES）。
   [SILENT] 或空白 → 不送；拿完內部記號、工具殘渣沒剩字 → 不送。xl-host 已經先過閘門的（gated=True）不重做。
2. 每輪的口吻開關照他的設定（line_style.apply_guards，和舊路徑同一個函式）。
3. xl_base.finish_core：她說的內容不查、不改 → 轉繁體（to_traditional）→ 被輸出上限切斷的尾巴（cut_guard，看引擎的停止原因）→ 未核對網址。
4. 拆泡泡：照她自己留的空行；xl_host.plan_bubbles（line_deliver 拆法）。

她怎麼說、怎麼斷句、怎麼收尾不改：去句號、去「先講結論」、去客服句、去破折號、照句子切都拿掉了。
會動到文字的只剩壞掉的輸出：開頭的名字、字面 <br>、簡體、被輸出上限切斷的尾巴、沒核對的網址。

工具查到的網址算證據：evidence_urls 放進 real_notes，才不會被標「未核對」。

大腦有時在回覆開頭自己加「名字：」。清法和
line_reachout.clean／clean_chat 一樣：說話閘門之後、finish_core 前後各清一次，
每一行開頭都看（泡泡照空行或照句子切都蓋到）；名字從人設檔讀（「你叫…」「以前叫「…」」「自稱…」），不寫死。
這是修 bug，預設就生效、不加開關。
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

import her_name
import line_guard
import line_style
import xl_base
import xl_spoken

LOG = logging.getLogger("line.xl_finish")

_PREFIX = {}  # 名字組 -> 編好的 regex
_SP = r"[ \t　]*"
_BOLD = r"(?:\*\*|__)?"
_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)


def persona_names(path=None) -> tuple:
    """人設開頭（第一個「## 」之前那段身分說明）寫的名字和舊名；讀不到回 ()（那就不清，照原文送）。
    預設讀她現在的人設（xl_persona.current）；path 給檔案就讀那一份。"""
    try:
        if path is None:
            import xl_persona  # noqa: PLC0415
            text = xl_persona.current().replace("\r\n", "\n").removeprefix(xl_persona.principles_text()).lstrip("\n")
        else:
            text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return ()
    names = []
    for rule in her_name.NAME_RULES:
        for match in rule.finditer(text.split("\n## ", 1)[0]):
            name = match.group(1).strip()
            if name and name not in names:
                names.append(name)
    if path is None and her_name.HER not in names:  # 名字寫在別節，或設定頁改過、她自己寫的人設還是舊的
        names.insert(0, her_name.HER)
    return tuple(names)


def _prefix_re(names):
    pattern = _PREFIX.get(names)
    if pattern is None:
        alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        # 「名字：」「名字:」「**名字**：」「【名字】：」，前後空白（含全形）一起拿掉；「名字:)」這種笑臉不算
        pattern = re.compile(rf"^{_SP}{_BOLD}[【\[「]?{_SP}(?:{alt}){_SP}[】\]」]?{_BOLD}{_SP}"
                             rf"(?:：|:(?![)）(（DPp3])){_BOLD}{_SP}")
        _PREFIX[names] = pattern
    return pattern


def strip_name_prefix(text, names=None):
    """每一行開頭的「她的名字：」拿掉（每個泡泡開頭一定是某一行的開頭）。程式碼區塊不動。回 (新文字, 拿掉幾個)。"""
    text = str(text or "")
    names = persona_names() if names is None else tuple(n for n in names if n)
    if not names or not text:
        return text, 0
    pattern = _prefix_re(tuple(names))
    lines, fence, count = text.split("\n"), False, 0
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        new = pattern.sub("", line, count=1)
        if new != line:
            lines[i], count = new, count + 1
    return "\n".join(lines), count


def line_breaks(text):
    """大腦偶爾回字面的 <br>（聊天軟體不吃 HTML，他會看到那串字）：當換行。程式碼區塊不動；整則只有 <br> 就變空、不送。"""
    out, fence = [], False
    for line in str(text or "").split("\n"):
        if line.lstrip().startswith("```"):
            fence = not fence
        elif not fence and "<" in line and _BR.search(line):
            line = "\n".join(part.rstrip() for part in _BR.split(line)).rstrip("\n")
        out.append(line)
    return "\n".join(out)


async def finish_reply_async(text, *, channel="discord", sender=None, prompt="", db=None, evidence=(),
                             evidence_urls=(), tools_called=(), speakers=None, context=None,
                             finish="", gated=False, split=True):
    """回 {"bubbles": [...], "text": 最後送出的全文, "refused": 原因或 None, "removed": {...}}。
    gated：text 已經過 xl_spoken.gate（xl-host 的 _answer 先做了）；split=False 只清理不拆（xl-host 自己拆）。
    finish：引擎回報的停止原因（xl_host 的 result["finish"]）；中途的話沒有，就不剪尾巴。"""
    raw = str(text or "")
    if gated:
        body, gate_info = raw.strip(), {"silent": not raw.strip(), "dropped": 0, "stripped": 0}
    else:
        if xl_spoken.SILENT.match(raw) or not raw.strip():
            return {"bubbles": [], "text": "", "refused": "silent", "removed": {}}
        body, gate_info = xl_spoken.gate(raw)
    if not body:
        return {"bubbles": [], "text": "", "refused": "internal_only" if not gated else "silent",
                "removed": gate_info}
    body, named = strip_name_prefix(body)  # 開頭自己加的「名字：」
    body = line_breaks(body).strip()  # 要在 finish_core 之前：那裡會拿掉 ```，之後就分不出哪裡是程式碼
    if named:
        gate_info = dict(gate_info, name_prefix=named)
    if not body:  # 整則只有「名字：」或只有 <br>
        return {"bubbles": [], "text": "", "refused": "empty", "removed": gate_info}
    if db is not None and sender is not None:
        try:
            line_style.apply_guards(db, sender)
        except Exception as exc:  # noqa: BLE001 - 讀不到設定就用目前的開關，不擋送出
            LOG.warning("xl_finish: apply_guards failed (%s)", type(exc).__name__)
    tools = bool(tools_called)
    tool_texts = [str(t) for t in tools_called if isinstance(t, str)]
    lookup = tools or bool(evidence_urls)
    guard_kw = {"lookup": lookup, "context": context, "finish": finish,
                "speakers": list(speakers or [])}
    notes = tuple(f"來源：{u}" for u in evidence_urls)
    _, out = await xl_base.finish_core(
        body, guard=True, guard_evidence=(prompt, *evidence, *tool_texts, *notes), guard_kw=guard_kw,
        prompt=prompt, real_notes=notes, said_turns=[m.get("content", "") for m in (speakers or [])
                                                         if isinstance(m, dict)])
    out = out if isinstance(out, str) else body
    out, named = strip_name_prefix(out)  # 前面的清理（拿掉舞台動作等）之後才露出來的也清
    if named:
        gate_info = dict(gate_info, name_prefix=gate_info.get("name_prefix", 0) + named)
        out = out.strip()
    if not split:
        return {"bubbles": [out] if out.strip() else [], "text": out, "refused": None if out.strip() else "empty",
                "removed": gate_info}
    import xl_host  # noqa: PLC0415 - xl_host 也 import 這裡（TurnFlow），避免循環
    bubbles = xl_host.plan_bubbles(out, db=db, sender=sender,
                                   max_chars=xl_host.CHANNEL_MAX_CHARS.get(channel, 2000))
    return {"bubbles": bubbles, "text": out, "refused": None if bubbles else "empty", "removed": gate_info}


def finish_reply(text, **kw):
    """同步版（xl-host 的工作執行緒沒有事件迴圈）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(finish_reply_async(text, **kw))
    raise RuntimeError("finish_reply() called inside an event loop; use finish_reply_async")


# 檢查用：說話閘門以外，finish_core 的每一關都還在 line_guard 的開關後面
GUARD_FLAGS = ("PAST_MODE", "CUT_GUARD")


def guard_state():
    return {name: getattr(line_guard, name, None) for name in GUARD_FLAGS}

"""設定頁「💬 桌寵聊天紀錄」。

桌寵和 Discord、App 共用同一段對話，桌寵說的話存進封存庫時開頭有〔桌寵〕。
這裡從那段對話挑出桌寵的部分：他在桌寵說的話＋她的回話，和她自己冒的泡泡。
- 只讀、不存：資料本來就在封存庫（LineContext archive），這裡不另外留一份。

- 對話原文不進 log。
"""
import re

from her_name import HER, SELVES

MARK = "〔桌寵〕"  # 同 line_reachout.PET_MARK
SAID = f"【系統：下面這句是{HER}在桌寵上自己冒出來的泡泡，他沒有傳訊息】"  # 同 app.PET_SAID
SAID_ALL = tuple(SAID.replace(HER, name) for name in SELVES)  # 改名前記下來的那幾則也認
MENU = "【系統：他在桌寵的右鍵選單點了一項，不是他打的字："  # 同 xl_after.PET_MENU
SCAN = 4000  # 最多往回看幾則訊息（LINE 和桌寵混在一起）
LIMIT = 200
_DETAILS = re.compile(r"<details\b[^>]*>.*?</details>", re.S)


def _text(content):
    if isinstance(content, list):  # 有圖的訊息：[{type:text,text:…},{type:image_url…}]
        content = " ".join(part.get("text", "") for part in content
                           if isinstance(part, dict) and part.get("type") == "text")
    text = _DETAILS.sub("", str(content or ""))  # 思考過程不顯示
    return text.strip()


def _at(message):
    value = message.get("timestamp") or message.get("created_at") or 0
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 0
    return int(value / 1000) if value > 1e12 else int(value)  # 有的版本是毫秒


def _all(messages, bubbles=True):
    out = []
    messages = [m for m in messages or () if isinstance(m, dict)]
    for index, message in enumerate(messages):
        if message.get("role") != "user":
            continue
        said = _text(message.get("content"))
        if not said.startswith(MARK):
            continue
        said = said[len(MARK):].strip()
        auto = said.startswith(SAID_ALL)
        if auto and not bubbles:
            continue
        nxt = messages[index + 1] if index + 1 < len(messages) else None
        reply = _text(nxt.get("content")) if nxt and nxt.get("role") == "assistant" else ""
        if said.startswith(MENU):
            said = "（右鍵選單）"
        out.append({"at": _at(message), "said": "" if auto else said, "reply": reply, "auto": auto})
    out.reverse()
    return out


def items(messages, limit=50, bubbles=True):
    """messages：對話由舊到新（LineContext.recent_turns）。回傳由新到舊：
    [{"at", "said", "reply", "auto"}]；auto＝她自己冒的泡泡（said 是空的）。"""
    return _all(messages, bubbles)[:max(1, min(LIMIT, int(limit or 50)))]


def counts(messages):
    """{"chats": 他在桌寵說了幾句, "bubbles": 她自己冒了幾個泡泡}（在看得到的範圍裡）。"""
    found = _all(messages)
    return {"chats": sum(1 for x in found if not x["auto"]), "bubbles": sum(1 for x in found if x["auto"])}

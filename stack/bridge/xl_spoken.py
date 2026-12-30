"""xl-host 送出前的「只留正文」關卡。

大腦回來的字，送給人之前先過這一關：
1. 整則是 [SILENT]（或開頭就是 [SILENT]）→ 這輪不說話，什麼都不送（帳上記 blocked）。
2. 拿掉真的協定格式：<thinking>…</thinking>、<tool_call>…、<function_calls>…、<|…|>、"tool_calls" JSON 行、落單的結尾標籤、
   [動作:…] 這類舞台標記、跟在工具名後面的參數清單。包在 ` 或 ``` 裡的是她在講程式，不動。
3. 剩下空的 → 當成沉默（不送），不是送一個空泡泡。

她的句子一句都不刪、不改寫（程式只提醒，由她決定）。講到自己工具的代號、段落標題、照念設定原文時，
backstage() 只查出來是哪幾個，由 xl_turn 在下一輪用一句事實告訴她；他自己先提到的不算。

抄誰：
- xiaokeai services/llm.py 的 TagStreamParser（Apache-2.0，Copyright 2026 xiaoke.ai contributors）：方括號動作標記
  [kind:payload] 一律從念出來的字裡拿掉。
- [SILENT]：xiaokeai 沒有；自己寫（找過 dsh-im、OpenClaw gateway，都是「回空字串就不送」，這裡同樣做法、只是認明文記號）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SILENT = re.compile(r"^\s*\[SILENT\]", re.I)
SILENT_ANY = re.compile(r"\[SILENT\]", re.I)

# 工具殘留（整段拿掉）
_BLOCKS = re.compile(
    r"<(thinking|think|tool_call|tool_use|function_calls|function_results|system|system-reminder)\b[^>]*>.*?</\1\s*>",
    re.S | re.I)
# 沒有關起來的：標籤在一行的開頭，或後面緊接換行、{、<，才是模型吐的（「你的 <thinking> 標籤沒關」是在講話）
_OPEN = r"<(?:thinking|think|tool_call|tool_use|function_calls|system-reminder)\b[^>\n]*>"
_OPEN_TAIL = re.compile(rf"(?:^[ \t]*{_OPEN}|{_OPEN}(?=\s*[\n{{<])).*\Z", re.S | re.M | re.I)
_CLOSE = re.compile(r"</(?:thinking|think|tool_call|tool_use|tool_result|function_calls|function_results|system-reminder)\s*>(?=[ \t]*$)"
                    r"|</?\s*antml:[^>\n]*>", re.M | re.I)  # 落單的結尾標籤：只拿掉標籤，她的話留著
_CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]+`", re.S)
_SPECIAL = re.compile(r"<\|[a-z_]+\|>", re.I)
_JSON_LINE = re.compile(r"^\s*\{[^\n]*\"(?:tool_calls|tool_use_id|function_call)\"[^\n]*\}\s*$", re.M | re.I)
# xiaokeai TagStreamParser 的動作標記，加上夥伴會出現的中文標記名
_TAG = re.compile(r"\[(?:duplex|emo|act|dance|cam|expr|intent|motion|outfit|param|preset|stand|draw|lookup|glance"
                  r"|play|watch|tool|動作|表情|語氣|舞台|旁白)\s*[:：][^\[\]\n]{0,160}\]", re.I)

# 帶工具名的那句話留著。
# 只在三件事都成立才拿：①緊接在有工具名的那句後面（中間只能是空行，或「參數是：」這種引出參數的短句）
# ②清單每一項的名字都是那個工具真的有的參數名（讀工具定義，不另抄一份）③工具認得出來。
# 有一項不是（購物、步驟、剛好有一項叫 day 的清單）就整張留著；程式碼和 JSON 不是清單，不動。
_TOOL_NAME = re.compile(r"(?<![a-z0-9_])(?:mcp__[a-z0-9-]+(?:_[a-z0-9-]+)*__)?([a-z][a-z0-9_]*)", re.I)
_ARGS_LEAD = re.compile(
    r"\s*(?:[^。！？!?～~，,、:：\n]{0,12}(?:參數|引數|帶|傳|條件|用法|param|arg)[^。！？!?～~，,、:：\n]{0,12}[:：][ \t*]*(?:\r?\n|\Z))?"
    r"\s*", re.I)
_BULLET = r"[ \t]*(?:[-*•+]|\d+[.)、])[ \t]+"
_ARG_ITEM = re.compile(rf"(?:{_BULLET})?[*`\"']*(?P<name>[A-Za-z_]\w*)[*`\"']*[ \t]*(?:[（(][^（）()\n]*[）)][ \t]*)?"
                       r"(?:[*`]*[:：=].*|\s*)", re.A)
_LIST_LINE = re.compile(rf"{_BULLET}\S|[ \t]*[*`]*[A-Za-z_]\w*[*`]*[ \t]*[:：=]", re.A)


GHREAD_TOOLS = Path(__file__).resolve().parents[1] / "core-rs" / "crates" / "ghread" / "tools.json"  # 看程式的工具是 Rust 寫的，定義只有這一份


def _tool_params():
    """{工具名: 參數名}：直接讀工具定義。她的話裡真的有像代號的字才載入，平常不花時間。"""
    import mylog_mcp  # noqa: PLC0415
    import webread_mcp  # noqa: PLC0415
    table = {}
    for tool in (*mylog_mcp.TOOLS, *mylog_mcp.SELF_TOOLS, *mylog_mcp.IDLE_TOOLS, *webread_mcp.TOOLS, *json.loads(GHREAD_TOOLS.read_text(encoding="utf-8"))):
        table[tool["name"]] = frozenset(tool["inputSchema"]["properties"])
    return table


def _drop_args(sentence, rest):
    """有工具名的那句後面緊接著它的參數清單 → 回拿掉清單後剩下的字；不是就回 None。"""
    at = _ARGS_LEAD.match(rest).end()
    if "\n" not in sentence[-1:] + rest[:at]:
        return None  # 清單要從新的一行開始
    at = rest.rfind("\n", 0, at) + 1
    names, end, pos = [], at, at
    while pos < len(rest):
        stop = rest.find("\n", pos)
        stop = len(rest) if stop < 0 else stop + 1
        line = rest[pos:stop].strip("\r\n")
        if line.strip():
            if not _LIST_LINE.match(line):
                break
            item = _ARG_ITEM.fullmatch(line)
            names.append(item["name"] if item else "")
            end = stop
        pos = stop
    if not names:
        return None
    try:
        table = _tool_params()
    except Exception:  # noqa: BLE001  讀不到工具定義就不猜，清單照留
        return None
    known = frozenset().union(*(table.get(m[1], ()) for m in _TOOL_NAME.finditer(sentence)))
    if not known.issuperset(names):
        return None
    return rest[end:].lstrip("\r\n")


_END = re.compile(r"[。！？!?\n]|\Z")
_IDENT = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9]*(?:[_-]+[A-Za-z0-9]+)+")


def _strip_args(text):
    """每個工具代號那一句後面的參數清單拿掉。回 (文字, 拿掉幾張)。"""
    count, pos = 0, 0
    while True:
        found = _IDENT.search(text, pos)
        if found is None:
            return text, count
        end = _END.search(text, found.end()).end()
        rest = _drop_args(text[:end][text.rfind("\n", 0, found.start()) + 1:], text[end:])
        if rest is not None:
            head = text[:end].rstrip("\r\n") + "\n"  # 清單原本就在新的一行，後面的話也從新的一行開始
            text, count = head + rest, count + 1
        pos = max(end, pos + 1)


# ---------- 她講到後台的東西：只查是哪幾個，不動她的話 ----------
BLOCKS = ("【現場】", "【剛說過】", "【這句】", "【交接】", "【延續】")  # 程式附給她看的段落標題
VERBATIM = 24  # 和設定原文連續這麼多字一模一樣才算照念（標點、空白不算）


def _letters(text):
    return re.sub(r"[\W_]+", "", str(text or ""))


def backstage(text, *, his="", tools=(), prompt=None):
    """她這段話裡有哪些是後台的東西（事實，不猜意思）：真的有的工具代號、段落標題、照念設定原文。回名稱清單，沒有就空的。

    his：他這則訊息；他自己打過的不算她說溜嘴。tools：這一輪她用到的工具名。prompt：她的人設全文（預設讀現在那份）。"""
    text, his = str(text or ""), str(his or "")
    found = [b for b in BLOCKS if b in text]
    words = {m.group(0) for m in _IDENT.finditer(text)}
    if words:
        try:
            table = _tool_params()
        except Exception:  # noqa: BLE001  讀不到工具定義：只認這一輪真的用過的
            table = {}
        known = {*table, *(str(t) for t in tools)}
        found += sorted(w for w in words if w in known or w.startswith("mcp__"))
    found = [x for x in found if x.casefold() not in his.casefold()]
    mine, said = _letters(text), _letters(his)
    if len(mine) >= VERBATIM:
        if prompt is None:
            try:
                import xl_persona  # noqa: PLC0415
                prompt = xl_persona.current()
            except Exception:  # noqa: BLE001  讀不到人設就不比
                prompt = ""
        source = _letters(prompt)
        if any(mine[i:i + VERBATIM] in source and mine[i:i + VERBATIM] not in said for i in range(len(mine) - VERBATIM + 1)):
            found.append("設定的原文")
    return found


def strip_markers(text):
    """拿掉工具殘留和動作標記；回傳 (乾淨的字, 拿掉了幾處)。程式碼（`、```）裡面的不動。"""
    code = []

    def hide(match):
        code.append(match.group(0))
        return f"\x00{len(code) - 1}\x00"
    text = _CODE.sub(hide, str(text or "").replace("\x00", ""))
    count = 0
    for pattern in (_BLOCKS, _OPEN_TAIL, _SPECIAL, _JSON_LINE, _TAG, _CLOSE):
        text, n = pattern.subn("", text)
        count += n
    return re.sub("\x00(\\d+)\x00", lambda m: code[int(m[1])], text), count


def gate(text):
    """大腦的回覆 → (要送的正文, 資訊)。資訊：silent（這輪不說話）、dropped（拿掉幾張工具參數清單）、stripped（拿掉幾處標記）。"""
    raw = str(text or "")
    if SILENT.match(raw):
        return "", {"silent": True, "dropped": 0, "stripped": 0}
    body, stripped = strip_markers(raw)
    body = SILENT_ANY.sub("", body)  # 句中夾著的 [SILENT]：記號本身不能念出來
    out, args = _strip_args(body)
    rules = ["LEAK_PROTOCOL"] * stripped + ["LEAK_TOOL_ARGS"] * args
    if rules:
        try:
            import guard_events
            guard_events.note_many(rules, "leak", "rewrite", "xl_spoken")
        except Exception:  # noqa: BLE001  紀錄失敗不影響送出
            pass
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, {"silent": not out, "dropped": args, "stripped": stripped}

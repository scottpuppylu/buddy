"""把 Markdown 回覆轉成聊天軟體好讀的文字。

只用標準庫。for_line() 是純函式：不讀檔、不打網路、不寫 log、不改全域狀態；
任何輸入（含奇形怪狀的 sources）都不會拋例外，最壞情況回傳原始內容的安全截斷。
"""

import re

DEFAULT_LIMIT = 100_000   # 只防失控的輸出。一則放幾字、超過幾則改附全文檔，由送出的地方切（transport.document）
MAX_SOURCES = 8
SOURCE_HEADING = "來源："
MAX_TABLE_ROW = 1000

_TICK = chr(96)
_FENCE = _TICK * 3
_FENCE_PATTERN = r"^[ \t]*(?:" + re.escape(_FENCE) + r"|~~~)"
_FENCE_BLOCK = re.compile(
    _FENCE_PATTERN + r"[^\n]*\n(.*?)^[ \t]*(?:" + re.escape(_FENCE) + r"|~~~)[ \t]*$",
    re.MULTILINE | re.DOTALL,
)
_FENCE_LINE = re.compile(_FENCE_PATTERN + r"[^\n]*$", re.MULTILINE)
_INLINE_CODE = re.compile(_TICK + r"([^" + _TICK + r"\n]+)" + _TICK)
_MD_LINK = re.compile(
    r"(!?)\[([^\]\n]*)\]\(\s*(?:<([^>\n]*)>|([^()\s]*(?:\([^()\s]*\)[^()\s]*)*))(?:\s+[\x22\x27][^\x22\x27\n]*[\x22\x27])?\s*\)"
)
_URL = re.compile(r"https?://[^\s<>\x22\x27\u0060]+")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITALIC = re.compile(r"(?<![0-9A-Za-z_*])\*(?![*\s])([^*\n]+?)(?<![*\s])\*(?![0-9A-Za-z_*])")
_UNDERLINE = re.compile(r"(?<![0-9A-Za-z_])__(?![\s_])([^_\n]+?)(?<![\s_])__(?![0-9A-Za-z_])")
_UNDERLINE_KEEP = re.compile(r"[\s\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+")
_QUOTE = re.compile(r"^[ \t]{0,3}(?:>[ \t]?)+")
_LIST = re.compile(r"^[ \t]*[-*+][ \t]+")
_BLANK_RUN = re.compile(r"\n{3,}")
_PLACE_FENCE = "\ue000F{}\ue001"
_PLACE_CODE = "\ue000C{}\ue001"
_PLACE_URL = "\ue000U{}\ue001"

_URL_TRAIL = "）)】」>,.;；。、"


def _protect_fences(text):
    """把程式碼圍欄內容換成單行占位符，避免被其他格式規則改寫。"""
    blocks = []

    def replace(match):
        blocks.append(match.group(1))
        return _PLACE_FENCE.format(len(blocks) - 1)

    text = _FENCE_BLOCK.sub(replace, text)
    text = _FENCE_LINE.sub("", text)
    return text, blocks


def _protect_inline_code(text):
    """把行內程式碼換成占位符，稍後只留下內容。"""
    spans = []

    def replace(match):
        spans.append(match.group(1))
        return _PLACE_CODE.format(len(spans) - 1)

    return _INLINE_CODE.sub(replace, text), spans


def _protect_urls(text):
    """先遮罩裸 URL（含路徑中的 *、__、成對括號與尾端中文標點），強調規則才不會改到它。"""
    urls = []

    def replace(match):
        urls.append(match.group(0))
        return _PLACE_URL.format(len(urls) - 1)

    return _URL.sub(replace, text), urls


def _restore(text, marker, values):
    for index, value in enumerate(values):
        text = text.replace(marker.format(index), value)
    return text


def _convert_links(text):
    """Markdown 連結與圖片轉成「文字（URL）」；支援 URL 內一層成對括號與連結 title。"""

    def replace(match):
        label = match.group(2).strip()
        url = match.group(3)
        if url is None:
            url = match.group(4) or ""
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            return match.group(0)
        if label:
            return label + "（" + url + "）"
        return url

    return _MD_LINK.sub(replace, text)


def _underline_replacement(match):
    """__底線__ 只在內容含中文或空白時轉換，__init__／file__name 這類識別字保留。"""
    inner = match.group(1)
    if _UNDERLINE_KEEP.search(inner):
        return inner
    return match.group(0)


def _is_table_separator(line):
    stripped = line.strip()
    if "-" not in stripped or "|" not in stripped:
        return False
    return all(char in "|-: \t" for char in stripped)


def _is_table_row(line):
    stripped = line.strip()
    return bool(stripped) and "|" in stripped and not _is_table_separator(line)


def _split_cells(line):
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _format_table_row(line):
    cells = _split_cells(line)
    row = "- " + " ｜ ".join(cells)
    if len(row) > MAX_TABLE_ROW:
        row = row[: MAX_TABLE_ROW - 1] + "…"
    return row


def _convert_tables(text):
    """把有分隔線的 Markdown 表格轉成一列一列的好讀文字。"""
    lines = text.split("\n")
    out = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if _is_table_row(line) and index + 1 < len(lines) and _is_table_separator(lines[index + 1]):
            out.append(_format_table_row(line))
            index += 1
            while index < len(lines) and _is_table_separator(lines[index]):
                index += 1
            while index < len(lines) and _is_table_row(lines[index]):
                out.append(_format_table_row(lines[index]))
                index += 1
            continue
        out.append(line)
        index += 1
    return "\n".join(out)


def _convert_lines(text):
    out = []
    for line in text.split("\n"):
        line = _HEADING.sub("", line)
        line = _QUOTE.sub("", line)
        line = _LIST.sub("• ", line)
        out.append(line.rstrip())
    return "\n".join(out)


_LIST_START = re.compile(r"^(?:•|[0-9]{1,3}[.、)）]|[（(][0-9]{1,3}[)）]|[-*+] |\ue000F)")
_SENTENCE_END = "。！？；：:.!?;」』）)】…～~"
_WRAP_MIN = 24
# 路徑／網址類片段（a/b、C:\x、\\server）：這種行通常是一筆一筆的結果，不是被折斷的句子。
_PATHISH = re.compile(r"[A-Za-z]:[\\/]|\S[\\/]|[\\/]\S")
# 「標籤：內容」「標籤 內容」式的欄位行（例如「執行結果 D:/a.py」「狀態：完成」）。
_LABEL_LINE = re.compile(r"^\s*[^\s：:，,。]{1,12}[：:]")


def _keeps_break(previous):
    """上一行是路徑／標籤／以冒號結尾時，不把下一行接上來。"""
    stripped = previous.rstrip()
    return (stripped.endswith(("：", ":")) or bool(_PATHISH.search(stripped))
            or bool(_LABEL_LINE.match(stripped)))


def _reflow(text):
    """修掉手機上莫名其妙的換行：
    1) 清單項目之間多餘的空行去掉；
    2) 模型把同一句硬折成兩行（上一行很長、沒有句末標點、下一行不是清單）就接回去。
    程式碼圍欄已是占位符，不會被動到。"""
    lines = text.split("\n")
    out = []
    for index, line in enumerate(lines):
        if not line.strip():
            before = out[-1] if out else ""
            after = next((item for item in lines[index + 1:] if item.strip()), "")
            if before and after and _LIST_START.match(before.lstrip()) and _LIST_START.match(after.lstrip()) \
                    and not (out and out[-1] == ""):
                continue
            out.append("")
            continue
        previous = out[-1] if out else ""
        if (previous and len(previous) >= _WRAP_MIN and previous[-1] not in _SENTENCE_END
                and not _LIST_START.match(previous.lstrip()) and not _LIST_START.match(line.lstrip())
                and "\ue000" not in previous and "\ue000" not in line
                and not previous.lstrip().startswith("|") and not _keeps_break(previous)):
            glue = " " if previous[-1].isascii() and line.lstrip()[:1].isascii() else ""
            out[-1] = previous + glue + line.strip()
            continue
        out.append(line)
    return "\n".join(out)


def _url_key(url):
    """去重用的 URL 鍵：casefold、去掉尾端標點／括號、尾斜線視為同一個。"""
    return url.rstrip(_URL_TRAIL).casefold().rstrip("/")


def _clean_text(value):
    """只接受非空字串；"None"/"null"/"undefined" 這類字面值視為空。"""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    if text.casefold() in ("none", "null", "undefined"):
        return ""
    return text


def _looks_like_url(value):
    low = value.casefold()
    return low.startswith("http://") or low.startswith("https://")


def _meta_dicts(value):
    """metadata／source 可能是 dict 或 list；回傳其中所有 dict（順序保留）。"""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, dict)]
    return []


def _payload_title_url(payload):
    """從單一 dict 取 (title, url)；name／id 是 URL 時只當 url，不當標題。"""
    title = ""
    for key in ("title", "name"):
        value = _clean_text(payload.get(key))
        if value and not _looks_like_url(value):
            title = value
            break
    url = ""
    for key in ("url", "link", "href"):
        value = _clean_text(payload.get(key))
        if value:
            url = value
            break
    if not url:
        for key in ("name", "id", "source"):
            value = _clean_text(payload.get(key))
            if value and _looks_like_url(value):
                url = value
                break
    return title, url


def _clean_source(item):
    """回傳 (title, url)；無效項目回 None。

    支援 Open WebUI 實際形狀：metadata 清單（可多個候選，分別補 title／url）、
    source dict（name／id 可能是 URL）、頂層 title／name／url、字串 URL 或字串標題；
    document 內容一律不取，標題不可能是字面值 None。
    """
    if isinstance(item, str):
        value = _clean_text(item)
        if not value:
            return None
        if _looks_like_url(value):
            return "", value
        return value, ""
    if not isinstance(item, dict):
        return None
    candidates = []
    for key in ("metadata", "source"):
        candidates.extend(_meta_dicts(item.get(key)))
    candidates.append(item)
    title = ""
    url = ""
    for payload in candidates:
        payload_title, payload_url = _payload_title_url(payload)
        if not title and payload_title:
            title = payload_title
        if not url and payload_url:
            url = payload_url
        if title and url:
            break
    if not title and not url:
        return None
    return title, url


def _is_index_dict(value):
    if not isinstance(value, dict) or not value:
        return False
    return all(isinstance(key, str) and key.isdigit() for key in value)


def _iter_source_items(sources):
    if sources is None:
        return []
    if isinstance(sources, str):
        return [sources]
    if isinstance(sources, dict):
        if _is_index_dict(sources):
            return list(sources.values())
        return [sources]
    try:
        return list(sources)
    except TypeError:
        return []


def _existing_source_urls(body):
    """content 已經有「來源：」段落時，收集其中的 URL 用來去重。"""
    if not body or SOURCE_HEADING not in body:
        return set()
    tail = body[body.rfind(SOURCE_HEADING):]
    return {_url_key(url) for url in _URL.findall(tail)}


def _source_entries(sources, existing):
    entries = []
    seen = set()
    for item in _iter_source_items(sources):
        cleaned = _clean_source(item)
        if cleaned is None:
            continue
        title, url = cleaned
        key = _url_key(url) if url else title.casefold()
        if not key or key in seen or key in existing:
            continue
        seen.add(key)
        entries.append((title, url))
        if len(entries) >= MAX_SOURCES:
            break
    return entries


def _source_section(entries):
    lines = [SOURCE_HEADING]
    for number, (title, url) in enumerate(entries, 1):
        if title and url:
            lines.append(str(number) + ". " + title + " — " + url)
        elif url:
            lines.append(str(number) + ". " + url)
        else:
            lines.append(str(number) + ". " + title)
    return "\n".join(lines)


def _avoid_url_cut(text, cut):
    if cut <= 0:
        return cut
    for match in _URL.finditer(text, 0, min(len(text), cut + 240)):
        if match.start() < cut < match.end():
            return match.start()
    return cut


def _normalize_limit(limit):
    if isinstance(limit, bool):
        return DEFAULT_LIMIT
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return value


def _note_truncate():
    """她的回覆超過上限被截短時，guard_events 記一筆（規則名＋類型，不記內容）。
紀錄失敗不影響轉換。"""
    try:
        import guard_events  # noqa: PLC0415
        guard_events.note("LINE_TEXT_TRUNCATE", "length", "rewrite", "line_text")  # 字被截短＝rewrite
    except Exception:  # noqa: BLE001
        pass


def _truncate(text, limit):
    """截斷到 limit 字元內；優先在換行處切，避免切在 URL 中間。"""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    _note_truncate()
    if limit == 1:
        return "…"
    budget = limit - 1
    cut = text.rfind("\n", 0, budget + 1)
    if cut <= 0:
        cut = budget
    cut = _avoid_url_cut(text, cut)
    if cut <= 0:
        return "…"
    clipped = text[:cut].rstrip(" \t\n（([【")
    if not clipped:
        clipped = text[:budget]
    return clipped + "…"


def _with_sources(body, sources, limit):
    """先算來源段再截正文，來源不會因為正文太長而消失。"""
    entries = _source_entries(sources, _existing_source_urls(body))
    if not entries:
        return _truncate(body, limit)
    section = _source_section(entries)
    separator = "\n\n"
    budget = limit - len(section) - len(separator)
    if budget < 0:
        first = _source_section(entries[:1])
        if len(first) <= limit:
            return first
        return _truncate(first, limit)
    if body:
        body = _truncate(body, budget)
        if not body:
            return section
        combined = body + separator + section
    else:
        combined = section
    if len(combined) <= limit:
        return combined
    return _truncate(combined, limit)


_DSML_BLOCK = re.compile(r"<[｜|]+DSML[｜|]+\s*calls>.*?(?:</[｜|]+DSML[｜|]+\s*calls>|\Z)", re.S)
_DSML_LINE = re.compile(r"^.*[｜|]DSML[｜|].*$\n?", re.M)
# 另一種寫法：<tool_call>{"name": ..., "arguments": ...}</tool_call>
_TOOL_CALL_BLOCK = re.compile(r"<tool_call>.*?(?:</tool_call>|\Z)", re.S)


def _strip_tool_markup(text):
    """模型偶爾把工具呼叫標記當文字吐出來（搜尋全空時），別讓它漏到聊天裡。"""
    if "<tool_call>" in text:
        text = _TOOL_CALL_BLOCK.sub("", text)
    if "DSML" not in text:
        return text
    return _DSML_LINE.sub("", _DSML_BLOCK.sub("", text))


def for_line(content, sources=None, *, limit=DEFAULT_LIMIT):
    """把 Markdown 回覆轉成聊天軟體好讀的文字，附上來源；永不拋錯。"""
    if not isinstance(content, str) or not content.strip():
        return ""
    limit = _normalize_limit(limit)
    if limit <= 0:
        return ""
    content = _strip_tool_markup(content)
    if not content.strip():
        return ""
    try:
        text = content.replace("\r\n", "\n").replace("\r", "\n")
        text, fences = _protect_fences(text)
        text, codes = _protect_inline_code(text)
        text = _convert_links(text)
        text, urls = _protect_urls(text)
        text = _BOLD.sub(r"\1", text)
        text = _UNDERLINE.sub(_underline_replacement, text)
        text = _STRIKE.sub(r"\1", text)
        text = _ITALIC.sub(r"\1", text)
        text = _convert_lines(text)
        text = _convert_tables(text)
        text = _reflow(text)
        text = _BLANK_RUN.sub("\n\n", text)
        text = _restore(text, _PLACE_CODE, codes)
        text = _restore(text, _PLACE_FENCE, fences)
        text = _restore(text, _PLACE_URL, urls)
        text = "\n".join(line.rstrip() for line in text.split("\n")).strip()
        return _with_sources(text, sources, limit)
    except Exception:  # noqa: BLE001 - 永不拋錯
        try:
            fallback = content.replace("\r\n", "\n").replace("\r", "\n").strip()
            return _truncate(fallback, limit)
        except Exception:  # noqa: BLE001
            return ""

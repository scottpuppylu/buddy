"""她的話裡有網址時，由電腦抓標題和縮圖，手機不直接連那個網站。

抄誰：逐跳檢查位址、限時、限大小用 webread_mcp.get（她讀網頁的同一段）；標題、描述、圖用 trafilatura.extract_metadata
（Apache-2.0，她讀網頁本來就在用）。抓不到就沒有卡：字早就送到了，裡面的網址照樣能點。"""
import logging

import line_guard
import webread_mcp

LOG = logging.getLogger("xl_app")
TAIL = ".,!?;:'\"*_~！？；：、…"  # 句尾的標點不算網址
PICTURES = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"GIF8", "image/gif"))
TITLE, ABOUT = 120, 160


def first(text):
    """第一個網址；沒有回 ""。"""
    found = line_guard.URL.search(text or "")
    return found.group().rstrip(TAIL) if found else ""


def _get(url):
    """只讀公網；一則訊息不能讓電腦去碰家裡的機器（每一跳、縮圖也一樣）。擋下記一筆，不記網址。"""
    rule = webread_mcp.outbound_rule(url)
    if rule:
        webread_mcp.note_event(rule, "url", "block", "app.link")
        raise webread_mcp.FetchError("網址裡有不能送出去的東西")
    try:
        return webread_mcp.get(url, where="app.link")
    except webread_mcp.InsideAddress:
        webread_mcp.note_event("app_link", "inside", "block", "app.link")
        raise


def _picture(url):
    """縮圖 → (種類, 內容)；拿不到、太大、不是圖回 None，卡片照樣有標題。"""
    try:
        _, _, data, cut = _get(url)
    except webread_mcp.FetchError as exc:
        LOG.info("link picture skipped (%s)", exc)
        return None
    if cut:
        return None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", data
    return next(((mime, data) for head, mime in PICTURES if data.startswith(head)), None)


def look(url):
    """→ {"title", "site", "about", "image": (種類, 內容) 或 None}；沒有標題、讀不到回 None。會等網路，放在執行緒裡跑。"""
    lib = webread_mcp._trafilatura()
    if lib is None:
        return None
    try:
        final, headers, body, _ = _get(url)
        page = webread_mcp.page_source(headers, body)
        found = lib.extract_metadata(page, default_url=final, extensive=False) if page else None
    except webread_mcp.FetchError as exc:
        LOG.info("link card skipped (%s)", exc)
        return None
    except Exception as exc:  # noqa: BLE001 - 壞掉的網頁：沒有卡就好
        LOG.info("link card skipped (%s)", type(exc).__name__)
        return None
    title = " ".join((found and found.title or "").split())[:TITLE]
    if not title:
        return None
    return {"title": title, "site": (found.sitename or webread_mcp._host(final))[:TITLE],
            "about": " ".join((found.description or "").split())[:ABOUT],
            "image": _picture(found.image) if found.image else None}

"""搜尋結果整理成給她看的樣子。純函式，只用標準函式庫（webread_mcp 用 python -I 跑）。

- 不刪結果、不替她排好壞；同一篇的多個版本合成一筆，其他版本的網址照列。
- 「官方／媒體／論文／論壇／百科」只照網域這個事實標，認不出來就不標，不從內容猜。
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

_KINDS = (
    ("論文", "doi.org pmc.ncbi.nlm.nih.gov pubmed.ncbi.nlm.nih.gov ncbi.nlm.nih.gov europepmc.org arxiv.org biorxiv.org medrxiv.org "
             "sciencedirect.com psycnet.apa.org springer.com nature.com science.org wiley.com tandfonline.com sagepub.com jstor.org "
             "academic.oup.com cambridge.org plos.org frontiersin.org mdpi.com peerj.com cell.com pnas.org semanticscholar.org "
             "openalex.org scispace.com researchgate.net core.ac.uk airitilibrary.com ndltd.ncl.edu.tw dl.acm.org ieeexplore.ieee.org"),
    ("媒體", "cna.com.tw pts.org.tw udn.com ltn.com.tw chinatimes.com ettoday.net storm.mg twreporter.org cw.com.tw bnext.com.tw "
             "ithome.com.tw technews.tw setn.com tvbs.com.tw ttv.com.tw ftvnews.com.tw ctee.com.tw nownews.com newtalk.tw mirrormedia.mg "
             "businessweekly.com.tw rti.org.tw cts.com.tw ebc.net.tw businesstoday.com.tw cnyes.com news.yahoo.com stock.yahoo.com "
             "sports.yahoo.com reuters.com apnews.com bbc.com bbc.co.uk nytimes.com theguardian.com cnn.com bloomberg.com "
             "washingtonpost.com wsj.com ft.com theverge.com arstechnica.com techcrunch.com wired.com nhk.or.jp"),
    ("論壇", "ptt.cc dcard.tw mobile01.com reddit.com stackoverflow.com stackexchange.com news.ycombinator.com quora.com threads.net "
             "threads.com facebook.com x.com twitter.com instagram.com bahamut.com.tw gamer.com.tw zhihu.com"),
    ("百科", "wikipedia.org baike.baidu.com britannica.com"),
)
KINDS = {host: kind for kind, hosts in _KINDS for host in hosts.split()}
_GOV = re.compile(r"(?:^|\.)(?:gov|gov\.[a-z]{2}|gob\.[a-z]{2}|gouv\.fr|go\.jp|europa\.eu|who\.int)$")
_TRACK = re.compile(r"^(?:utm_\w+|fbclid|gclid|ref|ref_src|from|via|trk|srsltid)$", re.I)
_DOI = re.compile(r"10\.\d{4,9}/[^\s?#&]+", re.I)
_TAIL = re.compile(r"\s*(?:[|｜]|\s[-–—]\s).{1,24}$")
_DATE = re.compile(r"(?<!\d)(20\d{2})([-/]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])(?=\D|\d{3,4}(?!\d))")
SAME_TITLE = 10     # 標題至少這麼長、整句一樣，才可能是同一篇轉載（「首頁」「今日新聞」這種不算）
SNIPPET = 320       # 一段引文最多給幾個字


def host_of(url):
    try:
        return (urlsplit(str(url)).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def kind_of(url):
    host = host_of(url)
    parts = host.split(".")
    for i in range(len(parts) - 1):
        kind = KINDS.get(".".join(parts[i:]))
        if kind:
            return kind
    return "官方" if _GOV.search(host) else ""


def doi_of(url):
    got = _DOI.search(unquote(str(url or "")))
    return got.group(0).rstrip(".,;/").lower() if got else ""


def key_of(url):
    """同一頁的不同寫法（http/https、www、m.、追蹤碼、結尾斜線、#）算同一個。"""
    try:
        parts = urlsplit(str(url or ""))
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACK.match(k)])
    except ValueError:
        return str(url or "")
    host = re.sub(r"^(?:www|m|mobile|amp)\.", "", (parts.hostname or "").lower())
    return host + unquote(parts.path).rstrip("/") + ("?" + query if query else "")


def date_in(url, now=None):
    """網址裡寫明的日期（新聞站常見）；未來的、不成日期的不算。"""
    latest = datetime.fromtimestamp(time.time() if now is None else now) + timedelta(days=1)
    for got in _DATE.finditer(unquote(str(url or ""))):
        try:
            day = datetime(int(got.group(1)), int(got.group(3)), int(got.group(4)))
        except ValueError:
            continue
        if day <= latest:
            return day.strftime("%Y-%m-%d")
    return ""


def _title_key(title):
    return re.sub(r"[\W_]+", "", _TAIL.sub("", str(title or ""))).casefold()


def _same(a, b):
    if key_of(a["url"]) == key_of(b["url"]) or (doi_of(a["url"]) and doi_of(a["url"]) == doi_of(b["url"])):
        return True
    title = _title_key(a.get("title"))
    return (len(title) >= SAME_TITLE and title == _title_key(b.get("title")) and host_of(a["url"]) != host_of(b["url"])
            and (not a.get("date") or not b.get("date") or a["date"][:10] == b["date"][:10]))


def merge(rows):
    """同一篇合成一筆：留排在前面的那個版本，其他版本的網址放 also；引文、日期前面那筆沒有就用後面的補。順序不變。"""
    out = []
    for row in rows:
        row = {"title": "", "date": "", "quotes": [], **row, "also": list(row.get("also") or [])}
        twin = next((r for r in out if _same(r, row)), None)
        if twin is None:
            out.append(row)
            continue
        if key_of(twin["url"]) != key_of(row["url"]) and row["url"] not in twin["also"]:
            twin["also"].append(row["url"])
        twin["date"] = twin["date"] or row["date"]
        twin["quotes"] = twin["quotes"] or row["quotes"]
    return out


def in_range_first(rows, time_range, now=None):
    """她指定了時間：範圍內的排前面，沒寫日期的其次，更早的放最後（不刪）。"""
    days = {"day": 1, "week": 7, "month": 31, "year": 366}.get(time_range)
    if not days:
        return rows
    since = datetime.fromtimestamp(time.time() if now is None else now) - timedelta(days=days + 1)
    return sorted(rows, key=lambda r: 1 if not r.get("date") else 0 if r["date"] >= since.strftime("%Y-%m-%d")[:len(r["date"])] else 2)


def _line(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def show(rows, limit=8, fact=lambda url: "", head="", now=None):
    """一筆一段：[n] 標題｜網址｜日期｜類別、頁面原文、讀過或讀不到的事實。"""
    blocks = [head] if head else []
    for n, row in enumerate(rows[:limit], 1):
        lines = ["｜".join(x for x in (f"[{n}] {_line(row.get('title')) or '（無標題）'}", row["url"],
                                       row.get("date") or date_in(row["url"], now) or "日期不明", kind_of(row["url"])) if x)]
        lines += [quote if len(quote) <= SNIPPET else quote[:SNIPPET] + "…" for quote in map(_line, row.get("quotes") or []) if quote]
        if row.get("also"):
            lines.append("同一篇也在：" + "　".join(row["also"][:3]))
        said = next((s for s in map(fact, [row["url"], *(row.get("also") or [])]) if s), "")
        if said:
            lines.append(said)
        blocks.append("\n".join(lines))
    if len(rows) > limit:
        blocks.append(f"（還有 {len(rows) - limit} 筆沒列：" + "　".join(r["url"] for r in rows[limit:limit + 5]) + "）")
    return "\n\n".join(blocks)

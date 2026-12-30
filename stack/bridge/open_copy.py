"""讀不到的頁，幫她查同一篇有沒有公開版本。只給網址，讀不讀由她決定；只用標準函式庫。

- 論文：用網址裡的 DOI 查 OpenAlex（作者網頁、學校典藏庫、PMC 都在裡面）；ScienceDirect 的編號先用 Crossref 換成 DOI；
  PubMed 的編號用 Europe PMC 換。都是免金鑰的公開 API，用同一個老實的 User-Agent。
- 頁面不見了（404、410、網站連不上）：查網頁庫存（archive.org）。
- 網站擋自動讀取的一般網頁（403 那種）不翻庫存：那是繞過人家的意思。
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from urllib.parse import quote, urlsplit

import web_results

LOG = logging.getLogger("open_copy")
UA = "BuddyReader/1.0 (personal assistant; +local)"
TIMEOUT, TOTAL = 6.0, 12.0
GONE = re.compile(r"HTTP (?:404|410)|連不上網站|找不到")
_PII = re.compile(r"/pii/(S?[0-9X]{16,17})", re.I)
_PMID = re.compile(r"(?:pubmed\.ncbi\.nlm\.nih\.gov/|europepmc\.org/(?:article|abstract)/MED/)(\d{4,9})", re.I)


def _json(url, timeout):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout) as reply:  # noqa: S310  # 網址都寫死 https
        return json.loads(reply.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))


def _doi(url, left):
    doi = web_results.doi_of(url)
    if doi:
        return re.sub(r"/(?:full|pdf|abstract|epdf|html)$", "", doi)
    pii = _PII.search(url)
    if pii:
        got = _json("https://api.crossref.org/works?rows=1&select=DOI&filter=alternative-id:" + quote(pii.group(1)), left())
        items = (got.get("message") or {}).get("items") or []
        return items[0].get("DOI", "") if items else ""
    pmid = _PMID.search(url)
    if pmid:
        got = _json("https://www.ebi.ac.uk/europepmc/webservices/rest/search?format=json&query=ext_id:"
                    + pmid.group(1) + "%20src:med", left())
        items = (got.get("resultList") or {}).get("result") or []
        return items[0].get("doi", "") if items else ""
    return ""


def _paper(url, left):
    doi = _doi(url, left)
    if not doi:
        return ""
    got = _json("https://api.openalex.org/works/doi:" + quote(doi, safe="/")
                + "?select=title,publication_year,open_access,locations", left())
    name = f"〈{got.get('title')}〉（{got.get('publication_year')}，doi {doi}）" if got.get("title") else f"doi {doi}"
    own, seen = web_results.host_of(url), []
    for place in got.get("locations") or []:
        link = (place or {}).get("pdf_url") or (place or {}).get("landing_page_url")
        if place.get("is_oa") and link and web_results.host_of(link) != own and link not in seen:
            seen.append(link)
    if seen:
        return f"同一篇 {name} 的公開版本：" + "　".join(seen[:3])
    if got.get("title"):
        return f"這是 {name}；OpenAlex 上查不到公開全文，全文要訂閱或登入才看得到"
    return ""


def _archived(url, left):
    got = _json("https://archive.org/wayback/available?url=" + quote(url.split("?")[0], safe=""), left())
    shot = ((got.get("archived_snapshots") or {}).get("closest")) or {}
    if not shot.get("available") or not str(shot.get("url") or "").startswith("http"):
        return ""
    stamp = str(shot.get("timestamp") or "")
    day = f"（{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]} 存的）" if len(stamp) >= 8 else ""
    return f"網頁庫存有這頁的舊版本{day}：" + re.sub(r"^http:", "https:", shot["url"])


def find(url, reason=""):
    """一行事實；沒有、查不到、太慢都回空字串，不丟例外。"""
    url = str(url or "")
    host = (urlsplit(url).hostname or "") if "//" in url else ""
    if "." not in host or re.fullmatch(r"[\d.]+", host) or host.endswith((".local", ".lan", ".internal")):
        return ""  # 家裡、這台電腦的網址不拿去外面查
    end = time.monotonic() + TOTAL

    def left():
        rest = min(TIMEOUT, end - time.monotonic())
        if rest <= 0.2:
            raise TimeoutError
        return rest
    try:
        said = _paper(url, left)
        return said or (_archived(url, left) if GONE.search(reason) else "")
    except Exception as exc:  # noqa: BLE001 - 查不到公開版本不影響「讀不到」這個回答
        LOG.info("open copy lookup failed (%s)", type(exc).__name__)
        return ""

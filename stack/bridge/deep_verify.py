"""深查引文驗證：研究員交回的「原文」必須真的出現在來源網頁裡，由程式比對，不靠模型自評。

對標 Anthropic Citations（cited_text 一定取自來源原文）、ALCE 引用精確度、RARR（先查證再修稿）：
模型轉述可能錯、網址可能亂給，所以每條引句都回到網頁全文去找。
深查引擎（受限 DSH 研究員，deep_dsh.py）的最後一則訊息是 JSON {"claims":[{"text","sources":[{"url","quote"}]}]}，
  webread MCP 抓過的頁面全文存在 cache，沒有的才由橋接重新抓。
橋接重抓一律走 webread_mcp.check_url（擋 127.0.0.1、內網、metadata 位址；每次轉址都重查）。
"""
from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import re
import unicodedata
from pathlib import Path

LOG = logging.getLogger("deep_verify")

MIN_QUOTE = 8            # 正規化後少於 8 個字的引句不算數（太短，什麼頁面都對得上）
NEAR_RATIO = 0.9         # 對不上原文時，相似度 ≥0.9 的區段算「近似」
MIN_KEEP_RATIO = 0.5     # 保留比例低於這個就標「查證不足」（設定頁可調）
FETCH_PARALLEL = 6
FETCH_BUDGET = 45.0      # 橋接重抓頁面的總時限（秒）
URL_RE = re.compile(r"https?://[^\s)\]）」>，、。；]+")
QUOTE_MARKS = "\"'“”‘’「」『』《》〈〉`"
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
YEAR = re.compile(r"^(19|20)\d\d$")


def normalize(text):
    """NFKC（全形半形統一）、去引號、去所有空白、英文小寫：網頁抽出來的文字常在句中斷行。"""
    text = unicodedata.normalize("NFKC", text or "")
    text = text.translate({ord(c): None for c in QUOTE_MARKS})
    return re.sub(r"\s+", "", text).lower()


def quote_match(quote, page):
    """回傳 "exact"／"near"／None。page 要先 normalize。"""
    q = normalize(quote)
    if len(q) < MIN_QUOTE or not page:
        return None
    if q in page:
        return "exact"
    # 近似：用引句頭、中、尾各 6 個字當錨點找候選區段，再算相似度（避免對整頁跑 difflib）
    size = len(q)
    anchors = {q[:6], q[size // 2 - 3:size // 2 + 3], q[-6:]}
    best = 0.0
    for anchor in anchors:
        if len(anchor) < 6:
            continue
        offset = q.find(anchor)
        start = page.find(anchor)
        tries = 0
        while start != -1 and tries < 20:
            begin = max(0, start - offset)
            window = page[begin:begin + size + 8]
            blocks = difflib.SequenceMatcher(None, q, window, autojunk=False).get_matching_blocks()
            best = max(best, sum(block.size for block in blocks) / size)  # 引句有多少比例照原樣出現
            if best >= NEAR_RATIO:
                # 近似只容許文字小差異：引句裡的數字一個都不能是網頁上沒有的（防「2.35%」冒充「2.33%」）。
                # 比完整的數字，不比子字串：「2.3」不能靠網頁上的「2.33」過關；網頁寫「29,500」也認得「29500」。
                return "near" if numbers(q) <= numbers(page) else None
            start = page.find(anchor, start + 1)
            tries += 1
    return None


def numbers(text):
    return {n.replace(",", "") for n in NUMBER.findall(unicodedata.normalize("NFKC", text or ""))}


CN_DIGIT = {"0": "〇零", "1": "一", "2": "二兩", "3": "三", "4": "四", "5": "五", "6": "六", "7": "七", "8": "八", "9": "九"}


def numbers_supported(claim, quote, page):
    """主張裡的數字要出現在引句裡。年份和兩位數以內的整數（月、日、名次）可以出現在頁面任何地方：
    文章日期和期別常不在引句那一句；金額、百分比、小數一定要在引句裡。
    都是比完整的數字（「50」不能靠「1500」過關）；個位數在引句裡寫成國字（「三年」）也算。"""
    in_quote = numbers(quote)
    on_page = None
    for value in numbers(claim):
        if value in in_quote:
            continue
        if len(value) == 1 and any(char in (quote or "") for char in CN_DIGIT[value]):
            continue
        if YEAR.match(value) or (value.isdigit() and len(value) <= 2):
            if on_page is None:
                on_page = numbers(page)
            if value in on_page:
                continue
        return False
    return True


def parse_result(text):
    """從模型最後一則訊息取出 JSON 物件（容忍 ```json 包裝和前後說明）。"""
    if not isinstance(text, str):
        raise ValueError("no text")
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = body.find("{"), body.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no json object")
    data = json.loads(body[start:end + 1])
    if not isinstance(data, dict) or not isinstance(data.get("claims"), list):
        raise ValueError("no claims")
    return data


def verify_claims(data, pages, min_ratio=MIN_KEEP_RATIO):
    """data：parse_result 的結果；pages：{url: 正規化前的全文}。
    回傳 {"claims": 通過的主張（每個 source 標 match）, "dropped": 沒通過的, "ratio", "status"}。"""
    norm = {url: normalize(text) for url, text in pages.items()}
    kept, dropped = [], []
    for claim in data.get("claims") or []:
        if not isinstance(claim, dict) or not str(claim.get("text") or "").strip():
            continue
        good = []
        for source in claim.get("sources") or []:
            if not isinstance(source, dict):
                continue
            url, quote = str(source.get("url") or ""), str(source.get("quote") or "")
            page = norm.get(url, "")
            match = quote_match(quote, page)
            if match and numbers_supported(claim["text"], quote, page):
                good.append({**source, "match": match})
        if good:
            kept.append({**claim, "sources": good})
        else:
            dropped.append(claim)
    total = len(kept) + len(dropped)
    ratio = len(kept) / total if total else 0.0
    status = "none" if not kept else ("weak" if ratio < min_ratio else "ok")
    return {"claims": kept, "dropped": dropped, "ratio": round(ratio, 2), "status": status}


# ── 成稿再核對：稿裡的數字和肯定／否定要對得上已讀到的正文 ──────

# 半形 ? ! 後面接空白或結尾才算斷句，網址裡的 ?id= 不會被切開
SENTENCE = re.compile(r"(?:[^。！？!?\n]|[!?](?!\s|$))*(?:[。！？\n]|[!?](?=\s|$))?")
NEG_SAFE = re.compile(r"不過|不少|不同|不斷|不僅|不只|不管|不久|不錯|不論|無論|未來|非常|並非常")
NEGATION = re.compile(r"並非|不是|沒有|不|沒|未|無|非")
CORE_DROP = re.compile(r"[，、；：,;:（）()\[\]【】。！？!?…—\-]")
MATCH_MIN = 0.85          # 稿句和正文句扣掉否定詞後有多少比例相同，才算在講同一件事
NUMBER_NOTE = "〔估計：這個數字在已讀到的來源正文裡沒找到〕"
CHECK_MIN = 8             # 扣掉否定詞後少於 8 個字的句子不比（太短，什麼都對得上）


def _core(sentence):
    """(去掉否定詞的句子骨幹, 有沒有否定)。不少、不同、未來這類不是否定的詞先拿掉，免得誤判。"""
    text = NEG_SAFE.sub("", CORE_DROP.sub("", normalize(URL_RE.sub("", sentence))))
    return NEGATION.sub("", text), bool(NEGATION.search(text))


def _evidence(pages):
    """正文切句：[(骨幹, 有沒有否定)]，骨幹太短的不要。"""
    out = []
    for text in pages.values():
        for sentence in SENTENCE.findall(text or ""):
            core, neg = _core(sentence)
            if len(core) >= CHECK_MIN:
                out.append((core, neg))
    return out


def _flipped(core, neg, evidence):
    """正文裡有講同一件事的句子，而且全部都跟稿句的肯定／否定相反 → True。"""
    head, tail = core[:4], core[-4:]
    seen = []
    for other, other_neg in evidence:
        if (head not in other and tail not in other) or len(other) > 3 * len(core):
            continue
        blocks = difflib.SequenceMatcher(None, core, other, autojunk=False).get_matching_blocks()
        if sum(block.size for block in blocks) / len(core) >= MATCH_MIN:
            seen.append(other_neg)
            if other_neg == neg:
                return False
        if len(seen) >= 30:
            break
    return bool(seen)


def recheck_report(report, pages, allowed=""):
    """成稿每一句：數字要在已讀正文（或 allowed，例如他的提問）裡找得到，找不到就在句尾標「估計」；
    肯定／否定跟正文講同一件事的句子相反，就把那句拿掉。回傳 (新稿, 統計)。沒有正文就原樣交回。"""
    stats = {"sentences": 0, "numbers": 0, "flips": 0}
    if not pages or not report:
        return report, {**stats, "skipped": True}
    known = set()
    for text in list(pages.values()) + [allowed]:
        known |= numbers(text)
    evidence = _evidence(pages)
    out = []
    for sentence in SENTENCE.findall(report):
        if not sentence:
            continue
        body = sentence.rstrip("\n")
        core, neg = _core(body)
        if len(core) >= CHECK_MIN:
            stats["sentences"] += 1
            if _flipped(core, neg, evidence):
                stats["flips"] += 1
                out.append(sentence[len(body):])  # 只留換行，句子拿掉
                continue
        missing = [v for v in numbers(URL_RE.sub("", body)) if v not in known and len(v) > 2 and not YEAR.match(v)]
        if missing and not body.startswith(("http", "——", "・", "🔎")):
            stats["numbers"] += len(missing)
            end = len(body.rstrip("。！？!?"))
            sentence = body[:end] + NUMBER_NOTE + body[end:] + sentence[len(body):]
        out.append(sentence)
    return "".join(out), stats


def recheck_note(stats):
    """註腳一行；沒跑或沒發現就不寫。"""
    if not stats or stats.get("skipped") or not (stats.get("numbers") or stats.get("flips")):
        return ""
    parts = []
    if stats.get("numbers"):
        parts.append(f"{stats['numbers']} 個數字在來源正文找不到，已標成估計")
    if stats.get("flips"):
        parts.append(f"{stats['flips']} 句肯定／否定跟來源相反，已拿掉")
    return "成稿再對一次已讀到的正文：" + "；".join(parts) + "。"


# ── 取頁面：先看 webread 的 cache，沒有再由橋接安全地重抓 ──────────

def cache_file(cache_dir, url):
    return Path(cache_dir) / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")


def cached_page(cache_dir, url):
    if not cache_dir:
        return None
    try:
        return json.loads(cache_file(cache_dir, url).read_text(encoding="utf-8")).get("text")
    except (OSError, ValueError, AttributeError):
        return None


async def fetch_page(url):
    """橋接端重抓，直接用 webread_mcp.fetch_page：DNS 解析後擋內網、連線釘在檢查過的 IP（防 DNS rebinding）、
    每次轉址都重查，跟 DSH 研究員那邊同一套。回傳純文字或 None。"""
    import webread_mcp

    try:
        page = await asyncio.to_thread(webread_mcp.fetch_page, url)
    except webread_mcp.FetchError as exc:
        LOG.info("verify fetch refused (%s)", exc)
        return None
    return page.get("text") or None


async def load_pages(http, urls, cache_dir=None, budget=FETCH_BUDGET):
    """{url: text}；cache 有的直接用，其餘平行重抓，整體不超過 budget 秒（抓不到的就不在結果裡）。
    http 是 None 時只看 cache（測試、或呼叫端不想連網）。"""
    pages, missing = {}, []
    for url in dict.fromkeys(urls):
        text = cached_page(cache_dir, url)
        if text:
            pages[url] = text
        else:
            missing.append(url)
    if not missing or http is None:
        return pages
    gate = asyncio.Semaphore(FETCH_PARALLEL)

    async def one(url):
        async with gate:
            try:
                text = await fetch_page(url)
            except Exception as exc:  # noqa: BLE001 - 抓不到就當沒證據
                LOG.info("verify fetch failed (%s)", type(exc).__name__)
                return
            if text:
                pages[url] = text

    tasks = [asyncio.create_task(one(url)) for url in missing]
    done, pending = await asyncio.wait(tasks, timeout=budget)
    for task in pending:
        task.cancel()
    return pages

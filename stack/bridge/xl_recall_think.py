"""她開口前先在心裡想一下「這跟我記得的哪件事有關」（她本人想：設定頁選的模型＋她的人設）。

一次呼叫想兩件事：①他這句在講什麼、可能跟哪件事有關 ②眼前這幾條記憶，想起來會不會讓她這次回得更好（score，決定帶不帶）。
每條要她連同裡面的幾個字一起抄：只寫編號時，她常給到跟這句無關的那條；要抄字，她就得真的看著那條寫。
記憶排兩種順序、同時問兩次，分數取平均（Permutation Self-Consistency，arXiv 2310.07712）：一次裡碰巧給高分的會被拉下來。
Sonnet 也問兩次：量過只問一次、單獨一次要 HER_YES_ONCE 分才帶，都會少想到幾題。
xl-host 挑候選、交給 bridge 送出去（金鑰在那邊）；評測用同一份問法。
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
import urllib.request

LOG = logging.getLogger("line.xl_recall_think")

HIS, HERS = 30, 8     # 給她看的候選：他的和兩人的前幾條、她自己的前幾條
LINE = 160            # 一條記憶最多給她看幾字
TALK = 1500           # 前幾句＋這句最多幾字
SAME = 0.6            # 抄歪了：至少六成的二字詞在那條裡才算
MAX_TOKENS = 700

_HEAD = "他剛傳來一句，你還沒開始回。先在心裡想一下就好：這段他看不到，不要寫回話，也不要照平常聊天的格式。\n\n"
_SCORE = """第一件：他這句在講什麼、可能跟哪件事有關？寫一句，30 字以內。

第二件：看【記憶】裡哪幾條跟他這句話有關，最多 5 條，每條給 0～100 分，分數＝想起它會讓你這次回得更好的程度：
- 90 以上：不想起來就會答錯，或會漏掉很重要的事。
- 60 左右：想起來會讓你更懂他現在的狀況。
- 30 左右：同一個話題，但想不想起來都一樣回。
- 10 以下：只是用字像。
每條寫三樣：它前面的編號、從那一條裡原封不動抄 4～8 個字、分數。"""
LAST = "（還沒輪到你回話。照上面說的先想，只寫那一個 JSON，第一個字就是 {）"  # 沒有這句，她偶爾會直接回起話來
PROMPT = _HEAD + _SCORE + '\n\n只回一個 JSON，不要其他字：{"now": "", "score": [[編號, "抄的字", 分數]]}'


def message(talk, memories):
    """memories：這次的候選（照給她看的順序，編號從 1 起）。"""
    return "\n\n".join(["【記憶】\n" + "\n".join(f"{i}. {' '.join(str(m).split())[:LINE]}" for i, m in enumerate(memories, 1)),
                        "【剛剛的對話】\n" + str(talk or "")[-TALK:], LAST])


def _key(text):
    return "".join(c for c in str(text or "").casefold() if c.isalnum())


def which(number, quote, keys):
    """她寫的編號＋抄的字 → 真的是第幾條（從 0 起）；認不出回 None。兩個對不上時以抄的字為準，只比對字在不在那條裡。"""
    index, said = number - 1, _key(quote)
    if len(said) < 2:
        return None
    if 0 <= index < len(keys) and said in keys[index]:
        return index
    for i, text in enumerate(keys):
        if said in text:
            return i
    pairs = {said[i:i + 2] for i in range(len(said) - 1)}  # 抄歪一兩個字
    share = [sum(p in text for p in pairs) / len(pairs) for text in keys]
    best = max(range(len(keys)), key=lambda i: (share[i], i == index), default=None)
    return best if best is not None and share[best] >= SAME else None


def parse(text, memories):
    """她的回答 → {"score": [(第幾個候選，從 0 起, 分數)]}；看不懂回 None（呼叫端用不叫模型的替補）。memories＝給她看的那幾條。"""
    match = re.search(r"\{.*\}", str(text or ""), re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    keys, score = [_key(m) for m in memories], {}
    for row in data.get("score") or ():
        try:
            number, quote, value = int(row[0]), row[1], float(row[2])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        index = which(number, quote, keys)
        if index is not None:
            score[index] = max(score.get(index, 0.0), min(100.0, value))
    return {"score": list(score.items())}


def orders(count):
    """兩次給她看的順序：第一次照原來的，第二次換一種（同樣條數每次都一樣，查得回來）。"""
    first, second = list(range(count)), list(range(count))
    random.Random(39).shuffle(second)
    return first, second


def together(answer, memories):
    """ask() 回的（兩次的原文，一個 JSON 陣列）合起來 → {"score": [(第幾個候選，從 0 起, 平均分)], "asked": 讀得懂的有幾次}；都看不懂回 None。沒寫到的那次算 0 分。"""
    try:
        texts = json.loads(answer)
    except (TypeError, ValueError):
        return None
    if not isinstance(texts, list):
        return None
    total, asked = {}, 0
    for text, order in zip(texts, orders(len(memories))):
        got = parse(text, [memories[i] for i in order])
        if got is None:
            continue
        asked += 1
        for index, value in got["score"]:
            total[order[index]] = total.get(order[index], 0.0) + value
    return {"score": [(i, value / asked) for i, value in total.items()], "asked": asked} if asked else None


# ---------- xl-host 這邊：請 bridge 送出去 ----------

SECONDS = 5.0         # 最多等她幾秒（平常 1.5 秒）；沒等到就用不叫模型的替補
PATH = "/xl/recall/think"
BRIDGE = "http://127.0.0.1:18791"


class Asker:
    """think(talk, memories) → {"score", "asked"} 或 None。模型的金鑰只有 bridge 有，所以由它送。內容不記、不寫檔。"""

    def __init__(self, token, url=BRIDGE):
        self.url, self._token = url.rstrip("/") + PATH, token
        self.last = {}  # 上一次花幾毫秒、成不成（量延遲用，沒有內容）

    def __call__(self, talk, memories):
        start, why = time.perf_counter(), "ok"
        request = urllib.request.Request(
            self.url, data=json.dumps({"talk": talk, "memories": memories}, ensure_ascii=False).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._token}"})
        got = None
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=SECONDS + 1) as response:
                got = together(json.loads(response.read()).get("text"), memories)
            why = "ok" if got else "unreadable"
        except Exception as exc:  # noqa: BLE001 - 她這次沒想成：用替補，不拖住回話
            why = f"{type(exc).__name__} {getattr(exc, 'code', '')}".strip()
        self.last = {"ms": round((time.perf_counter() - start) * 1000), "why": why}
        if got is None:
            LOG.warning("xl_recall_think: no answer this turn (%s, %d ms); using the ranking without her score", why, self.last["ms"])
        return got


# ---------- bridge 這邊：用她現在的模型和人設問（兩種順序同時送） ----------

class Skipped(Exception):
    """這個月的花費到上限了，這次不問。"""


async def ask(webui, talk, memories):
    """回她兩次寫的原文，包成一個 JSON 陣列（沒回來的那次是空字串；兩次都沒回來就照丟錯誤）。花費照她現在用的模型記在「開口前想一想」；到月上限就不問。"""
    import line_spend  # noqa: PLC0415
    import xl_persona  # noqa: PLC0415
    import xl_quick  # noqa: PLC0415
    if line_spend.stopped(webui, xl_quick.housekeeping_model(webui, None, True, "recall")):
        line_spend.note_skip(webui, "recall")
        raise Skipped

    def quick(model):  # 盡量不想（想了要多等 2 秒，沒有比較準）；人設＋說明那段 5 分鐘內不重算錢；記憶和對話每次都不一樣，不寫快取
        params = xl_quick.least_thinking(model)
        return {**params, "custom_params": {**(params.get("custom_params") or {}), "buddy_cache_ttl": "5m", "buddy_cache_only": "system"}}

    async def once(order):
        choice = await xl_quick.ask_quick(
            webui, "recall", [{"role": "system", "content": xl_persona.current()}, {"role": "system", "content": PROMPT},
                              {"role": "user", "content": message(talk, [memories[i] for i in order])}],
            MAX_TOKENS, timeout=SECONDS, purpose="ob-recall", think=quick)
        return str((choice.get("message") or {}).get("content") or "")
    got = await asyncio.gather(*map(once, orders(len(memories))), return_exceptions=True)
    if all(isinstance(x, BaseException) for x in got):
        raise got[0]
    return json.dumps(["" if isinstance(x, BaseException) else x for x in got], ensure_ascii=False)

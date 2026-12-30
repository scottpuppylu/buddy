"""他說一句話，她會想起什麼（xl-host 每輪用一次）。

1. 前幾句＋這句拿去比整個記憶池（意思＋字面），挑出候選：他的和兩人的前 30 條、她自己的前 8 條。
2. 她本人先在心裡想一下（xl_recall_think，設定頁選的模型＋她的人設）：眼前哪幾條想起來有用，各給幾分（換順序問兩次取平均）。
3. 她給到 rank.HER_YES 分的就帶，最多 3 條；帶不帶由她說了算，程式的分數只用來挑候選和排同分的。帶進去之後要不要提，回話的她自己決定。

她那次沒答上來（逾時、沒開、到花費上限）就只用第 1 步的排名和門檻；向量也沒有，字面特別突出的才帶一條，她還是能自己翻。
不刪、不藏、不照時間降權。每次怎麼決定的記一行 log（只有編號和數字，沒有內容）。
"""
from __future__ import annotations

import logging
import random
import re

import xl_recall_rank as rank
import xl_recall_think

LOG = logging.getLogger("line.xl_recall_find")
TALK_LINES = 4        # 這句之前最多看幾句
TALK_SECONDS = 3600   # 隔更久的算另一次聊天，不當成「前幾句」
TALK_CLIP = 200       # 前面的一句最多幾字
_OLD_SAID = re.compile(r"我以前(.+?)（後來改口了")


def key(text):
    return "".join(c for c in str(text or "").casefold() if c.isalnum())


def talk(query, before=(), now=None):
    """「前幾句＋這句」，一句一行，這句在最後。before＝之前的話（xl_rotate.Said：(role, text)，帶 .at），舊的在前。"""
    if now is not None:
        before = [b for b in before or () if now - float(getattr(b, "at", 0) or 0) <= TALK_SECONDS]
    lines = [" ".join(str((b[1] if isinstance(b, tuple) else getattr(b, "text", b)) or "").split())[-TALK_CLIP:] for b in list(before or ())[-TALK_LINES:]]
    return "\n".join([x for x in lines if x] + [str(query or "").strip()])


def candidates(pool, seen=()):
    """這個會話帶過的不再帶；她改口過的，舊說法那條不帶（改口那條寫著以前怎麼說）。"""
    olds = {k for m in pool for hit in [_OLD_SAID.search(str(m.get("content") or ""))] if hit for k in [key(hit.group(1))] if k}
    out = []
    for memory in pool:
        content = str(memory.get("content") or "")
        if not content.strip() or str(memory.get("id")) in seen:
            continue
        if olds and "我以前" not in content and any(old in key(content) for old in olds):
            continue
        out.append(memory)
    return out


def _hers(memory):
    return str(memory.get("path") or "").startswith("line/self")


def _short_list(pool, scores):
    order = sorted(range(len(pool)), key=lambda i: -scores[i])
    chosen = [i for i in order if not _hers(pool[i])][:xl_recall_think.HIS] + [i for i in order if _hers(pool[i])][:xl_recall_think.HERS]
    random.Random(len(pool)).shuffle(chosen)  # 不讓她從排列順序猜哪條比較像
    return chosen


def find(pool, words, sem=None, think=None, *, seen=(), hush=(), names=(), trace=None, prepare=None):
    """回這輪要帶的記憶（最多 rank.TOP 條）。words＝talk() 的結果；sem＝xl_recall_sem.Semantic；
    think(words, [記憶原文…])＝她先想的那一次，回 {"score": [(第幾條, 分數)], "asked": 問成幾次} 或 None。
    hush＝他說過別提的事：這幾句沒講到就排到最後（不刪不藏）。names＝他這句提到的人或東西的其他叫法（字面也算）。"""
    trace = {} if trace is None else trace
    pool = candidates(pool, seen)
    if not pool or not key(words):
        return []
    texts = [str(m.get("content") or "") for m in pool]
    word = rank.bm25(texts, " ".join([words, *names]))
    vec = now = None
    if sem is not None:
        (prepare or sem.ready)(pool)
        got = sem.ask([words[-sem.QUERY_CHARS:]], "query")
        if got:
            vec = got[0]
            now = sem.alike(pool, vec)
    first = rank.merge(now, (), word) if now else word
    chosen = _short_list(pool, first)
    told = f"{words}\n（這句提到的，也叫：{'、'.join(names)}）" if names else words  # 對照表裡的其他叫法她要看得到，才認得是同一個
    thought = think(told, [texts[i] for i in chosen]) if think is not None else None
    trace.update(vector=vec is not None, thought=thought is not None, pool=len(pool), p=None)
    quiet = [k for k in map(key, hush or ()) if k and k not in key(words)]
    later = {i for i, t in enumerate(texts) if quiet and any(k in key(t) for k in quiet)}
    trace["hushed"] = len(later)
    if thought is not None:
        her = {chosen[i]: value for i, value in thought["score"]}
        enough = rank.HER_YES if thought.get("asked", 2) > 1 else rank.HER_YES_ONCE
        picked = sorted((i for i in her if her[i] >= enough), key=lambda i: (i in later, -her[i], -first[i]))
    elif vec is not None:
        p, tau = rank.chance(vec, first, word)
        trace.update(p=round(p, 3), tau=tau)
        picked = sorted(range(len(pool)), key=lambda i: (i in later, -first[i]))[:rank.TOP] if p >= tau else []
    else:
        order = sorted(range(len(pool)), key=lambda i: -word[i])
        after = [word[i] for i in order[1:6]] or [0.0]
        picked = order[:1] if word[order[0]] - sum(after) / len(after) >= rank.WORDS_GAP else []
    trace["brought"] = bool(picked)
    return [pool[i] for i in picked[:rank.TOP]]

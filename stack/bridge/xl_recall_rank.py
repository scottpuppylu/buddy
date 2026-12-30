"""記憶怎麼排、這輪帶不帶（純計算，不碰模型、資料庫、網路）。考試和權重：stack/evals/recall_find_eval.py。

一條記憶的分數＝0.5 ×（前幾句＋這句有多像 ＋ 她先想的那幾句裡最像的一句有多像）＋ 0.1 × 字面 BM25。
「有多像」扣掉兩個平常值：這句跟 64 句無關的話平常多像、這條記憶跟 64 句閒聊平常多像（不然有些記憶跟什麼都像）。
帶不帶：這句像不像要想以前的事、第一名多像、第一名比後面高多少、字面最高分、她給的最高分，合成一個機率過門檻才帶。
權重離線算好放 assets/recall_weights.json。
她答上來就照她的分數決定帶不帶（HER_YES），上面這條分數線只在她那次沒答上來時用。
「她先想的那幾句」（guesses）現在不寫了，只有離線重算舊題時才有值。
分數只看意思和字，沒有時間、不降權（不模擬遺忘）。
"""
from __future__ import annotations

import functools
import json
import math
import operator
from collections import Counter
from pathlib import Path

WEIGHTS = Path(__file__).with_name("assets") / "recall_weights.json"
SIGMA = 0.015                      # 和 line_context.NULL_SIGMA_FLOOR 一樣
BM_K1, BM_B, BM_WEIGHT = 1.2, 0.75, 0.1
TOP = 3                            # 一輪最多帶幾條
HER_YES = 80.0                     # 她兩次平均給到這麼多分才帶
HER_YES_ONCE = 90.0                # 兩次只回來一次：單獨一次比較會晃，要更高才帶
HER_FLOOR = 30.0                   # 只有 stack/evals/recall_find_eval.py 重算舊題用
WORDS_GAP = 5.0                    # 向量和她那次都沒有：第一名的 BM25 要比後面 5 名平均高這麼多才帶那一條（舊題 308 句不該帶的誤帶 10 句）


def dot(a, b):
    return sum(map(operator.mul, a, b))


def spread(values):
    mean = sum(values) / len(values)
    return mean, max((sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5, SIGMA)


def pairs(text):
    key = "".join(ch for ch in str(text or "").casefold() if ch.isalnum())
    return [key[i:i + 2] for i in range(len(key) - 1)]


@functools.lru_cache(maxsize=8192)
def _doc(text):
    counts = Counter(pairs(text))
    return counts, sum(counts.values())


def bm25(texts, query):
    """二字詞 BM25（Lucene 版）。查詢裡重複的詞只算一次。回每條的分數。"""
    docs = [_doc(t) for t in texts]
    average = sum(size for _c, size in docs) / max(1, len(docs)) or 1.0
    out = [0.0] * len(docs)
    for word in dict.fromkeys(pairs(query)):
        hits = [(i, counts[word], size) for i, (counts, size) in enumerate(docs) if word in counts]
        if hits:
            idf = math.log(1 + (len(docs) - len(hits) + 0.5) / (len(hits) + 0.5))
            for i, n, size in hits:
                out[i] += idf * n / (n + BM_K1 * (1 - BM_B + BM_B * size / average))
    return out


def alike(cos, null, usual):
    """cos＝每條記憶和這句的 cosine（None＝那條還沒有向量）；null＝64 句無關的話和這句；usual＝每條記憶平常的（平均, 標準差）。"""
    mu, sigma = spread(null)
    return [0.0 if c is None else 0.5 * ((c - mu) / sigma + (c - u[0]) / u[1]) for c, u in zip(cos, usual)]


def merge(now, guesses, words):
    """now＝前幾句＋這句的 alike；guesses＝她先想的每一句的 alike；words＝bm25。"""
    best = [max(col) for col in zip(*guesses)] if guesses else now
    return [0.5 * (a + b) + BM_WEIGHT * w for a, b, w in zip(now, best, words)]


@functools.lru_cache(maxsize=1)
def weights():
    return json.loads(WEIGHTS.read_text(encoding="utf-8"))


def _sigmoid(x):
    return 1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, x))))


def chance(query_vec, scores, words, her_top=None):
    """(這輪帶的機率, 門檻)。her_top＝她給的最高分（0～100）；None＝她那次沒答上來。"""
    part = weights()["plain" if her_top is None else "marks"]
    p = _sigmoid(dot(part["intent"], query_vec) + part["intent"][-1])
    p = min(1 - 1e-4, max(1e-4, p))
    top = sorted(scores, reverse=True)[:6]
    after = top[1:] or top[:1]
    x = [math.log(p / (1 - p)), top[0], top[0] - sum(after) / len(after), math.log1p(max(words))]
    if her_top is not None:
        x.append(her_top / 25.0)
    total = sum(w * (v - m) / s for w, v, m, s in zip(part["weights"], x, part["mean"], part["sd"])) + part["weights"][-1]
    return _sigmoid(total), part["tau"]

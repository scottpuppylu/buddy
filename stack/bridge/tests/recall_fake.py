"""測找記憶用的假模型：不載入真的向量模型、不叫她。
- vector／FakeEmbedder：同一個概念的詞（貓、毛孩、獸醫）方向一樣，其他字是雜訊。
- plain_gate：帶不帶改看「第一名夠突出」這一件事，不受真權重影響（真權重考的是真模型的分數）。
- remembers：她先想的那一次；跟這句有共同二字詞的記憶給 90 分以上（重疊越多越高）。
"""
import math
import time
from unittest import mock

import line_embed
import xl_recall_rank

CONCEPTS = (("貓", "毛孩", "獸醫", "寵物"), ("機票", "出國", "旅行"), ("青瓷坊", "陶藝"), ("北大武山", "爬山"))


def vector(text):
    vec = [0.0] * line_embed.DIM
    for i, words in enumerate(CONCEPTS):
        if any(w in text for w in words):
            vec[i] = 3.0
    for ch in text:
        vec[len(CONCEPTS) + ord(ch) % 200] += 0.3
    size = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / size for x in vec]


class FakeEmbedder:
    def __init__(self, fail=False, delay=0.0):
        self.fail, self.delay, self.calls, self.closed = fail, delay, [], False

    def available(self):
        return True

    def embed(self, texts, kind="passage"):
        self.calls.append((kind, list(texts)))
        time.sleep(self.delay)
        if self.fail == "raise":
            raise RuntimeError("model broken")
        return None if self.fail else [vector(t) for t in texts]

    def close(self):
        self.closed = True


def plain_gate(top=2.5):
    """patcher：第一名的分數過 top 就帶。"""
    part = {"intent": [0.0] * (line_embed.DIM + 1), "mean": [0, top, 0, 0], "sd": [1, 0.1, 1, 1], "weights": [0, 1, 0, 0, 0], "tau": 0.5}
    marks = {**part, "mean": [0, top, 0, 0, 0], "sd": [1, 0.1, 1, 1, 1], "weights": [0, 1, 0, 0, 0, 0]}
    return mock.patch.object(xl_recall_rank, "weights", lambda: {"plain": part, "marks": marks})


def remembers(talk, memories):
    asked = set(xl_recall_rank.pairs(talk))
    shared = [len(asked & set(xl_recall_rank.pairs(m))) for m in memories]
    return {"score": [(i, min(100.0, 89.0 + n)) for i, n in enumerate(shared) if n]}

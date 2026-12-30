"""DeepSeek 搜尋 API：Claude 官方搜尋（claude_search）用不了時換它，設定頁可以對調。用夥伴現有的 DeepSeek 帳戶，這台電腦不用開任何程式。

官方文件：https://api-docs.deepseek.com/api/search/ 、https://api-docs.deepseek.com/guides/search/
（POST /v1/tools/search；每千次成功的搜尋 US$0.75，沒結果和失敗不收錢；沒有離峰折扣）
"""
from __future__ import annotations

import re

ESTIMATE, SEND, COUNT, CLIP = 0.00075, 10.0, 10, 400


def payload(q, want=""):
    return {"query": q, "ori_question": want or q, "count": COUNT}


def parse(data):
    """→ 和 claude_search.parse 同一個樣子。summary 是給模型看的長摘要（600～800 字），截到 CLIP；要全文她自己打開讀。"""
    rows = []
    for item in (data or {}).get("results") or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        text = re.sub(r"\s+", " ", str(item.get("summary") or item.get("snippet") or "")).strip()
        rows.append({"title": str(item.get("title") or ""), "url": str(item["url"]), "date": str(item.get("date") or "")[:10],
                     "quotes": [text[:CLIP] + ("…" if len(text) > CLIP else "")] if text else []})
    return {"rows": rows, "error": ""}

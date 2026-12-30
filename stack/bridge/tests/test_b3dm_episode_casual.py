"""閒聊不誤帶情節卡（那天的小卡）。

1. 大腦（xl_host）每輪被動帶的【現場】只從記憶即時表 xl_memory_live 撈（_recall_pool），情節卡不在裡面：
   閒聊、字面重疊很多也不會被動帶卡（她要看自己用 my_log 查、或 xl_reach／xl_links 她自己想起）。
2. 舊路（line_context.build → line_episodes.block）：以前「那天／以前／記得」任何一個詞就算回憶詞，
   「那天好冷喔」「記得帶傘」這種閒聊只要字面對到兩個二字詞就把卡帶進來。改成和找記憶同一套回憶意圖
   （LineContext._gate_queries：還記得／記不記得／你記得、或回憶詞＋疑問語氣）。
   不誤擋反例：真的在問那天的事（還記得…嗎、那天…幾號？、上次…看到什麼？）照樣帶。
只用假資料、記憶體 DB、沒有語意模型。"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import guard_events  # noqa: E402
import line_episodes  # noqa: E402
import line_memreuse  # noqa: E402

DAY = "2026-12-05"
TEXT = f"- {DAY}（下午，墾丁）：墾丁浮潛【你沒參與，是他後來跟你說的】——他在墾丁浮潛看到海龜，那天很熱曬傷了（他的心情：開心）"


class Ctx:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.embedder = None


class EpisodeCasual(unittest.TestCase):
    def setUp(self):
        self.ctx = Ctx()
        self.addCleanup(self.ctx.db.close)
        line_episodes.ensure(self.ctx.db)
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO episodes (day, title, card, text, sources, digest, built_at) "
                                "VALUES (?, '墾丁浮潛', '{}', ?, '[\"m1\", \"m2\"]', 'd1', ?)", (DAY, TEXT, int(time.time())))
        self.enterContext(mock.patch.dict(line_memreuse._on, {"episodes": True}))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(mock.patch.object(guard_events, "_path", lambda now: Path(tmp.name) / "g.jsonl"))
        self.events = Path(tmp.name) / "g.jsonl"

    def hits(self, query):
        return line_episodes.relevant(self.ctx, query)

    def test_casual_with_loose_cue_words_does_not_bring_cards(self):
        for text in ("那天好冷喔，墾丁應該很熱吧", "記得帶防曬，墾丁很熱", "以前浮潛都會曬傷", "之前看到海龜的影片好可愛"):
            self.assertEqual(self.hits(text), [], text)

    def test_skipped_casual_is_logged_without_content(self):
        self.hits("那天好冷喔，墾丁應該很熱吧")
        rows = [json.loads(line) for line in self.events.read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(r["rule"] == "EPISODE_CASUAL" and r["count"] == 1 for r in rows), rows)
        self.assertNotIn("墾丁", self.events.read_text(encoding="utf-8"))

    def test_real_recall_questions_still_bring_cards(self):  # 不誤擋反例
        for text in ("還記得我去墾丁浮潛那次嗎", "那天去墾丁浮潛是幾號？", "上次浮潛看到什麼？", "你記得我曬傷那天嗎"):
            self.assertTrue(self.hits(text), text)

    def test_date_question_still_hits(self):
        self.assertTrue(self.hits("12/5 那天我們聊了什麼？"))

    def test_new_brain_recall_pool_has_no_episode_cards(self):
        import xl_host  # noqa: PLC0415
        import xl_recall_find  # noqa: PLC0415
        pool = [{"id": "m9", "content": "他喜歡喝烏龍茶", "path": "line/preferences", "updated_at": 1}]
        picked = xl_recall_find.find(pool, "那天去墾丁浮潛看到海龜好熱")
        self.assertEqual(picked, [])  # 池子裡只有記憶；卡不在池子裡，字面再像也帶不到
        src = Path(xl_host.__file__).read_text(encoding="utf-8")
        start = src.index("def _recall_pool(")
        body = src[start:src.index("\ndef ", start + 10)]
        self.assertNotIn("episodes", body)


if __name__ == "__main__":
    unittest.main()

"""Memories that do not fit the small core block are recalled per turn instead of being dropped."""
import os
import tempfile
import unittest
from unittest import mock

import line_context
from line_context import LineContext


def setUpModule():  # 現在全部放；這裡測的是超過上限時的分塊挑法
    global _SAVED_MODE
    _SAVED_MODE = line_context.CORE_MODE
    line_context.CORE_MODE = "sections"


def tearDownModule():
    line_context.CORE_MODE = _SAVED_MODE


def memory(mid, content, path="line/preferences", created=0):
    return {"id": mid, "content": content, "path": path, "type": "user", "created_at": created}


class RecallTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.ctx = LineContext(os.path.join(self.folder.name, "ctx.sqlite3"))
        filler = [memory(f"f{i}", f"第{i}條普通偏好，跟睡覺時間和聊天節奏有關的一些細節描述" * 2, created=100 + i)
                  for i in range(40)]
        self.old = memory("old", "使用者對花生過敏，吃了會起疹子", created=1)
        self.memories = [self.old] + filler

    def tearDown(self):
        self.ctx.db.close()
        self.folder.cleanup()

    def test_core_stays_within_budget(self):
        core = self.ctx.memory_block(self.memories)
        self.assertLessEqual(len(core), line_context.CORE_CHARS + 200)
        self.assertNotIn("花生", core)

    def test_overflow_memory_comes_back_when_relevant(self):
        core = self.ctx.memory_block(self.memories)
        recalled = self.ctx.recall_block(self.memories, "我對花生過敏你記得嗎", core)
        self.assertIn("花生過敏", recalled)

    def test_unrelated_message_recalls_nothing(self):
        core = self.ctx.memory_block(self.memories)
        self.assertEqual(self.ctx.recall_block(self.memories, "今天天氣如何", core), "")

    def test_memories_already_in_core_are_not_repeated(self):
        small = [self.old]
        core = self.ctx.memory_block(small)
        self.assertIn("花生", core)
        self.assertEqual(self.ctx.recall_block(small, "花生過敏", core), "")

    def test_technical_memories_are_left_to_technical_block(self):
        tech = memory("t", "D:\\Buddy\\runtime 的 sqlite 備份路徑", path="line/technical")
        core = self.ctx.memory_block([tech])
        self.assertEqual(self.ctx.recall_block([tech], "sqlite 備份路徑在哪", core), "")


class FakeEmbedder:
    """假的向量：每條文字一個維度，「過敏」類的查詢指向花生那條。"""

    def __init__(self):
        self.calls = 0

    def available(self):
        return True

    def embed(self, texts, kind="passage"):
        self.calls += 1
        out = []
        for text in texts:
            hit = "花生" in text or ("過" in text and kind == "query")
            out.append([0.9, 0.1] if hit else [0.1, 0.9])
        return out


class SemanticRecallTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.fake = FakeEmbedder()
        self.ctx = LineContext(os.path.join(self.folder.name, "ctx.sqlite3"), embedder=self.fake)
        filler = [memory(f"f{i}", f"第{i}條普通偏好，跟睡覺時間和聊天節奏有關的一些細節描述" * 2, created=100 + i)
                  for i in range(40)]
        self.memories = [memory("old", "使用者對花生過敏，吃了會起疹子", created=1)] + filler

    def tearDown(self):
        self.ctx.db.close()
        self.folder.cleanup()

    def test_meaning_match_is_recalled_without_shared_words(self):
        core = self.ctx.memory_block(self.memories)
        similarity = self.ctx.similarity(self.memories, "我過敏那個你還記得嗎", core)
        # 只共用「過敏」兩個字，關鍵字分數不到門檻；靠語意撈回
        recalled = self.ctx.recall_block(self.memories, "我過敏那個你還記得嗎", core, similarity)
        self.assertIn("花生", recalled)

    def test_vectors_are_cached(self):
        core = self.ctx.memory_block(self.memories)
        self.ctx.similarity(self.memories, "過敏", core)
        first = self.fake.calls
        self.ctx.similarity(self.memories, "過敏", core)
        self.assertEqual(self.fake.calls, first + 1)  # 第二次只算查詢

    def test_no_clear_winner_recalls_nothing(self):
        self.assertEqual(LineContext.semantic_pick({"a": 2.7, "b": 2.5}), set())
        self.assertEqual(LineContext.semantic_pick({"a": 4.0, "b": 1.0}), {"a"})
        self.assertEqual(LineContext.semantic_pick({"a": 5.0, "b": 4.0, "c": 3.5}), {"a", "b"})

    def test_broken_model_falls_back_to_keywords(self):
        self.fake.embed = lambda texts, kind="passage": None
        core = self.ctx.memory_block(self.memories)
        self.assertIsNone(self.ctx.similarity(self.memories, "過敏", core))


if __name__ == "__main__":
    unittest.main()

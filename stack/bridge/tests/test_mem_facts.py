"""出處、有效區間、無出處標記、封存全文索引、錯誤紀錄、向量換模型、不依天數刪。不連模型。"""
import array
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_embed  # noqa: E402
import line_facts  # noqa: E402
import line_memory  # noqa: E402

NOW = int(time.mktime((2026, 11, 20, 20, 0, 0, 0, 0, -1)))


class FakeEmbedder:
    def __init__(self, folder):
        self.model_dir = Path(folder)

    def available(self):
        return False


def context(tmp, embedder=None):
    ctx = LC.LineContext(os.path.join(tmp, "archive.sqlite3"), embedder=embedder)
    ctx.start_sync = lambda webui: None
    return ctx


class Web:
    """review() 只會呼叫一次 /api/chat/completions；記憶的新增／更新照 Open WebUI 的回法。"""

    def __init__(self, ctx, reply):
        self.context, self.reply, self.items, self.next = ctx, reply, {}, 1

    async def call(self, method, path, json=None, **_):
        if path == "/api/chat/completions":
            import json as js
            return {"choices": [{"message": {"content": js.dumps(self.reply, ensure_ascii=False)}}]}
        if path == "/api/v1/memories/add":
            ident = f"m{self.next}"
            self.next += 1
            self.items[ident] = {"id": ident, **json}
            return self.items[ident]
        if path.endswith("/update"):
            ident = path.split("/")[-2]
            self.items[ident] = {**self.items.get(ident, {"id": ident}), **json}
            return self.items[ident]
        raise AssertionError(path)


class FactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = context(self.tmp.name)
        self.addCleanup(self.ctx.db.close)
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO archive VALUES ('u1', 'chat-1', 'user', '我搬到台中了，下週開始上班', ?)",
                                (NOW * 1000,))

    def review_and_save(self, batch, reply, existing=()):
        web = Web(self.ctx, reply)
        for memory in existing:
            web.items[memory["id"]] = dict(memory)
        _, proposed = asyncio.run(line_memory.review(web, "deepseek-flash", batch, "", list(existing),
                                                     summarise=False))
        asyncio.run(line_memory.save_memories(web, proposed, list(existing)))
        return web

    def test_new_memory_keeps_quote_time_and_speaker(self):
        web = self.review_and_save(
            [{"id": "u1", "role": "user", "content": "我搬到台中了，下週開始上班", "timestamp": NOW}],
            {"memories": [{"type": "context", "content": "11/20 說搬到台中", "evidence": "我搬到台中了",
                           "importance": 2}]})
        (ident,) = web.items
        (version,) = self.ctx.memory_history(ident)
        self.assertIsNone(version["invalid_at"])
        (source,) = version["sources"]
        self.assertEqual((source["evidence"], source["said_at"], source["speaker"]), ("我搬到台中了", NOW, "user"))
        self.assertEqual((source["msg_id"], source["chat_id"], source["channel"]), ("u1", "chat-1", "line"))

    def test_correction_keeps_old_fact_invalid_and_pointing_to_new(self):
        old = {"id": "m9", "content": "他住嘉義，在民雄上班", "path": "line/agreements", "type": "context",
               "created_at": NOW - 86400 * 30}
        self.ctx.mark_unsourced([old])
        self.review_and_save(
            [{"id": "u1", "role": "user", "content": "我搬到台中了，下週開始上班", "timestamp": NOW}],
            {"memories": [{"type": "context", "content": "他住嘉義，在民雄上班；11/20 搬到台中，下週開始上班",
                           "evidence": "我搬到台中了", "importance": 2, "replace_id": "m9"}]},
            existing=[old])
        first, second = self.ctx.memory_history("m9")
        self.assertEqual(first["content"], "他住嘉義，在民雄上班")  # 舊事實還在
        self.assertIsNotNone(first["invalid_at"])
        self.assertEqual(first["superseded_by"], second["version"])
        self.assertIsNone(second["invalid_at"])
        self.assertEqual(first["sources"][0]["speaker"], "none")
        self.assertEqual(second["sources"][0]["evidence"], "我搬到台中了")
        self.assertIn("他住嘉義，在民雄上班", line_facts.invalid_facts(self.ctx.db))

    def test_old_memories_are_marked_without_source(self):
        memories = [{"id": "a", "content": "他對花生過敏", "created_at": NOW - 100},
                    {"id": "b", "content": "他養貓"}]
        self.assertEqual(self.ctx.mark_unsourced(memories), 2)
        self.assertEqual(self.ctx.mark_unsourced(memories), 0)  # 只標一次
        (version,) = self.ctx.memory_history("a")
        self.assertEqual(version["valid_from"], NOW - 100)  # 開始有效＝建立時間
        self.assertEqual([s["speaker"] for s in version["sources"]], ["none"])
        self.assertIsNone(version["sources"][0]["evidence"])  # 不回填原話

    def test_explicit_delete_invalidates_and_keeps_sources(self):
        self.ctx.mark_unsourced([{"id": "x", "content": "他不吃香菜"}])
        self.ctx.log_memory_event("delete", "x", "他不吃香菜", None, "user", "line/preferences", "manual")
        (version,) = self.ctx.memory_history("x")
        self.assertTrue(version["reason"].startswith("deleted"))
        self.assertEqual(len(version["sources"]), 1)

    def test_corrections_go_to_errors_log_only_with_real_quote(self):
        self.review_and_save(
            [{"id": "u1", "role": "user", "content": "不對，我是說我妹叫小婷不是小琪", "timestamp": NOW}],
            {"memories": [], "corrections": [
                {"wrong": "妹妹叫小琪", "right": "妹妹叫小婷", "evidence": "我妹叫小婷不是小琪", "kind": "fact"},
                {"wrong": "x", "right": "編的", "evidence": "他根本沒說過這句話"}]})
        (row,) = line_facts.recent_errors(self.ctx.db)
        self.assertEqual((row["wrong"], row["right"], row["kind"]), ("妹妹叫小琪", "妹妹叫小婷", "fact"))
        self.assertFalse(self.ctx.log_error("fact", "妹妹叫小琪", "妹妹叫小婷", "我妹叫小婷不是小琪"))  # 同一句只記一次

    def test_payload_to_model_has_no_internal_ids(self):
        seen = []

        class Spy(Web):
            async def call(self, method, path, json=None, **kw):
                seen.append(json)
                return await super().call(method, path, json=json, **kw)

        asyncio.run(line_memory.review(Spy(self.ctx, {"memories": []}), "deepseek-flash",
                                       [{"id": "u1", "role": "user", "content": "嗨嗨你好", "timestamp": NOW}],
                                       "", [], summarise=False))
        payload = json.loads(seen[0]["messages"][1]["content"])
        self.assertNotIn("_id", payload["messages"][0])
        self.assertNotIn("_ts", payload["messages"][0])


class FullTextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = context(self.tmp.name)
        self.addCleanup(self.ctx.db.close)

    def test_finds_text_beyond_unit_limit_and_600_chars(self):
        rows = [(f"q{i}", "chat-big", "user", f"第{i}句閒聊", NOW - 86400 * 400 + i) for i in range(LC.MAX_UNITS + 50)]
        rows.append(("old", "chat-old", "user", "很久以前" + "啊" * 700 + "我的第一台車是藍色喜美", NOW - 86400 * 900))
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()
        self.assertFalse(any("喜美" in unit[2] for unit in self.ctx._units))  # 舊的二字詞索引看不到
        (hit,) = self.ctx.search_archive("藍色喜美")
        self.assertEqual(hit["msg_id"], "old")
        self.assertIn("藍色喜美", hit["text"])
        self.assertEqual([h["msg_id"] for h in self.ctx.search_archive("喜美 第一台")], ["old"])  # 短詞也行

    def test_sync_style_delete_and_reinsert_keeps_index_in_step(self):
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO archive VALUES ('a', 'c', 'user', '我想學吉他彈晴天', ?)", (NOW,))
        with self.ctx.db:  # 舊版 _sync 的寫法（先刪再寫）：索引也要跟得上
            self.ctx.db.execute("DELETE FROM archive WHERE chat_id='c'")
            self.ctx.db.execute("INSERT OR REPLACE INTO archive VALUES ('a', 'c', 'user', '我想學鋼琴彈晴天', ?)", (NOW,))
            self.ctx.db.execute("INSERT OR REPLACE INTO archive VALUES ('a', 'c', 'user', '我想學鋼琴彈晴天！', ?)", (NOW,))
        self.assertEqual(self.ctx.search_archive("吉他彈晴天"), [])
        self.assertEqual(len(self.ctx.search_archive("鋼琴彈晴天")), 1)
        count = lambda table: self.ctx.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        self.assertEqual(count("archive"), count("archive_fts"))

    def test_sync_keeps_messages_removed_from_owui(self):
        """OWUI 刪掉或改掉的訊息，封存還留著原本那則；改過的內容跟著更新，全文索引不脫節。"""
        chat = {"history": {"messages": {
            "u1": {"id": "u1", "role": "user", "content": "我下週要去花蓮", "timestamp": NOW},
            "a1": {"id": "a1", "role": "assistant", "content": "好耶記得帶外套", "timestamp": NOW + 1},
            "u2": {"id": "u2", "role": "user", "content": "我想學吉他", "timestamp": NOW + 2}}}}

        class OWUI:
            updated = 1

            async def call(self, method, path, **_):
                if "/chats/list" in path:
                    return [{"id": "c1", "updated_at": self.updated}] if path.endswith("page=1") else []
                return {"chat": json.loads(json.dumps(chat))}

        web = OWUI()
        asyncio.run(self.ctx._sync(web))
        del chat["history"]["messages"]["u1"]  # 使用者在 OWUI 刪掉
        chat["history"]["messages"]["u2"]["content"] = "我想學鋼琴"  # 改掉
        web.updated = 2
        self.ctx._synced_at = 0
        asyncio.run(self.ctx._sync(web))
        rows = dict(self.ctx.db.execute("SELECT msg_id, content FROM archive WHERE chat_id='c1'"))
        self.assertEqual(rows, {"u1": "我下週要去花蓮", "a1": "好耶記得帶外套", "u2": "我想學鋼琴"})
        self.assertEqual(len(self.ctx.search_archive("下週要去花蓮")), 1)
        self.assertEqual(self.ctx.search_archive("想學吉他"), [])
        count = lambda table: self.ctx.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        self.assertEqual(count("archive"), count("archive_fts"))

    def test_broken_index_rebuilds_from_archive(self):
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO archive VALUES ('a', 'c', 'user', '週末去爬合歡山', ?)", (NOW,))
            self.ctx.db.execute("DELETE FROM archive_fts")
        self.assertEqual(self.ctx.search_archive("合歡山"), [])
        self.ctx.db.close()
        self.ctx = context(self.tmp.name)  # 下次啟動：筆數對不上就重建
        self.addCleanup(self.ctx.db.close)
        self.assertEqual(len(self.ctx.search_archive("合歡山")), 1)


class VectorAndRetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_cosine_rejects_different_dimensions(self):
        self.assertEqual(line_embed.cosine([1.0, 0.0, 0.0], [1.0, 0.0]), 0.0)
        self.assertAlmostEqual(line_embed.cosine([0.6, 0.8], [0.6, 0.8]), 1.0, places=5)

    def test_changing_vector_model_recomputes(self):
        ctx = context(self.tmp.name, FakeEmbedder("models/multilingual-e5-small"))
        with ctx.db:
            ctx.db.execute("INSERT INTO mem_vec VALUES ('d1', ?)", (array.array("f", [0.1] * 4).tobytes(),))
        ctx.db.close()
        same = context(self.tmp.name, FakeEmbedder("models/multilingual-e5-small"))
        self.assertEqual(same.db.execute("SELECT COUNT(*) FROM mem_vec").fetchone()[0], 1)  # 同模型：留著
        same.db.close()
        other = context(self.tmp.name, FakeEmbedder("models/bge-m3"))
        self.addCleanup(other.db.close)
        self.assertEqual(other.db.execute("SELECT COUNT(*) FROM mem_vec").fetchone()[0], 0)  # 換模型：重算
        self.assertEqual(other._meta("vec_model"), "bge-m3")

    def test_events_and_usage_are_never_pruned_by_age(self):
        ctx = context(self.tmp.name)
        self.addCleanup(ctx.db.close)
        ancient = NOW - 800 * 86400
        ctx.log_memory_event("add", "m1", None, "很久以前的記憶", now=ancient)
        ctx.record_usage("m", {"prompt_tokens": 10, "completion_tokens": 2}, now=ancient)
        ctx.log_memory_event("add", "m2", None, "今天的記憶", now=NOW)
        ctx.record_usage("m", {"prompt_tokens": 10, "completion_tokens": 2}, now=NOW)
        self.assertEqual(ctx.db.execute("SELECT COUNT(*) FROM memory_events").fetchone()[0], 2)
        self.assertEqual(ctx.db.execute("SELECT COUNT(*) FROM usage").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()

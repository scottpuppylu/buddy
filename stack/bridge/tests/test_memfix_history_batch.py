"""16→8 批次歷史截斷、話題詞修剪、設定頁接線。
"""
import asyncio
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

BRIDGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVALS = os.path.join(os.path.dirname(BRIDGE), "evals")
for folder in (BRIDGE, os.path.dirname(os.path.abspath(__file__)), EVALS):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import line_context  # noqa: E402
import line_control_page  # noqa: E402
import line_guard  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_style  # noqa: E402
import line_topics  # noqa: E402
import xl_base as W  # noqa: E402


NOW = 1_795_530_000.0


class Memories(W.Host):
    """只有記憶清單的功能宿主：LineContext.build 讀的就是這一個。"""

    def __init__(self, memories):
        super().__init__(None, model="deepseek-flash")
        self.rows = list(memories)

    def persona_text(self):
        return "我是小星的人設（測試用）。"

    async def call(self, method, path, **kwargs):
        if path == "/api/v1/memories/":
            return list(self.rows)
        return await super().call(method, path, **kwargs)


class ContextTestBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=os.environ.get("TEMP"))
        self.ctx = line_context.LineContext(os.path.join(self.dir, "ctx.db"))
        self.saved_flags = (
            line_context.CORE_MODE,
            line_context.CORE_ITEMS,
            line_context.CORE_TOKENS,
            line_context.SMALL_RECALL,
            line_memory.HISTORY_MODE,
            line_memory.HISTORY_TURNS,
            line_memory.HISTORY_TOKENS,
            line_topics.GATE,
            line_guard.PAST_MODE,
            dict(line_memcheck._numbers),
        )

    def tearDown(self):
        (
            line_context.CORE_MODE,
            line_context.CORE_ITEMS,
            line_context.CORE_TOKENS,
            line_context.SMALL_RECALL,
            line_memory.HISTORY_MODE,
            line_memory.HISTORY_TURNS,
            line_memory.HISTORY_TOKENS,
            line_topics.GATE,
            line_guard.PAST_MODE,
            nums,
        ) = self.saved_flags
        line_memcheck._numbers.clear()
        line_memcheck._numbers.update(nums)
        try:
            self.ctx.db.close()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def _mem(mid, content, days_ago=3, path="line/preferences", mtype="user"):
        return {
            "id": mid,
            "content": content,
            "path": path,
            "type": mtype,
            "created_at": int(NOW - days_ago * 86400),
            "updated_at": int(NOW - days_ago * 86400),
        }


class BatchHistoryTests(ContextTestBase):
    @staticmethod
    def _branch(n_turns):
        out = []
        for i in range(n_turns):
            out.append({"id": f"u{i}", "role": "user", "content": f"第{i}輪問題：今天買了咖啡"})
            out.append({"id": f"a{i}", "role": "assistant", "content": f"第{i}輪回覆：好喝嗎"})
        return out + [{"id": f"u{n_turns}", "role": "user", "content": f"第{n_turns}輪最新這句"}]

    def test_batch_16_to_8_prefix_stability(self):
        line_memory.HISTORY_MODE = "batch"
        line_memory.HISTORY_TOKENS = 100000
        line_memcheck.set_number("history_batch_low", 8)
        line_memcheck.set_number("history_batch_high", 16)
        chat = {}

        prefixes_1_16 = []
        for t in range(16):  # total user turns = 1..16
            msgs, _ = asyncio.run(line_memory.prepare_history(None, chat, self._branch(t), "m"))
            prefixes_1_16.append(msgs[:-1])
        # 第 1..16 輪：前一輪所有訊息嚴格是下一輪的前綴
        for i in range(len(prefixes_1_16) - 1):
            self.assertEqual(prefixes_1_16[i], prefixes_1_16[i + 1][:len(prefixes_1_16[i])], i)
        self.assertNotIn("更早還有", "".join(m["content"] for m in prefixes_1_16[-1]))

        # 第 17 輪 (t=16 -> 17 user turns)：觸發 16→8 截斷
        msgs17, _ = asyncio.run(line_memory.prepare_history(None, chat, self._branch(16), "m"))
        self.assertEqual(sum(m["role"] == "user" for m in msgs17), 8)
        self.assertIn(line_memory.BATCH_KEY, chat)
        self.assertEqual(chat[line_memory.BATCH_KEY]["start_id"], "u9")
        self.assertIn("更早還有", msgs17[0]["content"])

        # 第 18..25 輪 (t=17..24 -> 9..16 user turns since u9)：起點鎖在 u9，連續 8 輪前綴 100% 穩定
        prev_prefix = msgs17[:-1]
        for t in range(17, 25):
            msgs_k, _ = asyncio.run(line_memory.prepare_history(None, chat, self._branch(t), "m"))
            self.assertEqual(chat[line_memory.BATCH_KEY]["start_id"], "u9", t)
            self.assertEqual(prev_prefix, msgs_k[:len(prev_prefix)], t)
            prev_prefix = msgs_k[:-1]

        # 第 26 輪 (t=25 -> 17 user turns since u9)：再次觸發截斷至最新 8 輪 (u18..u25)
        msgs26, _ = asyncio.run(line_memory.prepare_history(None, chat, self._branch(25), "m"))
        self.assertEqual(sum(m["role"] == "user" for m in msgs26), 8)
        self.assertEqual(chat[line_memory.BATCH_KEY]["start_id"], "u18")

        # token 上限提前觸發批次截斷
        line_memory.HISTORY_TOKENS = 120
        chat2 = {}
        msgs_tok, _ = asyncio.run(line_memory.prepare_history(None, chat2, self._branch(10), "m"))
        self.assertLess(sum(m["role"] == "user" for m in msgs_tok), 8)
        self.assertIn(line_memory.BATCH_KEY, chat2)


class SettingsIntegrationTests(ContextTestBase):
    def test_settings_and_panels_wire_batch(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_style.apply_guards(db, "fresh")
        self.assertEqual(line_memory.HISTORY_MODE, "all")
        self.assertEqual(line_context.CORE_MODE, "layered")  # core 預設改 layered
        self.assertTrue(line_topics.GATE)

        for opt, val in (("history_mode", "batch"),):
            msg = line_style.set_option(db, "fresh", opt, val)
            self.assertNotIn("不認得", msg)
        self.assertEqual(line_memory.HISTORY_MODE, "batch")

        for k in (
            "history_batch_low", "history_batch_high",
        ):
            self.assertIn(k, line_memcheck.NUMBERS)

        state = line_style.panel_state(db, "fresh")
        self.assertIn("batch", dict(state["history_modes"]))
        page = line_control_page.PAGE
        self.assertNotIn("use_gate", page)  # 拆掉的東西設定頁不能還有開關

    def test_topic_trim_extracts_clean_closed_topics(self):
        cases = (
            ("部門簡報終於搞定了", "部門簡報"),
            ("日檢報名我已經弄完了", "日檢報名"),
            ("報稅單全都搞定了", "報稅單"),
            ("那台新相機先放著", "新相機"),
        )
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for idx, (msg, want) in enumerate(cases):
            det = line_topics.detect(msg)
            self.assertTrue(any(t == want for t, _ in det), (msg, det))
            line_topics.observe(db, f"s{idx}", msg, now=NOW - 60)
            gate = line_topics.Gate(line_topics.closed(db, f"s{idx}", NOW), "今天天氣真好", "")
            self.assertTrue(gate.blocks(f"他最近還在忙{want}"))

if __name__ == "__main__":
    unittest.main()

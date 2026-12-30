"""前情長短、話題狀態、常駐記憶少量、能力狀態事實。

只用暫存資料庫，不連網路、不讀真實對話。
"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import line_context  # noqa: E402
import line_cooldown  # noqa: E402
import line_memory  # noqa: E402
import line_style  # noqa: E402
import line_topics as T  # noqa: E402


def msgs(n):
    """n 回合合成對話（使用者、助手交替），每則 id 不同。"""
    out = []
    for i in range(n):
        out.append({"id": f"u{i}", "role": "user", "content": f"第{i}句，今天去公園散步看到小狗"})
        out.append({"id": f"a{i}", "role": "assistant", "content": f"回第{i}句，好可愛喔"})
    return out


class HistoryWindowTests(unittest.TestCase):
    def setUp(self):
        self.saved = (line_memory.HISTORY_MODE, line_memory.HISTORY_TURNS, line_memory.HISTORY_TOKENS)

    def tearDown(self):
        line_memory.HISTORY_MODE, line_memory.HISTORY_TURNS, line_memory.HISTORY_TOKENS = self.saved

    def run_prepare(self, branch):
        return asyncio.run(line_memory.prepare_history(None, {}, branch + [{"id": "u_last", "role": "user",
                                                                             "content": "最新這句"}], "m"))

    def test_all_mode_keeps_everything(self):
        line_memory.HISTORY_MODE = "all"
        messages, ids = self.run_prepare(msgs(20))
        self.assertEqual(len(messages), 41)
        self.assertNotIn("更早還有", messages[0]["content"])

    def test_recent_mode_keeps_last_turns_and_says_so(self):
        line_memory.HISTORY_MODE, line_memory.HISTORY_TURNS, line_memory.HISTORY_TOKENS = "recent", 8, 100000
        messages, ids = self.run_prepare(msgs(20))
        self.assertEqual(sum(m["role"] == "user" for m in messages), 8)
        self.assertEqual(messages[-1]["content"], "最新這句")
        self.assertIn("更早還有 26 則", messages[0]["content"])
        self.assertNotIn("u0", ids)  # 拿掉的那幾則可以由舊對話片段撈回來
        self.assertIn("u_last", ids)

    def test_token_budget_cuts_before_turn_count(self):
        line_memory.HISTORY_MODE, line_memory.HISTORY_TURNS, line_memory.HISTORY_TOKENS = "recent", 12, 60
        messages, _ = self.run_prepare(msgs(20))
        self.assertLess(sum(m["role"] == "user" for m in messages), 12)
        self.assertGreaterEqual(sum(m["role"] == "user" for m in messages), 1)

    def test_short_chat_is_unchanged(self):
        line_memory.HISTORY_MODE = "recent"
        messages, _ = self.run_prepare(msgs(3))
        self.assertEqual(len(messages), 7)
        self.assertNotIn("更早還有", messages[0]["content"])


class TopicDetectTests(unittest.TestCase):
    def test_states(self):
        cases = [("簡報搞定了", "", ("簡報", "done")), ("搞定了", "我在準備明天的簡報，好煩", ("簡報", "done")),
                 ("報告的事明天再說", "", ("報告", "parked")),
                 ("先放著吧", "履歷還沒改完", ("履歷", "parked")), ("考完了！", "下週要考多益", ("多益", "done")),
                 # 照劇本試聊試出來的：話題詞頭尾的「算了、那趟、那邊都」要去掉
                 ("日本那趟先放著", "", ("日本", "parked")),
                 ("醫院那邊都處理好了", "", ("醫院", "done")), ("算了同事的事先不聊了", "", ("同事", "parked"))]
        for text, previous, want in cases:
            self.assertEqual(T.detect(text, previous), [want], text)

    def test_questions_and_plain_chat_are_not_states(self):
        for text in ("搞定了嗎", "簡報弄好了沒？", "今天好累", "好了啦", "/設定"):
            self.assertEqual(T.detect(text, "我在做簡報"), [], text)

    def test_mentions_loose_match(self):
        self.assertTrue(T.mentions("墾丁衝浪", "下次去墾丁玩衝浪好了"))
        self.assertFalse(T.mentions("簡報", "今天吃了拉麵"))


class TopicStoreTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.now = 1_800_000_000.0

    def test_observe_closed_and_reopen(self):
        T.observe(self.db, "s", "簡報搞定了", now=self.now)
        self.assertEqual(T.closed(self.db, "s", self.now + 1), [("簡報", "done")])
        T.observe(self.db, "s", "欸簡報被老闆退回來了", now=self.now + 2)  # 他自己提起：回到進行中
        self.assertEqual(T.closed(self.db, "s", self.now + 3), [])

    def test_does_not_expire_by_time_g2d(self):
        # 不模擬遺忘，「先放著」不會過幾天自己失效
        T.observe(self.db, "s", "報告明天再說", now=self.now)
        self.assertEqual(T.closed(self.db, "s", self.now + 400 * T.DAY), [("報告", "parked")])

    def test_hush_list_counts(self):
        line_cooldown.remember(self.db, "s", "健身房", now=self.now)
        items = T.closed(self.db, "s", self.now + 1)
        self.assertTrue(any(state == "hush" for _, state in items), items)

    def test_gate_off_returns_none(self):
        with mock.patch.object(T, "GATE", False):
            self.assertIsNone(T.gate(self.db, "s", "簡報搞定了", now=self.now))
        self.assertEqual(T.closed(self.db, "s", self.now), [])  # 關著也不記

    def test_panel_state(self):
        T.observe(self.db, "s", "簡報搞定了", now=time.time())
        self.assertEqual(T.panel_state(self.db, "s")[0]["state"], "已經結束")


class GateTests(unittest.TestCase):
    def test_query_uses_latest_sentence(self):
        gate = T.Gate([], "我今天去比賽了，好緊張", "昨天的簡報搞定了")
        self.assertEqual(gate.query(), "我今天去比賽了，好緊張")
        self.assertEqual(T.Gate([], "那個呢", "比賽的結果").query(), "比賽的結果\n那個呢")
        self.assertEqual(T.Gate([], "嗯", "").query("比賽的結果"), "比賽的結果\n嗯")

    def test_filter_drops_lines_and_empty_headers(self):
        gate = T.Gate([("簡報", "done")], "今天好累")
        text = "【這一輪另外帶的記憶】\n- 他在準備週五的簡報\n- 他喜歡拉麵\n\n【可能相關的舊對話片段】\n- 他說簡報很煩"
        out = gate.filter(text)
        self.assertNotIn("簡報", out)
        self.assertIn("拉麵", out)
        self.assertNotIn("舊對話片段", out)  # 底下都拿光了，標題也拿掉

    def test_topic_he_mentions_now_is_not_blocked(self):
        gate = T.Gate([("簡報", "done")], "簡報又被退件了")
        self.assertEqual(gate.filter("- 他在準備簡報"), "- 他在準備簡報")
        self.assertEqual(gate.note(), "")

    def test_note(self):
        note = T.Gate([("簡報", "done"), ("相機", "parked"), ("健身房", "hush")], "今天好累").note()
        for part in ("已經結束：簡報", "先放著：相機", "他說不用你管：健身房"):
            self.assertIn(part, note)
        self.assertNotIn("不要", note)  # 只講狀態，提不提她自己決定


class SmallCoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=os.environ.get("TEMP"))
        self.ctx = line_context.LineContext(os.path.join(self.dir, "ctx.db"))
        self.saved = (line_context.CORE_MODE, line_context.CORE_ITEMS, line_context.CORE_TOKENS,
                      line_context.SMALL_RECALL)

    def tearDown(self):
        (line_context.CORE_MODE, line_context.CORE_ITEMS, line_context.CORE_TOKENS,
         line_context.SMALL_RECALL) = self.saved
        try:
            self.ctx.db.close()
        except Exception:  # noqa: BLE001
            pass
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def mem(i, text):
        return {"id": f"m{i}", "content": text, "created_at": 1_700_000_000 + i, "updated_at": 0}

    def test_small_block_respects_items_and_tokens(self):
        line_context.CORE_MODE, line_context.CORE_ITEMS, line_context.CORE_TOKENS = "small", 8, 100000
        memories = [self.mem(i, f"他喜歡第{i}種拉麵口味") for i in range(30)]
        block = self.ctx.memory_block(memories)
        self.assertEqual(sum(line.startswith("- ") for line in block.splitlines()), 8)
        line_context.CORE_TOKENS = 40
        block = self.ctx.memory_block(memories)
        self.assertLessEqual(line_memory.estimate_tokens(block), 60)
        self.assertGreater(len(block), 0)

    def test_recall_count_and_same_source_once(self):
        line_context.CORE_MODE, line_context.SMALL_RECALL = "small", 2
        memories = [self.mem(i, f"他喜歡吃一蘭拉麵第{i}次") for i in range(6)]
        out = self.ctx.recall_block(memories, "一蘭拉麵好吃嗎", "")
        self.assertEqual(len(out.splitlines()), 2)
        with mock.patch.object(self.ctx, "_quote", return_value="（他的原話：「我超愛一蘭」）"):
            line_context.SMALL_RECALL = 4
            out = self.ctx.recall_block(memories, "一蘭拉麵好吃嗎", "")
        self.assertEqual(len(out.splitlines()), 1)  # 同一句原話來的只帶一條


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.saved = (line_memory.HISTORY_MODE, line_memory.HISTORY_TURNS, line_memory.HISTORY_TOKENS,
                      line_context.CORE_MODE, line_context.CORE_ITEMS, line_context.CORE_TOKENS,
                      line_context.SMALL_RECALL, T.GATE)

    def tearDown(self):
        (line_memory.HISTORY_MODE, line_memory.HISTORY_TURNS, line_memory.HISTORY_TOKENS,
         line_context.CORE_MODE, line_context.CORE_ITEMS, line_context.CORE_TOKENS,
         line_context.SMALL_RECALL, T.GATE) = self.saved

    def test_defaults_follow_blind_eval(self):
        # 話題門檻打平、沒退步 → 預設開；只帶最近前情勾回舊事變多 → 預設全帶
        line_style.apply_guards(self.db, "fresh")
        self.assertEqual((line_memory.HISTORY_MODE, line_context.CORE_MODE, T.GATE), ("all", "layered", True))  # core 預設改 layered
        line_style.set_option(self.db, "fresh", "topic_gate", "off")
        self.assertFalse(T.GATE)

    def test_options_apply(self):
        for name, value in (("history_mode", "recent"), ("history_turns", "8"), ("history_tokens", "3000"),
                            ("core_mode", "small"), ("core_items", "15"), ("core_tokens", "600"),
                            ("small_recall", "2"), ("topic_gate", "on")):
            self.assertNotIn("不認得", line_style.set_option(self.db, "s", name, value), name)
        self.assertEqual((line_memory.HISTORY_MODE, line_memory.HISTORY_TURNS, line_memory.HISTORY_TOKENS),
                         ("recent", 8, 3000))
        self.assertEqual((line_context.CORE_MODE, line_context.CORE_ITEMS, line_context.CORE_TOKENS,
                          line_context.SMALL_RECALL), ("small", 15, 600, 2))
        self.assertTrue(T.GATE)
        self.assertIn("不認得", line_style.set_option(self.db, "s", "topic_days", "14"))
        self.assertIn("不認得", line_style.set_option(self.db, "s", "history_turns", "99"))

    def test_panel_lists(self):
        state = line_style.panel_state(self.db, "s")
        for key in ("core_items", "core_tokens", "small_recalls", "history_modes", "history_turns",
                    "history_tokens"):
            self.assertTrue(state[key], key)
        self.assertIn("small", dict(state["core_modes"]))

    def test_review_prompt_asks_owner_deadline_reopen(self):
        for word in ("誰要做", "期限", "什麼情況才重提", "先放著", "已結束"):
            self.assertIn(word, line_memory.REVIEW_PROMPT)


if __name__ == "__main__":
    unittest.main()

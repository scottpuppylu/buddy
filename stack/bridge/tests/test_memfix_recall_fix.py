"""找記憶的回歸測試。

每個測試都先在修正前的程式上跑過、確認會失敗。
"""
import asyncio
import os
import sqlite3
import sys
import time
import unittest
from unittest import mock

BRIDGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BRIDGE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import line_control_page  # noqa: E402
import line_guard  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_style  # noqa: E402
import xl_base as W  # noqa: E402
from test_memfix_history_batch import NOW, ContextTestBase, Memories  # noqa: E402

DAY = 86400
OSAKA_USER = "去年秋天我在大阪道頓堀吃了章魚燒，還去黑門市場逛了一整個下午"
OSAKA_REPLY = "哇聽起來好好吃，我也想吃章魚燒！"


def _brain(memories):
    """build() 只要記憶清單。"""
    return Memories(memories)


class _FixBase(ContextTestBase):
    def setUp(self):
        super().setUp()
        self.saved_fix = line_memory.REVIEW_CLOSED if hasattr(line_memory, "REVIEW_CLOSED") else None

    def tearDown(self):
        rc = self.saved_fix
        if rc is not None:
            line_memory.REVIEW_CLOSED = rc
        super().tearDown()

    def _seed_archive(self, rows):
        with self.ctx.db:
            for msg_id, role, content, ts in rows:
                self.ctx.db.execute("INSERT INTO archive VALUES (?, ?, ?, ?, ?)",
                                    (msg_id, "c0", role, content, int(ts)))
        self.ctx._build_units()

    def _osaka_world(self):
        old = NOW - 400 * DAY
        self._seed_archive([
            ("u-osaka", "user", OSAKA_USER, old),
            ("a-osaka", "assistant", OSAKA_REPLY, old + 1),
            ("u-f1", "user", "今天上班被老闆念了一整個早上", NOW - 30 * DAY),
            ("a-f1", "assistant", "辛苦了，先喝口水休息一下", NOW - 30 * DAY + 1),
            ("u-f2", "user", "週末想去陽明山爬山看芒草", NOW - 20 * DAY),
            ("a-f2", "assistant", "芒草季剛好，記得帶外套", NOW - 20 * DAY + 1),
            ("u-f3", "user", "最近在追一部韓劇超好看", NOW - 10 * DAY),
            ("a-f3", "assistant", "哪一部？我也想知道", NOW - 10 * DAY + 1),
            # 大量對話裡「在大」這類跨詞二字很常見；只剩「大阪」一個稀有實體時 s_lex 約 0.40（< 0.55）
            ("u-f4", "user", "我在大安區的公司值班到很晚", NOW - 9 * DAY),
            ("u-f5", "user", "週末在大賣場買了一堆零食", NOW - 8 * DAY),
            ("u-f6", "user", "我在大學的時候很愛打籃球", NOW - 7 * DAY),
            ("u-f7", "user", "晚上在大稻埕散步吹風", NOW - 6 * DAY),
        ])
        return [
            self._mem("p1", "他在台中當會計", days_ago=60, path="profile"),
            self._mem("m1", "他不吃香菜", days_ago=50),
            self._mem("m2", "他養了一隻柴犬叫麻糬", days_ago=40),
        ]

    def _build(self, owui, query, now=NOW):
        with mock.patch("time.time", return_value=now):
            return asyncio.run(self.ctx.build(owui, query, set()))

class GuardReportedSpeechTests(_FixBase):
    """轉述自己當時的話、自己的感受都不算「共同過去」，不記也不刪。"""

    EVIDENCE = f"- 2025-10-22 他說：{OSAKA_USER}｜當時你回的話（只是回應，不是你的經歷）：{OSAKA_REPLY}"

    def test_reported_speech_and_her_own_feelings_are_not_recorded(self):
        for text, said in (("你那次吃了章魚燒，我當時還回說我也想吃。", self.EVIDENCE),
                           ("你那次吃了章魚燒，我當時還回說我也想吃。好懷念喔！", f"他說：{OSAKA_USER}"),
                           ("今天好冷喔，我也好想吃火鍋。你呢？", "好冷")):
            self.assertEqual(line_guard.past_report(text, said, "你還記得我在大阪吃了什麼嗎"), [], text)


class NoReplacementTests(_FixBase):
    def test_made_up_memory_is_never_swapped_for_a_canned_line(self):
        line_guard.PAST_MODE = "log"
        fake = "你上次在北海道吃海鮮丼超開心的。"
        self.assertEqual(W.send_guards(fake, "今天好累", lookup=False, context=self.ctx), fake)


class IsolationTests(_FixBase):
    """REVIEW_PROMPT 受開關控制。"""

    def test_record_turn_always_writes_the_archive(self):
        """回完馬上寫進舊對話，沒有開關。"""
        self.assertNotIn("write_through", line_style.SETTINGS)
        self.assertTrue(self.ctx.record_turn("c1", "u1", "我剛買了鮭魚罐頭", "a1", "好喔", ts=NOW))
        self.assertTrue(self.ctx.search_archive("鮭魚罐頭"))

    def test_review_prompt_closed_marker_is_behind_switch_default_on(self):
        self.assertEqual(line_style.SETTINGS["review_closed"][2], "on")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_style.apply_guards(db, "fresh")
        self.assertTrue(line_memory.REVIEW_CLOSED)
        self.assertIn("【已結束／勿再主動提】", line_memory.review_prompt())
        line_style.set_option(db, "fresh", "review_closed", "off")
        self.assertFalse(line_memory.REVIEW_CLOSED)
        self.assertNotIn("嚴禁省略", line_memory.review_prompt())
        self.assertIn("已結束", line_memory.review_prompt())
        line_style.set_option(db, "fresh", "review_closed", "on")
        self.assertIn("【已結束／勿再主動提】", line_memory.review_prompt())

    def test_new_switches_are_on_the_panel(self):
        for key in ("style_review_closed",):
            self.assertIn(key, line_control_page.PAGE)
        self.assertIn("recall_lex_pct", line_memcheck.NUMBERS)


class SmallFixTests(_FixBase):
    def test_batch_low_must_stay_below_high(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_memcheck.apply(db, "s")
        msg = line_memcheck.set_option(db, "s", "history_batch_low", 16)
        self.assertIn("小於", msg)
        self.assertEqual(line_memcheck.number("history_batch_low"), 8)
        msg = line_memcheck.set_option(db, "s", "history_batch_high", 8)
        self.assertIn("大於", msg)
        self.assertEqual(line_memcheck.number("history_batch_high"), 16)
        # 就算舊設定已經存成 low == high，批次截斷也要留出至少一回合的空間
        line_memcheck._numbers["history_batch_low"] = 10
        line_memcheck._numbers["history_batch_high"] = 10
        line_memory.HISTORY_TOKENS = 100000
        branch = []
        for i in range(12):
            branch += [{"id": f"u{i}", "role": "user", "content": f"第{i}輪"},
                       {"id": f"a{i}", "role": "assistant", "content": "好"}]
        branch.append({"id": "u12", "role": "user", "content": "最新"})
        chat = {}
        tokens = [line_memory.estimate_tokens(m["content"]) for m in branch]
        first = line_memory.batch_window(chat, branch, tokens)
        branch2 = branch + [{"id": "a12", "role": "assistant", "content": "好"},
                            {"id": "u13", "role": "user", "content": "再一句"}]
        tokens2 = [line_memory.estimate_tokens(m["content"]) for m in branch2]
        second = line_memory.batch_window(chat, branch2, tokens2)
        self.assertEqual(first, second)  # 下一輪起點不變（前綴穩定）

if __name__ == "__main__":
    unittest.main()

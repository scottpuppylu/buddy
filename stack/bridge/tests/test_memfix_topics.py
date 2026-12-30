"""話題閘門。只用假資料與暫存目錄。"""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_care  # noqa: E402
import line_cooldown  # noqa: E402
import line_guard  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_reachout  # noqa: E402
import line_style  # noqa: E402
import line_topics as T  # noqa: E402
import xl_base as W  # noqa: E402

NOW = 1_800_000_000.0


class TopicDetectAndStateTests(unittest.TestCase):
    """話題擋住的句子拿掉，同一行其他的留著。"""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)

    def test_questions_not_marked_done_t9_and_mixed_sentence_keeps_done_v44(self):
        self.assertEqual(T.detect("履歷搞定了？"), [])
        self.assertEqual(T.detect("簡報做完了?"), [])
        self.assertEqual(T.detect("報告明天再說嗎？"), [])
        self.assertEqual(T.detect("簡報搞定了，晚上吃什麼？"), [("簡報", "done")])
        self.assertEqual(T.detect("簡報搞定了"), [("簡報", "done")])

    def test_long_message_over_200_chars_still_detected_v45(self):
        prefix = "今天去外面繞了一大圈順便處理好多生活雜事，" * 14  # > 260 字
        self.assertGreater(len(prefix), 220)
        self.assertEqual(T.detect(prefix + "算了，展覽的事先放著"), [("展覽", "parked")])
        self.assertIn("topic_max_chars", line_memcheck.NUMBERS)

    def test_permanent_hush_does_not_expire_and_topic_days_choices_v47(self):
        T.observe(self.db, "u", "前任的事永遠別再提", now=NOW)
        closed = T.closed(self.db, "u", NOW + 365 * 86400)
        self.assertTrue(any(t == "前任" and s == "hush" for t, s in closed), closed)
        self.assertNotIn("topic_days", line_style.SETTINGS)  # 不照時間失效，天數設定拿掉

    def test_casual_mention_does_not_reopen_but_real_reopen_does_t8(self):
        T.observe(self.db, "u", "簡報搞定了", now=NOW)
        self.assertEqual(T.closed(self.db, "u", NOW + 1), [("簡報", "done")])
        # 順口提到不該翻回進行中
        T.observe(self.db, "u", "還好簡報早就弄完了，今天去吃拉麵", now=NOW + 10)
        self.assertEqual(T.closed(self.db, "u", NOW + 11), [("簡報", "done")])
        T.observe(self.db, "u", "剛想到簡報已經結束了心情真好", now=NOW + 20)
        self.assertEqual(T.closed(self.db, "u", NOW + 21), [("簡報", "done")])
        # 真的重新卡住／退回才重新打開
        T.observe(self.db, "u", "欸簡報被老闆退回來了", now=NOW + 30)
        self.assertEqual(T.closed(self.db, "u", NOW + 31), [])

        # hush 不因順口提到而自動打開
        T.observe(self.db, "u", "考績的事永遠不要再提", now=NOW + 40)
        T.observe(self.db, "u", "今天部門考績怎麼辦", now=NOW + 50)
        self.assertTrue(any(t == "考績" for t, _ in T.closed(self.db, "u", NOW + 51)))

    def test_query_continuation_and_sentence_level_filter_t1_t11(self):
        gate = T.Gate([("簡報", "done")], "結果呢？")
        self.assertIn("墾丁", gate.query("昨天訂的墾丁飯店"))
        gate2 = T.Gate([("簡報", "done")], "所以後來怎麼了")
        self.assertIn("簡報", gate2.query("下午去客戶那邊簡報"))

        # 同一行裡只有前一句講到簡報、後一句講拉麵，應保留拉麵那句
        text = "【可能相關的舊對話片段】\n- 2026-11-19 摘要：早上把簡報弄完。晚上去吃超好吃的拉麵。"
        filtered = T.Gate([("簡報", "done")], "今天好餓").filter(text)
        self.assertNotIn("簡報", filtered)
        self.assertIn("拉麵", filtered)

    def turns(self, *said):
        """一則一則看，回傳最後一輪結束的事。"""
        gate = None
        for text in said:
            gate = T.gate(self.db, "u", T.strip_markers(text), T.last_prompt(self.db, "u"))
        self.assertIsNotNone(gate)
        return gate.items

    def test_done_without_a_name_means_the_last_thing_he_said_v43(self):
        # 以前上一句讀 reply_log（只記閒聊），「搞定了」會算到更早的「心情超差」
        self.assertEqual(self.turns("我跟朋友吵架了，心情超差", "我在弄墾丁行程", "搞定了"),
                         [("墾丁行程", "done")])

    def test_old_reply_log_is_not_read(self):  # 舊表留著，但裡面更早的閒聊不再當上一句
        line_style.record(self.db, "u", "我跟朋友吵架了，心情超差", "抱抱")
        self.assertEqual(self.turns("我在弄墾丁行程", "搞定了"), [("墾丁行程", "done")])

    def test_previous_is_his_own_and_skips_commands(self):
        T.observe(self.db, "other", "幫我訂高鐵票", now=NOW)
        self.assertEqual(self.turns("我在弄墾丁行程", "/用量", "搞定了"), [("墾丁行程", "done")])

    BEFORE = ("我跟朋友吵架了，心情超差", "幫我查墾丁天氣")

    def test_the_program_never_guesses_that_he_gave_up_ki112(self):
        """是不是不用了由她看原話判斷：真的取消和只是有那兩個字的，程式都不記。"""
        for text in ("算了，還是幫我查", "我算了一下", "他說算了", "這題你算了嗎？", "算了，不用查", "如果算了呢", "查到了嗎？",
                     "算了算了沒關係", "不去了", "取消好了"):
            with self.subTest(text=text):
                self.db.execute("DROP TABLE IF EXISTS topic_state")
                self.assertEqual(self.turns(*self.BEFORE, text), [])

    def test_old_guesses_stop_counting_ki112(self):
        T.init(self.db)
        self.db.executemany("INSERT INTO topic_state VALUES ('line', 'u', ?, ?, ?, ?)",
                            [("墾丁天氣", "cancelled", NOW, T.FOREVER), ("履歷", "parked", NOW, T.FOREVER)])
        self.assertEqual(T.closed(self.db, "u", NOW + 1), [("履歷", "parked")])


class GateIntegrationTests(unittest.TestCase):
    """話題什麼時候放開、什麼時候照擋。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        line_care.init(self.db)
        self.addCleanup(self.db.close)

    def test_voice_note_and_pet_mark_stripped_everywhere_v46(self):
        noisy = f"展覽的事先放著吧\n{app.VOICE_NOTE}"
        self.assertEqual(T.detect(noisy), [("展覽", "parked")])
        line_cooldown.remember(self.db, "u", "健身房")
        gate = T.gate(self.db, "u", T.strip_markers(noisy))
        self.assertIsNotNone(gate)
        self.assertFalse(any("轉文字" in t or "錯字" in t for t, _ in gate.items))

        # extract_recent / transcript 也不得保留 VOICE_NOTE / PET_MARK 字串
        tr = line_memory.transcript([{"role": "user", "content": f"{line_reachout.PET_MARK}我喜歡喝烏龍茶\n{app.VOICE_NOTE}"}])
        self.assertNotIn("轉文字", tr[0]["content"])
        self.assertNotIn(line_reachout.PET_MARK, tr[0]["content"])
        self.assertIn("烏龍茶", tr[0]["content"])

    # 桌面對話的話題閘門在大腦的脈絡裡，不在這裡測。


if __name__ == "__main__":
    unittest.main()

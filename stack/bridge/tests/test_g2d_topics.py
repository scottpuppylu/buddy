"""「別主動提」的話題標記不照時間失效。"""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import line_topics as T  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400


class NoTimeExpiryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        T.init(self.db)
        T.observe(self.db, "u", "簡報搞定了", now=NOW)
        T.observe(self.db, "u", "日本旅行弄好了", now=NOW + 10)
        T.observe(self.db, "u", "搬家的事先放著", now=NOW + 20)

    def _closed_topics(self, at):
        return {t for t, _ in T.closed(self.db, "u", at)}

    def test_day_8_and_day_30_she_still_does_not_raise_them(self):
        for day in (8, 30, 365):
            at = NOW + day * DAY
            self.assertEqual(self._closed_topics(at), {"簡報", "日本旅行", "搬家"}, day)
            # 主動開口：寫出來提到就略過，附註也帶著
            self.assertEqual(T.blocks(self.db, "u", "欸你簡報後來怎麼樣了？", at), "簡報", day)
            self.assertEqual(T.blocks(self.db, "u", "日本旅行還要去嗎", at), "日本旅行", day)
            # 一般回話：撈回的記憶裡提到進度的句子照樣拿掉；她自己問起就讓她問（不刪她的句子）
            gate = T.gate(self.db, "u", "今天好累喔", now=at)
            self.assertNotIn("簡報下週要交", gate.filter("- 簡報下週要交，他很緊張。"))
            self.assertFalse(hasattr(gate, "strip_reply"))
            self.assertIn("【話題狀態】", gate.note())

    def test_rows_are_kept_not_deleted(self):
        T.observe(self.db, "u", "隨便聊聊", now=NOW + 60 * DAY)
        n = self.db.execute("SELECT COUNT(*) FROM topic_state WHERE state!='active'").fetchone()[0]
        self.assertEqual(n, 3)

    def test_he_mentions_it_again_with_reopen_cue(self):
        at = NOW + 30 * DAY
        T.observe(self.db, "u", "欸簡報被老闆退回來了", now=at)
        self.assertNotIn("簡報", self._closed_topics(at + 1))
        # 解除後的列還在（state=active），不刪
        self.assertEqual(self.db.execute("SELECT state FROM topic_state WHERE topic='簡報'").fetchone()[0], "active")

    def test_he_invites_explicitly(self):
        at = NOW + 30 * DAY
        T.observe(self.db, "u", "以後都不要再提前公司", now=NOW)
        self.assertIn("前公司", self._closed_topics(at))
        T.observe(self.db, "u", "可以提前公司了", now=at)
        self.assertNotIn("前公司", self._closed_topics(at + 1))

    def test_casual_mention_only_unblocks_that_turn(self):
        at = NOW + 30 * DAY
        gate = T.gate(self.db, "u", "我今天在想搬家的事", now=at)
        self.assertNotIn("搬家", [t for t, _ in gate.items])  # 他這一則自己提到：這輪照常聊
        self.assertIn("搬家", self._closed_topics(at + 1))      # 但標記沒解除

    def test_old_expired_rows_are_revived_by_init(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        T.init(db)
        db.execute("INSERT INTO topic_state VALUES ('line', 'u', '論文', 'done', ?, ?)", (NOW, NOW + 7 * DAY))
        T.init(db)
        self.assertEqual(T.closed(db, "u", NOW + 30 * DAY), [("論文", "done")])

    def test_note_cap(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        nouns = ["展覽", "論文", "健身", "履歷", "報稅", "抽獎", "聚餐", "會議", "相機", "球賽",
                 "裝潢", "保險", "車貸", "考照", "家教"]
        for i, noun in enumerate(nouns):
            T.observe(db, "u", f"{noun}的事先放著", now=NOW + i)
        T.observe(db, "u", "晚安", now=NOW + DAY)
        gate = T.gate(db, "u", "今天好累", now=NOW + 100 * DAY)
        listed = gate.note().split("：", 2)[-1]
        self.assertEqual(sum(1 for n in nouns if n in listed), T.NOTE_MAX)
        self.assertIn("家教", listed)          # 最新的優先
        self.assertNotIn("展覽", listed)
        self.assertEqual(T.blocks(db, "u", "展覽去看了嗎", NOW + 100 * DAY), "展覽")  # 比對看全部

    def test_panel_shows_closed_without_countdown(self):
        rows = T.panel_state(self.db, "u", NOW + 40 * DAY)
        self.assertEqual({r["topic"] for r in rows}, {"簡報", "日本旅行", "搬家"})
        self.assertTrue(all(r["left"] == "永久" for r in rows))


if __name__ == "__main__":
    unittest.main()

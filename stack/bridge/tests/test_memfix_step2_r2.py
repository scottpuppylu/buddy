"""使用者刪掉的記憶不被回滾帶回；
永久不提可以解除（他明確邀請、設定頁按鈕）；「他在 X 工作。」這類身分句在話題先放著時保留；
寬限輪的摘要、「別提了」靠前文抽話題要修剪。只用假資料、記憶體 DB。"""
import asyncio
import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for p in (str(BRIDGE), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import line_control_page  # noqa: E402
import line_cooldown  # noqa: E402
import line_topics as T  # noqa: E402
import line_web_panel  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    return db


class HushReleaseTests(unittest.TestCase):
    """永久不提，他明確邀請（想聊、可以提了、我們聊聊、聊一下）就解除；只是提到或夥伴提起不算。"""

    def setUp(self):
        self.db = _db()
        self.addCleanup(self.db.close)
        T.observe(self.db, "u", "以後都不要再提前老闆", now=NOW)
        for i, text in enumerate(("今天好累", "晚餐吃拉麵", "明天要上班")):
            T.observe(self.db, "u", text, now=NOW + 60 * (i + 1))
        self.assertIn(("前老闆", "hush"), T.closed(self.db, "u", NOW + 300))

    def until(self, topic):
        row = self.db.execute("SELECT state, until FROM topic_state WHERE topic=?", (topic,)).fetchone()
        return (row[0], row[1]) if row else None

    def test_invitation_reopens_permanent_hush_n2(self):
        g1 = T.gate(self.db, "u", "我想聊一下前老闆", "明天要上班", now=NOW + DAY)
        self.assertEqual(g1.items, [])
        g2 = T.gate(self.db, "u", "對啊他很過分", "我想聊一下前老闆", now=NOW + DAY + 60)
        self.assertNotIn("前老闆", [t for t, _ in T.closed(self.db, "u", NOW + DAY + 61)])
        out = g2.filter_messages([
            {"role": "user", "content": "我想聊一下前老闆"},
            {"role": "assistant", "content": "好啊，前老闆怎麼了？"},
            {"role": "user", "content": "對啊他很過分"},
        ])
        self.assertNotIn(T.PLACEHOLDER, [m["content"] for m in out])
        self.assertEqual(g2.filter("他前老闆叫青禾，是做文具的。"), "他前老闆叫青禾，是做文具的。")

    def test_reopened_topic_gets_normal_until_n7(self):
        T.observe(self.db, "u", "可以提前老闆了", now=NOW + DAY)
        state, until = self.until("前老闆")
        self.assertEqual(state, "active")
        # 回到進行中的列也不刪、不照時間過期；只是不再擋
        self.assertNotIn(("前老闆", "hush"), T.closed(self.db, "u", NOW + 2 * DAY))

    def test_various_invitations_n2(self):
        for i, text in enumerate(("我們聊聊前老闆吧", "聊一下前老闆好不好", "前老闆的事可以聊了", "我想跟你說說前老闆")):
            db = _db()
            self.addCleanup(db.close)
            T.observe(db, "u", "以後都不要再提前老闆", now=NOW)
            T.observe(db, "u", text, now=NOW + 100 + i)
            self.assertNotIn("前老闆", [t for t, _ in T.closed(db, "u", NOW + 200)], text)

    def test_just_mentioning_or_refusing_does_not_reopen_n2(self):
        for text in ("前老闆今天傳訊息來", "我不想聊前老闆", "別跟我聊前老闆", "你幹嘛一直講前老闆",
                     "我想聊一下工作", "前老闆"):
            T.observe(self.db, "u", text, now=NOW + DAY)
            self.assertIn(("前老闆", "hush"), T.closed(self.db, "u", NOW + DAY + 1), text)

    def test_reply_mentioning_topic_does_not_reopen_n2(self):
        """夥伴自己提起（回覆、主動訊息）不經過 observe，不會解除；上一則是她說的也一樣。"""
        T.observe(self.db, "u", "今天好累", "我們聊聊前老闆吧。", now=NOW + DAY)
        self.assertIn(("前老闆", "hush"), T.closed(self.db, "u", NOW + DAY + 1))

    def test_invitation_also_clears_cooldown_row_n2(self):
        db = _db()
        self.addCleanup(db.close)
        line_cooldown.init(db)
        with db:
            db.execute("INSERT INTO hush_topics VALUES ('line', 'u', '前老闆', ?, ?)", (NOW, NOW + 30 * DAY))
        T.observe(db, "u", "以後都不要再提前老闆", now=NOW)
        T.observe(db, "u", "我想聊一下前老闆", now=NOW + 100)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM hush_topics WHERE topic='前老闆'").fetchone()[0], 0)

    def test_release_only_touches_named_topic_n2(self):
        T.observe(self.db, "u", "吉他的事先放著", now=NOW + 400)
        msg = T.release(self.db, "u", "前老闆", now=NOW + DAY)
        self.assertIn("前老闆", msg)
        self.assertEqual(self.until("前老闆")[0], "active")
        self.assertNotIn(("前老闆", "hush"), T.closed(self.db, "u", NOW + DAY + 1))
        self.assertEqual(self.until("吉他")[0], "parked")
        self.assertIn("沒有", T.release(self.db, "u", "不存在的事", now=NOW + DAY))

    def test_panel_release_op_validates_and_releases_n2(self):
        hooks = {}
        out = asyncio.run(line_web_panel.act(self.db, None, "u", {"op": "topic_release", "value": "前老闆"}, hooks))
        self.assertIn("前老闆", out)
        self.assertNotIn("前老闆", [t for t, _ in T.closed(self.db, "u")])
        for bad in (None, "", ["前老闆"], {"x": 1}, "x" * 200):
            res = asyncio.run(line_web_panel.act(self.db, None, "u", {"op": "topic_release", "value": bad}, hooks))
            self.assertIsInstance(res, str)

    def test_panel_shows_topic_list_with_release_button_n2(self):
        state = T.panel_state(self.db, "u")
        self.assertTrue(any(x["topic"] == "前老闆" and x["key"] == "hush" for x in state))
        self.assertIn("topic_release", line_control_page.PAGE)
        self.assertIn("topic_list", line_control_page.PAGE)

KEEP = (  # parked 話題時應保留的身分句
    ("工作", "他在書店工作。"),
    ("工作", "他做半導體工作。"),
    ("工作", "他目前在銀行工作。"),
    ("工作", "他從事行銷工作。"),
    ("工作", "他的工作是店長。"),
    ("工作", "他是做軟體工作的。"),
    ("吉他", "他喜歡彈吉他。"),
    ("吉他", "他家裡有一把吉他。"),
    ("日文", "他在補習班教日文。"),
    ("生日派對", "他的生日是三月五號，不太辦生日派對。"),
)
DROP = (  # parked 話題時應拿掉的事件句
    ("工作", "工作上那個專案延期了。"),
    ("工作", "他的工作是下週要交的那份。"),
    ("工作", "他在公司工作到很晚，最近壓力很大。"),
    ("工作", "明天要跟主管談工作的事。"),
    ("工作", "他的工作是這個月最頭痛的事。"),
    ("吉他", "吉他課下週要補。"),
    ("生日派對", "他的生日派對在週六。"),
    ("日文", "日文檢定還沒準備。"),
    ("工作", "我在做那份工作。"),
    ("工作", "工作是他現在最煩的。"),
)


class ProfileSentenceTests(unittest.TestCase):
    """話題先放著時，「他在 X 工作。」這類身分句保留；事件句照擋；「是」只認身分句型。"""

    def test_work_identity_sentence_kept_n3(self):
        gate = T.Gate([("工作", "parked")], "今天好累")
        self.assertEqual(gate.filter("他在書店工作。"), "他在書店工作。")
        self.assertEqual(gate.filter("工作上那個專案延期了。"), "")

    def test_recall_question_keeps_company_n3(self):
        gate = T.Gate([("工作", "parked")], "你記得我在哪上班嗎")
        core = "## 關於他\n- 他在書店工作。\n- 工作上那個專案延期了。\n- 他喜歡拉麵。"
        out = gate.filter(core)
        self.assertIn("書店", out)
        self.assertNotIn("專案延期", out)

    def test_retention_set_n3(self):
        wrong = []
        for topic, sentence in KEEP:
            if T.Gate([(topic, "parked")], "今天好累").filter(sentence) != sentence:
                wrong.append(("應保留", topic, sentence))
        for topic, sentence in DROP:
            if T.Gate([(topic, "parked")], "今天好累").filter(sentence):
                wrong.append(("應拿掉", topic, sentence))
        self.assertEqual(wrong, [])

    def test_hush_still_blocks_identity_n3(self):
        gate = T.Gate([("工作", "hush")], "今天好累")
        self.assertEqual(gate.filter("他在書店工作。"), "")


# ---------- 小項 ----------
class MinorTests(unittest.TestCase):
    def test_grace_turn_keeps_system_summary_n1(self):
        db = _db()
        self.addCleanup(db.close)
        T.observe(db, "u", "最近一直在改履歷好煩", now=NOW - 3 * DAY)
        T.gate(db, "u", "履歷搞定了！", "最近一直在改履歷好煩", now=NOW)
        gate2 = T.gate(db, "u", "對啊所以我超開心", "履歷搞定了！", now=NOW + 60)
        out = gate2.filter_messages([
            {"role": "system", "content": "摘要：他在改履歷。"},
            {"role": "user", "content": "履歷搞定了！"},
            {"role": "assistant", "content": "太好了。"},
            {"role": "user", "content": "對啊所以我超開心"},
        ])
        self.assertIn("摘要：他在改履歷。", [m["content"] for m in out])

    def test_summary_dropped_after_grace_n1(self):
        gate = T.Gate([("履歷", "done")], "晚餐吃什麼")
        out = gate.filter_messages([
            {"role": "system", "content": "摘要：他在改履歷。"},
            {"role": "user", "content": "晚餐吃什麼"},
        ])
        self.assertNotIn("履歷", "\n".join(m["content"] for m in out))

    def test_dont_mention_uses_trimmed_previous_topic_n2(self):
        self.assertEqual(T.detect("別提了", "履歷又被退了"), [("履歷", "hush")])
        self.assertEqual(T.detect("先放著", "簡報又被打槍了"), [("簡報", "parked")])


if __name__ == "__main__":
    unittest.main()

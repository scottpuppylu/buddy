"""

- 他說「X 別提」：記下來；大腦每輪把「他 MM/DD 說過 X 別提」放進她看得到的地方，閒時醒來也看得到。
  不刪記憶、不擋她說話；回想只把含 X、這句又沒提到 X 的記憶排後面；他自己提到 X 就照常。
- 口頭禪不是 hush：「別提醒我啦」「別提了啦好好笑」。
- 怎麼找、帶不帶在 test_recall_model。
- 記憶本身和查記憶的工具不受影響（排序只影響這一輪被動帶進來的）。

一律假大腦、:memory: sqlite，不打 API、不讀金鑰、不載入真的模型。
"""
from __future__ import annotations

import time
import unittest
from unittest import mock

from test_self_mem import OWNER, Base, write_live  # noqa: E402  # 會把 bridge 加進 sys.path

import guard_events  # noqa: E402
import her_name  # noqa: E402
import line_cooldown  # noqa: E402
import line_deliver  # noqa: E402
import xl_host  # noqa: E402
import xl_idle  # noqa: E402

DAY = 86400


def mem(mid, content, path="line/preferences", at=5):
    return {"id": mid, "path": path, "content": content, "updated_at": at}


class Remember(unittest.TestCase):
    """清單只收她記的那件事；紀錄只有話題雜湊。是不是要她別提由她判斷（test_semgate3_sort.Topics）。"""

    def test_logged_without_content(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with mock.patch.object(guard_events, "note") as note:
            self.assertEqual(line_cooldown.remember(db, "u", "喝水"), "喝水")
            self.assertEqual(line_cooldown.remember(db, "u", "  "), "")
        self.assertEqual(note.call_args[0][:2], ("HUSH", "topic:" + line_cooldown.topic_id("喝水")))
        self.assertNotIn("喝水", repr(note.call_args))

    def test_word_list_is_gone(self):
        import app  # noqa: PLC0415
        for name in ("hush_remember", "topic_turn"):
            self.assertFalse(hasattr(app, name))
        for name in ("detect", "hear"):
            self.assertFalse(hasattr(line_cooldown, name))


class Facts(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.now = time.time()

    def test_all_identities_merged_and_expired_dropped(self):
        line_cooldown.remember(self.db, "line-u", "考試", now=self.now - DAY)
        line_cooldown.remember(self.db, "dc-u", "值班", until=self.now + DAY, now=self.now - 2 * DAY)
        line_cooldown.remember(self.db, "dc-u", "舊室友", until=self.now - 23 * DAY, now=self.now - 30 * DAY)  # 他講的期限過了
        got = line_cooldown.facts(self.db, ["line-u", "dc-u", None], self.now)
        self.assertEqual([row[0] for row in got], ["考試", "值班"])
        lines = line_cooldown.fact_lines(got)
        self.assertIn("「考試」的事別提（", lines[0])
        self.assertIn("到 " + time.strftime("%m/%d", time.localtime(self.now + DAY)) + " 為止", lines[1])
        self.assertIn(time.strftime("%m/%d", time.localtime(self.now - DAY)), lines[0])

    def test_idle_wake_sees_same_facts(self):
        line_cooldown.remember(self.db, OWNER, "減肥", now=self.now - 3600)
        facts = xl_idle.wake_facts(self.db, OWNER, self.now)
        self.assertIn("他說過別提的", facts)
        self.assertIn("「減肥」的事別提", facts)


EXAM = mem("m-exam", "使用者下週三要考統計學期末考，很緊張")
EXAM2 = mem("m-exam2", "使用者說考試週都靠咖啡撐過去", at=6)
SHOP = mem("m-shop", "使用者上次說巷口那家拉麵店叫一蘭，湯頭很濃", at=7)
NAP = mem("m-nap", "使用者週末喜歡睡午覺", at=4)


class Turn(Base):
    """整輪：每輪都帶「他說過別提」；記憶本身不動。"""

    def setUp(self):
        super().setUp()
        write_live(self.archive, [EXAM, EXAM2, NAP, SHOP])

    def test_hush_fact_every_owner_turn(self):
        line_cooldown.remember(self.db, OWNER, "考試", now=self.now - 20 * 3600)
        for n in range(3):
            prompt = self.say(f"今天午餐吃什麼好呢{n}", mid=str(n))
            self.assertIn(xl_host.HUSH_HEAD, prompt)
            self.assertIn("「考試」的事別提", prompt)
            self.assertTrue(prompt.rstrip().endswith(f"今天午餐吃什麼好呢{n}"))

    def test_hush_fact_not_for_others(self):
        line_cooldown.remember(self.db, OWNER, "考試", now=self.now - 3600)
        self.host.receive({"channel": "discord", "chat": "room-1", "sender": "someone-else", "message_id": "x",
                           "text": "嗨"})
        self.host.process_one()
        self.assertTrue(all(xl_host.HUSH_HEAD not in p for p in self.brain.prompts))

    def test_no_hush_no_block(self):
        prompt = self.say("今天好累喔")
        self.assertNotIn(xl_host.HUSH_HEAD, prompt)

    def test_hushed_memory_still_in_pool_for_tools(self):
        """記憶本身不動：召回池（my_log／查記憶用的同一張表）照樣有含 X 的那條。"""
        line_cooldown.remember(self.db, OWNER, "考試", now=self.now - 3600)
        self.say("今天好累喔")
        self.assertIn("m-exam", [m["id"] for m in xl_host._recall_pool(self.host)])


class QuietFacts(Base):
    """話題過不過期由她判斷，程式只附「N 天沒動靜」；不藏、不降權、不刪。"""

    def test_recall_line_has_quiet_days(self):
        old = {"id": "q-old", "path": "line/preferences", "content": "使用者最喜歡的工坊是青瓷坊",
               "updated_at": self.now - 10 * DAY}
        new = {"id": "q-new", "path": "line/shared", "content": "使用者昨天去看青瓷坊展覽", "updated_at": self.now - 3600}
        write_live(self.archive, [old, new])
        text, ids = xl_host._recall_lead(self.host, "青瓷坊今天會開窯嗎")
        self.assertEqual(set(ids), {"q-old", "q-new"})  # 舊的照樣帶（不藏）
        self.assertIn("使用者最喜歡的工坊是青瓷坊（10 天沒動靜）", text)
        self.assertNotIn("展覽（", text)  # 一天內的不附

    def test_idle_mind_quiet_days(self):
        import xl_mind  # noqa: PLC0415
        xl_mind.init(self.db)
        xl_mind.add(self.db, OWNER, "worry", "chat", "他的體檢報告還沒出來", now=self.now - 5 * DAY)
        xl_mind.add(self.db, OWNER, "want", "chat", "想看那篇釉色分析", now=self.now - 3600)
        lines = xl_idle._mind_lines(self.db, OWNER, 5, stamp=self.now)
        self.assertIn("記的，還沒動過；5 天沒動靜；", "\n".join(lines))  # 前面多了編號和狀態
        self.assertIn("想看那篇釉色分析（今天記的，還沒動過；", "\n".join(lines))


class EmotionSpeaker(unittest.TestCase):
    """情緒錨點那條是他的經歷；夥伴的回應（安慰、陪他、回他的話）不寫進他的記憶。開關保留開啟。"""

    def test_her_sentence_is_not_cut_by_words(self):
        """以前用「安慰、陪、回他」這些字去刪她寫的句子，會連他說的一起刪。現在原樣存。"""
        import asyncio  # noqa: PLC0415
        import test_memx_write as W  # noqa: PLC0415
        case = W.Base()
        case.setUp()
        self.addCleanup(case.doCleanups)
        for text, said in (("那天晚上跟小星說，跟合夥三年的夥伴拆夥了，覺得好孤單。", "我跟合夥三年的夥伴拆夥了"),
                           ("他去了小星推薦的那家拉麵店，吃完心情好很多", "我去吃了你推薦的那家，心情好很多"),
                           ("他說小星陪他聊完以後好多了", "跟你聊完好多了"),
                           ("社團徵選沒上，練了兩個月，當晚很難過想哭", "社團徵選沒上，練了兩個月，好想哭")):
            with self.subTest(text):
                web = case.run_review([said], [{"type": "episode", "content": text, "evidence": said, "emotional_weight": 9}])
                self.assertEqual([m["content"] for m in web.items.values()], [text])

    def test_rule_says_his_side_only(self):
        import line_memreuse  # noqa: PLC0415
        self.assertIn(her_name.HER + "的回應", line_memreuse.EMOTION_RULE)
        self.assertTrue(line_memreuse.SWITCHES["emotion_anchor"][1])  # 開關保留開啟


if __name__ == "__main__":
    unittest.main()

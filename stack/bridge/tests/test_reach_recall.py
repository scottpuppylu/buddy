"""她主動傳過的話，下一輪聊天要記得。
主動訊息（心跳）不經大腦會話，只寫 reachout_log；修正後使用者的輪次在最前面用【剛說過】帶她最近主動說過、
這個會話還沒帶過的話（放成附註的話，她會說對話裡看不到、不能認）。

一律假大腦、:memory: sqlite，不打 API、不讀金鑰。
"""
from __future__ import annotations

import datetime
import sqlite3
import unittest
from unittest import mock

from test_audit1_work import CHAT, OWNER, Clock, FixedBrain  # noqa: E402  # 會把 bridge 加進 sys.path

import line_ownlife  # noqa: E402
import line_reachout  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_sqlite  # noqa: E402

DUCK = "剛看到章魚那篇，牠們打盹的時候身上顏色會一直換，像在作夢一樣耶，看得我愣了好一下。"


def reached(db, at, text, sender=OWNER, channel=None):
    line_reachout.init(db)
    with db:
        db.execute("INSERT INTO reachout_log (channel, sender, at, text) VALUES (?, ?, ?, ?)",
                   (channel or line_reachout.CHANNEL, sender, at, text))


class ReachLeadUnit(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")

    def tearDown(self):
        self.db.close()

    def test_no_table_no_rows(self):
        self.assertEqual(xl_host._reach_lead(self.db, 1_800_000_000.0), ("", 0.0))
        self.assertEqual(xl_host._reach_lead(None, 1_800_000_000.0), ("", 0.0))

    def test_recent_kept_old_dropped_order_and_limit(self):
        now = 1_800_000_000.0
        reached(self.db, now - 30 * 3600, "很久以前的話")
        last = xl_host.REACH_MAX
        for i in range(last + 1):
            reached(self.db, now - (last + 2 - i) * 3600, f"第{i}句")
        reached(self.db, now + 60, "未來的不算")
        lead, newest = xl_host._reach_lead(self.db, now)
        self.assertTrue(lead.startswith("【剛說過】"))
        self.assertNotIn("很久以前", lead)
        self.assertNotIn("未來", lead)
        self.assertNotIn("第0句", lead)  # 最多 REACH_MAX 句，留最新的
        self.assertLess(lead.index("第1句"), lead.index(f"第{last}句"))  # 照時間先後
        self.assertIn(f"你：第{last}句", lead)
        self.assertEqual(newest, now - 2 * 3600)

    def test_where_she_said_it_and_what_she_did(self):
        now = 1_800_000_000.0
        reached(self.db, now - 600, "嘿你看這個", channel="pet")
        reached(self.db, now - 300, "記得等等要倒垃圾喔", channel="said:remind")
        lead, _ = xl_host._reach_lead(self.db, now, done="你剛剛幫他做的那件事沒做成。")
        self.assertIn("（桌寵上） 你：嘿你看這個", lead)
        self.assertIn("（提醒他） 你：記得等等要倒垃圾喔", lead)
        self.assertTrue(lead.rstrip().endswith("你剛剛幫他做的那件事沒做成。"))
        for word in ("系統", "附註", "交辦", "電腦那邊"):
            self.assertNotIn(word, lead)
        # 桌寵泡泡最多 PET_MAX 則；只帶給他的（提醒照收件人記）
        for i in range(5):
            reached(self.db, now - 200 + i, f"泡泡{i}", channel="pet")
        reached(self.db, now - 100, "提醒別人的", sender="U_other", channel="said:remind")
        lead, _ = xl_host._reach_lead(self.db, now, sender=OWNER)
        self.assertEqual(lead.count("（桌寵上）"), xl_host.PET_MAX)
        self.assertIn("泡泡4", lead)
        self.assertIn("記得等等要倒垃圾喔", lead)
        self.assertNotIn("提醒別人的", lead)
        # 沒有主動訊息、只有做事的狀態也要帶
        self.assertTrue(xl_host._reach_lead(None, now, done="X")[0].startswith("【剛說過】"))

    def test_after_skips_already_carried(self):
        now = 1_800_000_000.0
        reached(self.db, now - 3 * 3600, "早上那句")
        reached(self.db, now - 3600, "後來那句")
        lead, newest = xl_host._reach_lead(self.db, now, after=now - 3 * 3600)
        self.assertNotIn("早上那句", lead)
        self.assertIn("後來那句", lead)
        self.assertEqual(xl_host._reach_lead(self.db, now, after=newest), ("", newest))

    def test_long_text_clipped(self):
        now = 1_800_000_000.0
        reached(self.db, now - 60, "字" * (xl_host.REACH_CHARS + 50))
        self.assertIn("…", xl_host._reach_lead(self.db, now)[0])


class ReachLeadInTurn(unittest.TestCase):
    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.clock = Clock()
        self.brain = FixedBrain(CHAT, CHAT, CHAT)
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], clock=self.clock)
        self.host.busy_delay = 0.01
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def say(self, text, sender=OWNER, mid="1"):
        self.host.receive({"channel": "discord", "chat": "room-1", "sender": sender, "message_id": mid, "text": text})
        self.assertTrue(self.host.process_one())
        return self.brain.prompts[-1]

    def test_owner_turn_sees_what_she_sent_this_morning_once(self):
        reached(self.db, self.clock() - 3 * 3600, DUCK)
        prompt = self.say("你到底翻了些什麼啦")
        self.assertIn("【剛說過】", prompt)  # 新會話第一輪核心層排最前面
        self.assertIn("你：剛看到章魚", prompt)
        self.assertTrue(prompt.rstrip().endswith("你到底翻了些什麼啦"))  # 他的話在最後
        # 已經在會話裡了：下一輪不重帶；之後她又主動傳一則，只帶新的那則
        self.assertNotIn("章魚", self.say("欸你不是滑了一堆影片嗎", mid="2"))
        reached(self.db, self.clock() - 1, "又翻到那篇珊瑚產卵的文章")
        prompt = self.say("嗯", mid="3")
        self.assertIn("珊瑚", prompt)
        self.assertNotIn("章魚", prompt)

    def test_nothing_sent_no_lead(self):
        self.assertNotIn("【剛說過】", self.say("嗨"))

    def test_not_for_other_people(self):
        reached(self.db, self.clock() - 60, DUCK)
        self.assertNotIn("章魚", self.say("你是誰", sender="U_someone_else", mid="2"))


DIGEST = line_ownlife.LIFE_HEADER + "\n- 12/06 讀了章魚那篇：睡著也會變色"
RECALL = line_ownlife.RECALL_HEADER_TOPIC + "\n- 12/05 滑到一篇珊瑚產卵的"


class OwnLifeInTurn(ReachLeadInTurn):
    """她讀的筆記（line_ownlife）進大腦：索引同一個會話沒變不重帶，話題碰到的那幾則說一次。"""

    def setUp(self):
        super().setUp()
        self.host.life_owner = OWNER
        self.block = DIGEST
        self.calls = []

        def fake(db, owner, now=None, query="", carry=None):
            self.calls.append((owner, query))
            return self.block
        patcher = mock.patch.object(line_ownlife, "chat_block", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_digest_once_and_touched_notes_once(self):
        prompt = self.say("你最近看了什麼")
        self.assertIn("讀了章魚", prompt)
        self.assertEqual(self.calls[-1], (OWNER, "你最近看了什麼"))
        self.assertTrue(prompt.rstrip().endswith("你最近看了什麼"))
        self.assertNotIn("讀了章魚", self.say("嗯", mid="2"))  # 會話裡已經有了
        self.block = DIGEST + "\n\n" + RECALL
        prompt = self.say("那珊瑚呢", mid="3")
        self.assertIn("滑到一篇珊瑚", prompt)
        self.assertNotIn("讀了章魚", prompt)
        self.assertNotIn("滑到一篇珊瑚", self.say("珊瑚比章魚安靜很多", mid="3b"))  # 剛剛說過了
        self.block = DIGEST + "\n- 12/06 又看了一篇水母"  # 索引變了就重帶
        self.assertIn("水母", self.say("還有呢", mid="4"))

    def test_not_for_other_people_or_when_broken(self):
        self.assertNotIn("章魚", self.say("你是誰", sender="U_someone_else", mid="2"))
        self.block = ""
        self.assertNotIn("【你最近自己的生活", self.say("嗨", mid="3"))


if __name__ == "__main__":
    unittest.main()

"""她對自己知道多少：
使用者的輪次用第一人稱、只有她看得到的【現場】帶她心裡還沒收尾的事（她自己選的做法）
和她之前自己說過的話。
每個來源三種測試：帶到、不帶給別人、壞掉不擋聊天。

一律假大腦、:memory: sqlite，不打 API、不讀金鑰。
"""
from __future__ import annotations

import sqlite3
import time
import types
import unittest
from unittest import mock

from test_audit1_work import CHAT, OWNER, Clock, FixedBrain  # noqa: E402  # 會把 bridge 加進 sys.path

import her_name  # noqa: E402
import line_inner  # noqa: E402
import line_mood  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_sqlite  # noqa: E402


def feel(db, what, handling, sender=OWNER, view="有點在意", now=None):
    """心情是她自己記的事件（事情＋她的判斷＋處理方式）；每輪只帶她自己選的做法。"""
    return line_mood.open_event(db, sender, what, view=view, handling=handling, now=now)


def said(db, kind, text, sender=OWNER, at=None):
    line_inner.init(db)
    with db:
        db.execute("INSERT INTO inner_self (channel, sender, kind, text, status, at, last_at) "
                   "VALUES (?, ?, ?, ?, 'active', ?, ?)",
                   (line_inner.CHANNEL, sender, kind, text, at or time.time(), at or time.time()))


class SelfLeadUnit(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.host = types.SimpleNamespace(db=self.db, life_owner=OWNER)

    def tearDown(self):
        self.db.close()

    def test_mood_first_person_handling_only(self):
        feel(self.db, "他說今天要早點回來", "晚上等他回來再跟他說", view="其實蠻開心的")
        lead = xl_host._self_lead(self.host, {"text": "你現在心情怎樣"})
        self.assertTrue(lead.startswith(xl_host.SELF_HEAD))
        self.assertIn("我自己決定的做法：晚上等他回來再跟他說（他說今天要早點回來）", lead)
        self.assertNotIn("其實蠻開心的", lead)  # 她上次的判斷不每輪餵回去（回音室）；現在的心情在 _me_now，一段對話只說一次
        for word in ("系統", "她", her_name.HER):
            self.assertNotIn(word, lead.split("\n", 1)[1])

    def test_nothing_open_no_mood_line(self):
        lead = xl_host._self_lead(self.host, {"text": "嗨"})
        self.assertNotIn("我自己決定的做法", lead)
        eid = feel(self.db, "他放我鴿子", "先不提")
        line_mood.set_closure(self.db, OWNER, eid, "放下了", actor="her")
        lead = xl_host._self_lead(self.host, {"text": "嗨"})
        self.assertNotIn("我自己決定的做法", lead)  # 收尾了就不當成還沒收尾的事帶
        self.assertIn("改了心情・他放我鴿子：放下了", lead)  # 改變帳那格照實記她自己收尾了（不帶判斷）

    def test_a_new_name_is_a_fact_she_has(self):
        """改過名字：她知道現在叫什麼、以前那個也是她。沒改過就沒有這一句。"""
        self.assertNotIn("我現在叫", xl_host._self_lead(self.host, {"text": "嗨"}))
        with mock.patch.object(her_name, "WAS", ("小雨",)):
            self.assertIn(f"我現在叫{her_name.HER}，名字是他改的；以前叫小雨，", xl_host._self_lead(self.host, {"text": "嗨"}))

    def test_selfmem_first_person(self):
        said(self.db, "like", her_name.HER + "喜歡吃鹹酥雞")
        said(self.db, "promise", her_name.HER + "答應週末陪他看日出")
        lead = xl_host._self_lead(self.host, {"text": "你喜歡吃鹹酥雞嗎"})
        self.assertIn("・喜歡：我喜歡吃鹹酥雞", lead)
        self.assertIn("・答應過：我答應週末陪他看日出", lead)  # 期限內的承諾每輪帶
        line_inner.set_setting(self.db, OWNER, "selfmem", "off")
        lead = xl_host._self_lead(self.host, {"text": "你喜歡吃鹹酥雞嗎"})
        self.assertNotIn("鹹酥雞", lead)  # 關了就不帶她說過的
        self.assertNotIn("我之前自己說過的（", lead)

    def test_other_owner_data_not_used(self):
        feel(self.db, "別人惹她生氣", "晾著別人", sender="U_other")
        said(self.db, "like", her_name.HER + "喜歡別人的東西", sender="U_other")
        lead = xl_host._self_lead(self.host, {"text": "你喜歡什麼東西"})
        self.assertNotIn("晾著別人", lead)
        self.assertNotIn("別人的東西", lead)

    def test_broken_returns_empty(self):
        with mock.patch.object(line_mood, "events", side_effect=RuntimeError("x")), \
                mock.patch.object(line_inner, "relevant", side_effect=RuntimeError("y")):
            lead = xl_host._self_lead(self.host, {"text": "嗨"})
        self.assertEqual(lead, "")  # 壞掉的那幾塊不帶，沒有事實就整格不帶
        self.assertEqual(xl_host._self_lead(types.SimpleNamespace(db=None), {"text": "嗨"}), "")


class SelfLeadInTurn(unittest.TestCase):
    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.clock = Clock()
        self.brain = FixedBrain(CHAT, CHAT, CHAT)
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], clock=self.clock)
        self.host.busy_delay = 0.01
        self.host.life_owner = OWNER
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")
        feel(self.db, "早上看到好文章", "找機會分享給他", now=self.clock())

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def say(self, text, sender=OWNER, mid="1"):
        self.host.receive({"channel": "discord", "chat": "room-1", "sender": sender, "message_id": mid, "text": text})
        self.assertTrue(self.host.process_one())
        return self.brain.prompts[-1]

    def test_owner_turn_knows_her_open_things_once_per_session(self):
        prompt = self.say("你今天心情怎樣")
        self.assertIn("我自己決定的做法：找機會分享給他", prompt)
        self.assertTrue(prompt.rstrip().endswith("你今天心情怎樣"))
        self.assertNotIn("我自己決定的做法", self.say("那現在呢", mid="2"))  # 這個會話說過了，不用每句再念

    def test_me_now_sits_right_before_his_words_once(self):
        """現在的我緊接在他這句前面；同一段對話裡沒變的不再說，換了想法才帶那一行。"""
        eid = feel(self.db, "他忘記我說過的店", "", view="有點悶", now=self.clock())
        prompt = self.say("在幹嘛")
        self.assertIn("有點悶", prompt.split("【這句】")[0][-600:])
        self.assertNotIn("有點悶", self.say("嗯", mid="2"))
        line_mood.judge(self.db, OWNER, eid, view="其實還好", now=self.clock())
        self.assertIn("其實還好", self.say("喔", mid="3"))
        self.assertNotIn("其實還好", self.say("嗨", sender="U_someone_else", mid="4"))

    def test_not_for_other_people(self):
        self.assertNotIn("我自己決定的做法", self.say("你心情好嗎", sender="U_someone_else", mid="3"))

    def test_broken_does_not_block_chat(self):
        with mock.patch.object(line_mood, "events", side_effect=RuntimeError("x")):
            prompt = self.say("嗨", mid="4")
        self.assertNotIn("我自己決定的做法", prompt)
        self.assertTrue(prompt.rstrip().endswith("嗨"))


class SaidElsewhere(unittest.TestCase):
    """深查報告、桌寵上回他的話：記成她說過的，大腦下一輪【剛說過】看得到（記在主人身分底下）。"""

    def setUp(self):
        import app  # noqa: PLC0415
        import line_reachout  # noqa: PLC0415
        import schedule_host  # noqa: PLC0415
        self.app, self.reach = app, line_reachout
        self.db = sqlite3.connect(":memory:")
        patcher = mock.patch.object(schedule_host, "owner", lambda db, ch=None: OWNER)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.db.close()

    def lead(self):
        return xl_host._reach_lead(self.db, time.time() + 1, sender=OWNER)[0]

    def test_deep_report_is_remembered_under_owner(self):
        self.assertTrue(self.app.said_deep(self.db, "discord-123", "台積電 2026 展望", "結論：先進封裝是主要成長。 其他細節"))
        lead = self.lead()
        self.assertIn("（深查報告）", lead)
        self.assertIn("我把「台積電 2026 展望」查完整理成報告傳給他了", lead)
        self.assertIn("先進封裝", lead)

    def test_pet_chat_is_remembered_and_capped(self):
        for i in range(4):
            self.app.said_owner(self.db, "U_line", f"桌寵回話{i}", "said:petchat")
        lead = self.lead()
        self.assertIn("（桌寵上回他）", lead)
        self.assertEqual(lead.count("桌寵回話"), xl_host.PET_MAX)  # 跟泡泡一樣最多帶幾則，不把別的擠掉

    def test_empty_or_broken_does_not_raise(self):
        self.assertFalse(self.app.said_deep(self.db, "x", "題目", ""))
        with mock.patch.object(self.reach, "said", side_effect=RuntimeError("x")):
            self.assertFalse(self.app.said_owner(self.db, "x", "嗨", "said:petchat"))


if __name__ == "__main__":
    unittest.main()

"""滑完、睡覺、還沒寫的回顧、附語音，都在她現有的醒來和聊天裡由她本人決定。

不叫模型、不連網；xl-host 用假的，工具走真的 mylog_mcp.handle（沿用 test_wakeself1 的 Base）。
睡覺只決定「不自己醒來」：到點起來、整理日記那次照常（反例見 Sleep）。"""
import datetime
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import line_inner  # noqa: E402
import own_writing  # noqa: E402
import proactive_voice  # noqa: E402
import social_feed as SF  # noqa: E402
import social_look as SL  # noqa: E402
import xl_idle  # noqa: E402
import xl_work  # noqa: E402
import xl_life  # noqa: E402
from test_social_look import POSTS  # noqa: E402
from test_wakeself1 import HOUR, MIN, NOW, OK, OWNER, Base, Host  # noqa: E402

ASLEEP = xl_idle.asleep  # Base 會換成「醒著」，這裡留真的


class Case(Base):
    def setUp(self):
        super().setUp()
        SF.init(self.db)
        SL.FETCH = lambda url: ("image/jpeg", url.encode())
        self.addCleanup(setattr, SL, "FETCH", None)
        line_inner.set_setting(self.db, OWNER, "ownlife_src_social_login", "on")
        xl_idle.state_set(self.db, "next_at", self.clock + 1e9)

    def feed(self):
        now = datetime.datetime.fromtimestamp(self.clock)
        self.run_id = SF.record(self.db, now, {"state": "ok", "posts": POSTS, "counts": {"ig": 3, "threads": 2}},
                                look={"end": "waiting"})
        self.assertTrue(SL.open_screen(self.db, self.run_id, POSTS, now))

    def end(self):
        return [x["end"] for x in SL.looks(self.db, 0)]


class Feed(Case):
    def test_she_wakes_soon_after_scrolling_looks_and_notes(self):
        self.feed()

        def acts(body):
            self.assertIn("剛滑到的", body["facts"])
            wrong, text = self.tool("feed_look", n=[1])
            self.assertFalse(wrong, text)
            self.assertIn("橘貓", text)
            wrong, text = self.tool("look_note", posts=[{"n": 1, "words": "這隻跟我一樣懶", "like": True}], overall="今天都是貓")
            self.assertFalse(wrong, text)
            return {**OK, "tools_called": ["feed_look", "look_note"]}
        self.assertTrue(self.run_once(Host(acts)).startswith("woke"))
        self.assertEqual(self.end(), ["did"])
        self.assertIsNone(SL.waiting(self.db))
        for facts in (xl_idle.wake_facts(self.db, OWNER, self.clock + HOUR), xl_idle.chat_facts(self.db, OWNER, self.clock + HOUR)):
            self.assertIn("這隻跟我一樣懶", facts)

    def test_she_may_leave_it(self):
        self.feed()
        self.assertTrue(self.run_once(Host({**OK, "text": "現在沒心情看"})).startswith("woke"))
        self.assertEqual(self.end(), ["chose_not"])

    def test_error_keeps_the_screen_and_only_one_early_wake(self):
        self.feed()
        host = Host({"ok": False, "error": "ReadError"}, OK)
        self.assertEqual(self.run_once(host), "error")
        self.assertIsNotNone(SL.waiting(self.db))
        self.at(21)
        self.assertTrue(self.run_once(host).startswith("woke"))
        self.assertIn("剛滑到的", host.bodies[1]["facts"])
        self.at(22)
        self.assertEqual(self.run_once(host), "not_due")

    def test_what_to_search_is_hers(self):
        self.tool("look_note", search_next=["手沖", "貓咪"])
        self.assertEqual(SL.search_words(self.db), ["手沖", "貓咪"])

    def test_chat_can_note_what_he_sent(self):
        wrong, text = self.tool("look_note", role="chat", posts=[{"title": "他傳的影片", "url": "https://youtu.be/abcdefghijk", "words": "這支我也想看"}])
        self.assertFalse(wrong, text)
        self.assertEqual(self.db.execute("SELECT source FROM ownlife_notes").fetchall(), [("owner_shared",)])
        self.assertTrue(self.tool("feed_look", role="chat")[0])  # 滑到的畫面是她醒著時看的，聊天裡只有她記下的


class Sleep(Case):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(xl_idle, "asleep", ASLEEP)
        patch.start()
        self.addCleanup(patch.stop)

    def test_she_says_when_and_nothing_wakes_her_before_that(self):
        self.at(8 * 60)  # 23:30
        said = []

        def bed(body):
            said.append(self.tool("plan_next", when="07:30", sleep=True, note="起來想看日出"))
            return {**OK, "tools_called": ["plan_next"]}
        xl_idle.state_set(self.db, "diary_day", "2026-12-12")
        self.due_now()
        self.assertTrue(self.run_once(Host(bed)).startswith("woke"))
        self.assertIn("去睡吧", said[0][1])
        up = datetime.datetime(2026, 12, 13, 7, 30).timestamp()
        xl_idle.note_pet_event(self.db, "他剛回到電腦前", self.clock)
        self.feed()
        host = Host(OK)
        for hours in (0.1, 2, 6):
            self.at(8 * 60 + hours * 60)
            self.assertEqual(self.run_once(host), "quiet")
        self.at(stamp=up + 1)
        self.assertTrue(self.run_once(host).startswith("woke"))
        self.assertIn("去睡，說好", host.bodies[0]["facts"])
        self.assertIn("留了一句話給現在（想看：my_log 的 kind=life）", host.bodies[0]["facts"])

    def test_sleep_needs_an_end(self):
        wrong, _ = self.tool("plan_next", sleep=True)
        self.assertTrue(wrong)
        self.assertFalse(xl_idle.asleep(self.db, OWNER, self.clock))

    def test_a_plain_plan_is_not_sleep(self):
        self.tool("plan_next", in_minutes=90, note="回來看看")
        self.assertFalse(xl_idle.asleep(self.db, OWNER, self.clock))

    def test_he_can_still_talk_to_her_and_she_knows_she_was_asleep(self):
        self.tool("plan_next", in_minutes=480, sleep=True)
        self.at(60)
        self.assertIsNotNone(xl_life.resting(self.db, OWNER, self.clock))
        self.assertIn("這會兒醒著跟他聊", xl_life.scene_block(self.db, OWNER, self.clock))  # 聊天沒有任何一道擋，只是知道自己剛在睡


class Unwritten(Case):
    def test_told_once_a_day_and_the_three_endings(self):
        arch = sqlite3.connect(":memory:")
        self.addCleanup(arch.close)
        shown = [("week", "2026-W50")]
        import line_idle  # noqa: PLC0415
        with mock.patch.object(line_idle, "_archive", lambda sched: arch), mock.patch.object(own_writing, "due", lambda *a: shown), \
                mock.patch.object(own_writing, "due_lines", lambda *a: ["上週（W50）的週記還沒寫"]), \
                mock.patch.object(own_writing, "settle", wraps=own_writing.settle) as settle:
            xl_idle.state_set(self.db, "own_writing_shown", 0)
            self.due_now()
            host = Host(OK)
            self.run_once(host)
            self.assertIn("上週（W50）的週記還沒寫", host.bodies[0]["facts"])
            self.assertEqual([(x["kind"], x["end"]) for x in own_writing.ends(self.db)], [("week", "chose_not")])
            self.at(60)
            self.due_now()
            n = len(host.bodies)
            self.run_once(host)
            self.assertNotIn("週記還沒寫", host.bodies[n]["facts"])
            self.assertEqual(settle.call_args[0][1], [])


class Voice(Case):
    def test_only_when_she_asks(self):
        for want, answer in ((True, (True, "")), (True, (False, "off")), (False, None)):
            with self.subTest(want=want, answer=answer), mock.patch.object(proactive_voice, "decide", return_value=answer) as decide:
                self.db.execute("DELETE FROM xl_idle_acts")
                self.db.commit()
                wrong, text = self.tool("say_to_him", text="欸我剛看到一隻貓", **({"voice": True} if want else {}))
                self.assertFalse(wrong, text)
                self.assertEqual(decide.called, want)
                payload = self.db.execute("SELECT payload FROM xl_idle_acts").fetchone()[0]
                self.assertIn('"voice": true' if answer and answer[0] else '"voice": false', payload)
                self.assertEqual("只送文字" in text, bool(answer) and not answer[0])


class HerOwnTools(unittest.TestCase):
    """聊天時她翻自己的週記，以前會被記成「我在電腦上幫他做了一件事」。她自己的工具一律不進幫他做事的帳。"""
    def test_own_tools_are_not_work_for_him(self):
        for name in ("feed_look", "look_note", "look_back", "diary", "who_i_am", "my_views", "plan_next"):
            self.assertTrue(xl_work.is_memory_tool("mcp__mylog__" + name), name)
        for name in ("pwsh", "write_file", "web_search", "mcp__desktop__look_back_window"):  # 正常反例：真的在做事的照記
            self.assertFalse(xl_work.is_memory_tool(name), name)


class Occasions(Case):
    def test_a_fact_for_that_day_only(self):
        xl_idle.set_occasions(self.db, ["他的生日是 12 月 12 日"], self.clock)
        for facts in (xl_idle.wake_facts(self.db, OWNER, self.clock), xl_idle.chat_facts(self.db, OWNER, self.clock)):
            self.assertIn("今天是這件事的日子：他的生日是 12 月 12 日", facts)
        self.assertEqual(xl_idle.occasions(self.db, self.clock + 24 * HOUR), [])


if __name__ == "__main__":
    unittest.main()

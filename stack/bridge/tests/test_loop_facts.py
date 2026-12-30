"""「我現在在做的」照最近一次真的做了什麼、幾點、停了沒，每個地方同一句；心事的編號動過幾次都不變。只有事實。"""
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_pet_worker as TW  # noqa: E402

import app_home  # noqa: E402
import discord_gateway  # noqa: E402
import line_gpu_flag  # noqa: E402
import mylog_mcp  # noqa: E402
import reply_pacing  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_petstate  # noqa: E402
from tests.test_mind_today import HOUR, NOW, OWNER, PUSH, Base  # noqa: E402

MIN = 60.0


class Facts(Base):
    def begin(self, hours):
        """她醒來、還沒結束。"""
        at = NOW - hours * HOUR
        xl_idle.claim_wake(self.db, f"open{at}", at)
        return at

    def end(self, at, fams=(), outcome="did"):
        xl_idle.finish_wake(self.db, f"open{at}", outcome=outcome, fams=fams, now=at + 10 * MIN)

    def says(self, text, at, **kw):
        xl_idle.set_doing(self.db, text, now=at, **kw)

    def line(self, now=NOW):
        return xl_idle.doing_line(self.db, now)

    def chat(self):
        return xl_idle.chat_facts(self.db, OWNER, NOW)


class Doing(Facts):
    def test_nothing_done_says_nothing(self):
        self.wake(3, ["note", "rest"])
        self.assertEqual(self.line(), "")
        self.assertNotRegex(self.chat(), "我現在在做的|我最近做的")

    def test_while_that_wake_goes_on_it_is_now(self):
        at = self.begin(0.2)
        self.says("在滑 IG", at + MIN)
        self.assertRegex(self.line(), r"^在滑 IG（晚上.*開始）$")
        self.assertEqual(xl_idle.current_doing(self.db, now=NOW)["text"], "在滑 IG")
        self.assertIn("【我現在在做的】\n- 在滑 IG（", self.chat())

    def test_the_wake_is_over_so_it_has_stopped(self):
        at = self.begin(3)
        self.says("在滑 IG", at + MIN)
        self.end(at, ["social", "note"])
        self.assertRegex(self.line(), r"^在滑 IG（.+，現在沒在做）$")
        self.assertEqual(xl_idle.current_doing(self.db, now=NOW)["text"], "")
        self.assertIn("【我最近做的】\n- 在滑 IG（", self.chat())
        self.assertNotIn("我現在在做的", self.chat())

    def test_a_wake_that_broke_off_is_not_going_on(self):
        self.says("在滑 IG", self.begin(3) + MIN)
        self.assertIn("現在沒在做", self.line())

    def test_old_words_give_way_to_newer_progress(self):
        """兩個小時前寫「讀到第 20 個檔」，後來又讀了，還一直說第 20 個。"""
        item = self.add("讀完那筆合併改了什麼", src="extract")
        at = self.begin(5)
        self.says("讀到第 20 個檔", at + MIN, source_ref=f"mind:{item}")
        self.end(at, ["note"])
        at = self.begin(2)
        self.move(item, at, why="第 23、24 個檔也讀完了")
        self.end(at, ["note"])
        self.assertRegex(self.line(), r"^讀完那筆合併改了什麼：第 23、24 個檔也讀完了（.+，現在沒在做）$")
        self.assertNotIn("第 20 個", self.chat())

    def test_a_later_wake_without_words_counts(self):
        at = self.begin(5)
        self.says("讀到第 20 個檔", at + MIN)
        self.end(at)
        self.wake(2, ["social", "note"])
        self.wake(1, ["note"])
        self.wake(0.5, ["read"], outcome="error")
        self.assertRegex(self.line(), r"^滑 IG／Threads（晚上 7 點，現在沒在做）$")

    def test_finished_is_finished(self):
        self.move(self.add("寫便利商店的小說"), self.wake(2, ["note"]), "done", "寫到她把傘還回去")
        self.assertRegex(self.line(), r"^寫便利商店的小說：寫到她把傘還回去（.+做完的）$")

    def test_put_away_after_saying_it(self):
        for state, word in (("later", "後來先放著"), ("dropped", "後來放下了")):
            with self.subTest(state):
                self.setUp()
                item = self.add("讀完那筆合併改了什麼")
                at = self.begin(0.2)
                self.says("接著讀第 6 個檔", at + MIN, source_ref=f"mind:{item}")
                self.move(item, at + 2 * MIN, state, "先這樣")
                self.assertRegex(self.line(), rf"^接著讀第 6 個檔（.+，{word}）$")
                self.assertEqual(xl_idle.current_doing(self.db, now=NOW)["text"], "")

    def test_what_the_program_noted_is_not_her_doing(self):
        item = self.add("讀完那筆合併改了什麼", src="extract")
        xl_mind.transition(self.db, OWNER, item, "doing", why="聊到這件", src="extract", now=NOW - HOUR, actor="program")
        self.assertEqual(self.line(), "")

    def test_said_while_talking_lasts_for_that_turn(self):
        self.wake(5, ["social"])
        xl_petstate.put(self.db, "working", "r1", NOW - 10 * MIN, until=NOW + HOUR)
        self.says("在看你傳的那篇", NOW - 9 * MIN, session="chat")
        self.assertIn("開始）", self.line())
        xl_petstate.put(self.db, "done", "r1", NOW - 8 * MIN, only_if="r1")
        self.assertIn("現在沒在做", self.line())
        xl_petstate.put(self.db, "thinking", "r2", NOW - MIN, until=NOW + HOUR)  # 他又問了一句：是新的一輪
        self.assertIn("現在沒在做", self.line())

    def test_once_in_front_of_her_when_she_wakes(self):
        item = self.add("讀完那筆合併改了什麼")
        at = self.begin(2)
        self.says("接著讀第 6 個檔", at + MIN, source_ref=f"mind:{item}")
        self.end(at, ["note"])
        text = "\n".join(xl_idle._on_hand(self.db, OWNER, NOW))  # noqa: SLF001
        self.assertEqual((text.count("接著讀第 6 個檔"), text.count("讀完那筆合併改了什麼"), text.count("我最近做的")), (1, 1, 0))

    def test_only_facts_and_the_end_is_never_cut(self):
        at = self.begin(3)
        self.says("很長的一句" * 40, at + MIN)
        self.end(at)
        self.assertLessEqual(len(xl_idle.presence_text(self.db, 128, NOW)), 128)
        self.assertTrue(xl_idle.presence_text(self.db, 128, NOW).endswith("現在沒在做）"))
        self.assertNotRegex(self.line(), PUSH)

    def test_not_busy_once_it_stopped(self):
        at = self.begin(0.2)
        self.says("在整理日記", at + MIN)
        with mock.patch.object(xl_idle.time, "time", return_value=NOW):
            self.assertEqual(reply_pacing.busy_read(self.db, NOW), reply_pacing.BUSY_READ)
            self.end(at)
            self.assertEqual(reply_pacing.busy_read(self.db, NOW), 0.0)


class SameEverywhere(unittest.TestCase):
    def test_chat_status_pet_and_phone_say_the_same(self):
        db = TW.database()
        rt, *_ = TW.runtime(db)
        with mock.patch.object(xl_idle.time, "time", return_value=NOW), \
                mock.patch.object(line_gpu_flag, "label", return_value=line_gpu_flag.LABEL_FREE):
            xl_idle.claim_wake(db, "w1", NOW - HOUR)
            xl_idle.set_doing(db, "在滑 IG", now=NOW - HOUR + 60)
            seen = []
            for _ in range(2):
                line = xl_idle.doing_line(db, NOW)
                seen.append(line)
                self.assertEqual({discord_gateway.presence_line(db), rt.health()["doing"],
                                  app_home.Home._line(mock.Mock(db=db))}, {line})  # noqa: SLF001
                self.assertIn(line, xl_idle.chat_facts(db, OWNER, NOW))
                xl_idle.finish_wake(db, "w1", outcome="did", fams=["social"], now=NOW - 30 * 60)
            self.assertIn("現在沒在做", seen[1])


class Scrolled(Facts):
    def test_a_set_time_scroll_counts_as_the_last_thing(self):
        import social_feed
        social_feed.init(self.db)
        xl_idle.claim_wake(self.db, "w1", NOW - 3 * HOUR)
        xl_idle.finish_wake(self.db, "w1", outcome="did", fams=["diary"], now=NOW - 3 * HOUR + 60)
        add = "INSERT INTO social_feed_runs (day, at, state, who, ig, threads) VALUES ('d', ?, 'short', 'sched', ?, 0)"
        self.db.execute(add, (NOW - HOUR, 0))  # 一則都沒看到的不算
        self.assertTrue(xl_idle.doing_line(self.db, NOW).startswith("寫日記"))
        self.db.execute(add, (NOW - 2 * HOUR, 50))
        self.assertRegex(xl_idle.doing_line(self.db, NOW), "^滑 IG／Threads（.*，現在沒在做）$")


class StatusOthersSee(Facts):
    def test_discord_status_never_names_what_is_on_her_mind(self):
        self.add("寫便利商店的小說", state="doing")
        with mock.patch.object(line_gpu_flag, "label", return_value=line_gpu_flag.LABEL_FREE):
            self.assertIn("便利商店", xl_idle.doing_line(self.db))
            self.assertNotIn("便利商店", discord_gateway.presence_line(self.db))
            self.assertTrue(discord_gateway.presence_line(self.db).startswith("自己的一件事（"))
            xl_idle.set_doing(self.db, "在滑 IG", now=xl_idle.time.time() + 5)
            self.assertIn("在滑 IG", discord_gateway.presence_line(self.db))  # 她自己寫給大家看的照放


class Number(Facts):
    def shown(self, text):
        return {int(n) for n in re.findall(r"mind_note 用 id=(\d+)", text)}

    def test_the_number_stays_and_every_old_one_still_works(self):
        first = self.add("讀完那筆合併改了什麼")
        self.add("寫便利商店的小說")
        ids = [first]
        for n in range(4):
            ids.append(self.move(ids[-1], NOW - (9 - n) * HOUR, why=f"讀到第 {n} 個檔"))
        rows = xl_mind.active(self.db, OWNER, limit=xl_mind.EVERY, now=NOW)
        self.assertEqual(self.shown("\n".join(xl_idle.mind_line(self.db, r, NOW) for r in rows)), {first, 2})
        self.assertEqual({xl_mind.number(self.db, i) for i in ids}, {first})
        for i in ids:
            moved = self.move(i, NOW - HOUR, why=f"用 {i} 找到的")
            self.assertEqual((xl_mind.number(self.db, moved), xl_mind.chain(self.db, first)[-1]["why"]), (first, f"用 {i} 找到的"))
        self.assertEqual(xl_mind.told(rows, str(first)), [r for r in rows if r["root"] == first])

    def test_missing_number_is_left_alone(self):
        self.assertEqual((xl_mind.number(self.db, 77), xl_mind.number(self.db, None)), (77, None))


class ToolNumber(unittest.TestCase):
    def setUp(self):
        from tests.test_postb3_mind import Base as Tool  # noqa: PLC0415
        self.it = Tool("run")
        self.it.setUp()
        self.addCleanup(self.it.doCleanups)

    def test_her_tools_say_the_same_number(self):
        tool, db = self.it.tool, self.it.db
        tool("mind_note", what="學做奶油濃湯")
        for n in range(3):
            self.assertFalse(tool("mind_note", action="doing", item_id=1, why=f"試到第 {n} 次")[0])
        self.assertIn("id=1）", tool("mind_note", action="list")[1])
        self.assertIn("（#1）", tool("mind_note", what="學做奶油濃湯")[1])
        self.assertIn("id=1）", tool("my_log", role="chat", kind="mind", query="奶油濃湯")[1])
        self.assertFalse(tool("mind_note", action="done", item_id=1, why="煮成了")[0])
        self.assertEqual({r[0] for r in db.execute("SELECT COUNT(*) FROM xl_mind WHERE supersedes IS NULL")}, {1})
        self.assertIn("停了沒", next(t for t in mylog_mcp.SELF_TOOLS if t["name"] == "now_doing")["description"])


if __name__ == "__main__":
    unittest.main()

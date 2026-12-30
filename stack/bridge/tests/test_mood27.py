"""她的心情停住不動。資料全是自編的。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

for folder in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import her_now  # noqa: E402
import line_inner  # noqa: E402
import line_mood  # noqa: E402
import mylog_mcp  # noqa: E402
import test_b3c_persona_write as pw  # noqa: E402
import test_wakeself1 as wake  # noqa: E402
import xl_after  # noqa: E402
import xl_host  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402

FAKE = ["阿凱住台中", "阿凱搬到台北了", "阿凱不吃辣", "阿凱最愛麻辣鍋", "阿凱養一隻橘貓", "阿凱星期三打羽球", "阿凱怕冷", "阿凱在存錢換機車",
        "阿凱有一把舊吉他", "阿凱跟大頭合租", "阿凱喝咖啡不加糖", "阿凱喜歡騎車亂晃",
        "阿凱不喜歡被唸"]
MEMORIES = [{"id": f"m{n}", "content": text} for n, text in enumerate(FAKE, 1)]


OWNER, DAY = pw.OWNER, 86400


class HerSide(pw.Base):
    """她順手留感覺、自己挑「現在的我」、做事時想到的分開列。"""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(xl_mind, "_is_standby", side_effect=lambda _o: self.standby)
        patch.start()
        self.addCleanup(patch.stop)
        self.standby = False

    def call(self, name, role="idle", **args):
        got = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, str(self.path), role)["result"]
        self.assertFalse(got["isError"], got)
        return got["content"][0]["text"]


class FeltTests(HerSide):
    NEXT = {"in_minutes": 60, "note": "想接著把故事寫完"}

    def test_one_feeling_is_one_event_everyone_can_read(self):
        """記一件有一筆事件；聊天、醒來、桌寵、/health 都讀得到。"""
        self.call("plan_next", **self.NEXT, felt={"about": "他說我寫的故事很好看", "feel": "很得意，又有點不好意思", "pose": "得意"})
        got = line_mood.events(self.db, OWNER)
        self.assertEqual([(e["what"], e["view"]) for e in got], [("他說我寫的故事很好看", "很得意，又有點不好意思")])
        now = time.time()
        self.assertIn("很得意", her_now.block(self.db, OWNER, now))
        self.assertIn("很得意", xl_idle.wake_facts(self.db, OWNER, now))
        self.assertEqual(line_mood.pet_view(self.db, OWNER, now)["category"], "得意")
        self.assertAlmostEqual(line_mood.health(self.db, OWNER)["her_last_at"], now, delta=5)

    def test_change_it_and_let_it_go(self):
        self.call("plan_next", **self.NEXT, felt={"about": "他一整天沒回", "feel": "有點悶"})
        eid = line_mood.events(self.db, OWNER)[0]["id"]
        self.assertIn(f"mood_note 用 id={eid}", xl_idle.wake_facts(self.db, OWNER, time.time()))
        self.call("diary", action="append", text="晚上他回了", felt={"id": eid, "feel": "原來是在值班，心疼"})
        self.assertEqual([e["view"] for e in line_mood.events(self.db, OWNER)], ["原來是在值班，心疼"])
        self.call("plan_next", **self.NEXT, felt={"id": eid, "feel": "沒事了", "over": True})
        self.assertEqual(line_mood.events(self.db, OWNER), [])

    def test_the_same_thing_twice_in_a_row_is_one_event(self):
        for feel in ("有點想笑", "越想越好笑"):
            self.call("diary", action="append", text="今天的事", felt={"about": "豆花把襪子叼走", "feel": feel})
        self.assertEqual([(e["what"], e["view"]) for e in line_mood.events(self.db, OWNER)], [("豆花把襪子叼走", "越想越好笑")])

    def test_a_feeling_that_says_what_it_is_about_is_enough(self):
        self.call("plan_next", **self.NEXT, felt={"feel": "看到直笛那則很想鼓掌"})
        self.assertEqual([(e["what"], e["view"]) for e in line_mood.events(self.db, OWNER)], [("看到直笛那則很想鼓掌", "")])
        self.assertNotIn("我覺得", her_now.block(self.db, OWNER, time.time()))

    def test_broken_mood_table_never_stops_what_she_was_doing(self):
        """資料表壞掉，日記照寫、聊天照常有「現在的我」，錯誤 0 次。"""
        line_mood.init(self.db)
        with mock.patch.object(line_mood, "open_event", side_effect=__import__("sqlite3").DatabaseError("壞了")):
            self.assertIn("沒記進去", self.call("diary", action="append", text="今天很好", felt={"about": "他", "feel": "開心"}))
        self.assertEqual(self.db.execute("SELECT text FROM xl_diary").fetchall(), [("今天很好",)])
        self.db.executescript("DROP TABLE mood_events; CREATE TABLE mood_events (x)")
        with self.assertLogs("line.her_now", "WARNING"):
            self.assertEqual(her_now.lines(self.db, OWNER, time.time()), [])
        self.assertIn("【現在】", xl_idle.wake_facts(self.db, OWNER, time.time()))

    def test_how_many_times_she_told_him_is_a_fact(self):
        now = time.time()
        line_mood.open_event(self.db, OWNER, "他說晚上要跟我講一件事，等了兩天都沒講", view="有點悶", now=now - 2 * DAY)
        xl_after.init(self.db)
        for i, (his, mine) in enumerate([("在幹嘛", "在等你說晚上要跟我講的那件事啊"), ("喔 我忘了 週末講", "好喔"), ("吃飽了", "那就好")]):
            self.db.execute("INSERT INTO xl_after (rid,channel,chat,sender,prompt,answer,at,state) VALUES (?,?,?,?,?,?,?,'done')",
                            (f"r{i}", "discord", "c", OWNER, his, mine, now - DAY + i * 60))
        self.db.commit()
        text = her_now.block(self.db, OWNER, now)
        self.assertIn("我跟他說過 1 次，上次是昨天，他回「喔 我忘了 週末講」", text)
        for order in ("不要再", "別再", "應該"):
            self.assertNotIn(order, text)


class PickedTests(HerSide):
    def setUp(self):
        super().setUp()
        now = time.time()
        for kind, text, days in (("like", "我喜歡看比較表", 23), ("view", "重試前要先確認上一次有沒有寫進去", 7), ("view", "跟他鬥嘴的時候最像我自己", 7)):
            line_inner.add_fact(self.db, OWNER, kind, text, now=now - days * DAY)
        self.db.commit()
        self.now = now

    def test_nothing_is_shown_until_she_picks_then_only_hers(self):
        self.assertEqual(her_now.lines(self.db, OWNER, self.now), [])
        ref = next(r for r, s in her_now.sayings(self.db, OWNER).items() if "鬥嘴" in s["text"])
        self.call("my_views", action="me", keep=ref, write="我最近比較敢把話講完")
        text = her_now.block(self.db, OWNER, time.time())
        self.assertIn("跟他鬥嘴的時候最像我自己", text)
        self.assertIn("比較敢把話講完", text)
        for gone in ("比較表", "重試前"):
            self.assertNotIn(gone, text)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM inner_self WHERE status='active'").fetchone()[0], 3)  # 沒留的只是不放

    def test_asked_once_and_again_only_after_new_words(self):
        got = her_now.ask(self.db, OWNER)
        self.assertEqual(got, [her_now.ASK])  # 不把說過的整份列出來：真模型會全部留下
        self.assertIn("7 天前說的", self.call("my_views", action="me"))  # 她想看就看得到
        her_now.asked(self.db, got, self.now)
        self.assertEqual(her_now.ask(self.db, OWNER), [])
        her_now.put(self.db, OWNER, write=["我最近比較敢把話講完"], now=self.now)
        for i in range(12):
            line_inner.add_fact(self.db, OWNER, "view", f"晚睡的第 {i} 種好處", now=self.now + 60 + i)
        self.assertEqual(her_now.ask(self.db, OWNER), ["「我最近比較敢把話講完」", her_now.ASK])

    def test_one_block_of_text_becomes_lines(self):
        self.call("my_views", action="me", write="跟他鬥嘴的時候最像我自己\n我怕他突然不講話")
        self.assertEqual([i["text"] for i in her_now.picked(self.db, OWNER)[1]], ["跟他鬥嘴的時候最像我自己", "我怕他突然不講話"])

    def test_the_first_turn_of_a_new_talk_stops_repeating_all_her_old_words(self):
        line_inner.add_fact(self.db, OWNER, "promise", "幫他挑三首歌", now=self.now)
        said = lambda: "\n".join(x for _at, x in xl_host._core_said(self.db, OWNER))  # noqa: SLF001, E731
        self.assertIn("比較表", said())
        her_now.put(self.db, OWNER, write=["我最近比較敢把話講完"], now=self.now)
        self.assertNotIn("比較表", said())
        self.assertIn("幫他挑三首歌", said())

    def test_a_view_can_become_something_she_wants_to_do(self):
        self.call("my_views", action="think", about="押花", text="顏色淡淡的很像在做夢", do_it="找一間可以自己做押花的店")
        self.assertIn("找一間可以自己做押花的店", [i["what"] for i in xl_mind.active(self.db, OWNER)])

    def test_her_things_and_his_are_listed_apart(self):
        self.call("mind_note", action="add", kind="want", what="把故事寫完", why="想看結局")
        self.call("mind_note", action="add", kind="promise", what="幫他挑三首歌", why="他要聽的")
        text = self.call("mind_note", action="list")
        a, b = text.index("【我自己想做的、打算的、擔心的】"), text.index("【答應他的、想問他的、掛念他的、聊天提過的】")
        self.assertTrue(a < text.index("把故事寫完") < b < text.index("幫他挑三首歌"))


class AskedOnce(wake.Base):
    """收完日記單獨問一次；手上的事她自己的和替他的各一件。"""

    def diary_wake(self, host):
        self.at(7 * 60)  # 22:30
        self.due_now()
        self.run_once(host)
        return [b for b in host.bodies if "只問這一次" in b["facts"]]

    def test_after_the_diary_she_is_asked_and_not_again(self):
        line_inner.add_fact(self.db, wake.OWNER, "view", "跟他鬥嘴的時候最像我自己", now=self.clock - DAY)
        ref = next(iter(her_now.sayings(self.db, wake.OWNER)))

        def picks(body):
            if "只問這一次" in body["facts"]:
                self.tool("my_views", action="me", keep=ref, write="我最近比較敢把話講完")
            return wake.OK
        host = wake.Host(picks)
        asked = self.diary_wake(host)
        self.assertEqual([(b["kind"], b["facts"].startswith(xl_idle.ASK_HEAD)) for b in asked], [("wake", True)])
        self.assertIn("跟他鬥嘴的時候最像我自己", "\n".join(her_now.lines(self.db, wake.OWNER, self.clock)))
        self.assertEqual(her_now.ask(self.db, wake.OWNER), [])

    def test_a_failed_question_comes_back_and_an_ordinary_wake_has_none(self):
        line_inner.add_fact(self.db, wake.OWNER, "view", "跟他鬥嘴的時候最像我自己", now=self.clock - DAY)
        self.due_now()
        host = wake.Host(wake.OK)
        self.run_once(host)
        self.assertFalse([b for b in host.bodies if "只問這一次" in b["facts"]])
        self.diary_wake(wake.Host(lambda b: {"ok": False} if "只問這一次" in b["facts"] else wake.OK))
        self.assertTrue(her_now.ask(self.db, wake.OWNER))

    def test_nothing_to_choose_asks_nothing(self):
        self.assertEqual(self.diary_wake(wake.Host(wake.OK)), [])

    def test_her_own_thing_is_there_even_when_his_is_being_done(self):
        now = self.clock
        xl_mind.add(self.db, wake.OWNER, "promise", "chat", "看完那筆程式合併", state="doing", why="他要用", now=now - 7200)
        xl_mind.add(self.db, wake.OWNER, "want", "life", "寫一個便利商店的小故事", why="想寫", now=now - 3 * DAY)
        got = "\n".join(xl_idle._on_hand(self.db, wake.OWNER, now))  # noqa: SLF001  # 兩件都在，誰先誰後輪流
        self.assertIn("便利商店", got)
        self.assertIn("程式合併", got)

    def test_a_thing_moved_all_day_lets_another_one_be_first(self):
        """每次醒來不能都是同一件「正在做」。"""
        now = self.clock
        xl_mind.add(self.db, wake.OWNER, "want", "life", "寫一個便利商店的小故事", why="想寫", now=now - 3 * DAY)
        mid = xl_mind.add(self.db, wake.OWNER, "want", "life", "讀完那筆程式合併", now=now - 9 * 3600)
        for n in range(4):
            mid = xl_mind.transition(self.db, wake.OWNER, mid, "doing", why=f"讀到第 {n} 個檔", now=now - (8 - n) * 3600) or mid
        self.assertIn("便利商店", "\n".join(xl_idle._on_hand(self.db, wake.OWNER, now)))  # noqa: SLF001


if __name__ == "__main__":
    unittest.main()

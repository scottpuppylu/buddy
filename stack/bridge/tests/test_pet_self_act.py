"""桌寵自己動。
規則（白名單、時段、節日、標記拆解、小日常、每小時上限）、閘門、
心情動作讓路、閒著照小日常、回話選動作、打字截圖、設定頁兩邊都有。全部用假的 dsh-pet／桌面／模型。"""
import asyncio
import random
import sys
import unittest
from unittest import mock
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_pet_act as A  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_reachout  # noqa: E402
import line_web_panel  # noqa: E402
import test_desk_voice as DV  # noqa: E402
import test_pet_worker as TW  # noqa: E402


def at(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=A.TAIPEI).timestamp()


JULY_NOON = at(2026, 7, 10, 12)
JULY_NIGHT = at(2026, 7, 10, 20)
DEC_NOON = at(2026, 12, 2, 12)
DUANWU = at(2026, 6, 18, 15)


def run(coro):
    return asyncio.run(coro)


class Rng:
    """random 的替身：random() 固定、choice 拿第一個、choices 照 random() 的那個位置。"""

    choices = random.Random.choices

    def __init__(self, roll=0.99):
        self.roll = roll

    def random(self):
        return self.roll

    def choice(self, items):
        return list(items)[0]


class RuleTests(unittest.TestCase):
    def test_split_removes_tags_and_picks_allowed(self):
        clean, picked = A.split("好啊我陪你\n〔動作：哼歌〕〔移動：右下角〕", JULY_NOON)
        self.assertEqual(clean, "好啊我陪你")
        self.assertEqual(picked, {"anim": "悠闲哼歌", "spot": "右下"})

    def test_split_accepts_simplified_tag_and_n1_name(self):
        clean, picked = A.split("嗯嗯 [动作：悠闲哼歌]", JULY_NOON)
        self.assertEqual(clean, "嗯嗯")
        self.assertEqual(picked["anim"], "悠闲哼歌")

    def test_split_drops_unknown_and_blocked_but_still_hides_tag(self):
        for tag in ("〔動作：余额显示〕", "〔動作：飛上天〕", "〔移動：正中間〕"):
            clean, picked = A.split("好\n" + tag, JULY_NOON)
            self.assertEqual(clean, "好")
            self.assertEqual(picked, {"anim": None, "spot": None})

    def test_split_without_tags_returns_text_unchanged(self):
        self.assertEqual(A.split("（笑）沒事", JULY_NOON), ("（笑）沒事", {"anim": None, "spot": None}))

    def test_meals_and_seasons_follow_the_clock(self):
        self.assertIn("吃午餐", A.allowed(JULY_NOON))
        self.assertNotIn("吃午餐", A.allowed(JULY_NIGHT))
        self.assertIn("吃晚餐", A.allowed(JULY_NIGHT))
        self.assertIn("吃西瓜", A.allowed(JULY_NOON))
        self.assertNotIn("吃西瓜", A.allowed(DEC_NOON))
        self.assertIn("吃火鍋", A.allowed(DEC_NOON))

    def test_festival_acts_only_near_the_festival(self):
        self.assertIn("吃粽子", A.allowed(DUANWU))
        self.assertNotIn("吃粽子", A.allowed(JULY_NOON))
        self.assertNotIn("吃粽子", A.allowed(DUANWU, festive=False))
        self.assertEqual(A.festivals(at(2028, 6, 5, 12)), [])  # 農曆只寫到 2027：查不到就不用

    def test_blocked_categories_never_listed(self):
        every = set(A.every_name().values()) | {a for a, _ in A.FESTIVE.values()}
        self.assertFalse([a for a in every if a.startswith(("文字", "余额")) or "余额" in a])

    def test_note_lists_only_what_is_on(self):
        self.assertEqual(A.note(JULY_NOON, False, False), "")
        only_act = A.note(JULY_NOON, True, False)
        self.assertIn("〔動作：名稱〕", only_act)
        self.assertNotIn("位置只能是", only_act)
        only_move = A.note(JULY_NOON, False, True)
        self.assertIn("右下", only_move)
        self.assertNotIn("動作只能從", only_move)

    def test_budget_is_per_hour(self):
        budget = A.Budget()
        self.assertTrue(budget.take(0, 2))
        self.assertTrue(budget.take(10, 2))
        self.assertFalse(budget.take(20, 2))
        self.assertTrue(budget.room(3601, 2))

    def test_routine_parse_keeps_valid_unique(self):
        got = A.parse_routine(["下午｜哼歌", "下午|哼歌", "半夜｜哼歌", "早上｜飛上天", "晚上：伸懶腰", "隨時/悠闲哼歌"])
        self.assertEqual(got, ["下午|悠闲哼歌", "晚上|超大伸懒腰", "隨時|悠闲哼歌"])

    def test_pick_idle_uses_routine_slot_then_falls_back(self):
        routine = ["下午|悠闲哼歌", "晚上|超大伸懒腰"]
        self.assertEqual(A.pick_idle(routine, at(2026, 7, 10, 15), rng=Rng()), "悠闲哼歌")
        self.assertEqual(A.pick_idle(routine, JULY_NIGHT, rng=Rng()), "超大伸懒腰")
        self.assertIn(A.pick_idle([], JULY_NOON, rng=Rng()), A.ALWAYS.values())
        self.assertEqual(A.pick_idle(["下午|吃午餐"], at(2026, 7, 10, 15), rng=Rng()), list(A.ALWAYS.values())[0])

    def test_pick_idle_skips_recent_and_festive_sometimes(self):
        routine = ["下午|悠闲哼歌", "下午|超大伸懒腰"]
        self.assertEqual(A.pick_idle(routine, at(2026, 7, 10, 15), recent=["悠闲哼歌"], rng=Rng()), "超大伸懒腰")
        self.assertEqual(A.pick_idle(routine, DUANWU, rng=Rng(roll=0.1)), "吃粽子")


class FakeDesk:
    def __init__(self):
        self.corner = None
        self.moved = []
        self.shots = ([], "")

    async def move_to(self, name):
        self.moved.append(name)
        return True

    async def chat_shots(self, cfg):
        return self.shots


def live(**settings):
    """連上、在電腦前的桌寵（自己動預設開）。"""
    db = TW.database()
    rt, model, desk, clock = TW.runtime(db)
    for name in ("self_act", "self_move", "self_idle"):
        P.set_option(db, "owner", name, "on")
    for name, value in settings.items():
        P.set_option(db, "owner", name, value)
    rt.on = rt.connected = True
    rt.tracker.state, rt.tracker.reason = "active", "input"
    rt.desk = FakeDesk()
    return rt, clock


def anims(rt):
    return [c[1] for c in rt.client.calls if c[0] == "anim"]


class PerformTests(unittest.TestCase):
    def test_does_anim_and_move(self):
        rt, clock = live()
        done = run(rt.perform({"anim": "悠闲哼歌", "spot": "右下"}, None, "chat"))
        self.assertEqual(done, {"anim": "悠闲哼歌", "spot": "右下"})
        self.assertEqual(anims(rt), ["悠闲哼歌"])
        self.assertEqual(rt.desk.moved, ["右下"])
        self.assertGreater(rt.hold_until, clock.now)

    def test_hard_stops(self):
        cases = {
            "fullscreen": lambda rt: setattr(rt.tracker, "reason", "fullscreen"),
            "dnd": lambda rt: setattr(rt.tracker, "reason", "dnd"),
            "away": lambda rt: setattr(rt.tracker, "state", "away"),
            "using": lambda rt: P.set_option(rt.db, "owner", "using", "off"),
            "standby": lambda rt: setattr(rt, "standby", lambda sender: True),
            "pet-down": lambda rt: setattr(rt, "connected", False),
        }
        for name, apply in cases.items():
            with self.subTest(name):
                rt, _ = live()
                apply(rt)
                self.assertIsNone(run(rt.perform({"anim": "悠闲哼歌", "spot": "右下"}, None, "chat")))
                self.assertEqual(anims(rt), [])
                self.assertEqual(rt.desk.moved, [])

    def test_switches(self):
        rt, _ = live(self_act="off")
        self.assertEqual(run(rt.perform({"anim": "悠闲哼歌", "spot": "右下"}, None, "chat")), {"spot": "右下"})
        rt, _ = live(self_move="off")
        self.assertEqual(run(rt.perform({"anim": "悠闲哼歌", "spot": "右下"}, None, "chat")), {"anim": "悠闲哼歌"})
        rt, _ = live(self_line="off")
        self.assertIsNone(run(rt.perform({"anim": "悠闲哼歌"}, None, "line")))
        rt, _ = live()
        rt.tracker.state = "nearby"  # LINE 那邊回話：他要在電腦前才跟著動
        self.assertIsNone(run(rt.perform({"anim": "悠闲哼歌"}, None, "line")))
        self.assertEqual(run(rt.perform({"anim": "悠闲哼歌"}, None, "chat")), {"anim": "悠闲哼歌"})

    def test_no_move_while_hiding_for_a_game(self):
        rt, _ = live()
        rt.desk.corner = {"x": 0.3, "y": 0.4}
        self.assertEqual(run(rt.perform({"anim": None, "spot": "右下"}, None, "chat")), None)
        self.assertEqual(rt.desk.moved, [])

    def test_hourly_cap(self):
        rt, clock = live(self_hourly="3")
        for _ in range(5):
            run(rt.perform({"anim": "悠闲哼歌"}, None, "chat"))
            clock.now += 60
        self.assertEqual(len(anims(rt)), 3)
        self.assertIsNone(rt.act_plan(rt.cfg(), "chat"))  # 名額滿了：回話也不再叫她選
        clock.now += 3600
        self.assertTrue(rt.act_plan(rt.cfg(), "chat"))


class PlanTests(unittest.TestCase):
    def test_plan_note_follows_switches(self):
        rt, _ = live()
        plan = rt.act_plan(rt.cfg(), "chat")
        self.assertIn("〔動作：名稱〕", plan["note"])
        self.assertIsNone(plan["picked"])
        rt, _ = live(self_act="off", self_move="off")
        self.assertIsNone(rt.act_plan(rt.cfg(), "chat"))
        rt, _ = live()
        rt.tracker.reason = "fullscreen"
        self.assertIsNone(rt.act_plan(rt.cfg(), "chat"))

    def test_reply_passes_plan_and_performs_pick(self):
        rt, _ = live()
        seen = []

        async def answer(sender, text, cfg, line, **extra):
            seen.append(extra)
            extra["acts"]["picked"] = {"anim": "超大伸懒腰", "spot": "左上"}
            return "好喔"

        rt.answer = answer
        self.assertEqual(run(rt.reply("伸個懶腰吧")), "好喔")
        self.assertIn("acts", seen[0])
        self.assertEqual(anims(rt), ["超大伸懒腰"])
        self.assertEqual(rt.desk.moved, ["左上"])

    def test_reply_attaches_chat_shots_when_typed(self):
        rt, _ = live(self_act="off", self_move="off")
        rt.desk.shots = (["data:image/png;base64,AA"], "這一則附了截圖")
        seen = []

        async def answer(sender, text, cfg, line, **extra):
            seen.append((line, extra))
            return "嗯"

        rt.answer = answer
        run(rt.reply("你看這個"))
        self.assertEqual(seen[0][1]["images"], ["data:image/png;base64,AA"])
        self.assertIn("這一則附了截圖", seen[0][0])
        run(rt.reply("貼圖", images=["data:image/png;base64,BB"]))  # 他自己貼了圖：不另外截
        self.assertEqual(seen[1][1]["images"], ["data:image/png;base64,BB"])
        self.assertEqual([bool(s[1].get("sent")) for s in seen], [False, True])  # 只有他貼的算「他傳給她的」
        run(rt.reply("用說的", voice=True))  # 語音那輪由快捷鍵自己截
        self.assertNotIn("images", seen[2][1])

    def test_standby_reply_never_plans_or_shoots(self):
        rt, _ = live()
        rt.standby = lambda sender: True
        called = []

        async def answer(*args, **extra):
            called.append(extra)
            return "x"

        rt.answer = answer
        self.assertEqual(run(rt.reply("嗨")), TW.W.SLEEP_TALK)
        self.assertEqual(called, [])


class MoodHoldTests(unittest.TestCase):
    def test_mood_waits_and_reaction_is_consumed(self):
        view = {"on": True, "category": "開心", "reaction": "害羞", "reaction_at": 5.0}
        rt, clock = live()
        rt.mood = lambda sender: view
        rt.hold_until = clock.now + 30
        self.assertIsNone(run(rt.mood_tick(rt.cfg(), "owner", clock.now)))
        self.assertEqual(anims(rt), [])
        self.assertEqual(rt.anim["reaction_at"], 5.0)
        clock.now += 60  # 讓路結束：心情照常換，剛才那個反應不補做
        run(rt.mood_tick(rt.cfg(), "owner", clock.now))
        self.assertEqual(len(anims(rt)), 1)
        self.assertEqual(anims(rt)[0], P.mood_anim(rt.cfg(), "開心"))


class IdleTests(unittest.TestCase):
    def test_idle_waits_then_follows_routine(self):
        rt, clock = live(self_every="10")
        import json  # noqa: PLC0415
        import line_inner  # noqa: PLC0415
        line_inner.set_setting(rt.db, "owner", P.POOL_KEY, json.dumps({"at": clock.now, "routine": ["隨時|悠闲哼歌"]},
                                                                       ensure_ascii=False))  # 舊的那批小日常
        self.assertIsNone(run(rt.idle_tick(rt.cfg(), "owner", clock.now)))  # 第一次只排時間
        self.assertGreaterEqual(rt.next_idle, clock.now + 6 * 60)
        self.assertLessEqual(rt.next_idle, clock.now + 14 * 60)
        clock.now = rt.next_idle + 1
        self.assertEqual(run(rt.idle_tick(rt.cfg(), "owner", clock.now)), {"anim": "悠闲哼歌"})
        self.assertEqual(anims(rt), ["悠闲哼歌"])

    def test_idle_off_or_blocked(self):
        rt, clock = live(self_idle="off")
        rt.next_idle = clock.now - 1
        self.assertIsNone(run(rt.idle_tick(rt.cfg(), "owner", clock.now)))
        self.assertIsNone(rt.next_idle)
        rt, clock = live()
        rt.next_idle = clock.now - 1
        rt.tracker.reason = "fullscreen"
        self.assertIsNone(run(rt.idle_tick(rt.cfg(), "owner", clock.now)))
        self.assertEqual(anims(rt), [])

    def test_idle_never_moves(self):
        rt, clock = live()
        self.assertIsNone(run(rt.perform({"anim": None, "spot": "右下"}, None, "idle")))
        self.assertEqual(rt.desk.moved, [])


class ChatShotTests(unittest.TestCase):
    def make(self, **over):
        return DV.desk(DV.cfg(voice_on="on", pet_on="on", **over))

    def test_shoots_each_open_screen(self):
        made, _ = self.make()
        images, note = run(made.chat_shots())
        self.assertEqual(len(images), 2)
        self.assertTrue(images[0].startswith("data:image/png;base64,"))
        self.assertIn("2 張", note)
        self.assertEqual(made.counts["shots"], 1)

    def test_blocked_screen_is_skipped(self):
        screen = DV.FakeScreen(windows={1: [("code.exe", "")], 2: [("chrome.exe", "無痕視窗 - 新分頁")]})
        made, runtime = DV.desk(DV.cfg(voice_on="on", pet_on="on", never=["code.exe"]), screen=screen)
        images, _ = run(made.chat_shots())
        self.assertEqual(images, [])

    def test_stops(self):
        for name, over, poke in (("off", {"chat_look": "off"}, None), ("desk-off", {"voice_on": "off"}, None),
                                 ("not-using", {"using": "off"}, None),
                                 ("asleep", {}, lambda rt: setattr(rt.tracker, "state", "away")),
                                 ("limit", {"shot_daily": "10"}, "cap")):
            with self.subTest(name):
                made, runtime = DV.desk(DV.cfg(**{"voice_on": "on", "pet_on": "on", **over}))
                if poke == "cap":
                    made._today()
                    made.counts["shots"] = 10
                elif poke:
                    poke(runtime)
                self.assertEqual(run(made.chat_shots()), ([], ""))
                self.assertEqual(made.skips.get(f"chat-{name}"), 1)

    def test_standby_never_shoots(self):
        made, _ = DV.desk(DV.cfg(voice_on="on", pet_on="on"), standby=lambda: True)
        self.assertEqual(run(made.chat_shots()), ([], ""))

    def test_move_to_named_spot(self):
        made, runtime = self.make()
        self.assertTrue(run(made.move_to("右下")))
        self.assertEqual(len(runtime.client.moves()), 1)
        made.corner = {"x": 0.1, "y": 0.1}  # 玩遊戲躲角落中：不動
        self.assertFalse(run(made.move_to("左上")))
        self.assertFalse(run(made.move_to("天花板")))

    def test_middle_and_the_other_screen(self):
        made, runtime = self.make()
        self.assertTrue(run(made.move_to("中間")))
        self.assertEqual(runtime.client.moves()[-1], DV.V.spot_xy(DV.MONS, 2, (0.5, 0.5)))  # 他在用的那個螢幕
        for x, there in ((0.1, 2), (0.9, 1)):  # 她在第一個就去第二個，在第二個就去第一個
            with mock.patch.object(runtime.client, "pose", lambda x=x: {"ok": True, "x": x, "y": 0.9}, create=True):
                self.assertTrue(run(made.move_to("另一個螢幕")))
            left, _top, right, _bottom = DV.MONS[there - 1]["work"]
            self.assertTrue(left <= runtime.client.moves()[-1][0] * 4000 <= right, (x, there))

    def test_only_one_screen_says_so_and_does_not_move(self):
        made, runtime = self.make()
        made.screen.monitors = lambda: [dict(DV.MONS[0])]
        with self.assertRaises(A.OneScreen):
            run(made.move_to("另一個螢幕"))
        self.assertEqual(runtime.client.moves(), [])
        self.assertTrue(run(made.move_to("中間")))  # 反例：同一個螢幕上的位置照樣去

    def test_the_mark_in_her_reply(self):
        for name in ("中間", "另一個螢幕", "右下"):
            self.assertEqual(A.split(f"好喔\n〔移動：{name}〕")[1]["spot"], name)
        self.assertEqual(A.split("我們約在中間那站（移動：捷運）吧", strict=True)[0], "我們約在中間那站（移動：捷運）吧")


class PanelTests(unittest.TestCase):
    def test_every_new_setting_is_in_the_pet_panel(self):
        names = {n for _, group, _ in line_web_panel.PET_GROUPS for n in group}
        for name in ("chat_look", "self_act", "self_move", "self_line", "self_idle", "self_every", "self_hourly"):
            self.assertIn(name, names)
            self.assertIn(name, P.SETTINGS)


if __name__ == "__main__":
    unittest.main()

"""桌寵看得出她在想、在做事、等他核准、出錯、做完了、剛醒。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import line_pet_presence as P  # noqa: E402
import xl_petstate  # noqa: E402
from test_g3b2_turn import OTHER, TurnCase, msg  # noqa: E402
from test_pet_worker import run, runtime  # noqa: E402

CATALOG = {"工作状态-思考冒泡", "工作状态-忙碌点按", "工作状态-清点归档", "工作状态-原地踱步张望", "工作状态-雀跃庆祝",
           "工作状态-垂头叹气冒汗", "超大伸懒腰"}  # dsh-pet 的動作清單（工作狀態、小動作兩類）


class HostSide(TurnCase):
    """大腦那邊：每一輪把狀態寫進共用資料庫。"""

    def setUp(self):
        super().setUp()
        self.during = []
        self.answer = {"ok": True, "text": "好", "usage": {}, "model": "m"}

        def think(turn):
            self.during.append(xl_petstate.read(self.db, self.turn.clock())[0])
            return dict(self.answer)
        self.host.brain.run = think

    def turn_of(self, **extra):
        self.n = getattr(self, "n", 0) + 1
        self.host.receive(msg(f"p{self.n}", "嗨", **extra))
        self.host.process_one()
        return self.during[-1], xl_petstate.read(self.db, self.turn.clock())[0]

    def test_thinking_then_nothing(self):
        self.assertEqual(self.turn_of(), ("thinking", ""))

    def test_task_and_granted_turns_are_working(self):
        self.assertEqual(self.turn_of(hint="【交辦】他把這件事交給你")[0], "working")
        self.assertEqual(self.turn_of(hint="【深查】他要深入研究")[0], "working")
        self.assertEqual(self.turn_of(authz={"block": "【本輪授權 #a】他在 Discord 按了「✅ 照這樣做」，只准做下面這幾件，其他一律不做：\n- 刪除｜x", "tail": "#a"})[0], "working")
        self.assertEqual(self.turn_of(authz={"block": "【本輪授權 #a】無：只能讀取", "tail": "#a"})[0], "thinking")

    def test_finished_work_shows_done_but_chat_does_not(self):
        """把事做完了看得出來；一般聊天回完不演（不然每一句都在歡呼）。"""
        self.assertEqual(self.turn_of(hint="【交辦】他把這件事交給你"), ("working", "done"))
        self.assertEqual(xl_petstate.read(self.db, self.turn.clock() + xl_petstate.DONE_SHOW + 1)[0], "")
        self.assertEqual(self.turn_of(), ("thinking", ""))
        self.answer["tools_called"] = ["mcp__mylog__hands"]  # 用講的：她真的動手了才知道
        self.assertEqual(self.turn_of(), ("thinking", "done"))

    def test_work_that_ends_waiting_for_him_is_not_done(self):
        self.answer["text"] = "資料夾找到了，要刪掉嗎？\n〔待確認動作〕刪除｜a.txt"
        self.assertEqual(self.turn_of(hint="【交辦】他把這件事交給你", authz={"block": "【本輪授權 #a】", "tail": "#a"}), ("working", "approve"))

    def test_failure_shows_then_passes(self):
        self.answer = {"ok": False, "error": "no_token", "usage": {"input": 1}, "model": "m"}
        self.assertEqual(self.turn_of(), ("thinking", "error"))
        self.assertEqual(xl_petstate.read(self.db, self.turn.clock() + 61)[0], "")

    def test_waiting_for_his_approval(self):
        self.answer["text"] = "要刪掉嗎？\n〔待確認動作〕刪除｜a.txt"
        authz = {"block": "【本輪授權 #a】無：只能讀取", "tail": "#a"}
        self.assertEqual(self.turn_of(authz=authz), ("thinking", "approve"))
        self.answer["text"] = "好，那不刪"
        self.assertEqual(self.turn_of(authz=authz), ("thinking", ""))  # 他回了，就不再是等他

    def test_other_people_do_not_move_the_pet(self):
        self.assertEqual(self.turn_of(sender=OTHER), ("", ""))

    def test_stuck_state_expires(self):
        xl_petstate.put(self.db, "thinking", "r", 1000.0, until=1000.0 + xl_petstate.BUSY_MAX)
        self.assertEqual(xl_petstate.read(self.db, 1010.0)[0], "thinking")
        self.assertEqual(xl_petstate.read(self.db, 1000.0 + xl_petstate.BUSY_MAX + 1)[0], "")


class PetSide(unittest.TestCase):
    """桌寵那邊：讀狀態、換動作。"""

    def setUp(self):
        self.rt, _, self.desk, self.clock = runtime()
        run(self.rt.tick())
        self.addCleanup(self.rt.db.close)

    def put(self, state, rid="r1", **kw):
        xl_petstate.put(self.rt.db, state, rid, self.clock(), **kw)

    def anims(self):
        return [c[1] for c in self.rt.client.calls if c[0] == "anim"]

    def tick(self, after=0):
        self.clock.now += after
        return run(self.rt.status_tick())

    def test_every_animation_is_in_the_catalog(self):
        self.assertLessEqual({name for name, _ in xl_petstate.ANIMS.values()}, CATALOG)

    def test_each_state_has_its_own_animation(self):
        seen = []
        for state in ("thinking", "working", "approve", "error"):
            self.put(state)
            seen.append(self.tick(1))
        self.assertEqual(seen, ["工作状态-思考冒泡", "工作状态-忙碌点按", "工作状态-原地踱步张望", "工作状态-垂头叹气冒汗"])

    def test_done_cheers_once_and_waking_stretches_once(self):
        self.put("done")
        self.assertEqual(self.tick(), "工作状态-雀跃庆祝")
        self.assertIsNone(self.tick(5))
        self.put("waking", "")
        self.assertEqual(self.tick(5), "超大伸懒腰")
        self.assertIsNone(self.tick(5))

    def test_waking_up_is_written_and_shown(self):
        """離開電腦她睡了，他回來叫醒她：伸個懶腰。"""
        self.clock.now += 60
        self.desk["seen"]["locked"] = True
        run(self.rt.tick())
        self.assertIn("sleep", self.rt.client.names())
        self.desk["seen"]["locked"] = False
        self.clock.now += 60
        run(self.rt.tick())
        self.assertIn("wake", self.rt.client.names())
        self.assertEqual(xl_petstate.read(self.rt.db, self.clock())[0], "waking")
        self.assertEqual(self.tick(), "超大伸懒腰")

    def test_waking_up_does_not_hide_thinking_or_waiting(self):
        for state in ("thinking", "working", "approve"):
            self.put(state)
            run(self.rt.wake_up())
            self.assertEqual(xl_petstate.read(self.rt.db, self.clock())[0], state)

    def test_long_thinking_repeats_and_short_one_does_not_restart(self):
        self.put("thinking")
        self.assertTrue(self.tick())
        self.assertIsNone(self.tick(5))
        self.put("thinking", "r2")  # 接著又想下一輪
        self.assertIsNone(self.tick(5))
        self.assertTrue(self.tick(15))

    def test_error_only_once_but_a_new_error_shows(self):
        self.put("error")
        self.assertTrue(self.tick())
        self.assertIsNone(self.tick(30))
        self.put("error", "r2")
        self.assertTrue(self.tick())

    def test_idle_or_no_table_does_nothing(self):
        self.assertIsNone(self.tick())
        self.put("idle")
        self.assertIsNone(self.tick())
        self.assertEqual(self.anims(), [])

    def test_mood_waits_for_it_and_hourly_quota_is_untouched(self):
        before = self.rt.act_budget.room(self.clock(), 1)
        self.put("thinking")
        self.tick()
        self.assertGreater(self.rt.hold_until, self.clock())
        self.assertEqual(self.rt.act_budget.room(self.clock(), 1), before)

    def test_not_during_games_dnd_or_when_not_using(self):
        self.put("thinking")
        P.set_option(self.rt.db, "owner", "using", "off")
        self.assertIsNone(self.tick())
        P.set_option(self.rt.db, "owner", "using", "on")
        self.desk["seen"]["fullscreen"] = True
        run(self.rt.tick())
        self.assertIsNone(self.tick())
        self.assertEqual(self.anims(), [])


if __name__ == "__main__":
    unittest.main()

"""桌寵用了幾個開源專案的做法：
1. 閒著挑動作的比重（自己訂的）、心情影響閒置動作（DyberPet 做法）、農曆節日表延到 2030（離線算好）。
2. 勿擾／玩遊戲時想說的話先存著，結束後補講一句（MerZlin QuietState）。
3. 畫面沒變就不重跑 OCR（MerZlin dHash）。
4. 碎碎念那一批先看花費上限；泡泡過跟聊天一樣的送出檢查；面板顯示今天的打擾額度。
全部用假的 dsh-pet／桌面／模型，不碰真的服務。"""
import asyncio
import collections
import json
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_desk_screen as S  # noqa: E402
import line_pet_act as A  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_reachout  # noqa: E402
import line_spend  # noqa: E402
import line_web_panel  # noqa: E402
import test_desk_voice as DV  # noqa: E402
import test_pet_worker as TW  # noqa: E402
from test_d92_style import NOW, PetWeb, memdb  # noqa: E402
from test_pet_self_act import Rng, at, live  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def run(coro):
    return asyncio.run(coro)


class Roll(Rng):
    """random() 固定；choice 拿第一個。"""


class Shares(unittest.TestCase):
    """常見動作多、特別動作少、不連續重複；吃飯、睏、當季、節日的只在對的時候多。"""

    def kinds(self, when, routine=(), n=4000, **more):
        """照正式那樣連著抽（最近 4 個先跳過）：每一類佔幾成、連續重複幾次。"""
        rng, recent, got, repeat = random.Random(5), collections.deque(maxlen=4), collections.Counter(), 0
        for _ in range(n):
            anim = A.pick_idle(routine, when, recent, rng=rng, weighted=True, **more)
            repeat += bool(recent) and anim == recent[-1]
            recent.append(anim)
            got[A.KIND.get(anim, "小動作")] += 1
        return {kind: count / n for kind, count in got.items()}, repeat

    def test_ordinary_afternoon(self):
        got, repeat = self.kinds(at(2027, 4, 14, 16))
        self.assertEqual(set(got), {"小動作", "玩", "大場面"})
        for kind, share in (("小動作", 0.65), ("玩", 0.30), ("大場面", 0.05)):
            self.assertAlmostEqual(got[kind], share, delta=0.03)
        self.assertEqual(repeat, 0)

    def test_one_small_act_is_more_common_than_one_game_than_one_big_scene(self):
        when = at(2027, 4, 14, 16)
        pool = [a for a in A.allowed(when).values() if a not in A.FEELING]
        each = dict(zip(pool, A.weights(pool, when)))
        self.assertGreater(each["悠闲哼歌"], each["吹笛子"] * 1.5)
        self.assertGreater(each["吹笛子"], each["蓝鲸现世"] * 1.5)

    def test_meals_only_at_meal_time(self):
        self.assertAlmostEqual(self.kinds(at(2027, 4, 14, 12))[0]["吃飯"], 30 / 130, delta=0.03)
        self.assertNotIn("吃飯", self.kinds(at(2027, 4, 14, 16))[0])

    def test_season(self):
        self.assertGreater(self.kinds(at(2027, 7, 14, 16))[0]["當季"], 0.08)
        self.assertNotIn("當季", self.kinds(at(2027, 4, 14, 16))[0])

    def test_festival_more_often_as_the_day_comes(self):
        week, eve, day = (self.kinds(at(2027, 12, d, 16))[0]["節日"] for d in (18, 24, 25))
        self.assertGreater(day, eve)
        self.assertGreater(eve, week)
        self.assertGreater(week, 0)
        self.assertNotIn("節日", self.kinds(at(2027, 12, 10, 16))[0])

    def test_every_festival_has_its_day(self):
        for name in {fest for _, fests in A.FESTIVE.values() for fest in fests}:
            with self.subTest(name):
                self.assertLess(A.festival_distance(A.local(at(2027, 6, 15, 12)).date(), name), 366)

    def test_every_act_can_still_come_up(self):
        """動作一個都不少：一年裡每一個都有比重。"""
        seen = set()
        for day in range(365):
            for hour in (1, 7, 12, 14, 18, 22):
                when = at(2027, 1, 1, hour) + day * 86400
                pool = list(A.allowed(when).values())
                seen |= {a for a, w in zip(pool, A.weights(pool, when)) if w > 0}
        every = set(A.every_name().values()) | {a for a, _ in A.FESTIVE.values()}
        self.assertEqual(every - seen, set())
        self.assertEqual(set(A.KIND) - every, set())  # 分類表沒有多寫不存在的

    def test_her_own_routine_still_comes_first(self):
        routine = ["隨時|悠闲哼歌", "隨時|吹笛子"]
        self.assertEqual(A.pick_idle(routine, at(2027, 3, 3, 15), rng=Roll(0.5), weighted=True), "悠闲哼歌")  # 65 比 30
        self.assertEqual(A.pick_idle(routine, at(2027, 3, 3, 15), rng=Roll(0.9), weighted=True), "吹笛子")
        self.assertEqual(A.pick_idle(routine, at(2027, 3, 3, 15), rng=Roll(0.9)), "悠闲哼歌")  # 沒開＝原本（choice 第一個）

    def test_only_one_in_the_routine_is_not_repeated(self):
        self.assertEqual(self.kinds(at(2027, 3, 3, 15), ["隨時|悠闲哼歌"], n=500)[1], 0)


class MoodWeight(unittest.TestCase):
    def test_mood_level_factor(self):
        when, pair = at(2027, 3, 3, 15), ["开心小跑", "碎碎念-发呆碎碎念"]
        self.assertEqual(A.weights(pair, when, mood="睏"), [32.5 / 16, 32.5])  # 差兩級＝×^2
        self.assertEqual(A.weights(pair, when, mood="開心"), [32.5, 32.5 / 16])
        self.assertEqual(A.weights(pair, when, mood="睏", table=False), [1 / 16, 1])
        self.assertEqual(A.mood_level("沒聽過的心情"), 1)

    def test_move_chance(self):
        self.assertEqual(A.move_chance("睏"), 0.5)
        self.assertEqual(A.move_chance("開心"), 1.0)
        self.assertEqual(A.move_chance(None), 1.0)


class LunarTable(unittest.TestCase):
    def test_known_dates_to_2030(self):
        cases = {"春節": ("2028-01-26", "2029-02-13", "2030-02-03"), "端午": ("2028-05-28",),
                 "中秋": ("2028-10-03", "2029-09-22", "2030-09-12")}
        for fest, days in cases.items():
            for day in days:
                self.assertIn(day, A.LUNAR_DAYS[fest])
                y, m, d = map(int, day.split("-"))
                self.assertEqual(A.festival_distance(A.local(at(y, m, d, 12)).date(), fest), 0)

    def test_after_2030_not_known(self):
        # 2031 春節還沒算進來：離最近的已知日期（2030）很遠，節日動作不會出現
        self.assertGreater(A.festival_distance(A.local(at(2031, 1, 23, 12)).date(), "春節"), 300)
        self.assertNotIn("收紅包", A.festive_now(at(2031, 1, 23, 15)))

    def test_2026_2027_spans_unchanged(self):
        # 舊表（手寫的 2026／2027）的幾個點：春節前後、端午、中秋
        self.assertIn("吃粽子", A.festive_now(at(2026, 6, 18, 15)).values())
        self.assertIn("收紅包", A.festive_now(at(2027, 2, 6, 15)))
        self.assertNotIn("收紅包", A.festive_now(at(2027, 3, 1, 15)))
        self.assertIn("收紅包", A.festive_now(at(2028, 1, 26, 15)))


class IdleWithMood(unittest.TestCase):
    ROUTINE = ["隨時|开心小跑", "隨時|碎碎念-发呆碎碎念"]

    def idle(self, category, roll, **settings):
        rt, clock = live(**settings)
        line_inner.set_setting(rt.db, "owner", P.POOL_KEY,
                               json.dumps({"at": clock.now, "routine": self.ROUTINE}, ensure_ascii=False))
        rt.mood = lambda sender: {"on": True, "category": category}
        rt.rng = Roll(roll)
        rt.next_idle = clock.now - 1
        return run(rt.idle_tick(rt.cfg(), "owner", clock.now))

    def test_sleepy_sometimes_stays_still(self):
        self.assertIsNone(self.idle("睏", 0.9))
        self.assertEqual(self.idle("睏", 0.1), {"anim": "碎碎念-发呆碎碎念"})

    def test_happy_picks_lively(self):
        self.assertEqual(self.idle("開心", 0.9), {"anim": "开心小跑"})
        self.assertEqual(self.idle("開心", 0.1), {"anim": "开心小跑"})

    def test_switches_off_keep_old_behavior(self):
        self.assertEqual(self.idle("睏", 0.9, idle_weights="off", mood_idle="off"), {"anim": "开心小跑"})

    def test_mood_off_ignores_mood(self):
        self.assertEqual(self.idle("睏", 0.1, mood_idle="off"), {"anim": "开心小跑"})


class QuietHoldWorker(unittest.TestCase):
    """MerZlin QuietState：勿擾、玩遊戲時她決定說的話（show_bubble）先收著，結束、他回到電腦前補最新一句。不叫模型。"""

    def setup(self, **settings):
        rt, model, desk, clock = TW.runtime()
        for name, value in settings.items():
            P.set_option(rt.db, "owner", name, value)
        run(rt.tick())
        return rt, model, clock

    def test_dnd_bubble_held_then_said_after(self):
        rt, model, clock = self.setup()
        rt.tracker.set_manual("dnd", clock.now, 1)
        self.assertEqual(run(rt.show_bubble("owner", "等你忙完")), "held")
        self.assertEqual(list(rt.held["items"]), ["等你忙完"])
        self.assertIsNone(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 60)))  # 還在勿擾：不講
        rt.tracker.set_manual("auto", clock.now)
        rt.tracker.state, rt.tracker.reason = "active", "input"
        self.assertEqual(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 120)), "等你忙完")
        self.assertEqual(model["write"], 0)
        self.assertEqual(list(rt.held["items"]), [])
        self.assertIsNone(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 300)))  # 補過了不再講

    def test_game_fullscreen_held(self):
        rt, model, clock = self.setup()
        rt.tracker.state, rt.tracker.reason = "nearby", "fullscreen"
        self.assertEqual(run(rt.show_bubble("owner", "玩得開心")), "held")
        self.assertNotIn("broadcast", rt.client.names())
        rt.tracker.state, rt.tracker.reason = "active", "input"
        self.assertEqual(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 60)), "玩得開心")

    def test_not_kept_when_hold_off(self):
        rt, model, clock = self.setup(bubble_hold="off")
        rt.tracker.set_manual("dnd", clock.now, 1)
        self.assertEqual(run(rt.show_bubble("owner", "等你")), "held")  # 一樣不打斷
        self.assertEqual(list(rt.held["items"]), [])

    def test_old_hold_dropped(self):
        rt, model, clock = self.setup()
        rt.tracker.set_manual("dnd", clock.now, 1)
        run(rt.show_bubble("owner", "等你"))
        rt.tracker.set_manual("auto", clock.now)
        rt.tracker.state, rt.tracker.reason = "away", "idle"  # 勿擾結束但人不在：等
        self.assertIsNone(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 60)))
        self.assertEqual(list(rt.held["items"]), ["等你"])
        rt.tracker.state, rt.tracker.reason = "active", "input"
        self.assertIsNone(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 60 + P.HOLD_TTL + 1)))
        self.assertEqual(list(rt.held["items"]), [])
        self.assertNotIn("broadcast", rt.client.names())


def gradient(rising):
    """9×8 的灰階漸層（BGRA）：rising＝左暗右亮。"""
    out = bytearray()
    for _ in range(8):
        for x in range(9):
            v = x * 28 if rising else 255 - x * 28
            out += bytes([v, v, v, 0])
    return 9, 8, bytes(out)


class DHash(unittest.TestCase):
    def test_hash_and_distance(self):
        up, down = S.dhash(*gradient(True)), S.dhash(*gradient(False))
        self.assertEqual(up, 0)
        self.assertEqual(down, (1 << 64) - 1)
        self.assertEqual(S.hamming(up, down), 64)
        self.assertEqual(S.hamming(up, S.dhash(*gradient(True))), 0)

    def test_any_size(self):
        self.assertIsInstance(S.dhash(2, 2, bytes([9, 9, 9, 0]) * 4), int)
        self.assertIsInstance(S.dhash(1920, 1080, bytes(1920 * 1080 * 4)), int)


class SameScreenSkipsOcr(unittest.TestCase):
    def test_unchanged_screen_reuses_words(self):
        made, _ = DV.desk()
        first = made.read_screens(made.cfg())
        runs = made.screen.ocr_runs
        made.screen.words = "完全不同的字"
        second = made.read_screens(made.cfg())
        self.assertEqual(made.screen.ocr_runs, runs)  # 畫面沒變：沒再跑 OCR
        self.assertEqual(second[0], first[0])
        self.assertIn("same", second[2])

    def test_changed_screen_or_switch_off_runs_ocr(self):
        made, _ = DV.desk(settings=DV.cfg(ocr_same="off"))
        made.read_screens(made.cfg())
        runs = made.screen.ocr_runs
        made.read_screens(made.cfg())
        self.assertEqual(made.screen.ocr_runs, runs * 2)

        class Moving(DV.FakeScreen):
            """每個螢幕每讀一次就換一個畫面（亮暗反過來）。"""
            flips = {}

            def capture(self, mon, side):
                self.flips[mon["index"]] = not self.flips.get(mon["index"], True)
                return gradient(self.flips[mon["index"]])

            def black(self, data):
                return False
        made, _ = DV.desk(screen=Moving())
        made.read_screens(made.cfg())
        runs = made.screen.ocr_runs
        made.read_screens(made.cfg())
        self.assertGreater(made.screen.ocr_runs, runs)


class QuotaToday(unittest.TestCase):
    def test_counts_and_gap(self):
        db = TW.database()
        now = TW.NOON
        line_deliver.record_proactive(db, "owner", line_deliver.HEARTBEAT_KIND, now - 3600, channel="line")
        line_deliver.record_proactive(db, "owner", "pet", now - 600, channel=line_deliver.PET_CHANNEL)
        free = P.quota_today(db, "owner", now)  # 預設不限
        self.assertEqual((free["gap"], free["wait"]), (0, 0))
        self.assertIn("間隔不限", free["text"])
        line_deliver.set_option(db, "owner", "proactive_gap", "120")
        quota = P.quota_today(db, "owner", now)
        self.assertEqual((quota["discord"], quota["pet"]), (0, 1))
        self.assertEqual(quota["gap"], int(line_deliver.setting(db, "owner", "proactive_gap")))
        self.assertEqual(quota["wait"], quota["gap"] - 10)
        self.assertIn("今天她主動", P.quota_text(quota))


class Panels(unittest.TestCase):
    NEW = ("idle_weights", "mood_idle", "bubble_hold", "hold_max", "ocr_same", "ocr_same_diff",
           "bubble_pause", "pause_sec")

    def test_new_settings_in_the_panel(self):
        names = {n for _, group, _ in line_web_panel.PET_GROUPS for n in group}
        for name in self.NEW:
            self.assertIn(name, P.SETTINGS)
            self.assertIn(name, names)

    def test_quota_shown(self):
        hooks = {}
        state = run(line_web_panel.pet_state(TW.database(), "owner", hooks, {}))
        self.assertIn("quota", state)
        path = "line_control_page.py"
        self.assertIn("T.quota", (ROOT / path).read_text(encoding="utf-8"))

    def test_notices(self):
        text = (ROOT.parent / "third_party" / "NOTICES.md").read_text(encoding="utf-8")
        for name in ("Bai-Cute", "MerZlin", "DyberPet"):
            self.assertIn(name, text)


class PauseBeforeBubble(unittest.TestCase):
    """Bai-Cute：他停手（沒打字、沒動滑鼠）幾秒後才冒泡泡；打字中她決定說的話先收著，停手後補講。預設開。"""

    def setup(self, **settings):
        return QuietHoldWorker.setup(self, **settings)

    def test_default_on_and_off_says_right_away(self):
        self.assertEqual(P.SETTINGS["bubble_pause"][2], "on")
        rt, model, clock = self.setup(bubble_pause="off")
        rt.tracker.state, rt.tracker.reason, rt.tracker.idle = "active", "input", 1
        self.assertEqual(run(rt.show_bubble("owner", "嗨，忙完了？")), "shown")

    def test_typing_waits_then_says(self):
        rt, model, clock = self.setup(bubble_pause="on", pause_sec="8")
        rt.tracker.state, rt.tracker.reason, rt.tracker.idle = "active", "input", 2
        self.assertEqual(P.quiet_reason(rt.tracker, rt.cfg()), "typing")
        self.assertEqual(run(rt.show_bubble("owner", "嗨，忙完了？")), "held")
        self.assertIsNone(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 5)))  # 還在打字：等
        rt.tracker.idle = 9
        self.assertEqual(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 10)), "嗨，忙完了？")
        self.assertEqual(model["write"], 0)


if __name__ == "__main__":
    unittest.main()

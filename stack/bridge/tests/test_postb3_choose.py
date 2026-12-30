"""表情她自己選；她沒選就不放，程式不補。提醒和降價是通知，留固定字；不誤擋的正常例子。"""
from __future__ import annotations

import datetime
import random
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import discord_routes  # noqa: E402
import line_control_status  # noqa: E402
import line_mood  # noqa: E402
import line_pet_act as A  # noqa: E402
import line_phrases  # noqa: E402
import xl_reach  # noqa: E402
import xl_react  # noqa: E402
from test_pet_worker import database, run, runtime  # noqa: E402

NOW = datetime.datetime(2026, 11, 24, 15, 0, tzinfo=A.TAIPEI).timestamp()


class Face(unittest.TestCase):
    def test_no_face_when_she_wrote_none(self):
        db = database()
        line_mood.init(db)
        self.assertIsNone(line_mood.pet_view(db, "u", NOW)["category"])
        line_mood.open_event(db, "u", "他說晚點回來", now=NOW)
        self.assertIsNone(line_mood.pet_view(db, "u", NOW + 5)["category"])
        self.assertEqual(line_control_status.mood_view(db, "u", NOW + 5)["emoji"], "")
        line_mood.open_event(db, "u", "他誇我", pet_face="平靜", now=NOW + 6)  # 她自己寫平靜就是平靜
        self.assertEqual(line_mood.pet_view(db, "u", NOW + 7)["category"], "平靜")
        line_mood.open_event(db, "u", "他又誇我", pet_face=line_mood.face("害羞", "不好意思"), now=NOW + 8)
        self.assertEqual(line_mood.pet_view(db, "u", NOW + 9)["category"], "害羞")
        self.assertEqual(line_control_status.mood_view(db, "u", NOW + 9)["emoji"], "☺️")

    def test_pet_waits_when_she_has_no_face_and_plays_again_later(self):
        rt, _model, _desk, clock = runtime()
        run(rt.tick())
        view = {"on": True, "category": "開心", "reaction": None, "reaction_at": None}
        rt.mood = lambda sender: view
        cfg = rt.cfg()
        self.assertTrue(run(rt.mood_tick(cfg, "owner", clock.now)))
        view["category"] = None
        clock.now += 3600
        self.assertIsNone(run(rt.mood_tick(cfg, "owner", clock.now)))
        view["category"] = "開心"
        self.assertTrue(run(rt.mood_tick(cfg, "owner", clock.now)))

    def test_idle_draw_never_shows_a_feeling_she_did_not_choose(self):
        rng = random.Random(3)
        for weighted in (True, False):
            drawn = {A.pick_idle([], NOW, rng=rng, weighted=weighted) for _ in range(3000)}
            self.assertEqual(drawn & A.FEELING, set())
            self.assertGreater(len(drawn), 20)
        self.assertEqual(A.pick_idle(["隨時|点击回应-害羞惊讶"], NOW, rng=rng, weighted=False), "点击回应-害羞惊讶")

    def test_discord_reaction_is_hers_only(self):
        self.assertFalse(hasattr(discord_routes, "pick_reaction"))
        for text in ("我妹妹今年高中畢業旅行去哪好", "提醒我八點餵貓", "你以前小時候的日記呢"):
            self.assertEqual(xl_react.split(text), (text, []))
            self.assertEqual(A.split(text, NOW, strict=True), (text, {"anim": None, "spot": None}))

    def test_good_morning_is_hers_to_say(self):
        """早安由她醒來自己說（xl_reach life_morning_mode 預設 rotate）；資料早報只剩標題，不替她打招呼。"""
        self.assertEqual(xl_reach.SETTINGS["life_morning_mode"][2], "rotate")
        self.assertEqual(line_phrases.TEMPLATES["morning"], ("☀️ {date}（{weekday}）早報",))
        self.assertEqual(line_phrases.phrase(database(), "u", "morning", date="11/24", weekday="二"), "☀️ 11/24（二）早報")
        self.assertIn("提醒", line_phrases.TEMPLATES["reminder"][0])
        self.assertIn("到價通知", line_phrases.TEMPLATES["price"][0])


if __name__ == "__main__":
    unittest.main()

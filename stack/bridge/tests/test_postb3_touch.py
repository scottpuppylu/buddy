"""摸她的反應。紀錄多記「怎麼碰、哪裡」；她自己先寫好的話馬上回一句；人設有變才重寫；手機和電腦同一份紀錄。"""
from __future__ import annotations

import json
import random
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import line_pet  # noqa: E402
import line_pet_presence as P  # noqa: E402
import pet_lines  # noqa: E402
import pet_touch  # noqa: E402
import xl_app_run  # noqa: E402
import xl_idle  # noqa: E402
from test_pet_worker import run, runtime  # noqa: E402

NOW = 1_797_000_000.0


def hm(at):
    return time.strftime("%m/%d %H:%M", time.localtime(at))
LINES = {"tap": ["幹嘛啦", "嗯？"], "tease": ["再戳我要咬人了"], "drag": ["要帶我去哪"], "throw": ["啊啊啊"],
         "pat": ["……再一下"], "tapHead": ["頭髮會亂"]}


class Facts(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        xl_idle.init(self.db)

    def told(self, after=5):
        return pet_touch.facts(self.db, "U1", NOW + after, idle=False)

    def test_how_he_touched_her(self):
        for how, line in (("drag", "他在桌面上把你拖到別的地方（剛剛）。"), ("throw", "他在桌面上把你甩出去（剛剛）。"),
                          ("tap", "他在桌面上碰了你一下（剛剛）。")):
            pet_touch.note(self.db, "U1", 1, NOW, how=how)
            self.assertEqual(self.told(), [line])

    def test_phone_and_desk_share_one_record(self):
        pet_touch.note(self.db, "U1", 2, NOW - 60)
        pet_touch.note(self.db, "U1", 1, NOW - 30, how="throw")
        pet_touch.note(self.db, "U1", 1, NOW, how="pat", place="head", dev="phone")
        self.assertEqual(self.told(), [f"他在桌面上{hm(NOW - 60)} 連著碰了你 2 下、{hm(NOW - 30)} 把你甩出去；"
                                       f"在手機上{hm(NOW)} 摸了你的頭（最近一次剛剛；都是上次跟你說過以後的）。"])
        self.assertEqual(self.told(), [])

    def test_place_is_told_only_when_known(self):
        pet_touch.note(self.db, "U1", 1, NOW, place="tail", dev="phone")
        self.assertEqual(self.told(), ["他在手機上碰了你的尾巴一下（剛剛）。"])
        pet_touch.note(self.db, "U1", 1, NOW, how="別的", place="哪裡")  # 認不得：當成碰了一下
        self.assertEqual(self.told(), ["他在桌面上碰了你一下（剛剛）。"])

    def test_feeding_is_only_a_fact(self):
        pet_touch.note(self.db, "U1", 1, NOW - 60, how="feed", place="face", dev="phone", what="布丁")
        pet_touch.note(self.db, "U1", 2, NOW - 30, how="feed", dev="phone", what="布丁")
        pet_touch.note(self.db, "U1", 1, NOW, how="feed", dev="phone")
        pet_touch.note(self.db, "U1", 1, NOW, how="pat", dev="phone", what="不是餵的不記")
        self.assertEqual(self.told(), [f"他在手機上{hm(NOW - 60)} 餵你吃了布丁 3 次、{hm(NOW)} 餵你吃了點心、"
                                       f"{hm(NOW)} 摸了你的頭（最近一次剛剛；都是上次跟你說過以後的）。"])

    def test_she_knows_what_she_answered(self):
        pet_touch.note(self.db, "U1", 1, NOW, said="幹嘛啦")
        self.assertEqual(self.told(), ["他在桌面上碰了你一下（剛剛），你當下說了「幹嘛啦」。"])

    def test_old_table_gets_the_columns(self):
        self.db.execute("CREATE TABLE pet_touches (sender TEXT NOT NULL, n INTEGER NOT NULL, at REAL NOT NULL, "
                        "told INTEGER NOT NULL DEFAULT 0, told_idle INTEGER NOT NULL DEFAULT 0)")
        self.db.execute("INSERT INTO pet_touches (sender, n, at) VALUES ('U1', 3, ?)", (NOW,))
        self.assertEqual(self.told(), ["他在桌面上連著碰了你 3 下（剛剛）。"])
        self.assertTrue(pet_touch.note(self.db, "U1", 1, NOW, how="drag"))


class Lines(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_parse_keeps_known_moments_only(self):
        text = '好的\n```json\n{"tap": ["嗯？", "", 3], "hug": "抱緊", "飛": ["x"], "drag": []}\n```'
        self.assertEqual(pet_lines.parse(text), {"tap": ["嗯？"], "hug": ["抱緊"]})
        self.assertEqual(pet_lines.parse("我不想寫"), {})

    def test_written_once_until_the_persona_changes(self):
        self.assertTrue(pet_lines.due(self.db, "人設一", NOW))
        pet_lines.save(self.db, "人設一", LINES, NOW)
        self.assertFalse(pet_lines.due(self.db, "人設一", NOW + 90 * 86400))
        self.assertTrue(pet_lines.due(self.db, "人設二", NOW))
        self.assertEqual(pet_lines.load(self.db), LINES)  # 重寫好之前先用舊的
        self.assertFalse(pet_lines.due(self.db, "", NOW))  # 讀不到人設就不寫

    def test_failed_try_waits_a_day(self):
        pet_lines.tried(self.db, NOW)
        self.assertFalse(pet_lines.due(self.db, "人設", NOW + 3600))
        self.assertTrue(pet_lines.due(self.db, "人設", NOW + 86401))

    def test_pick(self):
        rng = random.Random(1)
        self.assertEqual(pet_lines.pick(LINES, "tap", "head", 1, rng=rng), "頭髮會亂")
        self.assertIn(pet_lines.pick(LINES, "tap", "tail", 1, rng=rng), LINES["tap"])  # 沒寫那一區就用一般的
        self.assertEqual(pet_lines.pick(LINES, "tap", "", 5, rng=rng), "再戳我要咬人了")
        self.assertEqual(pet_lines.pick(LINES, "tap", "", 1, last="嗯？", rng=rng), "幹嘛啦")  # 不連講兩次一樣的
        self.assertEqual(pet_lines.pick(LINES, "hug", "", 1, rng=rng), "")  # 她沒寫＝不說，程式不補
        self.assertEqual(pet_lines.pick({}, "tap", "", 1, rng=rng), "")
        self.assertEqual(pet_lines.pick(LINES, "pat", "head", 1, rng=rng), "……再一下")
        self.assertEqual(pet_lines.pick(LINES, "pat", "tail", 1, rng=rng), "")  # 摸頭的話不拿來摸尾巴
        self.assertEqual(pet_lines.pick({**LINES, "tapTail": ["癢"]}, "pat", "tail", 1, rng=rng), "癢")


class Pet(unittest.TestCase):
    def rt(self, lines=LINES):
        rt, model, _desk, clock = runtime()
        run(rt.tick())
        rt.rng = random.Random(1)
        if lines:
            pet_lines.save(rt.db, "人設", lines, clock.now)
        rt.client.calls.clear()
        return rt, model, clock

    def said(self, rt):
        return [c[1] for c in rt.client.calls if c[0] == "broadcast"]

    def test_answers_at_once_without_the_brain(self):
        rt, model, clock = self.rt()
        run(rt.on_tool(line_pet.TOUCH + "#1#throw"))
        self.assertEqual(self.said(rt), ["啊啊啊"])
        self.assertEqual(model["write"] + model["answer"], 0)
        self.assertEqual(pet_touch.facts(rt.db, "owner", clock.now), ["他在桌面上把你甩出去（剛剛），你當下說了「啊啊啊」。"])

    def test_no_lines_yet_means_no_words(self):
        rt, _model, clock = self.rt(lines=None)
        run(rt.on_tool(line_pet.TOUCH + "#1#drag"))
        self.assertEqual(self.said(rt), [])
        self.assertEqual(pet_touch.facts(rt.db, "owner", clock.now), ["他在桌面上把你拖到別的地方（剛剛）。"])

    def test_does_not_cover_what_she_is_saying(self):
        rt, _model, clock = self.rt()
        self.assertEqual(run(rt.show_bubble("owner", "我剛剛看到一隻貓")), "shown")
        run(rt.on_tool(line_pet.TOUCH + "#1"))
        self.assertEqual(self.said(rt), ["我剛剛看到一隻貓"])
        clock.now += 20 * 60
        run(rt.on_tool(line_pet.TOUCH + "#1"))
        run(rt.on_tool(line_pet.TOUCH + "#1"))  # 上一句摸她的回話可以直接換掉
        self.assertEqual(len(self.said(rt)), 3)

    def test_switch_and_standby_mode(self):
        rt, _model, clock = self.rt()
        P.set_option(rt.db, "owner", "touch_say", "off")
        run(rt.on_tool(line_pet.TOUCH + "#1"))
        self.assertEqual(self.said(rt), [])
        P.set_option(rt.db, "owner", "touch_say", "on")
        rt.standby = lambda sender: True
        run(rt.on_tool(line_pet.TOUCH + "#1"))
        self.assertEqual(self.said(rt), [])
        self.assertEqual(len(pet_touch.facts(rt.db, "owner", clock.now)), 1)  # 只有關開關那一次

    def test_phone_touch_goes_to_the_same_record(self):
        rt, _model, clock = self.rt()
        line = run(rt.touched(1, "pat", "head", "phone"))
        self.assertEqual(line, "……再一下")
        self.assertEqual(self.said(rt), [])  # 話回給手機顯示，不在電腦上冒
        self.assertEqual(pet_touch.facts(rt.db, "owner", clock.now), ["他在手機上摸了你的頭（剛剛），你當下說了「……再一下」。"])

    def test_she_writes_them_herself_once(self):
        rt, _model, clock = self.rt(lines=None)
        asked = []
        persona = {"text": "我是小星，講話很懶。"}

        async def writer(system, request):
            asked.append(system + request)
            return json.dumps(LINES, ensure_ascii=False)

        rt.persona, rt.write_lines = lambda: persona["text"], writer
        self.assertTrue(run(rt.lines_tick()))
        self.assertIn("我是小星，講話很懶。", asked[0])
        self.assertFalse(run(rt.lines_tick()))
        persona["text"] = "我是小星，最近變勤勞。"
        self.assertTrue(run(rt.lines_tick()))
        self.assertEqual(len(asked), 2)
        self.assertEqual(pet_lines.load(rt.db), LINES)

    def test_writer_trouble_is_quiet_and_not_repeated(self):
        rt, _model, _clock = self.rt()
        calls = []

        async def broken(system, request):
            calls.append(1)
            raise RuntimeError("x")

        rt.persona, rt.write_lines = lambda: "新的人設", broken
        self.assertFalse(run(rt.lines_tick()))
        self.assertFalse(run(rt.lines_tick()))
        self.assertEqual(len(calls), 1)
        self.assertEqual(pet_lines.load(rt.db), LINES)  # 舊的還在

    def test_written_for_the_phone_when_the_pet_is_off(self):
        """桌寵關著：App 沒開就不寫（和以前一樣），App 開著她才寫。"""
        rt, _model, _clock = self.rt(lines=None)
        writer = mock.AsyncMock(return_value=json.dumps(LINES, ensure_ascii=False))
        rt.persona, rt.write_lines, rt.on = lambda: "人設", writer, False
        self.assertFalse(run(rt.lines_tick()))
        writer.assert_not_awaited()
        with mock.patch.dict(xl_app_run.RUN, live=object()):
            self.assertTrue(run(rt.lines_tick()))

    def test_not_written_when_switched_off_or_standby(self):
        rt, _model, _clock = self.rt(lines=None)
        writer = mock.AsyncMock(return_value="{}")
        rt.persona, rt.write_lines = lambda: "人設", writer
        P.set_option(rt.db, "owner", "touch_say", "off")
        self.assertFalse(run(rt.lines_tick()))
        P.set_option(rt.db, "owner", "touch_say", "on")
        rt.standby = lambda sender: True
        self.assertFalse(run(rt.lines_tick()))
        writer.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()

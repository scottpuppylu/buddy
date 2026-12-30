"""他在桌寵上跟她說話時，他的話旁邊只有當下的事實；記號怎麼寫一段對話說一次。
一般聊天、手機、醒來的附註不因為這個改動變（要能單獨退掉）。只管程式寫的字，不檢查她說的話。"""
from __future__ import annotations

import os
import re
import sys
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import line_pet_act  # noqa: E402
import line_pet_worker  # noqa: E402
import pet_ask  # noqa: E402
import xl_notes  # noqa: E402
import xl_pet  # noqa: E402
import xl_scene  # noqa: E402
from test_dchuman1 import CHAT, LINE_OWNER, HIS_ID, Seen, fake_message  # noqa: E402

LIMIT = 160
NOW = 1_766_000_000
CLOCK = re.compile(r"(?m)^【現在時間】.*$")
LINE = "他在用 VS Code。"


class PetTurn(Seen):
    def pet(self, text, voice=False):
        note = line_pet_act.body(line_pet_act.every_name()["哼歌"]) + "\n" + line_pet_act.ways(NOW)
        self.host.receive({"channel": "pet", "message_id": f"p{len(self.seen)}", "sender": LINE_OWNER, "chat": "pet", "text": text,
                           "hint": xl_pet.build_hint(LINE, voice, note)})
        self.think()
        return self.seen[-1]["prompt"]

    def test_beside_his_words_only_facts(self):
        first = self.pet("嗨")
        for way in ("〔動作：名稱〕", "〔動作〕桌寵現在挑得到的", "〔移動〕挑得到的位置", "〔選項：", "〔桌寵〕開頭"):
            self.assertEqual(first.count(way), 1, way)
            self.assertLess(first.index(way), first.index("【這句】"))
        for text, voice in (("今天好累", False), ("X9", True), ("哈哈", False)):
            prompt = self.pet(text, voice)
            self.assertIn(LINE, prompt)
            self.assertTrue(prompt.rstrip().endswith(text))
            mine = CLOCK.sub("", prompt).replace(LINE, "").rstrip()[:-len(text)]
            self.assertLessEqual(len("\n".join(x for x in mine.splitlines() if x.strip())), LIMIT, prompt)
            self.assertEqual(prompt.count("〔"), 1, prompt)  # 只有「上一個動作是〔動作：…〕」

    def test_discord_has_its_own_words_once(self):
        """在 Discord 桌寵也會跟著動：用它自己那一段，一段對話一次；桌寵那邊的名單就不用再說。"""
        self.xl.act_note = lambda sender: line_pet_act.note(NOW)
        self.xl.clock = lambda: NOW
        self.take(fake_message("好累", author=HIS_ID, channel=CHAT, message_id="7001"))
        self.assertIn("【桌寵動作（可選）】你也在他的電腦桌面上", self.seen[-1]["prompt"])
        self.take(fake_message("好餓", author=HIS_ID, channel=CHAT, message_id="7002"))
        self.assertNotIn("【桌寵動作", self.seen[-1]["prompt"])
        pet = self.pet("嗨")
        self.assertIn("〔動作：名稱〕", pet)
        self.assertNotIn("桌寵現在挑得到的", pet)


class Plan(unittest.TestCase):
    def plan(self, origin):
        me = types.SimpleNamespace(clock=lambda: NOW, act_block=lambda cfg, origin: None, db=None, recent_acts=[line_pet_act.every_name()["哼歌"]],
                                   act_budget=types.SimpleNamespace(room=lambda now, most: True))
        cfg = {"self_act": "on", "self_move": "on", "self_hourly": "6"}
        return line_pet_worker.PetRuntime.act_plan(me, cfg, origin, NOW)["note"]

    def test_only_the_pet_chat_gets_the_short_one(self):
        self.assertEqual(self.plan("chat"), "你在他的桌面上，上一個動作是〔動作：哼歌〕。\n" + line_pet_act.ways(NOW))
        self.assertEqual(self.plan("discord"), line_pet_act.note(NOW))

    def test_nothing_done_yet(self):
        self.assertEqual(line_pet_act.body(None), "你在他的桌面上，站著。")
        self.assertEqual(line_pet_act.ways(NOW, False, False), "")

    def test_what_she_is_told_to_write_really_works(self):
        way = line_pet_act.ways(NOW)
        name = way.split("挑得到的：", 1)[1].split("、", 1)[0]
        self.assertEqual(line_pet_act.split(f"好\n〔動作：{name}〕", NOW)[1]["anim"], line_pet_act.allowed(NOW)[name])
        rest, choices = pet_ask.parse_choices("你選。\n" + re.search("〔選項：[^〕]*〕", xl_scene.CHOICE_WAY).group())
        self.assertEqual((rest, choices), ("你選。", ("第一個", "第二個")))


class Ways(unittest.TestCase):
    def test_a_changed_list_is_said_again_and_nothing_else(self):
        said = set()
        first = xl_notes.take_ways("他剛摸了你\n" + line_pet_act.ways(NOW), said)
        self.assertEqual((first[0], first[1].count("\n")), ("他剛摸了你", 2))
        self.assertEqual(xl_notes.take_ways(line_pet_act.ways(NOW), said), ("", ""))
        self.assertEqual(xl_notes.take_ways("〔動作〕桌寵現在挑得到的：揮手", said), ("", "- 〔動作〕桌寵現在挑得到的：揮手"))

    def test_the_menu_says_what_he_pressed_and_not_how_to_answer(self):
        for text in line_pet_worker.SITUATIONS.values():
            self.assertNotIn("跟他說一句", text)
        hint = xl_pet.build_hint("", menu=True)
        self.assertIn(xl_pet.MENU_FLAG, hint)
        self.assertNotIn("〔", hint)


if __name__ == "__main__":
    unittest.main()

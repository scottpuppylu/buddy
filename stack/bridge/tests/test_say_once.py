"""動作和表情怎麼寫，一段對話說一次。bridge 重開、xl-host 重開、名單變了都不重說；換新對話才再說。
App 走真的門口、收件匣、xl_app_live、xl-host；Discord 走真的 Gateway、HumanChannel、xl-host。腦是假的，資料庫是暫存的。"""
import re
import statistics
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for folder in (HERE, HERE.parent):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import app_moves  # noqa: E402
import discord_human  # noqa: E402
import line_pet_act  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
import xl_notes  # noqa: E402
import xl_scene  # noqa: E402
from tests import test_app1_live, test_app2b4_live  # noqa: E402
from tests.test_app1_run import OWNER  # noqa: E402
from tests.test_app2_phone import NewPhone  # noqa: E402
import test_dchuman1  # noqa: E402
from test_dchuman1 import CHAT, HIS_ID, fake_message  # noqa: E402

HOW_ACT, HOW_REACT, HOW_FILE = "回話最後另起一行", "不會出現在文字裡", "要傳檔案給他"
MOST = 140
TEACH = ("你可以", "想的話", "不是每句", "才寫", "可選")


def fixed(prompt, text):
    """他的話旁邊每則都一樣的字：不算現在時間、他的話、這一則才有的事（他改了動作）。"""
    lines = [line for line in prompt.split("\n") if line.strip() and not line.startswith(("【現在時間】", "他 ", "- "))]
    return len("\n".join(lines)) - len(text)


def beside(prompt):
    """他的話旁邊（【這句】前面最近的那一段現場）。"""
    return prompt[prompt.rindex("【現場】"):]


class AppOnce(test_app2b4_live.Room):
    LIST = test_app2b4_live.ActTests.LIST

    async def host_again(self):
        self.host.stop()
        self.host = xl_host.Host(self.brain, db=self.hostdb, owner_ids=[OWNER])
        self.host.busy_delay = 0.01
        self.addCleanup(self.host.stop)
        self.live.channel.host = xl_channel.LocalHost(self.host)

    async def bridge_again(self):
        await self.live.stop()
        with mock.patch("tests.test_app1_live.Phone", NewPhone):
            await test_app1_live.LiveCase.opened(self)
        self.live.channel.scene, self.live.channel.outbox = True, Path(self.tmp.name) / "outbox"

    async def test_five_lines_two_restarts_and_a_changed_list(self):
        await self.opened()
        self.live.channel.outbox = Path(self.tmp.name) / "outbox"
        self.reply = "好喔\n〔動作：轉圈〕"                                          # 她動過了：事實那句最長的樣子
        await self.ask("moves", list=self.LIST)
        texts, prompts = ["嗨", "在幹嘛", "我在公車上", "好餓", "晚點聊"], []
        for index, text in enumerate(texts):
            if index == 2:
                await self.host_again()
            if index == 3:
                await self.bridge_again()
                await self.ask("moves", list=[*self.LIST, {"id": "m:挥手", "name": "挥手", "kind": "move"}],
                               set=[{"id": "m:转圈2", "on": False}])
            prompts.append(await self.told(text))
        self.assertEqual({turn["session_id"] for turn in self.asked}, {self.asked[0]["session_id"]})
        whole = "\n".join(prompts)
        self.assertTrue(all(how in beside(prompts[0]) for how in (HOW_ACT, HOW_REACT)))  # 說的那一次在他的話旁邊
        self.assertEqual((whole.count(HOW_ACT), whole.count(HOW_REACT), whole.count(HOW_FILE)), (1, 1, 1))
        self.assertIn("臉紅、轉圈、轉圈 2", prompts[0])
        self.assertEqual(whole.count("臉紅"), 1)                                     # 名單只說變了什麼
        self.assertRegex(prompts[3], r"多了揮手；少了轉圈 2\n")
        self.assertNotIn("揮手", prompts[4])
        sizes = [fixed(prompt, text) for prompt, text in zip(prompts[1:], texts[1:])]
        self.assertLessEqual(statistics.median(sizes), MOST, (sizes, prompts[1]))
        for prompt in prompts[1:]:
            for words in TEACH:
                self.assertNotIn(words, beside(prompt))

    async def test_a_new_talk_says_it_again(self):
        await self.opened()
        await self.ask("moves", list=self.LIST)
        self.assertEqual(sum([HOW_ACT in await self.told(text) for text in ("嗨", "在嗎")]), 1)
        with mock.patch.object(self.host.rotation, "session", lambda base: (base + "-2", "")):
            again = [await self.told(text) for text in ("早", "睡得好嗎")]
        self.assertEqual([(p.count(HOW_ACT), p.count(HOW_REACT), p.count("臉紅")) for p in again], [(1, 1, 1), (0, 0, 0)])

    async def test_what_her_body_did_last_is_a_fact(self):
        """一段對話開頭說一次：他看得到她、上一個動作。bridge 重開也記得。同一段對話裡不再說。"""
        await self.opened()
        await self.ask("moves", list=self.LIST)
        talk = iter(range(100))

        async def fresh(text):
            with mock.patch.object(self.host.rotation, "session", lambda base, n=next(talk): (f"{base}-{n}", "")):
                return await self.told(text)
        self.reply = "轉給你看\n〔動作：轉圈〕"
        self.assertIn("他在手機上看得到你，你站著。", beside(await self.told("轉一圈")))
        self.reply = "好喔"
        self.assertNotIn("他在手機上看得到你", await self.told("好耶"))
        self.assertIn("他在手機上看得到你，上一個動作是〔動作：轉圈〕。", beside(await fresh("早")))
        await self.bridge_again()
        self.assertIn("上一個動作是〔動作：轉圈〕。", beside(await fresh("再來")))
        await self.ask("moves", list=self.LIST, set=[{"id": "m:转圈", "on": False}])
        self.assertNotIn("上一個動作", await fresh("欸"))                        # 關掉的不當例子


class DiscordOnce(test_dchuman1.Seen):
    def setUp(self):
        super().setUp()
        self.extra, self.ident = {}, 7000
        self.xl.outbox = Path(self.tmp.name) / "outbox"
        self.pet = lambda: line_pet_act.note(time.time(), True, True, self.extra)
        self.xl.act_note = lambda sender: self.pet()

    def told(self, text):
        self.ident += 1
        self.take(fake_message(text, author=HIS_ID, channel=CHAT, message_id=str(self.ident)))
        return self.seen[-1]["prompt"]

    def bridge_again(self):
        old = self.xl
        self.xl = self.gateway.xl = discord_human.HumanChannel(
            self.db, old.host, send=old.send, hold=old.hold, fast=old.fast, owner=old.owner, act_note=old.act_note, react=old.react, clock=old.clock, outbox=old.outbox)

    def host_again(self):
        self.host.stop()
        self.host = xl_host.Host(self.brain, db=self.hostdb, owner_ids=[test_dchuman1.LINE_OWNER], turn=self.host.turn)
        self.xl.host = xl_channel.LocalHost(self.host)

    def test_five_lines_two_restarts_and_a_changed_list(self):
        texts, prompts = ["嗨", "在幹嘛", "我在公車上", "好餓", "晚點聊"], []
        for index, text in enumerate(texts):
            if index == 2:
                self.host_again()
            if index == 3:
                self.bridge_again()
                self.extra = {"翻跟斗": "x-flip"}
            prompts.append(self.told(text))
        whole = "\n".join(prompts)
        self.assertTrue(all(how in beside(prompts[0]) for how in (HOW_ACT, HOW_REACT)))  # 說的那一次在他的話旁邊
        self.assertEqual((whole.count(HOW_ACT), whole.count(HOW_REACT), whole.count(HOW_FILE)), (1, 1, 1))
        self.assertEqual(whole.count("哼歌"), 1)
        self.assertIn("多了翻跟斗\n", prompts[3])
        self.assertNotIn("翻跟斗", prompts[4])
        sizes = [fixed(prompt, text) for prompt, text in zip(prompts[1:], texts[1:])]
        self.assertLessEqual(statistics.median(sizes), MOST, (sizes, prompts[1]))
        for prompt in prompts[1:]:
            for words in TEACH:
                self.assertNotIn(words, beside(prompt))

    def test_nothing_when_the_pet_cannot_move(self):
        self.pet = lambda: ""
        prompt = self.told("嗨")
        self.assertNotIn(HOW_ACT, prompt)
        self.assertNotIn("你在他的桌面上", prompt)


class Ways(unittest.TestCase):
    def test_a_list_says_only_what_changed(self):
        seen, lists = set(), {}
        line = "〔動作〕現在挑得到的："
        self.assertEqual(xl_notes.take_ways(line + "哼歌、睡覺、伸懶腰、想事情", seen, lists), ("", f"- {line}哼歌、睡覺、伸懶腰、想事情"))
        self.assertEqual(xl_notes.take_ways(line + "睡覺、哼歌、伸懶腰、想事情", seen, lists), ("", ""))
        self.assertEqual(xl_notes.take_ways(line + "哼歌、伸懶腰、想事情、轉圈", seen, lists), ("", "- 〔動作〕現在挑得到的，多了轉圈；少了睡覺"))
        self.assertEqual(xl_notes.take_ways(line + "哼歌、睡覺、伸懶腰、想事情", seen, lists)[1], "- 〔動作〕現在挑得到的，多了睡覺；少了轉圈")  # 變回來也說
        self.assertEqual(xl_notes.take_ways(line + "跳", seen, lists)[1], f"- {line}跳")  # 整份都換掉

    def test_words_that_only_look_like_it_stay(self):
        """被打斷沒講完的話、引用裡剛好有標記：是這一則的事實，照樣留在他的話旁邊。"""
        for line in ("〔動作：轉圈〕", "〔選項：好｜不要〕", "[表情:😂]", "〔桌寵〕我剛剛說的那句", "他說〔動作：名稱〕是什麼"):
            self.assertEqual(xl_notes.take_ways(line, set(), {}), (line, ""), line)
        for line in (xl_scene.CHOICE_WAY, discord_human.REACT_GUIDE, discord_human.REACT_DISCORD, *line_pet_act.ways(time.time()).split("\n")):
            self.assertEqual(xl_notes.take_ways(line, set(), {}), ("", "- " + line), line)

    def test_the_discord_paragraph_once_then_only_what_changed(self):
        at, extra, seen, lists = time.time(), {}, set(), {}
        said = lambda **how: xl_notes.take_ways(line_pet_act.note(at, extra=extra, **how), seen, lists)
        self.assertTrue(line_pet_act.NOTE.startswith(xl_notes.PET_NOTE))
        self.assertTrue(line_pet_act.ways(at).split("\n")[1].startswith(xl_notes.PET_LIST + "："))
        self.assertEqual(said(), ("", "- " + line_pet_act.note(at)))
        self.assertEqual(said(), ("", ""))
        extra["翻跟斗"] = "x-flip"
        self.assertEqual(said(), ("", f"- {xl_notes.PET_LIST}，多了翻跟斗"))
        self.assertEqual(xl_notes.take_ways(line_pet_act.ways(at, extra=extra), seen, lists)[1].count("翻跟斗"), 0)  # 桌寵那邊的名單是同一份
        self.assertIn("【桌寵動作", said(move=False)[1])                              # 他把移動關了：寫法不同，再說一次

    def test_how_she_is_on_the_phone_is_said_once(self):
        self.assertEqual(xl_notes.APP_BODY, app_moves.BODY)
        seen, line = set(), app_moves.BODY + "，你站著。"
        self.assertEqual(xl_notes.take_ways(line, seen, {}), (line, ""))
        self.assertEqual(xl_notes.take_ways(app_moves.BODY + "，上一個動作是〔動作：轉圈〕。\n嗨", seen, {}), ("嗨", ""))
        for keep in (line_pet_act.body(), "他說他在手機上看得到你", "他說「【桌寵動作（可選）】是什麼」"):    # 桌寵那邊照舊每則都有；他說的話不動
            self.assertEqual(xl_notes.take_ways(keep, seen, {}), (keep, ""))

    def test_lists_live_with_the_talk(self):
        db = xl_host.sqlite3.connect(":memory:")
        said = xl_host.SaidLines(db)
        lines, _where, _first = said.get("s1")
        lines.lists["〔動作〕現在挑得到的"] = ["哼歌", "睡覺"]
        said.put("s1", lines, "", 1.0)
        again = xl_host.SaidLines(db)
        self.assertEqual(again.get("s1")[0].lists, {"〔動作〕現在挑得到的": ["哼歌", "睡覺"]})
        self.assertEqual(again.get("s2")[0].lists, {})                              # 別的對話不共用
        again.get("s1")[0].lists.clear()                                            # 拿到的是複本：這一輪失敗就不算
        self.assertTrue(again.get("s1")[0].lists)
        again.drop("s1")
        self.assertEqual(xl_host.SaidLines(db).get("s1")[0].lists, {})


if __name__ == "__main__":
    unittest.main()

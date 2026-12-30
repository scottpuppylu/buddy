"""趁等他講完先找記憶（xl_recall_early、xl_host.look_early、xl_channel._look_early）。

- 先跑和後跑：同樣的話帶出一樣的記憶、一樣的字，她只被問一次。
- 他補了幾句：用全部的話重找，舊的那次不混進來；一輪最多先問 2 次。
- standby 開著、別人的話、設定關掉、她還在回上一則：不先跑。
- 等多久不變；xl-host 說不上話就照平常那樣找。
全部假資料、假模型（recall_fake），不叫任何真模型。
"""
import asyncio
import sqlite3
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(HERE), str(HERE.parent)) if p not in sys.path]

import recall_fake  # noqa: E402
import reply_pacing  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
import xl_recall_early  # noqa: E402
import xl_recall_sem  # noqa: E402
from test_self_mem import OWNER, Base, write_live  # noqa: E402

CAT = {"id": "h-cat", "path": "line/preferences", "content": "使用者養了一隻橘貓叫小橘", "updated_at": 1}
HERS = {"id": "s-cat", "path": "line/self", "content": "【我自己的事】2026-12-02 我幫他查了貓咪嘔吐要不要看獸醫", "updated_at": 9}
TRIP = {"id": "h-trip", "path": "line/shared", "content": "使用者想買三月去東京的機票", "updated_at": 7}
BALL = {"id": "h-ball", "path": "line/preferences", "content": "使用者最想爬的山是北大武山", "updated_at": 5}
POOL = [CAT, HERS, TRIP, BALL]
SAY_CAT, SAY_TRIP = "我家毛孩今天又吐了", "出國的事你覺得呢"


class Thinker:
    """假的「她先想」：想起跟話裡同一個概念的；可以叫它停在半路。"""

    def __init__(self):
        self.asked, self.gate, self.inside = [], threading.Event(), threading.Event()
        self.gate.set()

    def __call__(self, words, memories):
        self.asked.append(words)
        self.inside.set()
        self.gate.wait(10)
        about = [w for pair in (("毛孩", "貓"), ("出國", "機票"), ("爬山", "北大武山")) if pair[0] in words for w in pair[1:]]
        return {"lines": [], "score": [(i, 90) for i, m in enumerate(memories) if any(w in m for w in about)]}


class Early(Base):
    def setUp(self):
        super().setUp()
        gate = recall_fake.plain_gate()
        gate.start()
        self.addCleanup(gate.stop)
        write_live(self.archive, POOL)
        self.host.recall_sem = xl_recall_sem.Semantic(recall_fake.FakeEmbedder())
        self.host.recall_sem.warm(POOL)
        self.think = self.host.recall_think = Thinker()

    def body(self, text, mid="1", turn=None, **more):
        return {"channel": "discord", "chat": "room-1", "sender": OWNER, "message_id": mid, "text": text, "turn": turn or mid, **more}

    def look(self, text, mid="1", turn=None, wait=True, **more):
        state = self.host.look_early(self.body(text, mid, turn, **more))["state"]
        slot = self.host.early.slots.get(("discord", "room-1"))
        if wait and slot and slot["job"]:
            self.assertTrue(slot["job"].done.wait(10))
        return state

    def recalled(self, prompt):
        """這一輪【想起來的】那一段。"""
        head = prompt.index(xl_host.RECALL_HEAD) if xl_host.RECALL_HEAD in prompt else None
        return "" if head is None else prompt[head:].split("\n\n")[0]


class Same(Early):
    def test_same_words_same_memories_asked_once(self):
        plain = self.recalled(self.say(SAY_CAT))  # 平常：等完才找
        self.assertIn("橘貓", plain)
        other = type(self)("test_same_words_same_memories_asked_once")
        other.setUp()
        try:
            self.assertEqual(other.look(SAY_CAT), "started")
            asked = list(other.think.asked)
            self.assertEqual(len(asked), 1)
            self.assertEqual(other.recalled(other.say(SAY_CAT)), plain)
            self.assertEqual(other.think.asked, asked)  # 沒有再問一次
            self.assertEqual(asked, self.think.asked)   # 問的字也一樣
        finally:
            other.tearDown()
            other.doCleanups()

    def test_carried_ids_are_the_same_too(self):
        self.look(SAY_CAT)
        self.say(SAY_CAT)
        self.assertEqual(sorted(self.host._carried.all(xl_host.MAIN_SESSION, "recall")), ["h-cat", "s-cat"])
        self.look(SAY_CAT, "2")
        self.assertNotIn("橘貓叫小橘", self.recalled(self.say(SAY_CAT, mid="2")))  # 帶過的先跑也不再帶

    def test_many_sentences_agree_with_the_usual_way(self):
        for text in (SAY_CAT, SAY_TRIP, "今天好累", "爬山好玩嗎", "貓跟機票哪個貴", "嗯"):
            with self.subTest(text=text):
                usual = xl_host._recall_lead(self.host, text)
                item = {"request_id": "r", "channel": "discord", "chat": "room-1", "sender": OWNER, "author": "owner", "text": text}
                self.look(text, mid=text, turn=text)
                before = len(self.think.asked)
                self.assertEqual(xl_host._recall_lead(self.host, text, item=item), usual)
                self.assertEqual(len(self.think.asked), before)

    def test_not_ready_yet_waits_for_it(self):
        self.think.gate.clear()
        self.assertEqual(self.look(SAY_CAT, wait=False), "started")
        self.assertTrue(self.think.inside.wait(10))
        threading.Timer(0.3, self.think.gate.set).start()
        self.assertIn("橘貓", self.say(SAY_CAT))
        self.assertEqual(len(self.think.asked), 1)

    def test_broken_early_look_falls_back(self):
        with mock.patch.object(self.host, "recall_inputs", side_effect=RuntimeError("x")):
            self.look(SAY_CAT)
        self.assertIn("橘貓", self.say(SAY_CAT))

    def test_new_memory_in_between_is_found_again(self):
        self.look(SAY_CAT)
        write_live(self.archive, [*POOL, {"id": "h-new", "path": "line/shared", "content": "使用者的貓昨天去看獸醫", "updated_at": 11}])
        self.assertIn("昨天去看獸醫", self.say(SAY_CAT))

    def test_reads_only(self):
        """先跑不收件、不換代、不記歷史。"""
        before = self.db.execute("SELECT count(*) FROM xl_inbox").fetchone(), self.host.rotation.at(xl_host.MAIN_SESSION)
        self.look(SAY_CAT)
        self.assertEqual((self.db.execute("SELECT count(*) FROM xl_inbox").fetchone(), self.host.rotation.at(xl_host.MAIN_SESSION)), before)
        self.assertEqual((len(self.host.queue), dict(self.host.seen), self.brain.prompts), (0, {}, []))


class More(Early):
    """他又補了幾句。"""

    def test_uses_all_the_words_and_drops_the_old_answer(self):
        self.think.gate.clear()
        self.look(SAY_CAT, "1", wait=False)
        self.assertTrue(self.think.inside.wait(10))  # 第一次已經問出去，收不回來
        both = f"{SAY_CAT}\n爬山先不去了"
        self.assertEqual(self.look(both, "2", turn="1", wait=False), "started")
        self.think.gate.set()
        prompt = self.recalled(self.say(both, mid="2"))
        self.assertIn("橘貓", prompt)
        self.assertIn("北大武山", prompt)  # 只有全部的話才想得起來的
        self.assertEqual([w.count("\n") for w in self.think.asked], [0, 1])

    def test_old_answer_never_leaks_into_other_words(self):
        self.look(SAY_CAT)
        prompt = self.recalled(self.say(SAY_TRIP, mid="2"))
        self.assertIn("機票", prompt)
        self.assertNotIn("貓", prompt)
        self.assertEqual(self.host.early.slots, {})

    def test_replaced_before_asking_costs_nothing(self):
        held = threading.Event()
        real = self.host.recall_inputs

        def slow(item):
            if item["text"] == SAY_CAT:
                held.wait(10)
            return real(item)
        with mock.patch.object(self.host, "recall_inputs", slow):
            self.look(SAY_CAT, "1", wait=False)
            first = self.host.early.slots[("discord", "room-1")]["job"]
            self.look(f"{SAY_CAT}\n出國", "2", turn="1")
            held.set()
            self.assertTrue(first.done.wait(10))
        self.assertEqual(len(self.think.asked), 1)
        self.assertIn("出國", self.think.asked[0])

    def test_at_most_two_early_asks_then_after_he_stops(self):
        lines = [SAY_CAT, "真的", "爬山", "出國"]
        states = [self.look("\n".join(lines[:n]), str(n), turn="1") for n in range(1, 5)]
        self.assertEqual(states, ["started", "started", "enough", "enough"])
        self.assertEqual(len(self.think.asked), 2)
        prompt = self.recalled(self.say("\n".join(lines), mid="4"))
        self.assertEqual(len(self.think.asked), 3)  # 等他講完那次照樣有
        self.assertTrue(all(w in prompt for w in ("橘貓", "北大武山")))
        self.assertEqual(self.look(SAY_TRIP, "9"), "started")  # 下一輪重新算


class NotNow(Early):
    def test_standby_mode_never_asks(self):
        with mock.patch.object(self.host, "_standby_on", return_value=True):
            self.assertEqual(self.look(SAY_CAT), "skipped")
        self.assertEqual(self.think.asked, [])

    def test_without_a_thinker_sends_nothing(self):
        self.host.recall_think = None
        with mock.patch("urllib.request.urlopen") as net:
            self.look(SAY_CAT)
        net.assert_not_called()

    def test_others_and_off_and_cancel(self):
        self.assertEqual(self.look(SAY_CAT, sender="stranger"), "skipped")
        self.assertEqual(self.look("算了"), "skipped")
        self.host._settings_override["ob_recall"] = "off"
        self.assertEqual(self.look(SAY_CAT), "skipped")
        self.assertEqual(self.think.asked, [])

    def test_busy_with_the_last_one(self):
        self.host.receive(self.body("前一則", "0"))
        self.assertEqual(self.look(SAY_CAT), "busy")
        self.assertTrue(self.host.process_one())
        self.assertEqual(self.look(SAY_CAT), "started")

    def test_bad_request(self):
        with self.assertRaises(ValueError):
            self.host.look_early({"channel": "discord", "text": "x"})


class Bridge(unittest.IsolatedAsyncioTestCase):
    """bridge 那邊：什麼時候開口、說什麼；等多久不變。"""

    def setUp(self):
        self.now, self.db = 1000.0, sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE jobs (channel TEXT, event_id TEXT, sender TEXT, prompt TEXT, reply TEXT, "
                        "sent_at REAL, received_at REAL, status TEXT)")
        self.told, self.later, self.state = [], [], ["started"] * 9
        reply_pacing.OUT_AT.clear()
        reply_pacing.TYPING_AT.clear()

    def tearDown(self):
        self.db.close()

    def put(self, mid, text, at):
        self.db.execute("INSERT INTO jobs VALUES ('discord', ?, 'he', ?, 'room', ?, ?, 'xl')", (mid, text, at, at))

    async def sleep(self, seconds):
        self.now += seconds
        for one in [x for x in self.later if x[2] <= self.now]:
            self.later.remove(one)
            self.put(*one)
        for _ in range(5):
            await asyncio.sleep(0)

    async def early(self, body):
        self.told.append((round(self.now - 1000, 2), body["text"], body["turn"], body["message_id"]))
        got = self.state.pop(0)
        if got == "down":
            raise OSError("down")
        return {"state": got}

    async def run_one(self, quiet=2.0, host=True):
        channel = xl_channel.XlChannel.__new__(xl_channel.XlChannel)
        channel.db, channel.channel, channel.fast, channel.sleep, channel.clock = self.db, "discord", None, self.sleep, lambda: self.now
        channel.gathered, channel.held, channel.looking, channel.waits = set(), [], set(), {}
        channel.host = mock.Mock(early=self.early) if host else object()
        plan = reply_pacing.Plan(quiet, 5.0, 2.0, 10.0, 6, 6.0, 6.0, True)
        self.put("m1", "第一句", 1000.0)
        with mock.patch.object(reply_pacing, "plan", return_value=plan), mock.patch.object(channel, "_chat", return_value=True):
            final = await channel._gather({"event_id": "m1", "sender": "he", "reply": "room", "prompt": "第一句"})
        return final

    async def test_starts_as_soon_as_it_arrives(self):
        await self.run_one()
        self.assertEqual(self.told, [(0.25, "第一句", "m1", "m1")])
        self.assertAlmostEqual(self.now, 1002.0)

    async def test_waiting_is_the_same_without_it(self):
        self.later = [("m2", "第二句", 1001.0)]
        final = await self.run_one(host=False)
        self.assertEqual((round(self.now, 2), final["prompt"]), (1003.0, "第一句\n第二句"))

    async def test_says_all_the_words_again_when_he_adds(self):
        self.later = [("m2", "第二句", 1001.0)]
        final = await self.run_one()
        self.assertEqual([x[1:] for x in self.told], [("第一句", "m1", "m1"), ("第一句\n第二句", "m1", "m2")])
        self.assertEqual((round(self.now, 2), final["prompt"]), (1003.0, self.told[-1][1]))

    async def test_long_wait_starts_near_the_end(self):
        reply_pacing.OUT_AT[("discord", "room")] = 995.0  # 聊得熱：等 5 秒
        await self.run_one()
        self.assertEqual(len(self.told), 1)
        self.assertAlmostEqual(self.told[0][0], 1.75, delta=0.3)
        self.assertAlmostEqual(self.now, 1005.0)

    async def test_he_is_typing_so_not_yet(self):
        reply_pacing.TYPING_AT["room"] = 1000.0  # 停止打字 10 秒才算講完
        await self.run_one()
        self.assertGreaterEqual(self.told[0][0], 6.0)

    async def test_busy_is_asked_again_and_down_is_not(self):
        self.state = ["busy", "busy", "started"]
        await self.run_one()
        self.assertEqual(len(self.told), 3)
        self.told, self.state, self.now = [], ["down"] * 9, 1000.0
        self.db.execute("DELETE FROM jobs")
        self.assertIsNotNone(await self.run_one())
        self.assertEqual(len(self.told), 1)


if __name__ == "__main__":
    unittest.main()

"""她看到了那條記憶，號碼寫錯也認得出是哪一條；帶不帶由她自己說。

全部假資料、假模型，不叫任何真模型。
"""
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(HERE), str(HERE.parent)) if p not in sys.path]

import recall_fake  # noqa: E402
import xl_host  # noqa: E402
import xl_recall_find as find  # noqa: E402
import xl_recall_rank as rank  # noqa: E402
import xl_recall_think as think  # noqa: E402
from test_recall_model import HIS_CAT, POOL, QUERY, ids, ready  # noqa: E402
from test_self_mem import Base, write_live  # noqa: E402

SHOWN = ["【我自己的事】我說過我不喜歡打雷，聽到會想躲進被子裡", "我們把一起看老片改到禮拜五晚上十點，他負責準備宵夜",
         "他對蝦子過敏，去年吃了一塊月亮蝦餅，十分鐘嘴唇就腫起來", "樓下鄰居不肯代收包裹，叫大家別再寄放"]


def read(*rows):
    return think.parse(json.dumps({"now": "他說了什麼", "score": rows}, ensure_ascii=False), SHOWN)["score"]


class WhichOne(unittest.TestCase):
    def test_words_win_over_a_wrong_number(self):
        self.assertEqual(read([1, "禮拜五晚上十點", 95]), [(1, 95.0)])  # 她寫 1 號，抄的是 2 號的字
        self.assertEqual(read([99, "對蝦子過敏", 92]), [(2, 92.0)])

    def test_right_number_stays(self):
        """字在兩條裡都有時，聽她寫的號碼。"""
        self.assertEqual(think.parse('{"score": [[2, "一起看老片", 90]]}', ["我們一起看老片", "他說一起看老片很開心"])["score"], [(1, 90.0)])

    def test_marks_and_spaces_do_not_matter(self):
        self.assertEqual(read([3, "吃了 一塊「月亮蝦餅」", 90]), [(2, 90.0)])

    def test_slightly_wrong_copy_still_counts(self):
        self.assertEqual(read([2, "改到禮拜五晚上十點半", 90]), [(1, 90.0)])

    def test_made_up_words_count_for_nothing(self):
        self.assertEqual(read([1, "他上次掉進水裡", 95], [2, "", 95], [3, 95], [4, None, 95], "亂寫"), [])

    def test_same_memory_twice_keeps_the_higher(self):
        self.assertEqual(read([3, "對蝦子過敏", 40], [3, "月亮蝦餅", 95]), [(2, 95.0)])

    def test_nothing_shown(self):
        self.assertEqual(think.parse('{"score": [[1, "隨便什麼", 90]]}', []), {"score": []})


class HerWord(unittest.TestCase):
    """她說要帶的才帶；程式的分數線只在她沒想成時用。"""

    def her(self, **points):
        return lambda _talk, memories: {"score": [(i, v) for i, m in enumerate(memories) for w, v in points.items() if w in m]}

    def test_below_her_yes_is_not_brought(self):
        with recall_fake.plain_gate(0):  # 程式覺得該帶
            self.assertEqual(find.find(POOL, QUERY, ready(), self.her(橘貓=rank.HER_YES - 1)), [])
            self.assertEqual(ids(find.find(POOL, QUERY, ready(), self.her(橘貓=rank.HER_YES))), ["h-cat"])

    def test_nothing_from_her_means_nothing(self):
        with recall_fake.plain_gate(0):
            self.assertEqual(find.find(POOL, QUERY, ready(), lambda *_: {"score": []}), [])

    def test_her_order_first(self):
        self.assertEqual(ids(find.find(POOL, QUERY, ready(), self.her(海邊=99, 橘貓=91, 青瓷坊=95))), ["x-sea", "h-him", "h-cat"])

    def test_hushed_goes_last_but_is_not_hidden(self):
        self.assertEqual(ids(find.find(POOL, QUERY, ready(), self.her(橘貓=99, 海邊=91), hush=["橘貓"])), ["x-sea", "h-cat"])

    def test_no_answer_falls_back_to_the_ranking(self):
        with recall_fake.plain_gate():
            trace = {}
            self.assertIn("h-cat", ids(find.find(POOL, QUERY, ready(), lambda *_: None, trace=trace)))
        self.assertFalse(trace["thought"])
        self.assertTrue(trace["brought"])


class TwoOrders(unittest.TestCase):
    """換順序問兩次，同一條取平均。"""

    def answer(self, *rows):
        return json.dumps([x if isinstance(x, str) else json.dumps({"score": x}, ensure_ascii=False) for x in rows])

    def test_second_order_is_another_way_round(self):
        first, second = think.orders(38)
        self.assertEqual(first, list(range(38)))
        self.assertEqual(sorted(second), first)
        self.assertNotEqual(second, first)
        self.assertEqual(think.orders(38), (first, second))

    def test_average_and_missing_counts_zero(self):
        at = {i: n + 1 for n, i in enumerate(think.orders(len(SHOWN))[1])}  # 第二次她看到的編號
        got = think.together(self.answer([[2, "禮拜五晚上十點", 90], [3, "對蝦子過敏", 80]], [[at[1], "禮拜五晚上十點", 80]]), SHOWN)
        self.assertEqual((dict(got["score"]), got["asked"]), ({1: 85.0, 2: 40.0}, 2))

    def test_number_alone_is_read_in_the_order_she_saw(self):
        """兩條都有的字：聽她寫的編號，而且要換算回原來的位置。"""
        same = [f"第{i}天他說好累" for i in range(6)]
        at = think.orders(6)[1].index(4) + 1
        self.assertEqual(dict(think.together(self.answer("", [[at, "他說好累", 90]]), same)["score"]), {4: 90.0})

    def test_one_lost_answer(self):
        got = think.together(self.answer("", [[1, "對蝦子過敏", 85]]), SHOWN)
        self.assertEqual((got["score"], got["asked"]), ([(2, 85.0)], 1))
        for text in (None, "", "不是JSON", "{}", '["", "好喔"]'):
            self.assertIsNone(think.together(text, SHOWN), text)

    def test_one_answer_needs_more_than_two(self):
        def her(asked, value):
            return lambda _talk, memories: {"score": [(i, value) for i, m in enumerate(memories) if "橘貓" in m], "asked": asked}
        for asked, value, want in ((2, 80, ["h-cat"]), (2, 79, []), (1, 85, []), (1, 90, ["h-cat"])):
            self.assertEqual(ids(find.find(POOL, QUERY, ready(), her(asked, value))), want, (asked, value))


class Asks(unittest.IsolatedAsyncioTestCase):
    async def ask(self, replies):
        import xl_quick  # noqa: PLC0415
        asked = mock.AsyncMock(side_effect=replies)
        with mock.patch.object(xl_quick, "ask_quick", asked), mock.patch("line_spend.stopped", return_value=False):
            return await think.ask(types.SimpleNamespace(), "鹽酥雞到手 十點準時喔", SHOWN), asked

    async def test_two_calls_with_only_facts_and_the_question(self):
        """一輪問兩次、只差記憶的順序；送出去的是她的人設、問題、記憶和對話。"""
        got, asked = await self.ask([{"message": {"content": "甲"}}, {"message": {"content": "乙"}}])
        self.assertEqual(json.loads(got), ["甲", "乙"])
        a, b = (call.args[2] for call in asked.call_args_list)
        self.assertEqual([m["role"] for m in a], ["system", "system", "user"])
        self.assertEqual((a[:2], a[1]["content"]), (b[:2], think.PROMPT))
        self.assertNotEqual(a[2], b[2])
        for sent in (a, b):
            for text in [*SHOWN, "鹽酥雞到手"]:
                self.assertIn(text, sent[2]["content"])
        self.assertIn("2. 我們把一起看老片", a[2]["content"])

    async def test_one_failure_keeps_the_other(self):
        got, _asked = await self.ask([RuntimeError("x"), {"message": {"content": "乙"}}])
        self.assertEqual(json.loads(got), ["", "乙"])

    async def test_both_failures_are_told(self):
        with self.assertRaises(RuntimeError):
            await self.ask([RuntimeError("x"), RuntimeError("y")])


class OnTheWire(unittest.IsolatedAsyncioTestCase):
    """真的送出去的那一包：快取只放不變的那段，字一個都沒動。"""

    async def sent(self, model):
        import httpx  # noqa: PLC0415
        import xl_quick  # noqa: PLC0415
        bodies, asks = [], []

        def answer(request):
            bodies.append(json.loads(request.content))
            text = '{"score": []}'
            return httpx.Response(200, json={"model": model, "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                                             "usage": {}, "choices": [{"message": {"content": text}, "finish_reason": "stop"}]})
        real = xl_quick.Direct.send

        async def send(client, body, timeout, **k):
            asks.append(body)
            return await real(client, body, timeout, **k)
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            web = types.SimpleNamespace(quick_client=xl_quick.Direct(http, keys={"anthropic": "x", "deepseek": "x"}), context=None)
            with mock.patch("ob_brain.model", return_value=model), mock.patch("line_spend.stopped", return_value=False), \
                    mock.patch.object(xl_quick.Direct, "send", send):
                await think.ask(web, "鹽酥雞到手 十點準時喔", SHOWN)
        return bodies, asks

    async def test_only_the_fixed_part_is_cached(self):
        for model in ("claude-sonnet-5-6", "claude-haiku-5-5"):
            bodies, _asks = await self.sent(model)
            self.assertEqual(len(bodies), 2)
            for body in bodies:
                self.assertNotIn("cache_control", body, model)  # 整包的標記＝連會變的清單也寫進快取
                self.assertEqual([b.get("cache_control") for b in body["system"]], [None, {"type": "ephemeral"}])
                self.assertEqual(body["system"][1]["text"], think.PROMPT)
                self.assertEqual([list(b) for m in body["messages"] for b in m["content"]], [["type", "text"]])

    async def test_words_and_settings_are_the_same_as_with_the_old_marks(self):
        import xl_quick  # noqa: PLC0415
        for model, params in (("claude-sonnet-5-6", {"output_config": {"effort": "low"}}), ("claude-haiku-5-5", {"thinking": {"type": "disabled"}})):
            bodies, asks = await self.sent(model)
            for body, ask in zip(bodies, asks, strict=True):
                custom = {k: v for k, v in ask["params"]["custom_params"].items() if k != "buddy_cache_only"}
                old = xl_quick.anthropic_payload({**ask, "params": {**ask["params"], "custom_params": custom}}, model)
                self.assertEqual(old.pop("cache_control"), {"type": "ephemeral"})  # 只差這一個
                self.assertEqual(old, body)
                self.assertEqual({k: body[k] for k in params}, params)

    async def test_deepseek_sees_nothing_of_it(self):
        bodies, _asks = await self.sent("deepseek-flash")
        self.assertEqual(len(bodies), 2)
        for body in bodies:
            self.assertEqual(sorted(body), ["max_tokens", "messages", "model", "stream", "thinking"])
            self.assertNotIn("buddy", json.dumps(body))


class OtherStore(Base):
    def test_what_is_in_another_file_is_not_found(self):
        """只在別的檔裡的記憶（寫不進這張即時表：test_memory_live.test_other_webui_not_written）：照那條的原話問，找不到，也不會送去給她想。"""
        other = sqlite3.connect(str(Path(self.folder()) / "other_archive.sqlite3"))
        self.addCleanup(other.close)
        write_live(other, [{"id": "p-1", "path": "line/shared", "content": "只在別的檔的貓的事", "updated_at": 9}])
        write_live(self.archive, [HIS_CAT])
        self.host.recall_sem, shown = ready(), []

        def her(_talk, memories):
            shown.extend(memories)
            return {"score": [(i, 99) for i in range(len(memories))]}
        self.host.recall_think = her
        text, got = xl_host._recall_lead(self.host, "只在別的檔的貓的事")
        self.assertEqual(shown, [HIS_CAT["content"]])
        self.assertEqual(got, ["h-cat"])
        self.assertNotIn("只在別的檔", text)

    def folder(self):
        tmp = tempfile.TemporaryDirectory(prefix="notice39_")
        self.addCleanup(tmp.cleanup)
        return tmp.name


if __name__ == "__main__":
    unittest.main()

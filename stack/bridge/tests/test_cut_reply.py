"""背景整理的回覆被切斷一律算失敗、下次重做，不能當成「看完了，沒有」。"""
import asyncio
import json
import unittest
from unittest import mock

import xl_quick


def ask(content, finish="length", empty=None):
    choice = {"message": {"content": content}, "finish_reason": finish}
    with mock.patch.object(xl_quick, "_housekeeping_choice", mock.AsyncMock(return_value=choice)), \
            mock.patch.object(xl_quick, "housekeeping_model", return_value="m"):
        return asyncio.run(xl_quick.ask_json(None, "m", "sys", {}, 100, cheap=True, empty=empty, task="contradict"))


def pair(a, b, why="住的城市不一樣"):
    return {"a": a, "b": b, "why": why}


class CutReplyTests(unittest.TestCase):
    EMPTY = {"pairs": []}

    def test_cut_is_a_failure_wherever_it_was_cut(self):
        for text in ("", "先看第一條跟第二條",  # 想到上限，一個字都還沒答
                     '{"pairs": [{"a": 1, "b": 2, "why": "還沒寫',
                     json.dumps({"pairs": [pair(1, 2), pair(3, 4)]}, ensure_ascii=False)[:-10]):
            with self.assertRaises(ValueError, msg=text):
                ask(text, empty=self.EMPTY)

    def test_finished_replies_are_untouched(self):
        rows = [pair(1, 2), pair(1, 2)]
        self.assertEqual(ask(json.dumps({"pairs": rows}), "stop", self.EMPTY), {"pairs": rows})
        self.assertEqual(ask("沒有互相矛盾的記憶。", "stop", self.EMPTY), self.EMPTY)
        self.assertEqual(ask("", "stop", self.EMPTY), self.EMPTY)

    def test_callers_without_a_list_are_untouched(self):
        self.assertEqual(ask('{"name": "a"} 後面還有', empty={}), {"name": "a"})


if __name__ == "__main__":
    unittest.main()

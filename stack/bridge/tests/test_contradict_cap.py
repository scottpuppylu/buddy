"""一次最多收 12 組矛盾；模型一直重複、被切斷時算失敗，下次重做。資料全是自編的。"""
import asyncio
import json
import unittest
from unittest import mock

import line_nightly
import xl_quick

MEMORIES = [{"id": f"m{n}", "content": f"自編的第 {n} 條記憶"} for n in range(1, 8)]


def scan(text, finish):
    choice = {"message": {"content": text}, "finish_reason": finish}
    with mock.patch.object(xl_quick, "_housekeeping_choice", mock.AsyncMock(return_value=choice)), \
            mock.patch.object(xl_quick, "housekeeping_model", return_value="m"):
        return asyncio.run(line_nightly.scan_contradictions(None, MEMORIES, limit=200, max_calls=1, max_tokens=0))


class ContradictCapTests(unittest.TestCase):
    def test_every_pair_listed_is_capped(self):
        pairs = [{"a": a, "b": b, "why": "x"} for a in range(1, 8) for b in range(a + 1, 8)]
        self.assertEqual(len(scan(json.dumps({"pairs": pairs}), "stop")), line_nightly.CONTRADICT_PAIRS)

    def test_loop_that_was_cut_is_a_failure(self):
        text = json.dumps({"pairs": [{"a": 1, "b": 2, "why": "住的地方不一樣"}] * 60}, ensure_ascii=False)[:-25]
        with self.assertRaises(ValueError):
            scan(text, "length")

    def test_prompt_says_when_to_stop(self):
        self.assertIn(f"最多列 {line_nightly.CONTRADICT_PAIRS} 組", line_nightly.CONTRADICT_PROMPT)


if __name__ == "__main__":
    unittest.main()

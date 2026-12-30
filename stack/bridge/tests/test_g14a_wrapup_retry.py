"""深查用完工具次數被停下後，同一個會話直接交卷，不把整趟白丟。

Run (in stack/bridge): python -m unittest discover -s tests -p "test_g14a_wrapup_retry.py"

Only httpx.MockTransport and a temp page cache; no network, no model.
"""

import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import deep_dsh  # noqa: E402
import deep_verify  # noqa: E402
from dsh import DshBusy  # noqa: E402
from test_deep_dsh import PAGE, REPORT  # noqa: E402
from test_research import FakeWebUI  # noqa: E402

LIMIT = {"error": "工具呼叫超過 40 次", "finishReason": "limit"}
BUSY = "busy"


def service(replies, seen):
    """replies：每次 /task 一個，字串是答案、dict 是被上限停下、BUSY 是 409。"""
    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        reply = replies.pop(0)
        if reply == BUSY:
            return httpx.Response(409, json={"ok": False, "reason": "busy"})
        if isinstance(reply, dict):
            return httpx.Response(500, json={"ok": False, **reply, "sessionId": body["session_id"]})
        return httpx.Response(200, json={"ok": True, "text": reply, "sessionId": body["session_id"]})
    return httpx.MockTransport(handler)


class WrapUpRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        deep_verify.cache_file(self.tmp.name, "https://stat.gov.tw/a").write_text(
            json.dumps({"url": "https://stat.gov.tw/a", "text": PAGE}, ensure_ascii=False), encoding="utf-8")
        self.patches = [mock.patch.object(deep_dsh, "CACHE", Path(self.tmp.name)),
                        mock.patch.object(deep_verify, "fetch_page", side_effect=AssertionError("no network"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def go(self, replies):
        seen = self.seen = []

        async def main():
            async with httpx.AsyncClient(transport=service(replies, seen)) as http:
                return await deep_dsh.run(FakeWebUI(), http, "deepseek-flash", "台灣 CPI 最新是多少",
                                          now=datetime(2026, 11, 16, 17, 0), max_tools=40)
        return asyncio.run(main()), seen

    def test_hands_in_right_after_a_limit_stop(self):
        report = json.dumps(REPORT, ensure_ascii=False)
        (_, stats), seen = self.go([LIMIT, report])
        self.assertEqual(stats["kept"], 1)
        self.assertTrue(stats["limit"])
        self.assertEqual([body["profile"] for body in seen], ["deep", "deep"])  # 同一個大腦
        self.assertEqual(seen[0]["session_id"], seen[1]["session_id"])  # 同一個會話才有讀過的頁面
        self.assertTrue(seen[0]["session_id"].startswith("obd-"))

    def test_busy_is_not_waited_on(self):
        with self.assertRaises(DshBusy):
            self.go([LIMIT, BUSY])
        self.assertEqual(len(self.seen), 2)  # 真的有別的事在跑：不輪詢、不再送


if __name__ == "__main__":
    unittest.main()

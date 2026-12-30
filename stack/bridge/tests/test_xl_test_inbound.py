"""

全部離線：本機起 xl-host＋假大腦（隨機埠、系統暫存區的 DB），Discord 用 httpx.MockTransport，不連線、不花錢。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import transport  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
import xl_test_inbound  # noqa: E402


def run(argv):
    tmp = tempfile.TemporaryDirectory(prefix="xlti_")
    try:
        out = os.path.join(tmp.name, "result.json")
        code = xl_test_inbound.main([*argv, "--out", out])
        with open(out, encoding="utf-8") as fh:
            return code, json.load(fh)
    finally:
        tmp.cleanup()


def step(result, name):
    return next((s for s in result["steps"] if s["step"] == name), None)


class FakeMode(unittest.TestCase):
    def setUp(self):
        transport.forget_sent()
        self.addCleanup(transport.forget_sent)

    def test_fake_discord_runs_all_three_steps_and_passes(self):
        code, result = run(["--fake"])
        self.assertEqual(code, 0, json.dumps(result, ensure_ascii=False))
        self.assertEqual([s["step"] for s in result["steps"]], ["test-inbound", "flow", "typing"])
        typing = step(result, "typing")
        self.assertTrue(typing["ok"], typing)
        self.assertGreaterEqual(typing["typing_count"], 1)
        self.assertGreaterEqual(typing["message_posts"], 1)
        self.assertTrue(typing["typing_before_message"])
        self.assertEqual(typing["job_status"], "done")
        self.assertEqual(typing["keepers_left"], 0)
        self.assertEqual(typing["duplicate"]["result"], "duplicate")
        self.assertEqual(typing["duplicate"]["keepers_left"], 0)
        self.assertEqual(typing["duplicate"]["job_status"], "done")
        self.assertTrue(all(host == "discord.com" for host in typing["hosts"]))  # 全部打進假線路

    def test_test_session_is_named_by_day(self):
        """正式聊天那條會話不受影響。"""
        seen, answer = [], xl_host.EchoBrain.run
        name = xl_host.TEST_SESSION

        def spy(self, turn):
            seen.append(turn["session_id"])
            return answer(self, turn)
        with mock.patch.object(xl_host.EchoBrain, "run", spy):
            code, _ = run(["--fake", "--channel", "line"])
        self.assertEqual(code, 0)
        self.assertRegex(seen[0], r"^ob-xl-test-20\d{6}$")
        self.assertTrue(all(s.startswith("ob-xl-main") for s in seen[1:]) and seen[1:], seen)
        self.assertEqual(xl_host.TEST_SESSION, name)

    def test_typing_step_only_for_discord(self):
        code, result = run(["--fake", "--channel", "line"])
        self.assertEqual(code, 0, json.dumps(result, ensure_ascii=False))
        self.assertIsNone(step(result, "typing"))

    def test_typing_that_never_stops_is_reported(self):
        """bridge 收不了尾（例如同一個編號已經記成送出）時要抓得到：續打一直在、job 停在 xl。"""
        async def no_close(self, rid):
            return None
        with mock.patch.object(xl_channel.XlChannel, "close", no_close):
            code, result = run(["--fake"])
        self.assertEqual(code, 1)
        typing = step(result, "typing")
        self.assertFalse(typing["ok"])
        self.assertTrue(any("輸入中" in p for p in typing["problems"]), typing["problems"])

    def test_flow_checks_the_ledger(self):
        code, result = run(["--fake", "--channel", "line"])
        flow = step(result, "flow")
        self.assertTrue(flow["ok"], flow)
        self.assertTrue(flow["ledger"] and all(s == "sent" for s in flow["ledger"]))
        self.assertEqual(flow["author"], "owner")


class Helpers(unittest.TestCase):
    def test_fake_discord_message_shape(self):
        msg = xl_test_inbound.fake_discord_message("嗨", "6101")
        self.assertEqual((msg.id, msg.content, msg.author.bot, msg.attachments), (6101, "嗨", False, []))
        self.assertEqual(str(msg.channel.id), xl_test_inbound.FAKE_CHAT)


if __name__ == "__main__":
    unittest.main()

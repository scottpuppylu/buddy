import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app  # noqa: E402
import deep_dsh  # noqa: E402
import line_memory  # noqa: E402
import research  # noqa: E402


class FakeWebUI:
    """Answers ask_json / ask_text by looking at the system prompt, like a model would."""

    def __init__(self):
        self.model = "deepseek-flash"
        self.calls = []
        self.deleted = []

    async def call(self, method, path, **kwargs):
        if method == "DELETE":
            self.deleted.append(path)
            return {}
        system = kwargs["json"]["messages"][0]["content"]
        self.calls.append(system[:6])
        if system == research.SYNTH_PROMPT:
            content = "結論先行的成稿 [1]\n來源\n[1] https://a.example" * 5
        else:
            raise AssertionError(system)
        return {"choices": [{"message": {"content": content}}]}


def run(coro):
    return asyncio.run(coro)


class TriggerTests(unittest.TestCase):
    def test_commands_only(self):
        self.assertEqual(research.parse_trigger("/deep 台積電 2026 capex"), "台積電 2026 capex")
        self.assertEqual(research.parse_trigger("/深查 電動車補助"), "電動車補助")
        self.assertEqual(research.parse_trigger("/deep"), "")

    def test_ordinary_messages_do_not_trigger(self):
        for text in ("你好", "/model", "深入研究", "我昨天深入研究了一下", "/deeper x", None,
                     "幫我深查台灣電價怎麼算", "可以幫我好好研究一下電價嗎",  # 她先問一次、他按了才開始（test_oneentry DeepButton）
                     "深查一下他到底在想什麼啦哈哈", "深入研究所的生活好累喔", "深度研究這件事真的很花時間"):  # 以前這三句都直接開跑
            self.assertIsNone(research.parse_trigger(text), text)


class AppIntegrationTests(unittest.TestCase):

    def test_empty_question_returns_usage(self):
        self.assertIn("/deep", run(app.answer_research(FakeWebUI(), "m", "", None)))


class SwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import tempfile
        handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        handle.close()
        self.path = handle.name
        os.environ["DB_PATH"] = self.path
        self.db = app.open_db()
        self.channel = app.Channel("line", "secret", "token", "owner-1", "pairing-1234567890")

    def tearDown(self):
        self.db.close()
        os.unlink(self.path)

    def job(self, prompt):
        return {"sender": "owner-1", "event_id": "e-" + prompt, "prompt": prompt, "reply": None,
                "received_at": 0, "sent_at": 0}

    def test_parse_switch(self):
        for text, want in (("/deep on", "on"), ("/deep off", "off"), ("/深查 開", "on"), ("/深查 關閉", "off"),
                           ("/DEEP ON", "on"), ("/deep online", None), ("深入研究 on", None)):
            self.assertEqual(research.parse_switch(text), want, text)
        self.assertIsNone(research.parse_trigger("/deep on"))
        self.assertIsNone(research.parse_trigger("/deep off"))

    def test_default_off_and_persisted_toggle(self):
        self.assertFalse(app.research_is_enabled(self.db, "line", "owner-1"))
        app.set_research(self.db, "line", "owner-1", "on")
        self.assertTrue(app.research_is_enabled(self.db, "line", "owner-1"))
        app.set_research(self.db, "line", "owner-1", "off")
        self.assertFalse(app.research_is_enabled(self.db, "line", "owner-1"))

    async def test_switch_commands_via_process(self):
        reply = await app.process(self.db, None, None, None, self.channel, self.job("/deep on"), "t")
        self.assertIn("已開啟", reply)
        self.assertTrue(app.research_is_enabled(self.db, "line", "owner-1"))
        reply = await app.process(self.db, None, None, None, self.channel, self.job("/deep off"), "t")
        self.assertIn("已關閉", reply)
        self.assertFalse(app.research_is_enabled(self.db, "line", "owner-1"))

    def test_messages_mention_token_cost_and_state(self):
        self.assertIn("token", research.disabled_notice())
        self.assertIn("關閉", research.usage(False))
        self.assertIn("開啟", research.usage(True))


if __name__ == "__main__":
    unittest.main()

import asyncio
import unittest

import line_memory
import xl_quick
import xl_base


class Recorder:
    def __init__(self):
        self.bodies = []

    async def call(self, method, path, **kwargs):
        self.bodies.append(kwargs.get("json"))
        return {"choices": [{"message": {"content": '{"memories": []}'}}]}


class AskJsonTests(unittest.TestCase):
    def test_request_has_no_empty_tools_field(self):
        # Claude and some DeepSeek routes reject `tools: []` with HTTP 400.
        rec = Recorder()
        result = asyncio.run(xl_quick.ask_json(rec, "claude-haiku-5-5", "sys", {"a": 1}, 100))
        self.assertEqual(result, {"memories": []})
        self.assertNotIn("tools", rec.bodies[0])


class ReviewModelTests(unittest.TestCase):
    def test_review_uses_the_model_it_is_given(self):
        seen = []

        async def fake_extract(_self, model, recent):
            seen.append(model)

        original = xl_base.line_memory.extract_recent
        xl_base.line_memory.extract_recent = fake_extract
        try:
            ui = xl_base.Host(None, model="deepseek-flash")
            asyncio.run(ui._review_memory("claude-haiku-5-5", []))
        finally:
            xl_base.line_memory.extract_recent = original
        self.assertEqual(seen, ["claude-haiku-5-5"])  # 呼叫端（app.after_step）給的就是她現在的模型


if __name__ == "__main__":
    unittest.main()

"""夜間 contradict 配額、0% 快取全面改 off、DSH 安全工具參數稽核。"""
from __future__ import annotations

import asyncio
import datetime
import json
import sqlite3
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from tests import test_dsh_service  # noqa: F401
else:
    import test_dsh_service  # noqa: F401
import dsh_service
import line_context
import line_memcheck
import line_nightly
import line_reachout
import line_usage


class ContradictStepCapTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(line_nightly.SCHEMA)

    def tearDown(self):
        self.db.close()

    def test_scan_contradictions_stops_at_step_cap_and_saves_cursor(self):
        memories = [{"id": f"m{i}", "content": f"記憶內容第 {i} 條"} for i in range(1, 21)]
        seen_calls = []

        class FakeWebUI:
            async def call(self, method, path, **kwargs):
                seen_calls.append(kwargs.get("json"))
                return {
                    "choices": [{"message": {"content": '{"pairs": []}'}}],
                    "usage": {"prompt_tokens": 25000, "completion_tokens": 5000},
                }

        saved_pct = line_memcheck.number("contradict_token_pct")
        try:
            line_memcheck.set_number("contradict_token_pct", 45)
            # 每晚 100,000 tokens，45% 單步配額＝45,000；第 1 輪用 30,000、第 2 輪後達 60,000 >= 45,000 即應停下
            with line_usage.night_budget(30, 100000, window_open=True, label="line") as meter:
                with line_usage.night_step("contradictions"):
                    asyncio.run(
                        line_nightly.scan_contradictions(
                            line_usage.metered(FakeWebUI()), memories, limit=4, db=self.db, max_calls=10
                        )
                    )
            self.assertEqual(len(seen_calls), 2)
            self.assertEqual(meter.tokens, 60000)
            self.assertEqual(meter.blocked(), None)  # 還剩 40,000 給後續步驟
            events = dict(meter.events)
            self.assertEqual(events.get("contradictions"), "step_cap")
            cursor = line_nightly._contradict_cursor(self.db)
            self.assertEqual(cursor, 2)
        finally:
            line_memcheck.set_number("contradict_token_pct", saved_pct)

    def test_step_cap_label_exists(self):
        view = line_nightly._budget_view({"calls": 2, "limit_calls": 30, "tokens": 60000, "limit_tokens": 150000,
                                         "estimated": 0, "window": "open", "skipped": {"contradictions": "step_cap"}})
        self.assertIn("矛盾掃描（單步配額（留給後段））", view["skipped"])


class ZeroHitCacheOffTests(unittest.TestCase):
    class FakeWeb:
        model = "buddy_haiku_effort"

        def __init__(self, context=None):
            self.context = context
            self.posts = []

        async def reasoning_options(self, model):
            import xl_base as webui_mod
            return webui_mod.ReasoningOptions(levels=("low", "medium", "high"), request_model="buddy_haiku_effort",
                                              native_model=model)

        def persona_text(self):
            return "你是小星。"

        async def call(self, method, path, **kwargs):
            if method == "GET" and path.startswith("/api/v1/chats/"):
                return {"chat": {"history": {"messages": {}, "currentId": None}}}
            self.posts.append((path, kwargs.get("json")))
            if "你住在他電腦桌面上的桌寵裡" in str(kwargs.get("json")):
                return {"choices": [{"message": {"content": "碎：在看螢幕發呆\n夢：不要把咖啡打翻"}}]}
            return {"choices": [{"message": {"content": "剛看到你開機過來晃一下。"}}]}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ctx = line_context.LineContext(str(Path(self.tmp.name) / "ctx.sqlite3"))
        self.db = sqlite3.connect(":memory:")
        line_reachout.init(self.db)
        self.now = datetime.datetime(2026, 12, 9, 15, 0, 0)
        self.route = {"request_model": "buddy_haiku_effort",
                      "reasoning_params": {"custom_params": {"buddy_native_model": "claude-haiku-5-5"}}}

    def tearDown(self):
        self.db.close()
        self.ctx.db.close()
        self.tmp.cleanup()


class DshAuditToolArgsTests(unittest.TestCase):
    def _note(self, etype, data):
        return types.SimpleNamespace(payload={"event": {"type": etype, "data": data}})

    def test_tool_arg_summary_extracts_safe_metadata_only(self):
        n1 = self._note("tool.start", {
            "toolName": "bash",
            "arguments": json.dumps({
                "command": "git status --short C:/Users/someone/diary.txt sk-1234567890abcdefghij12345",
                "cwd": r"D:\Buddy\runtime\secrets\secret.sqlite3",
                "url": "https://user:pass@Example.COM/private/path?token=sk-1234567890abcdefghij12345",
                "action": "read_only",
                "secret_body": "絕不能出現的內文",
            }),
        })
        info = dsh_service.tool_arg_summary(n1)
        self.assertIsNotNone(info)
        self.assertEqual(info["tool"], "bash")
        self.assertEqual(info["cmd"], "git")
        self.assertEqual(info["subcmd"], "status")
        self.assertEqual(info["host"], "example.com")
        self.assertEqual(info["action"], "read_only")
        self.assertEqual(info["keys"], ["action", "command", "cwd", "secret_body", "url"])

        raw_json = json.dumps(info, ensure_ascii=False)
        for leak in ("someone", "diary", "sk-12345", "secret.sqlite3", "user:pass", "絕不能出現的內文"):
            self.assertNotIn(leak, raw_json)

        n2 = self._note("tool.start", {
            "toolName": "read_file",
            "input": {"file_path": r"D:\Buddy\runtime\user-card.MD"},
        })
        info2 = dsh_service.tool_arg_summary(n2)
        self.assertEqual(info2["tool"], "read_file")
        self.assertEqual(info2["ext"], ".md")
        self.assertTrue(info2["is_abs"])
        self.assertNotIn("user-card", json.dumps(info2, ensure_ascii=False))

    def test_task_guard_caps_tool_args_at_50(self):
        guard = dsh_service.TaskGuard(lambda: None, max_tools=200)
        with guard:
            for i in range(65):
                guard.observe(self._note("tool.start", {"toolName": "bash", "args": {"command": f"echo {i}"}}))
        self.assertEqual(guard.tool_calls, 65)
        self.assertEqual(len(guard.tool_args), dsh_service.MAX_AUDIT_TOOL_ARGS)


if __name__ == "__main__":
    unittest.main()

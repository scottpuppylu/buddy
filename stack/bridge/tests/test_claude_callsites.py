"""即時的輔助呼叫（每輪聊完整理「她說過的話」）用她現在的模型（ob_brain），盡量不想；DeepSeek 只在失敗時接手。
舊引擎（交辦的長工作）也照她的大腦，沒有 Claude 金鑰或起不來時退回 deepseek-flash，/health 看得到。"""
import asyncio
import json
import os
import sqlite3
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_inner  # noqa: E402
import line_memory  # noqa: E402
import ob_brain  # noqa: E402
import xl_quick
import line_spend  # noqa: E402
import line_usage  # noqa: E402
import xl_mind  # noqa: E402

QUICK = ("inner",)


def picked(model, effort="high"):
    return mock.patch.object(ob_brain, "effective", lambda base=None: (model, effort))


def _db():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return db


def _status(code, text="error"):
    request = httpx.Request("POST", "http://x/api/chat/completions")
    response = httpx.Response(code, text=text, request=request)
    return httpx.HTTPStatusError(f"HTTP {code}", request=request, response=response)


def _reply(text="好", usage=None):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 2}}


class Ctx:
    def __init__(self, db=None):
        self.db = db
        self.rows = []

    def record_usage(self, model, usage, now=None, purpose=""):
        self.rows.append((model, purpose))


class Web:
    """假 webui：照 plan 回（例外就丟），記下每次送的 body。"""

    def __init__(self, plan=(), db=None, own=False):
        self.plan = list(plan)
        self.bodies = []
        self.context = Ctx(db)
        if own:
            self.own_model = True

    async def call(self, method, path, **kwargs):
        self.bodies.append(kwargs["json"])
        step = self.plan.pop(0) if self.plan else _reply()
        if isinstance(step, BaseException):
            raise step
        return step


def run(coro):
    return asyncio.run(coro)


class ThinkingOffTests(unittest.TestCase):
    def test_least_thinking_per_model(self):
        """能關的關掉；Sonnet 5.6、Opus 5.5／5.6 關不掉（送 disabled 會 400），改送最低的程度。"""
        for model in ("claude-haiku-5-5", "deepseek-flash"):
            self.assertEqual(xl_quick.least_thinking(model), {"custom_params": {"thinking": {"type": "disabled"}}})
        for model in ("claude-sonnet-5-6", "claude-opus-5-6", "claude-opus-5-5"):
            self.assertEqual(xl_quick.least_thinking(model), {"reasoning_effort": "low"})


class AskQuickTests(unittest.TestCase):
    def test_default_is_claude_haiku_with_thinking_off(self):
        for task in QUICK:
            web = Web(db=_db())
            choice = run(xl_quick.ask_quick(web, task, [{"role": "user", "content": "x"}], 20))
            self.assertEqual(choice["message"]["content"], "好")
            body = web.bodies[0]
            self.assertEqual(body["model"], "claude-haiku-5-5", task)
            self.assertEqual(body["params"]["custom_params"]["thinking"], {"type": "disabled"})
            self.assertEqual(body["max_tokens"], 20)
            self.assertFalse(body["stream"])
            self.assertNotIn("tools", body)

    def test_looking_back_after_a_talk_may_think(self):
        """聊完回頭看那一次要她好好想（關掉思考時錯得明顯比較多）；別的短呼叫照舊不想。"""
        web = Web([_status(529, "overloaded_error"), _reply("好")], db=_db())
        run(xl_quick.ask_quick(web, "inner", [], 6000, timeout=90, think=xl_quick.full_thinking))
        haiku, backup = [b["params"] for b in web.bodies]
        self.assertIn(haiku["reasoning_effort"], xl_quick.EFFORTS)
        self.assertEqual(backup["custom_params"]["thinking"], {"type": "enabled"})
        seen = {}

        async def ask(owner, task, messages, room, **kw):
            seen.update(kw, room=room)
            return {"message": {"content": '{"rows": []}'}}
        db = sqlite3.connect(":memory:")
        with mock.patch.object(xl_quick, "ask_quick", ask), mock.patch.object(xl_mind, "_is_standby", lambda *_: False), \
                mock.patch.object(line_spend, "stopped", lambda *_a, **_k: False):
            run(xl_mind.extract_after_turn(db, web, "o", "早", "早呀"))
        db.close()
        self.assertIs(seen["think"], xl_quick.full_thinking)
        self.assertGreaterEqual(seen["timeout"], 60)

    def test_follows_the_model_he_picked(self):
        web = Web(db=_db())
        for model in ob_brain.MODELS:
            with picked(model):
                run(xl_quick.ask_quick(web, "inner", [], 20))
        self.assertEqual([b["model"] for b in web.bodies], list(ob_brain.MODELS))

    def test_failure_falls_back_to_deepseek_and_is_logged(self):
        db = _db()
        web = Web([_status(529, "overloaded_error"), _reply("備案")], db=db)
        with self.assertLogs(xl_quick.LOG, "WARNING") as log:
            choice = run(xl_quick.ask_quick(web, "inner", [], 20, purpose="inner"))
        self.assertIn("server", log.output[0])
        self.assertEqual(choice["message"]["content"], "備案")
        self.assertEqual([b["model"] for b in web.bodies], ["claude-haiku-5-5", "deepseek-flash"])
        self.assertEqual(web.bodies[1]["params"]["custom_params"]["thinking"], {"type": "disabled"})
        # 用量記真的用到的那個模型
        self.assertEqual(web.context.rows, [("deepseek-flash", "inner")])

    def test_empty_reply_is_a_failure_too(self):
        web = Web([{"error": {"message": "boom"}}, _reply("ok")], db=_db())
        choice = run(xl_quick.ask_quick(web, "inner", [], 20))
        self.assertEqual(choice["message"]["content"], "ok")
        self.assertEqual([b["model"] for b in web.bodies], ["claude-haiku-5-5", "deepseek-flash"])

    def test_backup_failure_raises(self):
        db = _db()
        web = Web([_status(529), _status(500)], db=db)
        with self.assertRaises(httpx.HTTPStatusError):
            run(xl_quick.ask_quick(web, "inner", [], 10))
        self.assertEqual(len(web.bodies), 2)

    def test_no_time_left_means_no_retry(self):
        """主要模型把時間用完了（逾時）就不再換備案：呼叫端的時限（例如 10 秒）不會被拖長。"""
        web = Web([httpx.ReadTimeout("slow")], db=_db())
        with mock.patch.object(xl_quick, "_clock", side_effect=[0.0, 9.9]):
            with self.assertRaises(httpx.ReadTimeout):
                run(xl_quick.ask_quick(web, "inner", [], 20, timeout=10))
        self.assertEqual(len(web.bodies), 1)

    def test_own_model_untouched(self):
        """自己指定模型的（own_model）不看她的大腦選哪個、不換備案。"""
        web = Web([_status(529)], db=_db(), own=True)
        with picked("deepseek-flash"), self.assertRaises(httpx.HTTPStatusError):
            run(xl_quick.ask_quick(web, "inner", [], 500))
        self.assertEqual(len(web.bodies), 1)

    def test_usage_tagging(self):
        """purpose 有給：自己記用量（真的用的模型）；沒給：交給外層 line_usage.tagged，這裡只標 task。"""
        web = Web(db=_db())
        run(xl_quick.ask_quick(web, "inner", [], 120, purpose="inner"))
        self.assertEqual(web.context.rows, [("claude-haiku-5-5", "inner")])
        seen = []

        class Tagged(Web):
            async def call(self, method, path, **kwargs):
                seen.append((line_usage.current(), line_usage.current_task()))
                return await super().call(method, path, **kwargs)
        tagged = Tagged(db=_db())

        @line_usage.tagged("tone")
        async def go():
            return await xl_quick.ask_quick(tagged, "inner", [], 160)
        run(go())
        self.assertEqual(seen, [("tone", "inner")])
        self.assertEqual(tagged.context.rows, [])


class CallsiteTests(unittest.TestCase):
    def test_ask_flash_goes_to_claude_and_records_used_model(self):
        web = Web([_status(503), _reply('{"computer": true}')], db=_db())
        text = run(line_inner.ask_flash(web, [{"role": "user", "content": "x"}], max_tokens=20, timeout=10,
                                        purpose="inner"))
        self.assertEqual(text, '{"computer": true}')
        self.assertEqual([b["model"] for b in web.bodies], ["claude-haiku-5-5", "deepseek-flash"])
        self.assertEqual(web.context.rows, [("deepseek-flash", "inner")])

    def test_inner_update_uses_her_model(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        reply = json.dumps({"self": [{"kind": "like", "text": "小星喜歡貓", "replaces": None}]}, ensure_ascii=False)
        web = Web([_reply(reply)], db=_db())
        with picked("claude-sonnet-5-6"):
            run(line_inner.update(db, web, "u", "你喜歡貓嗎", "喜歡啊我超愛貓。", want_mood=False, want_self=True))
        self.assertEqual(web.bodies[0]["model"], "claude-sonnet-5-6")
        self.assertEqual(web.context.rows, [("claude-sonnet-5-6", "self")])

    def test_consolidate_budget_uses_shared_deepseek_set(self):
        import line_consolidate
        web = types.SimpleNamespace(db=_db())
        with mock.patch.object(xl_quick, "DEEPSEEK_JSON", {"x-no-think"}),                 mock.patch.object(xl_quick, "housekeeping_model", return_value="x-no-think"):
            self.assertEqual(line_consolidate.answer_budget(web, 900, "extract"), 900)
        self.assertEqual(line_consolidate.answer_budget(web, 900, "extract"), 4000)  # 預設 Haiku 會想


class PanelTextTests(unittest.TestCase):
    def test_lock_text_gone_and_selector_back(self):
        import line_control_page
        import line_web_panel
        app_text = (BRIDGE / "app.py").read_text(encoding="utf-8")
        for module_text in (app_text, Path(line_control_page.__file__).read_text(encoding="utf-8"),
                            Path(line_web_panel.__file__).read_text(encoding="utf-8")):
            self.assertNotIn("DSH 一律用 DeepSeek Flash", module_text)
        self.assertIn("brainBox()", line_control_page.PAGE)

    def test_panel_model_reaches_hook(self):
        import line_web_panel
        calls = []

        async def set_brain(op, choice):
            calls.append((op, choice))
            return "ok"
        db = sqlite3.connect(":memory:")
        out = run(line_web_panel.act(db, None, "u", {"op": "brain_model", "value": "claude-sonnet-5-6"},
                                     {"set_brain": set_brain}))
        self.assertEqual(out, "ok")
        self.assertEqual(calls, [("model", "claude-sonnet-5-6")])


if __name__ == "__main__":
    os.environ.setdefault("LINE_SEMANTIC", "0")
    unittest.main()

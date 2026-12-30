"""背景整理（cheap=True）一律用她現在的模型（ob_brain）；呼叫失敗才換備案；
月花費上限擋下不換備案；錯誤分類表和 dsh_service 一致。"""
import asyncio
import re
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

import line_memory  # noqa: E402
import ob_brain  # noqa: E402
import xl_quick
import line_spend  # noqa: E402
import line_usage  # noqa: E402

OK = {"choices": [{"message": {"content": '{"memories": []}'}, "finish_reason": "stop"}]}


def _db():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return db


def _status(code, text="error"):
    request = httpx.Request("POST", "http://x/api/chat/completions")
    response = httpx.Response(code, text=text, request=request)
    return httpx.HTTPStatusError(f"HTTP {code}", request=request, response=response)


class Fake:
    """假 webui：照 plan 每次回一個結果（例外就丟出去），記下每次送的模型。"""

    def __init__(self, plan, db=None, own=False):
        self.plan = list(plan)
        self.models = []
        self.db = db
        if own:
            self.own_model = True

    async def call(self, method, path, **kwargs):
        self.models.append(kwargs["json"]["model"])
        step = self.plan.pop(0) if self.plan else OK
        if isinstance(step, BaseException):
            raise step
        return step


def ask(web, cheap=True, model="buddy_haiku_effort"):
    return asyncio.run(xl_quick.ask_json(web, model, "sys", {"a": 1}, 100, cheap=cheap,
                                            need={"memories": list}))


def picked(model, effort="high"):
    return mock.patch.object(ob_brain, "effective", lambda base=None: (model, effort))


HAIKU, SONNET, DEEPSEEK = "claude-haiku-5-5", "claude-sonnet-5-6", "deepseek-flash"


class HerModelTests(unittest.TestCase):
    def sent(self, call):
        seen = []

        class Rec(Fake):
            async def call(self, method, path, **kwargs):
                seen.append(kwargs["json"])
                return OK
        call(Rec([]))
        return seen[0]

    def test_every_model_he_can_pick_is_used(self):
        for model in ob_brain.MODELS:
            with picked(model):
                web = Fake([])
                ask(web)
                ask_task(web, "episodes")  # 小卡以前自己用 Sonnet
                self.assertEqual(web.models, [model, model])

    def test_her_thinking_level_goes_along(self):
        """Claude 照他選的程度想，而且留夠想的字數；DeepSeek 開著思考回不出 JSON，一律關。"""
        for model, effort in ((HAIKU, "low"), (SONNET, "medium")):
            with picked(model, effort):
                body = self.sent(ask)
            self.assertEqual((body["params"], body["max_tokens"]), ({"reasoning_effort": effort}, xl_quick.THINK_FLOOR))
            self.assertNotIn("response_format", body)
        with picked(DEEPSEEK, "max"):
            body = self.sent(ask)
        self.assertEqual(body["params"], {"custom_params": {"thinking": {"type": "disabled"}}})
        self.assertEqual((body["response_format"], body["max_tokens"]), ({"type": "json_object"}, 100))

    def test_effort_reaches_the_api(self):
        with picked(SONNET, "medium"):
            body = self.sent(ask)
        out = xl_quick.anthropic_payload(body, SONNET)
        self.assertEqual(out["output_config"], {"effort": "medium"})
        self.assertNotIn("disabled", str(out.get("thinking")))

    def test_short_calls_think_as_little_as_the_model_allows(self):
        for model, off in ((HAIKU, True), (DEEPSEEK, True), (SONNET, False)):
            with picked(model):
                body = self.sent(lambda web: asyncio.run(xl_quick.ask_quick(web, "inner", [{"role": "user", "content": "x"}], 200)))
            self.assertEqual(body["model"], model)
            self.assertEqual("disabled" in str(body["params"]), off, model)  # Sonnet 5.6 關不掉：送 low、多留字數
            self.assertEqual(body["max_tokens"], 200 if off else xl_quick.THINK_FLOOR)

    def test_not_cheap_keeps_the_model_given(self):
        web = Fake([])
        asyncio.run(xl_quick.ask_json(web, "claude-opus-5-6", "sys", {}, 100, task="episodes"))
        self.assertEqual(web.models, ["claude-opus-5-6"])

    def test_answer_budget_follows_her_model(self):
        import line_consolidate
        web = types.SimpleNamespace()
        for model, need, want in ((HAIKU, 900, xl_quick.THINK_FLOOR), (SONNET, 3000, 6000), (DEEPSEEK, 900, 900)):
            with picked(model):
                self.assertEqual(line_consolidate.answer_budget(web, need), want)


class FallbackTests(unittest.TestCase):
    def check_falls_back(self, error, kind):
        web = Fake([error])
        with line_usage.purpose("memory"), self.assertLogs(xl_quick.LOG, "WARNING") as log:
            self.assertEqual(ask(web), {"memories": []})
        self.assertEqual(web.models, [HAIKU, xl_quick.BACKUP])
        self.assertIn(kind, log.output[0])

    def test_deepseek_falls_back_to_haiku(self):
        with picked(DEEPSEEK):
            web = Fake([_status(503)])
            ask(web)
        self.assertEqual(web.models, [DEEPSEEK, HAIKU])

    def test_quota(self):
        self.check_falls_back(_status(400, '{"error":{"message":"You have reached your specified API usage limits"}}'),
                              "quota")

    def test_rate_limit(self):
        self.check_falls_back(_status(429, "Too Many Requests"), "rate_limit")

    def test_overloaded(self):
        self.check_falls_back(_status(529, "overloaded_error"), "server")

    def test_timeout(self):
        self.check_falls_back(httpx.ReadTimeout("read timed out"), "timeout")

    def test_network(self):
        self.check_falls_back(httpx.ConnectError("connection refused"), "network")

    def test_error_body_without_choices(self):
        self.check_falls_back({"error": {"message": "credit balance is too low"}}, "billing")

    def test_backup_also_fails_raises(self):
        web = Fake([_status(500), _status(503)])
        with self.assertRaises(httpx.HTTPStatusError):
            ask(web)
        self.assertEqual(len(web.models), 2)

    def test_bad_json_is_not_a_call_failure(self):
        web = Fake([{"choices": [{"message": {"content": "not json"}, "finish_reason": "stop"}]}], db=_db())
        with self.assertRaises(ValueError):
            ask(web)
        self.assertEqual(len(web.models), 1)

    def test_not_cheap_never_falls_back(self):
        web = Fake([_status(500)], db=_db())
        with self.assertRaises(httpx.HTTPStatusError):
            ask(web, cheap=False, model="claude-opus-5-6")
        self.assertEqual(web.models, ["claude-opus-5-6"])


class SpendCapTests(unittest.TestCase):
    def test_month_cap_stops_without_switching(self):
        """Claude 到月上限：夜間上限把 Claude 那次擋下（NightSkip），不改走 DeepSeek。"""
        db = _db()
        web = line_usage.Metered(Fake([], db=db))
        with line_usage.night_budget(30, 150000) as meter:
            meter.spend_gate = lambda model: str(model).startswith("claude")
            with self.assertRaises(line_usage.NightSkip) as caught:
                ask(web)
        self.assertEqual(caught.exception.reason, "spend_cap")
        self.assertEqual(object.__getattribute__(web, "_inner").models, [])

    def test_backup_blocked_by_its_own_cap(self):
        db = _db()
        web = line_usage.Metered(Fake([_status(529, "overloaded")], db=db))
        with line_usage.night_budget(30, 150000) as meter:
            meter.spend_gate = lambda model: str(model).startswith("deepseek")
            with self.assertRaises(line_usage.NightSkip):
                ask(web)


def ask_task(web, task):
    return asyncio.run(xl_quick.ask_json(web, None, "sys", {"a": 1}, 100, cheap=True,
                                            need={"memories": list}, task=task))


class TaskNameTests(unittest.TestCase):
    def test_every_background_call_names_its_task(self):
        """每個 cheap=True 的呼叫都帶 task=，用量才看得出是哪一件；名字在 STEP_LABELS 裡有中文。"""
        missing, found = [], set()
        for path in sorted(BRIDGE.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r"ask_json\((?:[^()]|\([^()]*(?:\([^()]*\)[^()]*)*\))*\)", text):
                call = m.group(0)
                if "cheap=True" not in call:
                    continue
                task = re.search(r'task="(\w+)"', call)
                if task:
                    found.add(task.group(1))
                else:
                    missing.append(f"{path.name}:{text[:m.start()].count(chr(10)) + 1}")
        self.assertEqual(missing, [])
        self.assertLessEqual(found, set(line_spend.STEP_LABELS))
        self.assertTrue({"extract", "aliases", "rate"} <= found, found)

    def test_no_model_is_written_into_the_code(self):
        """寫死的模型名只剩：可選的目錄、備案、價目表、直連的參數表、離線評測的預設。"""
        allowed = {"ob_brain.py", "xl_quick.py", "xl_errors.py", "line_spend.py", "dsh.py", "dsh_service.py",
                   "line_evals.py", "brain_cost.py", "line_usage.py",
                   "xl_base.py",  # 認得哪些 DeepSeek 模型的表
                   "xl_trash.py"}  # 測過會照原話判斷的大腦名單：不在裡面的，丟他的東西一律按按鈕（不是拿來選模型的）
        found = {}
        for path in sorted(BRIDGE.glob("*.py")):
            names = re.findall(r"""["'](claude-[a-z]+-\d[\w-]*|deepseek-[a-z][\w-]*)["']""", path.read_text(encoding="utf-8"))
            if names and path.name not in allowed:
                found[path.name] = names
        self.assertEqual(found, {})


class ClassifySyncTests(unittest.TestCase):
    def test_same_table_as_dsh_service(self):
        """兩邊都用 xl_errors 同一份（bridge 不能 import dsh_service，所以看原始碼）。"""
        source = (Path(line_memory.__file__).parent / "dsh_service.py").read_text(encoding="utf-8")
        self.assertIn("classify_error = xl_errors.classify_error", source)
        self.assertNotIn("_ERROR_CLASSES", source)
        import xl_errors  # noqa: PLC0415
        self.assertIs(xl_quick.classify_error, xl_errors.classify_error)

    def test_samples(self):
        for text, kind in (("HTTP 429 rate limited", "rate_limit"), ("HTTP 529 overloaded", "server"),
                           ("insufficient credit", "billing"), ("", "other"), ("HTTP 401", "auth")):
            self.assertEqual(xl_quick.classify_error(text), kind)


if __name__ == "__main__":
    unittest.main()

"""沒有 Open WebUI 也能跑。

沒有 Open WebUI 時，排程宿主、xl_after 交件匣、用量、LineContext 照樣起來；
    只有真的要 Open WebUI 的那一步跳過，並留一行 log。
背景整理、即時輔助判斷、心跳、主動找你、她自己的生活的模型呼叫直接打供應商（xl_quick），不經 Open WebUI；
    line_usage 的記帳（tagged 用途、夜間 Metered 上限）照舊。
全部用 httpx.MockTransport，不連外、不用真金鑰。"""
import asyncio
import json
import os
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import line_memory  # noqa: E402
import line_usage  # noqa: E402
import schedule_host  # noqa: E402
import xl_quick  # noqa: E402

FAKE_KEYS = {"anthropic": "test-anthropic", "deepseek": "test-deepseek"}  # 假值，只在 MockTransport 裡比對


class Ctx:
    def __init__(self):
        self.rows = []
        self.db = None

    def record_usage(self, model, usage, now=None, purpose="", task=""):
        self.rows.append({"model": model, "usage": usage, "purpose": purpose, "task": task})


class Recorder:
    """假的供應商：記下每個請求，照網址回 Anthropic 或 DeepSeek 格式的回覆。"""

    def __init__(self, text="好", fail=None):
        self.requests, self.text, self.fail = [], text, set(fail or ())

    def __call__(self, request):
        body = json.loads(request.content or b"{}") if request.method == "POST" else {}
        self.requests.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
        host = request.url.host
        if host in self.fail:
            return httpx.Response(529, json={"error": {"message": "overloaded"}})
        if host == "api.anthropic.com" and request.url.path.startswith("/v1/models/"):
            return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[1], "capabilities": {
                "effort": {"supported": True, "low": {"supported": True}, "high": {"supported": True}}}})
        if host == "api.anthropic.com":
            return httpx.Response(200, json={
                "id": "msg_1", "model": body.get("model"), "stop_reason": "end_turn",
                "content": [{"type": "thinking", "thinking": "嗯"}, {"type": "text", "text": self.text}],
                "usage": {"input_tokens": 10, "output_tokens": 3, "cache_read_input_tokens": 4,
                          "cache_creation_input_tokens": 0}})
        return httpx.Response(200, json={"id": "c1", "model": body.get("model"), "choices": [
            {"index": 0, "message": {"role": "assistant", "content": self.text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}})


def direct(recorder, keys=FAKE_KEYS):
    http = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    return http, xl_quick.Direct(http, keys=keys)


class Owner:
    """像 WebUI 的宿主：有 context、掛直連客戶端；.call 被叫到就算失敗（不該再經 Open WebUI）。"""

    def __init__(self, client, model="claude-haiku-5-5"):
        self.context, self.quick_client, self.model, self.owui_calls = Ctx(), client, model, []

    async def call(self, method, path, **kwargs):
        self.owui_calls.append((method, path))
        raise AssertionError(f"Open WebUI called: {method} {path}")


def run(coro):
    return asyncio.run(coro)


class DirectRouteTests(unittest.TestCase):
    def test_claude_goes_to_anthropic_native_not_owui(self):
        rec = Recorder('{"ok": 1}')

        async def go():
            http, client = direct(rec)
            owner = Owner(client)
            result = await xl_quick.ask_json(owner, None, "系統", {"a": 1}, 300, cheap=True, task="extract")
            await http.aclose()
            return owner, result
        owner, result = run(go())
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(owner.owui_calls, [])
        sent = rec.requests[0]
        self.assertEqual(sent["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(sent["headers"]["x-api-key"], "test-anthropic")
        self.assertEqual(sent["body"]["system"], [{"type": "text", "text": "系統"}])
        self.assertEqual(sent["body"]["messages"][0]["role"], "user")
        self.assertNotIn("params", sent["body"])
        self.assertEqual(sent["body"]["output_config"], {"effort": "high"})  # 他選的思考程度跟著走

    def test_deepseek_goes_to_deepseek_with_flat_params(self):
        rec = Recorder('{"x": 2}')

        async def go():
            http, client = direct(rec)
            owner = Owner(client)
            result = await xl_quick.ask_json(owner, "deepseek-flash", "系統", {"a": 1}, 300)
            await http.aclose()
            return result
        self.assertEqual(run(go()), {"x": 2})
        sent = rec.requests[0]
        self.assertEqual(sent["url"], "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(sent["headers"]["authorization"], "Bearer test-deepseek")
        self.assertEqual(sent["body"]["thinking"], {"type": "disabled"})  # Open WebUI 以前攤平的 custom_params
        self.assertEqual(sent["body"]["response_format"], {"type": "json_object"})
        self.assertNotIn("params", sent["body"])

    def test_quick_thinking_off_and_backup_on_failure(self):
        rec = Recorder("好", fail={"api.anthropic.com"})

        async def go():
            http, client = direct(rec)
            owner = Owner(client)
            choice = await xl_quick.ask_quick(owner, "inner", [{"role": "user", "content": "嗨"}], 20,
                                              timeout=30, purpose="inner")
            await http.aclose()
            return owner, choice
        owner, choice = run(go())
        self.assertEqual(choice["message"]["content"], "好")
        self.assertEqual(rec.requests[0]["body"]["thinking"], {"type": "disabled"})
        # 529 先重送 2 次（共 3 個 Anthropic 請求），還是 529 才換 DeepSeek
        self.assertEqual([r["url"] for r in rec.requests].count("https://api.anthropic.com/v1/messages"), 3)
        self.assertIn("api.deepseek.com", rec.requests[-1]["url"])
        self.assertEqual(owner.context.rows[-1]["model"], "deepseek-flash")

    def test_missing_key_is_http_error_so_backup_still_works(self):
        rec = Recorder('{"y": 3}')

        async def go():
            http, client = direct(rec, keys={"anthropic": "", "deepseek": "test-deepseek"})
            owner = Owner(client)
            result = await xl_quick.ask_json(owner, None, "s", {}, 50, cheap=True, task="extract")
            await http.aclose()
            return result
        self.assertEqual(run(go()), {"y": 3})
        self.assertEqual(len(rec.requests), 1)  # 沒有金鑰的那家一個請求都沒送
        self.assertIn("api.deepseek.com", rec.requests[0]["url"])

    def test_tagged_usage_recorded_with_task(self):
        """ask_text 用她現在的模型（宿主上的舊值不算數），帳上記真的用到的那個。"""
        import ob_brain
        rec = Recorder("一段話")

        async def go():
            http, client = direct(rec)
            owner = Owner(client)
            with line_usage.purpose("nightly"), mock.patch.object(ob_brain, "effective", lambda base=None: ("deepseek-flash", "high")):
                text = await xl_quick.ask_text(owner, None, "s", "u", 100)
            await http.aclose()
            return owner, text
        owner, text = run(go())
        self.assertEqual(text, "一段話")
        self.assertEqual(owner.context.rows, [{"model": "deepseek-flash", "usage": {
            "prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}, "purpose": "nightly", "task": ""}])

    def test_metered_night_budget_checks_and_charges(self):
        rec = Recorder("{}")

        async def go():
            http, client = direct(rec)
            owner = line_usage.metered(Owner(client))
            seen = []
            with mock.patch.object(line_usage, "check", side_effect=lambda m, e: seen.append(("check", m))), \
                    mock.patch.object(line_usage, "charge", side_effect=lambda u, s, r: seen.append(("charge", u))):
                await xl_quick.ask_json(owner, "claude-haiku-5-5", "s", {}, 50)
            await http.aclose()
            return seen
        seen = run(go())
        self.assertEqual(seen[0], ("check", "claude-haiku-5-5"))
        self.assertEqual(seen[1][0], "charge")
        self.assertEqual(seen[1][1]["prompt_tokens"], 14)  # 10 + 快取讀 4

    def test_night_skip_blocks_before_sending(self):
        rec = Recorder("{}")

        async def go():
            http, client = direct(rec)
            owner = line_usage.metered(Owner(client))
            with mock.patch.object(line_usage, "check", side_effect=line_usage.NightSkip("tokens")):
                with self.assertRaises(line_usage.NightSkip):
                    await xl_quick.ask_json(owner, "claude-haiku-5-5", "s", {}, 50)
            await http.aclose()
        run(go())
        self.assertEqual(rec.requests, [])

    def test_standby_owner_keeps_its_own_call(self):
        class Standby:
            own_model, context = True, None

            def __init__(self):
                self.quick_client, self.calls = None, []

            async def call(self, method, path, **kwargs):
                self.calls.append(kwargs["json"]["model"])
                return {"choices": [{"message": {"content": "{\"p\": 1}"}, "finish_reason": "stop"}]}
        owner = Standby()
        rec = Recorder()

        async def go():
            http, client = direct(rec)
            owner.quick_client = client
            result = await xl_quick.ask_json(owner, "otherai-x", "s", {}, 50, cheap=True)
            await http.aclose()
            return result
        self.assertEqual(run(go()), {"p": 1})
        self.assertEqual(rec.requests, [])
        self.assertEqual(len(owner.calls), 1)

    def test_pipe_body_unwraps_native_model_and_cache(self):
        rec = Recorder("嗨")

        async def go():
            http, client = direct(rec)
            owner = Owner(client)
            body = {"model": "buddy_haiku_effort", "stream": False, "max_tokens": 50,
                    "messages": [{"role": "system", "content": "人設"}, {"role": "user", "content": "嗨"}],
                    "params": {"reasoning_effort": "low",
                               "custom_params": {"buddy_native_model": "claude-sonnet-5-5", "buddy_cache_ttl": "5m"}}}
            reply = await xl_quick.complete(owner, body, timeout=10)
            await http.aclose()
            return reply
        reply = run(go())
        sent = rec.requests[0]["body"]
        self.assertEqual(sent["model"], "claude-sonnet-5-5")
        self.assertEqual(sent["system"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(sent["output_config"], {"effort": "low"})
        self.assertEqual(reply["choices"][0]["message"]["content"], "嗨")  # 思考區塊不給呼叫端

    def test_reasoning_options_from_anthropic_not_owui(self):
        rec = Recorder()

        async def go():
            http, client = direct(rec)
            owner = Owner(client)
            options = await xl_quick.reasoning_options(owner, "claude-haiku-5-5")
            await http.aclose()
            return owner, options
        owner, options = run(go())
        self.assertEqual(options.levels, ("low", "high"))
        self.assertEqual(options.native_model, "claude-haiku-5-5")
        self.assertEqual(owner.owui_calls, [])
        self.assertEqual(rec.requests[0]["url"], "https://api.anthropic.com/v1/models/claude-haiku-5-5")

    def test_old_functions_are_gone(self):
        for name in ("_complete", "_quick_once", "ask_quick", "ask_json", "ask_text", "housekeeping_model",
                     "HOUSEKEEPING_MODEL", "ReplyError", "json_object"):
            self.assertFalse(hasattr(line_memory, name), name)


class StoredModelIdTests(unittest.TestCase):
    """設定裡存著的模型 id（聊天、心情、評測、背景整理）直連都要認得；認不得的改用背景整理預設並留 log。"""

    def routed(self, model, **extra):
        rec = Recorder()

        async def go():
            http, client = direct(rec)
            try:
                return client.route({"model": model, **extra})
            finally:
                await http.aclose()
        return run(go())

    def test_every_id_the_settings_page_can_store_is_kept(self):
        import ob_brain
        ids = {*ob_brain.MODELS, xl_quick.BACKUP,
               "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5-6",
               "deepseek-flash", "deepseek-v4-pro"}
        for model in sorted(ids):
            with self.subTest(model):
                provider = "anthropic" if model.startswith("claude-") else "deepseek"
                self.assertEqual(self.routed(model), (provider, model))

    def test_open_webui_prefixed_ids_keep_the_chosen_model(self):
        """Open WebUI 接 Anthropic 時 id 前面會多一段（line_spend 的價錢表也認這種）：選 Sonnet 不能變成 Haiku。"""
        self.assertEqual(self.routed("anthropic.claude-sonnet-5-5"), ("anthropic", "claude-sonnet-5-5"))
        self.assertEqual(self.routed("deepseek.deepseek-flash"), ("deepseek", "deepseek-flash"))

    def test_pipe_id_is_haiku_or_its_native_model(self):
        self.assertEqual(self.routed(xl_quick.EFFORT_PIPE), ("anthropic", "claude-haiku-5-5"))
        self.assertEqual(self.routed(xl_quick.EFFORT_PIPE, buddy_native_model="claude-sonnet-5-5"),
                         ("anthropic", "claude-sonnet-5-5"))

    def test_unknown_id_falls_back(self):
        with self.assertLogs("buddy.xl-quick", "WARNING"):
            self.assertEqual(self.routed("gpt-oss-99"), ("anthropic", "claude-haiku-5-5"))

    def test_night_budget_checks_the_model_really_used(self):
        rec, seen = Recorder(), []

        async def go():
            http, client = direct(rec)
            owner = line_usage.metered(Owner(client))
            with mock.patch.object(line_usage, "check", lambda model=None, estimate=0: seen.append(model)):
                await xl_quick.complete(owner, {"model": "gpt-oss-99", "messages": [{"role": "user", "content": "x"}]})
            await http.aclose()
        with self.assertLogs("buddy.xl-quick", "WARNING"):
            run(go())
        self.assertEqual(seen, ["claude-haiku-5-5"])


class OfflineHostTests(unittest.TestCase):
    """沒有 Open WebUI 也起得來；要 Open WebUI 的那一步跳過、留 log。"""

    def test_schedule_host_starts_without_webui(self):
        import last_heard
        import line_evals
        import line_ownlife
        import social_feed
        import xl_base
        # schedule_host.start 會打開模組旗標、設定 last_heard（同 test_g3a1_schedule_host）：測完還原，
        # 否則後面的測試（例如 test_robust 的排程 tick）會真的跑每週評測／她的生活而卡住。
        for mod in (line_evals, line_ownlife, social_feed):
            patcher = mock.patch.object(mod, "ENABLED", mod.ENABLED)
            patcher.start()
            self.addCleanup(patcher.stop)
        saved = (last_heard.ARCHIVE, last_heard.OWNER, last_heard.BRIDGE)
        self.addCleanup(lambda: last_heard.configure(*saved))
        app = SimpleNamespace(state=SimpleNamespace())
        db = sqlite3.connect(":memory:")

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(Recorder())) as http:
                return schedule_host.start(app, db, http, {"line": None}, None, None, hold=None,
                                           discord=lambda: None, run=False)
        tasks = run(go())
        self.assertEqual(tasks, [])  # run=False 不起 task，但排程宿主要建好
        self.assertIsInstance(app.state.scheduler.webui, xl_base.Host)

    def test_offline_call_skips_owui_paths_with_log(self):
        import xl_base

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(Recorder())) as http:
                host = xl_base.Host(http)
                with self.assertLogs("buddy.xl-base", "INFO") as logs:
                    with self.assertRaises(httpx.TransportError):
                        await host.call("GET", "/api/v1/chats/abc")
                return logs.output
        output = run(go())
        self.assertTrue(any("Open WebUI is retired" in line and "/api/v1/chats" in line for line in output))

    def test_offline_completions_use_direct_client(self):
        import xl_base
        rec = Recorder("好")

        async def go():
            http, client = direct(rec)
            host = xl_base.Host(http, context=Ctx(), quick=client)
            reply = await host.call("POST", "/api/chat/completions",
                                    json={"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "x"}],
                                          "max_tokens": 5})
            await http.aclose()
            return reply
        self.assertEqual(run(go())["choices"][0]["message"]["content"], "好")

    def test_offline_without_direct_client_fails_fast_not_loop(self):
        import xl_base

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(Recorder())) as http:
                host = xl_base.Host(http)
                with self.assertRaises(httpx.HTTPError):
                    await xl_quick.ask_text(host, "claude-haiku-5-5", "s", "u", 5)
        run(go())


from sched_flags import setUpModule, tearDownModule  # noqa: E402,F401  # 排程模組開關跑完還原


if __name__ == "__main__":
    unittest.main()

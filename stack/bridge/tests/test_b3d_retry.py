"""模型呼叫的重試和錯誤分類（xl_errors；dsh_service、xl_quick、xl_guard 共用）。

529 兩次再成功 → 不換 DeepSeek；訊息裡有「500」但狀態是 200 → 不誤判；提示太長 → 截短重送。
全部是假回應（httpx.MockTransport／假 Dsh），不連外、不花她的額度。
"""
import asyncio
import json
import unittest

import httpx

import xl_errors as E
import xl_guard
import xl_quick

FAKE_KEYS = {"anthropic": "test-anthropic", "deepseek": "test-deepseek"}  # 假值


def run(coro):
    return asyncio.run(coro)


class Classify(unittest.TestCase):
    def test_status_and_type_first(self):
        self.assertEqual(E.classify_error({"type": "overloaded_error", "message": "Overloaded"}), "server")
        self.assertEqual(E.classify_error({"code": 529, "message": "x"}), "server")
        self.assertEqual(E.classify_error("anything", status=429), "rate_limit")
        body = json.dumps({"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}})
        self.assertEqual(E.classify_error(body), "rate_limit")
        self.assertEqual(E.classify_error("Error code: 529 - overloaded"), "server")
        self.assertEqual(E.classify_error("HTTP 401"), "auth")

    def test_number_in_message_not_misread(self):
        # 狀態 200、內容剛好有 500 → 不是伺服器錯
        self.assertEqual(E.classify_error("模型回覆：這台 500 元，HTTP 500 是另一件事", status=200), "other")
        # 沒有狀態碼時，句子裡隨便出現的數字也不算
        for text in ("上游說超過 500 個字", "我們 429 號房見", "第 503 頁有寫"):
            self.assertEqual(E.classify_error(text), "other", text)

    def test_prompt_too_long(self):
        err = {"type": "invalid_request_error", "message": "prompt is too long: 215000 tokens > 200000 maximum"}
        self.assertEqual(E.classify_error(err), "too_long")
        self.assertAlmostEqual(E.shrink_ratio(err), 200000 / 215000 * 0.9, places=3)
        self.assertEqual(E.classify_error({"type": "invalid_request_error", "message": "messages: field required"}),
                         "invalid")

    def test_backoff_rules(self):
        self.assertEqual(E.backoff(0, rand=lambda: 0), 0.5)
        self.assertEqual(E.backoff(5, rand=lambda: 0), 8.0)          # 上限 8 秒
        self.assertEqual(E.backoff(1, rand=lambda: 1), 0.75)         # 抖動 0.75～1
        self.assertEqual(E.backoff(0, after=3), 3.0)                 # 照 retry-after
        self.assertEqual(E.retry_after(headers={"retry-after": "2"}), 2.0)
        self.assertIsNone(E.retry_after(headers={"retry-after": "120"}))  # 超過 60 秒不照（同 SDK）
        self.assertEqual(E.retry_after(headers={"retry-after-ms": "1500"}), 1.5)

    def test_one_copy(self):
        from tests import test_dsh_service  # noqa: F401,PLC0415  # deepseek_harness 替身（bridge 的 venv 沒有這個套件）
        import dsh_service  # noqa: PLC0415
        self.assertIs(xl_quick.classify_error, E.classify_error)
        self.assertIs(dsh_service.classify_error, E.classify_error)


class WrappedReason(unittest.TestCase):
    """PI_AI_ERROR 是 DSH 包的一層，要看裡面的原因；真的沒原因才當伺服器錯。"""

    def test_wrapped_error_follows_its_reason(self):
        for message, want in (("401 invalid x-api-key", "auth"),
                              ("Your credit balance is too low to access the Anthropic API", "billing"),
                              ("You have reached your specified API usage limits", "quota"),
                              ("429 Too many requests", "rate_limit"), ("Connection error.", "network"),
                              ("Request timed out.", "timeout"), ("529 overloaded_error", "server"),
                              ("prompt is too long: 215000 tokens > 200000 maximum", "too_long"),
                              ('400 {"type":"error","error":{"type":"invalid_request_error","message":"bad field"}}',
                               "invalid")):
            with self.subTest(message):
                self.assertEqual(E.classify_error({"code": "PI_AI_ERROR", "message": message}), want)

    def test_wrapped_error_without_reason_is_server(self):
        for error in ({"code": "PI_AI_ERROR", "message": "Something went wrong"}, {"code": "PI_AI_ERROR"},
                      "PI_AI_ERROR: unknown"):
            with self.subTest(str(error)):
                self.assertEqual(E.classify_error(error), "server")

    def test_unwrapped_unknown_stays_other(self):
        self.assertEqual(E.classify_error({"code": "SOMETHING", "message": "Something went wrong"}), "other")
        self.assertEqual(E.classify_error({"message": "turn failed"}), "other")

    def test_runtime_codes(self):
        for code, want in (("AUTH", "auth"), ("QUOTA", "quota"), ("RATE_LIMIT", "rate_limit"), ("TIMEOUT", "timeout"),
                           ("TRANSPORT", "network"), ("MISSING_CREDENTIAL", "nokey"), ("INVALID_CREDENTIAL", "auth")):
            self.assertEqual(E.classify_error({"code": code, "message": "x"}), want, code)


class Provider:
    """假的 Anthropic：照劇本回狀態碼。"""

    def __init__(self, script):
        self.script, self.bodies = list(script), []

    def __call__(self, request):
        self.bodies.append(json.loads(request.content or b"{}"))
        status, extra = self.script.pop(0) if self.script else (200, {})
        if status == 200:
            return httpx.Response(200, json={"id": "m", "model": "claude-haiku-5-5", "stop_reason": "end_turn",
                                             "content": [{"type": "text", "text": "好"}],
                                             "usage": {"input_tokens": 1, "output_tokens": 1}})
        return httpx.Response(status, json={"type": "error", "error": extra}, headers=extra.get("_h", {}))


class QuickRetry(unittest.TestCase):
    def go(self, script, **kw):
        provider = Provider(script)
        slept = []

        async def body():
            http = httpx.AsyncClient(transport=httpx.MockTransport(provider))
            client = xl_quick.Direct(http, keys=FAKE_KEYS)
            try:
                return await client.send({"model": "claude-haiku-5-5", "messages": kw.get("messages") or [
                    {"role": "user", "content": "嗨"}]}, kw.get("timeout", 30), sleep=self._sleep(slept))
            finally:
                await http.aclose()
        return provider, slept, body

    @staticmethod
    def _sleep(slept):
        async def fake(seconds):
            slept.append(seconds)
        return fake

    def test_529_twice_then_ok_no_switch(self):
        provider, slept, body = self.go([(529, {"type": "overloaded_error"}), (529, {"type": "overloaded_error"})])
        model, reply = run(body())
        self.assertEqual(model, "claude-haiku-5-5")
        self.assertEqual(reply["choices"][0]["message"]["content"], "好")
        self.assertEqual(len(provider.bodies), 3)
        self.assertEqual(len(slept), 2)

    def test_429_follows_retry_after(self):
        provider, slept, body = self.go([(429, {"type": "rate_limit_error", "_h": {"retry-after": "2"}})])
        run(body())
        self.assertEqual(slept, [2.0])

    def test_gives_up_after_two_retries(self):
        provider, slept, body = self.go([(529, {"type": "overloaded_error"})] * 3)
        with self.assertRaises(httpx.HTTPStatusError):
            run(body())
        self.assertEqual(len(provider.bodies), 3)

    def test_no_retry_on_auth_or_bad_request(self):
        for status, etype in ((401, "authentication_error"), (400, "invalid_request_error")):
            provider, slept, body = self.go([(status, {"type": etype, "message": "x"})])
            with self.assertRaises(httpx.HTTPStatusError):
                run(body())
            self.assertEqual((len(provider.bodies), slept), (1, []), status)

    def test_no_wait_past_caller_deadline(self):
        provider, slept, body = self.go([(429, {"type": "rate_limit_error", "_h": {"retry-after": "30"}})],
                                        timeout=10)
        with self.assertRaises(httpx.HTTPStatusError):
            run(body())
        self.assertEqual(slept, [])  # 呼叫端只給 10 秒，不等 30 秒；交給它換備案

    def test_prompt_too_long_truncates_and_retries_once(self):
        long_text = "很長的背景。" * 2000
        provider, slept, body = self.go(
            [(400, {"type": "invalid_request_error", "message": "prompt is too long: 220000 tokens > 200000 maximum"})],
            messages=[{"role": "user", "content": long_text}])
        run(body())
        self.assertEqual(len(provider.bodies), 2)
        sent = provider.bodies[1]["messages"][0]["content"]
        sent = sent if isinstance(sent, str) else "".join(part.get("text", "") for part in sent)
        self.assertLess(len(sent), len(long_text))
        self.assertIn("中間太長", sent)


class MainBrainRetry(unittest.TestCase):
    """xl_guard.call_main：主腦 529 先等一下重送，最多 2 次；三次都失敗才回錯誤（run_turn 再換備援）。"""

    def turn(self, failures, *, tool_calls=0, kind="server", prompt="嗨", **extra):
        self.prompts, self.slept = [], []

        def brain(turn):
            self.prompts.append(turn["prompt"])
            if len(self.prompts) <= failures:
                return {"ok": False, "error": "Error code: 529 overloaded_error", "error_class": kind,
                        "tool_calls": tool_calls, **extra}
            return {"ok": True, "text": "主腦"}
        return xl_guard.call_main(brain, {"prompt": prompt, "request_id": "r1"}, sleep=self.slept.append)

    def test_529_twice_then_success_stays_on_main(self):
        self.assertEqual(self.turn(2)["text"], "主腦")
        self.assertEqual((len(self.prompts), len(self.slept)), (3, 2))

    def test_three_failures_give_up(self):
        self.assertFalse(self.turn(3)["ok"])
        self.assertEqual(len(self.prompts), 3)

    def test_retry_after_is_used(self):
        self.turn(1, retry_after=3)
        self.assertGreaterEqual(self.slept[0], 3)
        self.assertFalse(self.turn(1, retry_after=900)["ok"])  # 要等 15 分鐘：不等，交給 run_turn 換備援
        self.assertEqual(self.slept, [])

    def test_no_retry_after_tools_ran(self):
        self.assertFalse(self.turn(1, tool_calls=2)["ok"])  # 動過工具就不重送主腦（免得同一件事做兩次）
        self.assertEqual(len(self.prompts), 1)

    def test_too_long_truncated_once(self):
        self.assertEqual(self.turn(1, kind="too_long", prompt="脈絡" * 5000)["text"], "主腦")
        self.assertEqual(len(self.prompts), 2)
        self.assertLess(len(self.prompts[1]), len("脈絡" * 5000))
        self.turn(1, kind="too_long", prompt="脈絡" * 5000, long_input=True)  # 長輸入守門：交給換代重送
        self.assertEqual(len(self.prompts), 1)


if __name__ == "__main__":
    unittest.main()

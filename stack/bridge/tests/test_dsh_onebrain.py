"""dsh_service 的 profile runtime、外掛、用量、錯誤分類、/task 新欄位，
以及 dsh.py client 的新參數。

不啟動真的 DSH runtime、不打任何模型、不讀金鑰：DeepSeekHarness 一律換成 FakeHarness，
金鑰是假字串，所有狀態資料夾都在系統暫存區，測完刪掉。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
os.environ.setdefault("DSH_LINE_AUDIT_DIR", tempfile.mkdtemp(prefix="dsh-audit-"))
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

# 先裝好 deepseek_harness 替身、指到暫存設定（和 test_ops／test_robust_misc 同一做法，
# 共用同一個 HarnessError 類別，跑在同一個行程裡才不會互相蓋掉）。
import test_dsh_service  # noqa: E402,F401

import dsh_service  # noqa: E402
from dsh import Dsh, DshError, DshRotate  # noqa: E402

HarnessError = dsh_service.HarnessError
FAKE_KEY = "fake-onebrain-key-0123456789abcdef"


def note(event_type: str, data: dict | None = None, session: str = "ob-1"):
    return types.SimpleNamespace(payload={"sessionId": session, "event": {"type": event_type, "data": data or {}}},
                                 method="")


class FakeProc:
    def __init__(self) -> None:
        self.dead = False

    def poll(self):
        return 1 if self.dead else None


class FakeHarness:
    instances: list["FakeHarness"] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.closed = False
        self.started = False
        self.client = types.SimpleNamespace(_proc=FakeProc())
        self.run_calls: list[tuple[str, str]] = []
        self.resume_calls: list[str] = []
        self.notifications: list = []
        self.raise_once: BaseException | None = None
        self.events: list[dict] = []
        self.reply = "好喔"
        self.gate: threading.Event | None = None
        FakeHarness.instances.append(self)

    def start(self) -> None:
        self.started = True

    def close(self) -> None:
        self.closed = True

    def resume_session(self, session_id: str) -> None:
        self.resume_calls.append(session_id)

    def run(self, text: str, session_id: str | None = None, on_notification=None):
        self.run_calls.append((text, session_id))
        if self.gate is not None:
            self.gate.wait(5)
        for item in self.notifications:
            if on_notification:
                on_notification(item)
        if self.raise_once is not None:
            exc, self.raise_once = self.raise_once, None
            raise exc
        return types.SimpleNamespace(events=list(self.events), session_id=session_id,
                                     final_response=self.reply, finish_reason="stop")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ob-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "onebrain"
        FakeHarness.instances = []
        stack = [
            mock.patch.object(dsh_service, "DeepSeekHarness", FakeHarness),
            mock.patch.dict(dsh_service._OB_KEYS, {"anthropic": FAKE_KEY, "otherai": FAKE_KEY + "v"}, clear=True),
            mock.patch.object(dsh_service, "AUDIT_DIR", self.tmp / "audit-main"),
            mock.patch.object(dsh_service, "PERSONA", self._write("persona.md", "你是小星（測試人設）。")),
            mock.patch.object(dsh_service, "USER_CARD", self._write("user-card.md", "使用者卡（測試）")),
            mock.patch.object(dsh_service, "ADDENDUM", self._write("addendum.md", "補充（測試）")),
            mock.patch.object(dsh_service, "CHAT_ADDENDUM", self._write("chat-addendum.md", "聊天補充（測試）")),
            mock.patch.object(dsh_service, "IDLE_ADDENDUM", self._write("idle-addendum.md", "閒時（測試）")),
            # main／idle 的工作資料夾＝她的資料夾；測試一律指到暫存區
            mock.patch.object(dsh_service, "XL_WORKSPACE", self.tmp / "xl-workspace"),
            mock.patch.object(dsh_service, "windows_mcp_row", return_value=""),
            # mylog_row 會找真的 runtime\phone\line.sqlite3 和 venv python；在主樹跑時會多插一筆
            # mylog-mcp。測試一律指到暫存區裡不存在的檔，不碰真的 runtime（mylog 本身另有 test_mylog_mcp 測）。
            mock.patch.object(dsh_service, "GHREAD", Path(tempfile.gettempdir()) / "no-ghread.exe"),  # 同一個理由：工作樹裡有沒有編好的 exe 不該影響結果
            mock.patch.object(dsh_service, "shot_guard_paths", return_value=(
                self.tmp / "no-venv" / "python.exe", self.tmp / "no-xl_shot.py", self.tmp / "no-line.sqlite3")),
        ]
        for patcher in stack:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write(self, name: str, text: str) -> Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def profiles(self, data: dict | None = None) -> "dsh_service.OneBrain":
        path = self.tmp / "profiles.json"
        if data is not None:
            path.write_text(json.dumps(data), encoding="utf-8")
        ob = dsh_service.OneBrain(path, self.root)
        self.addCleanup(ob.close)
        return ob

    def second_profiles(self) -> dict:
        second_dir = self.tmp / "second-state"
        return {
            "groups": {"second": {"dir": str(second_dir)}},
            "profiles": {"second": {
                "group": "second", "provider": "otherai", "api": "openai-completions",
                "base_url": "https://otherai.example.invalid/api/v1", "model": "otherai-large",
                "key_source": "otherai", "key_env": "OTHERAI_API_KEY", "session_prefix": "pv-",
                "memory": "second", "persona": [str(self.tmp / "persona.md")], "mode": "read-only",
                "rows_off": list(dsh_service.OB_ROWS_OFF_LIMITED), "provider_extra": {"compat": {"x": 1}},
            }, "second-limited": {
                "group": "second", "provider": "otherai", "api": "openai-completions",
                "base_url": "https://otherai.example.invalid/api/v1", "model": "otherai-large",
                "key_source": "otherai", "key_env": "OTHERAI_API_KEY", "session_prefix": "pvl-",
                "memory": "second", "persona": [str(self.tmp / "persona.md")], "mode": "read-only",
                "rows_off": list(dsh_service.OB_ROWS_OFF_LIMITED), "limited": True,
            }},
        }


def rows_of(patch_text: str) -> list[dict]:
    return [json.loads(line[2:]) for line in patch_text.splitlines() if line.startswith("- {")]


class PatchTests(Base):
    def test_main_patch_rows(self) -> None:
        ob = self.profiles()
        spec = ob.specs["main"]
        text = dsh_service.build_ob_patch(spec, ob.group_dir("main"))
        rows = rows_of(text)
        ids = [row["id"] for row in rows]
        self.assertEqual(ids[:7], ["sandbox-policy", "approval", "llm-pi-ai", "agent-default-model", "system-prompt",
                                   "compaction-basic", "session-log-deepseek"])
        self.assertEqual(rows[1]["config"], {"policy": "never"})
        provider = rows[2]["config"]["providers"]["anthropic"]
        self.assertEqual(provider["api"], "anthropic-messages")
        self.assertEqual(provider["apiKeyEnv"], "ANTHROPIC_API_KEY")
        self.assertEqual(provider["baseURL"], "https://api.anthropic.com")
        self.assertEqual(provider["models"][0]["id"], "claude-haiku-5-5")
        system = rows[4]["config"]
        self.assertFalse(system["includeHarnessIdentity"])
        self.assertFalse(system["includeRuntimeContext"])
        self.assertEqual(system["personaPrefix"], "你是小星（測試人設）。\n\n使用者卡（測試）\n\n聊天補充（測試）")
        self.assertEqual(rows[5]["config"], {"auto": False})
        self.assertEqual(rows[6], {"id": "session-log-deepseek", "disabled": True, "config": {"enabled": False}})
        disabled = {row["id"] for row in rows if row.get("disabled")}
        self.assertTrue(set(dsh_service.OB_ROWS_OFF_MAIN) <= disabled)
        self.assertNotIn("tool-pwsh", disabled)
        self.assertTrue({"tool-bash", "tool-ask-user"} <= disabled)  # 和醒來同一份工具
        self.assertEqual(rows[0]["config"]["mode"], "workspace-write")  # main 改 workspace-write

    def test_limited_patch_drops_work_tools_and_user_card(self) -> None:
        ob = self.profiles()
        text = dsh_service.build_ob_patch(ob.specs["limited"], ob.group_dir("main"))
        rows = rows_of(text)
        disabled = {row["id"] for row in rows if row.get("disabled")}
        for row in ("tool-bash", "tool-pwsh", "tool-fs", "tool-web", "tool-subagent", "tool-agent-team"):
            self.assertIn(row, disabled)
        # 桌面：limited 沒有那一列可停（profile 沒裝 dsh-windows-mcp，patch 也不放）
        self.assertNotIn("windows-mcp", text)
        self.assertEqual(rows[0]["config"]["mode"], "read-only")
        self.assertNotIn("使用者卡", rows[4]["config"]["personaPrefix"])

    def test_permission_row_names_a_preset_for_every_mode(self) -> None:
        # with approval=never the runtime's permission plugin fails to start for read-only and
        # workspace-write ("composed sandbox and approval defaults match no preset"), so every one-brain
        # patch names its own preset explicitly.
        ob = self.profiles()
        for mode in ("read-only", "workspace-write", "danger-full-access"):
            spec = dataclasses.replace(ob.specs["main"], mode=mode)
            rows = rows_of(dsh_service.build_ob_patch(spec, ob.group_dir("main")))
            permission = [row for row in rows if row["id"] == "permission"]
            self.assertEqual(len(permission), 1, mode)
            config = permission[0]["config"]
            self.assertEqual(config["presets"], {"onebrain": {"sandbox": mode, "approval": "never"}})
            self.assertEqual(config["defaultPreset"], "onebrain")

    def test_windows_mcp_row_only_for_profiles_that_ask(self) -> None:
        ob = self.profiles()
        with mock.patch.object(dsh_service, "windows_mcp_row", return_value="- id: windows-mcp-bridge\n"):
            self.assertIn("windows-mcp-bridge\n", dsh_service.build_ob_patch(ob.specs["main"], ob.group_dir("main")))
            limited = dsh_service.build_ob_patch(ob.specs["limited"], ob.group_dir("main"))
        self.assertNotIn("- id: windows-mcp-bridge\n", limited)

    def test_every_patch_keeps_session_log_off(self) -> None:
        """官方文件：session-log-deepseek 預設會把對話紀錄附在請求裡上傳；每個 profile 都要關。"""
        ob = self.profiles()
        for name, spec in ob.specs.items():
            rows = [r for r in rows_of(dsh_service.build_ob_patch(spec, ob.group_dir("main")))
                    if r.get("id") == "session-log-deepseek"]
            self.assertEqual([r["config"] for r in rows], [{"enabled": False}], name)


class DeepTests(Base):
    """深查＝同一個大腦另開一個會話；唯讀、只有搜尋和 webread，沒有人設、沒有他的事。"""

    def test_same_model_as_she_uses_and_its_own_engine(self) -> None:
        ob = self.profiles()
        main, deep = (dsh_service.wanted_spec(ob.specs[n]) for n in ("main", "deep"))
        self.assertEqual((deep.model, deep.effort, deep.provider), (main.model, main.effort, main.provider))
        self.assertIsNot(ob.runtime(ob.specs["main"]), ob.runtime(ob.specs["deep"]))  # 查十分鐘，聊天不用等

    def test_only_search_and_webread_no_persona_no_folders(self) -> None:
        ob = self.profiles()
        spec, folder = ob.specs["deep"], ob.group_dir("main")
        text = dsh_service.build_ob_patch(spec, folder)
        off = {r["id"] for r in rows_of(text) if r.get("disabled")}
        for row in ("tool-pwsh", "tool-bash", "tool-fs", "tool-subagent", "tool-subagent-control", "tool-skill"):
            self.assertIn(row, off)
        self.assertNotIn("tool-web", off)
        self.assertEqual(spec.mode, "read-only")
        self.assertIn("webread_mcp.py", text)
        self.assertIn(str(dsh_service.DEEP_CACHE).replace("\\", "/"), text.replace("\\\\", "/").replace("\\", "/"))
        for word in ("windows-mcp-bridge", "mylog", "測試人設", "使用者卡"):
            self.assertNotIn(word, text)
        self.assertNotEqual(dsh_service.ob_cwd(spec, folder), dsh_service.XL_WORKSPACE)

    def test_stopped_by_the_limit_can_still_hand_in(self) -> None:
        """工具用完了：引擎停下，同一個會話還要能交卷（聊天那種停下就作廢換新的）。"""
        ob = self.profiles()
        for name, code in (("deep", ""), ("main", "rotate")):
            spec = ob.specs[name]
            runtime = ob.runtime(spec)
            turn = {"session_id": spec.session_prefix + "a", "profile": name, "group": spec.group, "author": "owner",
                    "request_id": None, "prompt": "查"}
            runtime.ensure()
            FakeHarness.instances[-1].notifications = [note("tool_call_start")] * 3
            stopped = runtime.run(turn, "查", None, {**LIMITS, "max_tools": 1})
            self.assertEqual(stopped["finishReason"], "limit", name)
            self.assertEqual(runtime.run(turn, "交卷", None, LIMITS)["error_class"], code, name)


class ProfileTests(Base):
    def test_builtin_when_file_missing(self) -> None:
        ob = self.profiles()
        self.assertEqual(set(ob.specs), {"main", "limited", "idle", "deep"})
        self.assertEqual(ob.errors, [])
        self.assertTrue(ob.specs["limited"].limited)

    def _rejected(self, data: dict) -> list[str]:
        ob = self.profiles(data)
        self.assertEqual(set(ob.specs), {"main", "limited", "idle", "deep"}, "must fall back to the built-in profiles")
        self.assertTrue(ob.errors)
        return ob.errors

    def test_builtin_field_override(self) -> None:
        ob = self.profiles({"profiles": {"main": {"model": "claude-sonnet-5-5", "effort": "medium"}}})
        self.assertEqual(ob.errors, [])
        self.assertEqual(ob.specs["main"].model, "claude-sonnet-5-5")
        self.assertEqual(ob.specs["main"].group, "main")


class KeyTests(Base):
    def test_keys_are_popped_from_the_environment(self) -> None:
        environ = {"DSH_LINE_OB_ANTHROPIC_KEY": "k" * 30, "DSH_LINE_OB_ROOT": "x", "OTHER": "1"}
        dsh_service.load_ob_keys(environ)
        self.assertEqual(environ, {"DSH_LINE_OB_ROOT": "x", "OTHER": "1"})
        self.assertEqual(dsh_service._OB_KEYS["anthropic"], "k" * 30)
        self.assertNotIn("k" * 30, dsh_service.scrub("error with " + "k" * 30))


class UsageAndErrorTests(unittest.TestCase):
    def test_meter_prefers_message_and_dedups_steps(self) -> None:
        meter = dsh_service.UsageMeter()
        meter.observe(note("assistant/attempt", {"turn": 1, "step": 1, "usage": {"inputTokens": 999}}))
        meter.observe(note("assistant/message", {"turn": 1, "step": 1, "usage": {"inputTokens": 100,
                                                                                 "outputTokens": 10}}))
        meter.observe(note("assistant/attempt", {"turn": 1, "step": 1, "usage": {"inputTokens": 5}}))
        meter.observe(note("assistant/message", {"turn": 1, "step": 2, "message": {"usage": {
            "input_tokens": 50, "output_tokens": 5, "cache_read_input_tokens": 40,
            "cache_creation_input_tokens": 7}}}))
        meter.observe(note("tool_call_start"))
        totals = meter.totals()
        # 多帶每一步各自的用量 [input, cache_read, cache_write, output]（帳本照單次呼叫計價）
        self.assertEqual(totals, {"input": 150, "output": 15, "cache_read": 40, "cache_write": 7, "reasoning": 0,
                                  "steps": 2, "estimated": False,
                                  "per_step": [[100, 0, 0, 10], [50, 40, 7, 5]]})

    def test_meter_uses_attempts_only_without_messages(self) -> None:
        meter = dsh_service.UsageMeter()
        meter.observe(note("assistant/attempt", {"usage": {"promptTokens": 30, "completionTokens": 3}}))
        self.assertEqual(meter.totals()["input"], 30)
        meter.observe(note("assistant/message", {"usage": {"inputTokens": 20}}))
        self.assertEqual(meter.totals()["input"], 20)

    def test_estimate(self) -> None:
        usage = dsh_service.UsageMeter.estimate(100, 20, 2, 1000)
        self.assertEqual(usage["input"], 3100)
        self.assertEqual(usage["output"], 420)
        self.assertTrue(usage["estimated"])

    def test_long_input_guard_and_compaction(self) -> None:
        stopped = threading.Event()
        meter = dsh_service.UsageMeter()
        guard = dsh_service.TaskGuard(stopped.set, 60, 10, meter=meter, long_guard_tokens=90000)
        guard.observe(note("assistant/message", {"turn": 1, "step": 1, "usage": {"inputTokens": 50000}}))
        guard.observe(note("compaction/start"))
        self.assertFalse(guard.tripped)
        self.assertEqual(guard.compaction, 1)
        guard.observe(note("assistant/message", {"turn": 1, "step": 2, "usage": {
            "inputTokens": 1000, "cacheReadTokens": 89500}}))
        self.assertTrue(guard.long_input)
        self.assertIn("90000", guard.tripped)
        self.assertTrue(stopped.wait(2))

    def test_a_long_wake_stops_between_steps_and_swaps(self) -> None:
        """醒來滑很久，對話長到門檻就在兩步之間先停、換一段；不是強制結束。"""
        live = mock.Mock()
        guard = dsh_service.TaskGuard(lambda: None, 60, 10, meter=dsh_service.UsageMeter(), long_guard_tokens=190000, live=live)
        guard.swap_tokens = 110000
        guard.observe(note("assistant/message", {"turn": 1, "step": 1, "usage": {"inputTokens": 9000, "cacheReadTokens": 100000}}))
        live.ask.assert_not_called()
        guard.observe(note("assistant/message", {"turn": 1, "step": 2, "usage": {"inputTokens": 11000, "cacheReadTokens": 100000}}))
        live.ask.assert_called_once_with(give_way=True, why="long", wait=float("inf"))
        self.assertFalse(guard.tripped)

    def test_a_wake_swaps_before_the_price_jumps(self) -> None:
        """11 萬才換，10 萬以上整次 5 倍價，最後 4 次呼叫花掉那一輪的三分之二。一步最多大約加 1 萬。"""
        import line_spend  # noqa: PLC0415
        cliff = line_spend.DEFAULT_PRICES["claude"][3]
        self.assertLessEqual(dsh_service.OB_WAKE_SWAP_TOKENS + 10000, cliff)

    def test_only_her_own_wake_gets_the_longer_limits(self) -> None:
        spec = mock.Mock(est_tools_tokens=1000)
        wake, chat = dsh_service.ob_limits({}, spec, "wake"), dsh_service.ob_limits({}, spec)
        self.assertEqual((wake["max_seconds"], wake["max_tools"]), (1800.0, 500))
        self.assertEqual((chat["max_seconds"], chat["max_tools"]),
                         (dsh_service.OB_TURN_MAX_SECONDS, dsh_service.OB_TURN_MAX_TOOLS))
        self.assertLess(chat["max_seconds"], 1800)
        ask = {"max_seconds": 9999, "max_tools": 9999}
        self.assertEqual(dsh_service.ob_limits(ask, spec, "wake")["max_tools"], 500)
        self.assertEqual(dsh_service.ob_limits(ask, spec)["max_tools"], dsh_service.TASK_MAX_TOOLS)

    def test_old_guard_signature_unchanged(self) -> None:
        guard = dsh_service.TaskGuard(lambda: None, max_seconds=60, max_tools=2)
        guard.observe(note("assistant/message", {"usage": {"inputTokens": 10 ** 6}}))
        self.assertFalse(guard.tripped)

    def test_classify_error(self) -> None:
        cases = {
            "402 Payment Required": "billing",
            '{"type":"error","error":{"type":"billing_error"}}': "billing",
            "Your credit balance is too low to access the Anthropic API": "billing",
            "You have reached your specified API usage limits": "quota",
            "spend limit reached": "quota",
            "429 rate_limit_error": "rate_limit",
            "529 overloaded_error": "server",
            "HTTP 503 Service Unavailable": "server",
            "Request timed out": "timeout",
            "fetch failed: ECONNREFUSED": "network",
            "401 authentication_error invalid x-api-key": "auth",
            "400 invalid_request_error: messages: field required": "invalid",
            "something odd": "other",
            "": "other",
        }
        for text, expected in cases.items():
            self.assertEqual(dsh_service.classify_error(text), expected, text)
        self.assertTrue({"billing", "quota", "rate_limit", "server", "timeout", "network", "nokey"}
                        <= dsh_service.OB_FALLBACK_CLASSES)
        self.assertIn("auth", dsh_service.OB_FALLBACK_CLASSES)  # 使用者指定金鑰被拒也換
        self.assertNotIn("limit", dsh_service.OB_FALLBACK_CLASSES)


LIMITS = {"max_seconds": 60.0, "max_tools": 5, "long_guard_tokens": 90000, "est_tools_tokens": 8000}


def turn(session_id: str = "ob-1", profile: str = "main") -> dict:
    return {"profile": profile, "group": "main", "session_id": session_id, "author": "owner",
            "request_id": None, "prompt": "嗨"}


class RuntimeTests(Base):
    def runtime(self, profile: str = "main", data: dict | None = None):
        ob = self.profiles(data)
        return ob, ob.runtime(ob.specs[profile])

    def test_success_returns_usage_model_and_tools(self) -> None:
        ob, runtime = self.runtime()
        result = runtime.run(turn(), "嗨", "背景", LIMITS)
        harness = FakeHarness.instances[-1]
        self.assertEqual(harness.kwargs["provider"], "anthropic")
        self.assertEqual(harness.kwargs["env"]["ANTHROPIC_API_KEY"], FAKE_KEY)
        self.assertEqual(Path(harness.kwargs["dsh_home"]), self.root / "main" / "profiles" / "main" / "home")
        self.assertEqual(harness.run_calls[0], ("背景\n\n---\n\n嗨", "ob-1"))
        self.assertEqual(result["text"], "好喔")
        self.assertEqual(result["model"], "claude-haiku-5-5")
        self.assertTrue(result["usage"]["estimated"])  # fake runtime gave no usage
        self.assertFalse(result["aborted"])
        self.assertEqual(result["error_class"], "")
        harness.notifications = [note("tool_call_start", {"toolName": "read_file"}),
                                 note("assistant/message", {"turn": 2, "step": 1, "usage": {"inputTokens": 7,
                                                                                         "outputTokens": 3}})]
        result = runtime.run(turn(), "再一次", None, LIMITS)
        self.assertEqual(len(FakeHarness.instances), 1, "same launch reuses the runtime")
        self.assertEqual(result["tools_called"], ["read_file"])
        self.assertEqual(result["usage"]["input"], 7)
        self.assertFalse(result["usage"]["estimated"])

    BAD = 'Tool call "mcp__mylog__mind_note": arguments `{"item_id": ,` is not valid JSON: expected value'

    def script(self, runtime, *errors, tools=1):
        """假大腦照順序每次 run 以這些錯誤結束（""＝正常）；每次各叫 tools 個工具、各用 10 個輸入字。"""
        runtime.ensure()
        harness, real, left = FakeHarness.instances[-1], FakeHarness.instances[-1].run, list(errors)
        harness.notifications = [note("tool_call_start", {"toolName": "mind_note"})] * tools

        def run(text, session_id=None, on_notification=None):
            n = len(harness.run_calls) + 1
            harness.notifications[tools:] = [note("assistant/message", {"turn": n, "step": 1, "usage": {
                "inputTokens": 10, "outputTokens": 1}})]
            error = left.pop(0) if left else ""
            reason = {"kind": "error", "error": {"message": error}} if error else {"kind": "stop"}
            harness.events = [{"type": "turn/end", "data": {"reason": reason}}]
            return real(text, session_id, on_notification)
        harness.run = run
        return harness

    def test_bad_tool_arguments_are_told_and_the_turn_goes_on(self) -> None:
        """mind_note 參數寫壞，以前整次醒來報廢；現在告訴她、同一個會話接著做。"""
        _ob, runtime = self.runtime()
        harness = self.script(runtime, self.BAD)
        result = runtime.run(turn(), "醒來了", None, LIMITS)
        self.assertEqual((result["text"], result["error"]), ("好喔", None))
        self.assertEqual([sid for _t, sid in harness.run_calls], ["ob-1", "ob-1"])
        self.assertIn("mind_note 的參數不是完整的 JSON", harness.run_calls[1][0])
        self.assertNotIn("醒來了", harness.run_calls[1][0])  # 事實已經在會話裡，不重貼
        self.assertEqual(result["usage"]["input"], 20)  # 寫壞那次的花費也算
        self.assertEqual(result["tool_calls"], 2)       # 工具上限照算同一輪

    def test_bad_tool_arguments_give_up_after_two_retries(self) -> None:
        _ob, runtime = self.runtime()
        harness = self.script(runtime, *[self.BAD] * 5)
        result = runtime.run(turn(), "醒來了", None, LIMITS)
        self.assertEqual(len(harness.run_calls), 1 + dsh_service.BAD_TOOL_RETRIES)
        self.assertIn("is not valid JSON", result["error"])

    def test_other_errors_are_not_retried(self) -> None:
        for error in ("402 billing: credit balance too low", "response is not valid JSON", "Tool call limit reached",
                      'Tool call "read_file": file not found'):
            FakeHarness.instances = []
            _ob, runtime = self.runtime()
            harness = self.script(runtime, error)
            result = runtime.run(turn(), "嗨", None, LIMITS)
            self.assertEqual((len(harness.run_calls), result["error"]), (1, error))

    def test_limit_stops_the_retry(self) -> None:
        _ob, runtime = self.runtime()
        harness = self.script(runtime, self.BAD, self.BAD, tools=3)
        result = runtime.run(turn(), "嗨", None, {**LIMITS, "max_tools": 2})
        self.assertEqual(len(harness.run_calls), 1)
        self.assertTrue(result["aborted"])

    def test_abort_marks_session_and_next_turn_rotates(self) -> None:
        _ob, runtime = self.runtime()
        runtime.ensure()
        harness = FakeHarness.instances[-1]
        harness.notifications = [note("tool_call_start", {"toolName": "x"})] * 3
        result = runtime.run(turn(), "做很多事", None, {**LIMITS, "max_tools": 2})
        self.assertTrue(result["aborted"])
        self.assertEqual(result["finishReason"], "limit")
        self.assertFalse(result["fallback"])
        self.assertTrue((runtime.invalid_dir / "ob-1.invalid").is_file())
        rotated = runtime.run(turn(), "還在嗎", None, LIMITS)
        self.assertTrue(rotated["rotate"])
        self.assertEqual(rotated["error_class"], "rotate")
        fresh = runtime.run(turn("ob-2"), "新的", None, LIMITS)
        self.assertEqual(fresh["text"], "好喔")
        self.assertEqual(len(FakeHarness.instances), 2, "aborted runtime is replaced")

    def test_long_input_aborts(self) -> None:
        _ob, runtime = self.runtime()
        runtime.ensure()
        FakeHarness.instances[-1].notifications = [note("assistant/message", {"turn": 1, "step": 1, "usage": {
            "inputTokens": 95000}})]
        result = runtime.run(turn(), "長", None, LIMITS)
        self.assertTrue(result["long_input"])
        self.assertTrue(result["aborted"])

    def test_errors_are_classified_for_fallback(self) -> None:
        _ob, runtime = self.runtime()
        runtime.ensure()
        FakeHarness.instances[-1].raise_once = HarnessError("Anthropic 402 billing_error: credit balance too low")
        result = runtime.run(turn(), "嗨", None, LIMITS)
        self.assertEqual(result["error_class"], "billing")
        self.assertTrue(result["fallback"])
        FakeHarness.instances[-1].events = [{"type": "turn/end", "data": {"reason": {
            "kind": "error", "error": {"message": "429 rate_limit_error"}}}}]
        result = runtime.run(turn(), "嗨", None, LIMITS)
        self.assertEqual(result["error_class"], "rate_limit")
        self.assertTrue(result["fallback"])

    def test_missing_key_is_nokey(self) -> None:
        _ob, runtime = self.runtime()
        dsh_service._OB_KEYS.clear()
        result = runtime.run(turn(), "嗨", None, LIMITS)
        self.assertEqual(result["error_class"], "nokey")
        self.assertTrue(result["fallback"])
        self.assertEqual(FakeHarness.instances, [])

    def test_dead_child_and_changed_launch_start_a_new_runtime(self) -> None:
        _ob, runtime = self.runtime()
        runtime.run(turn(), "嗨", None, LIMITS)
        first = FakeHarness.instances[-1]
        first.client._proc.dead = True
        runtime.run(turn(), "嗨", None, LIMITS)
        self.assertTrue(first.closed)
        self.assertEqual(len(FakeHarness.instances), 2)
        dsh_service._OB_KEYS["anthropic"] = FAKE_KEY + "-rotated"
        runtime.run(turn(), "嗨", None, LIMITS)
        self.assertEqual(len(FakeHarness.instances), 3)
        self.assertTrue(FakeHarness.instances[1].closed)

    def test_transport_error_retires_runtime(self) -> None:
        _ob, runtime = self.runtime()
        runtime.ensure()
        harness = FakeHarness.instances[-1]
        harness.raise_once = BrokenPipeError("pipe closed")
        result = runtime.run(turn(), "嗨", None, LIMITS)
        self.assertTrue(result["error"])
        self.assertTrue(harness.closed)
        runtime.run(turn(), "嗨", None, LIMITS)
        self.assertEqual(len(FakeHarness.instances), 2)

    def test_existing_session_is_resumed(self) -> None:
        _ob, runtime = self.runtime()
        runtime.ensure()
        harness = FakeHarness.instances[-1]
        harness.raise_once = HarnessError("session ob-1 already exists")
        result = runtime.run(turn(), "嗨", None, LIMITS)
        self.assertEqual(harness.resume_calls, ["ob-1"])
        self.assertEqual(result["text"], "好喔")

    def test_busy_runtime_never_queues(self) -> None:
        _ob, runtime = self.runtime()
        runtime.ensure()
        harness = FakeHarness.instances[-1]
        harness.gate = threading.Event()
        worker = threading.Thread(target=runtime.run, args=(turn(), "慢", None, LIMITS))
        worker.start()
        for _ in range(100):
            if harness.run_calls:
                break
            time.sleep(0.01)
        with self.assertRaises(dsh_service.BusyError):
            runtime.run(turn("ob-2"), "插隊", None, LIMITS)
        harness.gate.set()
        worker.join(5)


def fake_package(store: Path, name: str, version: str = "1.0.0", deps: dict | None = None,
                 bundle: bool = False, extra: str = "") -> Path:
    """A fake npm package in <store>/node_modules (flat npm layout)."""
    folder = store / "node_modules" / Path(*name.split("/"))
    folder.mkdir(parents=True, exist_ok=True)
    data = {"name": name, "version": version, "type": "module", "main": "./index.js",
            "dependencies": deps or {}}
    if bundle:
        data["dsh"] = {"bundle": {"patch": "./cordis.patch.yml"}}
        (folder / "cordis.patch.yml").write_text(
            f"- insert:\n    - id: {name.split('/')[-1]}-row\n      name: '{name}'\n      config: {{}}\n",
            encoding="utf-8")
    (folder / "package.json").write_text(json.dumps(data), encoding="utf-8")
    (folder / "index.js").write_text(f"export const name = '{name}'\n{extra}", encoding="utf-8")
    return folder


class NativePluginTests(Base):
    """profiles.json 列的原生 DSH 外掛照 DSH 自己的方式裝進 profile home
    （node_modules＋package.json 的 dsh.profile.bundles），沒有 bundle 的用 insert 列；不留切回開關。"""

    def setUp(self) -> None:
        super().setUp()
        self.store = self.tmp / "native-store"
        patcher = mock.patch.object(dsh_service, "OB_NATIVE_STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        fake_package(self.store, "dsh-alpha", "0.3.2", deps={"helper-lib": "^1.0.0",
                                                              "@deepseek-ai/dsh-llm": "^0.2.2"}, bundle=True)
        fake_package(self.store, "dsh-beta", "0.1.0")
        fake_package(self.store, "helper-lib", "1.2.0", deps={"deep-lib": "^2"})
        fake_package(self.store, "deep-lib", "2.0.0")

    def native(self, **values) -> dict:
        return {"profiles": {"main": {"native_plugins": ["dsh-alpha", "dsh-beta"],
                                      "native_config": {"dsh-alpha-row": {"enabled": True},
                                                        "dsh-beta": {"out": "x"}}, **values}}}

    def test_profile_fields_are_validated(self) -> None:
        ob = self.profiles(self.native())
        self.assertEqual(ob.errors, [])
        self.assertEqual(ob.specs["main"].native_plugins, ("dsh-alpha", "dsh-beta"))
        bad_cases = [
            {"profiles": {"main": {"native_plugins": ["Bad Name"]}}},
            {"profiles": {"main": {"native_plugins": ["../escape"]}}},
            {"profiles": {"main": {"native_plugins": ["@deepseek-ai/dsh-llm"]}}},
            {"profiles": {"main": {"native_config": {"bad id!": {}}}}},
            {"profiles": {"main": {"native_config": {"row": "not-an-object"}}}},
            {"profiles": {"limited": {"native_plugins": ["dsh-windows-mcp"]}}},
        ]
        for data in bad_cases:
            ob = self.profiles(data)
            self.assertTrue(ob.errors, data)
            self.assertEqual(ob.specs["main"].native_plugins, (), "falls back to the built-in profiles")

    def test_install_copies_closure_and_writes_manifest(self) -> None:
        ob = self.profiles(self.native())
        runtime = ob.runtime(ob.specs["main"])
        runtime.ensure()
        modules = runtime.home / "profiles" / "sdk" / "node_modules"
        for name in ("dsh-alpha", "dsh-beta", "helper-lib", "deep-lib"):
            self.assertTrue((modules / name / "package.json").is_file(), name)
        self.assertFalse((modules / "@deepseek-ai").exists(), "runtime-provided packages are never copied")
        manifest = json.loads((runtime.home / "profiles" / "sdk" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["dsh"]["profile"]["bundles"],
                         [*dsh_service.OB_SDK_BUNDLES, "dsh-alpha"], "only packages with a bundle patch")
        self.assertEqual(manifest["dependencies"]["dsh-alpha"], "0.3.2")
        harness = FakeHarness.instances[-1]
        self.assertEqual(harness.kwargs["patches"], (str(runtime.patch),), "one generated patch, no fallback path")
        rows = rows_of(runtime.patch.read_text(encoding="utf-8"))
        insert = [row for row in rows if "insert" in row]
        self.assertEqual([row["insert"][0]["name"] for row in insert], ["dsh-beta", "xl-give-way", "xl-keep-old"],
                         "the plug-ins that let her stop and answer him, and keep old files, ship with the bridge")
        self.assertEqual(insert[0], {"insert": [{"id": "dsh-beta", "name": "dsh-beta", "config": {"out": "x"}}]})
        self.assertIn({"id": "dsh-alpha-row", "config": {"enabled": True}}, rows)
        self.assertEqual(rows[-1], {"id": "dsh-alpha-row", "config": {"enabled": True}},
                         "native config rows come last so they win over the bundle rows")

    def test_windows_mcp_home_turns_computer_use_on_without_update_checks(self) -> None:
        # in a fresh profile home the dsh-windows-mcp bundle keeps "Computer Use" OFF (no state
        # file) and hides every mcp__windows__* tool, and with no settings file it checks for updates on
        # boot (network). The engine writes both files itself.
        fake_package(self.store, "dsh-windows-mcp", "0.2.9", bundle=True)
        ob = self.profiles()
        runtime = ob.runtime(ob.specs["main"])
        with mock.patch.object(dsh_service, "windows_mcp_row", return_value="- id: windows-mcp-bridge\n"):
            runtime.ensure()
        state = json.loads((runtime.home / "dsh-windows-mcp.state.json").read_text(encoding="utf-8"))
        self.assertIs(state["enabled"], True)
        settings = json.loads((runtime.home / "dsh-windows-mcp.settings.json").read_text(encoding="utf-8"))
        self.assertIs(settings["plugin"]["autoCheckUpdates"], False)
        # a profile without windows_mcp gets neither file
        other = ob.runtime(ob.specs["limited"])
        other.ensure()
        self.assertFalse((other.home / "dsh-windows-mcp.state.json").exists())

    def test_missing_package_is_a_loud_startup_error(self) -> None:
        ob = self.profiles(self.native(native_plugins=["dsh-alpha", "dsh-missing"]))
        result = ob.runtime(ob.specs["main"]).run(turn(), "嗨", None, LIMITS)
        self.assertEqual(result["error_class"], "startup")
        self.assertIn("dsh-missing", result["error"])
        self.assertEqual(FakeHarness.instances, [], "the runtime never starts without its plugins")

    def test_missing_dependency_is_a_loud_startup_error(self) -> None:
        fake_package(self.store, "dsh-gamma", deps={"not-installed": "^1"})
        ob = self.profiles(self.native(native_plugins=["dsh-gamma"]))
        with self.assertRaises(dsh_service.OneBrainError) as caught:
            ob.runtime(ob.specs["main"]).ensure()
        self.assertIn("not-installed", str(caught.exception))

    def test_version_change_restarts_and_removed_package_is_cleaned(self) -> None:
        ob = self.profiles(self.native())
        runtime = ob.runtime(ob.specs["main"])
        runtime.ensure()
        runtime.ensure()
        self.assertEqual(len(FakeHarness.instances), 1, "same store, same launch")
        fake_package(self.store, "dsh-beta", "0.2.0")
        runtime.ensure()
        self.assertEqual(len(FakeHarness.instances), 2, "a new plugin version starts a new runtime")
        self.assertTrue(FakeHarness.instances[0].closed)
        modules = runtime.home / "profiles" / "sdk" / "node_modules"
        self.assertEqual(json.loads((modules / "dsh-beta" / "package.json").read_text(encoding="utf-8"))["version"],
                         "0.2.0")
        ob2 = self.profiles(self.native(native_plugins=["dsh-beta"], native_config={}))
        runtime2 = ob2.runtime(ob2.specs["main"])
        runtime2.ensure()
        self.assertFalse((modules / "dsh-alpha").exists(), "packages this engine installed earlier are removed")
        self.assertFalse((modules / "helper-lib").exists())
        manifest = json.loads((runtime2.home / "profiles" / "sdk" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["dsh"]["profile"]["bundles"], list(dsh_service.OB_SDK_BUNDLES))

    def test_windows_mcp_package_joins_when_the_bridge_row_is_used(self) -> None:
        fake_package(self.store, "dsh-windows-mcp", "0.2.9", bundle=True)
        ob = self.profiles()
        with mock.patch.object(dsh_service, "windows_mcp_row", return_value="- id: windows-mcp-bridge\n"):
            runtime = ob.runtime(ob.specs["main"])
            runtime.ensure()
            limited = ob.runtime(ob.specs["limited"])
            limited.ensure()
        bundles = json.loads((runtime.home / "profiles" / "sdk" / "package.json").read_text(encoding="utf-8"))
        self.assertIn("dsh-windows-mcp", bundles["dsh"]["profile"]["bundles"])
        limited_manifest = limited.home / "profiles" / "sdk" / "package.json"
        if limited_manifest.is_file():
            data = json.loads(limited_manifest.read_text(encoding="utf-8"))
            self.assertNotIn("dsh-windows-mcp", data["dsh"]["profile"]["bundles"])

    def test_no_native_plugins_writes_default_manifest(self) -> None:
        ob = self.profiles()
        runtime = ob.runtime(ob.specs["main"])
        runtime.ensure()
        data = json.loads((runtime.home / "profiles" / "sdk" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(data["dsh"]["profile"]["bundles"], list(dsh_service.OB_SDK_BUNDLES))
        self.assertEqual(list(data["dependencies"]), ["xl-give-way", "xl-keep-old"])


class HttpTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.token = dsh_service.load_or_create_token(self.tmp / "t.txt")
        for patcher in (mock.patch.object(dsh_service, "_pipe_token", return_value=self.token),):
            patcher.start()
            self.addCleanup(patcher.stop)

    def use(self, data: dict | None = None):
        ob = self.profiles(data)
        patcher = mock.patch.object(dsh_service, "OB", ob)
        patcher.start()
        self.addCleanup(patcher.stop)
        return ob

    def _serve(self, handler_cls=None):
        from http.server import ThreadingHTTPServer

        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls or dsh_service.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return server.server_address[1]

    def _call(self, port, method, path, body=None, token=True):
        import urllib.error
        import urllib.request

        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_task_with_profile_returns_new_fields_and_audits_without_content(self) -> None:
        self.use()
        port = self._serve()
        code, body = self._call(port, "POST", "/task", {"prompt": "秘密內容請不要記", "session_id": "ob-a",
                                                         "profile": "main", "author": "owner",
                                                         "request_id": "r-1"})
        self.assertEqual(code, 200, body)
        for key in ("usage", "model", "tools_called", "duplicate", "aborted", "error_class", "fallback"):
            self.assertIn(key, body)
        self.assertEqual(set(body["usage"]), {"input", "output", "cache_read", "cache_write", "reasoning", "steps",
                                              "estimated"})
        self.assertFalse(body["duplicate"])
        audit_text = "".join(path.read_text(encoding="utf-8") for path in (self.tmp / "audit-main").glob("*.jsonl"))
        self.assertIn('"onebrain.profile": "main"', audit_text)
        self.assertNotIn("秘密內容", audit_text)
        self.assertNotIn("好喔", audit_text)

    def test_request_id_dedup_conflict_and_restart(self) -> None:
        self.use()
        port = self._serve()
        task = {"prompt": "嗨", "session_id": "ob-a", "profile": "main", "request_id": "r-9"}
        self._call(port, "POST", "/task", task)
        code, body = self._call(port, "POST", "/task", task)
        self.assertEqual(code, 200)
        self.assertTrue(body["duplicate"])
        self.assertEqual(len(FakeHarness.instances[-1].run_calls), 1, "a duplicate never runs again")
        code, body = self._call(port, "POST", "/task", {**task, "prompt": "不一樣"})
        self.assertEqual((code, body["error"]), (409, "request_id_conflict"))
        restarted = self.use()  # 新的 OneBrain＝服務重啟：帳在磁碟上
        code, body = self._call(port, "POST", "/task", task)
        self.assertTrue(body["duplicate"])
        self.assertIsNotNone(restarted)

    def test_inflight_duplicate_is_409(self) -> None:
        ob = self.use()
        ob.runtime(ob.specs["main"]).ensure()
        harness = FakeHarness.instances[-1]
        harness.gate = threading.Event()
        port = self._serve()
        task = {"prompt": "慢", "session_id": "ob-a", "profile": "main", "request_id": "r-slow"}
        worker = threading.Thread(target=self._call, args=(port, "POST", "/task", task))
        worker.start()
        for _ in range(200):
            if harness.run_calls:
                break
            time.sleep(0.01)
        code, body = self._call(port, "POST", "/task", task)
        self.assertEqual((code, body["reason"]), (409, "duplicate_inflight"))
        code, body = self._call(port, "POST", "/task", {**task, "request_id": "r-other", "session_id": "ob-b"})
        self.assertEqual((code, body["reason"]), (409, "busy"))
        harness.gate.set()
        worker.join(5)

    def test_other_author_is_forced_to_limited(self) -> None:
        self.use()
        port = self._serve()
        code, body = self._call(port, "POST", "/task", {"prompt": "幫我刪檔案", "session_id": "ob-g",
                                                         "profile": "main", "author": "other"})
        self.assertEqual(code, 200, body)
        self.assertEqual((body["profile"], body["forced_profile"]), ("limited", "limited"))
        harness = FakeHarness.instances[-1]
        self.assertEqual(harness.run_calls[0][1], "obl-ob-g")
        self.assertIn("limited", harness.kwargs["dsh_home"])

    def test_validation(self) -> None:
        self.use()
        port = self._serve()
        base = {"prompt": "嗨", "session_id": "ob-a", "profile": "main"}
        self.assertEqual(self._call(port, "POST", "/task", {**base, "profile": "nope"})[0], 400)
        self.assertEqual(self._call(port, "POST", "/task", {**base, "author": "boss"})[0], 400)
        self.assertEqual(self._call(port, "POST", "/task", {**base, "request_id": "bad id"})[0], 400)
        self.assertEqual(self._call(port, "POST", "/task", {**base, "session_id": "line-1"})[0], 400)
        self.assertEqual(self._call(port, "POST", "/task", {**base, "max_tools": "x"})[0], 400)
        self.assertEqual(self._call(port, "POST", "/task", {"prompt": "嗨", "session_id": "ob-a"})[0], 400)  # 沒說是哪個 profile
        self.assertEqual(FakeHarness.instances, [])

    def test_status_codes_for_error_abort_and_rotate(self) -> None:
        ob = self.use()
        runtime = ob.runtime(ob.specs["main"])
        runtime.ensure()
        harness = FakeHarness.instances[-1]
        port = self._serve()
        task = {"prompt": "嗨", "session_id": "ob-a", "profile": "main"}
        harness.raise_once = HarnessError("503 overloaded")
        code, body = self._call(port, "POST", "/task", task)
        self.assertEqual((code, body["error_class"], body["fallback"]), (502, "server", True))
        harness.notifications = [note("tool_call_start")] * 3
        code, body = self._call(port, "POST", "/task", {**task, "max_tools": 1})
        self.assertEqual((code, body["finishReason"], body["aborted"]), (500, "limit", True))
        code, body = self._call(port, "POST", "/task", task)
        self.assertEqual((code, body["error_class"]), (410, "rotate"))

    def test_reload_binds_targets_when_the_request_arrives(self) -> None:
        # 全套測試時抓到：背景執行緒晚一點才查要重載誰，呼叫端的替身已經拿掉，真的引擎就被暖機了。
        ob = self.use()
        port = self._serve()
        warmed = threading.Event()
        with mock.patch.object(ob, "reload", side_effect=lambda: time.sleep(0.3)), \
                mock.patch.object(ob, "warm_main", side_effect=lambda *a, **k: warmed.set()) as warm:
            self.assertEqual(self._call(port, "POST", "/reload", {})[0], 202)
        self.assertTrue(warmed.wait(3), "the reload bound at request time must run")
        warm.assert_called_once()

    def test_health_names_the_model_she_really_uses(self) -> None:
        """最上面那幾欄就是 main 真的在跑的，不是另一個沒人用的引擎。"""
        ob = self.use()
        port = self._serve()
        code, before = self._call(port, "GET", "/health")
        want = dsh_service.wanted_spec(ob.specs["main"])
        self.assertEqual((before["service"], before["model"], before["ready"]), ("dsh", want.model, False))
        runtime = ob.runtime(ob.specs["main"])
        runtime.ensure()
        with mock.patch.object(dsh_service.ob_brain, "effective", lambda base=None: ("deepseek-flash", "low")):
            code, now = self._call(port, "GET", "/health")  # 剛換、新的還沒開好：在跑的還是舊的
        self.assertEqual((now["model"], now["effort"], now["ready"]), (runtime.spec.model, runtime.spec.effort, True))
        self.assertEqual(now["model"], want.model)


if __name__ == "__main__":
    unittest.main()

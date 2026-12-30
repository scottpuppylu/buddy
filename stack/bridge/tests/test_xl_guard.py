"""權限和花費。

這裡驗的是：
- 每月硬上限：Claude 本月已花＋這輪估計 ≥ 上限 → Dsh.task 送出前丟 DshCapped，什麼都沒送；不換備援。
  上限 0、這個月按過放行、認不出的模型 → 放行；資料庫壞掉 → 放行（fail-open）。
- 主腦失敗才換 DeepSeek：billing／quota／nokey 開探測時間（下一輪直接走備援）、其他錯只換這一輪；
  主腦成功清掉探測；備援也失敗回原本的錯；名單外的錯不換；開關關掉不換。
- dsh_service：backup profile 只有給了 DeepSeek 金鑰才出現；OB_FALLBACK_CLASSES 和 xl_guard 的副本一致。
- 深查：deep_tool 在同一個 session、帶研究協定、每次呼叫都是 profile=main＋不同 request_id、用途記 ob-deep。
- 未成年檢查（防止對未成年人的不當內容）：不是主人說的話才查。
- recall_lex_pct 改名後舊的存值照讀；cn_int 空字串不再丟例外。週報那行叫「備援帳戶餘額」。
只用假資料（記憶體資料庫、系統暫存區），不連任何服務。"""
import ast
import asyncio
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import deep_dsh  # noqa: E402
import dsh  # noqa: E402
import line_cn_num  # noqa: E402
import line_context as LC  # noqa: E402
import line_inner  # noqa: E402
import line_memcheck  # noqa: E402
import line_spend as SP  # noqa: E402
import line_usage  # noqa: E402
import xl_errors  # noqa: E402
import xl_guard as G  # noqa: E402
from dsh import Dsh, DshCapped, DshError, DshResult  # noqa: E402

NOW = time.mktime((2026, 12, 5, 12, 0, 0, 0, 0, -1))
OWNER = "U-owner"


def run(coro):
    return asyncio.run(coro)


class FakeBrain:
    """假的 Dsh：照 profile 決定成功或丟錯，記下每次呼叫。"""

    def __init__(self, main=None, backup=None):
        self.main, self.backup, self.calls = main, backup, []

    async def task(self, prompt, session_id, **kw):
        self.calls.append({"prompt": prompt, "session": session_id, "purpose": line_usage.current(), **kw})
        outcome = self.backup if kw.get("profile") == "backup" else self.main
        if isinstance(outcome, Exception):
            raise outcome
        result = DshResult(outcome or "好")
        result.tools_called = ["tool-bash"]
        return result


class DbCase(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        line_inner.init(self.db)
        dsh._LAST_MODEL.clear()  # noqa: SLF001
        self.addCleanup(dsh._LAST_MODEL.clear)  # noqa: SLF001


class TurnGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        env = mock.patch.dict(os.environ, {"LINE_EVAL_USAGE": os.path.join(self.tmp.name, "eval.jsonl")})
        env.start()
        self.addCleanup(env.stop)
        dsh._LAST_MODEL.clear()  # noqa: SLF001
        self.addCleanup(dsh.set_spend_target, None)
        self.addCleanup(dsh._LAST_MODEL.clear)  # noqa: SLF001

    def spend(self, usd_tokens):
        # Haiku 5.5：每百萬輸出 tokens 的價錢在 DEFAULT_PRICES；直接塞很多輸出 tokens 讓花費超過上限
        with self.ctx.db:
            self.ctx.db.execute(
                "INSERT INTO usage (ts, model, prompt, cached, completion, purpose, cached_known) "
                "VALUES (?, ?, ?, ?, ?, ?, 1)", (NOW, "claude-haiku-5-5", 0, 0, usd_tokens, "ob-chat"))

    def test_default_cap_is_20(self):
        self.assertEqual(SP.cap(self.ctx.db, "claude"), 20)
        self.assertEqual(SP.cap(self.ctx.db, "deepseek"), 10)

    def test_pass_block_release_zero(self):
        ok, action, _ = G.turn_gate(self.ctx, "claude-haiku-5-5", 0.01, NOW)
        self.assertEqual((ok, action), (True, "pass"))
        SP.panel_act(self.ctx.db, "cap_claude", "1", NOW)
        self.spend(5_000_000)
        ok, action, note = G.turn_gate(self.ctx, "claude-haiku-5-5", 0.0, NOW)
        self.assertEqual((ok, action), (False, "block"))
        self.assertIn("先不做", note)
        self.assertIn("這個月先放行", note)
        # DeepSeek 帳戶沒到上限：不受 Claude 影響（不是「換便宜模型」，只是各帳戶各自算）
        self.assertTrue(G.turn_gate(self.ctx, "deepseek-flash", 0.0, NOW)[0])
        # 估計值把它推過上限也擋
        SP.panel_act(self.ctx.db, "cap_claude", "1000", NOW)
        self.assertFalse(G.turn_gate(self.ctx, "claude-haiku-5-5", 10_000.0, NOW)[0])
        SP.panel_act(self.ctx.db, "cap_claude", "1", NOW)
        SP.panel_act(self.ctx.db, "release", "all", NOW)
        self.assertTrue(G.turn_gate(self.ctx, "claude-haiku-5-5", 0.0, NOW)[0])

    def test_cap_zero_and_unknown_model_pass(self):
        SP.panel_act(self.ctx.db, "cap_claude", "0", NOW)
        self.spend(50_000_000)
        self.assertTrue(G.turn_gate(self.ctx, "claude-haiku-5-5", 1.0, NOW)[0])
        self.assertTrue(G.turn_gate(self.ctx, "some-unknown-model", 1.0, NOW)[0])
        self.assertTrue(G.turn_gate(None, "claude-haiku-5-5", 1.0, NOW)[0])

    def test_broken_db_fails_open(self):
        broken = sqlite3.connect(":memory:")
        broken.close()
        self.assertEqual(G.turn_gate(broken, "claude-haiku-5-5", 1.0, NOW)[:2], (True, "pass"))
        with mock.patch.object(SP, "month_spend", side_effect=RuntimeError("x")):
            with self.assertLogs("line_spend", "WARNING"):
                self.assertEqual(G.turn_gate(self.ctx, "claude-haiku-5-5", 1.0, NOW)[:2], (True, "pass"))

    def test_fail_open_warns_into_line_error_log(self):
        """帳本讀不到維持放行，但 line-error.log（bridge 的 stderr）要留一行 warning。"""
        import io
        err = io.StringIO()
        secret = "sk-ant-" + "x" * 30
        with mock.patch.object(sys, "stderr", err), \
                mock.patch.object(SP, "month_spend", side_effect=sqlite3.OperationalError(secret)), \
                self.assertLogs("line_spend", "WARNING") as logs:
            self.assertEqual(G.turn_gate(self.ctx, "claude-haiku-5-5", 1.0, NOW)[:2], (True, "pass"))
        line = err.getvalue()
        self.assertEqual(line.count("\n"), 1)
        self.assertIn("WARNING line_spend turn_gate failed open (OperationalError)", line)
        self.assertIn("without cap check", line)
        self.assertNotIn(secret, line)  # 只寫錯誤型別，不寫內容
        self.assertNotIn(secret, " ".join(logs.output))
        # 正常算得到帳時不寫
        err2 = io.StringIO()
        with mock.patch.object(sys, "stderr", err2):
            G.turn_gate(self.ctx, "claude-haiku-5-5", 0.0, NOW)
        self.assertEqual(err2.getvalue(), "")

    def capped_client(self):
        seen = []

        def handle(request):
            seen.append(request)
            return httpx.Response(200, json={"ok": True, "text": "好", "finishReason": "stop"})

        return Dsh(httpx.AsyncClient(transport=httpx.MockTransport(handle)), "http://127.0.0.1:9",
                   token="t" * 40), seen

    def test_dsh_task_raises_before_sending(self):
        SP.panel_act(self.ctx.db, "cap_claude", "1", NOW)
        self.spend(5_000_000)
        dsh.set_spend_target(self.ctx)
        client, seen = self.capped_client()
        with self.assertRaises(DshCapped) as caught:
            run(client.task("嗨", "ob-1", profile="main", request_id="r1", author="owner"))
        self.assertEqual(seen, [])
        self.assertFalse(caught.exception.fallback)
        self.assertEqual(caught.exception.error_class, "cap")
        row = self.ctx.db.execute("SELECT value FROM meta WHERE key LIKE 'spend_skips:%'").fetchone()
        self.assertIn("onebrain", row[0])  # 面板「被擋下幾次」看得到

    def test_usage_sink_sets_target(self):
        dsh.set_usage_sink(self.ctx.record_usage)
        self.addCleanup(dsh.set_usage_sink, None)
        self.assertIs(dsh._SPEND_TARGET, self.ctx)  # noqa: SLF001
        dsh.set_usage_sink(None)
        self.assertIsNone(dsh._SPEND_TARGET)  # noqa: SLF001

    def test_gate_model_by_profile(self):
        self.assertEqual(dsh.gate_model("http://x", "main"), "claude-haiku-5-5")
        self.assertEqual(dsh.gate_model("http://x", "backup"), "deepseek-flash")
        self.assertEqual(dsh.BACKUP_GATE_MODEL, xl_errors.BACKUP_MODEL)  # 花費閘門和服務用同一個型號
        dsh._LAST_MODEL[("http://x", "main")] = "claude-sonnet-5-5"  # noqa: SLF001
        self.assertEqual(dsh.gate_model("http://x", "main"), "claude-sonnet-5-5")

    def test_warn_text_says_block_not_switch(self):
        text = SP.warn_text("claude", {"pct": 80, "usd": 64.0, "cap": 80.0})
        self.assertIn("不會換成比較便宜的模型", text)
        self.assertIn("聊天、做事", text)


def fails(cls, **extra):
    return {"ok": False, "error": f"boom {cls}", "error_class": cls, **extra}


class FallbackTests(DbCase):
    """xl_guard.run_turn：主腦出錯才換備援（從 host 入口的測試在 test_dsbackup1）。"""

    def turn(self, main, backup=None, now=NOW, stopped=lambda: False):
        self.calls, self.why = [], None

        def run_main():
            self.calls.append("main")
            return main if isinstance(main, dict) else {"ok": True, "text": main}

        def run_backup(why):
            self.calls.append("backup")
            self.why = why
            return backup if isinstance(backup, dict) else {"ok": True, "text": backup, "backup": True}
        return G.run_turn(run_main, run_backup, db=self.db, sender=OWNER, clock=lambda: now, stopped=stopped)

    def state(self, now=NOW):
        return G.panel_state(self.db, OWNER, self.db, now)["fallback"]

    def test_main_ok_no_backup(self):
        self.assertEqual(self.turn("主腦")["text"], "主腦")
        self.assertEqual(self.calls, ["main"])
        self.assertFalse(self.state()["active"])

    def test_billing_goes_to_backup_then_sticky(self):
        self.assertEqual(self.turn(fails("billing"), "備援")["text"], "備援")
        self.assertEqual(self.calls, ["main", "backup"])
        self.assertEqual(self.why, {"class": "billing", "since": 0.0, "did": []})
        # 探測時間內：直接走備援，不先撞主腦；也知道是從什麼時候開始的
        self.turn("主腦", "備援", now=NOW + 60)
        self.assertEqual(self.calls, ["backup"])
        self.assertEqual(self.why, {"class": "billing", "since": NOW})
        state = self.state(NOW + 60)
        self.assertEqual((state["active"], state["reason"], state["since"]), (True, "billing", NOW))
        self.assertEqual(state["log"][0]["class"], "billing")
        # 探測時間過了：先試主腦，成功就清掉
        self.assertEqual(self.turn("主腦回來了", now=NOW + 31 * 60)["text"], "主腦回來了")
        self.assertEqual(self.calls, ["main"])
        self.assertFalse(G.use_backup_now(self.db, NOW + 31 * 60)[0])
        self.assertFalse(self.state(NOW + 31 * 60)["active"])

    def test_probe_fails_again_keeps_since(self):
        self.turn(fails("billing"), "備援")
        self.turn(fails("billing"), "備援", now=NOW + 31 * 60)
        self.assertEqual(self.calls, ["main", "backup"])
        self.assertEqual(self.state(NOW + 31 * 60)["since"], NOW)
        self.assertTrue(G.use_backup_now(self.db, NOW + 60 * 60)[0])

    def test_backup_broken_while_sticky_tries_main(self):
        self.turn(fails("auth"), "備援")
        with self.assertLogs("xl_guard", "WARNING"):
            self.assertEqual(self.turn("主腦好了", fails("server"), now=NOW + 60)["text"], "主腦好了")
        self.assertEqual(self.calls, ["backup", "main"])
        self.assertFalse(self.state(NOW + 60)["active"])

    def test_probe_minutes_setting(self):
        G.set_option(self.db, OWNER, G.PROBE, "10")
        self.turn(fails("quota"), "備援")
        self.assertTrue(G.use_backup_now(self.db, NOW + 9 * 60)[0])
        self.assertFalse(G.use_backup_now(self.db, NOW + 11 * 60)[0])

    def test_transient_error_only_this_turn(self):
        self.assertEqual(self.turn(fails("rate_limit"), "備援")["text"], "備援")
        self.assertFalse(G.use_backup_now(self.db, NOW + 1)[0])
        self.turn("主腦", "備援", now=NOW + 1)
        self.assertEqual(self.calls, ["main"])

    def test_not_fallback_errors_stay(self):
        for first, why in ((fails("bad_request"), "class"), (fails("down"), "class"), (fails("no_answer"), "unknown"),
                           (fails("limit", aborted=True, tools_called=["pwsh"]), "class"), (fails(""), "class")):
            self.assertIs(self.turn(first, "備援"), first)
            self.assertEqual(self.calls, ["main"])
            self.assertEqual((self.state()["log"][0]["backup"], self.state()["log"][0]["why"]), (False, why))
            self.assertFalse(self.state()["active"])

    def test_silent_model_until_the_turn_limit_is_a_timeout(self):
        self.assertEqual(self.turn(fails("limit", aborted=True), "備援")["text"], "備援")

    def test_cap_error_never_falls_back(self):
        capped = fails("cap", capped=True)
        self.assertIs(self.turn(capped, "備援"), capped)
        self.assertEqual(self.calls, ["main"])
        self.assertEqual(self.state()["log"][0]["why"], "cap")

    def test_backup_also_fails_returns_main_error(self):
        main = fails("billing")
        with self.assertLogs("xl_guard", "WARNING"):
            self.assertIs(self.turn(main, fails("cap", capped=True)), main)
        self.assertEqual(main["backup_error"], "cap")
        row = self.state()["log"][0]
        self.assertEqual((row["class"], row["backup"], row["why"]), ("billing", False, "cap"))
        self.assertFalse(G.use_backup_now(self.db, NOW + 1)[0])  # 備援沒真的接手：下一則照舊先試主腦
        note = G.fail_note(main)
        self.assertIn("帳單", note)
        self.assertIn("上限", note)

    def test_no_backup_key_is_like_no_backup(self):
        main = fails("server")
        self.assertIs(self.turn(main, fails("", no_profile=True)), main)
        self.assertNotIn("backup_error", main)
        self.assertEqual(self.state()["log"], [])
        self.assertEqual(G.fail_note(main), "")

    def test_switch_off(self):
        G.set_option(self.db, OWNER, G.FALLBACK, "off")
        main = fails("billing")
        self.assertIs(self.turn(main, "備援"), main)
        self.assertEqual(self.calls, ["main"])
        self.assertEqual(self.state()["log"], [])

    def test_cancelled_turn_does_not_call_backup(self):
        self.turn(fails("server"), "備援", stopped=lambda: True)
        self.assertEqual(self.calls, ["main"])

    def test_busy_is_not_an_error(self):
        self.turn({"ok": False, "busy": True, "error": "busy"}, "備援")
        self.assertEqual((self.calls, self.state()["log"]), (["main"], []))

    def test_fallback_classes_match_service(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse((BRIDGE / "dsh_service.py").read_text(encoding="utf-8"))
        found = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "OB_FALLBACK_CLASSES"
                                                    for t in node.targets):
                found = {elt.value for elt in node.value.args[0].elts}
        self.assertEqual(found, set(G.FALLBACK_CLASSES))
        self.assertLessEqual(G.STICKY_CLASSES, G.FALLBACK_CLASSES)

    def test_session_and_request_id_shapes(self):
        self.assertEqual(G.backup_session("ob-x1"), "obb-x1")
        self.assertEqual(G.backup_session("custom"), "obb-custom")
        self.assertIsNone(G.backup_request_id(None))
        self.assertLessEqual(len(G.backup_request_id("r" * 200)), 128)


# ---------- dsh_service backup profile ----------
class BackupProfileTests(unittest.TestCase):
    def test_backup_only_with_deepseek_key(self):
        os.environ.setdefault("DSH_LINE_AUDIT_DIR", tempfile.mkdtemp(prefix="dsh-audit-"))
        import test_dsh_service  # noqa: F401,PLC0415  # 先裝 deepseek_harness 替身、指到暫存設定（同 test_dsh_onebrain）
        import dsh_service  # noqa: PLC0415
        with mock.patch.dict(dsh_service._OB_KEYS, {}, clear=True):  # noqa: SLF001
            self.assertNotIn("backup", dsh_service.builtin_profiles())
        with mock.patch.dict(dsh_service._OB_KEYS, {"deepseek": "k"}, clear=True):  # noqa: SLF001
            spec = dsh_service.builtin_profiles()["backup"]
        self.assertEqual((spec.key_source, spec.session_prefix, spec.limited), ("deepseek", "obb-", False))
        self.assertEqual(spec.session_prefix, G.BACKUP_SESSION_PREFIX)
        self.assertIn("deepseek", spec.model)


class GateTests(DbCase):
    def test_tool_gate_setting_is_gone(self):
        """工具門從沒接上，接上會讓她在他引用別人的話時少掉工具：拿掉，不留沒作用的格子。"""
        self.assertNotIn("ob_tool_gate", G.SETTINGS)
        self.assertEqual(G.set_option(self.db, OWNER, "ob_tool_gate", "enforce"), "不認得這個設定。")
        self.assertNotIn("ob_tool_gate", G.panel_state(self.db, OWNER))

    def test_settings_roundtrip(self):
        self.assertEqual(G.setting(self.db, OWNER, G.FALLBACK), "on")
        self.assertEqual(G.setting(self.db, OWNER, G.PROBE), "30")
        self.assertIn("：off", G.set_option(self.db, OWNER, G.FALLBACK, "off"))
        self.assertEqual(G.setting(self.db, OWNER, G.FALLBACK), "off")
        self.assertEqual(G.set_option(self.db, OWNER, G.PROBE, "7"), "不認得這個選項。")
        self.assertEqual(G.set_option(self.db, OWNER, "nope", "1"), "不認得這個設定。")
        self.assertEqual(G.panel_state(self.db, OWNER)[G.FALLBACK], "off")

    def test_reexports(self):
        self.assertEqual(G.AUTHORS, ("owner", "other", "mixed", "unknown"))
        states, aliases = G.outbox_states()
        self.assertEqual(len(states), 6)
        self.assertEqual(aliases["refused"], "blocked")
        self.assertNotIn("sk-ant-api03-" + "a" * 40, G.redact_outgoing("key sk-ant-api03-" + "a" * 40, secrets=[]))


# ---------- 面板 ----------
class PanelTests(unittest.TestCase):
    def test_the_page_has_guard_card_and_route(self):
        import line_control_page  # noqa: PLC0415
        page = line_control_page.PAGE
        self.assertIn("drawGuard(S.guard)", page)
        self.assertNotIn("ob_tool_gate", page)
        for op in ("ob_fallback", "ob_fallback_probe_min"):
            self.assertIn(f'"{op}"', page)
        src = (BRIDGE / "line_web_panel.py").read_text(encoding="utf-8")
        self.assertIn('"guard": xl_guard.panel_state(', src)
        self.assertIn("if op in xl_guard.SETTINGS:", src)


class CleanupTests(DbCase):
    def setUp(self):
        super().setUp()
        saved = dict(line_memcheck._numbers)  # noqa: SLF001
        self.addCleanup(lambda: (line_memcheck._numbers.clear(), line_memcheck._numbers.update(saved)))  # noqa: SLF001

    def test_recall_lex_pct_rename_reads_old_key(self):
        self.assertNotIn("use_gate_recall_pct", line_memcheck.NUMBERS)
        self.assertEqual(line_memcheck.number("use_gate_recall_pct"), line_memcheck.number("recall_lex_pct"))
        line_inner.set_setting(self.db, OWNER, "mc_use_gate_recall_pct", "55")
        line_memcheck.apply(self.db, OWNER)
        self.assertEqual(line_memcheck.number("recall_lex_pct"), 55)
        line_memcheck.set_option(self.db, OWNER, "recall_lex_pct", "60")
        line_memcheck.apply(self.db, OWNER)
        self.assertEqual(line_memcheck.number("recall_lex_pct"), 60)  # 新名字優先

    def test_cn_int_shared_and_safe(self):
        import line_context  # noqa: PLC0415
        self.assertIs(line_context._parse_cn_int, line_cn_num.cn_int)  # noqa: SLF001
        self.assertIs(line_memcheck._cn_int, line_cn_num.cn_int)  # noqa: SLF001
        cases = {"": 0, None: 0, "3": 3, "三": 3, "十": 10, "十二": 12, "二十": 20, "廿五": 25, "卅": 30, "零": 0,
                 "兩": 2, "十十": 0, "abc": 0, "九十九": 99}
        for raw, want in cases.items():
            self.assertEqual(line_cn_num.cn_int(raw), want, raw)
        self.assertFalse(hasattr(line_memcheck, "SELF_WORDS"))
        self.assertFalse(hasattr(line_memcheck, "CHANNEL"))

    def test_weekly_balance_line_label(self):
        src = (BRIDGE / "line_care.py").read_text(encoding="utf-8")
        self.assertIn("備援帳戶餘額（DeepSeek）", src)
        self.assertNotIn('f"DeepSeek 餘額', src)


if __name__ == "__main__":
    unittest.main()

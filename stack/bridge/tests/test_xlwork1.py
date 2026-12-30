"""夥伴工作模式太保守。

1. 換代看上下文實際佔用（dsh_service 回 context_peak），不是每一步加總；換代表記原因、門檻、實際值。
2. 換代便條帶【上一段你做過的事】（實際叫過的工具）；沒用工具、也沒紀錄卻說「看完了」→ 擋下、同會話重做一次。
3. 他在叫她做事時，reply_pacing 不抽「只回一兩個字」。
4. GitHub 唯讀查法：提到 GitHub／commit 那輪帶一次；技能檔不放 token、列出禁止的寫入指令。
全部在記憶體、假時鐘、假大腦；不起 DSH、不打模型。
"""
from __future__ import annotations

import re
import sqlite3
import time
import types
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
import sys  # noqa: E402

if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import test_dsh_onebrain  # noqa: E402,F401  # 先裝好假的 deepseek_harness（同 test_audit1_work）
import dsh_service  # noqa: E402
import settings_doc_rows as R  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_notes  # noqa: E402
import xl_rotate  # noqa: E402
import xl_work  # noqa: E402
import xl_sqlite  # noqa: E402

BASE = "ob-xl-main"
OWNER = "U_owner_fake"
# 叫她做事的幾種說法
WORK_ASKS = ("幫我把整份紀錄看完再告訴我", "你去看一下", "查提交紀錄和排程")


def note(kind, **data):
    return types.SimpleNamespace(payload={"event": {"type": kind, "data": data}}, method="")


class Meter:
    def __init__(self, steps):
        self.steps = list(steps)

    def observe(self, _notification):
        return self.steps.pop(0) if self.steps else None


# ---------- dsh_service 的工具紀錄和上下文最大值 ----------
class ServiceTrace(unittest.TestCase):
    def guard(self, steps=()):
        return dsh_service.TaskGuard(lambda: None, max_seconds=60, max_tools=50, meter=Meter(steps))

    def test_trace_keeps_command_and_result_not_output(self):
        g = self.guard()
        g.observe(note("tool/call/started", toolName="bash", toolCallId="t1",
                       arguments={"command": "gh api repos/cli/cli/commits?per_page=10"}))
        g.observe(note("tool/call/completed", toolCallId="t1", result={"content": "很長的輸出 sk-abcdefghijklmnop"}))
        g.observe(note("tool/call/started", toolName="read_file", toolCallId="t2", arguments={"path": "D:/x/a.md"}))
        g.observe(note("tool/call/completed", toolCallId="t2", isError=True))
        trace = dsh_service.public_trace(g.trace)
        self.assertEqual(trace, [{"tool": "bash", "brief": "gh api repos/cli/cli/commits?per_page=10", "ok": True},
                                 {"tool": "read_file", "brief": "D:/x/a.md", "ok": False}])
        self.assertEqual(len(g.trace), 2)  # 結果事件只標成功／失敗，不另記一筆（既有的 tool_calls 計數照舊）
        self.assertNotIn("輸出", str(trace))

    def test_trace_scrubs_secrets_and_caps(self):
        g = self.guard()
        g.observe(note("tool/call/started", toolName="bash",
                       arguments={"command": "curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz' " + "x" * 400}))
        brief = g.trace[0]["brief"]
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", brief)
        self.assertLessEqual(len(brief), dsh_service.TRACE_BRIEF + 1)
        for i in range(dsh_service.MAX_TRACE + 5):
            g.observe(note("tool/call/started", toolName="bash", arguments={"command": f"echo {i}"}))
        self.assertEqual(len(g.trace), dsh_service.MAX_TRACE)

    def test_peak_input_is_largest_single_step_not_sum(self):
        steps = [{"input": 2000, "cache_read": 30000, "cache_write": 1000},
                 {"input": 500, "cache_read": 34000, "cache_write": 200},
                 {"input": 300, "cache_read": 35000, "cache_write": 0}]
        g = self.guard(steps)
        for _ in steps:
            g.observe(note("message/delta"))
        self.assertEqual(g.peak_input, 35300)  # 加總是 103000，舊算法一定破 60000 門檻


# ---------- 換代門檻、換代表 ----------
def rotation(values=None, db=None, start=(2026, 12, 11, 18, 0, 0)):
    now = [time.mktime(start + (0, 0, -1))]
    cfg = {"ob_rotate_input": 60000, "ob_rotate_hard": 80000, "ob_rotate_quiet": 30, "ob_rotate_rounds": 12}
    cfg.update(values or {})
    rot = xl_rotate.Rotation(db, clock=lambda: now[0], cfg=cfg.get, prefix=lambda: "p")
    return rot, now


def turn(rot, text, result):
    """照 xl_host._run_turn 的順序走一輪。回 (原因, 送出去的 prompt)。"""
    _, why = rot.session(BASE)
    handoff = rot.take_handoff(BASE) if why else ""
    prompt = f"{handoff}\n\n{text}" if handoff else text
    rot.record(BASE, prompt, result)
    rot.note_work(BASE, text, result)
    return why, prompt


# 長的工作輪：9 步工具，每步上下文 3.5 萬（加總 31.5 萬）
WORK_USAGE = {"input": 4500, "cache_read": 300000, "cache_write": 10500, "steps": 9}
GH_TRACE = [{"tool": "bash", "brief": "gh api repos/demo-user/xl/commits?per_page=10", "ok": True},
            {"tool": "bash", "brief": "git -C D:/Buddy log --oneline -n 20", "ok": True},
            {"tool": "memory_search", "brief": "commit", "ok": True}]
WORKED = {"ok": True, "text": "我先看了最近十個 commit，還在看上週三以後的", "usage": WORK_USAGE,
          "context_peak": 35300, "trace": GH_TRACE, "tools_called": ["bash", "bash", "memory_search"]}


class ContextSize(unittest.TestCase):
    def test_uses_context_peak_when_present(self):
        self.assertEqual(xl_rotate.context_size(WORKED), 35300)

    def test_old_service_divides_by_steps(self):
        self.assertEqual(xl_rotate.context_size({"usage": WORK_USAGE}), 315000 // 9)

    def test_single_step_is_the_total(self):
        self.assertEqual(xl_rotate.context_size({"usage": {"input": 70000, "steps": 1}}), 70000)
        self.assertEqual(xl_rotate.context_size({"usage": {"input": 70000}}), 70000)
        self.assertEqual(xl_rotate.context_size(None), 0)

    def test_work_turn_no_longer_forces_rotation(self):
        rot, _ = rotation()
        turn(rot, "幫我把提交紀錄看完", WORKED)
        why, _ = turn(rot, "看完了嗎", {"ok": True, "text": "還沒", "usage": {}})
        self.assertIsNone(why)  # 舊算法：31.5 萬 ≥ 6 萬 → 這裡就換代，進度丟光

    def test_really_big_context_still_rotates_and_is_logged(self):
        db = sqlite3.connect(":memory:")
        rot, now = rotation(db=db)
        turn(rot, "幫我整理報告", {**WORKED, "context_peak": 82000})
        now[0] += 5
        why, _ = turn(rot, "看完了嗎", {"ok": True, "text": "還在看", "usage": {}})
        self.assertEqual(why, "full")
        rows = rot.rotations()
        self.assertEqual(rows[0]["reason"], "full")
        self.assertEqual((rows[0]["threshold"], rows[0]["actual"]), (80000, 82000))
        self.assertEqual(rows[0]["gen"], 1)
        self.assertEqual(rot.log[-1]["threshold"], 80000)  # health 的 rotations 也帶得到
        # 表只存數字和時間
        cols = [c[1] for c in db.execute("PRAGMA table_info(xl_rotation_log)")]
        self.assertEqual(cols, ["at", "base", "gen", "reason", "threshold", "actual"])

    def test_reasons_without_numbers_log_none(self):
        rot, _ = rotation()
        turn(rot, "嗨", {"ok": True, "text": "嗨", "usage": {}})
        rot.request(BASE)
        turn(rot, "再來", {"ok": True, "text": "好", "usage": {}})
        self.assertEqual(rot.rotations()[0]["reason"], "manual")
        self.assertIsNone(rot.rotations()[0]["threshold"])

    def test_waiting_for_quiet_logs_its_threshold(self):
        rot, now = rotation()
        turn(rot, "幫我整理報告", {**WORKED, "context_peak": 72000})
        now[0] += 31 * 60
        self.assertTrue(rot.ready(BASE, rot.due(BASE), *rot.at(BASE)))
        turn(rot, "看完了嗎", {"ok": True, "text": "嗯", "usage": {}})
        self.assertEqual((rot.rotations()[0]["reason"], rot.rotations()[0]["threshold"], rot.rotations()[0]["actual"]),
                         ("input", 60000, 72000))

    def test_log_keeps_only_recent_rows(self):
        db = sqlite3.connect(":memory:")
        rot, now = rotation(db=db)
        with mock.patch.object(xl_rotate, "ROTATION_LOG_KEEP", 3):
            for i in range(6):
                rot.request(BASE)
                now[0] += 1
                turn(rot, f"{i}", {"ok": True, "text": "嗯", "usage": {}})
        self.assertEqual(db.execute("SELECT COUNT(*) FROM xl_rotation_log").fetchone()[0], 3)


# ---------- 便條的工作紀錄 ----------
class WorkNote(unittest.TestCase):
    def test_handoff_lists_what_she_really_ran(self):
        rot, _ = rotation()
        turn(rot, "幫我把提交紀錄看完", WORKED)
        rot.request(BASE)
        why, prompt = turn(rot, "看完了嗎", {"ok": True, "text": "還沒", "usage": {}})
        self.assertEqual(why, "manual")
        self.assertIn("【上一段你做過的事】", prompt)
        self.assertIn("他要你：「幫我把提交紀錄看完」", prompt)
        self.assertIn("你實際做了 2 次", prompt)  # memory_search 不算
        self.assertIn("gh api repos/demo-user/xl/commits?per_page=10", prompt)
        self.assertIn("（成功）", prompt)
        self.assertIn("你最後回：「我先看了最近十個 commit", prompt)
        self.assertNotIn("系統", prompt)  # 第一人稱、不寫幕後字眼
        self.assertTrue(rot.evidence[BASE])  # 便條帶過來的也算紀錄

    def test_asked_but_never_started_is_not_written_as_done(self):
        """沒叫工具就沒有工作紀錄：便條不替她說做過，也不猜他是不是在交代（原話在前面聊的那一段）。"""
        for ask in WORK_ASKS:
            rot, _ = rotation()
            turn(rot, ask, {"ok": True, "text": "好啊我去看看", "usage": {}, "tools_called": []})
            rot.request(BASE)
            _, prompt = turn(rot, "看完了嗎", {"ok": True, "text": "x", "usage": {}})
            self.assertNotIn(xl_rotate.WORK_LABEL, prompt)
            self.assertFalse(rot.evidence.get(BASE))

    def test_chat_only_generation_has_no_work_block(self):
        rot, _ = rotation()
        turn(rot, "我家的狗叫小黑", {"ok": True, "text": "好可愛", "usage": {}, "tools_called": ["memory_search"]})
        rot.request(BASE)
        _, prompt = turn(rot, "嗨", {"ok": True, "text": "嗨", "usage": {}})
        self.assertNotIn("【上一段你做過的事】", prompt)

    def test_work_block_is_not_picked_as_his_fact_next_time(self):
        rot, _ = rotation()
        turn(rot, "幫我把提交紀錄看完", WORKED)
        rot.request(BASE)
        turn(rot, "嗯嗯", {"ok": True, "text": "嗯", "usage": {}})
        rot.request(BASE)
        _, prompt = turn(rot, "嗨", {"ok": True, "text": "嗨", "usage": {}})
        self.assertNotIn("他說過：- 他要你", prompt)
        self.assertNotIn("上一段你做過的事】照實", prompt.split("【延續】")[-1].split("\n\n")[0])

    def test_budget_caps_tool_lines_newest_first(self):
        rot, _ = rotation({"ob_handoff_work": 3})
        many = {**WORKED, "trace": [{"tool": "bash", "brief": f"git show c{i}", "ok": True} for i in range(10)]}
        turn(rot, "查提交紀錄和排程", many)
        rot.request(BASE)
        _, prompt = turn(rot, "看完了嗎", {"ok": True, "text": "x", "usage": {}})
        self.assertIn("git show c9", prompt)
        self.assertNotIn("git show c6", prompt)
        self.assertIn("前面還有 7 次沒列", prompt)

    def test_off_means_no_work_block(self):
        rot, _ = rotation({"ob_handoff_work": "off"})
        turn(rot, "幫我把提交紀錄看完", WORKED)
        rot.request(BASE)
        _, prompt = turn(rot, "看完了嗎", {"ok": True, "text": "x", "usage": {}})
        self.assertNotIn("【上一段你做過的事】", prompt)


# ---------- xl-host 整條流程 ----------
class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class FixedBrain:
    def __init__(self, *results):
        self.results, self.prompts, self.rids = list(results), [], []

    def run(self, turn_):
        if xl_host.is_note_turn(turn_):  # 換代前寫便條那一輪不吃掉排好的回覆
            return {"ok": True, "text": "給接手的我：他叫我看 commit 紀錄", "usage": {}}
        self.prompts.append(turn_["prompt"])
        self.rids.append(turn_["request_id"])
        return dict(self.results.pop(0) if self.results else {"ok": True, "text": "嗯嗯", "usage": {}})


LIE = {"ok": True, "text": "好啦，我全部看完了，都很順利", "tools_called": [], "usage": {}}
HONEST = {"ok": True, "text": "其實我還沒看，我現在去看", "tools_called": [], "usage": {}}
DID_IT = {"ok": True, "text": "看完了，最近十個 commit 都在修換代", "tools_called": ["bash"], "usage": {},
          "trace": [{"tool": "bash", "brief": "gh api repos/a/b/commits", "ok": True}]}


class HostFlow(unittest.TestCase):
    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.clock = Clock()

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def make(self, *results, **settings):
        self.brain = FixedBrain(*results)
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], clock=self.clock)
        self.host.busy_delay = 0.01
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")
        for name, value in settings.items():
            xl_host.set_option(self.db, self.host.sender, name, value)

    def say(self, message_id, text):
        self.host.receive({"channel": "discord", "chat": "room-1", "sender": OWNER, "message_id": message_id,
                           "text": text})
        self.assertTrue(self.host.process_one())
        out = []
        while True:
            items = self.host.take("discord")
            if not items:
                return "".join(out)
            for item in items:
                out.append(item["text"])
                self.host.ack(item["key"], True, None, ids=["1"])

    def test_1206_claims_done_without_tools_is_sent_and_noted(self):
        # 叫她看 → 換代 → 問看完了沒 → 新會話沒用工具就回「看完了」：不擋、不叫她重講，
        # 沒有「做過的事」那一段，時間那行寫著上一則沒有用工具；下一則的時間那行告訴她上一則沒用工具，帳本不替她記事。
        xl_mind.init(self.db)
        self.make({"ok": True, "text": "好我去看", "tools_called": [], "usage": {}}, LIE)
        self.host.life_owner = OWNER
        self.say("1", "幫我把整份紀錄看完再告訴我")
        self.host.rotation.request(xl_host.MAIN_SESSION)
        sent = self.say("2", "看完了嗎")
        self.assertEqual(sent, LIE["text"])
        self.assertEqual(len(self.brain.prompts), 2)
        self.assertIn(xl_notes.NO_TOOLS, self.brain.prompts[1])
        self.assertNotIn(xl_rotate.WORK_LABEL, self.brain.prompts[1])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_mind").fetchone()[0], 0)
        self.say("3", "真的假的")
        self.assertIn(xl_notes.NO_TOOLS, self.brain.prompts[2])

    def test_with_record_claim_is_allowed(self):
        self.make(DID_IT)
        sent = self.say("1", "幫我把提交紀錄看完")
        self.assertIn("看完了", sent)
        self.assertEqual(len(self.brain.prompts), 1)

    def test_evidence_carried_by_handoff_is_allowed(self):
        self.make({**DID_IT, "text": "我先看到第五個"}, LIE)
        self.say("1", "幫我把提交紀錄看完")
        self.host.rotation.request(xl_host.MAIN_SESSION)
        self.say("2", "看完了嗎")
        self.assertEqual(len(self.brain.prompts), 2)  # 便條帶了她做過的紀錄：不擋（她照便條講）
        self.assertIn("gh api repos/a/b/commits", self.brain.prompts[1])

    def test_chat_claim_not_checked(self):
        self.make({"ok": True, "text": "我吃完了", "tools_called": [], "usage": {}})
        self.say("1", "晚餐吃了嗎")
        self.assertEqual(len(self.brain.prompts), 1)

    def test_github_way_is_listed_once_per_session(self):
        """不靠他提到 GitHub：會話開頭就列了檔案在哪（舊字詞表「那個 PR 合了沒」抓不到）。"""
        self.make()
        self.say("1", "昨天那個 PR 合了沒")
        self.assertIn("github-readonly", self.brain.prompts[0])
        self.say("2", "那commit呢")
        self.assertNotIn("github-readonly", self.brain.prompts[1])
        self.host.rotation.request(xl_host.MAIN_SESSION)
        self.say("3", "翻commit歷史")
        self.assertIn("github-readonly", self.brain.prompts[2])  # 新會話重帶


class TaskBrainFields(unittest.TestCase):
    def test_trace_passes_through_task_brain(self):
        payload = {"ok": True, "text": "好", "tools_called": ["bash"], "usage": {}, "context_peak": 1234,
                   "trace": [{"tool": "bash", "brief": "git log", "ok": True}, "壞的"]}
        self.assertEqual(xl_host._work_fields(payload), {"trace": [payload["trace"][0]], "context_peak": 1234})
        self.assertEqual(xl_host._work_fields({"context_peak": True}), {})


class SkillFile(unittest.TestCase):
    TEXT = (BRIDGE.parent / "dsh-skills" / "github-readonly" / "SKILL.md").read_text(encoding="utf-8")

    def test_no_token_in_skill(self):
        self.assertIsNone(re.search(r"gh[pousr]_[A-Za-z0-9]{10,}|github_pat_|GH_TOKEN=|GITHUB_TOKEN=", self.TEXT))

    def test_lists_read_and_forbidden(self):
        note = self.TEXT.split("\n---\n")[-1].strip()
        for allowed in ("gh repo view", "gh api repos/", "gh pr view", "gh pr list", "git log", "git show", "git diff"):
            self.assertIn(allowed, note)
        for banned in ("git push", "gh issue create", "gh pr create", "-X POST", "gh repo create", "gh auth"):
            self.assertIn(banned, note.split("不准做")[1])
        self.assertTrue(note.startswith("【工具】"))
        self.assertLess(len(note), 1600)


class Settings(unittest.TestCase):
    def test_new_keys_are_documented(self):
        for key in ("ob_handoff_work", "ob_github_skill"):
            label, _choices, _default = xl_host.SETTINGS[key]
            self.assertEqual(R.ROWS[key][1], label)
            self.assertIn(key, xl_host.HINTS)
        self.assertEqual(xl_host.SETTINGS["ob_handoff_work"][2], str(xl_rotate.KNOBS["ob_handoff_work"]))


if __name__ == "__main__":
    unittest.main()

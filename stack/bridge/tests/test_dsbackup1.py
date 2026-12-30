"""主腦（Claude）出錯時由備援（DeepSeek）接手。從 xl-host 的入口測：host.receive → process_one → take。

大腦服務是假的 HTTP /task（真的走 DshTaskBrain 的連線、欄位轉換），模型不叫、不花錢；記憶體資料庫、假 id。
- 八種可以換的錯各一次，他都收到一則回話；主腦成功時備援 0 次；恢復後下一次探測就回主腦；
  開關關掉、沒 DeepSeek 金鑰＝和以前一樣；兩邊都失敗他看得到一句；主腦到每月上限只擋不換。
- 換過去、換回來都是同一個她（原話、做過的事、她知道現在用哪個大腦）。
- 主腦那輪已經動過手（寫檔、操作電腦…）就不整輪重跑；只是查東西、沒動手、下一則新訊息照樣換。
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import dsh  # noqa: E402
import line_care  # noqa: E402
import line_context  # noqa: E402
import line_spend  # noqa: E402
import xl_after  # noqa: E402
import xl_errors  # noqa: E402
import xl_guard  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_turn  # noqa: E402
import xl_work  # noqa: E402
import xl_sqlite  # noqa: E402

OWNER = "U_owner_fake_dsb"
NOW = 1_766_000_000.0


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def ok(text, **extra):
    return 200, {"ok": True, "text": text, "model": "m", "usage": {}, **extra}


def bad(cls, code=502, **extra):
    return code, {"ok": False, "error": f"boom {cls}", "error_class": cls, **extra}


class FakeService:
    """假的大腦服務：answer[profile]＝(狀態碼, 內容)，或吃請求 body 的函式；seen 記下每一次請求。"""

    def __init__(self):
        self.answer = {"main": ok("主腦回的"), "backup": ok("備援回的")}
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append(body)
                answer = outer.answer.get(body["profile"]) or (
                    400, {"ok": False, "error": "unknown profile; legal values: main, limited"})
                code, payload = answer(body) if callable(answer) else answer
                data = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def profiles(self):
        return [body["profile"] for body in self.seen]


class HostCase(unittest.TestCase):
    def setUp(self):
        self.service = FakeService()
        self.addCleanup(self.service.close)
        self.db = xl_sqlite.connect(":memory:")
        self.addCleanup(self.db.close)
        self.clock = Clock()
        self.usage = []
        self.host = self.new_host()
        dsh._LAST_MODEL.clear()  # noqa: SLF001
        self.addCleanup(dsh._LAST_MODEL.clear)  # noqa: SLF001
        patch = mock.patch.object(xl_guard.xl_errors, "backoff", return_value=0.0)  # 重送前的等待另外測
        patch.start()
        self.addCleanup(patch.stop)
        self.count = 0

    def new_host(self):
        turn = xl_turn.TurnFlow(db=self.db, after_answer=xl_after.Writer(self.db, clock=self.clock), clock=self.clock,
                                finish=lambda text, **kw: {"bubbles": [text], "text": text},
                                report_usage=self.usage.append)
        host = xl_host.Host(xl_host.DshTaskBrain(self.service.url, token="t" * 40, timeout=10), db=self.db,
                            owner_ids=[OWNER], turn=turn, clock=self.clock)
        host.busy_delay = 0.01
        xl_life.set_option(self.db, host.sender, "life_on", "off")
        self.addCleanup(host.stop)
        return host

    def say(self, text, **more):
        """他說一句，回她送出來的泡泡。"""
        self.count += 1
        self.service.seen.clear()
        self.host.receive({"channel": "discord", "chat": "room-1", "sender": OWNER,
                           "message_id": f"m{self.count}", "text": text, **more})
        self.host.process_one()
        out = []
        while True:
            batch = self.host.take("discord")
            if not batch:
                return out
            for bubble in batch:
                out.append(bubble["text"])
                self.host.ack(bubble["key"], True)

    def state(self):
        return xl_guard.fallback_state(self.db, self.clock())


class BackupTurn(HostCase):
    def test_every_fallback_error_gets_one_answer(self):
        for kind in sorted(xl_guard.FALLBACK_CLASSES):
            with self.subTest(kind):
                self.service.answer["main"] = bad(kind)
                self.assertEqual(self.say("在嗎"), ["備援回的"])
                calls = self.service.profiles()
                self.assertEqual(calls.count("backup"), 1)
                self.assertEqual(calls[0], "main")
                self.assertEqual(self.state()["reason"], kind)
                # 好了就回主腦（一時好不了的要等探測時間過）
                self.service.answer["main"] = ok("主腦回的")
                self.clock.t += 31 * 60
                self.assertEqual(self.say("好了嗎"), ["主腦回的"])
                self.assertNotIn("backup", self.service.profiles())
                self.assertFalse(self.state()["active"])

    def test_the_backup_is_her_too(self):
        """備援 DeepSeek Flash 也是她本人：他講清楚的動作，換成備援回也照做，不用再按一次。"""
        self.service.answer["main"] = bad(sorted(xl_guard.FALLBACK_CLASSES)[0])
        self.say("把 a.txt 改成 5 行", authz={"block": "【本輪授權 #ab12】動作：修改｜目標：D:\\x\\a.txt（他的原話：「把 a.txt 改成 5 行」）",
                                          "tail": "（記得）"})
        prompts = {turn["profile"]: turn["prompt"] for turn in self.service.seen}
        self.assertIn("動作：修改", prompts["main"])
        self.assertIn("動作：修改", prompts["backup"])
        self.assertNotIn("【本輪授權 #ab12】無", prompts["backup"])

    def test_main_ok_never_calls_backup(self):
        for text in ("早安", "今天好熱", "晚餐吃什麼"):
            self.assertEqual(self.say(text), ["主腦回的"])
            self.assertEqual(self.service.profiles(), ["main"])

    def test_sticky_skips_main_until_probe(self):
        self.service.answer["main"] = bad("billing")
        self.say("一")
        self.clock.t += 60
        self.assertEqual(self.say("二"), ["備援回的"])
        self.assertEqual(self.service.profiles(), ["backup"])

    def test_backup_has_its_own_session_and_request_id(self):
        self.service.answer["main"] = bad("server")
        self.say("在嗎")
        main, backup = self.service.seen[0], self.service.seen[-1]
        self.assertTrue(main["session_id"].startswith("ob-xl-main"))
        self.assertTrue(backup["session_id"].startswith("obb-xl-main"))
        self.assertEqual(backup["request_id"], xl_guard.backup_request_id(main["request_id"]))
        self.assertIn("在嗎", backup["prompt"])

    def test_busy_server_goes_straight_to_backup(self):
        """引擎自己已經重試過 6 次：有備援時這裡不再外加重送。"""
        self.service.answer["main"] = bad("server")
        self.assertEqual(len(self.say("在嗎")), 1)
        self.assertEqual(self.service.profiles(), ["main", "backup"])

    def test_busy_server_is_retried_when_there_is_no_backup(self):
        for setup in ("off", "no key"):
            with self.subTest(setup):
                if setup == "off":
                    xl_guard.set_option(self.db, self.host.sender, xl_guard.FALLBACK, "off")
                else:
                    xl_guard.set_option(self.db, self.host.sender, xl_guard.FALLBACK, "on")
                    self.service.answer = {"main": bad("server"), "backup": None}
                    self.say("先發現沒有備援")
                answers = [bad("server"), bad("server"), ok("主腦回的")]
                self.service.answer["main"] = lambda _body, left=answers: left.pop(0)
                self.assertEqual(self.say("在嗎"), ["主腦回的"])
                self.assertEqual(self.service.profiles(), ["main"] * 3)

    def test_both_fail_he_sees_why(self):
        self.service.answer = {"main": bad("billing"), "backup": bad("server")}
        bubbles = self.say("在嗎")
        self.assertEqual(len(bubbles), 1)
        self.assertIn("帳單", bubbles[0])
        self.assertIn("備援也沒回成", bubbles[0])
        self.assertFalse(self.state()["active"])
        self.assertFalse(self.state()["log"][0]["backup"])

    def plain_failure(self):
        """沒有備援時他看到的（和改之前一樣的那一句）。"""
        xl_guard.set_option(self.db, self.host.sender, xl_guard.FALLBACK, "off")
        self.service.answer["main"] = bad("billing")
        out = self.say("在嗎")
        self.assertEqual(self.service.profiles(), ["main"])
        xl_guard.set_option(self.db, self.host.sender, xl_guard.FALLBACK, "on")
        return out

    def test_switch_off_and_no_key_behave_as_before(self):
        before = self.plain_failure()
        self.assertEqual(len(before), 1)
        self.assertNotIn("備援", before[0])
        self.assertEqual(self.state()["log"], [])
        self.service.answer["backup"] = None  # 沒存 DeepSeek 金鑰：服務沒有這個 profile
        self.assertEqual(self.say("在嗎"), before)
        self.assertEqual(self.state()["log"], [])
        self.assertFalse(self.state()["active"])

    def test_other_peoples_and_test_turns_do_not_switch(self):
        self.service.answer["main"] = bad("billing")
        self.host.think({"request_id": "t1", "text": "測試", "author": "owner", "channel": "t", "chat": "t",
                         "sender": OWNER}, test=True)
        self.assertNotIn("backup", self.service.profiles())

    def test_usage_of_both_sides_is_recorded(self):
        self.service.answer["main"] = bad("billing", usage={"prompt_tokens": 5}, model="claude-haiku-5-5")
        self.service.answer["backup"] = ok("備援回的", usage={"prompt_tokens": 7}, model="deepseek-flash")
        self.say("在嗎")
        self.assertEqual(sorted(u["model"] for u in self.usage), ["claude-haiku-5-5", "deepseek-flash"])


def used(*calls):
    """假的工具紀錄：(工具名, 指令或路徑)。"""
    return {"tools_called": [tool for tool, _ in calls], "tool_calls": len(calls),
            "trace": [{"tool": tool, "brief": brief, "ok": True} for tool, brief in calls]}


class NeverTwice(HostCase):
    """主腦那輪已經動過手，就不整輪重跑；四種正常情況不能被它擋到。"""

    def test_acted_turn_is_not_run_again(self):
        for calls in ([("mcp__mylog__say_to_him", "")], [("write", "D:/x/note.md")], [("mcp__windows__Click", "")],
                      [("pwsh", "New-Item a.txt")], [("read", "a.txt"), ("edit", "a.txt")], [("remember", "")]):
            with self.subTest(calls=calls):
                self.service.answer["main"] = bad("server", **used(*calls))
                bubbles = self.say("幫我把筆記整理好")
                self.assertEqual(self.service.profiles(), ["main"])
                self.assertEqual(len(bubbles), 1)
                self.assertIn("只做到一半", bubbles[0])
                self.assertIn("模型那邊出錯", bubbles[0])
                self.assertNotIn("再傳一次，我就重弄", bubbles[0])
                self.assertEqual((self.state()["log"][0]["class"], self.state()["log"][0]["why"]), ("server", "acted"))

    def test_a_no_tool_at_all_switches(self):
        self.service.answer["main"] = bad("timeout")
        self.assertEqual(self.say("在嗎"), ["備援回的"])

    def test_b_only_looking_things_up_switches(self):
        for calls in ([("mcp__memory__memory_search", "生日")], [("web_search", "天氣")], [("mcp__webread__fetch", "https://a.b")],
                      [("mcp__ghread__gh_commits", "")], [("read", "D:/x/a.md"), ("grep", "TODO")],
                      [("pwsh", "Get-ChildItem D:/x | Select-Object Name")], [("mcp__mylog__my_log", "")], [("mcp__mylog__mind_note", "")]):
            with self.subTest(calls=calls):
                self.service.answer["main"] = bad("server", **used(*calls))
                self.assertEqual(self.say("幫我查一下"), ["備援回的"])

    def test_c_next_message_after_an_acted_turn_switches(self):
        self.service.answer["main"] = bad("server", **used(("write", "a.md")))
        self.say("幫我寫檔")
        self.service.answer["main"] = bad("server")
        self.assertEqual(self.say("在嗎"), ["備援回的"])

    def test_backup_that_acted_is_not_followed_by_main(self):
        self.service.answer = {"main": bad("billing"), "backup": ok("備援回的")}
        self.say("一")
        self.service.answer = {"main": ok("主腦回的"), "backup": bad("server", **used(("write", "a.md")))}
        bubbles = self.say("幫我寫檔")
        self.assertEqual(self.service.profiles(), ["backup"])
        self.assertIn("只做到一半", bubbles[0])


class OnlyLooks(unittest.TestCase):
    def test_commands(self):
        for text in ("git log --oneline -5", 'git -C "D:/a b" show HEAD', "Get-Content a.txt -Tail 5 | Select-String x",
                     'rg "a|b" src', "ls -la ; cat x.md", "cd D:/x && git status", "dir 2>$null", "gh pr list",
                     "(Get-Content a.json | ConvertFrom-Json)", "Get-Process | Where-Object { $_.CPU -gt 10 }"):
            self.assertTrue(xl_work._only_looks(text), text)  # noqa: SLF001
        for text in ("", "rm a.txt", "git push", "git log > a.txt", "cat a.txt ; Remove-Item a.txt", "python run.py",
                     "Get-ChildItem | ForEach-Object { Remove-Item $_ }", "[IO.File]::Delete('a')", "gh pr merge 3",
                     "Get-Content " + "a" * 150 + "…", "Get-ChildItem | Where-Object { Remove-Item x }",
                     "echo $(rm a)", "(Get-Item a).Delete()"):
            self.assertFalse(xl_work._only_looks(text), text)  # noqa: SLF001

    def test_unknown_or_full_trace_counts_as_acted(self):
        self.assertTrue(xl_work.acted({"tool_calls": 2}))
        self.assertTrue(xl_work.acted({"tools_called": ["pwsh"]}))
        self.assertTrue(xl_work.acted(used(*[("pwsh", "ls")] * 40)))
        self.assertFalse(xl_work.acted(used(*[("pwsh", "ls")] * 3)))
        self.assertFalse(xl_work.acted({}))


class MonthlyCap(HostCase):
    """Claude 到每月上限＝照舊只擋不換，說明原因；不會被當成備援壞掉。"""

    def test_claude_cap_blocks_and_says_so(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"LINE_EVAL_USAGE": os.path.join(folder, "eval.jsonl")}):
            archive = line_context.LineContext(os.path.join(folder, "archive.sqlite3"))
            try:
                line_spend.panel_act(archive.db, "cap_claude", "1", time.time())
                with archive.db:
                    archive.db.execute(
                        "INSERT INTO usage (ts, model, prompt, cached, completion, purpose, cached_known) "
                        "VALUES (?, 'claude-haiku-5-5', 0, 0, 5000000, 'ob-chat', 1)", (time.time(),))
                dsh.set_spend_target(archive)
                bubbles = self.say("在嗎")
            finally:
                dsh.set_spend_target(None)
                archive.db.close()
        self.assertEqual(self.service.seen, [])  # 兩邊都沒叫
        self.assertEqual(len(bubbles), 1)
        self.assertIn("上限", bubbles[0])
        self.assertNotIn("備援也沒回成", bubbles[0])
        self.assertEqual((self.state()["log"][0]["class"], self.state()["log"][0]["why"]), ("cap", "cap"))


class SameHer(HostCase):
    """換過去、換回來都是同一個她。假模型只「記得」送進同一個會話 id 的東西，答得出＝真的有帶到。"""

    def setUp(self):
        super().setUp()
        self.memory = {}
        self.broken = ""
        self.service.answer = {"main": self.model, "backup": self.model}

    def model(self, body):
        if body["profile"] == "main" and self.broken:
            return bad(self.broken)
        seen = self.memory.setdefault(body["session_id"], [])
        seen.append(body["prompt"])
        text = "\n".join(seen)
        asked = body["prompt"].rsplit("\n\n", 1)[-1]
        if "叫什麼" in asked or "哪裡" in asked:
            reply = "、".join(w for w in ("麻糬", "花蓮", "綠色") if w in text) or "我不知道"
        else:
            reply = "好，記住了"
        return ok(reply)

    def prompts(self, profile):
        return [b["prompt"] for b in self.service.seen if b["profile"] == profile]

    def test_remembers_across_and_back(self):
        self.say("我養的貓叫麻糬")
        self.broken = "server"
        self.assertEqual(self.say("我的貓叫什麼"), ["麻糬"])  # 備援答得出主腦時說的
        self.say("我下禮拜要去花蓮")
        sent = self.prompts("backup")[-1]
        self.assertNotIn("前面的聊天】", sent)  # 備援的會話自己記得，不重帶
        self.assertNotIn("你現在用的大腦", sent)  # 同一個原因只講一次
        self.broken = ""
        self.clock.t += xl_guard.BUSY_SECONDS + 1  # 連兩則伺服器錯：3 分鐘後才再試主腦
        self.assertEqual(self.say("我剛剛說要去哪裡"), ["麻糬、花蓮"])  # 換回主腦，備援期間說的也答得出
        back = self.prompts("main")[-1]
        self.assertIn("你是用備援的 DeepSeek 跟他聊的", back)
        self.assertEqual(back.count("我的貓叫什麼"), 1)  # 主腦那次沒回成的不重複
        self.say("好喔")
        self.assertNotIn("中間那段聊天", self.prompts("main")[-1])
        self.broken = "server"
        self.say("我喜歡綠色")  # 第二次換過去：只補備援還沒看過的
        sent = self.prompts("backup")[-1]
        self.assertIn("好喔", sent)
        self.assertNotIn("我養的貓叫麻糬", sent)

    def test_she_is_told_which_brain_why_and_since(self):
        self.broken = "quota"
        self.say("早安")
        fact = self.prompts("backup")[-1]
        self.assertIn("額度用完", fact)
        self.assertIn("備援的 DeepSeek", fact)

    def test_what_she_looked_up_is_not_forgotten(self):
        self.service.answer["main"] = bad("server", tools_called=["web_search"])
        self.say("查一下天氣")
        self.assertIn("你已經用過：web_search", self.prompts("backup")[-1])

    def test_a_picture_the_backup_cannot_see_is_said_so(self):
        photo = {"attachments": [{"name": "a.png", "mime": "image/png", "path": "C:/tmp/a.png"}]}
        self.say("你看", **photo)
        self.assertNotIn("看不到圖片", self.prompts("main")[-1])
        self.broken = "server"
        self.say("嗨")
        self.assertNotIn("看不到圖片", self.prompts("backup")[-1])  # 沒傳圖就不提
        self.say("你看", **photo)
        self.assertNotIn("看不到圖片", self.prompts("backup")[-1])  # 真的試過，看得到
        with mock.patch.object(xl_host.xl_errors, "BACKUP_SEES_IMAGES", False):
            self.say("那這張", **photo)
        self.assertIn("看不到圖片", self.prompts("backup")[-1])  # 換成看不了圖的型號時照樣會說

    def test_work_done_on_the_backup_comes_back(self):
        self.broken = "server"
        work = [{"tool": "write", "brief": "D:/tmp/list.txt", "ok": True}]
        self.service.answer["backup"] = ok("整理好了", tools_called=["write"], trace=work)
        self.say("幫我整理清單存成檔案")
        self.broken = ""
        self.say("弄好了嗎")
        self.assertIn("D:/tmp/list.txt", self.prompts("main")[-1])

    def test_new_chat_starts_clean_on_both_sides(self):
        self.say("我養的貓叫麻糬")
        self.host.rotate()
        self.broken = "server"
        self.say("嗨")
        self.assertNotIn("麻糬", self.prompts("backup")[-1])

    def test_rolled_back_part_is_not_carried_over(self):
        self.say("好的那句")
        self.clock.t += 100
        self.say("被退回的那句")
        self.host.rotation.force(xl_host.MAIN_SESSION, 1, NOW + 50)
        self.broken = "server"
        self.say("嗨")
        sent = self.prompts("backup")[-1]
        self.assertIn("好的那句", sent)
        self.assertNotIn("被退回的那句", sent)

    def test_after_a_restart_the_kept_turns_are_used(self):
        self.say("我養的貓叫麻糬")
        self.clock.t += 60
        self.host = self.new_host()
        self.broken = "server"
        self.assertEqual(self.say("我的貓叫什麼"), ["麻糬"])
        self.say("我下禮拜要去花蓮")
        self.clock.t += 60
        self.host = self.new_host()  # 備援期間重開，換回主腦一樣補得到
        self.broken = ""
        self.assertIn("花蓮", self.say("我要去哪裡")[0])

    def test_after_a_restart_the_archive_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.sqlite3"
            self.say("我養的貓叫麻糬")
            rid = self.db.execute("SELECT rid FROM xl_after").fetchone()[0]
            ids = xl_after.message_ids(rid)
            with sqlite3.connect(path) as arc:
                arc.execute("CREATE TABLE archive (msg_id TEXT PRIMARY KEY, chat_id TEXT, role TEXT, content TEXT, ts INT)")
                arc.execute("INSERT INTO archive VALUES (?, 'c', 'user', '我養的貓叫麻糬', 1)", (ids["user"],))
            arc.close()
            self.db.execute("UPDATE xl_after SET prompt=NULL, answer=NULL, state='done'")
            self.clock.t += 60
            self.host = self.new_host()
            self.host.archive = path
            self.broken = "server"
            self.assertEqual(self.say("我的貓叫什麼"), ["麻糬"])


class HeCanSeeIt(HostCase):
    """設定頁、/health 看得到現在用備援、原因、從什麼時候；額度、帳單、金鑰用 Discord 說一次，恢復前不重複。"""

    def setUp(self):
        super().setUp()
        self.sent = []

        async def deliver(channel, owner, text):
            self.sent.append((owner, text))
        self.care = line_care.Care(types.SimpleNamespace(db=self.db, webui=None, deliver=deliver,
                                                         hold=lambda *a: self.sent.append(a)))

    def tick(self):
        with mock.patch.object(line_care, "enabled", return_value=True), \
                mock.patch.object(line_care.line_deliver, "standby_on", return_value=False), \
                mock.patch.object(xl_guard, "_now", lambda now: self.clock() if now is None else float(now)):
            asyncio.run(self.care.backup_warn(OWNER))

    def broken(self, kind):
        self.service.answer["main"] = bad(kind) if kind else ok("主腦回的")

    def test_told_once_until_it_recovers(self):
        self.broken("quota")
        self.say("嗨")
        self.tick()
        self.say("在嗎")
        self.clock.t += 31 * 60  # 探測主腦還是不行
        self.say("還在嗎")
        self.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("額度用完", self.sent[0][1])
        self.assertIn(time.strftime("%m/%d %H:%M", time.localtime(NOW)), self.sent[0][1])
        self.broken("")
        self.clock.t += 31 * 60
        self.assertEqual(self.say("好了嗎"), ["主腦回的"])
        self.broken("auth")
        self.say("嗨")
        self.tick()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("金鑰被拒", self.sent[1][1])

    def test_short_errors_are_not_announced(self):
        for kind in ("server", "timeout", "network", "rate_limit", "startup"):
            self.broken(kind)
            self.say("嗨")
            self.tick()
        self.assertEqual(self.sent, [])

    def test_health_and_panel_say_why_and_since_when(self):
        self.say("嗨")
        self.assertNotIn("backup_brain", self.host.health())
        self.broken("billing")
        self.say("嗨")
        self.clock.t += 300
        self.say("嗨")
        since = time.strftime("%Y-%m-%d %H:%M", time.localtime(NOW))
        self.assertEqual(self.host.health()["backup_brain"], {"reason": "billing", "label": "帳單／餘額", "since": since})
        state = types.SimpleNamespace(db=self.db, workers=[], channels={}, dsh=None)
        with mock.patch.object(xl_guard.time, "time", self.clock):
            page = asyncio.run(app.health(types.SimpleNamespace(app=types.SimpleNamespace(state=state))))
        self.assertEqual((page["status"], page["backup_brain"]["since"]), ("ok", since))
        shown = xl_guard.panel_state(self.db, self.host.sender, now=self.clock())["fallback"]
        self.assertEqual((shown["active"], shown["reason"], shown["since"]), (True, "billing", NOW))
        self.broken("")
        self.clock.t += 31 * 60
        self.say("嗨")
        self.assertNotIn("backup_brain", self.host.health())

    def test_log_says_whether_it_switched(self):
        notes = [xl_guard.log_note(row) for row in (
            {"backup": True}, {"backup": False}, {"backup": False, "why": "cap"}, {"backup": False, "why": "quota"})]
        self.assertEqual(notes, ["", "備援也沒回成", "沒有換：到每月花費上限", "備援也沒回成：額度用完"])


class NoAnswer(HostCase):
    """模型順利結束、可是一個字都沒有。同一個會話再請她回一次；還是沒有就照失敗處理，他都看得到東西。"""

    def replies(self, profile, *answers):
        left = list(answers)
        self.service.answer[profile] = lambda body: left.pop(0) if len(left) > 1 else left[0]

    def test_asks_once_more_in_the_same_session(self):
        self.replies("main", ok("", finishReason="completed", usage={"input": 9, "output": 2}),
                     ok("剛剛恍神了 怎麼了", usage={"input": 11, "output": 5}))
        with self.assertLogs("line.xl_host", "WARNING") as logs:
            self.assertEqual(self.say("在嗎"), ["剛剛恍神了 怎麼了"])
        first, again = self.service.seen
        self.assertEqual((first["profile"], again["profile"]), ("main", "main"))
        self.assertEqual(first["session_id"], again["session_id"])
        self.assertNotEqual(first["request_id"], again["request_id"])  # 同一個 id 服務會直接回存下的空結果
        self.assertEqual(again["prompt"], xl_host.EMPTY_NOTE)
        line = next(l for l in logs.output if "empty reply" in l)
        self.assertIn("finish=completed", line)
        self.assertNotIn("在嗎", line)
        self.assertEqual(len(self.usage), 2)  # 空的那次也記帳
        self.assertFalse(self.state()["active"])

    def test_still_empty_goes_to_backup(self):
        self.service.answer["main"] = ok("")
        self.assertEqual(self.say("在嗎"), ["備援回的"])
        self.assertEqual(self.service.profiles(), ["main", "main", "backup"])
        self.assertEqual(self.state()["log"][0]["class"], "empty")
        self.service.answer["main"] = ok("主腦回的")
        self.assertEqual(self.say("哈囉"), ["主腦回的"])  # 只換這一則
        self.assertEqual(self.service.profiles(), ["main"])

    def engine_says_empty(self, **more):
        """真的 DSH 引擎碰到空回覆：自己重試幾次，再當錯誤丟出來。"""
        text = 'model "claude-haiku-5-5" returned a completed response with no content'
        return 502, {"ok": False, "error": text, "error_class": xl_errors.classify_error({"message": text}),
                     "finishReason": "error", **more}

    def test_engine_gave_up_on_empty_goes_to_backup(self):
        self.service.answer["main"] = self.engine_says_empty()
        self.assertEqual(self.say("在嗎"), ["備援回的"])
        self.assertEqual(self.service.profiles(), ["main", "backup"])  # 引擎已經重試過，不再多問一次
        self.assertEqual(self.state()["log"][0]["class"], xl_guard.EMPTY)

    def test_engine_empty_after_acting_does_not_switch(self):
        self.service.answer["main"] = self.engine_says_empty(**used(("write", "a.md")))
        self.assertEqual(len(self.say("幫我把筆記整理好")), 1)
        self.assertEqual(self.service.profiles(), ["main"])

    def test_other_errors_that_mention_content_are_not_empty(self):
        for text, kind in (("400 messages: text content blocks must be non-empty", "invalid"),
                           ("HTTP 500 upstream returned no content", "server"), ("connection error: empty reply", "network")):
            with self.subTest(text=text):
                self.assertEqual(xl_errors.classify_error(text), kind)

    def test_both_empty_he_still_sees_one_line(self):
        self.service.answer = {"main": ok(""), "backup": ok("  ")}
        bubbles = self.say("在嗎")
        self.assertEqual(self.service.profiles(), ["main", "main", "backup", "backup"])
        self.assertEqual(len(bubbles), 1)
        self.assertIn("主腦：沒有給出回覆；備援也沒回成：沒有給出回覆", bubbles[0])

    def test_no_backup_he_still_sees_one_line(self):
        self.service.answer = {"main": ok("")}
        bubbles = self.say("在嗎")
        self.assertEqual(len(bubbles), 1)
        self.assertIn("沒回成", bubbles[0])

    def test_acted_then_empty_is_not_run_again(self):
        self.service.answer["main"] = ok("", **used(("write", "a.md")))
        bubbles = self.say("幫我把筆記整理好")
        self.assertEqual(self.service.profiles(), ["main", "main"])
        self.assertEqual(self.service.seen[1]["prompt"], xl_host.EMPTY_NOTE)  # 只請她把話說出來，沒有重送他那句
        self.assertEqual(len(bubbles), 1)
        self.assertIn("有做完", bubbles[0])

    def test_acted_then_speaks_keeps_what_she_did(self):
        self.replies("main", ok("", **used(("write", "a.md"))), ok("整理好了"))
        self.assertEqual(self.say("幫我把筆記整理好"), ["整理好了"])
        row = self.db.execute("SELECT outcome, tools FROM ob_work").fetchone()
        self.assertEqual(row[0], "done")
        self.assertIn("write", row[1])

    def test_choosing_silence_or_only_a_reaction_is_not_empty(self):
        for text in ("[SILENT]", "[REACT:❤️]"):
            with self.subTest(text=text):
                self.service.answer["main"] = ok(text)
                self.say("晚安")
                self.assertEqual(self.service.profiles(), ["main"])


class PickedBrain(HostCase):
    """從 host 入口走到大腦服務：不分聊天還是工作，都是同一個模型。"""

    def test_no_turn_asks_for_another_brain(self):
        for text in ("今天好熱", "幫我在桌面建一個 a.txt 檔", "你剛剛做了什麼？"):
            self.assertEqual(self.say(text), ["主腦回的"])
            self.assertEqual(["brain" in body for body in self.service.seen], [False], text)

    def test_deepseek_knows_it_cannot_see_the_picture(self):
        picture = {"attachments": [{"name": "cat.png", "mime": "image/png", "path": "cat.png"}]}
        with mock.patch.object(xl_host.ob_brain, "effective", return_value=("deepseek-flash", "low")):
            self.say("你看", **picture)
            self.assertNotIn("DeepSeek 看不到圖片", self.service.seen[-1]["prompt"])  # 現在的型號看得到
            with mock.patch.object(xl_host.xl_errors, "BACKUP_SEES_IMAGES", False):
                self.say("你看", **picture)
            self.assertIn("DeepSeek 看不到圖片", self.service.seen[-1]["prompt"])
            self.say("晚安")
            self.assertNotIn("DeepSeek 看不到圖片", self.service.seen[-1]["prompt"])


if __name__ == "__main__":
    unittest.main()

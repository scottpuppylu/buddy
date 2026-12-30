"""聊天、做事、醒來接在同一段對話。

不連 DSH、不打線上埠、不花錢：引擎用替身，windows-mcp 用替身，資料庫在系統暫存區。"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_dsh_onebrain as tob  # noqa: E402  # 先裝好 deepseek_harness 替身
import test_xl_shot as shot  # noqa: E402

import discord_media  # noqa: E402
import dsh_service  # noqa: E402
import guard_events  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_after  # noqa: E402
import xl_guard  # noqa: E402
import xl_handoff  # noqa: E402
import xl_host  # noqa: E402
import xl_notes  # noqa: E402
import xl_rotate  # noqa: E402
import xl_idle  # noqa: E402
import xl_round  # noqa: E402
import xl_shot  # noqa: E402


from tests.test_integ_i2_handoff import BASE, OWNER, Base, SessionBrain  # noqa: E402


class OneBrain(SessionBrain):
    """每個會話記自己的上下文；醒來那輪回 WOKE、可以說用過什麼工具；size＝引擎回報這一輪讀進去多少。"""
    profile = "main"
    WOKE = "把昨天那篇貓的筆記補完了"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.size, self.hold, self.inside = 1000, None, threading.Event()

    def run(self, turn):
        out = super().run(turn)
        if turn.get("round") == "wake":
            self.inside.set()
            if self.hold:
                self.hold.wait(5)
            if out.get("ok"):
                out = {**out, "text": self.WOKE, "tools_called": ["write_file"], "usage": {"input_tokens": 5}}
        return {**out, "context_peak": self.size}


class OneTalk(Base):
    """醒來接在和他聊的那段對話裡。"""
    settings = {}

    def make(self, brain=None):
        super().make(brain or OneBrain())
        xl_after.init(self.db)
        xl_idle.init(self.db)
        self.woke = 0

    def wake(self, facts="現在：\n- 現在 15:00", kind="wake", tick=600):
        self.clock.tick(tick)
        self.woke += 1
        return self.host.wake({"wake_id": f"w{self.woke}", "kind": kind, "facts": facts})

    def test_wake_goes_on_in_the_chat_session_and_chat_goes_on_after_it(self):
        self.make()
        self.say("我養的烏龜叫慢慢")
        got = self.wake()
        self.say("在幹嘛")
        chat, woke, back = self.brain.calls
        self.assertTrue(got["ok"])
        self.assertEqual({chat["session_id"], woke["session_id"], back["session_id"], got["session"]}, {BASE})
        self.assertNotIn("profile", woke)  # 同一份引擎設定：前文才一樣
        self.assertEqual([c.get("round") for c in self.brain.calls], [None, "wake", None])
        self.assertEqual((woke["author"], got["text"], got["tools_called"]), ("owner", OneBrain.WOKE, ["write_file"]))
        self.assertIn("（附註，不是他說的話。沒有人跟你說話", woke["prompt"])
        self.assertNotIn("我醒來時想的", back["prompt"])  # 就在同一段對話裡，不用再說一次

    def test_the_alone_note_is_said_once_until_a_new_talk(self):
        self.make()
        self.say("嗨")
        self.wake()
        self.wake("現在：\n- 現在 15:30")
        head = xl_idle.wake_note().splitlines()[0]
        self.assertTrue(head.startswith("【你自己一個人的時候】"))
        self.assertEqual([head in c["prompt"] for c in self.brain.calls], [False, True, False])
        self.assertIn("現在 15:30", self.brain.calls[-1]["prompt"])  # 事實每次照帶
        self.host.rotation.request(BASE)
        self.wake()
        self.assertIn(head, self.brain.calls[-1]["prompt"])

    def test_first_wake_of_a_talk_brings_what_the_first_chat_turn_would(self):
        self.make()
        with mock.patch.object(xl_host, "_core_lead", return_value="【我記得的他】\n- 他養烏龜"):
            self.wake()
            self.say("嗨")
        woke, chat = self.brain.calls
        self.assertIn("他養烏龜", woke["prompt"])
        self.assertNotIn("他養烏龜", chat["prompt"])
        self.assertIn(xl_notes.CLOCK_HELP, woke["prompt"])
        self.assertNotIn(xl_notes.CLOCK_HELP, chat["prompt"])

    def test_a_wake_is_not_him_talking(self):
        self.make()
        self.say("嗨")
        at = self.host.rotation.last_said(BASE)
        self.wake(tick=3600)
        self.assertEqual(self.host.rotation.last_said(BASE), at)
        roles = [s[0] for s in self.host.rotation.history[BASE]]
        self.assertEqual(roles, ["user", "assistant", "wake"])
        lines, _refs = xl_handoff.transcript_lines(self.host.rotation.transcript(BASE))
        self.assertEqual(lines[-1], f"你自己醒來時：{OneBrain.WOKE}")
        other = xl_guard.backup_session(BASE)
        said = self.host.rotation.catch_up(other, BASE, whole=True)
        self.assertEqual([s[0] for s in said], ["user", "assistant"])  # 她的念頭不會被當成聊過的話

    def test_long_wakes_change_the_talk_and_he_comes_back_to_the_new_one(self):
        self.make()
        self.say("我養的烏龜叫慢慢")
        self.brain.size = 70000
        self.wake()
        self.assertEqual(self.quiet(), [BASE])
        self.brain.size = 1000
        self.assertEqual(self.wake()["session"], f"{BASE}-1")
        self.assertIn("我養的烏龜叫慢慢", self.brain.calls[-1]["prompt"])  # 換代照抄的原話，醒來那輪先帶了
        self.say("嗨")
        self.assertEqual(self.brain.calls[-1]["session_id"], f"{BASE}-1")
        self.assertNotIn("烏龜", self.brain.calls[-1]["prompt"])

    def test_new_typed_while_she_is_awake_still_counts(self):
        self.make()
        self.say("嗨")
        real = self.brain.run

        def run(turn):
            if turn.get("round") == "wake":
                self.host.rotation.request(BASE)  # 他在她醒著的時候打 /new
            return real(turn)
        self.brain.run = run
        self.wake()
        self.say("換個話題")
        self.assertEqual(self.brain.calls[-1]["session_id"], f"{BASE}-1")

    def test_a_broken_talk_wakes_once_more_in_a_new_one(self):
        self.make()
        self.say("我養的烏龜叫慢慢")
        real = self.brain.run
        self.brain.run = lambda turn: {"ok": False, "rotate": True, "error": "session_aborted"} \
            if turn["session_id"] == BASE else real(turn)
        got = self.wake()
        self.assertTrue(got["ok"])
        self.assertEqual(got["session"], f"{BASE}-1")
        self.assertIn("我養的烏龜叫慢慢", self.brain.calls[-1]["prompt"])

    def test_standby_mode_never_touches_the_talk(self):
        self.make()
        self.say("嗨")
        with mock.patch.object(self.host, "_standby_on", return_value=True):
            got = self.wake()
        self.assertEqual((got["ok"], got["busy"]), (False, True))
        self.assertEqual(len(self.brain.calls), 1)

    def test_his_words_are_marked_and_a_wake_is_not(self):
        import xl_persona  # noqa: PLC0415
        self.assertIn(xl_persona.HIS_LINE, xl_persona.SEGMENT_NOTE)  # 人設說的標記，實際要真的有
        self.make()
        self.say("早")
        self.assertIn(f"{xl_persona.HIS_LINE}\n早", self.brain.calls[-1]["prompt"])
        self.wake()
        self.assertNotIn(xl_persona.HIS_LINE, self.brain.calls[-1]["prompt"])
        self.say("你剛剛在想什麼")
        self.assertIn(f"{xl_persona.HIS_LINE}\n你剛剛在想什麼", self.brain.calls[-1]["prompt"])
        self.assertFalse([one for one in self.host.rotation.history[BASE] if xl_persona.HIS_LINE in one[1]])  # 只是標示，不進他的原話

    def test_after_a_wake_she_is_told_he_did_not_see_what_she_wrote(self):
        self.make()
        self.say("我去洗澡")
        self.assertNotIn("他沒看過", self.brain.calls[-1]["prompt"])
        self.wake()
        self.say("我好了")
        self.assertIn(xl_host.WAKE_UNSENT.format(OneBrain.WOKE), self.brain.calls[-1]["prompt"])
        self.say("好喔")
        self.assertNotIn("他沒看過", self.brain.calls[-1]["prompt"])  # 說一次就好

    def test_a_message_that_waited_too_long_is_told_when_he_comes_to_talk(self):
        self.make()
        xl_idle.init(self.db)
        act = xl_idle.queue_act(self.db, "say", {"text": "你打完了嗎"}, now=self.clock() - 3 * 3600)
        xl_idle.finish_act(self.db, act, "expired", now=self.clock())
        self.say("我回來了")
        self.assertIn("沒送出去，過了 3 小時：「你打完了嗎」", self.brain.calls[-1]["prompt"])
        self.say("嗨")
        self.assertNotIn("你打完了嗎", self.brain.calls[-1]["prompt"])  # 只說一次

    def test_she_is_told_once_when_a_line_may_not_have_arrived(self):
        """送出去沒收到回報的，下一輪用一句事實告訴她；那一輪失敗就下一輪再說。"""
        self.make()
        self.say("早")
        text = self.host.take("discord")[0]["text"]
        self.clock.tick(300)
        self.host.take("discord")  # 送的人一直在來拿東西
        real = self.brain.run
        self.brain.run = lambda turn: self.brain.calls.append(turn) or {"ok": False, "error": "boom"}
        self.say("在嗎")
        self.brain.run = real
        self.say("在嗎在嗎")
        prompt = self.brain.calls[-1]["prompt"]
        self.assertIn("可能沒送到", prompt)
        self.assertIn(text[:40], prompt)
        self.say("好喔")
        self.assertNotIn("可能沒送到", self.brain.calls[-1]["prompt"])

    def test_told_after_a_restart_too_but_only_if_she_wrote_something(self):
        self.make()
        self.say("我去洗澡")
        self.wake()
        self.host.rotation.history.clear()  # 重開過：手上沒有原話，看醒來的紀錄
        self.clock.tick(5)
        self.assertFalse(self.host._woke_since(BASE))
        self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, finished, outcome, note) VALUES ('r', ?, ?, 'ok', '貓的筆記補完了')",
                        (self.clock() - 60, self.clock() - 30))
        self.db.commit()
        self.assertEqual(self.host._woke_since(BASE), "貓的筆記補完了")

    def test_she_knows_he_sees_what_she_writes_midway(self):
        """每一則都帶一次，不看他這句像不像在叫她做事。"""
        self.make()
        for n, his in enumerate(("今天好累喔", "幫我跑 D:/a/step.py 五步", "你在幹嘛", "幫我把今天講的弄成一頁漂亮的東西")):
            with self.subTest(his):
                self.clock.tick(600)
                self.host.receive({"channel": "discord", "chat": "c", "sender": OWNER, "message_id": f"mid{n}", "text": his,
                                   "hint": discord_media.outbox_note(f"D:/out/ab12cd3{n}")})
                self.assertTrue(self.host.process_one())
                prompt = self.brain.calls[-1]["prompt"]
                self.assertEqual(prompt.count(xl_host.MIDWAY), 1)
                self.assertIn(f"【回傳檔案】ab12cd3{n}", prompt)

    def test_his_line_goes_before_a_waiting_wake(self):
        self.make()
        gate, order = threading.Event(), []
        real = self.brain.run

        def run(turn):
            order.append(turn.get("round") or "chat")
            if len(order) == 1:
                gate.wait(5)
            return real(turn)
        self.brain.run = run
        self.host.start()
        self.addCleanup(self.host.stop)  # 先停執行緒，再關資料庫

        def send(n):
            self.host.receive({"channel": "discord", "chat": "c1", "sender": OWNER, "message_id": f"q{n}", "text": f"第{n}句"})
        send(1)
        out = []
        waker = threading.Thread(target=lambda: out.append(self.wake()))
        waker.start()
        for _ in range(100):
            if self.host._wake_job is not None and len(order) == 1:
                break
            threading.Event().wait(0.02)
        send(2)
        self.assertFalse(self.host.health()["waking"])  # 還沒輪到，不算醒著
        gate.set()
        waker.join(10)
        self.assertEqual(order, ["chat", "chat", "wake"])
        self.assertTrue(out[0]["ok"])

    def test_no_turn_for_too_long_is_busy_not_an_error(self):
        self.make()
        self.brain.hold = threading.Event()
        self.host.start()
        self.addCleanup(self.host.stop)  # 先停執行緒，再關資料庫
        busy = threading.Event()
        real = self.brain.run

        def run(turn):
            busy.set()
            self.brain.hold.wait(5)
            return real(turn)
        self.brain.run = run
        self.host.receive({"channel": "discord", "chat": "c1", "sender": OWNER, "message_id": "q1", "text": "嗨"})
        self.assertTrue(busy.wait(5))
        with mock.patch.object(xl_host, "WAKE_QUEUE_WAIT", 0.05):
            got = self.wake()
        self.assertTrue(got["busy"])
        self.assertIsNone(self.host._wake_job)  # 撤掉了，之後不會自己跑起來
        self.brain.hold.set()

    def test_facts_leave_out_what_the_talk_already_has(self):
        self.make()
        now = self.clock()
        self.db.execute("INSERT INTO xl_after (rid, channel, chat, sender, prompt, answer, at) VALUES "
                        "('r1', 'discord', 'c', ?, '那把吉他我還在猶豫', '二手的喔', ?)", (OWNER, now - 60))
        self.db.commit()
        self.assertNotIn("那把吉他", xl_idle.wake_facts(self.db, OWNER, now))

    def test_own_talk_switch_goes_back_to_a_session_per_wake(self):
        self.make()
        self.host._settings_override["ob_wake_own"] = "on"
        self.say("嗨")
        got = self.wake()
        self.assertTrue(got["session"].startswith(xl_idle.SESSION))
        self.assertEqual(self.brain.calls[-1]["profile"], xl_idle.PROFILE)
        self.assertNotIn("附註", self.brain.calls[-1]["prompt"])


class RoundFile(unittest.TestCase):
    """這一輪是哪一種：寫得進、讀得到；讀不到就當平常在聊。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ob-round-")
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "p" / xl_round.NAME

    def test_write_then_read(self):
        self.assertEqual(xl_round.read(self.file), "chat")
        self.assertTrue(xl_round.write(self.file, xl_round.WAKE, "r1"))
        self.assertEqual(xl_round.read(self.file), "wake")
        self.assertTrue(xl_round.write(self.file, xl_round.CHAT))
        self.assertEqual(xl_round.read(self.file), "chat")
        self.assertEqual([p.name for p in self.file.parent.iterdir()], [xl_round.NAME])

    def test_broken_or_missing_is_chat(self):
        self.assertEqual(xl_round.read(None), "chat")
        self.file.parent.mkdir(parents=True)
        for text in ("", "[]", '{"kind":"x"}', "{"):
            self.file.write_text(text, encoding="utf-8")
            self.assertEqual(xl_round.read(self.file), "chat", text)

    def test_a_reader_in_the_way_is_retried(self):
        real, seen = xl_round.os.replace, []

        def busy(a, b):
            seen.append(1)
            if len(seen) < 3:
                raise PermissionError("in use")
            return real(a, b)
        with mock.patch.object(xl_round.os, "replace", busy):
            self.assertTrue(xl_round.write(self.file, xl_round.WAKE, pause=0))
        with mock.patch.object(xl_round.os, "replace", side_effect=PermissionError("in use")):
            self.assertFalse(xl_round.write(self.file, xl_round.CHAT, pause=0))
        self.assertEqual(xl_round.read(self.file), "wake")


def tool(db, name, args):
    """像引擎那樣叫一次工具（--role both）→ 她看到的字。"""
    msg = {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    return mylog_mcp.handle(msg, db, "both")["result"]["content"][0]["text"]


class AwakeDesk(unittest.TestCase):
    """目的：他正在用電腦時，她自己醒來不能動他的桌面。擋的對準這個，其他照用。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ob-desk-")
        self.addCleanup(tmp.cleanup)
        self.round = Path(tmp.name) / xl_round.NAME
        self.events = Path(tmp.name) / "events.jsonl"
        patcher = mock.patch.object(guard_events, "note")
        self.noted = patcher.start()
        self.addCleanup(patcher.stop)
        self.guard = xl_shot.Guard("unused.sqlite3", load_fn=lambda _db: (xl_shot.default_cfg(), "all"),
                                   check=lambda _cfg: "", log_path=self.events, round_file=self.round)

    def ask(self, name, args=None, kind=xl_round.WAKE):
        xl_round.write(self.round, kind)
        forward, replies = self.guard.decide(shot.call(name, args))
        return forward, (replies or [None])[0]

    def test_awake_does_not_touch_his_desk(self):
        for name, args in (("Click", {"loc": [1, 2]}), ("Type", {"text": "x"}), ("Screenshot", {}), ("Snapshot", {}),
                           ("App", {"mode": "launch", "name": "notepad"}), ("Clipboard", {"mode": "get"}),
                           ("PowerShell", {"command": "dir"})):
            forward, reply = self.ask(name, args)
            self.assertIsNone(forward, name)
            self.assertIn("他的桌面現在不能動", reply["result"]["content"][0]["text"])
            self.assertFalse(reply["result"]["isError"])
            self.noted.assert_called_with("DESK_AWAKE", name, "block", "xl_shot")
        self.assertEqual(len(self.events.read_text(encoding="utf-8").splitlines()), 7)

    def test_he_asks_her_to_click_a_window(self):
        for name, args in (("Click", {"loc": [1, 2]}), ("App", {"mode": "switch", "name": "記事本"}), ("Type", {"text": "x"})):
            forward, reply = self.ask(name, args, kind=xl_round.CHAT)
            self.assertIsNotNone(forward, name)
            self.assertIsNone(reply)
        self.noted.assert_not_called()

    def test_awake_reads_a_web_address(self):
        for name, args in (("Scrape", {"url": "https://example.org"}), ("Wait", {"duration": 1})):
            forward, reply = self.ask(name, args)
            self.assertIsNotNone(forward, name)
            self.assertIsNone(reply)
        self.noted.assert_not_called()

    def test_awake_looks_at_her_own_social(self):
        """滑自己的 IG／Threads 是 scroll／feed_look，不經過桌面轉接；醒來照用。"""
        names = {tool["name"] for tool in mylog_mcp.ROLE_TOOLS["both"]}
        self.assertIn("scroll", names)
        xl_round.write(self.round, xl_round.WAKE)
        with mock.patch.object(mylog_mcp, "ROUND", str(self.round)):
            db = Path(self.round.parent) / "line.sqlite3"
            with mock.patch.object(mylog_mcp, "_self_tool", return_value={"content": [{"text": "滑到了"}]}):  # 不真的開瀏覽器
                self.assertEqual(tool(str(db), "scroll", {"do": "open", "on": "threads"}), "滑到了")
        self.noted.assert_not_called()

    def test_awake_writes_in_her_own_folder(self):
        """讀寫自己資料夾、跑小程式走引擎自己的 tool-fs／tool-pwsh，main 開著；不經過桌面轉接。"""
        off = set(dsh_service.OB_ROWS_OFF_TALK)
        self.assertFalse({"tool-fs", "tool-fs-search", "tool-pwsh", "tool-web"} & off)
        self.noted.assert_not_called()


class SameTools(unittest.TestCase):
    """聊天和醒來是同一份工具；是哪一種只在被叫到時才看。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ob-same-")
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / "line.sqlite3")
        db = sqlite3.connect(self.db)
        xl_idle.init(db)
        db.close()
        self.round = Path(tmp.name) / xl_round.NAME
        patcher = mock.patch.object(mylog_mcp, "ROUND", str(self.round))
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, name, args, kind):
        xl_round.write(self.round, kind)
        return tool(self.db, name, args)

    def test_both_has_every_tool_of_either(self):
        names = {role: {t["name"] for t in tools} for role, tools in mylog_mcp.ROLE_TOOLS.items()}
        self.assertEqual(names["both"], names["chat"] | names["idle"])

    def test_saying_to_him_while_talking_to_him(self):
        text = str(self.ask("say_to_him", {"text": "在嗎"}, xl_round.CHAT))
        self.assertIn("你正在跟他講話", text)
        text = str(self.ask("say_to_him", {"text": "在嗎"}, xl_round.WAKE))
        self.assertNotIn("你正在跟他講話", text)

    def test_other_awake_tools_still_work_while_talking(self):
        for name, args in (("pet_bubble", {"text": "嗨"}), ("plan_next", {"minutes": 60, "note": "回頭看圖"}),
                           ("mind_note", {"action": "list"})):
            self.assertNotIn("你正在跟他講話", str(self.ask(name, args, xl_round.CHAT)), name)

    def test_voice_needs_a_reply_to_read(self):
        self.assertIn("沒有回話可以念", self.ask("voice_reply", {}, xl_round.WAKE))


class EngineRound(tob.RuntimeTests):
    """dsh_service：真的拿到那一輪才寫小檔；醒來寫不進去就不開始。"""

    def test_wake_is_written_and_taken_back(self):
        _ob, runtime = self.runtime()
        seen = []
        real = tob.FakeHarness.run

        def run(harness, *args, **kwargs):
            seen.append(xl_round.read(runtime.round_file))
            return real(harness, *args, **kwargs)
        with mock.patch.object(tob.FakeHarness, "run", run):
            runtime.run({**tob.turn(), "round": "wake"}, "醒來", "", tob.LIMITS)
            self.assertEqual(xl_round.read(runtime.round_file), "chat")
            runtime.run(tob.turn(), "嗨", "", tob.LIMITS)
        self.assertEqual(seen, ["wake", "chat"])

    def test_no_file_no_wake(self):
        _ob, runtime = self.runtime()
        with mock.patch.object(xl_round, "write", return_value=False):
            with self.assertRaises(dsh_service.BusyError):
                runtime.run({**tob.turn(), "round": "wake"}, "醒來", "", tob.LIMITS)
            self.assertEqual(runtime.run(tob.turn(), "嗨", "", tob.LIMITS)["text"], "好喔")  # 他說話照常

    def test_both_tool_servers_get_the_same_file(self):
        ob = self.profiles()
        spec = ob.specs["main"]
        with mock.patch.object(dsh_service, "windows_mcp_row", return_value="") as desk, \
                mock.patch.object(dsh_service, "mylog_row", return_value=None) as mylog:
            dsh_service.build_ob_patch(spec, ob.group_dir("main"))
        want = dsh_service.ob_round_file(spec, ob.group_dir("main"))
        self.assertEqual(mylog.call_args.args[1], want)
        if desk.called:
            self.assertEqual(desk.call_args.kwargs["round_file"], want)


for _name in [n for n in dir(tob.RuntimeTests) if n.startswith("test_")]:  # 只借工具，不重跑它的題
    setattr(EngineRound, _name, None)


class BodyRound(tob.HttpTests):
    def test_unknown_round_is_refused(self):
        self.use()
        port = self._serve()
        status, body = self._call(port, "POST", "/task", {"prompt": "嗨", "session_id": "ob-1", "profile": "main",
                                                          "round": "sleep"}, True)
        self.assertEqual(status, 400, body)


for _name in [n for n in dir(tob.HttpTests) if n.startswith("test_")]:
    setattr(BodyRound, _name, None)


if __name__ == "__main__":
    unittest.main()

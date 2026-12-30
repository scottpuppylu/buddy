"""

三層：外掛 xl-give-way（node 實跑）、引擎側開關 xl_giveway、xl-host 的排隊和送出。
不連 DSH、不打線上埠、不花錢；暫存在系統暫存區。"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import xl_giveway  # noqa: E402
import xl_host  # noqa: E402
import xl_rotate  # noqa: E402
import xl_turn  # noqa: E402
import xl_work  # noqa: E402
import line_idle  # noqa: E402
import own_writing  # noqa: E402
import xl_diary  # noqa: E402
import xl_idle  # noqa: E402
from tests import test_integ_i1a_idle as idle_t  # noqa: E402
from tests.test_integ_i2_handoff import BASE, OWNER, Base  # noqa: E402

PLUGIN = HERE.parents[1] / "dsh-plugins" / "xl-give-way"

HARNESS = r"""
import { pathToFileURL } from 'node:url';
import { writeFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
const [plugin, dir] = process.argv.slice(2);
const mod = await import(pathToFileURL(plugin).href);
const on = {}; let dispose;
mod.apply({ on: (n, f) => { on[n] = f; }, effect: (f) => { dispose = f(); } }, { dir, everyMs: 10 });
const out = {};
const put = (n, v) => writeFileSync(join(dir, n), JSON.stringify(v));
const cancelled = [];
const agent = { session: { id: 'main' }, cancel: (why, opt) => cancelled.push([why, opt]) };
const step = (step, messages = [], who = agent) => on['agent/pre-step']({ step, messages, agent: who }, () => 'go');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const call = (id) => on['session/event']({ id: 'main' }, { type: 'tool/call', data: { callId: id } });
const done = (id) => on['session/event']({ id: 'main' }, { type: 'tool/result', data: { message: { source: { callId: id } } } });
out.idle = await step(2);
put('give_way.json', { session: 'main' });
out.first = await step(1);
out.hisWords = await step(3, [{}]);
out.helper = await step(2, [], { session: { id: 'child' } });
out.yes = await step(2);
out.once = await step(3);
out.fileLeft = existsSync(join(dir, 'give_way.json'));
on['agent/status']({ agent, status: 'running' });
call('look'); call('write');
put('stop_step.json', { session: 'main', calls: ['look'], any: false });
await wait(80); out.writeRunning = cancelled.length;
done('write');
await wait(80); out.onlyLook = cancelled.length; out.how = cancelled[0];
done('look');
put('stop_step.json', { session: 'main', calls: [], any: false });
await wait(80); out.talking = cancelled.length;
put('stop_step.json', { session: 'other', calls: [], any: true });
await wait(80); out.otherSession = cancelled.length;
put('stop_step.json', { session: 'main', calls: [], any: true });
await wait(80); out.note = cancelled.length;
dispose();
console.log(JSON.stringify(out));
"""


class Plugin(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_it_stops_only_between_steps_and_only_what_it_was_told(self):
        tmp = Path(tempfile.mkdtemp(prefix="om1b-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "h.mjs").write_text(HARNESS, encoding="utf-8")
        ran = subprocess.run(["node", str(tmp / "h.mjs"), str(PLUGIN / "index.js"), str(tmp)], capture_output=True,
                             text=True, encoding="utf-8", timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(ran.returncode, 0, ran.stderr)
        out = json.loads(ran.stdout)
        # 應該照走的：沒人要她停、第一步、帶著他的話進來的那一步、她派出去的分身、停過一次之後
        self.assertEqual([out[k] for k in ("idle", "first", "hisWords", "helper", "once")], ["go"] * 5)
        self.assertEqual((out["yes"], out["fileLeft"]), ({"kind": "reject"}, False))
        self.assertEqual((out["writeRunning"], out["onlyLook"]), (0, 1), "寫到一半不停；只剩在看的才停")
        self.assertEqual(out["how"], [{"kind": "user"}, {"keepInbox": True}])
        self.assertEqual((out["talking"], out["otherSession"], out["note"]), (1, 1, 2))


class Switch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="om1b-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.now = 0.0
        self.turn = xl_giveway.Turn(self.tmp, "r1", "s1", clock=lambda: self.now)

    def stop_file(self):
        path = self.tmp / xl_giveway.STOP_STEP
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def test_what_may_be_cut_short(self):
        for tool, command in (("read_file", ""), ("web_search", ""), ("bash", "sleep 45"), ("bash", "ls -la; sleep 5"),
                              ("powershell", "Start-Sleep -Seconds 30"), ("powershell", "Get-ChildItem C:/x")):
            self.assertTrue(xl_giveway.stoppable(tool, command), (tool, command))
        for tool, command in (("write_file", ""), ("edit_file", ""), ("bash", "python job.py"), ("bash", ""), ("diary", ""),
                              ("mind_note", ""), ("say_to_him", ""), ("bash", "sleep 5; rm -rf x"), ("made_up_tool", ""),
                              ("spawn_agent", "")):
            self.assertFalse(xl_giveway.stoppable(tool, command), (tool, command))

    def test_a_slow_look_is_cut_after_the_wait_and_a_write_never(self):
        self.turn.note_call("c1", "web_search", "")
        self.turn.ask(give_way=False)
        self.assertEqual(list(self.tmp.iterdir()), [])  # 沒有他的訊息：什麼都不寫
        self.turn.ask(give_way=True, wait=8)
        self.assertTrue((self.tmp / xl_giveway.GIVE_WAY).is_file())
        self.now = 7.9
        self.turn.ask(give_way=True, wait=8)
        self.assertIsNone(self.stop_file())
        self.turn.note_call("c2", "write_file", "")
        self.now = 60
        self.turn.ask(give_way=True, wait=8)
        self.assertIsNone(self.stop_file(), "旁邊有一個在寫檔")
        self.turn.note_result("c2")
        self.turn.ask(give_way=True, wait=8)
        self.assertEqual(self.stop_file(), {"session": "s1", "calls": ["c1"], "any": False})
        self.assertTrue(self.turn.gave_way("aborted"))
        self.turn.clear()
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_thinking_or_talking_is_left_alone_but_a_note_stops(self):
        self.turn.ask(give_way=True, wait=0)
        self.assertIsNone(self.stop_file())
        self.assertFalse(self.turn.gave_way("aborted"), "不是我們停的：照原本當失敗")
        self.assertTrue(self.turn.gave_way("blocked"))
        self.turn.ask(give_way=True, now=True)
        self.assertEqual(self.stop_file(), {"session": "s1", "calls": [], "any": True})

    def test_a_call_without_an_id_is_never_cut(self):
        self.turn.note_call("", "web_search", "")
        self.turn.note_call("c1", "web_search", "")
        self.turn.ask(give_way=True, wait=0)
        self.assertIsNone(self.stop_file())

    def test_only_words_said_before_a_tool_are_midway_words(self):
        text, call = {"type": "text", "text": "我找一下"}, {"type": "tool-call"}
        for data in ({"message": {"content": [text, call]}}, {"message": {"content": [text]}}, {"message": {"content": [call]}},
                     {"message": {"content": [text, call]}, "interrupted": True}, None, {"message": {"content": "字串"}}):
            self.turn.note_message(data)
        self.assertEqual(self.turn.said, ["我找一下"])


class WorkBrain:
    """假引擎：他說「幫我…」就是一件要做一陣子的事（先說一句、一直用工具），被請停就停；其他直接回。"""
    profile = "main"

    def __init__(self, *, said=("我找找",), tools=("web_search",), final="找到了，在書架上", patience=3.0):
        self.said, self.tools, self.final, self.patience = said, tools, final, patience
        self.calls, self.asked, self.inside = [], [], threading.Event()
        self.stop, self.live, self.replies = threading.Event(), None, {}

    def turn_state(self, turn, *, after=0, give_way=False, now=False, wait=8.0):
        if self.live != turn["request_id"]:
            return {"ok": True, "running": False, "said": []}
        self.asked.append((give_way, now, wait))
        if give_way:
            self.stop.set()
        return {"ok": True, "running": True, "said": list(self.said[after:])}

    def run(self, turn):
        self.calls.append(dict(turn))
        rid, prompt = turn["request_id"], turn["prompt"]
        if "手上這件先停了" in prompt:
            return {"ok": True, "text": self.final, "tools_called": ["read_file"], "tool_calls": 1, "usage": {}}
        busy = "幫我" in prompt.split("【現場】你手上")[0] or turn.get("round") == "wake" or rid.endswith(("-h1", "-h2"))
        if not busy:
            return {"ok": True, "text": next((v for k, v in self.replies.items() if k in prompt), "嗯嗯"), "usage": {}}
        self.stop.clear()
        self.live = rid
        self.inside.set()
        gave = self.stop.wait(self.patience)
        self.live = None
        out = {"ok": True, "said": list(self.said), "tools_called": list(self.tools), "tool_calls": len(self.tools), "usage": {}}
        return {**out, "text": "", "gave_way": True, "finish": "gave_way"} if gave else {**out, "text": self.final}


class GiveWay(Base):
    settings = {}

    def make(self, brain=None):
        patch = mock.patch.object(xl_host, "WATCH_EVERY", 0.02)
        patch.start()
        self.addCleanup(patch.stop)
        super().make(brain or WorkBrain())
        self.host.turn = xl_turn.TurnFlow(db=self.db, clock=self.clock, finish=lambda text, **kw: {"bubbles": [text], "text": text})
        self.sent = []

    def ask(self, text, sender=OWNER, **more):
        self.clock.tick(5)
        self.n += 1
        return self.host.receive({"channel": "discord", "chat": "c1", "sender": sender, "message_id": f"m{self.n}",
                                  "text": text, **more})["request_id"]

    def working(self, text="幫我找那本食譜", **more):
        """她開始做這件事，停在做到一半。"""
        rid = self.ask(text, **more)
        self.thread = threading.Thread(target=self.host.process_one, daemon=True)
        self.thread.start()
        self.assertTrue(self.brain.inside.wait(5))
        return rid

    def finish(self, rounds=5):
        self.thread.join(10)
        self.assertFalse(self.thread.is_alive())
        for _ in range(rounds):
            if not self.host.process_one():
                break
        return self.deliver()

    def deliver(self):
        """薄轉接層一則一則送：照送出的順序記。"""
        for _ in range(30):
            ready = self.host.take("discord")
            if not ready:
                break
            for item in ready:
                self.sent.append((item["request_id"], item["text"]))
                self.host.ack(item["key"], True, ids=["d1"])
        return [text for _rid, text in self.sent]

    def test_she_answers_him_first_and_then_goes_on(self):
        self.make()
        first = self.working()
        began = time.monotonic()
        self.ask("對了我七點到家")
        self.thread.join(5)
        self.assertLess(time.monotonic() - began, 2)
        self.assertEqual(self.finish(), ["我找找", "嗯嗯", "找到了，在書架上"])
        work, his, more = self.brain.calls
        self.assertEqual({c["session_id"] for c in self.brain.calls}, {BASE})
        self.assertIn("你手上那件（他說「幫我找那本食譜」）先停在剛剛那裡", his["prompt"])
        self.assertIn("他說「幫我找那本食譜」。現在輪到它", more["prompt"])
        self.assertNotEqual(more["request_id"], work["request_id"])
        self.assertRegex(more["request_id"], r"^[A-Za-z0-9._:-]{1,128}$")
        self.assertEqual(self.host.stats["gave_way"], 1)
        self.assertEqual(xl_work.get(self.db, first)["outcome"], "done")
        self.assertIn(first, [r for r, _ in self.sent])

    def test_midway_words_arrive_while_she_is_still_working(self):
        self.make(WorkBrain(said=("我找找", "書房沒有，換廚房看看"), patience=0.4))
        self.working()
        time.sleep(0.2)
        self.assertEqual(self.deliver(), ["我找找", "書房沒有，換廚房看看"])
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.finish(), ["我找找", "書房沒有，換廚房看看", "找到了，在書架上"])
        said = [str(s) for role, s in self.host.rotation.history[BASE] if role == "assistant"]
        self.assertEqual(said, ["我找找\n\n書房沒有，換廚房看看\n\n找到了，在書架上"])

    def test_words_missed_by_the_watch_are_sent_before_the_answer(self):
        self.make(WorkBrain(patience=0.0))
        self.brain.turn_state = lambda *a, **k: {}
        self.working()
        self.assertEqual(self.finish(), ["我找找", "找到了，在書架上"])

    def test_nobody_waiting_means_she_is_never_asked_to_stop(self):
        self.make(WorkBrain(patience=0.3))
        self.working()
        self.finish()
        self.assertTrue(self.brain.asked)
        self.assertFalse(any(way for way, _now, _wait in self.brain.asked))
        self.assertEqual(self.host.stats["gave_way"], 0)

    def test_someone_else_does_not_make_her_stop(self):
        self.make(WorkBrain(patience=0.4))
        self.working()
        self.ask("嗨小星", sender="someone-else")
        self.thread.join(5)
        self.assertFalse(any(way for way, _now, _wait in self.brain.asked))

    def test_the_wait_comes_from_the_settings_page(self):
        self.make(WorkBrain(patience=0.2))
        xl_host.set_option(self.db, OWNER, "ob_give_way_secs", "15")
        self.working()
        self.finish()
        self.assertEqual({wait for _w, _n, wait in self.brain.asked}, {15.0})

    def test_what_he_allowed_goes_with_the_paused_work(self):
        self.make()
        authz = {"block": "【授權】可以刪 D:/tmp/a.txt", "tail": "（授權附註）"}
        first = self.working(authz=authz)
        self.ask("等等先跟你說")
        self.thread.join(5)
        paused = [q for q in self.host.queue if q["request_id"] == first]
        self.assertEqual([q.get("authz") for q in paused], [authz])
        self.assertEqual([q["text"] for q in self.host.queue], ["等等先跟你說", "幫我找那本食譜"])
        self.finish()
        self.assertIn(authz["block"], self.brain.calls[2]["prompt"])
        self.assertNotIn(authz["block"], self.brain.calls[1]["prompt"], "他插的那句沒有得到這個授權")

    def test_later_messages_also_go_before_the_paused_work(self):
        self.make()
        self.working()
        self.ask("我七點到家")
        self.thread.join(5)
        self.ask("別的房間先傳", chat="c2")
        self.assertEqual([bool(q.get("resumed")) for q in self.host.queue], [False, False, True])

    def test_never_mind_drops_the_paused_work(self):
        self.make()
        first = self.working()
        self.ask("我七點到家")
        self.thread.join(5)
        self.ask("算了")
        self.assertNotIn(first, [q["request_id"] for q in self.host.queue])
        self.finish()
        self.assertFalse(any("現在輪到它" in c["prompt"] for c in self.brain.calls))
        self.assertEqual(xl_work.get(self.db, first)["delivery"], "cancelled")

    def test_never_mind_while_she_works_stops_her(self):
        self.make()
        first = self.working()
        self.ask("算了")
        self.finish()
        self.assertTrue(self.brain.stop.is_set())
        self.assertEqual(len(self.brain.calls), 1)
        self.assertNotIn(first, self.host.working)

    def test_nothing_more_to_say_after_going_on(self):
        self.make(WorkBrain(final="[SILENT]"))
        self.working()
        self.ask("我七點到家")
        self.assertEqual(self.finish(), ["我找找", "嗯嗯"])
        self.assertFalse(self.host.working)
        self.assertFalse(self.host._lives)  # noqa: SLF001

    def test_twice_interrupted_still_finishes_once(self):
        brain = WorkBrain()
        self.make(brain)
        first = self.working()
        self.ask("第一句插話")
        self.thread.join(5)
        paused = next(q for q in self.host.queue if q.get("resumed"))
        self.assertEqual((paused["request_id"], paused["resumed"], paused["did"]["tools_called"]), (first, 1, ["web_search"]))
        self.assertEqual(self.finish(), ["我找找", "嗯嗯", "找到了，在書架上"])
        self.assertEqual(xl_work.get(self.db, first)["tools"], xl_work.work_tools({"tools_called": ["web_search", "read_file"]}))

    def test_a_brain_that_cannot_tell_works_as_before(self):
        self.make(WorkBrain(patience=0.05, said=()))
        self.brain.turn_state = None
        self.working()
        self.assertEqual(self.finish(), ["找到了，在書架上"])

    def test_plain_talk_is_not_touched(self):
        self.make()
        self.say("今天好冷")
        self.assertEqual(self.deliver(), ["嗯嗯"])

    def test_a_line_he_must_confirm_waits_for_the_answer(self):
        import line_authz
        ask = "這個要刪掉嗎？\n〔待確認動作〕刪除｜D:/tmp/a.txt"
        self.make(WorkBrain(said=(ask,), patience=0.3))
        self.assertTrue(line_authz.parse_pending(ask))
        self.working()
        time.sleep(0.15)
        self.assertEqual(self.deliver(), [])

    def test_waking_gives_way_too(self):
        self.make()
        self.say("嗨")
        got = {}
        self.thread = threading.Thread(target=lambda: got.update(self.host.wake({"wake_id": "w1", "kind": "wake", "facts": "現在：\n- 15:00"})),
                                       daemon=True)
        self.host._worker = threading.Thread(target=self.host._work, daemon=True)  # noqa: SLF001
        self.host._worker.start()  # noqa: SLF001
        self.thread.start()
        self.assertTrue(self.brain.inside.wait(5))
        self.ask("在嗎")
        self.thread.join(5)
        self.assertTrue(got["ok"])
        self.assertTrue(got["gave_way"])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "在嗎" not in self.brain.calls[-1]["prompt"]:
            time.sleep(0.02)
        self.assertIn("在嗎", self.brain.calls[-1]["prompt"])
        self.assertNotIn("我找找", self.deliver(), "醒來時自言自語的話不是對他說的")

    def test_the_background_note_stops_when_he_is_back(self):
        self.make()
        self.say("嗨")
        self.host.rotation.record(BASE, "x", {"ok": True, "text": "y", "context_peak": 65000}, rid="big")
        self.clock.tick(3600 * 9)
        thread = threading.Thread(target=self.host.prepare_rotation, daemon=True)
        thread.start()
        self.assertTrue(self.brain.inside.wait(5))
        self.ask("我回來了")
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.host.stats["handoff_stopped"], 1)
        self.assertFalse(self.host.rotation.is_ready(BASE))
        self.assertEqual(len([c for c in self.brain.calls if c["request_id"].endswith("-h2")]), 0)
        self.host.process_one()
        self.assertIn("便條先不用了", self.brain.calls[-1]["prompt"])
        self.assertEqual(self.brain.calls[-1]["session_id"], BASE)


class Rotation(unittest.TestCase):
    def test_going_on_is_not_him_talking(self):
        rot = xl_rotate.Rotation(None, clock=lambda: 1000.0, cfg=lambda key: xl_host.SETTINGS[key][2])
        rot.record("b", "他說的", {"ok": True, "text": "一"}, rid="r1")
        rot.record("b", "附註", {"ok": True, "text": "二"}, rid="r1", role="more")
        self.assertEqual([(r, str(s)) for r, s in rot.history["b"]], [("user", "他說的"), ("assistant", "一"), ("assistant", "二")])

    def test_taking_back_keeps_what_was_already_said(self):
        rot = xl_rotate.Rotation(None, clock=lambda: 1000.0, cfg=lambda key: xl_host.SETTINGS[key][2])
        rot.record("b", "問", {"ok": True, "text": "中途\n\n最後"}, rid="r1")
        xl_turn._take_back(rot, "b", {"full_text": "中途\n\n最後", "live": ["中途"], "text": "最後"})  # noqa: SLF001
        self.assertEqual([str(s) for _r, s in rot.history["b"]], ["問", "中途"])


class WakeGaveWay(idle_t.World):
    """醒來做到一半他傳訊息：排程端怎麼收。"""

    def wake(self, result, now=idle_t.NOW, host=None):
        host = host or idle_t.FakeHost({"ok": True, "tools_called": ["scroll"], "text": "", **result})
        xl_idle.state_set(self.db, "next_at", now.timestamp() - 1)
        with mock.patch.object(xl_idle, "spend_check", lambda *a, **k: (True, "")):
            idle_t.run(line_idle.run_once(idle_t.Sched(self.db, host=host), now))
        return host, float(xl_idle.state_get(self.db, "next_at")) - time.time()

    def test_comes_back_soon_and_remembers_it_was_cut_short(self):
        host, gap = self.wake({"gave_way": True})
        self.assertEqual(len(host.calls), 1)  # 不追問下次什麼時候醒：他在等
        self.assertTrue(150 <= gap <= 181, gap)
        self.assertEqual(xl_idle.recent_runs(self.db)[0]["outcome"], "did")  # 已經做的照算，不是出錯
        later = idle_t.NOW + idle_t.datetime.timedelta(minutes=4)
        host, _gap = self.wake({}, later)
        self.assertIn("我就先停下來回他了，後面還沒做", host.calls[0]["facts"])
        host, _gap = self.wake({}, later + idle_t.datetime.timedelta(minutes=30))
        self.assertNotIn("我就先停下來回他了", host.calls[0]["facts"])  # 做完一次就不再提

    def test_too_long_swaps_right_away_and_is_not_said_to_be_him(self):
        host, gap = self.wake({"gave_way": True, "gave_why": "long"})
        self.assertLessEqual(gap, line_idle.SWAP_GAP_S)
        host, _gap = self.wake({}, idle_t.NOW + idle_t.datetime.timedelta(minutes=1))
        facts = host.calls[0]["facts"]
        self.assertIn("換了新的一段；後面還沒做", facts)
        self.assertNotIn("我就先停下來回他了", facts)

    def test_diary_not_written_yet_is_asked_again(self):
        night = idle_t.NOW.replace(hour=22, minute=30)
        self.assertEqual(self.wake({"gave_way": True}, night)[0].calls[0]["kind"], "diary")
        self.assertIn("先回他了", own_writing.ends(self.db)[-1]["why"])  # 不記成她選擇不寫

        class Writes(idle_t.FakeHost):
            async def wake(inner, body):  # noqa: N805
                inner.calls.append(body)
                xl_diary.write(self.db, "2026-12-12", "今天還不錯", now=time.time())
                return {"ok": True, "gave_way": True, "tools_called": ["diary"], "text": ""}

        later = night + idle_t.datetime.timedelta(minutes=5)
        self.assertEqual(self.wake({"gave_way": True, "tools_called": ["diary"]}, later)[0].calls[0]["kind"], "diary")  # 只翻了舊的，不算寫了
        later += idle_t.datetime.timedelta(minutes=5)
        self.assertEqual(self.wake({}, later, Writes())[0].calls[0]["kind"], "diary")
        later += idle_t.datetime.timedelta(minutes=5)
        self.assertEqual(self.wake({}, later)[0].calls[0]["kind"], "wake")  # 寫到了才算

    def test_a_time_she_set_herself_is_kept(self):
        due = time.time() + 5400

        class Plans(idle_t.FakeHost):
            async def wake(inner, body):  # noqa: N805
                inner.calls.append(body)
                xl_idle.set_plan(self.db, idle_t.OWNER, due, "看完那篇", time.time())
                return {"ok": True, "gave_way": True, "tools_called": ["next_wake"], "text": ""}

        _host, gap = self.wake({}, host=Plans())
        self.assertAlmostEqual(gap, 5400, delta=90)


if __name__ == "__main__":
    unittest.main()

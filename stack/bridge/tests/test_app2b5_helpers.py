"""她派出去的幫手各做到哪、只停其中一個。引擎側和外掛；聊天側在 test_app2b5_live。"""
import json
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests import test_dsh_service  # noqa: F401  # deepseek_harness 替身要先放好
import dsh_service
import xl_giveway
import xl_helpers
import xl_host

PLUGIN = Path(__file__).resolve().parents[2] / "dsh-plugins" / "xl-give-way"
HARNESS = r"""
import { pathToFileURL } from 'node:url';
import { writeFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
const [plugin, dir] = process.argv.slice(2);
const mod = await import(pathToFileURL(plugin).href);
const on = {}; let dispose;
mod.apply({ on: (n, f) => { on[n] = f; }, effect: (f) => { dispose = f(); } }, { dir, everyMs: 10 });
const cancelled = [];
const agent = (id) => ({ session: { id }, cancel: (why, opt) => cancelled.push([id, why, opt]) });
const put = (v) => writeFileSync(join(dir, 'stop_helper.json'), JSON.stringify(v));
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
for (const id of ['main', 'c1', 'c2']) on['agent/status']({ agent: agent(id), status: 'running' });
await wait(50); const before = cancelled.length;
put({ session: 'c1' });
await wait(80); const left = existsSync(join(dir, 'stop_helper.json'));
on['agent/status']({ agent: agent('c1'), status: 'idle' });
put({ session: 'c1' });
await wait(80);
const settled = (id, stopReason) => ({ role: 'user', content: [{ type: 'text', text: id }], source: { kind: 'subagent-settled', stopReason, senderSessionId: id } });
const enter = async (...messages) => (await on['agent/pre-step']({ agent: agent('main'), step: 2, messages }, async () => ({ kind: 'enter', messages })))
  .messages.map((m) => m.content.map((c) => c.text));
const told = [await enter(settled('c1', 'aborted'), settled('c2', 'aborted')), await enter(settled('c1', 'aborted')), await enter()];
dispose();
console.log(JSON.stringify({ before, left, cancelled, told }));
"""


def note(kind, data=None, session="main", **payload):
    if "." in kind:   # subagent.started / finished：不是會話事件，是獨立的通知
        return types.SimpleNamespace(payload=payload, method=kind)
    return types.SimpleNamespace(payload={"sessionId": session, "event": {"type": kind, "data": data or {}}}, method="session.event")


def call(tool, session, **args):
    return note("tool/call", {"name": tool, "callId": "x", "arguments": args}, session)


class Plugin(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_only_that_one_is_stopped(self):
        tmp = Path(tempfile.mkdtemp(prefix="b5h-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "h.mjs").write_text(HARNESS, encoding="utf-8")
        ran = subprocess.run(["node", str(tmp / "h.mjs"), str(PLUGIN / "index.js"), str(tmp)], capture_output=True, text=True,
                             encoding="utf-8", timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(json.loads(ran.stdout),
                         {"before": 0, "left": False, "cancelled": [["c1", {"kind": "user"}, {"keepInbox": True}]],
                          # 他停的那個，她收到的通知多一句是他停的；別的照原樣，也只說一次
                          "told": [[["c1", "不是它壞掉：是他剛剛在手機上按了停下來。"], ["c2"]], [["c1"]], []]})


class Engine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="b5h-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.live = xl_giveway.Turn(self.tmp, "r1", "main", clean=lambda text: text.replace("sk-secret", "***"))
        self.guard = dsh_service.TaskGuard(lambda: None, live=self.live)

    def see(self, *notes):
        for each in notes:
            self.guard.observe(each)

    def helpers(self):
        return [(row["name"], row["doing"], row["state"], row["can"]) for row in self.live.helpers.list()]

    def file(self):
        path = self.tmp / xl_helpers.STOP_HELPER
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def test_each_one_and_how_far(self):
        self.see(call("web_search", "main", query="除濕機"),
                 note("subagent/catalog", {"childId": "c1", "label": "查價錢 sk-secret", "name": "n"}),
                 note("subagent.started", parentSessionId="main", childSessionId="c1"),
                 note("subagent.started", parentSessionId="main", childSessionId="c2"),
                 call("read_file", "c2", path="D:/私人/x.txt"), call("web_fetch", "c1", url="https://a.example/"))
        self.assertEqual(self.helpers(), [("查價錢 ***", "查網路", "doing", ["stop"]), ("", "看檔案", "doing", ["stop"])])
        self.assertNotIn("私人", json.dumps(self.live.helpers.list(), ensure_ascii=False))
        self.see(note("subagent.finished", parentSessionId="main", childSessionId="c1", stopReason="completed"),
                 note("subagent.finished", parentSessionId="main", childSessionId="c2", stopReason="error"))
        self.assertEqual([(row[2], row[3]) for row in self.helpers()], [("done", []), ("failed", [])])
        self.assertEqual(self.live.said, [])

    def test_stop_one(self):
        self.see(note("subagent/catalog", {"childId": "c1", "label": "查價錢"}), note("subagent.started", childSessionId="c1"))
        self.assertIsNone(self.live.helpers.stop("main"))    # 她自己、不認得的：不寫開關檔
        self.assertIsNone(self.file())
        self.assertEqual((self.live.helpers.stop("c1"), self.file()), ("查價錢", {"session": "c1"}))
        self.assertFalse((self.tmp / xl_giveway.STOP_STEP).exists())
        self.see(note("subagent.finished", childSessionId="c1", stopReason="aborted"))
        self.assertEqual(self.helpers()[0][2], "stopped")
        self.assertIsNone(self.live.helpers.stop("c1"))
        self.live.clear()
        self.assertIsNone(self.file())   # 不留到下一輪

    def turn_now(self, **body):
        sent = []
        handler = types.SimpleNamespace(_send=lambda _code, payload: sent.append(payload))
        with mock.patch.object(dsh_service.OB, "live_turn", lambda _name, rid: self.live if rid == "r1" else None):
            dsh_service.Handler._turn_now(handler, {"request_id": "r1", **body})
        return sent[0]

    def test_asked_over_the_same_door_as_before(self):
        self.see(call("web_search", "main", query="x"), note("subagent.started", childSessionId="c1"))
        self.assertEqual(self.turn_now(), {"ok": True, "running": True, "said": []})   # 沒問就和以前一樣
        got = self.turn_now(progress=True)
        self.assertEqual((got["tools"], [row["id"] for row in got["helpers"]]), (["web_search"], ["c1"]))
        self.assertEqual([self.turn_now(stop_helper=who)["stopped"] for who in ("c9", "c1")], [False, True])
        self.assertNotIn("helpers", self.turn_now(request_id="r2", progress=True))

    def test_the_brain_asks_for_it(self):
        brain, asked = xl_host.DshTaskBrain.__new__(xl_host.DshTaskBrain), []
        reply = {"ok": True, "running": True, "said": [], "tools": ["pwsh"], "helpers": [], "stopped": True, "name": "查價錢"}
        with mock.patch.object(xl_host.DshTaskBrain, "turn_state", lambda _self, turn, **more: asked.append(more) or reply):
            self.assertEqual(brain.progress({"request_id": "r1"})["tools"], ["pwsh"])
            self.assertEqual(brain.stop_helper({"request_id": "r1"}, "c1"), {"name": "查價錢"})
            reply["stopped"] = False
            self.assertIsNone(brain.stop_helper({"request_id": "r1"}, "c1"))
        self.assertEqual(asked[:2], [{"progress": True}, {"stop_helper": "c1"}])

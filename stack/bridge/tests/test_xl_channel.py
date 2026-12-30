"""她工作到一半寫的字怎麼到他那邊。

引擎的事件（假的）→ dsh_service → xl-host → 送出，走同一條真的程式；不連引擎、不連網路、不花錢。
"""
from __future__ import annotations

import json
import sys
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_dsh_onebrain as tob  # noqa: E402  # 先裝好 deepseek_harness 替身

import discord_media  # noqa: E402
import xl_host  # noqa: E402
import xl_turn  # noqa: E402
from tests.test_integ_i2_handoff import BASE, OWNER, Base  # noqa: E402

ENGLISH = "Hmm, thinking about it: counting every bean is silly but it's what he asked for as a game. I'll go on."
WASH = "好，去澆花吧，水不要給太多。\n\n那張清單我收好了，等你忙完再一起看。"


def wrote(text="", tool="", thought=""):
    """引擎的一則 assistant/message：想的、寫的、接著叫的工具各是一塊。"""
    blocks = [*([{"type": "reasoning", "text": thought}] if thought else ()), *([{"type": "text", "text": text}] if text else ()),
              *([{"type": "tool-call", "id": "c1", "name": tool}] if tool else ())]
    return "assistant/message", {"message": {"role": "assistant", "content": blocks}}


def used(tool):
    return "tool/call", {"name": tool, "callId": "c1", "arguments": {}}


def final_response(events):
    """照抄 deepseek_harness/api.py 的 final_response：最後一則 assistant/message 的字，後面有沒有接工具它不看。"""
    for event in reversed(events):
        content = (event["data"].get("message") or event["data"]).get("content") if event["type"] == "assistant/message" else None
        if isinstance(content, list):
            return "".join(str(b.get("text") or "") for b in content if b.get("type") == "text")
    return ""


class Reply:
    status = 200

    def __init__(self, payload):
        self.body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class Talk(Base):
    """他傳一句 → 她照劇本寫字、叫工具 → 他那邊看到哪幾則、歷史記了什麼。"""

    def setUp(self):
        super().setUp()
        self.engine = tob.RuntimeTests("runtime")
        self.engine.setUp()
        self.addCleanup(self.engine.doCleanups)
        _ob, self.runtime = self.engine.runtime()
        self.runtime.ensure()
        self.harness, self.scripts, self.prompts = tob.FakeHarness.instances[-1], [], []
        for patch in (mock.patch.object(urllib.request, "urlopen", self.service), mock.patch("dsh.cap_check", return_value=""),
                      mock.patch("dsh.brain_fields", return_value={}), mock.patch.object(xl_host, "WATCH_EVERY", 0.02)):
            patch.start()
            self.addCleanup(patch.stop)
        self.make(xl_host.DshTaskBrain("http://127.0.0.1:1", token="t"))
        self.host.turn = xl_turn.TurnFlow(db=self.db, clock=self.clock, finish=lambda text, **_kw: {"bubbles": [text], "text": text})

    def service(self, request, timeout=None):
        body = json.loads(request.data)
        if request.full_url.endswith("/turn"):
            return Reply({"ok": True, "running": False, "said": []})
        self.prompts.append(body["prompt"])
        sid = body["session_id"]
        script = self.scripts.pop(0) if len(self.scripts) > 1 else self.scripts[0]
        self.harness.notifications = [types.SimpleNamespace(payload={"sessionId": sid, "event": {"type": kind, "data": data}}, method="")
                                      for kind, data in script]
        self.harness.events = [{"type": kind, "data": data} for kind, data in script]
        self.harness.reply = final_response(self.harness.events)
        result = self.runtime.run({**tob.turn(sid), "request_id": body["request_id"], "prompt": body["prompt"]}, body["prompt"], "", tob.LIMITS)
        return Reply({**result, "ok": not result.get("error")})

    def hears(self, *script, text="我先去澆花"):
        self.scripts = self.scripts or [list(script)]
        self.say(text)
        self.scripts, out = [], []
        for _ in range(20):
            for item in self.host.take("discord"):
                out.append(item["text"])
                self.host.ack(item["key"], True, ids=["d1"])
        return out

    def history(self):
        return [str(text) for role, text in self.host.rotation.history[BASE] if role == "assistant"]


class SaidOnce(Talk):
    """她先說話、再叫工具、之後沒有再寫字，那段話只到他那邊一次。"""

    def test_words_then_a_tool_then_nothing(self):
        heard = self.hears(wrote(WASH, "bond_note"), used("bond_note"))
        self.assertEqual("\n\n".join(heard).count("水不要給太多"), 1, heard)
        self.assertEqual("\n\n".join(heard).count("等你忙完再一起看"), 1, heard)
        self.assertEqual(self.history(), [WASH])
        self.assertEqual(len(self.prompts), 1)  # 該說的說完了，不再問她一次

    def test_words_before_and_after_the_tool_both_arrive(self):
        self.assertEqual(self.hears(wrote("我去看看喔", "read"), used("read"), wrote("看完了，第二頁有錯字")), ["我去看看喔", "看完了，第二頁有錯字"])
        self.assertEqual(self.history(), ["我去看看喔\n\n看完了，第二頁有錯字"])

    def test_the_same_words_said_twice_on_purpose_arrive_twice(self):
        self.assertEqual(self.hears(wrote("加油！", "now_doing"), used("now_doing"), wrote("加油！")), ["加油！", "加油！"])
        self.assertEqual(self.history(), ["加油！\n\n加油！"])

    def test_no_words_midway_is_as_before(self):
        self.assertEqual(self.hears(wrote("", "read"), used("read"), wrote("看完了")), ["看完了"])
        self.assertEqual(self.hears(wrote("嗯嗯"), text="在嗎"), ["嗯嗯"])

    def test_a_list_he_has_to_press_comes_once_with_the_answer(self):
        ask = "要刪這個嗎\n〔待確認動作〕刪除｜D:\\a.txt"
        self.assertEqual("\n".join(self.hears(wrote(ask, "bond_note"), used("bond_note"))).count("要刪這個嗎"), 1)

    def test_work_done_but_never_told_is_asked_once_more(self):
        """說了一句就去做事，做完一個字都沒寫：他只收到「我找找」。告訴她這件事，要不要說由她決定。"""
        self.scripts = [[wrote("我找找", "web_search"), used("web_search")], [wrote("找到了，在書架上")]]
        self.say("幫我找那本食譜")
        self.assertEqual(len(self.prompts), 2)
        self.assertIn("「我找找」", self.prompts[1])
        self.assertEqual(self.history(), ["我找找\n\n找到了，在書架上"])

    def test_she_may_leave_it_there(self):
        for last in ([wrote("[SILENT]")], []):
            with self.subTest(last=last):
                self.scripts = [[wrote("改好了，存在原本的地方", "write"), used("write")], last]
                self.assertEqual(self.hears(text="幫我改一下"), ["改好了，存在原本的地方"])


class Midway(Talk):
    """想的不會變成泡泡；她寫在工具之間的話照樣送出（不看是哪國話）；她每一則都知道他看得到。"""

    def test_what_she_thinks_never_becomes_a_bubble(self):
        heard = self.hears(wrote("我去看看喔", "read", thought=ENGLISH), used("read"), wrote("看完了", thought="Now I should reply."))
        self.assertEqual(heard, ["我去看看喔", "看完了"])

    def test_what_she_writes_is_never_dropped_by_language(self):
        self.assertEqual(self.hears(wrote(ENGLISH, "read"), used("read"), wrote("寫完了")), [ENGLISH, "寫完了"])

    def test_she_knows_on_every_message(self):
        for n in range(3):
            self.clock.tick(600)
            self.scripts = [[wrote("好")]]
            self.host.receive({"channel": "app", "chat": "app", "sender": OWNER, "message_id": f"k{n}", "text": "幫我改這兩個檔",
                               "hint": discord_media.outbox_note(f"D:/out/ab12cd3{n}")})
            self.assertTrue(self.host.process_one())
            self.assertEqual(self.prompts[-1].count(xl_host.MIDWAY), 1)
            self.assertLess(self.prompts[-1].index(xl_host.MIDWAY), self.prompts[-1].index("【這句】"))


if __name__ == "__main__":
    unittest.main()

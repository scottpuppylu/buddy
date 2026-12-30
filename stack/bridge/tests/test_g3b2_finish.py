"""大腦路徑的送出前清理（xl_finish.finish_reply）用 xl_base.finish_core。
每一關都要真的跑到：to_traditional、cut_guard；
SILENT／只剩內部字不送；工具查到的網址不標未核對。
不連模型、不碰線上 DB。"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_guard  # noqa: E402
import line_style  # noqa: E402
import xl_base  # noqa: E402
import xl_finish  # noqa: E402
import xl_host  # noqa: E402
import xl_turn  # noqa: E402
import xl_sqlite  # noqa: E402

OWNER = "U_owner_fake_fin"


class GuardDefaults(unittest.TestCase):
    """每個測試都把開關放回模組預設（apply_guards 會改全域）。"""

    def setUp(self):
        self._saved = (line_guard.PAST_MODE, line_guard.CUT_GUARD, line_style.HANT_ON)
        line_guard.PAST_MODE, line_guard.CUT_GUARD, line_style.HANT_ON = "log", True, True

    def tearDown(self):
        line_guard.PAST_MODE, line_guard.CUT_GUARD, line_style.HANT_ON = self._saved


class EachCleanupRuns(GuardDefaults):
    TEXT = "（歪頭）这个我觉得超好吃——你下次也試試看。我們上次一起去那家店吃到半夜。我後來去了那個地方然後"

    def spies(self):
        names = [(line_style, "to_traditional"), (line_guard, "was_cut"), (line_guard, "trim_cut")]
        patches = {name: mock.patch.object(mod, name, wraps=getattr(mod, name)) for mod, name in names}
        return patches

    def test_cleanups_run_on_new_path(self):
        patches = self.spies()
        spies = {name: p.start() for name, p in patches.items()}
        self.addCleanup(mock.patch.stopall)
        done = xl_finish.finish_reply(self.TEXT, channel="discord", prompt="今天好累喔",
                                      finish="max-tokens")
        for name in ("to_traditional", "was_cut", "trim_cut"):
            self.assertTrue(spies[name].called, f"{name} 沒跑到")
        out = done["text"]
        self.assertIn("歪頭", out)             # 舞台動作、講到過去的句子只記錄，不刪
        self.assertIn("我們上次一起去", out)
        self.assertNotIn("这个", out)          # to_traditional
        self.assertIn("——", out)               # 標點是她的，不動
        self.assertNotIn("地方然後", out)  # cut_guard
        self.assertTrue(done["bubbles"])

    def test_switches_off_skip_the_cleanup(self):
        line_style.HANT_ON = False
        done = xl_finish.finish_reply("（笑）这个好吃喔。", channel="discord", prompt="今天好累喔")
        self.assertIn("这个", done["text"])
        self.assertIn("笑", done["text"])

    def test_apply_guards_reads_owner_settings(self):
        db = sqlite3.connect(":memory:")
        with mock.patch.object(line_style, "apply_guards", wraps=line_style.apply_guards) as spy:
            xl_finish.finish_reply("好啊", channel="discord", sender=OWNER, db=db, prompt="要不要吃宵夜")
        spy.assert_called_once_with(db, OWNER)
        db.close()

    def test_goes_through_finish_core(self):
        with mock.patch.object(xl_base, "finish_core", wraps=xl_base.finish_core) as spy:
            xl_finish.finish_reply("好啊。", channel="discord", prompt="要不要吃宵夜")
        self.assertEqual(spy.call_count, 1)
        self.assertTrue(spy.call_args.kwargs["guard"])

    def test_guard_state_lists_flags(self):
        self.assertEqual(set(xl_finish.guard_state()), set(xl_finish.GUARD_FLAGS))


class Refusals(GuardDefaults):
    def test_silent_and_empty_are_not_sent(self):
        for text in ("[SILENT]", "  ", "", None, "[SILENT] 我不想回"):
            done = xl_finish.finish_reply(text)
            self.assertEqual(done["bubbles"], [])
            self.assertEqual(done["refused"], "silent")

    def test_internal_only_reply_is_refused(self):
        raw = "<thinking>想一下</thinking>\n<tool_call>{\"x\":1}</tool_call>"
        done = xl_finish.finish_reply(raw)
        self.assertEqual(done["bubbles"], [])
        self.assertEqual(done["refused"], "internal_only")

    def test_spoken_gate_keeps_the_words(self):
        # 說話閘門用 xl_spoken.gate（只有一份）；協定格式拿掉，她的句子一句都不少
        done = xl_finish.finish_reply("<thinking>嗯</thinking>好啊，等你\n【剛說過】你說要吃拉麵")
        self.assertIn("好啊", done["text"])
        self.assertIn("拉麵", done["text"])
        self.assertNotIn("thinking", done["text"])
        self.assertEqual(done["removed"]["stripped"], 1)
        self.assertFalse(hasattr(xl_finish, "spoken_only"))


class Evidence(GuardDefaults):
    def test_tool_urls_are_not_marked_unverified(self):
        url = "https://example.com/weather/today"
        done = xl_finish.finish_reply(f"今天會下雨，帶傘喔。來源 {url}", prompt="今天天氣", evidence_urls=(url,),
                                      tools_called=("web_search",))
        self.assertIn(url, done["text"])
        self.assertNotIn("未核對", done["text"])

    def test_unknown_url_is_marked(self):
        done = xl_finish.finish_reply("看這個 https://example.org/made-up 就知道了。", prompt="有推薦嗎")
        self.assertIn("未核對", done["text"])


class SyncWrapper(GuardDefaults):
    def test_sync_wrapper_refuses_inside_loop(self):
        async def inner():
            with self.assertRaises(RuntimeError):
                xl_finish.finish_reply("好")
        asyncio.run(inner())


class HostUsesFinish(GuardDefaults):
    """大腦一輪回來 → TurnFlow.finish → xl_finish（不是直接拆泡泡）。"""

    def test_reply_through_host_is_cleaned(self):
        db = xl_sqlite.connect(":memory:")
        brain = xl_host.EchoBrain(fn=lambda turn: "（笑）这个可以。\n\n[SILENT]")
        host = xl_host.Host(brain, db=db, owner_ids=[OWNER], turn=xl_turn.TurnFlow())
        try:
            host.receive({"channel": "discord", "chat": "c", "sender": OWNER, "message_id": "h1", "text": "可以嗎"})
            self.assertTrue(host.process_one())
            sent = [b["text"] for b in host.take("discord")]
            self.assertEqual(sent, ["（笑）這個可以。"])
        finally:
            host.stop()
            db.close()

    def test_without_turn_g30_behavior_is_unchanged(self):
        db = xl_sqlite.connect(":memory:")
        brain = xl_host.EchoBrain(fn=lambda turn: "（笑）这个可以")
        host = xl_host.Host(brain, db=db, owner_ids=[OWNER])
        try:
            host.receive({"channel": "discord", "chat": "c", "sender": OWNER, "message_id": "h2", "text": "可以嗎"})
            host.process_one()
            self.assertEqual([b["text"] for b in host.take("discord")], ["（笑）这个可以"])
        finally:
            host.stop()
            db.close()


if __name__ == "__main__":
    unittest.main()

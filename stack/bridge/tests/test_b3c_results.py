"""得意、不好意思、後悔綁在她做的事的結果上。

不在出口擋她的話；抽查靠背後的紀錄。一律假資料、:memory: 或系統暫存的 sqlite。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_self_mem as base  # noqa: E402  # 會把 bridge 加進 sys.path

import line_mood  # noqa: E402
import mylog_mcp  # noqa: E402
import webread_mcp  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_notes  # noqa: E402
import xl_shelf  # noqa: E402

OWNER = base.OWNER
STACK = Path(__file__).resolve().parents[2]


class HowFarSheRead(unittest.TestCase):
    """沒看完卻說看完的根因：換了會話，她看不到自己讀到哪裡。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="b3c5_")
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "visits.jsonl"
        env = mock.patch.dict(os.environ, {"WEBREAD_LOG": str(self.log), "DSH_LINE_WEBREAD_VISITS": str(self.log),
                                           "WEBREAD_MAX_CHARS": "1000"})
        env.start()
        self.addCleanup(env.stop)
        away = mock.patch.object(webread_mcp.open_copy, "find", return_value="")  # 測試不連網
        away.start()
        self.addCleanup(away.stop)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def fetch(self, title, chars, truncated=False):
        page = {"final_url": f"https://example.com/{title}", "title": title, "text": "字" * chars, "truncated": truncated}
        with mock.patch.object(webread_mcp, "fetch_page", return_value=page):
            # 一個字都沒有的頁現在老實說讀不到（以前當成讀成功）
            self.assertEqual(webread_mcp.tool_fetch({"url": page["final_url"]})["isError"], not chars)

    def facts(self):
        return xl_idle.chat_facts(self.db, OWNER, time.time() + 1)

    def test_partly_read_page_says_how_far(self):
        self.fetch("上釉手法", 5000)
        row = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual((row["chars"], row["shown"], row["cut"]), (5000, 1000, False))
        for text in (self.facts(), mylog_mcp.visit_lines(self.log, 0, time.time() + 9)[0][2]):
            self.assertIn("上釉手法", text)
            self.assertIn("只讀到前面一小部分", text)  # 多少字是程式的帳，不給她照著唸

    def test_whole_page_says_whole(self):
        self.fetch("拉坯姿勢", 800)
        self.assertIn("整頁都讀到", self.facts())

    def test_cut_page_is_not_called_whole(self):
        self.fetch("超長網頁", 900, truncated=True)
        self.assertIn("網頁太大，只讀到前面一部分", self.facts())
        self.assertNotIn("整頁", self.facts())

    def test_empty_page_is_not_called_read(self):
        self.fetch("空白頁", 0)
        self.assertIn("抓不到文字", self.facts())

    def test_old_rows_without_length_stay_plain(self):
        self.log.write_text(json.dumps({"at": time.time(), "url": "https://example.com/a", "title": "舊紀錄"}) + "\n",
                            encoding="utf-8")
        facts = self.facts()
        self.assertIn("看過〈舊紀錄〉", facts)
        self.assertNotIn("讀到", facts)

    def test_wake_sees_the_same(self):
        self.fetch("上釉手法", 5000)
        xl_shelf.settle(self.db, self.log, time.time() + 1)
        self.assertIn("只讀到前面一小部分", xl_idle.more_facts(self.db, OWNER, time.time() + 1))

    def test_nothing_read_adds_nothing(self):
        self.assertNotIn("看過", self.facts())

    def test_old_table_is_upgraded(self):
        self.db.execute("CREATE TABLE xl_shelf (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, url TEXT NOT NULL "
                        "UNIQUE, title TEXT NOT NULL, source TEXT NOT NULL, topic TEXT NOT NULL, read_at REAL)")
        self.db.execute("INSERT INTO xl_shelf (at, url, title, source, topic, read_at) VALUES (1, 'u', '很久以前', 'visit', '', 1)")
        self.fetch("上釉手法", 5000)
        self.assertIn("只讀到前面一小部分", self.facts())

    def test_memory_db_without_env_reads_no_file(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("DSH_LINE_WEBREAD_VISITS")
            self.assertIsNone(xl_shelf.visits(self.db))


class SaidCheckedButDidNot(base.Base):
    """說查了其實沒查。她看得到自己實際做了什麼；句子照送。"""

    def test_fact_is_in_her_context_next_turn(self):
        self.brain.results = [{"ok": True, "text": "我查過了，明天不會下雨。", "usage": {}, "tools_called": []}]
        self.say("明天會下雨嗎")
        self.assertEqual([i["text"] for i in self.host.items.values()][-1], "我查過了，明天不會下雨。")
        prompt = self.say("真的嗎", mid="2")
        self.assertIn(xl_notes.NO_TOOLS, prompt)
        self.assertEqual(xl_mind.active(self.db, OWNER, now=self.now), [])  # 要不要補查由她決定，程式不替她記成答應的事

    def test_the_fact_does_not_depend_on_her_words(self):
        """五句講過查了＋一句整理心情：沒叫工具就是那句事實，叫了就沒有；她怎麼說都一樣。"""
        said = ("我查了一下，明天會下雨", "我看過你昨天那句話就想笑", "我找過好幾種說法哄你都沒用",
                "剛翻到資料，那間週一公休", "我去網站上確認，票還有", "我把心情整理好了")
        for n, text in enumerate(said):
            for tools, told in (([], True), (["web_search"], False)):
                self.brain.results = [{"ok": True, "text": text, "usage": {}, "tools_called": tools}]
                self.say("嗯", mid=f"a{n}{told}")
                self.assertEqual(xl_notes.NO_TOOLS in self.say("然後呢", mid=f"b{n}{told}"), told, text)
        self.assertEqual(xl_mind.active(self.db, OWNER, now=self.now), [])

    def test_the_note_is_a_fact_not_an_order(self):
        for order in ("找時間", "再回他", "應該", "不要"):
            self.assertNotIn(order, xl_notes.NO_TOOLS)


class FeelingsTiedToWhatSheDid(base.Base):
    def note(self, **args):
        return mylog_mcp._mood_note(self.db, OWNER, {"action": "open", **args}, "chat")  # noqa: SLF001

    def test_background_keeps_what_she_had_done(self):
        base.reached(self.db, "剛剛傳的那篇", time.time() - 60)
        self.note(what="我傳給他的那篇他說很有用", view="有點得意")
        event = line_mood.events(self.db, OWNER)[0]
        self.assertTrue(event["ref"].startswith("reach:"), event["ref"])

    def test_nothing_to_tie_still_works(self):
        out = self.note(what="滑到一則難過的新聞", view="悶悶的")
        self.assertFalse(out["isError"])
        self.assertEqual(line_mood.events(self.db, OWNER)[0]["ref"], "")

    def test_ref_is_not_shown_to_her(self):
        base.reached(self.db, "剛剛傳的那篇", time.time() - 60)
        self.note(what="我傳給他的那篇他說很有用")
        self.assertNotIn("reach:", line_mood.inject(self.db, OWNER, where="start"))


if __name__ == "__main__":
    unittest.main()

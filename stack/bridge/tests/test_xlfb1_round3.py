"""

1. S2_LOG_ONLY 退回開關刪掉：一律只記錄，也不算沒根據的過去。
2.
3.
4. 心跳的宣告式沉默、READ_CLAIM、line_pick 的套話／猜他／舞台動作／二選一／符號、主動訊息重寫、
   桌寵素材池的「？」過濾：全部只記規則名（guard_events），不丟她的話。筆記編號對不到照擋（機器格式，不是她的話）。
每項至少 3 個貼近邊界的正常反例。假模型、記憶體 DB、暫存紀錄檔（測完刪），不花 API。"""
import datetime
import json
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import line_guard
import line_heartbeat as H
import line_reachout
import line_style
import xl_base
import xl_life as L


EVENT_KEYS = {"ts", "rule", "type", "action", "where", "count"}
HERE = Path(__file__).resolve().parent


class Events(unittest.TestCase):
    """guard_events 指到暫存檔；每個測試結束刪掉。"""

    def setUp(self):
        handle, self.log = tempfile.mkstemp(prefix="xlfb1r3-events-", suffix=".jsonl")
        os.close(handle)
        self.env = mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": self.log})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        os.remove(self.log)

    def rows(self):
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def rules(self):
        return {row["rule"] for row in self.rows()}

    def assert_only_names(self, *texts):
        with open(self.log, encoding="utf-8") as fh:
            raw = fh.read()
        for row in self.rows():
            self.assertEqual(set(row), EVENT_KEYS)
            self.assertEqual(row["action"], "observe")
        for text in texts:
            core = re.sub(r"[\s，。！？～…、（）()]", "", text)
            if len(core) >= 4:
                self.assertNotIn(core[:4], raw)

# ---------- 退回開關刪掉 ----------


class S2SwitchGone(unittest.TestCase):
    EVIDENCE = "我剛烤好蛋糕"
    S2_TEXTS = ("你終於出現了～蛋糕烤得不錯欸。", "好久沒理我了。今天想吃什麼？", "你是不是又把我忘了 😤 晚餐吃什麼？")

    def test_switch_removed(self):
        self.assertFalse(hasattr(line_guard, "S2_LOG_ONLY"))
        source = (HERE.parent / "line_guard.py").read_text(encoding="utf-8")
        self.assertNotIn("S2_LOG_ONLY", source)

    def test_s2_lines_are_not_an_ungrounded_past(self):
        for text in self.S2_TEXTS:
            self.assertEqual(line_guard.past_report(text, self.EVIDENCE), [], text)

    def test_s2_lines_pass_send_guards_every_mode(self):
        saved = line_guard.PAST_MODE
        try:
            for mode in ("log", "off"):
                line_guard.PAST_MODE = mode
                for text in self.S2_TEXTS[:2]:
                    self.assertIn(text[:4], xl_base.send_guards(text, self.EVIDENCE), (mode, text))
        finally:
            line_guard.PAST_MODE = saved

    def test_ungrounded_past_is_still_recorded(self):
        self.assertEqual(line_guard.past_report("你上次說想學吉他。今天想吃什麼？", "在幹嘛"),
                         [("drop", "你上次說想學吉他。")])


# ---------- 心跳／主動訊息／素材池只記錄 ----------


if __name__ == "__main__":
    unittest.main()

"""說錯的事、通道那一行、設定。

每輪怎麼組由 test_xlparity／test_dchuman1（xl_host）驗。

假模型（只記下收到的 messages）、記憶體 DB、合成內容；0 次真模型呼叫，不連任何服務。
"""
import re
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_facts  # noqa: E402
import line_inner  # noqa: E402
import line_memory  # noqa: E402
import pet_ask  # noqa: E402
import xl_scene as XS  # noqa: E402

NOW = time.mktime((2026, 12, 5, 21, 30, 0, 0, 0, -1))
DAY = 86400


def memdb():
    return sqlite3.connect(":memory:")


def err(i, ts, kind="fact", wrong=None, right=None):
    return {"id": i, "ts": ts, "kind": kind, "wrong": wrong or f"錯的說法{i}", "right": right or f"正確的是{i}"}


class Test17Errors(unittest.TestCase):
    """0 條整段不出現；6 條留最新 5；超過 300 字截；超過 14 天不帶；改 ob_errors_days／n 生效。"""

    def test_none(self):
        self.assertEqual(XS.errors_block([], now=NOW), "")

    def test_latest_five(self):
        rows = [err(i, NOW - i * 60, right=f"第{i}條") for i in range(6)]
        text = XS.errors_block(rows, now=NOW)
        for i in range(5):
            self.assertIn(f"第{i}條", text)
        self.assertNotIn("第5條", text)

    def test_truncated(self):
        rows = [err(i, NOW - i, wrong="錯" * 150, right="對" * 150) for i in range(3)]
        text = XS.errors_block(rows, now=NOW)
        self.assertLessEqual(len(text), 300)

    def test_old_excluded_and_settings(self):
        rows = [err(1, NOW - 3 * DAY), err(2, NOW - 20 * DAY), err(3, NOW - 40 * DAY)]
        self.assertIn("正確的是1", XS.errors_block(rows, now=NOW))
        self.assertNotIn("正確的是2", XS.errors_block(rows, now=NOW))
        db = memdb()
        line_inner.init(db)
        XS.set_option(db, "u1", "ob_errors_days", "30")
        text = XS.errors_block(rows, days=int(XS.setting(db, "u1", "ob_errors_days")), now=NOW)
        self.assertIn("正確的是2", text)
        self.assertNotIn("正確的是3", text)
        XS.set_option(db, "u1", "ob_errors_n", "3")
        many = [err(i, NOW - i) for i in range(8)]
        text = XS.errors_block(many, n=int(XS.setting(db, "u1", "ob_errors_n")), now=NOW)
        self.assertEqual(text.count("- "), 3)

    def test_only_facts_and_what_she_marked_as_can(self):
        """是不是「我以為自己不能」由整理的她標（can），不看有沒有「工具、做不到」這些字。"""
        can = ("我沒有開網頁的工具", "我以為我讀不到這個檔，其實可以", "我說我沒辦法幫你開檔案", "我說過我不會剪影片")
        for wrong in can:
            self.assertIn(wrong, XS.errors_block([err(1, NOW - 10, "can", wrong, "其實可以")], now=NOW))
        rows = [err(1, NOW - 10, "fact"),
                err(2, NOW - 20, "work", "我說那場比賽做不到逆轉", "結果贏了"),
                err(3, NOW - 30, "work", "我把他寫的短句當成在問我", "那只是在念歌詞"),
                err(4, NOW - 40, "work", "把檔名念成一長串英文", "檔名不用念出來")]
        text = XS.errors_block(rows, now=NOW)
        self.assertIn("正確的是1", text)
        for other in ("逆轉", "保有自己的個性", "不准念"):
            self.assertNotIn(other, text)

    def test_the_mark_reaches_the_book(self):
        db = memdb()
        line_facts.ensure(db)
        context = mock.Mock(log_error=lambda *a: line_facts.log_error(db, *a, now=NOW - 5))
        said = "你明明就可以幫我開檔案"
        line_memory.log_corrections(mock.Mock(context=context), [
            {"wrong": "我說我沒辦法幫你開檔案", "right": "可以開", "evidence": said, "kind": "can"}], [(said, "m1", NOW)])
        self.assertIn("沒辦法幫你開檔案", XS.errors_block(line_facts.recent_errors(db), now=NOW))

    def test_reads_real_errors_log_shape(self):
        db = memdb()
        line_facts.ensure(db)
        line_facts.log_error(db, "fact", "說成 10/31", "其實是 10/30", now=NOW - 100)
        rows = line_facts.recent_errors(db, 50)
        self.assertIn("其實是 10/30", XS.errors_block(rows, now=NOW))


class ChannelLine(unittest.TestCase):
    def test_who_is_listening(self):
        for channel, name in XS.CHANNELS.items():
            self.assertIn(name, XS.channel_line(channel))
        self.assertIn("只有他", XS.channel_line("discord"))
        # App 上她寫得出按鈕：給她看的寫法，程式真的認得
        rest, choices = pet_ask.parse_choices("你選。\n" + re.search("〔選項：[^〕]*〕", XS.channel_line("app")).group())
        self.assertEqual((rest, choices), ("你選。", ("第一個", "第二個")))
        self.assertIn("有別人（這句是小明說的）", XS.channel_line("discord", "mixed", "小明"))


class ClipTest(unittest.TestCase):
    def test_keeps_head_and_tail(self):
        out = XS.clip("頭" + "中" * 5000 + "尾", 1200)
        self.assertLessEqual(len(out), 1200)
        self.assertTrue(out.startswith("頭") and out.endswith("尾"))
        self.assertEqual(XS.clip("短短一句", 1200), "短短一句")


class SettingsTest(unittest.TestCase):
    def test_ranges(self):
        db = memdb()
        line_inner.init(db)
        state = XS.panel_state(db, "u1")
        self.assertEqual({n: state[n] for n in XS.SETTINGS},
                         {"ob_errors_days": "14", "ob_errors_n": "5", "ob_core_chars": "8000"})
        for name in XS.SETTINGS:
            self.assertIn("不認得", XS.set_option(db, "u1", name, "7777"))
        self.assertIn("30", XS.set_option(db, "u1", "ob_errors_days", "30"))
        self.assertEqual(XS.setting(db, "u1", "ob_errors_days"), "30")

    def test_dead_settings_are_gone(self):
        """沒人讀的四格拿掉了，存著舊值也不影響其他格。"""
        db = memdb()
        line_inner.init(db)
        for name in ("ob_memory_chars", "ob_scene_handoff_chars", "ob_summary_chars", "ob_scene_total"):
            line_inner.set_setting(db, "u1", name, "800")
            self.assertEqual(XS.set_option(db, "u1", name, "800"), "不認得這個設定。")
        self.assertEqual(XS.setting(db, "u1", "ob_core_chars"), "8000")


if __name__ == "__main__":
    unittest.main()

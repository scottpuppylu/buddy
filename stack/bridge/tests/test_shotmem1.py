"""便條寫明是哪天的、my_log 列得到圖、讀網頁算查網路、開過的網址不標未核對。
全部用假資料，不打模型；檔案放系統暫存區，做完就刪。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from test_audit1_work import OWNER  # noqa: E402  # 會把 bridge 加進 sys.path

import dsh_service  # noqa: E402
import line_guard  # noqa: E402
import line_ownlife  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_finish  # noqa: E402
import xl_rotate  # noqa: E402
import xl_work  # noqa: E402
from test_xlwork1 import note  # noqa: E402

NOW = datetime(2026, 12, 22, 9, 0).timestamp()


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute).timestamp()


class NoteDate(unittest.TestCase):
    """便條標明是哪天的聊天。"""

    def talk(self, start, end, note="他今天傳了一張天氣圖", now=NOW, row=None):
        clock = [start]
        cfg = {"ob_rotate_input": 10 ** 9, "ob_rotate_hard": 10 ** 9, "ob_rotate_quiet": 30, "ob_rotate_rounds": 12}
        rot = xl_rotate.Rotation(None, clock=lambda: clock[0], cfg=cfg.get, prefix=lambda: "p")
        rot.session("b")
        for when in dict.fromkeys((start, end)):
            clock[0] = when
            rot.session("b")
            rot.record("b", "嗨", {"ok": True, "text": "嗨"})
        clock[0] = now
        if note:
            rot.set_note("b", note)
        rot.request("b")
        rot.session("b")
        return rot

    def line(self, *args, **kw):
        text = self.talk(*args, **kw).take_handoff("b")
        return next((one for one in text.splitlines() if one.startswith("（這是 ")), "")

    # 該有
    def test_same_day(self):
        self.assertIn("12/21 晚上 7 點多到晚上 9 點半", self.line(at(21, 19, 12), at(21, 21, 30)))
        self.assertIn("是指那天", self.line(at(21, 19, 12), at(21, 21, 30)))

    def test_short_talk_says_one_time(self):
        got = self.line(at(21, 19, 12), at(21, 19, 14))
        self.assertIn("12/21 晚上 7 點多", got)
        self.assertNotIn("到", got)

    def test_talk_over_midnight(self):
        got = self.line(at(20, 23, 0), at(21, 0, 30))
        self.assertIn("12/20 ", got)
        self.assertIn("到 12/21 ", got)
        self.assertIn("是指那時候", got)

    def test_days_later_still_the_talk_day(self):
        got = self.line(at(18, 14, 0), at(18, 14, 5))
        self.assertIn("12/18 下午 2 點", got)
        self.assertNotIn("12/22", got)

    # 不該變
    def test_no_exact_minutes_or_numbers(self):
        got = self.line(at(21, 19, 12), at(21, 21, 34))
        self.assertNotRegex(got, r"\d:\d\d|〔|#|gen")

    def test_note_itself_untouched_and_given_once(self):
        rot = self.talk(at(21, 19), at(21, 20), note="原文「今天」一字不改")
        text = rot.take_handoff("b")
        self.assertTrue(text.startswith(xl_rotate.MARK + xl_rotate.NOTE_HEAD + "\n（這是 "), text)
        self.assertTrue(text.endswith("\n原文「今天」一字不改\n" + xl_rotate.NOTE_END), text)
        self.assertEqual(rot.take_handoff("b"), "")

    def test_no_note_no_line(self):
        self.assertEqual(self.line(at(21, 19), at(21, 20), note=""), "")

    def test_unknown_time_no_line(self):
        self.assertEqual(xl_rotate.written_line(None, 0), "")
        self.assertEqual(xl_rotate.written_line(at(21, 19), None), "")


class Pictures(unittest.TestCase):
    """my_log 列得到他傳的圖。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="shotmem1-")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        line_ownlife.init(self.db)
        line_ownlife._shots_init(self.db)
        self.here = self.add("weather.png", at(21, 20, 5))
        self.gone = self.add("game.png", at(21, 21, 0), keep=False)
        self.old = self.add("chat.png", at(18, 12, 50))

    def add(self, name, when, keep=True):
        path = self.dir / f"{int(when)}-{name}"
        if keep:
            path.write_bytes(b"x")
        self.db.execute("INSERT INTO ownlife_shots (path, name, mime, size, chat_id, turn_at, status) "
                        "VALUES (?,?,?,?,?,?,?)", (str(path), name, "image/png", 1, "c1", when, "unnoted"))
        return str(path)

    def ask(self, **args):
        with mock.patch.object(mylog_mcp, "SEES", args.pop("sees", True)):
            return mylog_mcp.search(self.db, args, NOW)

    # 該列
    def test_kind_shot_day_name_place(self):
        got = self.ask(kind="shot", day="yesterday")
        line = next(one for one in got.splitlines() if "weather.png" in one)
        self.assertIn("2026-12-21 晚上 8 點 他傳給我一張圖", line)
        self.assertIn(self.here, line)
        self.assertIn("read_image 打得開", line)

    def test_all_and_read_also_list_it(self):
        for kind in ("all", "read"):
            got = self.ask(kind=kind, day="yesterday")
            self.assertIn("weather.png", got, kind)
            self.assertIn("他傳給我 2 張圖", got, kind)

    def test_any_word_for_picture_finds_it(self):
        for word in ("截圖", "圖片", "照片", "weather"):
            self.assertIn("weather.png", self.ask(query=word, day="yesterday"), word)

    def test_missing_file_said_plainly(self):
        line = next(one for one in self.ask(kind="shot", day="yesterday").splitlines() if "game.png" in one)
        self.assertIn("圖檔已經不在了", line)
        self.assertNotIn(self.gone, line)
        self.assertNotIn("read_image", line)

    def test_long_path_is_not_cut(self):
        deep = self.dir / ("d" * 60) / ("e" * 60)
        deep.mkdir(parents=True)
        path = deep / "long.png"
        path.write_bytes(b"x")
        self.db.execute("INSERT INTO ownlife_shots (path, name, turn_at, status) VALUES (?,?,?,?)",
                        (str(path), "long.png", at(21, 22), "unnoted"))
        self.assertIn(str(path), self.ask(kind="shot", day="yesterday"))

    # 不該列
    def test_other_day_not_listed(self):
        self.assertNotIn("chat.png", self.ask(kind="shot", day="yesterday"))
        self.assertIn("chat.png", self.ask(kind="shot", day="2026-12-18"))

    def test_other_kinds_not_listed(self):
        for kind in ("said", "feed", "mood", "chat", "diary"):
            self.assertNotIn("weather.png", self.ask(kind=kind, day="yesterday"), kind)

    def test_other_query_not_listed(self):
        self.assertNotIn("weather.png", self.ask(query="機車", day="yesterday"))

    def test_standby_mode_hides_them(self):
        with mock.patch.object(mylog_mcp.xl_shared, "_standby", return_value=True):
            got = self.ask(kind="shot", day="yesterday")
        self.assertNotIn("weather.png", got)
        self.assertNotIn("張圖", got)

    def test_no_content_no_number_no_tool_she_lacks(self):
        self.db.execute("UPDATE ownlife_shots SET reason='圖裡是高雄天氣'")
        got = self.ask(kind="shot", day="yesterday", sees=False)
        for bad in ("高雄", "shot:", "read_image", "20:05"):
            self.assertNotIn(bad, got)

    def test_two_owners_do_not_double(self):
        self.db.execute("INSERT INTO owners VALUES ('U_second')")
        self.assertEqual(self.ask(kind="shot", day="yesterday").count("weather.png"), 2)  # 路徑一次、檔名一次


class ToolWords(unittest.TestCase):
    """讀網頁是查網路，讀本機檔案是看檔案。"""

    def word(self, tool):
        return next((word for pattern, word in xl_work.TOOL_WORDS if pattern.search(tool)), "")

    def test_web_is_the_web(self):
        for tool in ("mcp__webread__fetch", "mcp__webread__search", "web_fetch", "web_search", "browser_open"):
            self.assertEqual(self.word(tool), "查網路", tool)

    def test_local_files_stay_files(self):
        for tool in ("read", "read_file", "read_image", "glob", "grep", "search_files", "list_dir"):
            self.assertEqual(self.word(tool), "看檔案", tool)

    def test_others_unchanged(self):
        for tool in ("mcp__ghread__list_commits", "pwsh", "mcp__mylog__my_log"):
            self.assertNotEqual(self.word(tool), "查網路", tool)


class OpenedUrls(unittest.TestCase):
    """真的開過的網址不標未核對，其他照標。"""
    URL = "https://example.com/post/42"

    def result(self, tool="mcp__webread__fetch", ok=True, url=None):
        return {"trace": [{"tool": tool, "brief": "x", "ok": ok, "url": url or self.URL}]}

    def marked(self, result, reply=None):
        got = xl_finish.finish_reply(reply or f"在這裡 {self.URL}", channel="discord", sender=OWNER, prompt="連結給我",
                                     db=None, tools_called=(), evidence_urls=xl_work.opened_urls(result), gated=True, split=False)
        text = got if isinstance(got, str) else json.dumps(got, ensure_ascii=False, default=str)
        return line_guard.UNVERIFIED in text

    # 不再標
    def test_opened_is_not_marked(self):
        self.assertFalse(self.marked(self.result()))
        self.assertFalse(self.marked(self.result("web_fetch")))
        self.assertFalse(self.marked(self.result(url=self.URL + "?utm_source=x")))

    # 照標
    def test_not_opened_is_marked(self):
        self.assertTrue(self.marked({}))
        self.assertTrue(self.marked(self.result(ok=False)))
        self.assertTrue(self.marked(self.result(ok=None)))
        self.assertTrue(self.marked(self.result("mcp__mylog__read_later")))
        self.assertTrue(self.marked(self.result(url="https://example.com/post/41")))

    def test_trace_keeps_the_whole_url(self):
        guard = dsh_service.TaskGuard(lambda: None, max_seconds=60, max_tools=50)
        url = "https://example.com/" + "a" * 300
        guard.observe(note("tool/call/started", toolName="mcp__webread__fetch", toolCallId="1", arguments={"url": url}))
        guard.observe(note("tool/call/completed", toolCallId="1", result={"content": "x"}))
        guard.observe(note("tool/call/started", toolName="read_file", toolCallId="2", arguments={"path": "D:/a.md"}))
        trace = dsh_service.public_trace(guard.trace)
        self.assertEqual(xl_work.opened_urls({"trace": trace}), (url,))
        self.assertNotIn("url", trace[1])


if __name__ == "__main__":
    unittest.main()

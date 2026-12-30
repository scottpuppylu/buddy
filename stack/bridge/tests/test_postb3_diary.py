"""

舊的夜間摘要（封存庫 diary 表）一個字都不動、照樣查得到；讀日記的地方新舊兩種都讀。
全部假句子，資料庫放系統暫存區。
"""
import asyncio
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_memory  # noqa: E402
import line_month  # noqa: E402
import line_nightly as N  # noqa: E402
import line_spend  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_diary  # noqa: E402
import xl_links  # noqa: E402

DAY = 86400
NOW = time.mktime((2026, 11, 18, 5, 40, 0, 0, 0, -1))  # 週三 05:40
OWNER = "U-owner"
OLD_DAY, BOTH_DAY, NEW_DAY = "2026-11-10", "2026-11-11", "2026-11-12"  # 都在上週
OLD_TEXT = "他說晚餐吃了牛肉麵"
OLD_BOTH = "他去看牙醫"
MINE_BOTH = "今天看完一部貓的紀錄片，結尾有點鼻酸"
MINE_NEW = "下雨，我把那篇講潮汐的文章讀完了"


class Web:
    """Open WebUI 假身：記下每次叫模型的系統提示詞和內容，照開頭回 JSON。"""
    model = "deepseek-flash"

    def __init__(self, replies=None):
        self.replies, self.asked = replies or {}, []

    async def call(self, method, path, json=None, **kwargs):  # noqa: A002
        if method == "GET":
            return []
        if path != "/api/chat/completions":
            return {}
        system, user = json["messages"][0]["content"], json["messages"][1]["content"]
        self.asked.append((system, user))
        reply = next((r for head, r in self.replies.items() if system.startswith(head)), "{}")
        return {"choices": [{"message": {"content": reply}}]}


WEEK = {"你是小星的日記整理器": '{"summary":"夜間代寫的","importance":"中","sources":[1]}',  # 舊寫入器還在的話會真的寫進去
        "你是小星，在寫給自己看的週記": '{"summary":"這週看了紀錄片","importance":"中","days":[]}'}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive_path = os.path.join(self.tmp.name, "archive.sqlite3")
        self.line_path = os.path.join(self.tmp.name, "line.sqlite3")
        self.ctx = LC.LineContext(self.archive_path)
        self.addCleanup(self.ctx.db.close)
        self.line = sqlite3.connect(self.line_path)
        self.addCleanup(self.line.close)
        self.line.execute("CREATE TABLE owners (sender TEXT)")
        self.line.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        xl_diary.write(self.line, BOTH_DAY, "草稿，還沒寫完", now=NOW - 7 * DAY)
        xl_diary.write(self.line, BOTH_DAY, MINE_BOTH, now=NOW - 7 * DAY + 60)
        xl_diary.write(self.line, NEW_DAY, MINE_NEW, now=NOW - 6 * DAY)
        self.line.commit()
        ledger = mock.patch.object(line_memory, "SELF_LEDGER", self.line)
        ledger.start()
        self.addCleanup(ledger.stop)
        with self.ctx.db:
            for day, text in ((OLD_DAY, OLD_TEXT), (BOTH_DAY, OLD_BOTH)):
                self.ctx.db.execute("INSERT INTO diary (day, text, ts, importance, sources) VALUES (?, ?, 0, '中', '[]')",
                                    (day, text))
            for back in (1, 2):  # 昨天、前天他都有說話：以前今晚會幫這兩天代寫
                at = int(NOW) - back * DAY + 4 * 3600
                for i in range(3):
                    self.ctx.db.execute("INSERT INTO archive VALUES (?, 'c1', 'user', ?, ?)",
                                        (f"m{back}-{i}", f"聊天第 {i} 句", at + i * 60))

    def old_rows(self, db=None):
        return (db or self.ctx.db).execute("SELECT * FROM diary ORDER BY day").fetchall()


class WriterIsGone(Base):
    def test_a_night_writes_nothing_into_the_old_table(self):
        before = self.old_rows()
        web = Web(WEEK)
        report = asyncio.run(N.run(self.ctx, web, NOW))
        self.assertEqual(self.old_rows(), before)  # 筆數和內容都沒動
        self.assertNotIn("diaries", report)
        self.assertFalse([s for s, _ in web.asked if "日記整理器" in s])
        self.assertIn("trash_purged", report)  # 別的步驟照跑

    def test_no_way_back_and_no_dead_setting(self):
        for owner, name in ((N, "write_diary"), (N, "backfill_diaries"), (N, "missing_days"), (N, "DIARY_PROMPT"),
                            (N, "BACKFILL_DAYS"), (LC.LineContext, "write_diary"), (line_month, "_waiting_diaries")):
            self.assertFalse(hasattr(owner, name), name)
        self.assertEqual(line_spend.usage_label("nightly", "diary"), "夜間整理・每日摘要")  # 以前花的錢照樣看得懂


class ReadersSeeBoth(Base):
    def test_turning_the_pages_shows_old_and_new(self):
        """他問「你以前小時候的日記呢」，她翻得到：舊的夜間整理和她自己寫的都在。"""
        out = mylog_mcp.search(self.line, {"kind": "diary", "start": OLD_DAY, "end": NEW_DAY}, NOW, archive=self.ctx.db)
        for text in (OLD_TEXT, OLD_BOTH, MINE_BOTH, MINE_NEW):
            self.assertIn(text, out)
        self.assertNotIn("草稿", out)

    def test_time_words_bring_both(self):
        start = time.mktime(time.strptime(OLD_DAY, "%Y-%m-%d"))
        block = self.ctx.window_block((start, start + 3 * DAY, "那幾天"), set())
        self.assertIn(f"{OLD_DAY} 摘要：{OLD_TEXT}", block)
        self.assertIn(MINE_BOTH, block)
        self.assertIn(MINE_NEW, block)
        self.assertNotIn("草稿", block)
        self.assertLess(block.index(MINE_BOTH), block.index(OLD_BOTH))  # 同一天她自己寫的在前
        self.assertNotIn(f"摘要：{MINE_BOTH}", block)  # 她的日記不會被標成夜間摘要

    def test_recent_diary_block(self):
        now = time.mktime((2026, 11, 13, 9, 0, 0, 0, 0, -1))
        block = self.ctx.diary_block(now)
        self.assertIn(MINE_NEW, block)
        self.assertIn(MINE_BOTH, block)
        self.assertNotIn(MINE_NEW, self.ctx.diary_block(now, {NEW_DAY}))

    def test_a_day_ends_at_midnight(self):
        start = time.mktime(time.strptime(BOTH_DAY, "%Y-%m-%d"))
        block = self.ctx.window_block((start, start + DAY, "那天"), set())
        self.assertIn(MINE_BOTH, block)
        self.assertNotIn(MINE_NEW, block)

    def test_month_chapter_sources(self):
        diaries, _ = line_month.sources(self.ctx.db, "2026-11", self.line)
        self.assertEqual(list(diaries), [OLD_DAY, BOTH_DAY, NEW_DAY])
        self.assertEqual(diaries[OLD_DAY], OLD_TEXT)
        self.assertIn(MINE_BOTH, diaries[BOTH_DAY])
        self.assertIn(OLD_BOTH, diaries[BOTH_DAY])
        self.assertIn(MINE_NEW, diaries[NEW_DAY])
        self.assertEqual(line_month.sources(self.ctx.db, "2026-10", self.line)[0], {})

    def test_links_can_point_at_her_diary(self):
        items = dict(xl_links.gather(self.line, OWNER, archive_db=self.ctx.db, now=NOW, days=9))
        self.assertEqual(items[f"mydiary:{NEW_DAY}"], MINE_NEW)
        self.assertEqual(items[f"mydiary:{BOTH_DAY}"], MINE_BOTH)
        self.assertEqual(items[f"diary:{OLD_DAY}"], OLD_TEXT)
        found = xl_links.parse(f"mydiary:{NEW_DAY} 和 diary:{OLD_DAY} 都在下雨天", set(items))
        self.assertEqual(found[0][:2], (f"mydiary:{NEW_DAY}", f"diary:{OLD_DAY}"))

    def test_corrections_to_old_summaries_still_apply(self):
        import json
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO memory_review (ts, kind, ids, note, status) VALUES (0, 'diary_fix', ?, ?, 'applied')",
                                (f'["diary:{OLD_DAY}"]', json.dumps({"day": OLD_DAY, "find": "牛肉麵", "replace": "排骨飯",
                                                                    "why": "他後來更正"}, ensure_ascii=False)))
        start = time.mktime(time.strptime(OLD_DAY, "%Y-%m-%d"))
        self.assertIn("排骨飯", self.ctx.window_block((start, start + DAY, "那天"), set()))
        self.assertIn("排骨飯", line_month.sources(self.ctx.db, "2026-11", self.line)[0][OLD_DAY])

    def test_missing_ledger_is_not_an_error(self):
        with mock.patch.object(line_memory, "SELF_LEDGER", None):
            start = time.mktime(time.strptime(OLD_DAY, "%Y-%m-%d"))
            block = self.ctx.window_block((start, start + 3 * DAY, "那幾天"), set())
        self.assertIn(OLD_TEXT, block)

    def test_panel_counts_days_she_or_the_old_program_wrote(self):
        self.assertEqual(N.panel_state(self.ctx)["diaries"], 3)


class Check(Base):
    def test_check_prints_counts_only_and_writes_nothing(self):
        self.ctx.db.commit()
        before = self.old_rows()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(N.main(["--check", "--archive", self.archive_path, "--db", self.line_path]), 0)
        text = out.getvalue()
        self.assertIn("舊的夜間摘要：2 篇（2026-11-10～2026-11-11）", text)
        self.assertIn("她自己寫的日記：2 天（2026-11-11～2026-11-12）", text)
        self.assertIn("舊程式本來還會代寫：2 天", text)
        self.assertIn("他有說話、她沒寫日記：2 天", text)
        for body in (OLD_TEXT, OLD_BOTH, MINE_BOTH, MINE_NEW, "聊天第"):
            self.assertNotIn(body, text)
        self.assertEqual(self.old_rows(), before)

    def test_check_on_a_missing_file_says_so_and_creates_nothing(self):
        ghost = os.path.join(self.tmp.name, "nope.sqlite3")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(N.main(["--check", "--archive", ghost, "--db", self.line_path]), 0)
        self.assertFalse(os.path.exists(ghost))


if __name__ == "__main__":
    unittest.main()

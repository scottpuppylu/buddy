"""5 項修正、她翻自己說過的話、離線評測工具。"""
from __future__ import annotations

import datetime
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
BRIDGE = TESTS_DIR.parent
ROOT = BRIDGE.parents[1]
EVALS = ROOT / "stack" / "evals"
for p in (str(TESTS_DIR), str(BRIDGE), str(EVALS)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("LINE_SEMANTIC", "0")

import app  # noqa: E402
import discord_routes  # noqa: E402
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_ownlife  # noqa: E402
import line_selfmem  # noqa: E402
import mylog_mcp  # noqa: E402
import transport  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_sqlite  # noqa: E402
from sort_rows import said_done  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 16, 20).timestamp()


class FakeHost:
    def __init__(self):
        self.acks = []

    async def poll(self, timeout=25):
        return []

    async def ack(self, key, ok, reason=None, ids=()):
        self.acks.append((key, ok, reason, tuple(ids)))
        return {}


class Group1BugfixTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('u1')")
        line_inner.init(self.db)
        discord_routes.migrate(self.db)
        xl_life.init(self.db)
        xl_mind.init(self.db)
        self.standby = mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False)
        self.standby.start()
        self.addCleanup(self.standby.stop)
        self.addCleanup(self.db.close)

    def test_xl_mind_past_media_dg10(self):
        # xl_mind 的心情條目（record_mood_why：程式替她開／平靜就結案）跟舊心情模型一起拿掉；
        # 心情是她自己記的事件（line_mood），程式不收尾（test_b3c_mood_events）。這裡只留「說查過、其實沒查」那幾題。
        # 由她自己認；這裡核對的是工具紀錄和她的原話（講以前看過的電影，她不會標，就沒有紀錄）
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        reply = "我剛剛幫你查了 log 記錄，沒有錯誤"
        self.assertEqual(said_done(db, "u1", reply, reply), 1)
        self.assertEqual(said_done(db, "u1", reply, reply, ["bash"]), 0)
        self.assertEqual(said_done(db, "u1", "我以前看過這部電影，結局蠻感人的", "我剛剛查了電影"), 0)  # 不是她說的


class Group2SelfmemAndDg8Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "line.sqlite3"
        self.db = sqlite3.connect(str(self.db_path))
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('u1')")
        line_inner.init(self.db)
        line_ownlife.init(self.db)
        self.standby = mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False)
        self.standby.start()
        self.addCleanup(self.standby.stop)
        self.addCleanup(self.db.close)

    def test_dg8_stance_normalization_storage_and_renders(self):
        # 無具體事實的 admit 降級回 view；有具體事實才留 admit
        self.assertEqual(line_inner.normalize_stance("admit", ""), "view")
        self.assertEqual(line_inner.normalize_stance("admit", "12/06 我確實說過那句話"), "admit")
        self.assertEqual(line_inner.normalize_stance("guess"), "guess")
        self.assertEqual(line_inner.normalize_stance("unknown"), "view")

        id_admit = line_inner.add_fact(
            self.db, "u1", "view", "小星確實答應過週末整理資料", stance="admit",
            evidence="12/06 聊天紀錄裡有明確講到", now=NOW - 2 * 86400,
        )
        id_guess = line_inner.add_fact(
            self.db, "u1", "view", "小星覺得他最近可能偏好早起", stance="guess", now=NOW - 86400,
        )
        id_fallback = line_inner.add_fact(
            self.db, "u1", "like", "小星喜歡看深海紀錄片", stance="admit", evidence="", now=NOW - 10 * 86400,
        )
        self.assertIsNotNone(id_admit)
        self.assertIsNotNone(id_guess)
        self.assertIsNotNone(id_fallback)

        # facts() 維持 4-tuple 向後相容
        rows4 = line_inner.facts(self.db, "u1")
        self.assertTrue(all(len(r) == 4 for r in rows4))
        self.assertEqual({row[0]: row[4] for row in line_inner.facts_detail(self.db, "u1")},
                         {id_admit: "admit", id_guess: "guess", id_fallback: "view"})

        # line_selfmem & xl_host 渲染穩度標籤且一般 view 不加多餘後綴
        selfmem_lines = [c for src, _at, c, _s in line_selfmem.facts(self.db, "u1", 0.0) if src.startswith("inner:")]
        self.assertTrue(any("（我認下）" in ln for ln in selfmem_lines))
        self.assertTrue(any("（我猜的）" in ln for ln in selfmem_lines))
        self.assertTrue(any("深海紀錄片" in ln and "我認下" not in ln for ln in selfmem_lines))

        core_lines = [ln for _at, ln in xl_host._core_said(self.db, "u1")]  # noqa: SLF001
        self.assertTrue(any("（我認下・說過一次）" in ln for ln in core_lines))
        self.assertTrue(any("（我猜的・說過一次）" in ln for ln in core_lines))

    def test_older_core_summary_and_mylog_limit_and_dg13(self):
        # 存入超過 7 天前的舊紀錄 → _core_older_summary 應提示 my_log，且不含「系統／夥伴／她」
        line_inner.add_fact(self.db, "u1", "like", "小星喜歡看登山紀錄片", now=NOW - 12 * 86400)
        older = xl_host._core_older_summary(self.db, "u1", NOW)  # noqa: SLF001
        self.assertIsNotNone(older)
        self.assertIn("更早之前我還有 1 件事", older[1])
        self.assertIn("my_log", older[1])
        for forbidden in ("系統", "小星", "她"):
            self.assertNotIn(forbidden, older[1])

        # my_log 支援 limit=1..20、預設仍為 5 條
        with self.db:
            for i in range(12):
                day = datetime.datetime.fromtimestamp(NOW - i * 3600).strftime("%Y-%m-%d")
                self.db.execute(
                    "INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                    "VALUES (?, ?, ?, 'web', '摘錄', ?, '主題', 'her', 1, ?)",
                    (day, f"https://example.com/{i}", f"標題{i}", f"筆記內容第{i}則測試資料", NOW - i * 60),
                )
        default_res = mylog_mcp.search(self.db, {"day": "today"}, NOW)
        self.assertIn("第 1／3 頁", default_res)
        self.assertIn("limit=20", default_res)
        wide_res = mylog_mcp.search(self.db, {"day": "today", "limit": 20}, NOW)
        self.assertIn("第 1／1 頁", wide_res)
        self.assertIn("找到 12 條", wide_res)


if __name__ == "__main__":
    unittest.main()

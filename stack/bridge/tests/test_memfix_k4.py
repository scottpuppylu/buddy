"""月回顧（month_chapter）：存、退回、注入。她自己寫在 test_own_writing；代寫和檢核都拿掉了。

- 沒觸發時送出去的內容逐字不變（雜湊在改前的程式上算好寫死）；觸發時有放進去。
- 夜間不寫。
只用假資料，資料庫放系統暫存區。
"""
import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import line_context as LC  # noqa: E402
import line_memcheck  # noqa: E402
import line_nightly as N  # noqa: E402
import test_memfix_k2 as K2  # noqa: E402

try:
    import line_month  # noqa: E402
except ImportError:  # 改前的程式沒有這個模組（迴歸鎖在改前也要能跑）
    line_month = None

DAY = 86400
NOW = time.mktime((2026, 12, 2, 5, 40, 0, 0, 0, -1))        # 12/2 週三 05:40：在補跑時段內
AFTERNOON = time.mktime((2026, 12, 2, 14, 0, 0, 0, 0, -1))  # 白天重啟：不在補跑時段

DIARIES = {
    "2026-11-02": "他去台中找小美，一起吃了拉麵，聊到下個月要去日本。",
    "2026-11-03": "他值班到 11 點，說主管很難搞。",
    "2026-11-09": "他跟媽媽去看電影《沙丘》，覺得配樂很好。",
    "2026-11-10": "他開始學吉他，買了一把 Yamaha。",
    "2026-11-16": "他跑了 5 公里，覺得腳有點痠。",
    "2026-11-17": "他和室友煮火鍋，聊到年底要搬家。",
    "2026-11-23": "他去高雄簡報，來聽的是陳經理。",
    "2026-11-24": "他說簡報應該有過，心情不錯。",
}
WEEKS = {
    "2026-W45": ("這週他去了台中，也值班很多。", ["2026-11-02", "2026-11-03"]),
    "2026-W46": ("這週他跟媽媽看電影、開始學吉他。", ["2026-11-09", "2026-11-10"]),
    "2026-W47": ("這週他跑步、和室友煮火鍋。", ["2026-11-16", "2026-11-17"]),
    "2026-W48": ("這週他去高雄簡報。", ["2026-11-23", "2026-11-24"]),
}
GOOD = "他去台中找小美吃拉麵，我聽了也想吃。他買了一把 Yamaha 開始學吉他。"


def fill(db, diaries=DIARIES, weeks=WEEKS):
    with db:
        for day, text in diaries.items():
            db.execute("INSERT OR REPLACE INTO diary (day, text, ts, importance, sources) VALUES (?, ?, ?, '中', ?)",
                       (day, text, int(NOW) - 10 * DAY, '["m1"]'))
        for week, (text, days) in weeks.items():
            db.execute("INSERT OR REPLACE INTO diary_week VALUES (?, ?, '中', ?, ?)",
                       (week, text, json.dumps(days), int(NOW) - 5 * DAY))


class Base(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(line_month, "line_month 模組不存在")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved_on = dict(line_month._on)
        self.addCleanup(lambda: line_month._on.update(self.saved_on))
        K2.Base.reset_settings()
        self.addCleanup(K2.Base.reset_settings)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.ctx.start_sync = lambda webui: None
        self.ctx._schedule_backfill = lambda: None
        fill(self.ctx.db)

    def write(self, text=GOOD, now=NOW):
        return line_month.save(self.ctx.db, "2026-11", "active", text, [], {}, now)

    def rows(self, month="2026-11"):
        return self.ctx.db.execute("SELECT version, status, text, ranges, sentences, dropped, check_result "
                                   "FROM month_chapter WHERE month=? ORDER BY version", (month,)).fetchall()


class NightTests(Base):
    def test_night_writes_nothing_for_her(self):
        report = asyncio.run(self.ctx.nightly(K2.Web([]), NOW, force=True))
        self.assertNotIn("month_chapter", report or {})
        self.assertEqual(self.rows(), [])
        for name in ("MONTH_PROMPT", "nightly", "check", "render"):
            self.assertFalse(hasattr(line_month, name), name)


class StoreTests(Base):
    def test_rollback_off_and_redo(self):
        self.write()
        self.assertIn("2026-11", line_month.request_redo(self.ctx.db, "2026-11"))
        self.assertEqual(line_month.redo_months(self.ctx.db), ["2026-11"])
        self.write("他開始學吉他。", NOW + DAY)
        self.assertEqual([(v, s) for v, s, *_ in self.rows()], [(1, "old"), (2, "active")])
        self.assertIn("退回第 1 版", line_month.rollback(self.ctx.db, "2026-11"))
        self.assertEqual([(v, s) for v, s, *_ in self.rows()], [(1, "active"), (2, "rolled_back")])
        self.assertIn("沒有更早的版本", line_month.rollback(self.ctx.db, "2026-11"))
        self.assertIsNone(line_month.active(self.ctx.db, "2026-11"))

    def test_month_off_not_injected(self):
        self.write()
        self.assertIn("小美", line_month.inject(self.ctx.db, "上個月我在忙什麼", NOW))
        line_month.set_off(self.ctx.db, "2026-11", True)
        self.assertEqual(line_month.inject(self.ctx.db, "上個月我在忙什麼", NOW), "")
        line_month.set_off(self.ctx.db, "2026-11", False)
        self.assertIn("小美", line_month.inject(self.ctx.db, "上個月我在忙什麼", NOW))

    def test_no_memory_ids(self):
        self.write()
        cols = {r[1] for r in self.ctx.db.execute("PRAGMA table_info(month_chapter)")}
        self.assertEqual(cols, {"id", "month", "version", "ts", "status", "text", "ranges", "check_result",
                                "sentences", "dropped"})  # 沒有 memory id 欄

    def test_panel_state_act_and_params(self):
        self.write()
        ctx_panel = type("W", (), {"db": self.ctx.db, "_month_enabled": True})()
        panel_db = sqlite3.connect(":memory:")
        state = line_month.panel_state(panel_db, "u", ctx_panel)
        self.assertEqual(state["switches"][0][:1], ["month_chapter"])
        self.assertTrue(state["switches"][0][2])  # 預設開
        chapter = state["chapters"][0]
        self.assertEqual((chapter["month"], chapter["status"], chapter["text"]), ("2026-11", "active", GOOD))
        line_month.panel_act(panel_db, "u", ctx_panel, "sw_month_chapter", False)
        line_month.apply(panel_db, "u")
        self.assertFalse(line_month.on("month_chapter"))
        self.assertEqual(panel_db.execute("SELECT value FROM inner_settings WHERE name='k_sw_month_chapter'")
                         .fetchone()[0], "off")
        self.assertIn("不再使用", line_month.panel_act(panel_db, "u", ctx_panel, "month_off", "2026-11"))
        self.assertTrue(line_month.panel_state(panel_db, "u", ctx_panel)["chapters"][0]["off"])
        # 網頁面板的動作路由
        import line_web_panel
        web = type("Web", (), {"context": ctx_panel})()
        msg = asyncio.run(line_web_panel.act(panel_db, web, "u", {"op": "k_month_on", "value": "2026-11"}, {}))
        self.assertIn("恢復使用", msg)
        msg = asyncio.run(line_web_panel.act(panel_db, web, "u", {"op": "k_sw_month_chapter", "value": True}, {}))
        self.assertTrue(line_month.on("month_chapter"))
        # 參數：NUMBERS／WORDS／開關，設定頁有月度章節那張卡
        self.assertEqual(line_memcheck.NUMBERS["month_chars"][1], 400)
        self.assertTrue({"month_chars", "month_inject"} <= set(line_memcheck.NUMBERS))
        self.assertTrue({"month_last", "month_vague", "month_suffix"} <= set(line_memcheck.WORDS))
        import line_control_page
        for op in ("k_month_rollback", "k_month_off", "k_month_redo", '"k_sw_"+k', "^month_"):
            self.assertIn(op, line_control_page.PAGE)


class InjectTests(Base):
    def test_trigger_words(self):
        cases = {
            "上個月我都在忙什麼": ["2026-11"],
            "上上個月的事你還記得嗎": ["2026-10"],
            "十月的時候我們聊過什麼": ["2026-10"],
            "3月底我在幹嘛": ["2026-03"],
            "11月份過得怎樣": ["2026-11"],
            "去年十二月那陣子": ["2025-12"],
            "2025年8月的時候": ["2025-08"],
        }
        for query, months in cases.items():
            self.assertEqual(line_month.triggered(query, NOW)[0], months, query)
        self.assertEqual(line_month.triggered("前陣子我是不是很累", NOW), ([], True))
        for quiet in ("今天好累", "晚上月亮很圓", "12月的時候要去日本", "一月一次就好", "我上月台等車", "十分開心"):
            self.assertEqual(line_month.triggered(quiet, NOW), ([], False), quiet)

    def test_build_injects_only_when_triggered(self):
        self.write()
        web = K2.Web([])
        with K2.frozen(NOW + 3 * DAY):
            _core, _tech, related = asyncio.run(self.ctx.build(web, "上個月我都在忙什麼？", []))
        self.assertIn(line_month.INJECT_HEADER.strip()[:10], related)
        self.assertIn("小美", related)
        with K2.frozen(NOW + 3 * DAY):
            _core, _tech, quiet = asyncio.run(self.ctx.build(web, "今天好累喔", []))
        self.assertNotIn("月度回顧", quiet)
        with K2.frozen(NOW + 3 * DAY):
            _c, _t, vague = asyncio.run(self.ctx.build(web, "前陣子我是不是很忙", []))
        self.assertIn("小美", vague)
        line_month._on["month_chapter"] = False
        with K2.frozen(NOW + 3 * DAY):
            _c, _t, off = asyncio.run(self.ctx.build(web, "上個月我都在忙什麼？", []))
        self.assertNotIn("月度回顧", off)

# ---- 迴歸鎖：沒觸發時逐字不變 ----------------------------------------------------------------
# 在改之前的程式上跑 _payload 算出來的。
# 不照時間標模糊以後重算：只差拿掉照時間標的 [大概記得] 和設定快照裡的 long_ago／decay_by_kind
NO_TRIGGER_SHA = "9d05777a6e195334fa5b69a3cadd744d8c68575aa3817f5527de29d77f1746c0"
QUIET_QUERIES = (K2.QUERY, "最近在學什麼", "今天好累喔", "以前我住哪裡")


def _payload(factory):
    ctx = factory()
    memories = K2.seed(ctx)
    fill(ctx.db, {"2026-10-0" + str(d): f"他十月第 {d} 天去台中找小美" for d in range(1, 8)},
         {"2026-W40": ("這週他去台中。", ["2026-10-01", "2026-10-02"])})
    with ctx.db:  # 改前沒有這張表也照樣建：送出內容不能因為有章節就變
        ctx.db.executescript("""CREATE TABLE IF NOT EXISTS month_chapter (
            id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT NOT NULL, version INTEGER NOT NULL, ts INTEGER NOT NULL,
            status TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', ranges TEXT NOT NULL DEFAULT '[]',
            check_result TEXT NOT NULL DEFAULT '{}', sentences INTEGER NOT NULL DEFAULT 0,
            dropped INTEGER NOT NULL DEFAULT 0, UNIQUE(month, version));""")
        ctx.db.execute("INSERT INTO month_chapter (month, version, ts, status, text, ranges) VALUES "
                       "('2026-10', 1, ?, 'active', '- 他去台中找小美。〔日記 10/01～10/07〕', '[]')", (int(K2.NOW),))
    out = []
    for query in QUIET_QUERIES:
        for chat in (None, {}):
            with K2.frozen(K2.NOW):
                out.append(list(asyncio.run(ctx.build(K2.Web(memories), query, [], chat=chat))))
    ctx.db.close()
    return hashlib.sha256(K2.as_recorded(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str)).encode()).hexdigest()


class NoTriggerLock(unittest.TestCase):
    def test_all_mode_no_trigger_output_unchanged(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saved = (LC.CORE_MODE, LC.CERTAINTY)
        self.addCleanup(lambda: (setattr(LC, "CORE_MODE", saved[0]), setattr(LC, "CERTAINTY", saved[1]),
                                 K2.Base.reset_settings()))
        K2.Base.reset_settings()
        LC.CORE_MODE = "all"

        def factory():
            ctx = LC.LineContext(os.path.join(tmp.name, "lock.sqlite3"))
            ctx.start_sync = lambda webui: None
            ctx._schedule_backfill = lambda: None
            return ctx
        got = _payload(factory)
        if os.environ.get("K4_PRINT_SHA"):
            print("K4 NO_TRIGGER_SHA", got)
        self.assertEqual(got, NO_TRIGGER_SHA)


if __name__ == "__main__":
    unittest.main()

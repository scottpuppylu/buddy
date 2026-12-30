"""夜間整理的標記，和寫入檢查的設定頁（待確認、詞表）。不連模型。"""
import asyncio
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
import line_facts  # noqa: E402
import line_inner  # noqa: E402
import line_memcheck  # noqa: E402
import line_memview  # noqa: E402
import line_nightly  # noqa: E402
import line_web_panel  # noqa: E402

NOW = int(time.mktime((2026, 11, 20, 20, 0, 0, 0, 0, -1)))


class Web:
    def __init__(self, ctx):
        self.context, self.items, self.next = ctx, {}, 1

    async def call(self, method, path, json=None, **_):
        if path == "/api/v1/memories/" and method == "GET":
            return [dict(m) for m in self.items.values()]
        if path == "/api/v1/memories/add":
            ident = f"m{self.next}"
            self.next += 1
            self.items[ident] = {"id": ident, **json, "created_at": int(time.time())}
            return dict(self.items[ident])
        raise AssertionError(path)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.ctx.start_sync = lambda webui: None
        self.addCleanup(self.ctx.db.close)
        self.web = Web(self.ctx)


class ExternalEditTests(Base):
    """Open WebUI 網頁上直接改／刪的，夜間只在出處表記下，不動 Open WebUI。"""

    def seed(self, ident, content):
        self.web.items[ident] = {"id": ident, "content": content, "type": "user", "path": "line/preferences"}
        self.ctx.log_memory_event("add", ident, None, content, "user", "line/preferences", "review", now=NOW - 86400,
                                  evidence={"evidence": content, "said_at": NOW - 86400, "speaker": "user"})

    def test_edit_and_delete_on_the_web_page_are_recorded(self):
        self.seed("a", "一天喝三杯咖啡")
        self.seed("b", "養柴犬麻糬")
        self.web.items["a"]["content"] = "一天喝一杯咖啡"  # 他在 Open WebUI 網頁上改的
        del self.web.items["b"]                          # 網頁上刪的
        before = {k: dict(v) for k, v in self.web.items.items()}
        result = line_facts.reconcile_external(self.ctx.db, list(self.web.items.values()), NOW)
        self.assertEqual(result, {"edited": 1, "deleted": 1})
        self.assertEqual(self.web.items, before)  # Open WebUI 沒被動到
        hist = line_facts.history(self.ctx.db, "a")
        self.assertEqual([h["content"] for h in hist], ["一天喝三杯咖啡", "一天喝一杯咖啡"])
        self.assertEqual(hist[0]["reason"], "external")
        self.assertEqual(hist[1]["sources"][0]["speaker"], "none")
        self.assertEqual(hist[1]["sources"][0]["channel"], "openwebui")
        self.assertEqual(line_facts.source_levels(self.ctx.db), {"a": 0})
        self.assertEqual(line_facts.history(self.ctx.db, "b")[0]["reason"], "deleted:external")
        # 再跑一次不會重複記
        self.assertEqual(line_facts.reconcile_external(self.ctx.db, list(self.web.items.values()), NOW),
                         {"edited": 0, "deleted": 0})

    def test_empty_read_or_in_flight_write_is_left_alone(self):
        self.seed("a", "一天喝三杯咖啡")
        self.assertEqual(line_facts.reconcile_external(self.ctx.db, [], NOW), {"edited": 0, "deleted": 0})
        op = line_facts.outbox_begin(self.ctx.db, "update", "一天兩杯", "user", "line/preferences", memory_id="a",
                                     before="一天喝三杯咖啡")
        self.web.items["a"]["content"] = "一天兩杯"
        self.web.items["z"] = {"id": "z", "content": "x"}
        self.assertEqual(line_facts.reconcile_external(self.ctx.db, list(self.web.items.values()), NOW),
                         {"edited": 0, "deleted": 0})
        self.assertTrue(op)


class NightlyMarkerTests(Base):
    """以前 nightly() 先寫「今天做過了」，失敗就整天不再跑。"""

    def test_marker_only_after_a_complete_run(self):
        calls = []

        async def broken(ctx, webui, now, standby=False):
            calls.append(now)
            return {"diaries": "failed:ConnectError"}  # 讀不到記憶

        async def fine(ctx, webui, now, standby=False):
            calls.append(now)
            return {"memories_before": 3}

        with mock.patch.object(line_nightly, "due", return_value=True):
            with mock.patch.object(line_nightly, "run", broken):
                asyncio.run(self.ctx.nightly(self.web, now=NOW))
                asyncio.run(self.ctx.nightly(self.web, now=NOW + 60))  # 一小時內不重跑
            self.assertEqual(len(calls), 1)
            self.assertNotEqual(self.ctx._meta("nightly_day"), "2026-11-20")
            with mock.patch.object(line_nightly, "run", fine):
                asyncio.run(self.ctx.nightly(self.web, now=NOW + LC.NIGHTLY_RETRY + 1))
                asyncio.run(self.ctx.nightly(self.web, now=NOW + LC.NIGHTLY_RETRY * 3))
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.ctx._meta("nightly_day"), "2026-11-20")


class HeldPanelTests(Base):
    def test_held_items_show_and_can_be_kept_or_dropped(self):
        line_facts.hold(self.ctx.db, "使用者對花生過敏", "user", "line/preferences", "negation",
                        source={"evidence": "我對花生不過敏", "said_at": NOW, "speaker": "user", "channel": "line"})
        line_facts.hold(self.ctx.db, "會對花生過敏", "user", "line/preferences", "subject")
        view = asyncio.run(line_memview.state(self.web))
        self.assertEqual([h["text"] for h in view["held"]], ["會對花生過敏", "使用者對花生過敏"])
        self.assertIn("否定", view["held"][1]["reason"])
        keep, drop = view["held"][1]["id"], view["held"][0]["id"]
        self.assertEqual(asyncio.run(line_memview.keep_held(self.web, keep)), "記下了。")
        self.assertEqual([m["content"] for m in self.web.items.values()], ["使用者對花生過敏"])
        self.assertEqual(line_facts.evidence_of(self.ctx.db, "m1"), "我對花生不過敏")
        self.assertEqual(line_memview.drop_held(self.web, drop), "丟掉了，不會記。")
        self.assertEqual(asyncio.run(line_memview.state(self.web))["held"], [])
        self.assertIn("找不到", line_memview.drop_held(self.web, drop))

    def test_expired_held_listed_separately_and_can_still_be_kept(self):
        # 放太久沒處理的不刪，移到「過期的」清單，照樣能記下或丟掉
        now = time.time()
        old = line_facts.hold(self.ctx.db, "使用者週末會去爬山", "user", "line/preferences", "subject",
                              now=now - 30 * 86400)
        stale_view = line_facts.hold(self.ctx.db, "使用者住在海邊", "user", "line/preferences", "subject",
                                     now=now - 20 * 86400)
        line_facts.hold(self.ctx.db, "使用者養了一隻貓", "user", "line/preferences", "subject", now=now)
        self.assertEqual(line_facts.expire_held(self.ctx.db, 25, now=now), 1)  # 只有 30 天前那條移過去
        view = asyncio.run(line_memview.state(self.web))  # 設定頁 7 天：20 天前那條還沒移，也顯示在過期的
        self.assertEqual([h["text"] for h in view["held"]], ["使用者養了一隻貓"])
        self.assertEqual(sorted(h["text"] for h in view["held_expired"]), ["使用者住在海邊", "使用者週末會去爬山"])
        self.assertIn("不會刪掉", view["held_expired_hint"])
        self.assertLessEqual(len(view["held_expired_hint"]), 120)
        self.assertEqual(asyncio.run(line_memview.keep_held(self.web, old)), "記下了。")
        self.assertEqual([m["content"] for m in self.web.items.values()], ["使用者週末會去爬山"])
        self.assertEqual(line_memview.drop_held(self.web, stale_view), "丟掉了，不會記。")
        self.assertEqual(asyncio.run(line_memview.state(self.web))["held_expired"], [])

    def test_saying_it_again_moves_expired_back(self):
        now = time.time()
        first = line_facts.hold(self.ctx.db, "使用者對貓過敏", "user", "line/preferences", "negation",
                                now=now - 30 * 86400)
        line_facts.expire_held(self.ctx.db, 7, now=now)
        self.assertIsNone(line_facts.hold(self.ctx.db, "使用者對貓過敏", "user", "line/preferences", "negation",
                                          now=now))
        self.assertEqual([h["id"] for h in line_facts.held(self.ctx.db)], [first])  # 同一筆搬回來，不另放
        self.assertEqual(line_facts.held(self.ctx.db, state="expired"), [])


class WordListTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.addCleanup(lambda: line_memcheck.apply(self.db, "u-default"))

    def test_word_lists_are_editable_and_reset(self):
        """剩下的詞表只有日期換算用的；存過的退役設定（改口詞、否定詞…）讀到不出錯，也不會再出現。"""
        key, default = "month_vague", line_memcheck.WORDS["month_vague"][1]
        msg = asyncio.run(line_web_panel.act(self.db, None, "u1", {"op": f"memtune_{key}", "value": "前後、附近，那陣子"}, {}))
        self.assertIn("3 個", msg)
        line_memcheck.set_words(key, ["x"])
        for name in ("correction", "negation", "not_negation", "hypothetical", "third_person"):
            line_inner.set_setting(self.db, "u1", f"mc_{name}", "搬到、轉去")
            self.assertIn("不認得", line_memcheck.set_option(self.db, "u1", name, "搬到"))
        line_memcheck.apply(self.db, "u1")  # 每輪從設定讀回來
        words = {w[0]: w[2] for w in line_memcheck.panel_state(self.db, "u1")["words"]}
        self.assertEqual(words[key], "前後、附近、那陣子")
        self.assertEqual(set(words), {"month_last", "month_vague", "month_suffix"})
        line_memcheck.set_option(self.db, "u1", key, "default")
        words = {w[0]: w[2] for w in line_memcheck.panel_state(self.db, "u1")["words"]}
        self.assertEqual(words[key], default.replace(",", "、"))
        self.assertIn("不認得", line_memcheck.set_option(self.db, "u1", "nope", "a"))


class FocusTests(Base):
    """近期生活焦點。"""

    def tearDown(self):
        line_memcheck.apply(sqlite3.connect(":memory:"), "u-default")

    def test_upcoming_events_in_date_order_and_settings(self):
        memories = [{"id": "a", "content": "媽媽 11/25 要看牙"}, {"id": "b", "content": "12/31 要出國"},
                    {"id": "c", "content": "11/19 簡報"}, {"id": "d", "content": "喜歡藍色"},
                    {"id": "e", "content": "11/10 搬家"}]
        for ident, date in (("a", "2026-11-25"), ("b", "2026-12-31"), ("c", "2026-11-19"), ("e", "2026-11-10")):
            line_facts.set_meta(self.ctx.db, ident, "scheduled", date)
        block = self.ctx.focus_block(memories, NOW)
        self.assertEqual(block.splitlines(), ["- 11/19（週四，剛過）11/19 簡報", "- 11/25（週三）媽媽 11/25 要看牙"])
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.assertIn("存好了", line_memcheck.set_option(db, "u1", "focus_days", "45"))
        self.assertIn("12/31", self.ctx.focus_block(memories, NOW))
        self.assertIn("0～60", line_memcheck.set_option(db, "u1", "focus_days", "99"))
        line_memcheck.set_option(db, "u1", "focus_days", "0")
        self.assertEqual(self.ctx.focus_block(memories, NOW), "")
        state = line_memcheck.panel_state(db, "u1")
        self.assertIn(["focus_days", "近期生活焦點：往後看幾天（0＝不放）", 0, 0, 60], state["numbers"])


if __name__ == "__main__":
    unittest.main()

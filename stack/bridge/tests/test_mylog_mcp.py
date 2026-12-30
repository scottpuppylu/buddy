"""my_log 回憶工具（她翻自己的帳）。假 DB 放系統暫存區，做完就刪。"""
from __future__ import annotations

import json
import re
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from test_audit1_work import OWNER  # noqa: E402  # 會把 bridge 加進 sys.path

import dsh_service  # noqa: E402
import line_ownlife  # noqa: E402
import line_reachout  # noqa: E402
import mylog_mcp  # noqa: E402

NOW = datetime(2026, 12, 6, 15, 0).timestamp()
TODAY9 = datetime(2026, 12, 6, 9, 0).timestamp()
YDAY = datetime(2026, 12, 5, 20, 0).timestamp()
LAST_WEEK = datetime(2026, 11, 30, 10, 0).timestamp()


def seed(db):
    db.execute("CREATE TABLE owners (sender TEXT)")
    db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
    line_reachout.said(db, OWNER, "早安，今天記得帶傘", "said:brief", at=TODAY9)
    line_reachout.said(db, OWNER, "給別人的", "said:brief", at=TODAY9)  # 下一行改成別人
    db.execute("UPDATE reachout_log SET sender='U_other' WHERE text='給別人的'")
    line_ownlife.init(db)
    db.execute("INSERT INTO ownlife_notes (day, url, title, source, note, liked, at) "
               "VALUES ('2026-12-05', 'u', 'Polars 入門', 'Threads', '查詢很快', 1, ?)", (YDAY,))
    for i in range(6):
        line_reachout.said(db, OWNER, f"上週的第{i}句", "pet", at=LAST_WEEK + i)
    db.commit()


class Search(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        seed(self.db)

    def tearDown(self):
        self.db.close()

    def test_today_and_yesterday(self):
        today = mylog_mcp.search(self.db, {"day": "today"}, NOW)
        self.assertIn("早安，今天記得帶傘", today)
        self.assertNotIn("Polars", today)
        self.assertNotIn("給別人的", today)  # 她對別人說的不算她給他的帳
        yday = mylog_mcp.search(self.db, {"day": "yesterday"}, NOW)
        self.assertIn("Polars 入門", yday)
        self.assertNotIn("【我自己的事】", yday)

    def test_kind_query_and_nothing(self):
        self.assertIn("Polars", mylog_mcp.search(self.db, {"kind": "read"}, NOW))
        self.assertNotIn("早安", mylog_mcp.search(self.db, {"kind": "read"}, NOW))
        self.assertIn("早安", mylog_mcp.search(self.db, {"query": "帶傘"}, NOW))
        nothing = mylog_mcp.search(self.db, {"day": "2026-10-01"}, NOW)
        self.assertIn("沒想起來", nothing)
        self.assertIn("沒想起來那時候有什麼", nothing)

    def test_feed_finds_the_posts_she_kept(self):
        """她滑 IG、Threads 記下的貼文，kind=feed 要找得到；文章、他傳的不混進來，kind=read 照舊。"""
        for source, title in (("threads", "招牌掉字的早餐店"), ("ig_login", "招牌貓"), ("instagram", "手寫招牌"),
                              ("threads_login", "招牌燈壞了"), ("web", "招牌字體的歷史"), ("youtube", "招牌怎麼做"),
                              ("owner_shared", "他拍的招牌")):
            self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, note, at) VALUES ('2026-12-05', 'u', ?, ?, '記一下', ?)",
                            (title, source, YDAY))
        feed = mylog_mcp.search(self.db, {"kind": "feed", "query": "招牌", "limit": 20}, NOW)
        for title in ("招牌掉字的早餐店", "招牌貓", "手寫招牌", "招牌燈壞了"):
            self.assertIn(title, feed)
        for title in ("招牌字體的歷史", "招牌怎麼做", "他拍的招牌"):
            self.assertNotIn(title, feed)
        self.assertNotIn("Polars", mylog_mcp.search(self.db, {"kind": "feed", "limit": 20}, NOW))
        read = mylog_mcp.search(self.db, {"kind": "read", "query": "招牌", "limit": 20}, NOW)
        self.assertIn("找到 7 條", read)
        self.assertNotIn("招牌", mylog_mcp.search(self.db, {"kind": "said", "query": "招牌貓", "limit": 20}, NOW).split("」", 1)[-1])

    def test_no_date_looks_further_back_by_itself(self):
        """最近沒有就自己往前找，不用她換日期再叫一次。"""
        later = NOW + 20 * 86400
        self.assertIn("找到 1 條", mylog_mcp.search(self.db, {"query": "上週的第3句"}, later))
        self.assertIn("Polars", mylog_mcp.search(self.db, {"kind": "read"}, later))
        self.assertIn("2026-11-30～2026-12-06", mylog_mcp.search(self.db, {"query": "句"}, NOW))  # 最近就有：不往前翻
        self.assertIn("再早的還沒想", mylog_mcp.search(self.db, {}, later))  # 沒說要找什麼：只看最近
        self.assertIn("沒想起來", mylog_mcp.search(self.db, {"query": "上週的第3句", "day": "today"}, NOW))  # 指定哪天就只看那天

    def test_recent_hits_do_not_hide_older_ones(self):
        # 他問以前的事，她只看到今天那幾句（最近有就不往前找），回他找不到
        old = datetime(2026, 11, 12, 3, 30).timestamp()
        line_reachout.said(self.db, OWNER, "那隻橘貓叫豆花", "pet", at=old)
        line_reachout.said(self.db, OWNER, "又想到橘貓", "pet", at=TODAY9)
        out = mylog_mcp.search(self.db, {"query": "橘貓"}, NOW)
        self.assertIn("又想到橘貓", out)
        self.assertIn("更早也想起來的", out)
        self.assertIn("豆花", out)
        self.assertLess(out.index("又想到橘貓"), out.index("豆花"))
        # 給了日期就只看那段；只有舊的時照原本自己往前找；沒有更舊的就不多講
        self.assertNotIn("豆花", mylog_mcp.search(self.db, {"query": "橘貓", "day": "today"}, NOW))
        self.assertNotIn("更早也想起來的", mylog_mcp.search(self.db, {"query": "豆花"}, NOW))
        self.assertNotIn("更早也想起來的", mylog_mcp.search(self.db, {"query": "帶傘"}, NOW))

    def test_older_ones_past_the_first_few_say_where_to_look(self):
        for i in range(4):
            line_reachout.said(self.db, OWNER, f"橘貓第{i}次", "pet", at=datetime(2026, 11, 10 + i, 9, 0).timestamp())
        line_reachout.said(self.db, OWNER, "又想到橘貓", "pet", at=TODAY9)
        out = mylog_mcp.search(self.db, {"query": "橘貓"}, NOW)
        self.assertIn("橘貓第3次", out)
        self.assertNotIn("橘貓第0次", out)
        end = re.search(r"end=(\d{4}-\d\d-\d\d)", out).group(1)
        start = re.search(r"start=(\d{4}-\d\d-\d\d)", out).group(1)
        self.assertIn("橘貓第0次", mylog_mcp.search(self.db, {"query": "橘貓", "start": start, "end": end}, NOW))

    def test_range_paging_newest_first(self):
        first = mylog_mcp.search(self.db, {"start": "2026-11-30", "end": "2026-11-30"}, NOW)
        self.assertIn("找到 6 條，第 1／2 頁", first)
        self.assertIn("上週的第5句", first)
        self.assertNotIn("上週的第0句", first)
        self.assertIn("page=2", first)
        second = mylog_mcp.search(self.db, {"start": "2026-11-30", "end": "2026-11-30", "page": 2}, NOW)
        self.assertIn("上週的第0句", second)
        self.assertNotIn("page=3", second)

    def test_default_week_and_bad_date(self):
        week = mylog_mcp.search(self.db, {}, NOW)
        self.assertIn("2026-11-30～2026-12-06", week)
        self.assertIn("看不懂", mylog_mcp.search(self.db, {"day": "下禮拜三"}, NOW))

    def test_unreadable_ledger_is_not_reported_as_nothing(self):
        """帳打不開（owners 表壞、某個來源壞）不能說成「沒有」，要說查不完整。"""
        self.db.execute("DROP TABLE owners")
        out = mylog_mcp.search(self.db, {"day": "today"}, NOW)
        self.assertNotIn("沒想起來有", out)
        self.assertIn("打不開", out)
        self.assertIn("不代表沒做過", out)

    def test_one_broken_source_is_flagged_even_when_others_found(self):
        import line_selfmem  # noqa: PLC0415
        broken = mock.patch.object(line_selfmem, "_notes", side_effect=sqlite3.OperationalError("locked"))
        with broken:
            none_found = mylog_mcp.search(self.db, {"day": "yesterday"}, NOW)  # 昨天只有筆記，筆記那本打不開
            some_found = mylog_mcp.search(self.db, {"day": "today"}, NOW)
        self.assertNotIn("沒想起來有", none_found)
        self.assertIn("不代表沒做過", none_found)
        self.assertIn("早安，今天記得帶傘", some_found)
        self.assertIn("不代表沒做過", some_found)
        # 都好的時候照舊：沒有就是沒有
        self.assertIn("沒想起來", mylog_mcp.search(self.db, {"day": "2026-10-01"}, NOW))

    def test_finished_things_show_how_they_ended(self):
        import line_selfmem  # noqa: PLC0415
        import xl_mind  # noqa: PLC0415
        item = xl_mind.add(self.db, OWNER, "promise", "chat", "幫他查那部港片", now=NOW - 5 * 86400)
        xl_mind.transition(self.db, OWNER, item, "done", why="跟他說了是哪一部，他說對", now=NOW - 86400)
        out = "".join(x[2] for x in line_selfmem._mind(self.db, OWNER, 0))
        self.assertIn("幫他查那部港片（後來：跟他說了是哪一部，他說對）", out)
        self.assertIn("已經做完了", out)
        plain = xl_mind.add(self.db, OWNER, "want", "life", "看那篇長文", why="他提過", now=NOW - 5 * 86400)
        xl_mind.transition(self.db, OWNER, plain, "done", now=NOW - 86400)
        out = "".join(x[2] for x in line_selfmem._mind(self.db, OWNER, 0))
        self.assertIn("看那篇長文（他提過）", out)  # 沒寫結果的，那句還是當初的原因

    def test_long_item_clipped(self):
        line_reachout.said(self.db, OWNER, "長" * 400, "pet", at=TODAY9 + 5)
        out = mylog_mcp.search(self.db, {"day": "today", "query": "長長"}, NOW)
        line = [x for x in out.splitlines() if x.startswith("- ")][0]
        self.assertLessEqual(len(line), mylog_mcp.ITEM_CHARS + 40 + 2)


def seed_archive(arch):
    """封存庫裡的日記、週記、情節、月度（全部假資料）。"""
    import line_episodes  # noqa: PLC0415
    import line_memory_live  # noqa: PLC0415
    import line_month  # noqa: PLC0415
    arch.executescript("""
        CREATE TABLE diary (day TEXT PRIMARY KEY, text TEXT NOT NULL, ts INTEGER NOT NULL);
        CREATE TABLE diary_week (week TEXT PRIMARY KEY, text TEXT NOT NULL, importance TEXT, days TEXT, ts INTEGER);
        CREATE TABLE memory_review (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, status TEXT, note TEXT);
    """)
    arch.executescript(line_episodes.SCHEMA)
    arch.executescript(line_month.SCHEMA)
    arch.executemany("INSERT INTO diary VALUES (?, ?, ?)", [
        ("2026-12-05", "今天他去台南吃牛肉湯，我陪他聊了一晚上", int(YDAY)),
        ("2026-11-20", "很久以前的日記", int(LAST_WEEK) - 10 * 86400)])
    arch.execute("INSERT INTO memory_review (kind, status, note) VALUES ('diary_fix', 'applied', ?)",
                 (json.dumps({"day": "2026-12-05", "find": "台南", "replace": "高雄"}, ensure_ascii=False),))
    arch.execute("INSERT INTO diary_week VALUES ('2026-W49', '這週我們一起追了青瓷坊的展覽', '中', ?, ?)",
                 (json.dumps(["2026-11-30", "2026-12-01"]), int(NOW)))
    arch.executemany("INSERT INTO episodes (day, title, card, text, sources, digest, built_at, state) "
                     "VALUES (?, ?, '', ?, ?, 'd', 1, ?)", [
                         ("2026-12-05", "牛肉湯", "那天他說牛肉湯很好喝", json.dumps(["m1"]), "active"),
                         ("2026-12-05", "被刪光", "出處都被刪掉的那張卡", json.dumps(["m9"]), "active"),
                         ("2026-12-05", "舊版", "已經換掉的舊卡", json.dumps(["m1"]), "old")])
    arch.executemany("INSERT INTO month_chapter (month, version, ts, status, text) VALUES (?, ?, 1, ?, ?)", [
        ("2026-11", 1, "old", "十一月舊版回顧"), ("2026-11", 2, "active", "十一月：天氣變冷，他開始健身"),
        ("2026-10", 1, "active", "十月：他換了新工作")])
    arch.execute("INSERT INTO month_chapter_off VALUES ('2026-10', 1)")  # 使用者把十月章節關掉
    line_memory_live.init(arch)
    line_memory_live.sync(arch, [{"id": "m1", "content": "他說牛肉湯很好喝"}, {"id": "m9", "content": "x"}], now=1)
    line_memory_live.sync(arch, [{"id": "m1", "content": "他說牛肉湯很好喝"}], now=2)  # m9 被刪
    arch.commit()


class Docs(unittest.TestCase):
    """日記、週記、情節、月度（event）也翻得到，規則和大腦每輪帶的一樣。"""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        seed(self.db)
        self.arch = sqlite3.connect(":memory:")
        seed_archive(self.arch)

    def tearDown(self):
        self.db.close()
        self.arch.close()

    def find(self, **args):
        return mylog_mcp.search(self.db, args, NOW, archive=self.arch)

    def test_diary_with_fix(self):
        out = self.find(kind="diary", day="yesterday")
        self.assertIn("今天他去高雄吃牛肉湯", out)  # 套上日記更正（line_recall.fix_diary_rows）
        self.assertNotIn("台南", out)
        self.assertNotIn("diary:", out)  # 紀錄編號不給她照著唸
        self.assertNotIn("很久以前", out)
        self.assertNotIn("早安", out)

    def test_week_by_days_overlap(self):
        self.assertIn("一起追了青瓷坊", self.find(kind="week", day="2026-12-01"))
        self.assertIn("沒想起來", self.find(kind="week", day="2026-12-05"))

    def test_episode_active_and_live_sources(self):
        out = self.find(kind="episode", day="2026-12-05")
        self.assertIn("那天他說牛肉湯很好喝", out)
        self.assertNotIn("出處都被刪掉", out)  # 出處全不在記憶庫（line_episodes.relevant 同規則）
        self.assertNotIn("舊卡", out)

    def test_event_is_month_chapter(self):
        out = self.find(kind="event", start="2026-10-01", end="2026-11-30")
        self.assertIn("十一月：天氣變冷", out)
        self.assertNotIn("十一月舊版", out)
        self.assertNotIn("十月：他換了新工作", out)  # month_chapter_off

    def test_multiline_doc_is_one_item(self):
        self.arch.execute("UPDATE month_chapter SET text=? WHERE month='2026-11' AND status='active'",
                          ("十一月回顧" + chr(10) + "- 天氣變冷" + chr(10) + "- 他開始健身",))
        out = self.find(kind="event", start="2026-11-01", end="2026-11-30")
        self.assertEqual(sum(1 for x in out.splitlines() if x.startswith("- ")), 1)
        self.assertIn("十一月回顧 - 天氣變冷 - 他開始健身", out)

    def test_all_includes_docs_and_facts(self):
        out = self.find(day="yesterday", limit=20)
        self.assertIn("Polars", out)
        self.assertIn("今天他去高雄吃牛肉湯", out)
        self.assertIn("那天他說牛肉湯很好喝", out)

    def test_query_and_doc_clip(self):
        self.arch.execute("UPDATE diary SET text=? WHERE day='2026-12-05'", ("牛" * 900,))
        out = self.find(kind="diary", day="yesterday", query="牛牛")
        line = [x for x in out.splitlines() if x.startswith("- ")][0]
        self.assertLessEqual(len(line), mylog_mcp.DOC_CHARS + 2)
        self.assertIn("沒想起來", self.find(kind="diary", day="yesterday", query="不存在的字"))

    def test_no_archive_tables_is_nothing_not_error(self):
        out = mylog_mcp.search(self.db, {"kind": "diary"}, NOW, archive=sqlite3.connect(":memory:"))
        self.assertIn("沒想起來", out)
        self.assertNotIn("打不開", out)

    def test_archive_unreadable_flagged(self):
        broken = sqlite3.connect(":memory:")
        broken.close()  # 用壞掉的連線模擬打不開
        out = mylog_mcp.search(self.db, {"kind": "diary"}, NOW, archive=broken)
        self.assertIn("打不開", out)
        self.assertNotIn("沒想起來：", out)


# 結果裡教她「怎麼講」的句型（模型會把它當成夾帶的指示）
SPEAK_HINT = re.compile(r"不要編|直接說|只說|先說|不要說|硬湊|老實說|先記在心裡|你要|請你|回覆時|回他時")


class FactsOnly(unittest.TestCase):
    """工具結果只留事實；怎麼講放 MCP initialize 的 instructions（DSH 會併進系統提示）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "line.sqlite3"
        db = sqlite3.connect(self.path)
        seed(db)
        db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, args, path=None):
        with mock.patch.object(mylog_mcp.time, "time", return_value=NOW):
            res = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                                   path or self.path)
        return res["result"]["content"][0]["text"]

    def test_results_have_no_how_to_speak_text(self):
        import line_selfmem  # noqa: PLC0415
        missing = Path(self.tmp.name) / "missing.sqlite3"
        texts = {"nothing": self.call("my_log", {"day": "2026-10-01"}),
                 "paged": self.call("my_log", {"start": "2026-11-30", "end": "2026-11-30"}),
                 "found": self.call("my_log", {"day": "today"}),
                 "no_db": self.call("my_log", {}, missing),
                 "mind_no_db": self.call("mind_note", {"what": "看書"}, missing),
                 "bond_no_db": self.call("bond_note", {"zone": "us", "text": "梗"}, missing)}
        with mock.patch.object(line_selfmem, "_notes", side_effect=sqlite3.OperationalError("locked")):
            texts["unreadable"] = self.call("my_log", {"day": "yesterday"})
            texts["partial"] = self.call("my_log", {"day": "today"})
        for name, text in texts.items():
            self.assertIsNone(SPEAK_HINT.search(text), f"{name}: {text}")
        self.assertIn("打不開", texts["unreadable"])
        self.assertIn("沒想起來不代表沒做過", texts["unreadable"])
        self.assertIn("page=2", texts["paged"])  # 工具用法說明留著
        for name in ("mind_no_db", "bond_no_db"):
            self.assertIn("沒記進去", texts[name])  # 沒存到就講沒存到

    def test_nothing_is_said_like_remembering_not_like_a_query_report(self):
        """她會照著念，所以想不起來就講想不起來；日期範圍、總筆數不寫進來。還要不要再找講清楚。"""
        got = self.call("my_log", {"day": "today", "query": "絕對沒有這個字"})
        self.assertIn("沒想起來有「絕對沒有這個字」", got)
        self.assertNotRegex(got, r"\d|範圍|種類|總共|不代表")
        self.assertIn("這段時間有的是別的事", self.call("my_log", {"day": "today", "kind": "episode"}))
        self.assertIn("換個字也一樣", self.call("my_log", {"day": "2026-10-01"}))
        # 沒給日期：最近沒有就自己往前找，回來也不列查了哪一段（她自己換日期找三次，就會把三段日期講給他聽）
        self.assertNotRegex(self.call("my_log", {"query": "絕對沒有這個字"}), r"\d|最近|還沒想")

    def test_source_has_no_how_to_speak_text_in_results(self):
        src = Path(mylog_mcp.__file__).read_text(encoding="utf-8")
        for line in src.splitlines():
            if "_result(" in line or line.startswith(("NOTHING", "UNREADABLE", "PARTIAL")) or "lines.append(" in line:
                self.assertIsNone(SPEAK_HINT.search(line), line)

    def test_instructions_carry_the_meaning(self):
        init = mylog_mcp.handle({"id": 1, "method": "initialize", "params": {}}, self.path)["result"]
        text = init["instructions"]
        self.assertIn("想不起來", text)
        self.assertIn("不代表沒做過", text)
        self.assertNotIn("不要", text)  # 正面寫法
        # 「你」和「我」要分清楚：他說的「你」是她，他說的「我」是他
        self.assertIn("他說的「你」是我，「我」是他", text)


class Protocol(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "line.sqlite3"
        db = sqlite3.connect(self.path)
        seed(db)
        db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_and_call_read_only(self):
        self.social = True
        patch = mock.patch.object(mylog_mcp.her_social, "has", lambda _db, _owner: self.social)
        patch.start()
        self.addCleanup(patch.stop)
        tools = mylog_mcp.handle({"id": 1, "method": "tools/list"}, self.path)["result"]["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["my_log", "mind_note", "read_later", "bond_note", "bond_fix", "bond_list", "memory_change", "tidy", "reminder", "trash", "hands", "now_doing", "mood_note", "diary",
                          "name_map", "ask_him", "my_settings", "who_i_am", "my_views",
                          "look_note", "look_back", "desk", "voice_reply"])
        idle = mylog_mcp.handle({"id": 1, "method": "tools/list"}, self.path, "idle")["result"]["tools"]
        self.assertEqual([t["name"] for t in idle][-5:], ["pet_bubble", "scroll", "feed_look", "post_daily", "plan_next"])
        self.social = False   # 沒開過 IG 和脆的：不列用不到的
        idle = mylog_mcp.handle({"id": 1, "method": "tools/list"}, self.path, "idle")["result"]["tools"]
        self.assertEqual([t["name"] for t in idle][-4:], ["say_to_him", "pet_bubble", "post_daily", "plan_next"])
        with mock.patch.object(mylog_mcp.time, "time", return_value=NOW):
            res = mylog_mcp.handle({"id": 2, "method": "tools/call",
                                    "params": {"name": "my_log", "arguments": {"day": "today"}}}, self.path)
        self.assertIn("早安", res["result"]["content"][0]["text"])
        self.assertFalse(res["result"]["isError"])
        with mock.patch.object(mylog_mcp.time, "time", return_value=NOW):
            later = mylog_mcp.handle({"id": 4, "method": "tools/call",
                                      "params": {"name": "read_later",
                                                 "arguments": {"what": "研究 Polars 向量索引", "why": "剛剛看到很好奇"}}}, self.path)
        self.assertFalse(later["result"]["isError"])
        self.assertIn("待看了", later["result"]["content"][0]["text"])
        with mock.patch.object(mylog_mcp.time, "time", return_value=NOW + 1):
            mind_res = mylog_mcp.handle({"id": 5, "method": "tools/call",
                                         "params": {"name": "my_log", "arguments": {"kind": "mind"}}}, self.path)
        self.assertIn("Polars 向量索引", mind_res["result"]["content"][0]["text"])
        self.assertIn("error", mylog_mcp.handle({"id": 3, "method": "tools/call", "params": {"name": "x"}}, self.path))

    def test_archive_beside_db_and_kinds_listed(self):
        arch = sqlite3.connect(self.path.with_name("line_archive.sqlite3"))
        seed_archive(arch)
        arch.close()
        schema = mylog_mcp.TOOLS[0]["inputSchema"]["properties"]["kind"]["enum"]
        self.assertTrue({"diary", "week", "episode", "event"} <= set(schema))
        with mock.patch.object(mylog_mcp.time, "time", return_value=NOW):
            res = mylog_mcp.handle({"id": 2, "method": "tools/call",
                                    "params": {"name": "my_log", "arguments": {"kind": "diary", "day": "yesterday"}}},
                                   self.path)
        self.assertIn("今天他去高雄吃牛肉湯", res["result"]["content"][0]["text"])

    def test_broken_db_says_cannot_open(self):
        res = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": "my_log", "arguments": {}}},
                               Path(self.tmp.name) / "missing.sqlite3")
        self.assertTrue(res["result"]["isError"])
        self.assertIn("打不開", res["result"]["content"][0]["text"])

    def test_stdio_process(self):
        script = Path(mylog_mcp.__file__)
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "my_log", "arguments": {"start": "2026-11-30", "end": "2026-12-06"}}}]
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", str(script), "--db", str(self.path)],
                             input="\n".join(json.dumps(m) for m in msgs).encode(), capture_output=True,
                             timeout=60, check=True).stdout.decode("utf-8").splitlines()
        self.assertEqual(len(out), 2)
        self.assertEqual(json.loads(out[0])["result"]["serverInfo"]["name"], "mylog")
        self.assertIn("找到", json.loads(out[1])["result"]["content"][0]["text"])


class ProfileRow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.files = (base / "python.exe", base / "xl_shot.py", base / "line.sqlite3")
        for f in self.files:
            f.write_text("x", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_normal_unlimited_profile(self):
        with mock.patch.object(dsh_service, "shot_guard_paths", return_value=self.files):
            row = dsh_service.mylog_row(dsh_service.ProfileSpec(name="main"))
            self.assertEqual(row["insert"][0]["config"]["serverName"], "mylog")
            self.assertIn("--db", row["insert"][0]["config"]["args"])
            self.assertIsNone(dsh_service.mylog_row(dsh_service.ProfileSpec(name="p", group="second")))
            self.assertIsNone(dsh_service.mylog_row(dsh_service.ProfileSpec(name="m", limited=True)))
        os.remove(self.files[2])
        with mock.patch.object(dsh_service, "shot_guard_paths", return_value=self.files):
            self.assertIsNone(dsh_service.mylog_row(dsh_service.ProfileSpec(name="main")))

    def test_role_and_ghread_row(self):
        """idle 用 --role idle；main 聊天和醒來都用，給 both，再帶這輪是哪種的小檔；ghread 只給一般不受限的。"""
        with mock.patch.object(dsh_service, "shot_guard_paths", return_value=self.files):
            idle = dsh_service.mylog_row(dsh_service.idle_profile())["insert"][0]["config"]["args"]
            main = dsh_service.mylog_row(dsh_service.ProfileSpec(name="main"))["insert"][0]["config"]["args"]
            self.assertEqual(idle[-2:], ["--role", "idle"])
            self.assertEqual(main[-2:], ["--role", "both"])
            main = dsh_service.mylog_row(dsh_service.ProfileSpec(name="main"), "r.json")["insert"][0]["config"]["args"]
            self.assertEqual(main[-4:], ["--role", "both", "--round", "r.json"])
        with mock.patch.object(dsh_service, "GHREAD", self.files[0]):
            row = dsh_service.ghread_row(dsh_service.idle_profile())
            self.assertEqual(row["insert"][0]["config"]["serverName"], "ghread")
            self.assertIsNone(dsh_service.ghread_row(dsh_service.ProfileSpec(name="m", limited=True)))
            self.assertIsNone(dsh_service.ghread_row(dsh_service.ProfileSpec(name="p", group="second")))


if __name__ == "__main__":
    unittest.main()

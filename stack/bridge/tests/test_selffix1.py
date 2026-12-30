"""三個修過的缺陷。

1. 電腦工作沒有出處：查 my_log 被記成工作（變出「做完、結果還沒送到」）、附註寫「剛剛」、
   舊路徑（換成現在的引擎以前的做法）做過的電腦工作沒進她的帳 → 補帳。
2. 她滑 IG／Threads 沒進每輪的【現場】、「記了 N 篇」說成「看了 N 則」。
3. 沒有講好過的約定不承認、他問他自己的事她拿自己的紀錄答 → 每輪帶規矩。

一律 :memory: 或系統暫存區的假 DB、假稽核檔，不打 API、不讀金鑰，做完就刪。
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from test_audit1_work import OWNER  # noqa: E402  # 會把 bridge 加進 sys.path

import line_ownlife  # noqa: E402
import line_selfmem  # noqa: E402
import mylog_mcp  # noqa: E402
import social_feed  # noqa: E402
import xl_host  # noqa: E402
import xl_work  # noqa: E402

NOW = datetime(2026, 12, 6, 15, 0).timestamp()
TODAY9 = datetime(2026, 12, 6, 9, 0).timestamp()
YDAY = datetime(2026, 12, 5, 20, 0).timestamp()
OLD = datetime(2026, 11, 20, 12, 0)  # 某一天


def owners(db):
    db.execute("CREATE TABLE IF NOT EXISTS owners (sender TEXT)")
    db.execute("INSERT INTO owners VALUES (?)", (OWNER,))


def feed_run(db, at, ig, threads, notes, state="ok"):
    social_feed.init(db)
    db.execute("INSERT INTO social_feed_runs (day, at, state, reason, ig, threads, blocked, notes) "
               "VALUES (?, ?, ?, '', ?, ?, 0, ?)",
               (datetime.fromtimestamp(at).strftime("%Y-%m-%d"), at, state, ig, threads, notes))


# ---------- 缺陷 1 ----------
class RecallIsNotWork(unittest.TestCase):
    """翻自己帳（my_log）只是回想，不能記成一件「做完、結果還沒送到」的工作。"""

    def test_mylog_only_turn_is_not_work(self):
        for name in ("mcp__mylog__my_log", "my_log", "mylog"):
            self.assertIsNone(xl_work.classify({"ok": True, "text": "我看一下", "tools_called": [name]}), name)
        got = xl_work.classify({"ok": True, "text": "好了", "tools_called": ["mcp__mylog__my_log", "pwsh"]})
        self.assertEqual(got, ("done", ""))
        self.assertEqual(xl_work.work_tools({"tools_called": ["mcp__mylog__my_log", "pwsh"]}), ["pwsh"])

    def test_lead_skips_old_mylog_rows_and_says_when(self):
        db = sqlite3.connect(":memory:")
        xl_work.init(db)
        for rid, tools in (("r1", ["mcp__mylog__my_log"]), ("r2", ["pwsh"])):  # r1＝修好之前記下的那種
            db.execute("INSERT INTO ob_work (request_id, channel, sender, outcome, status, reason, tools, message_ids, "
                       "delivery, told, created, updated) VALUES (?, 'discord', ?, 'done', 'pending', '', ?, '[]', "
                       "'sent', 0, ?, ?)", (rid, OWNER, json.dumps(tools), TODAY9, TODAY9))
        text, ids = xl_work.lead(db, OWNER, now=NOW)
        self.assertEqual(ids, ["r2"])
        self.assertIn("你今天 09:00 幫他做的那件事", text)
        self.assertNotIn("剛剛幫他", text)
        text, _ = xl_work.lead(db, OWNER, now=NOW + 86400 * 0.5)  # 隔天還在 24 小時內：寫日期
        self.assertIn("你12/06 09:00 幫他做的那件事", text)
        db.close()

    def test_selfmem_work_skips_recall_only_rows(self):
        db = sqlite3.connect(":memory:")
        line_selfmem.record_work(db, OWNER, "r1", "done", ["mcp__mylog__my_log"], "你昨天做了什麼", "我查一下", at=TODAY9)
        line_selfmem.record_work(db, OWNER, "r2", "done", ["pwsh"], "幫我看磁碟", "C 槽剩 20G", at=TODAY9 + 60)
        work = [f for f in line_selfmem.facts(db, OWNER, NOW - 86400) if f[0].startswith("work:")]
        self.assertEqual([f[0] for f in work], ["work:r2"])
        db.close()


class OldWorkImport(unittest.TestCase):
    """舊路徑（line → dsh_service，換成現在的引擎以前的做法）做過的電腦工作，從 DSH 稽核檔補進 selfwork_log（同一本帳）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "phone").mkdir()
        self.audit = root / "dsh-line" / "audit"
        self.audit.mkdir(parents=True)
        self.db = sqlite3.connect(root / "phone" / "line.sqlite3")
        self.db.execute("CREATE TABLE dsh_sessions (channel TEXT NOT NULL, sender TEXT NOT NULL, session_id TEXT NOT NULL, "
                        "PRIMARY KEY(channel, sender))")
        self.db.execute("INSERT INTO dsh_sessions VALUES ('line', ?, 'line-0-owner')", (OWNER,))
        self.db.execute("CREATE TABLE chats (channel TEXT NOT NULL, sender TEXT NOT NULL, chat_id TEXT, "
                        "PRIMARY KEY(channel, sender))")
        self.db.executemany("INSERT INTO chats VALUES ('line', ?, ?)", [(OWNER, "c-his"), ("U_other", "c-other")])
        self.db.commit()
        start = OLD.timestamp()
        self.archive = root / "phone" / "line_archive.sqlite3"  # 正式的對話紀錄
        self.say("c-his", start - 10, "早安", "早")                       # 前一輪：時間更近也不是這件
        self.say("c-other", start + 20, "別人的話", "別人的回覆")
        self.say("c-his", start + 30, "【系統：她主動開口】", "別人看不到的開場")  # 不是他說的
        self.say("c-his", start + 40, "幫我看一下 player.exe 用了多久", "我看了，今天大概開了四十分鐘")
        self.say("c-his", start + 90, "謝啦", "不會")

        def task(ts, sid, tools, **extra):
            return json.dumps({"ts": ts, "gen_ai.conversation.id": sid, "tools": tools, "finish": "completed",
                               "error": None, **extra}, ensure_ascii=False)
        rows = [task("2026-11-20T12:00:00", "line-0-owner", {"pwsh": 1, "read": 1}),
                task("2026-11-20T15:37:00", "line-0-owner", {"read_image": 1}),       # 封存裡沒有可配的
                task("2026-11-20T16:00:00", "line-0-owner", {"memory_search": 2}),    # 只用記憶：不算
                task("2026-11-20T16:10:00", "ob-xl-other", {"pwsh": 1}),             # 不是他那條會話
                task("2026-11-20T17:00:00", "line-0-owner", {"pwsh": 1}, error="boom")]
        (self.audit / "tasks-2026-11-20.jsonl").write_text("\n".join(rows) + "\n{壞掉的一行\n", encoding="utf-8")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def say(self, chat_id, ts, said, answer):
        conn = sqlite3.connect(self.archive)
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS archive (msg_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, "
                         "role TEXT NOT NULL, content TEXT NOT NULL, ts INTEGER NOT NULL)")
            conn.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)",
                             [(f"{chat_id}-{ts}-u", chat_id, "user", said, int(ts)),
                              (f"{chat_id}-{ts}-a", chat_id, "assistant", answer, int(ts) + 1)])
        conn.close()

    def work(self):
        return [f for f in line_selfmem.facts(self.db, OWNER, OLD.timestamp() - 86400) if f[0].startswith("work:")]

    def test_import_pairs_reply_and_is_idempotent(self):
        with mock.patch.dict(os.environ, {"LINE_SELFMEM_AUDIT_DIR": ""}):
            self.assertEqual(line_selfmem.import_oldwork(self.db, OWNER), 3)  # 稽核檔位置從 DB 路徑推
            self.assertEqual(line_selfmem.import_oldwork(self.db, OWNER), 0)  # 同一筆不重補
        work = self.work()
        self.assertEqual(len(work), 3)
        first, second, third = (f[2] for f in work)
        self.assertIn("2026-11-20 他請我在電腦上「幫我看一下 player.exe 用了多久」，我做完了（用了 pwsh,read）", first)
        self.assertIn("我回他：「我看了，今天大概開了四十分鐘」", first)
        self.assertIn("我在電腦上幫他做了一件事（他那句話沒留下來），我做完了（用了 read_image）", second)
        self.assertIn("沒做成", third)
        for f in work:
            self.assertNotIn("別人", f[2])
            self.assertNotIn("memory_search", f[2])
        # my_log kind=work 也查得到（同一本帳）
        owners(self.db)
        found = mylog_mcp.search(self.db, {"day": "2026-11-20", "kind": "work"}, NOW)
        self.assertIn("找到 3 條", found)
        self.assertIn("player.exe", found)

    def test_each_job_gets_its_own_turn_not_the_nearest(self):
        # 兩件緊接著：第二件開工前 1 秒才封存第一件那輪，以前「時間最近的先配」會配錯
        start = OLD.timestamp()
        self.say("c-his", start + 3600, "第一件", "第一件好了")
        self.say("c-his", start + 3630, "第二件", "第二件好了")
        rows = [{"ts": datetime.fromtimestamp(t).strftime("%Y-%m-%dT%H:%M:%S"), "gen_ai.conversation.id": "line-0-owner",
                 "tools": {"pwsh": 1}, "finish": "completed", "error": None} for t in (start + 3591, start + 3601)]
        (self.audit / "tasks-2026-11-20.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        self.assertEqual(line_selfmem.import_oldwork(self.db, OWNER, audit_dir=self.audit), 2)
        first, second = (f[2] for f in self.work())
        self.assertIn("「第一件」", first)
        self.assertIn("「第二件」", second)

    def test_archive_missing_or_broken_still_imports(self):
        with mock.patch.dict(os.environ, {"LINE_ARCHIVE": str(self.archive.with_name("nope.sqlite3"))}):
            self.assertEqual(line_selfmem.import_oldwork(self.db, OWNER, audit_dir=self.audit), 3)
        self.assertTrue(all("他那句話沒留下來" in f[2] for f in self.work()))
        self.db.execute("DELETE FROM selfwork_log")
        broken = self.archive.with_name("broken.sqlite3")
        broken.write_bytes(b"not a database" * 100)
        with mock.patch.dict(os.environ, {"LINE_ARCHIVE": str(broken)}):
            self.assertEqual(line_selfmem.import_oldwork(self.db, OWNER, audit_dir=self.audit), 3)

    def test_sync_imports_before_writing(self):
        written = []

        async def fake_write(webui, ledger, op, data, *_a, **_k):
            written.append(data["content"])
            return {"id": f"m{len(written)}"}
        import asyncio
        import line_memory
        with mock.patch.object(line_memory, "_write", fake_write), \
                mock.patch.object(line_memory, "_facts_db", lambda webui: None), \
                mock.patch.dict(os.environ, {"LINE_SELFMEM_AUDIT_DIR": str(self.audit)}):
            n = asyncio.run(line_selfmem.sync(None, self.db, OWNER, now=datetime(2026, 12, 6, 4, 30).timestamp()))
        self.assertEqual(n, 3)
        self.assertTrue(any("player.exe" in c for c in written))
        self.assertTrue(all(c.startswith("【我自己的事】") for c in written))

    def test_no_audit_dir_no_import(self):
        mem = sqlite3.connect(":memory:")
        mem.execute("CREATE TABLE dsh_sessions (channel TEXT, sender TEXT, session_id TEXT)")
        mem.execute("INSERT INTO dsh_sessions VALUES ('line', ?, 'line-0-owner')", (OWNER,))
        with mock.patch.dict(os.environ, {"LINE_SELFMEM_AUDIT_DIR": ""}):
            self.assertEqual(line_selfmem.import_oldwork(mem, OWNER), 0)  # :memory: 推不出稽核檔位置
        self.assertEqual(line_selfmem.import_oldwork(mem, OWNER, audit_dir=self.tmp.name + "/nope"), 0)
        mem.close()

    def test_core_lists_old_work(self):
        with mock.patch.dict(os.environ, {"LINE_SELFMEM_AUDIT_DIR": str(self.audit)}):
            line_selfmem.import_oldwork(self.db, OWNER)
        head, recent = xl_host._core_did(self.db, OWNER, NOW)
        # 11/20 在 7 天外，但最近幾件列得到；不寫「做了 0 件，最近幾件」（她會以為紀錄矛盾）
        self.assertIn("・這 7 天我沒在電腦上幫他做事；更早之前最近幾件（日期照下面寫的講）：", head)
        self.assertFalse(any("做了 0 件" in h for h in head))
        self.assertEqual(len(recent), 3)
        self.assertTrue(recent[0][1].startswith("・11/20 中午 12 點他請我在電腦上「幫我看一下 player.exe"))


# ---------- 缺陷 2 ----------
class FeedAwareness(unittest.TestCase):
    """她滑 IG／Threads 的回合每輪都知道；「看了」幾則和「記了」幾篇分開。"""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        feed_run(self.db, TODAY9, 5, 15, 3)
        feed_run(self.db, YDAY, 5, 15, 3)
        feed_run(self.db, YDAY + 60, 0, 0, 0)            # 沒滑到東西：不算一次
        feed_run(self.db, YDAY + 120, 0, 0, 0, "gaming")  # 讓給他打遊戲：不算
        self.host = types.SimpleNamespace(db=self.db, life_owner=OWNER)

    def tearDown(self):
        self.db.close()

    def test_counts_and_words(self):
        counts = line_selfmem.feed_counts(self.db, NOW - 86400 * 2, NOW)
        self.assertEqual(counts, {"runs": 2, "ig": 10, "threads": 30, "notes": 6, "ig_notes": 0, "threads_notes": 0})
        self.assertEqual(line_selfmem.feed_words(counts), "滑了 2 次：IG 看了 10 則、Threads 看了 30 則，挑了 6 篇記筆記")
        self.assertIsNone(line_selfmem.feed_counts(self.db, NOW - 3600, NOW))
        self.assertEqual(line_selfmem.feed_words(None), "")

    def test_every_turn_self_lead_has_feed(self):
        lead = xl_host._self_lead(self.host, {"text": "你今天有滑 IG 嗎"}, NOW)
        self.assertIn("我最近滑 IG 和 Threads（脆）（「看了」是滑過的則數，「記了」才是寫成筆記的）：", lead)
        self.assertIn("・今天滑了 1 次：IG 看了 5 則、Threads 看了 15 則，挑了 3 篇記筆記", lead)
        self.assertIn("・昨天滑了 1 次：IG 看了 5 則、Threads 看了 15 則，挑了 3 篇記筆記", lead)
        lead = xl_host._self_lead(self.host, {"text": "嗨"}, NOW + 86400 * 5)  # 三天外就不每輪帶
        self.assertNotIn("滑了", lead)

    def test_core_has_feed_total(self):
        head, _recent = xl_host._core_did(self.db, OWNER, NOW)
        self.assertIn("・這 7 天我滑了 2 次：IG 看了 10 則、Threads 看了 30 則，挑了 6 篇記筆記", head)

    def test_mylog_feed_kind_and_summary(self):
        owners(self.db)
        line_ownlife.init(self.db)
        for i in range(8):  # 筆記一多，滑的那幾筆會被擠到後面頁：開頭先給合計
            self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, note, liked, at) "
                            "VALUES ('2026-12-06', 'u', ?, 'threads_login', '筆記', 0, ?)", (f"第{i}篇", TODAY9 + 60 + i))
        read = mylog_mcp.search(self.db, {"day": "today", "kind": "read"}, NOW)
        self.assertIn("（這段時間我滑 IG 和 Threads（脆）滑了 1 次：IG 看了 5 則、Threads 看了 15 則，挑了 3 篇記筆記"
                      "（這段時間記的 Threads 的筆記 8 篇）；看了≠記了）", read)
        # 她滑到記下的貼文也在 feed 裡，連同滑的那一次一共 9 條；開頭的合計照舊
        feed = mylog_mcp.search(self.db, {"day": "today", "kind": "feed", "limit": 20}, NOW)
        self.assertIn("找到 9 條", feed)
        self.assertIn("滑了 1 次：IG 看了 5 則", feed)
        self.assertIn("IG（看了 5 則）", feed)
        self.assertIn("第0篇", feed)
        self.assertIn("feed", mylog_mcp.TOOLS[0]["inputSchema"]["properties"]["kind"]["enum"])

    def test_ig_notes_counted_by_platform(self):
        """以前會說「IG 都沒記筆記」，帳上其實有 → 筆記照來源分 IG／Threads。"""
        line_ownlife.init(self.db)
        two_days = datetime(2026, 12, 4, 10, 0).timestamp()
        for source, at in (("instagram", two_days), ("ig_login", TODAY9 + 5), ("threads_login", TODAY9 + 6),
                           ("web", TODAY9 + 7)):
            self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, note, liked, at) "
                            "VALUES ('d', 'u', 't', ?, '筆記', 0, ?)", (source, at))
        counts = line_selfmem.feed_counts(self.db, TODAY9 - 3600, NOW)
        self.assertEqual((counts["ig_notes"], counts["threads_notes"]), (1, 1))
        self.assertEqual(line_selfmem.feed_words(counts),
                         "滑了 1 次：IG 看了 5 則、Threads 看了 15 則，挑了 3 篇記筆記（這段時間記的 IG 的筆記 1 篇、Threads 的筆記 1 篇）")
        # 那天沒整回合滑、只有 IG 來的筆記：也講得出來
        only = line_selfmem.feed_counts(self.db, two_days - 3600, two_days + 3600)
        self.assertEqual(line_selfmem.feed_words(only), "記了 IG 的筆記 1 篇")
        lead = xl_host._self_lead(self.host, {"text": "你 IG 有記什麼嗎"}, NOW)
        self.assertIn("・前天記了 IG 的筆記 1 篇", lead)

    def test_ownlife_counts_say_notes_not_seen(self):
        self.assertEqual(line_ownlife._counts_line({"threads_login": 3}), "今天：記了 3 篇筆記（滑 Threads 3）")
        self.assertEqual(line_ownlife._counts_line({}), "今天：還沒記筆記")


# ---------- 缺陷 3 ----------
class SelfRules(unittest.TestCase):
    """帳裡沒有的約定不道歉承認；他問他自己的事不拿她的紀錄答；沒寫的待送結果不自己說有。"""

    def test_no_rules_per_turn_only_facts(self):
        """規矩在人設講一次，每輪只帶事實；沒有事實就整格不帶。"""
        db = sqlite3.connect(":memory:")
        lead = xl_host._self_lead(types.SimpleNamespace(db=db, life_owner=OWNER), {"text": "你上次不是說要陪我去爬山"},
                                  NOW)
        self.assertEqual(lead, "")
        self.assertEqual(xl_host._self_lead(types.SimpleNamespace(db=db, life_owner=""), {"text": "嗨"}), "")
        db.close()


if __name__ == "__main__":
    unittest.main()

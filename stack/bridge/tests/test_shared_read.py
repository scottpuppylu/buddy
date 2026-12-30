"""聊天的她和醒來的她讀同一份東西（xl_shared）。不叫模型。
原話、醒來的想法、交辦做到哪各讀得到；封存庫打不開照常醒來、my_log 說這部分打不開；標過的舊資料帶來源說明。"""
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))

import line_selfmem  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_after  # noqa: E402
import xl_host  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_shared  # noqa: E402
import xl_work  # noqa: E402

OWNER = "U-owner"
NOW = datetime.datetime(2026, 12, 22, 15, 30).timestamp()
MIN = 60.0


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "line.sqlite3"
        self.arch_path = Path(tmp.name) / xl_shared.ARCHIVE_NAME
        env = {"GUARD_EVENTS_LOG": str(Path(tmp.name) / "guard.jsonl"), "LINE_ARCHIVE": ""}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.db = sqlite3.connect(str(self.path))
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('line', ?)", (OWNER,))
        self.db.execute("CREATE TABLE chats (chat_id TEXT PRIMARY KEY, sender TEXT)")
        self.db.executemany("INSERT INTO chats VALUES (?, ?)", [("c-him", OWNER), ("c-other", "U-other")])
        xl_after.init(self.db)
        xl_idle.init(self.db)
        xl_work.init(self.db)

    def turn(self, rid, at, his, hers, stored=False):
        """一輪聊天；stored＝已經寫進封存庫、交件匣清空（xl_after 做完的樣子）。"""
        self.db.execute("INSERT INTO xl_after (rid, channel, chat, sender, prompt, answer, at) VALUES (?, 'discord', 'c', ?, ?, ?, ?)",
                        (rid, OWNER, None if stored else his, None if stored else hers, at))
        self.db.commit()
        if stored:
            ids = xl_after.message_ids(rid)
            self.archive((ids["user"], "c-him", "user", his, at), (ids["answer"], "c-him", "assistant", hers, at))

    def archive(self, *rows, meta=()):
        with sqlite3.connect(str(self.arch_path)) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS archive (msg_id TEXT PRIMARY KEY, chat_id TEXT, role TEXT, content TEXT, ts INTEGER)")
            conn.execute("CREATE TABLE IF NOT EXISTS chat_meta (chat_id TEXT PRIMARY KEY, title TEXT)")
            conn.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", [(*r[:4], int(r[4])) for r in rows])
            conn.executemany("INSERT INTO chat_meta VALUES (?, ?)", meta)
        conn.close()

    def broken_archive(self):
        self.arch_path.write_bytes(b"this is not a database" * 200)

    def wake(self, wid, at, note, outcome="did"):
        self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, finished, outcome, note) VALUES (?, ?, ?, ?, ?)",
                        (wid, at, at + 30, outcome, note))
        self.db.commit()

    def work(self, rid, at, ask="幫我把報價單整理成表格"):
        self.db.execute("INSERT INTO ob_work (request_id, channel, sender, outcome, status, tools, delivery, created, updated) "
                        "VALUES (?, 'discord', ?, 'ok', 'done', '[\"write_file\"]', 'sent', ?, ?)", (rid, OWNER, at, at))
        self.db.execute("CREATE TABLE IF NOT EXISTS selfwork_log (request_id TEXT PRIMARY KEY, sender TEXT, at REAL, outcome TEXT, "
                        "tools TEXT, ask TEXT, reply TEXT)")
        self.db.execute("INSERT INTO selfwork_log VALUES (?, ?, ?, 'ok', '[]', ?, '好了')", (rid, OWNER, at, ask))
        self.db.commit()

    def log(self, **args):
        source = None
        with xl_shared.opened(xl_shared.archive_source(self.db)) as source:
            return mylog_mcp.search(self.db, args, now=NOW, archive=source)


class WakeSees(Base):
    """設定「她自己醒來時用自己的一段對話」打開時才需要抄原話；預設接在同一段（test_onemind1b_same）。"""

    def setUp(self):
        super().setUp()
        xl_host.set_option(self.db, OWNER, "ob_wake_own", "on")

    def test_talk_new_and_stored_in_order_with_times(self):
        self.turn("r1", NOW - 50 * MIN, "那把吉他我還在猶豫", "二手的喔", stored=True)
        self.turn("r2", NOW - 40 * MIN, "弦好像怪怪的", "先別買")
        facts = xl_idle.wake_facts(self.db, OWNER, NOW)
        self.assertIn("上次醒來之後我們聊的", facts)
        lines = [x for x in facts.splitlines() if "他：" in x or "我：" in x]
        self.assertEqual([x.split("：", 1)[1] for x in lines], ["那把吉他我還在猶豫", "二手的喔", "弦好像怪怪的", "先別買"])
        self.assertIn("下午 2 點半 他：", lines[0])

    def test_only_after_last_wake(self):
        self.turn("r1", NOW - 50 * MIN, "醒來前講的", "嗯")
        self.wake("w1", NOW - 45 * MIN, "想了一下")
        self.turn("r2", NOW - 40 * MIN, "醒來後講的", "好")
        facts = xl_idle.wake_facts(self.db, OWNER, NOW)
        self.assertIn("醒來後講的", facts)
        self.assertNotIn("醒來前講的", facts)

    def test_no_talk_since_last_wake_still_knows_the_last_one(self):
        self.turn("r1", NOW - 50 * MIN, "醒來前講的", "嗯")
        self.wake("w1", NOW - 45 * MIN, "想了一下")
        facts = xl_idle.wake_facts(self.db, OWNER, NOW)
        self.assertNotIn("上次醒來之後我們聊的", facts)
        self.assertIn("我們上次聊的（我上次醒來之前）", facts)
        self.assertIn("醒來前講的", facts)

    def test_long_talk_keeps_latest_and_says_how_many(self):
        for n in range(30):
            self.turn(f"r{n}", NOW - (60 - n) * MIN, f"第{n}句" + "話" * 40, "嗯嗯")
        rows = xl_shared.talk(self.db, OWNER, 0, NOW)
        lines = xl_shared.talk_lines(rows, NOW, 400)
        self.assertIn("第29句", "".join(lines))
        self.assertNotIn("第0句", "".join(lines))
        self.assertRegex(lines[0], r"前面還聊了 \d+ 句")
        self.assertLessEqual(sum(map(len, lines[1:])), 400)

    def test_same_words_twice_are_both_there(self):
        self.turn("r1", NOW - 50 * MIN, "好", "好喔")
        self.turn("r2", NOW - 40 * MIN, "好", "好喔")
        self.assertEqual(len(xl_shared.talk(self.db, OWNER, 0, NOW)), 4)  # 真的講了兩次就是兩次

    def test_work_says_done_and_his_words(self):
        self.work("w1", NOW - 30 * MIN)
        rows = xl_shared.work(self.db, OWNER, 0, NOW)
        self.assertEqual(len(rows), 1)
        self.assertIn("報價單", rows[0].text)
        self.assertNotIn("你", rows[0].text)
        self.assertNotIn("重送", rows[0].text)  # _lead_line 改了這句，RESENT 要跟著改
        self.assertIn("我幫他做的事", xl_idle.wake_facts(self.db, OWNER, NOW))
        told = self.db.execute("SELECT told FROM ob_work").fetchone()[0]
        self.assertEqual(told, 0)  # 醒來看到不算跟他講過

    def test_bridge_connection_and_broken_archive_still_wakes(self):
        self.turn("r1", NOW - 50 * MIN, "封存掉的那句", "嗯", stored=True)
        self.turn("r2", NOW - 40 * MIN, "還在交件匣的那句", "好")
        self.broken_archive()
        with self.assertLogs("xl_shared", "WARNING"):
            facts = xl_idle.wake_facts(self.db, OWNER, NOW)
        self.assertIn("現在 2026/12/22", facts)

    def test_missing_archive_keeps_what_is_there(self):
        self.turn("r1", NOW - 50 * MIN, "封存掉的那句", "嗯", stored=True)
        self.arch_path.unlink()
        self.turn("r2", NOW - 40 * MIN, "還在交件匣的那句", "好")
        errors = []
        self.assertEqual([r.text for r in xl_shared.talk(self.db, OWNER, 0, NOW, errors=errors)], ["還在交件匣的那句", "好"])
        self.assertEqual(errors, [xl_shared.ARCHIVE_PART])


class ChatSees(Base):
    def test_wake_thoughts_since_last_talk(self):
        self.wake("w0", NOW - 90 * MIN, "聊天之前想的")
        self.turn("r1", NOW - 80 * MIN, "我去開會", "好")
        self.wake("w1", NOW - 60 * MIN, "他說的那把吉他我去查了一下")
        self.wake("w2", NOW - 30 * MIN, "", outcome="nothing")
        self.wake("w3", NOW - 20 * MIN, "出錯那次寫的", outcome="error")
        facts = xl_idle.chat_facts(self.db, OWNER, NOW)
        self.assertIn("我醒來時想的", facts)
        self.assertIn("那把吉他我去查了一下", facts)
        self.assertNotIn("聊天之前想的", facts)
        self.assertNotIn("出錯那次寫的", facts)

    def test_said_lines_survive_restart_and_reset(self):
        first = xl_host.SaidLines(self.db)
        lines, where, opening = first.get("s1")
        self.assertTrue(opening)
        lines.add("・我醒來時想的事")
        first.put("s1", lines, "Discord", NOW)
        other = first.get("s2")[0]
        other.add("・別的事")
        first.put("s2", other, "App", NOW)  # 另一段對話的，不會混進來
        again = xl_host.SaidLines(self.db)  # 重開
        lines, where, opening = again.get("s1")
        self.assertIn("・我醒來時想的事", lines)
        self.assertNotIn("・別的事", lines)
        self.assertEqual((where, opening), ("Discord", False))
        self.assertNotIn("醒來", json.dumps(self.db.execute("SELECT * FROM xl_said").fetchall(), ensure_ascii=False))  # 只存雜湊
        again.drop("s1")
        self.assertTrue(xl_host.SaidLines(self.db).get("s1")[2])

    def test_what_was_carried_survives_restart(self):
        first = xl_host.Host(mock.Mock(), db=self.db, clock=lambda: NOW)._carried
        first.put("s1", "reach", [NOW - 5], NOW, only=True)
        first.put("s1", "reach", [NOW], NOW, only=True)
        first.put("s1", "recall", ["m1", "m2"], NOW)
        first.put("s1", "recall", ["m3"], NOW + 1)
        first.put("b1", "backup", ["quota"], NOW, only=True)
        again = xl_host.Host(mock.Mock(), db=self.db, clock=lambda: NOW)._carried  # 重開
        self.assertEqual(float(again.last("s1", "reach", 0.0)), NOW)
        self.assertEqual(again.all("s1", "recall"), ["m1", "m2", "m3"])
        self.assertEqual((again.all("s2", "recall"), again.last("s2", "own")), ([], ""))  # 新的會話照樣從頭帶
        again.forget("backup")
        self.assertEqual(xl_host.Carried(self.db).last("b1", "backup"), "")
        with mock.patch.object(xl_host, "SEEN_CAP", 2):
            for n in range(4):
                again.put(f"n{n}", "gh", ["1"], NOW + 2 + n)
        self.assertEqual({r[0] for r in self.db.execute("SELECT session FROM xl_carried")}, {"n2", "n3"})
        self.assertEqual(xl_host.Carried(None).last("s1", "own"), "")

    def test_said_lines_keeps_only_recent_sessions(self):
        said = xl_host.SaidLines(self.db)
        for n in range(xl_host.EVIDENCE_SESSIONS + 3):
            lines, _where, _first = said.get(f"s{n}")
            lines.add("x")
            said.put(f"s{n}", lines, "", NOW + n)
        kept = {r[0] for r in self.db.execute("SELECT DISTINCT session FROM xl_said")}
        self.assertEqual(len(kept), xl_host.EVIDENCE_SESSIONS)
        self.assertNotIn("s0", kept)


class MyLog(Base):
    def test_chat_keeps_his_exact_words(self):
        self.turn("r1", NOW - 50 * MIN, "我雨傘是綠色那把", "記住了", stored=True)
        self.turn("r2", NOW - 40 * MIN, "還沒封存的一句", "嗯")
        self.archive(("o1", "c-other", "user", "別人講的", NOW - 45 * MIN), ("d1", "c-deep", "user", "深查子任務", NOW - 44 * MIN),
                     ("m1", "c-him", "user", "【系統附註：桌寵選單】", NOW - 43 * MIN), meta=[("c-deep", "深查：相機")])
        out = self.log(kind="chat", day="today", limit=20)
        self.assertIn("他說：「我雨傘是綠色那把」", out)
        self.assertIn("我說：「記住了」", out)
        self.assertEqual(out.count("還沒封存的一句"), 1)
        for word in ("別人講的", "【系統"):
            self.assertNotIn(word, out)
        self.assertLess(out.index("我說：「記住了」"), out.index("綠色那把"))  # 新的在前：她的那句在上面

    def test_chat_not_counted_twice_when_both_places_have_it(self):
        self.turn("r1", NOW - 50 * MIN, "只講一次", "好")
        ids = xl_after.message_ids("r1")
        self.archive((ids["user"], "c-him", "user", "只講一次", NOW - 50 * MIN))
        self.assertEqual(self.log(kind="chat", day="today").count("只講一次"), 1)

    def test_all_only_lists_chat_when_asked_for_a_word(self):
        self.turn("r1", NOW - 50 * MIN, "我雨傘是綠色那把", "記住了")
        self.wake("w1", NOW - 30 * MIN, "想到他的雨傘")
        plain = self.log(day="today")
        self.assertNotIn("綠色那把", plain)
        self.assertIn("和他聊的 2 句沒列在這裡，kind=chat 看得到", plain)
        self.assertIn("綠色那把", self.log(day="today", query="雨傘"))

    def test_nothing_found_says_today_and_that_it_only_matches_words(self):
        self.turn("r1", NOW - 50 * MIN, "內有惡犬結果是吉娃娃", "笑死")
        self.assertIn("今天是 2026-12-22", self.log(kind="chat", start="2025-12-15", end="2025-12-22"))  # 年份猜錯
        out = self.log(query="狗", day="today")
        self.assertIn("沒想起來有「狗」。聊天裡也沒有", out)
        self.assertNotIn("今天是", out)

    def test_times_are_said_the_way_people_say_them(self):
        self.turn("r1", NOW - 50 * MIN, "內有惡犬結果是吉娃娃", "笑死", stored=True)
        out = self.log(kind="chat", day="today")
        self.assertIn("2026-12-22 下午 2 點半 他說：「內有惡犬結果是吉娃娃」", out)
        self.assertNotIn("chat:", out)
        for clock, said in (("00:05", "凌晨 12 點"), ("11:50", "早上快 12 點"), ("12:58", "中午快 1 點"), ("13:30", "下午 1 點半")):
            at = time.mktime(time.strptime(f"2026-12-22 {clock}", "%Y-%m-%d %H:%M"))
            self.assertEqual(xl_shared.spoken_time(at), said)

    def test_threads_is_found_by_either_name(self):
        self.assertTrue(mylog_mcp._match("脆", "我滑了一下 Threads（看了 7 則）"))  # noqa: SLF001
        self.assertTrue(mylog_mcp._match("threads", "脆上那篇"))  # noqa: SLF001
        self.assertFalse(mylog_mcp._match("脆", "我滑了一下 IG"))  # noqa: SLF001

    def test_wake_kind(self):
        self.wake("w1", NOW - 30 * MIN, "想到他的盆栽")
        out = self.log(kind="wake", day="today")
        self.assertIn("我醒來時想：想到他的盆栽", out)
        self.assertNotIn("wake:", out)  # 編號沒有工具用得到，附了她會念出來

    def test_broken_archive_says_so(self):
        self.broken_archive()
        with self.assertLogs(level="WARNING"):
            out = self.log(kind="chat", day="today")
        self.assertIn("打不開", out)
        self.assertIn(xl_shared.ARCHIVE_PART, out)
        self.assertIn("不代表沒做過", out)

    def test_wakes_stay_out_of_memory_store(self):
        self.assertTrue(line_selfmem.ledger_only("wake:w1") if hasattr(line_selfmem, "ledger_only")
                        else "wake:".startswith(line_selfmem.LEDGER_ONLY))


class Standby(Base):
    def test_every_source_is_empty(self):
        self.turn("r1", NOW - 50 * MIN, "平常講的", "嗯", stored=True)
        self.wake("w1", NOW - 30 * MIN, "醒來想的")
        self.work("k1", NOW - 20 * MIN)
        with mock.patch.object(xl_mind, "_is_standby", return_value=True), \
                xl_shared.opened(self.arch_path) as arch:
            self.assertEqual(xl_shared.talk(self.db, OWNER, 0, NOW), [])
            self.assertEqual(xl_shared.wakes(self.db, OWNER, 0, NOW), [])
            self.assertEqual(xl_shared.work(self.db, OWNER, 0, NOW), [])
            self.assertEqual(xl_shared.said(self.db, OWNER, 0, NOW, arch, []), [])
            self.assertNotIn("平常講的", xl_idle.wake_facts(self.db, OWNER, NOW))
            self.assertNotIn("醒來想的", xl_idle.chat_facts(self.db, OWNER, NOW))
        self.assertEqual(len(xl_shared.talk(self.db, OWNER, 0, NOW)), 2)


class Settings(Base):
    def test_switch_off_takes_both_away(self):
        self.turn("r1", NOW - 50 * MIN, "平常講的", "嗯")
        self.wake("w1", NOW - 30 * MIN, "醒來想的")
        xl_host.set_option(self.db, OWNER, "ob_shared_mind", "off")
        self.assertNotIn("醒來想的", xl_idle.chat_facts(self.db, OWNER, NOW))
        self.db.execute("DELETE FROM xl_wake_runs")
        self.assertNotIn("平常講的", xl_idle.wake_facts(self.db, OWNER, NOW))


class OldRows(Base):
    def mark(self, table, *ids):
        self.db.execute("CREATE TABLE IF NOT EXISTS xl_old_marks (tbl TEXT, row_id INTEGER, note TEXT, marked_at REAL, undone_at REAL)")
        self.db.executemany("INSERT INTO xl_old_marks (tbl, row_id, marked_at) VALUES (?, ?, ?)", [(table, i, NOW) for i in ids])
        self.db.commit()

    def test_marked_mind_rows_say_where_they_came_from(self):
        xl_mind.init(self.db)
        mine = xl_mind.add(self.db, OWNER, "want", "life", "自己想去看海", src="mind_note", exact=True)
        moved = xl_mind.add(self.db, OWNER, "want", "life", "搬進來的那件事", src="mind_note", exact=True)
        plain = "\n".join(r[2] for r in line_selfmem.facts(self.db, OWNER, 0))
        self.assertNotIn("程式搬進來的", plain)  # 還沒標過：照舊
        self.mark("xl_mind", moved)
        rows = {r[0]: r[2] for r in line_selfmem.facts(self.db, OWNER, 0)}
        self.assertIn(xl_shared.OLD_WORDS["xl_mind"], rows[f"xl_mind:{moved}"])
        self.assertNotIn(xl_shared.OLD_WORDS["xl_mind"], rows[f"xl_mind:{mine}"])
        self.db.execute("UPDATE xl_old_marks SET undone_at=?", (NOW,))
        self.assertEqual(xl_shared.old_marks(self.db, "xl_mind"), set())


if __name__ == "__main__":
    unittest.main()

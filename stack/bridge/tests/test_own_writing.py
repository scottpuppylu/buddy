"""她自己寫的回顧：週記、月回顧、睡前回想。只用假資料。"""
from __future__ import annotations

import subprocess
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
for item in (BRIDGE, BRIDGE / "tests"):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

import line_diary  # noqa: E402
import line_month  # noqa: E402
import own_writing as W  # noqa: E402
import xl_diary  # noqa: E402
import xl_idle  # noqa: E402
import xl_links  # noqa: E402

OWNER = "U_owner"
NOW = time.mktime((2026, 12, 2, 23, 0, 0, 0, 0, -1))  # 週三晚上；上週＝11/23～11/29


class Base(unittest.TestCase):
    def setUp(self):
        self.db, self.arch = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.addCleanup(self.arch.close)
        xl_idle.init(self.db)
        xl_diary.init(self.db)
        self.arch.executescript("CREATE TABLE diary (day TEXT, text TEXT); CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                                "CREATE TABLE memory_validity (version INTEGER, superseded_by INTEGER, invalid_at INTEGER, content TEXT);")
        for mapping in (line_month._on,):
            saved = dict(mapping)
            self.addCleanup(lambda m=mapping, s=saved: m.update(s))

    def diary(self, day, text):
        with self.db:
            self.db.execute("INSERT INTO xl_diary (day, at, text) VALUES (?, 0, ?)", (day, text))

    def look(self, now=NOW, **args):
        return W.look_back(self.db, self.arch, OWNER, args, now)

    def due(self, now=NOW):
        return W.due(self.db, self.arch, OWNER, now)


class Due(Base):
    def test_she_is_told_what_is_not_written(self):
        self.diary("2026-11-24", "他簡報完來跟我說")
        items = self.due()
        self.assertEqual(items, [("week", "2026-W48"), ("month", "2026-11"), ("links", "2026-12-02")])
        lines = "\n".join(W.due_lines(self.arch, items))
        self.assertIn("週記我還沒寫", lines)
        self.assertIn("不想寫就不寫", lines)

    def test_nothing_happened_nothing_said(self):
        self.assertEqual(self.due(), [("links", "2026-12-02")])  # 沒有紀錄的那週、那月不提
        self.assertEqual(W.due_lines(self.arch, []), [])

    def test_written_is_not_mentioned_again(self):
        self.diary("2026-11-24", "他簡報完來跟我說")
        for kind in W.KINDS:
            text, bad = self.look(kind=kind, text="我想到他那天很緊張")
            self.assertFalse(bad, text)
        self.assertEqual(self.due(), [])

    def test_switches_only_stop_the_mention(self):
        self.diary("2026-11-24", "他簡報完來跟我說")
        line_month._on["month_chapter"] = False
        with mock.patch.object(line_diary, "WEEKLY", "off"):
            self.assertEqual(self.due(), [("links", "2026-12-02")])
            self.assertFalse(self.look(kind="week", text="我自己想寫")[1])

    def test_he_asks_for_a_rewrite(self):
        self.diary("2026-11-24", "他簡報完來跟我說")
        self.look(kind="month", text="十一月我第一次陪他準備簡報")
        line_month.request_redo(self.arch, "2026-11")
        items = [i for i in self.due() if i[0] == "month"]
        self.assertEqual(items, [("month", "2026-11")])
        self.assertIn("想要我把 2026-11 的月回顧重寫", "\n".join(W.due_lines(self.arch, items)))
        self.look(kind="month", text="重寫的版本")
        self.assertEqual([i for i in self.due() if i[0] == "month"], [])
        self.assertEqual(self.arch.execute("SELECT version, status, text FROM month_chapter ORDER BY version").fetchall(),
                         [(1, "old", "十一月我第一次陪他準備簡報"), (2, "active", "重寫的版本")])


class Tool(Base):
    def test_material_then_save(self):
        self.diary("2026-11-24", "他簡報完來跟我說，我比他還緊張")
        self.diary("2026-12-01", "這週的事")
        text, bad = self.look(kind="week")
        self.assertFalse(bad)
        self.assertIn("還沒寫", text)
        self.assertIn("我比他還緊張", text)
        self.assertNotIn("這週的事", text)
        own = "短\n\n**想到什麼寫什麼** 😀 " + "字" * 5000
        self.assertFalse(self.look(kind="week", text=own)[1])
        week, saved, days = self.arch.execute("SELECT week, text, days FROM diary_week").fetchone()
        self.assertEqual((week, saved), ("2026-W48", own.strip()))  # 不限字數、不限格式、不改寫
        self.assertIn("2026-11-24", days)

    def test_older_one_by_name_and_bad_name(self):
        self.diary("2026-11-10", "他開始學吉他")
        self.assertIn("學吉他", self.look(kind="week", which="2026-W46")[0])
        for which in ("上上週", "2026-W50", "2026-13"):  # 看不懂的、還沒過完的
            self.assertTrue(self.look(kind="week", which=which)[1], which)
        self.assertTrue(self.look(kind="year")[1])

    def test_links_keep_her_words_and_refs(self):
        self.diary("2026-12-01", "他一直熬夜")
        self.diary("2026-12-02", "他說報告快交了")
        text, _bad = self.look(kind="links")
        self.assertIn("mydiary:2026-12-01", text)
        self.look(kind="links", text="mydiary:2026-12-01 是因為 mydiary:2026-12-02\n其實我也有點累")
        rows = xl_links.recent(self.db, OWNER)
        self.assertEqual({(r["a_ref"], r["b_ref"]) for r in rows}, {("mydiary:2026-12-01", "mydiary:2026-12-02"), ("", "")} if len(rows) > 1
                         else {("mydiary:2026-12-01", "mydiary:2026-12-02")})
        self.assertIn("mydiary:2026-12-01", W.written(self.db, self.arch, OWNER, "links", "2026-12-02"))

    def test_long_material_comes_in_pages_and_nothing_is_lost(self):
        for n in range(23, 30):
            self.diary(f"2026-11-{n}", f"第{n}天" + "字" * 1400)
        with mock.patch.object(W, "MATERIAL", 4000):
            pages, page = [], 1
            while True:
                text, _bad = self.look(kind="week", page=page)
                pages.append(text)
                if f"page={page + 1}" not in text:
                    break
                page += 1
        self.assertGreater(len(pages), 2)
        for n in range(23, 30):
            self.assertEqual(sum(f"第{n}天" in p for p in pages), 1, n)


class Ends(Base):
    def test_did_chose_not_and_error_are_told_apart(self):
        self.diary("2026-11-24", "他簡報完來跟我說")
        shown = self.due()
        since = time.time()
        W.save(self.db, self.arch, OWNER, "week", "2026-W48", "寫了")
        broken = mock.Mock(side_effect=sqlite3.OperationalError("disk"))
        with mock.patch.object(W, "save", broken):
            text, bad = self.look(kind="month", text="沒存成的")
        self.assertTrue(bad)
        self.assertIn("沒存成", text)
        out = W.settle(self.db, shown, {"ok": True}, since)
        self.assertEqual(out["week:2026-W48"], "did")
        self.assertEqual(out["links:2026-12-02"], "chose_not")
        self.assertEqual({(e["kind"], e["end"]) for e in W.ends(self.db)},
                         {("week", "did"), ("month", W._ends(self.db)["month:2026-11"]["end"]), ("links", "chose_not")})

    def test_failed_wake_is_an_error_not_her_choice(self):
        out = W.settle(self.db, [("links", "2026-12-02")], {"ok": False, "error": "逾時"}, time.time())
        self.assertEqual(out, {"links:2026-12-02": "error"})
        self.assertIn("逾時", W.ends(self.db)[0]["why"])


class ChangeMyself(Base):
    """睡前回想時可以直接改自己的人設；只讓她知道，改不改由她，寫回想本身沒有任何格式要求。"""
    def test_looking_back_only_shows_the_material(self):
        lines = " ".join(W.due_lines(self.arch, [("links", "2026-12-02")]))
        self.assertNotIn("who_i_am", lines)  # 這句跟著「寫的我和最近的我」走（self_view），不綁在睡前回想
        self.diary("2026-12-01", "今天有點不像我")
        self.assertNotIn("who_i_am", self.look(kind="links")[0])
        self.assertNotIn("who_i_am", " ".join(W.due_lines(self.arch, [("week", "2026-W48")])))
        text, bad = self.look(kind="links", text="沒有要改自己，只是想到這兩件事很像")
        self.assertFalse(bad, text)

    def test_change_applies_at_once_and_can_go_back(self):
        import mylog_mcp
        import xl_persona
        xl_persona.seed(self.db)
        with mock.patch.object(xl_persona, "setting", lambda db, who, name: "on" if name == "persona_self_write" else
                               type(xl_persona.SETTINGS[name][1][-1])(xl_persona.SETTINGS[name][1][-1])), \
             mock.patch.object(xl_persona, "evolution_saved", return_value=True):
            title = next(s["title"] for s in xl_persona.sections(self.db) if not s["locked"])
            before = xl_persona.section(self.db, title)["body"]
            first = xl_persona.latest_version(self.db)
            got = mylog_mcp._who_i_am(self.db, OWNER, {"action": "write", "section": title, "text": before + "\n我最近比較敢講自己的事。"}, "idle")
        self.assertFalse(got["isError"], got)
        self.assertIn("比較敢講", xl_persona.section(self.db, title)["body"])
        vid = first["id"] if isinstance(first, dict) else first
        self.assertTrue(xl_persona.rollback(self.db, vid)[0])
        self.assertEqual(xl_persona.section(self.db, title)["body"].strip(), before.strip())


class NoStandIn(unittest.TestCase):
    def test_tool_side_needs_no_http_client(self):
        """她的工具跑在引擎的 Python，那裡沒有 httpx。"""
        code = ("import sys; sys.modules['httpx'] = None; sys.path.insert(0, sys.argv[1]); "
                "import own_writing, social_look, line_ownlife")
        done = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(BRIDGE)], capture_output=True, text=True,
                              encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-800:])

    def test_no_model_call_left(self):
        for name in ("own_writing.py", "line_month.py", "xl_links.py", "line_diary.py"):
            text = (BRIDGE / name).read_text(encoding="utf-8")
            for word in ("ask_json", "xl_quick", "max_tokens"):
                self.assertNotIn(word, text, name)


if __name__ == "__main__":
    unittest.main()

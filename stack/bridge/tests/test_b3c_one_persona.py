"""人設只有一份、她改變想法照存（不擋）、說一次就記、沒有「微調提案」這條旁路。

- canon_guard 和 confirm_twice 拿掉：先存下來，標「改變了想法」「說過一次」，改變進改變帳。
- 個性微調不經過 OWUI、不用等週五評過：她自己看他真的按過 👍👎 的那幾句，要不要改她自己決定。

一律暫存 sqlite，不打 API。
"""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_b3c_persona_write as pw  # noqa: E402  # 會把 bridge 加進 sys.path

import her_name  # noqa: E402
import line_feedback  # noqa: E402
import line_inner  # noqa: E402
import line_selfmem  # noqa: E402
import mylog_mcp  # noqa: E402
import settings_doc_rows  # noqa: E402
import xl_finish  # noqa: E402
import xl_host  # noqa: E402
import xl_idle  # noqa: E402
import xl_persona as XP  # noqa: E402
import xl_selfchange as SC  # noqa: E402

BRIDGE = Path(line_inner.__file__).resolve().parent
EVALS = BRIDGE.parent / "evals"
OWNER = pw.OWNER
PERSONA = ("小星的角色設定\n\n你叫小星。\n\n## 你自己的個性\n\n- 喜歡：貓、下雨天、洋芋片\n- 討厭：香菜、早起\n\n"
           "## 你怎麼說話\n\n- 口語。\n")


class Base(pw.Base):
    def setUp(self):
        super().setUp()
        self.write_file(PERSONA)

    def add(self, kind, text, **kw):
        return line_inner.add_fact(self.db, OWNER, kind, text, kw.pop("replaces", None), kw.pop("now", self.now), **kw)

    def rows(self):
        return self.db.execute("SELECT text, status, times, changed FROM inner_self ORDER BY id").fetchall()

    def ledger(self):
        SC.init(self.db)
        return self.db.execute("SELECT item, actor, before, after FROM self_change_log WHERE system='selfmem' "
                               "ORDER BY id").fetchall()


class SheSaidIt(Base):
    """說過一次就記；和人設相反也照存，標「改變了想法」、進改變帳。"""

    def test_one_mention_counts_and_is_marked(self):
        fid = self.add("view", "小星覺得下雨天很適合聽歌")
        self.assertEqual([r[0] for r in line_inner.facts(self.db, OWNER)], [fid])
        self.assertEqual(line_inner.marks(self.db, OWNER)[fid], "（說過一次）")
        self.assertIsNone(self.add("view", "小星覺得下雨天很適合聽歌"))
        self.assertEqual(self.rows()[0][2], 2)
        self.assertEqual(line_inner.marks(self.db, OWNER).get(fid, ""), "")

    def test_resend_of_the_same_turn_is_not_a_second_mention(self):
        self.add("view", "小星覺得下雨天很適合聽歌", turn="t1")
        self.assertIsNone(self.add("view", "小星覺得下雨天很適合聽歌", turn="t1"))
        self.assertEqual(self.rows()[0][2], 1)

    def test_against_her_persona_is_kept_marked_and_in_the_ledger(self):
        fid = self.add("like", "小星現在喜歡香菜")
        self.assertEqual(self.rows()[0][1:], ("active", 1, 1))
        self.assertIn("改變了想法", line_inner.marks(self.db, OWNER)[fid])
        [(item, actor, before, after)] = self.ledger()
        self.assertEqual((item, actor), (f"inner_self:{fid}", "her"))
        self.assertIn("香菜", json.loads(before))
        self.assertEqual(json.loads(after), "小星現在喜歡香菜")

    def test_changing_her_mind_keeps_the_old_words(self):
        old = self.add("view", f"{her_name.HER}覺得鳳梨披薩很噁心")
        new = self.add("view", f"{her_name.HER}最近覺得鳳梨披薩還不錯", replaces=old)
        self.assertEqual([r[0] for r in line_inner.facts(self.db, OWNER)], [new])
        self.assertEqual(line_inner.history(self.db, OWNER)[0][2], f"{her_name.HER}覺得鳳梨披薩很噁心")
        item, actor, before, after = self.ledger()[-1]
        self.assertEqual((actor, json.loads(before), json.loads(after)),
                         ("her", f"{her_name.HER}覺得鳳梨披薩很噁心", f"{her_name.HER}最近覺得鳳梨披薩還不錯"))
        lines = xl_idle._change_lines(self.db, 3, owner=OWNER)
        self.assertEqual(len(lines), 1, lines)  # 一般新記的不洗版，只列改變想法的
        self.assertIn("我最近覺得鳳梨披薩還不錯", lines[0])

    def test_ordinary_new_things_are_not_marked_as_changed(self):
        for kind, text in (("like", "小星喜歡洋芋片"), ("dislike", "小星討厭貓頭鷹半夜叫"),
                           ("like", "小星喜歡雨衣的味道"), ("dislike", "小星不喜歡香菜"), ("view", "小星覺得早起也不錯")):
            fid = self.add(kind, text)
            self.assertNotIn("改變了想法", line_inner.marks(self.db, OWNER).get(fid, ""), text)
        self.assertEqual({row[1] for row in self.ledger()}, {"program"})

    def test_the_comparison_follows_her_current_persona(self):
        self.open_up()
        self.assertTrue(self.write("你自己的個性", "- 喜歡：香菜\n- 討厭：早起")[0])
        XP.begin_generation(self.db, self.now)
        fid = self.add("like", "小星喜歡香菜")
        self.assertNotIn("改變了想法", line_inner.marks(self.db, OWNER).get(fid, ""))

    def test_human_things_are_stored_as_she_said_them(self):
        for text in ("小星昨天出門逛街", "小星剛下班", "小星吃過那家拉麵"):
            self.assertTrue(self.add("fact", text), text)
        self.assertEqual(self.guard(), [])


class OldRowsSettle(Base):
    """舊版留下、還在「待確認」的條目一次算數（她說過就是說過），改口的舊句標成以前的。"""

    def old(self, kind, text, status, replaces=None):
        return self.db.execute("INSERT INTO inner_self (channel, sender, kind, text, at, last_at, status, replaces) "
                               "VALUES ('line', ?, ?, ?, 1, 1, ?, ?)", (OWNER, kind, text, status, replaces)).lastrowid

    def test_pending_and_stale_become_hers(self):
        line_inner.init(self.db)
        was = self.old("view", "小星覺得咖啡太苦", "active")
        new = self.old("view", "小星覺得咖啡很香", "pending", was)
        stale = self.old("like", "小星喜歡深夜電台", "stale")
        self.db.commit()
        line_inner._READY.clear()
        self.assertEqual([r[0] for r in line_inner.facts(self.db, OWNER)], [new, stale])
        self.assertEqual([r[0] for r in line_inner.history(self.db, OWNER)], [was])
        self.assertEqual([(r[0], r[1]) for r in self.ledger()], [("inner_self:settle", "program")])
        line_inner._READY.clear()
        line_inner.init(self.db)
        self.assertEqual(len(self.ledger()), 1)

    def test_old_table_without_the_new_column(self):
        self.db.execute("CREATE TABLE inner_self (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, "
                        "sender TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL)")
        self.db.execute("INSERT INTO inner_self (channel, sender, kind, text, at) VALUES ('line', ?, 'like', '小星喜歡海', 1)",
                        (OWNER,))
        line_inner._READY.clear()
        self.assertEqual(len(line_inner.facts(self.db, OWNER)), 1)
        self.assertEqual(self.ledger(), [])


class SheSeesTheMarks(Base):
    def test_core_relevant_and_log(self):
        self.add("like", "小星現在喜歡香菜")
        core = "\n".join(text for _, text in xl_host._core_said(self.db, OWNER))
        turn = "\n".join(xl_host._selfmem_lines(self.db, OWNER, "你要不要吃香菜", self.now))
        log = "\n".join(row[2] for row in line_selfmem._inner(self.db, OWNER, 0))
        for text in (core, turn, log):
            self.assertIn("改變了想法", text)
        self.assertIn("說過一次", core)


class OldMachineryGone(unittest.TestCase):
    """刪乾淨：程式、設定頁、說明表都找不到；沒有留開關切回去。"""
    WORDS = re.compile(r"canon_guard|confirm_twice|line_persona_tuning|ptune_|inner_self_ok|pending_facts|confirm_fact")

    def test_no_names_left(self):
        left = []
        for folder in (BRIDGE, EVALS):
            for path in folder.glob("*.py"):
                for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if self.WORDS.search(line):
                        left.append(f"{path.name}:{no}")
        self.assertEqual(left, [])
        self.assertFalse((BRIDGE / "line_persona_tuning.py").exists())
        self.assertFalse((BRIDGE.parent / "persona_tuning.md").exists())
        self.assertFalse([k for k in settings_doc_rows.ROWS if self.WORDS.search(k)])

    def test_prompt_has_no_fixed_settings(self):
        self.assertNotIn("conflict", line_inner.UPDATE_PROMPT)
        self.assertNotIn("固定", line_inner.UPDATE_PROMPT)
        self.assertIn("附和", line_inner.UPDATE_PROMPT)  # 防附和留著

    def test_withdraw_is_just_talk_now(self):
        self.assertFalse(line_feedback.is_command("撤回"))
        self.assertTrue(line_feedback.is_command("/fb up 1"))


class RatedLines(Base):
    """👍 和 👎 一起給、附他當時說的，改不改她自己決定。"""

    def call(self, **args):
        out = mylog_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "who_i_am", "arguments": args}}, str(self.path), "chat")
        return out["result"]["content"][0]["text"]

    def rate(self, prompt, reply, rating, reason=None):
        fid = line_feedback.record(self.db, OWNER, prompt, reply, now=self.now - 3600)
        with self.db:
            self.db.execute("UPDATE feedback SET rating=?, reason=? WHERE id=?", (rating, reason, fid))
        return fid

    def test_both_sides_with_what_he_said(self):
        self.rate("今天好累", "辛苦了，先去躺平。", 1)
        self.rate("幫我看一下", "好的，很高興為您服務。", -1, "太客套")
        self.rate("在嗎", "在啊。", None)
        text = self.call(action="feedback")
        for part in ("今天好累", "辛苦了，先去躺平。", "幫我看一下", "很高興為您服務", "太客套"):
            self.assertIn(part, text)
        self.assertNotIn("在啊", text)
        for push in ("應該", "請", "多來一點", "不要"):
            self.assertNotIn(push, text)

    def test_nothing_rated(self):
        self.assertIn("還沒", self.call(action="feedback"))

    def test_the_ledger_shows_he_had_just_rated(self):
        fid = self.rate("今天好累", "辛苦了。", 1)
        self.open_up()
        self.assertTrue(self.write("你怎麼說話", "- 很口語。")[0])
        refs = self.db.execute("SELECT trigger_refs FROM self_change_log WHERE system='persona' AND actor='her'").fetchone()[0]
        self.assertIn(f"fb:{fid}", refs)


class OnePersona(Base):
    """沒有人再去 OWUI 拿。"""

    def setUp(self):
        super().setUp()
        self.open_up()
        self.assertTrue(self.write("你怎麼說話", "- 講話像一隻剛睡醒的貓。")[0])
        XP.begin_generation(self.db, self.now)
        self.db.commit()
        patch = mock.patch.dict(os.environ, {"XL_SHOT_DB": str(self.path)})
        patch.start()
        self.addCleanup(patch.stop)

    def test_names_come_from_the_same_persona(self):
        self.assertIn("小星", xl_finish.persona_names())

    def test_nobody_else_opens_a_persona(self):
        """grep：讀 persona.md 或 OWUI ui.system 的只剩 xl_persona（和大腦的檔案後備 dsh_service）。"""
        read = re.compile(r"""["']persona\.md["']|users/user/settings|\.get\(["']ui["']\)""")
        left = {}
        for folder in (BRIDGE, EVALS):
            for path in folder.glob("*.py"):
                if path.name in ("xl_persona.py", "dsh_service.py"):
                    continue
                hits = [no for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                        if read.search(line)]
                if hits:
                    left[path.name] = hits
        self.assertEqual(left, {})


if __name__ == "__main__":
    unittest.main()

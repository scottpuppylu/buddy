"""思想櫃（在想→留下／丟掉）、她自己的看法、她的章節。

記的是她怎麼想；程式只放事實、記觸發來源、可退回。一律暫存 sqlite，不打 API、不碰線上資料。
"""
from __future__ import annotations

import json
import sqlite3
import time
import unittest
from unittest import mock

import test_b3c_persona_write as pw  # noqa: E402  # 共用 Base（暫存 DB、假人設檔、guard_events 寫到暫存）

import mylog_mcp  # noqa: E402
import xl_cabinet as CAB  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_persona as XP  # noqa: E402
import xl_selfchange as SC  # noqa: E402
import xl_selfreport  # noqa: E402
import xl_selfrestore  # noqa: E402

OWNER, DAY = pw.OWNER, 86400


class Base(pw.Base):
    def zone(self, name):
        return [r["text"] for r in CAB.rows(self.db, OWNER, name)]

    def log(self):
        return self.db.execute("SELECT item, actor, session, before, after, reason_her, trigger_refs FROM self_change_log "
                               "WHERE system='cabinet' ORDER BY id").fetchall()


class Thinking(Base):
    def test_new_view_waits_then_is_kept_with_its_story(self):
        vid = CAB.think(self.db, OWNER, "我覺得鳳梨披薩還是不行", topic="披薩", now=self.now)
        self.assertEqual(self.zone("thinking"), ["我覺得鳳梨披薩還是不行"])
        self.assertEqual(self.zone("kept"), [])
        kid = CAB.keep(self.db, OWNER, vid, text="其實烤過的可以", was="熱的水果都不行", because="他說先烤過鳳梨",
                       now=self.now + 3 * DAY)
        self.assertEqual(self.zone("thinking"), [])
        line = CAB.line(CAB.get(self.db, kid))
        for word in ("其實烤過的可以", "本來覺得「熱的水果都不行」", "後來因為他說先烤過鳳梨"):
            self.assertIn(word, line)
        self.assertEqual([json.loads(r[4])["op"] for r in self.log()], ["put", "put"])
        self.assertEqual(self.log()[-1][5], "他說先烤過鳳梨")

    def test_days_are_a_fact_not_a_gate(self):
        vid = CAB.think(self.db, OWNER, "下雨天適合聽 city pop", now=self.now)
        self.assertIn("今天開始想", CAB.line(CAB.get(self.db, vid), self.now))
        more = CAB.think(self.db, OWNER, "下雨天適合聽 city pop，尤其是晚上", item_id=vid, now=self.now + 2 * DAY)
        self.assertIn("想了 4 天", CAB.line(CAB.get(self.db, more), self.now + 4 * DAY))  # 接著想，起點不變
        self.assertIsNotNone(CAB.keep(self.db, OWNER, more, now=self.now + 2 * DAY))  # 什麼時候決定都行，理由也不是必填

    def test_rethinking_a_kept_view(self):
        kid = CAB.keep(self.db, OWNER, CAB.think(self.db, OWNER, "貓比狗好", now=self.now), now=self.now)
        again = CAB.think(self.db, OWNER, "狗好像也不錯", item_id=kid, now=self.now + DAY)
        self.assertEqual(self.zone("kept"), ["貓比狗好"])  # 還沒想完，原本的先留著
        self.assertIn("本來覺得「貓比狗好」", CAB.line(CAB.get(self.db, again)))
        CAB.keep(self.db, OWNER, again, because="他家的狗很乖", now=self.now + 2 * DAY)
        self.assertEqual(self.zone("kept"), ["狗好像也不錯"])
        row = CAB.rows(self.db, OWNER, "kept")[0]
        self.assertEqual((row["was"], row["because"]), ("貓比狗好", "他家的狗很乖"))

    def test_dropping_the_new_thought_leaves_the_old_view(self):
        kid = CAB.keep(self.db, OWNER, CAB.think(self.db, OWNER, "貓比狗好", now=self.now), now=self.now)
        again = CAB.think(self.db, OWNER, "狗好像也不錯", item_id=kid, now=self.now + DAY)
        self.assertTrue(CAB.drop(self.db, OWNER, again, because="想想還是貓", now=self.now + 2 * DAY))
        self.assertEqual((self.zone("kept"), self.zone("thinking")), (["貓比狗好"], []))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_cabinet").fetchone()[0], 3)  # 一列都不刪

    def test_same_thought_twice_is_one_row(self):
        self.assertEqual(CAB.think(self.db, OWNER, "想學看星星", now=self.now),
                         CAB.think(self.db, OWNER, "想學看星星", now=self.now + 5))


class NotBlocked(Base):
    """不誤擋：她想什麼、批評自己、講到原則的字眼都照收；只有「不會變的原則」那一項本身不進來。"""

    def test_everything_she_thinks_goes_in(self):
        for text in ("我最近覺得自己講話太衝", "幽默有時候是在躲", "誠實跟傷人中間那條線我還沒想清楚", "我不知道我算不算他的好朋友",
                     "我不認同他說的值班合理"):
            self.assertIsNotNone(CAB.think(self.db, OWNER, text, now=self.now), text)
        self.assertEqual(self.guard(), [])

    def test_the_fixed_principles_are_not_a_thought(self):
        self.assertIsNone(CAB.think(self.db, OWNER, "改成三條", topic=XP.LOCK_TITLE, now=self.now))
        self.assertIsNone(CAB.chapter(self.db, OWNER, XP.LOCK_TITLE, "x", now=self.now))
        self.assertEqual([(e["rule"], e["action"]) for e in self.guard()], [("PERSONA_LOCK", "deny")] * 2)

    def test_standby_mode_writes_nothing_here(self):
        with mock.patch.object(xl_mind, "_is_standby", lambda owner: True):
            self.assertIsNone(CAB.think(self.db, OWNER, "x", now=self.now))
            self.assertEqual(CAB.lines(self.db, OWNER), [])
        self.assertEqual([e["rule"] for e in self.guard()], ["cabinet_standby_skip"])


class Sources(Base):
    """不加權重；來源由程式在背後記，事後查得到。"""

    def test_context_is_noted_for_her(self):
        self.db.execute("CREATE TABLE xl_inbox (id INTEGER PRIMARY KEY, sender TEXT, request_id TEXT, at REAL)")
        self.db.execute("INSERT INTO xl_inbox (sender, request_id, at) VALUES (?, 'r9', ?)", (OWNER, self.now))
        CAB.think(self.db, OWNER, "原來爬山也可以很慢", now=self.now)
        refs = json.loads(self.log()[0][6])
        self.assertIn("req:r9", refs)
        self.assertIn("external:none", refs)
        self.assertNotIn("req:r9", CAB.line(CAB.rows(self.db, OWNER)[0]))  # 她看到的沒有這些

    def test_report_lists_kept_views_that_came_only_from_outside(self):
        self.db.execute("CREATE TABLE social_feed_runs (id INTEGER PRIMARY KEY, at REAL, state TEXT)")
        self.db.execute("INSERT INTO social_feed_runs (at, state) VALUES (?, 'ok')", (self.now - 600,))
        out = CAB.think(self.db, OWNER, "大家都說早起比較好", session="idle", now=self.now)
        CAB.keep(self.db, OWNER, out, session="idle", now=self.now)
        mine = CAB.think(self.db, OWNER, "我還是喜歡半夜", session="chat", refs=["req:r1"], now=self.now)
        CAB.keep(self.db, OWNER, mine, session="chat", refs=["req:r1"], now=self.now)
        text = xl_selfreport.render_md(xl_selfreport.build(self.db, self.now - 7 * DAY, now=self.now))
        outside = [line for line in text.splitlines() if "只來自外面" in line]
        self.assertEqual(len(outside), 1)
        self.assertIn("大家都說早起比較好", outside[0])


class Chapters(Base):
    def test_write_and_rewrite(self):
        first = CAB.chapter(self.db, OWNER, "第一次有自己的櫃子", "他說這格給我放東西那陣子，我才開始留想留的。", now=self.now)
        CAB.chapter(self.db, OWNER, "", "他說這格給我放東西，我就開始留想留的。", item_id=first, now=self.now + DAY)
        rows = CAB.rows(self.db, OWNER, "chapter")
        self.assertEqual([(r["topic"], r["text"]) for r in rows], [("第一次有自己的櫃子", "他說這格給我放東西，我就開始留想留的。")])
        self.assertEqual([r[0] for r in self.log()], ["chapter:new", f"chapter:{first}"])


class WeekAndRollback(Base):
    """一週的變化，報告逐條對得上；退回到週一＝週一的快照。"""

    def test_back_to_monday(self):
        kid = CAB.keep(self.db, OWNER, CAB.think(self.db, OWNER, "貓比狗好", now=self.now - DAY), now=self.now - DAY)
        CAB.chapter(self.db, OWNER, "第一章", "剛認識他", now=self.now - DAY)
        monday = self.now
        SC.daily_snapshot(self.db, monday)
        before = SC.state_shas(SC.state_rows(self.db))[0]["cabinet"]
        CAB.keep(self.db, OWNER, CAB.think(self.db, OWNER, "狗也不錯", item_id=kid, now=monday + DAY), now=monday + 2 * DAY)
        CAB.think(self.db, OWNER, "想學畫畫", now=monday + 3 * DAY)
        sunday = SC.state_shas(SC.state_rows(self.db))[0]["cabinet"]
        self.assertNotEqual(sunday, before)
        report = xl_selfreport.build(self.db, monday, system="cabinet", now=monday + 4 * DAY)
        self.assertEqual(len(report["changes"]), 3)
        xl_selfreport.render_md(report)
        xl_selfrestore.apply(self.db, ("cabinet",), monday, actor="him", reason="", now=monday + 4 * DAY)
        self.assertEqual(SC.state_shas(SC.state_rows(self.db))[0]["cabinet"], before)
        self.assertEqual(self.zone("kept"), ["貓比狗好"])
        xl_selfrestore.apply(self.db, ("cabinet",), monday + 3.5 * DAY, actor="him", reason="", now=monday + 5 * DAY)
        self.assertEqual(SC.state_shas(SC.state_rows(self.db))[0]["cabinet"], sunday)
        self.assertEqual(SC.audit(self.db)["unlogged_by_table"].get("xl_cabinet"), None)

    def test_before_the_table_existed(self):
        SC.snapshot(self.db, "preevo", now=self.now)  # 那時還沒有思想櫃的表
        CAB.think(self.db, OWNER, "x", now=self.now + 10)
        xl_selfrestore.apply(self.db, ("cabinet",), self.now + 1, actor="him", reason="", now=self.now + 20)
        self.assertEqual(CAB.rows(self.db, OWNER), [])


class SheSeesIt(Base):
    def test_in_chat_and_when_she_wakes(self):
        now = time.time()
        CAB.keep(self.db, OWNER, CAB.think(self.db, OWNER, "值班不合理", now=now - 5 * DAY), now=now - 4 * DAY)
        CAB.think(self.db, OWNER, "想試試早起", now=now - 3 * DAY)
        for facts in (xl_idle.chat_facts(self.db, OWNER, now), xl_idle.more_facts(self.db, OWNER, now)):
            for word in ("我在想的事", "想試試早起（想了 3 天", "我自己的看法", "值班不合理"):
                self.assertIn(word, facts)

    def test_changes_read_like_her(self):
        CAB.think(self.db, OWNER, "想試試早起", now=self.now)
        line = next(x for x in xl_idle._change_lines(self.db, 3, owner=OWNER) if "早起" in x)  # noqa: SLF001
        self.assertNotIn("{", line)
        self.assertIn("思想櫃", line)


class Tool(Base):
    def call(self, role="chat", **args):
        reply = mylog_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "my_views", "arguments": args}}, str(self.path), role)
        return reply["result"]["content"][0]["text"], bool(reply["result"].get("isError"))

    def test_whole_life_of_a_thought(self):
        self.assertIn("還沒有", self.call()[0])
        text, err = self.call("idle", action="think", text="想試試早起", about="作息")
        self.assertFalse(err, text)
        vid = CAB.rows(self.db, OWNER, "thinking")[0]["id"]
        text, err = self.call(action="keep", id=vid, because="他也想早起")
        self.assertFalse(err, text)
        self.assertIn("後來因為他也想早起", self.call()[0])
        self.assertFalse(self.call(action="chapter", about="新的開始", text="我開始早起了")[1])
        self.assertIn("新的開始", self.call()[0])
        self.assertTrue(self.call(action="drop", id=999)[1])
        self.assertTrue(self.call(action="keep")[1])
        self.assertEqual([r[2] for r in self.log()], ["idle", "chat", "chat"])

    def test_works_while_persona_writing_is_closed(self):
        self.assertEqual(XP.setting(self.db, OWNER, "persona_self_write"), "off")
        self.assertFalse(self.call(action="think", text="隨便想想")[1])


if __name__ == "__main__":
    unittest.main()

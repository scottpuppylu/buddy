"""「我們」區和「他」區（xl_bond）、擔心（xl_mind kind=worry）。

暫存 DB＋固定時鐘，不碰線上資料；不打 API。
"""
import asyncio
import datetime
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import guard_events  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_bond  # noqa: E402
import xl_want  # noqa: E402
import xl_links  # noqa: E402
import xl_mind  # noqa: E402
import xl_selfchange as SC  # noqa: E402
import xl_selfrestore  # noqa: E402
import xl_sqlite  # noqa: E402
import xl_work  # noqa: E402

OWNER = "U_owner"
BASE = datetime.datetime(2026, 12, 14, 0, 0).timestamp()
DAY = 86400.0
STANDBY = set()


def fake_standby(owner):
    return owner in STANDBY


class Base(unittest.TestCase):
    def setUp(self):
        STANDBY.clear()
        self.tmp = Path(tempfile.mkdtemp(prefix="xl_bond_"))
        self.path = self.tmp / "line.sqlite3"
        self.db = xl_sqlite.connect(str(self.path))
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        self.db.commit()
        p = mock.patch.object(xl_mind, "_is_standby", fake_standby)
        p.start()
        self.addCleanup(p.stop)
        self.events = []
        real_note = guard_events.note

        def spy(rule, kind, action="log", where="", count=1, now=None):
            self.events.append((rule, kind, action, where))
            return real_note(rule, kind, action, where, count, now)

        p2 = mock.patch.object(guard_events, "note", spy)
        p2.start()
        self.addCleanup(p2.stop)
        env = mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": "off"})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ledger(self, system=None):
        SC.init(self.db)
        self.db.commit()
        sql = "SELECT system, item, actor, session, before, after, trigger_refs FROM self_change_log"
        rows = self.db.execute(sql + (" WHERE system=?" if system else "") + " ORDER BY id",
                               (system,) if system else ()).fetchall()
        return rows


class Write(Base):
    def test_add_us_and_him_kept_apart_with_mutual_flag_and_refs(self):
        a = xl_bond.add(self.db, OWNER, "us", "12/10 他說考完要一起看那部片", mutual=True, kind="約定",
                        refs=["req:r1"], now=BASE)
        b = xl_bond.add(self.db, OWNER, "us", "我覺得他最近比較常找我", mutual=False, refs=["req:r2"], now=BASE + 60)
        c = xl_bond.add(self.db, OWNER, "him", "他週三晚上要上課", mutual=True, refs=["req:r3", "mind:4"],
                        now=BASE + 120)
        self.assertTrue(a and b and c)
        rows = {r["id"]: r for r in xl_bond.rows(self.db, OWNER)}
        self.assertEqual((rows[a]["zone"], rows[a]["mutual"], rows[a]["kind"]), ("us", 1, "約定"))
        self.assertEqual((rows[b]["zone"], rows[b]["mutual"]), ("us", 0))
        self.assertEqual(rows[c]["zone"], "him")
        self.assertEqual(rows[c]["source_refs"], ["mind:4", "req:r3"])  # 程式記、排序後存
        # 每一筆一列帳，system 就是區名，before 空、after 有內容
        self.assertEqual([r[0] for r in self.ledger()], ["us", "us", "him"])
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)

    def test_kind_is_free_text_and_text_is_not_reformatted(self):
        text = "  他說「下次換你請」哈哈哈～～ 我們的梗 \n第二行  "
        bid = xl_bond.add(self.db, OWNER, "us", text, kind="隨便我自己取的分類名稱", now=BASE)
        row = xl_bond.get(self.db, bid)
        self.assertEqual(row["kind"], "隨便我自己取的分類名稱")
        self.assertEqual(row["text"], text.strip())  # 只去頭尾空白，不改她的字

    def test_fix_marks_old_invalid_and_adds_new_both_queryable(self):
        old = xl_bond.add(self.db, OWNER, "him", "我以為他週三晚上有空", refs=["req:r1"], now=BASE)
        new = xl_bond.fix(self.db, OWNER, old, "他週三晚上上課（他糾正我的）", mutual=True, refs=["req:r9"],
                          now=BASE + DAY)
        self.assertNotEqual(old, new)
        o, n = xl_bond.get(self.db, old), xl_bond.get(self.db, new)
        self.assertEqual(o["invalid_at"], BASE + DAY)
        self.assertEqual(o["superseded_by"], new)
        self.assertEqual(o["text"], "我以為他週三晚上有空")  # 舊列原文不覆寫
        self.assertIsNone(n["invalid_at"])
        self.assertEqual(n["source_refs"], ["req:r1", "req:r9"])
        self.assertEqual(n["mutual"], 1)
        self.assertEqual([r["id"] for r in xl_bond.rows(self.db, OWNER)], [new])
        self.assertEqual({r["id"] for r in xl_bond.rows(self.db, OWNER, include_invalid=True)}, {old, new})
        # 改正舊的那筆（已被改過）會接到最新那筆
        newer = xl_bond.fix(self.db, OWNER, old, "他週三、週五晚上都上課", now=BASE + 2 * DAY)
        self.assertEqual(xl_bond.get(self.db, new)["superseded_by"], newer)
        log = self.ledger("him")
        self.assertEqual(len(log), 3)
        self.assertEqual(json.loads(log[1][5])["op"], "fix")
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)

    def test_fix_can_move_zone_and_retract_keeps_row(self):
        old = xl_bond.add(self.db, OWNER, "him", "他說要一起去夜市", now=BASE)
        new = xl_bond.fix(self.db, OWNER, old, zone="us", now=BASE + 10)
        self.assertEqual(xl_bond.get(self.db, new)["zone"], "us")
        self.assertEqual(xl_bond.get(self.db, new)["text"], "他說要一起去夜市")
        self.assertEqual([r[0] for r in self.ledger()], ["him", "him", "us"])  # 離開「他」區、進「我們」區各一列
        self.assertTrue(xl_bond.retract(self.db, OWNER, new, now=BASE + 20))
        self.assertEqual(xl_bond.rows(self.db, OWNER), [])
        self.assertIsNotNone(xl_bond.get(self.db, new))  # 不硬刪
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_bond").fetchone()[0], 2)
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)

    def test_same_note_twice_returns_existing(self):
        a = xl_bond.add(self.db, OWNER, "us", "我們的暗號是「地瓜球」", now=BASE)
        b = xl_bond.add(self.db, OWNER, "us", "我們的暗號是「地瓜球」", now=BASE + 5)
        self.assertEqual(a, b)
        c = xl_bond.add(self.db, OWNER, "us", "我們的暗號是「地瓜球」", mutual=True, now=BASE + 6)
        self.assertNotEqual(a, c)  # 從單方面變成兩人確認過，是另一筆事實

    def test_add_from_extract_item_fields(self):
        bid = xl_bond.add_from_extract(self.db, OWNER, {"zone": "him", "text": "他最近在迷書法", "mutual": True,
                                                        "kind": "他在迷的"}, ["req:x1"], now=BASE)
        row = xl_bond.get(self.db, bid)
        self.assertEqual((row["zone"], row["text"], row["mutual"], row["kind"], row["src"]),
                         ("him", "他最近在迷書法", 1, "他在迷的", "extract"))
        self.assertEqual(row["source_refs"], ["req:x1"])
        # 別名：「我們」「他」、what 欄、fix_of 改正
        b2 = xl_bond.add_from_extract(self.db, OWNER, {"zone": "我們", "what": "說好週末打電動"}, [], now=BASE + 1)
        self.assertEqual(xl_bond.get(self.db, b2)["zone"], "us")
        b3 = xl_bond.add_from_extract(self.db, OWNER, {"zone": "他", "text": "他最近改迷釣魚", "fix_of": bid},
                                      ["req:x2"], now=BASE + 2)
        self.assertEqual(xl_bond.get(self.db, bid)["superseded_by"], b3)
        self.assertIsNone(xl_bond.add_from_extract(self.db, OWNER, {"zone": "her", "text": "x"}, [], now=BASE))
        self.assertIsNone(xl_bond.add_from_extract(self.db, OWNER, "not a dict", [], now=BASE))
        actors = {r[2] for r in self.ledger()}
        self.assertEqual(actors, {"program"})

    def test_current_refs_reads_in_progress_turn(self):
        self.db.execute("CREATE TABLE xl_inbox (request_id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
                        "target TEXT NOT NULL, sender TEXT NOT NULL, author TEXT NOT NULL, at REAL NOT NULL)")
        self.db.execute("INSERT INTO xl_inbox VALUES ('xlh-1', 'line', 't', ?, 'him', ?)", (OWNER, BASE))
        self.db.execute("INSERT INTO xl_inbox VALUES ('xlh-0', 'line', 't', 'U_other', 'x', ?)", (BASE + 5,))
        self.db.commit()
        self.assertEqual(xl_bond.current_refs(self.db, OWNER), ["req:xlh-1"])
        self.db.execute("DELETE FROM xl_inbox WHERE sender=?", (OWNER,))
        self.db.commit()
        self.assertEqual(xl_bond.current_refs(self.db, OWNER), ["req:xlh-0"])  # 只有別的通道在跑：記那一輪
        self.db.execute("DELETE FROM xl_inbox")
        self.db.commit()
        self.assertEqual(xl_bond.current_refs(self.db, OWNER), [])


class Scene(Base):
    def test_scene_block_zones_mutual_and_days_quiet(self):
        xl_bond.add(self.db, OWNER, "us", "說好考完一起看那部片", mutual=True, now=BASE)
        xl_bond.add(self.db, OWNER, "us", "我覺得他最近比較常找我", now=BASE + 3 * DAY)
        old = xl_bond.add(self.db, OWNER, "him", "我以為他週三晚上有空", now=BASE)
        xl_bond.fix(self.db, OWNER, old, "他週三晚上上課", mutual=True, now=BASE + DAY)
        text = xl_bond.scene_block(self.db, OWNER, now=BASE + 3 * DAY + 3600)
        self.assertIn("【我們】", text)
        self.assertIn("【他】", text)
        self.assertLess(text.index("【我們】"), text.index("【他】"))
        self.assertIn("說好考完一起看那部片", text)
        self.assertIn("兩人確認過", text)
        self.assertIn("我單方面", text)
        self.assertIn("3 天沒動靜", text)
        self.assertIn("2 天沒動靜", text)
        self.assertIn("今天", text)
        self.assertIn("我以為他週三晚上有空", text)  # 被糾正過：舊的說法也讓她看到
        self.assertNotIn("・#%d " % old, text)  # 但舊那筆不是一條獨立的現況
        self.assertEqual(xl_bond.scene_block(self.db, "U_nobody", now=BASE), "")

    def test_scene_limit_says_how_many_more(self):
        for i in range(5):
            xl_bond.add(self.db, OWNER, "him", f"他的事{i}", now=BASE + i)
        text = xl_bond.scene_block(self.db, OWNER, now=BASE + DAY, limit=2)
        self.assertIn("他的事4", text)
        self.assertNotIn("他的事0", text)
        self.assertIn("還有 3 筆", text)  # 不藏：講還有幾筆、怎麼查


class Ledger(Base):
    def test_state_rows_follow_spec_542(self):
        decomposed = unicodedata.normalize("NFD", "café 約定")
        xl_bond.add(self.db, OWNER, "us", decomposed, refs=["req:b", "req:a"], now=BASE)
        xl_bond.add(self.db, OWNER, "him", "他週三上課", mutual=True, kind="作息", now=BASE + 1)
        xl_bond.add(self.db, OWNER, "us", "A 開頭的", now=BASE + 2)
        state = SC.state_rows(self.db)
        self.assertEqual(state["us"], [{"zone": "us", "text": "A 開頭的", "source_refs": []},
                                       {"zone": "us", "text": unicodedata.normalize("NFC", "café 約定"),
                                        "source_refs": ["req:a", "req:b"]}])
        self.assertEqual(state["him"], [{"zone": "him", "text": "他週三上課", "source_refs": []}])
        # 沒有 id、時間欄；kind／mutual 不在匯出的欄位裡
        for rows in (state["us"], state["him"]):
            for row in rows:
                self.assertEqual(set(row), {"zone", "text", "source_refs"})
        self.assertIn("xl_bond", SC.WATCH)

    def test_restore_brings_back_monday_and_sha_equals_snapshot(self):
        keep = xl_bond.add(self.db, OWNER, "us", "週一前的約定", mutual=True, kind="約定", refs=["req:m"], now=BASE - DAY)
        him = xl_bond.add(self.db, OWNER, "him", "他喜歡貓", now=BASE - DAY)
        mon = SC.snapshot(self.db, "daily", now=BASE)
        mon_shas = json.loads(self.db.execute("SELECT shas FROM self_change_snapshots WHERE id=?",
                                              (mon,)).fetchone()[0])
        # 週一之後：改正、新增、收回
        xl_bond.fix(self.db, OWNER, him, "他喜歡狗", now=BASE + DAY)
        xl_bond.add(self.db, OWNER, "us", "週二新的梗", now=BASE + 2 * DAY)
        xl_bond.retract(self.db, OWNER, keep, now=BASE + 3 * DAY)
        self.assertNotEqual(SC.state_shas(SC.state_rows(self.db))[0]["us"], mon_shas["us"])
        result = xl_selfrestore.apply(self.db, ("us", "him"), BASE + 1, actor="him", reason="你要退回",
                                      now=BASE + 5 * DAY)
        self.assertEqual(result["after_shas"]["us"], mon_shas["us"])
        self.assertEqual(result["after_shas"]["him"], mon_shas["him"])
        texts = sorted(r["text"] for r in xl_bond.rows(self.db, OWNER))
        self.assertEqual(texts, ["他喜歡貓", "週一前的約定"])
        back = [r for r in xl_bond.rows(self.db, OWNER) if r["text"] == "週一前的約定"][0]
        self.assertEqual((back["mutual"], back["kind"], back["src"]), (1, "約定", "restore"))  # 從舊列找回
        # 舊列一筆都沒少；退回列有 rollback_of
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_bond").fetchone()[0], 6)
        rolled = self.db.execute("SELECT system, actor, rollback_of FROM self_change_log WHERE item='restore'").fetchall()
        self.assertEqual({r[0] for r in rolled}, {"us", "him"})
        for _s, actor, ids in rolled:
            self.assertEqual(actor, "him")
            self.assertTrue(json.loads(ids))
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)

    def test_replay_after_snapshot_reaches_exact_state(self):
        mon = SC.snapshot(self.db, "daily", now=BASE)
        self.assertTrue(mon)
        a = xl_bond.add(self.db, OWNER, "us", "週一之後第一件", now=BASE + 100)
        xl_bond.fix(self.db, OWNER, a, "週一之後第一件（改過）", now=BASE + 200)
        b = xl_bond.add(self.db, OWNER, "him", "他的一件事", now=BASE + 300)
        xl_bond.fix(self.db, OWNER, b, zone="us", now=BASE + 400)
        target_shas = SC.state_shas(SC.state_rows(self.db))[0]
        xl_bond.add(self.db, OWNER, "us", "之後才加的", now=BASE + DAY)
        plan = xl_selfrestore.plan(self.db, ("us", "him"), BASE + 500)
        self.assertEqual(SC.system_sha("us", plan["target"]["us"]), target_shas["us"])
        self.assertEqual(SC.system_sha("him", plan["target"]["him"]), target_shas["him"])
        result = xl_selfrestore.apply(self.db, ("us", "him"), BASE + 500, actor="admin", reason="測試",
                                      now=BASE + 2 * DAY)
        self.assertEqual(result["after_shas"]["us"], target_shas["us"])
        self.assertEqual(result["after_shas"]["him"], target_shas["him"])

    def test_direct_write_is_unlogged_alert(self):
        xl_bond.add(self.db, OWNER, "us", "a", now=BASE)
        with self.db:
            self.db.execute("UPDATE xl_bond SET text='被繞過的改動'")
        self.assertEqual(SC.audit(self.db, 0)["unlogged_by_table"], {"xl_bond": 1})


class Tools(Base):
    def says(self, *lines):
        """他這一輪說的（xl_host 在這一輪開始時留的原文）。"""
        xl_want.speaking(self.db, "xlh-1", "\n".join(lines))

    def call(self, name, args):
        msg = {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        with mock.patch.object(mylog_mcp.time, "time", return_value=BASE):
            return mylog_mcp.handle(msg, str(self.path))["result"]

    def text(self, res):
        return res["content"][0]["text"]

    def test_tools_listed_and_are_memory_tools(self):
        names = [t["name"] for t in mylog_mcp.handle({"id": 1, "method": "tools/list"}, str(self.path))["result"]["tools"]]
        for name in ("bond_note", "bond_fix", "bond_list"):
            self.assertIn(name, names)
            self.assertTrue(xl_work.is_memory_tool(f"mcp__mylog__{name}"))
        note = [t for t in mylog_mcp.TOOLS if t["name"] == "bond_note"][0]
        self.assertEqual(note["inputSchema"]["properties"]["zone"]["enum"], ["us", "him"])
        self.assertNotIn("enum", note["inputSchema"]["properties"]["kind"])  # kind 自由寫

    def test_bond_note_records_turn_ref_automatically(self):
        self.db.execute("CREATE TABLE xl_inbox (request_id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
                        "target TEXT NOT NULL, sender TEXT NOT NULL, author TEXT NOT NULL, at REAL NOT NULL)")
        self.db.execute("INSERT INTO xl_inbox VALUES ('xlh-77', 'line', 't', ?, 'him', ?)", (OWNER, BASE))
        self.db.commit()
        res = self.call("bond_note", {"zone": "us", "text": "他說考完要一起看那部片", "mutual": True})
        self.assertFalse(res["isError"], res)
        row = xl_bond.rows(self.db, OWNER)[0]
        self.assertEqual(row["source_refs"], ["req:xlh-77"])
        self.assertEqual((row["mutual"], row["src"]), (1, "tool"))
        self.assertIn(f"#{row['id']}", self.text(res))
        actor = self.db.execute("SELECT actor FROM self_change_log WHERE system='us'").fetchone()[0]
        self.assertEqual(actor, "her")

    def test_his_things_say_whose_they_are(self):
        # 例：「養了貓、上週在值班」沒寫是誰，她就講成自己的事
        self.says("我養了一隻貓叫小花", "週三要上課", "我很怕冷")
        for text, said in (("養了一隻貓叫小花", "養了一隻貓叫小花"), ("他週三上課", "週三要上課"), ("我以為他怕冷", "我很怕冷")):
            self.call("bond_note", {"zone": "him", "text": text, "he_said": said})
        self.call("bond_note", {"zone": "us", "text": "小花的外號叫抱枕"})
        listing = self.text(self.call("bond_list", {}))
        self.assertIn(" 他：養了一隻貓叫小花", listing)
        for asis in (" 他週三上課", " 我以為他怕冷", " 小花的外號叫抱枕"):  # 已經寫清楚的、兩個人的，照原樣
            self.assertIn(asis, listing)

    def test_bond_fix_and_list(self):
        self.says("週三有空啊", "啊不對，週三上課")
        self.call("bond_note", {"zone": "him", "text": "我以為他週三有空", "he_said": "週三有空"})
        old = xl_bond.rows(self.db, OWNER)[0]["id"]
        res = self.call("bond_fix", {"id": old, "text": "他週三上課", "mutual": True, "he_said": "週三上課"})
        self.assertFalse(res["isError"], res)
        listing = self.text(self.call("bond_list", {"zone": "him"}))
        self.assertTrue(listing.startswith("我記得的：\n- 20"), listing)  # 先講事情，區和編號放後面
        self.assertIn("他週三上課", listing)
        self.assertNotIn("我以為他週三有空", listing)
        self.assertNotIn("#", listing)  # 編號只在最後寫給 bond_fix 用，不排在事情前面
        self.assertIn(f"，要改用 id={xl_bond.rows(self.db, OWNER)[0]['id']}）", listing)
        self.assertIn("我們聊過的原話在 my_log", self.text(self.call("bond_list", {"query": "鴿子"})))
        listing = self.text(self.call("bond_list", {"zone": "him", "old": True}))
        self.assertIn("我以為他週三有空", listing)
        res = self.call("bond_fix", {"id": xl_bond.rows(self.db, OWNER)[0]["id"], "drop": True})
        self.assertFalse(res["isError"], res)
        self.assertEqual(xl_bond.rows(self.db, OWNER), [])
        self.assertTrue(self.call("bond_fix", {"id": 999, "text": "x"})["isError"])

    def test_day_and_yearly_are_what_she_fills(self):
        """日子由她填；看不懂的日子會告訴她，不猜、也不默默丟。"""
        self.call("bond_note", {"zone": "us", "text": "我們第一次聊天那天", "day": "03/15", "yearly": True})
        row = xl_bond.rows(self.db, OWNER)[0]
        self.assertEqual((row["day"][5:], row["yearly"]), ("03-15", 1))
        self.assertIn("每年 3/15", str(self.call("bond_list", {})))
        self.call("bond_fix", {"id": row["id"], "day": "03/16"})
        row = xl_bond.rows(self.db, OWNER)[0]
        self.assertEqual((row["text"], row["day"][5:], row["yearly"]), ("我們第一次聊天那天", "03-16", 1))
        self.assertIn("日子看不懂", str(self.call("bond_note", {"zone": "us", "text": "改天去看海", "day": "改天"})))


class Worry(Base):
    def test_worry_kind_label_and_tool_enum(self):
        self.assertIn("worry", xl_mind.KINDS)
        self.assertEqual(xl_mind.KIND_LABELS["worry"], "擔心")
        note = [t for t in mylog_mcp.TOOLS if t["name"] == "mind_note"][0]
        self.assertIn("worry", note["inputSchema"]["properties"]["kind"]["enum"])
        mid = xl_mind.add(self.db, OWNER, "worry", "reach", "他這週一直熬夜", why="他說報告趕不完", now=BASE)
        self.assertTrue(mid)
        with mock.patch.object(xl_mind, "setting", lambda db, sender, name: xl_mind.SETTINGS[name][2]):
            block = xl_mind.scene_block(self.db, OWNER, now=BASE + 60)
        self.assertIn("[擔心・", block)
        self.assertIn("他這週一直熬夜", block)


class Links(Base):
    """睡一覺想通。假 ask，不打 API。"""

    def seed(self):
        self.m = xl_mind.add(self.db, OWNER, "worry", "reach", "他這週一直熬夜", now=BASE - DAY)
        self.b = xl_bond.add(self.db, OWNER, "us", "說好考完一起看那部片", mutual=True, now=BASE - 2 * DAY)
        self.db.execute("CREATE TABLE diary (day TEXT PRIMARY KEY, text TEXT NOT NULL, ts INTEGER NOT NULL)")
        self.db.execute("INSERT INTO diary VALUES ('2026-12-13', '他說期末報告很多', 0)")
        self.db.execute("INSERT INTO diary VALUES ('2026-11-01', '很久以前的日記', 0)")
        self.db.commit()

    def night(self, reply, owner=OWNER):
        """她睡前寫的話存進去。"""
        known = {ref for ref, _text in xl_links.gather(self.db, owner, now=BASE)}
        return xl_links.save(self.db, owner, xl_links.parse(reply, known), now=BASE)

    def test_json_links_with_refs_saved_and_ledgered(self):
        self.seed()
        reply = json.dumps({"links": [{"a": f"mind:{self.m}", "b": "diary:2026-12-13", "why": "熬夜是因為報告"},
                                      {"a": f"bond:{self.b}", "b": "diary:2026-12-13", "why": "考完才能看片"},
                                      {"a": f"bond:{self.b}", "b": f"mind:{self.m}", "why": "第三條也可以"}]},
                           ensure_ascii=False)
        out = self.night(reply)
        self.assertEqual(out, 3)  # 不限條數
        refs = [ref for ref, _text in xl_links.gather(self.db, OWNER, now=BASE)]
        self.assertIn(f"mind:{self.m}", refs)
        self.assertIn(f"bond:{self.b}", refs)
        self.assertIn("diary:2026-12-13", refs)
        self.assertNotIn("diary:2026-11-01", refs)  # 只看最近的
        got = xl_links.recent(self.db, OWNER, 10)
        self.assertEqual(len(got), 3)
        self.assertEqual({(r["a_ref"], r["b_ref"]) for r in got},
                         {(f"mind:{self.m}", "diary:2026-12-13"), (f"bond:{self.b}", "diary:2026-12-13"),
                          (f"bond:{self.b}", f"mind:{self.m}")})
        log = self.ledger("links")
        self.assertEqual(len(log), 1)
        self.assertEqual((log[0][2], log[0][3]), ("her", "idle"))
        self.assertEqual(SC.audit(self.db, 0)["unlogged"], 0)

    def test_free_text_without_ids_keeps_her_words(self):
        self.seed()
        reply = "今天想到，他熬夜跟我們約好要看的那部片好像有關，考完就可以一起看了。"
        out = self.night(reply)
        self.assertEqual(out, 1)
        got = xl_links.recent(self.db, OWNER, 10)[0]
        self.assertEqual((got["a_ref"], got["b_ref"], got["why"]), ("", "", reply))

    def test_free_text_lines_with_two_ids_become_links(self):
        self.seed()
        reply = f"mind:{self.m} 跟 diary:2026-12-13 是同一件事\n還有 bond:{self.b} 也是 mind:{self.m} 的原因"
        self.night(reply)
        pairs = {(r["a_ref"], r["b_ref"]) for r in xl_links.recent(self.db, OWNER, 10)}
        self.assertEqual(pairs, {(f"mind:{self.m}", "diary:2026-12-13"), (f"bond:{self.b}", f"mind:{self.m}")})

    def test_unknown_ids_keep_why_without_refs(self):
        self.seed()
        self.night(json.dumps({"links": [{"a": "mind:999", "b": "diary:2026-12-13", "why": "我記錯編號了"}]},
                              ensure_ascii=False))
        got = xl_links.recent(self.db, OWNER, 10)[0]
        self.assertEqual((got["a_ref"], got["b_ref"], got["why"]), ("", "", "我記錯編號了"))

    def test_links_restore_and_replay(self):
        self.seed()
        mon = SC.snapshot(self.db, "daily", now=BASE - 10)
        mon_sha = json.loads(self.db.execute("SELECT shas FROM self_change_snapshots WHERE id=?",
                                             (mon,)).fetchone()[0])["links"]
        self.night("第一晚的想法")
        mid_sha = SC.state_shas(SC.state_rows(self.db))[0]["links"]
        plan = xl_selfrestore.plan(self.db, ("links",), BASE + 10)
        self.assertEqual(SC.system_sha("links", plan["target"]["links"]), mid_sha)
        result = xl_selfrestore.apply(self.db, ("links",), BASE - 5, actor="him", reason="測試", now=BASE + DAY)
        self.assertEqual(result["after_shas"]["links"], mon_sha)
        self.assertEqual(xl_links.recent(self.db, OWNER, 10), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_links").fetchone()[0], 1)  # 舊列沒刪

    def test_no_model_writes_it_for_her(self):
        for name in ("nightly", "nightly_step", "cheap_ask", "SYSTEM"):
            self.assertFalse(hasattr(xl_links, name), name)
        self.assertNotIn("xl_links", (BRIDGE / "line_nightly.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

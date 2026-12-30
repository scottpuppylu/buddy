"""新心情模型（事件＋她的判斷＋處理方式＋收尾狀態）。不連模型、不花 API。

查的是：
- 程式只給事實（幾天沒動靜、這週她主動提過幾次），收尾永遠不由程式改（硬擋＋紀錄＋近邊界反例）；
- 回音室：帶進她脈絡的事實不含她上一次的判斷；之後發生的事變了，給她的事實跟著變；
- 搬舊資料：只在暫存複本上跑、前後筆數、重跑不重複、舊表不動；
- 新設定：幾天沒動靜 3/7/14、一週提起觀察線 2/3、「等我看完」上限 15 分鐘，進說明表和設定頁；
- 改變帳：她的每個改動都有帳（program 寫心情的帳＝0、沒附理由＝0），可以照帳退回。
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import line_inner  # noqa: E402
import line_mood as M  # noqa: E402
import mylog_mcp  # noqa: E402
import settings_doc  # noqa: E402
import xl_idle  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_selfchange as SC  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400.0
OWNER = "U_owner"


def fresh():
    db = sqlite3.connect(":memory:")  # 一般連線（沒設 row_factory），跟真服務一樣
    line_inner.init(db)
    M.init(db)
    SC.init(db)
    SC.attach(db)
    return db


class EventModel(unittest.TestCase):
    def setUp(self):
        self.db = fresh()

    def test_no_labels_values_or_reset_in_schema(self):
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(mood_events)")}
        for gone in ("label", "valence", "arousal", "v", "a", "intensity", "level", "decay", "reset_at"):
            self.assertNotIn(gone, cols)
        self.assertTrue({"what", "view", "handling", "closure"} <= cols)
        for name in ("record", "current", "note", "describe", "epoch", "note_and_group", "switch"):
            self.assertFalse(hasattr(M, name), name)  # 舊模型的入口都不在了

    def test_several_mixed_events_at_once(self):
        a = M.open_event(self.db, OWNER, "他誇我今天的照片", view="有點得意", handling="下次再拍給他看", now=NOW)
        b = M.open_event(self.db, OWNER, "他晚上沒回訊息", view="有點在意", size="中", now=NOW + 60)
        self.assertEqual({e["id"] for e in M.events(self.db, OWNER)}, {a, b})
        self.assertTrue(M.judge(self.db, OWNER, b, view="大概在忙", handling="明天問他", now=NOW + 120))
        self.assertEqual(M.get(self.db, OWNER, b)["handling"], "明天問他")
        self.assertTrue(M.add_after(self.db, OWNER, b, "他說昨天在值班", now=NOW + 3600))
        self.assertEqual(M.get(self.db, OWNER, b)["closure"], "還在意")  # 之後的事只是事實，收尾不動
        self.assertTrue(M.set_closure(self.db, OWNER, b, "講開了", reason="他解釋了", now=NOW + 3700))
        self.assertEqual([e["id"] for e in M.events(self.db, OWNER)], [a])
        self.assertEqual(len(M.events(self.db, OWNER, include_closed=True)), 2)  # 收尾了查得到，不刪
        self.assertFalse(M.judge(self.db, "U_other", a, view="x"))  # 別人的事件動不到

    def test_context_refs_recorded_on_closure(self):
        a = M.open_event(self.db, OWNER, "他放我鴿子", now=NOW)
        b = M.open_event(self.db, OWNER, "他說要早點回來", now=NOW + 10)
        M.set_closure(self.db, OWNER, a, "放下了", now=NOW + 20)
        row = [h for h in M.history(self.db, OWNER, a) if h["kind"] == "closure"][0]
        self.assertEqual(set(row["context_refs"]), {a, b})  # 她改收尾時還沒收尾的事，自動記下（她不用標）
        refs = json.loads(self.db.execute("SELECT trigger_refs FROM self_change_log WHERE item=?",
                                          (f"closure:{a}",)).fetchone()[0])
        self.assertIn(f"mood_event:{b}", refs)


class ClosureActorBlock(unittest.TestCase):
    """硬擋目的：程式永遠不改收尾。只擋不是她、也不是使用者的收尾改動。"""

    def setUp(self):
        self.db = fresh()
        self.eid = M.open_event(self.db, OWNER, "他忘了我們說好的事", now=NOW)

    def test_program_cannot_close_and_block_is_logged(self):
        with self.assertLogs("line_mood", "WARNING") as logs:
            with self.assertRaises(PermissionError):
                M.set_closure(self.db, OWNER, self.eid, "淡掉了", actor="program", now=NOW + 99 * DAY)
        self.assertIn("rule=closure_actor kind=program", logs.output[0])
        self.assertEqual(M.get(self.db, OWNER, self.eid)["closure"], "還在意")
        with self.assertRaises(PermissionError):
            M.open_event(self.db, OWNER, "程式想直接開成放下了", closure="放下了", actor="program")
        with self.assertRaises(PermissionError):
            M.migrate_legacy(self.db, OWNER, actor="program")

    def test_near_boundary_not_blocked(self):
        # 1. 她自己改收尾（最常見）
        self.assertTrue(M.set_closure(self.db, OWNER, self.eid, "還有點介意但不提了", actor="her", now=NOW + 1))
        # 2.
        self.assertTrue(M.set_closure(self.db, OWNER, self.eid, "還在意", actor="him", now=NOW + 2))
        self.assertTrue(M.set_closure(self.db, OWNER, self.eid, "放下了", actor="admin", now=NOW + 3))
        # 3. 她開事件時就直接寫收尾（例如「講開了」的小事）
        other = M.open_event(self.db, OWNER, "他道歉說忘了回", closure="他道歉了", actor="her", now=NOW + 4)
        self.assertEqual(M.get(self.db, OWNER, other)["closure"], "他道歉了")
        # 4. 程式記「她提起」「之後發生的事」不是收尾改動，不擋（只是事實）
        live = M.open_event(self.db, OWNER, "他說週末要帶我去看海", now=NOW + 5)
        self.assertEqual(M.note_turn(self.db, OWNER, "嗯", "對了週末看海的事你還記得嗎", now=NOW + 6), [live])
        self.assertTrue(M.add_after(self.db, OWNER, live, "他說週末下雨改期", actor="program", now=NOW + 7))
        self.assertEqual(M.get(self.db, OWNER, live)["closure"], "還在意")

    def test_bad_closure_word_is_a_value_error_not_a_block(self):
        with self.assertRaises(ValueError):
            M.set_closure(self.db, OWNER, self.eid, "算了", actor="her")


class Facts(unittest.TestCase):
    def setUp(self):
        self.db = fresh()

    def lines(self, eid, now):
        return M.facts(self.db, OWNER, M.get(self.db, OWNER, eid), now)[1]

    def test_quiet_days_line_follows_size_and_setting(self):
        small = M.open_event(self.db, OWNER, "他說我很吵", now=NOW)
        mid = M.open_event(self.db, OWNER, "他說要搬去別的城市", size="中", now=NOW)
        self.assertFalse(any("沒動靜" in x for x in self.lines(small, NOW + 2 * DAY)))
        self.assertIn("這件事已經 3 天沒動靜了", self.lines(small, NOW + 3 * DAY))
        self.assertFalse(any("沒動靜" in x for x in self.lines(mid, NOW + 4 * DAY)))  # 中事 7 天
        self.assertIn("這件事已經 7 天沒動靜了", self.lines(mid, NOW + 7 * DAY))
        M.add_after(self.db, OWNER, small, "他說那是開玩笑", now=NOW + 3 * DAY)  # 新的事＝有動靜
        self.assertFalse(any("沒動靜" in x for x in self.lines(small, NOW + 4 * DAY)))
        self.assertIn("3,7,14", M.SETTINGS["mood_quiet_days"][2])
        xl_life.set_any(self.db, OWNER, "mood_quiet_days", "2,5,10")
        self.assertIn("這件事已經 5 天沒動靜了", self.lines(mid, NOW + 5 * DAY))  # 中事改成 5 天
        self.assertFalse(any("沒動靜" in x for x in self.lines(mid, NOW + 4 * DAY)))

    def test_week_mentions_count_hers_only(self):
        eid = M.open_event(self.db, OWNER, "他說要帶我去看海", now=NOW)
        M.note_turn(self.db, OWNER, "今天好熱", "我還在想去看海那件事", now=NOW + 60)
        M.note_turn(self.db, OWNER, "我們去看海好不好", "好啊看海！", now=NOW + 120)  # 他先提的不算
        M.note_turn(self.db, OWNER, "晚安", "晚安，夢到去看海", now=NOW + 180)
        M.note_turn(self.db, OWNER, "嗯", "今天的晚餐很好吃", now=NOW + 240)  # 沒提到
        self.assertEqual(M.mentions_this_week(self.db, eid, NOW + 300), 2)
        self.assertIn("這週我主動提過這件事 2 次", self.lines(eid, NOW + 300))
        self.assertEqual(M.mentions_this_week(self.db, eid, NOW + 8 * DAY), 0)  # 一週前的不算這週
        self.assertEqual(M.get(self.db, OWNER, eid)["closure"], "還在意")  # 提幾次都不動收尾
        self.assertEqual(M.watch_report(self.db, OWNER, NOW + 300), [])  # 小事觀察線 2：沒超過
        M.note_turn(self.db, OWNER, "嗯", "好想去看海喔", now=NOW + 360)
        self.assertEqual(M.watch_report(self.db, OWNER, NOW + 400), [(eid, "這週她主動提了 3 次")])
        self.assertNotIn("週報", M.inject(self.db, OWNER, NOW + 400, where="start"))  # 觀察線不進她的脈絡

    def test_budget_folds_oldest_first_and_never_drops_rows(self):
        for i in range(30):
            eid = M.open_event(self.db, OWNER, f"第{i}件：他說的某件小事情" + "很長" * 10, now=NOW + i)
            M.add_after(self.db, OWNER, eid, "後來他又補充了一些話" * 3, now=NOW + 100 + i)
        text = M.inject(self.db, OWNER, NOW + 200, where="wake")
        self.assertLessEqual(len(text), M.BUDGETS["wake"])
        self.assertIn("件沒收尾的事，可以查", text)
        lines = text.splitlines()
        self.assertIn("第29件", lines[0])  # 最近有動靜的在前
        self.assertEqual(len(M.events(self.db, OWNER)), 30)  # 一件都沒刪
        items = [("甲", ["細節一"]), ("乙", ["細節二"])]
        full = M.fit_events(items, 10_000)
        part = M.fit_events(items, len(full) - 1)
        self.assertIn("細節一", part)  # 先收最舊那件的細節，新的那件細節留著
        self.assertNotIn("細節二", part)
        small = M.fit_events(items, 7)
        self.assertEqual(small, "- 甲\n- 乙")  # 放不下細節就只留標題
        self.assertIn("還有 2 件沒收尾的事，可以查", M.fit_events(items, 3))  # 連標題都放不下：只說還有幾件


class EchoChamber(unittest.TestCase):
    """回音室：給她的事實不含她上一次的判斷；之後發生的事改了，事實就跟著改。"""

    def setUp(self):
        self.db = fresh()
        self.eid = M.open_event(self.db, OWNER, "他說今天要早點回來", view="我覺得他又會食言", handling="等他回來再說",
                                now=NOW)

    def test_prompt_has_no_previous_judgment(self):
        for where in ("start", "wake", "chat"):
            text = M.inject(self.db, OWNER, NOW + 60, where=where)
            self.assertNotIn("食言", text, where)
            self.assertNotIn("我覺得", text, where)
        self.assertIn("等他回來再說", M.inject(self.db, OWNER, NOW + 60, where="chat"))  # 每輪只帶她選的做法

    def test_after_events_change_the_facts(self):
        before = M.inject(self.db, OWNER, NOW + 60, where="start")
        M.add_after(self.db, OWNER, self.eid, "他七點就到家了", now=NOW + 30)
        after = M.inject(self.db, OWNER, NOW + 60, where="start")
        self.assertNotEqual(before, after)
        self.assertIn("之後：他七點就到家了", after)
        M.add_after(self.db, OWNER, self.eid, "他還帶了宵夜", now=NOW + 40)
        self.assertIn("他還帶了宵夜", M.inject(self.db, OWNER, NOW + 60, where="start"))

    def test_chat_hint_has_no_mood_words_or_numbers(self):
        M.judge(self.db, OWNER, self.eid, handling="等他 7 點回來再跟他說", now=NOW + 10)
        text = M.inject(self.db, OWNER, NOW + 60, where="chat")
        self.assertNotRegex(text, r"[0-9０-９]")
        for word in ("心情", "開心", "難過", "生氣", "強度", "分數", "%"):
            self.assertNotIn(word, text)

    def test_standby_mode_and_broken_db_give_nothing(self):
        orig = xl_mind._is_standby
        xl_mind._is_standby = lambda owner: True
        try:
            self.assertEqual(M.inject(self.db, OWNER, NOW, where="start"), "")
        finally:
            xl_mind._is_standby = orig
        broken = sqlite3.connect(":memory:")
        broken.execute("CREATE TABLE mood_events (id INTEGER)")  # 欄位不對
        self.assertEqual(M.inject(broken, OWNER, NOW, where="wake"), "")


class Migration(unittest.TestCase):
    """真 DB 只唯讀數筆數；搬家只在暫存複本上跑。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="b3c_mig_")
        self.real = os.path.join(self.tmp, "real.sqlite3")
        db = sqlite3.connect(self.real)
        db.execute("CREATE TABLE mood_log (id INTEGER PRIMARY KEY, ts REAL, sender TEXT, label TEXT, cause TEXT, "
                   "intensity INTEGER, v REAL, a REAL)")
        rows = [(NOW - 1 * DAY, OWNER, "有點悶", "他說我很煩", 2), (NOW - 1 * DAY + 5, OWNER, "有點悶", "他說我很煩", 2),
                (NOW - 2 * DAY, OWNER, "開心", "他誇我", 1), (NOW - 3 * DAY, OWNER, "平靜", "", 0),
                (NOW - 20 * DAY, OWNER, "賭氣", "很久以前的事", 3), (NOW - 1 * DAY, "U_other", "開心", "別人的事", 1)]
        db.executemany("INSERT INTO mood_log (ts, sender, label, cause, intensity) VALUES (?, ?, ?, ?, ?)", rows)
        db.commit()
        db.close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_copy_only_counts_and_idempotent(self):
        ro = sqlite3.connect(f"file:{Path(self.real).as_posix()}?mode=ro", uri=True)
        before_real = M.legacy_counts(ro, OWNER, NOW)
        with self.assertRaises(sqlite3.OperationalError):
            ro.execute("CREATE TABLE x (a)")  # 唯讀開的真 DB 寫不進去
        ro.close()
        self.assertEqual(before_real["mood_log"], 5)
        self.assertEqual(before_real["mood_log_7d_cause"], 3)
        copy = os.path.join(self.tmp, "copy.sqlite3")
        shutil.copyfile(self.real, copy)
        db = sqlite3.connect(copy)
        SC.init(db)
        report = M.migrate_legacy(db, OWNER, NOW, actor="admin")
        self.assertEqual(report["moved"], 2)  # 7 天內有原因的，同一個原因只搬一次
        self.assertEqual((report["before"]["mood_events"], report["after"]["mood_events_migrated"]), (0, 2))
        self.assertEqual(M.migrate_legacy(db, OWNER, NOW, actor="admin")["moved"], 0)  # 重跑不重複
        moved = M.events(db, OWNER, include_closed=True)
        self.assertEqual({e["what"] for e in moved}, {"他說我很煩", "他誇我"})
        self.assertTrue(all(e["closure"] == "淡掉了" and e["view"] == "" and e["origin"] == "migrated" for e in moved))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM mood_log").fetchone()[0], 6)  # 舊表不動
        self.assertEqual(db.execute("SELECT actor FROM self_change_log WHERE item='migrate:legacy'").fetchall(),
                         [("admin",)])
        db.close()
        check = sqlite3.connect(self.real)
        self.assertNotIn("mood_events", {r[0] for r in check.execute("SELECT name FROM sqlite_master")})  # 真的沒動
        check.close()


class SettingsAndPanel(unittest.TestCase):
    def test_three_settings_registered_with_defaults(self):
        db = fresh()
        want = {"mood_quiet_days": "3,7,14", "mood_mention_watch": "2,3", "mood_wait_cap_min": "15"}
        for name, default in want.items():
            self.assertEqual(M.setting(db, OWNER, name), default)
            self.assertIn(name, settings_doc.ROWS)  # 設定說明表（settings_doc_g4 併進來）
            self.assertEqual(settings_doc.ROWS[name][2], default)
            self.assertIn(name, xl_life.settings_names())
            self.assertIn(name, xl_life.panel_state(db, OWNER)["labels"])
        self.assertEqual(M.wait_cap_min(db, OWNER), 15.0)
        self.assertIn("：30。", xl_life.set_any(db, OWNER, "mood_wait_cap_min", "30"))
        self.assertEqual(M.wait_cap_min(db, OWNER), 30.0)
        self.assertEqual(xl_life.set_any(db, OWNER, "mood_wait_cap_min", "999"), "不認得這個選項。")
        self.assertEqual(M.quiet_days(db, OWNER, ""), 3)  # 沒記大小照小事
        self.assertEqual(M.mention_line(db, OWNER, "大"), 3)

    def test_panel_and_health_carry_no_labels_or_content_numbers(self):
        db = fresh()
        M.open_event(db, OWNER, "他說我很可愛", view="開心到不行", pet_face="害羞", now=NOW)
        state = M.panel_state(db, OWNER, NOW + 60)
        self.assertEqual(state["open"][0]["what"], "他說我很可愛")
        self.assertNotIn("開心到不行", json.dumps(state, ensure_ascii=False))  # 設定頁不列她的看法
        health = M.health(db, OWNER)
        self.assertEqual(set(health), {"open_events", "updated_at", "her_last_at"})  # 她自己最近一次記的時間
        self.assertEqual(health["open_events"], 1)
        pet = M.pet_view(db, OWNER, NOW + 30)
        self.assertEqual((pet["category"], pet["reaction"], pet["level"]), ("害羞", "害羞", 1))
        self.assertIsNone(M.pet_view(db, OWNER, NOW + 600)["reaction"])


class Ledger(unittest.TestCase):
    def test_every_change_has_a_row_and_none_by_program(self):
        db = fresh()
        a = M.open_event(db, OWNER, "他說要早點睡", handling="提醒他", now=NOW)
        M.judge(db, OWNER, a, view="他很累", now=NOW + 1)
        M.add_after(db, OWNER, a, "他十二點才睡", now=NOW + 2)
        M.note_turn(db, OWNER, "嗯", "早點睡的事你又忘了", now=NOW + 3)
        M.set_closure(db, OWNER, a, "放下了", now=NOW + 4)
        rows = db.execute("SELECT item, actor FROM self_change_log WHERE system='mood' ORDER BY id").fetchall()
        self.assertEqual(rows, [(f"open:{a}", "her"), (f"judge:{a}", "her"), (f"closure:{a}", "her")])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM self_change_log WHERE system='mood' AND actor='program'")
                         .fetchone()[0], 0)
        self.assertEqual(SC.audit(db)["unlogged"], 0)  # 每個改動都有帳

    def test_restore_and_replay_on_plain_connection(self):
        db = fresh()
        a = M.open_event(db, OWNER, "他說要早點睡", now=NOW)
        target = M.state(db)
        log_id = db.execute("SELECT MAX(id) FROM self_change_log").fetchone()[0]
        M.judge(db, OWNER, a, handling="明天再提醒", now=NOW + 1)
        M.set_closure(db, OWNER, a, "放下了", now=NOW + 2)
        b = M.open_event(db, OWNER, "後來才記的事", now=NOW + 3)
        rows = db.execute("SELECT after FROM self_change_log WHERE system='mood' AND id>? ORDER BY id",
                          (log_id,)).fetchall()
        replayed = target
        for (after,) in rows:
            replayed = M.replay(replayed, json.loads(after))
        self.assertEqual(replayed, M.state(db))  # 照帳重放＝現在的狀態
        M.restore(db, target, actor="him", session="admin", now=NOW + 10)
        self.assertEqual(M.state(db), target)
        self.assertIsNone(M.get(db, OWNER, b))  # 目標沒有的標 invalid（不刪）
        self.assertEqual(db.execute("SELECT COUNT(*) FROM mood_events").fetchone()[0], 2)
        self.assertEqual(SC.audit(db)["unlogged"], 0)

    def test_state_without_table_is_empty_list(self):
        self.assertEqual(M.state(sqlite3.connect(":memory:")), [])


class MoodNoteTool(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "line.sqlite3"
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE owners (sender TEXT)")
        db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        db.commit()
        db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, **args):
        res = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                               self.path)["result"]
        return res["content"][0]["text"], res["isError"]

    def test_her_tool_round_trip(self):
        text, err = self.call("mood_note", action="open", what="他說明天要去簡報", view="有點緊張", handling="晚上幫他打氣")
        self.assertFalse(err)
        eid = int(text.split("#")[1].split("）")[0])
        self.assertIn("他說明天要去簡報", self.call("mood_note")[0])
        self.assertFalse(self.call("mood_note", action="after", id=eid, text="他說簡報很順利")[1])
        self.assertFalse(self.call("mood_note", action="judge", id=eid, view="放心了")[1])
        self.assertIn("放下了", self.call("mood_note", action="closure", id=eid, closure="放下了")[0])
        read, _ = self.call("mood_note", action="read", id=eid)
        self.assertIn("他說簡報很順利", read)
        self.assertTrue(self.call("mood_note", action="closure", id=eid, closure="算了")[1])
        self.assertTrue(self.call("mood_note", action="read", id=999)[1])
        db = sqlite3.connect(self.path)
        try:
            actors = {r[0] for r in db.execute("SELECT actor FROM self_change_log WHERE system='mood'")}
        finally:
            db.close()
        self.assertEqual(actors, {"her"})

    def test_wait_cap_from_setting(self):
        self.call("now_doing", text="在看他傳的影片", wait_minutes=40)
        db = sqlite3.connect(self.path)
        try:
            at, due = db.execute("SELECT at, due_at FROM xl_waits ORDER BY id DESC LIMIT 1").fetchone()
            self.assertAlmostEqual((due - at) / 60, 15.0)  # 她估 40 分鐘、上限 15：15 分鐘一到就讓她知道
            M.set_option(db, OWNER, "mood_wait_cap_min", "30")
            wid = xl_idle.add_wait(db, "看文章", 5, now=NOW, cap_min=M.wait_cap_min(db, OWNER))
            self.assertEqual(db.execute("SELECT due_at FROM xl_waits WHERE id=?", (wid,)).fetchone()[0], NOW + 300)
            wid = xl_idle.add_wait(db, "看長片", 45, now=NOW, cap_min=M.wait_cap_min(db, OWNER))
            self.assertEqual(db.execute("SELECT due_at FROM xl_waits WHERE id=?", (wid,)).fetchone()[0], NOW + 1800)
        finally:
            db.close()


class ChangeLinesOwnerFilter(unittest.TestCase):
    def test_only_owner_events_and_no_view(self):
        db = fresh()
        M.open_event(db, OWNER, "他說週末要陪我", view="好期待", handling="週末前提醒他", now=NOW)
        M.open_event(db, "U_other", "別人的事件", view="x", now=NOW + 1)
        lines = xl_idle._change_lines(db, 5, chars=80, owner=OWNER)
        self.assertTrue(any("他說週末要陪我：週末前提醒他" in x for x in lines), lines)
        self.assertFalse(any("別人的事件" in x for x in lines))
        self.assertFalse(any("好期待" in x for x in lines))


if __name__ == "__main__":
    unittest.main()

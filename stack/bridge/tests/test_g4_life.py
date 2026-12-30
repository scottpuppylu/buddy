"""她自己的生活（xl_life）。

這裡驗的是：
- 睡覺、起床照她自己用 plan_next 說的（life_sched source='plan_sleep'），程式不算作息、不擲骰、不打精神分數。
- 替她排的一天（三餐、逛街）和那些設定都不在了；舊資料表有列就留著、不再寫。
- 【生活】格有上限、固定帶一行「他認真問是不是真的時怎麼說」（life_really_mode）；睡著時他傳來會知道自己被叫醒。
- 送出前核對：講到線下生活的句子只記規則名，不刪不改；off 不看。
- xl-host：使用者那輪前面帶【生活】格，換代便條（rotation.record）不帶。
只用假資料：資料庫在記憶體，模型呼叫全是假的。"""
import datetime
import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_life as L  # noqa: E402
from tests.said import no_how  # noqa: E402
import xl_reach  # noqa: E402
import xl_sqlite  # noqa: E402

S = "u"
DAY = datetime.date(2026, 12, 7)


def at(hour, minute=0, day=DAY):
    return datetime.datetime.combine(day, datetime.time()) + datetime.timedelta(hours=hour, minutes=minute)


def memdb():
    db = sqlite3.connect(":memory:")
    L.init(db)
    xl_reach.init(db)
    return db


def sleep(db, start, end, status="planned", done=None):
    """她用 plan_next 說「我去睡了」留下的那一筆。"""
    with db:
        return db.execute("INSERT INTO life_sched (sender, kind, due, text, status, source, created_at, done_at) "
                          "VALUES (?, 'wake', ?, '', ?, 'plan_sleep', ?, ?)",
                          (S, end.timestamp(), status, start.timestamp(), done and done.timestamp())).lastrowid


class SettingTests(unittest.TestCase):
    def test_defaults_follow_owner_answers(self):
        db = memdb()
        cfg = L.config(db, S)
        self.assertEqual(cfg["life_on"], "on")
        self.assertEqual(cfg["life_really_mode"], "humor_admit")
        self.assertNotIn("life_persona_patch", cfg)            # 改後稿直接進 persona.md，不另帶補充段
        self.assertEqual(L.set_option(db, S, "life_really_mode", "mars"), "不認得這個選項。")
        self.assertEqual(L.set_option(db, S, "nope", "on"), "不認得這個設定。")
        for name in L.SETTINGS:
            self.assertIn(L.SETTINGS[name][2], L.SETTINGS[name][1], name)
            self.assertIn(name, L.HINTS, name)

    def test_nothing_plans_her_day_any_more(self):
        """排行程、擲骰、學作息、精神分數的設定和函式都不在了（設定頁、她能要的設定也沒有）。"""
        import settings_doc  # noqa: PLC0415
        import xl_interest  # noqa: PLC0415
        import xl_want  # noqa: PLC0415
        page = settings_doc.page_js()
        for name in ("life_scope", "life_rhythm_mode", "life_rhythm_fallback", "life_rhythm_window_days",
                     "life_sleep_jitter_min", "life_segments_min", "life_segments_max", "life_flavor",
                     "life_plan_done_rate", "life_said_writeback", "life_energy_drain", "interest_owner_floor"):
            for where in (L.SETTINGS, L.HINTS, xl_interest.SETTINGS, xl_want.WHITELIST, settings_doc.ROWS, page):
                self.assertNotIn(name, where, name)
        source = (BRIDGE / "xl_life.py").read_text(encoding="utf-8")
        self.assertNotIn("import random", source)

    def test_old_rows_stay(self):
        db = memdb()
        with db:
            db.execute("CREATE TABLE life_days (day TEXT PRIMARY KEY, sleep_at REAL)")
            db.execute("INSERT INTO life_days VALUES ('2026-12-07', 1)")
            db.execute("INSERT INTO life_log (day, at, kind, what, created_at) VALUES ('2026-12-07', 1, 'done', '舊', 0)")
        L.scene_block(db, S, at(15), tease=True)
        self.assertEqual(db.execute("SELECT * FROM life_days").fetchall(), [("2026-12-07", 1.0)])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM life_log").fetchone()[0], 1)


class SleepTests(unittest.TestCase):
    """睡不睡、睡到幾點只看她自己說的。"""

    def test_asleep_only_when_she_said_so(self):
        db = memdb()
        for hour in (3, 12, 23):  # 沒說過要睡：幾點都不算在睡
            self.assertIsNone(L.resting(db, S, at(hour)))
        self.assertEqual(L.sleep_line(db, S, at(3)), "")
        sleep(db, at(23), at(31))
        self.assertIsNotNone(L.resting(db, S, at(26)))
        self.assertEqual(L.sleep_line(db, S, at(26)), "昨天晚上 11 點去睡了，打算睡到早上 7 點")
        self.assertIsNone(L.resting(db, S, at(31, 1)))
        self.assertEqual(L.sleep_line(db, S, at(33)), "上次睡是昨天晚上 11 點到早上 7 點")

    def test_changing_her_mind_ends_the_sleep_there(self):
        db = memdb()
        sleep(db, at(23), at(31), status="replaced", done=at(27))
        self.assertIsNone(L.resting(db, S, at(28)))
        self.assertIn("到凌晨 3 點", L.sleep_line(db, S, at(28)))

    def test_a_plain_plan_is_not_sleep(self):  # 反例：她只是定下次醒來的時間，不是去睡
        db = memdb()
        with db:
            db.execute("INSERT INTO life_sched (sender, kind, due, text, status, source, created_at) "
                       "VALUES (?, 'wake', ?, '', 'planned', 'plan_next', ?)",
                       (S, at(18).timestamp(), at(15).timestamp()))
        self.assertIsNone(L.resting(db, S, at(16)))
        self.assertIn("你醒著", L.scene_block(db, S, at(16)))

    def test_summary_for_the_page(self):
        db = memdb()
        self.assertEqual(L.summary(db, S, at(15))["asleep"], False)
        sleep(db, at(14), at(16))
        out = L.summary(db, S, at(15))
        self.assertTrue(out["asleep"])
        self.assertIn("打算睡到下午 4 點", out["sleep"])


class SceneTests(unittest.TestCase):

    def test_one_standing_line_about_being_online(self):
        """他是不是在認真問，她自己看：同一行每次都在，不看他說了什麼。"""
        db = memdb()
        block = L.scene_block(db, S, at(15))
        self.assertIn(L.REALLY_TEXT["humor_admit"], block)
        self.assertNotIn("他在問", block)
        L.set_option(db, S, "life_really_mode", "plain_admit")
        block = L.scene_block(db, S, at(15))
        self.assertIn(L.REALLY_TEXT["plain_admit"], block)
        self.assertNotIn(L.REALLY_TEXT["humor_admit"], block)

    def test_his_words_do_not_change_the_block(self):
        """這些以前有的會被認成在問她的生活、有的漏掉；現在一律同一格。"""
        db = memdb()
        want = L.scene_block(db, S, at(15), tease=True)
        for text in ("你又不能吃，講得好像吃過", "你是真的有去散步還是編的", "你說的那個早餐是演的吧",
                     "我中發票了，真的假的你猜", "真的嗎？那家店收了？", "別騙人，台北哪有下雪", "今天好冷"):
            self.assertEqual(L.turn_block(db, S, text, at(15)), want, text)

    def test_the_line_survives_the_smallest_cap(self):
        db = memdb()
        L.set_option(db, S, "life_scene_chars", "600")
        self.assertIn(L.REALLY_TEXT["humor_admit"], L.scene_block(db, S, at(15)))

    def test_woken_is_a_fact_not_a_quota(self):  # 一晚提幾次不設上限
        db = memdb()
        sleep(db, at(23), at(32))
        first = L.scene_block(db, S, at(26), tease=True)
        second = L.scene_block(db, S, at(26, 20), tease=True)
        self.assertIn("被他的訊息吵醒", first)
        self.assertNotIn("吵醒", second)
        self.assertIn("醒著跟他聊", second)  # 20 分鐘後還在聊，沒有又睡著
        self.assertIn("這一覺第 2 次", L.scene_block(db, S, at(28), tease=True))

    def test_turn_block(self):
        db = memdb()
        block = L.turn_block(db, S, "午安", at(15), request_id="r-1")
        self.assertTrue(block.startswith("【生活】"))
        self.assertNotIn("人設補充", block)
        self.assertEqual(L.turn_text("r-1"), block)
        L.set_option(db, S, "life_on", "off")
        self.assertEqual(L.turn_block(db, S, "午安", at(15)), "")


class PersonaTests(unittest.TestCase):
    """城市模擬那套「生活設定」退場。"""

    def test_city_life_is_gone(self):
        text = (BRIDGE.parent / "persona.md").read_text(encoding="utf-8")
        for old in ("搭捷運", "回老家", "生活日誌", "生活設定"):
            self.assertNotIn(old, text)


class PanelTests(unittest.TestCase):

    def test_web_panel_and_settings_doc(self):
        import line_control_page  # noqa: PLC0415
        import settings_doc  # noqa: PLC0415
        self.assertIn("drawXlLife(S.xllife)", line_control_page.PAGE)
        for name in L.settings_names():
            self.assertIn(name, settings_doc.ROWS, name)


class HostLeadTests(unittest.TestCase):
    def test_owner_turn_gets_block_but_rotation_note_does_not(self):
        import xl_host  # noqa: PLC0415
        db = xl_sqlite.connect(":memory:")
        seen = []
        brain = xl_host.EchoBrain(fn=lambda turn: seen.append(turn["prompt"]) or "好")
        host = xl_host.Host(brain, db=db, owner_ids=["o1"])
        host.busy_delay = 0.01
        try:
            recorded = []
            original = host.rotation.record
            host.rotation.record = lambda base, text, result, **kw: (recorded.append(text),
                                                                     original(base, text, result, **kw))
            host.receive({"channel": "discord", "chat": "room", "sender": "o1", "message_id": "m1", "text": "我回來了"})
            self.assertTrue(host.process_one())
        finally:
            host.stop()
        self.assertTrue(seen and no_how(seen[0]).startswith("【生活】"), seen)
        self.assertTrue(seen[0].rstrip().endswith("我回來了"))
        self.assertTrue(recorded)
        self.assertNotIn("【生活】", recorded[0])
        db.close()


if __name__ == "__main__":
    unittest.main()

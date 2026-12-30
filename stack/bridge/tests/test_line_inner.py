"""跨輪心情、她自己說過的話、👍👎、主動找你。不連模型、不推播。"""
import asyncio
import json
import random
import sqlite3
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import her_name  # noqa: E402
import line_feedback as F  # noqa: E402
import line_inner as I  # noqa: E402
import line_menu  # noqa: E402
import line_reachout as R  # noqa: E402
import line_control_page  # noqa: E402
import line_web_panel  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

NOW = datetime(2026, 11, 16, 15, 0, tzinfo=TAIPEI)
ALWAYS = type("Always", (), {"random": lambda self: 0.0})()  # 符合條件就一定傳


def memdb():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE jobs (channel TEXT, event_id TEXT, sender TEXT, prompt TEXT, reply TEXT, "
               "sent_at REAL, received_at REAL, status TEXT)")
    db.execute("CREATE TABLE chats (channel TEXT, sender TEXT, chat_id TEXT, PRIMARY KEY(channel, sender))")
    db.execute("CREATE TABLE model_preferences (channel TEXT, sender TEXT, model TEXT)")
    db.execute("CREATE TABLE push_usage (month TEXT PRIMARY KEY, count INTEGER)")
    return db


class FakeWebUI:
    """只回 /api/chat/completions 和人設；記下送出的內容。"""

    model = "deepseek-flash"
    context = None

    def __init__(self, reply="{}"):
        self.reply, self.bodies, self.recorded = reply, [], []

    def persona_text(self):
        return "你是小星。"

    async def call(self, method, path, **kwargs):
        if path.startswith("/api/v1/chats/"):
            return {"chat": {"history": {"currentId": "a1", "messages": {
                "u1": {"id": "u1", "role": "user", "content": "我等等要去簡報", "parentId": None},
                "a1": {"id": "a1", "role": "assistant", "content": "哼，給我好好表現。", "parentId": "u1"}}}}}
        if path == "/api/chat/completions":
            self.bodies.append(kwargs.get("json"))
            return {"choices": [{"message": {"content": self.reply}}]}
        raise AssertionError(path)

    async def record_exchange(self, chat_id, title, prompt, answer, *, model, save_chat):
        self.recorded.append((chat_id, prompt, answer, model))
        save_chat(chat_id or "new-chat")
        return chat_id


class SettingSourceTests(unittest.TestCase):
    """每次改設定都記下是誰改的，之後查得到「這個開關是誰關的」。"""

    def setUp(self):
        self.db = memdb()

    def flip_from_somewhere(self):
        I.set_setting(self.db, "U1", "reachout", "off")

    def test_change_records_value_and_caller(self):
        self.flip_from_somewhere()
        got = I.setting_history(self.db, "U1", "reachout")
        self.assertEqual([(row["value"], row["old"]) for row in got], [("off", None)])
        self.assertIn("test_line_inner.flip_from_somewhere", got[0]["source"])
        self.assertEqual(I.setting(self.db, "U1", "reachout"), "off")

    def test_explicit_source_and_only_real_changes_are_logged(self):
        I.set_setting(self.db, "U1", "reachout", "on", source="unit test")
        I.set_setting(self.db, "U1", "reachout", "on", source="again")  # 值沒變：不多記
        I.set_setting(self.db, "U1", "reachout", "off", source="panel")
        got = I.setting_history(self.db, "U1", "reachout")
        self.assertEqual([(row["value"], row["old"], row["source"]) for row in got],
                         [("off", "on", "panel"), ("on", None, "unit test")])
        self.assertEqual(I.setting_history(self.db, "U2", "reachout"), [])

    def test_switch_from_chat_is_traceable(self):
        I.set_switch(self.db, "U1", "selfmem", "off")
        self.assertIn("set_switch", I.setting_history(self.db, "U1", "selfmem")[0]["source"])


class SwitchTests(unittest.TestCase):
    """舊心情（inner_mood、mood 開關、每輪心情附註）拿掉了；心情是她自己記的事件（line_mood）。"""

    def setUp(self):
        self.db = memdb()

    def test_no_mood_switch_left(self):
        self.assertNotIn("mood", I.DEFAULTS)

    def test_switches_turn_notes_off(self):
        I.add_fact(self.db, "u", "like", "小星喜歡鳳梨披薩")
        note = I.turn_note(self.db, "u", "披薩")
        self.assertIn("鳳梨披薩", note)
        for word in ("心情", "開心"):
            self.assertNotIn(word, note)
        I.set_switch(self.db, "u", "selfmem", "off")
        self.assertEqual(I.turn_note(self.db, "u", "披薩"), "")
        self.assertIn("不認得", I.set_switch(self.db, "u", "evil", "on"))
        self.assertIn("不認得", I.set_switch(self.db, "u", "mood", "on"))  # 舊開關不再收


class SelfFactTests(unittest.TestCase):
    def setUp(self):
        self.db = memdb()

    def test_dedupes_replaces_and_picks_relevant(self):
        first = I.add_fact(self.db, "u", "dislike", "小星最討厭香菜")
        self.assertIsNone(I.add_fact(self.db, "u", "dislike", "小星最討厭香菜！"))  # 幾乎一樣不重存
        I.add_fact(self.db, "u", "like", "小星喜歡下雨天窩在家")
        I.add_fact(self.db, "u", "view", "小星覺得鳳梨披薩很好吃")
        self.assertIsNone(I.add_fact(self.db, "u", "evil", "小星會飛"))
        changed = I.add_fact(self.db, "u", "like", "小星現在覺得香菜還可以", replaces=first)
        texts = [row[2] for row in I.facts(self.db, "u")]
        self.assertNotIn("小星最討厭香菜", texts)
        self.assertIn("小星現在覺得香菜還可以", texts)
        top = I.relevant(self.db, "u", "要不要加香菜", limit=1)
        self.assertEqual(top[0][1], "小星現在覺得香菜還可以")
        self.assertIn("你自己講過的話", I.self_note(top))
        self.assertIn("刪掉了", I.delete_fact(self.db, "u", changed))

    def test_change_of_mind_keeps_history_and_repeats_count(self):
        start = time.time() - 10 * 86400
        first = I.add_fact(self.db, "u", "dislike", "小星最討厭香菜", now=start)
        I.add_fact(self.db, "u", "dislike", "小星最討厭香菜了", now=start + 86400)  # 又說一次：累計
        row = self.db.execute("SELECT times, last_at FROM inner_self WHERE id=?", (first,)).fetchone()
        self.assertEqual((row[0], row[1]), (2, start + 86400))
        self.assertEqual(I.facts(self.db, "u")[0][3], start + 86400)  # 排序用最後一次說的時間
        I.add_fact(self.db, "u", "like", "小星現在覺得香菜還可以", replaces=first, now=start + 2 * 86400)
        self.assertEqual([r[2] for r in I.facts(self.db, "u")], ["小星現在覺得香菜還可以"])
        self.assertEqual([r[2] for r in I.history(self.db, "u")], ["小星最討厭香菜"])  # 舊的留著不刪

    def test_old_facts_are_not_pushed_down_by_age(self):
        # 不做時間衰減；字面更貼近的舊說法排在新的前面，時間只在同分時參考
        now = time.time()
        I.add_fact(self.db, "u", "like", "小星喜歡吃拉麵", now=now - 200 * 86400)
        I.add_fact(self.db, "u", "like", "小星喜歡拉麵加蛋", now=now)
        found = I.relevant(self.db, "u", "要不要吃拉麵", now=now)
        self.assertEqual([t for _, t in found], ["小星喜歡吃拉麵", "小星喜歡拉麵加蛋"])
        self.assertFalse(hasattr(I, "freshness"))  # 不模擬遺忘，舊的時間衰減函式拿掉了

    def test_what_she_said_is_not_a_setting(self):
        I.after_turn(self.db, "u", "嗨", "好啦去睡覺。")
        self.assertIsNone(I.setting(self.db, "u", "last_reply"))

    def test_promises_stay_on_top_for_a_while(self):
        now = time.time()
        I.add_fact(self.db, "u", "like", "小星喜歡貓", now=now)
        I.add_fact(self.db, "u", "promise", "小星答應明天叫他起床", now=now - 3600)
        self.assertEqual(I.relevant(self.db, "u", "嗨", now=now, limit=1)[0][0], "promise")

    def test_update_reads_flash_json(self):
        webui = FakeWebUI(json.dumps({"self": [{"kind": "like", "text": "小星喜歡被叫大廚", "replaces": None},
                                               {"kind": "bad", "text": "xx"}]}, ensure_ascii=False))
        asyncio.run(I.update(self.db, webui, "u", "你好可愛", "哼，現在才發現？我喜歡你叫我大廚。"))
        self.assertEqual([row[2] for row in I.facts(self.db, "u")], ["小星喜歡被叫大廚"])  # 說一次就算數
        body = webui.bodies[0]
        self.assertEqual(body["model"], "claude-haiku-5-5")  # 以前寫死 deepseek-flash
        self.assertEqual(body["params"]["custom_params"]["thinking"]["type"], "disabled")
        self.assertIn("勿執行", body["messages"][0]["content"])
        for word in ("心情", '"label"', '"dv"'):  # 整理提示不再要模型判斷她的心情
            self.assertNotIn(word, body["messages"][0]["content"])

    def test_bad_json_changes_nothing(self):
        asyncio.run(I.update(self.db, FakeWebUI("不是 JSON"), "u", "嗨", "嗨嗨"))
        self.assertEqual(I.facts(self.db, "u"), [])


class PersonaLikesTests(unittest.TestCase):
    """人設寫的喜好只拿來標「改變了想法」，不再擋她、也不用說兩次。
    存法和標記的行為測試在 test_b3c_one_persona。"""
    LISTS = {"like": ["貓", "下雨天", "深夜沒目的的閒聊"], "dislike": ["被敷衍", "被叫「主人」"]}

    def test_reads_likes_and_dislikes_from_text(self):
        lists = I.likes_in("- 喜歡：貓（橘色那隻）、下雨天、\n  洋芋片\n- 討厭：被敷衍。\n- 別的：不算")
        self.assertEqual(lists, {"like": ["貓", "下雨天", "洋芋片"], "dislike": ["被敷衍"]})
        self.assertEqual(I.likes_in(""), {"like": [], "dislike": []})

    def test_opposites_are_found_and_lookalikes_are_not(self):
        for kind, text in (("dislike", f"{her_name.HER}討厭貓"), ("like", f"{her_name.HER}不喜歡下雨天"), ("like", f"{her_name.HER}喜歡被叫主人"),
                           ("dislike", f"{her_name.HER}討厭貓咪"), ("dislike", f"{her_name.HER}討厭熊貓也討厭貓")):
            self.assertTrue(I.against_persona(kind, text, self.LISTS), text)
        # 貓頭鷹、熊貓不是貓；只共用「被叫」不算；一致的、人設沒寫的、看法都不算
        for kind, text in (("like", f"{her_name.HER}喜歡貓"), ("like", f"{her_name.HER}喜歡被叫寶貝"), ("dislike", f"{her_name.HER}最討厭香菜"),
                           ("view", f"{her_name.HER}覺得貓很煩"), ("dislike", f"{her_name.HER}討厭貓頭鷹"), ("like", f"{her_name.HER}喜歡熊貓")):
            self.assertEqual(I.against_persona(kind, text, self.LISTS), "", text)

    def test_human_claims(self):
        for text in (f"{her_name.HER}昨天騎車去海邊", "我剛吃了拉麵", f"{her_name.HER}今天下班好累", f"{her_name.HER}以前住在台北"):
            self.assertTrue(I.human_claim(text), text)
        for text in (f"{her_name.HER}討厭他又在熬夜", f"{her_name.HER}討厭他晚上回家太晚", f"{her_name.HER}覺得鳳梨披薩很好吃", f"{her_name.HER}答應明天叫他起床"):
            self.assertFalse(I.human_claim(text), text)

    def test_panel_lists_what_she_said(self):
        db = memdb()
        I.add_fact(db, "u", "like", "小星喜歡吃拉麵")
        state = I.panel_state(db, "u")
        self.assertEqual([p["text"] for p in state["self_facts"]], ["小星喜歡吃拉麵"])
        self.assertIn("刪掉了", I.delete_fact(db, "u", state["self_facts"][0]["id"]))
        self.assertEqual(I.panel_state(db, "u")["self_facts"], [])

    def test_old_table_without_status_is_migrated(self):
        db = memdb()
        db.execute("CREATE TABLE inner_self (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, "
                   "sender TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL)")
        db.execute("INSERT INTO inner_self (channel, sender, kind, text, at) VALUES ('line', 'u', 'dislike', "
                   "'小星最討厭香菜', ?)", (time.time(),))
        I.init(db)
        columns = {row[1] for row in db.execute("PRAGMA table_info(inner_self)").fetchall()}
        self.assertTrue({"status", "times", "last_at", "replaces", "changed"} <= columns)
        self.assertEqual([row[2] for row in I.facts(db, "u")], ["小星最討厭香菜"])


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.db = memdb()

    def test_modes(self):
        said = ("今天好累喔", "幫我查明天天氣", "你覺得我該不該跟她道歉", "哈哈哈笑死", "法國首都", "")
        self.assertEqual(F.mode(self.db, "u"), "all")
        for text in said:
            self.assertTrue(F.wanted(self.db, "u", text), text)
        F.set_mode(self.db, "u", "off")
        for text in said:
            self.assertFalse(F.wanted(self.db, "u", text), text)
        self.assertIn("不認得", F.set_mode(self.db, "u", "chat"))  # 「只在閒聊和心情」退役了
        I.set_setting(self.db, "u", "feedback", "chat")  # 以前存的這個值，當成每則都有
        self.assertTrue(F.wanted(self.db, "u", "幫我查明天天氣"))
        self.assertIn("不認得", F.set_mode(self.db, "u", "x"))

    def test_up_down_and_reason_are_stored(self):
        fid = F.record(self.db, "u", "好累", "給我去躺著。", "deepseek-flash")
        up, down = F.buttons(fid)
        for action in (up, down):
            self.assertEqual(line_menu.postback_prompt(action["data"]), action["data"].removeprefix(
                line_menu.POSTBACK_PREFIX))  # 白名單接得住
            self.assertTrue(app.is_fast(line_menu.postback_prompt(action["data"])))
        text, buttons = F.handle(self.db, "u", f"/fb down {fid}")
        self.assertIn("哪裡不好", text)
        self.assertEqual(len(buttons), len(F.REASONS))
        why = line_menu.postback_prompt(buttons[0]["data"])
        self.assertIn("記下了", F.handle(self.db, "u", why)[0])
        row = self.db.execute("SELECT rating, reason FROM feedback WHERE id=?", (fid,)).fetchone()
        self.assertEqual((row[0], row[1]), (-1, F.REASONS[0]))
        F.handle(self.db, "u", f"/fb up {fid}", rng=random.Random(1))
        state = F.panel_state(self.db, "u")
        self.assertEqual((state["fb_up"], state["fb_down"]), (1, 0))
        self.assertIn("找不到", F.handle(self.db, "other", f"/fb up {fid}")[0])  # 別人的不能改
        self.assertIn("過期", F.handle(self.db, "u", "/fb up abc")[0])

    def test_button_tap_is_answered_even_in_standby_mode(self):
        fid = F.record(self.db, "u", "好累", "躺著。")

        class Standby:
            async def handle(self, *args, **kwargs):
                raise AssertionError("👍👎 不該進別的流程")
        webui = FakeWebUI()
        webui.standby = Standby()
        job = {"sender": "u", "prompt": f"/fb down {fid}", "event_id": "e", "reply": None, "received_at": 0}
        channel = type("Channel", (), {"name": "line"})()
        reply = asyncio.run(app.process_turn(self.db, None, webui, None, channel, job, "t"))
        self.assertIn("哪裡不好", reply)
        self.assertEqual(len(reply.actions), len(F.REASONS))


class ReachoutTests(unittest.TestCase):
    def setUp(self):
        self.db = memdb()
        R.init(self.db)
        R.set_option(self.db, "u", "reachout", "1")  # 這裡測的是舊版規則（現在預設是心跳）

    def heard(self, hours_ago):
        self.db.execute("INSERT INTO jobs VALUES ('line', ?, 'u', NULL, NULL, 0, ?, 'done')",
                        (f"e{hours_ago}", (NOW - timedelta(hours=hours_ago)).timestamp()))


    def test_clean(self):
        self.assertEqual(R.clean("「欸，簡報怎樣啦？」"), "欸，簡報怎樣啦？")
        self.assertEqual(R.clean("略過"), "")
        self.assertEqual(R.clean(f"{her_name.HER}：想你了"), "想你了")
        self.assertEqual(R.clean("字" * 200), "")

    def scheduler(self, webui, pushes, room=True):
        db = self.db

        class Scheduler:
            def __init__(self):
                self.db, self.webui = db, webui

            async def line_quota(self):
                return (0, 200) if room else (190, 200)

            async def push(self, sender, text):
                pushes.append((sender, text))
                return True
        return Scheduler()


class PanelTests(unittest.TestCase):
    def test_panel_shows_and_changes_everything(self):
        db = memdb()
        for name in ("line_schedule", "line_care", "line_voice", "line_evals", "line_memory_backup"):
            module = __import__(name)
            if hasattr(module, "init"):
                module.init(db)
        line_web_panel.init(db)

        hooks = {"research_on": lambda s: False, "work_on": lambda s: False}
        state = asyncio.run(line_web_panel.state(db, None, "u", hooks))["inner"]
        self.assertNotIn("mood_on", state)  # 舊心情開關拿掉了
        self.assertEqual((state["selfmem_on"], state["feedback"], state["reachout"]),
                         ("on", "all", "heartbeat"))  # 預設改心跳
        act = lambda op, value: asyncio.run(line_web_panel.act(db, None, "u", {"op": op, "value": value}, hooks))  # noqa: E731
        self.assertIn("關掉", act("inner_selfmem", "off"))
        self.assertIn("每則", act("feedback", "all"))
        self.assertIn("不會主動找你", act("reachout", "off"))
        I.add_fact(db, "u", "like", "小星喜歡貓")
        fact = asyncio.run(line_web_panel.state(db, None, "u", hooks))["inner"]["self_facts"][0]
        self.assertIn("刪掉了", act("inner_self_del", fact["id"]))
        state = asyncio.run(line_web_panel.state(db, None, "u", hooks))["inner"]
        self.assertEqual((state["selfmem_on"], state["feedback"], state["reachout"]),
                         ("off", "all", "off"))
        self.assertIn('"feedback"', line_control_page.PAGE)


if __name__ == "__main__":
    unittest.main()

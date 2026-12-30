"""截圖附註不先描述畫面、截圖解析度設定；桌寵吃聊天反應、泡泡記進對話、
泡泡跟 LINE 主動訊息共用冷卻和上限。不連模型、不連 dsh-pet、不碰螢幕。"""
import asyncio
import sqlite3
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_deliver  # noqa: E402
import line_desk_screen  # noqa: E402
import line_desk_voice as V  # noqa: E402
import line_inner  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_web_panel as panel  # noqa: E402
from test_pet_worker import NOON, runtime  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE chats (channel TEXT NOT NULL, sender TEXT NOT NULL, chat_id TEXT NOT NULL,
                            PRIMARY KEY(channel, sender));
        CREATE TABLE model_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL, model TEXT NOT NULL,
                                        PRIMARY KEY(channel, sender));
    """)
    db.execute("INSERT INTO chats VALUES ('line', 'owner', 'line-chat')")
    line_inner.init(db)
    return db


class ShotNote(unittest.TestCase):
    def test_note_says_answer_first_not_describe(self):
        self.assertIn("不要從描述畫面開口", V.SHOT_NOTE)
        self.assertNotIn("需要時看圖回答", V.SHOT_NOTE)
        self.assertIn("私人資訊不要唸出來", V.SHOT_NOTE)
        self.assertIn("2 張", V.SHOT_NOTE.format(n=2))

    def test_model_side_setting(self):
        self.assertEqual(P.SETTINGS["model_side"][2], "1568")  # 預設不變
        self.assertEqual(V.model_side({}), line_desk_screen.MODEL_SIDE)
        self.assertEqual(V.model_side({"model_side": "1024"}), 1024)
        self.assertEqual(V.model_side({"model_side": "999"}), line_desk_screen.MODEL_SIDE)

    def test_grab_passes_side(self):
        seen = {}

        class Screen:
            def pick(self, mons, which):
                return mons

            def monitors(self):
                return [{"index": 1}]

            def shots(self, mons, side=None, grab=None):
                seen["side"] = side
                return []
        desk = SimpleNamespace(screen=Screen())
        V.Desk._grab(desk, {"screens": "all", "model_side": "1024"})
        self.assertEqual(seen["side"], 1024)
        V.Desk._grab(desk, {"screens": "all", "model_side": "1568"})
        self.assertEqual(seen["side"], 1568)


class MoodReaction(unittest.TestCase):
    def test_reaction_plays_once_then_mood_returns(self):
        view = {"on": True, "category": "開心", "reaction": None, "reaction_at": None}
        rt, _, _, clock = runtime(mood=lambda sender: view)
        run(rt.tick())
        self.assertIn(("anim", "点击回应-开心跃动"), rt.client.calls)
        view.update(reaction="害羞", reaction_at=int(clock.now))  # 剛聊完，不等 mood_stay
        clock.now += 30
        run(rt.tick())
        self.assertIn(("anim", "点击回应-害羞惊讶"), rt.client.calls)
        for _ in range(3):  # 同一個反應還新鮮：不重播、也不搶回心情動作
            clock.now += 30
            run(rt.tick())
        self.assertEqual(rt.client.names().count("anim"), 2)
        view.update(reaction=None, reaction_at=None)  # 反應過期：回到心情的動作
        clock.now += 30
        run(rt.tick())
        self.assertEqual(rt.client.calls[-1], ("anim", "点击回应-开心跃动"))
        self.assertEqual(rt.client.names().count("anim"), 3)

    def test_reaction_switch_off_keeps_old_behaviour(self):
        view = {"on": True, "category": "開心", "reaction": None, "reaction_at": None}
        rt, _, _, clock = runtime(mood=lambda sender: view)
        P.set_option(rt.db, "owner", "mood_react", "off")
        run(rt.tick())
        view.update(reaction="害羞", reaction_at=int(clock.now))
        for _ in range(3):
            clock.now += 30
            run(rt.tick())
        self.assertNotIn(("anim", "点击回应-害羞惊讶"), rt.client.calls)
        self.assertEqual(rt.client.names().count("anim"), 1)

    def test_calm_does_not_lock_next_mood(self):  # 平靜（空動作）不開始 mood_stay 計時
        view = {"on": True, "category": "平靜", "reaction": None, "reaction_at": None}
        rt, _, _, clock = runtime(mood=lambda sender: view)
        run(rt.tick())
        self.assertEqual(rt.client.names().count("anim"), 0)
        view["category"] = "開心"
        clock.now += 30  # 遠小於 mood_stay 10 分鐘
        run(rt.tick())
        self.assertIn(("anim", "点击回应-开心跃动"), rt.client.calls)
        view["category"] = "害羞"  # 有動作的心情照舊至少停 mood_stay
        clock.now += 30
        run(rt.tick())
        self.assertNotIn(("anim", "点击回应-害羞惊讶"), rt.client.calls)

    def test_reactions_rate_limited(self):  # 10 分鐘最多 3 次反應
        view = {"on": True, "category": "開心", "reaction": None, "reaction_at": None}
        rt, _, _, clock = runtime(mood=lambda sender: view)
        run(rt.tick())
        base = rt.client.names().count("anim")
        for i in range(5):
            clock.now += 30
            view.update(reaction="害羞", reaction_at=int(clock.now))
            run(rt.tick())
        self.assertEqual(rt.client.calls.count(("anim", "点击回应-害羞惊讶")), 3)
        for i, at in enumerate(list(rt.reacts)):  # 假裝 10 分鐘過了（真的跳 10 分鐘會碰到睡覺時段）
            rt.reacts[i] = at - 600
        clock.now += 30
        view.update(reaction="害羞", reaction_at=int(clock.now))
        run(rt.tick())
        self.assertEqual(rt.client.calls.count(("anim", "点击回应-害羞惊讶")), 4)
        self.assertGreaterEqual(base, 1)


class SharedQuota(unittest.TestCase):
    def ready(self):
        rt, model, _, _ = runtime()
        run(rt.tick())
        rt.tracker.state, rt.tracker.reason = "active", "input"
        return rt, model

    # test_line_proactive_blocks_bubble_before_model／test_bubble_uses_heartbeat_limits 已刪：
    # 泡泡要不要冒由閒時醒來的她決定（scheduler.pet_say → show_bubble），桌寵這邊不再擋 LINE 冷卻、時段、每日次數。
    def test_bubble_has_own_daily_count(self):
        """她決定放上桌寵的那句記 channel='pet'，不吃 LINE 的主動訊息次數和冷卻。"""
        rt, model = self.ready()
        self.assertEqual(run(rt.show_bubble("owner", "嗨，忙完了？")), "shown")
        self.assertEqual(model["write"], 0)
        rows = [tuple(r) for r in rt.db.execute("SELECT channel, kind FROM proactive_log")]
        self.assertEqual(rows, [("pet", "pet")])
        line_deliver.set_option(rt.db, "owner", "proactive_gap", "120")
        ok, _ = line_deliver.allow_proactive(rt.db, "owner", NOON + 60)
        self.assertTrue(ok)  # LINE 主動訊息不被泡泡擋


class BubbleRecord(unittest.TestCase):
    def ready(self, said):
        rt, model, _, _ = runtime()
        rt.said = said
        run(rt.tick())
        rt.tracker.state, rt.tracker.reason = "active", "input"
        return rt

    def test_bubble_goes_to_said(self):
        got = []

        async def said(sender, text):
            got.append((sender, text))
        rt = self.ready(said)
        run(rt.show_bubble("owner", "嗨，忙完了？"))
        self.assertEqual(got, [("owner", "嗨，忙完了？")])

    def test_standby_skips(self):
        got = []

        async def said(sender, text):
            got.append(text)
        rt = self.ready(said)
        rt.standby = lambda sender: True
        self.assertFalse(run(rt.remember_said(rt.cfg(), "owner", "嗨")))
        self.assertEqual(got, [])

    def test_said_failure_does_not_break_bubble(self):
        async def said(sender, text):
            raise RuntimeError("webui down")
        rt = self.ready(said)
        self.assertEqual(run(rt.show_bubble("owner", "嗨，忙完了？")), "shown")


class FakeWebui:
    """泡泡寫封存庫（context.record_turn），不經 Open WebUI。"""
    model = "deepseek-flash"

    def __init__(self):
        self.saved, self.context = [], self

    def record_turn(self, chat_id, user_id, prompt, answer_id, answer, ts=None):
        self.saved.append({"chat_id": chat_id, "prompt": prompt, "answer": answer})
        return True


class PetSaid(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(app.PET, {"runtime": SimpleNamespace(chat_id="desk-chat")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_records_into_line_chat_when_merged(self):
        db, web = database(), FakeWebui()
        self.assertTrue(run(app.pet_said(db, web, "owner", "嗨，忙完了？", lambda sender: False)))
        self.assertEqual(web.saved[0]["chat_id"], "line-chat")
        self.assertTrue(web.saved[0]["prompt"].startswith(app.line_reachout.PET_MARK))
        self.assertEqual(web.saved[0]["answer"], "嗨，忙完了？")

    def test_bubble_always_in_line_chat(self):
        """沒有「不併入」了，新開的對話記成共用的那段，桌面不另開一段。"""
        db, web = database(), FakeWebui()
        with db:
            db.execute("DELETE FROM chats")
        run(app.pet_said(db, web, "owner", "嗨", lambda sender: False))
        self.assertEqual(app.PET["runtime"].chat_id, "desk-chat")
        self.assertEqual([tuple(r) for r in db.execute("SELECT channel, chat_id FROM chats")],
                         [("line", web.saved[0]["chat_id"])])

    def test_chat_switches_gone_from_settings(self):
        names = {name for _, group, _ in panel.PET_GROUPS for name in group}
        for name in ("chat_memory", "chat_merge", "chat_save"):
            self.assertNotIn(name, P.SETTINGS)
            self.assertNotIn(name, names)

    def test_standby_or_unknown_writes_nothing(self):
        db, web = database(), FakeWebui()

        def broken(sender):
            raise RuntimeError("store gone")
        self.assertFalse(run(app.pet_said(db, web, "owner", "嗨", lambda sender: True)))
        self.assertFalse(run(app.pet_said(db, web, "owner", "嗨", broken)))  # 判斷不了＝當開著
        self.assertEqual(web.saved, [])


class Panels(unittest.TestCase):
    def test_new_settings_on_page(self):
        names = {name for _, group, _ in panel.PET_GROUPS for name in group}
        for name in ("mood_react", "model_side"):
            self.assertIn(name, names)
            self.assertIn(name, P.SETTINGS)
        voice = next(group for title, group, _ in panel.PET_GROUPS if "語音" in title)
        self.assertIn("model_side", voice)  # 控制頁把「語音」分組放在語音區
        self.assertEqual(P.SETTINGS["mood_react"][2], "on")

    def test_pet_state_renders_new_options(self):
        db = database()
        state = run(panel.pet_state(db, "owner", {}, {}))
        options = {o[0]: o for g in state["groups"] for o in g[1]}
        self.assertEqual(options["model_side"][3], "1568")
        self.assertIn(["1024", "1024 像素"], options["model_side"][2])
        self.assertNotIn("bubble_shared", options)


if __name__ == "__main__":
    unittest.main()

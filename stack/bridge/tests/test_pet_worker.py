"""桌寵背景工作（假 dsh-pet、假桌面、假模型）。
dsh-pet 沒開不影響、偵測 0 次模型呼叫、log 沒有程式名和原文、心情動畫、手動和 LINE 說法、
token 上限、選單、桌面對話。"""
import asyncio
import logging
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_inner  # noqa: E402
import line_pet_presence as P  # noqa: E402
import xl_idle  # noqa: E402
import line_pet_worker as W  # noqa: E402

MIN = 60
NOON = 1_800_000_000.0 - (1_800_000_000 % 86400) + 4 * 3600  # 台北 12:00 左右（UTC+8 的 04:00Z）
SECRET_APP = "secretgame.exe"
SECRET_TEXT = "這是他打的私人原文"


def run(coro):
    return asyncio.run(coro)


class FakeClient:
    def __init__(self, up=True):
        self.up = up
        self.info = None
        self.status = {"version": None}
        self.calls = []
        self.events = []

    def check(self, force=False):
        self.info = {"port": 1, "token": "t", "pid": 1} if self.up else None
        self.status = {"version": "0.4.9" if self.up else None}
        return self.up

    def menu(self, labels, owner="buddy", target=None):
        self.calls.append(("menu" if owner == "buddy" else "menu_tools", tuple(labels)))
        return {"ok": True}

    def ai_settings(self, base_url, key):
        self.calls.append(("ai_settings", base_url))
        return {"model": "buddy", "hasKey": True}

    def menu_events(self, wait_ms=0, owner="buddy"):
        if owner != "buddy":
            return []
        out, self.events = self.events, []
        return out

    def __getattr__(self, name):  # sleep / wake / broadcast / anim
        def call(*args):
            self.calls.append((name, *args))
            return {"ok": True}
        return call

    def names(self):
        return [c[0] for c in self.calls]


class Clock:
    def __init__(self, now=NOON):
        self.now = now

    def __call__(self):
        return self.now


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_inner.init(db)
    return db


def runtime(db=None, up=True, desk=None, mood=None, usage=None, write_text="嗨，忙完了？"):
    db = db or database()
    for name in ("self_act", "self_move", "self_idle"):  # 自己動另外測（test_pet_self_act.py）
        P.set_option(db, "owner", name, "off")
    # 打字中先不冒另外測（test_pet_reuse PauseBeforeBubble、test_g3d_pet）；假桌面 idle=0
    P.set_option(db, "owner", "bubble_pause", "off")
    desk = desk if desk is not None else {"seen": {"idle": 0, "app": SECRET_APP, "title": "", "locked": False,
                                                    "saver": False, "fullscreen": False}}
    model = {"write": 0, "answer": 0, "last": None}

    async def write(sender, situation, **how):
        model["write"] += 1
        model["last"] = situation
        model["how"] = how
        return write_text

    async def answer(sender, text, cfg, line):
        model["answer"] += 1
        return "我在喔"

    clock = Clock()
    rt = W.PetRuntime(db, lambda: "owner", client=FakeClient(up), probe=lambda titles: desk["seen"],
                      write=write, answer=answer, mood=mood, usage=usage or (lambda: {}),
                      starter=lambda: None, opener=lambda: True, clock=clock)
    return rt, model, desk, clock


class OffTest(unittest.TestCase):
    def test_n1_down_does_nothing(self):
        rt, model, _, _ = runtime(up=False)
        self.assertEqual(run(rt.tick()), [])
        self.assertFalse(rt.health()["reachable"])
        self.assertEqual(model, {"write": 0, "answer": 0, "last": None})
        self.assertEqual(rt.counts["reads"], 0)

    def test_master_switch_off(self):
        db = database()
        P.set_option(db, "owner", "pet_on", "off")
        rt, _, _, _ = runtime(db)
        self.assertEqual(run(rt.tick()), [])
        self.assertEqual(rt.client.calls, [])
        self.assertFalse(rt.health()["on"])


class TickTest(unittest.TestCase):
    def test_detection_never_calls_model(self):
        rt, model, desk, clock = runtime()
        for i in range(40):  # 20 分鐘在用、換程式、閒置
            desk["seen"] = {**desk["seen"], "idle": 0 if i < 20 else 30 * (i - 19), "app": f"app{i % 3}.exe"}
            clock.now += 30
            run(rt.tick())
        self.assertEqual(model["write"], 0)  # 都沒有「回來」或「忙完一段」
        self.assertIn("menu", rt.client.names())

    def test_back_bubble_and_sleep_wake(self):
        rt, model, desk, clock = runtime()
        clock.now = NOON
        run(rt.tick())
        desk["seen"] = {**desk["seen"], "locked": True}
        for _ in range(50):
            clock.now += 30
            run(rt.tick())
        desk["seen"] = {**desk["seen"], "locked": False, "idle": 0}
        clock.now += 30
        with self.assertLogs("line_pet", logging.INFO) as logs:
            run(rt.tick())
        self.assertIn("sleep", rt.client.names())
        self.assertIn("wake", rt.client.names())
        # 「他回來了」不叫模型、不冒泡泡，記成事實（xl_idle.pet_event）給閒時醒來的她
        self.assertEqual(model["write"], 0)
        self.assertEqual([c for c in rt.client.calls if c[0] == "broadcast"], [])
        self.assertIn("剛回來", xl_idle.pet_event(rt.db, clock.now)["what"])
        text = "\n".join(logs.output)
        self.assertNotIn(SECRET_APP, text)  # log 只有次數和原因代碼
        self.assertNotIn("嗨，忙完了", text)

    def test_bubble_only_notes_the_event(self):
        rt, model, _, _ = runtime()
        run(rt.tick())
        rt.tracker.state, rt.tracker.reason = "active", "input"
        self.assertEqual(run(rt.bubble(rt.cfg(), "owner", NOON, "他剛回來")), "他剛回來")
        self.assertEqual(model["write"], 0)
        self.assertEqual(xl_idle.pet_event(rt.db, NOON)["what"], "他剛回來")


class ManualTest(unittest.TestCase):
    def test_menu_labels(self):
        rt, _, _, _ = runtime()
        run(rt.tick())
        self.assertEqual(run(rt.on_menu("勿擾 2 小時")), "dnd")
        self.assertEqual(rt.health()["manual"]["minutes_left"], 120)
        self.assertEqual(run(rt.on_menu(W.AUTO)), "auto")
        self.assertEqual(run(rt.on_menu(W.TALK)), "talk")
        self.assertIsNone(run(rt.on_menu("別人的選單")))

    def test_no_duplicate_using_items(self):
        """「更多」裡不再有「我在用電腦／我離開一下」，用最上層的開始／結束用電腦。"""
        self.assertNotIn("我在用電腦", W.MENU)
        self.assertNotIn("我離開一下", W.MENU)
        self.assertIn(W.START, W.TOOLS)
        self.assertIn(W.STOP, W.TOOLS)

    def test_line_phrases_owner_only(self):
        rt, model, _, _ = runtime()
        self.assertIsNone(rt.heard("owner", "我出門了"))  # 她聽懂了用工具 desk 記
        self.assertIsNone(rt.heard("stranger", "勿擾 1 小時"))
        self.assertEqual(rt.tracker.manual["mode"], "auto")
        self.assertEqual(rt.heard("owner", "勿擾 1 小時"), ("dnd", 1))
        self.assertIsNone(rt.heard("owner", "今天天氣如何"))
        self.assertEqual(model["write"] + model["answer"], 0)


class MoodTest(unittest.TestCase):
    def test_mood_changes_anim_with_minimum_stay(self):
        view = {"on": True, "category": "開心"}
        rt, _, _, clock = runtime(mood=lambda sender: view)
        run(rt.tick())
        self.assertIn(("anim", "点击回应-开心跃动"), rt.client.calls)
        view["category"] = "害羞"

        def ticks(minutes):
            for _ in range(minutes * 2):
                clock.now += 30
                run(rt.tick())
        ticks(5)
        self.assertNotIn(("anim", "点击回应-害羞惊讶"), rt.client.calls)  # 還沒停滿 10 分鐘
        ticks(6)
        self.assertIn(("anim", "点击回应-害羞惊讶"), rt.client.calls)
        self.assertEqual(rt.client.names().count("anim"), 2)

    def test_unreadable_mood_keeps_idle(self):
        def broken(sender):
            raise RuntimeError("db gone")
        rt, _, _, _ = runtime(mood=broken)
        run(rt.tick())
        rt2, _, _, _ = runtime(mood=lambda sender: {"on": False, "category": "開心"})
        run(rt2.tick())
        for r in (rt, rt2):
            self.assertNotIn("anim", r.client.names())


class ChatTest(unittest.TestCase):
    def test_chat_shows_reply_without_logging_text(self):
        rt, model, _, _ = runtime()
        with self.assertLogs("line_pet", logging.INFO) as logs:
            reply = run(rt.chat(SECRET_TEXT))
        self.assertEqual(reply, "我在喔")
        self.assertEqual(model["answer"], 1)
        shown = [c[1] for c in rt.client.calls if c[0] == "broadcast"]
        self.assertEqual(shown, ["……", "我在喔"])
        self.assertNotIn(SECRET_TEXT, "\n".join(logs.output))

    def test_chat_failure_gives_soft_reply(self):
        rt, _, _, _ = runtime()

        async def boom(*args):
            raise RuntimeError("model down")
        rt.answer = boom
        self.assertIn("恍神", run(rt.chat("hi")))


class StandbySleepTest(unittest.TestCase):
    """桌寵暫停時，看起來就是在睡覺。"""

    def test_standby_mode_puts_pet_to_sleep_and_back(self):
        rt, model, desk, clock = runtime(mood=lambda sender: {"on": True, "category": "開心"})
        secret = {"on": True}
        rt.standby = lambda sender: secret["on"]
        reads = []
        rt.probe = lambda titles: reads.append(1) or desk["seen"]
        for _ in range(3):
            clock.now += 30
            self.assertEqual(run(rt.tick()), [])
        self.assertEqual(rt.client.names().count("sleep"), 1)  # 只睡一次
        self.assertEqual(reads, [])  # 連鍵鼠閒置都不讀
        self.assertNotIn("anim", rt.client.names())
        rt.tracker.state, rt.tracker.reason = "active", "input"
        self.assertIsNone(run(rt.bubble(rt.cfg(), "owner", clock.now, "他剛回來")))
        self.assertEqual(run(rt.reply("在嗎")), W.SLEEP_TALK)
        self.assertEqual(run(rt.on_tool(W.MURMUR)), W.MURMUR)
        self.assertEqual(run(rt.murmur("x")), "")
        self.assertEqual(model["write"] + model["answer"], 0)  # 一次模型都沒叫
        self.assertEqual([c[1] for c in rt.client.calls if c[0] == "broadcast"], [W.SLEEP_TALK])
        secret["on"] = False
        clock.now += 30
        run(rt.tick())
        self.assertIn("wake", rt.client.names())
        self.assertTrue(reads)
        self.assertEqual(run(rt.reply("在嗎")), "我在喔")

    def test_unknown_standby_state_counts_as_standby(self):
        rt, model, _, _ = runtime()

        def broken(sender):
            raise RuntimeError("db")
        rt.standby = broken
        self.assertTrue(rt.hushed())
        self.assertEqual(run(rt.reply("在嗎")), W.SLEEP_TALK)
        self.assertEqual(model["answer"], 0)


class ToolsMenuTest(unittest.TestCase):
    """右鍵內建項目改接夥伴；dsh-pet「對話」框設定指到 bridge；每個互動都講清楚來源。"""

    def tools_runtime(self, **tools):
        rt, model, desk, clock = runtime()
        rt.tools = tools
        run(rt.tick())
        return rt, model

    def test_tick_registers_tools_and_ai_settings(self):
        rt, _ = self.tools_runtime()
        self.assertIn(("menu_tools", W.TOOLS), rt.client.calls)
        self.assertIn(("ai_settings", W.BRIDGE_URL + "/pet/v1"), rt.client.calls)
        self.assertTrue(rt.tools_ok and rt.ai_ok)
        run(rt.tick())  # 已經成功就不重寫
        self.assertEqual(rt.client.names().count("ai_settings"), 1)

    def test_murmur_sleep_wake_go_through_buddy(self):
        rt, model = self.tools_runtime()
        self.assertEqual(run(rt.on_tool(W.MURMUR)), W.MURMUR)
        self.assertIn("右鍵選單點了「碎碎念」", model["last"])
        self.assertEqual(model["how"], {"long": False})  # 他自己點的：走大腦（右鍵選單附註），一兩句
        self.assertIn(("broadcast", "嗨，忙完了？"), [c[:2] for c in rt.client.calls])
        run(rt.on_tool(W.SLEEP))
        self.assertEqual(rt.tracker.manual["mode"], "away")
        self.assertIn("sleep", rt.client.names())
        run(rt.on_tool(W.WAKE))
        self.assertEqual(rt.tracker.manual["mode"], "auto")
        self.assertIn("叫醒", model["last"])

    def test_weather_balance_todo(self):
        async def weather(sender):
            return "- 台北明天：雨，18～22°C，降雨機率 80%。"

        async def balance(sender):
            return "DeepSeek 餘額：12.3 CNY"

        async def todo(sender):
            return "目前沒有提醒喔。"
        rt, model = self.tools_runtime(weather=weather, balance=balance, todo=todo)
        run(rt.on_tool(W.WEATHER))
        self.assertIn("查詢天氣", model["last"])
        self.assertIn("降雨機率 80%", model["last"])
        self.assertEqual(model["how"], {"long": True})
        run(rt.on_tool(W.BALANCE))
        run(rt.on_tool(W.TODO))
        shown = [c[1] for c in rt.client.calls if c[0] == "broadcast"]
        self.assertIn("DeepSeek 餘額：12.3 CNY", shown)
        self.assertIn("目前沒有提醒喔。", shown)
        self.assertIsNone(run(rt.on_tool("別的")))

    def test_stop_and_start_using_computer(self):
        """右鍵關掉後什麼都不讀，「開始用電腦」才恢復；設定存在資料庫（bridge 重開也記得）。"""
        rt, model = self.tools_runtime()
        reads = []
        rt.probe = lambda titles: reads.append(1) or {"idle": 0, "app": SECRET_APP, "title": "", "locked": False,
                                                      "saver": False, "fullscreen": False}
        run(rt.on_tool(W.STOP))
        self.assertIn("結束用電腦", model["last"])
        self.assertEqual(P.setting(rt.db, "owner", "using"), "off")
        self.assertEqual((rt.tracker.state, rt.tracker.reason), ("away", "off"))
        self.assertIn("sleep", rt.client.names())
        self.assertEqual(rt.client.names()[-1], "broadcast")  # 睡前那句還是放出來
        for _ in range(3):
            run(rt.tick())
        self.assertEqual(reads, [])  # 一次都沒讀桌面
        self.assertIsNone(rt.seen)
        bubbles = rt.counts["bubbles"]
        rt.clock.now += 3 * 3600  # 過了三小時才回來：自己按了開始，不再多冒「你離開了多久」
        run(rt.on_tool(W.START))
        self.assertEqual(P.setting(rt.db, "owner", "using"), "on")
        self.assertTrue(reads)
        self.assertNotEqual(rt.tracker.state, "away")
        self.assertIn("wake", rt.client.names())
        self.assertIn("開始用電腦", model["last"])
        self.assertEqual(rt.counts["bubbles"], bubbles)

    def test_broken_tool_says_so(self):
        async def boom(sender):
            raise RuntimeError("x")
        rt, _ = self.tools_runtime(balance=boom)
        run(rt.on_tool(W.BALANCE))
        self.assertIn("查不到", [c for c in rt.client.calls if c[0] == "broadcast"][-1][1])

    def test_reply_passes_voice_only_when_spoken(self):
        # 開口說的那一輪告訴大腦要念出來；打字的照舊（舊的 answer 簽名不帶 voice 也能用）
        rt, _ = self.tools_runtime()
        seen = []

        async def answer(sender, text, cfg, line, **extra):
            seen.append(extra)
            return "我在喔"
        rt.answer = answer
        run(rt.reply("你在嗎"))
        run(rt.reply("你在嗎", voice=True))
        self.assertEqual(seen, [{}, {"voice": True}])

    def test_reply_has_no_bubble_and_late_answer_bubbles(self):
        rt, model = self.tools_runtime()
        before = rt.client.names().count("broadcast")
        self.assertEqual(run(rt.reply("你在嗎")), "我在喔")
        self.assertEqual(rt.client.names().count("broadcast"), before)

        async def late():
            async def slow():
                return "晚到的答案"
            return await rt.show_later(asyncio.ensure_future(slow()))
        self.assertEqual(run(late()), "晚到的答案")
        self.assertIn("晚到的答案", [c[1] for c in rt.client.calls if c[0] == "broadcast"])


if __name__ == "__main__":
    unittest.main()

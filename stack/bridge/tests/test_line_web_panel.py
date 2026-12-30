"""夥伴設定頁：金鑰、讀狀態、各種開關與清單操作。不連 LINE、不連模型。"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from fastapi import HTTPException  # noqa: E402

import app  # noqa: E402
import line_care  # noqa: E402
import line_schedule  # noqa: E402
import line_voice  # noqa: E402
import line_control_page  # noqa: E402
import line_web_panel as P  # noqa: E402
import ob_brain  # noqa: E402
import web_boost  # noqa: E402
from test_line_care import CareWeb, FakeBooster  # noqa: E402

# 設定頁的 act 會直接改這些模組的開關（PAST_MODE、PAST_DETAIL…）。每個測試結束照原值還原，
# 不然同一個程序後面跑的測試（例如 test_memfix_history_batch）會吃到改過的值，單獨跑過、一起跑紅（順序依賴）。
# line_style.apply_guards 另外還會改 line_nightly、line_memcheck、line_slots、line_layered、line_month、
# line_memreuse 的開關，一起還原
FLAG_MODULES = ("line_guard", "line_style", "line_inner", "line_memory",
                "line_context", "line_topics", "web_boost", "line_nightly", "line_memcheck", "line_slots",
                "line_layered", "line_month", "line_memreuse")


def keep_flags(test):
    import importlib  # noqa: PLC0415
    saved = []
    for name in FLAG_MODULES:
        mod = importlib.import_module(name)
        saved.append((mod, {key: val for key, val in vars(mod).items()
                            if key.isupper() and isinstance(val, (str, int, float, bool, tuple, type(None)))}))

    def restore():
        for mod, values in saved:
            for key, val in values.items():
                setattr(mod, key, val)
    test.addCleanup(restore)


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    line_voice.init(db)
    P.init(db)
    return db


class Hooks(dict):
    def __init__(self):
        self.calls = []
        flags = {"deep": False, "work": False}

        async def remember(text):
            self.calls.append(("remember", text))
            return f"已記住：{text}"
        super().__init__(
            remember=remember,
            research_on=lambda s: flags["deep"], work_on=lambda s: flags["work"],
            set_research=lambda s, on: flags.update(deep=on), set_work=lambda s, on: flags.update(work=on),
            new_chat=lambda s: self.calls.append(("new_chat", s)))


def act(db, op, value=None, hooks=None, web=None):
    return asyncio.run(P.act(db, web or CareWeb(FakeBooster(1450)), "u1", {"op": op, "value": value},
                             hooks or Hooks()))


class KeyTests(unittest.TestCase):
    def test_key_is_stable_and_checked(self):
        db = database()
        key = P.key_for(db, "u1")
        self.assertEqual(len(key), 48)
        self.assertEqual(P.key_for(db, "u1"), key)
        self.assertEqual(P.sender_for(db, key), "u1")
        self.assertIsNone(P.sender_for(db, "0" * 48))
        self.assertIsNone(P.sender_for(db, None))

    def test_url_needs_an_open_door(self):
        db = database()
        for base, want in (("", None), ("https://abc.trycloudflare.com",
                                       f"https://abc.trycloudflare.com/panel#k={P.key_for(db, 'u1')}")):
            with mock.patch.object(P.panel_tunnel, "open_base", mock.AsyncMock(return_value=base)):
                self.assertEqual(asyncio.run(P.url_for(db, "u1")), want)

    def test_only_owner_key_is_accepted(self):
        db = database()
        db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
        db.execute("INSERT INTO owners VALUES ('line', 'u1')")
        stranger = P.key_for(db, "u2")
        owner = P.key_for(db, "u1")

        class Request:
            def __init__(self, key):
                self.headers = {"x-panel-key": key}
                self.app = type("A", (), {"state": type("S", (), {
                    "db": db, "channels": {"line": app.Channel("line", "s", "t", "", "p")}})})
        self.assertEqual(app.panel_sender(Request(owner)), "u1")
        for key in (stranger, "bad", ""):
            with self.assertRaises(HTTPException):
                app.panel_sender(Request(key))


class ActTests(unittest.TestCase):
    def setUp(self):
        keep_flags(self)

    def test_state_shape(self):
        db = database()
        state = asyncio.run(P.state(db, CareWeb(), "u1", Hooks()))
        for key in ("voice", "deep", "work", "models", "reminders", "alerts", "morning", "notify", "lookup", "deepcfg"):
            self.assertIn(key, state)
        self.assertNotIn("model", state)  # 她現在用哪個模型只有 brain 那一份
        self.assertEqual(state["voice"], "auto")
        self.assertEqual(len(state["notify"]), len(line_care.SWITCHES))

    def test_switches(self):
        db = database()
        hooks = Hooks()
        act(db, "voice", "auto", hooks)
        self.assertEqual(line_voice.mode(db, "line", "u1"), "auto")
        act(db, "deep", True, hooks)
        act(db, "work", True, hooks)
        state = asyncio.run(P.state(db, CareWeb(), "u1", hooks))
        self.assertTrue(state["deep"] and state["work"])
        act(db, "notify", {"key": "週報", "on": False}, hooks)
        self.assertFalse(line_care.enabled(db, "line", "u1", "weekly"))
        try:
            self.assertIn("7 天", act(db, "lookup_news_days", "7"))  # 設定頁「查資料」
            self.assertEqual(web_boost.STALE_NEWS_DAYS, 7)
        finally:
            web_boost.STALE_NEWS_DAYS = 14

    def test_persona_settings(self):  # 設定頁「說話的樣子」和自我記憶的兩個開關
        import line_guard
        import line_style
        db = database()
        state = asyncio.run(P.state(db, CareWeb(), "u1", Hooks()))["inner"]
        self.assertFalse({"casual_drop", "past_mode", "past_detail"} & set(state["style"]))  # 回覆不再被程式刪改
        self.assertIn("關掉", act(db, "style_cut_guard", "off"))
        self.assertIn("不認得", act(db, "style_past_mode", "log"))
        self.assertIn("不認得", act(db, "style_liked_min", "40"))
        state = asyncio.run(P.state(db, CareWeb(), "u1", Hooks()))["inner"]
        self.assertEqual(state["style"]["cut_guard"], "off")
        saved = line_guard.CUT_GUARD
        try:
            line_style.apply_guards(db, "u1")
            self.assertFalse(line_guard.CUT_GUARD)
        finally:
            line_guard.CUT_GUARD = saved

    def test_reminder_and_alert_lists(self):
        db = database()
        with db:
            db.execute("INSERT INTO reminders (channel, sender, text, due, created_at) "
                       "VALUES ('line','u1','繳電話費',4102444800,0)")
        self.assertEqual(P.reminders(db, "u1")[0]["text"], "繳電話費")
        self.assertIn("取消了", act(db, "remind_del", 1))
        self.assertEqual(P.reminders(db, "u1"), [])
        self.assertIn("台積電 漲到 2400", act(db, "alert_add", "台積電 2400"))
        self.assertEqual(P.alerts(db, "u1")[0]["text"], "台積電 漲到 2400")
        self.assertNotIn("傳「", act(db, "alert_add", "台積電 2400"))
        act(db, "alert_del", 1)
        self.assertEqual(len(P.alerts(db, "u1")), 1)

    def test_morning(self):
        db = database()
        act(db, "morning", "on 06:45")
        row = line_schedule.morning_row(db, "line", "u1")
        self.assertEqual((row["enabled"], row["at"]), (1, "06:45"))
        act(db, "morning_city", "高雄")
        act(db, "morning_watch", "2330 美元")
        state = asyncio.run(P.state(db, CareWeb(), "u1", Hooks()))
        self.assertEqual(state["morning"]["city"], "高雄")
        self.assertEqual(state["morning"]["watch"], "2330 美元")
        act(db, "morning", "off")
        self.assertFalse(line_schedule.morning_row(db, "line", "u1")["enabled"])

    def test_remember_goes_through_hook(self):
        hooks = Hooks()
        self.assertIn("已記住", act(database(), "remember", "我對花生過敏", hooks))
        self.assertIn("先輸入", act(database(), "remember", "", hooks))

    def test_page_has_no_server_side_key(self):
        self.assertIn("X-Panel-Key", line_control_page.PAGE)
        self.assertIn("location.hash", line_control_page.PAGE)


class FakeOptions:
    levels = ("none", "low", "high")
    default = "none"


class FakeWebui:
    model = "deepseek-flash"

    def __init__(self):
        self.items = [{"id": "m1", "content": "他對花生過敏", "updated_at": 2},
                      {"id": "m2", "content": "他住青嵐", "updated_at": 1}]

    async def reasoning_options(self, model, refresh=False):
        return FakeOptions()

    async def memories(self):
        return list(self.items)

    async def delete_memory(self, ident):
        self.items = [m for m in self.items if m["id"] != ident]


class FakeDsh:
    deepseek_key = True

    def __init__(self, busy=False):
        self.busy = busy

    async def config(self):
        return {"ready": True, "busy": self.busy, "model": "flash", "effort": "high",
                "models": [{"id": "flash", "name": "Flash"}, {"id": "pro", "name": "Pro"}],
                "efforts": ["off", "low", "high", "max"]}

    async def profile(self, name="main"):
        return {"model": "claude-haiku-5-5", "effort": "high"}

    async def keys(self):
        return {"anthropic": True, "deepseek": self.deepseek_key}


class AllSettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        keep_flags(self)
        self.db = database()
        self.db.execute("CREATE TABLE IF NOT EXISTS model_preferences (channel TEXT, sender TEXT, model TEXT, "
                        "PRIMARY KEY (channel, sender))")
        self.db.execute("CREATE TABLE IF NOT EXISTS reasoning_preferences (channel TEXT, sender TEXT, model TEXT, "
                        "effort TEXT, PRIMARY KEY (channel, sender, model))")
        self.web, self.dsh = FakeWebui(), FakeDsh()
        self.hooks = app.panel_hooks(self.db, self.web, self.dsh)

    async def run_act(self, op, value):
        return await P.act(self.db, self.web, "u1", {"op": op, "value": value}, self.hooks)

    def options(self):
        """這個測試自己的 options.json（不碰正式的）。"""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": os.path.join(folder.name, "options.json")})
        patch.start()
        self.addCleanup(patch.stop)

    async def test_only_missing_keys_and_unsupported_efforts_are_refused(self):
        self.options()
        self.dsh.deepseek_key = False
        self.assertIn("要先存 DeepSeek 金鑰", await self.run_act("brain_model", "deepseek-flash"))
        self.assertIn("只有低、中、高", await self.run_act("brain_effort", "max"))
        self.assertEqual(ob_brain.picked(), {})
        # 正常的都要能過：有金鑰的 DeepSeek、她正在做事時換、讀不到金鑰狀態時換、Haiku 選中
        self.dsh.deepseek_key, self.dsh.busy = True, True
        self.assertIn("背景開好就換過去", await self.run_act("brain_model", "deepseek-flash"))
        self.assertIn("中", await self.run_act("brain_model", "claude-haiku-5-5")
                      and await self.run_act("brain_effort", "medium"))
        hooks = app.panel_hooks(self.db, self.web, None)
        self.assertIn("背景開好就換過去", await hooks["set_brain"]("model", "deepseek-flash"))
        self.assertIsNone(await hooks["dsh_state"]())

    async def test_picking_clears_the_sticky_backup(self):
        """Claude 出錯時記著的「先用 DeepSeek」：他自己換了大腦就不算了。"""
        self.options()
        with mock.patch.object(app.xl_guard, "note_main_ok") as cleared:
            await self.run_act("brain_effort", "xhigh")  # 沒換成：不清
            self.assertEqual(cleared.call_count, 0)
            await self.run_act("brain_effort", "low")
            self.assertEqual(cleared.call_count, 1)

    async def test_memory_list_and_delete(self):
        items = await self.hooks["memories"]()
        self.assertEqual([m["id"] for m in items], ["m1", "m2"])  # newest first
        self.assertIn("找不到", await self.run_act("memory_del", "zz"))
        self.assertIn("刪掉", await self.run_act("memory_del", "m1"))
        self.assertEqual([m["id"] for m in await self.hooks["memories"]()], ["m2"])

    async def test_state_has_every_section(self):
        result = await P.state(self.db, self.web, "u1", {**Hooks(), **{
            k: self.hooks[k] for k in ("brain", "dsh_state", "memories")}})
        for key in ("brain", "dsh", "memories", "voice", "deep", "work", "models", "reminders", "alerts",
                    "morning", "notify"):
            self.assertIn(key, result)


if __name__ == "__main__":
    unittest.main()

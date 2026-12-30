"""沒有 Open WebUI 時，指令、聽寫、設定頁、模型清單都還能用。

只用假物件和記憶體 DB；不連網、不連 DSH、不打 18300。"""
from __future__ import annotations

import asyncio
import inspect
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app  # noqa: E402
import line_pet_history  # noqa: E402
import line_web_panel  # noqa: E402
import transport  # noqa: E402
import xl_commands  # noqa: E402
import xl_base  # noqa: E402
from test_g19_http_smoke import OWNER, ManualStateMixin, client  # noqa: E402


def refuse():
    """一碰就記下來的 http：沒有 Open WebUI 時不應該有人打它。"""
    return SimpleNamespace(post=mock.AsyncMock(side_effect=AssertionError("Open WebUI was called")),
                           request=mock.AsyncMock(side_effect=AssertionError("Open WebUI was called")))


class CommandsWithoutOpenWebUI(unittest.TestCase):
    def test_no_command_asks_for_open_webui(self):
        self.assertEqual([c.id for c in xl_commands.TABLE if "webui" in c.needs], [])

    def test_the_terminal_test_command_is_gone(self):
        """/test 只靠 Open WebUI 的 Open Terminal：跟著退場；/ui（提醒卡、語音卡）留著。"""
        self.assertNotIn("test_repo", [c.id for c in xl_commands.TABLE])
        self.assertIsNotNone(xl_commands.match("/ui remind"))


class TranscribeWithoutOpenWebUI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".m4a")
        os.write(handle, b"m4a-bytes")
        os.close(handle)
        self.addCleanup(os.remove, self.path)
        self.http = refuse()
        self.host = xl_base.Host(self.http)

    async def test_fish_still_hears_him(self):
        fish = SimpleNamespace(ready=lambda: True, asr=mock.AsyncMock(return_value={"text": "今天好累"}))
        with mock.patch.dict(app.FISH, {"client": fish, "plan": lambda: {"asr_on": "on"}}):
            self.assertEqual(await app.transcribe(self.host, self.path, "audio/m4a"), "今天好累")

    async def test_fish_down_gives_empty_text_without_calling_open_webui(self):
        with mock.patch.dict(app.FISH, {"client": None, "plan": lambda: {}}):
            self.assertEqual(await app.transcribe(self.host, self.path, "audio/m4a"), "")
        self.http.post.assert_not_awaited()


CATALOG = [{"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5"}, {"id": "deepseek-flash", "name": "DeepSeek Flash"}]


class Dsh:
    def __init__(self, up=True):
        self.up = up

    async def config(self):
        return {"ready": True, "model": "claude-haiku-5-5", "models": CATALOG} if self.up else None

    async def health(self):
        return {"ready": True, "model": "claude-haiku-5-5"} if self.up else None

    async def profile(self, name="main"):  # GET /profiles 的 main
        return {"name": name, "model": "claude-main-x", "effort": "high"} if self.up else None


class ModelListFromDsh(ManualStateMixin, unittest.TestCase):
    """模型清單來自 DSH 目錄；Open WebUI 停著（Host 一問就丟例外）也列得出來、換得了。"""

    def setUp(self):
        super().setUp()
        self.host = xl_base.Host(refuse())

    def hooks(self, up=True):
        return app.panel_hooks(self.db, self.host, Dsh(up))

    def say(self, prompt, up=True):
        job = {"sender": OWNER, "prompt": prompt, "sent_at": 1, "received_at": 1, "reply": "r", "event_id": "e"}
        return asyncio.run(app.process(self.db, None, self.host, Dsh(up), app.app.state.channels["line"], job, "t"))

    def test_panel_lists_models_and_shows_the_main_profile(self):
        self.assertNotIn("models", self.hooks())  # 清單直接看 ob_brain.MODELS；現在用哪個只有 brain 那一份
        brain = asyncio.run(self.hooks()["brain"](OWNER))
        self.assertTrue(brain["line"].startswith("她現在用的模型：claude-main-x"), brain)

    def test_panel_has_no_switch_any_more(self):
        """舊的 model 動作不認得、不寫 model_preferences（換模型走 brain_model）。"""
        hooks = self.hooks()
        self.assertNotIn("set_model", hooks)
        self.assertNotIn("set_reasoning", hooks)
        said = asyncio.run(line_web_panel.act(self.db, self.host, OWNER, {"op": "model", "value": "deepseek-flash"}, hooks))
        self.assertIn("不認得", said)
        self.assertEqual(self.db.execute("SELECT count(*) FROM model_preferences").fetchone()[0], 0)

    def test_dsh_down_says_unreadable(self):
        self.assertIn("讀不到", asyncio.run(self.hooks(up=False)["brain"](OWNER))["line"])

    def test_slash_model_commands(self):
        for prompt in ("/model deepseek-flash", "/models", "/model no-such-model"):
            answer = str(self.say(prompt))
            self.assertIn("她的大腦", answer, prompt)
            self.assertNotIn("Open WebUI", answer, prompt)
        self.assertEqual(self.db.execute("SELECT count(*) FROM model_preferences").fetchone()[0], 0)


class PetChatsFromArchive(ManualStateMixin, unittest.TestCase):
    def post(self):
        key = line_web_panel.key_for(self.db, OWNER)

        async def scenario():
            async with client() as c:
                return await c.post("/panel/api/pet_chats", json={"n": 5}, headers={"x-panel-key": key})
        return asyncio.run(scenario()).json()

    def test_reads_the_archive_not_open_webui(self):
        self.db.execute("INSERT INTO chats (channel, sender, chat_id) VALUES ('line', ?, 'chat-1')", (OWNER,))
        turns = [{"role": "user", "content": line_pet_history.MARK + "你好", "timestamp": 1},
                 {"role": "assistant", "content": "嗨", "timestamp": 2}]
        context = SimpleNamespace(recent_turns=mock.Mock(return_value=turns))
        app.app.state.webui = xl_base.Host(refuse(), context=context)
        data = self.post()
        self.assertTrue(data["ok"])
        self.assertEqual([(x["said"], x["reply"]) for x in data["items"]], [("你好", "嗨")])
        context.recent_turns.assert_called_once_with("chat-1", line_pet_history.SCAN)

    def test_no_chat_yet_is_empty_not_an_error(self):
        app.app.state.webui = xl_base.Host(refuse(), context=SimpleNamespace(recent_turns=lambda c, n: []))
        self.assertEqual(self.post(), {"items": [], "counts": {"chats": 0, "bubbles": 0}, "ok": True})


class EverythingUsesTheHost(ManualStateMixin, unittest.TestCase):
    """lifespan 把功能宿主交給每一條背景工作和設定頁；沒有 Open WebUI 也有語音引擎、查資料。"""

    def test_lifespan_hands_out_the_host(self):
        source = inspect.getsource(app.lifespan)
        self.assertIn("app.state.webui = host", source)
        self.assertNotIn("if webui:", source)
        for call in ("worker(db, http, channels, host, dsh)", "start(app, db, http, channels, host, dsh_url)",
                     "pet_runtime(db, host,", "desk_runtime(db, host,", "gpu_guard_task(db, channels, host)"):
            self.assertIn(call, source)

    def test_line_chat_says_where_she_is_instead_of_retry(self):
        """LINE 的一般聊天跟著 Open WebUI 退場：說去哪找她，不是「再試一次」。"""
        host = xl_base.Host(refuse())
        job = {"sender": OWNER, "prompt": "今天好累", "sent_at": 1, "received_at": 1, "reply": "r", "event_id": "e"}
        answer = asyncio.run(app.process(self.db, None, host, None, app.app.state.channels["line"], job, "t"))
        self.assertIn("Discord", str(answer))

    def test_deep_research_uses_the_dsh_researcher(self):
        host = xl_base.Host(refuse())
        cfg = {"seconds": 60, "tools": 5, "ratio": 50, "recheck": False}
        with mock.patch.object(app.deep_dsh, "available", mock.AsyncMock(return_value=True)), \
                mock.patch.object(app.deep_dsh, "run", mock.AsyncMock(return_value=("報告", {}))) as run, \
                mock.patch.object(app.deep_dsh, "footnote", return_value=""):
            answer = asyncio.run(app.answer_research(host, "m", "題目", None, cfg))
        run.assert_awaited_once()
        self.assertIn("報告", str(getattr(answer, "text", answer)))

    def test_deep_research_without_any_engine_says_so(self):
        host = xl_base.Host(refuse())
        cfg = {"seconds": 60, "tools": 5, "ratio": 50, "recheck": False}
        with mock.patch.object(app.deep_dsh, "available", mock.AsyncMock(return_value=False)):
            answer = asyncio.run(app.answer_research(host, "m", "題目", None, cfg))
        self.assertIn("可以晚點再試", str(answer))


class OnlyADiscordOwner(ManualStateMixin, unittest.TestCase):
    """LINE 退場後 owners 沒有 'line' 那列、只有 Discord 配對：設定頁、心情、狀態卡照樣找得到他；
    存在 'line' 名下的既有設定（channel='line' 的列）一條都不會變成讀不到。"""

    def setUp(self):
        super().setUp()
        self.db = app.app.state.db
        line = app.app.state.channels["line"]
        self.channels = {"line": app.Channel("line", line.secret, line.token, "", "")}
        app.app.state.channels = self.channels
        self.db.execute("DELETE FROM owners")
        transport.link(self.db, OWNER, "discord", "900000000000000001")
        self.enterContext(mock.patch.dict(app.DISCORD, {"channels": self.channels}))

    def test_discord_owner_is_found_everywhere(self):
        self.assertIsNone(app.line_owner(self.db, self.channels["line"]))
        self.assertEqual(app.home_owner(self.db, self.channels), OWNER)
        self.assertEqual(app.discord_principal(self.db), OWNER)

    def test_line_row_still_wins_when_present(self):
        self.db.execute("INSERT INTO owners VALUES ('line', 'U-line')")
        self.assertEqual(app.home_owner(self.db, self.channels), "U-line")

    def test_nobody_paired_is_nobody(self):
        self.db.execute("DELETE FROM transports")
        self.assertIsNone(app.home_owner(self.db, self.channels))

    def test_panel_opens_for_the_discord_owner_only(self):
        async def post(sender):
            async with client() as c:
                return (await c.post("/panel/api/pet_chats", json={"n": 5},
                                     headers={"x-panel-key": line_web_panel.key_for(self.db, sender)})).status_code
        self.assertEqual(asyncio.run(post(OWNER)), 200)
        self.assertEqual(asyncio.run(post("U-other")), 403)

    def test_existing_line_rows_are_still_read(self):
        self.db.execute("INSERT OR REPLACE INTO model_preferences VALUES ('line', ?, 'old-model')", (OWNER,))
        self.db.execute("INSERT OR REPLACE INTO reasoning_preferences VALUES ('line', ?, 'old-model', 'high')", (OWNER,))
        self.assertEqual(app.home("discord"), "line")
        self.assertEqual(app.home("pet"), "line")
        hooks = app.panel_hooks(self.db, xl_base.Host(refuse()))
        # 以前每個帳號各自選的模型：只剩舊列，沒有人讀了；狀態欄寫她真正用的（main profile）
        self.assertNotIn("old-model", app.discord_status_text(self.db, OWNER, ("claude-main-x", None)))
        hooks["set_research"](OWNER, True)
        self.assertTrue(hooks["research_on"](OWNER))
        row = self.db.execute("SELECT channel FROM research_preferences WHERE sender=?", (OWNER,)).fetchone()
        self.assertEqual(row[0], "line")

    def test_no_hard_coded_home_left(self):
        root = Path(app.__file__).parent
        for name in ("app.py", "line_reachout.py"):
            source = (root / name).read_text("utf-8")
            self.assertEqual(re.findall(r"channel='line'|VALUES \('line'|enabled\(db, [\"']line[\"']", source), [], name)


class NoOpenWebUIInThePages(unittest.TestCase):
    """給他看的字不再叫他去看 Open WebUI（記憶那幾行不在這裡查）。"""

    def test_pages(self):
        import line_control_page  # noqa: PLC0415
        page = line_control_page.PAGE
        left = [line.strip()[:80] for line in page.splitlines() 
                if "Open WebUI" in line and not re.search("記憶|網頁上的副本", line)]
        self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main()

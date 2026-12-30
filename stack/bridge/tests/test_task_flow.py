"""LINE 指令層的路由測試（一般聊天與交辦只回 LINE_CHAT_OFF，見 test_mood_route）；假物件給其他測試共用。

執行（在 repo 根）：

    python -I -m unittest discover -s stack/bridge/tests -p test_task_flow.py

只用假物件與記憶體 DB，不連 18791／18792／3000、不呼叫 LINE API、不碰正式 DB。
"""

import asyncio
import re
import sys
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_menu  # noqa: E402


class FakeRow(dict):
    """模擬 sqlite3.Row 的欄位取值（app 只用 row["name"]）。"""


class FakeCursor:
    def __init__(self, row=None):
        self._row = row

    def fetchone(self):
        return self._row


class FakeDB:
    """只實作 app.process／answer_dsh 會用到的 SQL；不做真實連線。"""

    def __init__(self):
        self.chats = {}
        self.sessions = {}
        self.models = {}
        self.reasoning = {}
        self.work = {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=()):
        text = " ".join(sql.split()).upper()
        params = tuple(params)
        if text.startswith("SELECT CHAT_ID FROM CHATS"):
            value = self.chats.get(params)
            return FakeCursor(FakeRow(chat_id=value) if value else None)
        if "INTO CHATS" in text:
            self.chats[params[:2]] = params[2]
            return FakeCursor()
        if text.startswith("DELETE FROM CHATS"):
            self.chats.pop(params, None)
            return FakeCursor()
        if "FROM WORK_PREFERENCES" in text:
            value = self.work.get(params)
            return FakeCursor(FakeRow(enabled=value) if value is not None else None)
        if "INTO WORK_PREFERENCES" in text:
            self.work[params[:2]] = params[2]
            return FakeCursor()
        if "INTO DSH_SESSIONS" in text:
            self.sessions[params[:2]] = params[2]
            return FakeCursor()
        if "FROM DSH_SESSIONS" in text:
            value = self.sessions.get(params)
            return FakeCursor(FakeRow(session_id=value) if value else None)
        if text.startswith("DELETE FROM DSH_SESSIONS"):
            self.sessions.pop(params, None)
            return FakeCursor()
        if "INTO MODEL_PREFERENCES" in text:
            self.models[params[:2]] = params[2]
            return FakeCursor()
        if "FROM MODEL_PREFERENCES" in text:
            value = self.models.get(params)
            return FakeCursor(FakeRow(model=value) if value else None)
        if "INTO REASONING_PREFERENCES" in text:
            self.reasoning[params[:3]] = params[3]
            return FakeCursor()
        if "FROM REASONING_PREFERENCES" in text:
            value = self.reasoning.get(params)
            return FakeCursor(FakeRow(effort=value) if value else None)
        return FakeCursor()


class FakeWebUI:
    model = "deepseek-flash"

    def __init__(self):
        self.context = None
        self.terminal = None
        self.host_terminal = ""
        self.answers = []
        self.records = []
        self.deleted = []
        self.host_calls = 0

    async def answer(self, chat_id, title, prompt, test_repo, save_chat, **kwargs):
        self.answers.append({"chat_id": chat_id, "title": title, "prompt": prompt,
                             "test_repo": test_repo, "kwargs": kwargs, "save_chat": save_chat})
        return "OWUI:" + prompt

    async def record_exchange(self, chat_id, title, prompt, answer, model=None, save_chat=None):
        self.records.append({"chat_id": chat_id, "title": title, "prompt": prompt,
                             "answer": answer, "model": model})

    async def memories(self):
        return []

    async def delete_memory(self, ident):
        self.deleted.append(ident)

    async def reasoning_options(self, model, refresh=False):
        return None

    async def available_models(self):
        return ["deepseek-flash"]

    async def host_online(self):
        self.host_calls += 1
        return False


GATE_BLOCK_RE = re.compile(r"\A【本輪授權[^\n]*\n(?:- [^\n]*\n)*")


def user_part(prompt):
    """去掉橋接加的【本輪授權】區塊和結尾附註，只留使用者那段。"""
    return GATE_BLOCK_RE.sub("", prompt.split("\n\n（橋接附註", 1)[0])


class FakeDsh:
    def __init__(self):
        self.calls = []

    async def task(self, prompt, session_id, *, context=None, files=None, timeout=900):
        if files:  # by-path attachments: capture the bytes now, the bridge deletes them afterwards
            files = [dict(item, data=open(item["path"], "rb").read()) if "path" in item else item
                     for item in files]
        self.calls.append({"prompt": prompt, "session_id": session_id,
                           "context": context, "timeout": timeout, "files": files})
        return "DSH:" + user_part(prompt)


class TaskFlowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        line_menu.reset_pending()
        self.db = FakeDB()
        self.webui = FakeWebUI()
        self.dsh = FakeDsh()
        self.channel = app.Channel("line", "secret", "token", "owner-1", "pairing-1234567890")

    def tearDown(self):
        line_menu.reset_pending()

    def job(self, prompt):
        now = time.time()
        return {"sender": "u1", "prompt": prompt, "sent_at": now,
                "received_at": now, "reply": "reply-token"}

    async def run_process(self, prompt):
        return await app.process(self.db, None, self.webui, self.dsh,
                                 self.channel, self.job(prompt), "title")

    async def test_pc_prompts_return_guidance_without_host_path(self):
        for prompt in ("/pc", "/pc-control on", "/pc 幫我截圖"):
            answer = await self.run_process(prompt)
            self.assertEqual(answer, app.PC_GUIDANCE, prompt)
        self.assertEqual(self.webui.host_calls, 0)
        self.assertEqual(self.dsh.calls, [])
        self.assertIn("交辦工作", app.PC_GUIDANCE)
        self.assertIn("工作模式", app.PC_GUIDANCE)

    async def test_memory_forget_returns_guidance_without_deleting(self):
        answer = await self.run_process("/memory forget abc12345")
        self.assertIn("還沒動任何東西", answer)  # 改成真的去找；找不到就照實說、什麼都不刪
        self.assertEqual(self.webui.deleted, [])
        self.assertEqual(self.dsh.calls, [])

    async def test_new_session_command_keeps_existing_session(self):
        self.db.sessions[("line", "u1")] = "line-existing"
        answer = await self.run_process("/dsh new")
        self.assertIn("工作階段會自動延續", answer)
        self.assertEqual(self.db.sessions[("line", "u1")], "line-existing")
        self.assertEqual(self.dsh.calls, [])

    async def test_task_prompt_is_single_use_then_slash_clears(self):
        line_menu.set_pending("line", "u1", "task")
        await self.run_process("/help")
        self.assertIsNone(line_menu.pop_pending("line", "u1"))
        self.assertEqual(self.dsh.calls, [])


if __name__ == "__main__":
    unittest.main()

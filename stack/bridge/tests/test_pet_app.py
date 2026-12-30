"""bridge 端的桌寵接線。
桌面對話的開關：保存關＝不寫 chats、不更新內在狀態；保存開＝走夥伴正常回話。

/pet/chat 權杖、/health 的 pet 欄、設定頁桌寵區。不連模型、不連 dsh-pet。"""
import asyncio
import json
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
import her_name  # noqa: E402
import line_inner  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_pet_worker  # noqa: E402
import line_web_panel as panel  # noqa: E402

from fastapi import HTTPException  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def database(chat_id="line-chat"):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE chats (channel TEXT NOT NULL, sender TEXT NOT NULL, chat_id TEXT NOT NULL,
                            PRIMARY KEY(channel, sender));
        CREATE TABLE model_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL, model TEXT NOT NULL,
                                        PRIMARY KEY(channel, sender));
    """)
    if chat_id:
        db.execute("INSERT INTO chats VALUES ('line', 'u', ?)", (chat_id,))
    line_inner.init(db)
    return db


class FakeWebui:
    def __init__(self, standby_on=False):
        self.model = "deepseek-flash"
        self.calls = []
        self.standby = SimpleNamespace(store=SimpleNamespace(active=lambda sender, now=None: standby_on))
        self.context = None

    async def answer(self, chat_id, title, text, flag, save_chat, **kw):
        self.calls.append({"chat_id": chat_id, "text": text, **kw})
        save_chat("new-chat-id")
        return f"{her_name.HER}：好呀"


def cfg(**over):
    return {"chat_memory": "on", "chat_merge": "on", "chat_save": "on", **over}


class FakeHost:
    """假的 xl-host：收到一則就放一個泡泡回 channel="pet"。"""

    def __init__(self, reply=f"{her_name.HER}：好呀"):
        self.events, self.acks, self.reply = [], [], reply

    async def receive(self, event):
        self.events.append(event)
        return {"ok": True, "request_id": "xlh-pet-" + event["message_id"], "author": "owner", "queued": 1}

    async def take_channel(self, channel, wait):
        if not self.events:
            return [], []
        rid = "xlh-pet-" + self.events[-1]["message_id"]
        if any(key == rid for key, _ok, _result in self.acks):
            return [], []
        return [{"key": rid, "request_id": rid, "seq": 0, "total": 1, "text": self.reply}], []

    async def ack(self, key, ok, result=None):
        self.acks.append((key, ok, result))


class PetReplyTest(unittest.TestCase):
    """桌面對話走大腦 xl-host channel="pet"（和 Discord 同一個主會話）。
    記憶、模型路線都在大腦裡。"""

    def setUp(self):
        import xl_pet  # noqa: PLC0415
        xl_pet.reset()
        self.addCleanup(xl_pet.reset)

    def test_reply_goes_to_pet_channel_with_pet_note(self):
        db, host = database(), FakeHost()
        self.assertEqual(run(app.pet_reply(db, host, "u", "嗨", "他在用 code.exe。")), "好呀")  # 去掉「夥伴：」
        event = host.events[0]
        self.assertEqual((event["channel"], event["sender"], event["text"]), ("pet", "u", "嗨"))
        self.assertIn(app.line_reachout.pet_note("他在用 code.exe。"), event["hint"])
        self.assertEqual([ok for _key, ok, _r in host.acks], [True])

    def test_voice_turn_uses_voice_note(self):
        db, host = database(), FakeHost()
        run(app.pet_reply(db, host, "u", "嗨", "", voice=True))
        self.assertIn(app.line_reachout.pet_note(voice=True), host.events[0]["hint"])

    def test_standby_mode_never_asks(self):
        db, host = database(), FakeHost()
        self.assertEqual(run(app.pet_reply(db, host, "u", "嗨", standby=lambda sender: True)),
                         line_pet_worker.SLEEP_TALK)
        self.assertEqual(host.events, [])


def request(path="/pet/chat", token="", body=None):
    from starlette.requests import Request

    raw = json.dumps(body if body is not None else {}).encode()
    headers = [(b"content-type", b"application/json")] + ([(b"x-pet-token", token.encode())] if token else [])

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request({"type": "http", "method": "POST", "path": path, "headers": headers, "query_string": b"",
                    "server": ("127.0.0.1", 18791), "scheme": "http", "root_path": ""}, receive)


class ChatEndpointTest(unittest.TestCase):
    def test_token_required(self):
        runtime = SimpleNamespace(chat_token="right", chat=mock.AsyncMock(return_value="ok"))
        with mock.patch.dict(app.PET, {"runtime": runtime, "chats": set()}):
            for token in ("", "wrong"):
                with self.assertRaises(HTTPException) as caught:
                    run(app.pet_chat(request(token=token, body={"text": "hi"})))
                self.assertEqual(caught.exception.status_code, 403)

            async def good():
                result = await app.pet_chat(request(token="right", body={"text": "  你  在嗎 "}))
                await asyncio.gather(*list(app.PET["chats"]))
                return result
            self.assertEqual(run(good()), {"ok": True})
            runtime.chat.assert_awaited_once_with("你 在嗎")
            self.assertEqual(run(app.pet_chat(request(token="right", body={"text": "   "}))), {"ok": False})

    def test_no_runtime_is_forbidden(self):
        with mock.patch.dict(app.PET, {"runtime": None}):
            with self.assertRaises(HTTPException):
                run(app.pet_chat(request(token="x", body={"text": "hi"})))


def bearer(path, token, body):
    from starlette.requests import Request

    raw = json.dumps(body).encode()
    headers = [(b"content-type", b"application/json")] + (
        [(b"authorization", ("Bearer " + token).encode())] if token else [])

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request({"type": "http", "method": "POST", "path": path, "headers": headers, "query_string": b"",
                    "server": ("127.0.0.1", 18791), "scheme": "http", "root_path": ""}, receive)


def said(text, extra=""):
    return {"model": "buddy", "messages": [{"role": "system", "content": "dsh-pet 自己的人設"},
                                             {"role": "user", "content": text + extra}]}


class PetOpenAiTest(unittest.TestCase):
    """dsh-pet 內建「對話」框：OpenAI 相容 /pet/v1，回話走夥伴。"""

    def setUp(self):
        self.rt = SimpleNamespace(chat_token="right", reply=mock.AsyncMock(return_value="我在喔"),
                                  murmur=mock.AsyncMock(return_value="嗯……好睏"),
                                  show_later=mock.AsyncMock(return_value="晚到"))
        patch = mock.patch.dict(app.PET, {"runtime": self.rt, "chats": set()})
        patch.start()
        self.addCleanup(patch.stop)

    def test_last_text_strips_n1_suffixes(self):
        self.assertEqual(app.pet_last_text(said("你在嗎", "\n\n[配图] 可以用的圖：a,b")), "你在嗎")
        self.assertEqual(app.pet_last_text(said("你在嗎", "\n\n[动作] wave")), "你在嗎")
        parts = {"messages": [{"role": "user", "content": [{"type": "text", "text": "早"},
                                                             {"type": "image_url", "image_url": {}}]}]}
        self.assertEqual(app.pet_last_text(parts), "早")
        self.assertEqual(app.pet_last_text({"messages": "x"}), "")
        self.assertEqual(len(app.pet_last_text(said("長" * 5000))), 2000)

    def test_bearer_required(self):
        for token in ("", "wrong"):
            with self.assertRaises(HTTPException) as caught:
                run(app.pet_completions(bearer("/pet/v1/chat/completions", token, said("嗨"))))
            self.assertEqual(caught.exception.status_code, 401)
        with mock.patch.dict(app.PET, {"runtime": None}):
            with self.assertRaises(HTTPException):
                run(app.pet_completions(bearer("/pet/v1/chat/completions", "right", said("嗨"))))
        with self.assertRaises(HTTPException) as caught:
            run(app.pet_completions(bearer("/pet/v1/chat/completions", "right", said("   "))))
        self.assertEqual(caught.exception.status_code, 400)

    def test_plain_reply_goes_to_buddy(self):
        out = run(app.pet_completions(bearer("/pet/v1/chat/completions", "right", said("你在嗎", "\n\n[配图] x"))))
        self.assertEqual(out["choices"][0]["message"], {"role": "assistant", "content": "我在喔"})
        self.rt.reply.assert_awaited_once_with("你在嗎")

    def test_n1_whisper_and_dream_say_nothing(self):
        # dsh-pet 自己到時間發的碎碎念／夢話不叫模型、不顯示；要不要說由閒時醒來的她決定
        self.assertEqual(run(app.pet_answer(self.rt, "随便说一句日常碎碎念，不超过20字")), "")
        self.assertEqual(run(app.pet_answer(self.rt, "你正在睡觉，说一句梦话")), "")
        self.rt.murmur.assert_not_awaited()
        self.rt.reply.assert_not_awaited()

    def test_slow_answer_says_later_and_bubbles(self):
        async def slow(text):
            await asyncio.sleep(0.3)
            return "晚到"
        self.rt.reply = slow

        async def go():
            with mock.patch.object(app, "PET_WAIT", 0.05):
                first = await app.pet_answer(self.rt, "想很久的問題")
            await asyncio.gather(*list(app.PET["chats"]))
            return first
        self.assertEqual(run(go()), app.PET_LATER)
        self.rt.show_later.assert_awaited_once()

    def test_stream_is_openai_sse(self):
        async def go():
            response = await app.pet_completions(bearer("/pet/v1/chat/completions", "right",
                                                        {**said("嗨"), "stream": True}))
            return [chunk async for chunk in response.body_iterator]
        chunks = run(go())
        self.assertTrue(all(c.startswith("data: ") and c.endswith("\n\n") for c in chunks))
        self.assertEqual(chunks[-1], "data: [DONE]\n\n")
        data = [json.loads(c[6:]) for c in chunks[:-1]]
        self.assertEqual(data[0]["choices"][0]["delta"], {"role": "assistant"})
        self.assertEqual(data[1]["choices"][0]["delta"], {"content": "我在喔"})
        self.assertEqual(data[2]["choices"][0]["finish_reason"], "stop")


class SourceNoteTest(unittest.TestCase):
    """每個互動都講清楚來源。"""

    def test_notes(self):
        R = app.line_reachout
        self.assertIn(R.PET_MARK, R.MARK_NOTE)

    def test_clean_strips_stage_directions(self):
        R = app.line_reachout
        self.assertEqual(R.clean("略過"), "")
        self.assertEqual(R.clean("（小泡泡冒出來）還醒著喔？記得喝水（揮手）"), "還醒著喔？記得喝水")
        self.assertEqual(R.clean("（嘆氣）"), "")
        self.assertEqual(R.clean("長" * 150), "")
        self.assertEqual(R.clean("長" * 150, 220), "長" * 150)


class HealthTest(unittest.TestCase):
    def health(self):
        from starlette.requests import Request

        req = Request({"type": "http", "method": "GET", "path": "/health", "headers": [], "query_string": b"",
                       "server": ("x", 80), "scheme": "http", "root_path": ""})
        req.scope["app"] = SimpleNamespace(state=SimpleNamespace(workers=[], db=None, channels={}, dsh=None))
        return run(app.health(req))

    def test_pet_field(self):
        runtime = SimpleNamespace(health=lambda: {"on": True, "reachable": False, "state": "nearby"})
        with mock.patch.dict(app.PET, {"runtime": runtime}):
            self.assertEqual(self.health()["pet"]["reachable"], False)
        with mock.patch.dict(app.PET, {"runtime": None}):
            self.assertNotIn("pet", self.health())

    def test_broken_pet_does_not_break_health(self):
        def boom():
            raise RuntimeError("x")
        with mock.patch.dict(app.PET, {"runtime": SimpleNamespace(health=boom)}):
            self.assertEqual(self.health()["status"], "ok")


class PanelTest(unittest.TestCase):
    def test_state_and_actions(self):
        db = database()
        manual = []
        runtime = SimpleNamespace(health=lambda: {"on": True, "reachable": True, "state": "active",
                                                  "reason": "input", "manual": {"mode": "auto", "minutes_left": None}},
                                  today=lambda now: {"count": 2},
                                  set_manual=lambda mode, hours=None: manual.append((mode, hours)) or {})
        hooks = {"pet": lambda: runtime}
        usage = {"purpose": {"pet": (3, 1000, 200), "pet_chat": (1, 500, 50)}}
        with mock.patch.object(panel.line_pet, "running", lambda: True):
            state = run(panel.pet_state(db, "u", hooks, usage))
        self.assertEqual(state["bubbles"], 2)
        self.assertEqual(state["spent"]["pet"], {"calls": 3, "tokens": 1200})
        self.assertEqual(len(state["groups"]), len(panel.PET_GROUPS))
        self.assertIn("已存", run(panel.pet_act(db, "u", "pet_l_never", "game.exe", hooks)))
        self.assertEqual(P.items(db, "u", "never"), ["game.exe"])
        run(panel.pet_act(db, "u", "pet_s_bubble_dismiss", "10", hooks))
        self.assertEqual(P.setting(db, "u", "bubble_dismiss"), "10")
        run(panel.pet_act(db, "u", "pet_manual", "dnd2", hooks))
        self.assertEqual(manual, [("dnd", 2)])

    def test_broken_pet_does_not_break_page(self):
        def boom():
            raise RuntimeError("x")
        self.assertIsNone(run(panel.optional_pet(database(), "u", {"pet": boom}, {})))


if __name__ == "__main__":
    unittest.main()

"""

舊的心跳寫手（Heartbeat.tick→write→faults）已刪：要不要說、說什麼改由閒時會話的她自己決定（say_to_him）。
這裡驗現在真的會影響行為或畫面的東西：
- 預設模式＝heartbeat；設定頁顯示「閒時的她自己決定」；模式關掉時寫清楚不會主動傳；
  存著舊版的「1／2」（每天最多幾次）當成開著。
- 沒人讀的時段、間隔、安靜時段已拿掉。
- 沒有作用的每天上限已拿掉：設定頁只寫今天主動了幾次，不寫「／上限」。
- 月帳記快取寫入＋25%；設定都在兩個設定頁（她自己的生活）。
只用假資料：資料庫在記憶體或系統暫存區，模型呼叫全是假的。"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_deliver as D  # noqa: E402
import line_guard as G  # noqa: E402
import line_heartbeat as H  # noqa: E402
import line_ownlife as O  # noqa: E402
import line_reachout as R  # noqa: E402
import line_spend as SP  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

NOW = datetime(2026, 11, 28, 15, 0, tzinfo=TAIPEI)
OWNER = "u"


def memdb():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE jobs (channel TEXT, event_id TEXT, sender TEXT, prompt TEXT, reply TEXT, "
               "sent_at REAL, received_at REAL, status TEXT)")
    db.execute("CREATE TABLE chats (channel TEXT, sender TEXT, chat_id TEXT, PRIMARY KEY(channel, sender))")
    db.execute("CREATE TABLE model_preferences (channel TEXT, sender TEXT, model TEXT)")
    db.execute("CREATE TABLE push_usage (month TEXT PRIMARY KEY, count INTEGER)")
    return db


class FakeWebUI:
    """假的 Open WebUI：人設、對話紀錄、/api/chat/completions（算呼叫次數）。"""

    model = "deepseek-flash"

    def __init__(self, reply="略過", history=(), context=None, usage=None):
        self.reply, self.history, self.context = reply, list(history), context
        self.usage = usage or {"prompt_tokens": 1000, "completion_tokens": 100, "cache_creation_input_tokens": 800}
        self.calls, self.recorded = [], []

    async def reasoning_options(self, model):
        return None

    def persona_text(self):
        return "你是小星。"

    async def call(self, method, path, **kwargs):
        if path.startswith("/api/v1/chats/"):
            messages, parent = {}, None
            for i, (role, content, at) in enumerate(self.history):
                messages[f"m{i}"] = {"id": f"m{i}", "role": role, "content": content, "parentId": parent,
                                     "timestamp": at}
                parent = f"m{i}"
            return {"chat": {"history": {"currentId": parent, "messages": messages}}}
        if path == "/api/v1/memories/":
            return []
        if path == "/api/chat/completions":
            self.calls.append(kwargs.get("json"))
            return {"choices": [{"message": {"content": self.reply}, "finish_reason": "stop"}], "usage": self.usage}
        raise AssertionError(path)

    async def record_exchange(self, chat_id, title, prompt, answer, *, model, save_chat):
        self.recorded.append((chat_id, prompt, answer))
        save_chat(chat_id or "new-chat")
        return chat_id


class FakeScheduler:
    def __init__(self, db, webui, where=("line",)):
        self.db, self.webui, self.where, self.sent = db, webui, tuple(where), []

    def targets(self, owner, kind):
        return self.where

    async def send_proactive(self, sender, text, kind, allowed=None):
        channels = tuple(ch for ch in self.where if allowed is None or ch in allowed)
        self.sent.append((sender, text, kind, channels))
        return channels

    async def line_quota(self):
        return (0, 200)

    async def push(self, sender, text):
        raise AssertionError("心跳要走 send_proactive")


def ago(**kw):
    return (NOW - timedelta(**kw)).timestamp()


class Base(unittest.TestCase):
    def setUp(self):
        self.db = memdb()
        standby = mock.patch.object(D, "STANDBY_ON", lambda sender: False)
        standby.start()
        self.addCleanup(standby.stop)
        self.db.execute("INSERT INTO chats VALUES ('line', ?, 'c1')", (OWNER,))
        import xl_life  # noqa: PLC0415  # 這裡測舊的三種素材
        xl_life.set_option(self.db, OWNER, "life_on", "off")

    def heard(self, ts, status="done", channel="line"):
        self.db.execute("INSERT INTO jobs VALUES (?, ?, ?, NULL, NULL, 0, ?, ?)",
                        (channel, f"e{ts}", OWNER, ts, status))

    def note(self, title="講修坯的影片", topic="陶藝", side="him", liked=0, day=None):
        O.init(self.db)
        with self.db:
            cur = self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                                  "VALUES (?, 'https://example.test/a', ?, '測試', '', '底足先修比較快？', ?, ?, ?, ?)",
                                  (day or SP.day_key(NOW), title, topic, side, liked, NOW.timestamp()))
        return cur.lastrowid

    def outcomes(self):
        H.init(self.db)
        return [tuple(r) for r in self.db.execute("SELECT outcome, reason FROM heartbeat_log ORDER BY id")]


class GateOneTests(Base):
    def test_default_mode_is_heartbeat_and_defaults(self):
        """驗現在真的在用的預設——模式、設定頁文字。"""
        self.assertEqual(R.setting(self.db, OWNER, "reachout"), "heartbeat")
        state = H.panel_state(self.db, OWNER, NOW)
        self.assertTrue(state["hb_on"])
        self.assertEqual(state["hb_notice"], "")
        self.assertIn("閒時的她自己決定", state["hb_next"])
        self.assertNotIn("hb_window", state)
        self.assertNotIn("hb_caps", state)

    def test_the_panel_counts_what_she_sent_and_shows_no_limit(self):
        import line_pet_presence as P  # noqa: PLC0415
        stamp = NOW.timestamp()
        for minutes in (60, 30):
            D.record_proactive(self.db, OWNER, D.HEARTBEAT_KIND, stamp - minutes * 60, channel="discord")
        D.record_proactive(self.db, OWNER, "pet", stamp - 600, channel=D.PET_CHANNEL)
        quota = P.quota_today(self.db, OWNER, stamp)
        self.assertEqual((quota["discord"], quota["pet"]), (2, 1))
        self.assertIn("Discord 訊息 2 則、桌寵泡泡 1 次", quota["text"])
        self.assertNotIn("／", quota["text"])
        self.assertNotIn("LINE", quota["text"])
        self.assertEqual(H.panel_state(self.db, OWNER, NOW)["hb_today"], {"discord": 2, "app": 0})

    def test_mode_off_says_so_on_the_panel(self):
        """反例：模式關掉時設定頁不能還寫「她自己決定」。"""
        R.set_option(self.db, OWNER, "reachout", "off")
        state = H.panel_state(self.db, OWNER, NOW)
        self.assertFalse(state["hb_on"])
        self.assertEqual(state["hb_next"], "")
        self.assertIn("不會主動傳訊息", state["hb_notice"])


class BudgetTests(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        env = mock.patch.dict(os.environ, {"LINE_EVAL_USAGE": os.path.join(self.tmp.name, "eval.jsonl")})
        env.start()
        self.addCleanup(env.stop)


    def test_month_ledger_counts_cache_write_surcharge(self):
        price = SP.price_of(SP.prices(self.ctx.db), "claude-haiku-5-5", "claude")
        usage = {"prompt_tokens": 50_000, "completion_tokens": 0, "cache_creation_input_tokens": 40_000}
        expected = SP.cost(price, 50_000, 0, 0) + 40_000 * price[0] * SP.CACHE_WRITE_EXTRA / 1e6
        self.assertGreater(expected, SP.cost(price, 50_000, 0, 0))
        before = SP.month_spend(self.ctx.db)["accounts"]["claude"]["usd"]
        self.ctx.record_usage("claude-haiku-5-5", usage, purpose="reachout")
        row = self.ctx.db.execute("SELECT cache_write FROM usage WHERE purpose='reachout'").fetchone()
        self.assertEqual(row[0], 40_000)
        after = SP.month_spend(self.ctx.db)["accounts"]["claude"]["usd"]
        self.assertAlmostEqual(after - before, expected, places=6)
        self.assertAlmostEqual(SP.call_usd(self.ctx.db, "claude-haiku-5-5", usage), expected, places=6)  # 兩本帳一致


class ModeAndPanelTests(Base):


    def test_settings_in_the_panel(self):
        import line_control_page
        import line_web_panel
        page = line_control_page.PAGE
        self.assertIn("drawOwnlife(S.ownlife)", page)
        self.assertIn('"ownlife_"+k', page)
        state = O.panel_state(self.db, OWNER, None, NOW)
        keys = {row[0] for row in state["choices"]} | {row[0] for row in state["switches"]}
        for key in ("hb_voice_max", "hb_voice_start", "hb_voice_end", "hb_voice"):
            self.assertIn(key, keys)
        for key in ("hb_start", "hb_end", "hb_min", "hb_max", "hb_chatting", "hb_backoff"):
            self.assertNotIn(key, keys)
        said = asyncio.run(line_web_panel.act(self.db, None, OWNER, {"op": "ownlife_hb_voice_max", "value": "7"}, {}))
        self.assertIn("只能選", said)

    def test_stored_old_modes_read_as_on(self):
        """以前存過「1／2」的人：讀到當開著，設定頁不會出現沒選中的空白；明確關掉的照樣關。"""
        import line_inner  # noqa: PLC0415
        for old in ("1", "2"):
            line_inner.set_setting(self.db, OWNER, "reachout", old)
            self.assertEqual(R.setting(self.db, OWNER, "reachout"), "heartbeat")
            self.assertEqual(R.set_option(self.db, OWNER, "reachout", old), "不認得這個設定。")
        line_inner.set_setting(self.db, OWNER, "reachout", "off")
        self.assertEqual(R.setting(self.db, OWNER, "reachout"), "off")


if __name__ == "__main__":
    unittest.main()

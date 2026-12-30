"""「妳」（只記不改）、桌寵套 LINE 的送出前檢查和口頭禪紀錄、「他說不用管」的冷卻清單。
不連模型、不推播、不讀 runtime。"""
import asyncio
import json
import sqlite3
import time
import sys
import unittest
from datetime import datetime
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_care  # noqa: E402
import line_character  # noqa: E402
import line_control_page  # noqa: E402
import line_cooldown  # noqa: E402
import line_deliver  # noqa: E402
import line_guard  # noqa: E402
import line_inner  # noqa: E402
import line_style  # noqa: E402
import line_web_panel  # noqa: E402
import xl_idle  # noqa: E402
from web_boost import TAIPEI  # noqa: E402


NOW = datetime(2026, 11, 21, 15, 0, tzinfo=TAIPEI)
T = NOW.timestamp()


def memdb():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_inner.init(db)
    return db


class Flags(unittest.TestCase):
    """改到模組旗標的測試，結束時放回原值，不影響其他測試。"""

    def setUp(self):
        self.saved = (line_guard.CUT_GUARD, line_guard.PAST_MODE)

    def tearDown(self):
        line_guard.CUT_GUARD, line_guard.PAST_MODE = self.saved


class Marks(Flags):
    def test_faults_count_each_kind(self):
        self.assertEqual(line_style.mark_faults("好啦，去睡。"), 0)
        self.assertEqual(line_style.mark_faults("好啦——去睡"), 1)
        self.assertEqual(line_style.mark_faults("😤去睡😤"), 1)
        self.assertEqual(line_style.mark_faults("妳去睡"), 1)
        self.assertEqual(line_style.mark_faults("妳——去睡😤😤"), 3)


class PetWeb:
    model = "deepseek-flash"
    standby = None
    context = None

    def __init__(self, reply="妳回來啦——我剛好在想你"):
        self.reply = reply
        self.kwargs = None

    async def reasoning_options(self, model):
        return None

    async def answer(self, chat_id, title, prompt, test_repo, save_chat, **kwargs):
        self.kwargs = kwargs
        self.prompt = prompt
        return self.reply

    def persona_text(self):
        return "你是小星。"

    async def call(self, method, path, **kwargs):
        if path == "/api/chat/completions":
            return {"choices": [{"message": {"content": self.reply}}]}
        raise AssertionError(path)


class PetGuards(Flags):
    def setUp(self):
        super().setUp()
        self.saved_after = line_inner.after_turn
        line_inner.after_turn = lambda *a, **k: None
        self.saved_store = app.STANDBY["store"]
        app.STANDBY["store"] = None

    def tearDown(self):
        line_inner.after_turn = self.saved_after
        app.STANDBY["store"] = self.saved_store
        super().tearDown()

    # 桌面對話走大腦（xl-host channel="pet"），送出前的整理也在大腦那邊做。
    def test_standby_still_sleeps(self):
        class Host:
            received = None

            async def receive(self, event):
                Host.received = event
                return {"ok": True, "request_id": "x"}

        db = memdb()
        out = asyncio.run(app.pet_reply(db, Host(), "u", "好累喔", standby=lambda sender: True))
        self.assertEqual(out, app.line_pet_worker.SLEEP_TALK)
        self.assertIsNone(Host.received)

    def test_line_note_unchanged(self):
        text = line_character.public_text("balanced", "好累喔")
        self.assertIn("像傳訊息給很熟的人", text)


class Hush(unittest.TestCase):
    def test_remember_active_blocks_and_expire(self):
        db = memdb()
        self.assertEqual(line_cooldown.remember(db, "u", "喝水", until=T + 7 * 86400, now=T), "喝水")
        self.assertEqual([t for t, _ in line_cooldown.active(db, "u", T + 60)], ["喝水"])
        self.assertEqual(line_cooldown.blocks(db, "u", "記得喝茶喔", T + 60), "")
        self.assertEqual(line_cooldown.blocks(db, "u", "記得喝 水喔", T + 60), "喝水")
        self.assertEqual(line_cooldown.active(db, "u", T + 8 * 86400), [])  # 他講的期限到了
        self.assertEqual(line_cooldown.blocks(db, "other", "記得喝水喔", T + 60), "")  # 只管這個人

    def test_no_end_given_means_until_he_brings_it_up(self):
        db = memdb()
        line_cooldown.remember(db, "u", "簡報", now=T)
        self.assertEqual([t for t, _ in line_cooldown.active(db, "u", T + 400 * 86400)], ["簡報"])
        self.assertEqual(line_cooldown.panel_state(db, "u", T + 86400)[0]["left"], "一直")
        self.assertNotIn("hush_days", line_deliver.SETTINGS)  # 幾天由他講的話決定，不是設定

    def test_panel_view_delete_clear(self):
        db = memdb()
        t0 = time.time()  # panel_state 用真時鐘：固定日期過了 7 天就失效
        line_cooldown.remember(db, "u", "喝水", until=t0 + 7 * 86400, now=t0)
        line_cooldown.remember(db, "u", "簡報", until=t0 + 86400, now=t0 + 1)
        state = line_deliver.panel_state(db, "u")
        self.assertEqual([x["topic"] for x in state["hush"]], ["簡報", "喝水"])
        self.assertTrue(all(x["left"] >= 1 for x in state["hush"]))
        msg = asyncio.run(line_web_panel.act(db, None, "u", {"op": "hush_del", "value": "喝水"}, {}))
        self.assertIn("喝水", json.dumps(msg, ensure_ascii=False))
        self.assertEqual([x["topic"] for x in line_cooldown.panel_state(db, "u")], ["簡報"])
        asyncio.run(line_web_panel.act(db, None, "u", {"op": "hush_clear", "value": 1}, {}))
        self.assertEqual(line_cooldown.panel_state(db, "u"), [])
        page = line_control_page.PAGE
        for name in ("hush_del", "hush_clear"):
            self.assertIn(f'"{name}"', page)
        self.assertNotIn("dlv_hush_days", page)

    def test_only_what_she_sees_is_capped(self):  # 每輪給她看最新的幾件，舊的還在（不模擬遺忘）
        db = memdb()
        for i in range(line_cooldown.LIMIT + 5):
            line_cooldown.remember(db, "u", f"項目{i:02d}", now=T + i)
        self.assertEqual(len(line_cooldown.facts(db, ["u"], T + 100)), line_cooldown.LIMIT)
        self.assertEqual(len(line_cooldown.active(db, "u", T + 100)), line_cooldown.LIMIT + 5)

    def test_broken_db_never_blocks(self):
        class Broken:
            def execute(self, *a, **k):
                raise sqlite3.OperationalError("down")
        self.assertEqual(line_cooldown.blocks(Broken(), "u", "記得喝水"), "")


class HushProactive(unittest.TestCase):

    def test_care_proactive_skips_and_review_filters(self):
        db = memdb()
        line_cooldown.remember(db, "owner", "減肥")
        sent, held = [], []

        class S:
            webui = None

            async def deliver(self, channel, owner, text):
                sent.append(text)

            def hold(self, db, channel, owner, text):
                held.append(text)

        care = line_care.Care.__new__(line_care.Care)
        care.db, care.s = db, S()
        asyncio.run(care.proactive("owner", "🎉 減肥一週年快樂", "occasion"))
        self.assertEqual(sent, [])
        asyncio.run(care.proactive("owner", "🎉 生日快樂", "occasion"))
        self.assertEqual(sent, ["🎉 生日快樂"])
        saved = line_care.line_memory.read_memories

        async def memories(webui):
            return [{"content": "他在減肥", "path": "profile", "updated_at": time.time()},
                    {"content": "他喜歡拉麵", "path": "profile", "updated_at": time.time()}]
        line_care.line_memory.read_memories = memories
        try:
            sent.clear()
            asyncio.run(care.memory_review("owner"))
        finally:
            line_care.line_memory.read_memories = saved
        self.assertEqual(sent + held, [])  # 只讓她知道，不替她傳
        review = xl_idle.left_facts(db)["month_kept"]
        self.assertIn("拉麵", review)
        self.assertNotIn("減肥", review)


if __name__ == "__main__":
    unittest.main()

"""

要測的：
1. 設定是「只送 Discord」、Discord 送失敗（HTTP 錯誤、沒開、沒配對）→ 進 discord_outbox、不碰 LINE（不推、不暫存）。
2. 設定是 LINE（或兩邊都送）→ 照舊：回 ("line",)，不進重試佇列。
3. 重試送到時請求還有效 → 原文＋原本那顆「✅ 照這樣做」；已過期、或被新的請求取代 → 只送
   「剛剛那個請求已經過期了」，不放可按的按鈕；重試用完存暫存區時也存那句話（存 Discord，不存 LINE）。
全部用 :memory: 資料庫、假 ID、httpx.MockTransport：不連 LINE、不打 Discord API、不讀線上資料庫。"""
import asyncio
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import discord_outbox  # noqa: E402
import line_authz  # noqa: E402
import transport  # noqa: E402
from test_p7_notify import (CHAT, OWNER, Wire, database, discord_chan, discord_ready, prefer,  # noqa: E402
                            run)

TOKEN = "abcdef12"
ITEMS = [("改", "設定檔")]
TEXT = "你剛剛在桌寵交代的事，有幾件要你同意才做：改 設定檔。要做就按下面的「✅ 照這樣做」（10 分鐘內有效）。"


def custom_ids(components):
    return [item.get("custom_id") for row in components for item in row.get("components", [])]


class RetryTests(unittest.TestCase):
    """discord_outbox.flush 補送桌寵同意按鈕：有效附按鈕；過期／被取代只送一句、不放按鈕。"""

    def queued(self, db, now):
        discord_outbox.queue_pet(db, lambda *a: self.fail("不該直接暫存"), OWNER, TEXT,
                                 line_authz.button(TOKEN, ITEMS), now=now)

    def flush(self, db, pending, now, wire=None):
        transport.DISCORD_RECENT.clear()  # 同一句話在別的測試送過：不要被當成重複
        with mock.patch.dict(line_authz.PENDING, pending, clear=True):
            return run(db, lambda s: discord_outbox.flush(s, now), wire=wire)

    def setUp(self):
        self.db = database()
        discord_ready(self.db)
        prefer(self.db, "Discord")
        self.t0 = time.time()
        self.queued(self.db, self.t0)
        self.later = self.t0 + 3600  # 過了重試間隔（最長 30 分鐘）

    def test_live_request_resent_with_button(self):
        pending = {OWNER: {"token": TOKEN, "items": ITEMS, "turn": None, "expires": self.later + 60}}
        wire, held, result = self.flush(self.db, pending, self.later)
        self.assertEqual(result, (1, 0))
        self.assertEqual((wire.channels(), wire.pushed, held), ([CHAT], [], []))
        self.assertEqual(wire.discord[0][1], TEXT)
        ids = custom_ids(wire.discord[0][2])
        self.assertEqual(len(ids), 1)
        self.assertIn(TOKEN, transport.DiscordTransport.resolve_custom_id(ids[0]))  # 按了＝/dsh-go 這個碼
        self.assertEqual(discord_outbox.pending(self.db, OWNER), 0)

    def test_expired_request_sends_note_without_button(self):
        pending = {OWNER: {"token": TOKEN, "items": ITEMS, "turn": None, "expires": self.later - 1}}
        wire, held, result = self.flush(self.db, pending, self.later)
        self.assertEqual(result, (1, 0))
        self.assertEqual(wire.channels(), [CHAT])
        self.assertEqual(wire.discord[0][1], discord_outbox.PET_EXPIRED)
        self.assertIn("剛剛那個請求已經過期了", wire.discord[0][1])
        self.assertEqual(wire.discord[0][2], [])  # 沒有可按的按鈕
        self.assertEqual((wire.pushed, held), ([], []))

    def test_replaced_or_gone_request_counts_as_expired(self):
        cases = {"replaced": {OWNER: {"token": "0badc0de", "items": ITEMS, "turn": None, "expires": self.later + 60}},
                 "gone": {}}  # 按過了（PENDING 已作廢）或 bridge 重開
        for name, pending in cases.items():
            with self.subTest(name):
                db = database()
                discord_ready(db)
                prefer(db, "Discord")
                self.queued(db, self.t0)
                wire, _, _ = self.flush(db, pending, self.later)
                self.assertEqual(wire.discord[0][1], discord_outbox.PET_EXPIRED)
                self.assertEqual(wire.discord[0][2], [])

    def test_retry_used_up_holds_expired_note_on_discord(self):
        pending = {OWNER: {"token": TOKEN, "items": ITEMS, "turn": None, "expires": self.later - 1}}
        with mock.patch.object(discord_outbox, "retries", return_value=1):
            wire, held, result = self.flush(self.db, pending, self.later, wire=Wire(discord_status=500))
        self.assertEqual(result, (0, 1))
        self.assertEqual(held, [discord_outbox.PET_EXPIRED])  # 存的是過期那句，不是叫他按按鈕的原文
        self.assertEqual(wire.pushed, [])
        self.assertEqual(discord_outbox.pending(self.db, OWNER), 0)

    def test_other_rows_still_sent_without_buttons(self):
        """一般主動訊息的重試不受影響（不帶按鈕、原文照送）。"""
        db = database()
        discord_ready(db)
        prefer(db, "Discord")
        discord_outbox.queue(type("S", (), {"db": db, "hold": None})(), OWNER, "chat", "記得喝水", now=self.t0)
        wire, _, result = self.flush(db, {}, self.later)
        self.assertEqual(result, (1, 0))
        self.assertEqual((wire.discord[0][1], wire.discord[0][2]), ("記得喝水", []))


class TokenTests(unittest.TestCase):
    def test_action_token_and_token_button(self):
        action = line_authz.button(TOKEN, ITEMS)
        self.assertEqual(line_authz.action_token(action), TOKEN)
        self.assertEqual(line_authz.action_token({"type": "message", "text": "hi"}), "")
        self.assertEqual(line_authz.action_token(None), "")
        now = 1000.0
        with mock.patch.dict(line_authz.PENDING, {OWNER: {"token": TOKEN, "items": ITEMS, "expires": now + 1}},
                             clear=True):
            self.assertEqual(line_authz.token_button(OWNER, TOKEN, now), action)
            self.assertIsNone(line_authz.token_button(OWNER, TOKEN, now + 2))
            self.assertIsNone(line_authz.token_button(OWNER, "0badc0de", now))
            self.assertIsNone(line_authz.token_button(OWNER, "", now))
            self.assertIsNone(line_authz.token_button("someone-else", TOKEN, now))


if __name__ == "__main__":
    unittest.main()

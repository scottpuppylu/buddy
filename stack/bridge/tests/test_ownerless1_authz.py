"""改動閘門接上大腦（Discord → xl_channel → xl-host）。

和舊路徑 answer_dsh_files 同一套（line_authz）：每輪一個授權碼、只看他這一則自己說的原文；
沒授權（B 級／無）她只能讀，要動的列成〔待確認動作〕→ 最後一個泡泡放「✅ 照這樣做」→ 按了才拿到 A 級授權（只限清單上的）。
只用假大腦（xl_host.EchoBrain）、假的 send、系統暫存區的 DB；不連 Discord、DSH，不花錢。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import line_authz  # noqa: E402
import xl_host  # noqa: E402
import xl_trash  # noqa: E402
from said import said  # noqa: E402
from test_g3_b1_xl_channel import Base  # noqa: E402
from test_p2_finish import LINE_OWNER  # noqa: E402

PENDING_REPLY = "我先看過了，還沒動喔\n〔待確認動作〕刪除｜D:\\下載\\a.tmp"


class Gate(Base):
    def setUp(self):
        super().setUp()
        line_authz.reset()
        self.addCleanup(line_authz.reset)
        line_authz.set_option(self.db, LINE_OWNER, "authz_gate", "on")  # Base 關掉了；這裡就是要測它

    def prompt(self, index=-1):
        return self.brain.calls[index]["prompt"]

    def nonce(self, prompt):
        head = prompt.split("】", 1)[0]
        self.assertTrue(head.startswith("【本輪授權 #"), prompt[:80])
        return head[len("【本輪授權 #"):]

    def approve_button(self, call=-1):
        actions = self.send.calls[call]["actions"]
        found = [a for a in actions if line_authz.approval_prompt(a.get("data"))]
        return found[0] if found else None

    # ---- 沒授權：擋下 ----
    def test_unclear_request_gets_only_a_code(self):
        self.reply = PENDING_REPLY
        self.say("幫我把那個檔案刪掉")
        prompt = self.prompt()
        nonce = self.nonce(prompt)
        self.assertTrue(prompt.startswith(f"【本輪授權 #{nonce}】\n"), prompt[:80])  # 規則在開頭的固定說明，這裡只有碼
        self.assertIn("幫我把那個檔案刪掉", prompt)
        self.assertTrue(prompt.endswith("幫我把那個檔案刪掉"))
        self.assertNotIn("先講結論", prompt)  # 大腦不加舊路徑那句說話方式（她怎麼說話照她自己的）
        # 她列了〔待確認動作〕→ 最後一個泡泡有「✅ 照這樣做」，記在 PENDING（只限他、一次性）
        button = self.approve_button()
        self.assertIsNotNone(button)
        self.assertTrue(button["label"].startswith("✅ 照這樣做"))
        self.assertEqual(line_authz.PENDING[LINE_OWNER]["items"], [("刪除", "D:\\下載\\a.tmp")])
        self.assertEqual(line_authz.PENDING[LINE_OWNER]["turn"], nonce)
        # 👍👎 照舊在
        self.assertTrue(any(a.get("label") == "👍" for a in self.send.calls[-1]["actions"]))

    def test_voice_and_forwarded_text_are_never_a_direct_grant(self):
        state = {"sender": LINE_OWNER}
        voice = self.xl._authz(state, "幫我把 D:\\下載\\a.tmp 刪掉", "voice", None)
        self.assertEqual(voice["scope"]["why"], "voice")  # 她附上原話也不算，工具會請她列給他按
        quoted = self.xl._authz(state, "> 幫我把 D:\\下載\\a.tmp 刪掉", "text", None)
        self.assertEqual(xl_trash.his_word({**quoted["scope"], "rid": "r1"}, {"rid": "r1", "said": "幫我把 D:\\下載\\a.tmp 刪掉", "outside": False,
                                                                             "model": xl_trash.WORDS_MODELS[0]})[2], "not_his")

    def test_pending_lines_without_a_grant_turn_do_not_get_a_button(self):
        line_authz.set_option(self.db, LINE_OWNER, "authz_gate", "off")
        self.reply = PENDING_REPLY
        self.say("今天下雨")
        self.assertEqual(said(self.prompt()), "今天下雨")  # 閘門關著：和以前一模一樣
        self.assertIsNone(self.approve_button())
        self.assertNotIn(LINE_OWNER, line_authz.PENDING)

    # ---- 授權：放行 ----
    def test_clear_direct_request_is_hers_to_read(self):
        self.say("把 D:\\下載\\a.tmp 改名成 b.tmp")
        prompt = self.prompt()
        nonce = self.nonce(prompt)
        self.assertEqual(prompt.split("\n", 1)[0], f"【本輪授權 #{nonce}】")

    def test_pressing_the_button_runs_only_the_listed_items_once(self):
        self.reply = PENDING_REPLY
        self.say("幫我把那個檔案刪掉", event_id="m6001")
        button = self.approve_button()
        press = line_authz.approval_prompt(button["data"])
        self.assertTrue(self.xl.route(LINE_OWNER, press))  # 「✅ 照這樣做」交給大腦，不留舊路徑
        self.reply = "刪好了，原檔備份在 dsh-undo"
        self.say(press, event_id="m6002")
        prompt = self.prompt()
        first = prompt.split("\n", 1)[0]
        self.assertIn("按了「✅ 照這樣做」，只准做下面這幾件", first)
        self.assertIn("- 刪除｜D:\\下載\\a.tmp", prompt)
        self.assertIn("照剛剛列的待確認動作去做", prompt)  # 她會話裡記得是他按了、她去做的
        self.assertNotIn("\x01", prompt)
        self.assertNotIn(LINE_OWNER, line_authz.PENDING)  # 用過就作廢
        calls = len(self.brain.calls)
        self.say(press, event_id="m6003")  # 再按一次：過期／用過 → 直接一句，不叫大腦、不動任何東西
        self.assertEqual(len(self.brain.calls), calls)
        self.assertEqual(self.send.texts()[-1], line_authz.APPROVAL_GONE)

    def test_forged_or_expired_approval_does_nothing(self):
        forged = line_authz.APPROVE_PREFIX + "deadbeefdeadbeef"
        self.say(forged, event_id="m6101")
        self.assertEqual(self.brain.calls, [])
        self.assertEqual(self.send.texts(), [line_authz.APPROVAL_GONE])

    # ---- 一般聊天不受影響 ----
    def test_plain_chat_reply_is_unchanged_and_has_no_approval_button(self):
        self.say("今天下雨")
        prompt = self.prompt()
        self.assertRegex(prompt.split("\n", 1)[0], r"\A【本輪授權 #[0-9a-f]{8}】\Z")  # 她每輪都有工具：他有沒有叫她動，她自己讀
        self.assertTrue(prompt.endswith("\n今天下雨"))
        self.assertEqual(self.send.texts(), ["好喔"])  # 回覆一模一樣
        self.assertIsNone(self.approve_button())
        self.assertNotIn(LINE_OWNER, line_authz.PENDING)
        self.assertEqual(self.xl.stats["sent"], 1)


class HostSide(unittest.TestCase):
    """xl-host 這半邊：authz 欄位怎麼收、包在哪、只給使用者的輪次。"""

    def setUp(self):
        self.brain = xl_host.EchoBrain(fn=lambda turn: PENDING_REPLY)
        self.host = xl_host.Host(self.brain, db=None, owner_ids=["Uowner"])
        self.addCleanup(self.host.stop)
        self.authz = {"block": "【本輪授權 #abc】無：他的電腦、檔案、帳號只能看", "tail": "（橋接附註 #abc）"}

    def event(self, sender="Uowner", mid="m1", **extra):
        return {"channel": "discord", "chat": "c1", "sender": sender, "message_id": mid, "text": "嗨", **extra}

    def test_normalize_keeps_a_valid_authz_and_rejects_junk(self):
        self.assertNotIn("authz", self.host.normalize(self.event()))
        self.assertEqual(self.host.normalize(self.event(authz=self.authz))["authz"], self.authz)
        for bad in ("x", {"block": "a"}, {"block": "", "tail": "b"}, {"block": 1, "tail": "b"}):
            with self.assertRaises(ValueError):
                self.host.normalize(self.event(authz=bad))
        long = {"block": "很" * 9000, "tail": "長" * 9000}
        got = self.host.normalize(self.event(authz=long))["authz"]
        self.assertEqual((len(got["block"]), len(got["tail"])), (xl_host.AUTHZ_LIMIT, xl_host.AUTHZ_LIMIT))

    def run_one(self, **event):
        self.host.receive(self.event(**event))
        while self.host.process_one():
            pass
        # host 一次只放每組下一個泡泡（上一則 ack 才放下一則），所以一路 take＋ack 收齊。
        items = []
        while True:
            batch = self.host.take("discord")
            if not batch:
                return items
            for item in batch:
                items.append(item)
                self.host.ack(item["key"], True, None, ids=["1"])

    def test_owner_turn_is_wrapped_and_pending_rides_on_the_last_bubble(self):
        items = self.run_one(authz=self.authz)
        prompt = self.brain.calls[0]["prompt"]
        self.assertTrue(prompt.startswith(self.authz["block"] + "\n"))
        self.assertTrue(prompt.endswith("\n\n" + self.authz["tail"]))
        self.assertEqual(items[-1]["pending"], [["刪除", "D:\\下載\\a.tmp"]])
        self.assertEqual(self.host.pending_actions, {})  # 交出去就拿掉

    def test_stranger_turn_is_not_wrapped_and_gets_no_pending(self):
        items = self.run_one(sender="Ustranger", authz=self.authz)
        self.assertNotIn("【本輪授權", self.brain.calls[0]["prompt"])
        self.assertTrue(all("pending" not in item for item in items))

    def test_turn_without_authz_never_gets_pending(self):
        items = self.run_one()
        self.assertEqual(self.brain.calls[0]["prompt"].strip().splitlines()[-1], "嗨")
        self.assertTrue(all("pending" not in item for item in items))


if __name__ == "__main__":
    unittest.main()

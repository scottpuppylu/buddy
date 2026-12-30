"""
- 交過去的那一輪照樣帶【本輪授權 #…】，她列的〔待確認動作〕照樣有「✅ 照這樣做」；
- 「✅ 照這樣做」排到舊 worker 也交大腦，status='xl' 那列放行、只做清單上的、用過作廢；
- 她做完的工作（xl_work）要等 Discord 給了訊息 id 才算 done（ack）。
只用假大腦、假的 send、系統暫存區的 DB；不連 DSH、不打線上埠。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import line_authz  # noqa: E402
import xl_work  # noqa: E402
from test_olddel2 import OldWorkerBase  # noqa: E402
from test_ownerless1_authz import PENDING_REPLY  # noqa: E402
from test_p2_finish import LINE_OWNER  # noqa: E402

DONE = {"ok": True, "text": "刪好了，原檔備份在 dsh-undo", "tools_called": ["bash"], "usage": {}, "model": "fake"}


class WorkBrain:
    """做完一件電腦工作的假大腦（有用工具 → xl_work 會記一筆）。"""

    def __init__(self):
        self.calls = []

    def run(self, turn):
        self.calls.append(dict(turn))
        return dict(DONE)


class HandOffKeepsGateAndAck(OldWorkerBase):
    timing = "關"

    def setUp(self):
        super().setUp()
        line_authz.reset()
        self.addCleanup(line_authz.reset)
        line_authz.set_option(self.db, LINE_OWNER, "authz_gate", "on")  # Base 關掉了；這裡就是要測它

    def run_old(self, text, event_id="m5001"):
        self.gateway.tasks.clear()  # 上一輪 asyncio.run 的背景工作已經做完（loop 也關了），不要再等一次
        return super().run_old(text, event_id)

    def approve_button(self):
        for call in reversed(self.send.calls):
            for action in call["actions"]:
                if line_authz.approval_prompt(action.get("data")):
                    return action
        return None

    def test_handed_off_row_gets_the_turn_grant_and_the_approve_button(self):
        self.reply = PENDING_REPLY
        delivered, _ = self.run_old("幫我把那個檔案刪掉")
        self.assertEqual(delivered, [])  # 舊 worker 沒自己回
        prompt = self.brain.calls[-1]["prompt"]
        self.assertTrue(prompt.startswith("【本輪授權 #"), prompt[:60])
        self.assertIn("幫我把那個檔案刪掉", prompt)
        self.assertEqual(self.status(), ("done", None))  # 那列由收發站收尾（status='xl' → done）
        self.assertIsNotNone(self.approve_button())
        self.assertEqual(line_authz.PENDING[LINE_OWNER]["items"], [("刪除", "D:\\下載\\a.tmp")])

    def test_approval_on_the_old_worker_runs_once_and_work_is_done_only_after_the_id(self):
        self.reply = PENDING_REPLY
        self.run_old("幫我把那個檔案刪掉", event_id="m5001")
        press = line_authz.approval_prompt(self.approve_button()["data"])
        work = WorkBrain()
        self.host.brain = work
        delivered, _ = self.run_old(press, event_id="m5002")  # 「✅ 照這樣做」排到舊 worker → 交大腦
        self.assertEqual(delivered, [])
        self.assertEqual(len(work.calls), 1)
        prompt = work.calls[0]["prompt"]
        self.assertIn("按了「✅ 照這樣做」，只准做下面這幾件", prompt.split("\n", 1)[0])
        self.assertIn("- 刪除｜D:\\下載\\a.tmp", prompt)
        self.assertNotIn(LINE_OWNER, line_authz.PENDING)  # 用過就作廢
        self.assertEqual(self.status("m5002"), ("done", None))
        rows = self.hostdb.execute("SELECT request_id FROM ob_work").fetchall()
        self.assertEqual(rows, [("xlh-discord-m5002",)])  # 只有按了照這樣做那一輪是工作
        row = xl_work.get(self.hostdb, rows[0][0])
        self.assertEqual((row["status"], row["delivery"]), ("done", "sent"))  # Discord 給了 id 才 done
        self.assertTrue(row["message_ids"])
        # 再按一次：過期／用過 → 直接一句，不叫大腦
        self.run_old(press, event_id="m5003")
        self.assertEqual(len(work.calls), 1)
        self.assertEqual(self.send.texts()[-1], line_authz.APPROVAL_GONE)


if __name__ == "__main__":
    unittest.main()

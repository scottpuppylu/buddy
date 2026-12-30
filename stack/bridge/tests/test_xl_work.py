"""她幫他做的事做到哪，由她自己說；她改檔之前，程式先留一份舊的。

兩個例子（收據、燈塔）：東西都給他了，只是結尾順口多問一句，App 卻用紅色驚嘆號列在「沒做成」。
"""
import sqlite3
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import app_tasks  # noqa: E402
import discord_routes  # noqa: E402
import xl_shared  # noqa: E402
import xl_work  # noqa: E402
from sort_rows import row  # noqa: E402
from test_app2b5_live import ASK, WorkRoom  # noqa: E402
from test_integ_i2_bond import OWNER  # noqa: E402
from test_semgate3_sort import NOW, SortBase  # noqa: E402

RECEIPT = "這張是文具店的，總共 45 元。要的話我可以幫你加進購物清單"
LIGHTHOUSE = "十座都整理好了，放在回傳的檔裡。要不要我把這份傳給你？"
CAFE = "分身中途停了，咖啡館還沒比完。要不要我重新派一次？還是先不要？"
OPEN = "這三個要丟嗎\n〔待確認動作〕刪除｜D:\\a.tmp"


class Said(SortBase):
    """工作帳照她自己說的改；她沒說的，不判成沒做成。"""

    def did(self, reply, rid="r1"):
        xl_work.start(self.db, {"request_id": rid, "channel": "app", "sender": OWNER},
                      {"ok": True, "text": reply, "tools_called": ["read"]}, now=NOW)
        xl_work._update(self.db, rid, NOW, delivery="sent", message_ids=["m"],
                        status="done" if xl_work.get(self.db, rid)["outcome"] == "done" else "pending")

    def shelf(self, rid="r1"):
        return app_tasks.state_of(xl_work.get(self.db, rid))

    def asked(self, reply, how, rid="r1", **kw):
        return self.sort("幫我弄一下", reply, row("等他", "在問他", reply, how=how, **kw), rid=rid, tools=["read"])

    def test_done_and_one_more_question(self):
        for reply in (RECEIPT, LIGHTHOUSE):
            self.did(reply)
            self.asked(reply, "做完了")
            self.assertEqual(self.shelf(), ("done", ""), reply)
        self.assertEqual(xl_work.lead(self.db, OWNER, now=NOW)[0], "")   # 下一輪也不會跟她說還有部分沒做

    def test_really_waiting(self):
        self.did(CAFE)
        self.asked(CAFE, "停著")
        self.assertEqual(self.shelf(), ("asking", "在等你回"))
        self.assertIn("在等他回", xl_work.lead(self.db, OWNER, now=NOW)[0])

    def test_she_did_not_say_which(self):
        for how in (None, "都可以"):
            self.did(CAFE)
            self.asked(CAFE, how)
            self.assertEqual(self.shelf(), ("done", "她回你了，最後問了一句"))

    def test_what_she_says_about_his_task_itself_comes_first(self):
        """真模型：加完一行、順口問「要不要我等等幫你查一下」，她同一張表寫「他交代的：做了」和「等他：停著」。"""
        reply = "最後面加了一行「4. 花嶼燈塔」。要不要我等等幫你查一下它在哪？"
        for tasks, how, want in ((["做了"], "停著", "done"), (["做了", "還沒"], "停著", "asking"), (["還沒"], None, "asking"),
                                 (["還沒"], "做完了", "done"), (["做了"], None, "done")):
            with self.subTest(tasks=tasks, how=how):
                self.did(reply)
                self.sort("幫我弄一下", reply, *(row("他交代的", f"事情{n}", "幫我弄一下", how=h) for n, h in enumerate(tasks)),
                          row("等他", "在問他", "要不要我等等幫你查一下", how=how), rid="r1", tools=["edit"])
                self.assertEqual(self.shelf()[0], want)
                self.assertNotEqual(self.shelf()[1], "她回你了，最後問了一句")

    def test_she_said_nothing_at_all(self):
        self.did(CAFE)
        self.sort("幫我弄一下", CAFE, rid="r1", tools=["read"])
        self.assertEqual(self.shelf(), ("done", ""))

    def test_an_open_list_waits_until_she_says_otherwise(self):
        self.did(OPEN)
        self.assertEqual(self.shelf(), ("asking", "在等你回"))
        self.asked("這三個要丟嗎", "做完了")
        self.assertEqual(self.shelf(), ("done", ""))

    def test_other_endings_stay_what_they_are(self):
        """跑到一半停、出錯的：她說「做完了」也不改程式看到的事實。"""
        for result, want in (({"ok": False, "error": "x", "error_class": "limit", "aborted": True}, "partial"),
                             ({"ok": False, "error": "x", "error_class": "server"}, "failed"),
                             ({"ok": False, "error": "x", "error_class": "no_answer"}, "partial")):
            xl_work.start(self.db, {"request_id": "r1", "channel": "app", "sender": OWNER}, {**result, "tools_called": ["web_search"]}, now=NOW)
            self.asked(CAFE, "做完了")
            self.assertEqual(self.shelf()[0], want)

    def test_it_ends_when_she_says_he_answered(self):
        self.did(CAFE)
        self.asked(CAFE, "停著")
        self.did("好，那先不弄", "r2")
        self.sort("先不要好了", "好，那先不弄", rid="r2")
        number = next(line.split()[1] for line in self.sent.splitlines() if line.startswith("- w"))
        self.assertIn("我停下來問他、還在等他回的", self.sent)
        self.sort("先不要好了", "好，那先不弄", row("等他", "咖啡館", "好，那先不弄", id=number, how="不用等了"), rid="r2")
        self.assertEqual(self.shelf(), ("done", "你回她了，後面的在聊天裡"))
        self.assertEqual(self.shelf("r2"), ("done", ""))
        self.sort("嗯", "嗯", rid="r2")
        self.assertNotIn("還在等他回的", self.sent)   # 沒有在等的就不多這一段

    def test_a_number_that_is_not_there(self):
        self.did(CAFE)
        self.asked(CAFE, "停著")
        self.sort("嗯", "好喔", row("等他", "別的", "好喔", id="w999", how="不用等了"), rid="r2")
        self.assertEqual(self.shelf()[0], "asking")

    def test_awake_she_sees_the_same(self):
        self.did(CAFE)
        self.asked(CAFE, "停著")
        self.assertIn("在等他回", xl_shared.work(self.db, OWNER, 0, NOW + 9)[0].text)

    def test_discord_says_the_same(self):
        self.assertIn("在等你回", xl_work.notice_text("waiting"))
        self.assertNotIn("做完", discord_routes.DSH_DONE)   # 她還沒說做完沒有，通知只說她回了
        self.assertIsNone(xl_work.notice_text("done"))


class OnThePage(WorkRoom):
    """App 那一頁：等他的在「還沒做完」、排第一頁；他可以說不用做了。"""

    async def waiting_one(self):
        await self.opened()
        await self.say(ASK)
        rid = (await self.rows())[0]["id"]
        xl_work.waiting_for_him(self.hostdb, rid)
        return rid

    async def test_on_the_first_page_even_when_old(self):
        rid = await self.waiting_one()
        for n in range(3):
            await self.say(f"幫我查一下第 {n} 份資料")
        first = await self.page(limit=2)
        self.assertEqual([(r["id"] == rid, r["state"]) for r in first["items"]], [(True, "asking"), (False, "done"), (False, "done")])
        self.assertEqual((first["items"][0]["why"], first["items"][0]["can"]), ("在等你回", ["cancel", "due"]))
        rest = await self.page(limit=9, before=first["next"])
        self.assertNotIn(rid, [r["id"] for r in rest["items"]])

    async def test_he_says_never_mind(self):
        rid = await self.waiting_one()
        self.assertTrue((await self.act("cancel", rid))["ok"])
        self.assertEqual((await self.rows())[0]["state"], "cancelled")
        self.assertEqual((await self.act("cancel", rid))["why"], "used")
        told = await self.told("晚安")
        self.assertIn(f"「{ASK}」", told)
        self.assertNotIn("在等他回", told)

    async def test_not_sent_again_from_here(self):
        rid = await self.waiting_one()
        self.assertEqual((await self.act("retry", rid))["why"], "used")


if __name__ == "__main__":
    unittest.main()

"""刪舊路第二步——Discord 剩下的舊路入口搬走，再刪 Discord 舊路專用程式。

搬法（照 xl_commands 表）：
- 確定性的動作（記住／提醒／搜尋／到價／關注／城市按鈕的下一句、「記住：…」）留在指令層：舊 worker 照樣當場做，
  但不再走 Discord 的「等他講完」（work_one Discord 合併分支、humane_plan Discord 分支已刪）。
- 指令層沒接住的話（排在舊 worker 的一般的話、到價認不得、認不得的斜線句子、/dsh <工作>、交辦在等下一句）
  一律交大腦（process_turn 回 XL_HANDOFF → app.discord_handoff → XlChannel.forward），舊 worker 不自己聊、不交 DSH。
- Discord 的 DSH 標題／DSH_DONE、chat_reply 的 Discord 來源附註和桌寵動作那一半、discord_chat 的泡泡和節奏都刪了。
LINE 完全不動（另外驗）。只用假大腦（xl_host.EchoBrain）、假的 send、系統暫存區的 DB；不連 DSH、不打線上埠。"""
from __future__ import annotations

import asyncio
import inspect
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_routes  # noqa: E402
import line_memory  # noqa: E402
import xl_quick
import line_menu  # noqa: E402
import line_schedule  # noqa: E402
import reply_pacing  # noqa: E402
from test_g3_b1_xl_channel import CHAT, Base, discord_chan  # noqa: E402
from test_p2_finish import LINE_OWNER  # noqa: E402

SOURCE = (HERE.parent / "app.py").read_text(encoding="utf-8")


class FakeWebui:
    """指令層要用到的那幾個：記憶清單、模型名（提醒解析時間用 xl_quick.ask_json，另外換掉）。"""
    model = "fake-model"
    terminal = None

    def __init__(self):
        self.standby = None

    async def memories(self):
        return []

    async def reasoning_options(self, model, refresh=False):
        return None  # 斜線句子要先看是不是深查觸發句（reasoning_for 照樣叫一次）


class FakeGateway:
    """discord_gateway.CURRENT["gateway"] 的替身：收發站（真的 XlChannel）＋spawn 記下背景工作。"""

    def __init__(self, xl):
        self.xl, self.tasks = xl, []

    def spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.append(task)
        return task


class OldWorkerBase(Base):
    """舊 worker 拿到一列 Discord（status='queued'）：work_one 處理它。deliver 換成記錄器，不真的送。
    timing：擬人節奏開關。指令層那幾條開著測（開著舊 worker 也不能等）；交大腦的那幾條關著
    （大腦自己的等他講完另有 test_xlparity 測，這裡只看交得過去、她有回）。"""
    timing = "開"

    def setUp(self):
        super().setUp()
        self.webui = FakeWebui()
        self.delivered, self.notices = [], []
        self.gateway = FakeGateway(self.xl)
        self.addCleanup(line_menu.clear_pending, "discord", LINE_OWNER)
        self.addCleanup(app.clear_media, LINE_OWNER)
        discord_routes.set_setting(self.db, LINE_OWNER, "discord_rp_timing", self.timing)

        async def fake_deliver(db, http, channel, job, answer, title, interim, status):
            self.delivered.append((str(job["prompt"]), answer, title))
            return status

        async def fake_notice(db, http, channel, job, text, dedupe=""):
            self.notices.append(text)

        real_gather = reply_pacing.gather

        async def no_gather(*args, **kwargs):
            """舊 worker（收 queued 的）不准再等／併 Discord 列；大腦（收 xl 的）照舊可以。"""
            if kwargs.get("status") != "xl":
                raise AssertionError("old worker must not wait/merge Discord rows any more")
            return await real_gather(*args, **kwargs)

        for target, name, value in ((app, "deliver", fake_deliver), (app, "discord_notice", fake_notice),
                                    (reply_pacing, "gather", no_gather)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.dict(gw.CURRENT, {"gateway": self.gateway})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_old(self, text, event_id="m5001"):
        """這一句排在舊 worker（route 判成 False 的，或沒經過 route 的舊列），work_one 跑一輪；
        交給大腦的話，接著讓假大腦想完、送出泡泡。回 (送出的答案, 收發站送出的字)。"""
        self.enqueue(text, event_id, route=False)
        self.assertEqual(self.status(event_id), ("queued", text))

        async def go():
            current = {}
            channels = {"discord": discord_chan()}
            done = await app.work_one(self.db, None, channels, self.webui, None, False, current)
            if not done:
                done = await app.work_one(self.db, None, channels, self.webui, None, True, current)
            self.assertTrue(done)
            if self.gateway.tasks:
                await asyncio.gather(*self.gateway.tasks)
                while self.host.process_one():
                    pass
                while await self.xl.pump_once(0):
                    pass
        asyncio.run(go())
        return self.delivered, self.send.texts()


# ---------- 搬走的入口 1：按鈕之後的下一句（指令層，當場做，不等） ----------

class ButtonNextLine(OldWorkerBase):
    def test_remind_button_next_line_schedules_the_reminder_right_away(self):
        """按了「新增提醒」再打一句：route 留舊 worker（指令層），提醒真的排進 reminders，回提醒卡，不交大腦。"""
        line_menu.set_pending("discord", LINE_OWNER, "remind")
        self.assertFalse(self.xl.route(LINE_OWNER, "明天早上 8 點繳電話費", CHAT))
        when = time.strftime("%Y-%m-%d 08:00", time.localtime(time.time() + 86400))

        async def parsed(*_a, **_k):
            return {"ok": True, "when": when, "repeat": "none", "text": "繳電話費"}
        with mock.patch.object(xl_quick, "ask_json", parsed):
            delivered, brain = self.run_old("明天早上 8 點繳電話費")
        row = self.db.execute("SELECT channel, sender, text, origin FROM reminders").fetchone()
        self.assertEqual(tuple(row), ("line", LINE_OWNER, "繳電話費", "discord"))  # 在 Discord 設的，到點在 Discord 響
        self.assertEqual(len(delivered), 1)
        self.assertIn("繳電話費", str(delivered[0][1]))
        self.assertEqual(brain, [])
        self.assertEqual(self.status(), ("done", None))
        self.assertIsNone(line_menu.peek_pending("discord", LINE_OWNER))

    def test_remember_button_next_line_saves_the_memory(self):
        line_menu.set_pending("discord", LINE_OWNER, "remember")
        self.assertFalse(self.xl.route(LINE_OWNER, "我不吃香菜", CHAT))
        saved = mock.AsyncMock(return_value={"id": "abcd1234", "content": "我不吃香菜"})
        with mock.patch.object(line_memory, "remember", saved):
            delivered, brain = self.run_old("我不吃香菜")
        self.assertEqual(saved.await_args.args[1], "我不吃香菜")
        self.assertEqual(len(delivered), 1)
        self.assertEqual(brain, [])
        self.assertEqual(self.status(), ("done", None))


# ---------- 搬走的入口 2：「記住：…」純文字指令（指令層） ----------

class RememberSentence(OldWorkerBase):
    def test_remember_colon_is_saved_on_the_spot(self):
        self.assertFalse(self.xl.route(LINE_OWNER, "記住：我不吃香菜", CHAT))
        saved = mock.AsyncMock(return_value={"id": "abcd1234", "content": "我不吃香菜"})
        with mock.patch.object(line_memory, "remember", saved):
            delivered, brain = self.run_old("記住：我不吃香菜")
        self.assertEqual(saved.await_args.args[1], "我不吃香菜")
        self.assertEqual([d[0] for d in delivered], ["記住：我不吃香菜"])
        self.assertEqual(brain, [])

    def test_remember_after_a_held_attachment_still_saves_and_keeps_the_attachment(self):
        """之前只傳了附件（暫存著）再打「記住：…」：以前舊 worker 會把這句當附件的指示交 DSH；
        現在照指令存起來，附件留著等下一句一般的話（大腦一起帶走）。"""
        app.PENDING_MEDIA[LINE_OWNER] = (time.time(), [{"name": "a.png", "path": "", "mime": "image/png"}])
        saved = mock.AsyncMock(return_value={"id": "abcd1234", "content": "這張是我家的貓"})
        with mock.patch.object(line_memory, "remember", saved):
            delivered, brain = self.run_old("記住：這張是我家的貓")
        self.assertEqual(saved.await_args.args[1], "這張是我家的貓")
        self.assertTrue(app.has_media(LINE_OWNER))
        self.assertEqual(brain, [])


# ---------- 搬走的入口 3：goes_to_dsh 對舊路線 Discord 列判 True 的邊角 ----------

class OldRouteEdges(OldWorkerBase):
    timing = "關"

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(app, "work_is_enabled", lambda *_a: True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_command_text_no_longer_gets_a_dsh_title_or_a_dsh_done_notice(self):
        """舊路線＋工作模式開：goes_to_dsh 會把「記住：…」判成交 DSH（標題 DSH 工作、做完 #設定 補 DSH_DONE）。
        現在 Discord 不看 goes_to_dsh：標題是一般的，#設定 不會冒出「交辦的電腦工作做完了」。"""
        self.enqueue("記住：我不吃香菜", "m4999", route=False)
        self.db.execute("DELETE FROM jobs WHERE event_id='m4999'")
        saved = mock.AsyncMock(return_value={"id": "abcd1234", "content": "我不吃香菜"})
        with mock.patch.object(line_memory, "remember", saved):
            delivered, _ = self.run_old("記住：我不吃香菜")
        self.assertEqual(delivered[0][2], "私人助理・Discord")
        self.assertNotIn(discord_routes.DSH_DONE, self.notices)
        self.assertEqual(self.notices, [])

    def test_plain_text_on_the_old_route_goes_to_the_new_brain_not_dsh(self):
        delivered, brain = self.run_old("幫我把桌面的截圖整理一下")
        self.assertEqual(delivered, [])
        self.assertEqual(brain, ["好喔"])
        self.assertEqual(self.notices, [])


# ---------- 指令層沒接住的話：交大腦 ----------

class HandOff(OldWorkerBase):
    timing = "關"

    def test_a_plain_row_left_on_the_old_worker_is_answered_by_the_new_brain(self):
        """例如 bridge 重開前排著的一般的話：舊 worker 不自己聊，交大腦回；那列由收發站收尾。"""
        delivered, brain = self.run_old("今天好累")
        self.assertEqual(delivered, [])
        self.assertEqual(brain, ["好喔"])
        self.assertEqual(self.status(), ("done", None))

    def test_a_spoken_price_alert_goes_to_the_new_brain(self):
        """「漲到 X 通知我」沒有句型規則了：交大腦，由她用 reminder 工具設。"""
        self.assertFalse(app.line_care.is_care_command("火星幣到 100 通知我"))
        delivered, brain = self.run_old("火星幣到 100 通知我")
        self.assertEqual(delivered, [])
        self.assertEqual(brain, ["好喔"])

    def test_unknown_slash_text_goes_to_the_new_brain(self):
        delivered, brain = self.run_old("/hello 你在嗎")
        self.assertEqual(delivered, [])
        self.assertEqual(brain, ["好喔"])

    def test_task_waiting_for_its_next_line_keeps_the_task_intent(self):
        """交辦在等下一句、卻排到舊 worker（只有競態會這樣）：交大腦，【交辦】意圖跟著過去。"""
        line_menu.set_pending("discord", LINE_OWNER, "task")
        self.enqueue("整理桌面截圖", route=False)
        line_menu.set_pending("discord", LINE_OWNER, "task")
        seen = []
        real = self.xl._intent

        async def spy(state, intent, text):
            seen.append(intent)
            return await real(state, intent, text)
        self.db.execute("DELETE FROM jobs")
        with mock.patch.object(self.xl, "_intent", spy):
            delivered, _ = self.run_old("整理桌面截圖")
        self.assertEqual(delivered, [])
        self.assertEqual(seen, ["task"])
        self.assertIsNone(line_menu.peek_pending("discord", LINE_OWNER))

    def test_no_new_brain_channel_means_a_failure_line_not_the_old_chat(self):
        with mock.patch.dict(gw.CURRENT, {"gateway": None}):
            delivered, brain = self.run_old("今天好累")
        self.assertEqual(len(delivered), 1)
        self.assertEqual(brain, [])
        self.assertEqual(self.status(), ("failed", None))


# ---------- 刪掉的程式：Discord 走不到 ----------

class DeletedSegments(unittest.TestCase):
    def test_work_one_has_no_discord_gather_title_or_dsh_done(self):
        source = inspect.getsource(app.work_one)
        self.assertNotIn('elif channel.name == "discord" and not controls', source)
        self.assertNotIn("dsh_title", source)
        self.assertNotIn("DSH_DONE", source)
        self.assertNotIn("discord", inspect.getsource(app.humane_plan))

    def test_discord_chat_no_longer_splits_bubbles_or_paces(self):
        source = inspect.getsource(app.discord_chat)
        self.assertNotIn("bubbles", source)
        self.assertNotIn("pacing(", source)
        self.assertNotIn("pace", inspect.signature(app.send).parameters)

    def test_shared_pieces_the_new_path_reuses_are_still_here(self):
        """還在用的不准刪：reply_pacing.*、transport.Pacing／pace_gap、discord_media.OUTBOX_*、launch_deep。"""
        import discord_media  # noqa: PLC0415
        import transport  # noqa: PLC0415
        for name in ("plan", "gather", "take_turn", "should_quote", "carry_put", "turn_note", "note_out"):
            self.assertTrue(callable(getattr(reply_pacing, name)), name)
        self.assertTrue(hasattr(transport, "Pacing"))
        self.assertTrue(hasattr(transport.DiscordTransport, "pace_gap"))
        self.assertTrue(callable(discord_routes.pacing))
        self.assertTrue(any(n.startswith("OUTBOX_") for n in dir(discord_media)))
        self.assertTrue(callable(app.launch_deep))
        self.assertEqual(discord_routes.DSH_DONE, "交辦的電腦工作她回你了，結果在原本的頻道。")  # 收發站 _task_done 還在用

    def test_no_switch_back_to_the_old_path(self):
        self.assertNotIn("olddel", SOURCE.lower().replace("wo-olddel", ""))
        self.assertNotIn("xl_route", SOURCE)


# ---------- LINE 不動 ----------

class LineUnchanged(unittest.TestCase):
    def test_line_still_waits_with_the_humane_plan(self):
        import sqlite3  # noqa: PLC0415
        db = sqlite3.connect(":memory:")
        with mock.patch.object(reply_pacing, "plan", lambda db_, channel, sender: ("plan", channel)):
            job = {"prompt": "今天好累", "sender": "U1", "reply": "r", "event_id": "e1"}
            self.assertEqual(app.humane_plan(db, app.Channel("line", "s", "t", "U1", ""), job), ("plan", "line"))
            self.assertIsNone(app.humane_plan(db, app.Channel("line", "s", "t", "U1", ""), {**job, "prompt": "/help"}))


if __name__ == "__main__":
    unittest.main()

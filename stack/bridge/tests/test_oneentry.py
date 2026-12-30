"""Discord 的交辦、深查也交給大腦。

只用假大腦（xl_host.EchoBrain）、假的 send（不連 Discord）、系統暫存區的 DB；不連 DSH、不打線上 18792、不花錢。
涵蓋：route（輸入框、按鈕後的下一句、/dsh、深查句子交大腦；記住／提醒…、取消字、斜線照舊留指令層）、
交給大腦的字和【交辦】／【深查】附註、深查各狀態（開始／還在跑／花費上限／關著／開不了）、大腦連不上時深查照開、
交辦做完 #設定 補一則（只一次；深查不補）、交辦的第一行併進後面那則時意圖跟著走、
app.discord_xl_deep 照舊路徑開深查（報告真的送回原頻道、#設定 發 DEEP_DONE）、gateway 把 hook 接上。"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_routes  # noqa: E402
import line_authz  # noqa: E402
import line_menu  # noqa: E402
import line_spend  # noqa: E402
import research  # noqa: E402
import ui_discord  # noqa: E402
import xl_channel  # noqa: E402
import xl_skills  # noqa: E402
from said import said  # noqa: E402
from test_g3_b1_xl_channel import CHAT, TOKEN, Base, DownHost, line_chan  # noqa: E402
from test_p2_finish import LINE_OWNER  # noqa: E402

TASK = "幫我把桌面的截圖整理到一個資料夾"
QUESTION = "台灣電價怎麼計算"


class OneEntry(Base):
    def setUp(self):
        super().setUp()
        line_menu.reset_pending()
        self.addCleanup(line_menu.reset_pending)
        self.deeps, self.notices, self.prompts = [], [], []
        self.deep_result = {"status": "started", "line": "深度研究開始了"}
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), deep=self.deep, notice=self.notice)

        def brain(turn):
            self.prompts.append(said(turn["prompt"]))
            return self.reply
        self.brain.fn = brain

    async def deep(self, job, question):
        self.deeps.append((job["event_id"], job["sender"], job["reply"], question))
        return dict(self.deep_result)

    async def notice(self, job, text):
        self.notices.append((job["reply"], text))
        return True

    def modal(self, action, text):
        return ui_discord.modal_job(action, text)


# ---------- route：哪些交大腦、哪些照舊留指令層 ----------
class Route(OneEntry):
    def test_task_and_deep_boxes_go_to_the_new_brain(self):
        self.assertTrue(self.xl.route(LINE_OWNER, self.modal("task", TASK)))
        self.assertTrue(self.xl.route(LINE_OWNER, self.modal("deep", QUESTION)))

    def test_other_boxes_and_broken_boxes_stay_on_the_command_layer(self):
        for action in ("remember", "remind", "search", "alert", "watch", "city"):
            self.assertFalse(self.xl.route(LINE_OWNER, self.modal(action, "某某")), action)
        self.assertFalse(self.xl.route(LINE_OWNER, ui_discord.MODAL_JOB + "{壞掉"))
        self.assertFalse(self.xl.route(LINE_OWNER, self.modal("task", "")))
        self.assertFalse(self.xl.route(LINE_OWNER, "\x01其他內部標記"))

    def test_next_line_after_the_task_or_deep_button_goes_to_the_new_brain(self):
        for action in ("task", "deep"):
            line_menu.set_pending("discord", LINE_OWNER, action)
            self.assertTrue(self.xl.route(LINE_OWNER, "隨便一句要做的事"), action)
            self.assertFalse(self.xl.route(LINE_OWNER, "取消"), action)  # 取消字照舊路徑（清掉等待）
            self.assertFalse(self.xl.route(LINE_OWNER, "/menu"), action)  # 改打指令：照舊
            line_menu.reset_pending()

    def test_next_line_after_other_buttons_stays_on_the_old_path(self):
        line_menu.set_pending("discord", LINE_OWNER, "remember")
        self.assertFalse(self.xl.route(LINE_OWNER, "我不吃香菜"))

    def test_dsh_work_and_deep_sentences_go_to_the_new_brain(self):
        for text in ("/dsh " + TASK, "/deep " + QUESTION, "幫我深查 颱風路徑"):
            self.assertTrue(self.xl.route(LINE_OWNER, text), text)

    def test_unknown_slash_stays_on_the_command_layer(self):
        self.assertFalse(self.xl.route(LINE_OWNER, "/unknown owner/repo"))

    def test_pending_check_failure_keeps_the_old_path(self):
        with mock.patch.object(line_menu, "peek_pending", side_effect=RuntimeError("boom")):
            self.assertFalse(self.xl.route(LINE_OWNER, "隨便一句"))


# ---------- 交辦：交給大腦、附【交辦】、做完 #設定 補一則 ----------
class Task(OneEntry):
    def test_task_box_reaches_the_brain_with_the_task_note(self):
        self.assertEqual(self.say(self.modal("task", TASK), "i9001"), "forwarded")
        (prompt,) = self.prompts
        self.assertIn(TASK, prompt)
        self.assertIn("【交辦】", prompt)
        self.assertNotIn("\x01", prompt)  # 內部標記不進大腦
        self.assertEqual(self.send.texts(), [self.reply])  # 她的回覆照常送回
        self.assertEqual(self.notices, [(CHAT, discord_routes.DSH_DONE)])  # #設定 補一則，只一次
        self.assertEqual(self.xl.stats["task_notice"], 1)
        self.assertEqual(self.status("i9001")[0], "done")
        self.assertEqual(self.deeps, [])

    def test_line_after_the_task_button_takes_the_pending_and_reaches_the_brain(self):
        line_menu.set_pending("discord", LINE_OWNER, "task")
        self.say(TASK)
        self.assertIsNone(line_menu.peek_pending("discord", LINE_OWNER))  # 等待拿掉了（下一句回到一般聊天）
        (prompt,) = self.prompts
        self.assertIn("【交辦】", prompt)
        self.assertIn(TASK, prompt)
        self.assertEqual(self.notices, [(CHAT, discord_routes.DSH_DONE)])

    def test_dsh_prefix_is_stripped_and_marked_as_task(self):
        self.say("/dsh " + TASK)
        (prompt,) = self.prompts
        self.assertIn("【交辦】", prompt)
        self.assertTrue(prompt.endswith("\n\n" + TASK), prompt)  # 他的話：/dsh 拿掉了（附註裡提到 /dsh 不算）

    def test_plain_chat_gets_no_note_and_no_notice(self):
        self.say("今天下雨")
        self.assertEqual(self.prompts, ["今天下雨"])
        self.assertEqual(self.notices, [])
        self.assertEqual(self.deeps, [])

    def test_task_bubbles_notice_once_after_the_last_bubble(self):
        self.reply = "第一段\n\n第二段\n\n第三段"
        self.say(self.modal("task", TASK), "i9002")
        self.assertGreaterEqual(len(self.send.calls), 1)
        self.assertEqual(self.notices, [(CHAT, discord_routes.DSH_DONE)])

    def test_notice_failure_never_breaks_the_answer(self):
        async def broken(job, text):
            raise RuntimeError("discord down")
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), deep=self.deep, notice=broken)
        self.assertEqual(self.say(self.modal("task", TASK), "i9003"), "forwarded")
        self.assertEqual(self.send.texts(), [self.reply])
        self.assertEqual(self.status("i9003")[0], "done")

    def test_scene_on_keeps_the_task_note_last(self):
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), deep=self.deep, notice=self.notice, scene=True)
        self.say(self.modal("task", TASK), "i9004")
        (prompt,) = self.prompts
        self.assertIn("【交辦】", prompt)
        self.assertLess(prompt.index("【交辦】"), prompt.index(TASK))  # 附註在他的話前面（hint）


# ---------- 深查：照舊路徑在背景開，她用自己的話說現在的狀況 ----------
class Deep(OneEntry):
    def test_deep_box_starts_research_and_tells_the_brain(self):
        self.say(self.modal("deep", QUESTION), "i9101")
        self.assertEqual(self.deeps, [("i9101", LINE_OWNER, CHAT, QUESTION)])
        (prompt,) = self.prompts
        self.assertIn("【深查】", prompt)
        self.assertIn("背景開始", prompt)
        self.assertEqual(self.xl.stats["deep_started"], 1)
        self.assertEqual(self.notices, [])  # 深查的 #設定 通知由深查做完時發（DEEP_DONE），不是這一輪

    def test_natural_sentences_go_to_her_as_plain_chat(self):
        """開不開深查由她聽懂、先問、他按了才算；這裡不看字。"""
        for n, text in enumerate(("幫我深查 颱風路徑怎麼預測", "深入研究所的生活好累喔", "深查一下他到底在想什麼啦哈哈")):
            self.say(text, f"i91{n + 10}")
        self.assertEqual(self.deeps, [])
        self.assertEqual(len(self.prompts), 3)
        self.assertNotIn("【深查】", "".join(self.prompts))

    def test_deep_command(self):
        self.say("/deep " + QUESTION)
        self.assertEqual(self.deeps[0][3], QUESTION)

    def test_line_after_the_deep_button(self):
        line_menu.set_pending("discord", LINE_OWNER, "deep")
        self.say(QUESTION)
        self.assertEqual(self.deeps[0][3:], (QUESTION,))
        self.assertIsNone(line_menu.peek_pending("discord", LINE_OWNER))

    def test_busy_stopped_failed_are_told_honestly(self):
        cases = {"busy": app.DEEP_BUSY, "stopped": line_spend.DEEP_STOPPED, "failed": "深查失敗"}
        for n, (status, line) in enumerate(cases.items()):
            self.prompts.clear()
            self.deep_result = {"status": status, "line": line}
            self.say(self.modal("deep", QUESTION), f"i92{n:02d}")
            (prompt,) = self.prompts
            self.assertIn(xl_channel.DEEP_NOTES[status].format(question=QUESTION)[:20], prompt)
            self.assertIn(line[:10], prompt)  # 系統原本那句給她參考
            self.assertEqual(self.xl.stats["deep_" + status], 1)

    def test_deep_off_explicit_says_it_is_off(self):
        self.deep_result = {"status": "off", "line": research.disabled_notice()}
        self.say("/deep " + QUESTION)
        self.assertIn("目前是關的", self.prompts[0])
        self.assertEqual(self.xl.stats["deep_off"], 1)

    def test_deep_hook_crash_is_reported_as_failed(self):
        async def crash(job, question):
            raise RuntimeError("boom")
        self.xl = self.channel_for(xl_channel.LocalHost(self.host), deep=crash, notice=self.notice)
        self.say(self.modal("deep", QUESTION), "i9301")
        self.assertIn("沒能開始", self.prompts[0])
        self.assertEqual(self.xl.stats["deep_failed"], 1)

    def test_no_deep_hook_is_failed_not_silent(self):
        self.xl = self.channel_for(xl_channel.LocalHost(self.host))
        self.say(self.modal("deep", QUESTION), "i9302")
        self.assertIn("沒能開始", self.prompts[0])


class DeepButton(OneEntry):
    """她先問一次（〔待確認動作〕深查｜題目），他按了「照這樣做」才開始。"""

    def setUp(self):
        super().setUp()
        line_authz.set_option(self.db, LINE_OWNER, "authz_gate", "on")

    def offer(self, *items):
        action = line_authz.offer_items(self.db, LINE_OWNER, items)
        return line_authz.approval_prompt(action["data"])

    def test_nothing_starts_until_he_presses(self):
        self.reply = "這題值得慢慢查，要我開深查嗎？\n〔待確認動作〕深查｜台灣電價怎麼計算"
        self.say("可以幫我好好研究一下電價嗎", "i9110")
        self.assertEqual(self.deeps, [])

    def test_his_press_starts_it_and_she_is_told(self):
        press = self.offer(("深查", "怎麼刪除 D:\\下載 的重複檔"))
        self.say(press, "m9111")
        self.assertEqual([d[3] for d in self.deeps], ["怎麼刪除 D:\\下載 的重複檔"])
        self.assertIn("背景開始", self.prompts[0])
        self.assertNotIn(line_authz.ONLY_THESE, self.brain.calls[0]["prompt"])  # 題目裡有「刪除」也不算他授權動檔案

    def test_other_things_on_the_same_list_still_go_to_her(self):
        self.say(self.offer(("深查", "電價"), ("刪除", "D:\\a.tmp")), "m9112")
        self.assertEqual([d[3] for d in self.deeps], ["電價"])
        self.assertIn("刪除｜D:\\a.tmp", self.prompts[0])

    def test_the_button_works_once(self):
        press = self.offer(("深查", "電價"))
        self.say(press, "m9113")
        self.say(press, "m9114")
        self.assertEqual(len(self.deeps), 1)

    def test_saying_ok_is_not_pressing(self):
        self.assertFalse(line_authz.by_word(("深查", "電價")))
        self.assertTrue(line_authz.by_word(("刪除", "D:\\a.tmp")))

    def test_she_hears_how_to_start_it_only_when_it_is_on(self):
        host = mock.Mock(db=self.db)
        self.assertEqual(xl_skills.deep_note(host), xl_skills.DEEP_OFF)  # 從沒設過就是關著
        self.db.execute("CREATE TABLE IF NOT EXISTS owners (channel TEXT PRIMARY KEY, sender TEXT)")
        self.db.execute("INSERT OR REPLACE INTO owners VALUES ('line', ?)", (LINE_OWNER,))
        self.db.execute("CREATE TABLE IF NOT EXISTS research_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL, "
                        "enabled INTEGER NOT NULL, PRIMARY KEY (channel, sender))")
        app.set_research(self.db, "line", LINE_OWNER, "on")
        self.assertIn("〔待確認動作〕深查｜題目", xl_skills.deep_note(host))
        app.set_research(self.db, "line", LINE_OWNER, "off")
        self.assertEqual(xl_skills.deep_note(host), xl_skills.DEEP_OFF)  # 關著：只說有這個、現在關著，沒有按鈕可寫
        self.assertNotIn("待確認動作", xl_skills.DEEP_OFF)


# ---------- 大腦連不上：深查照開，這則排著 ----------
class Down(OneEntry):
    def test_research_starts_even_when_the_brain_is_down(self):
        xl = self.channel_for(DownHost(), deep=self.deep, notice=self.notice)
        text = self.modal("deep", QUESTION)
        self.enqueue(text, "i9401")
        self.assertEqual(asyncio.run(xl.forward(self.job(text, "i9401"))), "held")
        self.assertEqual(len(self.deeps), 1)  # 報告照樣會在背景做好送來
        self.assertEqual(self.send.texts(), [xl_channel.HOLD_LINE])
        self.assertEqual(self.status("i9401")[0], xl_channel.HOLD_STATUS)
        self.assertEqual(self.notices, [])


# ---------- 交辦的第一行併進後面那則：意圖跟著走 ----------
class Merge(OneEntry):
    def test_intent_rides_on_the_row_that_absorbed_it(self):
        line_menu.set_pending("discord", LINE_OWNER, "task")
        self.enqueue("幫我整理桌面", "m1")
        self.enqueue("截圖放到一個資料夾", "m2")
        row = {"event_id": "m2", "prompt": "幫我整理桌面\n截圖放到一個資料夾"}

        async def fake_gather(state):
            if state["event_id"] == "m1":
                return row
            return row

        self.xl._gather = fake_gather
        self.xl._status = lambda event_id: "xl"

        async def go():
            first = await self.xl.forward(self.job("幫我整理桌面", "m1"))
            second = await self.xl.forward(self.job("截圖放到一個資料夾", "m2"))
            while self.host.process_one():
                pass
            while await self.xl.pump_once(0):
                pass
            return first, second
        self.assertEqual(asyncio.run(go()), ("merged", "forwarded"))
        (prompt,) = self.prompts
        self.assertIn("【交辦】", prompt)
        self.assertIn("幫我整理桌面\n截圖放到一個資料夾", prompt)
        self.assertEqual(self.notices, [(CHAT, discord_routes.DSH_DONE)])


# ---------- app.discord_xl_deep：照舊路徑那一套開深查 ----------
class FakeWebui:
    model = "fake-model"
    context = None

    async def reasoning_options(self, model, refresh=False):
        raise KeyError(model)


class AppDeep(Base):
    def setUp(self):
        super().setUp()
        self.chan = app.Channel("discord", "", TOKEN, LINE_OWNER, "")
        self.job_row = {"event_id": "i9501", "sender": LINE_OWNER, "reply": CHAT, "received_at": 1.0}
        patcher = mock.patch.dict(app.DISCORD, {"db": self.db, "webui": FakeWebui()})
        patcher.start()
        self.addCleanup(patcher.stop)
        app.DEEP_JOB["task"] = None
        self.addCleanup(app.DEEP_JOB.__setitem__, "task", None)

    def run_deep(self):
        return asyncio.run(app.discord_xl_deep(None, self.chan, self.job_row, QUESTION))

    def test_off_returns_off_with_the_old_line(self):
        with mock.patch.object(app, "research_is_enabled", return_value=False):
            self.assertEqual(self.run_deep(), {"status": "off", "line": research.disabled_notice()})

    def test_status_mapping(self):
        with mock.patch.object(app, "research_is_enabled", return_value=True):
            for line, status in ((app.DEEP_BUSY, "busy"), (line_spend.DEEP_STOPPED, "stopped"), ("開始了", "started")):
                with mock.patch.object(app, "launch_deep", return_value=line):
                    self.assertEqual(self.run_deep(), {"status": status, "line": line})
            with mock.patch.object(app, "launch_deep", side_effect=RuntimeError("x")):
                self.assertEqual(self.run_deep()["status"], "failed")
            with mock.patch.dict(app.DISCORD, {"webui": None}):
                self.assertEqual(self.run_deep()["status"], "failed")

    def test_research_really_runs_and_the_report_comes_back_to_the_same_channel(self):
        sent, notes, asked = [], [], []

        async def fake_send(http, channel, job, text, title, **kw):
            sent.append((job["reply"], text, title))
            return True

        async def fake_notice(db, http, channel, job, text, dedupe=""):
            notes.append((job["reply"], text))
            return True

        def fake_research(webui, model, question, *args, **kw):
            asked.append((model, question))

            async def work():
                return "深查報告：電價分段計費…"
            return work()

        async def go():
            result = await app.discord_xl_deep(None, self.chan, self.job_row, QUESTION)
            await app.DEEP_JOB["task"]
            return result
        with mock.patch.object(app, "research_is_enabled", return_value=True), \
                mock.patch.object(app, "answer_research", fake_research), \
                mock.patch.object(app, "send", fake_send), mock.patch.object(app, "discord_notice", fake_notice):
            result = asyncio.run(go())
        self.assertEqual(result["status"], "started")
        self.assertEqual(asked, [(app.ob_brain.model(), QUESTION)])
        self.assertEqual(sent, [(CHAT, "深查報告：電價分段計費…", app.DISCORD_XL_TITLE)])  # 報告直接回原頻道
        self.assertEqual(notes, [(CHAT, discord_routes.DEEP_DONE)])  # #設定 補「深查做完了」

    def test_notice_goes_through_discord_notice(self):
        notes = []

        async def fake_notice(db, http, channel, job, text, dedupe=""):
            notes.append((job["reply"], text))
            return True
        with mock.patch.object(app, "discord_notice", fake_notice):
            self.assertTrue(asyncio.run(app.discord_xl_notice(None, self.chan, self.job_row, discord_routes.DSH_DONE)))
        self.assertEqual(notes, [(CHAT, discord_routes.DSH_DONE)])
        with mock.patch.dict(app.DISCORD, {"db": None}):
            self.assertFalse(asyncio.run(app.discord_xl_notice(None, self.chan, self.job_row, "x")))


# ---------- gateway 把 hook 接上 ----------
class GatewayHooks(Base):
    def test_gateway_wires_deep_and_notice(self):
        calls = []

        async def deep(http, channel, job, question):
            calls.append(("deep", channel.name, question))
            return {"status": "started"}

        async def notice(http, channel, job, text):
            calls.append(("notice", channel.name, text))
            return True
        hooks = {"xl_send": lambda *a, **k: None, "xl_host": xl_channel.LocalHost(self.host), "fast": app.is_fast,
                 "hold": self.hold, "xl_deep": deep, "xl_notice": notice}
        gateway = gw.Gateway(self.db, {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")},
                             app.enqueue, None, hooks=hooks)
        xl = gateway.xl
        self.assertIsNotNone(xl.deep)
        self.assertIsNotNone(xl.notice)
        job = {"event_id": "m1", "sender": LINE_OWNER, "reply": CHAT}
        asyncio.run(xl.deep(job, QUESTION))
        asyncio.run(xl.notice(job, discord_routes.DSH_DONE))
        self.assertEqual(calls, [("deep", "discord", QUESTION), ("notice", "discord", discord_routes.DSH_DONE)])

    def test_gateway_without_hooks_has_none(self):
        hooks = {"xl_send": lambda *a, **k: None, "xl_host": xl_channel.LocalHost(self.host)}
        gateway = gw.Gateway(self.db, {"line": line_chan(), "discord": app.Channel("discord", "", TOKEN, "", "")},
                             app.enqueue, None, hooks=hooks)
        self.assertIsNone(gateway.xl.deep)
        self.assertIsNone(gateway.xl.notice)


# ---------- ui_discord.parse_modal_job：舊 worker 的 unwrap_job 行為不變 ----------
class ModalParse(unittest.TestCase):
    def test_parse_and_unwrap_agree(self):
        self.assertEqual(ui_discord.parse_modal_job(ui_discord.modal_job("task", "  做事  ")), ("task", "做事"))
        for bad in (None, "一般的話", ui_discord.MODAL_JOB + "{", ui_discord.modal_job("nope", "x"),
                    ui_discord.modal_job("task", ""), ui_discord.modal_job("task", "\x01x")):
            self.assertEqual(ui_discord.parse_modal_job(bad), (None, ""), bad)
        line_menu.reset_pending()
        self.addCleanup(line_menu.reset_pending)
        job = {"prompt": ui_discord.modal_job("remember", "我不吃香菜"), "sender": LINE_OWNER, "event_id": "i1",
               "channel": "discord"}
        out = ui_discord.unwrap_job(job)
        self.assertEqual(out["prompt"], "我不吃香菜")
        self.assertEqual(line_menu.peek_pending("discord", LINE_OWNER), "remember")
        self.assertIsNone(ui_discord.unwrap_job({"prompt": ui_discord.modal_job("nope", "x"), "sender": LINE_OWNER}))
        plain = {"prompt": "你好", "sender": LINE_OWNER}
        self.assertIs(ui_discord.unwrap_job(plain), plain)


if __name__ == "__main__":
    unittest.main()

"""從手機的角度走一遍，對的是真的電腦端。

門口、加解密、收件匣、按鈕、指令層（app.work_one）、xl-host 都是真的，資料庫是暫存的；只有腦、模型清單、桌寵行程是假的。
要先裝門口的套件（jwcrypto、segno）。"""
import asyncio
import base64
import datetime
import hashlib
import json
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import app_buttons  # noqa: E402
import app_cards  # noqa: E402
import app_facts  # noqa: E402
import app_inbox  # noqa: E402
import discord_human  # noqa: E402
import discord_routes  # noqa: E402
import line_authz  # noqa: E402
import line_care  # noqa: E402
import line_gpu_flag  # noqa: E402
import line_menu  # noqa: E402
import line_pet  # noqa: E402
import line_schedule  # noqa: E402
import line_web_panel  # noqa: E402
import ob_brain  # noqa: E402
import pet_touch  # noqa: E402
import xl_app  # noqa: E402
import xl_app_say  # noqa: E402
import xl_channel  # noqa: E402
import xl_turn  # noqa: E402
from tests.app1_phone import Phone  # noqa: E402
from tests.test_app1_live import LiveCase  # noqa: E402
from tests.test_app1_run import OWNER  # noqa: E402
from tests.test_app2_phone import NewPhone, buttons, named  # noqa: E402
from tests.test_olddel2 import FakeWebui  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=8))


class PhoneLive(LiveCase):
    phone_class = NewPhone

    def setUp(self):
        super().setUp()
        self.webui, self.busy, self.failed = FakeWebui(), 0, []
        folder = Path(self.tmp.name)
        for patch in (mock.patch.dict("os.environ", {"DSH_LINE_OB_OPTIONS": str(folder / "options.json"),
                                                     line_gpu_flag.ENV: str(folder / "gaming.flag"),
                                                     line_gpu_flag.FREE_ENV: str(folder / "free.flag")}),
                      mock.patch.object(line_pet, "running", lambda: self.pet_on),
                      mock.patch.object(line_pet, "start", lambda: self.pet("start")),
                      mock.patch.object(line_pet, "stop", lambda: self.pet("stop"))):
            patch.start()
            self.addCleanup(patch.stop)
        self.pet_on, self.acts = True, []

    def pet(self, what):
        self.acts.append(what)
        self.pet_on = what == "start"
        return "桌寵開好了。" if self.pet_on else "桌寵關掉了。"

    def hooks(self):
        return {**super().hooks(), "status_view": self.status_view}

    async def status_view(self, _owner):
        return {}

    async def opened(self):
        with mock.patch("tests.test_app1_live.Phone", self.phone_class):
            live = await super().opened()
        for lane in (False, True):
            task = asyncio.create_task(self.worker(lane))
            self.addAsyncCleanup(self.end, task)
        return live

    async def end(self, task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def worker(self, controls):
        """app.worker 那個迴圈：真的 work_one。"""
        while True:
            self.busy += 1
            current = {}
            try:
                done = await app.work_one(self.db, None, self.channels, self.webui, None, controls, current)
            except Exception as exc:  # noqa: BLE001 - 測試要看得到是什麼錯
                self.failed.append(f"{type(exc).__name__}: {exc}")
                with self.db:
                    self.db.execute("UPDATE jobs SET status='failed' WHERE channel=? AND event_id=?", current["key"])
                done = True
            finally:
                self.busy -= 1
            await asyncio.sleep(0 if done else 0.01)

    async def settle(self):
        await self.work()
        for _ in range(500):
            if not self.db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running')").fetchone():
                break
            await asyncio.sleep(0.01)
        await asyncio.gather(*self.live.app._tasks)
        await self.work()
        return await self.phone.poll()

    async def say(self, text, **more):
        ident = str(uuid.uuid4())
        status, body = await self.phone.call("messages", id=ident, text=text, **more)
        self.assertEqual((status, body["ok"]), (200, True), body)
        await self.settle()
        return ident

    async def press(self, action, value=None, ident=None):
        ident = ident or str(uuid.uuid4())
        answer = await self.phone.press(action, value, ident)
        await self.settle()
        return ident, answer

    def chat(self):
        """聊天裡看得到的泡泡（不含卡片更新、按鈕下面的小字）。"""
        return [tuple(row) for row in self.db.execute(
            "SELECT role, text FROM app_inbox WHERE type='message' AND room='chat' ORDER BY seq")]

    def under(self, ident):
        """這顆按下去之後，按鈕下面那句小字。"""
        return next((item["text"] for item in self.phone.under.values() if item["extra"]["id"] == ident), "")

    def remind(self, what, hours=3):
        now = line_schedule.now_taipei()
        return line_schedule.store(self.db, "line", OWNER, what, now + datetime.timedelta(hours=hours), "", now)


class CardTests(PhoneLive):
    async def test_every_page_opens(self):
        """十二張卡都打得開，而且都有東西可看。"""
        await self.opened()
        for name in ("console", "menu", "status", "remind", "alert", "morning", "notify", "voice", "memory", "models",
                     "work", "computer"):
            with self.subTest(name=name):
                card = await self.phone.view(name)
                self.assertTrue(card["title"])
                self.assertTrue(buttons(card))
                self.assertNotIn("/", "".join(action["label"] for action in buttons(card)))
        self.assertEqual(self.failed, [])
        self.assertEqual(self.asked, [])  # 打開卡片不叫她
        self.assertEqual(self.chat(), [])  # 也不留在聊天裡

    async def test_a_reminder_can_be_added_seen_and_cancelled(self):
        """輸入框、清單、取消。時間照真的解析流程，只有問模型那一步是假的。"""
        live = await self.opened()
        card = await self.phone.view("remind")
        due = (line_schedule.now_taipei() + datetime.timedelta(hours=5)).strftime("%Y-%m-%d %H:%M")

        async def parsed(*_a, **_kw):
            return {"ok": True, "text": "繳電話費", "when": due, "repeat": "none"}
        with mock.patch.object(line_schedule.xl_quick, "ask_json", parsed):
            _ident, answer = await self.press(named(card, "新增提醒"), "五個小時後繳電話費")
        self.assertTrue(answer["ok"], answer)
        card = await self.phone.view("remind")
        self.assertIn("繳電話費", str(card))
        cancel = next(action for action in buttons(card) if action.get("confirm"))
        self.assertEqual(cancel["style"], "danger")
        ident, answer = await self.press(cancel)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.db.execute("SELECT count(*) FROM reminders WHERE done=0").fetchone()[0], 0)
        self.assertIn("目前沒有提醒", str(self.phone.cards["view:remind"]))  # 卡片自己換新
        again = await self.phone.press(cancel, None, ident)  # 斷線重送同一次按下去
        self.assertTrue(again["ok"])
        self.assertEqual((await self.phone.press(cancel))["why"], "used")  # 再按一次舊的那顆
        self.assertTrue(live.known("act:" + ident))

    async def test_memory_is_managed_from_the_phone(self):
        """記住、挑一條、標失效（先問一次）；沒有永久刪除。寫進記憶那一步換成假的。"""
        await self.opened()
        kept, done = [], []

        async def remember(_webui, text, **_kw):
            kept.append(text)
            return {"id": "abcdef123456"}

        async def state(_webui):
            return {"items": [{"id": "abcdef123456", "text": "對蝦子過敏", "kind": "user"}]}

        async def act(_db, _webui, _sender, body, _hooks):
            done.append((body["op"], body["value"]))
            return "標成失效了。"
        with mock.patch.object(app.line_memory, "remember", remember), mock.patch("line_memview.state", state), \
                mock.patch.object(app, "panel_hooks", lambda *_a: {"memory_events": self.nothing}), \
                mock.patch.object(app.line_web_panel, "act", act):
            ident, _ = await self.press(named(await self.phone.view("memory"), "記住"), "我不吃香菜")
            self.assertEqual(kept, ["我不吃香菜"])
            self.assertIn("已記住", self.under(ident))
            page = lambda: self.phone.cards["view:memory"]  # noqa: E731
            await self.press(named(page(), "管理記憶"))
            pick = next(action for action in buttons(page()) if action["type"] == "select")
            await self.press(pick, "0")
            self.assertIn("對蝦子過敏", str(page()))
            self.assertFalse([a for a in buttons(page()) if "刪" in a["label"]])
            await self.press(named(page(), "失效"))
            self.assertEqual(done, [])  # 還沒確定
            await self.press(named(page(), "確定"))
        self.assertEqual(done, [("memory_invalid", "abcdef123456")])
        self.assertIn("標成失效了", str(page()))
        self.assertEqual(self.failed, [])

    async def nothing(self):
        return []

    async def test_a_price_alert_and_help(self):
        """到價加得進、取消得掉（只有查報價那一步是假的）；說明寫的是 App 真的有的東西。"""
        await self.opened()

        async def resolve(_booster, _what):
            return "2330.TW", "台積電", {"price": 2100.0}
        with mock.patch.object(line_care, "_resolve", resolve):
            await self.press(named(await self.phone.view("alert"), "新增"), "台積電 2400")
        self.assertIn("台積電 漲到 2400", str(self.phone.cards["view:alert"]))
        await self.press(named(self.phone.cards["view:alert"], "取消"))
        self.assertIn("目前沒有到價通知", str(self.phone.cards["view:alert"]))
        await self.press(named(await self.phone.view("menu"), "使用說明"))
        said = "\n".join(text for _r, text in self.chat())
        self.assertIn("控制台", said)
        self.assertNotIn("還沒有選單按鈕", said)

    async def test_switches_really_switch(self):
        """按了，設定真的變，卡片畫面也變。"""
        await self.opened()
        for view, label, check in (
                ("notify", "開著，按一下關掉",
                 lambda: "關著，按一下打開" in [a["label"] for a in buttons(self.phone.cards["view:notify"])]),
                ("voice", "關閉", lambda: "目前：關閉" in str(self.phone.cards["view:voice"])),
                ("models", "思考低", lambda: named(self.phone.cards["view:models"], "✓ 思考低")),
                ("morning", "08:00", lambda: line_schedule.morning_row(self.db, "line", OWNER)["at"] == "08:00"),
                ("work", "開啟工作模式", lambda: "已開啟" in str(self.phone.cards["view:work"]))):
            with self.subTest(view=view):
                before = await self.phone.view(view)
                _ident, answer = await self.press(named(before, label))
                self.assertTrue(answer["ok"], answer)
                self.assertNotEqual([a["label"] for a in buttons(before)] + [s["title"] for s in before["sections"]],
                                    [a["label"] for a in buttons(self.phone.cards["view:" + view])]
                                    + [s["title"] for s in self.phone.cards["view:" + view]["sections"]])
                self.assertTrue(check())
        self.assertEqual(self.failed, [])

    async def test_buttons_say_what_they_are_now(self):
        """手機上看不到左右位置和顏色，現在是開是關、選了哪個要寫在字上；打開自己的按鈕叫重新整理。"""
        await self.opened()
        with mock.patch("transport.discord_enabled", return_value=True):
            card = await self.phone.view("notify")
            self.assertNotIn("按右邊", json.dumps(card, ensure_ascii=False))
            routes = ("Discord＋App", "Discord", "App")
            chosen = [a["label"] for a in buttons(card) if a["label"].startswith("✓ ")]
            self.assertEqual(len(chosen), 1, chosen)
            self.assertEqual([a["label"] for a in buttons(card)][-5:-2],   # 後面還有「配對的手機」和「重新整理」
                             ["✓ " + label if "✓ " + label in chosen else label for label in routes])
            await self.press(next(a for a in buttons(card) if a["label"] == "App"))
            self.assertIn("✓ App", [a["label"] for a in buttons(self.phone.cards["view:notify"])])
        work = await self.phone.view("work")
        self.assertEqual([a["label"] for a in buttons(work) if a.get("view") == "work"], ["重新整理"])

    async def test_her_model_and_where_he_is(self):
        """換模型存進同一個設定；說「我離開一下」交給桌寵那一份狀態。"""
        hooks, told = self.hooks, []
        pet = mock.Mock(set_manual=lambda mode, hours=None: told.append((mode, hours)))
        self.hooks = lambda: {**hooks(), "pet": lambda: pet}
        await self.opened()
        with mock.patch("line_control_status.facts", lambda *_a: [("你在不在", "在電腦前")]):
            for label in ("我離開一下", "勿擾 2 小時", "讓她自己判斷"):
                await self.press(named(await self.phone.view("computer"), label))
        self.assertEqual([mode for mode, _hours in told], ["away", "dnd", "auto"])
        await self.press(named(await self.phone.view("models"), "Sonnet"))
        self.assertIn("sonnet", ob_brain.model())
        self.assertEqual((self.asked, self.chat()), ([], []))

    async def test_cards_hide_keys(self):
        """卡片裡的字也過遮金鑰那一道。"""
        await self.opened()
        fake = "sk-ant-" + "api03-" + "Ab1" * 30
        self.remind("換掉 " + fake)
        self.assertNotIn(fake, str(await self.phone.view("remind")))

    async def test_the_phone_finds_the_new_app(self):
        """安裝檔放在電腦的那個位置，手機看得到、拿得到；沒放就沒有。"""
        live = await self.opened()
        self.assertEqual(live.gateway.apk_path.name, "buddy.apk")
        live.gateway.apk_path = Path(self.tmp.name) / "buddy.apk"
        self.assertIsNone((await self.phone.call("status"))[1]["app"])
        live.gateway.apk_path.write_bytes(b"apk" * 1000)
        live.app.files.version = lambda _path: ("0.2.0", 7)
        info = (await self.phone.call("status"))[1]["app"]
        self.assertEqual((info["version"], info["code"], info["size"]), ("0.2.0", 7, 3000))
        part = (await self.phone.call("blob_get", id=info["file"], part=0))[1]
        self.assertEqual(hashlib.sha256(base64.b64decode(part["data"])).hexdigest(), info["sha256"])

    async def test_graphics_card_and_pet(self):
        """顯卡、桌寵、不看電腦。直接做，不進聊天、不叫她。"""
        await self.opened()
        ident, _ = await self.press(named(await self.phone.view("console"), "我在玩遊戲"))
        self.assertTrue(line_gpu_flag.path().exists())
        self.assertIn("等你玩完再傳", self.under(ident))
        self.assertIn(line_gpu_flag.LABEL_GAMING, str(self.phone.cards["view:console"]))
        await self.press(named(self.phone.cards["view:console"], "顯卡可以用"))
        self.assertFalse(line_gpu_flag.path().exists())
        await self.press(named(self.phone.cards["view:console"], "強制可用"))
        self.assertTrue(line_gpu_flag.free_path().exists())
        ident, _ = await self.press(named(await self.phone.view("computer"), "關掉桌寵"))
        self.assertEqual((self.acts, self.under(ident)), (["stop"], "桌寵關掉了。"))
        self.assertTrue(named(self.phone.cards["view:computer"], "打開桌寵"))
        await self.press(named(self.phone.cards["view:computer"], "結束用電腦"))
        card = self.phone.cards["view:computer"]
        self.assertFalse([a for a in buttons(card) if "用電腦" in a["label"] or "看電腦" in a["label"]])
        self.assertIn("請在電腦上按", str(card))  # 只能關，要開得在電腦上
        self.assertEqual((self.asked, self.chat()), ([], []))

    async def test_new_chat_asks_first_and_then_starts_a_new_one(self):
        """開新對話：先問一次，按了才開，開好會說。"""
        live = await self.opened()
        turned = []

        async def rotate():
            turned.append(1)
        live.channel.host.rotate = rotate
        new = named(await self.phone.view("menu"), "開新對話")
        self.assertTrue(new["confirm"])
        self.assertEqual(turned, [])
        ident, answer = await self.press(new)
        self.assertTrue(answer["ok"])
        self.assertEqual(turned, [1])
        self.assertTrue(self.under(ident))

    async def test_work_handed_over_from_the_box_goes_to_her(self):
        """交辦的字交給她本人（同一個大腦、同一道授權），她在聊天裡回。"""
        await self.opened()
        self.reply = "好，我去整理"
        ident, answer = await self.press(named(await self.phone.view("work"), "交辦工作"), "把下載資料夾照月份分好")
        self.assertTrue(answer["ok"], answer)
        self.assertIn("把下載資料夾照月份分好", self.asked[0]["prompt"])
        self.assertEqual(self.chat(), [("me", "把下載資料夾照月份分好"), ("her", "好，我去整理")])
        self.assertEqual(self.under(ident), "她在聊天裡回你了。")

    async def test_the_other_input_boxes_do_their_job(self):
        """記住和交辦在別條；這裡是搜尋、早報關注、早報城市。結果留在卡片上或按鈕下面，不進聊天。"""
        await self.opened()
        ident, answer = await self.press(named(await self.phone.view("memory"), "搜尋記憶"), "生日")
        self.assertTrue(answer["ok"], answer)
        self.assertIn("生日", self.under(ident))
        for label, value in (("改關注清單", "2330 美元"), ("其他城市", "花蓮")):
            await self.press(named(await self.phone.view("morning"), label), value)
            self.assertIn(value, str(self.phone.cards["view:morning"]))
        self.assertEqual(self.chat(), [])
        self.assertEqual(self.asked, [])

    async def test_deep_research_from_the_card(self):
        """打開開關、輸入問題，她先回一句，報告做完也送進聊天。"""
        import app  # noqa: PLC0415
        hooks = self.hooks
        self.hooks = lambda: {**hooks(), "deep": app.discord_xl_deep}
        await self.opened()

        async def report(*_a, **_k):
            return "報告：量子電腦還在早期。"
        self.reply = "好，我開始查了"
        with mock.patch.dict(app.DISCORD, {"db": self.db, "webui": object()}), \
                mock.patch("app.answer_research", report), mock.patch.dict(app.DEEP_JOB, {"task": None}):
            self.assertEqual(named(await self.phone.view("menu"), "深度研究")["view"], "deep")
            await self.press(named(await self.phone.view("deep"), "開啟深度研究"))
            # 按完還是這一張（以前會跳回全部功能），接著就能問
            ident, answer = await self.press(named(self.phone.cards["view:deep"], "提出研究問題"), "量子電腦現況")
            self.assertTrue(answer["ok"], answer)
            await app.DEEP_JOB["task"]
            await self.settle()
        self.assertIn("量子電腦現況", self.asked[0]["prompt"])
        self.assertEqual(set(self.chat()), {("me", "量子電腦現況"), ("her", "好，我開始查了"),
                                             ("her", "報告：量子電腦還在早期。")})


class ChatTests(PhoneLive):
    def hint(self):
        return self.asked[-1]["prompt"]

    async def chosen(self, text):
        """她回「晚安」並選了 🌙：標記由真的 xl_turn 拿掉、記進資料庫。"""
        self.host.turn = xl_turn.TurnFlow(db=self.db, finish=lambda body, **_: {"text": body})
        self.reply = "晚安[表情:🌙]"
        return await self.say(text)

    async def test_quote_reaches_her(self):
        """引用她說過的；查不到時她知道抓不到是哪一句。手機送的原文不算。"""
        live = await self.opened()
        live.channel.scene = True
        self.reply = "我最近在看一部貓的紀錄片"
        await self.say("在幹嘛")
        hers = next(key for key, item in self.phone.screen.items() if item["role"] == "her")
        self.reply = "好喔"
        ident = await self.say("哪一部", quote={"key": hers, "text": "手機亂寫的"})
        self.assertIn("我最近在看一部貓的紀錄片", self.hint())
        self.assertNotIn("手機亂寫的", self.hint())
        self.assertEqual(self.phone.screen["self:" + ident]["quote"]["key"], hers)
        await self.say("那這句呢", quote={"key": "no-such-key"})
        self.assertIn("那句抓不到", self.hint())

    async def test_reactions_both_ways(self):
        """他按的，她下一句就知道（說一次）；她選的按在他那一則上，字裡不會漏出標記。"""
        live = await self.opened()
        live.channel.scene = True
        ident = await self.chosen("我要睡了")
        self.assertIn(("her", "🌙"), self.phone.marks["self:" + ident])
        self.assertEqual([text for text, _k, _r in self.box() if text], ["晚安"])
        hers = next(key for key, item in self.phone.screen.items() if item["role"] == "her")
        self.assertEqual(self.phone.screen[hers]["text"], "晚安")
        self.assertTrue((await self.phone.call("react", id=str(uuid.uuid4()), key=hers, emoji="❤️", on=True))[1]["ok"])
        self.reply = "好喔"
        await self.say("早安")
        self.assertIn("❤", self.hint())
        await self.say("吃了沒")
        self.assertNotIn("❤", self.hint())

    async def test_a_command_from_just_before_a_restart_waits_for_the_app(self):
        """重開時 App 還沒接上：排著的指令先留著，接上以後才做，答案送得到。Discord 的照做，不等 App。"""
        with self.db:
            for channel in ("app", "discord"):
                self.db.execute("INSERT INTO jobs VALUES (?, 'c-1', 'nobody', '/pc', ?, ?, ?, 'queued')", (channel, channel, time.time(), time.time()))
        channels = {"discord": app.Channel("discord", "", "", OWNER, "")}
        states = lambda: dict(self.db.execute("SELECT channel, status FROM jobs").fetchall())  # noqa: E731
        for lane in (False, True):
            await app.work_one(self.db, None, channels, None, None, lane, {})
        self.assertEqual(states(), {"app": "queued", "discord": "skipped"})
        with mock.patch.dict(app.transport.APP_SINK, {"send": object()}):
            for lane in (False, True):
                await app.work_one(self.db, None, {**channels, "app": app.Channel("app", "", "", OWNER, "")}, None, None, lane, {})
        self.assertEqual(states()["app"], "skipped")

    async def test_reactions_off(self):
        """設定關掉「她也會按表情」就不按，標記照樣不漏。"""
        await self.opened()
        with mock.patch.object(self.live.channel, "react_on", lambda _sender: False):
            await self.chosen("我要睡了")
        self.assertEqual(self.phone.marks, {})
        self.assertEqual([text for text, _k, _r in self.box()], ["晚安"])

    async def test_choices_are_buttons_and_count_as_his_words(self):
        """按下去＝他說了那句，有自己的泡泡；不是授權。"""
        await self.opened()
        self.reply = "你想先看哪個〔選項：貓｜狗〕"
        await self.say("推薦影片")
        item = next(item for item in self.phone.screen.values() if item["role"] == "her" and item["actions"])
        self.assertEqual([(a["type"], a["label"]) for a in item["actions"][:2]], [("choice", "貓"), ("choice", "狗")])
        self.reply = "好，貓"
        ident, answer = await self.press(item["actions"][0])
        self.assertTrue(answer["ok"])
        self.assertIn("貓", self.asked[-1]["prompt"])
        self.assertEqual(self.phone.screen["self:" + ident]["text"], "貓")

    async def test_thumbs(self):
        """👍👎 記進同一張表；👎 之後可以補一句。"""
        await self.opened()
        discord_routes.set_setting(self.db, OWNER, "feedback", "all")
        with mock.patch("line_feedback.mode", lambda *_a: "all"):
            await self.say("嗨")
        item = next(item for item in self.phone.screen.values() if item["role"] == "her")
        down = next(a for a in item["actions"] if a["type"] == "feedback" and a["label"] == "👎")
        ident, answer = await self.press(down)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.db.execute("SELECT rating FROM feedback").fetchone()[0], -1)
        self.assertTrue(self.under(ident))
        self.assertTrue([a for item in self.phone.under.values() for a in item["actions"]])  # 補一句的按鈕

    async def test_waiting_note_turns_into_the_answer(self):
        """等太久先說處理中，她回了就改成那一則；手機上只剩一則。"""
        live = await self.opened()
        await self.phone.poll()  # 手機連上時說它會什麼
        ident = str(uuid.uuid4())
        await self.phone.call("messages", id=ident, text="幫我想一下")
        while live.background:
            await asyncio.gather(*live.background)
        self.assertEqual(await live.channel.interim_due(time.time() + 60), 1)
        await self.phone.poll()
        self.assertEqual([i["text"] for i in self.phone.screen.values() if i["role"] == "her"], [discord_routes.INTERIM])
        self.reply = "想好了"
        await self.settle()
        self.assertEqual([i["text"] for i in self.phone.screen.values() if i["role"] == "her"], ["想好了"])

    async def test_offline_deadline_and_open_are_only_facts(self):
        """過了時間就不送；沒過的她知道這個時間。打開 App 只是一件事實，不會讓她馬上說話。"""
        live = await self.opened()
        live.channel.scene = True
        self.assertEqual((await self.phone.call("messages", id="late", text="晚餐吃什麼", expires_at=time.time() - 5))[1]["why"],
                         "expired")
        self.assertEqual(self.asked, [])
        await self.say("晚餐吃什麼", expires_at=time.time() + 3600)
        self.assertIn("就不用理它了", self.hint())
        await self.say("你好")
        self.assertNotIn("就不用理它了", self.hint())
        asked = len(self.asked)
        await self.phone.call("facts", id="f1", items=[{"kind": "app_open", "at": time.time() - 3600}])
        await self.settle()
        self.assertEqual(len(self.asked), asked)
        await self.say("我回來了")
        self.assertIn("打開過手機上的 App", self.hint())

    async def test_touch_is_told_as_it_happened(self):
        """看不懂的當 tap；反應是她的。"""
        live = await self.opened()
        live.channel.scene = True
        for index, (part, kind, words) in enumerate((("head", "pat", "摸了你的頭"), ("face", "tease", "逗了你"),
                                                      ("hug", "hug", "抱"))):
            with self.subTest(kind=kind):
                self.assertTrue((await self.phone.call("touch", id=f"t{index}", part=part, kind=kind, n=1, at=time.time()))[1]["ok"])
                asked = len(self.asked)
                await self.say(f"嗨{index}")
                self.assertEqual(len(self.asked), asked + 1)
                self.assertIn(words, self.hint())

    async def test_system_and_daily_have_their_own_rooms(self):
        """系統訊息和日常各有自己的房間，不混進聊天。"""
        live = await self.opened()
        xl_app_say.system(self.db, OWNER, "備份失敗")
        xl_app_say.daily(self.db, OWNER, "今天畫了一張圖", "d1")
        await self.phone.poll()
        self.assertEqual([(item["room"], item["text"]) for item in self.phone.screen.values()],
                         [("system", "備份失敗"), ("daily", "今天畫了一張圖")])
        self.assertEqual(self.chat(), [])
        with mock.patch.object(live.app, "standby_now", lambda: True):
            xl_app_say.system(self.db, OWNER, "週報")
            await self.phone.poll()
            self.assertNotIn("週報", str(self.phone.screen))
        await self.phone.poll()
        self.assertIn("週報", str(self.phone.screen))

    async def test_her_markdown_is_marked_and_faces_are_not(self):
        """她用了 Markdown 才標 md，手機才會畫成粗體和清單；平常說話、顏文字、井字標籤照原樣。"""
        live = await self.opened()
        for index, (text, want) in enumerate((
                ("**重點**：先存檔", "md"), ("跑 `git status` 看看", "md"), ("- 牛奶\n- 蛋", "md"), ("1. 開\n\n2. 關", "md"),
                ("```\nprint(1)\n```", "md"), ("## 結論\n好", "md"), ("看[這篇](https://example.com/a)", "md"),
                ("> 他說的\n嗯", "md"), ("| a | b |\n|---|---|\n| 1 | 2 |", "md"),
                ("好，我記著", "plain"), ("(*´∀`*) 早 (´・ω・`)", "plain"), ("- 才不要", "plain"), ("#貓 好可愛", "plain"),
                ("3 * 4 * 5 ** 2", "plain"), ("> < 痛", "plain"), ("**", "plain"), ("[mem_a87a] 這條", "plain"),
                ("我 5. 才睡\n然後 3. 起來", "plain"))):
            self.assertEqual(app_inbox.written(text), want, text)
            live.app.proactive(f"md{index}", text)
        live.app.proactive("sys", "**備份** 失敗", kind="system", room="system")
        await self.phone.poll()
        got = {item["key"]: item["format"] for item in self.phone.screen.values()}
        self.assertEqual((got["md0"], got["md9"], got["sys"]), ("md", "plain", "plain"))
        await live.app.send({"key": "r1", "event_id": "e1"}, "**好**")
        await self.phone.poll()
        self.assertEqual({item["key"]: item["format"] for item in self.phone.screen.values()}["r1"], "md")

    async def test_presence_is_the_same_line_as_discord(self):
        """她在做什麼。沒在做什麼就空著，不拿「顯卡：可用」「幾件還沒收尾」這種系統字來填。"""
        live = await self.opened()
        live.app.presence()
        await self.phone.poll()
        self.assertEqual((self.phone.presence["text"], self.phone.presence["extra"]["mood"]), ("", ""))
        self.assertFalse(live.app.presence())  # 沒變就不送
        line_gpu_flag.set_mode("yield")
        self.assertTrue(live.app.presence())
        await self.phone.poll()
        self.assertEqual(self.phone.presence["text"], line_gpu_flag.LABEL_GAMING)


class WorkModeTests(PhoneLive):
    """工作模式：從 App 開關和在 Discord、設定頁一樣，不另外要什麼。"""

    def on(self):
        return app.work_is_enabled(self.db, app.HOME, OWNER)

    def held(self):
        return [note[1:] for note in self.notes if note[0] == "app_unlock"]

    async def test_button_and_typing_both_open_and_close_it(self):
        await self.opened()
        for way in ("button", "typed"):
            action = named(await self.phone.view("work"), "開啟工作模式")
            self.assertNotIn("unlock", action)
            if way == "button":
                self.assertTrue((await self.press(action))[1]["ok"])
                self.assertIn("已開啟", str(self.phone.cards["view:work"]))
            else:
                await self.say("/dsh on")
            self.assertTrue(self.on(), way)
            if way == "button":
                self.assertTrue((await self.press(named(self.phone.cards["view:work"], "關閉工作模式")))[1]["ok"])
            else:
                await self.say("/dsh off")
            self.assertFalse(self.on(), way)
        self.assertEqual((self.held(), self.asked), ([], []))   # 沒擋，也沒叫她

    async def test_talking_about_it_is_just_chat(self):
        await self.opened()
        self.reply = "好啊"
        lines = ("幫我開啟工作模式", "工作模式是什麼", "我打了 /dsh on 沒反應", "/dsh 幫我整理桌面的截圖")
        for text in lines:
            await self.say(text)
        self.assertEqual(len(self.asked), len(lines))
        self.assertEqual((self.held(), self.on()), ([], False))
        await self.say("/dsh")  # 只是打開那張卡
        self.assertIn("工作模式", str(list(self.phone.screen.values())[-1]["card"]))
        self.assertEqual(self.held(), [])

    async def test_discord_and_the_settings_page_still_open_it(self):
        await self.opened()
        discord, now = app.Channel("discord", "", "", OWNER, ""), time.time()
        for n, (text, want) in enumerate((("/dsh on", True), ("/dsh off", False))):
            app.enqueue(self.db, discord, [(f"d{n}", OWNER, text, "222", (now + n) * 1000)], now + n)
            self.assertIs(self.on(), want)

        def set_work(sender, on):  # app.py 給設定頁的就是這一支
            app.apply_work_switch(self.db, sender, line_menu.DSH_ON if on else line_menu.DSH_OFF, now + 5)
        said = await line_web_panel.act(self.db, None, OWNER, {"op": "work", "value": True}, {"set_work": set_work})
        self.assertIn("工作模式開了", str(said))
        self.assertTrue(self.on())
        self.assertEqual(self.held(), [])

    async def test_approving_is_unchanged(self):
        """「照這樣做」：走原本的 approve，電腦這邊不多要一個欄位。"""
        live = await self.opened()
        items = [("改檔案", "test.txt")]
        line_authz.PENDING[OWNER] = {"token": "ab12cd34", "items": items, "turn": None, "expires": time.time() + 600}
        self.addCleanup(line_authz.PENDING.pop, OWNER, None)
        await live.app.send({"event_id": "a", "key": "a:0"}, "可以嗎", actions=(line_authz.button("ab12cd34", items),))
        await self.settle()
        item = self.phone.screen["a:0"]
        action, = item["actions"]
        self.assertEqual((action["type"], "unlock" in action), ("approve", False))
        answer = (await self.phone.call("approve", seq=item["seq"], token=action["token"]))[1]
        self.assertTrue(answer["ok"], answer)
        await self.settle()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.held(), [])


class OldPhoneLive(PhoneLive):
    phone_class = Phone

    async def test_an_old_phone_sees_what_it_always_saw(self):
        """舊手機程式對新電腦：照樣能聊，不會先收到「處理中」，表情標記不漏，答案一則一則是字。"""
        live = await self.opened()
        self.reply = "好喔〔選項：貓｜狗〕"
        ident = str(uuid.uuid4())
        await self.phone.call("messages", id=ident, text="在嗎")
        while live.background:
            await asyncio.gather(*live.background)
        self.assertEqual(await live.channel.interim_due(time.time() + 60), 0)
        await self.settle()
        hers = [item for item in self.phone.saved.values() if item["role"] == "her"]
        self.assertEqual(len(hers), 1)
        self.assertTrue(hers[0]["text"].startswith("好喔"))
        self.assertIn("貓", str(hers[0]))


del LiveCase


if __name__ == "__main__":
    unittest.main()

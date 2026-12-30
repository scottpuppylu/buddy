"""桌寵接到大腦（xl-host channel="pet"）、桌寵只回報事實、show_bubble 介面、
她在做什麼（current_doing）顯示在桌寵狀態和 Discord 狀態列、「他剛用手機傳」改看 last_heard.from_jobs。
全部用假的 dsh-pet／假 xl-host／記憶體 sqlite，不碰真的服務。"""
import asyncio
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_deliver  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_pet_worker as W  # noqa: E402
import xl_channel  # noqa: E402
import xl_idle  # noqa: E402
import xl_pet  # noqa: E402
import test_pet_worker as TW  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\nfake"
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


def run(coro):
    return asyncio.run(coro)


class FakeHost:
    """假 xl-host：receive 記下事件；take_channel 依序吐出事先排好的批次；ack 記下來。"""

    def __init__(self, batches=None, closed=None, rid=None):
        self.events, self.acks, self.takes = [], [], []
        self.batches = list(batches or [])
        self.closed = list(closed or [])
        self.rid = rid

    async def receive(self, event):
        self.events.append(event)
        rid = self.rid or f"xlh-pet-{event['message_id']}"
        return {"ok": True, "request_id": rid, "author": "owner", "queued": 1}

    async def take_channel(self, channel, wait):
        self.takes.append((channel, wait))
        items = self.batches.pop(0) if self.batches else []
        closed, self.closed = self.closed, []
        if not items and not closed:
            await asyncio.sleep(0)
        return items, closed

    async def ack(self, key, ok, result=None, ids=None):
        self.acks.append((key, ok, result))
        return {"ok": True}


def bubble(rid, seq, total, text):
    return {"key": f"ob:{rid}:{seq}", "request_id": rid, "seq": seq, "total": total, "channel": "pet",
            "target": "pet", "text": text, "sender": "owner", "author": "owner", "received_at": 0, "files": []}


class AskTests(unittest.TestCase):
    def setUp(self):
        xl_pet.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.inbox = Path(self.tmp.name) / "pet-inbox"

    def tearDown(self):
        xl_pet.reset()
        self.tmp.cleanup()

    def test_ask_goes_through_pet_channel_and_joins_bubbles(self):
        rid = "xlh-pet-m1"
        host = FakeHost([[bubble(rid, 0, 2, "嗨")], [bubble(rid, 1, 2, "我在")]])
        text = run(xl_pet.ask(host, "owner", "你在嗎", hint="他在看：VS Code", message_id="m1", timeout=5))
        self.assertEqual(text, "嗨\n我在")
        (event,) = host.events
        self.assertEqual((event["channel"], event["chat"], event["sender"], event["message_id"], event["text"]),
                         ("pet", "pet", "owner", "m1", "你在嗎"))
        self.assertIn("他在桌寵打字", event["hint"])  # PET_TYPE_NOTE
        self.assertIn("他在看：VS Code", event["hint"])
        self.assertEqual(host.acks, [(f"ob:{rid}:0", True, None), (f"ob:{rid}:1", True, None)])
        self.assertTrue(all(channel == "pet" for channel, _ in host.takes))

    def test_voice_uses_voice_note(self):
        host = FakeHost([[bubble("xlh-pet-m2", 0, 1, "好")]])
        run(xl_pet.ask(host, "owner", "幫我看", voice=True, message_id="m2", timeout=5))
        self.assertIn("用講的", host.events[0]["hint"])  # PET_VOICE_NOTE
        self.assertNotIn("在桌寵打字", host.events[0]["hint"])

    def test_images_saved_as_attachments(self):
        host = FakeHost([[bubble("xlh-pet-m3", 0, 1, "看到了")]])
        run(xl_pet.ask(host, "owner", "這張", images=[DATA_URL, "https://example.com/x.png"], message_id="m3",
                       inbox=self.inbox, timeout=5))
        (att,) = host.events[0]["attachments"]
        self.assertEqual(att["mime"], "image/png")
        self.assertTrue(att["path"].startswith(str(self.inbox)))
        self.assertEqual(Path(att["path"]).read_bytes(), PNG)

    def test_standby_mode_sleeps_without_model(self):
        host = FakeHost()
        text = run(xl_pet.ask(host, "owner", "嗨", standby=lambda sender: True, message_id="m4", timeout=5))
        self.assertEqual(text, W.SLEEP_TALK)
        self.assertEqual(host.events, [])
        broken = FakeHost()  # 判斷不了＝當開著（最保守）
        text = run(xl_pet.ask(broken, "owner", "嗨", standby=lambda sender: 1 / 0, message_id="m5", timeout=5))
        self.assertEqual((text, broken.events), (W.SLEEP_TALK, []))

    def test_closed_without_bubbles_returns_empty(self):
        host = FakeHost(closed=["xlh-pet-m6"])
        self.assertEqual(run(xl_pet.ask(host, "owner", "嗯", message_id="m6", timeout=5)), "")

    def test_timeout_returns_what_it_has(self):
        host = FakeHost()
        self.assertEqual(run(xl_pet.ask(host, "owner", "嗯", message_id="m7", timeout=0.05)), "")

    def test_other_request_bubble_is_not_taken_as_ours(self):
        mine, other = "xlh-pet-m8", "xlh-pet-old"
        host = FakeHost([[bubble(other, 0, 1, "很久以前的"), bubble(mine, 0, 1, "這次的")]])
        self.assertEqual(run(xl_pet.ask(host, "owner", "嗯", message_id="m8", timeout=5)), "這次的")
        self.assertIn((f"ob:{other}:0", False, "not_sent"), host.acks)  # 沒人在等的舊回覆：不放泡泡、記沒送

    def test_hint_builder_has_screen_and_act_notes(self):
        hint = xl_pet.build_hint(line="他在看：文件", voice=False, extra="〔動作：…〕可以用")
        self.assertIn("他在看：文件", hint)
        self.assertIn("〔動作：…〕可以用", hint)


class TakeChannelTests(unittest.TestCase):
    def test_local_host_take_channel(self):
        calls = []

        class Host:
            def take(self, channel, wait):
                calls.append(("take", channel, wait))
                return [{"key": "k"}]

            def take_closed(self, channel):
                calls.append(("closed", channel))
                return ["xlh-pet-x"]

        items, closed = run(xl_channel.LocalHost(Host()).take_channel("pet", 0))
        self.assertEqual((items, closed), ([{"key": "k"}], ["xlh-pet-x"]))
        self.assertEqual(calls, [("take", "pet", 0), ("closed", "pet")])

    def test_http_host_take_channel(self):
        seen = {}

        class Response:
            status_code = 200

            def raise_for_status(self):
                return None

            def json(self):
                return {"items": [{"key": "k"}], "closed": []}

        class Http:
            async def request(self, method, url, **kwargs):
                seen.update(method=method, url=url, params=kwargs.get("params"))
                return Response()

        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "t"
            key_file.write_text("x", encoding="utf-8")
            host = xl_channel.HttpHost(Http(), url="http://127.0.0.1:1", token_path=key_file)
            items, closed = run(host.take_channel("pet", 3))
        self.assertEqual((items, closed), ([{"key": "k"}], []))
        self.assertEqual((seen["method"], seen["params"]["channel"], seen["params"]["wait"]), ("GET", "pet", 3))
        self.assertTrue(seen["url"].endswith("/outbox"))


def connected(rt, clock=None):
    """跑一次 tick：連上 dsh-pet（假的）。"""
    run(rt.tick())
    return rt


class ShowBubbleTests(unittest.TestCase):
    def make(self, **desk):
        db = TW.database()
        rt, model, desk_state, clock = TW.runtime(db)
        said = []

        async def remember(sender, text):
            said.append(text)
        rt.said = remember
        if desk:
            desk_state["seen"].update(desk)
        connected(rt)
        return rt, db, model, said, clock

    def shown(self, rt, db, model, said, text):
        self.assertEqual(run(rt.show_bubble("owner", text)), "shown")
        self.assertIn(("broadcast", text, int(P.settings(db, "owner")["bubble_dismiss"]) * 60000), rt.client.calls)
        self.assertEqual(model["write"], 0)  # 不叫模型：話是大腦決定的
        self.assertEqual(said, [text])
        rows = db.execute("SELECT channel, text FROM reachout_log").fetchall()
        self.assertIn(("pet", text), [tuple(r) for r in rows])
        count = db.execute("SELECT COUNT(*) FROM proactive_log WHERE channel=?", (line_deliver.PET_CHANNEL,)).fetchone()
        self.assertEqual(count[0], 1)

    # 不誤擋：下面三個是正常狀態，一定要冒
    def test_shown_when_using_pc_not_gaming(self):
        rt, db, model, said, _ = self.make(app="code.exe", idle=0, fullscreen=False)
        self.assertEqual(rt.tracker.state, "active")
        self.shown(rt, db, model, said, "你寫好久了，喝口水？")

    def test_shown_in_normal_daytime(self):
        rt, db, model, said, _ = self.make()
        self.shown(rt, db, model, said, "下午好～")

    def test_shown_right_after_he_came_back(self):
        rt, db, model, said, clock = self.make()
        desk = {"idle": 3600, "app": "", "title": "", "locked": True, "saver": False, "fullscreen": False}
        rt.probe = lambda titles: desk
        events = []
        for _ in range(30):  # 走開半小時（每分鐘看一次）
            clock.now += 60
            events += run(rt.tick())
        self.assertEqual(rt.tracker.state, "away")
        desk.update(idle=0, locked=False, app="chrome.exe")
        clock.now += 60
        events += run(rt.tick())  # 回來了
        self.assertEqual(rt.tracker.state, "active")
        self.assertIn("back", [name for name, _ in events])
        self.shown(rt, db, model, said, "回來啦")

    def test_typing_waits_a_few_seconds_then_shown(self):
        """他自己開的「停手一下才冒」（Bai-Cute）：只晚幾秒、不丟；「先記著」關了也照補（不是擋）。"""
        rt, db, model, said, clock = self.make()
        P.set_option(db, "owner", "bubble_pause", "on")
        P.set_option(db, "owner", "bubble_hold", "off")
        rt.tracker.idle = 1
        self.assertEqual(P.quiet_reason(rt.tracker, P.settings(db, "owner")), "typing")
        self.assertEqual(run(rt.show_bubble("owner", "嘿")), "held")
        self.assertIsNone(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 2)))  # 還在打字
        self.assertNotIn("broadcast", rt.client.names())
        rt.tracker.idle = 30  # 停手了
        self.assertEqual(run(rt.hold_tick(rt.cfg(), "owner", clock.now + 30)), "嘿")
        self.assertEqual(said, ["嘿"])

    def test_typing_shown_right_away_when_pause_off(self):
        rt, db, model, said, _ = self.make()
        P.set_option(db, "owner", "bubble_pause", "off")
        rt.tracker.idle = 1
        self.shown(rt, db, model, said, "嘿")

    # 安全底線：勿擾、玩遊戲（全螢幕）
    def test_held_when_dnd_then_shown_after(self):
        rt, db, model, said, clock = self.make()
        rt.tracker.set_manual("dnd", clock.now, 1)
        self.assertEqual(run(rt.show_bubble("owner", "等你忙完")), "held")
        self.assertNotIn("broadcast", rt.client.names())
        self.assertEqual(said, [])
        rt.tracker.set_manual("auto", clock.now)
        clock.now += 60
        run(rt.tick())
        self.assertIn(("broadcast", "等你忙完", int(P.settings(db, "owner")["bubble_dismiss"]) * 60000),
                      rt.client.calls)
        self.assertEqual(said, ["等你忙完"])

    def test_held_when_gaming(self):
        rt, db, _model, said, _ = self.make(fullscreen=True, app="game.exe")
        self.assertEqual(rt.tracker.reason, "fullscreen")
        self.assertEqual(run(rt.show_bubble("owner", "玩得開心")), "held")
        self.assertNotIn("broadcast", rt.client.names())

    def test_held_not_kept_when_hold_setting_off(self):
        rt, db, _model, said, clock = self.make()
        P.set_option(db, "owner", "bubble_hold", "off")
        rt.tracker.set_manual("dnd", clock.now, 1)
        self.assertEqual(run(rt.show_bubble("owner", "等你")), "held")
        rt.tracker.set_manual("auto", clock.now)
        run(rt.tick())
        self.assertNotIn("broadcast", rt.client.names())

    def test_off_when_pet_off_or_standby(self):
        rt, db, _model, _said, _ = self.make()
        rt.standby = lambda sender: True
        self.assertEqual(run(rt.show_bubble("owner", "嗨")), "off")
        rt.standby = lambda sender: False
        P.set_option(db, "owner", "pet_on", "off")
        self.assertEqual(run(rt.show_bubble("owner", "嗨")), "off")
        self.assertNotIn("broadcast", rt.client.names())

    def test_off_when_he_turned_bubbles_off(self):
        rt, db, _model, _said, _ = self.make()
        P.set_option(db, "owner", "bubble", "off")  # 他在設定頁關了「主動冒泡泡」：照他的選擇
        self.assertEqual(run(rt.show_bubble("owner", "嗨")), "off")
        self.assertNotIn("broadcast", rt.client.names())


class EventsBecomeFactsTests(unittest.TestCase):
    def test_back_event_notes_fact_without_model(self):
        db = TW.database()
        rt, model, desk, clock = TW.runtime(db)
        connected(rt)
        run(rt.on_event(rt.cfg(), "owner", "back", 30 * 60, clock.now))
        self.assertEqual(model["write"], 0)
        event = xl_idle.pet_event(db, clock.now)
        self.assertIn("剛回來", event["what"])
        self.assertNotIn("broadcast", rt.client.names())

    def test_standby_mode_notes_nothing(self):
        db = TW.database()
        rt, model, desk, clock = TW.runtime(db)
        connected(rt)
        rt.standby = lambda sender: True
        run(rt.on_event(rt.cfg(), "owner", "back", 30 * 60, clock.now))
        self.assertIsNone(xl_idle.pet_event(db, clock.now))

    def test_no_auto_writer_left(self):
        for name in ("pool_line", "auto_gate", "auto_shown", "refresh_pool", "_write_pool", "keep_for_later"):
            self.assertFalse(hasattr(W.PetRuntime, name), name)
        self.assertNotIn("whisper", W.SITUATIONS)
        self.assertNotIn("dream", W.SITUATIONS)


class PresenceTests(unittest.TestCase):
    def test_health_shows_what_she_is_doing(self):
        db = TW.database()
        xl_idle.set_doing(db, "在看一篇講 Polars 的文章")
        rt, *_ = TW.runtime(db)
        self.assertEqual(rt.health()["doing"], xl_idle.doing_line(db))
        self.assertTrue(rt.health()["doing"].startswith("在看一篇講 Polars 的文章（"))

    def test_health_doing_empty_without_state(self):
        rt, *_ = TW.runtime(TW.database())
        self.assertEqual(rt.health()["doing"], "")

    def test_discord_presence_line_uses_doing(self):
        import discord_gateway as gw
        import line_gpu_flag as G
        db = TW.database()
        with mock.patch.object(G, "label", return_value=G.LABEL_FREE):
            self.assertEqual(gw.presence_line(db), G.LABEL_FREE)  # 沒有在做什麼：只有顯卡那句（舊行為）
            xl_idle.set_doing(db, "在整理今天的日記")
            self.assertEqual(gw.presence_line(db), xl_idle.doing_line(db))
            self.assertTrue(gw.presence_line(db).startswith("在整理今天的日記（"))  # 一般時間顯示她在做什麼
            xl_idle.set_doing(db, "長" * 300)
            self.assertLessEqual(len(gw.presence_line(db)), 128)
        for gpu in (G.LABEL_GAMING, G.LABEL_AUTO_GAMING, G.LABEL_FORCED_FREE):  # 顯卡不是一般就顯示顯卡
            with mock.patch.object(G, "label", return_value=gpu):
                self.assertEqual(gw.presence_line(db), gpu)


class AppWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        cls.app = app

    def test_dead_paths_deleted(self):
        for name in ("pet_dsh", "pet_wants_computer", "pet_approval_discord", "PET_PENDING_NOTE",
                     "PET_PENDING_NOTE_DISCORD", "PET_PENDING_NOTE_QUEUED", "PET_HELD", "PET_QUEUED", "PET_GO",
                     "pet_look_only", "LOOK_ONLY", "pet_busy_line", "PET_BUSY"):
            self.assertFalse(hasattr(self.app, name), name)

    def test_last_line_reads_from_jobs(self):
        db = TW.database()
        channel = mock.Mock(owner="owner")
        with mock.patch("last_heard.from_jobs", return_value=123.0) as found:
            runtime = self.app.pet_runtime(db, None, channel, host=FakeHost())
            self.assertEqual(runtime.last_line("owner"), 123.0)
        found.assert_called_once_with(db, "owner")

    def test_pet_say_without_runtime_is_off(self):
        with mock.patch.dict(self.app.PET, {"runtime": None}):
            self.assertEqual(run(self.app.pet_say("owner", "嗨")), "off")

    def test_pet_say_goes_to_show_bubble(self):
        class Rt:
            async def show_bubble(self, sender, text):
                return f"shown:{sender}:{text}"
        with mock.patch.dict(self.app.PET, {"runtime": Rt()}):
            self.assertEqual(run(self.app.pet_say("owner", "嗨")), "shown:owner:嗨")

    def test_pet_reply_goes_through_xl_pet(self):
        host = FakeHost(rid="xlh-pet-r1")
        host.batches = [[bubble("xlh-pet-r1", 0, 1, "好啊〔動作：开心小跑〕")]]
        acts = {"note": "〔動作：…〕可以用"}
        with mock.patch.object(xl_pet, "new_id", return_value="r1"):
            text = run(self.app.pet_reply(TW.database(), host, "owner", "走吧", line="他在看：影片", acts=acts))
        self.assertEqual(text, "好啊")
        self.assertIn("〔動作：…〕可以用", host.events[0]["hint"])
        self.assertIn("他在看：影片", host.events[0]["hint"])

    def test_auto_murmur_from_n1_says_nothing(self):
        class Rt:
            def hushed(self):
                return False

            async def murmur(self, *args, **kwargs):
                raise AssertionError("不該叫模型")
        for key in self.app.PET_AUTO:
            self.assertEqual(run(self.app.pet_answer(Rt(), key + "……")), "")


if __name__ == "__main__":
    unittest.main()

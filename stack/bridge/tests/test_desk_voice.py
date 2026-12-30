"""快捷鍵一輪（截圖→聽→聽寫→移動或回話→念出來）、回合作廢、定時讀字、每天一筆、玩遊戲躲角落。
全部用假的：錄音、截圖、OCR、Fish、播放、dsh-pet、快捷鍵都不碰真的。"""
import asyncio
import os
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_desk_screen as real_screen  # noqa: E402
import line_desk_voice as V  # noqa: E402
import line_fish  # noqa: E402
import line_inner  # noqa: E402
import line_pet_presence as P  # noqa: E402

DAY1 = time.mktime((2026, 11, 20, 10, 0, 0, 0, 0, -1))
DAY2 = time.mktime((2026, 11, 21, 10, 0, 0, 0, 0, -1))
MONS = [{"index": 1, "left": 0, "top": 0, "width": 2000, "height": 1000, "work": (0, 0, 2000, 1000),
         "primary": True},
        {"index": 2, "left": 2000, "top": 0, "width": 2000, "height": 1000, "work": (2000, 0, 4000, 1000),
         "primary": False}]
WAV = line_fish.pcm_to_wav(b"\x00\x00" * 16000, 16000)


def cfg(**over):
    base = {name: spec[2] for name, spec in P.SETTINGS.items()}
    base |= {name: [x.strip().lower() for x in spec[1].splitlines() if x.strip()] for name, spec in P.LISTS.items()}
    base.update(over)
    return base


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_inner.init(db)
    line_fish.init(db)
    return db


class FakeClient:
    def __init__(self):
        self.calls = []
        self.where = {"ok": True, "x": 0.3, "y": 0.4, "facing": 1}

    def broadcast(self, text, ms):
        self.calls.append(("broadcast", text))

    def position(self, x, y, *rest):
        self.calls.append(("position", x, y))
        return {"ok": True}

    def pose(self):
        self.calls.append(("pose",))
        return self.where

    def bubbles(self):
        return [c[1] for c in self.calls if c[0] == "broadcast"]

    def moves(self):
        return [c[1:] for c in self.calls if c[0] == "position"]


class FakeRuntime:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings
        self.client = FakeClient()
        self.tracker = SimpleNamespace(state="active", reason="")
        self.on = True
        self.connected = True
        self.replies = []

    def cfg(self):
        return self.settings

    def owner(self):
        return "owner"

    async def reply(self, text, images=None, note="", voice=False):
        self.replies.append({"text": text, "images": list(images or []), "note": note, "voice": voice})
        return "我看到了，你在寫程式"


class FakeFish:
    def __init__(self, heard="幫我看一下這個錯誤", ready=True):
        self.heard, self.ready_flag = heard, ready
        self.asr_calls, self.tts_calls = [], []

    def ready(self):
        return self.ready_flag

    async def asr(self, audio, **kw):
        self.asr_calls.append(kw)
        return {"text": self.heard, "tags": [], "seconds": 1.0} if self.heard is not None else None

    async def tts(self, text, **kw):
        self.tts_calls.append((text, kw))
        return b"RIFFfake", 800


class FakePlayer:
    def __init__(self):
        self.played, self.stopped = [], []

    def start(self):
        pass

    def close(self):
        pass

    def stop(self, turn):
        self.stopped.append(turn)

    def play(self, path, turn):
        self.played.append(turn)
        os.remove(path)  # 真的播放執行緒播完會刪


class FakeKeys:
    def __init__(self):
        self.registered, self.sets, self.stops = "", [], 0

    def set(self, text):
        self.sets.append(text)
        self.registered = text
        return True

    def stop(self):
        self.stops += 1
        self.registered = ""


class FakeScreen:
    """純函式用真的；要碰螢幕的換成假的。"""

    OCR_SIDE = real_screen.OCR_SIDE

    def __init__(self, windows=None, words="def main()"):
        self.windows = windows or {1: [("code.exe", "")], 2: [("chrome.exe", "")]}
        self.words = words
        self.ocr_runs = 0
        self.grabs = 0

    def __getattr__(self, name):
        return getattr(real_screen, name)

    def monitors(self):
        return [dict(m) for m in MONS]

    def foreground_index(self, mons):
        return 2

    def shots(self, mons, side=real_screen.MODEL_SIDE, grab=None):
        self.grabs += 1
        return [(m["index"], b"png-%d" % m["index"]) for m in mons]

    def windows_on(self, mon, peek=None):
        return self.windows.get(mon["index"], [])

    def capture(self, mon, side):
        return 2, 2, bytes([9, 9, 9, 0]) * 4

    def ocr_png(self, data, runner=None):
        self.ocr_runs += 1
        return self.words


def desk(settings=None, fish=None, record=None, screen=None, remember=None, standby=None, clock=None):
    db = database()
    runtime = FakeRuntime(db, settings or cfg())
    record = record or (lambda silence_ms, max_s, cancel: (WAV, "done"))
    made = V.Desk(runtime, fish if fish is not None else FakeFish(), db, remember=remember, standby=standby,
                  record=record, player=FakePlayer(), screens=screen or FakeScreen(), keys=FakeKeys(),
                  clock=clock or (lambda: DAY1))
    return made, runtime


class ParseTests(unittest.TestCase):
    def test_move_commands(self):
        self.assertEqual(V.parse_move("去左下角"), ((0.0, 1.0), None))
        self.assertEqual(V.parse_move("躲到右上。"), ((1.0, 0.0), None))
        self.assertEqual(V.parse_move("移到副螢幕的中間"), ((0.5, 0.5), 2))
        self.assertEqual(V.parse_move("跑到主螢幕右邊"), ((1.0, 0.5), 1))
        self.assertEqual(V.parse_move("去另一個螢幕的中間"), ((0.5, 0.5), V.OTHER))
        self.assertIsNone(V.parse_move("另一個螢幕是不是壞了"))
        self.assertEqual(V.parse_move("過去左下角"), ((0.0, 1.0), None))
        self.assertIsNone(V.parse_move("你可以去左下角嗎"))  # 問句
        for said in ("等等到下面買咖啡", "我到上面拿東西", "到右邊那間店等我"):  # 以前三句都會動
            self.assertIsNone(V.parse_move(said), said)
        self.assertIsNone(V.parse_move("我今天去左下角那家店吃飯然後回家睡覺"))  # 太長
        self.assertIsNone(V.parse_move("幫我看這個錯誤"))

    def test_spot_xy_uses_that_screens_work_area(self):
        x, y = V.spot_xy(MONS, 2, (1.0, 1.0), margin=100)
        self.assertEqual((x, y), (round(3900 / 4000, 4), 0.9))
        x, y = V.spot_xy(MONS, 9, (0.0, 0.0), margin=100)  # 沒這個螢幕：用第一個
        self.assertEqual((x, y), (0.025, 0.1))
        self.assertIsNone(V.spot_xy([], 1, (0, 0)))

    def test_data_url(self):
        self.assertEqual(V.data_url(b"\x89PNG"), "data:image/png;base64,iVBORw==")


class VoiceTurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_with_screenshots(self):
        made, runtime = desk()
        made.turn = 1
        self.assertEqual(await made.voice_turn(1, made.cancel), "reply")
        sent = runtime.replies[0]
        self.assertEqual(sent["text"], "幫我看一下這個錯誤")
        self.assertEqual(len(sent["images"]), 2)  # 兩個螢幕各一張
        self.assertTrue(sent["images"][0].startswith("data:image/png;base64,"))
        self.assertIn("2 張", sent["note"])
        self.assertEqual(runtime.client.bubbles(), [V.LISTENING, V.THINKING, "我看到了，你在寫程式"])
        self.assertEqual(made.fish.asr_calls[0]["purpose"], "pet")
        self.assertEqual(made.fish.tts_calls[0][1]["purpose"], "pet")
        self.assertEqual(made.fish.tts_calls[0][1]["voice"], line_fish.VOICE_ID)
        self.assertEqual(made.player.played, [1])
        self.assertEqual(made.stats()["shots"], 1)

    async def test_no_look_and_one_screen(self):
        made, runtime = desk(cfg(look_on_hotkey="off"))
        await made.voice_turn(0, made.cancel)
        self.assertEqual((runtime.replies[0]["images"], runtime.replies[0]["note"]), ([], ""))
        made, runtime = desk(cfg(using="off"))  # 「我在用電腦」關著＝完全不看
        await made.voice_turn(0, made.cancel)
        self.assertEqual(runtime.replies[0]["images"], [])
        made, runtime = desk(cfg(screens="2"))
        await made.voice_turn(0, made.cancel)
        self.assertEqual(len(runtime.replies[0]["images"]), 1)

    async def test_daily_shot_limit(self):
        made, runtime = desk(cfg(shot_daily="1"))
        await made.voice_turn(0, made.cancel)
        await made.voice_turn(0, made.cancel)
        self.assertEqual([len(r["images"]) for r in runtime.replies], [2, 0])

    async def test_move_command_skips_model(self):
        made, runtime = desk(fish=FakeFish(heard="去左下角"))
        self.assertEqual(await made.voice_turn(0, made.cancel), "move")
        self.assertEqual(runtime.replies, [])
        self.assertEqual(runtime.client.moves(), [V.spot_xy(MONS, 2, (0.0, 1.0))])  # 前景視窗那個螢幕
        self.assertEqual(runtime.client.bubbles()[-1], V.SAY["move"])
        made, runtime = desk(cfg(voice_move="off"), fish=FakeFish(heard="去左下角"))
        self.assertEqual(await made.voice_turn(0, made.cancel), "reply")

    async def test_other_screen_when_there_is_only_one(self):
        """照實說只有一個螢幕，不假裝動了。"""
        for heard in ("去另一個螢幕的中間", "移到副螢幕的右下角"):
            made, runtime = desk(fish=FakeFish(heard=heard))
            made.screen.monitors = lambda: [dict(MONS[0])]
            self.assertEqual(await made.voice_turn(0, made.cancel), "move")
            self.assertEqual(runtime.client.moves(), [])
            self.assertIn("只有一個螢幕", runtime.client.bubbles()[-1])

    async def test_off_and_missing_asr(self):
        made, runtime = desk(cfg(voice_on="off"))
        self.assertEqual(await made.voice_turn(0, made.cancel), "off")
        self.assertEqual(runtime.client.calls, [])
        made, runtime = desk(fish=FakeFish(ready=False))
        self.assertEqual(await made.voice_turn(0, made.cancel), "no-asr")
        self.assertEqual(runtime.client.bubbles(), [V.SAY["no-asr"]])
        made, runtime = desk(cfg(asr_on="off"))
        self.assertEqual(await made.voice_turn(0, made.cancel), "no-asr")

    async def test_standby_mode_pet_sleeps(self):
        """桌寵在睡的時候，快捷鍵只回睡覺泡泡：不截圖、不錄音、不聽寫、不念、定時讀字也停。"""
        recorded = []
        screen = FakeScreen()
        made, runtime = desk(standby=lambda: True, screen=screen,
                             record=lambda s, m, c: recorded.append(1) or (WAV, "done"))
        self.assertEqual(await made.voice_turn(0, made.cancel), "standby")
        self.assertEqual(runtime.client.bubbles(), [V.SLEEP_TALK])
        self.assertEqual((screen.grabs, recorded, made.fish.asr_calls, made.fish.tts_calls, runtime.replies),
                         (0, [], [], [], []))
        made.activity = (DAY1, "舊的一行")
        self.assertEqual(await made.ocr_tick(made.cfg(), DAY1 + 3600), "standby")
        self.assertEqual((screen.ocr_runs, made.activity), (0, None))
        runtime.hushed = lambda: True  # 桌寵那邊的判斷也算
        made.standby = lambda: False
        self.assertTrue(made.hushed())

    async def test_nothing_heard(self):
        for why, say in (("none", V.SAY["none"]), ("mic", V.SAY["mic"])):
            made, runtime = desk(record=lambda s, m, c, why=why: (b"", why))
            self.assertEqual(await made.voice_turn(0, made.cancel), why)
            self.assertEqual(runtime.client.bubbles()[-1], say)
            self.assertEqual(made.fish.asr_calls, [])
        made, runtime = desk(fish=FakeFish(heard=""))
        self.assertEqual(await made.voice_turn(0, made.cancel), "asr")
        self.assertEqual(runtime.client.bubbles()[-1], V.SAY["asr"])

    async def test_new_press_makes_old_turn_stale(self):
        made = None

        def record(silence_ms, max_s, cancel):
            made.turn += 1  # 錄音時他又按了一次
            return WAV, "done"

        made, runtime = desk(record=record)
        self.assertEqual(await made.voice_turn(0, made.cancel), "stale")
        self.assertEqual(made.fish.asr_calls, [])
        self.assertEqual(runtime.replies, [])
        self.assertEqual(made.player.played, [])

    async def test_press_cancels_previous_turn(self):
        calls = []

        def record(silence_ms, max_s, cancel):
            calls.append(cancel)
            if len(calls) == 1:
                cancel.wait(5)  # 第一輪一直錄，直到被新的一輪停掉
                return b"", "cancelled"
            return WAV, "done"

        made, runtime = desk(record=record)
        made.loop = asyncio.get_running_loop()
        first_turn = made.press()
        first = made.task
        for _ in range(100):
            if calls:
                break
            await asyncio.sleep(0.01)
        made.press()
        self.assertTrue(calls[0].is_set())
        self.assertEqual(await first, "cancelled")
        self.assertEqual(await made.task, "reply")
        self.assertEqual(made.player.stopped, [first_turn, first_turn + 1])
        self.assertEqual(made.player.played, [first_turn + 1])

    async def test_speak_limits(self):
        made, _ = desk(cfg(speak_pc="off"))
        self.assertFalse(await made.speak("嗨", 0, made.cfg()))
        made, _ = desk(cfg(voice_daily="1"))
        line_fish.record(made.db, "tts", "s2.1-pro", 3, "line", DAY1)
        self.assertFalse(await made.speak("嗨", 0, made.cfg()))
        self.assertEqual(made.fish.tts_calls, [])
        made, _ = desk()
        made.turn = 2
        self.assertFalse(await made.speak("嗨", 1, made.cfg()))  # 舊回合：念好了也不播
        self.assertEqual(made.player.played, [])

    async def test_custom_voice_id(self):
        made, _ = desk()
        P.set_option(made.db, "owner", "voice_id", "abc123")
        await made.speak("嗨", 0, made.cfg())
        self.assertEqual(made.fish.tts_calls[0][1]["voice"], "abc123")

    async def test_voice_turn_marks_voice_and_speaks_clean_text(self):
        """開口說的那一輪帶 voice=True；念之前拿掉 Markdown 和括號動作，泡泡照原文。"""
        made, runtime = desk()
        await made.voice_turn(0, made.cancel)
        self.assertTrue(runtime.replies[0]["voice"])
        made, _ = desk()
        self.assertTrue(await made.speak("**好啦**（笑）\n- 去睡", 0, made.cfg()))
        self.assertEqual(made.fish.tts_calls[0][0], "好啦 去睡")
        made, _ = desk()
        self.assertFalse(await made.speak("（揮手）", 0, made.cfg()))  # 拿完沒字就不念
        self.assertEqual(made.fish.tts_calls, [])


class HotkeyTests(unittest.TestCase):
    def test_apply_hotkey(self):
        made, _ = desk()
        self.assertTrue(made.apply_hotkey())
        self.assertEqual(made.keys.sets, [P.setting(made.db, "owner", "hotkey")])
        made.runtime.settings = cfg(voice_on="off")
        self.assertFalse(made.apply_hotkey())
        self.assertEqual(made.keys.stops, 1)
        self.assertFalse(made.apply_hotkey())
        self.assertEqual(made.keys.stops, 1)  # 已經停了不重複停

    def test_on_hotkey_without_loop_is_ignored(self):
        made, _ = desk()
        made.on_hotkey()
        self.assertEqual(made.turn, 0)

    def test_tick_registers_hotkey_with_single_thread_db(self):
        """回歸：tick 把註冊丟到執行緒時，讀設定不能也跟著過去（主 db 是 check_same_thread 連線）。"""
        made, _ = desk()
        asyncio.run(made.tick())
        self.assertEqual(made.keys.sets, [P.setting(made.db, "owner", "hotkey")])


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class OcrTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocks(self):
        made, runtime = desk(cfg(ocr_on="off"))
        self.assertEqual(await made.ocr_tick(made.cfg(), DAY1), "ocr-off")
        made, runtime = desk()
        made.activity = (DAY1, "舊的")
        runtime.settings = cfg(using="off")
        self.assertEqual(await made.ocr_tick(made.cfg(), DAY1), "not-using")
        self.assertIsNone(made.activity)  # 結束用電腦：舊的那行不再給
        runtime.settings = cfg()
        runtime.connected = False  # 桌寵沒裝、沒開：不看他的螢幕
        self.assertEqual(await made.ocr_tick(made.cfg(), DAY1), "not-using")
        runtime.connected = True
        runtime.tracker.state = "away"
        self.assertEqual(await made.ocr_tick(made.cfg(), DAY1), "away")
        runtime.tracker.state, runtime.tracker.reason = "active", "fullscreen"
        self.assertEqual(await made.ocr_tick(made.cfg(), DAY1), "game")
        self.assertEqual(made.screen.ocr_runs, 0)
        self.assertEqual(made.stats()["skips"], {"not-using": 2, "away": 1, "game": 1})

    async def test_read_and_privacy_skip(self):
        windows = {1: [("code.exe", "")], 2: [("chrome.exe", "新分頁 (Incognito)")]}
        clock = Clock(DAY1)
        made, runtime = desk(screen=FakeScreen(windows), clock=clock)
        self.assertEqual(await made.ocr_tick(made.cfg(), DAY1), "read")
        self.assertEqual(made.screen.ocr_runs, 1)  # 無痕那個螢幕整個跳過，連截圖都不做
        self.assertEqual(made.skips.get("incognito"), 1)
        line = made.activity_text(made.cfg())
        self.assertIn("螢幕1", line)
        self.assertIn("def main()", line)
        self.assertNotIn("螢幕2", line)
        self.assertIn(line, runtime_line(made))
        self.assertIsNone(await made.ocr_tick(made.cfg(), DAY1 + 30))  # 還沒到時間
        clock.now = DAY1 + 6 * 60  # 太舊（2 分鐘一次 → 5 分鐘內才算）
        self.assertEqual(made.activity_text(made.cfg()), "")

    async def test_activity_text_follows_switches(self):
        made, _ = desk()
        await made.ocr_tick(made.cfg(), DAY1)
        self.assertTrue(made.activity_text(cfg()))
        self.assertEqual(made.activity_text(cfg(voice_on="off")), "")
        self.assertEqual(made.activity_text(cfg(ocr_on="off")), "")
        self.assertEqual(made.activity_text(cfg(using="off")), "")

    async def test_daily_note_goes_to_memory_next_day(self):
        saved = []

        async def remember(text):
            saved.append(text)

        made, _ = desk(remember=remember)
        for i in range(30):
            await made.ocr_tick(made.cfg(), DAY1 + i * 120)
        self.assertEqual(saved, [])
        await made.ocr_tick(made.cfg(), DAY2)
        self.assertEqual(len(saved), 1)
        self.assertTrue(saved[0].startswith("11/20 他在電腦上："))
        self.assertIn("寫程式", saved[0])
        self.assertNotIn("def main", saved[0])  # 畫面上的字不進長期記憶

    async def test_standby_and_switch_off_keep_no_note(self):
        saved = []

        async def remember(text):
            saved.append(text)

        for made, _ in (desk(remember=remember, standby=lambda: True),
                        desk(cfg(daily_note="off"), remember=remember)):
            for i in range(30):
                await made.ocr_tick(made.cfg(), DAY1 + i * 120)
            await made.ocr_tick(made.cfg(), DAY2)
        self.assertEqual(saved, [])


def runtime_line(made):
    """PetRuntime.desk_line 拿到的就是 activity_text。"""
    import line_pet_worker as W
    holder = SimpleNamespace(desk=made)
    return W.PetRuntime.desk_line(holder, made.cfg())


class CornerTests(unittest.IsolatedAsyncioTestCase):
    async def test_hide_during_game_then_back(self):
        made, runtime = desk()
        self.assertIsNone(await made.corner_tick(made.cfg()))
        runtime.tracker.reason = "fullscreen"
        self.assertEqual(await made.corner_tick(made.cfg()), "hide")
        self.assertEqual(runtime.client.moves(), [V.spot_xy(MONS, 2, (1.0, 1.0))])
        self.assertIsNone(await made.corner_tick(made.cfg()))  # 已經躲好了
        runtime.tracker.reason = ""
        self.assertEqual(await made.corner_tick(made.cfg()), "back")
        self.assertEqual(runtime.client.moves()[-1], (0.3, 0.4))

    async def test_voice_move_while_hidden_becomes_new_home(self):
        made, runtime = desk()
        runtime.tracker.reason = "fullscreen"
        await made.corner_tick(made.cfg())
        await made.move((0.0, 0.0), 1)
        runtime.tracker.reason = ""
        self.assertIsNone(await made.corner_tick(made.cfg()))

    async def test_switch_off(self):
        made, runtime = desk(cfg(game_corner="off"))
        runtime.tracker.reason = "fullscreen"
        self.assertIsNone(await made.corner_tick(made.cfg()))
        self.assertEqual(runtime.client.calls, [])


if __name__ == "__main__":
    unittest.main()

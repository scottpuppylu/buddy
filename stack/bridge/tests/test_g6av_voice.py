"""主動閒聊附語音（只在 Discord），桌寵不准自己出聲。

聽得到她的聲音，這裡驗的是：
- 她沒選就不附；選了照硬條件：預設一天最多 1 則、10～22 點；設 0 則就完全不附。
- 只在閒聊類（reachout）：提醒、occasion、通知、工作結果一律不附。
- 遊戲中不附：🎮 旗標檔、桌寵看到全螢幕、判斷不了都當在玩。
- 合成失敗（或超時）只送文字：語音只試一次、不重試，失敗的不算今天的一則。
- 不送 Discord 的那則（只送 LINE）不附、LINE 那一路照原本（不帶 attachments）。
- 桌寵沒有主動發聲路徑：會播聲音的只有 line_desk_voice，念出來只在他開口那一輪（_voice_turn）；
  dsh-pet 自己的語音四種和通知固定關。
只用假資料：資料庫在記憶體，旗標檔在系統暫存區，做完就刪。"""
import ast
import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
import warnings
from datetime import datetime
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_deliver as D  # noqa: E402
import line_gpu_flag  # noqa: E402
import line_ownlife as O  # noqa: E402
import line_pet_n1conf as C  # noqa: E402
import line_reachout as R  # noqa: E402
import proactive_voice as PV  # noqa: E402
import test_ownlife_heartbeat as TH  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

NOW = datetime(2026, 12, 6, 15, 0, tzinfo=TAIPEI)
OWNER = "u"
BOTH = ("line", "discord")


class Engine:
    """假的語音引擎：回 (檔案路徑, 毫秒)；fail＝丟錯；slow＝等很久。"""

    def __init__(self, fail=False, slow=0.0):
        self.fail, self.slow, self.calls = fail, slow, []

    async def speak(self, text):
        self.calls.append(text)
        if self.slow:
            await asyncio.sleep(self.slow)
        if self.fail:
            raise RuntimeError("tts down")
        return ("C:/fake/voice.m4a", 3200)


class Sched:
    def __init__(self, engine=None, fullscreen=None):
        self.voice = (lambda: engine) if engine is not None else None
        self.fullscreen = fullscreen


class Base(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        standby = mock.patch.object(D, "STANDBY_ON", lambda sender: False)
        standby.start()
        self.addCleanup(standby.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.flag = Path(tmp.name) / "buddy_gaming.flag"  # 不碰真的旗標檔
        env = mock.patch.dict(os.environ, {line_gpu_flag.ENV: str(self.flag)})
        env.start()
        self.addCleanup(env.stop)

    def decide(self, kind="reachout", where=BOTH, now=NOW, want=True, fullscreen=None):
        return PV.decide(self.db, OWNER, now, kind, where, want=want, fullscreen=fullscreen)

    def attach(self, engine, kind="reachout", where=BOTH, now=NOW, want=True, fullscreen=None):
        return asyncio.run(PV.attach(Sched(engine, fullscreen), self.db, OWNER, "嗨，在忙嗎", now, kind, where,
                                     want=want))


class FrequencyTests(Base):
    def test_defaults_are_low(self):
        cfg = PV.config(self.db, OWNER)
        self.assertEqual(cfg, {"on": True, "max": 1, "start": 10, "end": 22})
        # 每天最多 3 則：不會變成每則都有
        self.assertEqual(max(int(x) for x in O.CHOICES["hb_voice_max"][2]), 3)

    def test_daily_cap_one_per_day(self):
        engine = Engine()
        first = self.attach(engine)
        self.assertEqual(len(first), 1)
        PV.sent(self.db, OWNER, NOW, first, ("discord",))
        self.assertEqual(PV.sent_today(self.db, OWNER, NOW), 1)
        self.assertEqual(self.decide(), (False, "daily"))
        self.assertEqual(self.attach(engine), [])
        self.assertEqual(len(engine.calls), 1)  # 第二則根本沒去合成
        tomorrow = NOW.replace(day=7, hour=11)
        self.assertEqual(self.decide(now=tomorrow), (True, ""))
        O.panel_act(self.db, OWNER, "ownlife_hb_voice_max", "2")
        self.assertEqual(self.decide(), (True, ""))
        O.panel_act(self.db, OWNER, "ownlife_hb_voice_max", "0")
        self.assertEqual(self.decide(now=tomorrow), (False, "off"))

    def test_hours(self):
        self.assertEqual(self.decide(now=NOW.replace(hour=9, minute=59)), (False, "hours"))
        self.assertEqual(self.decide(now=NOW.replace(hour=22)), (False, "hours"))
        self.assertEqual(self.decide(now=NOW.replace(hour=10)), (True, ""))
        self.assertTrue(PV.in_hours(23, 22, 2) and PV.in_hours(1, 22, 2) and not PV.in_hours(3, 22, 2))
        self.assertFalse(PV.in_hours(12, 9, 9))
        O.panel_act(self.db, OWNER, "ownlife_hb_voice", "off")
        self.assertEqual(self.decide(), (False, "off"))

    def test_she_chooses_which_one_is_spoken(self):
        engine = Engine()
        for _ in range(30):  # 沒選就永遠不附，不看運氣
            self.assertEqual(self.attach(engine, want=False), [])
        self.assertEqual(engine.calls, [])
        for hour in range(10, 22):  # 選了、條件都過就一定附
            self.assertEqual(self.decide(now=NOW.replace(hour=hour)), (True, ""))
        self.assertNotIn("random", (BRIDGE / "proactive_voice.py").read_text(encoding="utf-8"))

    def test_shared_voice_quota(self):
        import line_fish  # noqa: PLC0415
        import line_pet_presence  # noqa: PLC0415
        counts = {"tts": {"count": 3}, "asr": {"count": 2}}
        with mock.patch.object(line_pet_presence, "setting", lambda db, sender, name: "5"), \
                mock.patch.object(line_fish, "today", lambda db, now=None: counts):
            self.assertEqual(self.decide(), (False, "voice-limit"))
            counts["asr"]["count"] = 1
            self.assertEqual(self.decide(), (True, ""))


class ChatOnlyTests(Base):
    def test_only_chit_chat_kinds(self):
        for kind in ("reminder", "occasion", "notify", "settings", "dsh", "work", "care", "pet_approval"):
            self.assertEqual(self.decide(kind=kind), (False, "not-chat"), kind)
            self.assertEqual(self.attach(Engine(), kind=kind), [])
        self.assertEqual(self.decide(kind="reachout"), (True, ""))

    def test_line_only_or_standby_means_no_voice(self):
        engine = Engine()
        self.assertEqual(self.decide(where=("line",)), (False, "no-discord"))
        self.assertEqual(self.decide(where=("app",)), (True, ""))  # 手機 App 也放得了
        self.assertEqual(self.attach(engine, where=("line",)), [])
        self.assertEqual(engine.calls, [])
        with mock.patch.object(D, "STANDBY_ON", lambda sender: True):
            self.assertEqual(self.decide(), (False, "standby"))
        PV.sent(self.db, OWNER, NOW, [object()], ("line",))  # 只送到 LINE：不算一則
        self.assertEqual(PV.sent_today(self.db, OWNER, NOW), 0)


class GamingTests(Base):
    def test_flag_file_means_no_voice(self):
        self.flag.write_text("1", encoding="utf-8")
        engine = Engine()
        self.assertEqual(self.decide(), (False, "gaming"))
        self.assertEqual(self.attach(engine), [])
        self.assertEqual(engine.calls, [])
        self.flag.unlink()
        self.assertEqual(self.decide(), (True, ""))

    def test_fullscreen_or_unknown_means_no_voice(self):
        self.assertEqual(self.decide(fullscreen=lambda: True), (False, "gaming"))
        self.assertEqual(self.decide(fullscreen=lambda: False), (True, ""))

        def broken():
            raise RuntimeError("tracker gone")
        self.assertEqual(self.decide(fullscreen=broken), (False, "gaming"))
        self.assertEqual(self.attach(Engine(), fullscreen=lambda: True), [])


class FailureTests(Base):
    def test_synthesis_failure_sends_text_only_and_never_retries(self):
        engine = Engine(fail=True)
        self.assertEqual(self.attach(engine), [])
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(PV.sent_today(self.db, OWNER, NOW), 0)  # 失敗的不算今天的一則
        outcomes = [r[0] for r in self.db.execute("SELECT outcome FROM proactive_voice_log")]
        self.assertEqual(outcomes, ["failed"])

    def test_slow_synthesis_times_out_to_text_only(self):
        engine = Engine(slow=1.0)
        with mock.patch.object(PV, "VOICE_WAIT", 0.05):
            self.assertEqual(self.attach(engine), [])
        self.assertEqual(len(engine.calls), 1)


class VoiceScheduler(TH.FakeScheduler):
    """假排程：send_proactive 收 attachments（真的 Scheduler 只把附件放 Discord 那一路）。"""

    def __init__(self, db, webui, where, engine=None, fullscreen=None):
        super().__init__(db, webui, where)
        self.voice = (lambda: engine) if engine is not None else None
        self.fullscreen = fullscreen
        self.kwargs = []

    async def send_proactive(self, sender, text, kind, allowed=None, **kwargs):
        self.kwargs.append(kwargs)
        return await super().send_proactive(sender, text, kind, allowed=allowed)


def _calls(tree, attr):
    """回 [(呼叫所在的函式名稱, ast.Call)]：所有 X.attr(...) 呼叫。"""
    out = []

    def walk(node, func):
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr == attr:
                out.append((func, child))
            walk(child, name)
    walk(tree, None)
    return out


def _parse(name):
    with warnings.catch_warnings():  # 有些舊檔的字串有 \d 之類的跳脫，parse 會警告；跟這裡無關
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        return ast.parse((BRIDGE / name).read_text(encoding="utf-8"))


class PetSilentTests(unittest.TestCase):
    def test_only_desk_voice_plays_sound_on_the_pc(self):
        players = []
        for path in sorted(BRIDGE.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            if any(token in source for token in ("audio.Player", "winsound", "playsound", "sounddevice.play")):
                players.append(path.name)
        self.assertEqual(players, ["line_desk_voice.py"])

    def test_desk_speaks_only_after_he_speaks(self):
        tree = _parse("line_desk_voice.py")
        speakers = sorted({func for func, _ in _calls(tree, "speak")})
        self.assertEqual(speakers, ["_voice_turn"])  # 他按快捷鍵講話那一輪
        plays = sorted({func for func, _ in _calls(tree, "play")})
        self.assertEqual(plays, ["_read_aloud"])  # 長回覆一段一段播，播放搬到這支
        self.assertEqual(sorted({func for func, _ in _calls(tree, "_read_aloud")}), ["speak"])  # 只有 speak 能叫它

    def test_pet_worker_bubbles_are_text_only(self):
        tree = _parse("line_pet_worker.py")
        self.assertEqual(_calls(tree, "speak"), [])
        self.assertEqual(_calls(tree, "play"), [])

    def test_proactive_voice_never_plays_locally(self):
        source = (BRIDGE / "proactive_voice.py").read_text(encoding="utf-8")
        for token in ("audio", "line_desk_voice", "Player", ".play("):
            self.assertNotIn(token, source.split('"""', 2)[2])  # 程式本體（docstring 之外）

    def test_n1_own_voice_and_notifications_pinned_off(self):
        main = {"pets": [{"id": "main", "whisperEnabled": False}], "voiceEnabled": True, "voiceWhisperEnabled": True,
                "voiceTodoEnabled": True, "voiceNotifyEnabled": True, "notificationsEnabled": True,
                "clickSoundEnabled": True}
        self.assertEqual(sorted(C.changes(main, {})), sorted(C.GLOBAL_PINNED))
        body = C.body(main, {})
        for key in C.GLOBAL_PINNED:
            self.assertIs(body[key], False, key)
        self.assertIs(body["clickSoundEnabled"], True)  # 他點桌寵的點擊音是他按的，不動
        self.assertIs(main["voiceEnabled"], True)  # 原本那份不動
        quiet = dict(main, **C.GLOBAL_PINNED)
        self.assertEqual(C.changes(quiet, {}), [])  # 本來就關：不會多寫一次（不讓桌寵重開）
        self.assertEqual(C.changes({"pets": []}, {}), [])  # dsh-pet 沒這些欄位：不硬加


if __name__ == "__main__":
    unittest.main()

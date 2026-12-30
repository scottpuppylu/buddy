"""桌寵語音優化（電腦工作、念太長只念前面、對話副本縮短、各段耗時與不查網路、情緒標記只進統計、
先佔名額、播放回合、底噪、念的和泡泡是同一段話、LINE 忙著時等一下）。
全部用假的：不連 Fish、模型、dsh-pet、DSH、LINE；資料庫都在記憶體。"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import app  # noqa: E402
import line_authz  # noqa: E402
import line_deliver  # noqa: E402
import line_desk_audio as audio  # noqa: E402
import line_desk_voice as V  # noqa: E402
import line_fish  # noqa: E402
import line_inner  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_pet_worker  # noqa: E402
import line_web_panel as panel  # noqa: E402
from test_desk_voice import DAY1, FakeFish, cfg, desk  # noqa: E402

from fastapi import HTTPException  # noqa: E402

LONG_TAIL = "其他" * 60 + "。"  # 121 字


def run(coro):
    return asyncio.run(coro)


# ---------- 念的版本 ----------

class SpeakCutTests(unittest.TestCase):
    def test_sentences_keep_numbers_and_brackets(self):
        self.assertEqual(V.sentences("大概 1～2 天。你要嗎？（我覺得好。）好喔"),
                         ["大概 1～2 天。", "你要嗎？", "（我覺得好。）", "好喔"])
        self.assertEqual(V.sentences("真的嗎？！「對。」嗯"), ["真的嗎？！", "「對。」", "嗯"])

    def test_short_or_unlimited_is_unchanged(self):
        self.assertEqual(V.speak_cut("嗨～今天好嗎？", 120), ("嗨～今天好嗎？", False))
        text = "第一句。" + LONG_TAIL
        self.assertEqual(V.speak_cut(text, 0), (text, False))

    def test_long_reply_speaks_first_one_or_two_sentences(self):
        text = "今天的會議改到下午三點。記得帶筆電。" + LONG_TAIL
        self.assertEqual(V.speak_cut(text, 120, "看泡泡"), ("今天的會議改到下午三點。記得帶筆電。看泡泡", True))
        text = "今天的會議改到下午三點。" + LONG_TAIL + "記得帶筆電。"
        self.assertEqual(V.speak_cut(text, 120, "看泡泡"), ("今天的會議改到下午三點。看泡泡", True))

    def test_huge_sentence_cut_at_comma_not_inside_numbers_or_brackets(self):
        text = "啊" * 50 + "，" + "喔" * 50 + "，" + "嗯" * 300 + "。"
        spoken, cut = V.speak_cut(text, 120, "")
        self.assertTrue(cut)
        self.assertEqual(spoken, "啊" * 50 + "，" + "喔" * 50 + "。")
        text = "啊" * 50 + "（備註，" + "喔" * 50 + "）" + "1,000" + "嗯" * 300 + "。"
        spoken, cut = V.speak_cut(text, 120, "")
        self.assertFalse(cut)  # 括號裡、數字裡的逗號不切：寧可整句念
        self.assertEqual(spoken, text)

    def test_speak_limit_setting(self):
        self.assertEqual(V.speak_limit({"speak_max": "80"}), 80)
        self.assertEqual(V.speak_limit({"speak_max": "0"}), 0)
        self.assertEqual(V.speak_limit({"speak_max": "999"}), 0)  # 不在選項裡：預設
        self.assertEqual(P.SETTINGS["speak_max"][2], "0")  # 預設念完整篇


class SpeakTests(unittest.IsolatedAsyncioTestCase):
    async def test_hint_rotates_and_counts(self):
        made, _ = desk(cfg(speak_max="120"))
        text = "今天的會議改到下午三點。" + LONG_TAIL
        self.assertTrue(await made.speak(text, 0, made.cfg()))
        self.assertTrue(await made.speak(text, 0, made.cfg()))
        said = [call[0] for call in made.fish.tts_calls]
        self.assertEqual(said, ["今天的會議改到下午三點。" + V.SPEAK_MORE[0], "今天的會議改到下午三點。" + V.SPEAK_MORE[1]])
        self.assertEqual(made.stats()["cut"], 2)

    async def test_reads_her_whole_reply_even_without_an_ending_mark(self):
        """被輸出上限切斷的在送出前就剪過了（xl_finish 看引擎的停止原因）；桌寵不再看句尾猜一次。"""
        for text in ("在看脆啊。剛剛滑到一隻貓超胖", "還好耶，有點懶。你呢，吃了沒", "好喔！晚點見", "今天天氣很好。我們去公園然後"):
            made, _ = desk()
            await made.speak(text, 0, made.cfg())
            self.assertEqual("".join(call[0] for call in made.fish.tts_calls), text)

    async def test_bubble_keeps_full_reply(self):
        made, runtime = desk(cfg(speak_max="120"))
        long_reply = "今天的會議改到下午三點。" + LONG_TAIL

        async def reply(text, images=None, note="", voice=False):
            return long_reply

        runtime.reply = reply
        self.assertEqual(await made.voice_turn(0, made.cancel), "reply")
        self.assertEqual(runtime.client.bubbles()[-1], long_reply[:300])
        self.assertEqual(made.fish.tts_calls[0][0], "今天的會議改到下午三點。" + V.SPEAK_MORE[0])


# ---------- 各段耗時、泡泡和念同時做 ----------

class LatencyTests(unittest.IsolatedAsyncioTestCase):
    def test_percentile(self):
        values = list(range(1, 11))
        self.assertEqual((V.percentile(values, 50), V.percentile(values, 90)), (5, 9))
        self.assertIsNone(V.percentile([], 50))
        self.assertEqual(V.percentile([7], 90), 7)

    async def test_voice_turn_records_stage_times(self):
        made, _ = desk()
        ticks = iter(range(100))
        made.ticks = lambda: next(ticks)
        with self.assertLogs("line_desk", level="INFO") as logs:
            await made.voice_turn(0, made.cancel)
        lat = made.stats()["latency"]
        self.assertEqual({k: (v["n"], v["p50"]) for k, v in lat.items()},
                         {"asr": (1, 1000), "brain": (1, 1000), "tts": (1, 1000), "total": (1, 4000)})
        line = next(x for x in logs.output if "latency" in x)
        self.assertNotIn("幫我看一下這個錯誤", line)  # 只有毫秒數，沒有對話內容
        self.assertNotIn("寫程式", line)

    async def test_bubble_and_tts_run_together(self):
        started = threading.Event()
        made, runtime = desk()
        tts = made.fish.tts

        async def slow_tts(text, **kw):
            started.set()
            return await tts(text, **kw)

        def broadcast(text, ms):
            runtime.client.calls.append(("broadcast", text))
            if text == "我看到了，你在寫程式":
                started.wait(3)  # 泡泡還沒放完，語音就已經開始合成
                runtime.client.calls.append(("overlap", started.is_set()))

        made.fish.tts = slow_tts
        runtime.client.broadcast = broadcast
        await made.voice_turn(0, made.cancel)
        self.assertIn(("overlap", True), runtime.client.calls)

    def test_panel_shows_latency(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_inner.init(db)
        line_fish.init(db)
        made = SimpleNamespace(stats=lambda: {"latency": {"total": {"n": 3, "p50": 900, "p90": 1500}}, "cut": 2})
        state = panel.voice_state(db, {"desk": lambda: made})
        self.assertEqual((state["cut"], state["latency"]["total"]["p90"]), (2, 1500))


# ---------- 情緒標記只進統計 ----------

class TagTests(unittest.IsolatedAsyncioTestCase):
    async def test_tags_only_counted(self):
        fish = FakeFish()

        async def asr(audio_bytes, **kw):
            fish.asr_calls.append(kw)
            return {"text": "幫我看一下這個錯誤", "tags": ["happy", "happy", "sad"], "seconds": 1.0}

        fish.asr = asr
        made, runtime = desk(fish=fish)
        await made.voice_turn(0, made.cancel)
        self.assertEqual(made.stats()["tags"], {"happy": 2, "sad": 1})
        sent = runtime.replies[0]
        self.assertNotIn("happy", sent["text"] + sent["note"])


# ---------- 先佔名額、聽寫也算 ----------

class QuotaTests(unittest.IsolatedAsyncioTestCase):
    def test_take_and_release(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_fish.init(db)
        quota = V.Quota()
        line_fish.record(db, "asr", "fish-asr", 1, "pet", DAY1)
        self.assertTrue(quota.take(db, "2", DAY1))
        self.assertFalse(quota.take(db, "2", DAY1))  # 1 則聽寫＋1 則在路上
        quota.release()
        self.assertTrue(quota.take(db, "2", DAY1))
        self.assertTrue(quota.take(db, "0", DAY1))  # 0＝不限
        quota.release()
        quota.release()
        quota.release()
        self.assertEqual(quota.held, 0)

    async def test_full_quota_skips_recording(self):
        recorded = []
        made, runtime = desk(cfg(voice_daily="1"), record=lambda s, m, c: recorded.append(1) or (b"", "none"))
        line_fish.record(made.db, "asr", "fish-asr", 1, "pet", DAY1)
        self.assertEqual(await made.voice_turn(0, made.cancel), "voice-limit")
        self.assertEqual((recorded, made.fish.asr_calls), ([], []))
        self.assertEqual(runtime.client.bubbles()[-1], V.SAY["limit"])

    async def test_asr_counts_toward_daily_voice(self):
        fish = FakeFish()
        made = None

        async def asr(audio_bytes, **kw):
            fish.asr_calls.append(kw)
            line_fish.record(made.db, "asr", "fish-asr", 1, "pet", DAY1)  # 真的 line_fish 會記一筆
            return {"text": "幫我看一下這個錯誤", "tags": [], "seconds": 1.0}

        fish.asr = asr
        made, runtime = desk(cfg(voice_daily="1"), fish=fish)
        await made.voice_turn(0, made.cancel)
        self.assertEqual(len(fish.asr_calls), 1)
        self.assertEqual(fish.tts_calls, [])  # 聽寫用掉了今天唯一的一則：回覆只放泡泡
        self.assertEqual(runtime.client.bubbles()[-1], "我看到了，你在寫程式")

    async def test_failed_call_gives_slot_back(self):
        fish = FakeFish()

        async def asr(audio_bytes, **kw):
            raise RuntimeError("boom")

        fish.asr = asr
        made, _ = desk(cfg(voice_daily="5"), fish=fish)
        await made.voice_turn(0, made.cancel)  # 一輪壞掉只記錯誤
        self.assertEqual(V.QUOTA.held, 0)
        self.assertTrue(V.QUOTA.take(made.db, "5", DAY1))
        V.QUOTA.release()

    def test_pet_asr_counts_and_refuses_when_full(self):
        from test_desk_app import FakeFish as AsrFish, multipart_request

        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_inner.init(db)
        line_fish.init(db)
        fish = AsrFish()
        runtime = SimpleNamespace(chat_token="right", owner=lambda: "owner")
        body, ctype = line_fish.multipart((), (("file", "a.webm", "audio/webm", b"voice-bytes"),))
        P.set_option(db, "owner", "voice_daily", "50")
        with mock.patch.dict(app.PET, {"runtime": runtime, "chats": set()}), \
                mock.patch.dict(app.FISH, {"client": fish, "plan": lambda: {"asr_on": "on"}}):
            request = multipart_request("right", body, ctype)
            request.scope["app"] = SimpleNamespace(state=SimpleNamespace(db=db))
            self.assertEqual(run(app.pet_asr(request)), {"text": "你好"})
            self.assertEqual(V.QUOTA.held, 0)
            for _ in range(49):  # 加上剛剛那次聽寫的就滿 50 則（假的 Fish 不會自己記）
                line_fish.record(db, "tts", "s2.1-pro", 3, "line")
            line_fish.record(db, "asr", "fish-asr", 1, "pet")
            request = multipart_request("right", body, ctype)
            request.scope["app"] = SimpleNamespace(state=SimpleNamespace(db=db))
            with self.assertRaises(HTTPException) as caught:
                run(app.pet_asr(request))
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(len(fish.calls), 1)


# ---------- 播放回合 ----------

class PlayerTests(unittest.TestCase):
    def wav(self):
        handle, path = tempfile.mkstemp(prefix="xl-test-", suffix=".wav")
        os.close(handle)
        return path

    def player(self, on_open=None):
        commands = []

        def mci(command):
            commands.append(command.split()[0])
            if command.startswith("open") and on_open:
                on_open()
            return 0, "stopped"

        made = audio.Player(mci=mci)
        return made, commands

    def drain(self, made, *jobs):
        for job in jobs:
            made.jobs.put(job)
        made.jobs.put(None)
        made._run()  # 同一條執行緒跑完排好的工作

    def test_old_turn_after_stop_is_skipped(self):
        made, commands = self.player()
        old, new = self.wav(), self.wav()
        made.stop(5)
        self.drain(made, (old, 3), (new, 5))
        self.assertEqual(made.counts, {"played": 1, "skipped": 1, "errors": 0})
        self.assertEqual(commands.count("play"), 1)
        self.assertFalse(os.path.exists(old) or os.path.exists(new))  # 跳過的也刪

    def test_turn_only_moves_forward(self):
        made, _ = self.player()
        self.drain(made, (self.wav(), 7), (self.wav(), 6))
        self.assertEqual((made.latest, made.counts["skipped"]), (7, 1))

    def test_stop_while_opening_does_not_play(self):
        made = None

        def stop():
            made.stop(9)

        made, commands = self.player(on_open=stop)
        self.drain(made, (self.wav(), 9))
        self.assertNotIn("play", commands)
        self.assertIn("close", commands)

    def test_stale_tts_writes_no_file(self):
        async def go():
            made, _ = desk()
            tts = made.fish.tts

            async def late(text, **kw):
                made.turn += 1  # 合成的時候他又按了一次
                return await tts(text, **kw)

            made.fish.tts = late
            with mock.patch.object(V.tempfile, "mkstemp", side_effect=AssertionError("wrote a wav")):
                self.assertFalse(await made.speak("嗨", made.turn, made.cfg()))
            self.assertEqual(made.player.played, [])

        run(go())


# ---------- 底噪 ----------

class FloorTests(unittest.TestCase):
    def test_low_percentile_ignores_early_speech(self):
        gate = audio.Endpointer()
        for level in (200, 200, 4000):
            gate.feed(level)
        self.assertEqual(gate.noise_floor(), 200)
        self.assertEqual(gate.threshold(), 600)  # 舊的平均算法會是 4400，4000 的聲音聽不到

    def test_floor_is_capped_when_he_talks_right_away(self):
        gate = audio.Endpointer(silence_ms=300)
        states = [gate.feed(6000) for _ in range(5)]
        self.assertEqual(gate.threshold(), audio.Endpointer.FLOOR_CAP * 3)
        self.assertTrue(gate.speaking)
        states += [gate.feed(100) for _ in range(3)]
        self.assertEqual(states[-1], "done")

    def test_quiet_room(self):
        gate = audio.Endpointer()
        for level in (50, 80, 60):
            gate.feed(level)
        self.assertEqual(gate.threshold(), audio.Endpointer.MIN_LEVEL)


# ---------- pet_reply ----------


class SettingsTests(unittest.TestCase):
    def test_new_settings_on_panel(self):
        defaults = {"speak_max": "0"}
        shown = {name for _, names, _ in panel.PET_GROUPS for name in names}
        for name, default in defaults.items():
            self.assertEqual(P.SETTINGS[name][2], default)
            self.assertIn(name, shown)
        # 沒人讀的 7 格，設定和畫面都不留
        for name in ("voice_websearch", "history_compact", "busy_wait", "dsh", "chat_effort", "murmur_days", "bubble_tokens"):
            self.assertNotIn(name, P.SETTINGS)
            self.assertNotIn(name, shown)


if __name__ == "__main__":
    unittest.main()

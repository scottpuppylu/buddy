"""小聲收得到、想一下再講不被截斷、表格和程式碼不念、長回覆先出聲再接著念完。
全部用假的音量、假的錄音、假的 Fish、假的播放：不開麥克風、不出聲、不連網。"""
import array
import asyncio
import math
import os
import random
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
if str(BRIDGE / "tests") not in sys.path:
    sys.path.insert(0, str(BRIDGE / "tests"))

import line_desk_audio as audio  # noqa: E402
import line_desk_voice as V  # noqa: E402
import line_fish  # noqa: E402
import line_voice  # noqa: E402
import line_pet_presence as P  # noqa: E402
from test_desk_voice import DAY1, FakeFish, cfg, desk  # noqa: E402


def run_gate(gate, levels):
    """餵到有結果為止。回 (結果, 第幾塊出結果)。"""
    for index, level in enumerate(levels, 1):
        why = gate.feed(level)
        if why != "wait":
            return why, index
    return "wait", len(levels)


# ---------- 小聲聽不到 ----------

class QuietVoiceTests(unittest.TestCase):
    def test_quiet_voice_in_quiet_room_is_heard(self):
        """底噪 60、人聲 350。"""
        gate = audio.Endpointer(silence_ms=1000)
        self.assertEqual(run_gate(gate, [60] * 5 + [350] * 15 + [60] * 10), ("done", 30))
        self.assertTrue(gate.speaking)

    def test_quiet_voice_with_gaps_between_words(self):
        gate = audio.Endpointer(silence_ms=1000)
        talk = [60] * 5 + [350, 310, 120, 340, 360, 90, 330, 280, 350, 150] * 2 + [60] * 10
        self.assertEqual(run_gate(gate, talk)[0], "done")

    def test_quiet_voice_right_after_the_hotkey(self):
        """一按就開口：開頭那 300 毫秒就是他的聲音，底噪要自己降回來。"""
        gate = audio.Endpointer(silence_ms=1000)
        talk = [350, 330, 360] + [340, 90, 320, 350, 70, 360, 340, 330, 350, 80] * 2 + [60] * 12
        self.assertEqual(run_gate(gate, talk)[0], "done")

    def test_quiet_voice_is_not_cut_between_words(self):
        """小聲講話時也要用低的門檻判斷停頓，不可以把整句當成安靜。"""
        gate = audio.Endpointer(silence_ms=1000)
        self.assertEqual(run_gate(gate, [60] * 5 + [350] * 30), ("wait", 35))
        self.assertTrue(gate.speaking)


class NotSpeechTests(unittest.TestCase):
    """不可以誤觸發的。"""

    def test_steady_fan(self):
        rng = random.Random(1)
        for base in (120, 200, 300, 600, 900):
            gate = audio.Endpointer()
            fan = [base * rng.uniform(0.85, 1.15) for _ in range(80)]
            self.assertEqual(run_gate(gate, fan)[0], "none", base)
            self.assertFalse(gate.speaking)

    def test_voice_over_fan_still_heard(self):
        gate = audio.Endpointer(silence_ms=1000)
        self.assertEqual(run_gate(gate, [300] * 5 + [2500] * 15 + [300] * 10), ("done", 30))

    def test_fan_that_starts_later(self):
        """安靜房間裡冷氣、電風扇後來才轉起來：一直同樣大聲的不是人在講話，不可以一路錄到上限。"""
        rng = random.Random(2)
        gate = audio.Endpointer(max_ms=30000)
        why, at = run_gate(gate, [60] * 5 + [260 * rng.uniform(0.9, 1.1) for _ in range(290)])
        self.assertEqual(why, "none")
        self.assertLessEqual(at, 70)

    def test_fan_that_starts_after_he_finished(self):
        rng = random.Random(3)
        gate = audio.Endpointer(silence_ms=1000, max_ms=30000)
        talk = [60] * 5 + [350, 330, 120, 340, 360, 90, 330, 280] * 2
        why, at = run_gate(gate, talk + [260 * rng.uniform(0.9, 1.1) for _ in range(270)])
        self.assertEqual(why, "done")
        self.assertLessEqual(at, 75)

    def test_big_noise_at_the_start(self):
        """開頭剛好有大雜音，之後正常講話照樣收得到；雜音後沒講話不算開始。"""
        gate = audio.Endpointer(silence_ms=1000)
        self.assertEqual(run_gate(gate, [60, 6000, 60] + [60] * 5 + [2500] * 10 + [60] * 10)[0], "done")
        gate = audio.Endpointer()
        self.assertEqual(run_gate(gate, [60, 6000, 60] + [60] * 80)[0], "none")

    def test_keyboard_levels_in_a_quiet_room(self):
        gate = audio.Endpointer()
        typing = [20] * 4 + [420, 25, 380, 30, 450, 400, 25, 20, 390, 30, 20, 410, 22] * 7
        self.assertEqual(run_gate(gate, typing)[0], "none")
        self.assertFalse(gate.speaking)

    def test_fast_typing_every_block_has_a_click(self):
        """打字很快時每 100 毫秒都有一下：整塊的音量超過門檻，但每一下只有十幾毫秒，不是人聲。"""
        rng = random.Random(4)
        gate = audio.Endpointer()
        for _ in range(60):
            pcm = click_block(rng)
            self.assertGreater(audio.rms(pcm), 250)
            why = gate.feed(audio.rms(pcm), 100, audio.steady(pcm))
            self.assertFalse(gate.speaking)
        self.assertEqual(why, "none")

    def test_voice_blocks_are_steady(self):
        """對照組：同樣音量的人聲（整塊都有聲音）要收得到。"""
        gate = audio.Endpointer()
        for _ in range(3):
            gate.feed(60, 100, 60)
        for index in range(6):
            pcm = voice_block(index)
            gate.feed(audio.rms(pcm), 100, audio.steady(pcm))
        self.assertTrue(gate.speaking)

    def test_tv_murmur_after_a_normal_voice_does_not_keep_the_mic_open(self):
        """他正常音量講完，旁邊有小聲的電視：照舊算講完，不會因為門檻變低就一直錄。"""
        gate = audio.Endpointer(silence_ms=1000)
        tv = [260, 90, 300, 240, 120, 280, 310, 100, 250, 270]
        self.assertEqual(run_gate(gate, [60] * 5 + [2200] * 15 + tv), ("done", 30))


# ---------- 想一下再講被截斷 ----------

FRONT, BACK = 900, 1700  # 前半句、後半句的音量（假錄音用來分辨有沒有錄到）


def block(level):
    return array.array("h", [level, -level] * 800).tobytes()


def play_levels(levels, silence_ms=1000, pause=None, cancel=None):
    """真的 listen() 迴圈、假的麥克風。回 (每塊的音量清單, 原因, 用了幾塊)。"""
    left = list(levels)
    gate = audio.Endpointer(silence_ms, 30000, audio.GRACE_MS if pause else 0)
    pcm, why = audio.listen(lambda: block(left.pop(0)), gate, cancel, pause)
    return pcm, why, len(levels) - len(left)


def has(pcm_or_wav, level):
    return block(level)[:8] in pcm_or_wav


THINKING_PAUSE = [60] * 5 + [FRONT] * 10 + [60] * 13 + [BACK] * 10 + [60] * 30  # 句中停 1.3 秒


class PauseTests(unittest.TestCase):
    def test_second_half_after_a_long_pause_is_kept(self):
        """停 1.3 秒再講，後半句要在同一段錄音裡。"""
        calls = []
        pcm, why, used = play_levels(THINKING_PAUSE, pause=lambda wav: calls.append(bool(wav)))
        self.assertEqual(why, "done")
        self.assertTrue(has(pcm, FRONT) and has(pcm, BACK))
        self.assertEqual(calls, [True, False, True])  # 先送、作廢、整句再送
        self.assertEqual(used, 38 + (1000 + audio.GRACE_MS) // 100)

    def test_short_sentence_is_sent_at_the_same_moment_as_before(self):
        at, left = [], [60] * 5 + [FRONT] * 8 + [60] * 40
        total = len(left)
        gate = audio.Endpointer(1000, 30000, audio.GRACE_MS)
        audio.listen(lambda: block(left.pop(0)), gate, None, lambda wav: at.append(total - len(left)))
        self.assertEqual(at, [5 + 8 + 10])  # 安靜滿 1 秒那一刻就送聽寫，沒有多等

    def test_without_pause_hook_behaves_as_before(self):
        pcm, why, used = play_levels(THINKING_PAUSE)
        self.assertEqual((why, used), ("done", 25))

    def test_his_own_setting_is_kept(self):
        for silence in (700, 1000, 1500, 2000):
            at, left = [], [60] * 5 + [FRONT] * 8 + [60] * 60
            total = len(left)
            audio.listen(lambda: block(left.pop(0)), audio.Endpointer(silence, 30000, audio.GRACE_MS), None,
                         lambda wav: at.append(total - len(left)))
            self.assertEqual(at, [13 + silence // 100], silence)

    def test_noises_in_the_pause_do_not_reopen(self):
        """多聽的那一下有椅子聲、按鍵聲、小聲的電視：不算他又開口。"""
        for noise in ([60, 1500, 60, 60], [60, 260, 250, 270, 260], [400, 60, 420, 60, 410]):
            calls = []
            levels = [60] * 5 + [2200] * 10 + [60] * 10 + noise + [60] * 30
            _, why, _ = play_levels(levels, pause=lambda wav: calls.append(bool(wav)))
            self.assertEqual((why, calls), ("done", [True]), noise)

    def test_word_that_starts_at_the_very_end_is_kept(self):
        """多聽的時間快到時才開口：要等那個字聽清楚再決定。"""
        silent = (1000 + audio.GRACE_MS) // 100 - 1
        pcm, why, _ = play_levels([60] * 5 + [FRONT] * 10 + [60] * silent + [BACK] * 8 + [60] * 30,
                                  pause=lambda wav: None)
        self.assertTrue(has(pcm, BACK))

    def test_cancel_while_paused(self):
        cancel = threading.Event()
        _, why, _ = play_levels(THINKING_PAUSE, pause=lambda wav: cancel.set(), cancel=cancel)
        self.assertEqual(why, "cancel")


class FakeWinmm:
    """假的 waveIn：緩衝區一交進來就填好下一塊聲音。"""

    def __init__(self, levels):
        self.left, self.calls = list(levels), []

    def waveInAddBuffer(self, handle, ref, size):
        hdr = ref._obj
        data = block(self.left.pop(0)) if self.left else block(60)
        audio.ctypes.memmove(hdr.lpData, data, len(data))
        hdr.dwBytesRecorded = len(data)
        hdr.dwFlags |= audio.WHDR_DONE
        return 0

    def __getattr__(self, name):
        def call(*args):
            self.calls.append(name)
            return 0
        return call


@unittest.skipUnless(sys.platform == "win32", "winmm")
class RecordTests(unittest.TestCase):
    """真的 record()，只有 winmm 是假的。"""

    def record(self, levels, **kw):
        fake = FakeWinmm(levels)
        with mock.patch.object(audio, "_winmm", lambda: fake):
            got = audio.record(1000, 30, **kw)
        self.assertEqual(fake.calls.count("waveInClose"), 1)  # 一定要關麥克風
        self.assertEqual(fake.calls.count("waveInUnprepareHeader"), 4)
        return got

    def test_thinking_pause(self):
        sent = []
        wav, why = self.record(THINKING_PAUSE, pause=sent.append)
        self.assertEqual(why, "done")
        self.assertTrue(has(wav, FRONT) and has(wav, BACK))
        self.assertEqual([bool(x) for x in sent], [True, False, True])
        self.assertTrue(has(sent[2], FRONT) and has(sent[2], BACK))
        self.assertFalse(has(sent[0], BACK))

    def test_quiet_voice(self):
        wav, why = self.record([60] * 5 + [350] * 15)
        self.assertEqual(why, "done")
        self.assertTrue(has(wav, 350))

    def test_nobody_speaks(self):
        self.assertEqual(self.record([60] * 10), (b"", "none"))

    def test_error_in_pause_still_closes_the_mic(self):
        def boom(wav):
            raise RuntimeError("loop closed")

        fake = FakeWinmm(THINKING_PAUSE)
        with mock.patch.object(audio, "_winmm", lambda: fake), self.assertRaises(RuntimeError):
            audio.record(1000, 30, pause=boom)
        self.assertEqual(fake.calls.count("waveInClose"), 1)


class SlowFish(FakeFish):
    """聽寫看得出收到哪幾段；每次要花一點時間，也照真的 line_fish 記一筆。"""

    def __init__(self, seconds=0.02):
        super().__init__()
        self.seconds, self.done, self.cancelled, self.db = seconds, [], 0, None

    async def asr(self, audio_bytes, **kw):
        self.asr_calls.append(kw)
        try:
            await asyncio.sleep(self.seconds)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        text = ("前半句" if has(audio_bytes, FRONT) else "") + ("後半句" if has(audio_bytes, BACK) else "")
        self.done.append(text)
        if self.db is not None:
            line_fish.record(self.db, "asr", "fish-asr", 1, "pet", DAY1)
        return {"text": text, "tags": [], "seconds": 1.0}


def fake_mic(levels, tick=0.001):
    """照真的 record() 介面：pause 給了就會先送、作廢、再送。"""
    def record(silence_ms, max_s, cancel, pause=None):
        left = list(levels)

        def chunk():
            time.sleep(tick)
            return block(left.pop(0))

        gate = audio.Endpointer(silence_ms, max_s * 1000, audio.GRACE_MS if pause else 0)
        pcm, why = audio.listen(chunk, gate, cancel, pause)
        return (line_fish.pcm_to_wav(pcm, audio.RATE), why) if gate.speaking else (b"", why)

    record.can_pause = True
    return record


class PauseTurnTests(unittest.IsolatedAsyncioTestCase):
    def test_real_recorder_supports_it(self):
        self.assertTrue(audio.record.can_pause)

    async def test_brain_gets_the_whole_sentence_once(self):
        fish = SlowFish()
        made, runtime = desk(cfg(), fish=fish, record=fake_mic(THINKING_PAUSE))
        self.assertEqual(await made.voice_turn(0, made.cancel), "reply")
        self.assertEqual([r["text"] for r in runtime.replies], ["前半句後半句"])
        self.assertEqual(V.QUOTA.held, 0)

    async def test_short_sentence_uses_the_early_transcript(self):
        fish = SlowFish()
        made, runtime = desk(cfg(), fish=fish, record=fake_mic([60] * 5 + [FRONT] * 8 + [60] * 30))
        self.assertEqual(await made.voice_turn(0, made.cancel), "reply")
        self.assertEqual(len(fish.asr_calls), 1)  # 短句只聽寫一次
        self.assertEqual(runtime.replies[0]["text"], "前半句")
        self.assertEqual(made.latency()["asr"]["n"], 1)

    async def test_recorder_without_pause_still_works(self):
        wav = line_fish.pcm_to_wav(block(FRONT) * 5, audio.RATE)
        made, runtime = desk(cfg(), fish=SlowFish(), record=lambda s, m, c: (wav, "done"))
        self.assertEqual(await made.voice_turn(0, made.cancel), "reply")
        self.assertEqual(runtime.replies[0]["text"], "前半句")

    async def test_almost_full_quota_waits_and_transcribes_once(self):
        """只剩一則名額：不先送，等他真的講完整句再聽寫，不會前半句用掉名額、後半句沒得聽。"""
        fish = SlowFish()
        made, runtime = desk(cfg(voice_daily="50"), fish=fish, record=fake_mic(THINKING_PAUSE))
        fish.db = made.db
        for _ in range(49):
            line_fish.record(made.db, "tts", "s2.1-pro", 3, "line", DAY1)
        self.assertEqual(await made.voice_turn(0, made.cancel), "reply")
        self.assertEqual(runtime.replies[0]["text"], "前半句後半句")
        self.assertEqual(len(fish.asr_calls), 1)

    async def test_stop_while_transcribing_frees_the_slot(self):
        fish = SlowFish(seconds=5)
        made, runtime = desk(cfg(), fish=fish, record=fake_mic([60] * 5 + [FRONT] * 8 + [60] * 30))
        task = asyncio.ensure_future(made.voice_turn(0, made.cancel))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if fish.asr_calls:
                break
        self.assertTrue(fish.asr_calls)
        made.cancel.set()
        task.cancel()
        self.assertEqual(await task, "cancelled")
        await asyncio.sleep(0.01)
        self.assertEqual((V.QUOTA.held, fish.cancelled, runtime.replies), (0, 1, []))

    async def test_failed_early_transcript_says_so(self):
        class Broken(SlowFish):
            async def asr(self, audio_bytes, **kw):
                self.asr_calls.append(kw)
                return None

        made, runtime = desk(cfg(), fish=Broken(), record=fake_mic([60] * 5 + [FRONT] * 8 + [60] * 30))
        self.assertEqual(await made.voice_turn(0, made.cancel), "asr")
        self.assertEqual(runtime.client.bubbles()[-1], V.SAY["asr"])


# ---------- 表格、程式碼被念出來 ----------

SHOPS = """我幫你比好了。

| 店家 | 價格 | 距離 |
|------|-----:|:----:|
| 阿明小吃 | 120 元 | 300 公尺 |
| 巷口麵店 | 90 元 | 1.2 公里 |

想省錢就選巷口麵店。

```python
for shop in shops:
    print(shop["price"])
```

要不要我幫你訂位？"""


class ReadAloudTests(unittest.TestCase):
    def test_two_shops_table_and_python_are_not_read(self):
        self.assertEqual(line_voice.prepare_for_tts(SHOPS), "我幫你比好了。 想省錢就選巷口麵店。 要不要我幫你訂位？")
        self.assertEqual(line_voice.speakable(SHOPS), "我幫你比好了。 想省錢就選巷口麵店。 要不要我幫你訂位？")

    def test_table_shapes(self):
        for table in ("| 項目 | 花費 |\n|---|---|\n| 早餐 | 60 |",
                      "項目 | 花費\n--- | ---\n早餐 | 60\n午餐 | 120",
                      "| 項目 |\n|---|\n| 早餐 |",
                      "  | 項目 | 花費 |\n  | :-- | --: |\n  | 早餐 | 60",
                      "| 早餐 | 60 |\n| 午餐 | 120 |"):
            self.assertEqual(line_voice.prepare_for_tts(f"整理好了。\n{table}\n\n看一下。"), "整理好了。 看一下。", table)

    def test_code_shapes(self):
        for code in ("```\nprint(1)\n```", "```js\nlet a = 1 | 2\n```", "```python\nprint(1)",
                     "```python title=x\nprint(1)\n```"):
            self.assertEqual(line_voice.prepare_for_tts(f"這樣寫。\n{code}"), "這樣寫。", code)
        self.assertEqual(line_voice.prepare_for_tts("像這樣：```python\nprint(1)\n```\n跑跑看。"), "像這樣： 跑跑看。")
        two = "第一段。\n```\na\n```\n第二段。\n```\nb\n```\n第三段。"
        self.assertEqual(line_voice.prepare_for_tts(two), "第一段。 第二段。 第三段。")

    def test_rule_line(self):
        self.assertEqual(line_voice.prepare_for_tts("先這樣。\n\n---\n\n晚點再說。"), "先這樣。 晚點再說。")

    def test_not_tables_or_code_are_read(self):
        """不誤擋：看起來像、其實是正常說話的都要照念。"""
        for said, heard in (("A|B 兩個選一個", "AB 兩個選一個"),
                            ("---我先去洗澡", "---我先去洗澡"),
                            ("那個 print 出來的紙放桌上", "那個 print 出來的紙放桌上"),
                            ("用 `pip` 裝就好", "用 pip 裝就好"),
                            ("紅|藍\n我選藍", "紅藍 我選藍"),
                            ("好喔~~~\n明天見~~~\n晚安", "好喔~~~ 明天見~~~ 晚安"),
                            ("|早安|", "早安"),
                            ("這個 ```ls``` 是列出檔案", "這個 ls 是列出檔案"),
                            ("紅|藍\n-|-|-\n我選藍", "紅藍 --- 我選藍"),  # 欄數對不上就不是表格
                            ("甲|乙\n---\n甲|乙", "甲乙 甲乙")):
            self.assertEqual(line_voice.prepare_for_tts(said), heard, said)

    def test_talk_right_after_a_table_is_read(self):
        text = "| 店 | 價 |\n|---|---|\n| 甲 | 90 |\nA|B 兩個選一個吧"
        self.assertEqual(line_voice.prepare_for_tts(text), "AB 兩個選一個吧")

    def test_what_was_already_good_stays(self):
        """念之前的整理：溫度、括號、來源、項目符號。"""
        for said, heard in (("今天 18~23°C，降雨 50%。", "今天 18到23度，降雨 百分之50。"),
                            ("（歪頭）你說什麼？", "你說什麼？"),
                            ("會下雨喔。\n來源：中央氣象署 https://www.cwa.gov.tw", "會下雨喔。"),
                            ("**重點**：記得帶傘 ☂️", "重點：記得帶傘"),
                            ("- 牛奶\n- 麵包", "牛奶 麵包"),
                            ("週二公休（週一照常）", "週二公休，週一照常")):
            self.assertEqual(line_voice.prepare_for_tts(said), heard, said)

    def test_only_table_or_code_stays_silent(self):
        for text in (SHOPS.split("\n\n")[1], SHOPS.split("\n\n")[3]):
            self.assertEqual(line_voice.speakable(text), "")


class OnlyTableTurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_pet_shows_the_bubble_and_says_nothing(self):
        made, runtime = desk()
        self.assertFalse(await made.speak(SHOPS.split("\n\n")[1], 0, made.cfg()))
        self.assertEqual((made.fish.tts_calls, made.player.played, made.counts["errors"]), ([], [], 0))
        self.assertEqual(V.QUOTA.held, 0)

    async def test_line_and_discord_voice_return_nothing_without_error(self):
        voice = line_voice.Voice.__new__(line_voice.Voice)
        voice.plan = lambda: {}
        self.assertIsNone(await voice.speak(SHOPS.split("\n\n")[3]))


# ---------- 長回覆先出聲、念完整篇 ----------

THREE_SHOPS = ("你問的那三家我比了一下。第一家離捷運最近，走路五分鐘，但是假日要排很久。第二家在巷子裡，位子少，"
               "不過湯頭是三家裡面最濃的，老闆很親切。第三家最便宜，一碗九十元，份量大，缺點是沒有冷氣，夏天會很熱。"
               "如果是我，平日晚上我會選第二家，假日就改去第三家，不用排隊也吃得飽。要不要我幫你看第二家今天有沒有開？"
               "順便查一下公休日。")


class ChunkTests(unittest.TestCase):
    def test_example_is_158_characters(self):
        self.assertEqual(len(THREE_SHOPS), 158)

    def test_first_piece_is_short_and_nothing_is_lost(self):
        pieces = V.speech_chunks(THREE_SHOPS)
        self.assertEqual(pieces[0], "你問的那三家我比了一下。")
        self.assertEqual("".join(pieces), THREE_SHOPS)
        self.assertGreater(len(pieces), 2)

    def test_short_reply_stays_in_one_piece(self):
        for text in ("好啊。", "今天的會議改到下午三點。記得帶筆電喔，晚點見。"):
            self.assertEqual(V.speech_chunks(text), [text])
        self.assertEqual(V.speech_chunks(""), [])

    def test_numbers_and_brackets_are_not_split(self):
        text = ("開頭先講一句給你聽喔，" + "體重是 3.5 公斤、價格 1,200 元，版本 2.0 也可以（約 30 分鐘，不含等待）。" * 6)
        for piece in V.speech_chunks(text):
            self.assertFalse(piece.startswith(("5", "200", "0 ", "）")), piece)
        self.assertEqual("".join(V.speech_chunks(text)), text)

    def test_text_without_punctuation_is_still_read_to_the_end(self):
        text = "啊" * 500
        pieces = V.speech_chunks(text)
        self.assertEqual("".join(pieces), text)
        self.assertLessEqual(max(map(len, pieces)), 200)

    def test_piece_with_no_words_is_not_sent(self):
        self.assertEqual(V.speech_chunks("今天真的好累好累好累好累好累好累好累好累好累好累好累好累好累好累好累喔。……！"),
                         ["今天真的好累好累好累好累好累好累好累好累好累好累好累好累好累好累好累喔。……！"])


    def test_tail_of_only_marks_is_never_its_own_piece(self):
        text = "今天真的好累，" * 7 + "我先去睡了喔。" + "……" * 8
        pieces = V.speech_chunks(text)
        self.assertEqual("".join(pieces), text)
        for piece in pieces:
            self.assertTrue(any(char.isalnum() for char in piece), pieces)

    def test_random_replies_lose_no_words(self):
        rng = random.Random(7)
        for _ in range(1500):
            text = "".join(rng.choice("今天我去買菜然後回家。！？，、：；…「」（）3.5 1,200 abc. 好~") for _ in range(rng.randint(0, 400)))
            pieces = V.speech_chunks(text)
            words = [char for char in text if char.isalnum()]
            self.assertEqual([char for char in "".join(pieces) if char.isalnum()], words)
            self.assertTrue(all(len(piece) < V.SPEAK_MOST + 20 for piece in pieces))


class TimedFish(FakeFish):
    """合成要花時間（固定＋每字）；記下同時幾個在做、哪些被取消。長度照每秒 4.5 個字算。"""

    def __init__(self, fixed=0.004, per_char=0.0004, fail=(), speed=1.0):
        super().__init__()
        self.fixed, self.per_char, self.fail, self.speed = fixed, per_char, set(fail), speed
        self.running = self.most = 0
        self.cancelled, self.finished = [], []

    async def tts(self, text, **kw):
        index = len(self.tts_calls)
        self.tts_calls.append((text, kw))
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(self.fixed + self.per_char * len(text))
        except asyncio.CancelledError:
            self.cancelled.append(text)
            raise
        finally:
            self.running -= 1
        if index in self.fail:
            return None
        self.finished.append(text)
        return text.encode("utf-8"), int(len(text) / 4.5 * 1000 * self.speed)


class TextPlayer:
    """把每段「聲音」（其實是字）照播放順序記下來。"""

    def __init__(self):
        self.said, self.at, self.stopped = [], [], []

    def start(self):
        pass

    def close(self):
        pass

    def stop(self, turn):
        self.stopped.append(turn)

    def play(self, path, turn):
        with open(path, encoding="utf-8") as source:
            self.said.append((turn, source.read()))
        self.at.append(time.monotonic())
        os.remove(path)


def talker(fish=None, settings=None, **kw):
    made, runtime = desk(settings or cfg(), fish=fish or TimedFish(speed=0), **kw)
    made.player = TextPlayer()
    return made, runtime


class LongReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_the_whole_reply_in_order(self):
        made, _ = talker()
        self.assertTrue(await made.speak(THREE_SHOPS, 0, made.cfg()))
        self.assertEqual("".join(text for _, text in made.player.said), THREE_SHOPS)
        self.assertEqual((made.counts["spoken"], made.counts["cut"], V.QUOTA.held), (1, 0, 0))

    async def test_default_is_the_whole_reply(self):
        self.assertEqual(P.SETTINGS["speak_max"][2], "0")
        self.assertEqual(V.speak_limit({}), 0)
        self.assertEqual(V.speak_limit({"speak_max": "999"}), 0)
        self.assertEqual(V.speak_limit({"speak_max": "120"}), 120)  # 他在設定頁選過的照他的

    async def test_his_shorter_setting_still_cuts(self):
        made, _ = talker(settings=cfg(speak_max="120"))
        await made.speak(THREE_SHOPS, 0, made.cfg())
        said = "".join(text for _, text in made.player.said)
        self.assertTrue(said.startswith("你問的那三家我比了一下。第一家"))
        self.assertTrue(said.endswith(V.SPEAK_MORE[0]))
        self.assertLess(len(said), 60)

    async def test_first_sound_comes_much_earlier(self):
        """同樣的合成速度（固定 0.3 秒＋每字 4 毫秒）：整段一次合成 vs 先念第一段。"""
        fish = TimedFish(fixed=0.3, per_char=0.004, speed=0)
        made, _ = talker(fish)
        started = time.monotonic()
        marks = {}
        await made.speak(THREE_SHOPS, 0, made.cfg(), marks)
        first, whole = made.player.at[0] - started, 0.3 + 0.004 * len(THREE_SHOPS)
        self.assertLess(first, whole * 0.5)
        self.assertAlmostEqual(marks["play"], made.player.at[0], delta=0.05)  # 延遲統計記的是第一聲

    async def test_next_pieces_are_ready_before_the_last_one_ends(self):
        """不斷開：照每秒 4.5 個字播，每一段都在前一段播完之前就排好。"""
        fish = TimedFish(fixed=0.06, per_char=0.0012, speed=0.06)  # 時間縮小成 6%（約 1 秒＋每字 20 毫秒）
        made, _ = talker(fish)
        await made.speak(THREE_SHOPS * 2, 0, made.cfg())
        ends = None
        for at, (_, text) in zip(made.player.at, made.player.said):
            if ends is not None:
                self.assertLess(at, ends)
            ends = max(at, ends or 0) + len(text) / 4.5 * 0.06
        self.assertLessEqual(fish.most, V.SPEAK_AHEAD)

    async def test_does_not_make_everything_at_once(self):
        """還沒播到的最多先備 SPEAK_AHEAD 段，他說停就不會白做後面的。"""
        fish = TimedFish(speed=1)  # 播放是真的時間：播第一段要 2 秒多
        made, _ = talker(fish)
        task = asyncio.ensure_future(made.speak(THREE_SHOPS * 3, 0, made.cfg()))
        await asyncio.sleep(0.4)
        self.assertLessEqual(len(fish.tts_calls), 1 + V.SPEAK_AHEAD)
        made.turn += 1
        self.assertTrue(await asyncio.wait_for(task, 3))
        self.assertLessEqual(len(fish.tts_calls), 1 + V.SPEAK_AHEAD)

    async def test_hotkey_stops_the_rest(self):
        fish = TimedFish(fixed=0.05, speed=1)
        made, _ = talker(fish, record=lambda s, m, c: (b"", "none"))
        talk = asyncio.ensure_future(made.speak(THREE_SHOPS * 3, made.turn, made.cfg()))
        while not made.player.said:
            await asyncio.sleep(0.005)
        before = len(made.player.said)
        made.press()
        await asyncio.wait_for(talk, 1)
        calls = len(fish.tts_calls)
        await asyncio.wait_for(made.task, 2)
        self.assertEqual(len(made.player.said), before)  # 舊的一段都不再播
        self.assertEqual(len(fish.tts_calls), calls)  # 也不再合成
        self.assertEqual((fish.running, V.QUOTA.held), (0, 0))
        self.assertEqual(made.player.stopped, [made.turn])

    async def test_cancelled_turn_leaves_nothing_running(self):
        fish = TimedFish(fixed=0.2, speed=1)
        made, _ = talker(fish)
        talk = asyncio.ensure_future(made.speak(THREE_SHOPS, 0, made.cfg()))
        await asyncio.sleep(0.02)
        talk.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await talk
        await asyncio.sleep(0.01)
        self.assertEqual((fish.running, V.QUOTA.held, made.player.said), (0, 0, []))
        self.assertEqual(len(fish.cancelled), len(fish.tts_calls))

    async def test_standby_mode_in_the_middle_goes_silent(self):
        state = {"on": False}
        made, _ = talker(TimedFish(fixed=0.05, speed=1), standby=lambda: state["on"])
        talk = asyncio.ensure_future(made.speak(THREE_SHOPS * 2, 0, made.cfg()))
        while not made.player.said:
            await asyncio.sleep(0.005)
        state["on"] = True
        said = len(made.player.said)
        await asyncio.wait_for(talk, 4)
        self.assertEqual(len(made.player.said), said)

    async def test_one_failed_piece_does_not_stop_the_rest(self):
        made, _ = talker(TimedFish(fail={1}, speed=0))
        self.assertTrue(await made.speak(THREE_SHOPS, 0, made.cfg()))
        pieces = V.speech_chunks(THREE_SHOPS)
        self.assertEqual([text for _, text in made.player.said], pieces[:1] + pieces[2:])

    async def test_fish_down_stops_asking(self):
        fish = TimedFish(fail=range(99), speed=0)
        made, _ = talker(fish)
        self.assertFalse(await made.speak(THREE_SHOPS * 3, 0, made.cfg()))
        self.assertLessEqual(len(fish.tts_calls), V.SPEAK_AHEAD)
        self.assertEqual((made.player.said, V.QUOTA.held), ([], 0))
        fish = TimedFish(fail=range(1, 99), speed=0)
        made, _ = talker(fish)
        self.assertTrue(await made.speak(THREE_SHOPS * 3, 0, made.cfg()))
        self.assertLessEqual(len(fish.tts_calls), 1 + 2 + V.SPEAK_AHEAD)

    async def test_two_things_to_say_do_not_mix(self):
        made, _ = talker(TimedFish(speed=0))
        await asyncio.gather(made.speak(THREE_SHOPS, 0, made.cfg()), made.speak("電腦那邊做好了喔。", 0, made.cfg()))
        self.assertEqual("".join(text for _, text in made.player.said), THREE_SHOPS + "電腦那邊做好了喔。")

    async def test_one_reply_counts_as_one_voice(self):
        """每日語音「則」數：一則回覆不管切幾段都算一則；位元組（花費）照實記。"""
        fish = TimedFish(speed=0)
        made, _ = talker(fish, settings=cfg(voice_daily="50"))
        real = fish.tts

        async def tts(text, **kw):
            got = await real(text, **kw)
            line_fish.record(made.db, "tts", kw["model"], len(text.encode("utf-8")), "pet", DAY1)
            return got

        fish.tts = tts
        for _ in range(48):
            line_fish.record(made.db, "asr", "fish-asr", 1, "pet", DAY1)
        for _ in range(2):
            self.assertTrue(await made.speak(THREE_SHOPS, 0, made.cfg()))
        day = line_fish.today(made.db, DAY1)
        self.assertEqual(day["tts"], {"count": 2, "bytes": 2 * len(THREE_SHOPS.encode("utf-8"))})
        self.assertFalse(await made.speak(THREE_SHOPS, 0, made.cfg()))  # 第 51 則


class GapTests(unittest.TestCase):
    def test_player_goes_to_the_next_piece_quickly(self):
        """段和段之間：前一段播完到下一段開始播，不超過 45 毫秒（假的 MCI，不出聲）。
        取最小的那次：電腦忙的時候不會誤報，而每 0.1 秒才看一次的話怎樣都超過 50 毫秒。"""
        starts, length = [], 0.15

        def mci(command):
            if command.startswith("play"):
                starts.append(time.monotonic())
            if command.startswith("status"):
                return 0, "playing" if time.monotonic() - starts[-1] < length else "stopped"
            return 0, ""

        player = audio.Player(mci)
        for _ in range(3):
            handle, path = tempfile.mkstemp(prefix="xl-test-", suffix=".wav")
            os.close(handle)
            player.play(path, 0)
        for _ in range(300):
            if player.counts["played"] == 3:
                break
            time.sleep(0.01)
        player.close()
        player.thread.join(2)
        gaps = [later - earlier - length for earlier, later in zip(starts, starts[1:])]
        self.assertEqual(len(gaps), 2)
        self.assertLess(min(gaps), 0.045)

    def queued(self, count):
        """假的 MCI 播很久；回 (player, 播過幾段, 停的時間)。"""
        starts, halts = [], []

        def mci(command):
            if command.startswith("play"):
                starts.append(command)
            if command.startswith("stop"):
                halts.append(time.monotonic())
            return 0, "playing" if command.startswith("status") else ""

        player = audio.Player(mci)
        for _ in range(count):
            handle, path = tempfile.mkstemp(prefix="xl-test-", suffix=".wav")
            os.close(handle)
            player.play(path, 0)
        while not starts:
            time.sleep(0.002)
        return player, starts, halts

    def test_stop_drops_the_queued_pieces_fast(self):
        player, starts, halts = self.queued(4)
        begin = time.monotonic()
        player.stop(1)
        while player.counts["skipped"] < 3 and time.monotonic() - begin < 5:
            time.sleep(0.002)
        self.assertEqual((len(starts), player.counts["skipped"]), (1, 3))
        self.assertLess(halts[0] - begin, 0.5)
        player.close()
        player.thread.join(5)

    def test_closing_does_not_read_the_rest(self):
        player, starts, _ = self.queued(3)
        player.close()
        player.thread.join(5)
        self.assertFalse(player.thread.is_alive())
        self.assertEqual((len(starts), player.counts["skipped"]), (1, 2))


def click_block(rng):
    """100 毫秒：底噪 20、中間一下 15 毫秒的按鍵聲。"""
    samples = [int(rng.gauss(0, 20)) for _ in range(1600)]
    at = rng.randrange(0, 1360)
    for index in range(240):
        samples[at + index] += int(1500 * math.exp(-index / 120) * rng.choice((-1, 1)))
    return array.array("h", samples).tobytes()


def voice_block(index):
    return array.array("h", [int(500 * math.sin(2 * math.pi * 180 * (index * 1600 + n) / 16000))
                             for n in range(1600)]).tobytes()


if __name__ == "__main__":
    unittest.main()

"""送出節奏（防重送、等他講完、已讀／打字延遲、被打斷、只回一兩個字、引用、原生語音）。
全部用假資料，不連網。"""
import base64
import os
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import discord_routes  # noqa: E402
import reply_pacing as rp  # noqa: E402
import transport  # noqa: E402

PLAN = rp.Plan(*rp.PROFILES["natural"], max_wait=10.0, parts=6, read_max=6.0, cps=6.0, typing_pause=True)


class Defaults(unittest.TestCase):
    def test_defaults_align_with_online_settings(self):
        for name in ("quote_reply",):
            self.assertEqual(rp.SETTINGS[name][2], "on", name)
        for name in ("discord_rp_timing", "discord_rp_carry", "discord_rp_typing_clean", "discord_rp_voice"):
            self.assertEqual(discord_routes.SETTINGS[name][2], "開", name)

class Dedupe(unittest.TestCase):
    def setUp(self):
        transport.DISCORD_RECENT.clear()

    def test_same_text_from_a_second_send_is_skipped(self):
        payload = {"content": "這句話有超過十個字喔喔喔", "allowed_mentions": {"parse": []}}
        first = object()
        transport.note_sent("c", payload, "m1", now=100.0, batch=first)
        self.assertEqual(transport.recent_duplicate("c", payload, now=103.0, batch=object()), "m1")
        self.assertEqual(transport.recent_duplicate("c", payload, now=109.0, batch=object()), "")  # 超過 8 秒
        self.assertEqual(transport.recent_duplicate("other", payload, now=103.0, batch=object()), "")

    def test_bubbles_inside_one_send_are_not_deduped(self):
        payload = {"content": "一一一一一一一一一一一一"}
        batch = object()
        transport.note_sent("c", payload, "m1", now=100.0, batch=batch)
        self.assertEqual(transport.recent_duplicate("c", payload, now=100.5, batch=batch), "")

    def test_short_text_buttons_and_attachments_are_never_deduped(self):
        transport.note_sent("c", {"content": "好"}, "m1", now=100.0)
        self.assertEqual(transport.recent_duplicate("c", {"content": "好"}, now=100.1), "")
        rich = {"content": "這句話有超過十個字喔喔喔", "components": [{"type": 1}]}
        transport.note_sent("c", rich, "m2", now=100.0)
        self.assertEqual(transport.recent_duplicate("c", rich, now=100.1), "")


class Settle(unittest.TestCase):
    def test_words_do_not_change_the_wait(self):
        """他講完沒，這時候沒有人看過這句話，不從字猜：每句等一樣久。"""
        for text in ("等等還有", "然後我跟你說", "我今天遇到一個人", "因為他就一直講", "我先說結論", "你知道嗎",
                     "先這樣晚安", "你覺得呢？", "好喔", "但是我還是去了", "我今天去公司然後"):
            self.assertEqual(rp.settle_wait(PLAN, [text], [0.0]), PLAN.quiet, text)

    def test_his_own_rhythm_makes_it_longer(self):
        slow = rp.settle_wait(PLAN, ["然後", "我跟你說", "那個人"], [0.0, 4.0, 8.0])
        self.assertGreater(slow, rp.settle_wait(PLAN, ["然後", "我跟你說", "那個人"], [0.0, 0.5, 1.0]))
        self.assertLessEqual(slow, PLAN.same * rp.RHYTHM_CAP)

    def test_hot_chat_and_same_sender_use_their_profile(self):
        self.assertEqual(rp.settle_wait(PLAN, ["嗯嗯好喔我知道"], [100.0], previous_at=90.0), PLAN.active)
        self.assertEqual(rp.settle_wait(PLAN, ["嗯嗯好喔我知道"], [100.0], previous_at=10.0), PLAN.quiet)
        self.assertEqual(rp.settle_wait(PLAN, ["a", "我知道了啦好喔"], [0.0, 40.0]), PLAN.same)

    def test_deadline_caps_from_the_first_message_and_merges_full_bursts_now(self):
        times = [0.0, 4.0, 8.0, 9.5]
        self.assertLessEqual(rp.deadline(PLAN, ["然後"] * 4, times), PLAN.max_wait)
        full = ["一"] * PLAN.parts
        self.assertEqual(rp.deadline(PLAN, full, [float(i) for i in range(PLAN.parts)]), PLAN.parts - 1)

    def test_typing_extends_but_never_past_twice_max(self):
        end = rp.deadline(PLAN, ["我跟你說"], [0.0], typing_at=5.0)
        self.assertEqual(end, min(5.0 + rp.TYPING_IDLE, PLAN.max_wait * rp.TYPING_CAP_FACTOR))
        off = rp.Plan(*rp.PROFILES["natural"], max_wait=10.0, parts=6, read_max=6.0, cps=6.0, typing_pause=False)
        self.assertLess(rp.deadline(off, ["我跟你說"], [0.0], typing_at=5.0), 10.0 + 1e-9)


class Delays(unittest.TestCase):
    def test_read_delay_is_quick_when_hot_and_bounded_when_cold(self):
        rng = random.Random(1)
        self.assertLessEqual(rp.read_delay(PLAN, 5.0, rng), rp.READ_MIN)
        for _ in range(50):
            self.assertLessEqual(rp.read_delay(PLAN, None, rng), PLAN.read_max)
        zero = rp.Plan(*rp.PROFILES["natural"], max_wait=10.0, parts=6, read_max=0.0, cps=6.0)
        self.assertEqual(rp.read_delay(zero, None, rng), 0.0)

    def test_typing_time_is_bounded(self):
        rng = random.Random(2)
        self.assertEqual(rp.typing_time("", 6, rng), rp.TYPE_MIN)
        self.assertEqual(rp.typing_time("字" * 500, 6, rng), rp.TYPE_MAX)

    def test_model_time_is_subtracted(self):
        turn = rp.Turn(started_at=100.0, latest_at=99.0, read=0.5, cps=6.0)
        at = rp.first_at(turn, "好", random.Random(3))
        self.assertEqual(rp.floor_wait(at, now=at + 1), 0.0)       # 模型已經花超過了：不再等
        self.assertLessEqual(rp.floor_wait(at + 100, now=at), rp.FLOOR_CAP)
        self.assertEqual(rp.first_at(None, "好"), 0.0)


class Carry(unittest.TestCase):
    def test_carry_is_taken_once_and_expires(self):
        rp.carry_put("discord", "u", ["還有一件事", " "], now=100.0)
        self.assertEqual(rp.carry_take("discord", "u", now=101.0), ["還有一件事"])
        self.assertEqual(rp.carry_take("discord", "u", now=102.0), [])
        rp.carry_put("discord", "u", ["過期的"], now=0.0)
        self.assertEqual(rp.carry_take("discord", "u", now=rp.CARRY_TTL + 1), [])
        self.assertIn("還有一件事", rp.carry_note(["還有一件事"]))
        self.assertEqual(rp.carry_note([]), "")


class Quote(unittest.TestCase):
    def test_quote_probability_is_small_and_often_doubles(self):
        p = rp.quote_probability(False, 5, 3, 10, 2)
        self.assertGreater(p, 0.0)
        self.assertLess(p, 0.5)
        self.assertAlmostEqual(rp.quote_probability(False, 5, 3, 10, 2, level="often"), min(1.0, p * 2))
        self.assertEqual(rp.quote_probability(False, 5, 3, 10, 2, level="never"), 0.0)
        self.assertLess(rp.quote_probability(True, 1, 1, 10, 0), p)  # 她剛講完：更少引用

    def test_quote_off_by_switch(self):
        self.assertEqual(rp.SETTINGS["quote_reply"][2], "on")
        with mock.patch.object(rp, "setting", lambda db, s, n: "off" if n == "quote_reply" else rp.SETTINGS[n][2]):
            self.assertFalse(rp.should_quote(None, {"sender": "u"}))


class Voice(unittest.TestCase):
    def test_waveform_is_256_bytes_base64(self):
        self.assertEqual(len(base64.b64decode(transport._waveform([]))), transport.VOICE_WAVEFORM)
        wave = base64.b64decode(transport._waveform([32767, -32767] * 1000))
        self.assertEqual(len(wave), transport.VOICE_WAVEFORM)
        self.assertTrue(all(v == 255 for v in wave))

    def test_no_ffmpeg_means_fallback(self):
        import line_voice  # noqa: PLC0415
        with mock.patch.object(line_voice, "ffmpeg", lambda: None):
            self.assertIsNone(transport.ogg_voice("x.m4a"))


if __name__ == "__main__":
    os.environ.setdefault("LINE_SEMANTIC", "0")
    unittest.main()

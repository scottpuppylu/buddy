"""

對照：同一輪大腦原稿帶「[LATER 15]」（送出前會被拿掉），送出的是乾淨版。
- 臨時會話（舊會話不能用）：給她的原話紀錄是送出版。
- 舊會話（還能用）：會話裡她看到的是自己的原稿，程式另附「他實際收到的」事實（只有不一樣時才附）。
- 換掉的那筆保留 rid／at（退回時照時間把退回點之後的那段拿掉）。
全部在記憶體、假時鐘、假大腦；不起 DSH、不打模型。"""
from __future__ import annotations

import collections
import threading
import unittest

import xl_handoff
import xl_rotate
from tests.test_integ_i2_handoff import BASE, Base, SessionBrain

RAW = "好的我等一下弄 [LATER 15]"
SENT = "好的我等一下弄"


class DraftBrain(SessionBrain):
    """一般輪問到「幫我弄」就回帶 [LATER 15] 的原稿（送出前會被清掉）。"""

    def run(self, turn):
        out = super().run(turn)
        if turn["prompt"].endswith("幫我弄一下報表") and out.get("ok"):
            out = {**out, "text": RAW}
        return out


class SaidKeepsStamp(unittest.TestCase):
    def rot(self):
        r = xl_rotate.Rotation.__new__(xl_rotate.Rotation)
        r._lock = threading.RLock()  # noqa: SLF001
        r.history = collections.defaultdict(lambda: collections.deque(maxlen=40))
        r.work = collections.defaultdict(lambda: collections.deque(maxlen=8))
        r.edited = collections.defaultdict(lambda: collections.deque(maxlen=xl_rotate.EDITED_KEEP))
        return r

    def test_replaced_entry_keeps_rid_and_time(self):
        r = self.rot()
        r.history["main"].extend([xl_rotate.Said("user", "a", "r1", 10.0), xl_rotate.Said("assistant", RAW, "r1", 11.0)])
        self.assertTrue(r.delivered("main", RAW, SENT))
        last = list(r.history["main"])[-1]
        self.assertEqual(tuple(last), ("assistant", SENT))
        self.assertEqual((getattr(last, "rid", None), getattr(last, "at", None)), ("r1", 11.0))

    def test_rolled_back_reply_stays_out_after_replacement(self):
        r = self.rot()
        r.history["main"].extend([xl_rotate.Said("user", "早", "r1", 10.0), xl_rotate.Said("assistant", "早安", "r1", 11.0),
                                  xl_rotate.Said("user", "退回後才講的", "r2", 30.0),
                                  xl_rotate.Said("assistant", RAW, "r2", 31.0)])
        r.delivered("main", RAW, SENT)
        lines, refs = xl_handoff.transcript_lines(r.history["main"], until=20.0)
        self.assertEqual(lines, ["他：早", "你：早安"])  # 換過的那筆照時間被拿掉（以前變成沒有時間的 tuple，會漏進來）
        self.assertEqual(refs, ["req:r1"])

    def test_sent_versions_only_when_different(self):
        r = self.rot()
        r.history["main"].extend([xl_rotate.Said("user", "a", "r1", 1.0), xl_rotate.Said("assistant", "一樣", "r1", 2.0)])
        r.delivered("main", "一樣", "一樣")
        self.assertEqual(r.sent_versions("main"), [])
        r.history["main"].extend([xl_rotate.Said("user", "b", "r2", 3.0), xl_rotate.Said("assistant", RAW, "r2", 4.0)])
        r.delivered("main", RAW, SENT)
        r.history["main"].extend([xl_rotate.Said("user", "c", "r3", 5.0), xl_rotate.Said("assistant", "全被清掉", "r3", 6.0)])
        r.delivered("main", "全被清掉", "")
        got = r.sent_versions("main")
        self.assertEqual(len(got), 2)
        self.assertIn(SENT, got[0])
        self.assertNotIn("[LATER", got[0].split("他收到的是", 1)[1])
        self.assertIn("沒有送出去", got[1])


class HandoffCarriesSent(Base):
    def test_temp_session_transcript_has_sent_version(self):
        self.make(DraftBrain(abort_texts=("爆掉",)))
        self.say("我的機車是綠色的")
        self.say("幫我弄一下報表")
        history = list(self.host.rotation.transcript(BASE))
        self.assertEqual(tuple(history[-1]), ("assistant", SENT))
        self.say("這一則會爆掉")
        self.assertEqual(self.quiet(), [BASE])
        self.say("我回來了")
        h2 = self.note_calls("h2")
        self.assertEqual(len(h2), 1)
        transcript = h2[0]["prompt"].split(xl_handoff.TRANSCRIPT_HEAD, 1)[1]
        self.assertIn("你：" + SENT, transcript)
        self.assertNotIn("[LATER 15]", transcript)

    def test_old_session_note_prompt_states_what_he_got(self):
        self.make(DraftBrain())
        self.say("我的機車是綠色的")
        self.say("幫我弄一下報表")
        self.host.rotate(BASE)
        self.say("我回來了")
        h1 = self.note_calls("h1")
        self.assertEqual(len(h1), 1)
        prompt = h1[0]["prompt"]
        self.assertIn(xl_handoff.SENT_HEAD, prompt)
        self.assertIn(SENT, prompt.split(xl_handoff.SENT_HEAD, 1)[1])

    def test_old_session_prompt_unchanged_when_nothing_was_edited(self):
        self.make(DraftBrain())
        self.say("我的機車是綠色的")
        self.host.rotate(BASE)
        self.say("我回來了")
        self.assertEqual(self.note_calls("h1")[0]["prompt"], xl_handoff.old_prompt([]))

    def test_sent_versions_cleared_after_rotation(self):
        self.make(DraftBrain())
        self.say("幫我弄一下報表")
        self.host.rotate(BASE)
        self.say("我回來了")
        self.assertEqual(self.host.rotation.sent_versions(BASE), [])


if __name__ == "__main__":
    unittest.main()

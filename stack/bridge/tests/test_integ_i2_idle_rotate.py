"""設定「她自己醒來時用自己的一段對話」打開時：每次醒來一個新會話。
預設（和聊天同一段）在 test_onemind1b_same。

以前整天共用一個，她看著自己前幾次「這次先休息」一路照寫；長了還要換代、寫便條，被中斷那天就要救。現在：
- 下一次醒來就是新會話：讀不到上一次的回覆、前一次被中斷或被長輸入擋下也不影響、不用換代也不花錢寫便條；
- 今天做過什麼、說過什麼、想做什麼由醒來的事實帶（test_lifefix1_shelf.KnowsWhatSheDidTest）；
- 不拿聊天的大腦鎖；聊天的換代照舊；force_rotate（-r<change_id>）照舊（test_integ_i2_handoff.ForceRotate）。

暫存 :memory: DB、假時鐘、假大腦（每個會話各記自己的上下文、被中斷的會話之後一律回 410），不起 DSH、不打模型。
"""
from __future__ import annotations

import collections
import sqlite3
import threading
import time
import unittest

import line_feedback
import xl_host
import xl_idle
import xl_life
import xl_rotate
import xl_selfchange as SC
import xl_sqlite  # noqa: E402

OWNER = "U-idle-owner"
T0 = time.mktime((2026, 12, 12, 7, 0, 0, 0, 0, -1))
# 一次醒來看到的事實（約 1200 字，跟 xl_idle.FACT_BUDGET 同量級）
FACTS = "現在 {n} 點多，他在上班。" + "我的筆記裡有一篇還沒寫完的貓咪觀察。" * 60


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def tick(self, seconds=60):
        self.t += seconds
        return self.t


class IdleBrain:
    """假的 DSH idle 會話：每個 session_id 自己記得送過的 prompt。
    abort_at／long_at：第幾次醒來（1 起算）被中斷／被長輸入守門擋下，那個會話之後一律回 410 rotate。"""

    def __init__(self, *, abort_at=(), long_at=()):
        self.abort_at, self.long_at = set(abort_at), set(long_at)
        self.calls = []
        self.dead = set()
        self.memory = collections.defaultdict(list)
        self.lock_seen = []  # 每次呼叫時聊天的大腦鎖有沒有被拿著
        self.host = None

    def run(self, turn):
        self.calls.append(dict(turn))
        self.lock_seen.append(self.host._brain_lock.locked())
        sid, n = turn["session_id"], len(self.calls)
        if sid in self.dead:
            return {"ok": False, "rotate": True, "error": "session_aborted"}
        self.memory[sid].append(turn["prompt"])
        if n in self.abort_at or n in self.long_at:
            self.dead.add(sid)
            return {"ok": False, "aborted": True, "long_input": n in self.long_at, "error": "aborted", "usage": {}}
        return {"ok": True, "text": "（看了一下筆記）", "usage": {}}


class FreshEachWake(unittest.TestCase):
    def make(self, brain):
        self.clock = Clock()
        self.db = xl_sqlite.connect(":memory:")
        line_feedback.init(self.db)
        SC.init(self.db)
        self.brain = brain
        self.host = xl_host.Host(brain, db=self.db, owner_ids=[OWNER], settings={"ob_wake_own": "on"},
                                 clock=self.clock)
        brain.host = self.host
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")
        self.addCleanup(self.host.stop)
        self.addCleanup(self.db.close)
        self.n = 0

    def name(self, n):
        """第 n 次醒來（1 起算，每 15 分一次）的會話。"""
        return f"{xl_idle.SESSION}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(T0 + n * 15 * 60))}"

    def wake(self):
        self.clock.tick(15 * 60)
        self.n += 1
        return self.host.wake({"wake_id": f"w{self.n}", "kind": "wake", "facts": FACTS.format(n=self.n)})

    def test_thirty_wakes_are_thirty_sessions_without_old_replies(self):
        self.make(IdleBrain())
        results = [self.wake() for _ in range(30)]
        self.assertTrue(all(r["ok"] for r in results), [r["error"] for r in results if not r["ok"]])
        self.assertEqual([r["session"] for r in results], [self.name(n) for n in range(1, 31)])
        self.assertTrue(all(len(self.brain.memory[r["session"]]) == 1 for r in results))  # 每個會話只有這次的事實
        self.assertEqual(len(self.brain.calls), 30)  # 沒有多花的便條輪
        self.assertEqual({c["profile"] for c in self.brain.calls}, {xl_idle.PROFILE})
        self.assertEqual({c["author"] for c in self.brain.calls}, {"owner"})
        self.assertIn(FACTS.format(n=30), self.brain.calls[-1]["prompt"])
        self.assertNotIn("【延續】", self.brain.calls[-1]["prompt"])  # 聊天用的字不進來

    def test_wakes_leave_nothing_in_the_chat_rotation(self):  # bridge 開一整天，換代表和記憶體不會一次醒來多一份
        self.make(IdleBrain())
        self.host.rotation.history[xl_host.MAIN_SESSION].append(xl_rotate.Said("user", "聊天那邊的話"))
        for _ in range(5):
            self.wake()
        self.assertEqual(list(self.host.rotation.history), [xl_host.MAIN_SESSION])
        self.assertEqual(self.host.rotation.rotations(50), [])

    def test_aborted_or_too_long_then_next_wake_succeeds(self):
        self.make(IdleBrain(abort_at={1, 3}, long_at={5}))
        self.assertEqual([self.wake()["ok"] for _ in range(7)], [False, True, False, True, False, True, True])

    def test_brain_error_is_reported_not_raised(self):
        self.make(IdleBrain())
        self.brain.run = lambda turn: 1 / 0
        out = self.wake()
        self.assertEqual((out["ok"], out["error"]), (False, "ZeroDivisionError"))
        self.assertFalse(self.host._idle_lock.locked())

    def test_chat_can_answer_while_she_is_awake(self):  # 聊天不等閒時
        self.make(IdleBrain())
        gate, inside, real = threading.Event(), threading.Event(), self.brain.run

        def slow(turn):
            inside.set()
            gate.wait(5)
            return real(turn)
        self.brain.run = slow
        worker = threading.Thread(target=self.wake)
        worker.start()
        self.assertTrue(inside.wait(5))
        self.assertFalse(self.host._brain_lock.locked())
        self.assertTrue(self.host.wake({"wake_id": "x", "kind": "wake", "facts": "x"}).get("busy"))  # 同時只醒一次
        gate.set()
        worker.join(10)
        self.assertFalse(any(self.brain.lock_seen))

    def test_the_token_threshold_row_is_gone(self):  # 一次一個會話，永遠累積不到門檻：設定頁不留沒作用的格子
        self.assertNotIn("ob_idle_rotate_tokens", xl_host.SETTINGS)
        self.assertNotIn("ob_idle_rotate_tokens", xl_host.HINTS)

    def test_chat_rotates_on_how_full_it_is_not_on_words_sent(self):  # 反例：字數累積不算，讀進去的量才算
        self.make(IdleBrain())
        row = {"gen": 0, "turns": 3, "tokens": 10 ** 6, "prefix": self.host.rotation.prefix(), "aborted": 0,
               "last_input": 0, "last_at": self.clock(), "alive_at": self.clock(), "pending": ""}
        self.host.rotation._save(xl_host.MAIN_SESSION, row)
        self.assertIsNone(self.host.rotation.reason(xl_host.MAIN_SESSION))
        self.host.rotation._save(xl_host.MAIN_SESSION, dict(row, last_input=80001))
        self.assertEqual(self.host.rotation.reason(xl_host.MAIN_SESSION), "full")


if __name__ == "__main__":
    unittest.main()

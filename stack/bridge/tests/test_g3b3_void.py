"""使用者中途「算了」取消的那一輪——答案沒送出去，也不能留在歷史裡。
- 不進回完之後的事（交件匣沒有那一列：不寫 Open WebUI 歷史、不抽記憶、不記心情）；
- 從換代延續記憶的原話拿掉（換代後不會變成「妳答應過」）；
- DSH 會話裡還有那段（沒有刪單輪的 API）：下一輪先帶一句「上一則他沒看到」，只帶一次、6 小時內、可關。
全部用記憶體 sqlite、假大腦、假 id。"""
from __future__ import annotations

import sqlite3
import sys
import threading
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_after  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_rotate  # noqa: E402
import xl_turn  # noqa: E402
import xl_sqlite  # noqa: E402
from said import said  # noqa: E402

OWNER = "U_owner_fake_void"


def msg(mid, text, sender=OWNER):
    return {"channel": "discord", "chat": "room-v", "sender": sender, "message_id": mid, "text": text}


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class Brain:
    """第一輪會卡住等 gate（讓測試在中間說「算了」），之後照常回。"""

    def __init__(self):
        self.calls, self.gate, self.started = [], threading.Event(), threading.Event()

    def run(self, turn):
        self.calls.append(turn)
        if len(self.calls) == 1:
            self.started.set()
            self.gate.wait(5)
            return {"ok": True, "text": "我明天幫你查好週末的行程", "usage": {}, "model": "m"}
        return {"ok": True, "text": f"回：{len(self.calls)}", "usage": {}, "model": "m"}

    def cancel(self, rid):
        pass


class CancelledTurn(unittest.TestCase):
    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.clock = Clock()
        self.writer = xl_after.Writer(self.db, clock=self.clock)
        self.turn = xl_turn.TurnFlow(db=self.db, after_answer=self.writer, clock=self.clock,
                                     finish=lambda text, **kw: {"bubbles": [text], "text": text})
        self.brain = Brain()
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], turn=self.turn)
        self.host.busy_delay = 0.01
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def cancel_first_turn(self):
        self.host.receive(msg("v1", "幫我想一下週末去哪"))
        worker = threading.Thread(target=self.host.process_one)
        worker.start()
        self.assertTrue(self.brain.started.wait(5))
        self.host.receive(msg("v2", "算了，不用了"))
        self.brain.gate.set()
        worker.join(5)

    def sent(self):
        out = []
        while True:
            batch = self.host.take("discord")
            if not batch:
                return out
            for b in batch:
                out.append(b["text"])
                self.host.ack(b["key"], True)

    def test_cancelled_answer_never_reaches_history(self):
        self.cancel_first_turn()
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_after").fetchone()[0], 0)  # 交件匣沒有這輪
        said = [text for role, text in self.host.rotation.history[xl_host.MAIN_SESSION]]
        self.assertNotIn("我明天幫你查好週末的行程", said)  # 延續記憶沒有那段
        self.assertEqual(self.turn.stats["void_history"], 1)

    def test_next_turn_tells_her_once(self):
        self.cancel_first_turn()
        self.host.receive(msg("v3", "那晚餐吃什麼"))
        self.host.process_one()
        self.assertTrue(said(self.brain.calls[-1]["prompt"]).startswith(xl_turn.VOID_NOTE))
        self.assertIn("那晚餐吃什麼", self.brain.calls[-1]["prompt"])
        self.host.receive(msg("v4", "好喔"))
        self.host.process_one()
        self.assertNotIn(xl_turn.VOID_NOTE, self.brain.calls[-1]["prompt"])  # 只帶一次
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_after").fetchone()[0], 2)  # 之後的輪照常收尾

    def test_note_expires(self):
        self.cancel_first_turn()
        self.clock.t += xl_turn.VOID_KEEP + 1
        self.host.receive(msg("v3", "那晚餐吃什麼"))
        self.host.process_one()
        self.assertNotIn(xl_turn.VOID_NOTE, self.brain.calls[-1]["prompt"])

    def test_note_can_be_turned_off(self):
        xl_turn.set_option(self.db, OWNER, "xlt_void_note", "off")
        self.cancel_first_turn()
        self.host.receive(msg("v3", "那晚餐吃什麼"))
        self.host.process_one()
        self.assertNotIn(xl_turn.VOID_NOTE, self.brain.calls[-1]["prompt"])
        self.assertEqual(self.turn.stats["void_history"], 1)  # 延續記憶照樣拿掉


class BackstageNote(CancelledTurn):
    """她講到自己後台的東西，話照送，下一輪用一句事實告訴她，同一個只說一次。"""
    test_cancelled_answer_never_reaches_history = test_next_turn_tells_her_once = None
    test_note_expires = test_note_can_be_turned_off = None

    def talk(self, mid, his, hers):
        self.brain.run = lambda turn: (self.brain.calls.append(turn), {"ok": True, "text": hers, "usage": {}, "model": "m"})[1]
        self.host.receive(msg(mid, his))
        self.host.process_one()
        return self.brain.calls[-1]["prompt"]

    def test_sent_as_is_and_told_once_next_turn(self):
        self.talk("b1", "昨天在幹嘛", "我用 my_log 翻了一下，昨天在看貓。")
        self.assertEqual(self.sent(), ["我用 my_log 翻了一下，昨天在看貓。"])
        note = xl_turn.LEAK_NOTE.format(names="my_log")
        self.assertIn(note, self.talk("b2", "哪隻貓", "橘色那隻。"))
        self.assertNotIn(note, self.talk("b3", "喔喔", "我又看了 my_log。"))
        self.assertNotIn(note, self.talk("b4", "好", "嗯嗯"))  # 同一個不再提

    def test_normal_talk_gets_no_note(self):
        for n, hers in enumerate(("我可以用的工具只有一把鋸子，做到手痠", "工具清單：螺絲起子、膠帶", "你的程式裡 tool_use 那段要改")):
            self.talk(f"c{n}", "在幹嘛", hers)
        self.assertEqual(self.turn.stats["leaked"], 0)

    def test_he_asked_about_it(self):
        self.talk("d1", "my_log 是什麼", "my_log 就是翻我自己紀錄的。")
        self.assertEqual(self.turn.stats["leaked"], 0)


class RotationVoid(unittest.TestCase):
    def rotation(self):
        return xl_rotate.Rotation(clock=lambda: 1.0, cfg=lambda name: "36", prefix=lambda: "p")

    def test_removes_only_the_last_matching_answer(self):
        r = self.rotation()
        r.record("b", "我喜歡咖啡", {"ok": True, "text": "我會記得"})
        r.record("b", "明天呢", {"ok": True, "text": "我會記得"})
        self.assertTrue(r.void("b", "我會記得"))
        self.assertEqual(list(r.history["b"]), [("user", "我喜歡咖啡"), ("assistant", "我會記得"), ("user", "明天呢")])

    def test_does_not_reach_past_the_last_user_turn(self):
        r = self.rotation()
        r.record("b", "我喜歡咖啡", {"ok": True, "text": "我會記得"})
        r.record("b", "明天呢", {"ok": False})  # 最後一輪沒有答案
        self.assertFalse(r.void("b", "我會記得"))
        self.assertFalse(r.void("b", ""))
        self.assertFalse(r.void("none", "x"))
        self.assertEqual(len(r.history["b"]), 3)


if __name__ == "__main__":
    unittest.main()

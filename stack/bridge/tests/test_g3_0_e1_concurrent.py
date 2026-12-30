"""兩個入口（Discord、桌寵、LINE）同時講話時不會送錯人。

xl-host 不用 followup（把新訊息塞進還在跑的那一輪）：每則訊息一輪、一個 request_id，回給誰只看「回給表」
（那一輪是從哪個入口、哪個聊天室進來的），不看「最後一個講話的是誰」。
真的 DSH 引擎那一半（同一個 runtime 同時兩輪會被擋，不會偷偷合併）另外手動跑，
要 dsh-line 的 python 才能跑。
這裡全部用假大腦、記憶體 sqlite、假 id。"""
from __future__ import annotations

import random
import sys
import threading
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_host  # noqa: E402
from said import said  # noqa: E402
import xl_life  # noqa: E402
import xl_sqlite  # noqa: E402

OWNER = "U_owner_fake"
ENTRIES = {"discord": "dc-room-fake", "pet": "desk-fake", "line": "U_owner_line_fake"}


class GateBrain:
    """假大腦：第一輪卡在 gate 上，直到測試放行；回覆帶著它收到的那句話（才看得出有沒有送錯人）。"""

    def __init__(self, hold_first=True, jitter=0.0):
        self.gate = threading.Event()
        self.started = threading.Event()
        self.hold_first, self.jitter = hold_first, jitter
        self.calls, self.active, self.max_active = [], 0, 0
        self.lock = threading.Lock()

    def run(self, turn):
        with self.lock:
            self.calls.append(turn)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            first = len(self.calls) == 1
        try:
            self.started.set()
            if first and self.hold_first:
                self.gate.wait(10)
            if self.jitter:
                time.sleep(random.uniform(0, self.jitter))
            return {"ok": True, "text": f"回：{said(turn['prompt'])}\n\n（{turn['request_id']}）"}
        finally:
            with self.lock:
                self.active -= 1


class LastSpeakerHost(xl_host.Host):
    """反例（負對照）：像「直接 followup」那樣，回給『最後一個講話的入口』。這支的檢查要抓得到它。"""

    def enqueue_reply(self, request_id, bubbles):
        with self._cond:
            last = next(reversed(self.reply_to))
            self.reply_to[request_id] = dict(self.reply_to[last])
        return super().enqueue_reply(request_id, bubbles)


def drain(host, expect_groups, timeout=20):
    """假薄轉接層：一直拿、一直 ack ok，直到拿到 expect_groups 組都送完。"""
    got = []
    deadline = time.monotonic() + timeout
    done = set()
    while time.monotonic() < deadline and len(done) < expect_groups:
        for item in host.take(None, wait=1):
            got.append(item)
            host.ack(item["key"], True)
            if item["seq"] == item["total"] - 1:
                done.add(item["request_id"])
    return got


def misrouted(items):
    """每個泡泡一定要送回它那一輪進來的入口（request_id 是 xlh-<入口>-<訊息 id>，從這裡反查真正的入口）。"""
    wrong = []
    for item in items:
        origin = item["request_id"].split("-")[1]
        if (item["channel"], item["target"]) != (origin, ENTRIES[origin]):
            wrong.append((item["request_id"], item["channel"], item["target"]))
    return wrong


class E1Tests(unittest.TestCase):
    def make(self, cls=xl_host.Host, brain=None):
        db = xl_sqlite.connect(":memory:")  # 和平常一樣
        self.addCleanup(db.close)
        brain = brain or GateBrain()
        host = cls(brain, db=db, owner_ids=[OWNER, "U_owner_line_fake"])
        host.busy_delay = 0.01
        self.addCleanup(host.stop)
        xl_life.set_option(db, host.sender, "life_on", "off")  # 這裡比對原文
        return host, brain, db

    def test_second_entry_while_first_turn_runs_gets_its_own_turn_and_target(self):
        host, brain, db = self.make()
        host.start()
        host.receive({"channel": "discord", "chat": ENTRIES["discord"], "sender": OWNER, "message_id": "d1",
                      "text": "Discord 說的"})
        self.assertTrue(brain.started.wait(5))  # Discord 那一輪正在跑
        host.receive({"channel": "pet", "chat": ENTRIES["pet"], "sender": OWNER, "message_id": "p1",
                      "text": "桌寵說的"})
        time.sleep(0.2)
        self.assertEqual(len(brain.calls), 1)  # 桌寵那句沒有被塞進正在跑的那一輪
        brain.gate.set()
        items = drain(host, 2)
        self.assertEqual(len(brain.calls), 2)
        self.assertEqual([said(c["prompt"]) for c in brain.calls], ["Discord 說的", "桌寵說的"])
        self.assertEqual(brain.max_active, 1)  # 大腦一次只跑一輪
        self.assertEqual(misrouted(items), [])
        by_channel = {}
        for item in items:
            by_channel.setdefault(item["channel"], []).append(item["text"])
        self.assertIn("回：Discord 說的", by_channel["discord"])
        self.assertIn("回：桌寵說的", by_channel["pet"])
        self.assertNotIn("回：桌寵說的", by_channel["discord"])
        states = {row[0] for row in db.execute("SELECT state FROM ob_outbox")}
        self.assertEqual(states, {"sent"})

    def test_many_entries_at_once_never_misroute(self):
        brain = GateBrain(hold_first=False, jitter=0.01)
        host, brain, db = self.make(brain=brain)
        host.start()
        n = 0
        threads = []
        for round_no in range(6):
            for channel, chat in ENTRIES.items():
                n += 1
                body = {"channel": channel, "chat": chat, "sender": OWNER if channel != "line" else "U_owner_line_fake",
                        "message_id": f"{channel}{round_no}", "text": f"{channel} 第 {round_no} 句"}
                threads.append(threading.Thread(target=host.receive, args=(body,)))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        items = drain(host, n, timeout=60)
        self.assertEqual(len({i["request_id"] for i in items}), n)
        self.assertEqual(misrouted(items), [])
        for item in items:
            if item["text"].startswith("回："):
                self.assertTrue(item["text"].startswith(f"回：{item['channel']} "), item)
        self.assertEqual(brain.max_active, 1)

    def test_negative_control_last_speaker_routing_is_caught(self):
        """如果回給『最後一個講話的入口』（直接 followup 會這樣），上面那個檢查會抓到送錯人。"""
        host, brain, _db = self.make(cls=LastSpeakerHost)
        host.start()
        host.receive({"channel": "discord", "chat": ENTRIES["discord"], "sender": OWNER, "message_id": "d1",
                      "text": "Discord 說的"})
        self.assertTrue(brain.started.wait(5))
        host.receive({"channel": "pet", "chat": ENTRIES["pet"], "sender": OWNER, "message_id": "p1",
                      "text": "桌寵說的"})
        brain.gate.set()
        items = drain(host, 2)
        self.assertTrue(misrouted(items))  # Discord 的回覆跑到桌寵去了

    def test_other_people_never_share_owner_session(self):
        host, brain, _db = self.make(brain=GateBrain(hold_first=False))
        host.receive({"channel": "discord", "chat": "group-1", "sender": "U_friend", "message_id": "f1", "text": "朋友"})
        host.receive({"channel": "discord", "chat": ENTRIES["discord"], "sender": OWNER, "message_id": "o1", "text": "我"})
        host.process_one()
        host.process_one()
        sessions = {said(c["prompt"]): c["session_id"] for c in brain.calls}
        self.assertEqual(sessions["我"], xl_host.MAIN_SESSION)
        self.assertNotEqual(sessions["朋友"], xl_host.MAIN_SESSION)
        self.assertEqual({said(c["prompt"]): c["author"] for c in brain.calls}, {"朋友": "other", "我": "owner"})


if __name__ == "__main__":
    unittest.main()

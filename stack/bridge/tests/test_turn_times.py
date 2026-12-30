"""每則訊息一列分段時間（xl_times）。
全部假資料、假大腦，不連網、不花錢。"""
import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(HERE), str(HERE.parent)) if p not in sys.path]

import line_control_page  # noqa: E402
import reply_pacing  # noqa: E402
import xl_channel  # noqa: E402
import xl_giveway  # noqa: E402
import xl_host  # noqa: E402
import xl_times  # noqa: E402
from test_self_mem import OWNER, Base  # noqa: E402

SECRET = "他說的一句很特別的話"
REPLY = "她回的一句很特別的話"


class Brain:
    profile = "main"

    def __init__(self, clock):
        self.clock, self.results = clock, []

    def run(self, turn):
        start = self.clock()
        self.clock.now += 6.0
        got = {"ok": True, "text": REPLY, "usage": {}, "model": "fake", "first_at": start + 1.0, "word_at": start + 5.0}
        return {**got, **(self.results.pop(0) if self.results else {})}


class Ticking:
    def __init__(self):
        self.now = 1_766_000_000.0

    def __call__(self):
        return self.now


class Turn(Base):
    def setUp(self):
        super().setUp()
        self.clock = self.host.clock = self.host.rotation.clock = Ticking()
        self.host.brain = self.brain = Brain(self.clock)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "line_archive.sqlite3"
        self.sink = xl_host.ArchiveUsageSink(self.path)
        self.addCleanup(self.sink.close)
        self.host.times = xl_times.Times(self.sink.put)

    def body(self, mid="1", sender=OWNER, text=SECRET, **times):
        now = self.clock()
        return {"channel": "discord", "chat": "room-1", "sender": sender, "message_id": mid, "text": text,
                "times": {"received": now - 3.0, "last_in": now - 2.0, "gathered": now, "held": 3.0, "parts": 2, **times}}

    def deliver(self, paced=0.0):
        """薄轉接層：一泡一泡拿、各花半秒送到。"""
        while True:
            items = self.host.take("discord")
            if not items:
                return
            for item in items:
                self.clock.now += 0.5
                self.host.ack(item["key"], True, None, paced=paced)

    def rows(self):
        self.host.times.finish(self.host._time_going)
        try:
            cur = self.sink.db.execute("SELECT * FROM turn_times ORDER BY received")
        except sqlite3.OperationalError:
            return []
        names = [c[0] for c in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

    def turn(self, mid="1", **more):
        self.host.receive(self.body(mid, **more))
        self.host.process_one()
        self.deliver(0.25)


class OneRow(Turn):
    def test_one_row_with_every_step(self):
        self.turn()
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["rid"], row["channel"], row["kind"], row["parts"], row["held"]), ("xlh-discord-1", "discord", "", 2, 3.0))
        order = [row[c] for c in xl_times.STAMPS if c not in ("recall_from", "recall_to")]
        self.assertTrue(all(order), row)
        self.assertEqual(order, sorted(order))
        self.assertEqual(row["chars_in"], len(SECRET))
        self.assertEqual(row["chars_out"], len(REPLY))
        self.assertEqual(len(json.loads(row["said"])), 1)
        self.assertAlmostEqual(row["paced"], 0.25)
        self.assertIsNotNone(row["recall_held"])
        self.assertIn(row["early"], ("none", "used"))

    def test_steps_add_up_to_the_whole(self):
        self.turn()
        got = xl_times.spans(self.rows()[0])
        parts = sum(v for k, v in got.items() if k != "total")
        self.assertAlmostEqual(parts, got["total"], delta=0.1)
        self.assertAlmostEqual(got["wait"], 2.0)
        self.assertAlmostEqual(got["start"], 1.0)
        self.assertAlmostEqual(got["think"], 4.0)

    def test_nothing_he_or_she_said_is_kept(self):
        self.turn()
        self.rows()
        self.sink.flush()
        self.assertEqual(set(self.rows()[0]), set(xl_times.COLUMNS))
        raw = b"".join(p.read_bytes() for p in Path(self.folder.name).iterdir())
        for word in (SECRET, REPLY, OWNER):
            self.assertNotIn(word.encode(), raw)

    def test_written_once_and_only_when_all_bubbles_are_out(self):
        self.brain.results = [{"text": "第一段話。\n\n第二段話。\n\n第三段話。"}]
        self.host.receive(self.body())
        self.host.process_one()
        self.assertEqual(self.rows(), [])  # 還沒送
        self.deliver()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(self.rows()), 1)
        self.assertGreaterEqual(len(json.loads(self.rows()[0]["said"])), 1)

    def test_long_paste_joined_here_is_one_row(self):
        self.host.receive(self.body("1"))
        self.host.receive(self.body("2"))
        self.host.times.merged("xlh-discord-1", ["xlh-discord-2"])
        while self.host.process_one():
            pass
        self.deliver()
        self.assertEqual([(r["rid"], r["parts"]) for r in self.rows()], [("xlh-discord-1", 4)])

    def test_failed_turn_is_marked(self):
        self.brain.results = [{"ok": False, "text": "", "error": "x"}] * 3
        self.turn()
        self.assertEqual([r["kind"] for r in self.rows()], ["failed"])

    def test_cancelled_before_her_turn_leaves_nothing(self):
        self.host.receive(self.body())
        self.host.queue.clear()
        self.assertEqual(self.rows(), [])
        self.assertEqual(len(self.host.times.live), 0)


class NotKept(Turn):
    def test_standby_mode_leaves_no_row(self):
        with mock.patch.object(self.host, "_standby_on", return_value=True):
            self.turn()
        self.assertEqual(self.rows(), [])

    def test_someone_else_leaves_no_row(self):
        self.turn(sender="stranger")
        self.assertEqual(self.rows(), [])

    def test_no_recorder_still_replies(self):
        self.host.times = None
        self.turn()
        self.assertEqual(self.host.stats["sent"], 1)

    def test_only_numbers_come_in(self):
        event = self.host.normalize({**self.body(), "times": {"received": 1, "held": "x", "gathered": True, "text": SECRET, "parts": 2}})
        self.assertEqual(event["times"], {"received": 1.0, "parts": 2.0})


class Store(Turn):
    def test_ninety_days(self):
        old = self.clock()
        self.turn("1")
        self.rows()
        self.clock.now = old + 89 * 86400
        self.turn("2")
        self.assertEqual(len(self.rows()), 2)
        self.clock.now = old + 91 * 86400
        self.turn("3")
        self.assertEqual([r["rid"] for r in self.rows()], ["xlh-discord-2", "xlh-discord-3"])

    def test_locked_store_does_not_hold_the_reply(self):
        other = sqlite3.connect(self.path)
        other.execute("BEGIN EXCLUSIVE")
        self.turn()
        start = time.perf_counter()
        self.host.times.finish(self.host._time_going)
        self.assertLess(time.perf_counter() - start, 0.5)
        other.rollback()
        other.close()
        self.assertEqual(self.sink.flush(), 0)
        self.assertEqual(len(self.rows()), 1)

    def test_usage_rows_still_go_to_usage(self):
        self.sink.record_usage("m", {"input_tokens": 5, "output_tokens": 2}, purpose="ob-chat")
        self.turn()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.sink.db.execute("SELECT prompt, completion FROM usage").fetchall()[0], (5, 2))


class Page(Turn):
    def test_last_seven_days(self):
        first = self.clock()
        self.turn("old")
        self.rows()
        self.clock.now = first + 8 * 86400
        for n in range(10):
            self.clock.now += 100
            self.turn(str(n), last_in=self.clock() - (9 if n == 9 else 2))
        self.rows()
        got = xl_times.summary(self.sink.db, self.clock())
        self.assertEqual((got["n"], got["days"]), (10, 7))
        wait = got["stages"][0]
        self.assertEqual((wait["n"], wait["p50"], wait["p90"]), (10, 2.0, 9.0))
        self.assertIn("p90", got["stages"][-1])

    def test_nothing_yet(self):
        self.assertEqual(xl_times.summary(self.sink.db, 1.0)["n"], 0)
        self.assertEqual(xl_times.summary(None, 1.0)["n"], 0)

    def test_shown_on_the_turn_card(self):
        page = line_control_page.HTML if hasattr(line_control_page, "HTML") else Path(line_control_page.__file__).read_text(encoding="utf-8")
        self.assertIn("turnTimes(S.turntimes)", page)
        self.assertIn('"turntimes": xl_times.summary(', (HERE.parent / "line_web_panel.py").read_text(encoding="utf-8"))


class Engine(unittest.TestCase):
    """引擎那側：從每一塊的時間找第一塊、第一塊字。"""

    def test_first_and_word(self):
        with tempfile.TemporaryDirectory() as folder:
            live = xl_giveway.Turn(folder, "r", "s")
            chunk = lambda kind, at: {"type": "chunk", "time": at, "chunk": {"type": "block-start", "blockType": kind, "index": 0}}  # noqa: E731
            live.note_stream({"stream": [chunk("thinking", 1000), chunk("tool-call", 3000)]})
            self.assertEqual((live.first_at, live.word_at), (1.0, None))
            live.note_stream({"stream": [chunk("thinking", 5000), chunk("text", 7500)]})
            live.note_stream({"stream": [chunk("text", 9000)]})
            self.assertEqual((live.first_at, live.word_at), (1.0, 7.5))
            for junk in (None, {}, {"stream": None}, {"stream": [None, {"time": "x"}]}):
                live.note_stream(junk)


class Bridge(unittest.TestCase):
    """bridge 那側：刻意等的秒數跟著回報帶過去。"""

    def test_paced_goes_with_the_ack(self):
        sent = []

        async def call(method, path, *, body=None, params=None, timeout=10.0):
            sent.append(body)
            return {"results": [{}]}
        host = xl_channel.HttpHost(url="http://127.0.0.1:1", token_path="none")
        host._call = call
        host.paced("k1", 1.2345)
        asyncio.run(host.ack("k1", True))
        asyncio.run(host.ack("k2", True))
        self.assertEqual([b.get("paced") for b in sent], [1.234, None])

    def test_held_is_taken_once(self):
        reply_pacing.held("m1", 2.5)
        reply_pacing.held("m2", 0)
        self.assertEqual([reply_pacing.took(x) for x in ("m1", "m1", "m2", None)], [2.5, 0.0, 0.0, 0.0])


if __name__ == "__main__":
    unittest.main()

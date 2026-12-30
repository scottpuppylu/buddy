"""手機的舊對話和搜尋（app_past），對的是真的封存庫（LineContext）。"""
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app_inbox  # noqa: E402
import app_past  # noqa: E402
import line_heartbeat  # noqa: E402
import line_pet_history  # noqa: E402
import line_sqlite  # noqa: E402
import xl_after  # noqa: E402
import xl_channel  # noqa: E402
from line_context import LineContext  # noqa: E402

T0 = 1_797_000_000


class PastCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.context = LineContext(os.path.join(self.tmp.name, "line_archive.sqlite3"), embedder=False)
        self.db = line_sqlite.connect(os.path.join(self.tmp.name, "line.sqlite3"))
        self.addCleanup(self.context.db.close)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE jobs (channel TEXT, event_id TEXT, PRIMARY KEY(channel, event_id))")
        self.inbox = app_inbox.Inbox(self.db)
        self.past = app_past.Past(self.db, lambda: self.context.db, self.inbox)

    def turn(self, n, said, reply, channel="", event="", note=True):
        """一輪。channel 有給就是大腦寫的（編號從 request_id 算），沒給就是很早以前的。"""
        ids, mark = {"user": str(uuid.uuid4()), "answer": str(uuid.uuid4())}, "〔桌寵〕" if channel == "pet" else ""
        if channel:
            event = event or f"ev-{n}"
            rid = xl_channel.rid_of(event, channel)
            ids = xl_after.message_ids(rid)
            with self.db:
                self.db.execute("INSERT INTO jobs VALUES (?, ?)", (channel, event))
            if note:
                app_past.note(self.db, rid, channel)
        self.context.record_turn("main", ids["user"], mark + said, ids["answer"], reply, ts=T0 + n * 60)
        return ids

    def history(self, **want):
        return self.past.history({"limit": 50, "before": "", "after": "", "around": "", **want})

    def search(self, q, **want):
        return self.past.search({"limit": 20, "before": "", "q": q, **want})


class History(PastCase):
    def test_pages_go_back_to_the_first_one_and_forward_again(self):
        for n in range(30):
            self.turn(n, f"第{n}句", f"第{n}答")
        page, seen = self.history(limit=25), []
        self.assertFalse(page["more_newer"])
        while True:
            seen = [item["text"] for item in page["items"]] + seen
            if not page["more"]:
                break
            page = self.history(limit=25, before=page["next"])
        self.assertEqual(seen, [text for n in range(30) for text in (f"第{n}句", f"第{n}答")])
        forward = [item["text"] for item in page["items"]]
        while page["more_newer"]:
            page = self.history(limit=25, after=page["newer"])
            forward += [item["text"] for item in page["items"]]
        self.assertEqual(forward, seen)

    def test_a_message_saved_while_he_scrolls_does_not_shift_the_page(self):
        for n in range(10):
            self.turn(n, f"第{n}句", f"第{n}答")
        page = self.history(limit=10)
        self.turn(11, "剛剛才說的", "嗯")
        self.assertEqual(self.history(limit=10, before=page["next"])["items"][-1]["text"], "第4答")
        self.assertEqual(self.history(before="看不懂")["items"][-1]["text"], "嗯")

    def test_nothing_yet(self):
        self.assertEqual(self.history(), {"items": [], "next": "", "more": False, "newer": "", "more_newer": False})
        self.assertEqual(self.search("貓"), {"items": [], "next": "", "more": False})

    def test_where_it_was_said(self):
        self.turn(1, "很早", "很早以前")
        self.turn(2, "手機說的", "手機回的", "app", "0f8e-1")
        self.turn(3, "Discord 說的", "Discord 回的", "discord")
        self.turn(4, "桌寵說的", "桌寵回的", "pet")
        self.context.record_turn("main", str(uuid.uuid4()), "〔桌寵〕舊的桌寵", str(uuid.uuid4()), "舊的桌寵回", ts=T0 + 300)
        items = self.history()["items"]
        self.assertEqual([item["from"] for item in items], ["", "", "app", "app", "discord", "discord", "pet", "pet", "pet", "pet"])
        self.assertEqual([items[2]["key"], items[2]["request_id"], items[3]["request_id"]], ["self:0f8e-1", "0f8e-1", "0f8e-1"])
        self.assertNotIn("〔桌寵〕", str(items))
        self.assertEqual({name: items[3][name] for name in ("seq", "role", "kind", "room", "past", "at")},
                         {"seq": None, "role": "her", "kind": "reply", "room": "chat", "past": True, "at": T0 + 121})

    def test_a_suggestion_he_tapped_has_the_key_the_phone_knows(self):
        self.turn(1, "再說一點", "好", "app", "tap:abc")
        items = self.history()["items"]
        self.assertEqual((items[0]["key"], items[1]["request_id"]), ("self:abc", "tap:abc"))
        self.assertEqual(len(self.history(around="self:abc")["items"]), 2)

    def test_old_turns_get_their_place_back_from_the_ids_still_kept(self):
        self.turn(1, "以前在 Discord", "嗯", "discord", note=False)
        xl_after.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO xl_after (rid, channel, chat, sender, at) VALUES (?, 'discord', '', '', 0)",
                            (xl_channel.rid_of("ev-1", "discord"),))
        self.assertEqual([item["from"] for item in self.history()["items"]], ["discord", "discord"])

    def test_her_own_messages_show_without_the_note_to_herself(self):
        self.context.record_turn("main", str(uuid.uuid4()), line_heartbeat.MARKER, str(uuid.uuid4()), "我剛看到一隻貓", ts=T0)
        self.context.record_turn("main", str(uuid.uuid4()), line_pet_history.MARK + line_pet_history.SAID,
                                 str(uuid.uuid4()), "泡泡裡的話", ts=T0 + 60)
        items = self.history()["items"]
        self.assertEqual([(item["role"], item["kind"], item["from"], item["text"]) for item in items],
                         [("her", "proactive", "", "我剛看到一隻貓"), ("her", "proactive", "pet", "泡泡裡的話")])

    def test_the_same_one_the_phone_already_has_keeps_its_key(self):
        self.inbox.put("proactive:9:0", "我剛看到一隻貓", kind="proactive", at=T0 + 3)
        self.context.record_turn("main", str(uuid.uuid4()), line_heartbeat.MARKER, str(uuid.uuid4()),
                                 "我剛看到一隻貓\n\n很胖", ts=T0)
        self.assertEqual(self.history()["items"][0]["key"], "proactive:9:0")

    def test_jump_to_one_message(self):
        for n in range(40):
            self.turn(n, f"第{n}句", f"第{n}答", "app" if n == 20 else "", "phone-20" if n == 20 else "")
        self.inbox.put("b:1", "第20答", request_id="phone-20", at=T0 + 1200)
        self.inbox.put("cmd:x", "指令的答案", at=T0 + 1230)
        for key in ("self:phone-20", "b:1", "cmd:x", self.search("第20答")["items"][0]["key"]):
            page = self.history(around=key, limit=10)
            self.assertIn("第20答", [item["text"] for item in page["items"]], key)
            self.assertEqual((len(page["items"]), page["more"], page["more_newer"]), (10, True, True), key)
        self.assertEqual(self.history(around="past:沒有這則")["why"], "not_found")


class Search(PastCase):
    def test_newest_first_with_the_lines_around_it(self):
        self.turn(1, "那隻貓後來呢", "還在路口")
        self.turn(2, "貓又胖了", "真的", "discord")
        self.turn(3, "晚餐", "拉麵")
        found = self.search("貓")
        self.assertEqual([item["text"] for item in found["items"]], ["貓又胖了", "那隻貓後來呢"])
        self.assertEqual((found["items"][0]["from"], found["items"][0]["context"]),
                         ("discord", {"before": [{"role": "her", "text": "還在路口"}], "after": [{"role": "her", "text": "真的"}]}))

    def test_every_hit_once_across_pages(self):
        for n in range(130):
            self.turn(n, f"貓咪第{n}次", "嗯")
        seen, before = [], ""
        while True:
            page = self.search("貓咪", limit=20, before=before)
            seen += [item["text"] for item in page["items"]]
            if not page["more"]:
                break
            before = page["next"]
        self.assertEqual(seen, [f"貓咪第{n}次" for n in reversed(range(130))])

    def test_marks_and_his_symbols(self):
        self.turn(1, "%_' OR 1=1 --", "嗯")
        self.context.record_turn("main", str(uuid.uuid4()), line_heartbeat.MARKER, str(uuid.uuid4()), "早安", ts=T0 + 90)
        self.assertEqual(self.search("%%%")["items"], [])
        self.assertEqual(self.search("系統")["items"], [])


if __name__ == "__main__":
    unittest.main()

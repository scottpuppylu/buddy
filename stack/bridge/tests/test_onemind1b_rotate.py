"""換新對話要像人、讀到大檔後下一句不能失敗、一小時快取和讀檔上限真的進引擎設定。
假時鐘、假大腦（每個會話各記自己的上下文），走正式的 xl_host.Host；不起 DSH、不打模型。"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
os.environ.setdefault("DSH_LINE_AUDIT_DIR", tempfile.mkdtemp(prefix="dsh-audit-"))
for folder in (BRIDGE, BRIDGE / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import dsh_service  # noqa: E402
import line_feedback  # noqa: E402
import ob_options  # noqa: E402
import xl_handoff  # noqa: E402
import xl_host  # noqa: E402
import xl_rotate  # noqa: E402
import xl_selfchange as SC  # noqa: E402
import xl_shared  # noqa: E402
from said import said  # noqa: E402
from tests.test_integ_i2_handoff import BASE, FACTS, OWNER, Base, SessionBrain  # noqa: E402

GUARD_AT = 90000  # dsh_service.OB_LONG_GUARD：單次輸入超過這裡就停


class SizedBrain(SessionBrain):
    """照正式服務的樣子記每個會話讀進去多少：讀大檔那輪一次多 6 萬；下一輪第一步超過 9 萬就被擋。"""

    def __init__(self, start=20000, big=62000, each=700, **kw):
        super().__init__(**kw)
        self.start, self.big, self.each, self.size = start, big, each, {}

    def run(self, turn):
        sid = turn["session_id"]
        size = self.size.get(sid, self.start) + self.each
        if size > GUARD_AT:
            self.calls.append(dict(turn))
            return {"ok": False, "aborted": True, "long_input": True, "error": f"單次輸入超過 {GUARD_AT} tokens", "usage": {}}
        out = super().run(turn)
        if "讀一下" in turn["prompt"]:
            size += self.big
            out = {**out, "tools_called": ["read"], "trace": [{"tool": "read", "brief": "big.txt", "ok": True}]}
        self.size[sid] = size
        return {**out, "context_peak": size}


class ReadBigFile(Base):
    """正式聊天路徑重現。"""

    def test_next_line_after_a_big_file_is_answered_not_refused(self):
        self.make(SizedBrain())
        for i in range(12):
            self.say(f"閒聊{i}")
        self.say("幫我讀一下 big.txt")
        self.say("那我剛剛叫你讀什麼")
        self.assertEqual([c for c in self.main_calls() if c.get("rotated")][-1]["rotated"], "full")
        self.assertEqual(self.host.stats["long_resend"], 0)  # 不是被擋下來才補救
        last = self.main_calls()[-1]
        self.assertIn("他：幫我讀一下 big.txt", last["prompt"])  # 剛剛聊的整段帶著
        self.assertIn("他：閒聊0", last["prompt"])
        self.assertEqual(self.note_calls("h1") + self.note_calls("h2"), [])  # 不讓他多等

    def test_without_the_new_rule_the_same_talk_is_refused(self):  # 對照：同一段話，門檻拿掉就是舊的毛病
        self.settings = {"ob_rotate_hard": "100000000", "ob_long_resend": "off"}
        self.make(SizedBrain())
        for i in range(12):
            self.say(f"閒聊{i}")
        self.say("幫我讀一下 big.txt")
        self.say("那我剛剛叫你讀什麼")
        self.assertGreater(self.brain.size[BASE] + self.brain.each, GUARD_AT)
        self.assertNotIn("那我剛剛叫你讀什麼", self.brain.replies[-1][1])  # 這句沒有得到回覆


class WaitsForQuiet(Base):
    def long_talk(self, n=70):
        self.make(SizedBrain())
        for i in range(n):  # 每句間隔一分鐘，一直聊到超過 6 萬
            self.say(f"第{i}句")
            self.host.prepare_rotation()

    def test_never_in_the_middle_of_a_talk_then_ready_before_he_is_back(self):
        self.long_talk()
        self.assertGreater(self.host.rotation.last_input(BASE), 60000)
        self.assertEqual({c["session_id"] for c in self.main_calls()}, {BASE})
        self.assertEqual(self.quiet(20), [])
        self.assertEqual(self.quiet(12), [BASE])
        self.assertEqual(self.quiet(30), [])  # 備好一次就好，不會每幾秒再請她寫
        before = len(self.brain.calls)
        self.say("我回來了")
        self.assertEqual(len(self.brain.calls), before + 1)  # 他回來那句只等一次大腦
        first = self.main_calls()[-1]
        self.assertEqual((first["rotated"], first["session_id"]), ("input", xl_rotate.label(BASE, 1)))
        text = first["prompt"]
        self.assertLess(text.index(xl_rotate.NOTE_HEAD), text.index(xl_rotate.SAID_HEAD))
        self.assertIn("他：第69句", text)
        self.assertIn("我：嗯嗯", text)
        self.assertGreaterEqual(len(re.findall(r"^他：第\d+句$", text, re.M)), 12)
        self.assertTrue(text.endswith("我回來了"))

    def test_short_talk_is_left_alone_however_long_he_is_away(self):
        self.make(SizedBrain())
        for text in FACTS:
            self.say(text)
        for _ in range(5):
            self.assertEqual(self.quiet(600), [])
        self.say("早安")
        self.assertIsNone(self.main_calls()[-1].get("rotated"))

    def test_bedtime(self):
        self.make(SizedBrain())
        for text in FACTS:
            self.say(text)
        with mock.patch.object(self.host, "_asleep", return_value=True):
            self.assertEqual(self.quiet(2), [])
            self.assertEqual(self.quiet(4), [BASE])
        self.say("早安")
        self.assertEqual(self.main_calls()[-1]["rotated"], "daily")

    def test_not_while_someone_is_waiting_or_she_is_busy(self):
        self.long_talk()
        self.clock.tick(3600)
        with mock.patch.object(self.host, "queue", [{"text": "他剛傳的"}]):
            self.assertEqual(self.host.prepare_rotation(), [])
        with mock.patch.object(self.host, "waking_since", 1.0):
            self.assertEqual(self.host.prepare_rotation(), [])
        with mock.patch.object(self.host, "_standby_on", return_value=True):
            self.assertEqual(self.host.prepare_rotation(), [])
        self.assertEqual(self.note_calls("h1"), [])
        self.assertEqual(self.host.prepare_rotation(), [BASE])

    def test_he_speaks_while_she_is_writing(self):
        """他那句等便條寫完就好，不會再叫她寫第二張；那張用得上。"""
        self.long_talk()
        self.clock.tick(3600)
        started, go = threading.Event(), threading.Event()
        real = self.brain.run

        def slow(turn):
            if turn["request_id"].endswith("-h1"):
                started.set()
                go.wait(5)
            return real(turn)
        self.brain.run = slow
        worker = threading.Thread(target=self.host.prepare_rotation)
        worker.start()
        self.assertTrue(started.wait(5))
        threading.Timer(0.1, go.set).start()
        self.say("我回來了")
        worker.join(5)
        self.assertEqual(len(self.note_calls("h1")), 1)
        self.assertEqual(self.main_calls()[-1].get("rotated"), "input")

    def test_note_failing_still_changes_over_with_the_real_words(self):
        self.make(SizedBrain(fail=("h1", "h2")))
        for i in range(60):
            self.say(f"第{i}句")
        self.assertEqual(self.quiet(), [BASE])
        self.say("我回來了")
        text = self.main_calls()[-1]["prompt"]
        self.assertNotIn(xl_rotate.NOTE_HEAD, text)
        self.assertIn("他：第59句", text)

    def test_next_generation_still_works(self):  # 換過一次之後照樣會再換，原話接得上換之前那段
        self.long_talk()
        self.quiet()
        self.say("我回來了")
        for i in range(70, 130):
            self.say(f"第{i}句")
        self.assertEqual(self.quiet(), [BASE])
        self.say("又回來了")
        self.assertEqual(self.main_calls()[-1]["session_id"], xl_rotate.label(BASE, 2))
        self.assertIn("他：第129句", self.main_calls()[-1]["prompt"])


class WhatIsCarried(Base):
    def carried(self, minutes=31, asleep=True):
        self.clock.tick(minutes * 60)
        with mock.patch.object(self.host, "_asleep", return_value=asleep):
            self.host.prepare_rotation()
        self.say("我回來了")
        return self.main_calls()[-1]["prompt"]

    def test_reply_he_disliked_is_not_quoted(self):
        self.make(SessionBrain())
        for text in FACTS:
            self.say(text)
        fid = line_feedback.record(self.db, OWNER, "x", "嗯嗯", "m")
        with self.db:
            self.db.execute("UPDATE feedback SET rating=-1, at=? WHERE id=?", (self.clock(), fid))
        text = self.carried()
        self.assertIn("（這則他按了 👎）", text)
        self.assertNotIn("我：嗯嗯", text)
        self.assertIn(f"他：{FACTS[0]}", text)

    def test_words_before_new_never_come_back(self):
        self.make(SessionBrain())
        self.say("這是上一個話題")
        self.host.rotate(BASE)
        self.say("聊點別的")
        text = self.carried()
        self.assertIn("他：聊點別的", text)
        self.assertNotIn("這是上一個話題", text.split(xl_rotate.SAID_HEAD)[1])

    def test_after_new_she_is_told_there_was_a_talk_and_where(self):  # 只說有這一段、在哪裡，不抄原話
        self.make(SessionBrain())
        self.say("這是上一個話題")
        self.host.rotate(BASE)
        self.say("聊點別的")
        text = self.main_calls()[-1]["prompt"]
        self.assertIn("你們來回 1 句，原話沒有抄在這裡，my_log 的 chat 看得到。", text)
        self.assertNotIn("這是上一個話題", text)
        self.say("再聊一句")
        self.assertNotIn("原話沒有抄在這裡", self.main_calls()[-1]["prompt"])  # 只說一次
        self.host.rotate(BASE)
        with mock.patch.object(self.host, "_standby_on", return_value=True):
            self.assertEqual(self.host._not_copied({"author": "owner", "request_id": "r"}, BASE, "manual"), ())
        self.say("第三段")
        self.assertIn("來回 2 句", self.main_calls()[-1]["prompt"])  # 上一次 /new 之前的不算

    def test_rolled_back_part_never_comes_back(self):
        self.make(SessionBrain())
        self.say(FACTS[0])
        cut = self.clock.tick()
        self.say("退回的那段才講的")
        SC.set_flag(self.db, "force_rotate", json.dumps({"sessions": ["chat"], "change_id": 7, "to": cut}), self.clock())
        self.say("我回來了")
        self.assertNotIn("退回的那段才講的", self.main_calls()[-1]["prompt"])
        self.assertIn(f"他：{FACTS[0]}", self.main_calls()[-1]["prompt"])
        text = self.carried()  # 下一次換代也不會撿回來
        self.assertNotIn("退回的那段才講的", text)

    def test_standby_mode_carries_nothing(self):
        self.make(SessionBrain())
        for text in FACTS:
            self.say(text)
        with mock.patch.object(self.host, "_standby_on", return_value=True):
            self.assertEqual(self.host._talk_copy({"author": "owner", "request_id": "r"}, BASE, "input", None), ("", set()))

    def test_what_she_put_in_the_diary_comes_along(self):  # 聊天裡寫的日記
        self.make(SessionBrain())
        for text in FACTS:
            self.say(text)
        with mock.patch.object(xl_handoff, "wrote_elsewhere", return_value="他最近一直熬夜，有點擔心"):
            text = self.carried()
        self.assertIn("他最近一直熬夜，有點擔心", text.split(xl_rotate.NOTE_END)[0])
        self.assertEqual(self.host.stats["handoff_diary"], 1)


class DiaryDuringTheNote(unittest.TestCase):
    """只收「請她寫」那一輪在聊天裡寫的日記，新寫的部分；別的時間、醒來時寫的不算。"""

    def test_only_what_she_wrote_in_that_turn(self):
        import sqlite3  # noqa: PLC0415
        import xl_diary  # noqa: PLC0415
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        SC.init(db)
        xl_diary.init(db)
        insert = "INSERT INTO xl_diary (day, text, at, actor, session, trigger_refs) VALUES (?, ?, ?, ?, ?, '[]')"
        cols = {r[1] for r in db.execute("PRAGMA table_info(xl_diary)")}
        if "trigger_refs" not in cols:
            insert = "INSERT INTO xl_diary (day, text, at, actor, session) VALUES (?, ?, ?, ?, ?)"
        for row in (("2026-12-22", "早上寫的。", 100.0, "her", "idle"),
                    ("2026-12-22", "早上寫的。\n他說晚點要簡報，等他說結果。", 205.0, "her", "chat"),
                    ("2026-12-22", "半夜醒來寫的", 206.0, "her", "idle"),
                    ("2026-12-22", "後來又寫", 400.0, "her", "chat")):
            db.execute(insert, row)
        self.assertEqual(xl_handoff.wrote_elsewhere(db, 200, 210), "他說晚點要簡報，等他說結果。")
        self.assertEqual(xl_handoff.wrote_elsewhere(db, 500, 510), "")


class Wording(unittest.TestCase):
    def test_question_is_open_and_does_not_mention_a_new_talk(self):
        for prompt in (xl_handoff.old_prompt(), xl_handoff.temp_prompt(["他：早"])):
            self.assertIn("心裡", prompt)
            for word in ("接手", "換", "新的對話", "格式", "條列", "不超過", "字以內", "必須", "日記"):
                self.assertNotIn(word, prompt)


class RecentWords(unittest.TestCase):
    """帶多少：最後一整段一定帶，不到最少輪數就往前多帶；再長有上限，最後一輪不截。"""

    T = 1_790_000_000.0

    def rows(self, *talks):
        out = []
        for start, count, tag in talks:
            for i in range(count):
                out += [xl_shared.Row(f"{tag}{i}", self.T + start + i * 60, f"{tag}{i}", "user"),
                        xl_shared.Row(f"{tag}{i}", self.T + start + i * 60 + 5, "好", "assistant")]
        return out

    def turns(self, rows, **kw):
        text, _used = xl_shared.recent(rows, rounds=kw.pop("rounds", 12), **kw)
        return re.findall(r"^他：(\w+)$", text, re.M)

    def test_whole_last_talk_even_if_longer_than_the_minimum(self):
        got = self.turns(self.rows((0, 5, "a"), (20000, 30, "b")))
        self.assertEqual(got, [f"b{i}" for i in range(30)])

    def test_short_last_talk_reaches_back(self):
        got = self.turns(self.rows((0, 20, "a"), (20000, 3, "b")))
        self.assertEqual(got[-3:], ["b0", "b1", "b2"])
        self.assertGreaterEqual(len(got), 12)

    def test_last_turn_is_never_cut(self):
        rows = self.rows((0, 3, "a")) + [xl_shared.Row("z", self.T + 9000, "長" * 30000, "user")]
        text, _ = xl_shared.recent(rows, rounds=12)
        self.assertIn("長" * 30000, text)

    def test_times_are_the_way_people_say_them(self):
        text, _ = xl_shared.recent(self.rows((0, 2, "a")), rounds=12)
        self.assertNotRegex(text, r"\d\d?:\d\d")


class EngineSettings(unittest.TestCase):
    """設定頁的快取和讀檔上限真的寫進引擎設定；只有聊天那段留一小時。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="onemind1b-")
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "options.json"
        self.root = Path(tmp.name)
        patch = mock.patch.object(dsh_service, "OB_OPTIONS_FILE", self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def choose(self, **values):
        self.file.write_text(json.dumps(values), encoding="utf-8")

    def spec(self, **kw):
        from dataclasses import replace  # noqa: PLC0415
        return replace(dsh_service.ProfileSpec(name="main"), **kw)

    def rows(self, spec):
        return {row["id"]: row for row in (json.loads(line[2:]) for line in
                dsh_service.build_ob_patch(spec, self.root).splitlines() if line.startswith("- {")) if "id" in row}

    def test_defaults(self):
        self.assertEqual((ob_options.SETTINGS["ob_cache_ttl"][2], ob_options.SETTINGS["ob_read_kb"][2]), ("1h", "24"))
        self.assertEqual(dsh_service.ob_option("ob_cache_ttl"), "1h")
        self.choose(ob_cache_ttl="forever")
        self.assertEqual(dsh_service.ob_option("ob_cache_ttl"), "1h")

    def test_only_the_chat_talking_to_claude_keeps_an_hour(self):
        claude = dict(api="anthropic-messages")
        keep = lambda **kw: (dsh_service.keep_an_hour(self.spec(**kw)).provider_extra or {}).get("cacheRetention")  # noqa: E731
        self.assertEqual(keep(**claude), "long")
        for other in ("idle", "backup", "limited", "second"):
            self.assertIsNone(keep(name=other, **claude), other)
        self.assertIsNone(keep(api="openai-completions"))
        self.choose(ob_cache_ttl="5m")
        self.assertIsNone(keep(**claude))

    def test_it_reaches_the_engine_and_the_bill(self):
        spec = dsh_service.keep_an_hour(self.spec(api="anthropic-messages"))
        self.assertIn('"cacheRetention": "long"', dsh_service.build_ob_patch(spec, self.root))
        self.assertTrue(dsh_service.hour_cache(spec))

    def test_read_limit(self):
        self.assertEqual(self.rows(self.spec())["tool-fs"]["config"], {"applyPatch": False, "readMaxBytes": 24 * 1024})
        self.choose(ob_read_kb="50")
        self.assertEqual(self.rows(self.spec())["tool-fs"]["config"]["readMaxBytes"], 50 * 1024)


if __name__ == "__main__":
    unittest.main()

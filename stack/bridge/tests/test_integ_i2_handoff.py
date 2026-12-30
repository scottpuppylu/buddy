"""換代便條她自己寫（xl_handoff），取代 xl_rotate 用句型撿的 12 句；退回後 force_rotate
聊天、閒時兩條會話都真的讀、各自記 force_rotate_done:<session>、同一個 change_id 只換一次。

全部在記憶體／系統暫存區、假時鐘、假大腦（每個會話各記自己的上下文，像 DSH 會話）；不起 DSH、不打模型。"""
from __future__ import annotations

import collections
import json
import re
import sqlite3
import time
import unittest

import line_feedback
import xl_handoff
import xl_host
import xl_life
import xl_rotate
import xl_selfchange as SC
import xl_selfrestore
import xl_sqlite
from said import said

OWNER = "U-i2-owner"
BASE = xl_host.MAIN_SESSION
T0 = time.mktime((2026, 12, 12, 14, 0, 0, 0, 0, -1))
# 他講過的事（假的）；FACT_KEYS：問題關鍵字 → 那句話
FACTS = ("我的機車是綠色的", "我家烏龜叫豆花")
ROLLED_FACT = "我決定以後叫你阿呆"  # 退回的那一段才講的（退回後的便條不准出現）
QUESTIONS = {"機車": "我的機車是什麼顏色？", "烏龜": "我家烏龜叫什麼？"}


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def tick(self, seconds=60):
        self.t += seconds
        return self.t


class SessionBrain:
    """假的 DSH：每個 session_id 自己記得送進去過的 prompt（像真的會話），換了會話就什麼都不記得。
    -h1（舊會話寫便條）：從這個會話記得的東西裡挑他講過的事寫成便條；-h2（臨時會話）：從 prompt 裡的原話紀錄挑。
    一般輪：問到某件事，會話裡（含【延續】）有那句就答出來，沒有就說忘了。"""

    def __init__(self, *, fail=(), abort_texts=()):
        self.fail = set(fail)  # {"h1", "h2"}：那種便條輪回失敗
        self.abort_texts = tuple(abort_texts)
        self.calls = []
        self.memory = collections.defaultdict(list)
        self.replies = []

    def _known(self, texts):
        return [fact for fact in FACTS + (ROLLED_FACT,) if any(fact in text for text in texts)]

    def run(self, turn):
        self.calls.append(dict(turn))
        sid, prompt, rid = turn["session_id"], turn["prompt"], turn["request_id"]
        tag = rid.rsplit("-", 1)[-1]
        if tag in ("h1", "h2"):
            if tag in self.fail:
                return {"ok": False, "error": "boom", "usage": {}}
            seen = self.memory[sid] + [prompt] if tag == "h1" else [prompt]
            if tag == "h2":  # 臨時會話：只從原話紀錄挑，便條本身的說明、👎 那段不算他講的
                seen = [prompt.split(xl_handoff.TRANSCRIPT_HEAD, 1)[-1].split(xl_handoff.STATE_HEAD, 1)[0]
                        .split(xl_handoff.DISLIKE_HEAD, 1)[0]]
            self.memory[sid].append(prompt)
            known = self._known(seen)
            text = "給接手的我：" + ("；".join(known) if known else "沒什麼要交代的，就照平常聊。")
            return {"ok": True, "text": text, "usage": {}}
        self.memory[sid].append(prompt)
        if any(word in prompt for word in self.abort_texts):
            return {"ok": False, "aborted": True, "error": "aborted", "usage": {}}
        reply = "嗯嗯"
        for key, question in QUESTIONS.items():
            if prompt.endswith(question):
                hits = [f for f in self._known(self.memory[sid][:-1] + [prompt.replace(question, "")]) if key in f]
                reply = hits[0] if hits else "我忘了耶，你再跟我說一次？"
        self.replies.append((sid, prompt, reply))
        return {"ok": True, "text": reply, "usage": {}}


class Base(unittest.TestCase):
    settings = {"ob_rotate_hour": "off"}

    def make(self, brain, db=True):
        self.clock = Clock()
        self.db = xl_sqlite.connect(":memory:") if db else None  # 和平常同一種連線：起執行緒的題不會撞
        if self.db is not None:
            line_feedback.init(self.db)
            SC.init(self.db)
        self.brain = brain
        self.host = xl_host.Host(brain, db=self.db, owner_ids=[OWNER], settings=dict(self.settings), clock=self.clock)
        self.host.busy_delay = 0.01
        if self.db is not None:
            xl_life.set_option(self.db, self.host.sender, "life_on", "off")
        self.addCleanup(self.host.stop)
        if self.db is not None:
            self.addCleanup(self.db.close)
        self.n = 0

    def say(self, text):
        self.clock.tick()
        self.n += 1
        rid = self.host.receive({"channel": "discord", "chat": "c1", "sender": OWNER, "message_id": f"m{self.n}",
                                 "text": text})["request_id"]
        self.assertTrue(self.host.process_one())
        return rid

    def quiet(self, minutes=31):
        """他停下來多久；背景看一次（該換就先請她寫好便條）。"""
        self.clock.tick(minutes * 60)
        return self.host.prepare_rotation()

    def note_calls(self, tag):
        return [c for c in self.brain.calls if c["request_id"].endswith(f"-{tag}")]

    def main_calls(self):
        return [c for c in self.brain.calls if not re.search(r"-h[12]$", c["request_id"])]


class OldSessionNote(Base):
    def test_she_writes_in_the_old_session_and_it_is_carried_verbatim(self):
        self.make(SessionBrain())
        rids = [self.say(text) for text in FACTS + ("今天好累",)]
        self.host.rotate(BASE)
        self.say("我回來了")
        h1 = self.note_calls("h1")
        self.assertEqual(len(h1), 1)
        self.assertEqual(h1[0]["session_id"], xl_rotate.label(BASE, 0))  # 舊會話（還能用）
        self.assertEqual(h1[0]["prompt"], xl_handoff.old_prompt([]))
        self.assertIn(xl_handoff.ASK, h1[0]["prompt"])
        self.assertEqual(self.note_calls("h2"), [])
        first = self.main_calls()[-1]
        self.assertEqual(first["session_id"], xl_rotate.label(BASE, 1))
        self.assertEqual(first.get("rotated"), "manual")
        note = "給接手的我：我的機車是綠色的；我家烏龜叫豆花"
        self.assertTrue(said(first["prompt"]).startswith(xl_rotate.MARK + xl_rotate.NOTE_HEAD))
        self.assertIn("\n" + note + "\n" + xl_rotate.NOTE_END, first["prompt"])  # 她的原文照抄、不改寫
        self.assertNotIn(xl_rotate.SAID_HEAD, first["prompt"])  # 他打 /new 是要重新開始：不抄原話
        row = xl_handoff.latest(self.db, BASE)
        self.assertEqual((row["note"], row["mode"], row["reason"], row["gen"]), (note, "old", "manual", 0))
        self.assertEqual(row["session"], xl_rotate.label(BASE, 0))
        for rid in rids:  # ctx_refs：程式記她寫的時候上下文裡有哪幾輪
            self.assertIn(f"req:{rid}", row["ctx_refs"])
        log = self.db.execute("SELECT system, actor, session, trigger_refs FROM self_change_log "
                              "WHERE system='handoff'").fetchall()
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0][:3], ("handoff", "her", "chat"))
        self.assertEqual(sorted(json.loads(log[0][3])), sorted(row["ctx_refs"]))
        self.assertEqual(SC.audit(self.db)["unlogged"], 0)  # xl_handoff 有 shadow trigger、每一列都對得到帳
        self.assertEqual(self.host.stats["handoff_old"], 1)

    def test_the_note_turn_is_not_recorded_as_his_words(self):
        self.make(SessionBrain())
        for text in FACTS:
            self.say(text)
        self.host.rotate(BASE)
        self.say("我回來了")
        said = [s[1] for s in self.host.rotation.transcript(BASE)]
        self.assertFalse(any(xl_handoff.ASK in text for text in said))
        self.assertFalse(any("【延續】" in text for text in said))

    def test_no_note_on_the_very_first_generation_turn(self):
        self.make(SessionBrain())
        self.host.rotate(BASE)  # 還沒聊過就 /new：沒東西可交接
        self.say("嗨")
        self.assertEqual(self.note_calls("h1") + self.note_calls("h2"), [])

    def test_dislikes_go_into_her_context_as_facts_and_refs(self):
        self.make(SessionBrain())
        for text in FACTS:
            self.say(text)
        fid = line_feedback.record(self.db, OWNER, "那你說說看", "我是 AI 助理，很高興為您服務", "m")
        with self.db:
            self.db.execute("UPDATE feedback SET rating=-1, at=?, reason='像客服' WHERE id=?", (self.clock(), fid))
        self.host.rotate(BASE)
        self.say("我回來了")
        prompt = self.note_calls("h1")[0]["prompt"]
        self.assertIn(xl_handoff.DISLIKE_HEAD, prompt)
        self.assertIn("我是 AI 助理，很高興為您服務", prompt)
        self.assertIn("像客服", prompt)
        self.assertIn(f"fb:{fid}", xl_handoff.latest(self.db, BASE)["ctx_refs"])

    def test_no_db_still_writes_and_carries_the_note(self):
        self.make(SessionBrain(), db=False)
        for text in FACTS:
            self.say(text)
        self.host.rotate(BASE)
        self.say("我回來了")
        self.assertIn("我家烏龜叫豆花", self.main_calls()[-1]["prompt"])


class TempSessionNote(Base):
    def test_aborted_old_session_uses_a_temp_session_with_the_transcript(self):
        self.make(SessionBrain(abort_texts=("爆掉",)))
        for text in FACTS:
            self.say(text)
        self.say("這一則會爆掉")
        self.assertEqual(self.quiet(), [BASE])
        self.say("我回來了")
        self.assertEqual(self.note_calls("h1"), [])
        h2 = self.note_calls("h2")
        self.assertEqual(len(h2), 1)
        self.assertEqual(h2[0]["session_id"], xl_rotate.label(BASE, 0) + "-note")
        self.assertIn(xl_handoff.TRANSCRIPT_HEAD, h2[0]["prompt"])
        for text in FACTS:
            self.assertIn(f"他：{text}", h2[0]["prompt"])
        self.assertNotIn("有一段被退回了", h2[0]["prompt"])
        row = xl_handoff.latest(self.db, BASE)
        self.assertEqual((row["mode"], row["reason"]), ("temp", "aborted"))
        self.assertIn("給接手的我：我的機車是綠色的；我家烏龜叫豆花", self.main_calls()[-1]["prompt"])

    def test_aborted_and_he_speaks_right_away_gets_the_real_words_instead(self):  # 他在等，不請她寫
        self.make(SessionBrain(abort_texts=("爆掉",)))
        for text in FACTS:
            self.say(text)
        self.say("這一則會爆掉")
        self.say("我回來了")
        self.assertEqual(self.note_calls("h1") + self.note_calls("h2"), [])
        first = self.main_calls()[-1]
        self.assertEqual(first.get("rotated"), "aborted")
        self.assertIn(xl_rotate.SAID_HEAD, first["prompt"])
        for text in FACTS:
            self.assertIn(f"他：{text}", first["prompt"])

    def test_old_session_failing_falls_back_to_temp(self):
        self.make(SessionBrain(fail=("h1",)))
        for text in FACTS:
            self.say(text)
        self.host.rotate(BASE)
        self.say("我回來了")
        self.assertEqual(len(self.note_calls("h1")), 1)
        self.assertEqual(len(self.note_calls("h2")), 1)
        self.assertEqual(xl_handoff.latest(self.db, BASE)["mode"], "temp")
        self.assertEqual(self.host.stats["handoff_old_failed"], 1)

    def test_both_failing_means_no_note_and_chat_goes_on(self):
        self.make(SessionBrain(fail=("h1", "h2")))
        for text in FACTS:
            self.say(text)
        self.host.rotate(BASE)
        self.say("我回來了")
        self.assertIsNone(xl_handoff.latest(self.db, BASE))
        text = said(self.main_calls()[-1]["prompt"])
        self.assertNotIn(xl_rotate.NOTE_HEAD, text)
        self.assertRegex(text, r"\A【延續】【前面聊的】[^\n]*你們來回 2 句[^\n]*\n\n我回來了\Z")  # 沒有便條也知道剛剛聊過
        self.assertEqual(self.host.stats["handoff_failed"], 1)

    def test_long_input_resend_carries_the_real_words_without_a_note(self):
        class LongBrain(SessionBrain):
            def run(self, turn):
                if turn["prompt"].endswith("超長的一篇") and "【延續】" not in turn["prompt"]:
                    self.calls.append(dict(turn))
                    return {"ok": False, "aborted": True, "long_input": True, "error": "too long", "usage": {}}
                return super().run(turn)
        self.make(LongBrain())
        for text in FACTS:
            self.say(text)
        self.say("超長的一篇")
        self.assertEqual(self.note_calls("h1") + self.note_calls("h2"), [])
        resent = self.main_calls()[-1]
        self.assertEqual(resent["prompt"].count("超長的一篇"), 1)  # 那則要整篇重送，不算進原話紀錄
        self.assertEqual(resent.get("rotated"), "long")
        self.assertTrue(resent["prompt"].endswith("超長的一篇"))
        self.assertIn("我的機車是綠色的", resent["prompt"])


class RecallAfterRotation(Base):
    """換代後第 2、5、10 輪同一件舊事都還答得出（假大腦＝會話記得送進去的東西；便條在新會話第一輪送進去）。"""

    def run_probe(self, brain):
        self.make(brain)
        for text in FACTS + ("今天好累", "晚餐吃麵"):
            self.say(text)
        self.host.rotate(BASE)
        answers = {}
        for turn in range(1, 11):
            if turn in (2, 5, 10):
                key = "機車" if turn != 5 else "烏龜"
                self.say(QUESTIONS[key])
                answers[turn] = brain.replies[-1]
            else:
                self.say(f"閒聊第{turn}句")
        return answers

    def test_turns_2_5_10_still_answer(self):
        answers = self.run_probe(SessionBrain())
        self.assertEqual({t: a[2] for t, a in answers.items()},
                         {2: "我的機車是綠色的", 5: "我家烏龜叫豆花", 10: "我的機車是綠色的"})
        self.assertEqual({a[0] for a in answers.values()}, {xl_rotate.label(BASE, 1)})  # 都在新的那一代

    def test_without_a_note_the_same_probe_forgets(self):  # 對照組：證明上面那題不是假大腦自己記得
        answers = self.run_probe(SessionBrain(fail=("h1", "h2")))
        self.assertTrue(all("忘了" in a[2] for a in answers.values()))


class ForceRotate(Base):
    def setUp(self):
        self.make(SessionBrain())
        for text in FACTS:
            self.say(text)
        self.cut = self.clock.tick()  # 退回的時間點：之後講的都被退回
        self.dislike_after = line_feedback.record(self.db, OWNER, "叫一下", "阿呆在此", "m")
        with self.db:
            self.db.execute("UPDATE feedback SET rating=-1, at=? WHERE id=?", (self.cut + 30, self.dislike_after))
        self.say(ROLLED_FACT)

    def flag(self, change_id, sessions=("chat", "idle")):
        SC.set_flag(self.db, "force_rotate", json.dumps({"sessions": list(sessions), "change_id": change_id,
                                                         "to": self.cut}), self.clock())

    def test_chat_reads_the_flag_rotates_once_and_rewrites_without_the_rolled_back_part(self):
        self.flag(41)
        self.say("我回來了")
        first = self.main_calls()[-1]
        self.assertEqual(first.get("rotated"), "restore")
        self.assertEqual(first["session_id"], xl_rotate.label(BASE, 1))
        h2 = self.note_calls("h2")
        self.assertEqual(self.note_calls("h1"), [])  # 舊會話裡有被退回的那段：不在舊會話寫
        self.assertEqual(len(h2), 1)
        self.assertIn(xl_handoff.ROLLED, h2[0]["prompt"])
        self.assertIn("有一段被退回了", h2[0]["prompt"])
        self.assertNotIn(ROLLED_FACT, h2[0]["prompt"])  # 退回那段的原話不放進去
        self.assertNotIn("阿呆在此", h2[0]["prompt"])  # 退回時間點之後的 👎 也不放
        row = xl_handoff.latest(self.db, BASE)
        self.assertNotIn("阿呆", row["note"])
        self.assertIn("我的機車是綠色的", row["note"])
        self.assertEqual((row["mode"], row["reason"]), ("temp", "restore"))
        self.assertIn("restore:41", row["ctx_refs"])
        self.assertNotIn(f"fb:{self.dislike_after}", row["ctx_refs"])
        self.assertNotIn("阿呆", first["prompt"])
        done = json.loads(SC.flag(self.db, "force_rotate_done:chat"))
        self.assertEqual((done["change_id"], done["base"]), (41, BASE))
        self.say("剛剛說到哪")
        self.assertIsNone(self.main_calls()[-1].get("rotated"))  # 同一個 change_id 不換第二次
        self.assertEqual(self.host.stats["force_rotate"], 1)

    def test_new_change_id_rotates_again(self):
        self.flag(41)
        self.say("我回來了")
        self.say("再聊一句")
        self.flag(57)
        self.say("又被退了一次")
        self.assertEqual(self.main_calls()[-1].get("rotated"), "restore")
        self.assertEqual(self.main_calls()[-1]["session_id"], xl_rotate.label(BASE, 2))

    def test_flag_without_chat_is_left_to_idle(self):
        self.flag(41, sessions=("idle",))
        self.say("我回來了")
        self.assertIsNone(self.main_calls()[-1].get("rotated"))
        self.assertIsNone(SC.flag(self.db, "force_rotate_done:chat"))

    def test_other_bases_do_not_consume_the_flag(self):  # 別人的會話（不是主會話）不換、不吃旗標
        self.flag(41)
        rid = self.host.receive({"channel": "discord", "chat": "other", "sender": "U-stranger", "message_id": "x1",
                                 "text": "你好"})
        if rid.get("request_id"):
            self.host.process_one()
        self.assertIsNone(SC.flag(self.db, "force_rotate_done:chat"))

    def test_idle_session_reads_the_flag_once_per_change_id(self):
        self.host._settings_override["ob_wake_own"] = "on"  # 醒來用自己的一段時，退回後那天的會話名看得出來
        day = time.strftime("%Y%m%d", time.localtime(self.clock()))
        import xl_idle  # noqa: PLC0415
        plain = rf"{xl_idle.SESSION}-{day}-\d{{6}}"  # 每次醒來自己的會話
        self.flag(41)
        first = self.host.wake({"wake_id": "w1", "kind": "wake", "facts": "x"})
        self.clock.tick(900)
        second = self.host.wake({"wake_id": "w2", "kind": "wake", "facts": "x"})
        self.assertRegex(first["session"], f"^{plain}-r41$")
        self.assertRegex(second["session"], f"^{plain}-r41$")  # 同一天都帶退回記號，旗標只吃一次
        self.assertNotEqual(first["session"], second["session"])
        done = json.loads(SC.flag(self.db, "force_rotate_done:idle"))
        self.assertEqual((done["change_id"], done["day"]), (41, day))
        self.assertEqual(self.host.stats["force_rotate_idle"], 1)
        self.flag(57)
        self.assertRegex(self.host.wake({"wake_id": "w3", "kind": "wake", "facts": "x"})["session"], f"^{plain}-r57$")
        self.clock.tick(86400)
        tomorrow = time.strftime("%Y%m%d", time.localtime(self.clock()))
        self.assertRegex(self.host.wake({"wake_id": "w4", "kind": "wake", "facts": "x"})["session"],
                         rf"^{xl_idle.SESSION}-{tomorrow}-\d{{6}}$")  # 隔天拿掉

    def test_idle_without_flag_has_no_mark(self):
        self.host._settings_override["ob_wake_own"] = "on"
        import xl_idle  # noqa: PLC0415
        day = time.strftime("%Y%m%d", time.localtime(self.clock()))
        self.assertRegex(self.host.wake({"wake_id": "w1", "kind": "wake", "facts": "x"})["session"],
                         rf"^{xl_idle.SESSION}-{day}-\d{{6}}$")
        self.assertIsNone(SC.flag(self.db, "force_rotate_done:idle"))


class RestoreLedger(unittest.TestCase):
    """xl_selfrestore 真的退回 handoff：退回後 sha＝快照；apply 立的旗標聊天和閒時都讀到。"""

    def test_restore_sha_equals_snapshot_and_both_sessions_consume_the_flag(self):
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        SC.init(db)
        xl_handoff.add(db, BASE, xl_rotate.label(BASE, 0), 0, "第一張：他的機車是綠色的", ["req:a"], now=T0)
        snap = SC.snapshot(db, "daily", now=T0 + 10)
        xl_handoff.add(db, BASE, xl_rotate.label(BASE, 1), 1, "第二張：他說以後叫我阿呆", ["req:b"], now=T0 + 100)
        snap_sha = json.loads(db.execute("SELECT shas FROM self_change_snapshots WHERE id=?", (snap,)).fetchone()[0])
        result = xl_selfrestore.apply(db, ("handoff",), T0 + 20, actor="him", reason="測試退回", now=T0 + 200)
        self.assertEqual(result["after_shas"]["handoff"], snap_sha["handoff"])
        self.assertEqual([r["note"] for r in xl_handoff.state(db)], ["第一張：他的機車是綠色的"])
        self.assertEqual(xl_handoff.latest(db, BASE)["note"], "第一張：他的機車是綠色的")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM xl_handoff").fetchone()[0], 2)  # 不刪，只標 invalid_at
        restore_row = db.execute("SELECT actor, session, rollback_of FROM self_change_log WHERE system='handoff' "
                                 "AND item='restore'").fetchone()
        self.assertEqual(restore_row[:2], ("him", "him"))
        self.assertEqual(len(json.loads(restore_row[2])), 1)
        flag = json.loads(SC.flag(db, "force_rotate"))
        self.assertEqual(flag["sessions"], ["chat", "idle"])

        clock = Clock(T0 + 300)
        brain = SessionBrain()
        host = xl_host.Host(brain, db=db, owner_ids=[OWNER], settings={"ob_wake_own": "on"}, clock=clock)
        host.busy_delay = 0.01
        self.addCleanup(host.stop)
        xl_life.set_option(db, host.sender, "life_on", "off")
        host.receive({"channel": "discord", "chat": "c1", "sender": OWNER, "message_id": "m1", "text": "嗨"})
        host.process_one()
        self.assertEqual(json.loads(SC.flag(db, "force_rotate_done:chat"))["change_id"], flag["change_id"])
        wake = host.wake({"wake_id": "w1", "kind": "wake", "facts": "x"})
        self.assertTrue(wake["session"].endswith(f"-r{flag['change_id']}"))
        self.assertEqual(json.loads(SC.flag(db, "force_rotate_done:idle"))["change_id"], flag["change_id"])
        self.assertEqual(SC.audit(db)["unlogged"], 0)

    def test_replay_rebuilds_from_ledger_when_the_snapshot_predates_the_table(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        SC.init(db)
        with db:  # 表建好以前的快照（沒有 handoff 這個鍵）
            db.execute("INSERT INTO self_change_snapshots (at, kind, sha, shas, data, path) VALUES (?, 'daily', '', "
                       "'{}', '{}', NULL)", (T0,))
        xl_handoff.add(db, BASE, "s0", 0, "甲", ["req:a"], now=T0 + 10)
        xl_handoff.add(db, BASE, "s1", 1, "乙", ["req:b"], now=T0 + 100)
        plan = xl_selfrestore.plan(db, ("handoff",), T0 + 50)
        self.assertEqual([r["note"] for r in plan["target"]["handoff"]], ["甲"])
        self.assertEqual(plan["changed"], ["handoff"])


class DeadCodeGone(unittest.TestCase):
    """句型撿句整套刪掉，沒有開關可以退回舊版。"""

    def test_regex_harvest_removed(self):
        for name in ("continuity", "fact_lines", "promise_lines", "PREFERENCE", "FACT", "PROMISE", "CHATTER",
                     "HYPOTHETICAL", "SENTENCE", "EXCERPT_CHARS"):
            self.assertFalse(hasattr(xl_rotate, name), name)
        for knob in ("ob_handoff_facts", "ob_handoff_fact_chars", "ob_handoff_promises", "ob_handoff_chars",
                     "ob_handoff_ramble"):
            self.assertNotIn(knob, xl_rotate.KNOBS)
            self.assertNotIn(knob, xl_host.SETTINGS)
            self.assertNotIn(knob, xl_host.HINTS)

    def test_per_turn_reminder_removed(self):
        for name in ("REMIND", "reminder"):
            self.assertFalse(hasattr(xl_rotate, name), name)
            self.assertFalse(hasattr(xl_rotate.Rotation, name), name)
        for table in (xl_host.SETTINGS, xl_host.HINTS, xl_rotate.KNOBS):
            self.assertNotIn("ob_handoff_remind", table)

    def test_handoff_is_a_watched_restorable_system(self):
        self.assertIn("handoff", SC.SYSTEMS)
        self.assertEqual(SC.WATCH["xl_handoff"][0], "handoff")
        self.assertIn("handoff", xl_selfrestore.SYSTEMS_RESTORABLE)

    def test_note_has_no_format_rules(self):
        for text in (xl_handoff.ASK, xl_handoff.OLD_PROMPT, xl_handoff.TEMP_HEAD):
            for word in ("格式", "條列", "ref", "不超過", "字以內", "必須"):
                self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()

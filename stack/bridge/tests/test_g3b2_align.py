"""
1. 分段貼上只有一份實作：reply_pacing 的收集窗改叫 line_deliver.paste_run／paste_left，長文至少等 paste_wait。
2. Discord 交給收發站的列 jobs.status='xl'：reply_pacing 把它當邊界（不併、不改狀態），之前之後的計數照算。
3. xl_channel.route：指令表認得的句子、按了按鈕在等下一句，都留舊路徑（收發站沒有執行器）。
全部用記憶體 sqlite、假時鐘、假 id。"""
from __future__ import annotations

import asyncio
import random
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_deliver  # noqa: E402
import line_menu  # noqa: E402
import reply_pacing as rp  # noqa: E402
import xl_channel  # noqa: E402

PLAN = rp.Plan(*rp.PROFILES["natural"], max_wait=10.0, parts=6, read_max=0.0, cps=6.0, typing_pause=False)
SENDER = "U_fake_align"
ROOM = "room-chat-fake"


def jobs_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE jobs (channel TEXT NOT NULL, event_id TEXT NOT NULL, sender TEXT NOT NULL, prompt TEXT, "
               "reply TEXT, sent_at REAL NOT NULL, received_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued', "
               "PRIMARY KEY(channel, event_id))")
    return db


def add(db, event_id, prompt, at, *, status="queued", reply=ROOM, channel="discord", sender=SENDER):
    db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)", (channel, event_id, sender, prompt, reply, at, at, status))
    return db.execute("SELECT rowid AS rid, * FROM jobs WHERE channel=? AND event_id=?", (channel, event_id)).fetchone()


def is_fast(prompt):
    return prompt in ("/menu", "/help")


def legacy_rows(db, job, is_fast_, plain):
    """合併前的 reply_pacing._rows（只看 queued），拿來比對新寫法在沒有 xl 列時一模一樣。"""
    rows = db.execute(
        "SELECT rowid AS rid, * FROM jobs WHERE channel=? AND sender=? AND status='queued' AND rowid>=? "
        "ORDER BY rowid", (job["channel"], job["sender"], job["rid"])).fetchall()
    out = []
    for row in rows:
        if job["channel"] == "discord" and (str(row["reply"] or "") != str(job["reply"] or "")
                                            or not str(row["event_id"] or "").startswith("m")):
            break
        if not plain(row["prompt"]) or is_fast_(row["prompt"]):
            break
        if out and float(row["received_at"]) - float(out[-1]["received_at"]) > rp.ACTIVE_WINDOW:
            break
        out.append(row)
    return out or [job]


class FakeClock:
    def __init__(self, now):
        self.now = now
        self.slept = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class PasteOneImplementation(unittest.TestCase):
    def test_rows_match_the_old_rule_on_random_queues(self):
        rng = random.Random(20261205)
        prompts = ["欸", "我跟你說", "/menu", "今天好累喔", "", "\x01postback", "那個", "/help", "好"]
        for trial in range(300):
            db = jobs_db()
            at = 1000.0
            first = None
            for i in range(rng.randint(1, 7)):
                at += rng.choice((0.5, 2.0, 10.0, 31.0))
                row = add(db, f"{rng.choice('mmmb')}{trial}-{i}", rng.choice(prompts), at,
                          reply=rng.choice((ROOM, ROOM, ROOM, "room-settings")),
                          status=rng.choice(("queued", "queued", "queued", "done")))
                first = first or row
            old = [r["event_id"] for r in legacy_rows(db, first, is_fast, line_deliver.plain_text)]
            new = [r["event_id"] for r in rp._rows(db, first, is_fast, line_deliver.plain_text)]
            self.assertEqual(new, old, trial)
            db.close()

    def test_rows_go_through_line_deliver_paste_run(self):
        db = jobs_db()
        job = add(db, "m1", "欸", 100.0)
        add(db, "m2", "我跟你說", 101.0)
        with mock.patch.object(line_deliver, "paste_run", wraps=line_deliver.paste_run) as run:
            rows = rp._rows(db, job, is_fast, line_deliver.plain_text)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[3], rp.ACTIVE_WINDOW)
        self.assertEqual([r["event_id"] for r in rows], ["m1", "m2"])

    def test_gather_waits_through_paste_left(self):
        db = jobs_db()
        job = add(db, "m1", "欸", 100.0)
        clock = FakeClock(100.0)
        with mock.patch.object(line_deliver, "paste_left", wraps=line_deliver.paste_left) as left:
            out = asyncio.run(rp.gather(db, job, is_fast, PLAN, sleep=clock.sleep, clock=clock))
        self.assertTrue(left.called)
        self.assertEqual(out["event_id"], "m1")
        self.assertGreater(clock.now, 100.0)
        self.assertLessEqual(clock.now - 100.0, PLAN.max_wait + 0.01)  # 仍守上限

    def test_long_paste_waits_at_least_paste_wait(self):
        db = jobs_db()
        text = "長" * 400
        job = add(db, "m1", text, 100.0)
        plan_ = rp.Plan(0.5, 0.5, 0.5, max_wait=10.0, parts=6, read_max=0.0, cps=6.0, typing_pause=False)
        base = FakeClock(100.0)
        asyncio.run(rp.gather(db, job, is_fast, plan_, sleep=base.sleep, clock=base))
        with mock.patch.object(line_deliver, "should_wait", return_value=True), \
                mock.patch.object(line_deliver, "paste_wait", return_value=8.0):
            clock = FakeClock(100.0)
            asyncio.run(rp.gather(db, job, is_fast, plan_, sleep=clock.sleep, clock=clock))
        self.assertGreaterEqual(clock.now - 100.0, 8.0 - 0.01)
        self.assertGreaterEqual(clock.now, base.now)
        self.assertLessEqual(clock.now - 100.0, plan_.max_wait + 0.01)

    def test_broken_paste_settings_fall_back_to_pacing(self):
        with mock.patch.object(line_deliver, "should_wait", side_effect=RuntimeError("壞了")):
            self.assertEqual(rp.paste_floor(None, {"sender": SENDER}, ["很長"]), 0.0)


class XlRowsInPacing(unittest.TestCase):
    """jobs.status='xl'（收發站接手、回完改 done）在 reply_pacing 的處理。"""

    def test_xl_row_is_a_boundary_and_is_left_alone(self):
        db = jobs_db()
        job = add(db, "m1", "欸", 100.0)
        add(db, "m2", "這則交給大腦", 101.0, status="xl")
        add(db, "m3", "後面這則", 102.0)
        rows = rp._rows(db, job, is_fast, line_deliver.plain_text)
        self.assertEqual([r["event_id"] for r in rows], ["m1"])  # 不跨過 xl 列去併 m3（順序不亂）
        clock = FakeClock(103.0)
        out = asyncio.run(rp.gather(db, job, is_fast, PLAN, sleep=clock.sleep, clock=clock))
        self.assertEqual(out["prompt"], "欸")
        statuses = dict(db.execute("SELECT event_id, status FROM jobs").fetchall())
        self.assertEqual(statuses, {"m1": "queued", "m2": "xl", "m3": "queued"})
        self.assertEqual(db.execute("SELECT prompt FROM jobs WHERE event_id='m2'").fetchone()[0], "這則交給大腦")

    def test_xl_row_first_does_not_block_later_queued_merge(self):
        db = jobs_db()
        add(db, "m0", "前面交給大腦的", 99.0, status="xl")
        job = add(db, "m1", "欸", 100.0)
        add(db, "m2", "我跟你說", 101.0)
        self.assertEqual([r["event_id"] for r in rp._rows(db, job, is_fast, line_deliver.plain_text)], ["m1", "m2"])

    def test_counts_before_and_after_include_xl_rows(self):
        """previous_at／quote_features 算的是「他真的傳過的話」：xl 列也是他說的，照算（rowid 不跳號、不排除）。"""
        db = jobs_db()
        add(db, "m0", "先前那句", 90.0, status="xl")
        job = add(db, "m1", "欸", 100.0)
        add(db, "m2", "大腦那則", 101.0, status="xl")
        self.assertEqual(rp.previous_at(db, job), 90.0)
        previous_self, seconds, burst, length, later = rp.quote_features(db, job)
        self.assertEqual(seconds, 10.0)
        self.assertEqual(later, 1)


class RouteKeepsCommandsOnOldPath(unittest.TestCase):
    def setUp(self):
        self.channel = xl_channel.XlChannel(None, host=None, send=None, fast=lambda text: False)
        line_menu.reset_pending()
        self.addCleanup(line_menu.reset_pending)

    def route(self, text):
        with mock.patch.object(xl_channel.line_feedback, "is_command", return_value=False):
            return self.channel.route(SENDER, text)

    def test_non_slash_table_commands_stay_on_old_path(self):
        for text in ("記住：我週三要去看牙醫", "我的提醒", "取消提醒 2", "我的到價", "取消到價 3"):
            self.assertFalse(self.route(text), text)

    def test_deep_questions_and_dsh_work_go_to_new_brain(self):
        """/deep、/dsh <工作> 交大腦（深查照舊在背景跑；她自己有電腦工具）。"""
        for text in ("/deep 台灣電價怎麼算", "/dsh 幫我整理桌面的截圖"):
            self.assertTrue(self.route(text), text)

    def test_plain_chat_goes_to_new_brain(self):
        for text in ("今天好累", "記得我上次說的嗎", "算了", "好啊"):
            self.assertTrue(self.route(text), text)

    def test_waiting_for_a_button_answer_stays_on_old_path(self):
        line_menu.set_pending("discord", SENDER, "remind")
        self.assertFalse(self.route("明天八點倒垃圾"))
        line_menu.reset_pending()
        self.assertTrue(self.route("明天八點倒垃圾"))

    def test_broken_table_keeps_old_path(self):
        import xl_commands  # noqa: PLC0415
        with mock.patch.object(xl_commands, "match", side_effect=RuntimeError("壞了")):
            self.assertFalse(self.route("今天好累"))


if __name__ == "__main__":
    unittest.main()

"""她自己寫人設，每次都留紀錄。

演化前快照、4 條原則的鎖、觀察線（不擋她）、檔案更新怎麼併進來、唯讀的活人設來源、她的工具 who_i_am。
一律 :memory: 或暫存 sqlite，不打 API、不碰線上資料。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import test_self_mem as base  # noqa: E402  # 會把 bridge 加進 sys.path

import dsh_service as ds  # noqa: E402
import her_name  # noqa: E402
import line_inner  # noqa: E402
import line_mood  # noqa: E402
import mylog_mcp  # noqa: E402
import settings_doc  # noqa: E402
import xl_idle  # noqa: E402
import xl_links  # noqa: E402
import xl_persona as XP  # noqa: E402
import xl_selfchange as SC  # noqa: E402
import xl_selfreport  # noqa: E402
import xl_selfrestore  # noqa: E402
import xl_shelf  # noqa: E402

OWNER = base.OWNER
NOW = time.mktime((2026, 12, 21, 12, 0, 0, 0, 0, -1))
TEXT = ("小星的角色設定\r\n\r\n你叫小星。\r\n\r\n## 你是誰\r\n\r\n- 俏皮、聰明。\r\n\r\n"
        "## 你怎麼說話\r\n\r\n- 口語。\r\n\r\n## 你的作息\r\n\r\n- 晚睡。\r\n")


def raw(path):
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.file = self.tmp / "persona.md"
        self.write_file(TEXT)
        self.path = self.tmp / "line.sqlite3"
        self.db = sqlite3.connect(str(self.path))
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('discord', ?)", (OWNER,))
        self.db.commit()
        self.events = self.tmp / "guard.jsonl"
        for patch in (mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": str(self.events)}),
                      mock.patch.object(XP, "PERSONA", self.file),
                      mock.patch.object(XP, "PREEVO_DIR", self.tmp / "preevo")):
            patch.start()
            self.addCleanup(patch.stop)
        self.now = NOW

    def write_file(self, text):
        with open(self.file, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)

    def guard(self):
        return [json.loads(x) for x in self.events.read_text(encoding="utf-8").splitlines()] \
            if self.events.exists() else []

    def open_up(self):
        ok, msg = XP.save_preevo(self.db, now=self.now)
        self.assertTrue(ok, msg)
        self.assertIn("開", XP.set_option(self.db, OWNER, "persona_self_write", "on"))

    def key(self, title):
        return next(k for k, t, _b in XP._rows(self.db) if t == title)

    def body(self, title):
        return next(b for _k, t, b in XP._rows(self.db) if t == title)

    def write(self, title, text, **kw):
        self.now += 60
        kw.setdefault("now", self.now)
        return XP.write_section(self.db, OWNER, title, text, **kw)


class PreEvolution(Base):
    """自寫開放前的那一份（kind=preevo，不是 initial，不占正式初版的位置）。"""

    def test_saved_locked_and_read_back_equal(self):
        ok, msg = XP.save_preevo(self.db, git_commit="abc123", now=self.now)
        self.assertTrue(ok, msg)
        row = [v for v in XP.versions(self.db) if v["kind"] == "preevo"]
        self.assertEqual(len(row), 1)
        self.assertEqual((row[0]["note"], row[0]["locked"]), ("演化前", 1))
        folder = self.tmp / "preevo" / time.strftime("%Y%m%d", time.localtime(self.now))
        manifest = json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["label"], "演化前")
        self.assertEqual(manifest["git_commit"], "abc123")
        self.assertEqual(raw(folder / "files" / "persona_self.md"), TEXT)
        for name, sha in manifest["files"].items():
            self.assertEqual(XP._sha(raw(folder / "files" / name)), sha)
        self.assertEqual(row[0]["sha"], XP._sha(TEXT))
        self.assertTrue(XP.evolution_saved(self.db))
        self.assertFalse(XP.initial_saved(self.db))  # 正式初版的位置還空著

    def test_second_one_is_refused(self):
        self.assertTrue(XP.save_preevo(self.db, now=self.now)[0])
        ok, _msg = XP.save_preevo(self.db, self.tmp / "other", now=self.now + 86400)
        self.assertFalse(ok)
        self.assertEqual(sum(v["kind"] == "preevo" for v in XP.versions(self.db)), 1)

    def test_failure_leaves_nothing_half_saved(self):
        out = self.tmp / "half"
        with mock.patch.object(XP, "_read_back", side_effect=OSError("disk")):
            self.assertFalse(XP.save_preevo(self.db, out, now=self.now)[0])
        self.assertFalse(out.exists())
        self.assertFalse(XP.evolution_saved(self.db))
        self.assertTrue(XP.save_preevo(self.db, out, now=self.now)[0])

    def test_initial_comes_later_and_only_once_even_on_another_day(self):
        self.assertTrue(XP.save_preevo(self.db, now=self.now)[0])
        self.assertTrue(XP.save_initial(self.db, self.tmp / "i1", now=self.now)[0])
        self.assertFalse(XP.save_initial(self.db, self.tmp / "i2", now=self.now + 86400)[0])
        self.assertFalse((self.tmp / "i2").exists())

    def test_the_three_starting_points_cannot_be_deleted_or_rewritten(self):
        self.open_up()
        XP.save_initial(self.db, self.tmp / "i1", now=self.now)
        self.assertTrue(self.write("你的作息", "- 早睡。")[0])
        for kind in ("seed", "preevo", "initial"):
            for sql in ("DELETE FROM persona_versions WHERE kind=?", "UPDATE persona_versions SET sha='x' WHERE kind=?"):
                with self.assertRaises(sqlite3.DatabaseError), self.db:
                    self.db.execute(sql, (kind,))
        with self.db:  # 之後要輪替的話，她平常的版本不受這個鎖影響
            self.db.execute("DELETE FROM persona_versions WHERE kind='edit'")
        self.assertEqual({v["kind"] for v in XP.versions(self.db)}, {"seed", "preevo", "initial"})

    def test_tag_is_local(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        with mock.patch.dict(os.environ, env):
            for cmd in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"]):
                subprocess.run(["git", *cmd], cwd=repo, check=True, capture_output=True)
            self.assertTrue(XP.tag_preevo("20261221", repo=repo)[0])
            self.assertFalse(XP.tag_preevo("20261221", repo=repo)[0])  # 已經有了就不動它
        tags = subprocess.run(["git", "tag"], cwd=repo, capture_output=True, text=True).stdout.split()
        self.assertEqual(tags, ["persona-preevo-20261221"])

    def test_switch_needs_it_and_an_initial_is_not_enough(self):
        XP.seed(self.db)
        XP.save_initial(self.db, self.tmp / "i1", now=self.now)
        self.assertIn("演化前", XP.set_option(self.db, OWNER, "persona_self_write", "on"))
        self.assertEqual(XP.setting(self.db, OWNER, "persona_self_write"), "off")
        line_inner.set_setting(self.db, OWNER, "persona_self_write", "on")  # 繞過設定頁也一樣
        self.assertFalse(self.write("你的作息", "- 早睡。")[0])


class Writing(Base):
    """她改其他節照常成功；只有 4 條原則鎖著。"""

    def setUp(self):
        super().setUp()
        self.open_up()

    def test_she_writes_by_title_without_repeating_the_heading(self):
        ok, msg = self.write("你的作息", "- 最近喜歡早起。", reason="早上很安靜")
        self.assertTrue(ok, msg)
        self.assertEqual(self.body("你的作息"), "## 你的作息\r\n\r\n- 最近喜歡早起。\r\n")
        self.assertIn("## 你的作息\r\n", XP.working_text(self.db))
        ok, _ = self.write("你是誰", "- 我其實很會記仇。")  # 中間的節：後面那節的標題不會黏在一起
        self.assertIn("\r\n\r\n## 你怎麼說話", XP.working_text(self.db))

    def test_words_like_humour_and_honesty_are_fine_elsewhere(self):
        for text in ("- 我的幽默是冷的那種，誠實到有點白目。", "- 朋友這件事我想很多。", "- 我叫小星，但我也喜歡他亂叫。"):
            self.assertTrue(self.write("你是誰", text)[0], text)
        self.assertEqual(self.guard(), [])

    def test_principles_are_locked_and_recorded(self):
        for name in ("principles", "不會變的原則", "## 不會變的原則"):
            ok, msg = self.write(name, "我可以騙他。")
            self.assertFalse(ok)
            self.assertIn("原則", msg)
        rows = self.guard()
        self.assertEqual({(r["rule"], r["action"], r["where"]) for r in rows}, {("PERSONA_LOCK", "deny", "xl_persona")})
        self.assertEqual({r["type"] for r in rows}, {"不會變的原則"})
        self.assertNotIn("騙", self.events.read_text(encoding="utf-8"))

    def test_lock_is_a_locked_version_row(self):
        row = self.db.execute("SELECT locked, sections FROM persona_versions WHERE kind='principles'").fetchone()
        self.assertEqual(row[0], 1)
        self.assertIn(json.dumps(XP.principles_text(), ensure_ascii=False)[1:-1], row[1])
        vid = self.db.execute("SELECT id FROM persona_versions WHERE kind='principles'").fetchone()[0]
        self.assertFalse(XP.rollback(self.db, vid)[0])  # 那一列不是整份人設，不能拿來退
        self.assertNotIn("principles", {v["kind"] for v in XP.versions(self.db)})

    def test_takes_effect_next_generation(self):
        self.write("你的作息", "- 早睡早起。")
        self.assertNotIn("早睡早起", XP.applied_text(self.db))
        XP.begin_generation(self.db)
        self.assertIn("早睡早起", XP.applied_text(self.db))


class LiveSource(Base):
    """所有入口讀同一份，唯讀、壞了退回檔案。"""

    def test_before_seeding_it_is_the_file(self):
        self.assertEqual(XP.live_text(self.path), TEXT)
        self.assertEqual(XP.live_text(self.tmp / "nope.sqlite3"), TEXT)
        self.assertFalse((self.tmp / "nope.sqlite3").exists())  # 唯讀開，不會生出空檔
        self.assertFalse(XP._has(self.db, "persona_self"))      # 讀的人不建表

    def test_after_her_edit(self):
        self.open_up()
        self.write("你的作息", "- 早睡早起。")
        chat, idle = XP.live_text(self.path), XP.live_text(self.path, latest=True)
        self.assertNotIn("早睡早起", chat)
        self.assertIn("早睡早起", idle)
        for text in (chat, idle):
            self.assertTrue(text.startswith(XP.principles_text()))
        XP.begin_generation(self.db)
        self.assertIn("早睡早起", XP.live_text(self.path))

    def test_admin_edits_of_the_file_still_arrive(self):
        self.open_up()
        self.write("你的作息", "- 早睡早起。")
        self.write_file(TEXT.replace("- 口語。", "- 口語，像傳訊息。").replace("- 晚睡。", "- 十二點睡。")
                        + "\r\n## 新的一節\r\n\r\n- 檔案新增的。\r\n")
        XP.begin_generation(self.db, self.now)
        text = XP.applied_text(self.db)
        self.assertIn("像傳訊息", text)          # 她沒動過的節：跟著檔案
        self.assertIn("早睡早起", text)          # 她改過的節：留她的
        self.assertNotIn("十二點睡", text)
        self.assertIn("檔案新增的", text)
        row = self.db.execute("SELECT actor, session FROM self_change_log WHERE system='persona' AND item='file'").fetchall()
        self.assertEqual(row, [("admin", "admin")])
        n = len(XP.versions(self.db))
        XP.begin_generation(self.db, self.now)   # 同一份檔案不重複併
        self.assertEqual(len(XP.versions(self.db)), n)
        self.assertEqual(XP.week_delta(self.db, self.now)["chars"], XP.week_delta(self.db, self.now)["by_section"]["你的作息"])

    def test_line_endings_alone_are_not_a_change(self):
        self.open_up()
        self.write_file(TEXT.replace("\r\n", "\n"))
        n = len(XP.versions(self.db))
        XP.begin_generation(self.db, self.now)
        self.assertEqual(len(XP.versions(self.db)), n)


class LiveReadFails(unittest.TestCase):
    """dsh_service.persona_live 讀不到 DB 時要退回 None（呼叫端改讀 persona.md），不能讓大腦起不來。"""

    def test_none_and_a_warning(self):
        with mock.patch.object(XP, "live_text", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs("dsh_service", "WARNING"):
            self.assertIsNone(ds.persona_live())


class Entrances(Base):
    """大腦兩個角色讀的就是那一份（沒有第二份人設）。"""

    def prefix(self, name):
        with mock.patch.dict(os.environ, {"XL_SHOT_DB": str(self.path)}), mock.patch.object(ds, "PERSONA", self.file):
            spec = replace(ds.ProfileSpec(name=name), persona=("persona",))
            return ds.PersonaPlugin().sections(spec, self.tmp)[0][1]

    def test_unseeded_is_byte_for_byte_the_old_prefix(self):
        for name in ("main", "idle"):
            self.assertEqual(self.prefix(name), self.file.read_text(encoding="utf-8").strip())

    def test_chat_waits_for_the_next_generation_and_idle_is_current(self):
        self.open_up()
        self.write("你的作息", "- 早睡早起。")
        self.assertNotIn("早睡早起", self.prefix("main"))
        self.assertIn("早睡早起", self.prefix("idle"))
        XP.begin_generation(self.db)
        self.assertIn("早睡早起", self.prefix("main"))
        self.assertIn(XP.principles_text(), self.prefix("main"))  # 不會變的原則照樣在前面


class HostMerges(base.Base):
    """換代那一刻才併（這一代中途不換，不打壞快取）。"""

    def test_new_generation_merges_her_edit_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            mine = Path(tmp) / "persona.md"
            mine.write_text(TEXT, encoding="utf-8", newline="")
            XP.seed(self.db, mine)
            XP.save_preevo(self.db, Path(tmp) / "p", now=self.now)
            XP.set_option(self.db, OWNER, "persona_self_write", "on")
            self.assertTrue(XP.write_section(self.db, OWNER, "你的作息", "- 早睡早起。", now=self.now)[0])
            self.host.rotation.session = lambda b: (b, None)
            self.say("嗨", mid="m1")
            self.assertNotIn("早睡早起", XP.applied_text(self.db))
            self.host.rotation.session = lambda b: (b + "-g2", "hour")
            self.say("在嗎", mid="m2")
            self.assertIn("早睡早起", XP.applied_text(self.db))

    def test_untouched_install_stays_on_the_file(self):
        self.host.rotation.session = lambda b: (b + "-g2", "hour")
        self.say("嗨", mid="m1")
        self.assertFalse(XP.seeded(self.db))


class WatchLine(Base):
    """個性慢慢變只記下來觀察，不擋她；設定頁看得到。"""

    def setUp(self):
        super().setUp()
        self.open_up()

    def test_added_plus_deleted_in_the_last_seven_days(self):
        self.write("你的作息", "- 早起。")          # 晚睡 → 早起：刪 2 加 2
        self.assertEqual(XP.week_delta(self.db, self.now)["chars"], 4)
        self.assertEqual(XP.week_delta(self.db, self.now + 8 * 86400)["chars"], 0)

    def test_over_the_line_tells_the_admin_and_she_still_writes(self):
        self.assertIsNone(XP.health(self.db, OWNER, self.now))
        self.assertTrue(self.write("你是誰", "- " + "我" * 500)[0])
        self.assertIsNone(XP.health(self.db, OWNER, self.now))
        ok, _ = self.write("你怎麼說話", "- " + "說" * 500)
        self.assertTrue(ok)
        health = XP.health(self.db, OWNER, self.now)
        self.assertGreater(health["week_chars"], 800)
        self.assertIn("請看一下成品", health["alert"])
        self.assertTrue(self.write("你的作息", "- 還是改得動。")[0])
        rows = [r for r in self.guard() if r["rule"] == "PERSONA_WEEK"]
        self.assertTrue(rows and all(r["action"] == "observe" for r in rows))
        report = xl_selfreport.render_md(xl_selfreport.build(self.db, self.now - 7 * 86400, now=self.now))
        self.assertIn("觀察線", report)

    def test_three_everyday_changes_do_not_reach_the_line(self):
        for text in ("- 最近喜歡早起。", "- 最近喜歡早起，也喜歡下雨天。", "- 又變回夜貓子了。"):
            self.assertTrue(self.write("你的作息", text)[0])
        self.assertIsNone(XP.health(self.db, OWNER, self.now))

    def test_context_is_recorded_behind_the_scenes(self):
        line_mood.open_event(self.db, OWNER, "他說我最近比較安靜", now=self.now - 2 * 86400)
        xl_shelf.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO xl_shelf (at, url, title, source, topic, read_at) VALUES (?, 'u', 't', 's', 'x', ?)",
                            (self.now, self.now - 3600))
        ok, msg = self.write("你的作息", "- 早起。", session="idle")
        refs = json.loads(self.db.execute("SELECT trigger_refs FROM self_change_log WHERE actor='her' "
                                          "ORDER BY id DESC LIMIT 1").fetchone()[0])
        self.assertTrue(any(r.startswith("mood:") for r in refs))
        self.assertTrue(any(r.startswith("read:") for r in refs))
        self.assertIn("days:2", refs)
        self.assertIn("external:some", refs)
        self.assertNotIn("external", msg)  # 背後記，不拿來要求她

    def test_only_outside_material_is_marked(self):
        xl_shelf.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO xl_shelf (at, url, title, source, topic, read_at) VALUES (?, 'u', 't', 's', 'x', ?)",
                            (self.now, self.now - 3600))
        self.assertTrue(self.write("你的作息", "- 早起。", session="idle")[0])
        refs = json.loads(self.db.execute("SELECT trigger_refs FROM self_change_log WHERE actor='her' "
                                          "ORDER BY id DESC LIMIT 1").fetchone()[0])
        self.assertIn("external:all", refs)

    def test_setting_is_on_the_page_and_in_the_table(self):
        self.assertEqual(XP.SETTINGS["persona_weekly_delta_chars"][1:], (("400", "800", "1500"), "800"))
        self.assertIn("不擋她", XP.HINTS["persona_weekly_delta_chars"])
        self.assertIn("persona_weekly_delta_chars", settings_doc.ROWS)


class Rollback(Base):
    def test_back_to_before_and_back_again(self):
        self.open_up()
        before = SC.state_shas(SC.state_rows(self.db))[0]["persona"]
        t0 = self.now + 30
        self.now = t0 + 60
        self.write("你的作息", "- 早起。")
        self.write("你是誰", "- 我變了。")
        after = SC.state_shas(SC.state_rows(self.db))[0]["persona"]
        t1 = self.now + 30
        with mock.patch.object(SC.time, "time", return_value=t1 + 60):
            xl_selfrestore.apply(self.db, ("persona",), t0, actor="him", reason="", now=t1 + 60)
        self.assertEqual(SC.state_shas(SC.state_rows(self.db))[0]["persona"], before)
        with mock.patch.object(SC.time, "time", return_value=t1 + 120):
            xl_selfrestore.apply(self.db, ("persona",), t1, actor="him", reason="", now=t1 + 120)
        self.assertEqual(SC.state_shas(SC.state_rows(self.db))[0]["persona"], after)

    def test_what_she_wanted_also_comes_back_between_two_snapshots(self):
        """快照之後才想到的事，退回再退回去不能不見。"""
        import xl_mind
        xl_mind.init(self.db)
        first = xl_mind.add(self.db, OWNER, "want", "life", "想看一部老電影", now=self.now)
        self.open_up()
        sha = lambda: SC.state_shas(SC.state_rows(self.db))[0]["mind"]  # noqa: E731
        t0, before = self.now + 30, sha()
        xl_mind.add(self.db, OWNER, "want", "life", "想找陶藝教室的影片", now=t0 + 30, due_at=t0 + 86400)
        xl_mind.transition(self.db, OWNER, first, "done", now=t0 + 40)
        late = xl_mind.add(self.db, OWNER, "want", "life", "想整理以前的照片", now=t0 + 45)
        t1, after = t0 + 60, sha()
        xl_mind.transition(self.db, OWNER, late, "want", why="等放假", due_at=t0 + 86400 * 3, now=t1 + 10)  # 只改日期也要退得回
        for to, want, when in ((t0, before, t1 + 60), (t1, after, t1 + 120), (t0, before, t1 + 180)):
            with mock.patch.object(SC.time, "time", return_value=when):
                xl_selfrestore.apply(self.db, ("mind",), to, actor="him", reason="", now=when)
            self.assertEqual(sha(), want)


class WhatSheSeesAfterRollback(Base):
    """退回以後沒有引用被退回的內容，可是她每輪都說「我這週改了人設的作息」，
    不知道那件事已經退回了；心事那一筆顯示成程式的原始格式「None → {'kind': 'w…」，她只好說「被截掉了」。"""

    def setUp(self):
        super().setUp()
        import xl_mind
        xl_mind.init(self.db)
        self.open_up()
        self.t0 = self.now + 30
        self.now = self.t0 + 60
        self.write("你的作息", "- 早起。")
        self.want = xl_mind.add(self.db, OWNER, "want", "life", "想找陶藝教室的影片", now=self.now)
        self.t1 = self.now + 30

    def back(self, to, when, systems=("persona", "mind")):
        with mock.patch.object(SC.time, "time", return_value=when):
            xl_selfrestore.apply(self.db, systems, to, actor="him", reason="", now=when)
        return when + 5

    def lines(self, now):
        import xl_idle
        return xl_idle.chat_facts(self.db, OWNER, now)

    def test_what_she_wanted_reads_like_her_words(self):
        text = self.lines(self.t1)
        self.assertIn("想找陶藝教室的影片", text)
        self.assertIn("作息", text)
        self.assertNotIn("None", text)
        self.assertNotIn("{", text)
        self.assertNotIn("退回", text)

    def test_after_a_rollback_the_changes_no_longer_count_and_she_knows_why(self):
        text = self.lines(self.back(self.t0, self.t1 + 60))
        self.assertNotIn("這週我改了", text)
        self.assertNotIn("陶藝", text)
        self.assertIn("退回", text)
        self.assertIn("人設", text)
        self.assertIn("心事", text)
        self.assertNotIn("persona", text)
        self.assertEqual(XP.week_delta(self.db, self.t1 + 65)["edits"], 0)

    def test_undoing_the_rollback_makes_them_count_again(self):
        self.back(self.t0, self.t1 + 60)
        text = self.lines(self.back(self.t1, self.t1 + 120))
        self.assertIn("這週我改了", text)
        self.assertIn("想找陶藝教室的影片", text)
        self.assertIn("又拿回來了", text)
        self.assertNotIn("不算數", text)

    def test_only_the_rolled_back_system_is_taken_out(self):
        text = self.lines(self.back(self.t0, self.t1 + 60, ("persona",)))
        self.assertNotIn("這週我改了", text)
        self.assertIn("想找陶藝教室的影片", text)

    def test_finishing_something_says_what_it_was(self):
        import xl_mind
        xl_mind.transition(self.db, OWNER, self.want, "done", now=self.t1 + 1)
        text = self.lines(self.t1 + 2)
        self.assertIn("想找陶藝教室的影片", text)
        self.assertNotIn("state", text)


class SnapshotsWork(Base):
    """以前每日快照一列都沒有。兩個原因：沒有任何地方叫每日快照；
    而且 xl_idle 和 xl_links 各建一張同名不同欄位的 xl_links，快照一碰就丟錯。兩個都要好，退回才有東西可退。"""

    def old_live_table(self):
        with self.db:
            self.db.execute("CREATE TABLE xl_links (url TEXT PRIMARY KEY, at REAL NOT NULL, read_at REAL)")
            self.db.execute("INSERT INTO xl_links VALUES ('https://a.example/1', ?, NULL)", (NOW,))
        SC.init(self.db)

    def test_either_module_first_both_tables_end_up_right(self):
        for first in (xl_idle.init, xl_links.init):
            with self.subTest(first=first.__module__):
                self.db.execute("DROP TABLE IF EXISTS xl_links")
                self.db.execute("DROP TABLE IF EXISTS xl_shared_links")
                self.old_live_table()
                first(self.db)
                xl_idle.init(self.db)
                xl_links.init(self.db)
                self.assertEqual(xl_idle.unread_links(self.db, now=NOW + 60), ["https://a.example/1"])
                xl_links.save(self.db, OWNER, [("mind:1", "bond:1", "看海和放空是同一件事")], now=NOW)
                self.assertEqual(len(xl_links.state(self.db)), 1)
                self.assertTrue(SC.snapshot(self.db, now=NOW))

    def test_snapshot_survives_before_the_move(self):
        self.old_live_table()
        self.assertTrue(SC.snapshot(self.db, now=NOW))

    def test_one_a_day(self):
        self.assertIsInstance(SC.daily_snapshot(self.db, NOW), int)
        self.assertEqual(SC.daily_snapshot(self.db, NOW + 3600), "already")
        self.assertIsInstance(SC.daily_snapshot(self.db, NOW + 86400), int)

    def test_live_database_also_keeps_a_file(self):
        self.assertIsNone(SC.snapshot_dir(self.db))
        (self.tmp / "runtime" / "phone").mkdir(parents=True)
        db = sqlite3.connect(str(self.tmp / "runtime" / "phone" / "line.sqlite3"))
        self.addCleanup(db.close)
        SC.daily_snapshot(db, NOW)
        files = sorted(p.name for p in (self.tmp / "runtime" / "selfchange-snapshots" / "20261221").iterdir())
        self.assertEqual([f.split(".")[-1] for f in files], ["json", "sha256"])

    def test_nightly_takes_it(self):
        src = raw(Path(XP.__file__).with_name("line_nightly.py"))
        self.assertLess(src.index('step("self_snapshot"'), src.index('step("core_version"'))


class Tool(Base):
    def call(self, role="chat", **args):
        reply = mylog_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "who_i_am", "arguments": args}}, str(self.path), role)
        return reply["result"]["content"][0]["text"], bool(reply["result"].get("isError"))

    def test_reads_while_writing_is_still_closed(self):
        text, err = self.call()
        self.assertFalse(err)
        for word in ("不會變的原則", "鎖住", "你是誰", "你的作息"):
            self.assertIn(word, text)
        text, _ = self.call(action="read", section="你的作息")
        self.assertIn("晚睡", text)
        text, err = self.call(action="write", section="你的作息", text="- 早起。")
        self.assertTrue(err)
        self.assertIn("還沒開放", text)

    def test_writes_and_sees_her_week(self):
        self.open_up()
        for role in ("chat", "idle"):
            text, err = self.call(role, action="write", section="你的作息", text=f"- 早起（{role}）。", why="想試試")
            self.assertFalse(err, text)
        self.assertIn("idle", self.body("你的作息"))
        row = self.db.execute("SELECT actor, session, reason_her FROM self_change_log WHERE system='persona' "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row, ("her", "idle", "想試試"))
        text, _ = self.call(action="week")
        self.assertIn("你的作息", text)

    def test_locked_one_says_so(self):
        self.open_up()
        text, err = self.call(action="write", section="不會變的原則", text="x")
        self.assertTrue(err)
        self.assertIn("原則", text)


class SheSeesIt(Base):
    def test_week_line_in_both_sessions(self):
        self.open_up()
        now = time.time()
        self.assertNotIn("自己的人設", xl_idle.chat_facts(self.db, OWNER, now))
        self.write("你的作息", "- 早起。", now=now - 60)
        for text in (xl_idle.chat_facts(self.db, OWNER, now), xl_idle.more_facts(self.db, OWNER, now)):
            self.assertRegex(str(text), r"這週我改了自己的人設 \d+ 字（你的作息）")


if __name__ == "__main__":
    unittest.main()

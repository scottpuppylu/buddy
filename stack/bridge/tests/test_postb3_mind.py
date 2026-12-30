"""

原因：她在心事帳收掉的事，排程那筆沒跟著收，到期後每分鐘把她叫醒；叫醒時的事實又把那件事折成一行標題；
醒來只看得到 5 件、沒有編號和進度；第 30 件以後用文字收不掉；放下的理由沒存；閒時改的都記成聊天。
只給事實，不擋、不催、不替她關掉任何一件。
"""
import asyncio
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))

import line_idle  # noqa: E402
import line_ownlife  # noqa: E402
import line_reachout  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_reach  # noqa: E402

OWNER = "U-owner"
HOUR = 3600.0


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "line.sqlite3"
        self.db = sqlite3.connect(str(self.path))
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('discord', ?)", (OWNER,))
        self.db.commit()
        for init in (xl_idle.init, line_reachout.init, line_ownlife.init, xl_mind.init, xl_reach.init):
            init(self.db)
        self.now = time.time()

    def tool(self, name, role="idle", **args):
        res = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                               self.path, role)["result"]
        return res["isError"], res["content"][0]["text"]

    def state(self, item_id):
        return xl_mind._latest_row(self.db, item_id)["state"]

    def sched(self):
        return [r[0] for r in self.db.execute("SELECT status FROM life_sched ORDER BY id")]

    def old_pile(self, n=80):
        """退役模組留下的那一批：都是想做／生活，日子很久。"""
        for i in range(n):
            self.db.execute(
                "INSERT INTO xl_mind (owner, at, kind, domain, what, why, refs, state, src, day) "
                "VALUES (?, ?, 'want', 'life', ?, '', '[]', 'want', 'lifeself_carry', '')",
                (OWNER, self.now - (12 * 24 + i) * HOUR, f"舊事{chr(0x4e00 + i * 7)}{chr(0x5e00 + i * 11)}{chr(0x6e00 + i * 13)}"))
        self.db.commit()


class ClosingIsClosing(Base):
    """她收掉一件事，排程那筆也收；同一件到期的事只提前叫醒她一次。"""

    def later(self, what="回頭看那篇貓咪文章", minutes=60):
        err, text = self.tool("mind_note", action="later", what=what, later_minutes=minutes)
        self.assertFalse(err, text)
        return xl_mind.active(self.db, OWNER)[0]["id"]

    def test_done_drop_doing_close_the_schedule(self):
        for action, status in (("done", "done"), ("drop", "dropped"), ("doing", "dropped")):
            with self.subTest(action):
                self.db.execute("DELETE FROM life_sched")
                self.db.execute("DELETE FROM xl_mind")
                self.db.commit()
                item = self.later()
                self.assertEqual(self.sched(), ["open"])
                self.assertFalse(self.tool("mind_note", action=action, item_id=item, why="看完了")[0])
                self.assertEqual(self.sched(), [status])

    def test_reopening_a_finished_one_says_it_was_finished(self):
        # 例：兩天前做完、也跟他講過的事，她查到後順手改回「正在做」，回他「還沒查到」
        item = xl_mind.add(self.db, OWNER, "promise", "chat", "幫他查那部港片", now=self.now)
        self.tool("mind_note", action="done", item_id=item, why="跟他說了是哪一部，他說對")
        err, text = self.tool("mind_note", action="doing", item_id=item, why="再找一次")
        self.assertFalse(err, text)  # 要重做是她的事，照改
        self.assertIn("本來已經做完了", text)
        self.assertIn("跟他說了是哪一部，他說對", text)
        fresh = xl_mind.add(self.db, OWNER, "want", "life", "看那篇長文", now=self.now)
        for action in ("doing", "done"):
            self.assertNotIn("本來已經", self.tool("mind_note", action=action, item_id=fresh, why="看了")[1])

    def test_later_again_moves_the_time(self):
        item = self.later()
        self.assertFalse(self.tool("mind_note", action="later", item_id=item, later_minutes=300, why="還在忙")[0])
        rows = self.db.execute("SELECT status, due FROM life_sched ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], ["dropped", "open"])
        self.assertAlmostEqual(rows[1][1], time.time() + 300 * 60, delta=30)

    def test_other_schedules_untouched(self):
        """聊天裡答應他的、別件稍後的事、提醒，都不會被一起收掉。"""
        item = self.later()
        self.later("晚點查颱風有沒有來")
        xl_reach.add_sched(self.db, OWNER, self.now + HOUR, "回頭看那篇貓咪文章", source="chat", now=self.now)
        self.tool("mind_note", action="done", item_id=item, why="看完了")
        self.assertEqual(self.sched(), ["done", "open", "open"])

    def test_same_sentence_in_two_domains_closes_only_its_own(self):
        """排程記的是哪一件心事，不是哪一句話。"""
        ids = [xl_mind.record_later(self.db, OWNER, "看那部紀錄片", m, domain=d) for d, m in (("life", 60), ("work", 90))]
        self.assertEqual(self.sched(), ["open", "open"])
        self.tool("mind_note", action="done", item_id=ids[0], why="看完了")
        self.assertEqual(self.sched(), ["done", "open"])
        self.tool("mind_note", action="later", item_id=ids[1], later_minutes=300, why="還沒空")  # 改過時間以後還是認得
        self.assertEqual(self.sched(), ["done", "dropped", "open"])
        self.tool("mind_note", action="drop", item_id=ids[1], why="不想看了")
        self.assertEqual(self.sched(), ["done", "dropped", "dropped"])

    def test_schedules_from_before_the_number_still_close(self):
        """更新前排好的那些沒有編號：用同一句＋同一個時間認。"""
        ids = [xl_mind.record_later(self.db, OWNER, "看那部紀錄片", m, domain=d) for d, m in (("life", 60), ("work", 90))]
        with self.db:
            self.db.execute("UPDATE life_sched SET source='xl_mind'")
        self.tool("mind_note", action="done", item_id=ids[1], why="看完了")
        self.assertEqual(self.sched(), ["open", "done"])

    def test_due_promise_wakes_early_once(self):
        now = datetime.datetime(2026, 12, 12, 15, 30)
        stamp = now.timestamp()
        xl_reach.add_sched(self.db, OWNER, stamp - 60, "等等跟你說結果", now=stamp - HOUR)
        host = mock.Mock()
        bodies = []

        async def wake(body):
            bodies.append(body)
            return {"ok": True, "tools_called": [], "text": ""}
        host.wake = wake
        sched = mock.Mock(db=self.db, idle_host=host, webui=None, spec=["db", "idle_host", "webui", "care"])
        sched.care.owner.return_value = OWNER
        with mock.patch.object(xl_idle, "spend_check", return_value=(True, "")), \
                mock.patch.object(xl_idle, "asleep", return_value=False), \
                mock.patch.object(xl_idle, "gaming", return_value=False), \
                mock.patch.object(line_idle, "_standby", return_value=False), \
                mock.patch.object(line_idle, "_note_reading"):
            xl_idle.state_set(self.db, "next_at", stamp + 1e9)
            self.assertTrue(asyncio.run(line_idle.run_once(sched, now)).startswith("woke"))
            xl_idle.state_set(self.db, "next_at", stamp + 40 * 60)
            for minute in range(1, 31):  # 修之前：每一分鐘都醒
                got = asyncio.run(line_idle.run_once(sched, now + datetime.timedelta(minutes=minute)))
                self.assertEqual(got, "not_due")
            got = asyncio.run(line_idle.run_once(sched, now + datetime.timedelta(minutes=41)))
            self.assertTrue(got.startswith("woke"))
            # 新的一件到了，照樣馬上醒
            xl_idle.state_set(self.db, "next_at", stamp + 1e9)
            xl_reach.add_sched(self.db, OWNER, stamp + 45 * 60, "晚點跟你講那部電影", now=stamp)
            got = asyncio.run(line_idle.run_once(sched, now + datetime.timedelta(minutes=46)))
            self.assertTrue(got.startswith("woke"))
        bodies = [b for b in bodies if not b["facts"].startswith(xl_idle.ASK_HEAD)]  # 收尾問下次幾點的不算醒來
        self.assertEqual(len(bodies), 3)
        for body in bodies:  # 還沒說的那件，每次平常醒來都還看得到
            self.assertIn("我答應他「等等跟你說結果」", body["facts"])
        self.assertEqual(self.sched(), ["open", "open"])  # 程式沒有替她收


class SheCanSeeIt(Base):
    def test_due_promise_is_near_the_top(self):
        """修之前：放在最後一段，事實一長就先被折成「1 項（只帶標題）」，被叫醒卻看不到是哪件。"""
        self.old_pile()
        long = [("很長的一段", ["字" * 100] * 11)]
        facts = xl_idle.wake_facts(self.db, OWNER, self.now, due=["我答應他「結果」"])
        self.assertLess(facts.index("我答應他「結果」"), facts.index("我手上的事"))
        self.assertIn("我答應他「結果」", xl_idle.fit([("現在", ["x"]), ("答應他的事", ["我答應他「結果」"])] + long, 300))

    def test_open_things_have_id_state_progress_and_total(self):
        self.old_pile()
        item = xl_mind.add(self.db, OWNER, "want", "life", "寫一篇颱風天的小故事", why="那天的雨聲很好聽",
                           now=self.now - 3 * 24 * HOUR)
        xl_mind.transition(self.db, OWNER, item, "doing", session="idle", now=self.now - 2 * 24 * HOUR)
        self.assertFalse(self.tool("now_doing", text="故事寫到第二段，停在開窗那裡", item_id=item)[0])
        lines = xl_idle._mind_lines(self.db, OWNER, 5, stamp=self.now)
        mine = next(x for x in xl_idle._mind_lines(self.db, OWNER, 100, stamp=self.now) if "颱風天的小故事" in x)  # 擺出來的 5 件是抽的，看鐘點
        for want in (f"id={item}）", "正在做", f"{datetime.datetime.fromtimestamp(self.now - 3 * 24 * HOUR):%m/%d} 記的", "動過 1 次", "停在開窗那裡", "那天的雨聲很好聽"):
            self.assertIn(want, mine)
        self.assertIn("另外還有 76 件", lines[-1])
        self.assertIn("我手上還沒做完的事", xl_idle.more_facts(self.db, OWNER, self.now))

    def test_old_ones_take_turns(self):
        """同一批舊事不每次重複：不同時間醒來露出的舊事不一樣。"""
        self.old_pile()
        seen = {tuple(x for x in xl_idle._mind_lines(self.db, OWNER, 5, stamp=self.now + h * HOUR)) for h in range(6)}
        self.assertGreaterEqual(len(seen), 5)

    def test_few_things_no_tail(self):
        xl_mind.add(self.db, OWNER, "want", "life", "想看海", now=self.now)
        lines = xl_idle._mind_lines(self.db, OWNER, 5, stamp=self.now)
        self.assertEqual(len(lines), 1)
        self.assertNotIn("另外還有", lines[0])

    def test_now_doing_links_itself_when_clear(self):
        item = xl_mind.add(self.db, OWNER, "want", "life", "寫一篇颱風天的小故事", now=self.now - HOUR)
        self.tool("now_doing", text="在寫一篇颱風天的小故事，剛起頭")
        self.assertIn("剛起頭", "".join(xl_idle._mind_lines(self.db, OWNER, 5, stamp=self.now + 5)))
        self.tool("now_doing", text="滑 IG 看貓")
        self.assertNotIn("看貓", "".join(xl_idle._mind_lines(self.db, OWNER, 5, stamp=self.now + 9)))
        self.assertEqual(self.state(item), "want")  # 程式只連起來，不替她改狀態

    def test_list_shows_everything(self):
        self.old_pile(40)
        err, text = self.tool("mind_note", action="list")
        self.assertFalse(err)
        self.assertIn("40 件", text)
        self.assertEqual(sum(self.tool("mind_note", action="list", page=p)[1].count("mind_note 用 id=") for p in (1, 2)), 40)
        name = xl_mind.active(self.db, OWNER, limit=99)[35]["what"]
        self.assertIn(name, self.tool("mind_note", action="list", what=name)[1])

    def test_quiet_words_kept(self):
        xl_mind.add(self.db, OWNER, "worry", "chat", "他的體檢報告還沒出來", now=self.now - 5 * 24 * HOUR)
        line = xl_idle._mind_lines(self.db, OWNER, 5, stamp=self.now)[0]
        self.assertIn("擔心", line)
        self.assertIn("5 天沒動靜", line)


class SheCanMoveIt(Base):
    def test_text_reaches_beyond_thirty_and_across_domains(self):
        self.old_pile()
        rows = xl_mind.active(self.db, OWNER, limit=200)
        for index, action, state in ((70, "done", "done"), (60, "drop", "dropped"), (50, "doing", "doing"), (40, "later", "later")):
            with self.subTest(action):
                err, text = self.tool("mind_note", action=action, what=rows[index]["what"], why="想了一下")
                self.assertFalse(err, text)
                self.assertEqual(self.state(rows[index]["id"]), state)
        total = self.db.execute("SELECT COUNT(*) FROM xl_mind WHERE supersedes IS NULL").fetchone()[0]
        self.assertEqual(total, 80)  # 沒有另開一筆

    def test_reason_and_session_are_kept(self):
        item = xl_mind.add(self.db, OWNER, "want", "life", "學做奶油濃湯", now=self.now)
        self.tool("mind_note", action="drop", what="學做奶油濃湯", why="發現我其實比較想畫圖")
        row = self.db.execute("SELECT session, reason_her FROM self_change_log WHERE system='mind' ORDER BY id DESC").fetchone()
        self.assertEqual(row, ("idle", "發現我其實比較想畫圖"))
        self.assertEqual(self.state(item), "dropped")
        self.tool("mind_note", role="chat", what="想看海")
        self.assertEqual(self.db.execute("SELECT session FROM self_change_log WHERE system='mind' ORDER BY id DESC").fetchone()[0], "chat")

    def test_several_ids_at_once(self):
        self.old_pile(5)
        ids = [r["id"] for r in xl_mind.active(self.db, OWNER)][:3]
        err, text = self.tool("mind_note", action="drop", item_ids=ids, why="那時候想的，現在不想了")
        self.assertFalse(err, text)
        self.assertEqual([self.state(i) for i in ids], ["dropped"] * 3)
        self.assertEqual(len(xl_mind.active(self.db, OWNER)), 2)

    def test_one_bad_number_changes_nothing(self):
        """修之前前兩件先收掉了，才在第三個編號出錯。"""
        self.old_pile(3)
        a, b, c = (r["id"] for r in xl_mind.active(self.db, OWNER))
        other = xl_mind.add(self.db, "U-else", "want", "life", "別人的事", now=self.now)
        rows = self.db.execute("SELECT COUNT(*) FROM xl_mind").fetchone()[0]
        for bad in ("abc", None, 99999, other, [a]):
            with self.subTest(str(bad)):
                err, text = self.tool("mind_note", action="drop", item_ids=[a, b, bad], why="不想了")
                self.assertTrue(err)
                self.assertIn("都還沒動", text)
                self.assertIn(str(bad), text)
                self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_mind").fetchone()[0], rows)
        err, text = self.tool("mind_note", action="drop", item_ids=[a, str(b), a], why="不想了")  # 重複寫同一件只算一次
        self.assertFalse(err, text)
        self.assertIn("2 條", text)
        self.assertEqual([self.state(i) for i in (a, b, c)], ["dropped", "dropped", "want"])

    def test_vague_words_do_not_close_unrelated(self):
        """只打兩三個字、對到好幾件不同的事：照實列出來，不會一次全標成做完。"""
        for what in ("找時間自己剪一支貓咪影片", "問他小時候看過哪些貓咪影片", "查那段配樂出自哪部貓咪影片"):
            xl_mind.add(self.db, OWNER, "want", "life", what, now=self.now)
        self.db.commit()
        n = len(xl_mind.active(self.db, OWNER))
        err, text = self.tool("mind_note", action="done", what="貓咪影片")
        self.assertIn("mind_note 用 id=", text)
        self.assertEqual(len(xl_mind.active(self.db, OWNER)), n)

    def test_still_not_done_without_item(self):
        err, text = self.tool("mind_note", action="done", what="幫他把相簿備份到雲端")
        self.assertTrue(err)
        self.assertIn("沒標做完", text)


class SimilarIsNotSame(Base):
    """很像但不同的兩件事不准當成同一件。編號或整句一樣才直接動，其他的列編號讓她挑。"""
    A, B = "幫他查明天去台北的高鐵", "幫他查明天去台南的高鐵"

    def open_whats(self):
        return sorted(r["what"] for r in xl_mind.active(self.db, OWNER, limit=99))

    def test_later_on_a_similar_one_opens_its_own(self):
        for what, minutes in ((self.A, 60), (self.B, 300)):
            err, text = self.tool("mind_note", action="later", what=what, later_minutes=minutes)
            self.assertFalse(err, text)
        self.assertEqual(self.open_whats(), sorted([self.A, self.B]))
        self.assertEqual(self.sched(), ["open", "open"])  # 修之前：B 蓋掉 A 的時間，A 就不會再叫她
        self.assertIn("很像", text)
        self.assertIn(self.A, text)  # 說有很像的，真的是同一件她自己改得到

    def test_later_with_the_same_sentence_moves_the_time(self):
        for minutes in (60, 300):
            self.tool("mind_note", action="later", what=self.A, later_minutes=minutes, why="還沒空")
        self.assertEqual(self.open_whats(), [self.A])
        self.assertEqual(self.sched(), ["dropped", "open"])

    def test_closing_a_similar_one_only_lists_it(self):
        item = xl_mind.add(self.db, OWNER, "promise", "chat", self.A, now=self.now)
        for action in ("done", "drop", "doing"):
            with self.subTest(action):
                err, text = self.tool("mind_note", action=action, what=self.B)
                self.assertTrue(err)
                self.assertIn(f"id={item}）", text)
                self.assertEqual(self.state(item), "want")
        self.assertFalse(self.tool("mind_note", action="done", what=self.A, why="查到了")[0])
        self.assertEqual(self.state(item), "done")

    def test_read_later_keeps_both(self):
        for what in (self.A, self.B):
            self.tool("read_later", what=what)
        self.assertEqual(self.open_whats(), sorted([self.A, self.B]))

    def test_after_turn_only_adds_and_never_closes(self):
        """收掉一件事由她說：聊完之後那次整理就算寫「做了」，也不動她的事。"""
        a = xl_mind.add(self.db, OWNER, "promise", "chat", self.A, now=self.now)

        async def ask(_system, _user):
            return json.dumps({"rows": [{"k": "他交代的", "t": self.A, "q": "嗯", "how": "做了"}]}, ensure_ascii=False)
        asyncio.run(xl_mind.extract_after_turn(self.db, None, OWNER, "嗯", "好", now=self.now, ask_fn=ask))
        self.assertEqual(self.state(a), "want")


class SheKnowsWhy(Base):
    """他問「為什麼」，她翻得到自己當時寫的理由，而且就是帳上那句。"""

    def ask(self, **args):
        return self.tool("my_log", role="chat", **args)[1]

    def test_reasons_are_found(self):
        self.tool("now_doing", text="去畫一隻橘貓", why="早上看到他說想養貓")
        self.tool("say_to_him", text="我畫了一隻貓", why="想讓他今天開心一點")
        got = self.ask(kind="decide", limit=20)
        for want in ("去畫一隻橘貓", "早上看到他說想養貓", "我畫了一隻貓", "想讓他今天開心一點"):  # 滑 IG 的理由在 test_social_hand
            self.assertIn(want, got)
        xl_mind.add(self.db, OWNER, "want", "life", "學做奶油濃湯", now=self.now)
        self.tool("mind_note", action="drop", what="學做奶油濃湯", why="比較想畫圖")
        self.assertIn("比較想畫圖", self.ask(kind="mind", query="奶油濃湯"))

    def test_no_reason_is_not_invented(self):
        self.tool("now_doing", text="發呆看雨")
        got = self.ask(kind="decide")
        self.assertIn("發呆看雨", got)
        self.assertNotIn("因為", got)

    def test_not_copied_into_memory(self):
        import line_selfmem  # noqa: PLC0415
        self.tool("now_doing", text="去畫一隻橘貓", why="想畫")
        self.assertFalse([r for r in line_selfmem.pending(self.db, OWNER) if "橘貓" in r[2]])


class ThroughTheRealPipe(Base):
    """真的起一個 MCP 子程序（和引擎同一條 stdio）：她改自己、跟他要東西，工具用得到、寫得進去。"""

    def call(self, role, *calls):
        lines = [{"jsonrpc": "2.0", "id": i, "method": m, "params": p} for i, (m, p) in enumerate(calls, 1)]
        env = {**os.environ, "GUARD_EVENTS_LOG": str(self.path.with_name("guard.jsonl")), "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-X", "utf8", str(BRIDGE / "mylog_mcp.py"), "--db", str(self.path), "--role", role],
                             input="\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n",
                             capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, check=False,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return [json.loads(x)["result"] for x in out.stdout.splitlines()]

    def test_who_i_am_and_ask_him(self):
        import xl_persona  # noqa: PLC0415
        persona = self.path.with_name("persona.md")
        persona.write_text("# 小星\n\n開頭。\n\n## 個性\n\n安靜。\n\n## 說話\n\n短句。\n", encoding="utf-8")
        with mock.patch.object(xl_persona, "PERSONA", persona), \
                mock.patch.object(xl_persona, "PREEVO_DIR", self.path.with_name("preevo")), \
                mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": str(self.path.with_name("guard.jsonl"))}):
            ok, msg = xl_persona.save_preevo(self.db, now=self.now)
            self.assertTrue(ok, msg)
            xl_persona.set_option(self.db, OWNER, "persona_self_write", "on")
        for role in ("idle", "chat"):
            with self.subTest(role):
                word = f"安靜，但下雨天會變得很多話（{role}）。"
                listed, wrote, asked = self.call(
                    role, ("tools/list", {}),
                    ("tools/call", {"name": "who_i_am", "arguments": {"action": "write", "section": "個性", "text": word, "why": "我發現的"}}),
                    ("tools/call", {"name": "ask_him", "arguments": {"action": "ask", "what": f"想要一本素描本 {role}", "why": "想畫貓"}}))
                self.assertLessEqual({"who_i_am", "ask_him", "mind_note", "now_doing"}, {t["name"] for t in listed["tools"]})
                self.assertFalse(wrote["isError"], wrote)
                self.assertFalse(asked["isError"], asked)
                self.assertIn(word, "".join(b for _k, _t, b in xl_persona._rows(self.db)))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM self_change_log WHERE system='persona' AND actor='her'").fetchone()[0], 2)
        self.assertGreaterEqual(self.db.execute("SELECT COUNT(*) FROM xl_want").fetchone()[0], 2)
        got = self.tool("my_log", role="chat", kind="decide", limit=20)[1]
        self.assertIn("我發現的", got)


if __name__ == "__main__":
    unittest.main()

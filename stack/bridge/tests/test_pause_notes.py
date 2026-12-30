"""「這段先不要記」：按下去真的不記，關掉就恢復，重開照舊；畫面上說的和做的一樣。
真的 app.enqueue、XlChannel、xl_host.Host、交件匣、封存庫和她的工具（mylog_mcp）；大腦是假的，全部在暫存裡。"""
import asyncio
import os
import sqlite3
import threading
import time
import types
import unittest
from unittest import mock

import app
import her_log
import line_care
import line_deliver
import line_idle
import line_memory
import line_schedule
import line_web_panel
import mylog_mcp
import pause_notes
import web_chat
import web_pages
import xl_after
import xl_channel
import xl_handoff
import xl_host
import xl_rethink
import xl_sqlite
import xl_turn
from tests.test_web_chat import Case, hers

ON, ON2, OFF = "河馬暗號一", "河馬暗號二", "長頸鹿暗號"


def texts(path):
    """一個資料庫裡每張表的每一格字：[(表, 字)]。"""
    db = sqlite3.connect(path)
    try:
        names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%'")]
        return [(name, str(cell)) for name in names for row in db.execute(f'SELECT * FROM "{name}"') for cell in row if isinstance(cell, (str, bytes))]
    finally:
        db.close()


class PauseCase(Case):
    async def asyncSetUp(self):
        self.store = None
        await super().asyncSetUp()
        self.path = os.path.join(self.folder, "line.sqlite3")
        self.store = pause_notes.Store(self.db, lambda: self.owner)
        for patch in (mock.patch.dict(app.STANDBY, {"store": self.store}), mock.patch.object(line_deliver, "STANDBY_ON", app.standby_active),
                      mock.patch.object(her_log, "SWITCH", app.standby_active)):
            patch.start()
            self.addCleanup(patch.stop)
        her_log.publish_standby(self.db, self.owner)
        self.live.hooks["pause"] = app.standby_store
        self.steps = {name: step for name, step in app.xl_after_steps(self.db, types.SimpleNamespace(context=self.archive)).items()
                      if name in ("archive", "inner", "shared")}   # 另外兩步要叫模型
        self.said = []
        self.answer = self.think

    @property
    def live(self):
        return web_chat.RUN["live"]

    def host_on(self):
        """和真的一樣：xl-host 和 bridge 開同一個資料庫檔。"""
        self.hostdb = xl_sqlite.connect(os.path.join(self.folder, "line.sqlite3"))
        self.addCleanup(self.hostdb.close)
        turn = xl_turn.TurnFlow(db=self.hostdb, after_answer=xl_after.Writer(self.hostdb))
        self.host = xl_host.Host(self.brain, db=self.hostdb, owner_ids=[self.owner], turn=turn)
        self.host.busy_delay = 0.01
        self.host.start()
        self.late.host = xl_channel.LocalHost(self.host)

    def tool(self, name, **args):
        got = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, self.path, "chat")
        return got["result"]["content"][0]["text"]

    def think(self, turn):
        """假大腦：每一輪都想把他說的寫進心事和日記，再照著回一句。"""
        line = next((word for word in (ON, ON2, OFF) if word in str(turn["prompt"]).rsplit("【這句】", 1)[-1]), "")
        if line:
            self.said.append((line, self.tool("mind_note", action="add", kind="care", what=f"他說{line}", why="他剛說的"),
                              self.tool("diary", action="append", day="today", text=f"今天他說{line}")))
        return f"聽到{line or '了'}"

    async def talk(self, ident, text):
        await self.send(ident, text)
        await self.until(lambda rows: any(row["text"] == f"聽到{text}" for row in rows))
        for _ in range(200):   # 交件匣是回完才寫的
            if not self.db.execute("SELECT 1 FROM jobs WHERE status IN ('xl', 'queued', 'running')").fetchone():
                break
            await asyncio.sleep(0.02)
        await xl_after.drain_once(self.db, self.steps)

    async def pause(self, on):
        status, got = await self.ask("/talk/api/pause", on=on)
        self.assertEqual(status, 200)
        return got["pause"]

    def kept(self, word):
        """這個字留在哪幾張表。"""
        return sorted({table for name in os.listdir(self.folder) if name.endswith(".sqlite3")
                       for table, text in texts(os.path.join(self.folder, name)) if word in text})


class Pause(PauseCase):
    async def test_nothing_while_on_and_one_after_off(self):
        self.assertTrue((await self.pause(True))["on"])
        await self.talk("aaaa-0001", ON)
        await self.talk("aaaa-0002", ON2)
        self.assertEqual(len(self.said), 2)
        for _line, mind, diary in self.said:
            self.assertEqual((mind, diary), ("現在先不記。", "現在先不記。"))
        self.assertFalse(line_deliver.allow_proactive(self.db, self.owner)[0])   # 主動訊息
        self.assertEqual(line_idle._standby(self.owner), True)   # noqa: SLF001 - 不醒
        self.assertFalse((await self.pause(False))["wrapping"])
        await self.talk("aaaa-0003", OFF)
        self.assertEqual((self.kept(ON), self.kept(ON2)), ([], []))
        archived = [row[0] for row in self.archive.db.execute("SELECT content FROM archive ORDER BY ts, rowid")]
        self.assertEqual(archived, [OFF, f"聽到{OFF}"])
        self.assertNotIn("先不記", "".join(self.said[-1]))
        self.assertEqual(self.db.execute("SELECT count(*) FROM xl_mind").fetchone()[0], 1, self.said[-1])
        self.assertEqual(self.db.execute("SELECT text FROM xl_diary").fetchall()[0][0], f"今天他說{OFF}")
        self.assertEqual(self.db.execute("SELECT count(*) FROM xl_after").fetchone()[0], 1)
        self.assertTrue(line_deliver.allow_proactive(self.db, self.owner)[0])
        self.assertEqual(self.db.execute("SELECT count(*) FROM proactive_log").fetchone()[0], 0)
        self.assertEqual([row["text"] for row in await self.rows()], [OFF, f"聽到{OFF}"])   # 聊天頁上那段也清掉了

    async def test_none_of_her_own_tools_can_keep_it(self):
        """她每一樣會記東西的工具都拿這一句去試：資料庫裡找不到。"""
        await self.pause(True)
        def fill(name, field):
            kind = field.get("type")
            if field.get("enum"):
                return next((one for one in field["enum"] if one in ("add", "append", "set")), field["enum"][0])
            return {"integer": 1, "number": 1, "boolean": True, "array": [ON], "object": {}}.get(kind, ON)
        tools = mylog_mcp.handle({"id": 1, "method": "tools/list"}, self.path, "chat")["result"]["tools"]
        self.assertGreater(len(tools), 20)
        said = {tool["name"]: self.tool(tool["name"], **{name: fill(name, field) for name, field in tool["inputSchema"]["properties"].items()}) for tool in tools}
        self.assertEqual(self.kept(ON), [], said)
        for name in ("diary", "mind_note", "bond_note", "reminder", "memory_change"):
            self.assertRegex(said[name], "現在.*先不", name)

    async def test_other_processes_know_at_once(self):
        """她的工具是另一個行程，沒掛開關，只看公布的那一份：按下去那一刻就要是新的。"""
        with mock.patch.object(her_log, "SWITCH", None):
            for on, said in ((True, "on"), (False, "off")):
                await self.pause(on)
                self.assertEqual(her_log.standby_state(self.db, self.owner), said)

    async def test_her_note_between_talks_is_not_stored(self):
        """開著時剛好要換一段新的對話：便條只帶過去，不進 xl_handoff。"""
        for paused, stored in ((True, 0), (False, 1)):
            with mock.patch.object(self.host, "_write_note", lambda *_a, **_k: (f"他說{ON}", [], "self")), mock.patch.object(xl_handoff, "add") as add:
                self.host._make_note({"request_id": "r", "paused": paused}, xl_host.MAIN_SESSION, "long")   # noqa: SLF001
            self.assertEqual(add.call_count, stored)

    async def test_what_he_adds_himself_waits_too(self):
        """他自己打指令記一條、設提醒、設到價：說了不進記憶、不設提醒，就都先不存。"""
        web = types.SimpleNamespace(memories=mock.AsyncMock(return_value=[]))
        now = line_schedule.now_taipei()
        await self.pause(True)
        with mock.patch.object(line_memory, "remember", mock.AsyncMock(return_value={"id": "m1"})) as saved:
            self.assertEqual(await app.memory_panel(web, "remember " + ON, card=False), pause_notes.HOLD)
            self.assertEqual(await line_schedule.add_reminder(self.db, None, "line", self.owner, "明天八點 倒垃圾", now), pause_notes.HOLD)
            self.assertEqual(await line_care.add_alert(self.db, None, "line", self.owner, "台積電", "above", 2400), pause_notes.HOLD)
            saved.assert_not_called()
            await self.pause(False)
            self.assertIn("已記住", await app.memory_panel(web, "remember " + OFF, card=False))
            saved.assert_awaited_once()

    async def test_it_stays_on_after_a_restart(self):
        await self.pause(True)
        await self.talk("aaaa-0001", ON)
        await self.live_off()
        await asyncio.to_thread(self.host.stop)
        again = app.open_db()
        self.addCleanup(again.close)
        self.assertTrue(pause_notes.Store(again, lambda: self.owner).on())
        self.assertTrue(pause_notes.covers(again, time.time()))
        self.assertEqual(her_log.told_standby(again, self.owner), True)
        self.host_on()
        self.live_on()
        self.live.hooks["pause"] = app.standby_store
        await self.talk("aaaa-0002", ON2)
        await self.pause(False)
        self.assertEqual((self.kept(ON), self.kept(ON2)), ([], []))

    async def test_she_starts_a_new_talk_without_that_part(self):
        await self.talk("aaaa-0001", OFF)
        before = self.brain.calls[-1]["session_id"]
        await self.pause(True)
        await self.talk("aaaa-0002", ON)
        self.assertEqual(self.brain.calls[-1]["session_id"], before)
        self.assertIn(pause_notes.FACT, self.brain.calls[-1]["prompt"])
        await self.pause(False)
        await self.send("aaaa-0003", "剛才聊到哪")
        await self.until(lambda rows: "聽到了" in hers(rows))
        turn = self.brain.calls[-1]
        self.assertNotEqual(turn["session_id"], before)
        self.assertNotIn(ON, turn["prompt"])
        self.assertIn(OFF, turn["prompt"])                      # 打開之前聊的照樣接得上
        self.assertIn("內容沒有留下來", turn["prompt"])
        await self.send("aaaa-0004", "再一句")
        await self.until(lambda rows: hers(rows).count("聽到了") == 2)
        self.assertNotIn("內容沒有留下來", self.brain.calls[-1]["prompt"])   # 只說一次
        self.assertEqual(self.brain.calls[-1]["session_id"], turn["session_id"])

    async def test_turning_it_off_while_she_is_still_answering(self):
        await self.pause(True)
        self.brain.delay = 0.6
        await self.send("aaaa-0001", ON)
        await asyncio.sleep(0.3)
        state = await self.pause(False)
        self.assertEqual((state["on"], state["wrapping"]), (False, True))
        self.assertTrue(app.standby_active(self.owner))          # 她手上的工具還不能記
        await self.until(lambda rows: f"聽到{ON}" in hers(rows))
        for _ in range(200):
            self.store.settle()
            if not self.store.active():
                break
            await asyncio.sleep(0.02)
        self.assertFalse(app.standby_active(self.owner))
        await xl_after.drain_once(self.db, self.steps)
        self.assertEqual((self.kept(ON), self.said[0][1]), ([], "現在先不記。"))

    async def test_what_he_said_before_is_kept_even_if_the_answer_comes_later(self):
        self.brain.delay = 0.5
        await self.send("aaaa-0001", OFF)
        await asyncio.sleep(0.2)
        await self.pause(True)
        await self.until(lambda rows: f"聽到{OFF}" in hers(rows))
        await asyncio.sleep(0.2)
        await xl_after.drain_once(self.db, self.steps)
        await self.pause(False)
        self.assertIn("archive", self.kept(OFF))
        self.assertEqual(len(await self.rows()), 2)

    async def test_files_quotes_and_faces_go_with_it(self):
        await self.pause(True)
        head = {"x-panel-key": self.key, "origin": "http://127.0.0.1:18791", "x-id": "aaaa-9999", "x-name": "a.txt", "x-type": "text/plain"}
        sent = (await self.http.post("/talk/put", content=b"abc", headers=head)).json()
        with self.db:
            now = time.time()
            self.db.execute("INSERT INTO web_talk (key, role, rid, text, at, files) VALUES ('m1', 'me', 'r1', ?, ?, ?)", (ON, now, f'[{{"id": "{sent["id"]}"}}]'))
            self.db.execute("INSERT INTO web_talk (key, role, rid, text, at) VALUES ('h1', 'her', 'r1', ?, ?)", (ON, now))
            self.db.execute("INSERT INTO web_talk (key, role, rid, text, at, kind) VALUES ('n1', 'her', '', '提醒：喝水', ?, 'first')", (now,))
        live = self.live
        live.react("h1", "👍", True)
        path = live.store.file(sent["id"])[0]
        await self.pause(False)
        self.assertEqual((self.kept(ON), path.exists(), live.store.file(sent["id"])), ([], False, None))
        self.assertEqual(self.db.execute("SELECT count(*) FROM web_marks").fetchone()[0], 0)
        self.assertEqual([row["text"] for row in await self.rows()], ["提醒：喝水"])


class Parts(unittest.TestCase):
    def test_two_lines_joined_are_not_kept_if_one_was_said_while_on(self):
        joined = xl_rethink.join({"request_id": "a", "text": "一", "paused": True}, {"request_id": "b", "text": "二"}, lambda *_: "")
        self.assertTrue(joined["paused"])
        self.assertNotIn("paused", xl_rethink.join({"request_id": "a", "text": "一"}, {"request_id": "b", "text": "二"}, lambda *_: ""))

    def test_two_lines_answered_together(self):
        """連著傳的兩則併成一輪：後面那則是開著時傳的，整輪都不記。"""
        flow = xl_turn.TurnFlow(settings={"xlt_burst_merge": "on", "xlt_burst_parts": 6, "xlt_burst_gap": 60})
        line = lambda ident, **more: {"request_id": ident, "author": "owner", "channel": "line", "chat": "c", "sender": "U1", "text": ident, "at": 1.0, **more}  # noqa: E731
        for more in ({"paused": True}, {}):
            host = types.SimpleNamespace(sender="U1", _cond=threading.Condition(), queue=[line("b", **more)], _inbox=lambda *_: None, _close=lambda *_: None)
            merged = flow._merge(host, line("a"))   # noqa: SLF001
            self.assertEqual((merged["text"], bool(merged.get("paused"))), ("a\nb", bool(more)))

    def test_covers_looks_at_when_he_said_it(self):
        db = sqlite3.connect(":memory:")
        store = pause_notes.Store(db)
        self.assertFalse(pause_notes.covers(db, 100))
        store.set(True, 100)
        self.assertEqual([pause_notes.covers(db, at) for at in (99, 100, 5000)], [False, True, True])
        store.set(False, 200)
        self.assertEqual([pause_notes.covers(db, *at) for at in ((150,), (200,), (150, 300), (50, 99), (50, 120))], [True, False, True, False, True])
        self.assertFalse(store.active())
        db.close()

    def test_unreadable_counts_as_on(self):
        db = sqlite3.connect(":memory:")
        store = pause_notes.Store(db)
        db.close()
        self.assertTrue(pause_notes.covers(db, 100))
        with mock.patch.dict(app.STANDBY, {"store": store}), mock.patch.object(line_deliver, "STANDBY_ON", app.standby_active):
            self.assertTrue(line_deliver.standby_on("U1"))

    def test_the_words_on_the_button(self):
        self.assertLessEqual(len(pause_notes.ABOUT), 120)
        self.assertNotRegex(pause_notes.ABOUT, "不留痕跡|完全|絕對")
        self.assertIn("@ABOUT@", web_pages.TALK)

    def test_settings_page(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        store = pause_notes.Store(db)
        hooks = {"pause": lambda: store}
        self.assertEqual(asyncio.run(line_web_panel.act(db, None, "U1", {"op": "pause_notes", "value": True}, hooks)), pause_notes.ON_SAID)
        self.assertTrue(pause_notes.panel_state(hooks)["on"])
        self.assertEqual(asyncio.run(line_web_panel.act(db, None, "U1", {"op": "pause_notes", "value": False}, hooks)), pause_notes.OFF_SAID)
        self.assertEqual((pause_notes.panel_state(hooks)["on"], pause_notes.panel_state({})), (False, None))


if __name__ == "__main__":
    unittest.main()

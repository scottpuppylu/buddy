"""電腦上的聊天頁：同一則重送只送一次、斷線不漏、沒鑰匙和別的網站進不來、程式碼當文字收。
真的 app.enqueue、XlChannel、xl_host.Host 和封存庫；大腦是假的，全部在暫存裡。"""
import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
from starlette.applications import Starlette

import app
import app_past
import discord_routes
import first_setup
import guard_events
import line_authz
import line_menu
import line_web_panel
import web_chat
import web_pages
import xl_after
import xl_channel
import xl_host
import xl_sqlite
from line_context import LineContext

HERE = "http://127.0.0.1:18791"
CODE = "<img src=x onerror=alert(1)><script>alert('壞')</script> & \"引號\""


class Late:
    """可以關掉再打開的 xl-host。"""
    host = None

    def __getattr__(self, name):
        if self.host is None:   # 真的那支（HttpHost）也是叫了才知道連不上
            async def down(*_args, **_more):
                raise xl_channel.HostDown("down")
            return down
        return getattr(self.host, name)


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(prefix="web_", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        for patch in (mock.patch.dict(os.environ, {"DB_PATH": os.path.join(self.folder, "line.sqlite3"), "LINE_MEMORY_BACKUPS": self.folder,
                                                   "LINE_BACKUP_MIRROR": self.folder, "DSH_OUTBOX_DIR": os.path.join(self.folder, "outbox"),
                                                   "LINE_MEDIA_DIR": os.path.join(self.folder, "media")}), mock.patch.object(xl_channel, "POLL_WAIT", 0.1),
                      mock.patch.object(xl_channel, "INBOX", Path(self.folder) / "inbox"),
                      mock.patch.object(web_chat, "TICK", 0.02)):
            patch.start()
            self.addCleanup(patch.stop)
        self.db = app.open_db()
        self.addCleanup(self.db.close)
        line_web_panel.init(self.db)
        self.owner = first_setup.owner_of(self.db)
        self.key = line_web_panel.key_for(self.db, self.owner)
        for name in ("discord_rp_timing", "discord_pace"):   # 節奏在 test_web_full 量；這裡不等
            discord_routes.set_setting(self.db, self.owner, name, "關")
        self.channels = {}
        self.archive = LineContext(os.path.join(self.folder, "line_archive.sqlite3"), embedder=False)
        self.addCleanup(self.archive.db.close)
        self.hostdb = xl_sqlite.connect(os.path.join(self.folder, "host.sqlite3"))
        self.addCleanup(self.hostdb.close)
        self.answer = lambda turn: "好喔"
        self.brain = xl_host.EchoBrain(fn=lambda turn: self.answer(turn))
        self.late = Late()
        self.host_on()
        self.live_on()
        workers = [asyncio.create_task(app.worker(self.db, None, self.channels, None, None, controls=on)) for on in (False, True)]
        self.addAsyncCleanup(self.end, workers)
        web = Starlette(routes=first_setup.routes())
        web.state.db = self.db
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url=HERE)

    async def asyncTearDown(self):
        await self.live_off()
        await self.http.aclose()
        await asyncio.to_thread(self.host.stop)

    def host_on(self):
        self.host = xl_host.Host(self.brain, db=self.hostdb, owner_ids=[self.owner])
        self.host.busy_delay = 0.01
        self.host.start()
        self.late.host = xl_channel.LocalHost(self.host)

    async def end(self, tasks):
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def channel(self, owner):
        self.channels["web"] = app.Channel("web", "", "", owner, "")
        return self.channels["web"]

    def live_on(self):
        self.channel(self.owner)
        web_chat.start(self.db, {"enqueue": app.enqueue, "channel": self.channel, "fast": app.is_fast,
                                 "owner": lambda: self.owner, "host": self.late, "archive": lambda: self.archive.db})

    async def live_off(self):
        await self.end(web_chat.stop())

    async def ask(self, path, _headers=None, **body):
        got = await self.http.post(path, json=body, headers={"x-panel-key": self.key, "origin": HERE} if _headers is None else _headers)
        return got.status_code, got.json()

    async def send(self, ident, text):
        return await self.ask("/talk/api/send", id=ident, text=text)

    async def rows(self, after=0):
        return (await self.ask("/talk/api/new", after=after, wait=0))[1]["items"]

    async def until(self, done, seconds=15):
        for _ in range(int(seconds / 0.05)):
            rows = await self.rows()
            if done(rows):
                return rows
            await asyncio.sleep(0.05)
        self.fail(f"等不到：{[(row['role'], row['text']) for row in rows]}")

    def asked(self):
        return "\n".join(str(call["prompt"]) for call in self.brain.calls)


def hers(rows):
    return [row["text"] for row in rows if row["role"] == "her"]


class Talk(Case):
    async def test_a_double_click_is_sent_once(self):
        got = await asyncio.gather(*(self.send("aaaa-1111", "只有一次喔") for _ in range(6)))
        self.assertEqual({status for status, _ in got}, {200})
        rows = await self.until(hers)
        await asyncio.sleep(0.5)
        self.assertEqual((await self.send("aaaa-1111", "只有一次喔"))[0], 200)       # 回完之後才重送也一樣
        await asyncio.sleep(0.3)
        rows = await self.rows()
        self.assertEqual([(row["role"], row["text"]) for row in rows], [("me", "只有一次喔"), ("her", "好喔")])
        self.assertEqual((len(self.brain.calls), self.asked().count("只有一次喔")), (1, 1))
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs WHERE channel='web'").fetchone()[0], 1)

    async def test_lines_and_long_text_arrive_whole(self):
        long = "第一行\n\n  縮排的第三行\n" + "長" * 7000
        self.answer = lambda turn: "```\n" + "\n".join(f"line {n}" for n in range(900)) + "\n```"
        self.assertEqual((await self.send("aaaa-2222", long))[0], 200)
        rows = await self.until(lambda rows: "line 899" in "".join(hers(rows)))
        self.assertEqual(rows[0]["text"], long)
        self.assertIn(long, self.asked())
        text = "\n".join(hers(rows))
        self.assertEqual([text.count(f"line {n}\n") for n in (0, 450, 898)], [1, 1, 1])
        self.assertIn("太長", (await self.send("aaaa-3333", "長" * 8001))[1]["say"])
        self.assertEqual((await self.send("aaaa-4444", "  \n "))[0], 400)

    async def test_what_came_while_disconnected_is_there_when_back(self):
        await self.send("aaaa-1111", "第一句")
        seen = (await self.until(hers))[-1]["seq"]
        self.answer = lambda turn: "你不在的時候說的"
        await self.send("aaaa-2222", "第二句")                                       # 送出之後頁面就斷了，沒有人在等
        await self.until(lambda rows: len(hers(rows)) == 2)
        missed = await self.rows(after=seen)
        self.assertEqual([row["text"] for row in missed], ["第二句", "你不在的時候說的"])
        again = (await self.ask("/talk/api/open"))[1]                             # 整頁重新打開也一樣
        self.assertEqual([row["text"] for row in again["items"]], ["第一句", "好喔", "第二句", "你不在的時候說的"])
        self.assertEqual(await self.rows(after=again["last"]), [])

    async def test_waiting_page_gets_the_answer_right_away(self):
        self.brain.delay = 0.4
        last = (await self.ask("/talk/api/open"))[1]["last"]
        wait = asyncio.create_task(self.ask("/talk/api/new", after=last, typing=False, wait=20))
        await asyncio.sleep(0.1)
        await self.send("aaaa-1111", "在嗎")
        got = (await asyncio.wait_for(wait, 5))[1]
        self.assertEqual([row["text"] for row in got["items"]], ["在嗎"])
        typing = got["typing"]
        for _ in range(5):
            got = (await asyncio.wait_for(self.ask("/talk/api/new", after=got["last"], typing=typing, wait=20), 5))[1]
            typing = got["typing"]
            if got["items"]:
                break
        self.assertEqual([row["text"] for row in got["items"]], ["好喔"])

    async def test_she_is_down_then_back(self):
        self.late.host = None
        await self.send("aaaa-1111", "她還沒開")
        for _ in range(100):
            if (await self.ask("/talk/api/open"))[1]["waiting"]:
                break
            await asyncio.sleep(0.05)
        self.assertTrue((await self.ask("/talk/api/open"))[1]["waiting"])
        await self.live_off()                                                     # bridge 也重開
        app.mark_interrupted(self.db, {})
        self.live_on()
        self.late.host = xl_channel.LocalHost(self.host)
        await self.until(lambda rows: "好喔" in hers(rows))
        await asyncio.sleep(0.5)
        rows = await self.rows()
        self.assertEqual((hers(rows).count("好喔"), [row["text"] for row in rows if row["role"] == "me"]), (1, ["她還沒開"]))
        self.assertEqual(self.asked().count("她還沒開"), 1)

    async def test_an_answered_line_is_not_asked_again_after_restart(self):
        await self.send("aaaa-1111", "說過的")
        await self.until(hers)
        await self.live_off()
        app.mark_interrupted(self.db, {})
        self.live_on()
        await asyncio.sleep(0.5)
        self.assertEqual((hers(await self.rows()), len(self.brain.calls)), (["好喔"], 1))

    async def test_disk_locked_for_a_moment_loses_nothing(self):
        real, left = self.db.execute, [2]

        class Busy:
            def __getattr__(_self, name):
                return getattr(self.db, name)

            def __enter__(_self):
                return self.db.__enter__()

            def __exit__(_self, *exc):
                return self.db.__exit__(*exc)

            def execute(_self, sql, args=()):
                if "'her'" in sql and sql.startswith("INSERT") and left[0]:
                    left[0] -= 1
                    raise sqlite3.OperationalError("database is locked")
                return real(sql, args)
        web_chat.RUN["live"].db = Busy()
        await self.send("aaaa-1111", "鎖住")
        self.assertEqual(hers(await self.until(hers)), ["好喔"])
        self.assertEqual(left, [0])

    async def test_same_conversation_as_the_other_ways_in(self):
        for n, (channel, said, reply) in enumerate((("discord", "在 DC 說的", "DC 的回答"), ("app", "手機說的", "手機的回答"))):
            rid = xl_channel.rid_of(f"ev-{n}", channel)
            ids = xl_after.message_ids(rid)
            with self.db:
                self.db.execute("INSERT INTO jobs (event_id, sender, status, channel, sent_at, received_at) VALUES (?, ?, 'done', ?, 0, 0)",
                                (f"ev-{n}", self.owner, channel))
            app_past.note(self.db, rid, channel)
            self.archive.record_turn("main", ids["user"], said, ids["answer"], reply, ts=1_790_000_000 + n * 60)
        await self.send("aaaa-1111", "接著聊")
        await self.until(hers)
        rid = xl_channel.rid_of("maaaa-1111", "web")                                # 這一輪也封存了：打開時不出現兩次
        ids = xl_after.message_ids(rid)
        app_past.note(self.db, rid, "web")
        self.archive.record_turn("main", ids["user"], "接著聊", ids["answer"], "好喔")
        rows = (await self.ask("/talk/api/open"))[1]["items"]
        self.assertEqual([row["text"] for row in rows], ["在 DC 說的", "DC 的回答", "手機說的", "手機的回答", "接著聊", "好喔"])
        self.assertEqual([row["from"] for row in rows][::2], ["Discord", "手機 App", ""])
        turn = self.brain.calls[-1]
        self.assertIn("這輪從 電腦上的聊天網頁 來；在聽的是只有他。", turn["prompt"])
        self.assertTrue(turn["session_id"].startswith(xl_host.MAIN_SESSION))           # 和其他入口同一個會話

    async def test_choices_and_approval_buttons(self):
        live = web_chat.RUN["live"]
        actions = [{"type": "message", "label": "去散步", "text": "我們去散步"}, {"type": "uri", "label": "x", "uri": "http://x"}]
        await live.show({"key": "k1", "rid": "r"}, "要做什麼？", actions=actions)
        await live.show({"key": "k1", "rid": "r"}, "要做什麼？", actions=actions)      # 同一則再送一次也只有一則
        row, = await self.rows()
        self.assertEqual((row["buttons"], "我們去散步" in json.dumps(row, ensure_ascii=False)), (["去散步"], False))
        self.assertFalse((await self.ask("/talk/api/tap", id="tttt-0000", key="k1", n=5))[1]["ok"])
        for _ in range(2):
            self.assertTrue((await self.ask("/talk/api/tap", id="tttt-1111", key="k1", n=0))[1]["ok"])
        self.assertFalse((await self.ask("/talk/api/tap", id="tttt-2222", key="k1", n=0))[1]["ok"])
        rows = await self.until(lambda rows: "好喔" in hers(rows))
        self.assertEqual([row["text"] for row in rows if row["role"] == "me"], ["我們去散步"])
        self.assertEqual(rows[0]["buttons"], [])
        data = f"{line_menu.POSTBACK_PREFIX}{line_authz.APPROVE_COMMAND} 0123abcd"
        made = web_chat.button({"type": "postback", "label": "照這樣做", "data": data, "displayText": "✅ 照這樣做"})
        self.assertEqual(made, {"label": "照這樣做", "say": line_authz.APPROVE_PREFIX + "0123abcd", "shown": "✅ 照這樣做"})

    async def test_a_file_that_is_gone_is_mentioned(self):
        await web_chat.RUN["live"].show({"key": "k1", "rid": "r"}, "給你", files=["a.png"])     # 電腦上已經沒有這個檔
        self.assertEqual([row["text"] for row in await self.rows()], ["給你", "有 1 個檔案沒附上。"])


class Doors(Case):
    """只擋三種：不是這台電腦直接打開的、別的網站來的、沒有鑰匙的。"""

    async def test_who_gets_refused(self):
        good = {"x-panel-key": self.key, "origin": HERE}
        bad = {"沒有鑰匙": ({"origin": HERE}, 403), "鑰匙不對": (good | {"x-panel-key": "0" * 48}, 403),
               "別的網站": (good | {"origin": "https://evil.example"}, 403), "沒有說從哪來": ({"x-panel-key": self.key}, 403),
               "本機別的埠": (good | {"origin": "http://127.0.0.1:3000"}, 403),
               "網域指到本機": (good | {"origin": "http://evil.example", "host": "evil.example"}, 404), "手機的臨時連線": (good | {"cf-ray": "1"}, 404)}
        seen = []
        with mock.patch.object(guard_events, "note", lambda *a, **k: seen.append(a[:3])):
            for name, (headers, status) in bad.items():
                for path in ("/talk/api/send", "/talk/api/open", "/first/api/state", "/first/api/save"):
                    got = await self.ask(path, headers, id="aaaa-1111", text="進得來嗎", name="壞人")
                    self.assertEqual(got, (status, {}), f"{name} {path}")
        self.assertEqual((len(seen), {row[0] for row in seen}, {row[1] for row in seen}), (28, {"WEB_LOCAL"}, {"key", "origin", "outside"}))
        self.assertEqual((await self.rows(), self.brain.calls), ([], []))
        for path in ("/first", "/talk"):                                            # 殼也不給外面看
            self.assertEqual((await self.http.get(path, headers={"cf-ray": "1"})).status_code, 404)
            self.assertEqual((await self.http.get(path)).status_code, 200)
            self.assertNotIn(self.key, (await self.http.get(path)).text)

    async def test_normal_messages_that_look_similar_pass(self):
        """程式碼、講到金鑰和別的網站、很像指令的話，都是正常的話。"""
        said = [CODE, "幫我看 https://evil.example/?origin=x 這個網站能不能信", "鑰匙放哪？X-Panel-Key 是什麼", "cf-ray 這個標頭是幹嘛的", "/first"]
        for n, text in enumerate(said):
            self.assertEqual((await self.send(f"aaaa-{n}{n}{n}{n}", text)), (200, {"ok": True}), text)
        await self.until(lambda rows: len(self.brain.calls) and all(text in self.asked() for text in said))
        self.assertEqual([row["text"] for row in await self.rows() if row["role"] == "me"], said)       # 一個字都沒改
        got = await self.http.post("/talk/api/open", json={}, headers={"x-panel-key": self.key, "origin": "http://localhost:18791", "host": "localhost:18791"})
        self.assertEqual(got.status_code, 200)

    async def test_code_is_kept_as_text(self):
        self.answer = lambda turn: CODE
        await self.send("aaaa-1111", CODE)
        rows = await self.until(hers)
        self.assertEqual([row["text"] for row in rows], [CODE, CODE])
        got = await self.http.post("/talk/api/open", json={}, headers={"x-panel-key": self.key, "origin": HERE})
        self.assertEqual((got.headers["content-type"], got.headers["x-content-type-options"]), ("application/json", "nosniff"))
        for page in (web_pages.FIRST, web_pages.TALK):
            for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
                self.assertNotIn(bad, page)
        page = await self.http.get("/talk")
        policy = page.headers["content-security-policy"]
        self.assertTrue(policy.startswith("default-src 'none'") and "unsafe" not in policy and "frame-ancestors 'none'" in policy)

    async def test_broken_requests_do_not_break_it(self):
        good = {"x-panel-key": self.key, "origin": HERE}
        for raw in (b"{", b"[]", b"\xff", b"x" * 300_000):
            self.assertEqual((await self.http.post("/talk/api/send", content=raw, headers=good)).status_code, 400)
        for body in ({}, {"id": "a"}, {"id": "aaaa-1111"}, {"id": "aaaa-1111", "text": 3}, {"id": "x' OR 1", "text": "a"}):
            self.assertEqual((await self.ask("/talk/api/send", **body))[0], 400, body)
        for body in ({}, {"after": -1}, {"after": "1"}, {"after": True}, {"after": 0, "wait": 999}):
            self.assertEqual((await self.ask("/talk/api/new", **body))[0], 400, body)
        self.assertEqual((await self.ask("/talk/api/nothing"))[0], 404)
        await self.live_off()
        self.assertEqual((await self.ask("/talk/api/open"))[0], 503)


if __name__ == "__main__":
    unittest.main()

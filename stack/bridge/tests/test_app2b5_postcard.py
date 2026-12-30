"""她寄的明信片。工具、挑圖、排隊、送出、她自己記得的樣子；假的夥伴、空的資料庫，不叫模型。
手機那一頁（手帳、收藏、拿圖）在 test_app2b5_postcard_live。"""
import datetime
import json
import tempfile
import time
from pathlib import Path
from unittest import mock

import httpx

from tests.test_app2b2_ours import png
from tests import test_integ_i1a_idle as idle
import discord_outbox
import guard_events
import line_authz
import line_idle
import line_inner
import line_ownlife
import line_reachout
import line_schedule
import line_selfmem
import line_sqlite
import mylog_mcp
import notify_route
import social_look
import xl_app_run
import xl_host
import xl_idle
import xl_postcard
import xl_work
from test_app1_notify import Case
from test_p7_notify import OWNER as PHONE_OWNER, Wire, prefer, run

OWNER = idle.OWNER
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(9) + b"\xff\xc0\x00\x11\x08\x00\x14\x00\x1e\x03" + bytes(12)


class Desk(idle.World):
    """她的桌子：資料庫是檔案（圖存在旁邊）、她的工作資料夾、他傳過的圖。"""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "line.sqlite3"
        self.db.close()
        self.db = line_sqlite.connect(str(self.path))
        self.addCleanup(self.db.close)
        xl_idle.init(self.db)
        line_reachout.init(self.db)
        line_ownlife.init(self.db)
        self.mine, self.shots = self.folder / "hers", self.folder / "shots"
        self.mine.mkdir()
        self.shots.mkdir()
        self.app_on, self.standby, self.notes = "開", False, []
        for patch in (mock.patch.object(mylog_mcp, "owners", lambda _db: [OWNER]),
                      mock.patch.object(mylog_mcp, "WORKSPACE", str(self.mine)),
                      mock.patch.object(line_authz, "WORKSPACE", str(self.mine)),
                      mock.patch.object(xl_app_run, "setting", lambda *_: self.app_on),
                      mock.patch("line_deliver.standby_on", lambda _who: self.standby),
                      mock.patch("xl_mind._is_standby", lambda _who: self.standby),
                      mock.patch.object(guard_events, "note", lambda *args, **_kw: self.notes.append(args))):
            patch.start()
            self.addCleanup(patch.stop)

    def names(self, role="chat"):
        return [tool["name"] for tool in mylog_mcp._tools(str(self.path), role)]

    def card(self, role="idle", **args):
        """她叫 send_card → (說給她聽的話, 是不是失敗)。"""
        got = mylog_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "send_card", "arguments": args}}, str(self.path), role=role)["result"]
        return got["content"][0]["text"], bool(got.get("isError"))

    def cards(self):
        xl_postcard.init(self.db)
        return [xl_postcard.get(self.db, row[0]) for row in self.db.execute("SELECT id FROM xl_postcards ORDER BY id")]

    def acts(self):
        return self.db.execute("SELECT kind, state FROM xl_idle_acts ORDER BY id").fetchall()

    def do(self, sched=None):
        sched = sched or idle.Sched(self.db)
        return idle.run(line_idle.do_acts(sched, self.db, OWNER, datetime.datetime.now())), sched

    def his_picture(self, name="cat.png", data=None, status="kept"):
        path = self.shots / name
        path.write_bytes(data or png(30, 20))
        line_ownlife._shots_init(self.db)
        self.db.execute("INSERT INTO ownlife_shots (path, turn_at, status) VALUES (?, 1, ?)", (str(path), status))
        self.db.commit()
        return path


class ToolTests(Desk):
    def test_she_has_it_only_when_the_app_is_on(self):
        """App 開關關著：她的工具清單和以前一模一樣（聊天、自己醒著都是）。"""
        line_inner.set_setting(self.db, OWNER, line_ownlife.PREFIX + "src_social_login", "on")
        for role in ("chat", "idle", "both"):
            self.assertIn("send_card", self.names(role))
        self.assertNotIn("map_button", self.names("idle"))
        self.app_on = "關"
        for role in ("chat", "idle", "both"):
            self.assertEqual(self.names(role), [tool["name"] for tool in mylog_mcp.ROLE_TOOLS[role]])
        self.assertTrue(self.card(text="嗨")[1])
        self.app_on = "開"
        line_inner.set_setting(self.db, OWNER, line_ownlife.PREFIX + "card_on", "off")
        self.assertNotIn("send_card", self.names("idle"))
        self.assertTrue(self.card(text="嗨")[1])
        self.assertEqual(self.cards(), [])

    def test_words_only(self):
        for role in ("chat", "idle"):
            said, failed = self.card(role, text=" 今天的雲好像鯨魚 ", about="窗外  看到的", why="想讓他也抬頭看")
            self.assertFalse(failed, said)
        self.assertEqual([(card["text"], card["about"], card["name"], card["sent"]) for card in self.cards()],
                         [("今天的雲好像鯨魚", "窗外 看到的", None, None)] * 2)
        self.assertEqual([tuple(row) for row in self.acts()], [("card", "queued")] * 2)

    def test_bad_ones_are_told_why_and_nothing_waits(self):
        for args in ({}, {"text": " "}, {"text": "字" * 1001}, {"text": "嗨", "about": "字" * 61},
                     {"text": "嗨", "feed_n": 1}, {"text": "嗨", "feed_n": 1, "file": "x.png"}, {"text": "嗨", "file": str(self.mine / "沒有.png")}):
            said, failed = self.card(**args)
            self.assertTrue(failed and said, args)
        self.assertEqual((self.cards(), self.acts()), ([], []))

    def test_told_the_truth_when_he_does_not_want_to_be_reached(self):
        line_inner.set_setting(self.db, OWNER, "reachout", "off")
        said, failed = self.card(text="嗨")
        self.assertTrue(failed and "寄不出去" in said, said)
        self.assertEqual((self.cards(), self.acts()), ([], []))

    def test_never_looks_at_another_computer(self):
        with mock.patch.object(xl_postcard.os.path, "realpath", side_effect=AssertionError("looked")):
            for path in (r"\\host\share\a.png", "//host/share/a.png", r"\\?\UNC\host\share\a.png"):
                self.assertTrue(xl_postcard._file(self.db, path, str(self.mine))[1], path)

    def test_pictures_he_gave_her_or_in_her_own_folder(self):
        his = self.his_picture()
        (self.mine / "畫的圖.jpg").write_bytes(JPEG)
        for path, mime, size in ((his, "image/png", (30, 20)), (self.mine / "畫的圖.jpg", "image/jpeg", (30, 20))):
            said, failed = self.card(text="你看", file=str(path))
            self.assertFalse(failed, said)
            card = self.cards()[-1]
            self.assertEqual((card["mime"], (card["w"], card["h"])), (mime, size))
            kept = self.folder / "postcards" / card["name"]
            self.assertEqual(kept.read_bytes(), path.read_bytes())
        his.unlink()     # 截圖過期刪了，明信片的那一份還在
        self.assertTrue(xl_postcard.attachments(self.db, "postcard:1"))

    def test_other_files_are_not_hers_to_send(self):
        outside, gone = self.folder / "他的文件.png", self.his_picture("old.png", status="deleted")
        outside.write_bytes(png(9, 9))
        (self.mine / "帳號.txt").write_text("不是圖", encoding="utf-8")
        for path in (outside, gone, self.mine / ".." / "他的文件.png", self.mine / "帳號.txt"):
            said, failed = self.card(text="你看", file=str(path))
            self.assertTrue(failed, path)
        with mock.patch.object(xl_postcard, "IMAGE_MAX", 10):
            self.assertIn("太大", self.card(text="你看", file=str(self.his_picture()))[0])
        self.assertEqual(self.cards(), [])
        self.assertFalse((self.folder / "postcards").exists())

    def test_a_post_she_opened(self):
        """只收她點開、真的看到的那幾張：第一張沒抓到，她看到的第 1 張就是貼文的第 2 張。"""
        asked, broken = [], {"u1"}

        def fetch(url):
            asked.append(url)
            return None if url in broken else ("image/png", png(40, len(url) + int(url[1:])))
        post = {"source": "threads_login", "url": "https://www.threads.com/@a/post/1", "text": "海邊", "images": ["u1", "u2", "u3"]}
        with mock.patch.object(social_look, "FETCH", fetch):
            self.assertTrue(self.card(text="海", feed_n=1)[1])                       # 沒有開著的畫面
            self.assertTrue(social_look.open_screen(self.db, 1, [post, {**post, "url": post["url"] + "2"}], datetime.datetime.now()))
            self.assertIn("還沒看過", self.card(text="海", feed_n=1)[0])
            self.assertEqual(asked, [])
            social_look.look(self.db, {"n": [1]})
            asked.clear()
            broken.clear()
            said, failed = self.card(text="海", feed_n=1)
            self.assertFalse(failed, said)
            self.assertEqual((asked, self.cards()[0]["h"]), (["u2"], 4))
            for wrong in ({"feed_n": 1, "feed_pic": 3}, {"feed_n": 1, "feed_pic": -1}, {"feed_n": 2}, {"feed_n": 9}):
                self.assertTrue(self.card(text="海", **wrong)[1], wrong)
            broken.add("u3")
            self.assertIn("拿不到", self.card(text="海", feed_n=1, feed_pic=2)[0])
        self.assertEqual(len(self.cards()), 1)

    def test_everyday_words_go_through(self):
        for text in ("這裡是我們的秘密基地", "想你", "今天肚子不舒服，躺了一下午", "剛剛夢到我們兩個在海邊"):
            said, failed = self.card(text=text)
            self.assertFalse(failed, said)
        state, sched = self.do()
        self.assertEqual((state, len(sched.sent), self.notes), ([("card", "sent")] * 4, 4, []))

    def test_talking_not_working(self):
        """寄明信片是她自己想寄，不算幫他做事。"""
        self.assertIn("send_card", xl_work.MEMORY_TOOL_NAMES)
        self.assertNotIn("send_card", xl_work.LOOK_TOOL_NAMES)


class SendTests(Desk):
    def test_out_once_and_she_remembers(self):
        self.card(text="今天的雲好像鯨魚", about="滑脆看到的", file=str(self.his_picture()))
        state, sched = self.do()
        self.assertEqual((state, sched.sent), ([("card", "sent")], [(OWNER, "今天的雲好像鯨魚", "postcard:1", ("discord",))]))
        self.assertTrue(self.cards()[0]["sent"])
        self.assertEqual(self.do()[0], [])
        rows = self.db.execute("SELECT channel, text FROM reachout_log").fetchall()
        self.assertEqual([tuple(row) for row in rows], [("said:card", "今天的雲好像鯨魚（滑脆看到的，附了一張圖）")])
        lead = str(xl_host._reach_lead(self.db, time.time() + 5, sender=OWNER))       # 接著聊天時看得到
        self.assertIn("寄明信片", lead)
        self.assertIn("今天的雲好像鯨魚", lead)
        kept = [row[2] for row in line_selfmem._said(self.db, OWNER, 0)]              # 也進她自己的長期記憶
        self.assertTrue(any("寄明信片給他" in line for line in kept), kept)

    def test_waits_for_the_game_and_never_in_standby(self):
        self.card(text="嗨")
        with mock.patch.object(xl_idle, "gaming", lambda: True):
            self.assertEqual(self.do()[0], [("card", "queued")])
        self.assertIsNone(self.cards()[0]["sent"])
        self.standby = True
        state, sched = self.do()
        self.assertEqual((state, sched.sent, self.cards()[0]["sent"]), ([("card", "blocked")], [], None))
        self.assertEqual(self.notes, [("postcard_standby", "standby_mode", "block", "line_idle.card")])
        self.assertEqual([tuple(row) for row in self.blocks("STANDBY")], [("STANDBY", "card")])

    def test_switched_off_while_waiting(self):
        self.card(text="嗨")
        self.app_on = "關"
        state, sched = self.do()
        self.assertEqual((state, sched.sent, [tuple(row) for row in self.blocks()]), ([("card", "blocked")], [], [("CARD_OFF", "card")]))

    def test_not_sent_is_not_in_the_album(self):
        class Down(idle.Sched):
            async def send_proactive(self, *_args, **_kw):
                return ()
        self.card(text="嗨")
        self.assertEqual(self.do(Down(self.db))[0], [("card", "failed")])
        self.assertIsNone(self.cards()[0]["sent"])

    def test_broken_off_halfway_is_not_sent_twice(self):
        class Dies(idle.Sched):
            async def send_proactive(self, *_args, **_kw):
                raise KeyboardInterrupt
        self.card(text="嗨")
        with self.assertRaises(KeyboardInterrupt):
            self.do(Dies(self.db))
        state, sched = self.do()
        self.assertEqual((state, sched.sent), ([], []))
        self.assertTrue(self.cards()[0]["sent"])                        # 可能已經到了：手帳裡找得到
        self.assertIn("明信片", self.db.execute("SELECT topic FROM xl_block_log WHERE rule='SEND_UNSURE'").fetchone()[0])

    def test_keys_never_leave_with_a_card(self):
        key = "sk-" + "ant-" + "a1B2" * 10
        self.card(text=f"密碼是 {key}", about=key[:58])
        _, sched = self.do()
        self.assertNotIn(key, sched.sent[0][1])
        self.assertNotIn(key, json.dumps(self.cards(), ensure_ascii=False))


class RouteTests(Case):
    """真的排程、真的收件匣，Discord 是假的：圖要跟著每一條路走。"""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.object(xl_postcard, "folder", lambda _db: Path(tmp.name))
        patch.start()
        self.addCleanup(patch.stop)
        xl_postcard.init(self.db)
        self.card = xl_postcard._keep(self.db, png(30, 20))
        self.db.execute("INSERT INTO xl_postcards (made, sent, text, about, name, mime, size, sha256, w, h) VALUES (1, 2, '你看', '路上', ?, ?, ?, ?, ?, ?)",
                        tuple(self.card[name] for name in ("name", "mime", "size", "sha256", "w", "h")))
        self.db.commit()

    def send(self, **kw):
        token = line_schedule.PUSH_KEY.set("k1")
        try:
            return run(self.db, lambda s: s.send_proactive(PHONE_OWNER, "你看", "postcard:1", allowed=("discord",)), **kw)
        finally:
            line_schedule.PUSH_KEY.reset(token)

    def test_both_places_get_the_picture_and_the_app_only_one_message(self):
        posted = []

        def discord(_wire, request):
            if request.method == "POST" and request.url.path.endswith("/messages"):
                posted.append(request.content)
            return httpx.Response(200, json={"id": "900000000000000001"})
        with mock.patch.object(Wire, "handler", discord):
            self.send()
            self.send()                                                   # 重送：App 還是同一則
        self.assertEqual(len(posted), 2)
        for part in (b"postcard.png", b"\x89PNG\r\n", "你看".encode()):     # 真的上傳出去的那一包：同一則有字有圖
            self.assertTrue(part in posted[0] or json.dumps(part.decode("utf-8", "ignore"))[1:-1].encode() in posted[0], part)
        rows = self.db.execute("SELECT * FROM app_inbox").fetchall()
        self.assertEqual((self.texts(), len(rows)), (["你看"], 1))
        flat = " ".join(str(value) for value in tuple(rows[0]))
        for part in ("f_c1_" + self.card["sha256"][:16], '"postcard"', "路上"):
            self.assertIn(part, flat)

    def test_the_backup_brings_it_too(self):
        prefer(self.db, notify_route.APP)
        got = []

        async def spy(*_args, **kw):
            got.append(kw["attachments"])
            return True
        with mock.patch.object(notify_route, "send_discord", spy):
            self.send()
            self.assertEqual(got, [])
            self.later(6)
        self.assertEqual([item.data[:4] for item in got[0]], [b"\x89PNG"])

    def test_the_retry_brings_it_too(self):
        got, ok = [], [False, True]

        async def spy(*_args, **kw):
            got.append([item.name for item in kw["attachments"]])
            return ok.pop(0)
        with mock.patch.object(notify_route, "send_discord", spy):
            self.send()
            run(self.db, lambda s: discord_outbox.flush(s, time.time() + 600))
        self.assertEqual(got, [["postcard.png"]] * 2)

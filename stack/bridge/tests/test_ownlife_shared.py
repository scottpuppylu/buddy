"""他傳給她的截圖和連結：感想由聊天當下的她自己用 look_note 記，這裡不叫任何模型。

- 圖：只留圖片、standby 開著時不存、開關關掉不存；回完和她那輪自己寫的筆記對起來；她沒記就是沒記，圖留著。
- 收圖後才開 standby：圖檔和紀錄都刪掉。
- 刪圖三種情況：筆記和聊天紀錄都在 → 刪圖檔（筆記、聊天紀錄不動）；缺筆記 → 不刪、記原因；缺聊天紀錄 → 不刪、記原因。
  還沒到天數不動；筆記是空的也算缺。
- 他傳來的不當成她自己讀的；聊天被問到查得到。
只用假資料；資料庫和假圖放系統暫存區，測完刪掉。"""
import datetime
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_ownlife as OL  # noqa: E402
import mylog_mcp  # noqa: E402
import line_spend as SP  # noqa: E402
import social_look  # noqa: E402

OWNER = "U_owner"
NOW = datetime.datetime(2026, 11, 18, 21, 0)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64  # 假圖：只要是檔案就好


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.db = sqlite3.connect(os.path.join(self.tmp.name, "bot.sqlite3"))
        self.addCleanup(self.db.close)
        self.standby = False
        self.shots = os.path.join(self.tmp.name, "ownlife-shots")
        for p in (mock.patch.object(OL, "ENABLED", True),
                  mock.patch.object(OL, "OWNER", lambda: OWNER),
                  mock.patch.object(OL, "SHOT_DIR", self.shots),
                  mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: self.standby)):
            p.start()
            self.addCleanup(p.stop)
        OL.init(self.db)

    def set(self, key, value):
        line_inner.set_setting(self.db, OWNER, OL.PREFIX + key, value)

    def media(self, name="shot.png", mime="image/png", data=PNG):
        folder = os.path.join(self.tmp.name, "media-pending")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "wb") as handle:
            handle.write(data)
        return {"name": name, "mime": mime, "path": path}

    def shot_row(self, shot_id):
        return self.db.execute("SELECT path, chat_id, turn_at, note_id, status, reason, usd FROM ownlife_shots WHERE id=?",
                               (shot_id,)).fetchone()

    def turn(self, files, words=None, rid="xlh-discord-1", now=NOW, **note):
        """他傳了圖、她回完；words＝她那一輪自己記的話（沒有就是沒記）。"""
        OL.hold_shots(self.db, rid, files, now=now)
        if words:
            _said, error = social_look.note(self.db, OWNER, {"posts": [{"title": "他傳的截圖", "words": words, **note}]},
                                            now + datetime.timedelta(seconds=20))
            self.assertFalse(error)
        return OL.after_shared(self.db, rid=rid, chat_id="chat-1", now=now + datetime.timedelta(seconds=40))


class Purge(Base):
    """刪圖要兩件事都確認：內容筆記在（非空）、那輪聊天紀錄在。"""

    def make(self, *, note="圖上：週六下午兩點步道口見。", chat=True, days_ago=15):
        turn = NOW - datetime.timedelta(days=days_ago)
        os.makedirs(self.shots, exist_ok=True)
        path = os.path.join(self.shots, f"fake-{days_ago}-{bool(note)}-{chat}.png")
        with open(path, "wb") as handle:
            handle.write(PNG)
        OL._shots_init(self.db)
        note_id = None
        if note is not None:
            with self.db:
                note_id = self.db.execute(
                    "INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                    "VALUES (?, 'shot:x', '他傳的截圖', 'owner_shared', '', ?, '截圖', 'him', 0, ?)",
                    (SP.day_key(turn), note, turn.timestamp())).lastrowid
        if chat:
            with self.ctx.db:
                self.ctx.db.execute("INSERT INTO archive VALUES (?, ?, 'user', '你看這張', ?)",
                                    (f"m-{days_ago}-{bool(note)}", "chat-1", int(turn.timestamp()) + 5))
        with self.db:
            shot_id = self.db.execute("INSERT INTO ownlife_shots (path, name, mime, size, chat_id, turn_at, note_id, status) "
                                      "VALUES (?, 'x.png', 'image/png', 72, 'chat-1', ?, ?, 'noted')",
                                      (path, turn.timestamp(), note_id)).lastrowid
        return shot_id, path, note_id

    def test_both_present_deletes_only_the_image(self):
        shot_id, path, note_id = self.make()
        out = OL.purge_shots(self.db, self.ctx.db, NOW, 14)
        self.assertEqual(out["deleted"], 1)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.shot_row(shot_id)[4], "deleted")
        self.assertIsNotNone(self.db.execute("SELECT note FROM ownlife_notes WHERE id=?", (note_id,)).fetchone())
        self.assertEqual(self.ctx.db.execute("SELECT COUNT(*) FROM archive").fetchone()[0], 1)

    def test_note_missing_keeps_image_and_logs(self):
        shot_id, path, _ = self.make(note=None)
        out = OL.purge_shots(self.db, self.ctx.db, NOW, 14)
        self.assertEqual(out["deleted"], 0)
        self.assertTrue(os.path.exists(path))
        row = self.shot_row(shot_id)
        self.assertEqual(row[4], "kept")
        self.assertIn("她那輪沒有記這張圖", row[5])
        self.assertIn(f"截圖 #{shot_id} 沒刪", OL._day(self.db, SP.day_key(NOW))["log"])

    def test_empty_note_counts_as_missing(self):
        shot_id, path, _ = self.make(note="   ")
        OL.purge_shots(self.db, self.ctx.db, NOW, 14)
        self.assertTrue(os.path.exists(path))
        self.assertIn("她那輪沒有記這張圖", self.shot_row(shot_id)[5])

    def test_chat_missing_keeps_image_and_logs(self):
        shot_id, path, _ = self.make(chat=False)
        out = OL.purge_shots(self.db, self.ctx.db, NOW, 14)
        self.assertEqual(out["deleted"], 0)
        self.assertTrue(os.path.exists(path))
        self.assertIn("找不到那輪的聊天紀錄", self.shot_row(shot_id)[5])

    def test_no_archive_db_keeps(self):
        shot_id, path, _ = self.make()
        OL.purge_shots(self.db, None, NOW, 14)
        self.assertTrue(os.path.exists(path))

    def test_not_due_yet_untouched(self):
        shot_id, path, _ = self.make(days_ago=3)
        out = OL.purge_shots(self.db, self.ctx.db, NOW, 14)
        self.assertEqual(out, {"deleted": 0, "kept": []})
        self.assertTrue(os.path.exists(path))
        self.assertEqual(self.shot_row(shot_id)[4], "noted")

    def test_keep_days_is_a_setting(self):
        self.assertEqual(OL.get(self.db, OWNER, "shot_keep_days"), "14")
        self.set("shot_keep_days", "30")
        shot_id, path, _ = self.make(days_ago=15)

        class Sched:
            db = self.db
            webui = type("W", (), {"context": self.ctx})()
            care = type("C", (), {"owner": staticmethod(lambda: OWNER)})()
        with mock.patch.object(OL, "_PURGED_AT", 0.0):
            OL.maybe_purge(Sched, NOW)
        self.assertTrue(os.path.exists(path))  # 30 天還沒到


class Shots(Base):
    def test_her_own_note_is_tied_to_the_picture(self):
        self.assertEqual(self.turn([self.media(), self.media("doc.txt", "text/plain", b"hello")], "他週六下午兩點要爬山，好期待的樣子"), "noted")
        rows = self.db.execute("SELECT path, chat_id, turn_at, note_id, status FROM ownlife_shots").fetchall()
        self.assertEqual(len(rows), 1)  # 文字檔不留
        path, chat_id, turn_at, note_id, status = rows[0]
        self.assertTrue(path.startswith(self.shots) and os.path.exists(path))
        self.assertEqual((status, chat_id, turn_at), ("noted", "chat-1", NOW.timestamp()))
        note = self.db.execute("SELECT source, side, note FROM ownlife_notes WHERE id=?", (note_id,)).fetchone()
        self.assertEqual(tuple(note), ("owner_shared", "him", "他週六下午兩點要爬山，好期待的樣子"))

    def test_no_note_means_no_note(self):
        """她那輪沒記：不代寫；圖留著，過期也不刪（沒有她記的內容）。"""
        self.assertEqual(self.turn([self.media()]), "none")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ownlife_notes").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT status, note_id FROM ownlife_shots").fetchone(), ("unnoted", None))
        OL.purge_shots(self.db, self.ctx.db, NOW + datetime.timedelta(days=20), 14)
        self.assertEqual(len(os.listdir(self.shots)), 1)

    def test_a_note_about_a_link_or_another_turn_is_not_this_picture(self):
        self.assertEqual(self.turn([self.media()], "這篇在講配速", url="https://example.org/pace"), "none")
        later = NOW + datetime.timedelta(minutes=10)
        self.assertEqual(self.turn([self.media("b.png")], "第二張是貓", rid="xlh-discord-2", now=later), "noted")
        third = NOW + datetime.timedelta(minutes=20)
        self.assertEqual(self.turn([self.media("c.png")], rid="xlh-discord-3", now=third), "none")  # 上一張的筆記不拿來湊

    def test_no_picture_does_nothing(self):
        self.assertEqual(OL.after_shared(self.db, rid="xlh-discord-9", chat_id="chat-1", now=NOW), "")

    def test_standby_mode_does_not_store(self):
        self.standby = True
        self.assertEqual(OL.hold_shots(self.db, "xlh-discord-1", [self.media()], now=NOW), 0)
        self.assertFalse(os.path.exists(self.shots) and os.listdir(self.shots))

    def test_switch_off_does_not_store(self):
        self.set("shot_on", "off")
        self.assertEqual(OL.hold_shots(self.db, "xlh-discord-1", [self.media()], now=NOW), 0)

    def test_standby_turned_on_after_receive_drops_everything(self):
        OL.hold_shots(self.db, "xlh-discord-1", [self.media()], now=NOW)
        self.assertEqual(len(os.listdir(self.shots)), 1)
        self.standby = True
        self.assertEqual(OL.after_shared(self.db, rid="xlh-discord-1", chat_id="chat-1", now=NOW), "dropped")
        self.assertEqual(os.listdir(self.shots), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ownlife_shots").fetchone()[0], 0)

    def test_each_turn_takes_only_its_own_shot_and_survives_a_restart(self):
        """他連傳兩張：先回完的那一輪只拿自己那張；記在 DB，bridge 重開後另一張還在。"""
        OL.hold_shots(self.db, "xlh-discord-1", [self.media("a.png")], now=NOW)
        OL.hold_shots(self.db, "xlh-discord-2", [self.media("b.png")], now=NOW)
        self.assertEqual(len(OL._take_shots(self.db, "xlh-discord-1", "chat-1")), 1)
        rows = self.db.execute("SELECT name, rid, chat_id FROM ownlife_shots ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows],
                         [("a.png", "xlh-discord-1", "chat-1"), ("b.png", "xlh-discord-2", None)])
        self.assertEqual(OL._take_shots(self.db, "", "chat-1"), [])

    def test_old_table_gets_the_new_column(self):
        self.db.execute("DROP TABLE IF EXISTS ownlife_shots")
        self.db.execute("CREATE TABLE ownlife_shots (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, name TEXT, "
                        "mime TEXT, size INTEGER, chat_id TEXT, turn_at REAL NOT NULL, note_id INTEGER, usd REAL, "
                        "status TEXT NOT NULL DEFAULT 'held', reason TEXT, checked_at REAL, deleted_at REAL)")
        self.assertEqual(OL.hold_shots(self.db, "xlh-discord-1", [self.media()], now=NOW), 1)

    def test_hold_never_raises(self):
        self.assertEqual(OL.hold_shots(self.db, "xlh-discord-1", [{"name": "x", "mime": "image/png", "path": "nope"}],
                                       now=NOW), 0)


class KeptOutOfOtherUses(Base):
    """他傳來的東西是他的，不當成她自己讀的：不進日常貼文、主動訊息素材、週報篇數；聊天被問到查得到。"""

    def setUp(self):
        super().setUp()
        day = SP.day_key(NOW)
        with self.db:
            for source in ("web", "owner_shared"):
                self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                                "VALUES (?, 'https://x', '標題', ?, '', '圖上：週六下午兩點步道口見。', '週末爬山', 'her', 1, ?)",
                                (day, source, NOW.timestamp()))


    def test_chat_recall_finds_it(self):
        block = OL.chat_block(self.db, OWNER, NOW, query="我今天傳給你的那張截圖你還記得嗎")
        self.assertIn("週六下午兩點步道口見", block)

    def test_she_finds_an_older_shot(self):
        """「我前天傳給你的那張截圖上面寫什麼」：不在索引的天數內，她用 my_log 查得到他傳的那則。"""
        old = NOW - datetime.timedelta(days=2)
        with self.db:
            self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                            "VALUES (?, 'shot:9', '他傳的截圖：演唱會', 'owner_shared', '', ?, '演唱會', 'him', 0, ?)",
                            (SP.day_key(old), "圖上：門票訂購完成，搖滾區 B2。\n好替他開心。", old.timestamp()))
            self.db.execute("CREATE TABLE IF NOT EXISTS owners (sender TEXT PRIMARY KEY)")
            self.db.execute("INSERT OR IGNORE INTO owners VALUES (?)", (OWNER,))
        got = mylog_mcp.search(self.db, {"day": f"{old:%Y-%m-%d}"}, NOW.timestamp())
        self.assertIn("他傳給我看", got)
        self.assertIn("搖滾區 B2", got)


if __name__ == "__main__":
    unittest.main()

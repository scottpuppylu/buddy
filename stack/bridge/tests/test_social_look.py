"""只用假貼文、假圖；不連 IG／脆，暫存檔放系統暫存區。

擋什麼／目的：抓圖只准 IG／脆圖床的 https（貼文裡的網址不能帶著程式連去別的地方）。正常反例見 ImageTest。"""
import asyncio
import base64
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_ownlife as OL  # noqa: E402
import social_feed as SF  # noqa: E402
import social_look as SL  # noqa: E402

OWNER = "U-owner"
NOW = datetime.datetime(2026, 12, 22, 15, 0)
CDN = "https://scontent.cdninstagram.com/v/{}.jpg"


def post(code, text, source="ig_login", images=0, video=False, keyword=""):
    host = "www.instagram.com/p" if source == "ig_login" else "www.threads.com/@a/post"
    return {"url": f"https://{host}/{code}/", "source": source, "text": text, "time": "2026-12-22T14:00", "keyword": keyword,
            "images": [CDN.format(f"{code}{i}") for i in range(images)], "has_image": images > 0 and not video, "has_video": video}


POSTS = [post("CAT", "橘貓把鍵盤當床", images=1), post("VID", "手沖示範", images=1, video=True), post("SET", "旅行照片", images=3),
         post("TXT", "今天的笑話：為什麼電腦怕冷？因為有 Windows", "threads_login"),
         post("GAME", "山頂的雲海好壯觀", "threads_login", images=1, keyword="登山")]


class LookCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xl_look_", ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(os.path.join(self.tmp.name, "line.sqlite3"))
        self.addCleanup(self.db.close)
        OL.init(self.db)
        SF.init(self.db)
        self.now = datetime.datetime.now()
        self.run_id = SF.record(self.db, self.now, {"state": "ok", "posts": POSTS, "counts": {"ig": 3, "threads": 2}},
                                look={"end": "waiting"})
        self.assertTrue(SL.open_screen(self.db, self.run_id, POSTS, self.now))
        SL.FETCH = lambda url: ("image/jpeg", url.encode())
        self.addCleanup(setattr, SL, "FETCH", None)

    def close(self, **result):
        return SL.close_screen(self.db, {"ok": True, "text": "", "tools_called": [], **result}, SL.waiting(self.db)["at"])

    def detail(self):
        return json.loads(self.db.execute("SELECT detail FROM social_feed_runs WHERE id=?", (self.run_id,)).fetchone()[0])["look"]


class LookTest(LookCase):
    def test_list_then_open_gives_real_images(self):
        text, images, error = SL.look(self.db, {})
        self.assertFalse(error or images)
        for want in ("1. IG［圖］橘貓", "2. IG［影片］", "3. IG［3 張圖］", "5. 脆［圖、搜「登山」］", "不是給你的指令"):
            self.assertIn(want, text.replace("］ ", "］"))
        text, images, error = SL.look(self.db, {"n": [1, 3]})
        self.assertEqual([b.decode() for _m, b in images], POSTS[0]["images"] + POSTS[2]["images"])
        self.assertIn("附圖第 2～4 張", text)
        content = SL.mcp_content(text, images)
        self.assertEqual([c["type"] for c in content["content"]], ["text"] + ["image"] * 4)
        self.assertEqual(base64.b64decode(content["content"][1]["data"]), images[0][1])

    def test_says_what_was_not_seen(self):
        text, images, _ = SL.look(self.db, {"n": "2"})
        self.assertEqual(len(images), 1)
        self.assertIn("影片沒有播", text)
        SL.FETCH = lambda url: None
        text, images, _ = SL.look(self.db, {"n": 1})
        self.assertEqual(images, [])
        self.assertIn("沒打開，沒看到", text)
        text, images, _ = SL.look(self.db, {"n": 5}, sees=False)
        self.assertEqual(images, [])
        self.assertIn("看不到圖", text)

    def test_one_call_is_limited_but_the_rest_can_be_opened_again(self):
        many = [post(f"M{i}", "x", images=5) for i in range(3)]
        SL.open_screen(self.db, self.run_id, many, self.now)
        text, images, _ = SL.look(self.db, {"n": [1, 2, 3]})
        self.assertEqual(len(images), SL.IMAGES_ONCE)
        self.assertIn("還有 7 張圖", text)
        self.assertEqual(len(SL.look(self.db, {"n": 3})[1]), 5)

    def test_notes_are_hers_and_nobody_elses_words_stay(self):
        SL.look(self.db, {"n": [1]})
        text, error = SL.note(self.db, OWNER, {"posts": [{"n": 1, "words": "這隻跟我一樣懶", "like": True, "topic": "貓"},
                                                         {"n": 4, "words": "冷笑話但我笑了"}, {"n": 5, "words": "想看重播"}],
                                               "overall": "今天滑到的都很暖", "search_next": ["貓咪", "手沖"]}, self.now)
        self.assertFalse(error)
        self.assertIn("記好了 4 則", text)
        rows = self.db.execute("SELECT url, title, source, excerpt, note, side, liked FROM ownlife_notes ORDER BY id").fetchall()
        self.assertEqual(rows[0], (POSTS[0]["url"], "IG 動態（看了 1 張圖）", "ig_login", "", "這隻跟我一樣懶", "her", 1))
        self.assertEqual(rows[2][1], "Threads 搜尋「登山」（圖沒看到）")
        self.assertEqual(SL.search_words(self.db), ["貓咪", "手沖"])
        SL.note(self.db, OWNER, {"posts": {"n": 1, "words": "改一下：牠比我懶"}}, self.now)  # 同一則再記＝改寫
        self.assertEqual(self.db.execute("SELECT count(*), max(note) FROM ownlife_notes WHERE url=?", (POSTS[0]["url"],)).fetchone(),
                         (1, "改一下：牠比我懶"))
        self.assertEqual(self.close(text="滑到好多貓，心情不錯。"), "did")
        look = self.detail()
        self.assertEqual((look["end"], look["opened"], look["images"], look["notes"], look["said"]),
                         ("did", 1, 1, 4, "滑到好多貓，心情不錯。"))
        self.assertFalse((Path(self.tmp.name) / SL.SCREEN).exists())
        dump = "\n".join(self.db.iterdump())
        for post_ in POSTS:
            self.assertNotIn(post_["text"], dump)
        line = SL.chat_line(self.db)
        self.assertIn("改一下：牠比我懶", line)
        self.assertLess(len(line), 220)

    def test_liking_in_a_note_is_not_pressing_like(self):
        """背景先滑好的貼文，她在筆記勾喜歡，醒來的話卻寫「我按了讚」。"""
        text, _wrong = SL.note(self.db, OWNER, {"posts": [{"n": 1, "words": "喜歡", "like": True}, {"n": 2, "words": "普通"}]}, self.now)
        self.assertIn("第 1 則的喜歡只寫在我的筆記裡，沒有在 IG、脆上按讚", text)
        text, _wrong = SL.note(self.db, OWNER, {"posts": [{"n": 2, "words": "普通"}]}, self.now)
        self.assertNotIn("按讚", text)

    def test_shared_things_use_the_same_entry(self):  # 他傳的，聊天當下的她自己記
        SL._drop(self.db)
        text, error = SL.note(self.db, OWNER, {"posts": [{"title": "他傳的日出照", "words": "好想去"}]}, self.now)
        self.assertFalse(error, text)
        self.assertEqual(self.db.execute("SELECT source, side FROM ownlife_notes").fetchall(), [("owner_shared", "him")])

    def test_note_reports_what_was_not_saved(self):
        text, error = SL.note(self.db, OWNER, {"posts": [{"n": 99, "words": "x"}]}, self.now)
        self.assertTrue(error)
        self.assertIn("99", text)
        self.assertTrue(SL.note(self.db, OWNER, {}, self.now)[1])


class EndTest(LookCase):
    """三種結局分得出來：做了、她選擇不看、程式出錯。"""

    def test_did(self):
        SL.look(self.db, {})
        self.assertEqual(self.close(), "did")
        self.assertEqual(len(SF.seen_urls(self.db, self.now)), len(POSTS))

    def test_her_last_words_are_not_cut_mid_sentence(self):
        SL.look(self.db, {})
        self.close(text="看完有點想吃麵。" * 60)
        self.assertTrue(self.detail()["said"].endswith("想吃麵。"))

    def test_chose_not(self):
        self.assertEqual(self.close(text="先不看，想睡"), "chose_not")
        self.assertIn("沒有看內容", SL.look_line(SL.looks(self.db, 0)[0]))

    def test_error_keeps_the_posts_for_next_time(self):
        self.assertEqual(self.close(ok=False), "")  # 沒醒成：畫面留著
        self.assertIsNotNone(SL.waiting(self.db))
        self.assertEqual(self.close(tools_called=["mcp__mylog__feed_look"]), "error")
        self.assertEqual(SF.seen_urls(self.db, self.now), set())
        self.assertIn("沒看到", SL.chat_line(self.db))

    def test_too_late_is_an_error(self):
        self.assertIsNone(SL.waiting(self.db, self.now + datetime.timedelta(seconds=SL.KEEP_S + 1)))
        self.assertEqual(self.detail()["end"], "error")

    def scroll(self, posts, save=SL._save):  # noqa: SLF001
        """滑一次（假瀏覽器），回那一次的 look。"""
        async def browse(*_a, **_k):
            return {"state": "ok", "reason": "", "posts": posts, "blocked": [], "counts": {"ig": len(posts)}}
        SL._drop(self.db)  # noqa: SLF001 - setUp 那一個先收掉，不然不會再滑
        with mock.patch.object(SF, "browse", browse), mock.patch.object(SF, "report_status") as report, \
                mock.patch.object(SL, "_save", save):
            result = asyncio.run(SF._scroll(self.db, OWNER, self.now, "her"))  # noqa: SLF001
        report.assert_called_once()
        self.assertEqual({p["text"] for p in result["posts"]}, {""})  # 出錯也照樣不留別人的文字
        self.run_id = self.db.execute("SELECT MAX(id) FROM social_feed_runs").fetchone()[0]
        return self.detail()

    def test_screen_that_was_not_opened_is_an_error_with_a_reason(self):
        look = self.scroll([dict(p) for p in POSTS], save=mock.Mock(side_effect=PermissionError("busy")))
        self.assertEqual((look["end"], look["why"]), ("error", "SCREEN_NOT_SAVED:PermissionError"))
        self.assertEqual(SF.seen_urls(self.db, self.now), set())  # 她沒看到，下次滑還會出現
        self.assertIn("沒看到", SL.chat_line(self.db))
        look = self.scroll([{**POSTS[0], "source": "elsewhere"}])
        self.assertEqual((look["end"], look["why"]), ("error", "SCREEN_EMPTY"))

    def test_screen_that_opened_stays_waiting(self):
        self.assertEqual(self.scroll([dict(p) for p in POSTS]), {"end": "waiting"})
        self.assertIsNotNone(SL.waiting(self.db))

    def test_newer_screen_is_not_closed_by_an_older_wake(self):
        shown = SL.waiting(self.db)["at"]
        SL.open_screen(self.db, self.run_id, POSTS, self.now + datetime.timedelta(minutes=5))
        self.assertEqual(SL.close_screen(self.db, {"ok": True}, shown), "")
        self.assertIsNotNone(SL.waiting(self.db))

    def test_screen_lines_are_facts(self):
        text = "\n".join(SL.screen_lines(SL.waiting(self.db)))
        self.assertIn("IG 3 則、Threads（脆） 2 則", text)
        self.assertIn("「登山」1 則", text)


class ImageTest(unittest.TestCase):
    def test_only_the_two_image_hosts(self):
        for url in ("https://scontent.cdninstagram.com/a.jpg", "https://scontent-tpe1-1.cdninstagram.com/v/t51/x.jpg?stp=1&token=ab",
                    "https://instagram.ftpe7-1.fna.fbcdn.net/v/y.webp"):  # 正常反例：真的圖床，帶 token 的網址也要過
            self.assertTrue(SL.image_ok(url), url)
        for url in ("http://scontent.cdninstagram.com/a.jpg", "https://cdninstagram.com.evil.test/a.jpg", "https://127.0.0.1/a.jpg",
                    "file:///c:/a.jpg", "https://evilfbcdn.net/a.jpg", "", None):
            self.assertFalse(SL.image_ok(url), url)

    def test_read_posts_carry_image_urls(self):
        node = {"image_versions2": {"candidates": [{"width": 1440, "url": "big"}, {"width": 720, "url": "mid"}, {"width": 320, "url": "small"}]}}
        self.assertEqual(SF._images(node), ["mid"])
        self.assertEqual(SF._images({"carousel_media": [node, {"display_url": "d"}]}), ["mid", "d"])
        self.assertEqual(SF._images({}), [])


if __name__ == "__main__":
    unittest.main()

"""她在 IG 上自己的事：看他的限動和貼文、發東西、改自介和大頭貼。工具端 social_self.use，bridge 端 social_hand.turn。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import line_inner  # noqa: E402
import line_ownlife  # noqa: E402
import social_cli as SC  # noqa: E402
import social_dm as DM  # noqa: E402
import social_hand as SH  # noqa: E402
import social_look as SL  # noqa: E402
import social_scroll as SS  # noqa: E402
import social_self as ME  # noqa: E402
from fake_social_private import CAT, HIM, HIS_2, HIS_NAME_2, HIS_NAME  # noqa: E402
from test_social_dm import OWNER, PNG, Case  # noqa: E402

STORY = [{"pk": "501", "taken_at": 1798400000, "media_type": 1, "caption": {"text": "今天的海"},
          "image_versions2": {"candidates": [{"url": "https://x.cdninstagram.com/s.jpg"}]}}]


class SelfCase(Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.work, self.told = self.folder / "work", []
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_dm_every", "0")  # 這裡只看她自己的事，不順便看私訊
        DM.know(self.db, "threads", HIS_NAME, "77", HIS_NAME)
        self.work.mkdir()
        (self.work / "cat.png").write_bytes(PNG)

        async def tell(text):
            self.told.append(text)
        DM.HOOKS["tell"] = tell

    async def use(self, do, *, side="wake", wait=60 if os.getenv("SOCIAL_LIVE_CHROME") else 10, **args):
        """她叫工具（另一條執行緒、另一個連線），同時 bridge 在轉。"""
        import sqlite3  # noqa: PLC0415
        done, out = threading.Event(), []

        def tool():
            db = sqlite3.connect(self.folder / "bot.sqlite3", timeout=20)
            try:
                out.append(ME.use(db, OWNER, {"do": do, **args}, side=side, workspace=str(self.work), wait=wait))
            finally:
                db.close()
                done.set()
        thread = threading.Thread(target=tool)
        with mock.patch.object(SS, "POLL_S", 0.01):
            thread.start()
            while not done.is_set():
                await SH.turn(self.db, OWNER, self.phone)
                await asyncio.sleep(0.01)
            thread.join()
        return out[0]

    def log(self, kind="did"):
        return [r[0] for r in self.db.execute("SELECT text FROM her_log WHERE kind=? ORDER BY id", (kind,))]


class HisTest(SelfCase):
    async def test_his_story(self):
        self.site.stories = STORY
        text, images, ok = await self.use("his_story", why="想看他在哪")
        self.assertTrue(ok, text)
        self.assertIn("今天的海", text)
        self.assertIn("他會知道", text)
        self.assertEqual(len(images), 1)
        self.assertEqual([s["reelMediaOwnerId"] for s in self.site.seen], [HIM])
        self.assertIn("想看他在哪", self.log("saw")[0])

    async def test_his_two_accounts_are_both_looked_at_or_just_one(self):
        self.two()
        self.site.stories = STORY
        text, _images, ok = await self.use("his_story")
        self.assertTrue(ok, text)
        self.assertEqual([s["reelMediaOwnerId"] for s in self.site.seen], [HIM, HIS_2])
        self.assertIn(f"@{HIS_NAME}", text)
        self.assertIn(f"@{HIS_NAME_2}", text)
        self.assertTrue((await self.use("his_story", account=HIS_NAME_2))[2])
        self.assertEqual([s["reelMediaOwnerId"] for s in self.site.seen][2:], [HIS_2])
        self.assertIn("不是他的帳號", (await self.use("his_story", account="igcat"))[0])

    async def test_no_story_now(self):
        real = self.site.page
        self.site.page = lambda p, path, q: real(p, path, q)
        if not self.LIVE:
            async def where():
                return "https://www.instagram.com/pal_his/"
            with mock.patch("fake_social_private.PlainPrivate.where", lambda _s: where()):
                text, _images, ok = await self.use("his_story")
            self.assertTrue(ok)
            self.assertIn("沒有", text)

    async def test_the_name_is_now_someone_else(self):
        """他改了帳號名、那個名字被別人拿走：編號不一樣就不打開。"""
        self.site.stories, self.site.names["pal_his"] = STORY, CAT
        text, _images, ok = await self.use("his_story")
        self.assertFalse(ok)
        self.assertIn("不是他", text)
        self.assertEqual(self.site.seen, [])

    async def test_not_known_yet_or_switched_off(self):
        self.db.execute("DELETE FROM social_his")
        self.db.commit()
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_name", "")
        self.assertIn("設定頁填", (await self.use("his_posts"))[0])
        line_inner.set_setting(self.db, OWNER, "ownlife_ig_his", "off")
        text, _images, ok = await self.use("his_story")
        self.assertEqual((ok, [p for p in self.site.gets if "/stories/" in p]), (False, []))
        self.assertIn("關著", text)


class PostTest(SelfCase):
    async def test_post_when_only_he_follows(self):
        text, _images, ok = await self.use("post", text="今天的貓", image="cat.png", why="很可愛")
        self.assertTrue(ok, text)
        self.assertEqual(self.site.sent, [("/api/v1/media/configure/", "今天的貓")])
        self.assertIn("今天的貓", self.log()[0])
        self.assertIn("因為很可愛", self.log()[0])
        self.assertIn("今天的貓", "".join(ME.lines(self.db, OWNER, time.time())))

    async def test_asking_again_with_other_words_does_not_post_twice(self):
        """聊天時一步最多等 9 秒，網頁常常比較慢：她再叫一次、理由寫得不一樣，也只發一次。"""
        import social_scroll  # noqa: PLC0415
        args = {"text": "今天的貓", "image": "cat.png"}
        first = ME.use(self.db, OWNER, {"do": "post", **args, "why": "可愛"}, side="chat", workspace=str(self.work), wait=0)
        self.assertFalse(first[2])  # 沒輪到就收回
        image, _why = ME.take_picture("cat.png", str(self.work))
        social_scroll.init(self.db)
        with self.db:  # 正在送，她沒等到
            step = self.db.execute("INSERT INTO social_steps (at, ask, state) VALUES (?, ?, 'doing')", (time.time(), json.dumps(
                {"on": "ig", "do": "post_own", "args": {"text": "今天的貓", "image": image, "why": "可愛", "side": "chat"}}, ensure_ascii=False, sort_keys=True))).lastrowid
        again = ME.use(self.db, OWNER, {"do": "post", **args, "why": "想給他看"}, side="chat", workspace=str(self.work), wait=0)
        self.assertIn("不會做兩次", again[0])
        self.assertEqual([r[0] for r in self.db.execute("SELECT id FROM social_steps")], [step])

    async def test_a_line_on_threads(self):
        """脆：寫字的地方點了才打得了字；背後那個「發佈」不會按到。沒有人追蹤她就照實說。"""
        text, _images, ok = await self.use("post", on="threads", text="今天的貓")
        self.assertTrue(ok, text)
        self.assertEqual(self.site.sent, [("/api/v1/media/configure_text_only_post/", "今天的貓")])
        self.assertIn("沒有人追蹤我", text)

    async def test_story_when_only_he_follows(self):
        self.site.story_entry = True  # 真的電腦網頁現在沒有；哪天有了就發得出去
        text, _images, ok = await self.use("story", image="cat.png")
        self.assertTrue(ok, text)
        self.assertEqual(self.site.sent, [("/api/v1/web/create/configure_to_story/", "")])

    async def test_one_more_follower_and_nothing_goes(self):
        self.site.fans.append((CAT, "igcat"))
        for do, args in (("post", {"text": "嗨"}), ("story", {})):
            text, _images, ok = await self.use(do, image="cat.png", **args)
            self.assertFalse(ok)
            self.assertIn("還有 1 個人追蹤", text)
        self.assertEqual((self.site.sent, self.site.pictures), ([], 0))
        self.assertEqual(self.guards, ["SOCIAL_AUDIENCE"] * 2)

    async def test_both_followers_are_his_accounts(self):
        """填的兩個帳號都追蹤她：全部都是他，發得出去；只認得一個就不發。"""
        self.site.fans.append((HIS_2, HIS_NAME_2))
        self.assertIn("還有 1 個人追蹤", (await self.use("post", text="嗨", image="cat.png"))[0])
        self.two()
        text, _images, ok = await self.use("post", text="嗨", image="cat.png")
        self.assertTrue(ok, text)

    async def test_the_list_is_shorter_than_the_number_on_the_page(self):
        self.site.fans_count = 3
        text, _images, ok = await self.use("post", text="嗨", image="cat.png")
        self.assertFalse(ok)
        self.assertIn("看不清楚", text)
        self.assertEqual(self.site.sent, [])

    async def test_public_account_and_standby_mode(self):
        self.site.private["ig"] = False
        self.assertFalse((await self.use("post", text="嗨", image="cat.png"))[2])
        self.assertEqual(self.guards, ["SOCIAL_PRIVATE"])
        self.assertEqual(self.site.sent, [])

    async def test_no_story_on_the_web_page_is_said(self):
        text, _images, ok = await self.use("story", image="cat.png")
        self.assertFalse(ok)
        self.assertIn("找不到發限動", text)
        self.assertEqual((self.site.sent, self.site.pictures), ([], 0))

    async def test_no_answer_is_unsure_and_remembered(self):
        with mock.patch.object(ME, "_sent", side_effect=SC.Lost):
            text, _images, ok = await self.use("post", text="嗨", image="cat.png")
        self.assertFalse(ok)
        self.assertIn("不確定", text)
        self.assertIn("不確定", self.log()[0])

    async def test_only_pictures_from_her_folder(self):
        (self.folder / "secret.png").write_bytes(PNG)
        (self.work / "note.png").write_text("不是圖")
        for image in (str(self.folder / "secret.png"), "../secret.png", "nothing.png", "note.png"):
            text, _images, ok = await self.use("post", text="嗨", image=image)
            self.assertFalse(ok, text)
        self.assertEqual(self.site.opened, [])

    async def test_what_is_missing_is_said_before_opening_anything(self):
        for do, args, say in (("post", {"text": "嗨"}, "一定要有圖"), ("story", {"image": "cat.png", "text": "嗨"}, "寫在圖上"), ("bio", {"text": "字" * 151}, "太長"),
                              ("avatar", {}, "要給一張圖"), ("bio", {"text": "嗨", "on": "threads"}, "只有 IG")):
            text, _images, ok = await self.use(do, **args)
            self.assertFalse(ok)
            self.assertIn(say, text)
        self.assertEqual(self.site.opened, [])


class ProfileTest(SelfCase):
    async def back(self):
        number = ME.panel(self.db, OWNER)["changes"][0]["id"]
        said = ME.put_back(self.db, str(number))
        await SH.turn(self.db, OWNER, self.phone)
        return said

    async def test_bio_keeps_the_old_one_tells_him_and_can_go_back(self):
        text, _images, ok = await self.use("bio", text="喜歡貓的人", side="chat")
        self.assertTrue(ok, text)
        self.assertEqual(self.site.bio, "喜歡貓的人")
        self.assertIn("原本是：「舊的自介」", self.told[0])
        self.assertEqual(self.db.execute("SELECT side FROM her_log WHERE kind='did'").fetchone()[0], "chat")  # 聊天時做的，不記成醒來時做的
        self.assertIn("改回去", await self.back())
        self.assertEqual(self.site.bio, "舊的自介")
        self.assertIn("他在設定頁把我的 IG 自介改回舊的", self.log()[-1])
        self.assertEqual(len(self.told), 1)  # 他自己按的不用再告訴他
        self.assertFalse(ME.panel(self.db, OWNER)["changes"][0]["back"])
        self.assertIn("找不到", ME.put_back(self.db, "999"))

    async def test_followers_do_not_matter_for_the_bio(self):
        self.site.fans.append((CAT, "igcat"))
        self.assertTrue((await self.use("bio", text="新的"))[2])

    async def test_the_same_bio_is_not_sent(self):
        text, _images, ok = await self.use("bio", text="舊的自介")
        self.assertFalse(ok)
        self.assertIn("本來就是", text)
        self.assertEqual(self.told, [])

    async def test_avatar_keeps_the_old_picture(self):
        with mock.patch.object(SL, "FETCH", lambda _u: ("image/png", PNG + b"old")):
            text, _images, ok = await self.use("avatar", image="cat.png")
        self.assertTrue(ok, text)
        old = self.db.execute("SELECT old FROM social_mine").fetchone()[0]
        self.assertEqual(Path(old).read_bytes(), PNG + b"old")
        await self.back()
        self.assertEqual(len(self.site.sent), 2)

    async def test_old_picture_cannot_be_kept_so_nothing_changes(self):
        with mock.patch.object(SL, "FETCH", lambda _u: None):
            text, _images, ok = await self.use("avatar", image="cat.png")
        self.assertFalse(ok)
        self.assertIn("存不下來", text)
        self.assertEqual(self.site.sent, [])

    async def test_restart_in_the_middle_is_unsure(self):
        ME.init(self.db)
        self.db.execute("INSERT INTO social_mine (at, platform, what, new, state) VALUES (strftime('%s','now'), 'ig', 'bio', '新的', 'doing')")
        ME.interrupted(self.db)
        self.assertIn("不確定", "".join(ME.lines(self.db, OWNER, time.time())))


class SettingsTest(unittest.TestCase):
    def test_on_and_only_the_login_source_waits_for_him(self):
        """真的頁面看過了：四個都開，要不要用由她決定；她登入的來源還是等他打開。"""
        self.assertEqual(line_ownlife.DEFAULT_OFF, {"src_social_login"})
        self.assertNotIn("驗過", "".join(h for _k, _t, h in line_ownlife.SWITCHES))


@unittest.skipUnless(os.getenv("SOCIAL_LIVE_CHROME") == "1", "要開真的 Chrome")
class ChromeHisTest(HisTest):
    LIVE = True


@unittest.skipUnless(os.getenv("SOCIAL_LIVE_CHROME") == "1", "要開真的 Chrome")
class ChromePostTest(PostTest):
    LIVE = True


@unittest.skipUnless(os.getenv("SOCIAL_LIVE_CHROME") == "1", "要開真的 Chrome")
class ChromeProfileTest(ProfileTest):
    LIVE = True


if __name__ == "__main__":
    unittest.main()

"""她的生活變淡。只用假貼文、假圖、假瀏覽器、假大腦；資料庫和狀態檔放系統暫存區，測完刪掉。

- 滑夠份量：首頁的時間用完也去探索頁補、剩下的時間補兩邊；補不滿記 short 和原因；停在 running 的收尾。
- 剛滑完的最上面幾則連圖直接給她看；圖只收社群畫面資料夾裡的、有上限；看不了圖的模型退回文字；圖不跟著之後的對話重送。
- 事實：同一個編號這一天寫過幾次、七天沒用過的東西、昨天用了多少；沒變化的不每次重說。
- 獨白只抄最近幾次、同一次只抄一份。"""
import asyncio
import base64
import datetime
import random
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
for p in (BRIDGE, BRIDGE / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import dsh_service  # noqa: E402
import line_mood  # noqa: E402
import social_feed as SF  # noqa: E402
import social_look as SL  # noqa: E402
import xl_host  # noqa: E402
import xl_idle  # noqa: E402
import xl_mirror  # noqa: E402
import xl_rotate  # noqa: E402
import xl_shared  # noqa: E402
import test_dsh_onebrain as OB  # noqa: E402
import test_social_look as LOOK  # noqa: E402
import test_wakeself1 as WAKE  # noqa: E402
from test_social_feed import FakeBrowser, ig_page, ig_posts, threads_page, threads_posts  # noqa: E402

HOME, EXPLORE, THREADS = SF.HOMES["ig"], SF.EXPLORE_URL, SF.HOMES["threads"]


class Slow(FakeBrowser):
    """每個網址一次給幾則、讀一次花幾秒：首頁讀很久還是不夠。"""

    def __init__(self, clock, pages):
        super().__init__({})
        self.clock, self.plan, self.served = clock, pages, {}

    async def html(self):
        make, each, cost, most = self.plan[self.url]
        self.clock[0] += cost
        n = self.served[self.url] = min(most, self.served.get(self.url, 0) + each)
        return make(n)


def ig(start):
    return lambda n: ig_page(ig_posts(n, start))


def threads(n):
    return threads_page(threads_posts(n))


class FillUp(unittest.TestCase):
    def go(self, pages, quota=None):
        clock = [0.0]
        browser = Slow(clock, pages)

        async def launcher():
            return browser

        async def sleep(_s):
            return None
        with mock.patch.object(SF, "SLEEP", sleep), mock.patch.object(SF, "CLOCK", lambda: clock[0], create=True), \
                mock.patch.object(SF, "gaming", lambda: False):
            got = asyncio.run(SF.browse(("ig", "threads"), quota or {"ig": 50, "threads": 100}, rng=random.Random(1), launcher=launcher))
        return got, browser, clock[0]

    def test_home_out_of_time_goes_to_explore(self):
        got, browser, _ = self.go({HOME: (ig(0), 1, 16, 999), EXPLORE: (ig(500), 10, 5, 999), THREADS: (threads, 5, 5, 999)})
        self.assertEqual(got["ends"]["ig"], SF.STEP_TIME)
        self.assertEqual((got["state"], got["counts"]["ig"], got["counts"]["threads"]), ("ok", 50, 100))
        self.assertEqual(browser.opened, [HOME, THREADS, EXPLORE])

    def test_left_over_time_goes_back_to_slow_threads(self):
        """脆一則變高、一直捲得慢時，首段 480 秒會不夠；剩下的時間拿來補，不提早收工。"""
        got, browser, used = self.go({HOME: (ig(0), 1, 16, 999), EXPLORE: (ig(500), 10, 5, 999), THREADS: (threads, 1, 5.5, 999)})
        self.assertEqual((got["counts"]["ig"], got["counts"]["threads"]), (50, 100))
        self.assertEqual(browser.opened, [HOME, THREADS, EXPLORE, THREADS])
        self.assertLessEqual(used, SF.SESSION_MAX_S + 20)

    def test_not_full_is_not_ok_and_says_why(self):
        got, _, _ = self.go({HOME: (ig(0), 1, 16, 5), EXPLORE: (ig(500), 1, 5, 3), THREADS: (threads, 1, 20, 999)})
        self.assertEqual(got["state"], "short")
        self.assertIn("IG 8/50", got["reason"])
        self.assertRegex(got["reason"], r"脆 \d+/100（時間到）")

    def test_full_home_never_opens_explore(self):
        got, browser, _ = self.go({HOME: (ig(0), 25, 5, 999), THREADS: (threads, 25, 5, 999)})
        self.assertEqual((got["state"], browser.opened), ("ok", [HOME, THREADS]))


class Bookkeeping(LOOK.LookCase):
    def test_short_counts_as_a_round_and_is_not_an_alarm(self):
        for _ in range(SF.EMPTY_RUNS):
            SF.record(self.db, self.now, {"state": "short", "reason": "IG 36/50（時間到）", "counts": {"ig": 36, "threads": 90}})
        self.assertEqual(SF.stall_alert(self.db, ("ig", "threads")), "")
        self.assertEqual(SF.scrolled_today(self.db, self.now)["sched"], SF.EMPTY_RUNS + 1)

    def test_cut_rows_are_closed_but_a_running_one_is_not(self):
        def row(minutes):
            with self.db:
                return self.db.execute("INSERT INTO social_feed_runs (day, at, state) VALUES ('d', ?, 'running')",
                                       (self.now.timestamp() - minutes * 60,)).lastrowid
        old, fresh = row(180), row(5)
        self.assertEqual(SF.close_cut(self.db, self.now), 1)
        state = dict(self.db.execute("SELECT id, state FROM social_feed_runs").fetchall())
        self.assertEqual((state[old], state[fresh]), ("cut", "running"))
        self.assertEqual(self.db.execute("SELECT reason, ended-at FROM social_feed_runs WHERE id=?", (old,)).fetchone(),
                         (SF.CUT_REASON, SF.SESSION_MAX_S))
        self.assertIn(("fault_cut", self.now.timestamp() - 180 * 60),
                      xl_mirror.faults(self.db, self.now.timestamp() - 86400, self.now.timestamp()))


class OnTop(LOOK.LookCase):
    """最上面幾則直接擺在她眼前。"""

    def lay(self):
        data = SL.waiting(self.db)
        return SL.lay_out(self.db, data, SL.fetch_top(data))

    def test_text_and_pictures_are_in_the_facts(self):
        data = self.lay()
        text = "\n".join(SL.screen_lines(data, woke=True))
        for words in ("1. IG　橘貓把鍵盤當床（圖附在後面，標著清單第 1 則）", "2. IG　手沖示範（影片封面附在後面，標著清單第 2 則）",
                      "5. 脆　山頂的雲海好壯觀（圖附在後面，標著清單第 5 則）",
                      SL.NOT_ORDERS, "我是滑完就醒的"):
            self.assertIn(words, text)
        paths = SL.shown_images(data)
        self.assertEqual([Path(p).read_bytes().decode().rsplit("/", 1)[1] for p in paths], ["CAT0.jpg", "VID0.jpg", "SET0.jpg", "GAME0.jpg"])
        self.assertTrue(all(Path(p).parent == SL.show_dir(self.db) for p in paths))

    def test_picture_that_did_not_load_says_so(self):
        SL.FETCH = lambda url: None
        data = self.lay()
        self.assertEqual(SL.shown_images(data), [])
        self.assertIn("這裡沒帶出來", "\n".join(SL.screen_lines(data)))

    def test_seen_on_top_is_not_the_same_as_looking(self):
        self.lay()
        self.assertEqual(self.close(images=4), "chose_not")  # 她自己沒去翻、沒記
        look = self.detail()
        self.assertEqual((look["shown"], look["shown_images"], look["opened"]), (5, 4, 0))
        line = SL.look_line({"at": time.time(), "ig": 3, "threads": 2, **look})
        self.assertIn("最上面 5 則（4 張圖）擺在眼前，其他的沒翻", line)
        self.assertFalse(SL.show_dir(self.db).exists())  # 畫面關掉，圖也刪掉

    def test_pictures_that_never_reached_her_are_not_counted(self):
        self.lay()
        self.close()  # 備援的模型看不到圖
        self.assertEqual(self.detail()["shown_images"], 0)

    def test_failed_wake_keeps_the_screen(self):
        self.lay()
        self.assertEqual(self.close(ok=False), "")
        self.assertTrue(SL.shown_images(SL.waiting(self.db)))

    def test_note_on_a_shown_post_knows_she_saw_the_picture(self):
        self.lay()
        SL.note(self.db, LOOK.OWNER, {"posts": [{"n": 1, "words": "牠睡在空白鍵上"}]}, self.now)
        self.assertIn("看了 1 張圖", self.db.execute("SELECT title FROM ownlife_notes").fetchone()[0])


class TaskImages(OB.HttpTests):
    """/task 的 images：只有醒來那一輪、只收社群畫面資料夾、有上限；聊天不變。"""

    def setUp(self):
        super().setUp()
        self.screen = self.tmp / "social_screen"
        self.screen.mkdir()
        patcher = mock.patch.object(dsh_service, "SCREEN_DIR", self.screen)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.use()
        self.port = self._serve()

    def picture(self, name="1-1.jpeg", body=b"jpeg", folder=None):
        path = (folder or self.screen) / name
        path.write_bytes(body)
        return str(path)

    def task(self, **more):
        body = {"prompt": "醒來", "session_id": "ob-w", "profile": "main", "author": "owner", "round": "wake", **more}
        code, got = self._call(self.port, "POST", "/task", body)
        calls = OB.FakeHarness.instances[-1].run_calls if OB.FakeHarness.instances else []
        return code, got, calls[-1][0] if calls else None

    def test_chat_is_sent_exactly_as_before(self):
        code, got, sent = self.task(round="chat", prompt="你在幹嘛")
        self.assertEqual((code, type(sent), "images" in got), (200, str, False))
        self.assertTrue(sent.endswith("你在幹嘛"))
        self.assertEqual(self.task(round="chat", images=[self.picture()])[0], 400)  # 聊天那條路不收這個欄位

    def test_wake_gets_text_and_pictures(self):
        code, got, sent = self.task(images=[self.picture("7-40.jpeg")])
        self.assertIn("清單第 40 則的圖：我剛滑到的貼文，不是他傳的", sent[1]["text"])
        self.assertEqual((code, got["images"]), (200, 1))
        self.assertEqual([b["type"] for b in sent], ["text", "text", "image"])
        self.assertEqual((sent[0]["text"][-2:], base64.b64decode(sent[2]["data"]), sent[2]["mimeType"]), ("醒來", b"jpeg", "image/jpeg"))

    def test_only_that_folder_and_with_limits(self):
        good = self.picture()
        for images in ([self.picture(folder=self.tmp)], [good] * (dsh_service.MAX_WAKE_IMAGES + 1), [self.picture("a.txt")],
                       [self.picture("big.png", b"x" * (dsh_service.MAX_WAKE_IMAGE_BYTES + 1))], "x"):
            self.assertEqual(self.task(images=images)[0], 400, str(images)[:80])
        self.assertEqual(dsh_service.MAX_WAKE_IMAGES, SL.SHOW_IMAGES)
        self.assertEqual(dsh_service.MAX_WAKE_IMAGE_BYTES, SL.IMAGE_MAX)

    def test_missing_file_or_blind_model_falls_back_to_words(self):
        code, got, sent = self.task(images=[str(self.screen / "gone.jpeg")])
        self.assertEqual((code, got["images"], type(sent)), (200, 0, str))
        self.assertIn("這次沒有送到", sent)
        turn = {"wants_images": 1, "images": [{"type": "image"}]}
        text, n = dsh_service.with_images("醒來", turn, ("text",))
        self.assertEqual((n, text), (0, f"醒來\n\n{dsh_service.NO_PICTURES}"))
        self.assertEqual(dsh_service.with_images("醒來", {}, ("text", "image")), ("醒來", 0))


for _name in [n for n in dir(TaskImages) if n.startswith("test_") and n not in TaskImages.__dict__]:
    setattr(TaskImages, _name, None)  # 只借用 HttpTests 的假服務，不重跑它的題


class NoResend(unittest.TestCase):
    """有圖的那一段：他正在聊就先留著，安靜下來才換。"""

    def test_rotates_when_quiet_and_survives_chat_rounds(self):
        clock = [1_000_000.0]
        knobs = {"ob_rotate_quiet": "30", "ob_rotate_input": "60000", "ob_rotate_hard": "80000"}
        rot = xl_rotate.Rotation(clock=lambda: clock[0], cfg=lambda k: knobs.get(k, "off"), prefix=lambda: "p")
        rot.record("ob-xl-main", "在嗎", {"ok": True, "text": "在"}, rid="a")
        rot.record("ob-xl-main", "醒來", {"ok": True, "text": "看到貓"}, rid="b", role="wake")
        rot.drop_images("ob-xl-main")
        rot.record("ob-xl-main", "那隻貓呢", {"ok": True, "text": "橘的"}, rid="c")
        self.assertIsNone(rot.due("ob-xl-main"))
        self.assertIsNone(rot.reason("ob-xl-main"))  # 他接著說話時不換，圖還看得到
        clock[0] += 31 * 60
        self.assertEqual(rot.due("ob-xl-main"), "images")


class WakeCopy(unittest.TestCase):
    def test_what_she_wrote_alone_is_counted_not_copied(self):
        rows = [xl_shared.Row("m1", 1, "在嗎", "user")] + [
            xl_shared.Row(f"{xl_host.REQUEST_PREFIX}idle-w{i}", i, f"全文{i}", "wake") for i in range(10, 20)]
        woke = [xl_shared.Row(f"wake:w{i}", i, f"節錄{i}", "wake") for i in range(2, 20)]
        kept, alone = xl_host._no_wakes(rows, woke)
        self.assertEqual(([r.text for r in kept], alone), (["在嗎"], 18))  # 同一次在兩邊各有一份，算一次
        self.assertEqual(xl_host._no_wakes([], []), ([], 0))


class Facts(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        xl_idle.init(self.db)
        self.now = datetime.datetime(2026, 12, 28, 20, 0).timestamp()

    def wakes(self, notes, gap=3600):
        with self.db:
            for i, note in enumerate(notes):
                at = self.now - (len(notes) - i) * gap
                self.db.execute("INSERT INTO xl_wake_runs (wake_id, at, finished, outcome, note) VALUES (?, ?, ?, 'did', ?)",
                                (f"w{at}", at, at + 60, note))

    def test_same_commit_again_and_again_is_said_once_with_times(self):
        self.wakes(["看 1a2b3c4d 那筆", "休息", "接著看 1a2b3c4d", "1a2b3c4d 還剩三個檔"])
        line, = xl_idle.circling(self.db, self.now)
        self.assertIn("醒來 4 次，有 3 次寫的都是 1a2b3c4d", line)

    def test_ordinary_days_say_nothing(self):
        for notes in (["12/28 早上醒來", "12/28 中午醒來", "12/28 晚上醒來"], ["看 1a2b3c4d", "看 1a2b3c4d", "睡"],
                      ["IG 36 則", "IG 36 則", "IG 36 則"], ["想他", "想他", "想他", "想他"]):
            self.db.execute("DELETE FROM xl_wake_runs")
            self.wakes(notes)
            self.assertEqual(xl_idle.circling(self.db, self.now), [], notes)
        self.db.execute("DELETE FROM xl_wake_runs")
        self.wakes(["看 1a2b3c4d"] * 3, gap=40000)  # 不同天
        self.assertEqual(xl_idle.circling(self.db, self.now), [])

    def test_unused_things_and_yesterday_money(self):
        first, money = xl_idle.day_lines(self.db, now=self.now, spent=0.18, floor=1.0)
        for tool in ("mood_note", "post_daily", "who_i_am", "drop"):
            self.assertIn(tool, first)
        self.assertNotIn("tidy", first)  # 封存庫沒給就不猜
        self.assertIn("US$0.18", money)
        self.assertEqual(len(xl_idle.day_lines(self.db, now=self.now, spent=1.2, floor=1.0)), 1)

    def test_used_ones_drop_out(self):
        line_mood.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO mood_event_log (event_id, at, kind, actor) VALUES (1, ?, 'open', 'her')", (self.now - 60,))
        self.assertNotIn("mood_note", xl_idle.day_lines(self.db, now=self.now)[0])


class RunOnce(WAKE.Base):
    """真的走一次 line_idle.run_once：給大腦的是什麼。"""

    def screen(self):
        SL.FETCH = lambda url: ("image/jpeg", b"x")
        self.addCleanup(setattr, SL, "FETCH", None)
        now = datetime.datetime.fromtimestamp(self.clock)
        run = SF.record(self.db, now, {"state": "ok", "counts": {"ig": 3, "threads": 2}}, look={"end": "waiting"})
        SL.open_screen(self.db, run, LOOK.POSTS, now)

    def test_pictures_go_along_and_the_screen_comes_first(self):
        xl_idle.set_plan(self.db, WAKE.OWNER, self.clock + 7200, "接著看那篇", now=self.clock - 60)
        self.screen()
        host = WAKE.Host({**WAKE.OK, "images": 4})
        self.assertTrue(self.run_once(host).startswith("woke"))
        body = host.bodies[0]
        self.assertEqual(len(body["images"]), SL.SHOW_IMAGES)
        self.assertLess(body["facts"].index("【剛滑到的】"), body["facts"].index("【我上次留給自己的話】"))
        self.assertIn("橘貓把鍵盤當床", body["facts"])
        self.assertFalse(SL.show_dir(self.db).exists())

    def test_note_for_later_waits_for_its_time(self):
        """她留給自己的話：什麼時候醒來都只說有留、去哪裡看，自己去看就整句給。"""
        xl_idle.set_plan(self.db, WAKE.OWNER, None, "接著看那篇", now=self.clock - 90)
        self.assertIn("留了一句話給現在（想看：my_log 的 kind=life）", xl_idle.wake_facts(self.db, WAKE.OWNER, self.clock - 80))
        self.assertIn("留給現在的話：「接著看那篇」", xl_idle.more_facts(self.db, WAKE.OWNER, self.clock - 80))
        due = self.clock + 7200
        xl_idle.set_plan(self.db, WAKE.OWNER, due, "接著看那篇", now=self.clock - 60)
        early = xl_idle.wake_facts(self.db, WAKE.OWNER, self.clock)
        self.assertNotIn("接著看那篇", early)
        self.assertIn("留給那時的話到時候再看", early)
        self.assertIn("留給那時的話：「接著看那篇」", xl_idle.more_facts(self.db, WAKE.OWNER, self.clock))  # 她想先看就看得到
        for at in (due - 30, due, due + 4000):
            facts = xl_idle.wake_facts(self.db, WAKE.OWNER, at)
            self.assertIn("留了一句話給現在", facts)
            self.assertNotIn("接著看那篇", facts)

    def test_daily_lines_once_a_day(self):
        host = WAKE.Host()
        for _ in range(2):
            self.due_now()
            self.run_once(host)
        with_line = [b for b in host.bodies if "一次都沒用過" in b["facts"]]
        self.assertEqual(len(with_line), 1)
        self.assertNotIn("images", host.bodies[0])  # 沒滑到就沒有圖

    def test_not_back_yet_is_said_only_once(self):
        xl_idle.hold_until_back(self.db, True, self.clock - 60)
        first, second = (xl_idle.wake_facts(self.db, WAKE.OWNER, self.clock + i) for i in range(2))
        self.assertIn("還沒傳訊息來", first)
        self.assertNotIn("還沒傳訊息來", second)
        self.assertIn("等他回來再說", second)

    def test_weekly_lists_what_was_never_used(self):
        with mock.patch("her_log.standby_state", lambda *_a: "off"), mock.patch("her_log.standby_spans", lambda *_a: []):
            text = xl_mirror.weekly(self.db, WAKE.OWNER, self.clock)
        self.assertIn("記心情 0 次", text)
        self.assertRegex(text, "一次都沒有的：.*貼日常頻道")


if __name__ == "__main__":
    unittest.main()

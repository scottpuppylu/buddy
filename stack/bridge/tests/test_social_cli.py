"""social_cli：她用自己的 IG／脆帳號的外殼。後端全是假的，不登入、不連網。"""
import json
import os
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("GUARD_EVENTS_LOG", "off")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import social_cli  # noqa: E402
import social_feed  # noqa: E402
from social_cli import Lost, Shell, Stop  # noqa: E402

HIM, CAT, FAKE_OWNER = "111", "222", "333"
POST = {"author": "cat", "text": "今天好冷", "time": "2026-12-29T00:00:00+00:00", "url": "https://www.instagram.com/p/AbC123/",
        "images": ["https://x.example/1.jpg"]}


class Fake:
    """假後端：記下叫過什麼；answers 可以是值、函式或例外。"""

    def __init__(self, **answers):
        self.calls = []
        self.answers = {"account": {"private": True}, "followers": {"ids": [HIM], "complete": True},
                        "user": lambda name: {"him": HIM, "cat": CAT, "h1m": FAKE_OWNER}.get(name),
                        "owner": lambda url: {"u/him": HIM, "u/cat": CAT}.get(url), **answers}

    def do(self, op, **args):
        self.calls.append((op, args))
        got = self.answers.get(op)
        if isinstance(got, Exception):
            raise got
        return got(**args) if callable(got) else got

    def sent(self):
        return [c for c in self.calls if c[0] in (*social_cli.ANYONE, *social_cli.HIS_ONLY, *social_cli.OWN)]


def shell(platform="ig", owner_ids=HIM, **kw):
    fake = Fake(**kw.pop("answers", {}))
    return Shell(platform, fake, owner_ids=owner_ids, **kw), fake


class Allowed(unittest.TestCase):
    """正常的事都要過（硬擋不能誤擋）。"""

    def ok(self, what, answers=None, **args):
        her, fake = shell(answers=answers or {})
        got = her.act(what, **args)
        self.assertEqual((got["ok"], got["state"]), (True, "done"), got)
        self.assertEqual(len(fake.sent()), 1)
        return got, fake.sent()[0]

    def test_like_and_follow_a_stranger(self):
        got, _ = self.ok("like", url="u/cat", why="貓很可愛")
        self.assertEqual(got["did"], "我在IG按了讚（u/cat），因為貓很可愛")
        _, call = self.ok("follow", to="@cat")
        self.assertEqual(call, ("follow", {"user_id": CAT}))
        self.ok("unlike", url="u/cat")
        self.ok("save", url="u/cat")
        self.ok("unfollow", to="cat")

    def test_message_and_comment_to_him(self):
        _, call = self.ok("message", to="him", text="晚安")
        self.assertEqual(call, ("message", {"text": "晚安", "user_id": HIM}))
        self.ok("comment", url="u/him", text="這張好看")
        self.ok("see_story", url="u/him")

    def test_words_about_accounts_and_passwords_still_go(self):
        self.ok("message", to="him", text="我剛看到有人說帳號被限制、要輸入驗證碼，好可怕")

    def test_like_goes_when_others_follow_her(self):  # 有別人追蹤只影響她自己發的
        self.ok("like", {"followers": {"ids": [HIM, CAT], "complete": True}}, url="u/cat")
        self.ok("message", {"followers": {"ids": [HIM, CAT], "complete": True}}, to="him", text="嗨")

    def test_own_posts_when_only_he_follows(self):
        for what in social_cli.OWN:
            self.ok(what, text="今天的天空")

    def test_number_id_from_backend(self):  # 後端回整數也認得
        self.ok("message", {"user": lambda name: int(HIM)}, to="him", text="嗨")


class Blocked(unittest.TestCase):
    def no(self, what, *, state="blocked", say="", shell_args=None, **args):
        her, fake = shell(**(shell_args or {}))
        with mock.patch("guard_events.note") as note:
            got = her.act(what, **args)
        self.assertEqual((got["ok"], got["state"]), (False, state), got)
        self.assertIn(say, got["why"])
        self.assertEqual(fake.sent(), [])
        if state == "blocked":
            self.assertEqual(note.call_count, 1)
            self.assertNotIn(args.get("text") or "\0", str(note.call_args))
        return got

    def test_nothing_goes_when_not_standby(self):
        every = [("like", {"url": "u/cat"}), ("follow", {"to": "cat"}), ("message", {"to": "him", "text": "嗨"}),
                 ("comment", {"url": "u/him", "text": "嗨"}), ("see_story", {"url": "u/him"}), ("story", {"text": "嗨"})]
        for account in ({"private": False}, {}, None, {"private": "true"}, {"private": 1}, RuntimeError("x")):
            for what, args in every:
                with self.subTest(account=account, what=what):
                    self.no(what, shell_args={"answers": {"account": account}}, **args)

    def test_only_him_for_messages_and_comments(self):
        self.no("message", to="cat", text="嗨", say="不是他")
        self.no("comment", url="u/cat", text="嗨", say="不是他")
        self.no("see_story", url="u/cat", say="不是他")
        self.no("message", to="h1m", text="嗨", say="不是他")  # 名字很像、編號不同
        self.no("message", to="nobody", text="嗨", say="查不到")
        self.no("message", text="嗨", say="查不到")
        self.no("comment", to="him", text="嗨", say="查不到")  # 沒說哪一則

    def test_comment_goes_by_the_real_author(self):  # 填他的名字，貼文其實是別人的
        self.no("comment", to="him", url="u/cat", text="嗨", say="不是他")

    def test_his_number_unknown(self):
        for owner_ids in ("", "him", None, "0", "１１１", (), ("", "him")):
            with self.subTest(owner_ids=owner_ids):
                self.no("message", to="him", text="嗨", say="還沒認出他", shell_args={"owner_ids": owner_ids})
                self.no("story", text="嗨", shell_args={"owner_ids": owner_ids})

    def test_own_posts_when_someone_else_follows(self):
        for fans, say in (({"ids": [HIM, CAT], "complete": True}, "還有 1 個人"), ({"ids": [HIM], "complete": False}, "看不清楚"),
                          ({"ids": [HIM, "cat"], "complete": True}, "看不清楚"), (None, "看不清楚")):
            for what in social_cli.OWN:
                with self.subTest(fans=fans, what=what):
                    self.no(what, text="嗨", say=say, shell_args={"answers": {"followers": fans}})

    def test_other_writes_never_go(self):
        for what in ("delete", "accept_follower", "set_private", "share", "reply", "", "feed"):
            with self.subTest(what=what):
                self.no(what, url="u/him", say="沒有開放")

    def test_follow_someone_not_found(self):
        self.no("follow", to="nobody", state="failed", say="查不到")


class Phone:
    """假的 IG／脆：一頁三則、讀到底就沒有 cursor；讚和收藏照 Fake。"""

    def __init__(self, name, total=30, page=3):
        self.name, self.total, self.page, self.cursor, self.calls = name, total, page, "", []

    def do(self, op, **args):
        self.calls.append((op, args))
        if op == "account":
            return {"private": True}
        if op == "user":
            return CAT
        if op not in social_cli.READS:
            return None
        start, tag = int(args.get("cursor") or 0), {"feed": "f"}.get(op, op)
        last = min(start + self.page, self.total)
        self.cursor = str(last) if last < self.total else ""
        return [{"author": f"{tag}{i}", "text": f"{self.name} {tag} 第{i}則", "url": f"u/{self.name}/{tag}/{i}",
                 "images": [f"https://x.cdninstagram.com/{tag}{i}.jpg"] if i % 2 == 0 else []} for i in range(start, last)]


class Seen(set):
    def known(self, urls):
        return self & set(urls)

    def add(self, urls):
        self.update(urls)


class Scrolls(unittest.TestCase):
    def setUp(self):
        self.now, self.at, self.seen, self.kept = None, 1000.0, Seen(), []
        self.phones = {on: Phone(on) for on in ("ig", "threads")}
        patch = mock.patch("social_look.FETCH", lambda url: ("image/jpeg", url.encode()))
        patch.start()
        self.addCleanup(patch.stop)

    def hand(self):
        """每次都新建一個：位置只在存起來的那份裡（換一輪、重開都一樣）。"""
        shells = {on: Shell(on, phone, owner_ids=HIM) for on, phone in self.phones.items()}
        return social_cli.Scroll(shells, load=lambda: json.loads(json.dumps(self.now)), save=lambda now: setattr(self, "now", now), seen=self.seen,
                                 remember=lambda *row: self.kept.append(row), clock=lambda: self.at)

    def do(self, do, ok=True, **args):
        text, images, fine = self.hand().use({"do": do, **args})
        self.assertEqual(fine, ok, text)
        return text, images

    def reads(self, on="ig"):
        return [c for c in self.phones[on].calls if c[0] in social_cli.READS]

    def test_nothing_moves_until_she_asks(self):
        text, images = self.do("open", on="ig")
        self.assertEqual((text.count("@f"), len(images)), (10, 5))
        self.assertIn("下面還有", text)
        read = len(self.reads())
        self.do("look", n=1)
        self.do("note", n=1, words="好看")
        self.assertEqual(len(self.reads()), read)
        self.assertIn("11. @f10", self.do("more")[0])

    def test_no_limit_down_to_the_end(self):
        self.do("open", on="threads")
        for _ in range(2):
            text, _ = self.do("more")
        self.assertIn("30. @f29", text)
        self.assertIn("到底了", text)
        self.assertIn("沒有新的了", self.do("more")[0])

    def test_size_is_hers(self):
        self.assertEqual(self.do("open", on="ig", size=2)[0].count("@f"), 2)
        self.assertEqual(self.do("more")[0].count("@f"), 10)  # 講的是「這次」，沒說就回到大約 10 則
        self.assertEqual(self.do("more", size=12)[0].count("@f"), 12)

    def test_seen_ones_do_not_come_back(self):
        self.seen.add([f"u/ig/f/{i}" for i in range(4)])
        text, _ = self.do("open", on="ig")
        self.assertIn("1. @f4", text)
        self.assertIn("跳過 4 則", text)
        self.assertIn("u/ig/f/4", self.seen)

    def test_long_seen_stretch_answers_instead_of_waiting(self):
        self.seen.add([f"u/ig/f/{i}" for i in range(20)])
        self.assertIn("再往下可能還有", self.do("open", on="ig")[0])
        self.assertEqual(len(self.reads()), social_cli.TRIES)
        self.do("more")
        self.assertIn("@f20", self.do("more")[0])

    def test_side_trips_and_back(self):
        self.do("open", on="ig")
        self.assertIn("@f2 的頁面", self.do("person", n=3)[0])
        self.assertIn("的留言", self.do("comments", n=1)[0])
        self.assertIn("搜尋「貓」", self.do("search", words="貓")[0])
        for _ in range(3):
            text, _ = self.do("back")
        self.assertIn("IG首頁", text)
        self.assertIn("@f10", self.do("more")[0])

    def test_called_away_then_back(self):
        self.do("open", on="ig")
        self.do("open", on="threads")
        self.assertIn("脆首頁滑到一半", self.hand().place())
        self.assertIn("接著剛剛的地方", self.do("open", on="ig")[0])
        self.assertEqual(self.now["posts"]["21"]["author"], "f10")
        self.at += social_cli.KEEP_S + 1
        self.assertEqual(self.hand().place(), "")
        self.do("more", ok=False)

    def test_what_she_did_and_thought_is_kept(self):
        self.do("open", on="ig", why="有點無聊")
        self.do("more")  # 只是往下滑、沒寫想法：不記
        self.do("more", why="都是貓，心情好")
        self.do("like", n=1, why="很可愛")
        self.do("save", n=1)
        self.do("leave", why="看夠了")
        self.assertEqual([k for k, *_ in self.kept], ["open", "more", "like", "save", "leave"])
        lines = [line for _k, line, _u in self.kept]
        self.assertIn("有點無聊", lines[0])
        self.assertIn("因為很可愛", lines[2])
        self.assertIn("看了 IG 30 則，按了讚 1 次、收藏了 1 次", lines[4])
        self.do("more", ok=False)

    def test_blocked_or_wrong_step_is_said(self):
        self.do("open", on="ig")
        self.do("look", n=99, ok=False)
        self.do("post", ok=False)
        self.do("search", ok=False)
        self.phones["ig"].do = mock.Mock(side_effect=Stop("challenge", "要驗證"))
        self.assertIn("停著", self.do("like", n=1, ok=False)[0])
        self.assertEqual(self.kept[-1][0], "open")

    def test_failed_side_trip_stays_put(self):
        self.do("open", on="ig")
        with mock.patch.object(self.phones["ig"], "do", side_effect=RuntimeError("x")):
            self.do("person", n=1, ok=False)
        self.assertIn("IG首頁", self.hand().place())

    def test_missing_picture_is_said(self):
        with mock.patch("social_look.FETCH", lambda url: None):
            text, images = self.do("open", on="ig")
        self.assertEqual(images, [])
        self.assertIn("這裡沒帶出來", text)


class Stops(unittest.TestCase):
    def test_challenge_stops_everything_and_tells_once(self):
        for state in social_cli.STOP_STATES:
            told = mock.Mock()
            her, fake = shell(answers={"like": Stop(state, "要驗證")}, on_stop=told)
            self.assertEqual(her.act("like", url="u/cat")["state"], "stopped")
            before = len(fake.calls)
            self.assertEqual(her.act("like", url="u/cat")["state"], "stopped")
            self.assertEqual(her.read("feed")["state"], "stopped")
            self.assertEqual(len(fake.calls), before)  # 不重試
            told.assert_called_once_with(state, "要驗證")

    def test_stop_while_checking_or_reading(self):
        her, fake = shell(answers={"account": Stop("login")})
        self.assertEqual(her.act("like", url="u/cat")["state"], "stopped")
        self.assertEqual(fake.sent(), [])
        her, _ = shell(answers={"feed": Stop("checkpoint")})
        self.assertEqual(her.read("feed")["state"], "stopped")

    def test_same_states_as_social_feed(self):
        self.assertEqual(social_cli.STOP_STATES, social_feed.STOP_STATES)

    def test_lost_is_not_sent_again(self):
        for error in (Lost(), TimeoutError(), subprocess.TimeoutExpired("x", 1)):
            her, fake = shell(answers={"message": error})
            self.assertEqual(her.act("message", to="him", text="嗨")["state"], "unsure")
            self.assertEqual(len(fake.sent()), 1)

    def test_plain_failure_keeps_going(self):
        her, _ = shell(answers={"like": RuntimeError("x"), "feed": [POST]})
        self.assertEqual(her.act("like", url="u/cat")["state"], "failed")
        self.assertTrue(her.read("feed")["ok"])


class Reads(unittest.TestCase):
    def test_every_read_goes_even_when_public(self):
        for what in (w for w in social_cli.READS if w != "messages"):
            her, _ = shell(answers={"account": {"private": False}, what: lambda **kw: [POST]})
            got = her.read(what, query="貓")
            self.assertTrue(got["ok"])
            self.assertEqual(got["posts"][0]["keyword"], "貓" if what in ("search", "tag") else "")

    def test_same_fields_as_social_feed(self):
        her, _ = shell(answers={"feed": [POST, {}]})
        one = her.read("feed")["posts"][0]
        real = social_feed.posts_from_json({"code": "AbC123", "user": {"username": "cat"}, "taken_at": 1, "caption": "嗨"}, "ig")[0]
        self.assertEqual(set(one), set(real) | {"source", "keyword"})
        self.assertEqual((one["source"], one["has_image"], one["author"]), ("ig_login", True, "cat"))

    def test_messages_only_his(self):
        inbox = [{"id": "1", "users": [HIM]}, {"id": "2", "users": [CAT]}, {"id": "3", "users": [HIM, CAT]},
                 {"id": "4", "users": [HIM], "group": True}]
        her, fake = shell(answers={"inbox": inbox, "thread": lambda id: [{"text": f"來自{id}"}]})  # noqa: A002
        got = her.read("messages")
        self.assertEqual((got["talks"], got["others"]), ([{"thread": "1", "messages": [{"text": "來自1"}]}], 3))
        self.assertEqual([c for c in fake.calls if c[0] == "thread"], [("thread", {"id": "1"})])
        her, fake = shell(owner_ids="", answers={"inbox": inbox})
        self.assertEqual((her.read("messages")["talks"], len(fake.calls)), ([], 1))

    def test_unknown_read_and_error(self):
        her, fake = shell(answers={"feed": RuntimeError("x")})
        self.assertEqual(her.read("like")["state"], "unknown")
        self.assertEqual(fake.calls, [])
        self.assertEqual(her.read("feed")["state"], "error")


class Public(unittest.TestCase):
    def tool(self, stdout, code=0):
        run = mock.Mock(return_value=types.SimpleNamespace(stdout=stdout, returncode=code))
        return social_cli.ThreadsPublic("C:/tool", run=run), run

    def test_reads_and_brings_nothing_secret(self):
        tool, run = self.tool("雜訊\n" + json.dumps({"posts": [POST], "requests": 2, "cursor": "c"}))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "HTTPS_PROXY": "p", "THREADS_PROXY": "p"}):
            got = Shell("threads", tool).read("search", query="貓")
        self.assertEqual((got["posts"][0]["source"], tool.requests, tool.cursor), ("threads", 2, "c"))
        env = run.call_args.kwargs["env"]
        self.assertLessEqual(set(env), {*social_cli.KEEP_ENV, "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE", "SOCIAL_CLI_DIR"})
        self.assertEqual(run.call_args.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertNotIn("貓", str(run.call_args.args))

    def test_blocked_stops_and_errors_do_not(self):
        tool, run = self.tool('{"blocked": true, "requests": 1}')
        her = Shell("threads", tool)
        self.assertEqual((her.read("feed")["state"], her.read("feed")["state"], run.call_count), ("stopped", "stopped", 1))
        for out in ('{"error": "ThreadsNotFound"}', "", "壞掉"):
            self.assertEqual(Shell("threads", self.tool(out, 1)[0]).read("feed")["state"], "error")

    def test_cannot_act(self):
        tool, run = self.tool("{}")
        self.assertFalse(Shell("threads", tool, owner_ids=HIM).act("like", url="u")["ok"])
        run.assert_not_called()

    def test_flat(self):
        many = {"image": "https://a/0", "video": None, "items": [{"image": {"url": "https://a/1"}}, {"image": "https://a/2", "video": "v"}]}
        got = social_cli.flat([{"posts": [{"author": {"username": "cat"}, "text": "x", "published_at": "t", "link": "l", "media": many},
                                          {"author": None, "text": None, "media": None}]}, {"posts": None}])
        self.assertEqual((got[0]["images"], got[0]["has_video"], got[1]["images"]), (["https://a/1", "https://a/2"], True, []))


if __name__ == "__main__":
    unittest.main()

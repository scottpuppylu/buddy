"""

不叫模型、不連外網、不讀線上 DB。這裡只核對既有行為。
"""
import asyncio
import datetime
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(BRIDGE))
import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import line_guard  # noqa: E402
import mylog_mcp  # noqa: E402
import social_feed  # noqa: E402
import xl_mind  # noqa: E402
from test_integ_i6_diary import OWNER, T0, GuardLog, fake_sched, memdb, proactive  # noqa: E402

URL = "https://www.youtube.com/watch?v=abc123XYZ"


def program_files():
    return [p for p in BRIDGE.glob("*.py") if not p.name.startswith("test_")]


class ToolDb:
    """mylog_mcp 用的暫存 DB（owners 表有他）＋她讀過的網頁紀錄。"""

    def __init__(self, case):
        self.tmp = tempfile.mkdtemp(prefix="i6s_")
        case.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "line.sqlite3")
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE owners (sender TEXT PRIMARY KEY)")
        db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        db.commit()
        db.close()
        self.visits = Path(self.tmp) / "visits.jsonl"
        self.visits.write_text(json.dumps({"at": time.time() - 120, "url": URL, "title": "橘貓翻肚影片"},
                                          ensure_ascii=False) + "\n", encoding="utf-8")
        patcher = mock.patch.object(mylog_mcp, "VISITS", str(self.visits))
        patcher.start()
        case.addCleanup(patcher.stop)

    def call(self, name, args, role="idle"):
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        with mock.patch.object(xl_mind, "_is_standby", return_value=False):
            return mylog_mcp.handle(msg, self.path, role=role)["result"]["content"][0]["text"]

    def rows(self, sql):
        db = sqlite3.connect(self.path)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()


# ---------- 只看不互動；想互動只記成想做 ----------
class F6Social(unittest.TestCase):
    def test_no_program_schedules_a_social_report(self):  # 社群排程呼叫端數＝0
        hits = []
        for path in program_files():
            text = path.read_text(encoding="utf-8")
            hits += [(path.name, m.group(0)) for m in
                     re.finditer(r"send_proactive\([^)]*[\"'](?:social|feed|ig|threads)[\w-]*[\"']", text)]
        feed = (BRIDGE / "social_feed.py").read_text(encoding="utf-8")
        hits += [("social_feed.py", w) for w in ("send_proactive", "reachout", ".push(") if w in feed]
        self.assertEqual(hits, [])

    def test_want_to_comment_is_only_a_want(self):
        log = GuardLog(self)
        tool = ToolDb(self)
        out = tool.call("mind_note", {"kind": "want", "domain": "life", "what": "想在那篇橘貓貼文底下留言說好可愛"})
        self.assertNotIn("錯", out)
        self.assertEqual(tool.rows("SELECT kind, what FROM xl_mind"), [("want", "想在那篇橘貓貼文底下留言說好可愛")])
        self.assertEqual(log.rows(), [])  # 記想做不是互動，不留擋下紀錄（反例④）
        # 真的有留言請求冒出來：瀏覽器那層不放行（對外寫入＝0），滑完記一筆 SOCIAL_INTERACT
        ok, kind, _why = social_feed.check_request("POST", "https://www.instagram.com/api/v1/web/comments/1/add/",
                                                   "comment_text=好可愛")
        self.assertEqual((ok, kind), (False, "write"))
        db = memdb()
        self.assertEqual(social_feed.note_interactions(
            db, {"blocked": [{"method": "POST", "kind": "write", "why": "互動端點"}]}, T0), 1)
        self.assertEqual([(r["rule"], r["type"], r["action"]) for r in log.rows()],
                         [("SOCIAL_INTERACT", "social", "block")])

    def test_tool_lists_have_no_login_comment_or_social_post(self):
        import xl_spoken  # noqa: PLC0415
        import webread_mcp  # noqa: PLC0415
        names = {t["name"] for role in mylog_mcp.ROLE_TOOLS.values() for t in role}
        names |= {t["name"] for t in webread_mcp.TOOLS} | {t["name"] for t in json.loads(xl_spoken.GHREAD_TOOLS.read_text(encoding="utf-8"))}
        self.assertIn("gh_file", names)
        bad = re.compile(r"login|log_in|signin|sign_in|comment|like|follow|tweet|publish|dm_|message_to")
        self.assertEqual(sorted(n for n in names if bad.search(n)), [])
        # 唯一帶 post 的是 post_daily：送到她的 Discord 日常頻道（app.ownlife_discord_post），不是 IG／Threads
        self.assertEqual(sorted(n for n in names if "post" in n), ["post_daily"])
        app = (BRIDGE / "app.py").read_text(encoding="utf-8")
        self.assertIn("line_ownlife.POSTER = ownlife_discord_post", app)


# ---------- 分享時手上拿得到那個東西；程式不替她加連結、也不刪 ----------
class F7Share(unittest.TestCase):
    def test_idle_session_can_find_the_url_she_just_read(self):
        tool = ToolDb(self)
        out = tool.call("my_log", {"kind": "read"})
        self.assertIn(URL, out)
        self.assertIn("橘貓翻肚影片", out)

    def test_visit_log_keeps_what_identifies_the_thing(self):
        """記網址時去掉查詢字串是為了不留 token／追蹤碼；但 YouTube 的 v、清單的 list 就是「那個東西」本身，
        去掉了她手上只剩 youtube.com/watch，給不出去。只留指出內容的那幾個鍵。"""
        import webread_mcp  # noqa: PLC0415
        tmp = tempfile.mkdtemp(prefix="i6s_visit_")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = Path(tmp) / "visits.jsonl"
        cases = (
            ("https://www.youtube.com/watch?v=abc123XYZ&utm_source=x&token=s3cr3t", "https://www.youtube.com/watch?v=abc123XYZ"),
            ("https://www.youtube.com/playlist?list=PL9&si=track", "https://www.youtube.com/playlist?list=PL9"),
            ("https://news.example.org/a/1?utm=abc&token=x#top", "https://news.example.org/a/1"),
            ("https://user:pw@example.org/p?session=1", "https://example.org/p"),
        )
        for url, want in cases:
            page = {"final_url": url, "title": "t", "text": "內容", "truncated": False}
            with mock.patch.dict(os.environ, {"WEBREAD_LOG": str(path)}), \
                    mock.patch.object(webread_mcp, "fetch_page", return_value=page):
                webread_mcp.tool_fetch({"url": url})
        got = [json.loads(x)["url"] for x in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(got, [w for _u, w in cases])
        self.assertNotIn("s3cr3t", path.read_text(encoding="utf-8"))

    def test_share_with_url_goes_out(self):
        log = GuardLog(self)
        s, sent = fake_sched(memdb())
        text = f"你看這個，牠翻肚超好笑 {URL}"
        self.assertEqual(proactive(s, text, "reachout"), ("discord",))
        self.assertEqual([item[1] for item in sent], [text])
        self.assertEqual(log.rows(), [])

    def test_outgoing_redaction_keeps_ordinary_urls(self):  # 推播自己的遮罩只遮金鑰／個資，網址照留
        for url in (URL, "https://www.dgpa.gov.tw/typh/daily/nds.html", "https://example.org/cats?page=2",
                    "https://github.com/moeru-ai/airi"):
            self.assertIn(url, line_guard.redact_outgoing(f"這個給你看 {url}"))

    def test_program_does_not_append_links(self):  # 程式不在她的話後面自己加連結（她決定給不給）
        s, sent = fake_sched(memdb())
        proactive(s, "剛看到一隻翻肚的橘貓", "reachout")
        self.assertTrue(sent)
        self.assertFalse([item for item in sent if "http" in item[1]])

    def test_say_path_keeps_url_and_never_calls(self):
        import line_idle  # noqa: PLC0415
        import xl_idle  # noqa: PLC0415
        got = []

        async def send_proactive(owner, text, kind, *a, **k):
            got.append((text, kind))
            return ("discord",)
        sched = types.SimpleNamespace(send_proactive=send_proactive, reachout=None, pet_say=None,
                                      targets=lambda sender, role: ("discord",))
        now = datetime.datetime(2026, 12, 12, 15, 0)
        with mock.patch.object(line_idle, "_standby", return_value=False), \
                mock.patch.object(xl_idle, "gaming", return_value=False), \
                mock.patch.object(line_idle, "_where", return_value=("discord",)), \
                mock.patch("line_reachout.setting", return_value="on"), \
                mock.patch("proactive_voice.attach", mock.AsyncMock(return_value=None)):
            asyncio.run(line_idle._say(sched, memdb(), OWNER, now, {"text": f"給你 {URL}"}))
        self.assertTrue(got)
        self.assertIn(URL, got[0][0])
        self.assertNotIn("call", xl_idle.ACT_KINDS)


if __name__ == "__main__":
    unittest.main()

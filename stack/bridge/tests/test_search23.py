"""她查資料變準。主要來源沒回應換備援、結果帶日期、同一篇合成一筆、讀過的和讀不到的下次看得到、金鑰不外漏。
不連網、不叫模型：來源、網頁、紀錄都是假的。"""
import asyncio
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import claude_search as C
import line_spend
import line_usage
import page_notes as N
import web_results as R
import webread_mcp as W

KEY = "sk-ant-" + "api03-" + "F" * 40
NOW = datetime(2026, 12, 29, 9, 0).timestamp()


def reply(rows, *, said=(), query="q", error=""):
    """照官方文件的格式做一則假回覆。"""
    found = {"type": "web_search_tool_result_error", "error_code": error} if error else [
        {"type": "web_search_result", "url": u, "title": t, "encrypted_content": "x", "page_age": age} for u, t, age in rows]
    return {"content": [{"type": "server_tool_use", "name": "web_search", "input": {"query": query}},
                        {"type": "web_search_tool_result", "content": found},
                        *({"type": "text", "text": "代送的模型自己寫的話", "citations": [
                            {"type": "web_search_result_location", "url": u, "title": "", "cited_text": c}]} for u, c in said)],
            "usage": {"input_tokens": 14000, "output_tokens": 900,
                      "server_tool_use": {"web_search_requests": 0 if error else 1}}}


class Parse(unittest.TestCase):
    def test_rows_dates_quotes(self):
        got = C.parse(reply([("https://a.tw/1", "甲", "10 days ago"), ("https://b.tw/2", "乙", "April 30, 2025"), ("https://c.tw/3", "丙", None)],
                            said=[("https://a.tw/1", "原文一句"), ("https://nowhere.tw", "沒這頁")]), now=NOW)
        self.assertEqual([r["date"] for r in got["rows"]], ["2026-12-19", "2025-04-30", ""])
        self.assertEqual(got["rows"][0]["quotes"], ["原文一句"])
        self.assertEqual((got["searches"], got["error"]), (1, ""))
        self.assertNotIn("代送的模型", json.dumps(got, ensure_ascii=False))  # 只給網頁原文，不給代送的模型寫的話

    def test_error_and_empty(self):
        self.assertEqual(C.parse(reply([], error="unavailable"))["error"], "unavailable")
        self.assertEqual(C.parse(reply([]))["rows"], [])
        self.assertEqual(C.parse({})["rows"], [])

    def test_query_goes_out_unchanged(self):
        body = C.payload('Ross 1977 "false consensus"', "最早是誰")
        self.assertIn('<query>Ross 1977 "false consensus"</query>', body["messages"][0]["content"])
        self.assertEqual(body["tools"][0]["max_uses"], 1)


class Tidy(unittest.TestCase):
    def test_same_article_becomes_one_row_and_keeps_every_address(self):
        rows = R.merge([{"title": "核二重啟邁出關鍵一步 再運轉計畫今送審 - 經濟日報", "url": "https://money.udn.com/a/1?utm_source=x", "date": "2026-12-18"},
                        {"title": "核二重啟邁出關鍵一步 再運轉計畫今送審 | 聯合新聞網", "url": "https://udn.com/b/2", "date": "2026-12-18"},
                        {"title": "別的事情", "url": "https://udn.com/c", "date": ""}])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["also"], ["https://udn.com/b/2"])

    def test_same_paper_by_doi(self):
        rows = R.merge([{"title": "A", "url": "https://doi.org/10.1037/0022-3514.52.1.211"},
                        {"title": "B", "url": "https://psycnet.apa.org/doi/10.1037/0022-3514.52.1.211"}])
        self.assertEqual(len(rows), 1)

    def test_alike_but_different_pages_stay(self):
        """很像但不是同一篇：同標題不同天、很短的標題、同站不同頁、不同影片。"""
        for a, b in ((("今日油價調整一覽表最新公告", "https://a.tw/1", "2026-12-20"), ("今日油價調整一覽表最新公告", "https://a.tw/2", "2026-12-27")),
                     (("首頁", "https://a.tw/", ""), ("首頁", "https://b.tw/", "")),
                     (("甲", "https://a.tw/x?id=1", ""), ("乙", "https://a.tw/x?id=2", "")),
                     (("影片", "https://www.youtube.com/watch?v=aaaaaaaaaaa", ""), ("影片", "https://www.youtube.com/watch?v=bbbbbbbbbbb", ""))):
            rows = R.merge([dict(zip(("title", "url", "date"), x)) for x in (a, b)])
            self.assertEqual(len(rows), 2, a)

    def test_date_written_in_the_address(self):
        for url, day in (("https://www.cna.com.tw/news/afe/202612180231.aspx", "2026-12-18"), ("https://x.tw/2026/07/06/a/", "2026-07-06"),
                         ("https://news.ltn.com.tw/news/life/breakingnews/5227676", ""), ("https://x.tw/p/20269999", ""), ("https://x.tw/2031/01/02/", "")):
            self.assertEqual(R.date_in(url, NOW), day, url)

    def test_kind_comes_from_the_domain_only(self):
        for url, kind in (("https://www.cdc.gov.tw/x", "官方"), ("https://udn.com/x", "媒體"), ("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", "論文"),
                          ("https://www.ptt.cc/bbs/x", "論壇"), ("https://zh.wikipedia.org/wiki/x", "百科"), ("https://notudn.com/x", ""), ("https://someblog.tw/gov.tw", "")):
            self.assertEqual(R.kind_of(url), kind, url)

    def test_nothing_is_dropped(self):
        rows = [{"title": f"第 {i} 個很不一樣的標題喔", "url": f"https://a{i}.tw/", "date": ""} for i in range(12)]
        text = R.show(rows, limit=8)
        self.assertEqual(text.count("｜https://a"), 8)
        self.assertIn("還有 4 筆", text)


class Box(unittest.TestCase):
    """她的工具（另一個行程）放信箱、握有金鑰的 bridge 代送。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "line.sqlite3")
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.db.execute(line_usage.DDL if hasattr(line_usage, "DDL") else
                        "CREATE TABLE usage (ts INTEGER, model TEXT, prompt INTEGER, cached INTEGER, completion INTEGER, purpose TEXT, "
                        "cached_known INTEGER, cache_write INTEGER, task TEXT, steps TEXT)")
        self.sent, self.other = [], []

    def host(self, answer, other=None):
        test = self

        class Direct:
            def has(self, name):
                return True

            async def native(self, body, timeout):
                test.sent.append(body)
                if isinstance(answer, Exception):
                    raise answer
                return answer

            async def deepseek_search(self, body, timeout):
                test.other.append(body)
                if isinstance(other, Exception):
                    raise other
                return other

        class Context:
            db = test.db

            def record_usage(self, model, usage, now=None, purpose="", task=""):
                with test.db:
                    line_usage.insert_usage(test.db, (int(time.time()), model, usage.get("prompt_tokens", 0), 0,
                                                      usage.get("completion_tokens", 0), purpose, 0, 0, task, ""))

        return type("Host", (), {"quick_client": Direct(), "context": Context()})()

    def ask(self, answer, q="關鍵字", other=None, **how):
        """真的走一次信箱：一邊問、一邊代送。how 不給就只用 Claude、沒有備援；other＝DeepSeek 搜尋的回覆。"""
        how = {"primary": "claude", "backup": False, "uses": 1, **how}
        got = []
        C.init(self.db)
        worker = threading.Thread(target=lambda: got.append(C.ask(self.path, q, **how)))
        worker.start()
        host = self.host(answer, other)

        async def serve():
            for _ in range(200):
                await C.serve_once(self.db, host)
                if not worker.is_alive():
                    return
                await asyncio.sleep(0.02)
        asyncio.run(serve())
        worker.join(5)
        return got[0]

    def test_round_trip_is_booked_and_leaves_nothing_behind(self):
        got = self.ask(reply([("https://a.tw/1", "甲", "2 days ago")]))
        self.assertEqual(got["rows"][0]["url"], "https://a.tw/1")
        spent = line_spend.month_spend(self.db, include_eval=False)["accounts"]["claude"]
        self.assertAlmostEqual(spent["usd"], 0.01 + 14000 * .1 / 1e6 + 900 * .5 / 1e6, places=5)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_search_ask").fetchone()[0], 0)

    def test_over_the_month_cap_nothing_is_paid(self):
        self.db.execute("INSERT INTO meta VALUES ('spend_cap_claude', '0.01')")
        with self.db:
            line_usage.insert_usage(self.db, (int(time.time()), "claude-haiku-5-5", 1_000_000, 0, 0, "chat", 0, 0, "", ""))
        self.assertEqual(self.ask(reply([("https://a.tw/1", "甲", "")]))["error"], "cap")
        self.assertEqual(self.sent, [])

    def test_key_never_shows_up(self):
        with self.assertLogs("claude_search", "WARNING") as logs:
            got = self.ask(RuntimeError(f"401 bad header x-api-key: {KEY}"))
        self.assertTrue(got["error"])
        self.assertNotIn("sk-ant", json.dumps(got) + "".join(logs.output) + json.dumps(self.sent))

    def test_failed_search_is_not_billed_as_a_search(self):
        self.ask(reply([], error="unavailable"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM usage WHERE model=?", (line_spend.SEARCH_UNITS["claude"],)).fetchone()[0], 0)

    DS = {"type": "text", "results": [
        {"title": "核二再運轉", "url": "https://udn.com/1", "snippet": "短", "summary": "長" * 900, "date": "2026-12-19T08:00:00+08:00", "authority": 3},
        {"title": "沒日期", "url": "https://b.tw/2", "snippet": "短句", "summary": "", "date": None, "authority": -1}]}

    def test_the_other_one_steps_in(self):
        """Claude 出錯：換 DeepSeek 搜尋，結果是同一個樣子，帳記在 DeepSeek，她知道是備援。"""
        got = self.ask(RuntimeError("down"), other=self.DS, backup=True)
        self.assertEqual([(r["url"], r["date"]) for r in got["rows"]], [("https://udn.com/1", "2026-12-19"), ("https://b.tw/2", "")])
        self.assertEqual((got["error"], got["why"]), ("", "unavailable"))
        self.assertLessEqual(len(got["rows"][0]["quotes"][0]), 401)
        self.assertEqual(got["rows"][1]["quotes"], ["短句"])
        self.assertEqual(self.other[0]["query"], "關鍵字")
        spent = line_spend.month_spend(self.db, include_eval=False)["accounts"]
        self.assertAlmostEqual(spent["deepseek"]["usd"], 0.00075, places=6)
        self.assertEqual(spent["claude"]["usd"], 0)

    def test_picked_as_main_and_claude_as_backup(self):
        got = self.ask(reply([("https://a.tw/1", "甲", "")]), other=self.DS, primary="deepseek", backup=True)
        self.assertEqual((got["why"], got["rows"][0]["url"], self.sent), ("", "https://udn.com/1", []))
        got = self.ask(reply([("https://a.tw/1", "甲", "")]), other=RuntimeError("x"), primary="deepseek", backup=True)
        self.assertEqual((got["why"], got["rows"][0]["url"]), ("unavailable", "https://a.tw/1"))

    def test_backup_off_or_both_down(self):
        self.assertEqual(self.ask(RuntimeError("down"), other=self.DS)["error"], "unavailable")
        self.assertEqual(self.other, [])
        self.assertEqual(self.ask(RuntimeError("down"), other=RuntimeError("x"), backup=True)["error"], "unavailable")

    def test_found_nothing_does_not_switch(self):
        """真的搜了、沒結果：不是壞掉，不換家（換個關鍵字由她決定）。"""
        self.assertEqual(self.ask(reply([]), other=self.DS, backup=True)["rows"], [])
        self.assertEqual(self.other, [])

    def test_how_many_searches_is_a_ceiling(self):
        self.ask(reply([("https://a.tw/1", "甲", "")]), uses=3)
        self.assertEqual(self.sent[0]["tools"][0]["max_uses"], 3)
        self.assertNotIn("tool_choice", self.sent[0])  # 搜幾次由模型看結果決定，不硬湊

    def test_paused_turn_is_continued(self):
        """官方文件：長的搜尋可能先回 pause_turn，要把回覆送回去接著跑，不能當成搜完。"""
        first = {**reply([("https://a.tw/1", "甲", "")]), "stop_reason": "pause_turn"}
        answers = [first, reply([("https://b.tw/2", "乙", "")])]
        host = self.host(None)
        host.quick_client.native = mock.AsyncMock(side_effect=answers)
        got = asyncio.run(C.search(host, "x", uses=3))
        self.assertEqual([r["url"] for r in got["rows"]], ["https://a.tw/1", "https://b.tw/2"])
        self.assertEqual(self.db.execute("SELECT SUM(prompt) FROM usage WHERE model=?", (line_spend.SEARCH_UNITS["claude"],)).fetchone()[0], 2000)

    def test_a_slow_search_does_not_make_the_next_one_give_up(self):
        """聊天和深查同時在搜：前一個還沒回來，後一個也要馬上有人接，不能等到以為 bridge 沒開。"""
        got = {}
        host = self.host(None)

        async def native(body, timeout):
            slow = "慢" in body["messages"][0]["content"]
            await asyncio.sleep(1.2 if slow else 0)
            return reply([("https://a.tw/" + ("slow" if slow else "quick"), "甲", "")])
        host.quick_client.native = native
        C.init(self.db)
        one = lambda q: threading.Thread(target=lambda: got.update({q: C.ask(self.path, q, backup=False)}))

        async def serve():
            running = asyncio.create_task(C.loop(self.db, host))
            await asyncio.sleep(0.1)
            jobs = [one("慢"), one("快")]
            jobs[0].start()
            await asyncio.sleep(0.5)
            jobs[1].start()
            while any(job.is_alive() for job in jobs):
                await asyncio.sleep(0.02)
            running.cancel()
        with mock.patch.object(C, "UNCLAIMED", 0.5), mock.patch.object(C, "EVERY", 0.05):
            asyncio.run(serve())
        self.assertEqual({q: r["error"] for q, r in got.items()}, {"慢": "", "快": ""})

    def test_nobody_answers(self):
        with mock.patch.object(C, "UNCLAIMED", 0.2):
            C.init(self.db)
            self.assertEqual(C.ask(self.path, "x")["error"], "closed")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_search_ask").fetchone()[0], 0)
        self.assertEqual(C.ask(str(Path(self.temp.name) / "none.sqlite3"), "x")["error"], "closed")


class Sources(unittest.TestCase):
    """search 工具照設定請 bridge 搜；用了哪一家、是不是備援，寫在第一行讓她知道。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        env = mock.patch.dict(os.environ, {"WEBREAD_DB": "x.sqlite3", "WEBREAD_PRIMARY": "claude", "WEBREAD_BACKUP": "on", "WEBREAD_SEARCH_USES": "3",
                                           "WEBREAD_LOG": str(Path(self.temp.name) / "visits.jsonl"), "GUARD_EVENTS_LOG": "off"})
        env.start()
        self.addCleanup(env.stop)

    def run_search(self, got, **args):
        with mock.patch.object(W.claude_search, "ask", return_value=got) as self.asked:
            return W.tool_search({"q": "台積電", **args})["content"][0]["text"]

    ROW = {"title": "台積電法說會重點", "url": "https://udn.com/a", "date": "2026-12-20", "quotes": ["原文"]}

    def test_main_source(self):
        text = self.run_search({"rows": [self.ROW], "error": "", "why": ""})
        self.assertTrue(text.startswith("[1] 台積電法說會重點｜https://udn.com/a｜2026-12-20｜媒體"))
        self.assertIn("原文", text)
        self.assertEqual(self.asked.call_args.kwargs, {"primary": "claude", "backup": True, "uses": 3})

    def test_what_she_uses_when_nothing_is_changed(self):
        """預設用 Claude 官方搜尋，DeepSeek 當備援。"""
        import ob_options
        self.assertEqual([ob_options.SETTINGS[k][2] for k in ("search_primary", "search_backup", "search_uses")], ["claude", "on", "1"])
        for name in ("WEBREAD_PRIMARY", "WEBREAD_BACKUP", "WEBREAD_SEARCH_USES"):
            os.environ.pop(name)
        self.run_search({"rows": [self.ROW], "error": "", "why": ""})
        self.assertEqual(self.asked.call_args.kwargs, {"primary": "claude", "backup": True, "uses": 1})

    def test_backup_is_said(self):
        for why in ("cap", "nokey", "unavailable"):
            text = self.run_search({"rows": [self.ROW], "error": "", "why": why})
            self.assertIn("https://udn.com/a", text)
            self.assertIn("備援", text.splitlines()[0])

    def test_nothing_found_is_not_the_same_as_broken(self):
        self.assertIn("沒有找到結果", self.run_search({"rows": [], "error": "", "why": ""}))
        for error in ("closed", "timeout", "unavailable", "cap"):
            broken = self.run_search({"rows": [], "error": error, "why": ""})
            self.assertIn("搜尋失敗", broken)
            self.assertNotIn("沒有找到", broken)

    def test_no_box_is_said_plainly(self):
        with mock.patch.dict(os.environ, {"WEBREAD_DB": ""}):
            self.assertIn("搜尋失敗", W.tool_search({"q": "台積電"})["content"][0]["text"])


class NoVirtualMachine(unittest.TestCase):
    """搜尋不再靠虛擬機。程式、看門狗、管理腳本都不叫它、不等它、不檢查它。"""
    ROOT = Path(W.__file__).resolve().parents[2]
    GONE = re.compile(r"18888|searxng|search_service|WSL_UTF8|sleep infinity|docker compose", re.I)

    def test_nothing_calls_it(self):
        files = [*(self.ROOT / "stack" / "bridge").glob("*.py"), *(self.ROOT / "stack" / "bridge").glob("*.ps1"), *(self.ROOT / "stack" / "evals").glob("*.py"),
                 *(self.ROOT / n for n in ("LineWatchdog.ps1", "Manage.ps1", "Line.ps1"))]
        self.assertGreater(len(files), 100)
        left = {f.name: sorted(set(self.GONE.findall(f.read_text(encoding="utf-8-sig", errors="replace")))) for f in files}
        self.assertEqual({k: v for k, v in left.items() if v}, {})

    def test_scripts_never_start_wsl(self):
        """虛擬機刪掉之後照樣要能開機、看門狗照跑：腳本裡一個 wsl 都沒有；程式裡只剩「她不能開的 shell」名單那一處。"""
        for name in ("LineWatchdog.ps1", "Manage.ps1", "Line.ps1", "Startup.vbs", "stack/bridge/xl_host_health.ps1"):
            text = (self.ROOT / name).read_text(encoding="utf-8-sig", errors="replace")
            self.assertNotRegex(text, r"(?i)\bwsl|docker|/opt/", name)
        starts = {f.name: n for f in (self.ROOT / "stack" / "bridge").glob("*.py")
                  if (n := len(re.findall(r"(?i)wsl(?:\.exe|\$|\.localhost)|[\"']wsl[\"']", f.read_text(encoding="utf-8"))))}
        self.assertLessEqual(set(starts), {"dsh_service.py", "web_boost.py"}, starts)
        self.assertEqual(len(re.findall(r"wsl\.exe", (self.ROOT / "stack/bridge/dsh_service.py").read_text(encoding="utf-8"))), 1)

    def test_files_are_gone(self):
        for name in ("stack/bridge/search_service.py", "stack/searxng.yml", "stack/compose.yaml", "stack/setup.sh"):
            self.assertFalse((self.ROOT / name).exists(), name)

    def test_old_places_still_find_the_web(self):
        """web_boost 的搜尋（每週評測用）走同一條路；股價、天氣、頭條本來就各查各的官方來源，不經過搜尋。"""
        import web_boost

        async def finder(q):
            return [{"title": "甲", "url": "https://a.tw/1", "date": "2026-12-20", "quotes": ["原文"]}]
        booster = web_boost.WebBoost(None, finder=finder)
        rows = asyncio.run(booster.search("台積電"))
        self.assertEqual((rows[0]["url"], rows[0]["content"], rows[0]["publishedDate"]), ("https://a.tw/1", "原文", "2026-12-20"))
        self.assertEqual(asyncio.run(web_boost.WebBoost(None).search("x")), [])

    def test_stocks_weather_headlines_never_search(self):
        import line_schedule
        import web_boost

        class Http:
            """各查各的官方來源；網址都記下來。"""
            def __init__(self):
                self.urls = []

            async def get(self, url, **kw):
                self.urls.append(str(url))
                return mock.Mock(status_code=200, text="<rss><channel><item><title>頭條一 - 中央社</title></item></channel></rss>",
                                 content="<rss><channel><item><title>頭條一 - 中央社</title></item></channel></rss>".encode(), json=dict,
                                 raise_for_status=lambda: None)
        http, finder = Http(), mock.AsyncMock(side_effect=AssertionError("不該搜尋"))
        booster = web_boost.WebBoost(http, finder=finder)
        self.assertIn("頭條一", str(asyncio.run(line_schedule.headlines(booster))))
        for job in (booster.quote("2330.TW"), booster.weather_facts("台北天氣", datetime(2026, 12, 29, tzinfo=web_boost.TAIPEI))):
            try:
                asyncio.run(job)
            except Exception:  # noqa: BLE001 - 假回覆是空的，只看它去問了哪裡
                pass
        self.assertTrue(any("finance" in u for u in http.urls) and any("open-meteo" in u for u in http.urls), http.urls)
        finder.assert_not_called()


class Remember(unittest.TestCase):
    """讀過的頁、讀不到的頁：下一段對話（另一個行程）看得到那一行事實。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.log, self.path = str(Path(self.temp.name) / "visits.jsonl"), str(Path(self.temp.name) / "line.sqlite3")
        self.read = datetime(2026, 12, 23, 14, 34).timestamp()
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE xl_mind (id INTEGER PRIMARY KEY, owner TEXT, at REAL, kind TEXT, domain TEXT, what TEXT, why TEXT, refs TEXT, "
                   "state TEXT, supersedes INTEGER, src TEXT, due_at REAL, day TEXT)")
        for at, src, what, why in ((self.read + 60, "mind_note", "假共識", "研究三、四讀完了，表格在第 290 頁"),
                                   (self.read + 90, "extract", "別的", "不是她寫的"), (self.read + 9000, "mind_note", "晚很多", "跟這頁無關")):
            db.execute("INSERT INTO xl_mind (at, src, what, why, refs) VALUES (?,?,?,?,'[]')", (at, src, what, why))
        db.commit()
        db.close()
        self.visit("https://web.mit.edu/ross.pdf", 67686, 20000)

    def visit(self, url, chars, shown, at=None):
        with open(self.log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": at or self.read, "url": url, "title": "ross", "chars": chars, "shown": shown, "cut": False}) + "\n")

    def test_read_before(self):
        fact = N.Notes(self.log, self.path, now=NOW).fact("https://web.mit.edu/ross.pdf")
        self.assertIn("12/23", fact)
        self.assertIn("研究三、四讀完了", fact)
        self.assertNotIn("不是她寫的", fact)
        self.assertNotIn("跟這頁無關", fact)

    def test_odd_line_break_in_a_title(self):
        """網頁標題帶 U+2028：那一筆照樣是一行，讀得到（評測跑到一半就是這樣斷的）。"""
        with open(self.log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": self.read, "url": "https://odd.example/a", "title": "上\u2028下\x85", "chars": 9, "shown": 9, "cut": False},
                                ensure_ascii=False) + "\n")
        self.assertIn("12/23", N.Notes(self.log, self.path, now=NOW).fact("https://odd.example/a"))

    def test_failed_before_and_fixed_later(self):
        url = "https://www.sciencedirect.com/science/article/pii/1?via=x"
        N.missed(self.log, url, "HTTP 403", now=self.read)
        self.assertIn("讀不到", N.Notes(self.log, self.path, now=NOW).fact(url))
        self.visit("https://www.sciencedirect.com/science/article/pii/1", 900, 900, at=self.read + 99)
        self.assertNotIn("讀不到", N.Notes(self.log, self.path, now=NOW).fact(url))

    def test_never_seen_or_only_alike(self):
        notes = N.Notes(self.log, self.path, now=NOW)
        for url in ("https://web.mit.edu/ross2.pdf", "https://web.mit.edu/", "https://evil.tw/?u=https://web.mit.edu/ross.pdf"):
            self.assertEqual(notes.fact(url), "")

    def test_secrets_in_the_address_are_not_kept(self):
        N.missed(self.log, "https://user:pw@a.tw/x?token=abcdef&v=1", "HTTP 403")
        text = N.misses_file(self.log).read_text(encoding="utf-8")
        self.assertNotIn("abcdef", text)
        self.assertNotIn("pw", text)

    def test_shown_in_search_and_when_reading(self):
        env = {"WEBREAD_LOG": self.log, "WEBREAD_DB": self.path, "WEBREAD_PRIMARY": "claude", "GUARD_EVENTS_LOG": "off"}
        got = {"why": "", **{"rows": [{"title": "Ross 1977", "url": "https://web.mit.edu/ross.pdf", "date": "", "quotes": []}], "error": ""}}
        with mock.patch.dict(os.environ, env), mock.patch.object(W.claude_search, "ask", return_value=got):
            self.assertIn("研究三、四讀完了", W.tool_search({"q": "x"})["content"][0]["text"])
        with mock.patch.dict(os.environ, env), mock.patch.object(
                W, "fetch_page", return_value={"final_url": "https://web.mit.edu/ross.pdf", "title": "", "text": "字" * 30000, "truncated": False}):
            first = W.tool_fetch({"url": "https://web.mit.edu/ross.pdf"})["content"][0]["text"]
        self.assertIn("研究三、四讀完了", first[:600])

    def test_a_failed_read_is_there_next_time(self):
        env = {"WEBREAD_LOG": self.log, "WEBREAD_DB": self.path, "GUARD_EVENTS_LOG": "off"}
        with mock.patch.dict(os.environ, env), mock.patch.object(W, "fetch_page", side_effect=W.FetchError("網站回應 HTTP 403")), \
                mock.patch.object(W.open_copy, "find", return_value=""):
            self.assertTrue(W.tool_fetch({"url": "https://closed.tw/p"})["isError"])
        self.assertIn("讀不到", N.Notes(self.log, self.path).fact("https://closed.tw/p"))


class Unreadable(unittest.TestCase):
    def env(self):
        return mock.patch.dict(os.environ, {"WEBREAD_LOG": "", "WEBREAD_DB": "", "GUARD_EVENTS_LOG": "off"})

    def test_open_copy_is_offered(self):
        with self.env(), mock.patch.object(W, "fetch_page", side_effect=W.FetchError("網站回應 HTTP 403")), \
                mock.patch.object(W.open_copy, "find", return_value="同一篇的公開版本：https://pmc.ncbi.nlm.nih.gov/articles/PMC1/"):
            text = W.tool_fetch({"url": "https://doi.org/10.1234/x"})["content"][0]["text"]
        self.assertIn("HTTP 403", text)
        self.assertIn("PMC1", text)

    def test_empty_shell_is_not_called_read(self):
        """Loading...、整頁只有「Skip to main content」：以前當成讀到了。短但真的是內文的照給。"""
        for body, ok in (("Loading...", False), ("", False), ("Skip to main content", False),
                         ("停班停課：台北市明天正常上班上課。", True), ("404", True), ("200 元", True)):
            page = {"final_url": "https://psycnet.apa.org/doi/1", "title": "", "text": body, "truncated": False}
            with self.env(), mock.patch.object(W, "fetch_page", return_value=page), mock.patch.object(W.open_copy, "find", return_value=""):
                self.assertEqual(W.tool_fetch({"url": "https://psycnet.apa.org/doi/1"})["isError"], not ok, body)

    def test_pdf_gets_a_name_so_it_counts_as_read(self):
        self.assertEqual(W.pdf_name("https://web.mit.edu/a/13_J_Exp_279_(Ross).pdf"), "13_J_Exp_279_(Ross).pdf")
        self.assertEqual(W.pdf_name("https://core.ac.uk/download/%E8%AB%96%E6%96%87.pdf?x=1"), "論文.pdf")

    def test_pdf_limit_is_not_the_web_page_limit(self):
        """2.7 MB 的 PDF 以前切在 2 MB，切過的 PDF 一個字都轉不出來。"""
        class Head:
            def __init__(self, kind):
                self.kind = kind

            def getheader(self, name, default=None):
                return self.kind if name == "Content-Type" else default
        self.assertGreater(W.size_limit(Head("application/pdf"), 2_000_000), 10_000_000)
        self.assertEqual(W.size_limit(Head("text/html; charset=utf-8"), 2_000_000), 2_000_000)

    def test_open_copy_reads_the_open_index(self):
        def fake(url, timeout):
            if "openalex" in url:
                return {"title": "In search", "publication_year": 1987, "open_access": {"is_oa": True}, "locations": [
                    {"is_oa": False, "landing_page_url": "https://doi.org/10.1234/x"},
                    {"is_oa": True, "pdf_url": "https://repo.edu/x.pdf", "landing_page_url": "https://repo.edu/x"}]}
            return {}
        with mock.patch.object(W.open_copy, "_json", fake):
            self.assertIn("https://repo.edu/x.pdf", W.open_copy.find("https://doi.org/10.1234/x", "HTTP 403"))
        with mock.patch.object(W.open_copy, "_json", side_effect=OSError("down")):
            self.assertEqual(W.open_copy.find("https://doi.org/10.1234/x", "HTTP 403"), "")
        with mock.patch.object(W.open_copy, "_json", side_effect=AssertionError("不該查")):
            self.assertEqual(W.open_copy.find("https://udn.com/news/1", "HTTP 403"), "")  # 擋自動讀取的一般網頁：不去翻庫存繞過


if __name__ == "__main__":
    unittest.main()

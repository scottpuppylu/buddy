"""設定頁主動訊息現況、週報一段、每週抽查筆記網址。

- 設定頁「她自己的生活」：模式關掉要寫清楚、其他模式一律「閒時的她自己決定」；兩個設定頁都畫得出來、
  從設定頁切模式有效；主動訊息現況壞掉不讓整張卡畫不出來。
- 週報多一段：看了幾篇和主題、貼了幾則、主動說了幾則（Discord／LINE 分開）、忍住幾次；開關關掉整段不出現；
  這段壞掉週報照送。
- 抽查筆記網址：只抽網頁、YouTube（Threads／IG 不抓原頁）；失敗只記例外型別；有逾時上限；結果只在週報。
只用假資料：資料庫在記憶體或系統暫存區，網路和模型呼叫全是假的。"""
import asyncio
import os
import random
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import discord_outbox  # noqa: E402
import her_name  # noqa: E402
import line_context as LC  # noqa: E402
import line_deliver as D  # noqa: E402
import line_heartbeat as H  # noqa: E402
import line_inner  # noqa: E402
import line_ownlife as O  # noqa: E402
import line_reachout as R  # noqa: E402
import line_schedule  # noqa: E402
import line_spend as SP  # noqa: E402
from tests import chat_stub  # noqa: E402
import test_p7_notify as P7  # noqa: E402
from test_ownlife_heartbeat import FakeWebUI, memdb  # noqa: E402
from web_boost import TAIPEI  # noqa: E402

NOW = datetime(2026, 11, 28, 15, 0, tzinfo=TAIPEI)
OWNER = "u"


def stamp(**kw):
    return (NOW - timedelta(**kw)).timestamp()


class Quiet(unittest.TestCase):
    def setUp(self):
        standby = mock.patch.object(D, "STANDBY_ON", lambda sender: False)
        standby.start()
        self.addCleanup(standby.stop)
        for name in ("FETCH", "CHECK"):
            hook = mock.patch.object(O, name, getattr(O, name))
            hook.start()
            self.addCleanup(hook.stop)
        O.CHECK = lambda url: (True, "")
        O.FETCH = lambda url: (_ for _ in ()).throw(AssertionError("沒設假網路"))


# ---------- 1. 設定頁：心跳現況 ----------
class PanelTests(Quiet):
    def setUp(self):
        super().setUp()
        self.db = memdb()


    def test_off_and_legacy_modes_are_spelled_out(self):
        R.set_option(self.db, OWNER, "reachout", "off")
        state = H.panel_state(self.db, OWNER, NOW)
        self.assertFalse(state["hb_on"])
        self.assertIn("主動找你目前是關的", state["hb_notice"])
        self.assertEqual(state["hb_next"], "")
        line_inner.set_setting(self.db, OWNER, "reachout", "1")  # 以前存的舊版「每天最多 1 次」：當成開著
        state = H.panel_state(self.db, OWNER, NOW)
        self.assertEqual(state["hb_notice"], "")  # 舊版寫手已刪，沒有「舊版」說明
        self.assertIn("閒時的她自己決定", state["hb_next"])
        self.assertEqual(dict(state["hb_modes"]), R.MODES)

    def test_the_panel_draw_it_and_mode_switch_works_from_there(self):
        import line_control_page
        import line_web_panel
        page = line_control_page.PAGE
        self.assertIn("drawHeart(L.heartbeat)", page)
        self.assertIn('seg(H.hb_modes,H.hb_mode,"reachout")', page)
        for field in ("hb_notice", "hb_next", "hb_today", "hb_rounds", "hb_log"):
            self.assertIn("H." + field, page)
        self.assertNotIn("hb_caps", page)
        state = O.panel_state(self.db, OWNER, None, NOW)
        self.assertEqual(state["heartbeat"]["hb_mode"], "heartbeat")
        keys = {row[0] for row in state["choices"]} | {row[0] for row in state["switches"]}
        self.assertTrue({"weekly_on", "audit_n"} <= keys)  # 週報這段、抽查幾則：設定頁可調
        said = asyncio.run(line_web_panel.act(self.db, None, OWNER, {"op": "reachout", "value": "off"}, {}))
        self.assertTrue(said)
        self.assertIn("關的", O.panel_state(self.db, OWNER, None, NOW)["heartbeat"]["hb_notice"])
        self.assertIn("3 則", O.panel_act(self.db, OWNER, "ownlife_audit_n", "3"))
        self.assertIn("關", O.panel_act(self.db, OWNER, "ownlife_weekly_on", "off"))

    def test_panel_survives_a_broken_heartbeat_state(self):
        with mock.patch.object(H, "panel_state", side_effect=sqlite3.OperationalError("boom")):
            self.assertIsNone(O.panel_state(self.db, OWNER, None, NOW)["heartbeat"])


# ---------- 2、3. 週報 ----------
class WeeklyTests(Quiet):
    def setUp(self):
        super().setUp()
        self.db = memdb()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        env = mock.patch.dict(os.environ, {"LINE_EVAL_USAGE": os.path.join(self.tmp.name, "eval.jsonl")})
        env.start()
        self.addCleanup(env.stop)
        O.panel_act(self.db, OWNER, "ownlife_audit_n", "0")

    def note(self, days_ago, source="web", topic="陶藝", url="https://example.test/a", title="修坯", excerpt="底足先修比較快"):
        O.init(self.db)
        day = SP.day_key(NOW - timedelta(days=days_ago))
        with self.db:
            return self.db.execute("INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                                   "VALUES (?, ?, ?, ?, ?, '筆記內容', ?, 'him', 0, ?)",
                                   (day, url, title, source, excerpt, topic, stamp(days=days_ago))).lastrowid

    def post(self, days_ago, status):
        day = SP.day_key(NOW - timedelta(days=days_ago))
        O._day(self.db, day)
        O._mark(self.db, day, post_status=status)

    def lines(self, now=NOW, rng=None):
        return asyncio.run(O.weekly_lines(self.db, OWNER, self.ctx, now, rng))

    def test_section_counts_reads_posts_sends_and_held(self):
        for k in range(3):
            self.note(k, topic="陶藝")
        self.note(1, source="youtube", topic="咖啡")
        self.note(2, source="threads", topic="咖啡")
        self.note(8, topic="舊的不算")  # 8 天前：不在這週
        self.post(0, "posted")
        self.post(1, "posted")
        self.post(2, "local")
        self.post(3, "nothing")
        self.post(9, "posted")  # 不在這週
        H.log(self.db, OWNER, NOW - timedelta(hours=1), "sent", "", {"kind": "note", "key": "a"}, "x", ("discord", "line"))
        H.log(self.db, OWNER, NOW - timedelta(days=2), "sent", "", {"kind": "note", "key": "b"}, "x", ("discord",))
        H.log(self.db, OWNER, NOW - timedelta(days=3), "pass", "pass", {"kind": "care", "key": "c"})
        H.log(self.db, OWNER, NOW - timedelta(days=3), "dropped", "宣告式沉默", {"kind": "care", "key": "d"})
        H.log(self.db, OWNER, NOW - timedelta(days=4), "skip", "送出前條件變了", {"kind": "note", "key": "e"})
        H.log(self.db, OWNER, NOW - timedelta(days=4), "skip", "時段外")
        H.log(self.db, OWNER, NOW - timedelta(days=4), "skip", "時段外")
        H.log(self.db, OWNER, NOW - timedelta(days=5), "skip", "她上一則他還沒回（再等 12 分鐘）")
        H.log(self.db, OWNER, NOW - timedelta(days=9), "sent", "", None, "舊", ("line",))  # 不在這週
        H.log(self.db, "someone-else", NOW, "sent", "", None, "別人", ("line",))
        text = "\n".join(self.lines())
        self.assertIn("🌱 她自己的生活（這 7 天）", text)
        self.assertIn("看了 5 篇", text)
        self.assertIn("網頁 3、YouTube 1、Threads 1", text)
        self.assertIn("主題多的是：陶藝 3、咖啡 2", text)
        self.assertNotIn("舊的不算", text)
        self.assertIn("日常貼文：貼出 2 則、只記在本機 1 則、1 天沒貼", text)
        self.assertIn("主動找你（心跳）：Discord 2 則。", text)
        self.assertIn("想說但忍住：3 次（她決定不說 1、檢查沒過 1、寫好了但送出前條件變了 1）", text)
        self.assertIn("另外 3 輪沒開口（時段外 2、她上一則他還沒回 1）", text)
        self.assertNotIn("抽查", text)  # audit_n=0

    def test_switch_off_removes_the_section(self):
        O.panel_act(self.db, OWNER, "ownlife_weekly_on", "off")
        self.assertEqual(self.lines(), [])


    def test_audit_three_notes_reports_types_only(self):
        O.panel_act(self.db, OWNER, "ownlife_audit_n", "3")
        a = self.note(0, url="https://example.test/ok", title="修坯", excerpt="底足先修比較快")
        b = self.note(1, url="https://example.test/moved", title="上釉", excerpt="浸釉的手法")
        c = self.note(2, url="https://example.test/gone", title="咖啡", excerpt="淺焙比較酸")
        self.note(1, source="threads", url="https://www.threads.net/@x/post/1")
        self.note(1, source="instagram", url="https://www.instagram.com/p/1")
        self.note(9, url="https://example.test/old")  # 不在這週
        fetched = []

        def fetch(url):
            fetched.append(url)
            if url.endswith("/ok"):
                return {"final_url": url, "title": "修坯", "text": "研究說 底足先修 比較快，但風險…", "truncated": False}
            if url.endswith("/moved"):
                return {"final_url": url, "title": "首頁", "text": "這頁已經改版了" * 30, "truncated": False}
            raise TimeoutError("連線逾時 https://example.test/gone token=SECRET")
        O.FETCH = fetch
        text = "\n".join(self.lines(rng=random.Random(1)))
        self.assertEqual(sorted(fetched), ["https://example.test/gone", "https://example.test/moved",
                                           "https://example.test/ok"])  # Threads／IG、上週的都不抓
        self.assertIn("抽查 3 則筆記網址：1 則沒問題", text)
        self.assertIn(f"✅ #{a} 修坯：內容對得上", text)
        self.assertIn(f"⚠️ #{b} 上釉：打得開，但找不到當初的摘錄", text)
        self.assertIn(f"❌ #{c} 咖啡：TimeoutError", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("連線逾時", text)

    def test_audit_blocked_url_youtube_and_nothing_to_audit(self):
        O.panel_act(self.db, OWNER, "ownlife_audit_n", "3")
        self.assertIn("這週沒有可以抽的", "\n".join(self.lines()))
        yt = self.note(0, source="youtube", url="https://www.youtube.com/watch?v=abc", title="修坯教學", excerpt="字幕裡的話")
        lan = self.note(0, url="http://192.168.0.1/admin", title="內網")
        O.CHECK = lambda url: (False, "私網") if "192.168" in url else (True, "")
        O.FETCH = lambda url: {"final_url": url, "title": "YouTube", "text": "影片頁", "truncated": False}
        text = "\n".join(self.lines(rng=random.Random(2)))
        self.assertIn(f"✅ #{yt} 修坯教學：影片頁還在", text)
        self.assertIn(f"❌ #{lan} 內網：網址被擋（私網）", text)

    def test_audit_waits_at_most_the_timeout(self):
        O.panel_act(self.db, OWNER, "ownlife_audit_n", "1")
        self.note(0, url="https://example.test/slow")
        O.FETCH = lambda url: time.sleep(0.5) or {"text": ""}

        async def body():  # 週報那邊等多久（背景執行緒自己會結束，不卡週報）
            started = time.monotonic()
            out = await O.weekly_lines(self.db, OWNER, self.ctx, NOW)
            return out, time.monotonic() - started
        with mock.patch.object(O, "AUDIT_TIMEOUT", 0.05):
            lines, waited = asyncio.run(body())
        self.assertLess(waited, 0.4)
        self.assertIn("TimeoutError", "\n".join(lines))

    def test_weekly_report_includes_section_and_still_sends_if_it_breaks(self):
        db = P7.database()
        P7.prefer(db, "Discord")
        O.init(db)
        with db:
            db.execute("INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                       "VALUES (?, 'https://example.test/a', '修坯', 'web', '', '筆記', '陶藝', 'him', 0, ?)",
                       (SP.day_key(P7.NOW), P7.NOW.timestamp()))
        O.panel_act(db, P7.OWNER, "ownlife_audit_n", "0")
        web = FakeWebUI(context=self.ctx)
        P7.run(db, lambda s: s.care.weekly(P7.OWNER, P7.NOW), web=web)
        report = chat_stub.waiting(db)[-1]
        self.assertIn(f"📊 {her_name.HER}週報", report)
        self.assertIn("🌱 她自己的生活（這 7 天）", report)
        self.assertIn("看了 1 篇", report)
        self.assertTrue(report.endswith("不想收週報就傳「/通知 週報 關」。"))
        with mock.patch.object(O, "weekly_lines", side_effect=sqlite3.OperationalError("boom")):
            P7.run(db, lambda s: s.care.weekly(P7.OWNER, P7.NOW), web=web)
        report = chat_stub.waiting(db)[-1]
        self.assertNotIn("🌱", report)
        self.assertIn("不想收週報", report)


if __name__ == "__main__":
    unittest.main()

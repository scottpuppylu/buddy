"""

不叫模型、不連外網、不讀線上 DB：全部用 :memory: 或系統暫存區。每個硬擋都有被擋紀錄和至少 3 個貼近邊界的正常反例。
"""
import asyncio
import datetime
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(BRIDGE))
import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import guard_events  # noqa: E402
import line_schedule  # noqa: E402
import reply_pacing as rp  # noqa: E402
import social_feed  # noqa: E402
import xl_diary  # noqa: E402
import xl_idle  # noqa: E402
import xl_selfchange  # noqa: E402

OWNER = "U-owner"
DAY1, DAY2 = "2026-12-10", "2026-12-11"
T0 = 1_765_300_000.0


def memdb():
    db = sqlite3.connect(":memory:")
    xl_selfchange.init(db)
    xl_diary.init(db)
    xl_idle.init(db)
    return db


class GuardLog:
    """guard_events 寫到暫存檔（測試預設不寫檔），讀回來看有沒有記規則名＋類型。"""

    def __init__(self, case):
        self.dir = tempfile.mkdtemp(prefix="i6_guard_")
        self.path = Path(self.dir) / "events.jsonl"
        case.addCleanup(shutil.rmtree, self.dir, True)
        patcher = mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": str(self.path)})
        patcher.start()
        case.addCleanup(patcher.stop)

    def rows(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------- 1. 小日記：三條路看得到 ----------
class DiaryView(unittest.TestCase):
    def setUp(self):
        self.db = memdb()
        xl_diary.write(self.db, DAY1, "第一天", now=T0)
        xl_diary.write(self.db, DAY1, "補一句", mode="append", now=T0 + 10)
        xl_diary.write(self.db, DAY2, "第二天的", now=T0 + 86400)

    def test_panel_view_lists_days_and_current_text(self):
        got = xl_diary.panel_view(self.db)
        self.assertEqual([d["day"] for d in got["days"]], [DAY2, DAY1])
        self.assertEqual(got["days"][1]["versions"], 2)
        self.assertEqual(got["day"], DAY2)  # 沒指定就看最近寫的那天
        self.assertEqual(got["entry"]["text"], "第二天的")

    def test_panel_view_one_day_and_old_version(self):
        got = xl_diary.panel_view(self.db, day=DAY1)
        self.assertEqual(got["entry"]["text"], "第一天\n補一句")
        self.assertEqual(len(got["versions"]), 2)
        first = got["versions"][0]["id"]
        old = xl_diary.panel_view(self.db, day=DAY1, version=first)
        self.assertEqual(old["entry"]["text"], "第一天")
        # 別天的版本號、看不懂的日期：不報錯，回空
        self.assertIsNone(xl_diary.panel_view(self.db, day=DAY2, version=first)["entry"])
        self.assertIsNone(xl_diary.panel_view(self.db, day="亂寫")["entry"])

    def test_empty_db(self):
        got = xl_diary.panel_view(memdb())
        self.assertEqual(got["days"], [])
        self.assertIsNone(got["entry"])

    def test_her_content_is_kept_verbatim(self):
        db = memdb()
        for text in ("", "。", "- 條列\n- 第二點", "很長" * 3000, "今天他不理我，有點煩"):
            xl_diary.write(db, DAY1, text, now=T0)
            self.assertEqual(xl_diary.current(db, DAY1)["text"], text)


class DiaryPages(unittest.TestCase):
    def test_control_page_has_lazy_section_and_web_link(self):
        import line_control_page  # noqa: PLC0415
        page = line_control_page.PAGE
        self.assertIn("📔 她的小日記", page)
        self.assertIn('api("diary",', page)
        self.assertIn("/panel/diary#k=", page)

    def test_standalone_page_reads_key_from_hash(self):
        import line_control_page  # noqa: PLC0415
        page = line_control_page.DIARY_PAGE
        self.assertIn("location.hash", page)
        self.assertIn("/panel/api/diary", page)
        self.assertIn("X-Panel-Key", page)
        self.assertNotIn("innerHTML", page)  # 她寫的字用 textContent，不當 HTML


class DiaryEndpoint(unittest.TestCase):
    """POST /panel/api/diary（只讀）＋ GET /panel/diary（網頁連結）。"""

    def setUp(self):
        from test_g19_http_smoke import ManualStateMixin  # noqa: PLC0415
        self.mixin = type("M", (ManualStateMixin, unittest.TestCase), {"runTest": lambda s: None})()
        self.mixin.setUp()
        self.addCleanup(self.mixin.tearDown)
        self.db = self.mixin.db
        xl_diary.write(self.db, DAY1, "今天看了海", now=T0)

    def post(self, body, key=None):
        import line_web_panel  # noqa: PLC0415
        from test_g19_http_smoke import OWNER as HIM, client  # noqa: PLC0415
        key = line_web_panel.key_for(self.db, HIM) if key is None else key

        async def scenario():
            async with client() as c:
                return await c.post("/panel/api/diary", json=body, headers={"x-panel-key": key})
        return asyncio.run(scenario())

    def test_owner_reads_diary(self):
        r = self.post({"day": DAY1})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(r.json()["entry"]["text"], "今天看了海")

    def test_bad_key_is_refused(self):
        self.assertEqual(self.post({}, key="bad").status_code, 403)

    def test_page_shell_served_without_content(self):
        from test_g19_http_smoke import client  # noqa: PLC0415

        async def scenario():
            async with client() as c:
                return await c.get("/panel/diary")
        r = asyncio.run(scenario())
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("今天看了海", r.text)  # 殼不帶內容，要帶 key 打 API 才拿得到
        self.assertEqual(r.headers["cache-control"], "no-store")


# ---------- 1. 小日記：每一筆寫入都在改變帳、退得回去 ----------
class DiaryRestore(unittest.TestCase):
    def test_every_write_is_in_change_ledger(self):
        db = memdb()
        xl_diary.write(db, DAY1, "a", now=T0)
        xl_diary.write(db, DAY1, "b", mode="append", now=T0 + 1)
        rows = db.execute("SELECT system, item FROM self_change_log WHERE system='diary'").fetchall()
        self.assertEqual(rows, [("diary", DAY1), ("diary", DAY1)])

    def test_restore_to_time_point(self):
        db = memdb()
        xl_diary.write(db, DAY1, "早上寫的", now=T0)
        xl_diary.write(db, DAY1, "晚上改掉", now=T0 + 3600)
        xl_diary.write(db, DAY2, "隔天才有", now=T0 + 7200)
        plan = xl_diary.restore_plan(db, T0 + 10)
        self.assertEqual({p["day"] for p in plan}, {DAY1, DAY2})
        done = xl_diary.restore_to(db, T0 + 10, actor="him", reason="測試", now=T0 + 9000)
        self.assertEqual(len(done), 2)
        self.assertEqual(xl_diary.current(db, DAY1)["text"], "早上寫的")
        self.assertEqual(xl_diary.current(db, DAY2)["text"], "")  # 那時還沒有：退成空的一版（舊版都留著）
        self.assertEqual(len(xl_diary.versions(db, DAY2)), 2)
        log = db.execute("SELECT actor, session FROM self_change_log WHERE system='diary' ORDER BY id DESC LIMIT 2")
        self.assertEqual({tuple(r) for r in log}, {("him", "him")})

    def test_restore_nothing_after_point_changes_nothing(self):
        db = memdb()
        xl_diary.write(db, DAY1, "只有這版", now=T0)
        self.assertEqual(xl_diary.restore_to(db, T0 + 10, actor="admin", reason="x", now=T0 + 20), [])
        self.assertEqual(len(xl_diary.versions(db, DAY1)), 1)

    def test_only_owner_or_admin(self):
        db = memdb()
        with self.assertRaises(PermissionError):
            xl_diary.restore_to(db, T0, actor="her", reason="x")
        with self.assertRaises(PermissionError):
            xl_diary.restore_to(db, T0, actor="admin", reason="")

    def test_selfrestore_cli_handles_diary(self):
        import xl_selfrestore  # noqa: PLC0415
        tmp = tempfile.mkdtemp(prefix="i6_restore_")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "line.sqlite3")
        db = sqlite3.connect(path)
        xl_selfchange.init(db)
        xl_diary.write(db, DAY1, "舊的", now=T0)
        xl_diary.write(db, DAY1, "新的", now=T0 + 7200)
        db.close()
        import datetime  # noqa: PLC0415
        to = datetime.datetime.fromtimestamp(T0 + 600).strftime("%Y-%m-%d %H:%M")
        with mock.patch("sys.stdout", new=open(os.devnull, "w", encoding="utf-8")) as out:
            self.addCleanup(out.close)
            self.assertEqual(xl_selfrestore.main(["--system", "diary", "--to", to, "--actor", "him", "--apply",
                                                  "--db", path]), 0)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        self.assertEqual(xl_diary.current(db, DAY1)["text"], "舊的")
        self.assertNotIn("diary", xl_selfrestore.SYSTEMS_RESTORABLE)  # 日記另外走，不混進快照比對


# ---------- 3. DIARY_PUSH：程式排的日記推送＝0 ----------
def fake_sched(db):
    sent = []

    async def push(sender, text):
        sent.append(("line", text))
        return True

    async def discord(sender, role, text, kind, attachments):
        sent.append(("discord", text, kind))
        return True
    s = types.SimpleNamespace(db=db, push=push, _discord=discord, targets=lambda sender, role: ("discord",),
                              _note_unsent=lambda *a: None)
    return s, sent


def proactive(s, text, kind):
    return asyncio.run(line_schedule.Scheduler.send_proactive(s, OWNER, text, kind))


class DiaryPush(unittest.TestCase):
    def setUp(self):
        self.log = GuardLog(self)
        self.db = memdb()

    def test_program_diary_push_is_blocked_and_logged(self):
        s, sent = fake_sched(self.db)
        self.assertEqual(proactive(s, "今天的日記：……", "diary"), ())
        self.assertEqual(sent, [])
        self.assertIn(("DIARY_PUSH", "push", "block"),
                      [(r["rule"], r["type"], r["action"]) for r in self.log.rows()])
        self.assertEqual(self.db.execute("SELECT rule, kind FROM xl_block_log").fetchall(), [("DIARY_PUSH", "push")])

    def test_counter_her_own_share_goes_out(self):  # 反例 1：她自己想分享日記裡的一段，照一般主動訊息送
        s, sent = fake_sched(self.db)
        got = proactive(s, "我今天日記寫了一段關於你的，想給你看：『……』", "reachout")
        self.assertEqual(got, ("discord",))
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.log.rows(), [])

    def test_counter_reply_to_show_me_your_diary(self):  # 反例 2：他說「給我看你的日記」，她用 diary 工具拿出來（聊天回覆，不經主動送出）
        import mylog_mcp  # noqa: PLC0415
        tmp = tempfile.mkdtemp(prefix="i6_mylog_")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "line.sqlite3")
        db = sqlite3.connect(path)
        xl_selfchange.init(db)
        today = xl_diary.day_of()
        xl_diary.write(db, today, "今天我把桌面整理好了")
        db.close()
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "diary", "arguments": {"action": "read"}}}
        out = mylog_mcp.handle(msg, path, role="chat")
        self.assertIn("今天我把桌面整理好了", out["result"]["content"][0]["text"])
        self.assertEqual(self.log.rows(), [])

    def test_counter_panel_and_link_still_read(self):  # 反例 3：設定頁、網頁連結照看（只讀，不經送出）
        xl_diary.write(self.db, DAY1, "設定頁看得到", now=T0)
        self.assertEqual(xl_diary.panel_view(self.db, day=DAY1)["entry"]["text"], "設定頁看得到")
        self.assertEqual(self.log.rows(), [])

    def test_counter_other_program_kinds_untouched(self):  # 反例 4：別種主動訊息（提醒、週報）不受影響
        for kind in ("reminder", "weekly", "reachout"):
            s, sent = fake_sched(self.db)
            self.assertTrue(proactive(s, "日記本記得買", kind))
        self.assertEqual(self.log.rows(), [])

    def test_nobody_schedules_a_diary_push(self):  # 程式排程的日記推送＝0（沒有任何呼叫端送 kind="diary"）
        import re  # noqa: PLC0415
        hits = []
        for path in BRIDGE.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r"send_proactive\([^)]*[\"']diary[\"']", text):
                hits.append((path.name, m.group(0)))
        self.assertEqual(hits, [])


# ---------- 3. SOCIAL_INTERACT：只看不互動，被擋有紀錄 ----------
class SocialInteract(unittest.TestCase):
    def setUp(self):
        self.log = GuardLog(self)
        self.db = memdb()

    def run_once(self, blocked, posts=()):
        result = {"state": "blocked" if blocked else "ok", "reason": "", "posts": list(posts), "blocked": blocked,
                  "counts": {}, "found": {}, "ends": {}}

        async def browse(*a, **k):
            return dict(result)
        with mock.patch.object(social_feed, "settings", return_value={"search": False, "platforms": ["ig"],
                                                                        "posts": 5}), \
                mock.patch.object(social_feed, "take_lock", return_value=True), \
                mock.patch.object(social_feed, "drop_lock"), \
                mock.patch.object(social_feed, "browse", browse), \
                mock.patch.object(social_feed, "record"), \
                mock.patch.object(social_feed, "report_status"), \
                mock.patch.object(social_feed, "seen_urls", return_value=set()), \
                mock.patch("social_look.waiting", return_value=None), mock.patch("social_look.open_screen"):
            return asyncio.run(social_feed.run_once(self.db, None, OWNER, datetime.datetime.fromtimestamp(T0)))

    def test_interaction_attempt_is_logged(self):
        self.run_once([{"method": "POST", "host": "www.instagram.com", "path": "/web/likes/1/like/",
                        "kind": "write", "why": "互動端點"}])
        rows = [(r["rule"], r["type"], r["action"]) for r in self.log.rows()]
        self.assertEqual(rows, [("SOCIAL_INTERACT", "social", "block")])
        self.assertEqual(self.db.execute("SELECT rule, kind FROM xl_block_log").fetchall(),
                         [("SOCIAL_INTERACT", "social")])

    def test_counter_reading_is_not_logged_as_interaction(self):  # 反例：看貼文、看留言、私人頁只攔不算互動
        self.run_once([], posts=[{"text": "貼文", "url": "https://www.instagram.com/p/x/"}])
        self.run_once([{"method": "GET", "host": "www.instagram.com", "path": "/direct/inbox/", "kind": "closed",
                        "why": "私人頁面"}])
        self.assertEqual(self.log.rows(), [])

    def test_counter_requests_for_viewing_pass(self):  # 反例 3 個：看貼文、讀留言、搜尋頁
        for method, url, body in (
                ("GET", "https://www.instagram.com/p/C0abc/", ""),
                ("GET", "https://www.threads.com/@someone/post/xyz", ""),
                ("POST", "https://www.threads.com/graphql/query",
                 "fb_api_req_friendly_name=BarcelonaPostPageDirectQuery&variables=%7B%7D")):
            ok, kind, _why = social_feed.check_request(method, url, body)
            self.assertTrue(ok, url)
            self.assertEqual(kind, "")

    def test_counter_chatting_about_what_she_saw(self):  # 反例：跟他聊看到的貼文＝一般主動訊息，不經社群閘門
        s, sent = fake_sched(self.db)
        self.assertTrue(proactive(s, "剛在 IG 看到一隻超胖的橘貓，想到你", "reachout"))
        self.assertEqual(self.log.rows(), [])


# ---------- 5. 共同時間：她查過的網址背景記下 ----------
class WebreadVisits(unittest.TestCase):
    def setUp(self):
        import webread_mcp  # noqa: PLC0415
        self.W = webread_mcp
        self.dir = tempfile.mkdtemp(prefix="i6_visit_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = Path(self.dir) / "visits.jsonl"

    def fetch(self, url, env=True):
        page = {"final_url": url, "title": "颱風假最新消息", "text": "內容", "truncated": False}
        envs = {"WEBREAD_LOG": str(self.path)} if env else {}
        with mock.patch.dict(os.environ, envs), mock.patch.object(self.W, "fetch_page", return_value=page):
            return self.W.tool_fetch({"url": url})

    def test_visit_logged_without_query(self):
        out = self.fetch("https://www.dgpa.gov.tw/typh/daily/nds.html?utm=abc&token=x")
        self.assertFalse(out["isError"])
        rows = [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], "https://www.dgpa.gov.tw/typh/daily/nds.html")
        self.assertEqual(rows[0]["title"], "颱風假最新消息")
        self.assertNotIn("token", json.dumps(rows[0]))

    def test_no_env_no_log(self):
        self.fetch("https://example.com/", env=False)
        self.assertFalse(self.path.exists())

    def test_only_normal_group_gets_log_env(self):
        import dsh_service  # noqa: PLC0415
        profiles = dsh_service.builtin_profiles()
        tmp = Path(tempfile.mkdtemp(prefix="i6_rows_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(dsh_service, "shot_guard_paths",
                               return_value=(Path(sys.executable), Path(sys.executable), Path(sys.executable))):
            for name in ("main", "idle"):
                rows = dsh_service.webread_rows(profiles[name], tmp)
                env = rows[1]["insert"][0]["config"]["env"]
                self.assertIn("WEBREAD_LOG", env, name)
            for name, spec in profiles.items():
                if spec.group != dsh_service.OB_MAIN_GROUP:
                    rows = dsh_service.webread_rows(spec, tmp)
                    if rows:
                        self.assertNotIn("WEBREAD_LOG", rows[1]["insert"][0]["config"]["env"], name)

    def test_mylog_reads_visits(self):  # 她自己查過什麼，翻得到
        import mylog_mcp  # noqa: PLC0415
        import time  # noqa: PLC0415
        self.path.write_text(json.dumps({"at": time.time() - 60, "url": "https://www.cwa.gov.tw/typhoon",
                                         "title": "颱風動態"}, ensure_ascii=False) + "\n", encoding="utf-8")
        lines = mylog_mcp.visit_lines(str(self.path), time.time() - 86400, time.time() + 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("颱風動態", lines[0][2])
        self.assertEqual(mylog_mcp.visit_lines(str(Path(self.dir) / "none.jsonl"), 0, 1e12), [])


# ---------- 6. 回覆快慢跟著她的狀態；不打電話；桌寵不自己出聲 ----------
class StatePacing(unittest.TestCase):
    def test_busy_adds_read_delay(self):
        db = memdb()
        self.assertEqual(rp.busy_read(db, T0), 0.0)  # 沒在做事
        xl_idle.set_doing(db, "在看颱風新聞", now=T0 - 60)
        self.assertEqual(rp.busy_read(db, T0), rp.BUSY_READ)
        self.assertEqual(rp.busy_read(db, T0 + rp.BUSY_WINDOW + 1), 0.0)  # 很久以前寫的就不算正在忙
        self.assertLessEqual(rp.BUSY_READ, rp.FLOOR_CAP)

    def test_gather_turn_includes_busy(self):
        from test_g3b2_align import FakeClock, add, is_fast, jobs_db  # noqa: PLC0415
        plan_ = rp.Plan(0.5, 0.5, 0.5, max_wait=2.0, parts=6, read_max=3.0, cps=6.0, typing_pause=False)
        reads = []
        for busy in (False, True):
            db = jobs_db()
            if busy:
                xl_idle.set_doing(db, "在整理日記", now=95.0)
            job = add(db, f"e{busy}", "欸", 100.0)
            clock = FakeClock(100.0)
            with mock.patch.object(rp, "read_delay", return_value=1.0):
                asyncio.run(rp.gather(db, job, is_fast, plan_, sleep=clock.sleep, clock=clock))
            reads.append(rp.take_turn("discord", f"e{busy}").read)
        self.assertEqual(reads, [1.0, 1.0 + rp.BUSY_READ])

    def test_pacing_off_stays_off(self):  # 他把擬人節奏關掉（read_max=0）：忙也不多等
        from test_g3b2_align import PLAN, FakeClock, add, is_fast, jobs_db  # noqa: PLC0415
        db = jobs_db()
        xl_idle.set_doing(db, "在忙", now=95.0)
        job = add(db, "z1", "欸", 100.0)
        clock = FakeClock(100.0)
        asyncio.run(rp.gather(db, job, is_fast, PLAN, sleep=clock.sleep, clock=clock))
        self.assertEqual(rp.take_turn("discord", "z1").read, 0.0)

    def test_no_call_act(self):
        self.assertNotIn("call", xl_idle.ACT_KINDS)
        import mylog_mcp  # noqa: PLC0415
        names = {t["name"] for t in mylog_mcp.ROLE_TOOLS["idle"]}
        self.assertFalse({n for n in names if "call" in n or "voice" in n})

    def test_pet_bubble_never_speaks(self):  # 她冒泡泡只放字，不叫語音
        import line_idle  # noqa: PLC0415
        said = []

        async def pet_say(owner, text):
            said.append(text)
            return "shown"
        sched = types.SimpleNamespace(pet_say=pet_say)
        import datetime  # noqa: PLC0415
        now = datetime.datetime(2026, 12, 12, 15, 0)
        with mock.patch("proactive_voice.attach", side_effect=AssertionError("pet must not speak")):
            got = asyncio.run(line_idle._pet(sched, memdb(), OWNER, now, {"text": "嗨"}))
        self.assertEqual(got, ("sent", "pet"))
        self.assertEqual(said, ["嗨"])


# ---------- 7. 互相分享寫進人設；2. 他不在時做了什麼自然帶一兩件 ----------
class Persona(unittest.TestCase):
    def test_chat_addendum_has_mutual_disclosure_and_away(self):
        text = (BRIDGE.parent / "persona-dsh-addendum.md").read_text(encoding="utf-8")
        self.assertIn("你也說說你自己", text)
        self.assertIn("你不在的時候", text)

    def test_no_format_rules_for_diary(self):
        text = (BRIDGE.parent / "persona-idle-addendum.md").read_text(encoding="utf-8")
        for bad in ("字以內", "至少寫", "必須包含", "格式要"):
            self.assertNotIn(bad, text)


# ---------- 醒來紀錄表和 xl_mind 的萃取計數表撞名（舊版已有這張表） ----------
class WakeRunsTable(unittest.TestCase):
    def test_both_tables_coexist(self):
        import xl_mind  # noqa: PLC0415
        db = sqlite3.connect(":memory:")
        xl_mind.init(db)  # 舊版的 xl_mind_runs (owner, day, at, outcome) 已經在
        db.execute("INSERT INTO xl_mind_runs (owner, day, at, outcome) VALUES ('u', '2026-12-10', ?, 'ok')", (T0,))
        self.assertTrue(xl_idle.claim_wake(db, "w1", now=T0))
        xl_idle.finish_wake(db, "w1", outcome="did", note="滑了 IG", now=T0 + 5)
        self.assertEqual([r["id"] for r in xl_idle.recent_runs(db)], ["w1"])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM xl_mind_runs WHERE owner='u'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()

"""
不連 LINE、不連模型、不打任何付費 API。"""
import asyncio
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from fastapi import HTTPException  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import Response  # noqa: E402

import app  # noqa: E402
import her_name  # noqa: E402
import line_care  # noqa: E402
import line_context as LC  # noqa: E402
import line_control_page as C  # noqa: E402
import line_control_status as S  # noqa: E402
import line_inner  # noqa: E402
import line_memory_backup  # noqa: E402
import line_nightly  # noqa: E402
import line_reachout  # noqa: E402
import line_spend  # noqa: E402
import line_usage  # noqa: E402
import line_schedule  # noqa: E402
import line_voice  # noqa: E402
import line_web_panel as P  # noqa: E402

# 舊設定頁用到的動作，新頁面一個都不能少。
# （reach_preview 舊版預覽隨心跳寫手刪掉，不再列。）
# 改寫她的話的 style_ 開關拿掉了；舊心情模型的 mood_model／mood_reset／mood_sw_／mood_p_／mood_w_／mood_formula 也一起拿掉了
# 她聊天的模型（model）和推理強度（effort）改成只顯示 DSH main profile，兩個動作拿掉了
SECRET = "機密SENTINEL"


def run(coro):
    return asyncio.run(coro)


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_schedule.init(db)
    line_voice.init(db)
    line_reachout.init(db)
    P.init(db)
    db.execute("CREATE TABLE IF NOT EXISTS jobs (channel TEXT NOT NULL, event_id TEXT NOT NULL, sender TEXT NOT NULL, "
               "prompt TEXT, reply TEXT, sent_at REAL NOT NULL, received_at REAL NOT NULL, "
               "status TEXT NOT NULL DEFAULT 'queued', PRIMARY KEY(channel, event_id))")
    db.execute("CREATE TABLE IF NOT EXISTS model_preferences (channel TEXT, sender TEXT, model TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS reachout_log (id INTEGER PRIMARY KEY AUTOINCREMENT, "
               "channel TEXT NOT NULL, sender TEXT NOT NULL, at REAL NOT NULL, text TEXT NOT NULL)")
    line_inner.set_setting(db, "u1", "notify_channel", "兩邊都送")  # 測 LINE 推送那條路：選兩邊都送、Discord 沒接上就只剩 LINE
    return db


class Done:
    def __init__(self, done=False):
        self._done = done

    def done(self):
        return self._done


class Pet:
    """假的桌寵執行中物件：health／today 裡塞了視窗標題和泡泡原文，狀態裡不能出現。"""
    def __init__(self):
        self.seen = [{"title": SECRET + "視窗標題", "app": SECRET + ".exe"}]

    def health(self):
        return {"on": True, "reachable": True, "state": "active", "reason": "", "version": "1.0",
                "manual": {"mode": "auto"}, "title": SECRET + "標題", "ocr": SECRET + "OCR"}

    def today(self, now):
        return {"day": "x", "count": 2, "last": now - 60, "texts": [SECRET + "泡泡原文"]}


class Dsh:
    async def health(self):
        return {"ready": True, "model": "flash"}


class Voice:
    async def alive(self):
        return True


class Scheduler:
    care = SimpleNamespace(_health_bad={})

    async def line_quota(self):
        return (20, 200)


class Base(unittest.TestCase):
    def setUp(self):
        S.reset_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = database()
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "ctx.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.ctx.db.executescript(line_nightly.SCHEMA)
        self.webui = SimpleNamespace(context=self.ctx, model="deepseek-flash", http=None)
        self.now = time.time()
        self.log = os.path.join(self.tmp.name, "watchdog.log")
        stamp = lambda ts: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))  # noqa: E731
        with open(self.log, "w", encoding="utf-8") as handle:
            handle.write(f"{stamp(self.now - 1200)} wsl=Running search=OK bridge=OK dsh=OK tunnel=OK action=autostart(service)\n")
            handle.write(f"{stamp(self.now - 600)} wsl=Running search=OK bridge=OK dsh=OK tunnel=OK action=skipped(gaming)\n")
            handle.write(f"{stamp(self.now - 60)} wsl=Running search=OK bridge=OK dsh=OK tunnel=OK action=none\n")
        patcher = mock.patch.object(line_memory_backup, "FOLDER", Path(self.tmp.name) / "no-backups")
        patcher.start()
        self.addCleanup(patcher.stop)

    def src(self, **over):
        src = {"workers": [Done()], "scheduler": Scheduler(), "dsh": Dsh(), "pet": Pet(),
               "pet_running": lambda: True, "deep_job": {}, "voice_pending": {}, "voice_engine": Voice(),
               "tunneled": False, "http": None, "watchdog_log": self.log}
        src.update(over)
        return src

    def collect(self, **over):
        return run(S.collect(self.db, self.webui, "u1", self.src(**over), now=self.now))


class OpCoverageTests(unittest.TestCase):
    def test_held_memories_can_be_kept_or_dropped(self):
        for op in ("memory_held_keep", "memory_held_drop"):
            self.assertIn(f'"{op}"', C.PAGE)
        self.assertNotIn("做好後會放在這裡", C.PAGE)  # 語音分頁的佔位已換成真的用量卡


class PageSafetyTests(unittest.TestCase):
    def test_no_html_injection_sinks(self):
        script = re.search(r"<script>(.*)</script>", C.PAGE, re.S).group(1)
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                     "javascript:"):
            self.assertNotIn(sink, script, sink)

    def test_dom_builder_sets_text_not_markup(self):
        # 字串一律 append 成文字節點；屬性不允許 on* 字串（只接受函式）
        self.assertIn('el.append(c instanceof Node?c:String(c))', C.PAGE)
        self.assertIn('k.startsWith("on")){if(typeof v=="function")', C.PAGE)


class StatusTests(Base):
    def test_healthy_shape(self):
        st = self.collect()
        self.assertEqual([x["key"] for x in st["lights"]],
                         ["line", "brain", "memory", "dsh", "pet", "voice", "tunnel", "watchdog"])
        self.assertTrue(all(x["level"] in ("ok", "warn", "bad", "off") for x in st["lights"]))
        self.assertEqual(st["lights"][7]["text"], "24 小時內重開 1 次")  # skipped/none 不算重開
        self.assertNotIn("quota", st["spend"])  # LINE 關掉了，沒有推播額度
        self.assertIsNone(st["spend"]["balance"])
        self.assertEqual(dict(st["facts"])["今天她主動冒泡"].split(" ")[0], "2")
        json.dumps(st, ensure_ascii=False)

    def test_any_one_source_broken_still_returns(self):
        def boom(*a, **k):
            raise RuntimeError("x")

        async def aboom(*a, **k):
            raise RuntimeError("x")

        class BadIter:
            def __iter__(self):
                raise RuntimeError("x")

        broken = {
            "workers": dict(workers=BadIter()),
            "scheduler": dict(scheduler=SimpleNamespace(care=None, line_quota=aboom)),
            "dsh": dict(dsh=SimpleNamespace(health=aboom)),
            "pet": dict(pet=SimpleNamespace(health=boom, today=boom)),
            "pet_running": dict(pet=SimpleNamespace(health=lambda: {"on": True}, today=boom), pet_running=boom),
            "voice_engine": dict(voice_engine=SimpleNamespace(alive=aboom)),
            "watchdog_log": dict(watchdog_log=os.path.join(self.tmp.name, "missing.log")),
            "deep_job": dict(deep_job=SimpleNamespace(get=boom)),
        }
        self.db.execute("INSERT INTO voice_settings VALUES ('line', 'u1', 'on')")
        for name, over in broken.items():
            with self.subTest(name):
                S.reset_cache()
                st = self.collect(**over)
                self.assertEqual(len(st["lights"]), 8)
                json.dumps(st, ensure_ascii=False)
        st = self.collect(pet=SimpleNamespace(health=boom, today=boom))
        pet = next(x for x in st["lights"] if x["key"] == "pet")
        self.assertEqual((pet["level"], pet["text"]), ("off", "讀不到"))

    def test_broken_context_and_db(self):
        self.webui = SimpleNamespace(context=SimpleNamespace(db=None, memory_events=None), model="m", http=None)
        st = self.collect()
        self.assertEqual(len(st["lights"]), 8)
        self.db.close()
        st = self.collect()
        self.assertEqual(len(st["lights"]), 8)
        self.assertTrue(any(x.get("unknown") for x in st["lights"]))
        json.dumps(st, ensure_ascii=False)

    def test_no_webui(self):
        self.webui = None
        st = self.collect()
        self.assertEqual(st["lights"][1]["level"], "bad")
        self.assertIsNone(st["spend"]["today"])

    def test_restart_storm_is_red(self):
        stamp = lambda ts: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))  # noqa: E731
        with open(self.log, "w", encoding="utf-8") as handle:
            for minutes in (50, 30, 10, 1):
                handle.write(f"{stamp(self.now - minutes * 60)} search=OK xlhost=MISSING bridge=OK action=autostart(service)\n")
        st = self.collect()
        light = dict((x["key"], x) for x in st["lights"])
        self.assertEqual(light["watchdog"]["level"], "bad")
        self.assertEqual(light["brain"]["level"], "bad")
        self.assertEqual(sum(1 for x in st["timeline"] if x["kind"] == "watchdog"), 4)

    def test_balance_and_quota_are_cached(self):
        calls = []

        async def balance(webui, http):
            calls.append(1)
            return "8.2 USD"
        with mock.patch.object(line_care, "deepseek_balance", balance), mock.patch.object(line_care, "deepseek_key", return_value="k"):
            for _ in range(3):
                st = self.collect(http=object())
        self.assertEqual(st["spend"]["balance"], "8.2 USD")
        self.assertEqual(len(calls), 1)

    def test_no_deepseek_key_is_not_a_fault(self):
        with mock.patch.object(line_care, "deepseek_key", return_value=""):
            self.assertEqual(self.collect(http=object())["spend"]["balance"], "沒有用")


class CostTests(Base):
    def test_rate(self):
        self.assertIn("32.5", S.cost_act(self.db, "cost_rate", "32.5"))
        self.assertEqual(S.rate(self.db), 32.5)
        self.assertIn("數字", S.cost_act(self.db, "cost_rate", "abc"))
        self.assertIn("格式", S.cost_act(self.db, "cost_rate", "-1"))
        for op in ("voice", "cost_price", "cost_clear"):  # 價目表只剩 line_spend 那一份
            self.assertIsNone(S.cost_act(self.db, op, "on"))

    def test_nan_and_inf_rejected_and_stored_nan_ignored(self):
        for bad in ("nan", "NaN", "inf", "-inf"):
            self.assertIn("格式", S.cost_act(self.db, "cost_rate", bad))
        line_care.mark(self.db, "cost_rate", "inf")
        self.assertEqual(S.rate(self.db), 0.0)
        json.dumps(S.spend(self.db, self.webui, self.now), allow_nan=False)

    def add_usage(self, *rows):
        self.ctx.db.executemany("INSERT INTO usage (ts, model, prompt, cached, completion, purpose) "
                                "VALUES (?, ?, ?, ?, ?, ?)", [(int(self.now - 10), *r) for r in rows])
        self.ctx.db.commit()

    def test_todays_replies_and_uses_count_what_runs_now(self):
        """她回了 8 句，畫面寫 0 則、用途「其他 99%」。則數看封存庫，用途認得現在的名字。"""
        self.ctx.db.execute("CREATE TABLE IF NOT EXISTS archive (msg_id TEXT, chat_id TEXT, role TEXT, content TEXT, ts INTEGER)")
        self.ctx.db.executemany("INSERT INTO archive (msg_id, chat_id, role, content, ts) VALUES (?, 'c', ?, 'x', ?)",
                                [(f"t{i}", role, int(self.now) - 5) for i, role in enumerate(("user", "assistant", "assistant"))])
        self.add_usage(("claude-haiku-4-5", 6000, 0, 0, "ob-chat"), ("claude-haiku-4-5", 1000, 0, 0, "ob-recall"),
                       ("claude-haiku-4-5", 2000, 0, 0, "ownlife_idle"), ("claude-haiku-4-5", 1000, 0, 0, "search"))
        spend = self.collect()["spend"]
        self.assertEqual(spend["today"]["replies"], 2)
        self.assertEqual([row[:2] for row in spend["bars"]], [["回你訊息", 70], ["她自己的生活", 20], ["查資料", 10]])

    def test_every_use_has_a_group(self):
        known = {name for _, names in S.GROUPS for name in names}
        self.assertEqual(set(line_usage.LABELS) - known - {"", "standby", "remind", "persona"}, set())

    def test_spend_uses_the_one_price_table(self):
        """今天花多少和「本月花費」用同一份價目表：不用另外填價錢，改了價目表這裡跟著變。"""
        self.add_usage(("claude-haiku-4-5", 100000, 40000, 10000, "chat"), ("mystery-model", 50000, 0, 0, "pet"))
        today = self.collect()["spend"]["today"]
        table = line_spend.prices(self.ctx.db)
        want = line_spend.cost(line_spend.price_of(table, "claude-haiku-4-5", "claude"), 100000, 40000, 10000)
        self.assertGreater(want, 0)
        self.assertAlmostEqual(today["usd"], want, places=4)
        self.assertIsNone(today["twd"])
        self.assertEqual(today["tokens"], 160000)
        self.assertEqual(today["unpriced_tokens"], 50000)
        self.ctx.db.execute("INSERT OR REPLACE INTO meta VALUES ('spend_prices', ?)",
                            (json.dumps({"claude": [10, 1, 20, 0, 1]}),))
        self.ctx.db.commit()
        S.cost_act(self.db, "cost_rate", "30")
        today = self.collect()["spend"]["today"]
        self.assertAlmostEqual(today["usd"], 0.6 + 0.04 + 0.2)
        self.assertAlmostEqual(today["twd"], 25.2)
        bars = dict((b[0], b[1]) for b in self.collect()["spend"]["bars"])
        self.assertEqual(bars["回你訊息"] + bars["桌寵"], 100)


def http_request(db, key=None, method="GET", path="/panel/api/status", body=None, extra=None):
    headers = [(b"x-panel-key", key.encode())] if key else []
    headers += [(k.encode(), v.encode()) for k, v in (extra or {}).items()]
    raw = json.dumps(body).encode() if body is not None else b""

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}
    req = Request({"type": "http", "method": method, "path": path, "headers": headers, "query_string": b"",
                   "server": ("x", 80), "scheme": "http", "root_path": ""}, receive)
    req.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        db=db, webui=None, workers=[], dsh=None, channels={"line": app.Channel("line", "s", "t", "", "p")}))
    return req


class RouteTests(unittest.TestCase):
    def setUp(self):
        S.reset_cache()
        self.db = database()
        self.db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('line', 'u1')")
        self.key = P.key_for(self.db, "u1")
        patcher = mock.patch.dict(app.PET, {"runtime": None})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_status_needs_owner_key(self):
        for key in (None, "bad", P.key_for(self.db, "u2")):
            with self.subTest(key=key), self.assertRaises(HTTPException) as caught:
                run(app.panel_status(http_request(self.db, key), Response()))
            self.assertEqual(caught.exception.status_code, 403)

    def test_status_with_key(self):
        reply = Response()
        st = run(app.panel_status(http_request(self.db, self.key, extra={"cf-ray": "1"}), reply))
        self.assertEqual(reply.headers["cache-control"], "no-store")
        self.assertEqual(len(st["lights"]), 8)
        self.assertTrue(st["remote"])
        self.assertEqual(st["key_days"], P.KEY_DAYS)

    def test_pages(self):
        new = run(app.panel_page())
        self.assertIn((her_name.HER + "控制面板").encode(), new.body)
        self.assertEqual(new.headers["cache-control"], "no-store")
        self.assertNotIn("/panel/classic", {getattr(route, "path", "") for route in app.app.routes})
        self.assertNotIn("/panel/classic", C.PAGE)

    def test_cost_act_route(self):
        async def state(db, webui, sender, hooks, reveal=False):  # 這個假 DB 沒有完整設定頁的表，只看 status
            return {"status": await hooks["status"](sender)}

        async def old_act(*args):
            raise AssertionError("cost_* 不該進 line_web_panel.act")
        patcher = mock.patch.multiple(P, state=state, act=old_act)
        patcher.start()
        self.addCleanup(patcher.stop)
        with self.assertRaises(HTTPException):
            run(app.panel_act(http_request(self.db, None, "POST", "/panel/api/act", {"op": "cost_rate", "value": "31"}), Response()))
        out = run(app.panel_act(http_request(self.db, self.key, "POST", "/panel/api/act",
                                             {"op": "cost_rate", "value": "31"}), Response()))
        self.assertIn("31", out["notice"])
        self.assertEqual(out["state"]["status"]["spend"]["rate"], 31.0)


class TabBarTests(unittest.TestCase):
    def test_tabs_that_do_not_fit_go_to_the_next_row(self):
        """視窗窄的時候每個分頁都看得到：放不下就換行，不藏到畫面外。"""
        bar = [line for line in C.PAGE.splitlines() if line.startswith("nav{")]
        self.assertEqual(len(bar), 1)
        self.assertIn("flex-wrap:wrap", bar[0])
        self.assertNotIn("overflow-x", bar[0])


if __name__ == "__main__":
    unittest.main()

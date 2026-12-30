"""開著卻沒作用的小功能。每一項一個類別，都是改之前會失敗、改了才過的。"""
import asyncio
import json
import logging
import os
import sqlite3
import subprocess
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

import guard_events  # noqa: E402
import line_aliases  # noqa: E402
import line_care  # noqa: E402
import line_context  # noqa: E402
import line_embed  # noqa: E402
import recall_fake  # noqa: E402
import line_evals as E  # noqa: E402
import line_inner  # noqa: E402
import line_memreuse  # noqa: E402
import line_nightly  # noqa: E402
import ob_brain  # noqa: E402
import xl_host  # noqa: E402
import xl_quick  # noqa: E402
import xl_tidy  # noqa: E402

NOW = 1_798_000_000


SUITES = {"search": ("a.py", "搜尋查證"), "persona": ("b.py", "個性"), "longmem": ("c.py", "長期記憶"), "drift": ("d.py", "人格漂移")}


def care_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_care.init(db)
    return db


@mock.patch.object(E, "SUITES", SUITES)  # 考題不公開，沒有的版本這張表是空的；這裡測的是怎麼跑、怎麼比
class L01WeeklyResultFile(unittest.TestCase):
    """longmem_eval 另外存一份評分包（-grading.json），比結果檔晚寫，不能當成結果讀。"""

    def test_reads_the_scores_not_the_grading_packet(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        out = Path(folder.name)

        class Process:
            returncode = 0

            async def communicate(self):
                return b"", b""

        async def fake_exec(*args, **_kwargs):
            Path(args[args.index("--report") + 1]).write_text(json.dumps({"path": E.PATH, "official": {"ok": True, "n": 29}}), encoding="utf-8")
            result, packet = out / "longmem-20261227-032308-m.json", out / "longmem-20261227-032308-m-grading.json"
            result.write_text(json.dumps({"summary": {"overall": 0.79, "isolation_ok": True, "answered": 29}}), encoding="utf-8")
            packet.write_text(json.dumps({"rules": "", "items": []}), encoding="utf-8")
            later = time.time() + 1
            os.utime(packet, (later, later))
            return Process()

        with mock.patch.object(E, "OUT", out), mock.patch.object(E.asyncio, "create_subprocess_exec", fake_exec):
            row = asyncio.run(E.run_suite("longmem", "m"))
        self.assertEqual((row["overall"], row["isolation_ok"], row["file"]), (0.79, True, "longmem-20261227-032308-m.json"))
        self.assertEqual(E.sanity("longmem", "長期記憶", row), [])


@mock.patch.object(E, "SUITES", SUITES)  # 考題不公開，沒有的版本這張表是空的；這裡測的是怎麼跑、怎麼比
class L02EvalFollowsHerBrain(unittest.TestCase):
    """測她現在用的大腦；換了大腦漂移基準重設一次；算不出向量要講。"""

    def test_a_stored_old_choice_no_longer_wins(self):
        db = care_db()
        line_care.mark(db, "eval_model", "claude-sonnet-5-5")  # 用久了的資料庫會是這樣
        with mock.patch.object(ob_brain, "model", lambda: "claude-haiku-5-5"):
            self.assertEqual(E.settings(db)["model"], "claude-haiku-5-5")
            self.assertEqual(E.panel_state(db)["model"], "claude-haiku-5-5")

    def weekly(self, db, model):
        calls = []

        async def fake_suite(suite, _model, **kwargs):
            if suite != "drift":
                return {"answered": 3, "path": E.PATH}
            calls.append("--rebase" in kwargs["args"])
            return {"answered": 3, "path": E.PATH, "alerts": ["往預設助理移了 0.6（門檻 0.4）"], "embed": "cpu"}

        with mock.patch.object(E, "run_suite", fake_suite):
            return asyncio.run(E.run(db, model=model)), calls[0]

    def test_baseline_is_reset_once_after_a_model_change(self):
        db = care_db()
        line_care.mark(db, "eval_history", json.dumps([
            {"at": "x", "model": "claude-sonnet-5-5", "path": E.PATH, "drift": {"answered": 44, "path": E.PATH}}]))
        first, rebased = self.weekly(db, "claude-haiku-5-5")
        self.assertTrue(rebased)
        self.assertEqual(first["problems"], [])
        second, rebased = self.weekly(db, "claude-haiku-5-5")
        self.assertFalse(rebased)
        self.assertEqual(len(second["problems"]), 1)

    def test_no_vectors_is_a_problem_not_silence(self):
        summary = {"answered": 44, "embed": "unavailable", "alerts": [], "drift_excess": None}
        problems = E.regressions({}, {"drift": E.compact("drift", summary)})
        self.assertEqual(len(problems), 1)
        self.assertIn("算不出向量", problems[0])
        for fine in ("gpu", "cpu", None):  # 第一次凍結基準沒有向量是正常的
            self.assertEqual(E.regressions({}, {"drift": E.compact("drift", {**summary, "embed": fine})}), [])


def cut_reply(*_args, **_kwargs):
    """想到上限、答案一個字都還沒寫。"""
    return {"message": {"content": ""}, "finish_reason": "length"}


class L03CutIsNotNothing(unittest.TestCase):
    """回答沒寫完＝失敗，不是「沒有新的」；失敗的那一組下一晚從那裡重做。"""

    MEMS = [{"id": f"m{n}", "content": f"自編的第 {n} 條記憶", "updated_at": n} for n in range(12)]

    def test_alias_night_fails_instead_of_reporting_zero(self):
        db = sqlite3.connect(":memory:")
        room = []

        async def choice(_owner, _model, _system, _payload, max_tokens, *_rest):
            room.append(max_tokens)
            return cut_reply()

        with mock.patch.object(line_memreuse, "on", lambda key: key == "alias_suggest"), \
                mock.patch.object(xl_quick, "_housekeeping_choice", choice), self.assertRaises(ValueError):
            asyncio.run(line_aliases.nightly(SimpleNamespace(db=db), None, self.MEMS, NOW))
        self.assertGreaterEqual(room[0], 16000)

    def test_scan_report_says_failed(self):
        db = sqlite3.connect(":memory:")
        db.executescript(line_nightly.SCHEMA)
        report = {}
        with mock.patch.object(xl_quick, "_housekeeping_choice", mock.AsyncMock(side_effect=cut_reply)):
            asyncio.run(line_nightly._scan(SimpleNamespace(db=db), None, self.MEMS, {m["id"] for m in self.MEMS}, NOW, report))
        self.assertEqual(report["contradictions"], "failed:ValueError")

    def test_the_unfinished_group_is_first_tomorrow(self):
        db = sqlite3.connect(":memory:")
        good = {"message": {"content": '{"pairs":[{"a":1,"b":2,"why":"不一樣"}]}'}, "finish_reason": "stop"}
        asked = []

        def night(replies):
            async def choice(_owner, _model, _system, payload, *_rest):
                asked.append(tuple(m["content"] for m in payload["memories"]))
                return replies.pop(0)
            with mock.patch.object(xl_quick, "_housekeeping_choice", choice):
                return asyncio.run(line_nightly.scan_contradictions(None, self.MEMS, limit=6, db=db, max_calls=3, max_tokens=0))

        found = night([good, cut_reply()])
        self.assertEqual(len(found), 1)  # 第一組做完的照記
        unfinished = asked[-1]
        night([good, good, good])
        self.assertEqual(asked[2], unfinished)

    def test_nothing_to_compare_is_not_asked(self):
        ask = mock.AsyncMock(side_effect=AssertionError("asked"))
        with mock.patch.object(xl_quick, "_housekeeping_choice", ask):
            self.assertEqual(asyncio.run(line_nightly.scan_contradictions(None, self.MEMS[:1])), [])


class FakeWorker(line_embed.Embedder):
    """不開真的程序；一批超過 slow 條就逾時（一條約 0.1 秒，1,750 條要一百多秒）。"""

    def __init__(self, slow=100):
        super().__init__()
        self.slow, self.batches, self.broken = slow, [], False

    def available(self):
        return self.down_until <= time.time()

    def start(self):
        return None

    def _post(self, texts):
        self.batches.append(len(texts))
        if self.broken or len(texts) > self.slow:
            raise TimeoutError("embed server silent")
        return [[1.0, float(len(t) % 7)] + [0.0] * (line_embed.DIM - 2) for t in texts]


class L04EmbedTimeouts(unittest.TestCase):
    """大半的記憶沒有向量時，一次送完會逾時、一條都沒存；要分批、每批存一次。"""

    def setUp(self):
        self.addCleanup(line_embed.TROUBLE.clear)
        self.worker = FakeWorker()
        self.ctx = line_context.LineContext(":memory:", embedder=self.worker)
        self.addCleanup(self.ctx.db.close)
        self.memories = [{"id": f"m{n}", "content": f"自編的第 {n} 條記憶"} for n in range(300)]

    def saved(self):
        return self.ctx.db.execute("SELECT COUNT(*) FROM mem_vec").fetchone()[0]

    def test_many_missing_vectors_are_done_in_small_batches(self):
        self.assertEqual(len(self.ctx._passage_vectors(self.memories) or {}), 300)
        self.assertLessEqual(max(self.worker.batches), 32)
        self.assertEqual(self.saved(), 300)

    def test_what_was_done_stays_when_it_breaks_half_way(self):
        real = self.worker._post

        def third_fails(texts):
            if sum(self.worker.batches) == 64:
                raise TimeoutError
            return real(texts)

        with mock.patch.object(self.worker, "_post", third_fails):
            self.assertIsNone(self.ctx._passage_vectors(self.memories))
        self.assertEqual(self.saved(), 64)
        self.worker.down_until = 0
        self.assertEqual(len(self.ctx._passage_vectors(self.memories)), 300)
        self.assertEqual(sum(self.worker.batches), 300)  # 只補剩下的

    def test_daytime_call_gives_up_on_time_but_keeps_going_next_time(self):
        with mock.patch.object(line_embed, "TIMEOUT", -1):
            self.assertIsNone(self.ctx._passage_vectors(self.memories))
            self.assertEqual(self.saved(), 32)
            self.assertIsNone(self.ctx._passage_vectors(self.memories))
        self.assertEqual(self.saved(), 64)

    def test_first_miss_pauses_briefly_second_one_long(self):
        self.worker.broken = True
        self.assertIsNone(self.worker.embed(["一"]))
        self.assertLessEqual(self.worker.down_until - time.time(), 30)
        self.worker.down_until = 0
        self.assertIsNone(self.worker.embed(["一"]))
        self.assertGreater(self.worker.down_until - time.time(), 30)
        self.worker.down_until, self.worker.broken = 0, False
        self.assertTrue(self.worker.embed(["一"]))
        self.worker.broken = True
        self.worker.embed(["一"])
        self.assertLessEqual(self.worker.down_until - time.time(), 30)  # 好過一次就重新算

    def test_night_fills_everything_without_blocking_her(self):
        ticks = []

        async def night():
            async def beat():
                while True:
                    ticks.append(1)
                    await asyncio.sleep(0)
            other = asyncio.create_task(beat())
            try:
                return await self.ctx.fill_vectors(self.memories)
            finally:
                other.cancel()

        with mock.patch.object(line_embed, "TIMEOUT", -1):  # 夜裡不限時間
            self.assertEqual(len(asyncio.run(night())), 300)
        self.assertGreater(len(ticks), 5)

    def test_night_waits_out_a_busy_spell(self):
        """中途逾時一次：等一下從那一批接著算，不是整晚作廢。"""
        real, calls = self.ctx.embedder.embed, []

        def shaky(texts, kind="passage"):
            calls.append(len(texts))
            return None if len(calls) == 3 else real(texts, kind)

        with mock.patch.object(self.ctx.embedder, "embed", shaky), mock.patch.object(line_context, "FILL_WAIT", 0.01):
            got = asyncio.run(self.ctx.fill_vectors(self.memories))
        self.assertEqual(len(got), 300)
        self.assertEqual(self.saved(), 300)

    def test_night_pairs_are_really_found(self):
        self.memories[1]["content"] = self.memories[0]["content"] + "。"  # 同一句，只差句號
        report = asyncio.run(xl_tidy.nightly(self.ctx, self.memories, NOW))
        self.assertIs(report["vectors"], True)
        self.assertEqual(self.saved(), 300)

    def test_pairs_found_by_meaning_stay_when_vectors_fail(self):
        db = self.ctx.db
        xl_tidy.ensure(db)
        with db:
            for old, new, origin in (("m1", "m2", "version"), ("m3", "m4", "duplicate")):
                db.execute("INSERT INTO tidy_pairs (old_id, new_id, digest, origin, cos, unlike, first_at) VALUES (?, ?, '', ?, 0.9, 0, 1)",
                           (old, new, origin))
        self.worker.broken = True
        with mock.patch.object(line_context, "FILL_PATIENCE", 0):
            report = asyncio.run(xl_tidy.nightly(self.ctx, self.memories, NOW))
        self.assertIs(report["vectors"], False)
        self.assertEqual([r[0] for r in db.execute("SELECT origin FROM tidy_pairs")], ["version"])


class L05OtherNamesInChat(unittest.TestCase):
    """一般聊天找記憶（xl_host 每輪那一步）也看稱呼對照表。"""

    POOL = [{"id": "cat", "content": "他的橘貓麻糬最喜歡曬太陽", "updated_at": 1}, {"id": "job", "content": "他在民雄上班", "updated_at": 2},
            {"id": "boss", "content": "主管老王很愛臨時改需求", "updated_at": 3}]

    def setUp(self):
        self.db = care_db()
        line_inner.set_setting(self.db, "owner", "mr_alias", "麻糬、胖橘\n老王、王經理")
        line_inner.set_setting(self.db, "owner", "mr_sw_alias", "on")
        self.host = SimpleNamespace(db=self.db, life_owner="owner", clock=lambda: NOW, recall_sem=None, cfg=lambda _n: "on",
                                    recall_think=recall_fake.remembers, stats={})

    def found(self, text):
        with mock.patch.object(xl_host, "_recall_pool", lambda _host: self.POOL):
            return xl_host._recall_lead(self.host, text)[1]

    def test_another_name_finds_it(self):
        self.assertEqual(self.found("胖橘今天又打翻水杯"), ["cat"])
        self.assertEqual(self.found("王經理今天好兇"), ["boss"])

    def test_nothing_extra_comes_along(self):
        for text in ("今天好熱", "橘子好甜", "那隻貓好可愛"):  # 沒提到對照表裡的任何叫法
            self.assertEqual(self.found(text), [], text)

    def test_switch_off_means_off_at_once(self):
        line_inner.set_setting(self.db, "owner", "mr_sw_alias", "off")
        self.assertEqual(self.found("胖橘今天又打翻水杯"), [])


class L06NightReportNumbers(unittest.TestCase):
    """「守門」讀的表早就沒人寫，改讀現在的守門紀錄；「回憶檢查」沒有來源，拿掉。"""

    def night(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        log = Path(folder.name) / "events.jsonl"
        now = time.time()
        ctx = line_context.LineContext(":memory:", embedder=False)
        self.addCleanup(ctx.db.close)
        with mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": str(log)}):
            guard_events.note("SITE_WALL", "x", "log", count=2, now=now - 60)
            guard_events.note("SITE_WALL", "x", "log", now=now - 90)
            guard_events.note("LEAK_TOOL_ID", "x", "block", now=now - 3 * 86400)  # 三天前的不算
            with open(log, "a", encoding="utf-8") as fh:
                fh.write('{"ts": "寫到一半')
            web = SimpleNamespace(call=mock.AsyncMock(return_value=[]))
            report = asyncio.run(line_nightly.run(ctx, web, now, manual=True))
        self.assertNotIn("recall_24h", report)
        return report

    def test_counts_come_from_the_current_log(self):
        self.assertEqual(self.night()["guard_24h"], {"SITE_WALL": 3})


class L08HerWordsAreNotSettings(unittest.TestCase):
    """她最後一句以前被當成「設定」寫，連帶進了設定變更紀錄和自我改變帳。"""

    def test_nothing_she_said_reaches_the_setting_logs(self):
        db = care_db()
        line_inner.set_setting(db, "u", "selfmem", "on")
        before = "\n".join(db.iterdump())
        line_inner.after_turn(db, "u", "晚安", "自編的一句晚安話")
        self.assertNotIn("自編的一句晚安話", "\n".join(db.iterdump()))
        self.assertEqual(before.count("inner_settings_log"), "\n".join(db.iterdump()).count("inner_settings_log"))


class L09LateModulesAreLogged(unittest.TestCase):
    """啟動之後才載入的模組（她醒來的流程）也要寫進 line-app.log，一行只寫一次。"""

    NAMES = ("line_left1late", "line_left1late.part", "xl_left1late.part", "httpx_left1late")

    def test_a_logger_made_after_startup_is_wired(self):
        import app  # noqa: PLC0415
        seen = []

        class Keep(logging.Handler):
            def emit(self, record):
                seen.append((record.name, record.getMessage()))

        manager = logging.Logger.manager
        saved = manager.loggerClass
        self.addCleanup(lambda: [manager.loggerDict.pop(n, None) for n in (*self.NAMES, "xl_left1late")])
        self.addCleanup(lambda: setattr(manager, "loggerClass", saved))
        app.wire_late_loggers(Keep())
        for name in self.NAMES:
            logging.getLogger(name).info("醒來")
        self.assertEqual(seen, [(name, "醒來") for name in self.NAMES[:3]])


class L10NoRemovedList(unittest.TestCase):
    """Open WebUI 拆掉後，每次同步還去問「封存的對話」清單，每次都失敗一行警告。"""

    def test_only_the_lists_that_exist_are_asked(self):
        asked = []

        async def call(method, path, **_kw):
            asked.append(path)
            return []

        ctx = line_context.LineContext(":memory:", embedder=False)
        self.addCleanup(ctx.db.close)
        asyncio.run(ctx._sync(SimpleNamespace(online=True, call=call)))
        self.assertEqual([p for p in asked if "archived" in p], [])
        self.assertTrue(asked)


class L11SettingsSayWhatTheyDo(unittest.TestCase):
    """沒作用的「段名說明」開關拿掉；標了適用範圍的設定都真的在，頁面上也寫得出來。"""

    def test_the_dead_switch_is_gone_everywhere(self):
        for path in BRIDGE.glob("*.py"):
            self.assertNotIn("persona_seg_note", path.read_text(encoding="utf-8"), path.name)

    def test_every_marked_setting_exists_and_says_so_on_the_page(self):
        import line_control_page  # noqa: PLC0415
        import settings_doc  # noqa: PLC0415
        self.assertEqual(sorted(set(settings_doc.SCOPE) - set(settings_doc.ROWS)), [])
        self.assertEqual(len(settings_doc.SCOPE), 39)
        self.assertNotIn("memreuse_sw_alias", settings_doc.SCOPE)
        page = line_control_page.PAGE
        self.assertIn("const SETTINGS_SCOPE=", page)
        self.assertIn(settings_doc.UNUSED, page)


class L12OnlyServicesWriteTheGuardLog(unittest.TestCase):
    """評測直接叫 send_guards，不能混進正式的守門紀錄。只有正式服務寫那個檔。"""

    def path_when_running(self, main):
        module = SimpleNamespace() if main is None else SimpleNamespace(__file__=str(main))
        env = {k: v for k, v in os.environ.items() if k != "GUARD_EVENTS_LOG"}
        with mock.patch.dict(sys.modules, {"__main__": module}), mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(guard_events.testmode, "under_tests", return_value=False):
            return guard_events._path(NOW)

    def test_evals_and_scratch_scripts_do_not_write(self):
        for main in (BRIDGE.parent / "evals" / "session_eval.py", BRIDGE.parents[1] / "runtime" / "tests" / "X" / "lab.py",
                     Path(tempfile.gettempdir()) / "try.py", None):
            self.assertIsNone(self.path_when_running(main), str(main))

    def test_every_real_service_still_writes(self):
        for main in (BRIDGE / "xl_host.py", BRIDGE / "dsh_service.py", BRIDGE / "mylog_mcp.py", BRIDGE / "webread_mcp.py"):
            self.assertIsNotNone(self.path_when_running(main), str(main))

    def test_the_bridge_as_it_is_really_started_writes(self):
        """Line.ps1 的 `python -m uvicorn app:app`：真的用 uvicorn 開，載入時印出路徑就結束，不佔埠、不寫檔。"""
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "left1probe.py").write_text(
                f"import os, sys\nsys.path.insert(0, {str(BRIDGE)!r})\nimport guard_events\n"
                "print(guard_events._path(0), flush=True)\nos._exit(0)\n", encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k != "GUARD_EVENTS_LOG"}
            out = subprocess.run([sys.executable, "-X", "utf8", "-m", "uvicorn", "left1probe:app", "--app-dir", folder],
                                 env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertIn("guard-events", out.stdout, out.stderr[-500:])


class L13ReviewListClosesItself(unittest.TestCase):
    """體檢清單只在記憶不見時才收，規則改過、內容改短之後的舊列一直掛著。"""

    def setUp(self):
        self.ctx = line_context.LineContext(":memory:", embedder=False)
        self.addCleanup(self.ctx.db.close)
        long = "字" * (line_nightly.LONG_CHARS + 1)
        self.memories = [{"id": "a", "content": "他的貓叫麻糬"}, {"id": "b", "content": "這條改短了"},
                         {"id": "c", "content": long}, {"id": "d", "content": "密碼：hunter2hunter2"}]
        with self.ctx.db:
            for kind, ids in (("secret", ["a"]), ("too_long", ["b"]), ("too_long", ["c"]), ("secret", ["d"]), ("duplicate", ["a", "b"]),
                              ("contradiction", ["a", "c"])):
                self.ctx.db.execute("INSERT INTO memory_review (ts, kind, ids, note) VALUES (1, ?, ?, '')", (kind, json.dumps(ids)))

    def scan(self):
        report = {}
        asyncio.run(line_nightly._scan(self.ctx, None, self.memories, {m["id"] for m in self.memories}, NOW, report, ask=False))
        return report, {(kind, *json.loads(ids)): status for kind, ids, status in
                        self.ctx.db.execute("SELECT kind, ids, status FROM memory_review")}

    def test_only_what_no_longer_holds_is_closed(self):
        report, rows = self.scan()
        self.assertEqual(rows, {("secret", "a"): "cleared", ("too_long", "b"): "cleared", ("too_long", "c"): "open", ("secret", "d"): "open",
                                ("duplicate", "a", "b"): "open", ("contradiction", "a", "c"): "open"})
        self.assertEqual(report["review_settled"], 2)

    def test_it_opens_again_when_it_holds_again(self):
        self.scan()
        self.memories[1]["content"] = "字" * (line_nightly.LONG_CHARS + 5)
        self.assertEqual(self.scan()[1][("too_long", "b")], "open")


if __name__ == "__main__":
    unittest.main()

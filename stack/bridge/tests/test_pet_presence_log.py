"""桌寵狀態切換紀錄（事後查得到）。
用假的 probe 結果跑 Tracker，驗紀錄內容（不記標題、不記訊息內容）、2 MB 輪替只留一份舊檔、寫檔失敗不中斷，
以及 pet_presence_report.py 的判定（找不到這支工具就跳過那一組）。"""
import asyncio
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_pet_presence as P  # noqa: E402
import line_pet_worker as W  # noqa: E402

MIN = 60
NOW = 1_800_000_000.0
SECRET_TITLE = "網銀登入 - 私人帳號"


def cfg(**over):
    base = {name: spec[2] for name, spec in P.SETTINGS.items()}
    base |= {name: [x.strip().lower() for x in spec[1].splitlines() if x.strip()] for name, spec in P.LISTS.items()}
    base.update(over)
    return base


def seen(idle=0, app="code.exe", locked=False, fullscreen=False, title=SECRET_TITLE):
    return {"idle": idle, "app": app, "title": title, "locked": locked, "saver": False, "fullscreen": fullscreen}


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


class Client:
    """假 dsh-pet：broadcast 記下來；fail=True 時丟例外。"""

    def __init__(self, fail=False):
        self.fail, self.sent = fail, []
        self.info, self.status = {"port": 1}, {}

    def broadcast(self, text, ms):
        if self.fail:
            raise OSError("down")
        self.sent.append(text)
        return {"ok": True}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="petlog_"))
        self.path = self.dir / "pet" / "presence_log.jsonl"
        P._log_warned.clear()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def scenario(tracker, c=None):
    """四種情境照順序跑一遍：在用 → 離開 20 分（閒置）→ 鎖螢幕 → 回來 → 全螢幕影片 → 回來 → 只用手機傳 LINE。"""
    c = c or cfg()
    t = NOW
    steps = [
        (seen(idle=5), None),                       # active/input
        (seen(idle=16 * MIN), None),                # away/idle（離開 20 分的第 16 分）
        (seen(idle=20 * MIN, locked=True), None),   # away/locked（狀態不變、原因變）
        (seen(idle=3), None),                       # active/input
        (seen(idle=600, app="vlc.exe", fullscreen=True), None),  # nearby/fullscreen
        (seen(idle=5, app="chrome.exe"), None),     # active/input
        (seen(idle=6 * MIN, app="chrome.exe"), "line"),  # away/phone：剛用手機傳 LINE
    ]
    for probe, line in steps:
        t += 30
        tracker.update(c, probe, t, last_line=(t - 60) if line else None)
    return t


class TrackerLogTest(Base):
    def test_state_rows_have_fields_and_no_title(self):
        tracker = P.Tracker(self.path)
        scenario(tracker)
        got = rows(self.path)
        self.assertTrue(all(r["event"] == "state" for r in got))
        pairs = [(r["from"], r["to"], r["reason"]) for r in got]
        self.assertEqual(pairs, [
            ("nearby", "active", "input"), ("active", "away", "idle"), ("away", "away", "locked"),
            ("away", "active", "input"), ("active", "nearby", "fullscreen"), ("nearby", "active", "input"),
            ("active", "away", "phone")])
        first = got[0]
        for key in ("ts", "at", "from", "to", "reason", "prev_reason", "app", "fullscreen", "idle", "idle_min"):
            self.assertIn(key, first)
        self.assertEqual(first["app"], "code.exe")
        self.assertEqual(got[1]["idle"], 16 * MIN)
        self.assertEqual(got[1]["idle_min"], 15)
        self.assertTrue(got[4]["fullscreen"])
        self.assertEqual(got[4]["app"], "vlc.exe")
        self.assertRegex(first["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("title", raw)
        self.assertNotIn("網銀", raw)

    def test_no_row_when_nothing_changes(self):
        tracker = P.Tracker(self.path)
        for i in range(5):
            tracker.update(cfg(), seen(idle=5), NOW + i * 30)
        self.assertEqual(len(rows(self.path)), 1)

    def test_app_respects_never_list_and_apps_off(self):
        tracker = P.Tracker(self.path)
        tracker.update(cfg(never=["secret.exe"]), seen(idle=5, app="secret.exe"), NOW)
        tracker.update(cfg(apps="off"), seen(idle=16 * MIN, app="code.exe"), NOW + 30)
        got = rows(self.path)
        self.assertEqual([r["app"] for r in got], ["", ""])

    def test_disabled_when_path_false(self):
        tracker = P.Tracker(False)
        tracker.update(cfg(), seen(idle=5), NOW)
        self.assertIsNone(tracker.log_path)
        self.assertFalse(self.path.exists())


class DefaultPathTest(unittest.TestCase):
    def test_tests_never_touch_real_log(self):
        with mock.patch.dict(os.environ, {P.LOG_ENV: ""}):
            self.assertIsNone(P.default_log_path())  # 跑單元測試時
            self.assertIsNone(P.Tracker().log_path)

    def test_env_override_and_off(self):
        with mock.patch.dict(os.environ, {P.LOG_ENV: "C:/x/y.jsonl"}):
            self.assertEqual(P.default_log_path(), Path("C:/x/y.jsonl"))
        with mock.patch.dict(os.environ, {P.LOG_ENV: "off"}):
            self.assertIsNone(P.default_log_path())

    def test_production_default_is_runtime_pet(self):
        with mock.patch.dict(os.environ, {P.LOG_ENV: ""}), mock.patch.object(P.testmode, "under_tests", return_value=False):
            self.assertEqual(P.default_log_path(), P.LOG_PATH)
        self.assertEqual(P.LOG_PATH.parts[-3:], ("runtime", "pet", "presence_log.jsonl"))


class RotateTest(Base):
    def test_rotates_over_limit_and_keeps_one_old(self):
        for i in range(400):
            self.assertTrue(P.log_event(self.path, "state", NOW + i, max_bytes=4000, n=i, pad="x" * 40))
        old = self.path.with_name(self.path.name + ".1")
        self.assertTrue(old.exists())
        self.assertLessEqual(self.path.stat().st_size, 4000)
        self.assertLessEqual(old.stat().st_size, 4000)
        files = sorted(p.name for p in self.path.parent.iterdir())
        self.assertEqual(files, ["presence_log.jsonl", "presence_log.jsonl.1"])
        newest = rows(self.path)[-1]["n"]
        self.assertEqual(newest, 399)
        self.assertEqual(rows(old)[-1]["n"] + 1, rows(self.path)[0]["n"])  # 接得起來，沒掉行

    def test_default_limit_is_2mb(self):
        self.assertEqual(P.LOG_MAX_BYTES, 2 * 1024 * 1024)


class WriteFailTest(Base):
    def test_failure_is_swallowed_with_one_warning(self):
        blocker = self.dir / "file"
        blocker.write_text("x", encoding="utf-8")
        bad = blocker / "sub" / "presence_log.jsonl"  # 上層是檔案：一定寫不進去
        tracker = P.Tracker(bad)
        with self.assertLogs("line_pet_presence", level="WARNING") as logs:
            events = []
            events += tracker.update(cfg(), seen(idle=5), NOW)
            events += tracker.update(cfg(), seen(idle=16 * MIN), NOW + 30)
            events += tracker.update(cfg(), seen(idle=3), NOW + 60)
        self.assertEqual(tracker.state, "active")
        self.assertIn(("sleep", None), events)
        self.assertIn(("wake", None), events)
        self.assertEqual(len(logs.output), 1)  # 只記一行
        self.assertNotIn(str(self.dir), logs.output[0])

    def test_runtime_bubble_survives_log_failure(self):
        blocker = self.dir / "file"
        blocker.write_text("x", encoding="utf-8")
        rt = W.PetRuntime(None, lambda: "U1", client=Client(), presence_log=blocker / "x.jsonl", clock=lambda: NOW)
        with self.assertLogs("line_pet_presence", level="WARNING"):
            result = asyncio.run(rt.say("嗨", 1000, "proactive"))
        self.assertEqual(result, {"ok": True})
        self.assertEqual(rt.client.sent, ["嗨"])


class RuntimeMarkTest(Base):
    def make(self, client=None, **kw):
        clock = {"t": NOW}
        rt = W.PetRuntime(None, lambda: "U1", client=client or Client(), presence_log=self.path,
                          clock=lambda: clock["t"], **kw)
        return rt, clock

    def test_bubble_row_has_state_and_fullscreen_but_no_text(self):
        rt, clock = self.make()
        rt.tracker.update(cfg(), seen(idle=600, app="vlc.exe", fullscreen=True), NOW)
        asyncio.run(rt.say("今天好冷喔", 1000, "proactive"))
        last = rows(self.path)[-1]
        self.assertEqual(last["event"], "bubble")
        self.assertEqual((last["src"], last["state"], last["reason"], last["fullscreen"], last["ok"]),
                         ("proactive", "nearby", "fullscreen", True, True))
        self.assertNotIn("好冷", self.path.read_text(encoding="utf-8"))

    def test_broadcast_error_still_logged_and_raised(self):
        rt, _ = self.make(Client(fail=True))
        with self.assertRaises(OSError):
            asyncio.run(rt.say("x", 1000, "hint"))
        last = rows(self.path)[-1]
        self.assertEqual((last["event"], last["src"], last["ok"]), ("bubble", "hint", False))

    def test_hint_thinking_logs_hint(self):
        rt, _ = self.make()

        async def go():
            job = asyncio.ensure_future(asyncio.sleep(1))
            with mock.patch.object(W.presence, "setting", return_value="on"):
                shown = await rt.hint_thinking(job, after=0.01)
            job.cancel()
            return shown
        self.assertTrue(asyncio.run(go()))
        self.assertEqual(rows(self.path)[-1]["src"], "hint")

    def test_input_window_logged_as_show(self):
        rt, _ = self.make(opener=lambda: True)
        self.assertEqual(asyncio.run(rt.on_menu(W.TALK)), "talk")
        last = rows(self.path)[-1]
        self.assertEqual((last["event"], last["what"], last["ok"]), ("show", "input", True))
        self.assertIn("fullscreen", last)


def _find_report():
    for parent in Path(__file__).resolve().parents:
        tool = parent / "dev" / "tools" / "pet_presence_report.py"
        if tool.exists():
            return tool
    return None


REPORT = _find_report()


@unittest.skipUnless(REPORT, "沒有 pet_presence_report.py（整理桌寵紀錄的小工具，另外放）")
class ReportTest(Base):
    def main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = self.R.main(list(args))
        self.out = out.getvalue()
        return code

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("pet_presence_report", REPORT)
        cls.R = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.R)

    def build_good(self):
        tracker = P.Tracker(self.path)
        rt = W.PetRuntime(None, lambda: "U1", client=Client(), presence_log=self.path, clock=lambda: NOW)
        rt.tracker = tracker
        end = scenario(tracker)
        return rt, end

    def test_good_log_all_pass(self):
        _, end = self.build_good()
        rows_, bad, files = self.R.read_rows(self.path)
        result = self.R.analyze(rows_, end + 60, 7)
        for name in ("locked", "idle", "fullscreen", "phone"):
            box = result["scenarios"][name]
            self.assertEqual((box["count"], box["ok"], box["bad"]), (1, 1, 0), name)
        self.assertTrue(result["ok"])
        self.assertEqual(result["fullscreen"]["periods"], 1)
        self.assertEqual(result["fullscreen"]["auto"], 0)
        self.assertEqual(self.main("--log", str(self.path), "--now", str(end + 60)), 0)

    def test_bubble_during_fullscreen_is_flagged(self):
        tracker = P.Tracker(self.path)
        clock = {"t": NOW}
        rt = W.PetRuntime(None, lambda: "U1", client=Client(), presence_log=self.path, clock=lambda: clock["t"])
        rt.tracker = tracker
        tracker.update(cfg(), seen(idle=5), NOW)
        tracker.update(cfg(), seen(idle=600, app="vlc.exe", fullscreen=True), NOW + 30)
        clock["t"] = NOW + 600
        asyncio.run(rt.say("自己冒的", 1000, "proactive"))  # 不該出現
        clock["t"] = NOW + 700
        asyncio.run(rt.say("回他", 1000, "reply"))  # 他叫的：只列出
        rt.note_show("start", True)
        tracker.update(cfg(), seen(idle=5), NOW + 31 * MIN + 30)
        rows_, _, _ = self.R.read_rows(self.path)
        result = self.R.analyze(rows_, NOW + 40 * MIN, 7)
        fs = result["fullscreen"]
        self.assertEqual((fs["periods"], fs["auto"], fs["user"]), (1, 2, 1))
        self.assertEqual(fs["longest_min"], 31.0)
        box = result["scenarios"]["fullscreen"]
        self.assertEqual((box["count"], box["bad"]), (1, 1))
        self.assertIn("bubble:proactive", box["items"][0]["problems"][0])
        self.assertFalse(result["ok"])
        text = self.R.render(result, self.path, [str(self.path)], 0)
        self.assertIn("NG", text)
        self.assertIn("有不符", text)

    def test_wrong_state_and_short_idle_flagged(self):
        for row in ({"event": "state", "from": "active", "to": "nearby", "reason": "locked"},
                    {"event": "state", "from": "active", "to": "away", "reason": "idle", "idle": 300, "idle_min": 15},
                    {"event": "state", "from": "active", "to": "active", "reason": "phone"},
                    {"event": "state", "from": "active", "to": "away", "reason": "fullscreen"}):
            P.log_event(self.path, row.pop("event"), NOW, **row)
        P.log_event(self.path, "state", NOW - 30 * 86400, **{"from": "a", "to": "b", "reason": "locked"})  # 太舊
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write("{壞掉的一行\n")
        rows_, bad, _ = self.R.read_rows(self.path)
        self.assertEqual(bad, 1)
        result = self.R.analyze(rows_, NOW + 60, 7)
        for name in ("locked", "idle", "fullscreen", "phone"):
            self.assertEqual(result["scenarios"][name]["bad"], 1, name)
        self.assertIn("idle_min", result["scenarios"]["idle"]["items"][0]["problems"][0])
        self.assertEqual(self.main("--log", str(self.path), "--now", str(NOW + 60)), 1)

    def test_reads_rotated_file_and_missing_log(self):
        P.log_event(self.path, "state", NOW, **{"from": "active", "to": "away", "reason": "locked"})
        os.replace(self.path, self.path.with_name(self.path.name + ".1"))
        P.log_event(self.path, "state", NOW + 60, **{"from": "away", "to": "away", "reason": "idle",
                                                     "idle": 1200, "idle_min": 15})
        rows_, _, files = self.R.read_rows(self.path)
        self.assertEqual(len(files), 2)
        self.assertEqual([r["reason"] for r in rows_], ["locked", "idle"])
        self.assertEqual(self.main("--log", str(self.dir / "nope.jsonl")), 2)


if __name__ == "__main__":
    unittest.main()

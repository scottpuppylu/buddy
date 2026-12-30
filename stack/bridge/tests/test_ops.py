"""不連網、不連 Open WebUI、不讀正式資料。"""
import asyncio
import importlib.util
import logging
import socket
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
for _path in (BRIDGE, BRIDGE / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import app  # noqa: E402
import deep_dsh  # noqa: E402
import test_dsh_service  # noqa: E402,F401  # 先裝好 deepseek_harness 替身，dsh_service 才載得進來
import dsh_service  # noqa: E402
import line_care  # noqa: E402
import line_evals as E  # noqa: E402
import line_feedback  # noqa: E402
import line_guard as G  # noqa: E402
import line_usage  # noqa: E402
import line_web_panel  # noqa: E402
import web_boost  # noqa: E402
import xl_base  # noqa: E402


SUITES = {"search": ("a.py", "搜尋查證"), "persona": ("b.py", "個性"), "longmem": ("c.py", "長期記憶"), "drift": ("d.py", "人格漂移")}


def run(coro):
    return asyncio.run(coro)


class ServiceIdentityTests(unittest.TestCase):
    """深查只認得自己的 DSH 服務，同埠是別的東西就不用。"""

    def test_deep_only_when_our_service_has_a_free_deep_profile(self):
        def health(status):
            with mock.patch.object(deep_dsh.Dsh, "health", mock.AsyncMock(return_value=status)):
                return run(deep_dsh.available(None))

        def ours(**deep):
            return {"ok": True, "service": "dsh", "onebrain": {"profiles": {"deep": {"has_key": True, "busy": False, **deep}}}}
        self.assertTrue(health(ours()))
        self.assertTrue(health({**ours(), "busy": True}))  # 她正在跟他聊天，不影響深查
        self.assertFalse(health(ours(busy=True)))
        self.assertFalse(health(ours(has_key=False)))
        self.assertFalse(health({**ours(), "service": "tts"}))
        self.assertFalse(health({"ok": True, "loaded": True}))  # 舊 TTS 的 health
        self.assertFalse(health({"ok": True, "service": "dsh"}))  # 沒帶權杖只看得到公開欄位

    def test_dsh_health_names_itself(self):
        self.assertEqual(dsh_service.SERVICE_NAME, "dsh")


class FeedbackTests(unittest.TestCase):
    """先 👎 再 👍，晚到的「為什麼」不能把評分改回 👎。"""

    def test_late_reason_keeps_the_newer_rating(self):
        db = sqlite3.connect(":memory:")
        fid = line_feedback.record(db, "u1", "問", "答")
        line_feedback.handle(db, "u1", f"/fb down {fid}")
        line_feedback.handle(db, "u1", f"/fb up {fid}")
        line_feedback.handle(db, "u1", f"/fb why {fid} 太長了")
        self.assertEqual(db.execute("SELECT rating, reason FROM feedback WHERE id=?", (fid,)).fetchone(), (1, None))

    def test_reason_still_saved_on_a_thumbs_down(self):
        db = sqlite3.connect(":memory:")
        fid = line_feedback.record(db, "u1", "問", "答")
        line_feedback.handle(db, "u1", f"/fb down {fid}")
        line_feedback.handle(db, "u1", f"/fb why {fid} 太長了")
        self.assertEqual(db.execute("SELECT rating, reason FROM feedback WHERE id=?", (fid,)).fetchone(),
                         (-1, "太長了"))


class LookupPastTests(unittest.TestCase):
    """查資料的回合也檢查「你上次…」；一般事實句不碰；來源正文算證據。"""

    def test_personal_past_is_recorded_and_sent_as_is(self):
        text = "你上次說想去北海道看雪。台灣以前的失業率比較高。"
        report = G.past_report(text, personal_only=True)
        self.assertEqual([kind for kind, s in report if "北海道" in s], ["drop"])
        self.assertFalse([s for _kind, s in report if "失業率" in s])
        with mock.patch.object(G, "PAST_MODE", "log"):
            self.assertEqual(xl_base.send_guards(text, lookup=True), text)  # 她的話不改


class VoiceNumberTests(unittest.TestCase):
    """語音校對不能改日期和數字。"""

    def test_keeps_numbers(self):
        self.assertFalse(app.keeps_numbers("明天8日八點開會", "明天9日九點開會"))
        self.assertTrue(app.keeps_numbers("明天發點開會", "明天八點開會"))
        self.assertTrue(app.keeps_numbers("两万块", "兩萬塊"))
        self.assertFalse(app.keeps_numbers("體重3.5公斤", "體重35公斤"))
        self.assertTrue(app.keeps_numbers("11/20 下午3:30", "11/20 下午3:30。"))

    def test_polish_falls_back_to_original(self):
        with mock.patch.object(app.xl_quick, "ask_text", mock.AsyncMock(return_value="明天9日九點開會")):
            self.assertEqual(run(app.polish_transcript(types.SimpleNamespace(model="m"), "明天8日八點開會")), "明天8日八點開會")
        with mock.patch.object(app.xl_quick, "ask_text", mock.AsyncMock(return_value="明天八點開會")):
            self.assertEqual(run(app.polish_transcript(types.SimpleNamespace(model="m"), "明天發點開會")), "明天八點開會")


@mock.patch.object(E, "SUITES", SUITES)  # 考題不公開，沒有的版本這張表是空的；這裡測的是怎麼跑、怎麼比
class EvalSafetyTests(unittest.TestCase):
    """週測的安全欄、零題、缺欄位要告警；沒開跑不記本週；memory_eval 不讀正式記憶。"""

    def test_sanity_flags(self):
        problems = E.regressions(None, {"longmem": {"overall": 0.9, "isolation_ok": False, "answered": 5}})
        self.assertTrue(any("沙盒隔離" in p for p in problems))
        problems = E.sanity("longmem", "長期記憶", {"overall": None, "isolation_ok": True, "answered": 0})
        self.assertTrue(any("一題都沒答到" in p for p in problems))
        self.assertTrue(any("缺欄位" in p and "overall" in p for p in problems))
        self.assertEqual(E.sanity("persona", "小星個性", {"avg_in_character": 4.2, "answered": 8}), [])

    def test_week_marked_only_after_start(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_care.init(db)
        scheduler = types.SimpleNamespace(db=db, deliver=None)
        sunday = datetime(2026, 11, 15, 3, 30)
        old = E.ENABLED
        E.ENABLED = True
        try:
            with mock.patch.object(E, "start", return_value=False):
                self.assertFalse(E.maybe_run(scheduler, "u1", sunday))
            self.assertNotEqual(line_care.mark(db, "eval_week"), f"{sunday:%G-W%V}")
            with mock.patch.object(E, "start", return_value=True):
                self.assertTrue(E.maybe_run(scheduler, "u1", sunday))
            self.assertEqual(line_care.mark(db, "eval_week"), f"{sunday:%G-W%V}")
        finally:
            E.ENABLED = old

class FetchAndLogTests(unittest.TestCase):
    """抓網頁擋本機／內網；log 不寫金鑰。"""

    def test_blocks_local_and_standby_targets(self):
        for url in ("http://127.0.0.1/", "http://10.0.0.5/a", "http://169.254.169.254/latest/meta-data",
                    "http://localhost:8080/", "http://[::1]/", "http://2130706433/", "http://0x7f.1/",
                    "http://printer.local/", "ftp://example.com/", "http://user@example.com/", "file:///c:/x"):
            self.assertFalse(web_boost.public_target(url), url)
        self.assertTrue(web_boost.public_target("https://8.8.8.8/"))

    def test_dns_answer_must_be_public(self):
        def resolve(address):
            return lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
        with mock.patch.object(web_boost.socket, "getaddrinfo", resolve("10.1.2.3")):
            self.assertFalse(web_boost.public_target("https://intranet.example.com/"))
        with mock.patch.object(web_boost.socket, "getaddrinfo", resolve("93.184.216.34")):
            self.assertTrue(web_boost.public_target("https://example.com/"))

    def test_redirect_to_private_address_is_not_followed(self):
        class Boost:
            async def _get(self, url, **kwargs):
                return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"},
                                      request=httpx.Request("GET", url))
        boost = Boost()
        with mock.patch.object(web_boost, "public_target", side_effect=lambda u: "127.0.0.1" not in u):
            self.assertIsNone(run(web_boost.WebBoost._get_public(boost, "https://news.example.com/a")))

    def test_log_filter_masks_secrets(self):
        secret = "S3cr3tValue-abcdefghijklmnop"
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJpZCI6IjEyMzQ1Njc4OTAifQ.abcdefghijklmnopqrstuv"
        guard = app.RedactSecrets()
        guard._secrets, guard._at = [secret], time.time()
        record = logging.LogRecord("t", logging.INFO, __file__, 1, "key=%s token=%s", (secret, jwt), None)
        self.assertTrue(guard.filter(record))
        message = record.getMessage()
        self.assertNotIn(secret, message)
        self.assertNotIn(jwt, message)
        plain = logging.LogRecord("t", logging.INFO, __file__, 1, "turn done %s", (3,), None)
        guard.filter(plain)
        self.assertEqual(plain.getMessage(), "turn done 3")


class UsagePurposeTests(unittest.TestCase):
    """家務呼叫照用途記用量，聊天主流程和自己記的呼叫不重複記；設定頁看得到各用途。"""

    def fake(self):
        context = types.SimpleNamespace(record_usage=mock.Mock())
        return types.SimpleNamespace(context=context), context.record_usage

    def test_decorator_sets_purpose_inside_only(self):
        @line_usage.tagged("memory")
        async def work():
            await asyncio.sleep(0)
            return line_usage.current()
        self.assertEqual(run(work()), "memory")
        self.assertEqual(line_usage.current(), "")

    def test_housekeeping_functions_are_tagged(self):
        for fn, purpose in ((app.polish_transcript, "voice"),):
            self.assertTrue(hasattr(fn, "__wrapped__"), fn.__name__)

    def test_panel_rows(self):
        usage = {"purpose": {"chat": (10, 9000, 1000), "nightly": (2, 30000, 10000), "xyz": (1, 0, 0)}}
        rows = line_web_panel.purpose_rows(usage)
        self.assertEqual(rows[0], ["夜間整理", 2, 40000, 80])
        self.assertEqual(rows[1], ["聊天", 10, 10000, 20])
        self.assertEqual(rows[2][0], "xyz")
        self.assertEqual(line_web_panel.purpose_rows(None), [])


if __name__ == "__main__":
    unittest.main()

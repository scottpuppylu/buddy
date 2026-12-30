"""

- 停 18300：健康警示、大腦燈、看門狗都不出聲；停 xl-host：健康警示和大腦燈都會報。
- 看門狗：拿掉等 Open WebUI 的整段（120 秒、TIMEOUT）；搜尋的虛擬機也不用了，只管 bridge、DSH、xl-host。
全部離線：假 http、假看門狗 log；PowerShell 只跑從腳本取出來的函式，不碰真的程序和服務。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

import line_care
import line_control_status as S
from tests import chat_stub  # noqa: E402
import line_schedule
import xl_host
from test_control_panel import Base
from test_line_care import NOW, CareWeb, Channel, database

ROOT = Path(__file__).resolve().parents[3]
WATCHDOG = ROOT / "LineWatchdog.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")


class CareHealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.token = Path(self.tmp.name) / "host-token.txt"
        self.token.write_text("t" * 40, encoding="utf-8")
        patcher = mock.patch.object(xl_host, "TOKEN_PATH", self.token)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hit = []

    def check(self, down=(), rounds=3, code=503):
        """down：這些埠連不上。回傳 (推給主人的訊息, 壞掉計數)。"""
        db = database()

        def handler(request):
            self.hit.append(request.url.port)
            if request.url.port in down:
                raise httpx.ConnectError("refused")
            if request.url.port == xl_host.DEFAULT_PORT:
                good = request.headers.get("authorization") == "Bearer " + "t" * 40
                return httpx.Response(200 if good else 401, json={"ok": good})
            return httpx.Response(200, json={"status": True})

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                scheduler = line_schedule.Scheduler(db, http, Channel(), CareWeb(), lambda *a: None)
                for _ in range(rounds):
                    await scheduler.care.health(NOW)
                return dict(scheduler.care._health_bad)
        bad = asyncio.run(go())
        return chat_stub.waiting(db), bad

    def test_stopping_18300_is_silent(self):
        pushed, bad = self.check(down=(18300,))
        self.assertEqual(pushed, [])
        self.assertEqual(sum(bad.values()), 0)
        self.assertNotIn(18300, self.hit)
        self.assertNotIn("Open WebUI", bad)

    def test_stopping_xl_host_is_reported_once(self):
        pushed, bad = self.check(down=(15950,), rounds=4)
        self.assertEqual(len(pushed), 1, pushed)
        self.assertIn("xl-host", pushed[0])
        self.assertIn("回不了話", pushed[0])
        self.assertEqual(bad[line_care.BRAIN], 4)

    def test_one_miss_is_not_reported(self):
        self.assertEqual(self.check(down=(15950,), rounds=1)[0], [])

    def test_health_carries_the_token_and_never_leaks_it(self):
        pushed, bad = self.check()
        self.assertEqual((pushed, bad[line_care.BRAIN]), ([], 0))
        self.token.write_text("w" * 40, encoding="utf-8")  # 對不上：她的訊息也送不進去，要報
        pushed, _ = self.check()
        self.assertEqual(len(pushed), 1)
        self.assertNotIn("w" * 40, pushed[0])


class BrainLightTests(Base):
    def setUp(self):
        super().setUp()
        clean = mock.patch.dict(S.claude_search.TROUBLE, clear=True)  # 同一個行程裡別的測試會留下搜尋失敗的紀錄
        clean.start(); self.addCleanup(clean.stop)

    def light(self, fields, bad=None):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.now - 30))
        Path(self.log).write_text(f"{stamp} {fields} action=none\n", encoding="utf-8")
        care = type("Care", (), {"_health_bad": dict(bad or {})})()
        src = self.src()
        src["scheduler"].care = care
        S.reset_cache()
        status = S.collect(self.db, self.webui, "u1", src, now=self.now)
        status = asyncio.run(status)
        return next(x for x in status["lights"] if x["key"] == "brain"), status

    def test_old_owui_field_and_dead_18300_do_not_light_red(self):
        for fields in ("wsl=Running owui=TIMEOUT bridge=OK dsh=OK xlhost=OK",
                       "wsl=Running owui=DOWN bridge=OK dsh=OK",
                       "wsl=Stopped search=DOWN bridge=OK dsh=OK xlhost=OK xlhost-health=ok"):
            light, status = self.light(fields, {"Open WebUI": 9})
            self.assertEqual(light["level"], "ok", (fields, light))
            self.assertNotIn("owui", status["watchdog"]["fields"])

    def test_xl_host_down_lights_red(self):
        for fields in ("xlhost=MISSING", "xlhost=native-missing", "xlhost=check-failed(1)", "xlhost=PORT-BUSY"):
            self.assertEqual(self.light("wsl=Running bridge=OK " + fields)[0]["level"], "bad", fields)
        light, _ = self.light("xlhost=OK", {line_care.BRAIN: 2})
        self.assertEqual(light["level"], "bad")
        self.assertNotIn("Open WebUI", light["text"])

    def test_starting_stuck_or_one_miss_is_amber(self):
        for fields, bad in (("xlhost=STARTING", {}), ("xlhost=OK xlhost-health=stuck", {}),
                            ("xlhost=OK", {line_care.BRAIN: 1})):
            self.assertEqual(self.light(fields, bad)[0]["level"], "warn", fields)

    def test_one_miss_clears_once_she_answers(self):
        """剛打開時那次檢查她還沒起來；之後她好了，燈不用等下一次檢查（10 分鐘）。"""
        for back, level in ((True, "ok"), (False, "warn")):
            with mock.patch.object(S, "brain_back", mock.AsyncMock(return_value=back)):
                self.assertEqual(self.light("xlhost=OK", {line_care.BRAIN: 1})[0]["level"], level)

    def test_unmanaged_or_alert_only_is_not_a_fault(self):
        for fields in ("xlhost=off", "bridge=OK", "xlhost=OK xlhost-health=ok(alert:finish_error)"):
            self.assertEqual(self.light(fields)[0]["level"], "ok", fields)


class WatchdogTextTests(unittest.TestCase):
    def test_no_open_webui_and_no_virtual_machine_left(self):
        raw = WATCHDOG.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        text = raw.decode("utf-8-sig")
        for gone in ("18300", "owui", "OpenWebUI", "Open WebUI", "TIMEOUT", "wsl", "18888", "Manage.ps1'", "Search"):
            self.assertNotIn(gone, text, gone)
        self.assertIn("bridge={1} dsh={2} action={3}", text)


if __name__ == "__main__":
    unittest.main()

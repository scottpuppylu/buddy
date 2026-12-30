"""看門狗一小時內重啟 3 次以上就推 LINE。"""
import os
import tempfile
import time
import unittest

import line_care


def at(text):
    return time.mktime(time.strptime("2026-11-15 " + text, "%Y-%m-%d %H:%M:%S"))


class WatchdogTests(unittest.TestCase):
    def test_counts_only_real_restarts_in_last_hour(self):
        lines = [
            "2026-11-15 10:00:00 wsl=Running bridge=DOWN action=manage-start",
            "2026-11-15 12:00:00 wsl=Running bridge=OK action=autostart(webhook-check)",
            "2026-11-15 12:05:00 wsl=Running bridge=OK action=none",
            "2026-11-15 12:10:00 wsl=Running bridge=DOWN action=manage-start+autostart",
            "2026-11-15 12:20:00 wsl=Running tunnel=MISSING action=autostart(tunnel)",
            "2026-11-15 12:30:00 action=skipped(previous-run-active)",
            "2026-11-15 12:40:00 wsl=Running dsh=DOWN action=autostart(service)",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "watchdog.log")
            with open(path, "w", encoding="utf-8-sig") as handle:
                handle.write("\n".join(lines) + "\n")
            now = time.mktime(time.strptime("2026-11-15 12:50:00", "%Y-%m-%d %H:%M:%S"))
            self.assertEqual(line_care.watchdog_restarts(path, now), ["12:10", "12:20", "12:40"])
        self.assertEqual(line_care.watchdog_restarts("missing.log", now), [])

    def counted(self, planned=None):
        lines = [f"2026-11-15 {when} wsl=Running bridge=DOWN action=manage-start"
                 for when in ("12:01:00", "12:09:00", "12:15:00", "12:16:00", "12:40:00")]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "watchdog.log")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
            if planned is not None:
                with open(os.path.join(tmp, "planned_restarts.log"), "wb") as handle:
                    handle.write(planned)
            return line_care.watchdog_restarts(path, at("12:50:00"))

    ALL = ["12:01", "12:09", "12:15", "12:16", "12:40"]

    def test_updates_are_not_crashes(self):
        """更新前 1 分鐘到後 5 分鐘內的不算（12:09、12:15 在邊上），其他真的壞掉的照報。"""
        self.assertEqual(self.counted(b"2026-11-15 12:10:00\r\n"), ["12:01", "12:16", "12:40"])
        self.assertEqual(self.counted(b"\xef\xbb\xbf2026-11-15 12:00:30\n2026-11-15 12:10:00\n2026-11-15 12:14:00\n"), ["12:40"])

    def test_missing_or_broken_record_counts_everything(self):
        self.assertEqual(self.counted(), self.ALL)
        for broken in (b"", b"\x00\xff\xfe garbage\n", b"2026-13-45 99:99:99\n", b"12:10:00\n", b"2026-11-15 12:10:00 extra\n",
                       b"0001-01-01 00:00:00\n"):
            self.assertEqual(self.counted(broken), self.ALL, broken)
        self.assertEqual(self.counted(b"broken\n2026-11-15 12:10:00\n"), ["12:01", "12:16", "12:40"])  # 壞的那行跳過，好的照用

    def test_three_updates_in_an_hour_send_nothing_but_three_crashes_do(self):
        import asyncio
        import datetime
        import sqlite3
        from unittest import mock
        sent = []

        class Sched:
            db = sqlite3.connect(":memory:")

        care = line_care.Care.__new__(line_care.Care)
        care.s, care.db = Sched, Sched.db
        care.owner = lambda: "u"

        async def notice(_owner, text):
            sent.append(text)
        care.notice = notice
        now = datetime.datetime.fromtimestamp(at("12:50:00"))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "watchdog.log")
            with open(path, "w", encoding="utf-8") as handle:
                handle.writelines(f"2026-11-15 {t} bridge=DOWN action=manage-start\n" for t in ("12:02:00", "12:21:00", "12:42:00"))
            planned = os.path.join(tmp, "planned_restarts.log")
            with open(planned, "w", encoding="utf-8") as handle:
                handle.writelines(f"2026-11-15 {t}\n" for t in ("12:00:00", "12:20:00", "12:40:00"))
            with mock.patch.object(line_care, "WATCHDOG_LOG", path), mock.patch.object(line_care, "enabled", lambda *_a: True), \
                    mock.patch.object(line_care, "mark", lambda *_a: None):
                asyncio.run(care.watchdog_alert(now))
                self.assertEqual(sent, [])
                os.unlink(planned)
                asyncio.run(care.watchdog_alert(now))
        Sched.db.close()
        self.assertEqual(len(sent), 1)
        self.assertIn("3 次", sent[0])


if __name__ == "__main__":
    unittest.main()

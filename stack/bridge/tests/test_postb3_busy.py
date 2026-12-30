"""恢復就回主腦。

以前每一則都先等主腦約 16 秒才換。用 test_dsbackup1 的假大腦服務從 xl-host 入口測，不叫模型。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import xl_guard  # noqa: E402
from test_dsbackup1 import HostCase, bad, ok  # noqa: E402


class BusyMain(HostCase):
    def broken(self, kind="server", **more):
        self.service.answer["main"] = bad(kind, **more)

    def talk(self, text="在嗎"):
        """說一則，回這一則依序叫了哪些大腦。"""
        said = self.say(text)
        self.assertEqual(len(said), 1)
        return self.service.profiles()

    def test_after_two_in_a_row_she_answers_right_away(self):
        for first, second in (("server", "server"), ("timeout", "server"), ("timeout", "timeout")):
            with self.subTest(first=first, second=second):
                self.broken(first)
                self.assertEqual(self.talk(), ["main", "backup"])
                self.broken(second)
                self.assertEqual(self.talk(), ["main", "backup"])
                for _ in range(3):
                    self.clock.t += 50
                    self.assertEqual(self.talk(), ["backup"])
                self.clock.t += 31  # 3 分鐘到：先試主腦
                self.service.answer["main"] = ok("主腦回的")
                self.assertEqual(self.talk(), ["main"])
                self.assertFalse(self.state()["active"])

    def test_still_down_after_three_minutes_waits_once_per_three_minutes(self):
        self.broken()
        self.talk(), self.talk()
        self.clock.t += 181
        self.assertEqual(self.talk(), ["main", "backup"])  # 試一次還是不行
        self.clock.t += 60
        self.assertEqual(self.talk(), ["backup"])

    def test_recovery_starts_the_count_over(self):
        self.broken()
        self.talk(), self.talk()
        self.clock.t += 181
        self.service.answer["main"] = ok("主腦回的")
        self.talk()
        self.broken()
        self.assertEqual(self.talk(), ["main", "backup"])
        self.assertEqual(self.talk(), ["main", "backup"])
        self.assertEqual(self.talk(), ["backup"])

    # ---- 不該直接走備援的 ----
    def test_one_error_only_changes_that_message(self):
        self.broken()
        self.talk()
        self.service.answer["main"] = ok("主腦回的")
        self.assertEqual(self.talk("提醒我八點餵貓"), ["main"])

    def test_errors_with_a_good_answer_in_between_are_not_in_a_row(self):
        for _ in range(3):
            self.broken()
            self.assertEqual(self.talk(), ["main", "backup"])
            self.service.answer["main"] = ok("主腦回的")
            self.assertEqual(self.talk("今天好熱"), ["main"])

    def test_other_errors_do_not_count(self):
        for kind in ("rate_limit", "network", "server", "network", "server", "startup"):
            self.broken(kind)
            self.assertEqual(self.talk(), ["main", "backup"], kind)

    def test_backup_down_too_keeps_trying_main(self):
        self.broken()
        self.service.answer["backup"] = bad("server")
        for _ in range(3):
            self.assertEqual(self.talk()[0], "main")
        self.assertFalse(self.state()["active"])

    def test_no_backup_key_never_skips_main(self):
        self.service.answer["backup"] = None
        self.broken()
        for _ in range(3):
            self.talk()
        self.service.answer["main"] = ok("主腦回的")
        self.assertEqual(self.talk(), ["main"])

    def test_it_is_not_announced_and_the_page_says_why(self):
        self.broken()
        self.talk(), self.talk()
        self.assertEqual(xl_guard.notice_due(self.db, self.clock()), "")  # 自己會好的不傳訊息吵他
        state = self.state()
        self.assertEqual((state["active"], state["reason"], state["until"]), (True, "server", self.clock.t + 180))
        self.assertIn("3 分鐘", xl_guard.HINTS[xl_guard.PROBE])


if __name__ == "__main__":
    unittest.main()

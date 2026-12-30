"""
只是她醒來看得到的事實：不擋她開口、不抓句型。不連模型。"""
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mylog_mcp  # noqa: E402
import xl_idle  # noqa: E402

OWNER = "U_owner"
WAITING = "等他回來再說"


class UntilBack(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="last1_hold_", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "line.sqlite3")
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (channel TEXT PRIMARY KEY, owner TEXT NOT NULL)")
        self.db.execute("INSERT INTO owners VALUES ('line', ?)", (OWNER,))
        self.db.execute("CREATE TABLE jobs (channel TEXT, event_id TEXT, sender TEXT, prompt TEXT, reply TEXT, "
                        "sent_at REAL, received_at REAL, status TEXT)")
        self.db.commit()

    def says(self, at, channel="discord", sender=OWNER):
        self.db.execute("INSERT INTO jobs VALUES (?, ?, ?, 'x', '', ?, ?, 'xl')", (channel, str(at), sender, at, at))
        self.db.commit()

    def tool(self, role="chat", **args):
        with mock.patch.object(mylog_mcp, "owners", return_value=[OWNER]):
            return mylog_mcp._self_tool(self.path, "now_doing", args, role)  # noqa: SLF001

    def facts(self, at):
        return xl_idle.wake_facts(self.db, OWNER, at)

    def test_kept_until_his_next_message_from_any_entrance(self):
        for channel in ("discord", "line", "pet"):
            with self.subTest(channel=channel):
                now = time.time()
                self.says(now - 5, channel)  # 「等我回來再說」這一則本身：更早收到，不算回來
                said = self.tool(text="等他開完會", until_back=True)
                self.assertIn("自動解除", str(said))
                self.assertIn(WAITING, self.facts(now + 3600))
                self.assertIn(WAITING, self.facts(now + 5 * 3600))  # 一直沒傳就一直在
                self.says(time.time() + 1, channel)
                self.assertNotIn(WAITING, self.facts(now + 6 * 3600))
                self.db.execute("DELETE FROM jobs")  # 收件列 3 天後會清掉：不能又冒出來
                self.db.commit()
                self.assertNotIn(WAITING, self.facts(now + 4 * 86400))

    def test_someone_else_does_not_count(self):
        self.tool(text="等他", until_back=True)
        self.says(time.time() + 1, sender="U_other")
        self.assertIn(WAITING, self.facts(time.time() + 60))

    def test_she_can_take_it_back_and_plain_note_does_not_touch_it(self):
        self.tool(text="看文章")
        self.assertNotIn(WAITING, self.facts(time.time()))
        self.tool(text="等他", until_back=True)
        self.tool(text="看文章", role="idle")  # 換一句在做什麼，不會把這件事蓋掉
        self.assertIn(WAITING, self.facts(time.time()))
        self.tool(text="還是找他好了", role="idle", until_back=False)
        self.assertNotIn(WAITING, self.facts(time.time()))

    def test_wait_minutes_still_kept_when_both_given(self):
        self.assertIn("他在等", str(self.tool(text="看他傳的影片", until_back=True, wait_minutes=5)))
        self.assertEqual(self.db.execute("SELECT count(*) FROM xl_waits").fetchone()[0], 1)

    def test_standby_mode_writes_nothing(self):
        with mock.patch.object(mylog_mcp.xl_mind, "_is_standby", return_value=True):
            self.tool(text="等他", until_back=True)
        self.assertNotIn(WAITING, self.facts(time.time()))

    def test_no_new_tool(self):
        spec = next(t for t in mylog_mcp.SELF_TOOLS if t["name"] == "now_doing")
        self.assertIn("until_back", spec["inputSchema"]["properties"])
        self.assertEqual(spec["inputSchema"]["required"], ["text"])


if __name__ == "__main__":
    unittest.main()

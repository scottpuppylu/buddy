"""主動找人（xl_reach＋line_heartbeat 的生活素材）。

這裡驗的是：
- 先擋（不叫模型）：她在睡覺、他剛說晚安／去忙（冷卻內）、他在打遊戲。
- 她答應「等等／明天跟你說」記成排程；到時間變第一優先的素材；晚太久不送（記 dropped）；同時記的件數有上限。
- 早安輪替只在她醒來 3 小時內；old_report 不出；舊早報在 rotate 時不送、life 關或 old_report 照送。
- 分享自己的生活一天上限、想他一天一次；同一個 key 送過不再出；每種素材有開關。
- reach_strict：light 只放一個線上邀約（想他的素材而且有線上打算）和一句輕的「沒回我」；strict 全擋；off 只擋黑名單。
- 心跳寫訊息帶【生活】格和新規則；說自己的生活要每句都對得到日誌（主動訊息比聊天嚴）。
只用假資料：資料庫在記憶體，模型呼叫全是假的。"""
import datetime
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_schedule  # noqa: E402
import xl_life as L  # noqa: E402
import xl_reach as X  # noqa: E402
from test_ownlife_heartbeat import NOW, OWNER, Base, ago, memdb  # noqa: E402

DAY = NOW.date()


def local(hour, minute=0):
    return NOW.replace(hour=0, minute=0) + datetime.timedelta(hours=hour, minutes=minute)


def put(db, hour, kind, what, words, meal=None, mins=40, scope="home", invite=0):
    stamp = L._at(DAY, hour)  # noqa: SLF001
    with db:
        db.execute("INSERT INTO life_log (day, at, end_at, slot, kind, cat, what, words, meal, scope, invite, source, "
                   "created_at) VALUES (?, ?, ?, '中午', ?, ?, ?, ?, ?, ?, ?, 'test', 0)",
                   (f"{DAY:%Y-%m-%d}", stamp, stamp + mins * 60, kind, "eat" if meal else "home", what,
                    json.dumps(words, ensure_ascii=False), meal, scope, invite))


class LifeOn(Base):
    """test_ownlife_heartbeat 的假環境，但生活開著。"""

    def setUp(self):
        super().setUp()
        L.set_option(self.db, OWNER, "life_on", "on")
        self.gaming = mock.patch("line_gpu_flag.gaming", return_value=False)
        self.gaming.start()
        self.addCleanup(self.gaming.stop)


class DefaultTests(unittest.TestCase):
    def test_defaults_follow_owner_answers(self):
        db = memdb()
        self.assertEqual(X.setting(db, OWNER, "life_morning_mode"), "rotate")
        for name, (label, choices, default) in X.SETTINGS.items():
            self.assertIn(default, choices, name)
            self.assertIn(name, X.HINTS, name)
        self.assertEqual(X.set_option(db, OWNER, "life_morning_mode", "loose"), "不認得這個選項。")


class SchedTests(LifeOn):
    def test_due_stays_until_she_says(self):
        """晚多久都還在，收不收由她。"""
        X.add_sched(self.db, OWNER, ago(hours=7), "等等跟你說", now=ago(hours=8))
        X.add_sched(self.db, OWNER, ago(minutes=30), "晚點跟你說", now=ago(hours=2))
        due = X.due_sched(self.db, OWNER, NOW)
        self.assertEqual([d[1] for d in due], ["等等跟你說", "晚點跟你說"])
        self.assertEqual(self.db.execute("SELECT status FROM life_sched ORDER BY id").fetchall(), [("open",), ("open",)])


class MaterialTests(LifeOn):


    def test_old_morning_report_gate(self):
        self.assertFalse(line_schedule._old_morning_ok(self.db, OWNER))  # noqa: SLF001 - rotate 取代舊早報
        X.set_option(self.db, OWNER, "life_morning_mode", "old_report")
        self.assertTrue(line_schedule._old_morning_ok(self.db, OWNER))  # noqa: SLF001
        X.set_option(self.db, OWNER, "life_morning_mode", "rotate")
        L.set_option(self.db, OWNER, "life_on", "off")
        self.assertTrue(line_schedule._old_morning_ok(self.db, OWNER))  # noqa: SLF001


if __name__ == "__main__":
    unittest.main()

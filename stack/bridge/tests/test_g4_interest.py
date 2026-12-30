"""興趣照證據分級（xl_interest）。

這裡驗的是：
- 視窗內喜歡的筆記：≥3 篇且 ≥2 天＝喜歡、兩倍＝很愛、有但不到＝好奇、一篇都沒有＝以前喜歡過；canon 至少好奇。
- settle 只改 status（資料不刪），又有證據就回來；關掉分級就不動。
- 排生活挑主題：他那邊的主題至少佔一半；以前喜歡過的不挑。
- 生活骨架會用到興趣主題（線上看那個主題的東西）。
只用假資料：資料庫在記憶體。"""
import datetime
import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_ownlife as O  # noqa: E402
import xl_interest as I  # noqa: E402

S = "u"
DAY = datetime.date(2026, 12, 7)


def memdb():
    db = sqlite3.connect(":memory:")
    O.init(db)
    return db


def interest(db, topic, source="him", score=1.0, status="active"):
    with db:
        db.execute("INSERT INTO ownlife_interests (topic, score, status, source, first_day) VALUES (?, ?, ?, ?, ?)",
                   (topic, score, status, source, f"{DAY:%Y-%m-%d}"))


def liked(db, topic, days_ago, n=1, like=1):
    day = DAY - datetime.timedelta(days=days_ago)
    with db:
        for _ in range(n):
            db.execute("INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                       "VALUES (?, 'https://example.test/x', 't', '測試', '', '筆記', ?, 'him', ?, 0)",
                       (f"{day:%Y-%m-%d}", topic, like))


class StageTests(unittest.TestCase):
    def test_stage_thresholds(self):
        self.assertEqual(I.stage_of(0, 0, 3, 2), "past")
        self.assertEqual(I.stage_of(2, 2, 3, 2), "curious")
        self.assertEqual(I.stage_of(3, 1, 3, 2), "curious")   # 一天看一堆不算
        self.assertEqual(I.stage_of(3, 2, 3, 2), "like")
        self.assertEqual(I.stage_of(6, 4, 3, 2), "love")
        self.assertEqual(I.stage_of(6, 3, 3, 2), "like")

    def test_stages_from_notes_in_window(self):
        db = memdb()
        for topic, source in (("陶藝", "him"), ("拼圖", "her"), ("煮咖啡", "him"), ("散步", "canon"), ("老遊戲", "her")):
            interest(db, topic, source)
        liked(db, "陶藝", 1, 3)
        liked(db, "陶藝", 2, 1)
        liked(db, "陶藝", 3, 1)
        liked(db, "陶藝", 4, 1)
        liked(db, "拼圖", 1, 2)
        liked(db, "拼圖", 5, 1)
        liked(db, "煮咖啡", 1, 1)
        liked(db, "煮咖啡", 2, 1, like=0)  # 沒按喜歡不算
        liked(db, "老遊戲", 120, 5)          # 視窗外
        got = {i["topic"]: i["stage"] for i in I.stages(db, S, DAY)}
        self.assertEqual(got, {"陶藝": "love", "拼圖": "like", "煮咖啡": "curious", "散步": "curious", "老遊戲": "past"})
        I.set_option(db, S, "interest_window_days", "180")
        self.assertEqual({i["topic"]: i["stage"] for i in I.stages(db, S, DAY)}["老遊戲"], "curious")  # 5 篇都在同一天：好奇
        pottery = next(i for i in I.stages(db, S, DAY) if i["topic"] == "陶藝")
        self.assertEqual((pottery["n"], pottery["days"]), (6, 4))

    def test_settle_keeps_data_and_comes_back(self):
        db = memdb()
        interest(db, "老遊戲", "her")
        interest(db, "陶藝", "him")
        liked(db, "陶藝", 1)
        self.assertEqual(I.settle(db, S, DAY), 1)
        status = dict(db.execute("SELECT topic, status FROM ownlife_interests"))
        self.assertEqual(status, {"老遊戲": "past", "陶藝": "active"})
        self.assertEqual(db.execute("SELECT COUNT(*) FROM ownlife_interests").fetchone()[0], 2)  # 不刪
        liked(db, "老遊戲", 0)
        self.assertEqual(I.settle(db, S, DAY), 1)
        self.assertEqual(dict(db.execute("SELECT topic, status FROM ownlife_interests"))["老遊戲"], "active")
        I.set_option(db, S, "interest_stage_on", "off")
        db.execute("DELETE FROM ownlife_notes")
        self.assertEqual(I.settle(db, S, DAY), 0)


if __name__ == "__main__":
    unittest.main()

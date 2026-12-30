"""舊心情測試拿掉後，還在的行為沒人守的，這裡守。
（她說過的話的背景整理、/health、桌寵反應、每月自我記憶、沉默不算壞事、舊心情列不從第二個入口進來。）"""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mood_fixtures import T0, FakeWebUI, memdb  # noqa: E402

import app  # noqa: E402
import line_inner  # noqa: E402
import line_mood as M  # noqa: E402
import line_selfmem  # noqa: E402
import xl_mind  # noqa: E402

OWNER = "U_owner"


class HealthEndpoint(unittest.TestCase):
    def health(self, db, owner=OWNER):
        state = SimpleNamespace(workers=[], db=db, dsh=None, channels={"line": SimpleNamespace(owner=owner)})
        return asyncio.run(app.health(SimpleNamespace(app=SimpleNamespace(state=state))))

    def test_mood_counts_without_content(self):
        db = memdb()
        M.open_event(db, OWNER, "被他誇可愛", view="好開心", now=T0)
        body = self.health(db)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["mood"], {"open_events": 1, "updated_at": int(T0), "her_last_at": int(T0)})
        self.assertNotIn("可愛", json.dumps(body, ensure_ascii=False))

    def test_no_owner_keeps_the_same_shape(self):
        self.assertEqual(M.health(memdb(), None), {"open_events": 0, "updated_at": None, "her_last_at": None})


class PetReaction(unittest.TestCase):
    def test_fresh_reaction_then_only_the_face(self):
        db = memdb()
        M.open_event(db, OWNER, "被他誇可愛", pet_face="害羞", now=T0)
        self.assertEqual(M.pet_view(db, OWNER, T0 + M.REACTION_TTL)["reaction"], "害羞")
        later = M.pet_view(db, OWNER, T0 + M.REACTION_TTL + 1)
        self.assertEqual((later["category"], later["reaction"]), ("害羞", None))


class SilenceAndOldRows(unittest.TestCase):
    def test_silence_opens_nothing_and_changes_nothing(self):
        db = memdb()
        eid = M.open_event(db, OWNER, "他說晚點回我", view="有點期待", now=T0)
        before = M.state(db)
        for day in range(1, 40):  # 他一個多月沒說話：讀事實、看設定頁、桌寵輪詢都不會自己開事件或改收尾
            stamp = T0 + day * 86400
            M.inject(db, OWNER, stamp, where="wake")
            M.panel_state(db, OWNER, stamp)
            M.pet_view(db, OWNER, stamp)
        self.assertEqual(M.state(db), before)
        self.assertEqual([e["id"] for e in M.events(db, OWNER)], [eid])

    def test_old_mood_rows_have_no_second_entry(self):
        db = memdb()
        xl_mind.add(db, OWNER, "care", "mood", "舊心情列", state="doing", now=T0)
        xl_mind.add(db, OWNER, "want", "life", "想看海", now=T0)
        self.assertEqual([r["what"] for r in xl_mind.active(db, OWNER, now=T0 + 1)], ["想看海"])
        self.assertNotIn("舊心情列", xl_mind.scene_block(db, OWNER, now=T0 + 1))
        self.assertIn("想看海", xl_mind.scene_block(db, OWNER, now=T0 + 1))
        self.assertEqual([r["what"] for r in xl_mind.active(db, OWNER, domain="mood", now=T0 + 1)], ["舊心情列"])


class SelfMemoryRows(unittest.TestCase):
    def test_events_closures_and_own_words_only_hers(self):
        db = memdb()
        eid = M.open_event(db, OWNER, "他忘了跟我說晚安", view="有點失落", now=T0)
        M.set_closure(db, OWNER, eid, "放下了", actor="her", now=T0 + 60)
        M.open_event(db, "U_other", "別人的事", now=T0)
        line_inner.init(db)
        with db:
            for kind, text, status in (("promise", "下週陪他看展", "active"), ("view", "還沒確認的", "pending"),
                                       ("promise", "改口前的", "superseded")):
                db.execute("INSERT INTO inner_self (channel, sender, kind, text, at, status) VALUES ('line', ?, ?, ?, ?, ?)",
                           (OWNER, kind, text, T0, status))
        texts = [r[2] for r in line_selfmem.facts(db, OWNER, T0 - 86400)]
        joined = "\n".join(texts)
        self.assertIn("我心裡記了一件事：他忘了跟我說晚安", joined)
        self.assertIn("放下了", joined)
        self.assertIn("我答應過他：下週陪他看展", joined)
        self.assertIn("改口前的（後來改口了，現在不算）", joined)
        self.assertNotIn("別人的事", joined)
        self.assertNotIn("還沒確認的", joined)
        self.assertNotIn("失落", joined)  # 她當時的判斷不搬進長期記憶（避免回音室）


if __name__ == "__main__":
    unittest.main()

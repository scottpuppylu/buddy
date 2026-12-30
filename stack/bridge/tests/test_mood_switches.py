"""她說過的話的整理不受心情影響。
舊心情的三個開關（算心情／帶進回話／帶進主動訊息）跟舊模型一起拿掉，這裡只留「整理提示不判斷心情、存法不變」。"""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mood_fixtures import T0, FakeWebUI, appraisal, memdb  # noqa: E402

import line_inner as I  # noqa: E402
import line_mood as M  # noqa: E402


class UpdateSplit(unittest.TestCase):
    """update()：只整理她說過的話；回覆裡多帶舊格式的心情欄位也不影響存法。"""

    def run_update(self, reply_json):
        db = memdb()
        webui = FakeWebUI(reply_json)
        asyncio.run(I.update(db, webui, "u", "你今天好可愛喔", "哼，我最喜歡貓了。", now=T0))
        return db, webui

    def test_calc_off_selfmem_on_asks_only_self(self):
        db, webui = self.run_update({"self": []})
        self.assertNotIn('"label"', webui.prompt())
        self.assertEqual(webui.context.usage[-1][1], "self")

    def test_mood_switch_does_not_change_self_facts(self):
        item = {"kind": "like", "text": "小星喜歡貓咪抱枕", "replaces": None, "conflict": False}
        facts = []
        for extra in ({}, appraisal()):  # 模型多回舊心情欄位：不寫心情、自己的話照存
            db, _ = self.run_update({**extra, "self": [item]})
            self.assertEqual(M.events(db, "u"), [])
            facts.append([row[1:3] for row in I.facts(db, "u")])
        self.assertEqual(facts[0], facts[1])

if __name__ == "__main__":
    unittest.main()

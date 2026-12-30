"""確定度標註。四種標註各一個測試；失效的一律過去式；很久以前的照樣在（不是遺忘）。"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402

DAY = 86400


def memory(mid, content, path="line/preferences", days_ago=1):
    at = int(time.time()) - days_ago * DAY
    return {"id": mid, "content": content, "path": path, "type": "context", "created_at": at, "updated_at": at}


class Setting:
    """暫時換設定，測完換回來。"""

    def __init__(self, on=True):
        self.want = on

    def __enter__(self):
        self.saved = (LC.CERTAINTY, LC.CORE_MODE)
        LC.CERTAINTY = self.want
        LC.CORE_MODE = "all"

    def __exit__(self, *exc):
        LC.CERTAINTY, LC.CORE_MODE = self.saved


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def add(self, mem, evidence=None, source="review"):
        self.ctx.log_memory_event("add", mem["id"], None, mem["content"], source=source, evidence=evidence,
                                  now=mem["created_at"])
        return mem

    def core(self, mems):
        self.ctx.mark_unsourced(mems)
        self.ctx.refresh_levels()
        return self.ctx.memory_block(mems)


class FourTags(Base):
    def test_sure_recent_with_users_own_words(self):
        with Setting():
            cat = self.add(memory("cat", "他養了一隻叫麻糬的橘貓", days_ago=3), {"evidence": "我家麻糬今天又打翻水杯"})
            typed = self.add(memory("nut", "他對花生過敏", days_ago=2), source="panel")  # 他自己在設定頁寫的
            core = self.core([cat, typed])
        self.assertIn("叫麻糬的橘貓（", core)
        # 記得清的不再掛標籤，行尾就是日期
        self.assertRegex(core, r"麻糬的橘貓（[^）]+）(\n|$)")
        self.assertRegex(core, r"花生過敏（[^）]+）(\n|$)")
        self.assertNotIn("[記得清]", core)

    def test_vague_only_when_summary_only_never_by_age(self):
        # 很久以前、有原話的一樣記得清，不標「大概記得」
        with Setting():
            old = self.add(memory("dog", "他小時候養過柴犬", days_ago=4000), {"evidence": "我小時候家裡有柴犬"})
            merged = self.add(memory("job", "他在信義區上班", days_ago=2), source="consolidate")  # 整理出來的摘要
            core = self.core([old, merged])
        self.assertRegex(core, r"柴犬（[^）]+）(\n|$)")
        self.assertRegex(core, r"信義區上班（[^）]+） \[大概記得\]")

    def test_bare_when_no_source(self):
        with Setting():
            legacy = memory("old", "他喜歡吃拉麵", days_ago=5)  # 以前存的，沒有出處
            core = self.core([legacy])
        self.assertRegex(core, r"拉麵（[^）]+） \[只記得有這回事\]")

    def test_past_is_always_past_tense(self):
        now = time.time()
        with Setting():
            self.ctx.log_memory_event("add", "home", None, "他住嘉義，在民雄上班", now=now - 30 * DAY,
                                      evidence={"evidence": "我住嘉義"})
            self.ctx.log_memory_event("update", "home", "他住嘉義，在民雄上班", "他搬到台北，在信義區上班",
                                      now=now - DAY, evidence={"evidence": "我搬到台北了"})
            block = self.ctx.past_block("我以前在民雄上班的時候你記得嗎")
            current = memory("home", "他搬到台北，在信義區上班")
            core = self.core([current])
        self.assertIn("嘉義", block)
        self.assertTrue(all(line.endswith("現在已經不是這樣） [以前是這樣]") for line in block.splitlines()))
        self.assertNotIn("嘉義", core)  # 失效的不會混進核心區當成現在的事
        self.assertIn("只能用過去式講", LC.CERTAINTY_NOTE)
        self.assertIn("[以前是這樣]", LC.CERTAINTY_NOTE)


class Rules(Base):
    def test_profile_untagged_and_switch_off(self):
        with Setting():
            name = self.add(memory("name", "他叫小明", path="profile/name"))
            core = self.core([name])
        self.assertNotIn("[", core)
        cat = self.add(memory("cat", "他養了一隻叫麻糬的橘貓"), {"evidence": "麻糬"})
        with Setting(on=False):
            self.assertNotIn("[記得清]", self.core([cat]))
            self.assertIsNone(self.ctx._levels)

    def test_recall_line_tagged_and_not_duplicated(self):
        with Setting():
            cat = self.add(memory("cat", "他養了一隻叫麻糬的橘貓", days_ago=200), {"evidence": "我家麻糬今天又打翻水杯"})
            self.ctx.refresh_levels()
            out = self.ctx.recall_block([cat], "叫麻糬的橘貓最近好嗎", "")
            self.assertIn("（他的原話", out)
            self.assertNotIn("[大概記得]", out)  # 200 天前、有原話的照樣記得清（不再照時間變模糊）
            core = self.ctx.memory_block([cat])
            self.assertEqual(self.ctx.recall_block([cat], "叫麻糬的橘貓最近好嗎", core), "")  # 標了也認得出已在核心區

    def test_build_puts_note_and_tags_in_core(self):
        class Web:
            async def call(self, method, path, **kwargs):
                return [memory("m1", "他在做一個記帳小工具", days_ago=2)]

        self.ctx.start_sync = lambda webui: None
        with Setting():
            core, _, _ = asyncio.run(self.ctx.build(Web(), "今天好累", []))
        self.assertIn(LC.CERTAINTY_NOTE, core)
        self.assertIn("記帳小工具", core)
        self.assertIn("[只記得有這回事]", core)
        with Setting(on=False):
            core, _, _ = asyncio.run(self.ctx.build(Web(), "今天好累", []))
        self.assertNotIn("記得多清楚", core)
        self.assertNotIn("[只記得有這回事]", core)

    def test_settings_page_applies(self):
        import sqlite3

        import line_inner
        import line_style
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_inner.init(db)
        with Setting():
            self.assertIn("關掉", line_style.set_option(db, "u1", "certainty", "off"))
            self.assertFalse(LC.CERTAINTY)
            self.assertIn("不認得", line_style.set_option(db, "u1", "long_ago", "365"))  # 拿掉了
            state = line_style.panel_state(db, "u1")
        self.assertEqual(state["style"]["certainty"], "off")
        self.assertNotIn("long_ago", state["style"])
        self.assertNotIn("long_agos", state)


if __name__ == "__main__":
    unittest.main()

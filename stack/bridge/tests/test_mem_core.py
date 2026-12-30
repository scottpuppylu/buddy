"""核心區全部放、混合檢索、舊說法只在問過去時帶、整理只合併標失效。"""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_inner as I  # noqa: E402

DAY = 86400


def memory(mid, content, path="line/preferences", days_ago=1):
    at = int(time.time()) - days_ago * DAY
    return {"id": mid, "content": content, "path": path, "type": "context", "created_at": at, "updated_at": at}


class Core:
    """暫時換核心區設定，測完換回來。"""

    def __init__(self, mode, total=LC.CORE_TOTAL):
        self.want = (mode, total)

    def __enter__(self):
        self.saved = (LC.CORE_MODE, LC.CORE_TOTAL)
        LC.CORE_MODE, LC.CORE_TOTAL = self.want

    def __exit__(self, *exc):
        LC.CORE_MODE, LC.CORE_TOTAL = self.saved


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)


class CoreBlock(Base):
    def test_year_old_memory_stays_in_core(self):
        mems = [memory("old", "他對花生過敏，吃到會腫起來", days_ago=365)]
        mems += [memory(f"m{i}", f"第{i}件最近的小事，跟花生無關的生活細節", days_ago=1) for i in range(60)]
        mems.append(memory("tech", "他的電腦是 GPU-X100，跑本機模型", path="line/technical"))
        with Core("all"):
            core = self.ctx.memory_block(mems)
        self.assertIn("花生過敏", core)
        self.assertIn("GPU-X100", core)  # 全部放時技術記憶也在核心區
        self.assertIn("## 技術與工作", core)

    def test_total_limit_and_fallback(self):
        mems = [memory(f"m{i}", f"第{i}件事：" + "很長的描述" * 20, days_ago=i) for i in range(30)]
        with Core("all", 100000):
            full = self.ctx.memory_block(mems)
        self.assertLessEqual(len(full), 100000)
        self.assertEqual(sum(f"第{i}件事" in full for i in range(30)), 30)
        with Core("all", 500):  # 超過上限：退回分塊挑（字數照分塊的上限）
            picked = self.ctx.memory_block(mems)
        with Core("sections"):
            sections = self.ctx.memory_block(mems)
        self.assertEqual(picked, sections)
        self.assertLess(len(picked), len(full))

    def test_core_tech_not_repeated_per_turn(self):
        tech = memory("tech", "他的電腦是 GPU-X100，跑本機模型", path="line/technical")
        with Core("all"):
            core = self.ctx.memory_block([tech])
            self.assertEqual(self.ctx.technical_block([tech], "GPU-X100 上的 docker 跑不起來", core), "")
        self.assertIn("GPU-X100", self.ctx.technical_block([tech], "GPU-X100 上的 docker 跑不起來", ""))


class PastFacts(Base):
    def setUp(self):
        super().setUp()
        now = time.time()
        self.ctx.log_memory_event("add", "home", None, "他住嘉義，在民雄上班", now=now - 30 * DAY)
        self.ctx.log_memory_event("update", "home", "他住嘉義，在民雄上班", "他搬到台北，在信義區上班", now=now - DAY)

    def test_old_version_comes_when_the_words_match_not_when_he_says_before(self):
        """以前要有「以前、之前、原本」才帶；現在看對不對得上，標好是舊說法給她自己看。"""
        self.assertIn("民雄", self.ctx.past_block("民雄最近塞車嗎"))
        self.assertTrue(all("現在已經不是這樣" in line for line in self.ctx.past_block("民雄最近塞車嗎").splitlines()))
        for said in ("下班之前要交", "原本就這樣啊", "以前的事就算了", "之前那部電影好看"):  # 有那些字、但跟舊說法無關
            self.assertEqual(self.ctx.past_block(said), "", said)
        self.ctx.log_memory_event("add", "talk", None, "我們第一次聊天聊了電影", now=time.time() - 20 * DAY)
        self.ctx.log_memory_event("update", "talk", "我們第一次聊天聊了電影", "我們第一次聊天聊了貓", now=time.time() - DAY)
        self.assertIn("第一次聊天", self.ctx.past_block("我們第一次聊天說了什麼"))
        self.ctx._units, self.ctx._df = [None] * 500, {"民雄": 80}  # 兩人天天在講的詞，只對到它一個不算
        self.assertEqual(self.ctx.past_block("民雄最近塞車嗎"), "")

    def test_old_version_on_past_question(self):
        block = self.ctx.past_block("我以前在民雄上班的時候你記得嗎")
        self.assertIn("嘉義", block)
        self.assertIn("舊說法", block)
        self.assertNotIn("台北", block)  # 現行版本不在舊說法裡

    def test_user_delete_not_brought_back(self):
        now = time.time()
        self.ctx.log_memory_event("add", "x", None, "他以前很怕狗", now=now - 10 * DAY)
        self.ctx.log_memory_event("delete", "x", "他以前很怕狗", None, source="user", now=now)
        self.assertEqual(self.ctx.past_block("我以前很怕狗嗎"), "")


class Recall(Base):
    def test_rrf_and_quote(self):
        mem = memory("cat", "他養了一隻叫麻糬的橘貓", days_ago=200)
        self.ctx.log_memory_event("add", "cat", None, mem["content"], evidence={"evidence": "我家麻糬今天又打翻水杯"})
        out = self.ctx.recall_block([mem], "叫麻糬的橘貓最近好嗎", "")
        self.assertIn("麻糬", out)
        self.assertIn("原話", out)
        chosen = memory("dog", "他小時候養過柴犬", days_ago=400)
        out = self.ctx.recall_block([mem, chosen], "叫麻糬的橘貓最近好嗎", "", {"dog": 5.0, "cat": 0.1})
        self.assertIn("柴犬", out)  # 語意選中的不會因為字面沒對到或很舊被丟掉


class Consolidation(Base):
    def test_negation_merge_refused(self):
        pool = [memory("a", "他不討厭香菜"), memory("b", "他討厭香菜"), memory("c", "他喜歡吃辣"), memory("d", "他很喜歡吃辣")]
        result = {"merge": [{"items": [1, 2], "content": "他討厭香菜"}, {"items": [3, 4], "content": "他喜歡吃辣"}],
                  "drop": [{"n": 1, "replaced_by": 2}]}
        merges, drops = LC.LineContext._validate(result, pool)
        self.assertEqual([sorted(i) for i, _ in merges], [[2, 3]])
        self.assertEqual(drops, [])
        self.assertTrue(LC.polarity_clash(["我不想去", "我想去"]))
        self.assertFalse(LC.polarity_clash(["他喜歡貓", "他很喜歡貓"]))

    def test_consolidation_keeps_versions_and_links(self):
        a, b = memory("a", "他週末常去爬山"), memory("b", "他假日喜歡爬山")
        self.ctx.mark_unsourced([a, b])
        before = self.ctx.db.execute("SELECT COUNT(*) FROM memory_validity").fetchone()[0]
        self.ctx._log_pool(a, "update", "他週末假日常去爬山")
        self.ctx._log_pool(b, "delete", None, by=a)
        rows = self.ctx.db.execute("SELECT memory_id, content, invalid_at, superseded_by FROM memory_validity "
                                   "ORDER BY version").fetchall()
        self.assertGreaterEqual(len(rows), before)
        old_b = [r for r in rows if r[0] == "b"][-1]
        self.assertEqual(old_b[1], "他假日喜歡爬山")  # 原文還在
        self.assertIsNotNone(old_b[2])
        current_a = [r for r in rows if r[0] == "a" and r[2] is None]
        self.assertEqual(old_b[3], self.ctx.db.execute(
            "SELECT version FROM memory_validity WHERE memory_id='a' AND invalid_at IS NULL").fetchone()[0])
        self.assertEqual(current_a[0][1], "他週末假日常去爬山")

    def test_delete_of_untracked_memory_keeps_text(self):
        self.ctx.log_memory_event("delete", "legacy", "他以前住高雄", None, source="consolidate")
        self.assertIn(("他以前住高雄",), self.ctx.db.execute(
            "SELECT content FROM memory_validity WHERE memory_id='legacy'").fetchall())


class SelfMemory(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        I.init(self.db)

    def times(self):
        return self.db.execute("SELECT times FROM inner_self").fetchone()[0]

    def test_same_turn_counts_once(self):
        I.add_fact(self.db, "u", "like", "我最喜歡下雨天窩在家", turn="t1")
        I.add_fact(self.db, "u", "like", "我最喜歡下雨天窩在家", turn="t1")
        self.assertEqual(self.times(), 1)
        I.add_fact(self.db, "u", "like", "我最喜歡下雨天窩在家", turn="t2")
        self.assertEqual(self.times(), 2)

    def test_no_time_decay_in_rank(self):
        now = time.time()
        rows = [(1, "like", "我喜歡下雨天窩在家看書", now - 400 * DAY),
                (2, "like", "我喜歡晴天", now - DAY)]
        words = I._bigrams("下雨天要不要窩在家看書")
        self.assertEqual(I.rank(rows, words, {}, now, 5)[0][1], "我喜歡下雨天窩在家看書")

    def test_active_facts_not_pruned(self):
        now = time.time()
        for n in range(320):
            text = "我記得" + "".join(chr(0x4E00 + (n * 37 + k * 101) % 3000) for k in range(8))
            self.assertIsNotNone(I.add_fact(self.db, "u", "fact", text, now=now + n))
        active = self.db.execute("SELECT COUNT(*) FROM inner_self WHERE status='active'").fetchone()[0]
        self.assertEqual(active, 320)


class PanelSetting(unittest.TestCase):
    def test_core_mode_from_settings_page(self):
        import line_style
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        I.init(db)
        with Core("all", 24000):
            self.assertIn("分塊", line_style.set_option(db, "u", "core_mode", "sections"))
            self.assertEqual(LC.CORE_MODE, "sections")  # 改了馬上生效
            line_style.set_option(db, "u", "core_total", "36000")
            self.assertEqual(LC.CORE_TOTAL, 36000)
            self.assertEqual(line_style.set_option(db, "u", "core_total", "999"), "不認得這個設定。")
            state = line_style.panel_state(db, "u")
            self.assertEqual(state["style"]["core_mode"], "sections")
            self.assertEqual(dict(state["core_modes"])["all"], "全部有效記憶都帶（超過上限才挑）")


if __name__ == "__main__":
    unittest.main()

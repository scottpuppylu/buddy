"""

每個測試都先在修正前的程式上跑過、確認會失敗。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import line_context as LC  # noqa: E402
import line_control_page  # noqa: E402
import line_memcheck  # noqa: E402
from test_memfix_search_fix import NOW, _NumberGuard, _SectionsMode, _mem  # noqa: E402

QUERY = "鄰座同事噴了超濃花果香調古龍水讓我鼻子癢"
CROWD_NAMES = ("search_crowd_guard", "search_crowd_k", "search_crowd_gap10", "search_crowd_lex_gap",
               "search_crowd_min_pool")
# 跟 QUERY 沒有任何共同二字詞的記憶內容（只測語意路徑）
TOPICS = ["週三晚上固定去游泳", "最愛的水果是芒果", "養了一隻橘貓叫胖胖", "住在嘉義東區", "週末喜歡騎腳踏車",
          "不喝含糖飲料", "大學念的是會計", "每天早上跑步五公里", "收藏黑膠唱片", "對花生過敏"]


def _pool(n):
    return [_mem(f"m{i:03d}", f"{TOPICS[i % len(TOPICS)]}（第{i}條）", 30 + i) for i in range(n)]


class _Ctx(_NumberGuard, _SectionsMode, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self._sections()
        saved = dict(line_memcheck._numbers)
        self.addCleanup(lambda: (line_memcheck._numbers.clear(), line_memcheck._numbers.update(saved)))


# ---- 設定：兩個面板都看得到，預設打開 --------------------------------------------------------
class CrowdSettingsTests(_Ctx):
    def test_crowd_settings_exist_default_on_and_in_panel_state(self):
        for name in CROWD_NAMES:
            self.assertIn(name, line_memcheck.NUMBERS)
        self.assertEqual(line_memcheck.NUMBERS["search_crowd_guard"][1], 1)
        names = [r[0] for r in line_memcheck.panel_state(self.ctx.db, "panel-test")["numbers"]]
        for name in CROWD_NAMES:
            self.assertIn(name, names)
        # 兩個面板都從 memtune 的 numbers 畫數值列，名稱不能被閘門那一區的過濾吃掉
        page = line_control_page.PAGE
        self.assertIn("memtune", page)
        self.assertIn("GATE_NUM=/^(?:recall_lex_|history_batch_)/", page)

    def test_crowd_switch_can_be_set_from_panel(self):
        out = line_memcheck.set_option(self.ctx.db, "panel-test", "search_crowd_guard", "0")
        self.assertTrue(out)
        self.assertEqual(line_memcheck.number("search_crowd_guard"), 0)


# ---- 語意路徑：大池子裡一整群差不多像的記憶不帶 --------------------------------------------------
class CrowdSemanticMemoryTests(_Ctx):
    def _crowd_sim(self, mems):
        # 閒聊在真實規模的樣子：8 條記憶 z 都在 3.5～3.85（極值效應），其餘擠在 0 附近
        sim = {m["id"]: 0.1 * ((i % 7) - 3) for i, m in enumerate(mems)}
        for i, m in enumerate(mems[:8]):
            sim[m["id"]] = 3.85 - 0.05 * i
        return sim

    def test_crowd_of_similar_memories_is_dropped_when_on(self):
        mems = _pool(60)
        sim = self._crowd_sim(mems)
        self._set("search_crowd_guard", 0)
        self.assertIn("第0條", self.ctx.recall_block(mems, QUERY, "", sim))  # 修正前：整群都過 z ≥ 3.5
        self._set("search_crowd_guard", 1)
        self.assertEqual(self.ctx.recall_block(mems, QUERY, "", sim), "")

    def test_standout_memory_survives_crowd_guard(self):
        mems = _pool(60)
        sim = {m["id"]: 0.1 * ((i % 7) - 3) for i, m in enumerate(mems)}
        sim["m005"] = 3.9  # 一枝獨秀：真的對上的記憶
        self._set("search_crowd_guard", 1)
        self.assertIn("第5條", self.ctx.recall_block(mems, QUERY, "", sim))

    def test_rescue_needs_to_clear_crowd_bar(self):
        mems = _pool(60)
        sim = {m["id"]: 0.0 for m in mems}
        sim.update({"m000": 3.2, "m001": 3.1, "m002": 3.0, "m003": 2.9})  # 池內相對 z ≥ 3，但第 4 名只差 0.3
        self._set("search_crowd_guard", 0)
        self.assertIn("第0條", self.ctx.recall_block(mems, QUERY, "", sim))  # 修正前：零字面補救照帶
        self._set("search_crowd_guard", 1)
        self.assertEqual(self.ctx.recall_block(mems, QUERY, "", sim), "")
        self.assertEqual(LC.semantic_rescue_ids(sim, LC.crowd_sem_bar(sim)), set())

    def test_small_pool_is_untouched(self):
        mems = _pool(12)  # < search_crowd_min_pool（20）
        sim = self._crowd_sim(mems)
        self._set("search_crowd_guard", 1)
        self.assertIn("第0條", self.ctx.recall_block(mems, QUERY, "", sim))
        self.assertIsNone(LC.crowd_sem_bar(sim))

    def test_recall_question_skips_crowd_guard(self):
        mems = _pool(60)
        sim = self._crowd_sim(mems)
        self._set("search_crowd_guard", 1)
        self.assertIn("第0條", self.ctx.recall_block(mems, "你還記得我之前說過什麼嗎", "", sim))


# ---- 語意路徑：封存單元 --------------------------------------------------------------------
class CrowdSemanticArchiveTests(_Ctx):
    def setUp(self):
        super().setUp()
        rows = []
        for i in range(60):
            rows.append((f"u{i:03d}", "c1", "user", f"{TOPICS[i % len(TOPICS)]}，第{i}段", NOW - 900000 + i * 1000))
            rows.append((f"a{i:03d}", "c1", "assistant", "嗯嗯", NOW - 900000 + i * 1000 + 1))
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()

    def test_crowd_of_similar_units_is_dropped_when_on(self):
        sem = {i: 0.0 for i in range(len(self.ctx._units))}
        sem.update({i: 3.9 - 0.05 * i for i in range(8)})
        self._set("search_crowd_guard", 0)
        self.assertIn("第0段", self.ctx.related(QUERY, set(), sem))
        self._set("search_crowd_guard", 1)
        self.assertEqual(self.ctx.related(QUERY, set(), sem), "")
        sem[3] = 4.6  # 有一段明顯突出就照帶
        self.assertIn("第3段", self.ctx.related(QUERY, set(), sem))


# ---- 字面路徑：一個常見詞對到一大群舊對話 ---------------------------------------------------------
class CrowdLexArchiveTests(_Ctx):
    def setUp(self):
        super().setUp()
        rows = []
        for i in range(30):
            rows.append((f"u-t{i}", "c1", "user", f"第{i}天下班好累，只想早點睡", NOW - 900000 + i * 1000))
            rows.append((f"a-t{i}", "c1", "assistant", "辛苦了", NOW - 900000 + i * 1000 + 1))
        fill = ["週末去夜市吃臭豆腐", "我家的貓又把杯子打翻", "最近在追一部韓劇", "明天要交報告", "早餐吃了蛋餅",
                "捷運上人超多", "想換一支新手機", "颱風天停班停課", "朋友約我去唱歌", "下午喝了一杯拿鐵"]
        for i in range(300):
            rows.append((f"u-f{i}", "c1", "user", f"{fill[i % len(fill)]}，第{i}次", NOW - 500000 + i * 1000))
        rows.append(("u-ym", "c1", "user", "上次去陽明山爬擎天崗，爬完腳好痠", NOW - 100000))
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()

    def test_common_word_crowd_is_dropped_when_on(self):
        self._set("search_crowd_guard", 0)
        self.assertIn("下班好累", self.ctx.related("今天好累", set()))  # 修正前：30 段同分一起帶
        self._set("search_crowd_guard", 1)
        self.assertEqual(self.ctx.related("今天好累", set()), "")
        self.assertEqual(self.ctx._fts_units("今天好累", set()), [])

    def test_standout_lexical_hit_survives(self):
        self._set("search_crowd_guard", 1)
        self.assertIn("擎天崗", self.ctx.related("今天又去陽明山擎天崗爬山", set()))

    def test_recall_question_keeps_lexical_crowd(self):
        self._set("search_crowd_guard", 1)
        self.assertIn("下班好累", self.ctx.related("你還記得我說過下班好累嗎", set()))

    def test_lex_floor_helper(self):
        self._set("search_crowd_guard", 1)
        lex = {i: (0.5, 1) for i in range(10)}
        lex["top"] = (0.8, 2)
        self.assertAlmostEqual(LC.crowd_lex_floor(lex, 100), 0.55)
        self.assertEqual(LC.crowd_lex_floor(lex, 5), 0.0)  # 池子太小不套用
        self.assertEqual(LC.crowd_lex_floor({i: (0.5, 1) for i in range(4)}, 100), 0.0)  # 不到 k+1 條不算人群
        self._set("search_crowd_guard", 0)
        self.assertEqual(LC.crowd_lex_floor(lex, 100), 0.0)


if __name__ == "__main__":
    unittest.main()

"""閒聊誤帶記憶的第二輪（hub 記憶抑制 search_hub_norm、獨立閒聊句庫 line_casual_corpus）的回歸測試。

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
EVALS = BRIDGE.parent / "evals"

import line_casual_corpus  # noqa: E402
import line_context as LC  # noqa: E402
import line_control_page  # noqa: E402
import line_memcheck  # noqa: E402
from test_memfix_search_fix import NOW, _NumberGuard, _SectionsMode, _mem  # noqa: E402

NEW_NAMES = ("search_hub_norm", "search_hub_pct", "search_hub_qgate")
GONE_NAMES = ("search_lex_backing", "search_lex_back_z10")
TOPICS = ["週三晚上固定去游泳", "最愛的水果是芒果", "養了一隻橘貓叫胖胖", "住在嘉義東區", "週末喜歡騎腳踏車",
          "不喝含糖飲料", "大學念的是會計", "每天早上跑步五公里", "收藏黑膠唱片", "對花生過敏"]
ONE_WORD_Q = "早餐吃了花生醬吐司"  # 跟「對花生過敏」只對到「花生」一個詞界詞
COHORT = set(line_casual_corpus.SENTENCES)


def _unit(v):
    n = sum(x * x for x in v) ** 0.5
    return [x / n for x in v]


class HubEmbedder:
    """4 維假向量：第 1 維＝閒聊、第 3 維＝花生、第 4 維＝背景錨點。
    閒聊句庫的句子都在第 1 維附近（照長度稍微偏一點，σ 才不是 0）；「什麼都像」的 hub 記憶一半閒聊一半花生。"""

    def __init__(self):
        self.calls = []

    def available(self):
        return True

    def embed(self, texts, kind="passage"):
        self.calls.append((kind, len(texts)))
        out = []
        for t in texts:
            if kind == "query":
                if "花生" in t:
                    out.append([0.0, 0.0, 1.0, 0.0])
                elif t in COHORT:
                    out.append(_unit([1.0, 0.1 * ((len(t) % 3) - 1), 0.0, 0.0]))
                elif "GATE" in t:  # 有點像閒聊、但沒那麼像（跟句庫最像的 5 句平均 cos 約 0.98）
                    out.append(_unit([1.0, 0.3, 0.0, 0.0]))
                else:
                    out.append([1.0, 0.0, 0.0, 0.0])
            elif "HUB" in t:
                out.append([0.6, 0.0, 0.8, 0.0])
            elif "花生" in t:
                out.append([0.0, 0.0, 1.0, 0.0])
            elif "FILL" in t:
                out.append([0.0, 1.0, 0.0, 0.0])
            else:  # 背景錨點（NULL_ANCHORS）
                out.append([0.0, 0.0, 0.0, 1.0])
        return out


class _Ctx(_NumberGuard, _SectionsMode, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self._sections()
        saved = dict(line_memcheck._numbers)
        self.addCleanup(lambda: (line_memcheck._numbers.clear(), line_memcheck._numbers.update(saved)))
        hub_stats = getattr(LC, "_HUB_STATS", {})  # 修正前沒有這個快取：讓測試照行為失敗、不在 setUp 出錯
        hub_stats.clear()
        self.addCleanup(hub_stats.clear)


# ---- 獨立閒聊句庫 -----------------------------------------------------------------------------
class CasualCorpusTests(unittest.TestCase):
    def test_corpus_is_big_fixed_and_unique(self):
        s = line_casual_corpus.SENTENCES
        self.assertGreaterEqual(len(s), 300)
        self.assertEqual(len(set(s)), len(s))
        self.assertEqual(line_casual_corpus.build(), s)  # 固定種子：每次一樣
        self.assertNotEqual(line_casual_corpus.build(seed=1), s)
        self.assertTrue(line_casual_corpus.CORPUS_KEY.startswith("casual_cohort_v1_"))


# ---- 設定：兩個面板都看得到 -------------------------------------------------------------------
class SettingsTests(_Ctx):
    def test_new_settings_exist_and_in_panel_state(self):
        for name in NEW_NAMES:
            self.assertIn(name, line_memcheck.NUMBERS)
        names = [r[0] for r in line_memcheck.panel_state(self.ctx.db, "panel-test")["numbers"]]
        for name in NEW_NAMES:
            self.assertIn(name, names)
        page = line_control_page.PAGE
        self.assertIn("memtune", page)
        self.assertIn("GATE_NUM=/^(?:recall_lex_|history_batch_)/", page)  # search_* 不會被閘門區吃掉

    def test_switches_can_be_set_from_panel(self):
        for name in ("search_hub_norm",):
            self.assertTrue(line_memcheck.set_option(self.ctx.db, "panel-test", name, "1"))
            self.assertEqual(line_memcheck.number(name), 1)
            self.assertTrue(line_memcheck.set_option(self.ctx.db, "panel-test", name, "0"))
            self.assertEqual(line_memcheck.number(name), 0)


# ---- 純函式 -----------------------------------------------------------------------------------
class HelperTests(_Ctx):
    def test_hub_adjust_only_pulls_down(self):
        self._set("search_hub_pct", 100)
        self.assertAlmostEqual(LC.hub_adjust(4.0, 1.0), 1.0)
        self.assertAlmostEqual(LC.hub_adjust(4.0, 6.0), 4.0)  # 記憶端比較高不加分
        self._set("search_hub_pct", 50)
        self.assertAlmostEqual(LC.hub_adjust(4.0, 1.0), 2.5)

    def test_lex_backing_removed(self):
        """單詞字面要語意背書已刪（一直是關的）；設定、函式、設定頁都不留。"""
        for name in GONE_NAMES:
            self.assertNotIn(name, line_memcheck.NUMBERS)
            self.assertEqual(line_memcheck.set_option(self.ctx.db, "panel-test", name, "1"), "不認得這個設定。")
        self.assertFalse(hasattr(LC, "lex_backed"))
        self.assertFalse(hasattr(LC, "lex_back_on"))


# ---- 刪掉背書後：單詞字面命中照舊算（跟以前預設關時一樣） ----------------------------------------
class OneWordHitAfterRemovalTests(_Ctx):
    def _run(self, ctx, z):
        mems = [_mem(f"m{i}", TOPICS[i], 30 + i) for i in range(len(TOPICS))]
        sim = {m["id"]: 0.0 for m in mems}
        sim["m9"] = z
        return ctx.recall_block(mems, ONE_WORD_Q, "", sim)

    def test_one_word_hit_same_as_old_default_off(self):
        self.assertIn("花生", self._run(self.ctx, 0.5))
        self.assertIn("花生", self._run(self.ctx, 2.5))


class OneWordArchiveAfterRemovalTests(_Ctx):
    def setUp(self):
        super().setUp()
        fill = ["週末去夜市吃臭豆腐", "我家的貓又把杯子打翻", "最近在追一部韓劇", "明天要交報告", "早餐吃了蛋餅"]
        rows = []
        for i in range(10):
            rows.append((f"u-f{i}", "c1", "user", f"{fill[i % len(fill)]}，第{i}次", NOW - 500000 + i * 1000))
            rows.append((f"a-f{i}", "c1", "assistant", "嗯嗯", NOW - 500000 + i * 1000 + 1))
        rows.append(("u-p", "c1", "user", "我對花生過敏，吃到會起疹子", NOW - 100000))
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()
        self.idx = next(i for i, u in enumerate(self.ctx._units) if "花生" in (u[2] or ""))

    def test_related_and_fts_same_as_old_default_off(self):
        sem = {i: 0.0 for i in range(len(self.ctx._units))}
        sem[self.idx] = 0.5
        self.assertIn("花生過敏", self.ctx.related("花生醬吐司", set(), sem))
        self.assertTrue(self.ctx._fts_units("花生醬吐司", set()))


# ---- hub 記憶抑制 ---------------------------------------------------------------------------
class HubNormTests(_Ctx):
    def setUp(self):
        super().setUp()
        self.emb = HubEmbedder()
        self.ctx.embedder = self.emb
        self.mems = [_mem("hub", "HUB", 30), _mem("pea", "對花生過敏", 31)] + \
            [_mem(f"f{i}", f"FILL{i}", 40 + i) for i in range(6)]

    def test_hub_memory_is_pulled_down_for_casual_query(self):
        self._set("search_hub_norm", 0)
        off = self.ctx.similarity(self.mems, "今天好無聊", "")
        self.assertGreater(off["hub"], 30)  # 修正前：hub 記憶對閒聊也是高分
        self._set("search_hub_norm", 1)
        self._set("search_hub_pct", 100)
        on = self.ctx.similarity(self.mems, "今天好無聊", "")
        self.assertLess(on["hub"], 3.0)
        self.assertAlmostEqual(on["pea"], off["pea"])  # 平常不像閒聊的記憶不動

    def test_specific_memory_keeps_score_for_specific_query(self):
        self._set("search_hub_norm", 1)
        on = self.ctx.similarity(self.mems, "我對花生過敏要注意什麼", "")
        self._set("search_hub_norm", 0)
        off = self.ctx.similarity(self.mems, "我對花生過敏要注意什麼", "")
        self.assertAlmostEqual(on["pea"], off["pea"])
        self.assertGreater(on["pea"], on["hub"])

    def test_query_gate_only_suppresses_casual_like_queries(self):
        q = "今天好GATE"
        self._set("search_hub_norm", 0)
        off = self.ctx.similarity(self.mems, q, "")["hub"]
        self.assertGreater(off, 30)
        self._set("search_hub_norm", 1)
        self._set("search_hub_pct", 100)
        self._set("search_hub_qgate", 0)  # 0＝每句都做
        self.assertLess(self.ctx.similarity(self.mems, q, "")["hub"], 3.0)
        self._set("search_hub_qgate", 990)  # 這句不夠像閒聊：不抑制
        self.assertAlmostEqual(self.ctx.similarity(self.mems, q, "")["hub"], off, places=4)  # 向量快取是 float32
        self._set("search_hub_qgate", 950)
        self.assertLess(self.ctx.similarity(self.mems, q, "")["hub"], 3.0)
        self.assertGreater(self.ctx._query_casualness(self.emb.embed([q], "query")[0]), 0.95)

    def test_defaults_hub_on_with_gate_lex_backing_off(self):
        self.assertEqual(line_memcheck.NUMBERS["search_hub_norm"][1], 1)
        self.assertEqual(line_memcheck.NUMBERS["search_hub_qgate"][1], 790)  # 換模型後重算

    def test_background_backfill_warms_cohort(self):
        rows = [(f"u-f{i}", "c1", "user", f"FILL{i}", NOW - 200000 + i * 1000) for i in range(3)]
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()
        n = len(line_casual_corpus.SENTENCES)
        self._set("search_hub_norm", 0)
        self.ctx.backfill_unit_vectors(64)
        self.assertNotIn(("query", n), self.emb.calls)  # 關著不算句庫
        self._set("search_hub_norm", 1)
        self.ctx.backfill_unit_vectors(64)
        self.assertIn(("query", n), self.emb.calls)  # 開著：背景先把句庫算好
        self.assertIsNotNone(self.ctx.__dict__.get("_cohort_vecs"))

    def test_cohort_vectors_cached_in_sqlite(self):
        self._set("search_hub_norm", 1)
        self.ctx.similarity(self.mems, "今天好無聊", "")
        n = len(line_casual_corpus.SENTENCES)
        self.assertIn(("query", n), self.emb.calls)
        row = self.ctx.db.execute("SELECT vec FROM mem_vec WHERE digest=?",
                                  (LC.CORPUS_KEY,)).fetchone()
        self.assertIsNotNone(row)
        other = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(other.db.close)
        emb2 = HubEmbedder()
        other.embedder = emb2
        hub_stats = getattr(LC, "_HUB_STATS", {})  # 修正前沒有這個快取：讓測試照行為失敗、不在 setUp 出錯
        hub_stats.clear()
        other.similarity(self.mems, "今天好無聊", "")
        self.assertNotIn(("query", n), emb2.calls)  # 第二次從 SQLite 讀，不重算句庫

    def test_unit_similarity_hub_norm(self):
        rows = [("u-hub", "c1", "user", "HUB", NOW - 100000)]
        rows += [(f"u-f{i}", "c1", "user", f"FILL{i}", NOW - 200000 + i * 1000) for i in range(6)]
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()
        self.ctx.backfill_unit_vectors(64)
        hub = next(i for i, u in enumerate(self.ctx._units) if u[2] == "HUB")
        self._set("search_hub_norm", 0)
        self.assertGreater(self.ctx.unit_similarity("今天好無聊")[hub], 30)
        self._set("search_hub_norm", 1)
        self.assertLess(self.ctx.unit_similarity("今天好無聊")[hub], 3.0)
        self.assertGreater(self.ctx.hub_warm(units=self.ctx._units), 0)


if __name__ == "__main__":
    unittest.main()

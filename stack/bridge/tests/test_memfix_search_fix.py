"""

每個測試都先在修正前跑過、確認會失敗。
"""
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
import line_inner  # noqa: E402
import line_memcheck  # noqa: E402

NOW = 1_800_000_000


def _mem(mid, content, days=30):
    return {"id": mid, "content": content, "type": "user", "path": "line/preferences",
            "created_at": NOW - 86400 * days, "updated_at": NOW - 86400 * days}


class _NumberGuard:
    """改 NUMBERS 後自動還原。"""

    def _set(self, name, value):
        old = line_memcheck.number(name)
        self.assertEqual(line_memcheck.set_number(name, value), value)
        self.addCleanup(line_memcheck.set_number, name, old)


class _SectionsMode:
    def _sections(self):
        saved = LC.CORE_MODE
        LC.CORE_MODE = "sections"
        self.addCleanup(setattr, LC, "CORE_MODE", saved)


# ---- 停用詞表只留虛字／功能詞，寒暄改整句判斷 ------------------------------------------
class StopwordTests(unittest.TestCase):
    def test_content_words_are_not_stopwords_i4(self):
        self.assertIn("工作", line_facts.query_tokens("我工作的地方"))
        self.assertIn("喜歡", line_facts.query_tokens("你記得我喜歡什麼"))
        self.assertIn("放假", line_facts.query_tokens("我放假去哪"))
        self.assertIn("出門", line_facts.query_tokens("我出門前忘了關燈"))
        self.assertIn("回來", line_facts.query_tokens("他什麼時候回來"))
        self.assertIn("無聊", line_facts.query_tokens("無聊的時候都在做什麼"))
        lex = LC.lex_scores("你記得我喜歡什麼", {"m": "喜歡吃拉麵", "n": "討厭下雨天"})
        self.assertIn("m", lex)
        self.assertGreater(lex["m"][0], 0.0)
        lex2 = LC.lex_scores("你記得我做什麼工作嗎", {"m": "我在銀行工作"})
        self.assertIn("m", lex2)

    def test_simplified_query_not_emptied_i4(self):
        self.assertTrue(line_facts.query_tokens("这个东西多少钱"))

    def test_whole_sentence_greeting_still_returns_empty_i4(self):
        for text in ("早安", "晚安", "你好", "哈哈哈", "嗨嗨", "早安～", "晚安啦"):
            self.assertEqual(line_facts.query_tokens(text), [], text)

    def test_user_lines_finds_content_word_i4(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ctx = LC.LineContext(os.path.join(tmp.name, "a.sqlite3"))
        self.addCleanup(ctx.db.close)
        with ctx.db:
            ctx.db.executemany("INSERT INTO archive VALUES (?, 'c1', 'user', ?, ?)", [
                ("m1", "我在銀行工作快三年了", NOW - 100),
                ("m2", "我的貓叫小花", NOW - 50),
            ])
        self.assertEqual([r[0] for r in line_facts.user_lines(ctx.db, "工作")], ["m1"])
        self.assertEqual([r[0] for r in line_facts.user_lines(ctx.db, "我的工作")][:1], ["m1"])


# ---- 被 _postings 丟掉的常見詞，df 不能變 0 --------------------------------------------
class DroppedGramDfTests(_NumberGuard, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        foods = ("拉麵", "壽司", "滷肉飯", "牛排", "炒飯", "蛋餅", "鍋貼", "水餃", "披薩", "咖哩")
        rows = []
        for i in range(200):
            if i < 150:
                text = f"中午想吃{foods[i % 10]}第{i}次"
            elif i == 199:
                text = "想吃的東西太多了根本選不完"
            else:
                text = f"下午去公園散步第{i}圈"
            rows.append((f"u{i:03d}", "c1", "user", text, NOW - 100000 + i * 10))
            rows.append((f"a{i:03d}", "c1", "assistant", "嗯嗯", NOW - 100000 + i * 10 + 1))
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
        self.ctx._build_units()
        self.unrelated = next(i for i, u in enumerate(self.ctx._units) if "選不完" in u[2])

    def test_dropped_common_gram_keeps_real_df_i3(self):
        limit = max(20, len(self.ctx._units) // 8)
        self.assertNotIn("想吃", self.ctx._postings)  # 確實被丟出 postings（省記憶體的行為不變）
        self.assertGreaterEqual(self.ctx._df.get("想吃", 0), limit)
        self.assertEqual(self.ctx._df["想吃"], 151)

    def test_common_gram_does_not_pull_unrelated_unit_i3(self):
        out = self.ctx.related("好想吃喔", set(), {self.unrelated: 3.1})
        self.assertNotIn("選不完", out)


# ---- 零字面重疊的語意召回 -------------------------------------------------------------
class ZeroOverlapRescueTests(_NumberGuard, _SectionsMode, unittest.TestCase):
    QUERY = "鄰座同事噴了超濃花果香調古龍水讓我鼻子癢"
    TARGET = "對粉筆灰很敏感，聞到會一直打噴嚏"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self._sections()
        others = ["週三晚上固定去游泳", "最愛的水果是芒果", "養了一隻橘貓叫胖胖", "住在嘉義東區", "週末喜歡騎腳踏車",
                  "不喝含糖飲料", "大學念的是會計", "每天早上跑步五公里", "收藏黑膠唱片", "對花生過敏",
                  "家裡有三個兄弟姊妹"]
        self.memories = [_mem("target", self.TARGET, 40)] + [_mem(f"o{i}", t, 50 + i) for i, t in enumerate(others)]
        self.assertFalse(set(line_facts.bigram_tokens(self.TARGET)) & set(line_facts.bigram_tokens(self.QUERY)))
        # 其他記憶的 z 擠在 0 附近：目標 3.1 時池內相對 z≈3.2，2.8 時≈3.2（只差背景校準 z 這一關）
        spread = (0.2, -0.15, 0.05, 0.3, -0.25, 0.1, 0.0, 0.15, -0.1, 0.25, -0.05)
        self.sim = {"target": 3.1, **{f"o{i}": z for i, z in enumerate(spread)}}

    def test_hybrid_rank_rescue_flag_keeps_pure_semantic_i2(self):
        self.assertFalse(LC.hybrid_rank(0.0, 3.1, has_sem=True)[0])  # 沒有池內證據時維持原行為
        self.assertTrue(LC.hybrid_rank(0.0, 3.1, has_sem=True, rescue=True)[0])

    def test_zero_overlap_pool_outlier_is_recalled_i2(self):
        out = self.ctx.recall_block(self.memories, self.QUERY, "", self.sim)
        self.assertIn("打噴嚏", out)

    def test_rescue_needs_absolute_floor_and_switch_i2(self):
        low = dict(self.sim, target=2.8)  # 池內很突出，但背景校準 z 太低（閒聊常見的情況）
        self.assertNotIn("打噴嚏", self.ctx.recall_block(self.memories, self.QUERY, "", low))
        self._set("search_rescue_rel10", 0)  # 開關：0＝關閉補救，回到修正前行為
        self.assertNotIn("打噴嚏", self.ctx.recall_block(self.memories, self.QUERY, "", self.sim))

    def test_rescue_floor_is_the_smallest_pool_that_can_trigger_ki029(self):
        """門檻常數要有「真的會觸發」的測試。單一離群值池內相對 z 最多 (N−1)/√N。"""
        self.assertEqual(LC.rescue_min_pool(3.0), 11)
        self.assertEqual(LC.rescue_min_pool(1.0), LC.RESCUE_MIN_POOL)  # 門檻低時下限仍是 8
        for rel in (2.5, 3.0, 3.5):
            n = LC.rescue_min_pool(rel)
            self.assertGreaterEqual((n - 1) / n ** 0.5, rel)
            if n > LC.RESCUE_MIN_POOL:
                self.assertLess((n - 2) / (n - 1) ** 0.5, rel)  # 少一條就不可能過
        n = LC.rescue_min_pool(line_memcheck.number("search_rescue_rel10") / 10.0)
        best = {"t": 5.0, **{f"o{i}": 0.0 for i in range(n - 1)}}  # 最極端的單一離群值
        self.assertEqual(LC.semantic_rescue_ids(best), {"t"})  # 剛好這麼大的池子：會觸發

    def test_rescue_not_for_flat_pool_i2(self):
        flat = {k: 3.1 for k in self.sim}  # 整池都一樣像：不是離群值，不補救
        self.assertNotIn("打噴嚏", self.ctx.recall_block(self.memories, self.QUERY, "", flat))


# ---- 單一漢字查詢 ---------------------------------------------------------------------
class SingleCharTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, 'c1', ?, ?, ?)", [
                ("m1", "user", "我家的貓叫小花", NOW - 300),
                ("a1", "assistant", "好可愛的名字", NOW - 299),
                ("m2", "user", "今天去公園跑步", NOW - 200),
            ])

    def test_user_lines_single_char_m1(self):
        self.assertEqual([r[0] for r in line_facts.user_lines(self.ctx.db, "貓")], ["m1"])
        self.assertEqual([r[0] for r in line_facts.user_lines(self.ctx.db, "猫")], ["m1"])  # 簡體也要折疊

    def test_fts_units_single_char_m1(self):
        out = self.ctx._fts_units("貓", set())
        self.assertTrue(any("小花" in snippet for _, _, snippet, _ in out), out)


# ---- 英數交界、假名、重音字母、擴充 B 區 --------------------------------------------------
class TokenizerCoverageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, 'c1', 'user', ?, ?)", [
                ("m1", "我剛換了iPhone15真的很順", NOW - 400),
                ("m2", "巷口那家café的拿鐵很好喝", NOW - 300),
                ("m3", "在東京吃到超好吃的ラーメン", NOW - 200),
                ("m4", "早餐去𠮷野家吃牛丼", NOW - 100),
            ])

    def _ids(self, q):
        return [r["msg_id"] for r in line_facts.search(self.ctx.db, q)]

    def test_alnum_boundary_m2(self):
        self.assertEqual(self._ids("iphone"), ["m1"])
        self.assertEqual(self._ids("iphone 15"), ["m1"])
        self.assertEqual(self._ids("iPhone15"), ["m1"])

    def test_accent_folding_m2(self):
        self.assertEqual(self._ids("cafe"), ["m2"])
        self.assertEqual(self._ids("café"), ["m2"])

    def test_kana_m2(self):
        self.assertEqual(self._ids("ラーメン"), ["m3"])
        self.assertEqual([r[0] for r in line_facts.user_lines(self.ctx.db, "ラーメン")], ["m3"])

    def test_cjk_extension_b_m2(self):
        self.assertIn("𠮷野", line_facts.bigram_tokens("𠮷野家"))
        self.assertEqual(self._ids("𠮷野家"), ["m4"])

    def test_old_bigram_index_is_rebuilt_on_tokenizer_change_m2(self):
        path = os.path.join(self.tmp.name, "old.sqlite3")
        raw = sqlite3.connect(path)
        line_facts._register_udf(raw)
        raw.executescript("""
            CREATE TABLE archive (msg_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, role TEXT NOT NULL,
                content TEXT NOT NULL, ts INTEGER NOT NULL);""")
        raw.executescript(line_facts.FTS)
        raw.execute("DROP TABLE IF EXISTS fts_version")
        # 模擬第 3 步版的索引：iphone15 當一個詞存進去
        with raw:
            raw.execute("DROP TRIGGER archive_fts_ai")
            raw.execute("INSERT INTO archive VALUES ('o1', 'c1', 'user', '新買的iPhone15', 1000)")
            fts_id = raw.execute("INSERT INTO archive_fts(content_idx, msg_id) VALUES ('新買 買的 的i iphone15', 'o1')").lastrowid
            raw.execute("INSERT INTO archive_fts_map VALUES ('o1', ?)", (fts_id,))
        raw.close()
        migrated = LC.LineContext(path)
        self.addCleanup(migrated.db.close)
        self.assertEqual([r["msg_id"] for r in line_facts.search(migrated.db, "iphone")], ["o1"])


# ---- 觸發器依賴 UDF；退版步驟 ------------------------------------------------------------
class UdfAndDowngradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "a.sqlite3")
        ctx = LC.LineContext(self.path)
        ctx.db.close()

    def test_connection_without_udf_fails_loudly_and_ensure_repairs_m3(self):
        raw = sqlite3.connect(self.path)
        self.addCleanup(raw.close)
        with self.assertRaises(sqlite3.OperationalError) as err:
            raw.execute("INSERT INTO archive VALUES ('x1', 'c1', 'user', '去大阪', 1)")
        self.assertIn("zh_bigram", str(err.exception))
        raw.rollback()
        self.assertTrue(line_facts.ensure(raw))
        with raw:
            raw.execute("INSERT INTO archive VALUES ('x1', 'c1', 'user', '去大阪', 1)")
        self.assertEqual([r["msg_id"] for r in line_facts.search(raw, "大阪")], ["x1"])

    def test_downgrade_drops_udf_triggers_so_old_code_can_write_m3(self):
        raw = sqlite3.connect(self.path)
        self.addCleanup(raw.close)
        line_facts._register_udf(raw)
        line_facts.downgrade(raw)
        raw.close()
        plain = sqlite3.connect(self.path)  # 舊版程式的連線：沒有註冊 zh_bigram
        self.addCleanup(plain.close)
        with plain:
            plain.execute("INSERT INTO archive VALUES ('x2', 'c1', 'user', '去大阪', 1)")
        names = {r[0] for r in plain.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        self.assertFalse(names & {"archive_fts_ai", "archive_fts_ad", "archive_fts_au"})


# ---- 門檻進設定頁 --------------------------------------------------------------------
class SearchSettingsTests(_NumberGuard, unittest.TestCase):
    def test_new_search_numbers_are_in_settings_with_current_defaults_m4(self):
        for key, default in (("search_strong_lex_pct", 38), ("search_strong_lex_sem_pct", 38),
                             ("search_sem_grace10", 5),
                             ("search_rescue_rel10", 30), ("search_inner_hybrid", 1)):  # 預設 1
            self.assertIn(key, line_memcheck.NUMBERS)
            self.assertEqual(line_memcheck.NUMBERS[key][1], default, key)

    def test_strong_lex_number_is_used_m4(self):
        self._set("search_strong_lex_pct", 38)
        self.assertTrue(LC.hybrid_rank(0.40, None, has_sem=False)[0])
        self._set("search_strong_lex_pct", 50)
        self.assertFalse(LC.hybrid_rank(0.40, None, has_sem=False)[0])


# ---- 只在調參集有效的「強字面」門檻改回保守值 --------------------------------------------
class ConservativeStrongLexTests(_NumberGuard, unittest.TestCase):
    def test_single_gram_match_without_semantic_support_is_dropped_by_default_i1(self):
        # 只對到 1 個二字詞（s_lex≈0.47）、語意 z 很低：舊 38 門檻會硬塞進記憶，保守值不塞
        # 38 和 50 結果相同，預設回 38；這裡明確設 50，測這格仍然有效
        self._set("search_strong_lex_sem_pct", 50)
        keep, score = LC.hybrid_rank(0.469, 0.73, has_sem=True)
        self.assertLess(score, line_memcheck.number("search_floor_pct") / 100.0)
        self.assertFalse(keep)

    def test_two_gram_match_still_kept_by_lexical_strength_i1(self):
        self.assertTrue(LC.hybrid_rank(0.638, 0.2, has_sem=True)[0])
        self.assertTrue(LC.hybrid_rank(0.638, None, has_sem=False)[0])

    def test_lexical_only_path_keeps_old_threshold_i1(self):
        # 沒有語意分數（向量模型不在、封存字面路徑）時字面是唯一證據，維持舊門檻 38
        self.assertTrue(LC.hybrid_rank(0.469, None, has_sem=False)[0])

    def test_switch_back_to_old_value_i1(self):
        self._set("search_strong_lex_sem_pct", 38)
        self.assertTrue(LC.hybrid_rank(0.469, 0.73, has_sem=True)[0])

    def test_semantic_support_still_keeps_single_gram_match_i1(self):
        self.assertTrue(LC.hybrid_rank(0.469, 2.76, has_sem=True)[0])


# ---- _hit 滑動視窗 -------------------------------------------------------------------
def _old_hit(content, terms, width):
    norm = line_facts.normalize_zh(content)
    norm_terms = []
    for t in terms:
        nt = line_facts.normalize_zh(t)
        if nt and nt not in norm_terms:
            norm_terms.append(nt)
    hits = []
    for idx, nt in enumerate(norm_terms):
        start_from = 0
        while True:
            pos = norm.find(nt, start_from)
            if pos < 0:
                break
            hits.append((pos, idx))
            start_from = pos + 1
    if not hits:
        return content[:width]
    hits.sort()
    best_pos, best_cov = hits[0][0], -1
    left_pad = width // 3
    for pos, _ in hits:
        lo = max(0, pos - left_pad)
        hi = lo + width
        cov = len({idx for p, idx in hits if lo <= p < hi})
        if cov > best_cov or (cov == best_cov and pos < best_pos):
            best_cov, best_pos = cov, pos
    start = max(0, best_pos - left_pad)
    return content[start:start + width]


class HitWindowTests(unittest.TestCase):
    def test_same_result_as_reference_m5(self):
        cases = [
            ("今天" * 50 + "大阪燒" + "哈" * 300 + "小婷" + "嗯" * 10 + "大阪", ["大阪", "小婷"], 120),
            ("香菜" + "啊" * 500 + "香菜九層塔", ["香菜", "九層塔"], 60),
            ("什麼都沒有", ["大阪"], 30),
            ("臺北台北臺北" * 40 + "信義區", ["台北", "信義"], 50),
            ("ab" * 10, ["ab", "ba"], 4),
        ]
        for content, terms, width in cases:
            self.assertEqual(line_facts._hit(content, terms, width), _old_hit(content, terms, width))

    def test_long_message_is_fast_m5(self):
        content = ("我們今天去吃飯" * 3000) + "最後決定去大阪"
        t0 = time.perf_counter()
        line_facts._hit(content, ["今天", "吃飯", "大阪"], 120)
        self.assertLess(time.perf_counter() - t0, 0.25)


# ---- line_inner 統一排序（開關，預設舊版） --------------------------------------------------
class InnerRankTests(_NumberGuard, unittest.TestCase):
    ROWS = [(1, "fact", "小星最喜歡臺北的夜景", NOW - 100), (2, "fact", "小星很怕打雷", NOW - 50)]

    def test_default_keeps_old_rank_m7(self):
        got = line_inner.rank(self.ROWS, line_inner._bigrams("台北好玩嗎"), {}, NOW, 3)
        self.assertEqual(got, [])  # 舊版：台／臺不折疊，對不上

    def test_switch_uses_shared_tokenizer_m7(self):
        self._set("search_inner_hybrid", 1)
        got = line_inner.rank(self.ROWS, line_inner._bigrams("台北好玩嗎"), {}, NOW, 3, query="台北好玩嗎")
        self.assertEqual(got, [("fact", "小星最喜歡臺北的夜景")])


# ---- VACUUM 真的讓 rowid 重排；閒聊測試不再靠停用詞 -------------------------------------------
class StrongerOldTestsM9(_SectionsMode, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_vacuum_really_reorders_rowids_and_map_still_correct_m9(self):
        rows = [(f"m{i}", "c1", "user", f"第{i}則：{word}", NOW + i)
                for i, word in enumerate(("香菜", "大阪", "九層塔", "小婷", "台中"))]
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", rows)
            self.ctx.db.execute("DELETE FROM archive WHERE msg_id='m0'")
        before = dict(self.ctx.db.execute("SELECT msg_id, rowid FROM archive").fetchall())
        self.ctx.db.execute("VACUUM")
        # SQLite 3.45 的 VACUUM 會保留 rowid（xfer 最佳化），只呼叫 VACUUM 驗不到錯位。
        # 這裡照 VACUUM／表重建「可以」做的事，把 archive 用相反順序重抄一次，讓 rowid 真的重排。
        db = self.ctx.db
        ddl = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='archive'").fetchone()[0]
        with db:
            for trig in ("archive_fts_ai", "archive_fts_ad", "archive_fts_au"):
                db.execute(f"DROP TRIGGER {trig}")
            db.execute("ALTER TABLE archive RENAME TO archive_old")
            db.execute(ddl)
            db.execute("INSERT INTO archive SELECT * FROM archive_old ORDER BY ts DESC")
            db.execute("DROP TABLE archive_old")
        self.assertTrue(line_facts.ensure(db))
        after = dict(db.execute("SELECT msg_id, rowid FROM archive").fetchall())
        self.assertNotEqual(before, after)  # 真的重排了（舊版綁 archive.rowid 的觸發器在這裡會刪錯列）
        self.assertEqual(after["m4"], 1)
        with self.ctx.db:
            self.ctx.db.execute("DELETE FROM archive WHERE msg_id='m1'")
            self.ctx.db.execute("UPDATE archive SET content='第2則：改成羅勒' WHERE msg_id='m2'")
        self.assertEqual(line_facts.search(self.ctx.db, "大阪"), [])
        self.assertEqual(line_facts.search(self.ctx.db, "九層塔"), [])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "羅勒")], ["m2"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "小婷")], ["m3"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "台中")], ["m4"])

    def test_casual_without_stopwords_is_not_recalled_lexically_m9(self):
        # 原本兩條記憶跟三句閒聊根本沒有共同的詞，recall_block 怎麼寫都回 ""，測不到錯誤行為。
        # 加一條跟「我在看電視」共用「電視」的記憶：單詞命中（錯誤行為）時這裡會失敗；再用回憶題當對照組，
        # 證明 recall_block 本身是會撈東西的。
        memories = [_mem("tp", "去年搬到臺北市信義區，工作離捷運站很近", 5),
                    _mem("xc", "絕對不吃香菜，買麵都要特別提醒老闆", 4),
                    _mem("tv", "客廳電視櫃下面放著兩台遊戲機", 5)]
        old = line_memcheck.number("search_lex_need2")
        line_memcheck.set_number("search_lex_need2", 1)
        self.addCleanup(line_memcheck.set_number, "search_lex_need2", old)
        for casual in ("外面好吵", "週末好短", "我在看電視"):
            self.assertFalse(set(line_facts.query_tokens(casual)) & line_facts._STOP_GRAMS)
            self.assertTrue(line_facts.query_tokens(casual), casual)  # 不靠停用詞把整句吃掉
            self.assertEqual(self.ctx.recall_block(memories, casual, ""), "", casual)
        self.assertIn("電視櫃", self.ctx.recall_block(memories, "你還記得我客廳電視櫃放了什麼嗎", ""))


if __name__ == "__main__":
    unittest.main()

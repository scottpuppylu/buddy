"""只用假資料與暫存資料庫。"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_inner  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402

NOW = int(time.mktime((2026, 11, 20, 20, 0, 0, 0, 0, -1)))


def make_ctx(tmp):
    ctx = LC.LineContext(os.path.join(tmp, "archive.sqlite3"))
    ctx.start_sync = lambda webui: None
    return ctx


class FakeWeb:
    def __init__(self, ctx, reply=None):
        self.context = ctx
        self.reply = reply
        self.items = {}
        self.next = 1
        self.posts = 0
        self.bodies = []
        self.lose_reply = 0

    async def call(self, method, path, json=None, **_):
        if path == "/api/chat/completions":
            self.bodies.append(json)
            return {"choices": [{"message": {"content": json_dump(self.reply)}}]}
        if path == "/api/v1/memories/" and method == "GET":
            return [dict(m) for m in self.items.values()]
        if path == "/api/v1/memories/add":
            self.posts += 1
            ident = f"m{self.next}"
            self.next += 1
            self.items[ident] = {"id": ident, **json, "created_at": int(time.time()), "updated_at": int(time.time())}
            if self.lose_reply:
                self.lose_reply -= 1
                raise httpx.ReadTimeout("lost")
            return dict(self.items[ident])
        if path.endswith("/update"):
            self.posts += 1
            ident = path.split("/")[-2]
            self.items[ident] = {**self.items.get(ident, {"id": ident}), **json, "updated_at": int(NOW)}
            if self.lose_reply:
                self.lose_reply -= 1
                raise httpx.ReadTimeout("lost")
            return dict(self.items[ident])
        raise AssertionError((method, path))


def json_dump(obj):
    return json.dumps(obj, ensure_ascii=False)


class NegationA1Tests(unittest.TestCase):
    """否定位置與範圍（至少 60 句繁中對偶與複合詞測試）。"""

    CASES = [
        # (evidence_clause, content, expect_flipped)
        ("我特別不喜歡吃香菜", "喜歡吃香菜", True),
        ("我特別不喜歡吃香菜", "不喜歡吃香菜", False),
        ("我最愛喝無糖綠茶", "最愛綠茶", False),
        ("我最愛喝無糖綠茶", "不愛綠茶", True),
        ("我沒事啦今天心情好", "今天心情好", False),
        ("我沒事啦今天心情好", "心情不好", True),
        ("我超怕無聊的週末", "怕無聊的週末", False),
        ("點了一杯冰美式去冰無糖", "喜歡喝無糖美式", False),
        ("喝無辣的泡菜鍋", "吃泡菜鍋", False),
        ("買了無線耳機", "買了耳機", False),
        ("覺得這家店挺不錯的", "覺得這家店不錯", False),
        ("我覺得分別送禮比較好", "分別送禮比較好", False),
        ("我們區別對待", "區別對待", False),
        ("別人的事少管", "少管別人的事", False),
        ("買了別的口味", "買了其他口味", False),
        ("真是無奈的決定", "無奈的決定", False),
        ("其實我無所謂", "對此無所謂", False),
        ("你說的沒錯", "認同對方的話", False),
        ("這件事沒問題", "事情可以處理", False),
        ("早起晚起我都沒差", "早起晚起都沒差", False),
        ("實在沒辦法值班", "沒辦法值班", False),
        ("沒辦法答應這個要求", "答應這個要求", True),
        ("不僅喜歡喝茶還喜歡咖啡", "喜歡喝茶", False),
        ("不妨明天去走走", "明天去走走", False),
        ("這點小傷不要緊", "這點小傷不要緊", False),
        ("這家餐廳不愧是名店", "餐廳是名店", False),
        ("這部片還不至於難看", "還不至於難看", False),
        ("今天未必會下雨", "未必會下雨", False),
        ("今天非得值班不可", "得值班", False),
        ("不是不喜歡貓", "喜歡貓", False),
        ("不是不喜歡貓", "不喜歡貓", True),
        ("我不吃香菜也不喝咖啡", "吃香菜", True),
        ("我不吃香菜也不喝咖啡", "不吃香菜", False),
        ("我不吃香菜也不喝咖啡", "喝咖啡", True),
        ("我不吃香菜也不喝咖啡", "不喝咖啡", False),
        ("我沒空煮飯所以叫了披薩", "叫了披薩", False),
        ("我沒空煮飯所以叫了披薩", "有空煮飯", True),
        ("我不累但想睡覺", "想睡覺", False),
        ("我不累但想睡覺", "覺得很累", True),
        ("我不想出門只想在家打電動", "想在家打電動", False),
        ("我不想出門只想在家打電動", "想出門", True),
        ("我喜歡吃飯不喜歡吃麵", "喜歡吃飯", False),
        ("我喜歡吃飯不喜歡吃麵", "喜歡吃麵", True),
        ("我喜歡吃飯不喜歡吃麵", "不喜歡吃麵", False),
        ("我去台北玩沒有買伴手禮", "去台北玩", False),
        ("我去台北玩沒有買伴手禮", "買了伴手禮", True),
        ("我去台北玩沒有買伴手禮", "沒有買伴手禮", False),
        ("對花生完全不過敏", "對花生過敏", True),
        ("對花生完全不過敏", "對花生不過敏", False),
        ("問他喜不喜歡這家店", "喜歡這家店", False),
        ("問我方不方便見面", "方便見面", False),
        ("這家拉麵不錯我很喜歡", "很喜歡這家拉麵", False),
        ("這家拉麵不錯我很喜歡", "不喜歡這家拉麵", True),
        ("我沒有養貓", "沒有養貓", False),
        ("我沒有養貓", "有養貓", True),
        ("以前喝三杯現在不喝了", "現在不喝咖啡", False),
        ("以前喝三杯現在不喝了", "現在每天喝咖啡", True),
        ("雖然沒錢但很快樂", "很快樂", False),
        ("雖然沒錢但很快樂", "很有錢", True),
        ("不吃辣但是愛吃甜食", "愛吃甜食", False),
        ("不吃辣但是愛吃甜食", "愛吃辣", True),
        ("沒有吃早餐就出門", "吃早餐", True),
        ("對海鮮不會過敏", "對海鮮過敏", True),
        ("吃飽了沒問題", "吃飽了", False),
    ]

    def test_sixty_plus_negation_cases(self):
        self.assertGreaterEqual(len(self.CASES), 60)
        for clause, content, want in self.CASES:
            with self.subTest(clause=clause, content=content):
                self.assertEqual(line_memcheck.negation_flipped(clause, content), want)

    def test_a_not_a_questions_are_not_negations(self):
        self.assertEqual(line_memcheck.negations("喜不喜歡看電影"), 0)
        self.assertEqual(line_memcheck.negations("方不方便借過"), 0)


class SubjectA2Tests(unittest.TestCase):
    """主詞檢查用的句子。"""

    def setUp(self):
        import test_memx_write as W
        self.case = W.Base()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def kinds(self, content, evidence, subject):
        web = self.case.run_review([evidence], [{"type": "user", "content": content, "evidence": evidence, "subject": subject}])
        return [(m["content"], m["type"]) for m in web.items.values()]

    def test_someone_elses_news_is_kept_as_theirs(self):
        cases = [
            ("他哥換工作了", "我哥跟我說他換工作了"),
            ("他朋友要去日本", "朋友跟我說他要去日本"),
            ("他媽媽不吃辣", "我媽說她不吃辣"),
            ("他同事要離職", "我聽說同事明天要離職"),
            ("他室友超愛吃辣", "我覺得室友超愛吃辣"),
            ("他哥換了新工作", "我哥昨天打電話來，他換工作了"),
        ]
        for content, evidence in cases:
            with self.subTest(content=content, evidence=evidence):
                self.assertEqual(self.kinds(content, evidence, "other"), [(content, "context")])

    def test_his_own_news_is_kept_as_his(self):
        cases = [
            ("使用者不吃香菜", "我跟室友說我不吃香菜"),
            ("常去爬山", "我跟朋友常去爬山"),
            ("使用者超愛吃辣", "朋友說我超愛吃辣"),
            ("要去看醫生", "我陪我媽去看醫生"),
            ("年底要去日本玩", "我和我老公年底要去日本玩"),
            ("一起養了貓", "我跟我女友一起養了貓"),
        ]
        for content, evidence in cases:
            with self.subTest(content=content, evidence=evidence):
                self.assertEqual(self.kinds(content, evidence, "self"), [(content, "user")])


class WriteConsistencyA6Tests(unittest.TestCase):
    """記憶事件和寫入帳。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = make_ctx(self.tmp.name)
        self.addCleanup(self.ctx.db.close)

    def test_same_batch_double_replace_keeps_latest_t42(self):
        web = FakeWeb(self.ctx)
        existing = [{"id": "m1", "content": "一天喝三杯咖啡", "type": "user", "path": "line/preferences",
                     "created_at": NOW - 1000}]
        web.items["m1"] = dict(existing[0])
        entries = [
            {"content": "一天喝兩杯咖啡", "type": "user", "path": "line/preferences",
             "replace_id": "m1", "previous": "一天喝三杯咖啡",
             "source": {"evidence": "一天改喝兩杯", "said_at": NOW - 20, "speaker": "user"}},
            {"content": "一天喝一杯咖啡", "type": "user", "path": "line/preferences",
             "replace_id": "m1", "previous": "一天喝三杯咖啡",
             "source": {"evidence": "又改成一天一杯", "said_at": NOW - 10, "speaker": "user"}},
        ]
        remaining, written = asyncio.run(line_memory.save_memories(web, entries, existing))
        self.assertEqual(remaining, [])
        self.assertEqual(written, 2)
        self.assertEqual(web.items["m1"]["content"], "一天喝一杯咖啡")

    def test_track_duplicate_add_closes_previous_active_t42(self):
        with self.ctx.db:
            line_facts.track(self.ctx.db, "add", "m1", None, "第一版", now=NOW - 10)
            line_facts.track(self.ctx.db, "add", "m1", None, "第二版", now=NOW)
        active = self.ctx.db.execute(
            "SELECT version, content, invalid_at, superseded_by FROM memory_validity WHERE memory_id='m1' ORDER BY version"
        ).fetchall()
        self.assertEqual(len(active), 2)
        self.assertIsNotNone(active[0][2])
        self.assertEqual(active[0][3], active[1][0])
        self.assertIsNone(active[1][2])

    def test_attach_source_still_logs_memory_event_v21(self):
        web = FakeWeb(self.ctx)
        web.lose_reply = 1
        entry = {"content": "喜歡無糖綠茶", "type": "user", "path": "line/preferences", "importance": 3,
                 "source": {"evidence": "喜歡無糖綠茶", "said_at": NOW, "speaker": "user", "channel": "line"}}
        asyncio.run(line_memory.save_memories(web, [entry], []))
        # 打開設定頁先標成無出處
        self.ctx.mark_unsourced(list(web.items.values()))
        asyncio.run(line_memory.save_memories(web, [], list(web.items.values())))
        events = self.ctx.memory_events(10)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["op"], events[0]["memory_id"]), ("add", "m1"))
        self.assertEqual(self.ctx.importance_of().get("m1"), 3)
        self.assertEqual(line_facts.outbox_counts(self.ctx.db), {"committed": 1})

    def test_profile_memory_can_be_replaced_v29(self):
        existing = [{"id": "p1", "content": "住嘉義", "type": "user", "path": "profile/location", "created_at": NOW - 500}]
        web = FakeWeb(self.ctx, {
            "memories": [{"type": "user", "content": "原本住嘉義，11/20 搬到台北", "evidence": "我搬到台北了", "replace_id": "p1"}],
            "corrections": [],
        })
        web.items["p1"] = dict(existing[0])
        _, proposed = asyncio.run(line_memory.review(
            web, "deepseek-flash", [{"id": "u1", "role": "user", "content": "我搬到台北了", "timestamp": NOW}],
            "", existing, summarise=False))
        sent_saved = json.loads(web.bodies[0]["messages"][1]["content"])["saved_memories"]
        self.assertTrue(sent_saved[0]["can_replace"])
        self.assertEqual(len(proposed), 1)
        self.assertEqual(proposed[0].get("replace_id"), "p1")
        self.assertEqual(proposed[0]["path"], "profile/location")

    def test_resurrects_checks_polarity_v30(self):
        self.ctx.log_memory_event("add", "m1", None, "不吃香菜", now=NOW - 1000)
        self.ctx.log_memory_event("update", "m1", "不吃香菜", "吃香菜", now=NOW - 500,
                                  evidence={"said_at": NOW - 500, "speaker": "user"})
        # 相反極性的新記憶不該被當成復活舊說法
        self.assertFalse(line_facts.resurrects(self.ctx.db, "吃香菜", NOW - 600))
        # 相同極性的舊說法仍擋
        self.assertTrue(line_facts.resurrects(self.ctx.db, "不吃香菜", NOW - 600))
        # 設定頁可調門檻
        self.assertIn("resurrect_pct", line_memcheck.NUMBERS)


class AbsolutizeA7Tests(unittest.TestCase):
    """absolutize 不破壞歌名與書名，並保留年份。"""

    def test_titles_not_corrupted_and_years_preserved(self):
        nov4 = int(time.mktime((2026, 11, 4, 20, 0, 0, 0, 0, -1)))
        dec28 = int(time.mktime((2026, 12, 28, 20, 0, 0, 0, 0, -1)))
        self.assertEqual(line_memcheck.absolutize("喜歡聽明天會更好", nov4), ("喜歡聽明天會更好", None))
        self.assertEqual(line_memcheck.absolutize("想看〈明天過後〉", nov4), ("想看〈明天過後〉", None))
        self.assertEqual(line_memcheck.absolutize("常唱「明天會更好」", nov4), ("常唱「明天會更好」", None))
        self.assertEqual(line_memcheck.absolutize("下個月去大阪", nov4), ("2026年12月去大阪", None))
        self.assertEqual(line_memcheck.absolutize("下週三回老家", dec28), ("2027/1/6回老家", "2027-01-06"))
        # 同年相對日期保持原本格式
        self.assertEqual(line_memcheck.absolutize("明天要去看牙醫", NOW), ("11/21要去看牙醫", "2026-11-21"))
        # 毫秒時間戳正常處理
        self.assertEqual(line_memcheck.absolutize("明天要去看牙醫", NOW * 1000), ("11/21要去看牙醫", "2026-11-21"))


class WriteMiscGTests(unittest.TestCase):
    """寫入的其他情形。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = make_ctx(self.tmp.name)
        self.addCleanup(self.ctx.db.close)

    def test_cosine_and_delete_fact_sender_and_model_reset_v24_t14(self):
        self.assertEqual(line_inner._cosine([1.0, 0.0, 0.0], [1.0, 0.0]), 0.0)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        fid = line_inner.add_fact(db, "alice", "like", "小星喜歡看海")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS inner_self_vec (id INTEGER PRIMARY KEY, vec TEXT NOT NULL)")
            db.execute("INSERT INTO inner_self_vec VALUES (?, ?)", (fid, json.dumps([1.0, 0.0])))
        # 刪別的 sender 不得刪掉 alice 的向量
        line_inner.delete_fact(db, "bob", fid)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM inner_self_vec WHERE id=?", (fid,)).fetchone()[0], 1)

        class FakeEmbed:
            def __init__(self, model_dir, dim):
                self.model_dir = Path(model_dir)
                self.dim = dim

            def available(self):
                return True

            def embed(self, texts, prefix):
                return [[1.0] * self.dim for _ in texts]

        db2 = sqlite3.connect(":memory:")
        self.addCleanup(db2.close)
        fid2 = line_inner.add_fact(db2, "alice", "like", "小星喜歡看海")
        asyncio.run(line_inner.index_facts(db2, "alice", FakeEmbed("models/e5-a", 3)))
        self.assertEqual(len(line_inner._vectors(db2, "alice")[fid2]), 3)
        asyncio.run(line_inner.index_facts(db2, "alice", FakeEmbed("models/e5-b", 4)))
        self.assertEqual(len(line_inner._vectors(db2, "alice")[fid2]), 4)

    def test_rank_does_not_let_recency_beat_high_semantic_v25(self):
        rows = [
            (1, "like", "小星喜歡在雨天喝熱茶看書", NOW - 300 * 86400),
            (2, "like", "小星喜歡星期五吃炸雞", NOW - 10),
        ]
        # 兩者字面重疊都是 0；舊的語意強（3.5）、新的語意弱（1.4）
        picked = line_inner.rank(rows, set(), {1: 3.5, 2: 1.4}, NOW, limit=2)
        self.assertEqual(picked[0][1], "小星喜歡在雨天喝熱茶看書")

    def test_self_update_includes_relevant_older_fact_beyond_30_v26(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_inner.init(db)
        first = line_inner.add_fact(db, "u", "dislike", "小星最討厭吃香菜了", now=NOW - 1000)
        for i in range(44):
            # 產生互不重疊、互不相干的句子
            cjk = "".join(chr(0x4E10 + ((i * 7 + k) % 1500)) for k in range(6))
            line_inner.add_fact(db, "u", "fact", f"小星記得第{i}件{cjk}", now=NOW - 500 + i)
        web = FakeWeb(self.ctx)
        web.reply = {"mood": "平靜", "level": 0, "cause": "", "self": []}
        asyncio.run(line_inner.update(db, web, "u", "香菜好吃嗎", "我現在覺得香菜還可以",
                                      now=NOW, want_mood=False, want_self=True))
        prompt_text = web.bodies[0]["messages"][0]["content"]
        self.assertIn(f"{first}.", prompt_text)
        self.assertIn("香菜", prompt_text)
        self.assertIn("self_prompt_limit", line_memcheck.NUMBERS)

    def test_self_update_drops_stale_seq_t13(self):
        # 舊心情的 epoch（心情歸零就換代）跟舊模型一起拿掉；輪次編號改由 line_inner.after_turn 自己編
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_inner.init(db)
        seq1, seq2 = 1, 2
        web2 = FakeWeb(self.ctx, {"self": [{"kind": "like", "text": "小星喜歡第二輪"}]})
        web1 = FakeWeb(self.ctx, {"self": [{"kind": "like", "text": "小星喜歡第一輪"}]})
        asyncio.run(line_inner.update(db, web2, "u", "p2", "我喜歡第二輪", want_mood=False, want_self=True,
                                      seq=seq2))
        asyncio.run(line_inner.update(db, web1, "u", "p1", "我喜歡第一輪", want_mood=False, want_self=True,
                                      seq=seq1))
        texts = [r[2] for r in line_inner.facts(db, "u")]
        self.assertEqual(texts, ["小星喜歡第二輪"])

    def test_said_picks_latest_matching_quote_t50(self):
        quotes = [("我喜歡喝無糖綠茶", "u1", 100), ("我喜歡喝無糖綠茶", "u9", 900)]
        self.assertEqual(line_memory._said(quotes, "喜歡喝無糖綠茶"), ("u9", 900))

    def test_remember_writes_what_he_asked_v61(self):
        """他叫她記的就記，不用字詞擋。"""
        web = FakeWeb(self.ctx)
        for text, said in (("使用者對花生不過敏", "我對花生不過敏"), ("他哥超愛吃辣", "我哥跟我說他超愛吃辣")):
            saved = asyncio.run(line_memory.remember(web, text, memory_type="user", path="line/preferences", evidence=said))
            self.assertTrue(saved.get("id"))
        self.assertEqual(line_facts.held(self.ctx.db), [])
        web.items.clear()

        # 假設／取消仍照舊允許手動記住
        res_hyp = asyncio.run(line_memory.remember(
            web, "下個月去大阪", memory_type="context", path="line/agreements",
            evidence="如果下個月有空就去大阪"))
        self.assertTrue(res_hyp.get("id"))
        self.assertEqual(len(web.items), 1)

        # 有未收尾 outbox 時會順便對帳
        op = line_facts.outbox_begin(self.ctx.db, "add", "喜歡看電影", "user", "line/preferences",
                                     source={"evidence": "喜歡看電影", "said_at": NOW, "speaker": "user"},
                                     now=int(time.time()))
        res_ok = asyncio.run(line_memory.remember(web, "我固定週五游泳", memory_type="user", path="line/preferences"))
        self.assertTrue(res_ok.get("id"))
        row = self.ctx.db.execute("SELECT state FROM memory_outbox WHERE op_id=?", (op,)).fetchone()
        self.assertEqual(row[0], "retried")
        self.assertEqual(line_facts.outbox_open(self.ctx.db), [])
        self.assertTrue(any(m["content"] == "喜歡看電影" for m in web.items.values()))


if __name__ == "__main__":
    unittest.main()

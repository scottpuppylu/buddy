"""記憶拿現成開源零件。全部假資料、暫存資料庫，不打 API。

- OpenCC 折疊：一對一字表、手寫表優先、一對多的字不收、開關切換斷詞版本。
- 查詢拆句、稱呼對照表（預設關，關著跟舊行為一樣）。
- certainty：關鍵事實、分類遺忘速度、待續話題到期；small_block 關鍵優先。
- 很像的兩條配成一對（line_consolidate，不叫模型）；以前夜間整併的紀錄看得到、可以整晚回滾。
- 情緒錨點。

- 兩個面板都有「記憶零件」，設定存得回來；預設值也對。
- ebbingflow 相對時間金標（繁中）：缺口只列出、不修（KNOWN_GAPS；修好了測試會提醒把那一項拿掉）。
"""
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

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import her_name  # noqa: E402
import line_consolidate as CS  # noqa: E402
import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_inner  # noqa: E402
import line_kmerge  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_memreuse as MR  # noqa: E402
import line_nightly as N  # noqa: E402
import settings_doc_rows  # noqa: E402

DAY = 86400
NOW = int(time.mktime((2026, 11, 20, 20, 0, 0, 0, 0, -1)))
NIGHT = time.strftime("%Y-%m-%d", time.localtime(NOW))

DEFAULT_ON = {"evidence_lines", "opencc_fold", "critical_keep",  # consolidate_dry 已刪
              "query_split",
              "emotion_anchor", "version_mark", "episodes", "alias_suggest"}


def reset_memreuse():
    MR._on.clear()
    MR._on.update({k: d for k, (_, d) in MR.SWITCHES.items()})
    MR._numbers.clear()
    MR._numbers.update({k: d for k, (_, d, _lo, _hi) in MR.NUMBERS.items()})
    MR._words.clear()
    MR._words.update({k: [w for w in d.split(",") if w] for k, (_, d) in MR.WORDS.items()})
    MR._aliases[:] = []
    line_facts.set_opencc(True)


class Base(unittest.TestCase):
    def setUp(self):
        reset_memreuse()
        self.addCleanup(reset_memreuse)

    def make_ctx(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ctx = LC.LineContext(os.path.join(tmp.name, "archive.sqlite3"))
        ctx.start_sync = lambda webui: None
        self.addCleanup(ctx.db.close)
        return ctx


# ---- 預設值 ---------------------------------------------------------------------------
class Defaults(Base):
    def test_switch_defaults_follow_work_order(self):
        self.assertEqual({k for k, (_, d) in MR.SWITCHES.items() if d}, DEFAULT_ON)
        for name in MR.SWITCHES:
            self.assertEqual(MR.on(name), name in DEFAULT_ON, name)

    def test_number_defaults_in_range(self):
        for name, (_, default, low, high) in MR.NUMBERS.items():
            self.assertTrue(low <= default <= high, name)

    def test_apply_on_empty_settings_keeps_defaults(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        MR._on["episodes"] = False  # 預設開：先改成關，看 apply 會不會蓋回預設
        MR.apply(db, "u")
        for name in MR.SWITCHES:
            self.assertEqual(MR.on(name), name in DEFAULT_ON, name)
        self.assertTrue(line_facts.OPENCC_FOLD)
        self.assertEqual(MR.aliases(), [])

    def test_off_means_old_behaviour(self):
        q = "你還記得我們上次說的墾丁之旅嗎"
        MR._on["query_split"] = False  # 預設開了，這題測「關掉時跟舊版一樣」
        self.assertEqual(MR.queries(q), [q])
        self.assertEqual(MR.split_query(q), [q])
        self.assertEqual(MR.expand_aliases("小星"), "小星")
        MR._on["critical_keep"] = False
        self.assertFalse(MR.is_critical(3))


# ---- 佐證回報行號 ----------------------------------------------------------------------
NUMBERED = {1: ("user", "我上週去墾丁衝浪，超好玩"), 2: ("assistant", "聽起來很棒耶"), 3: ("user", "下次想去宜蘭")}
USER_LINES = ["我上週去墾丁衝浪，超好玩", "下次想去宜蘭"]


class EvidenceLines(Base):
    def resolve(self, **item):
        return MR.resolve_evidence({"content": "他上週去墾丁衝浪", **item}, NUMBERED, USER_LINES)

    def test_line_number_gives_his_words(self):
        self.assertEqual(self.resolve(evidence="墾丁衝浪超好玩", evidence_lines=[1]), "我上週去墾丁衝浪，超好玩")
        self.assertEqual(self.resolve(evidence="墾丁衝浪超好玩", evidence_lines=1), "我上週去墾丁衝浪，超好玩")

    def test_exact_evidence_kept(self):
        self.assertEqual(self.resolve(evidence="去墾丁衝浪", evidence_lines=[1, 3]), "去墾丁衝浪")

    def test_bad_lines_fall_back(self):
        for lines in ([2], [99], "1", True, [True], None, []):
            self.assertIsNone(self.resolve(evidence="墾丁衝浪超好玩", evidence_lines=lines), lines)
        self.assertIsNone(self.resolve(evidence="x"))
        # 指到他的話、但跟內容一個詞都沒重疊
        self.assertIsNone(self.resolve(evidence="", evidence_lines=[3]))

    def web(self, ctx, reply):
        class Web:
            model = "deepseek-flash"
            context = ctx

            def __init__(self):
                self.bodies = []

            async def call(self, method, path, json=None, **_):  # noqa: A002
                assert path == "/api/chat/completions", path
                self.bodies.append(json)
                return {"choices": [{"message": {"content": __import__("json").dumps(reply, ensure_ascii=False)}}]}
        return Web()

    BATCH = [{"id": "u1", "role": "user", "content": "我上週去墾丁衝浪，超好玩", "timestamp": NOW},
             {"id": "a1", "role": "assistant", "content": "聽起來很棒耶", "timestamp": NOW + 1},
             {"id": "u2", "role": "user", "content": "下次想去宜蘭", "timestamp": NOW + 2}]
    REPLY = {"memories": [{"type": "shared", "content": "他上週去墾丁衝浪", "evidence": "墾丁衝浪超好玩",
                           "evidence_lines": [1]}], "corrections": []}

    def review(self, web):
        _, proposed = asyncio.run(line_memory.review(web, "deepseek-flash", self.BATCH, "", [], summarise=False))
        return proposed, web.bodies[0]

    def test_review_uses_line_numbers(self):
        web = self.web(self.make_ctx(), self.REPLY)
        proposed, body = self.review(web)
        self.assertIn(MR.EVIDENCE_LINES_RULE, body["messages"][0]["content"])
        sent = json.loads(body["messages"][1]["content"])["messages"]
        self.assertEqual([m["n"] for m in sent], [1, 2, 3])
        self.assertEqual(len(proposed), 1)
        self.assertEqual(proposed[0]["source"]["evidence"], "我上週去墾丁衝浪，超好玩")
        self.assertEqual(proposed[0]["source"]["msg_id"], "u1")

    def test_review_off_is_old_verbatim_check(self):
        MR._on["evidence_lines"] = False
        web = self.web(self.make_ctx(), self.REPLY)
        proposed, body = self.review(web)
        self.assertNotIn(MR.EVIDENCE_LINES_RULE, body["messages"][0]["content"])
        self.assertNotIn("n", json.loads(body["messages"][1]["content"])["messages"][0])
        self.assertEqual(proposed, [])  # 抄得不準、沒有行號可用：照舊丟掉

    def test_review_fallback_when_line_points_to_her(self):
        reply = {"memories": [{"type": "shared", "content": "他上週去墾丁衝浪", "evidence": "去墾丁衝浪",
                               "evidence_lines": [2]}], "corrections": []}
        proposed, _ = self.review(self.web(self.make_ctx(), reply))
        self.assertEqual([p["source"]["evidence"] for p in proposed], ["去墾丁衝浪"])  # 逐字比對後備


# ---- 情緒錨點 ----------------------------------------------------------------
class Emotion(EvidenceLines):
    def test_rule_only_when_on(self):
        MR._on["emotion_anchor"] = False
        web = self.web(self.make_ctx(), {"memories": [], "corrections": []})
        self.review(web)
        system = web.bodies[0]["messages"][0]["content"]
        self.assertNotIn(MR.EMOTION_RULE, system)

    def test_emotion_anchor_bumps_importance(self):
        MR._on.update(emotion_anchor=True)
        batch = [{"id": "u1", "role": "user", "content": "今天比賽輸了，我好難過，一直在想哪裡做錯", "timestamp": NOW}]
        reply = {"memories": [{"type": "episode", "content": "11/20 比賽輸了，他很難過", "evidence": "今天比賽輸了",
                               "evidence_lines": [1], "importance": 2, "emotional_weight": 9}], "corrections": []}
        web = self.web(self.make_ctx(), reply)
        _, proposed = asyncio.run(line_memory.review(web, "deepseek-flash", batch, "", [], summarise=False))
        system = web.bodies[0]["messages"][0]["content"]
        self.assertIn(MR.EMOTION_RULE, system)
        self.assertEqual(proposed[0]["importance"], 3)
        self.assertEqual(MR.emotion_importance({"emotional_weight": 5}, 2), 2)
        self.assertEqual(MR.emotion_importance({"emotional_weight": True}, 2), 2)

    def test_emotion_anchor_text_is_kept_as_she_wrote_it(self):
        """不再用字詞刪她寫的句子。「夥伴的回應不寫進他的記憶」寫在規則裡，由她照做。"""
        MR._on.update(emotion_anchor=True)
        batch = [{"id": "u1", "role": "user", "content": "今天比賽輸了，我好難過，一直在想哪裡做錯", "timestamp": NOW},
                 {"id": "a1", "role": "assistant", "content": "你已經很努力了，我陪你", "timestamp": NOW}]
        reply = {"memories": [{"type": "episode", "content": "11/20 比賽輸了，他很難過，小星安慰他已經很努力了",
                               "evidence": "今天比賽輸了", "evidence_lines": [1], "importance": 2,
                               "emotional_weight": 9}], "corrections": []}
        web = self.web(self.make_ctx(), reply)
        _, proposed = asyncio.run(line_memory.review(web, "deepseek-flash", batch, "", [], summarise=False))
        self.assertIn(MR.EMOTION_RULE, web.bodies[0]["messages"][0]["content"])
        self.assertIn(her_name.HER + "的回應", MR.EMOTION_RULE)
        self.assertEqual([p["content"] for p in proposed], ["11/20 比賽輸了，他很難過，小星安慰他已經很努力了"])
        self.assertEqual(proposed[0]["importance"], 3)

    def test_she_decides_how_strong_it_was(self):
        """「我考砸了，我不知道該怎麼辦」以前沒有詞就不問她；「這題數學讓我崩潰哈哈」有詞也由她說不用記。"""
        MR._on["emotion_anchor"] = True
        for said in ("我考砸了，我不知道該怎麼辦", "我被錄取了啊啊啊啊", "我今天真的撐不下去", "這題數學讓我崩潰哈哈", "好想死喔又要上班"):
            web = self.web(self.make_ctx(), {"memories": [], "corrections": []})
            batch = [{"id": "u1", "role": "user", "content": said, "timestamp": NOW}]
            _, proposed = asyncio.run(line_memory.review(web, "deepseek-flash", batch, "", [], summarise=False))
            self.assertIn(MR.EMOTION_RULE, web.bodies[0]["messages"][0]["content"], said)
            self.assertEqual(proposed, [])


# ---- OpenCC 折疊 ----------------------------------------------------------------------
class OpenCCFold(Base):
    def test_one_to_one_pairs_folded(self):
        self.assertEqual(line_facts.normalize_zh("伪装"), line_facts.normalize_zh("偽裝"))
        self.assertEqual(line_facts.normalize_zh("启动"), line_facts.normalize_zh("啟動"))
        self.assertEqual(line_facts.TOKENIZER_VERSION, line_facts.TOKENIZER_OPENCC)

    def test_taiwan_variants(self):
        pairs = dict(line_facts._OPENCC_PAIRS)
        self.assertEqual(pairs.get("伪"), "偽")  # OpenCC 的「僞」再換成台灣用字
        self.assertNotIn("僞", pairs.values())

    def test_one_to_many_not_folded(self):
        pairs = dict(line_facts._OPENCC_PAIRS)
        for char in "发后干里面台":
            self.assertNotIn(char, pairs, char)
        # 一對多的字改在第二層變體折疊（只給比對用）折成代表字，兩種寫法比起來一樣
        self.assertEqual(line_facts.normalize_zh("后"), line_facts.normalize_zh("後"))

    def test_hand_pairs_win(self):
        hand = dict(line_facts._HAND_PAIRS)
        for simp, trad in hand.items():
            self.assertEqual(line_facts.normalize_zh(simp), line_facts.normalize_zh(trad), simp)

    def test_switch_changes_tokenizer_version(self):
        self.assertTrue(line_facts.set_opencc(False))
        self.assertEqual(line_facts.TOKENIZER_VERSION, line_facts.TOKENIZER_BASE)
        self.assertNotEqual(line_facts.normalize_zh("伪"), line_facts.normalize_zh("偽"))
        self.assertEqual(line_facts.normalize_zh("着"), line_facts.normalize_zh("著"))  # 手寫表還在
        self.assertFalse(line_facts.set_opencc(False))
        self.assertTrue(line_facts.set_opencc(True))
        self.assertEqual(line_facts.TOKENIZER_VERSION, line_facts.TOKENIZER_OPENCC)

    def test_panel_switch_reaches_facts(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        MR.set_option(db, "u", "sw_opencc_fold", False)
        self.assertFalse(line_facts.OPENCC_FOLD)
        MR.apply(db, "u")
        self.assertFalse(line_facts.OPENCC_FOLD)
        MR.set_option(db, "u", "sw_opencc_fold", True)
        self.assertTrue(line_facts.OPENCC_FOLD)


# ---- 查詢拆句、稱呼對照表 -----------------------------------------------------------------
class SplitAndAlias(Base):
    def test_split_query(self):
        MR._on["query_split"] = True
        self.assertEqual(MR.split_query("你還記得我們上次說的墾丁之旅嗎"),
                         ["你還記得我們上次說的墾丁之旅嗎", "我們上次說的墾丁之旅嗎", "墾丁之旅"])
        self.assertEqual(MR.split_query("關於搬家的事，我想再問一次"), ["關於搬家的事，我想再問一次", "搬家"])
        long = "我今天去公司上班然後下班之後去健身房運動，回家路上買了晚餐，吃完就去洗澡睡覺了，明天還要早起"
        parts = MR.split_query(long)
        self.assertEqual(parts[0], long)
        self.assertIn("回家路上買了晚餐", parts)
        self.assertLessEqual(len(parts), 8)
        self.assertEqual(MR.split_query(""), [])

    def test_alias_parse_and_expand(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        msg = MR.set_option(db, "u", "alias", "阿星、小星\n麻糬,糬糬,麻糬\n貓、喵\n阿星、星星")
        self.assertIn("2 組", msg)
        self.assertEqual(MR.aliases(), [["阿星", "小星"], ["麻糬", "糬糬"]])  # 單字不收、重複叫法不收
        self.assertEqual(MR.expand_aliases("小星今天好嗎"), "小星今天好嗎")  # 開關關著
        MR._on["alias"] = True
        self.assertEqual(MR.expand_aliases("小星今天好嗎"), "小星（阿星）今天好嗎")
        self.assertEqual(MR.queries("麻糬呢"), ["麻糬（糬糬）呢"])
        MR.apply(db, "u")
        self.assertEqual(MR.aliases(), [["阿星", "小星"], ["麻糬", "糬糬"]])
        self.assertIn("清空", MR.set_option(db, "u", "alias", ""))


# ---- certainty、核心區 ---------------------------------------------------------
def mem(mid, content, days_ago, path="line/preferences"):
    at = NOW - days_ago * DAY
    return {"id": mid, "content": content, "path": path, "type": "user", "created_at": at, "updated_at": at}


class Certainty(Base):
    def setUp(self):
        super().setUp()
        self.ctx = self.make_ctx()
        self.ctx._levels = {"c": 2, "c1": 1, "p": 2, "e": 2, "t": 2}

    def cert(self, memory, memory_kind):
        return self.ctx.certainty(memory, memory_kind, now=NOW)

    def test_critical_not_vague(self):
        old = mem("c", "他對花生過敏", 400)
        MR._on["critical_keep"] = False
        self.assertEqual(self.cert(old, "preference"), "sure")  # 不因為久了就模糊，跟開關無關
        MR._on["critical_keep"] = True
        self.assertEqual(self.cert(old, "preference"), "sure")
        self.assertEqual(self.cert(mem("c1", "他對花生過敏", 400), "preference"), "vague")  # 只有摘要出處
        self.assertEqual(self.cert(mem("zz", "他對花生過敏", 1), "preference"), "bare")  # 沒出處照舊

    def test_no_forgetting_by_age(self):
        # 分類遺忘速度（decay_by_kind）拿掉；多久以前都不變模糊
        self.assertNotIn("decay_by_kind", MR.SWITCHES)
        pref, epi = mem("p", "他喜歡喝無糖綠茶", 3000), mem("e", "11/01 一起看了煙火", 3000, "line/shared/episodes")
        self.assertEqual((self.cert(pref, "preference"), self.cert(epi, "episode")), ("sure", "sure"))

    def test_topic_expiry_removed(self):
        # 定案話題不過期（不模擬遺忘），待續話題到期的開關、天數、程式分支都刪了；
        # 一時的事（temporary、沒日期）放多久都照樣是「現在」，「以前是這樣」只給帳本已失效的那條（past_block）
        self.assertNotIn("topic_expiry", MR.SWITCHES)
        self.assertNotIn("topic_days", MR.NUMBERS)
        db = self.ctx.db
        with db:
            line_facts.track(db, "add", "t", None, "內容t", label="review", now=NOW - DAY,
                             source={"evidence": "原話t", "said_at": NOW - DAY, "speaker": "user"})
        line_facts.set_meta(db, "t", "temporary")
        self.ctx.refresh_levels()
        self.ctx._levels = {"t": 2}
        self.assertEqual(self.cert(mem("t", "他在等比賽結果", 400), "agreement"), "sure")
        self.assertEqual(LC.TAGS["past"], " [以前是這樣]")

    def test_small_block_critical_first(self):
        """她標成最重要的一定在，不看內容有哪些字（吃蝦子會起疹子、吃頭孢會休克，以前沒有詞就會被擠掉）。"""
        memories = [mem(f"m{i}", f"他喜歡第{i}種飲料", i + 1) for i in range(LC.CORE_ITEMS + 3)]
        memories += [mem("rash", "他吃蝦子會起疹子", 300), mem("shock", "他吃頭孢會休克", 300),
                     mem("noisy", "他過敏性鼻炎的同事很吵", 300), mem("shop", "他覺得藥妝店很好逛", 300)]
        for mid, weight in (("rash", 3), ("shock", 3), ("noisy", 1), ("shop", 1)):
            self.ctx.db.execute("INSERT OR REPLACE INTO mem_importance VALUES (?, ?)", (mid, weight))
        self.ctx._levels = None
        block = self.ctx.small_block(memories, now=NOW)
        self.assertIn("他吃蝦子會起疹子", block)
        self.assertIn("他吃頭孢會休克", block)
        self.assertNotIn("同事很吵", block)
        self.assertNotIn("藥妝店", block)
        self.assertEqual(block.count("- 他喜歡第"), LC.CORE_ITEMS)  # 一般條目的名額不被吃掉


# ---- 配對、以前的夜間整併紀錄 ------------------------------------------------------------------------
PAIRS = {  # 早的、晚的、以前判成什麼
    "a": ("他養的橘貓叫麻糬", "他家橘貓的名字是麻糬", "repeats"),
    "c": ("他住在嘉義", "他搬到台北住了", "changes"),
    "e": ("他在學日文", "他日文課停掉了", "ends"),
}


class Consolidate(Base):
    def setUp(self):
        super().setUp()
        self.ctx = self.make_ctx()
        self.db = self.ctx.db
        self.db.executescript(N.SCHEMA)
        self.memories = []
        with self.db:
            for key, (old, new, _a) in PAIRS.items():
                for suffix, text, days in (("1", old, 9), ("2", new, 2)):
                    mid = key + suffix
                    line_facts.track(self.db, "add", mid, None, text, label="review", now=NOW - days * DAY,
                                     source={"evidence": "原話" + text, "said_at": NOW - days * DAY, "speaker": "user"})
                    self.memories.append({"id": mid, "content": text})
                kind = "contradiction" if key in "ce" else "duplicate"
                self.db.execute("INSERT INTO memory_review (ts, kind, ids, note) VALUES (?, ?, ?, '')",
                                (NOW, kind, json.dumps([key + "1", key + "2"])))

    def current(self, mid):
        return line_kmerge._current(self.db, mid)

    def state(self, mid):
        """(失效原因, 指向哪一條)：superseded_by 存的是那條的版本號，換回記憶 id。"""
        return self.db.execute("SELECT v.reason, k.memory_id FROM memory_validity v LEFT JOIN memory_validity k "
                               "ON k.version = v.superseded_by WHERE v.memory_id=? ORDER BY v.version DESC LIMIT 1",
                               (mid,)).fetchone()

    def sources(self, mid):
        return self.db.execute("SELECT COUNT(*) FROM memory_source WHERE memory_id=?", (mid,)).fetchone()[0]

    def test_her_own_things_never_paired_with_his(self):
        """line/self（她自己的事）和他的記憶不會被判成重複／更新而互相標失效。"""
        found, _skipped = CS.candidates(self.ctx, self.memories, close=CS._close(self.ctx, self.memories))
        self.assertIn(("a1", "a2"), [(o, n) for _g, o, n, *_r in found])
        for m in self.memories:
            if m["id"] == "a2":
                m["path"] = "line/self"
        found, skipped = CS.candidates(self.ctx, self.memories, close=CS._close(self.ctx, self.memories))
        self.assertNotIn(("a1", "a2"), [(o, n) for _g, o, n, *_r in found])
        self.assertEqual(skipped.get("self"), 1)

    def old_night(self):
        """以前夜間整併跑過的一晚：重複的加出處合併，更新、結束的把舊的標失效，計畫表記 applied（照當時存的樣子）。"""
        CS.ensure(self.db)
        with self.db:
            for key, (_old, _new, action) in PAIRS.items():
                old, new = key + "1", key + "2"
                keep, drop = (old, new) if action == "repeats" else (new, old)
                line_kmerge._merge_pair(self.db, keep, self.current(keep)[0], drop, self.current(drop)[0], NIGHT, NOW,
                                        kind=CS.KINDS[action], copy_sources=action == "repeats")
                self.db.execute("INSERT INTO consolidate_plan (ts, night, old_id, new_id, action, why, origin, digest, "
                                "state) VALUES (?, ?, ?, ?, ?, '以前的判斷', 'review', 'd', 'applied')",
                                (NOW, NIGHT, old, new, action))

    def test_old_night_is_listed_and_can_be_reverted(self):
        before = {mid: self.sources(mid) for mid in ("a1", "a2", "c1", "c2", "e1", "e2")}
        self.old_night()
        self.assertEqual(self.state("a2"), ("dup", "a1"))
        self.assertEqual(self.state("c1"), ("updated", "c2"))
        self.assertEqual(self.state("e1"), ("ended", "e2"))
        # 整併是整理、不是遺忘——原文和出處一定查得回來
        self.assertIn("他住在嘉義", self.ctx.past_block("他以前住在哪裡"))
        self.assertIn("他在學日文", self.ctx.past_block("他之前在學什麼"))
        self.assertEqual(self.db.execute("SELECT evidence FROM memory_source WHERE memory_id='c1'").fetchone()[0],
                         "原話他住在嘉義")
        panel = CS.panel_state(self.ctx)["nights"][0]
        self.assertEqual((panel["night"], panel["applied"]), (NIGHT, 3))
        self.assertEqual(line_kmerge.panel_state(self.ctx)["nights"], [])  # 面板只看 dup_merge
        self.assertIn("回滾 3 對", MR.panel_act(self.db, "u", self.ctx, "revert", NIGHT))
        for mid in ("a2", "c1", "e1"):
            self.assertIsNotNone(self.current(mid), mid)
        self.assertEqual({mid: self.sources(mid) for mid in before}, before)
        self.assertEqual({s for (s,) in self.db.execute("SELECT state FROM consolidate_plan")}, {"reverted"})
        found, skipped = CS.candidates(self.ctx, self.memories)  # 退回過的那幾對不再並排
        self.assertEqual((found, skipped.get("reverted")), ([], 3))

    def test_nobody_decides_for_her(self):
        """代做的判斷、字詞規則、開關和每晚上限都沒了；設定表裡還存著舊值也不會出錯。"""
        for name in ("nightly", "judge", "settle", "gate", "PROMPT", "QUALIFIERS", "STATE_WORDS"):
            self.assertFalse(hasattr(CS, name), name)
        for name in ("consolidate", "consolidate_dry"):
            self.assertNotIn(name, MR.SWITCHES)
            self.assertNotIn("memreuse_sw_" + name, settings_doc_rows.ROWS)
        self.assertNotIn("consolidate_max", MR.NUMBERS)
        for key, value in (("mr_sw_consolidate", "on"), ("mr_sw_consolidate_dry", "on"), ("mr_n_consolidate_max", "9")):
            line_inner.set_setting(self.db, "u", key, value)
        MR.apply(self.db, "u")
        self.assertFalse({"consolidate", "consolidate_dry", "consolidate_max"} & ({*MR._on} | {*MR._numbers}))
        self.assertEqual(MR.panel_state(self.db, "u", self.ctx)["consolidate"]["nights"], [])

    def test_panel_act_guards(self):
        self.assertEqual(MR.panel_act(self.db, "u", None, "revert", NIGHT), "記憶系統沒有連上。")
        self.assertEqual(MR.panel_act(self.db, "u", self.ctx, "revert", "昨天"), "要指定哪一晚。")
        self.assertIn("沒有可以回滾", MR.panel_act(self.db, "u", self.ctx, "revert", NIGHT))

    def test_judge_version_in_plan_digest(self):
        before = CS.plan_digest("a", "b")
        self.assertNotEqual(before, CS._digest("a", "b"))  # 規則改版前判的計畫不沿用
        with mock.patch.object(CS, "JUDGE_VERSION", "j9"):
            self.assertNotEqual(CS.plan_digest("a", "b"), before)


# ---- 面板 ------------------------------------------------------------------------------
class Panels(Base):
    def test_state_round_trip_through_web_panel(self):
        import line_web_panel
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)

        def act(op, value):
            return asyncio.run(line_web_panel.act(db, None, "u", {"op": op, "value": value}, {}))

        self.assertIn("打開", act("memreuse_sw_alias", True))
        self.assertIn("存好了", act("memreuse_n_version_top", "9"))
        self.assertIn("1～20", act("memreuse_n_version_top", "999"))
        self.assertIn("存好了", act("memreuse_w_recall_noise", "還記得、記得嗎"))
        act("memreuse_alias", "阿星、小星")
        reset_memreuse()
        state = MR.panel_state(db, "u")
        switches = {k: v for k, _l, v in state["switches"]}
        self.assertTrue(switches["alias"])
        self.assertEqual({k: v for k, _l, v, _lo, _hi in state["numbers"]}["version_top"], 9)
        self.assertEqual({k: v for k, _l, v in state["words"]}["recall_noise"], "還記得、記得嗎")
        self.assertEqual(state["alias"], "阿星、小星")
        self.assertFalse(state["consolidate"]["enabled"])
        act("memreuse_w_recall_noise", "default")
        self.assertIn("有印象嗎", MR.words("recall_noise"))
        self.assertEqual(act("memreuse_sw_nope", True), "不認得這個設定。")

    def test_removed_ones_are_gone_and_old_saved_values_are_harmless(self):
        """開關、數字、設定頁、程式都沒了；舊資料庫還存著舊值，讀設定和開設定頁都不會出錯，也不會再放那段字。"""
        import line_web_panel
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        gone = {"sw": ("extract_rules", "admit_unknown", "near_dup_e5"),
                "n": ("dup_cos_hi", "dup_cos_mid", "dup_lex_pct", "xl_top_k", "xl_sem_weight", "xl_min_score")}
        line_inner.init(db)
        for kind, names in gone.items():
            for name in names:
                line_inner.set_setting(db, "u", f"mr_{kind}_{name}", "on" if kind == "sw" else "7")
                self.assertNotIn(f"memreuse_{kind}_{name}", settings_doc_rows.ROWS)
                self.assertEqual(asyncio.run(line_web_panel.act(db, None, "u", {"op": f"memreuse_{kind}_{name}", "value": "1"}, {})),
                                 "不認得這個設定。", name)
        state = MR.panel_state(db, "u")
        shown = {row[0] for row in (*state["switches"], *state["numbers"])}
        self.assertFalse(shown & {n for names in gone.values() for n in names})
        for module, name in ((MR, "admit_note"), (MR, "EXTRACT_RULES"), (CS, "near_pairs"), (CS, "is_near_dup")):
            self.assertFalse(hasattr(module, name), name)

    def test_the_page_has_the_card(self):
        import line_control_page
        page = line_control_page.PAGE
        for needle in ("memreuse_sw_", "memreuse_n_", "memreuse_w_", "memreuse_alias", "memreuse_revert"):
            self.assertIn(needle, page)


# ---- ebbingflow 相對時間金標（繁中） ---------------------------------------------------------
# MMX920/ebbingflow tests/test_temporal_goldens.py（Apache-2.0）的英文金標換成繁中說法。
# side：past＝查詢（time_window）和寫入（absolutize）都該懂；future＝只有寫入；absolute＝只有查詢（寫入本來就是日期）。
GOLDENS = [
    ("今天", "2026-11-20", "past"), ("昨天", "2026-11-19", "past"), ("前天", "2026-11-18", "past"),
    ("1天前", "2026-11-19", "past"), ("3天前", "2026-11-17", "past"), ("5天前", "2026-11-15", "past"),
    ("三天前", "2026-11-17", "past"), ("一週前", "2026-11-13", "past"), ("一個月前", "2026-10-20", "past"),
    ("兩個月前", "2026-09-20", "past"), ("一年前", "2025-11-20", "past"), ("兩年前", "2024-11-20", "past"),
    ("去年今天", "2025-11-20", "past"),
    ("明天", "2026-11-21", "future"), ("2天後", "2026-11-22", "future"), ("10天後", "2026-11-30", "future"),
    ("五天後", "2026-11-25", "future"), ("兩週後", "2026-12-04", "future"), ("三週後", "2026-12-11", "future"),
    ("2023-10-27", "2023-10-27", "absolute"), ("2023/10/27", "2023-10-27", "absolute"),
    ("2025-01-01T12:00:00", "2025-01-01", "absolute"), ("1999/12/31", "1999-12-31", "absolute"),
]
# 已知缺口（先不修）。修好了測試會失敗，提醒把那一項拿掉。
# 缺口清空，之後新增的缺口會讓測試失敗。
KNOWN_GAPS = {
    "time_window": set(),
    "absolutize": set(),
}


def _label(date):
    y, m, d = (int(x) for x in date.split("-"))
    return f"{m}/{d}" if y == 2026 else f"{y}/{m}/{d}"


def golden_misses():
    misses = {"time_window": set(), "absolutize": set()}
    detail = []
    for phrase, want, side in GOLDENS:
        row = {"phrase": phrase, "want": want, "side": side}
        if side in ("past", "absolute"):
            got = LC.time_window(f"還記得{phrase}的事嗎", NOW)
            row["time_window"] = time.strftime("%Y-%m-%d", time.localtime(got[0])) if got else None
            # N 週／個月／年前是大約的說法，改給一段範圍；金標那天要落在範圍裡
            want_ts = time.mktime(time.strptime(want, "%Y-%m-%d"))
            if not got or not got[0] <= want_ts < got[1]:
                misses["time_window"].add(phrase)
        if side in ("past", "future"):
            text, event_date = line_memcheck.absolutize(f"{phrase}去看牙醫", NOW)
            row["absolutize"] = [text, event_date]
            if _label(want) not in text or (event_date and event_date != want):
                misses["absolutize"].add(phrase)
        detail.append(row)
    return misses, detail


class EbbingflowGoldens(unittest.TestCase):
    def test_goldens_match_known_gaps(self):
        misses, detail = golden_misses()
        out = os.environ.get("REUSE_MEM_REPORT_DIR")
        if out:
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(out, "ebbingflow_goldens.json"), "w", encoding="utf-8") as fh:
                json.dump({"now": "2026-11-20 20:00", "cases": len(GOLDENS),
                           "misses": {k: sorted(v) for k, v in misses.items()}, "detail": detail},
                          fh, ensure_ascii=False, indent=2)
        for side, gaps in KNOWN_GAPS.items():
            self.assertEqual(misses[side] - gaps, set(), f"{side} 新的缺口")
            self.assertEqual(gaps - misses[side], set(), f"{side} 修好了，把這幾項從 KNOWN_GAPS 拿掉")

    def test_now_and_absolute_untouched(self):
        self.assertEqual(line_memcheck.absolutize("現在去看牙醫", NOW), ("現在去看牙醫", None))
        self.assertEqual(line_memcheck.absolutize("2023/10/27去看牙醫", NOW)[0], "2023/10/27去看牙醫")


if __name__ == "__main__":
    unittest.main()

"""刪除、還原、備份的回歸測試。
只用系統暫存區的假 DB、假字串，不連 Open WebUI、不呼叫真實模型。"""
import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory_backup as B  # noqa: E402
import line_nightly as N  # noqa: E402

DAY = 86400
NOW = int(time.mktime((2026, 11, 20, 5, 0, 0, 0, 0, -1)))


def mem(mid, content, path="line/preferences", created=None):
    at = NOW - DAY if created is None else created
    return {"id": mid, "content": content, "path": path, "type": "user" if path == "line/preferences" else "context",
            "created_at": at, "updated_at": at}


class FakeWeb:
    """有 call() 的假 Open WebUI：新增給新 id，聊天補全由 reply 函式決定。"""
    model = "deepseek-flash"

    def __init__(self, memories=(), reply=None):
        self.memories_list = [dict(m) for m in memories]
        self.reply = reply
        self.next_id = 500
        self.context = None
        self.chat_calls = []

    async def close(self):
        pass

    async def memories(self):
        return [dict(m) for m in self.memories_list]

    async def add_memory(self, content, *, type="context", path="line/preferences"):
        return await self.call("POST", "/api/v1/memories/add", json={"content": content, "type": type, "path": path})

    async def call(self, method, path, json=None, **kwargs):
        if path == "/api/v1/memories/" and method == "GET":
            return [dict(m) for m in self.memories_list]
        if path == "/api/v1/memories/add":
            self.next_id += 1
            rec = {"id": f"new-{self.next_id}", "content": json["content"], "type": json.get("type"),
                   "path": json.get("path"), "created_at": NOW, "updated_at": NOW}
            self.memories_list.append(rec)
            return dict(rec)
        if path == "/api/chat/completions":
            self.chat_calls.append(json)
            content = self.reply(json) if self.reply else "{}"
            return {"choices": [{"message": {"content": content}}]}
        raise AssertionError((method, path))


# ---- 主詞檢查「我跟我＋稱謂」 ------------------------------------------------------
# 每句右邊兩欄：最早的版本、修正前的版本各會得到什麼。
COMPANION_SELF = [
    # (content, evidence)                                   最早      修正前
    ("去爬山", "我跟我朋友去爬山"),                          # None     subject
    ("去吃飯", "我跟我哥去吃飯"),                            # None     subject
    ("去看醫生", "我陪我媽去看醫生"),                        # None     subject
    ("下週要去日本玩", "我和我老公下週要去日本玩"),          # None     subject
    ("一起養了貓", "我跟我女友一起養了貓"),                  # None     subject
    ("週末去看電影", "我跟我男友週末去看電影"),              # None     subject
    ("下個月要去墾丁", "我和我女朋友下個月要去墾丁"),        # None     subject
    ("常去爬山", "我跟我同事常去爬山"),                      # None     subject
    ("每週去游泳", "我和我室友每週去游泳"),                  # None     subject
    ("都不吃香菜", "我和我哥都不吃香菜"),                    # None     subject
    ("都很怕冷", "我跟我媽都很怕冷"),                        # None     subject
    ("都喜歡貓", "我和我老婆都喜歡貓"),                      # None     subject
    ("過年要回台南", "我跟我爸過年要回台南"),                # None     subject
    ("在學日文", "我跟我的朋友在學日文"),                    # None     subject
    ("去逛夜市", "我帶我妹去逛夜市"),                        # None     subject
    ("搬家", "我幫我姊搬家"),                                # None     subject
    ("去吃火鍋", "我找我同學去吃火鍋"),                      # None     subject
    ("要去露營", "我與我兒子要去露營"),                      # None     subject
    ("開了一間咖啡店", "我和我老公開了一間咖啡店"),          # None     subject
    ("去健身房", "我陪我老婆去健身房"),                      # None     subject
    ("週末都去爬山", "我跟我家室友週末都去爬山"),            # None     subject
    ("住在嘉義", "我跟我爸媽住在嘉義"),                      # None     subject
    ("一起去聽演唱會", "昨天我跟我朋友一起去聽演唱會"),      # None     subject
    ("要去日本", "我跟我男朋友說我要去日本"),                # None     None
]
REAL_THIRD_PERSON = [
    # 真的在講別人：仍要攔成 subject               最早      修正前
    ("要退休了", "我跟我媽說她要退休了"),          # None     subject
    ("換工作了", "我媽跟我說她換工作了"),          # None     subject
    ("要結婚了", "我哥要結婚了"),                  # subject  subject
    ("對花生過敏", "我室友對花生過敏"),            # subject  subject
    ("下週看牙", "我跟我爸說他下週看牙"),          # None     subject
    ("在台積電上班", "我老公在台積電上班"),        # subject  subject
]


# ---- 主詞檢查的剩餘部分——副詞、多同伴、約／請、所有格 -------------------------
# 原則：同伴句不能比最早的版本更嚴。
COMPANION_SELF_N1 = [
    # (content, evidence)                                   最早      修正前
    ("常常去爬山", "我常常跟朋友去爬山"),                    # None     None（content 換成「使用者常去爬山」就是 subject，見下）
    ("常常去爬山", "我常常跟我哥去爬山"),                    # None     None
    ("會去爬山", "我會跟我爸去爬山"),                        # None     subject
    ("週末都去爬山", "我週末都跟我朋友去爬山"),              # None     None
    ("週末都去爬山", "週末我都跟我朋友去爬山"),              # None     None
    ("去日本玩", "我跟我爸和我媽去日本玩"),                  # None     subject
    ("去日本玩", "我跟我爸還有我媽去日本玩"),                # None     subject
    ("去日本玩", "我跟我爸、我媽去日本玩"),                  # None     subject
    ("去日本玩", "我和我老公還有我兒子去日本玩"),            # None     subject
    ("去日本玩", "我跟老公還有兒子去日本玩"),                # None     subject
    ("去吃飯", "我和我媽、我哥去吃飯"),                      # None     subject
    ("去爬山", "我、我哥跟我爸去爬山"),                      # None     subject
    ("去吃拉麵", "我約朋友去吃拉麵"),                        # None     subject
    ("去吃拉麵", "我約我同事去吃拉麵"),                      # None     subject
    ("吃拉麵", "我請我朋友吃拉麵"),                          # None     subject
    ("去露營", "我跟我們班同學去露營"),                      # None     subject
    ("去吃飯", "我跟我老公的朋友去吃飯"),                    # None     subject
    ("去看電影", "我跟我男友的妹妹去看電影"),                # None     subject
    ("去看電影", "我跟同事的小孩去看電影"),                  # None     subject
    ("去吃飯", "我跟朋友的朋友去吃飯"),                      # None     subject
    ("去日本玩", "我跟老公和兒子去日本玩"),                  # None     None
    ("去看", "我跟我媽去看她朋友"),                          # None     None
    # 比較接近模型實際輸出的 content
    ("使用者過年要回台南", "我會跟我爸過年回台南"),          # None     subject
    ("使用者住在嘉義", "我和我老公、我女兒住在嘉義"),        # None     subject
    ("使用者常去爬山", "我常常跟朋友去爬山"),                # None     subject
    ("使用者週末會去爬山", "我週末都會跟我同事去爬山"),      # None     None
    ("使用者下個月要去日本", "我跟我爸和我媽下個月要去日本"),  # None   subject
    ("使用者喜歡吃拉麵", "我常約朋友去吃拉麵，我超喜歡吃拉麵"),  # None  None
    ("使用者每週去游泳", "我每週都和我室友去游泳"),          # None     None
    ("使用者在學日文", "我最近跟我男友的妹妹一起學日文"),    # None     subject
    ("使用者養了一隻貓", "我和我老公還有我女兒養了一隻貓"),  # None     subject
]
REAL_THIRD_PERSON_N1 = [
    # 真的在講別人：要攔成 subject                    最早      修正前
    ("下週看牙", "我陪我爸，他下週看牙"),             # None     subject
    ("懷孕了", "我跟我老婆說她懷孕了"),               # None     subject
    ("在台積電上班", "我老公跟我說他在台積電上班"),   # None     subject
]


# 保留集（修正前先寫好；修完才併進測試當防退化）
COMPANION_SELF_N1_HOLDOUT = [
    # (content, evidence)                                       最早      修正前
    ("去夜市", "我平常都和我妹去夜市"),                          # None     subject
    ("去釣魚", "我偶爾會陪我阿公去釣魚"),                        # None     subject
    ("去看展", "我上週末跟我學姊去看展"),                        # None     subject
    ("一起去健身", "我每天下班都跟我同事一起去健身"),            # None     subject
    ("去海邊", "我跟我爸媽還有我弟去海邊"),                      # None     subject
    ("去唱歌", "我帶我表妹和她同學去唱歌"),                      # None     subject
    ("去吃燒肉", "我請我主管和客戶去吃燒肉"),                    # None     subject
    ("去花蓮", "我和我女朋友的家人去花蓮"),                      # None     None
    ("去爬郊山", "我約了我老同事去爬郊山"),                    # None     subject
    ("去逛街", "我媽跟我去逛街"),                                # None     subject
    ("去看電影", "我男友跟我去看電影"),                          # None     subject
    ("常去吃早午餐", "我朋友和我常去吃早午餐"),                  # None     None
    ("住在台中", "我跟我老婆和兩個小孩住在台中"),                # None     subject
    ("去吃飯", "我跟我女友去她家吃飯"),                          # None     subject
    ("去環島", "我打算跟我室友去環島"),                          # None     subject
    ("去爬玉山", "我明年想跟我哥和我姊夫去爬玉山"),              # None     subject
    ("一起開店", "我跟我國中同學一起開店"),                      # None     subject
    ("去看醫生", "我陪我外婆去看醫生，因為她肩膀痛"),            # None     None
    ("去墾丁", "我跟朋友還有朋友的男友去墾丁"),                  # None     subject
    ("去看攝影展", "我常跟我爸一起去看攝影展，他也是攝影迷"),      # None     subject
    ("使用者週末會去爬山", "週末通常我會跟我老公和我們的狗去爬山"),  # None  None
    ("使用者下週要去台北", "下週我要陪我媽和我姑婆去台北"),      # None     None
]
REAL_THIRD_PERSON_N1_HOLDOUT = [
    # 真的在講別人                                  最早      修正前
    ("懷孕了", "我姊說她懷孕了"),                    # subject  subject
    ("要搬去高雄", "我朋友跟我說他要搬去高雄"),      # None     subject
    ("升職了", "我跟我女友說她升職了"),              # None     subject
    ("肩膀要照 X 光", "我陪我外婆回診，她肩膀要照 X 光"),  # None     subject
    ("不吃牛肉", "我同事說他不吃牛肉"),              # subject  subject
    ("要離婚了", "我聽說我表姊要離婚了"),            # None     subject
    ("很會煮飯", "我覺得我老公很會煮飯"),            # None     subject
    ("下個月生產", "我跟我同事聊天，她下個月生產"),  # None     subject
    ("得了流感", "我兒子得了流感"),                  # subject  subject
    ("在學鋼琴", "我女兒在學鋼琴"),                  # subject  subject
    ("要去美國出差", "我老闆跟我說他要去美國出差"),  # None     subject
    ("每天跑步", "我常常跟我爸說他應該每天跑步"),    # None     subject
    # 沒有他／她的轉述、「我有個X」：放寬後仍要攔
    ("要退伍了", "我跟我媽講說我弟要退伍了"),        # None     subject
    ("在台積電上班", "我那個朋友在台積電上班"),      # None     subject
    ("在台積電上班", "我有個朋友在台積電上班"),      # None     subject
]


class SubjectCompanionTests(unittest.TestCase):
    """主詞不再用字詞猜。這些句子（含以前誤擋的同伴句）照她寫的進去；她標成別人的，
    就寫明是誰、不放進「他的偏好」那格。誰分得清是她的事，真模型的考題在 evals/mem_write_eval.py。"""

    def setUp(self):
        import test_memx_write as W
        self.case = W.Base()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def save(self, content, evidence, **extra):
        web = self.case.run_review([evidence], [{"type": "user", "content": content, "evidence": evidence, **extra}])
        return [(m["content"], m["type"]) for m in web.items.values()], line_facts.held(self.case.ctx.db)

    def test_things_he_did_with_someone_are_his(self):
        for content, evidence in COMPANION_SELF + COMPANION_SELF_N1 + COMPANION_SELF_N1_HOLDOUT:
            with self.subTest(evidence=evidence):
                text = content if content.startswith("使用者") else "使用者" + content
                saved, held = self.save(text, evidence, subject="self")
                self.assertEqual([kind for _, kind in saved], ["user"])
                self.assertEqual(held, [])

    def test_what_she_marks_as_someone_elses_is_not_his(self):
        for content, evidence in REAL_THIRD_PERSON + REAL_THIRD_PERSON_N1 + REAL_THIRD_PERSON_N1_HOLDOUT:
            with self.subTest(evidence=evidence):
                saved, held = self.save("那個人" + content, evidence, subject="other")
                self.assertEqual([kind for _, kind in saved], ["context"])
                self.assertEqual(held, [])


# ---- purge_trash -----------------------------------------------------------
class PurgeS2I1Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        db = self.ctx.db
        self.ctx.log_memory_event("add", "del1", None, "喜歡貓", now=NOW - 40 * DAY,
                                  evidence={"evidence": "我喜歡貓", "said_at": NOW - 40 * DAY, "speaker": "user"})
        self.ctx.log_memory_event("delete", "del1", "喜歡貓", None, source="panel", now=NOW - 30 * DAY)

    def test_unrelated_pending_op_and_held_kept_s2(self):
        db = self.ctx.db
        quote = "我超喜歡貓，家裡養了兩隻橘貓"
        src = {"evidence": quote, "said_at": NOW - 1 * DAY, "speaker": "user"}
        # 還沒寫完的別條記憶（還沒 id）、已送出但出處還沒記（不同 id）、待確認的別條
        op_pending = line_facts.outbox_begin(db, "add", "家裡養了兩隻橘貓", "user", "line/preferences",
                                             source=src, now=NOW - DAY)
        op_sent = line_facts.outbox_begin(db, "add", "養了兩隻橘貓", "user", "line/preferences",
                                          source=src, now=NOW - DAY)
        line_facts.outbox_mark(db, op_sent, "sent", "other-7", now=NOW - DAY)
        held = line_facts.hold(db, "超喜歡貓", "user", "line/preferences", "negation", source=src, now=NOW - DAY)
        # 刪除之後才又說了一次同一句、被攔在待確認：是新的一句話，不能清
        held_again = line_facts.hold(db, "喜歡貓", "user", "line/preferences", "subject",
                                     source={"evidence": "我真的喜歡貓", "speaker": "user"}, now=NOW - 2 * DAY)
        before_ops = {r[0]: r[1:] for r in db.execute(
            "SELECT op_id, state, content, before, source FROM memory_outbox WHERE op_id IN (?, ?)", (op_pending, op_sent))}
        before_held = db.execute("SELECT id, content, source, state FROM memory_pending ORDER BY id").fetchall()

        self.assertEqual(N.purge_trash(db, NOW), 1)

        after_ops = {r[0]: r[1:] for r in db.execute(
            "SELECT op_id, state, content, before, source FROM memory_outbox WHERE op_id IN (?, ?)", (op_pending, op_sent))}
        self.assertEqual(after_ops, before_ops)
        self.assertEqual(db.execute("SELECT id, content, source, state FROM memory_pending ORDER BY id").fetchall(),
                         before_held)
        self.assertIsNotNone(held)
        self.assertIsNotNone(held_again)

    def test_own_ops_and_exact_old_held_still_purged_s2(self):
        db = self.ctx.db
        op_own = line_facts.outbox_begin(db, "delete", None, "user", "line/preferences", memory_id="del1",
                                         before="喜歡貓", source={"evidence": "我喜歡貓"}, now=NOW - 30 * DAY)
        op_nid = line_facts.outbox_begin(db, "add", "喜歡貓", "user", "line/preferences",
                                         source={"evidence": "我喜歡貓"}, now=NOW - 40 * DAY)
        line_facts.hold(db, "喜歡貓", "user", "line/preferences", "test", now=NOW - 41 * DAY)
        N.purge_trash(db, NOW)
        rows = db.execute("SELECT content, before, source FROM memory_outbox WHERE op_id IN (?, ?)",
                          (op_own, op_nid)).fetchall()
        self.assertTrue(rows and all(r == (None, None, None) for r in rows))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_pending").fetchone()[0], 0)

    def test_rules_version_line_sources_scrubbed_i1(self):
        db = self.ctx.db
        text = "## 偏好與習慣\n- 喜歡貓\n- 喜歡藍色"
        lsrc = [{"section": "偏好與習慣", "text": "- 喜歡貓", "ids": ["del1"]},
                {"section": "偏好與習慣", "text": "- 喜歡藍色", "ids": ["keep1"]}]
        vid = N.save_core(db, text, ["del1", "keep1"], "rules", NOW - 5 * DAY, line_sources=lsrc)
        N.purge_trash(db, NOW)
        row = db.execute("SELECT active, ids, text, line_sources FROM core_versions WHERE id=?", (vid,)).fetchone()
        self.assertEqual(row[0], 1)
        self.assertNotIn("喜歡貓", row[2])
        self.assertIn("喜歡藍色", row[2])
        self.assertNotIn("喜歡貓", row[3])
        self.assertNotIn("del1", row[3])
        self.assertEqual(json.loads(row[1]), ["keep1"])
        self.assertEqual([e["ids"] for e in json.loads(row[3])], [["keep1"]])

    def test_legacy_row_ambiguous_substring_not_scrubbed_n3(self):
        """沒有 line_sources 的舊 rules 列，「喜歡藍」也比對到別條的「喜歡藍色」：不能只刪行、留下 k2 在 ids。"""
        db = self.ctx.db
        self.ctx.log_memory_event("add", "del3", None, "喜歡藍", now=NOW - 40 * DAY)
        self.ctx.log_memory_event("delete", "del3", "喜歡藍", None, source="panel", now=NOW - 30 * DAY)
        vid = N.save_core(db, "## 偏好\n- 喜歡藍\n- 喜歡藍色", ["del3", "k2"], "rules", NOW - 5 * DAY)
        N.purge_trash(db, NOW)
        active, ids, text = db.execute("SELECT active, ids, text FROM core_versions WHERE id=?", (vid,)).fetchone()
        ids = json.loads(ids)
        # 不准出現「k2 的行被刪了、k2 卻還在 ids（因此不會另外注入）」
        self.assertFalse("k2" in ids and "喜歡藍色" not in text)
        self.assertEqual((active, ids, text), (0, [], ""))  # 對不準就清空、等下一晚重建

    def test_compressed_version_line_removed_by_id_i1(self):
        db = self.ctx.db
        self.ctx.log_memory_event("add", "del2", None, "對花生過敏", now=NOW - 40 * DAY)
        self.ctx.log_memory_event("delete", "del2", "對花生過敏", None, source="forget", now=NOW - 30 * DAY)
        text = "## 健康\n- 花生會過敏要避開\n- 每天喝黑咖啡、愛吃拉麵"
        lsrc = [{"section": "健康", "text": "- 花生會過敏要避開", "ids": ["del2"]},
                {"section": "健康", "text": "- 每天喝黑咖啡、愛吃拉麵", "ids": ["k1", "k2"]}]
        vid = N.save_core(db, text, ["del2", "k1", "k2"], "compressed", NOW - 5 * DAY, line_sources=lsrc,
                          source_digests={"del2": "x", "k1": "y", "k2": "z"})
        N.purge_trash(db, NOW)
        row = db.execute("SELECT active, ids, text, line_sources, source_digests FROM core_versions WHERE id=?",
                         (vid,)).fetchone()
        self.assertIsNotNone(row)
        self.assertNotIn("花生", row[2])
        self.assertIn("每天喝黑咖啡、愛吃拉麵", row[2])
        self.assertNotIn("花生", row[3])
        self.assertEqual(sorted(json.loads(row[1])), ["k1", "k2"])
        self.assertNotIn("del2", row[4] or "")

    def test_compressed_old_row_without_sources_unmatched_marked_rebuild_i1(self):
        """沒有 line_sources 的舊壓縮列，改寫過的句子比對不到：不能留著原文，標成要重建（不再使用）。"""
        db = self.ctx.db
        self.ctx.log_memory_event("add", "del2", None, "對花生過敏", now=NOW - 40 * DAY)
        self.ctx.log_memory_event("delete", "del2", "對花生過敏", None, source="forget", now=NOW - 30 * DAY)
        vid = N.save_core(db, "## 健康\n- 花生會過敏要避開\n- 每天喝黑咖啡", ["del2", "k1"], "compressed",
                          NOW - 5 * DAY)
        N.purge_trash(db, NOW)
        row = db.execute("SELECT active, ids, text FROM core_versions WHERE id=?", (vid,)).fetchone()
        self.assertIsNotNone(row)  # 不整列刪
        self.assertEqual(row[0], 0)
        self.assertNotIn("花生", row[2])
        self.assertNotIn("del2", row[1])
        self.assertIsNone(N.active_compressed(db, [mem("k1", "每天喝黑咖啡")]))


# ---- 矛盾掃描呼叫上限與輪替 --------------------------------------------------------
class ContradictCapI2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.mems = [mem(f"m{i}", f"第{i}件普通日常小事") for i in range(1000)]
        self.seen_chunks = set()

        def reply(payload):
            items = json.loads(payload["messages"][1]["content"])["memories"]
            chunks = sorted({int(it["content"][1:it["content"].index("件")]) // 100 for it in items})
            if len(chunks) == 2:
                self.seen_chunks.add(tuple(chunks))
            return json.dumps({"pairs": []})

        self.web = FakeWeb(self.mems, reply=reply)

    def test_calls_capped_per_night(self):
        cap = line_memcheck.number("contradict_calls")
        asyncio.run(N.scan_contradictions(self.web, self.mems, db=self.ctx.db))
        self.assertLessEqual(len(self.web.chat_calls), cap)
        self.assertLess(cap, 45)

    def test_all_pairs_covered_over_nights(self):
        cap = line_memcheck.number("contradict_calls")
        nights = -(-45 // cap)
        for _ in range(nights):
            asyncio.run(N.scan_contradictions(self.web, self.mems, db=self.ctx.db))
        self.assertEqual(len(self.seen_chunks), 45)
        self.assertLessEqual(len(self.web.chat_calls), nights * cap)

    def test_setting_in_panel_numbers(self):
        """兩個設定頁都用 line_memcheck.panel_state 的 numbers 通用渲染，有在 NUMBERS 裡就兩邊都有。"""
        names = list(line_memcheck.NUMBERS)
        self.assertIn("contradict_calls", names)
        self.assertIn("compress_batch", names)


# ---- 壓縮分批大小、舊壓縮列 ------------------------------------------------------
class CompressM3M4Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def test_compress_batch_follows_setting_m3(self):
        mems = [mem(f"m{i}", f"第{i}條長期記憶內容") for i in range(65)]

        def reply(payload):
            items = json.loads(payload["messages"][1]["content"])["memories"]
            return json.dumps({"lines": [{"section": items[0]["section"], "text": "摘要",
                                          "items": [it["n"] for it in items]}]}, ensure_ascii=False)

        web = FakeWeb(mems, reply=reply)
        saved = line_memcheck.number("compress_batch")
        self.addCleanup(line_memcheck._set_number, "compress_batch", saved)
        line_memcheck._set_number("compress_batch", 30)
        asyncio.run(N._compress_core_with_sources(web, mems, 100000))  # 舊包裝 compress_core 沒人呼叫、已刪
        self.assertEqual(len(web.chat_calls), 3)

    def test_old_compressed_row_without_digests_not_used_m4(self):
        mems = [mem("a", "他喜歡京都"), mem("b", "他喝黑咖啡")]
        N.save_core(self.ctx.db, "## 偏好\n- 京都、黑咖啡", ["a", "b"], "compressed", NOW)
        self.assertIsNone(N.active_compressed(self.ctx.db, mems))


# ---- 還原走佇列、記出處、記舊 id → 新 id ---------------------------------------
class RestoreQueueI3I5Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "bak"
        src = LC.LineContext(os.path.join(self.tmp.name, "src.sqlite3"))
        self.addCleanup(src.db.close)
        src.log_memory_event("add", "orig-1", None, "媽媽 11/25 看牙", "context", "line/agreements", "review",
                             importance=3, now=NOW,
                             evidence={"evidence": "我媽下週三看牙", "said_at": NOW - 60, "speaker": "user"})
        self.memories = [
            {"id": "orig-1", "content": "媽媽 11/25 看牙", "type": "context", "path": "line/agreements",
             "created_at": NOW - 100, "updated_at": NOW - 100},
            {"id": "orig-2", "content": "他住青嵐", "type": "user", "path": "line/preferences",
             "created_at": NOW - 5000, "updated_at": NOW - 5000},  # 沒有出處：said_at 用 created_at 當備援
        ]
        self.bak, _ = B.write(self.memories, folder=self.folder, now=datetime(2026, 11, 20, 4, 5), context=src)
        self.run_dir = Path(self.tmp.name) / "run"
        self.run_dir.mkdir()
        self.archive = self.run_dir / "line_archive.sqlite3"
        LC.LineContext(str(self.archive)).db.close()  # 正式環境的封存 DB 已經存在

    def _check_restored(self, db):
        rows = db.execute("SELECT op, state, label, memory_id FROM memory_outbox ORDER BY ts, op_id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r[0] == "add" and r[1] == "committed" and r[2] == "restore" for r in rows))
        mapping = dict(db.execute("SELECT old_id, new_id FROM memory_id_map").fetchall())
        self.assertEqual(set(mapping), {"orig-1", "orig-2"})
        self.assertEqual(line_facts.evidence_of(db, mapping["orig-1"]), "我媽下週三看牙")
        said = db.execute("SELECT said_at FROM memory_source WHERE memory_id=?", (mapping["orig-2"],)).fetchone()
        self.assertEqual(said[0], NOW - 5000)
        return mapping

    def test_restore_with_context_goes_through_outbox_i5(self):
        ctx = LC.LineContext(str(self.archive))
        self.addCleanup(ctx.db.close)
        web = FakeWeb([])
        web.context = ctx
        res = asyncio.run(B.restore(web, self.bak, context=ctx))
        self.assertEqual([r["id"] for r in res], ["orig-1", "orig-2"])
        self._check_restored(ctx.db)

    def test_cli_restore_opens_archive_context_i3(self):
        web = FakeWeb([])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DB_PATH": str(self.run_dir / "bridge.sqlite3")}), \
                mock.patch("xl_base.Host", lambda *a, context=None, **k: setattr(web, "context", context) or web), contextlib.redirect_stdout(out):
            B.main(["--restore", str(self.bak)])
        self.assertEqual(len(web.memories_list), 2)
        ctx = LC.LineContext(str(self.archive))
        self.addCleanup(ctx.db.close)
        mapping = self._check_restored(ctx.db)
        self.assertEqual(set(mapping.values()), {m["id"] for m in web.memories_list})
        self.assertNotIn("看牙", out.getvalue())


# ---- 還原寫入失敗不能報「已加回」 ------------------------------------
class FailingWeb(FakeWeb):
    """新增時依內容丟錯：fail 對應 {內容: "connect" | 422}。"""

    def __init__(self, fail, memories=()):
        super().__init__(memories)
        self.fail = fail

    async def call(self, method, path, json=None, **kwargs):
        import httpx
        if path == "/api/v1/memories/add" and json and json.get("content") in self.fail:
            kind = self.fail[json["content"]]
            request = httpx.Request(method, "http://webui" + path)
            if kind == "connect":
                raise httpx.ConnectError("down", request=request)
            raise httpx.HTTPStatusError("bad", request=request, response=httpx.Response(kind, request=request))
        return await super().call(method, path, json=json, **kwargs)


class RestoreFailureN2Tests(unittest.TestCase):
    setUp = RestoreQueueI3I5Tests.setUp

    def _ctx(self):
        ctx = LC.LineContext(str(self.archive))
        self.addCleanup(ctx.db.close)
        return ctx

    def test_rejected_write_reported_failed_not_add_n2(self):
        ctx = self._ctx()
        web = FailingWeb({"媽媽 11/25 看牙": 422})
        web.context = ctx
        res = asyncio.run(B.restore(web, self.bak, context=ctx))
        self.assertEqual({r["id"]: r["action"] for r in res}, {"orig-1": "failed", "orig-2": "add"})
        self.assertEqual(len(web.memories_list), 1)

    def test_connection_error_reported_queued_and_rest_skipped_n2(self):
        ctx = self._ctx()
        web = FailingWeb({"媽媽 11/25 看牙": "connect"})
        web.context = ctx
        res = asyncio.run(B.restore(web, self.bak, context=ctx))
        actions = {r["id"]: r["action"] for r in res}
        self.assertEqual(actions["orig-1"], "queued")
        self.assertNotIn("add", actions.values())  # 連線斷了就停，不再一條條逾時
        self.assertEqual(actions["orig-2"], "skipped")
        state = ctx.db.execute("SELECT state FROM memory_outbox").fetchall()
        self.assertEqual([s[0] for s in state], ["pending"])

    def test_cli_prints_counts_and_exits_nonzero_without_content_n2(self):
        web = FailingWeb({"媽媽 11/25 看牙": 422})
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DB_PATH": str(self.run_dir / "bridge.sqlite3")}), \
                mock.patch("xl_base.Host", lambda *a, context=None, **k: setattr(web, "context", context) or web), contextlib.redirect_stdout(out):
            code = B.main(["--restore", str(self.bak)])
        text = out.getvalue()
        self.assertNotEqual(code, 0)
        self.assertIn("已加回 1 條", text)
        self.assertIn("失敗 1 條", text)
        self.assertNotIn("看牙", text)
        self.assertNotIn("青嵐", text)

    def test_cli_all_ok_exits_zero_n2(self):
        web = FakeWeb([])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DB_PATH": str(self.run_dir / "bridge.sqlite3")}), \
                mock.patch("xl_base.Host", lambda *a, context=None, **k: setattr(web, "context", context) or web), contextlib.redirect_stdout(out):
            code = B.main(["--restore", str(self.bak)])
        self.assertEqual(code, 0)
        self.assertIn("已加回 2 條", out.getvalue())

    def test_cli_database_locked_gives_clear_message_n5(self):
        import sqlite3
        web = FakeWeb([])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DB_PATH": str(self.run_dir / "bridge.sqlite3")}), \
                mock.patch("xl_base.Host", lambda *a, context=None, **k: setattr(web, "context", context) or web), contextlib.redirect_stdout(out), \
                mock.patch.object(line_facts, "outbox_begin", side_effect=sqlite3.OperationalError("database is locked")):
            code = B.main(["--restore", str(self.bak)])
        self.assertNotEqual(code, 0)
        self.assertIn("封存資料庫", out.getvalue())
        self.assertIn("重跑", out.getvalue())


if __name__ == "__main__":
    unittest.main()

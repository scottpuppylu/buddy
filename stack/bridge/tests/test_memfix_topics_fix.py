"""
只用假資料、記憶體 DB 與暫存目錄。"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_context as LC  # noqa: E402
import line_control_page  # noqa: E402
import line_desk_screen  # noqa: E402
import line_facts  # noqa: E402
import line_memory  # noqa: E402
import line_style  # noqa: E402
import line_topics as T  # noqa: E402
from test_memfix_writes_d import FakeWeb  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    return db


class PermanentHushLimitTests(unittest.TestCase):
    """「永久不提」不能被 30 筆上限擠掉。"""

    def test_permanent_hush_survives_40_new_topics(self):
        db = _db()
        self.addCleanup(db.close)
        T.observe(db, "u", "以後都不要再提前老闆", now=NOW)
        self.assertIn(("前老闆", "hush"), T.closed(db, "u", NOW + 1))
        nouns = ["展覽", "論文", "搬家", "健身", "簡報", "履歷", "報稅", "抽獎", "旅行", "聚餐",
                 "會議", "相機", "球賽", "演唱會", "裝潢", "保險", "車貸", "考照", "家教", "社團",
                 "婚禮", "畢旅", "露營", "健檢", "牙醫", "租屋", "電腦", "手機", "鍵盤", "滑鼠",
                 "吉他", "鋼琴", "日文", "英文", "游泳", "跑步", "爬山", "釣魚", "烘焙", "攝影"]
        self.assertEqual(len(nouns), 40)
        for i, noun in enumerate(nouns):
            T.observe(db, "u", f"{noun}的事先放著", now=NOW + 10 + i)
        closed = T.closed(db, "u", NOW + 100)
        self.assertIn(("前老闆", "hush"), closed)
        # 一般話題也不刪（不模擬遺忘）；帶進上下文的附註才有上限 NOTE_MAX
        regular = [t for t, s in closed if s != "hush"]
        self.assertEqual(len(regular), 40)
        gate = T.Gate(closed, "今天好累")
        self.assertLessEqual(sum(1 for n in nouns + ["前老闆"] if n in gate.note()), T.NOTE_MAX)


class CoreProfileTests(unittest.TestCase):
    """比對不能誤殺核心記憶（職業／公司／住處），事件句才擋。"""

    def test_parked_work_keeps_profile_facts_but_blocks_event(self):
        gate = T.Gate([("工作", "parked")], "今天好累")
        core = ("## 關於他\n- 他在書店工作，住嘉義。\n- 他的工作是店長。\n"
                "- 工作上那個專案延期了。\n- 他喜歡拉麵。")
        out = gate.filter(core)
        self.assertIn("他在書店工作", out)
        self.assertIn("住嘉義", out)
        self.assertIn("他的工作是店長", out)
        self.assertNotIn("專案延期", out)
        self.assertIn("喜歡拉麵", out)

    def test_hush_topic_blocks_even_profile_sentence(self):
        gate = T.Gate([("前老闆", "hush")], "今天好累")
        out = gate.filter("## 關於他\n- 他的前老闆叫青禾。\n- 他喜歡拉麵。")
        self.assertNotIn("前老闆", out)
        self.assertIn("喜歡拉麵", out)

    def test_fuzzy_long_topic_requires_head_and_tail_nearby(self):
        self.assertTrue(T.mentions("墾丁衝浪", "在墾丁玩衝浪"))
        # 頭尾兩字各自出現在不相干的地方，不算講到這件事
        self.assertFalse(T.mentions("部門簡報", "部門聚餐很開心，下週要交個人的期末簡報"))


class HistoryGraceTests(unittest.TestCase):
    """剛結束的話題下一輪不刪上下文；清空的訊息留佔位；送出前檢查不刪正常回覆。"""

    def test_just_closed_topic_keeps_previous_turn_and_reply(self):
        db = _db()
        self.addCleanup(db.close)
        T.observe(db, "u", "最近一直在改履歷好煩", now=NOW - 3 * DAY)
        gate1 = T.gate(db, "u", "履歷搞定了！", "最近一直在改履歷好煩", now=NOW)
        self.assertIsNotNone(gate1)
        gate2 = T.gate(db, "u", "對啊所以我超開心", "履歷搞定了！", now=NOW + 60)
        self.assertTrue(any(t == "履歷" for t, _ in gate2.items), gate2.items)
        messages = [
            {"role": "system", "content": "之前的摘要：他在改履歷，很煩。"},
            {"role": "user", "content": "履歷搞定了！"},
            {"role": "assistant", "content": "太好了，履歷搞定之後可以好好休息了。"},
            {"role": "user", "content": "對啊所以我超開心"},
        ]
        out = gate2.filter_messages(messages)
        roles = [m["role"] for m in out]
        self.assertIn("user", roles[:-1])
        self.assertIn("assistant", roles)
        joined = "\n".join(m["content"] for m in out[:-1])
        self.assertIn("履歷搞定了", joined)
        self.assertIn("好好休息", joined)
        # 剛結束的話題不放進「不要提」附註，免得和他剛說的話打架
        self.assertNotIn("履歷", gate2.note())

    def test_grace_ends_after_one_more_turn(self):
        db = _db()
        self.addCleanup(db.close)
        T.gate(db, "u", "履歷搞定了！", "", now=NOW)
        T.gate(db, "u", "對啊所以我超開心", "履歷搞定了！", now=NOW + 60)
        gate3 = T.gate(db, "u", "晚餐吃什麼好", "對啊所以我超開心", now=NOW + 120)
        out = gate3.filter_messages([
            {"role": "user", "content": "履歷搞定了！"},
            {"role": "assistant", "content": "恭喜！"},
            {"role": "user", "content": "晚餐吃什麼好"},
        ])
        self.assertNotIn("履歷", "\n".join(m["content"] for m in out))
        self.assertIn("履歷", gate3.note())

    def test_filter_messages_never_creates_consecutive_same_roles(self):
        gate = T.Gate([("簡報", "done")], "今天好累")
        messages = [
            {"role": "system", "content": "摘要：他最近很忙。"},
            {"role": "user", "content": "早安"},
            {"role": "assistant", "content": "早安呀"},
            {"role": "user", "content": "簡報做不完好煩"},
            {"role": "assistant", "content": "先休息一下吧"},
            {"role": "user", "content": "今天好累"},
        ]
        out = gate.filter_messages(messages)
        chat = [m["role"] for m in out if m["role"] != "system"]
        for a, b in zip(chat, chat[1:]):
            self.assertNotEqual(a, b, chat)
        self.assertNotIn("簡報", "\n".join(m["content"] for m in out))
        self.assertEqual(len([m for m in out if m["role"] != "system"]), 5)

    def test_nothing_rewrites_her_reply(self):
        """他說別提的話題只在她的脈絡裡讓她知道，送出前不刪她的句子。"""
        self.assertFalse(hasattr(T.Gate, "strip_reply"))


class DetectionEvalTests(unittest.TestCase):
    """真實說法偵測小評測集（≥30 句），記錄 precision／recall，之後改規則不能退步。"""

    CASES = (
        # (他這一則, 上一則, 期望 [(topic, state)])
        ("履歷終於搞定了", "", [("履歷", "done")]),
        ("報告交了", "", [("報告", "done")]),
        ("考完了", "明天期中考好緊張", [("期中考", "done")]),
        ("別提了", "前老闆又寄信來", None),  # 只要求有偵測到 hush（話題取上一則）
        ("你不要問我為什麼", "", []),
        ("工作的事先放著", "", [("工作", "parked")]),
        ("練吉他的事算了", "", []),
        ("我的吉他先放著", "", [("吉他", "parked")]),
        ("我們的旅行取消了", "", []),
        ("今天的會議結束了", "", [("會議", "done")]),
        ("晚上的聚餐不去了", "", []),
        ("我媽健檢做完了", "", [("我媽健檢", "done")]),
        ("日檢報名我已經弄完了", "", [("日檢報名", "done")]),
        ("報稅單全都搞定了", "", [("報稅單", "done")]),
        ("以後都不要再提前老闆", "", [("前老闆", "hush")]),
        ("期中考終於考完了", "", [("期中考", "done")]),
        ("搬家的事明天再說", "", [("搬家", "parked")]),
        ("論文先放著", "", [("論文", "parked")]),
        ("健身算了", "", []),
        ("那趟日本行取消了", "", []),
        ("簡報總算交出去了", "", [("簡報", "done")]),
        ("抽獎的事別再問了", "", [("抽獎", "hush")]),
        ("畢業旅行不去了", "", []),
        ("部門簡報終於搞定了", "", [("部門簡報", "done")]),
        ("那台新相機太重算了，不買了", "", []),
        ("履歷搞定了？", "", []),
        ("簡報做完了嗎", "", []),
        ("報告明天再說嗎？", "", []),
        ("今天好累喔", "", []),
        ("晚餐想吃拉麵", "", []),
        ("我交了新朋友", "", []),
        ("算了，展覽的事先放著", "", [("展覽", "parked")]),
        ("簡報搞定了，晚上吃什麼？", "", [("簡報", "done")]),
    )

    def test_detection_eval_precision_recall(self):
        self.assertGreaterEqual(len(self.CASES), 30)
        tp = fp = fn = 0
        misses = []
        for text, prev, want in self.CASES:
            got = T.detect(text, prev)
            if want is None:
                ok = any(s == "hush" for _, s in got)
                tp += ok
                fn += not ok
                if not ok:
                    misses.append((text, got))
                continue
            got_set, want_set = set(got), set(want)
            tp += len(got_set & want_set)
            fp += len(got_set - want_set)
            fn += len(want_set - got_set)
            if got_set != want_set:
                misses.append((text, got))
        precision = tp / (tp + fp) if tp + fp else 1.0
        recall = tp / (tp + fn) if tp + fn else 1.0
        # 記錄在報告：修正後 precision／recall 都要 ≥ 0.95（修正前約 0.74／0.71）
        self.assertGreaterEqual(precision, 0.95, (precision, misses))
        self.assertGreaterEqual(recall, 0.95, (recall, misses))

    def test_reopen_needs_state_change_in_topic_clause(self):
        db = _db()
        self.addCleanup(db.close)
        T.observe(db, "u", "履歷搞定了", now=NOW)
        # 隨口一問不算重開
        T.observe(db, "u", "履歷要用什麼格式？", now=NOW + 10)
        self.assertIn(("履歷", "done"), T.closed(db, "u", NOW + 11))
        # 狀態變化詞在別的子句，不是講履歷
        T.observe(db, "u", "履歷那邊沒事，報告被退回了", now=NOW + 20)
        self.assertIn(("履歷", "done"), T.closed(db, "u", NOW + 21))
        # 被退回＋「已經改了三次」：真的重開
        T.observe(db, "u", "履歷被退回了，已經改了三次", now=NOW + 30)
        self.assertNotIn("履歷", [t for t, _ in T.closed(db, "u", NOW + 31)])

    def test_reopen_on_still_not_done(self):
        db = _db()
        self.addCleanup(db.close)
        T.observe(db, "u", "簡報搞定了", now=NOW)
        T.observe(db, "u", "簡報還沒改完啦", now=NOW + 10)
        self.assertNotIn("簡報", [t for t, _ in T.closed(db, "u", NOW + 11)])

    def test_long_message_middle_is_detected(self):
        filler = "今天去外面繞了一大圈順便處理好多生活雜事。"
        body = filler * 60 + "展覽的事先放著。" + filler * 60
        self.assertGreater(len(body), 2000)
        self.assertIn(("展覽", "parked"), T.detect(body))


class TrimTests(unittest.TestCase):
    """trim 不能把正常詞剪壞；trim 擴充放在設定開關後面。"""

    def setUp(self):
        self.saved = T.TRIM
        self.addCleanup(setattr, T, "TRIM", self.saved)

    def test_trim_keeps_core_nouns(self):
        T.TRIM = "words"
        for word, core in (("練吉他", "吉他"), ("我的吉他", "吉他"), ("我們的旅行", "旅行"),
                           ("今天的會議", "會議"), ("晚上的聚餐", "聚餐"), ("我媽健檢", "健檢")):
            out = T.trim(word)
            self.assertIn(core, out, (word, out))
            self.assertFalse(out.startswith(("的", "們")), (word, out))
        self.assertEqual(T.trim("練吉他"), "練吉他")
        self.assertEqual(T.trim("我的吉他"), "吉他")
        self.assertEqual(T.trim("部門簡報終於"), "部門簡報")

    def test_trim_switch_base_restores_previous_behaviour(self):
        T.TRIM = "base"
        self.assertEqual(T.trim("部門簡報終於"), "部門簡報終於")
        self.assertEqual(T.trim("我的吉他"), "我的吉他")
        self.assertEqual(T.trim("履歷還沒改完"), "履歷")

    def test_trim_is_no_longer_a_setting(self):  # 一般聊天由她自己寫話題名字。
        self.assertNotIn("topic_trim", line_style.SETTINGS)
        self.assertEqual(T.TRIM, "words")
        page = line_control_page.PAGE
        self.assertNotIn("topic_trim", page)


class DeskSourceTests(unittest.TestCase):
    """桌寵記憶的出處要追得回原始來源，不是她自己的摘要。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "a.sqlite3"))
        self.addCleanup(self.ctx.db.close)

        class DummyRuntime:
            def owner(self):
                return "u1"

        self.web = FakeWeb(self.ctx, [])
        with mock.patch.dict(app.STANDBY, {"store": None}):
            self.desk = app.desk_runtime(None, self.web, DummyRuntime())

    def _source(self):
        mid = self.web.memories_list[-1]["id"]
        return line_facts.history(self.ctx.db, mid)[-1]["sources"][0]

    def test_user_utterance_is_evidence_with_user_speaker(self):
        said = "我今天整天都在趕報表，累死"
        asyncio.run(self.desk.remember("今天他整天在趕報表", said=said))
        self.assertEqual(self.web.memories_list[-1]["content"], "今天他整天在趕報表")
        src = self._source()
        self.assertEqual(src["evidence"], said)
        self.assertEqual(src["speaker"], "user")
        self.assertEqual(src["channel"], "desk")

    def test_screen_digest_evidence_is_raw_observation_not_summary(self):
        """看螢幕的每日一筆沒有他說的話：出處改成原始觀察紀錄（類別＋分鐘），speaker 標 observation，不是 system 摘要。"""
        saved = []

        async def remember(text):
            saved.append(text)

        made = app.line_desk_voice.Desk.__new__(app.line_desk_voice.Desk)
        made.remember = remember
        made.digest = line_desk_screen.Digest()
        made.counts = {"errors": 0}
        made.digest.add("2026-11-20", "寫程式", 95)
        made.digest.add("2026-11-20", "看影片", 20)
        import time as _t
        day2 = _t.mktime((2026, 11, 21, 12, 0, 0, 0, 0, -1))
        out = asyncio.run(made.add_digest({"daily_note": "on", "ocr_every": "2"}, day2, "寫程式"))
        self.assertTrue(out)
        self.assertEqual(len(saved), 1)
        note = saved[0]
        self.assertIn("他在電腦上", note)
        observed = getattr(note, "observed", "")
        self.assertTrue(observed)
        self.assertNotEqual(observed, str(note))
        self.assertIn("寫程式", observed)
        self.assertIn("95", observed)
        # 經 app.desk_runtime 寫入：出處是觀察紀錄、speaker＝observation
        asyncio.run(self.desk.remember(note))
        src = self._source()
        self.assertEqual(src["evidence"], observed)
        self.assertEqual(src["speaker"], "observation")
        self.assertEqual(self.web.memories_list[-1]["content"], str(note))


if __name__ == "__main__":
    unittest.main()

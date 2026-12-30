"""

送出前的檢查只記錄、不刪不改：舞台動作、對不到紀錄的「你上次…」、誰對誰做的、說自己想吃想睡、晚回抱怨、
連問幾題、哈開頭、舊話題，全部原樣送出。
照舊會動的只有格式和安全：金鑰遮蔽、沒核對過的網址標記、引用核對、轉繁體、破折號整理、被切斷的尾巴。
人設檔只寫「她是怎樣的人」，不寫次數上限、一則幾題、每次都要不一樣。"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_guard  # noqa: E402
import line_style  # noqa: E402
import xl_base  # noqa: E402
import xl_finish  # noqa: E402
import xl_life  # noqa: E402
import xl_turn  # noqa: E402
import xl_sqlite  # noqa: E402

OWNER = "U_owner_fake_free"
STACK = BRIDGE.parent

# 三句範例＋每條舊規則各一句（舊版會刪、會改、會叫模型重寫的）
KEPT = {
    "想吃": "我也好想吃甜的",
    "一起看": "等你回來我們一起看那部電影",
    "寂寞": "我好寂寞喔",
    "舞台動作": "（歪頭）你剛剛是在講我嗎",
    "笑": "好啦（笑）那你先去洗澡。",
    "對不到的上次": "你上次不是說要去京都看楓葉嗎？",
    "共同過去": "我們上次一起去那家店吃到半夜耶。",
    "你室友": "你室友又偷吃你布丁了喔？",
    "晚回抱怨": "你終於出現了，我等你好久。",
    "重一點的抱怨": "你都不理我，把我丟著一整天，哼。",
    "哈開頭連問": "哈，所以呢？後來怎麼樣？他有道歉嗎？",
    "不附和": "我不覺得欸，我還是喜歡舊的那版。",
    "又": "你又要熬夜囉？",
    "睏": "我快睏死了，先去躺一下。",
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "guard_events.jsonl"
        patch = mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": str(self.log)})
        patch.start()
        self.addCleanup(patch.stop)
        self.db = xl_sqlite.connect(":memory:")
        self.addCleanup(self.db.close)

    def rows(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def send(self, text, prompt="我剛到家", **kw):
        return xl_finish.finish_reply(text, channel="discord", sender=OWNER, db=self.db, prompt=prompt,
                                      gated=True, split=False, **kw)["text"]


class HerWordsAreKept(Base):
    def test_default_settings_send_every_sentence_as_is(self):
        for name, text in KEPT.items():
            with self.subTest(name):
                self.assertEqual(self.send(text), text)

    def test_old_stored_settings_cannot_bring_the_rewrite_back(self):
        """舊版存過 soften／drop、stage_strip=on 這些值：現在讀到也不會再改她的話。"""
        line_style.init(self.db)
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (sender TEXT, name TEXT, value TEXT, PRIMARY KEY(sender, name))")
        for name, value in (("past_mode", "soften"), ("past_mode", "drop"), ("stage_strip", "on"), ("rate_guard", "on"),
                            ("gap_guard", "strict"), ("reply_recheck", "on"), ("casual_drop", "on")):
            for owner in (OWNER,):
                try:
                    self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?,?)", (owner, name, value))
                except sqlite3.Error:
                    pass
            for text in (KEPT["共同過去"], KEPT["舞台動作"], KEPT["晚回抱怨"]):
                self.assertEqual(self.send(text), text, name)

    def test_multi_turn_context_does_not_trigger_a_rewrite(self):
        """前文弄反、她讀的東西說成他說的：只記錄（事實在她的脈絡裡，修的是記憶）。"""
        speakers = [{"role": "user", "content": "我昨天自己把床單洗了"}, {"role": "assistant", "content": "我幫你收衣服喔"}]
        text = "你昨天幫我洗床單、收衣服，辛苦了。"
        self.assertEqual(self.send(text, speakers=speakers), text)

    def test_closed_topic_is_a_fact_not_a_deletion(self):
        """他說過先別提的事：附註讓她自己知道，送出前不再刪她的句子。"""
        import line_topics
        self.assertFalse(hasattr(line_topics.Gate, "strip_reply"))


class NothingGuessesFromWords(Base):
    def test_her_words_leave_no_mark(self):
        """量過會常常報錯的字詞檢查拿掉了：她怎麼說，背後都不再記一筆「可能有問題」。"""
        for text in KEPT.values():
            self.send(text)
        self.assertEqual(self.rows(), [])

    def test_old_switches_are_gone_and_old_values_do_no_harm(self):
        import line_inner
        for name in ("past_mode", "past_detail", "life_check_mode", "ownlife_chat_verify"):
            line_inner.set_setting(self.db, OWNER, name, "off")
        line_style.apply_guards(self.db, OWNER)
        self.assertEqual(self.send(KEPT["睏"]), KEPT["睏"])
        self.assertNotIn("life_check_mode", xl_life.SETTINGS)


class SafetyAndFormatStay(Base):
    def test_secret_is_still_masked(self):
        secret = "sk-" + "a1B2" * 8
        masked, count = line_guard.redact(f"金鑰是 {secret} 喔", secrets=[secret])
        self.assertEqual(count >= 1, True)
        self.assertNotIn(secret, masked)

    def test_unknown_url_is_marked(self):
        self.assertIn("未核對", self.send("看這個 https://example.org/made-up 就知道了。"))

    def test_hant_and_cut_still_run(self):
        self.assertNotIn("这个", self.send("这个我觉得超好吃。"))
        half = "今天我看了很多東西，真的好累。我後來去了那個地方然後"
        self.assertNotIn("地方然後", xl_base.send_guards(half, finish="max-tokens"))   # 引擎說寫到上限才剪
        self.assertEqual(xl_base.send_guards(half, finish="completed"), half)


class OldMachineryIsGone(unittest.TestCase):
    def test_modules_and_functions(self):
        self.assertIsNone(importlib.util.find_spec("line_gap"))
        for name in ("strip_stage", "past_claims", "mend_drops", "STAGE_STRIP", "CASUAL_DROP", "FALLBACK_UNVERIFIED"):
            self.assertFalse(hasattr(line_guard, name), name)
        for name in ("_gap_fix", "_recheck", "_recheck_rewrite"):
            self.assertFalse(hasattr(xl_base.Host, name), name)

    def test_settings_are_gone(self):
        for name in ("casual_drop", "stage_strip", "gap_guard", "gap_note_when", "gap_late_hours", "ex_gap",
                     "gap_time_gate", "gap_min_minutes", "reply_recheck", "recheck_daily", "rate_guard", "rate_window",
                     "rate_ha", "rate_emoji", "rate_echo", "rate_q_window", "rate_question", "rate_care",
                     "backstage_evidence", "backstage_disown", "backstage_note"):
            self.assertNotIn(name, line_style.SETTINGS, name)
        self.assertNotIn("xlt_hooks", xl_turn.SETTINGS)
        self.assertFalse({"past_mode", "past_detail"} & set(line_style.SETTINGS))

    def test_short_reply_machinery_and_reach_text_are_gone(self):
        import reply_pacing
        import xl_reach
        self.assertFalse(hasattr(reply_pacing, "SHORT_STYLES"))
        self.assertFalse(hasattr(xl_finish, "short_reply"))
        for name in ("DUE_TEXT", "THROWBACK_TEXT", "compose", "due", "throwback"):
            self.assertFalse(hasattr(xl_reach, name), name)
        self.assertFalse([k for k in xl_reach.SETTINGS if k.startswith(("reach_due", "reach_back", "reach_warm"))])


class HerOwnBubbles(unittest.TestCase):
    """她自己分幾個泡泡就是幾個。"""

    def test_six_or_more_stay_separate(self):
        import line_deliver
        import xl_host
        parts = [f"第{n}句想講的話" for n in range(1, 9)]
        self.assertEqual(line_deliver.self_bubbles("\n\n".join(parts), xl_host.BUBBLE_FUSE, xl_host.BUBBLE_FUSE), parts)

    def test_fuse_joins_the_rest_without_losing_a_word(self):
        import line_deliver
        import xl_host
        fuse = xl_host.BUBBLE_FUSE
        parts = [f"第{n}句想講的話" for n in range(1, fuse + 6)]
        out = line_deliver.self_bubbles("\n\n".join(parts), fuse, fuse)
        self.assertEqual(len(out), fuse)
        self.assertEqual("\n".join(out).split("\n"), parts)


class PersonaDescribesHer(unittest.TestCase):
    """人設是正面描述，不是次數表和禁令。"""

    def setUp(self):
        self.main = (STACK / "persona.md").read_text(encoding="utf-8")
        self.addendum = (STACK / "persona-dsh-addendum.md").read_text(encoding="utf-8")

    def test_no_counts_or_quotas(self):
        for text in (self.main, self.addendum):
            for pattern in (r"最多問?\s*[一1]\s*個", r"硬上限", r"第\s*\d+\s*次", r"最多\s*\d+\s*次", r"一晚.{0,4}一次",
                            r"每次.{0,6}(?:不一樣|都換|新的說法)", r"講過一次就夠", r"不能跟示範"):
                self.assertIsNone(re.search(pattern, text), pattern)

    def test_few_prohibitions_left_and_all_are_honesty_or_safety(self):
        kept = [line for line in self.main.splitlines() if not line.startswith("小星：")  # 示範對話是她自己說的話
                and ("不要" in line or "不准" in line or "禁止" in line)]
        for line in kept:
            self.assertRegex(line, r"編|假裝|說謊|金鑰|密碼|個資|未成年|他不想|他說過", line)
        self.assertLessEqual(len(kept), 6, kept)

    def test_she_does_not_pretend_to_go_out(self):
        self.assertNotRegex(self.main, r"我(?:剛|今天)(?:去)?(?:出門|上班|下班)")


if __name__ == "__main__":
    unittest.main()

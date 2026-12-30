"""

送出前不再替她去句號、去「先講結論」、去客服句、去破折號和重複表情、照句子切泡泡；沒用工具卻說「看完了」也不擋、
不叫她重講，只在她的帳本記一筆事實。會動到文字的只剩格式和壞掉的輸出（名字前綴、字面 <br>、簡體、斷尾、網址）。
全部在記憶體、假大腦；不打模型、不碰線上 DB。"""
from __future__ import annotations

import sqlite3
import sys
import unittest
from unittest import mock
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_deliver  # noqa: E402
import line_nightly  # noqa: E402
import line_ownlife  # noqa: E402
import line_style  # noqa: E402
import settings_doc_rows  # noqa: E402
import xl_base  # noqa: E402
import xl_aitone  # noqa: E402
import xl_finish  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_sqlite  # noqa: E402
from sort_rows import said_done  # noqa: E402

OWNER = "U_b3c_words_owner"
GONE_KEYS = ("xl_style_soften", "xl_split_smart", "xl_split_short", "xl_split_questions", "ob_claim_check")
HERS = ("好啦，我知道了。\n\n你先去睡。", "先講結論：今天會下雨。", "我先查一下喔。\n\n欸找到了，是週五。",
        "整理好了，希望對你有幫助！", "我想了一下——還是你說得對", "好累😤 真的😤", "這包資料沒寫票價。",
        "如果還有其他問題，歡迎隨時問我 😊")


def sent(text, **kw):
    return xl_finish.finish_reply(text, prompt=kw.pop("prompt", "嗯嗯"), **kw)


class GoesOutAsSheSaid(unittest.TestCase):
    def test_her_sentences_are_unchanged(self):
        for text in HERS:
            self.assertEqual(sent(text)["text"], text)

    def test_unchanged_with_a_db_too(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for text in HERS:
            self.assertEqual(sent(text, db=db, sender=OWNER)["text"], text)

    def test_bubbles_follow_her_own_blank_lines(self):
        long_one = "今天上班真的好累喔，主管又臨時改需求。晚餐我想吃火鍋。你要不要一起？我先去洗澡。"
        self.assertEqual(xl_host.plan_bubbles(long_one), [long_one])
        self.assertEqual(xl_host.plan_bubbles("欸你回來了。\n\n今天好嗎。我等你好久。"),
                         ["欸你回來了。", "今天好嗎。我等你好久。"])

    def test_broken_output_is_still_fixed(self):
        self.assertEqual(sent("好啦<br>晚安。<br/>")["text"], "好啦\n晚安。")
        self.assertEqual(sent("<br>")["refused"], "empty")
        self.assertIn("<br>", sent("```html\n<br>\n```")["text"])  # 程式碼不動
        self.assertEqual(sent("这两个字我可不信，你说呢")["text"], "這兩個字我可不信，你說呢")


class RulesAreGone(unittest.TestCase):
    def test_no_functions_left(self):
        for mod, name in ((xl_base, "strip_narration"), (xl_base, "strip_service_tone"), (xl_aitone, "soften"),
                          (xl_finish, "_soften"), (line_deliver, "split_hold"), (xl_host, "smart_split"),
                          (xl_host, "CLAIM_NOTE"), (xl_host.Host, "_claim_unbacked"), (line_style, "tidy_marks")):
            self.assertFalse(hasattr(mod, name), name)

    def test_no_settings_left(self):
        for key in GONE_KEYS:
            self.assertNotIn(key, xl_host.SETTINGS)
            self.assertNotIn(key, xl_host.HINTS)
            self.assertNotIn(key, settings_doc_rows.ROWS)
        self.assertNotIn("tidy_marks", line_style.SETTINGS)
        self.assertNotIn("style_tidy_marks", settings_doc_rows.ROWS)


class Brain:
    def __init__(self, *texts, tools=()):
        self.texts, self.tools, self.prompts = list(texts), list(tools), []

    def run(self, turn):
        self.prompts.append(turn["prompt"])
        return {"ok": True, "text": self.texts.pop(0), "tools_called": self.tools,
                "trace": [{"tool": t, "brief": "git log", "ok": True} for t in self.tools], "usage": {}}


class SaidDoneWithoutDoing(unittest.TestCase):
    """她說「看完了」但那一輪沒用工具：照送、只叫一次大腦；帳本不替她記，留一筆抽查紀錄。"""

    def talk(self, *pairs, tools=()):
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        xl_mind.init(db)
        brain = Brain(*(reply for _, reply in pairs), tools=tools)
        host = xl_host.Host(brain, db=db, owner_ids=[OWNER])
        host.life_owner = OWNER  # 帳本寫在主人名下（空 DB 查不到）
        self.addCleanup(host.stop)
        xl_life.set_option(db, host.sender, "life_on", "off")
        out = []
        with mock.patch("guard_events.note") as seen:
            for n, (ask, _) in enumerate(pairs):
                host.receive({"channel": "discord", "chat": "r", "sender": OWNER, "message_id": str(n), "text": ask})
                self.assertTrue(host.process_one())
                while items := host.take("discord"):
                    for item in items:
                        out.append(item["text"])
                        host.ack(item["key"], True, None, ids=["1"])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM xl_mind").fetchone()[0], 0)  # 不替她在帳上記事
        return out, brain, [c.args[1] for c in seen.call_args_list if c.args[0] == "uncalled_check"]

    def test_sent_once_and_written_down(self):
        out, brain, rows = self.talk(("你去看commit記錄啊", "全部看完了，你改好多喔。"))
        self.assertEqual(out, ["全部看完了，你改好多喔。"])
        self.assertEqual(len(brain.prompts), 1)
        self.assertEqual(rows, [])  # 回話當下不看字；聊完整理時她自己認（下面那條）

    def test_normal_answers_leave_nothing(self):
        for ask, reply in (("晚餐吃了嗎", "我吃完了，超飽"), ("你去看commit記錄啊", "還沒看完，等我一下"),
                           ("你那部劇看完了嗎", "還沒啦，卡在第三集"), ("今天好累", "辛苦了，做完了就休息")):
            self.assertEqual(self.talk((ask, reply))[2], [], reply)

    def test_real_work_leaves_nothing(self):
        self.assertEqual(self.talk(("你去看commit記錄啊", "看完了"), tools=("bash",))[2], [])

    def test_done_in_an_earlier_turn_is_not_false(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        xl_mind.init(db)
        self.assertEqual(said_done(db, OWNER, "看完了啊", "看完了啊", ("bash",)), 0)
        self.assertEqual(said_done(db, OWNER, "全部看完了，你改好多喔。", "全部看完了"), 1)


class HerNotesAndLetters(unittest.TestCase):
    """她記的筆記、生日祝福都是她自己寫的，沒有「怎麼寫」的規則和檢查。"""
    BODY = "這家店的湯頭熬了八小時。我今天吃了一整天泡麵的感覺都被勾起來了"

    def test_a_note_is_kept_whatever_she_reacts_with(self):
        import social_look  # noqa: PLC0415
        db = sqlite3.connect(":memory:")
        line_ownlife.init(db)
        for words in (self.BODY, "我剛吃了都還會餓", "這篇在講規則怪談，滿毛的，想跟他說"):
            _said, error = social_look.note(db, OWNER, {"posts": [{"title": "他傳的拉麵照", "words": words}]})
            self.assertFalse(error)
            self.assertEqual(db.execute("SELECT note FROM ownlife_notes ORDER BY id DESC").fetchone()[0], words)
        self.assertEqual(line_ownlife._split_note(self.BODY)[0], "這家店的湯頭熬了八小時。")

    def test_nobody_else_writes_for_her(self):
        for name in ("note_prompt", "shot_prompt", "pick_prompt", "check_note", "check_shot", "ask", "feed_round", "shared_round"):
            self.assertFalse(hasattr(line_ownlife, name), name)
        source = (BRIDGE / "line_care.py").read_text(encoding="utf-8")
        self.assertNotIn("xl_quick.ask", source.split("async def occasions")[1].split("async def ")[0])


if __name__ == "__main__":
    unittest.main()

"""聊完整理只記「誰說過什麼」，不替她寫成她想做；她動了才算她的。舊的一列都不少，看的時候標成背景記的。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_sort  # noqa: E402
from tests.sort_rows import row  # noqa: E402
from tests.test_semgate3_sort import NOW, OWNER, SortBase as _Base  # noqa: E402

HERS = [("他說那部紀錄片很好看", "你可以去看那部火車的紀錄片", "好啊聽起來不錯", "你可以去看那部火車的紀錄片"),
        ("小星說想試試看手沖", "我買了濾杯", "真的喔，我也想試試看手沖", "我也想試試看手沖"),
        ("他要她真正看懂那筆合併", "妳要真的看懂那筆合併啦", "嗯嗯", "妳要真的看懂那筆合併啦")]


class ExtractSource(_Base):
    def rows(self):
        return self.db.execute("SELECT kind, what, why, src, state FROM xl_mind ORDER BY id").fetchall()

    def test_never_writes_that_she_wants_to(self):
        """性質：不管他說還是她說、字怎麼寫，整理那一步都不會留下一列「想做」。"""
        for text, his, reply, quote in HERS:
            self.assertEqual(self.sort(his, reply, row("想做的", text, quote)), {"想做的": 1}, text)
        got = self.rows()
        self.assertEqual([r[0] for r in got], [xl_mind.HEARD] * 3)
        self.assertEqual([r[2] for r in got], ["他說：「你可以去看那部火車的紀錄片」", "我說：「我也想試試看手沖」", "他說：「妳要真的看懂那筆合併啦」"])
        scene = xl_mind.scene_block(self.db, OWNER, now=NOW + 60)
        self.assertNotIn("想做／想看", scene)
        self.assertIn("[聊天提過的・還沒決定要不要做] 他說那部紀錄片很好看（他說的、聊完背景今天記的，還沒動過）｜原因：他說：「你可以去看那部火車的紀錄片」", scene)

    def test_words_nobody_said_are_not_written(self):
        self.assertEqual(self.sort("早安", "早呀", row("想做的", "想去看海", "我想去看海"), row("想做的", "想去爬山")), {})
        self.assertEqual(self.rows(), [])

    def test_quoted_from_others_is_not_his(self):
        self.assertEqual(self.sort("> 大家快去看那部紀錄片\n哈哈", "喔", row("想做的", "看那部紀錄片", "大家快去看那部紀錄片")), {})

    def test_same_thing_is_not_written_twice(self):
        text, his, reply, quote = HERS[0]
        self.sort(his, reply, row("想做的", text, quote))
        self.assertEqual(self.sort(his, reply, row("想做的", text, quote)), {})
        self.assertEqual(len(self.rows()), 1)

    def test_it_is_hers_once_she_picks_it_up(self):
        self.sort(HERS[0][1], HERS[0][2], row("想做的", HERS[0][0], HERS[0][3]))
        item = xl_mind.active(self.db, OWNER, now=NOW)[0]
        self.assertEqual(item["kind"], xl_mind.HEARD)
        xl_mind.transition(self.db, OWNER, item["id"], "doing", why="看了開頭", src="mind_note", now=NOW + 60)
        now = xl_mind.active(self.db, OWNER, now=NOW + 60)[0]
        self.assertEqual((now["kind"], now["state"], now["by"]), ("want", "doing", "他說的、聊完背景"))

    def test_old_ones_are_all_still_there_and_marked(self):
        """以前背景記的「想做」：一列都沒改、沒刪，看的時候標背景記的；她自己記的不受影響。"""
        old = [xl_mind.add(self.db, OWNER, kind, "chat", what, src=src, now=NOW - 86400, exact=True) for kind, what, src in (
            ("want", "看完那筆合併", "extract"), ("plan", "把照片傳給他", "extract"), ("want", "寫便利商店的小說", "mind_note"),
            ("ask", "問他窗簾裝了沒", "extract"), ("care", "他肩膀痠", "extract"), ("promise", "幫他列五部片", "extract"), ("want", "看懂潮汐表", "lifeself_carry"))]
        before = self.db.execute("SELECT * FROM xl_mind ORDER BY id").fetchall()
        got = {r["id"]: r for r in xl_mind.active(self.db, OWNER, limit=xl_mind.EVERY, now=NOW)}
        self.assertEqual(sorted(got), sorted(old))
        self.assertEqual([got[i]["kind"] for i in old], ["heard", "heard", "want", "ask", "care", "promise", "want"])
        self.assertEqual([got[i]["by"] for i in old], ["聊完背景", "聊完背景", "我自己", "聊完背景", "聊完背景", "聊完背景", "以前的程式"])
        self.assertEqual(self.db.execute("SELECT * FROM xl_mind ORDER BY id").fetchall(), before)

    def test_each_kind_is_in_one_of_her_two_lists(self):
        """她用 mind_note 的 list 看：每一種都歸在兩段其中一段，不會有哪一種兩邊都不列。"""
        self.assertEqual({*xl_idle.MINE, *xl_idle.HIS}, {*xl_mind.KINDS, xl_mind.HEARD})
        self.assertFalse(set(xl_idle.MINE) & set(xl_idle.HIS))
        self.assertNotIn(xl_mind.HEARD, xl_mind.KINDS)  # 她的工具不能直接記這種

    def test_other_rows_still_work(self):
        got = self.sort("我肩膀有點痠", "那你休息一下，我晚點列五部片給你", row("牽掛", "他肩膀痠", "那你休息一下"),
                        row("我答應的", "列五部片給他", "我晚點列五部片給你"), row("想問他", "問他肩膀好了沒", "那你休息一下"))
        self.assertEqual(got.get("牽掛"), 1)
        self.assertEqual(got.get("我答應的"), 1)
        self.assertLessEqual({r[0] for r in self.rows()}, {"care", "promise", "ask"})

    def test_the_form_does_not_ask_for_her_wishes(self):
        text = dict(xl_sort.FORM)["想做的"]
        self.assertIn("是誰說了什麼", text)
        self.assertIn("之後我自己決定", text)
        json.dumps(text)


if __name__ == "__main__":
    unittest.main()

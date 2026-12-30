"""還沒做到的約定一直看得到；做到了、不算了由她自己標，標了就不在那一段。程式不看字猜哪件是約定。全部假資料。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from sort_rows import row
from test_memory_front import DAY, FrontBase
from test_self_mem import OWNER

import mylog_mcp
import xl_bond
import xl_front
import xl_mind
import xl_promise
import xl_sort

TITLE = xl_front.PARTS[0][1]


class Promises(FrontBase):
    def section(self):
        """現在新開一段對話，「還沒做到的」那一段。"""
        text = xl_front.whole(xl_front.gather(self.host, self.now)[0], self.now, 40000)
        return text.split(TITLE, 1)[1].split("\n他這個人：")[0] if TITLE in text else ""

    def segment(self, his, mine, before=""):
        return xl_sort.Turn(self.db, OWNER, his, mine, before=before, now=self.now, refs=["req:1"])

    def test_four_kinds_with_when_and_who(self):
        xl_mind.add(self.db, OWNER, "promise", "chat", "幫他找露營椅", now=self.now - 3 * DAY)
        xl_mind.add(self.db, OWNER, "promise", "work", "整理旅遊清單", now=self.now - 2 * DAY)
        xl_sort.store(self.segment("我禮拜天拍給你看", "好啊"), [row("他答應的", "他會拍新書桌給我看", "我禮拜天拍給你看", day="01/17", how="")])
        xl_sort.store(self.segment("下個月一起看流星雨", "好，說定了"),
                      [row("說好的", "下個月一起看流星雨", "下個月一起看流星雨", me="好，說定了", how="一次")])
        got = self.section()
        for text in ("幫他找露營椅（我答應他的", "整理旅遊清單（他交代我的", "他會拍新書桌給我看（1/17）（他答應我的", "下個月一起看流星雨（我們說好的", "說的"):
            self.assertIn(text, got)

    def test_always_is_not_waiting(self):
        xl_sort.store(self.segment("以後十二點就叫我睡", "好，我會叫你"),
                      [row("說好的", "十二點叫他去睡", "以後十二點就叫我睡", me="好，我會叫你", how="一直")])
        self.assertNotIn("十二點叫他去睡", self.section())
        self.assertIn("十二點叫他去睡", xl_front.whole(xl_front.gather(self.host, self.now)[0], self.now, 40000))

    def test_she_marks_it_with_the_tools_she_has(self):
        one = xl_mind.add(self.db, OWNER, "promise", "chat", "幫他找露營椅", now=self.now - 3 * DAY)
        two = xl_bond.add(self.db, OWNER, "us", "一起看流星雨", mutual=True, kind="約定", pact="open", now=self.now)
        self.talk()
        xl_mind.transition(self.db, OWNER, one, "done", why="找到了", now=self.now)
        self.assertTrue(xl_bond.settle(self.db, OWNER, two, "dropped", now=self.now))
        self.assertEqual(self.section(), "")
        got = self.front(self.talk())
        self.assertIn("・做到了：「幫他找露營椅」", got)
        self.assertIn("一起看流星雨（不算了）", got)

    def test_sorting_afterwards_closes_the_right_one(self):
        one = xl_mind.add(self.db, OWNER, "promise", "chat", "幫他找露營椅", now=self.now - 3 * DAY)
        two = xl_bond.add(self.db, OWNER, "us", "一起看流星雨", mutual=True, kind="約定", pact="open", now=self.now)
        listed = xl_sort.listing(self.db, OWNER, self.now)
        self.assertEqual((listed.count(f"m{one} "), listed.count(f"b{two} ")), (1, 1))
        turn = self.segment("流星雨不看了 那天要值班", "椅子我找到了，連結給你")
        got = xl_sort.store(turn, [row("有結果", "流星雨", "流星雨不看了", id=f"b{two}", how="不算了"),
                                   row("有結果", "露營椅", "椅子我找到了", id=f"m{one}", how="做到了")])
        self.assertEqual(got, {"有結果": 2})
        self.assertEqual(self.section(), "")
        self.assertEqual(xl_bond.get(self.db, two)["pact"], "dropped")

    def test_only_what_was_really_said_closes_it(self):
        one = xl_mind.add(self.db, OWNER, "promise", "chat", "幫他找露營椅", now=self.now - 3 * DAY)
        xl_sort.store(self.segment("嗨", "嗨"), [row("有結果", "露營椅", "椅子買到了", id=f"m{one}", how="做到了")])
        xl_sort.store(self.segment("嗨", "嗨"), [row("有結果", "露營椅", "嗨", id="m999", how="做到了")])
        self.assertIn("幫他找露營椅", self.section())

    def test_words_alone_never_make_a_promise(self):
        """句子裡有「答應」「說好」的一般記憶，不會被當成還沒做到的約定。"""
        self.rows += [self.mem("k7", "使用者答應過弟弟要戒菸", "line/shared", 5), self.mem("k8", "小星和使用者說好不提前公司", "line/agreements", 5)]
        self.sync()
        xl_bond.add(self.db, OWNER, "him", "他說好像快感冒了", now=self.now)
        self.assertEqual(self.section(), "")

    def test_moving_the_day_keeps_it_open(self):
        old = xl_bond.add(self.db, OWNER, "us", "週六去看展", mutual=True, kind="約定", pact="open", now=self.now)
        xl_bond.fix(self.db, OWNER, old, "改成週日去看展", now=self.now)
        self.assertIn("改成週日去看展", self.section())

    def test_not_twice_in_the_same_turn(self):
        xl_mind.add(self.db, OWNER, "promise", "chat", "幫他找露營椅", now=self.now - 3 * DAY)
        prompt = self.talk()
        self.assertEqual(prompt.split("【我最近改了自己什麼】")[0].count("幫他找露營椅"), 1)
        self.assertEqual(prompt.count("陪他看陶藝展"), 1)  # 她說過的「答應過」也一樣，只在一個地方


class Tool(unittest.TestCase):
    def test_bond_fix_marks_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.sqlite3"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE owners (sender TEXT PRIMARY KEY)")
            db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
            one = xl_bond.add(db, OWNER, "us", "一起看流星雨", mutual=True, kind="約定", pact="open", now=1.0, check_standby=False)
            db.commit()
            with unittest.mock.patch.object(xl_mind, "_is_standby", lambda _o: False):
                got = mylog_mcp._bond_tool(str(path), "bond_fix", {"id": one, "promise": "done"})
                listed = mylog_mcp._bond_tool(str(path), "bond_list", {})
            self.assertIn("做到了", json.dumps(got, ensure_ascii=False))
            self.assertIn("（做到了）", json.dumps(listed, ensure_ascii=False))
            self.assertEqual(xl_promise.open_rows(db, OWNER, 2.0), [])
            db.close()


if __name__ == "__main__":
    unittest.main()

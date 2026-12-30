"""聊完靜下來那一次，她寫的表真的落到哪裡；程式只查事實（原話、編號、日子、工具）。"""
import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
for path in (BRIDGE, BRIDGE / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import guard_events  # noqa: E402
import line_inner  # noqa: E402
import line_topics  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_after  # noqa: E402
import xl_bond  # noqa: E402
import xl_days  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_notes  # noqa: E402
import xl_sort  # noqa: E402
import xl_sqlite  # noqa: E402
import xl_want  # noqa: E402
from sort_rows import row  # noqa: E402
from test_integ_i2_bond import OWNER, Base  # noqa: E402

NOW = time.mktime((2026, 12, 25, 21, 0, 0, 0, 0, -1))  # 週五晚上


class SortBase(Base):
    def setUp(self):
        super().setUp()
        self.events = []
        patcher = mock.patch.object(guard_events, "note", lambda *a, **_k: self.events.append(tuple(a)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def sort(self, prompt, reply, *rows, **kw):
        """她回這幾列 → 跑真的整理那一步；回 stored。self.sent 是真的給她看的內容。"""
        async def ask(_system, user):
            self.sent = user
            return json.dumps({"rows": list(rows)}, ensure_ascii=False)
        kw.setdefault("now", NOW)
        return asyncio.run(xl_mind.extract_after_turn(self.db, None, OWNER, prompt, reply, ask_fn=ask, **kw))["stored"]

    def him(self):
        return [r["text"] for r in xl_bond.rows(self.db, OWNER, "him")]


class Days(unittest.TestCase):
    def test_next_monday_is_not_guessed(self):
        """12/25（週五）說的「下週一」是 12/28，不是 12/29。"""
        line = xl_days.table(NOW)
        self.assertIn("下週＝週一 12/28", line)
        self.assertIn("這個月底 12/31", line)

    def test_across_the_year(self):
        line = xl_days.table(time.mktime((2026, 12, 31, 9, 0, 0, 0, 0, -1)))
        self.assertIn("明天 1/1", line)

    def test_stamp(self):
        for text, want in (("12/28", "12-28 10:00"), ("01/02 09:30", "01-02 09:30"), ("2026-12-31", "12-31 10:00")):
            self.assertEqual(time.strftime("%m-%d %H:%M", time.localtime(xl_days.stamp(text, NOW))), want)
        self.assertIsNone(xl_days.stamp("下週一", NOW))  # 看不懂就不猜
        self.assertIsNone(xl_days.stamp("13/45", NOW))


class Facts(SortBase):
    def test_what_she_is_given(self):
        self.sort("> 下個月要搬去台中\n欸你看這個", "哇", tools=["web_search"], before="在幹嘛", earlier="他：今天好累")
        for want in ("下週＝週一 12/28", "這一輪用過的工具：web_search", "不是他說的話）：\n> 下個月要搬去台中",
                     "他這句：欸你看這個", "我上一句：在幹嘛", "他：今天好累"):
            self.assertIn(want, self.sent)
        self.sort("早安", "早呀")
        self.assertIn("這一輪用過的工具：沒有用工具", self.sent)

    def test_quoted_reply_is_not_his_words(self):
        line = "他這句是用「回覆」指著小明說過的這句：「我下個月要結婚」"
        self.assertEqual(self.sort("笑死", "哈哈", row("他的事-暫時", "他下個月要結婚", "我下個月要結婚"), quoted=line), {})
        self.assertIn("小明說過的這句", self.sent)
        self.assertEqual(self.him(), [])


class HisWords(SortBase):
    """寫進「他的事」要帶他的原話，原話真的是他打的才寫。"""

    def test_her_dog_never_becomes_his(self):
        rows = [row("他的事-長期", "他想養柴犬", "我想養柴犬"), row("他的事-長期", "他想養柴犬", "哈哈")]
        self.assertEqual(self.sort("哈哈", "我想養柴犬欸，超可愛", *rows, before="你看這隻狗"), {})
        self.assertEqual(self.him(), [])
        self.assertIn(("bond_quote", "not_his_words", "block", "xl_mind.extract"), self.events)
        self.assertNotIn("柴犬", str(self.events))

    def test_pasted_lines_are_not_his(self):
        self.assertEqual(self.sort("> 我下個月要搬去台中\n哈哈哈", "誰啊", row("他的事-暫時", "他下個月要搬去台中", "我下個月要搬去台中")), {})
        self.assertEqual(self.him(), [])

    def test_she_saw_it_was_someone_elses(self):
        said = "公告：全體員工明天起在家上班"
        self.assertEqual(self.sort(said, "喔喔", row("別人的話", "公司公告", said), row("他的事-暫時", "他明天起在家上班", "全體員工明天起在家上班")), {})
        self.assertIn("others_words", str(self.events))

    def test_near_misses_are_kept(self):
        """很像、但該記的：他自己說的、他回「對啊」同意她問的、引用旁邊他自己加的一句、朋友的事寫清楚是誰。"""
        self.assertEqual(self.sort("我想養柴犬", "真的喔", row("他的事-長期", "他想養柴犬", "我想養柴犬")), {"他的事-長期": 1})
        self.assertEqual(self.sort("對啊", "辛苦", row("他的事-暫時", "他今天要值班", "對啊", me="你今天要值班對吧"),
                                   before="你今天要值班對吧"), {"他的事-暫時": 1})
        self.assertEqual(self.sort("> 徵才公告\n我想去應徵看看", "好耶", row("他的事-暫時", "他想去應徵看看", "我想去應徵看看")), {"他的事-暫時": 1})
        self.assertEqual(self.sort("我朋友下個月要結婚", "恭喜", row("他的事-暫時", "他朋友下個月要結婚", "我朋友下個月要結婚", who="他朋友")),
                         {"他的事-暫時": 1})
        self.assertEqual(self.him(), ["他朋友下個月要結婚", "他想去應徵看看", "他今天要值班", "他想養柴犬"])


class Change(SortBase):
    def test_only_an_id_on_the_list_can_be_changed(self):
        self.assertEqual(self.sort("我搬到桃園了", "哇", row("改掉舊的", "他住桃園", "我搬到桃園了", id="b99", how="變了")), {"改掉舊的": 1})
        self.assertEqual(self.him(), ["他住桃園"])  # 編號是假的：當新的事記，不去動別筆

    def test_real_id(self):
        old = xl_bond.add(self.db, OWNER, "him", "他住嘉義", now=NOW - 86400)
        self.sort("我搬到桃園了", "哇", row("改掉舊的", "他住桃園", "我搬到桃園了", id=f"b{old}", how="變了"))
        self.assertIn(f"b{old} 他住嘉義", self.sent)
        self.assertEqual(self.him(), ["他住桃園"])


class RightAway(SortBase):
    """要他記住的、更正的，那一輪聊完就記，不用等滿 5 輪、也不用特定的口令。"""

    def test_no_password_needed(self):
        for said, text in (("記住我明天十點看診", "他明天十點看診"), ("這很重要，我對蝦過敏", "他對蝦過敏")):
            self.assertEqual(self.sort(said, "好，記住了", row("他的事-長期", text, said)), {"他的事-長期": 1}, said)

    def test_corrections_in_any_words(self):
        for old, said, new, how in (("他住在台北", "我其實不住台北", "他不住台北", "記錯"),
                                    ("他養的是貓", "你記錯了，我養的是狗", "他養的是狗", "記錯"),
                                    ("他要去台中", "不是啦，我是說嘉義", "他要去嘉義", "記錯")):
            was = xl_bond.add(self.db, OWNER, "him", old, now=NOW - 90000)
            self.assertEqual(self.sort(said, "喔喔好", row("改掉舊的", new, said, id=f"b{was}", how=how)), {"改掉舊的": 1}, said)
            self.assertNotIn(old, self.him())
            self.assertIn(new, self.him())

    def test_sounds_like_it_but_is_not(self):
        for said in ("我忘記帶鑰匙了", "搞錯了，我買錯尺寸"):
            self.assertEqual(self.sort(said, "哎呀"), {}, said)
        self.assertEqual(self.him(), [])

    def test_a_strong_moment(self):
        said = "我考砸了，我不知道該怎麼辦"
        self.assertEqual(self.sort(said, "我在", row("很重的情緒", "他考砸了，不知道該怎麼辦", said)), {"很重的情緒": 1})


class Topics(SortBase):
    """別提、先放著、有結果、又提起：她看原話記，程式只查原話在不在、編號有沒有。"""

    def closed(self, later=0):
        return line_topics.closed(self.db, OWNER, NOW + later)

    def test_what_the_word_list_missed(self):
        for said, topic in (("先不要聊工作好不好", "工作"), ("減肥這話題可以跳過嗎", "減肥"), ("別再提醒我喝水了", "喝水")):
            self.assertEqual(self.sort(said, "好", row("別提", topic, said)), {"別提": 1}, said)
        self.assertEqual({t for t, s in self.closed() if s == "hush"}, {"工作", "減肥", "喝水"})
        for said, k, topic in (("簡報的事告一段落", "有結果", "簡報"), ("同學會好像要延後", "先放著", "同學會"), ("不去了啦墾丁", "有結果", "墾丁")):
            self.assertEqual(self.sort(said, "嗯", row(k, topic, said)), {k: 1}, said)
        self.assertIn(("同學會", "parked"), self.closed())

    def test_words_alone_do_nothing(self):
        """以前字詞表會切出「外送了自己煮」「老師」；她沒寫就什麼都沒有。"""
        for said in ("別叫外送了自己煮", "他說不要叫他老師", "這家店不用提早訂位", "你不用擔心我會準時睡", "別人的報告還沒交"):
            self.assertEqual(self.sort(said, "好喔"), {})
        self.assertEqual(self.closed(), [])

    def test_period_comes_from_his_words(self):
        self.sort("這週先別提考試", "好", row("別提", "考試", "這週先別提考試", day="12/27"))
        self.sort("以後別再提前任了", "好", row("別提", "前任", "以後別再提前任了"))
        self.assertEqual(self.closed(2 * 86400), [("前任", "hush"), ("考試", "hush")])
        self.assertEqual(self.closed(3 * 86400), [("前任", "hush")])

    def test_he_brings_it_up_again(self):
        self.sort("墾丁先擱著", "好", row("先放著", "墾丁", "墾丁先擱著"))
        self.sort("別再提減肥", "好", row("別提", "減肥", "別再提減肥"))
        said = "墾丁的房間訂好了！欸我想聊減肥"
        self.assertEqual(self.sort(said, "哇", row("又提起", "墾丁", "墾丁的房間訂好了", id="t1"), row("又提起", "減肥", "我想聊減肥", id="t2"),
                                   row("又提起", "沒這件", "墾丁的房間訂好了", id="t9")), {"又提起": 2})
        self.assertIn("t1 先放著：墾丁", self.sent)
        self.assertEqual(self.closed(), [])

    def test_her_own_wish_is_not_his(self):
        self.assertEqual(self.sort("嗯", "那別提工作了", row("別提", "工作", "那別提工作了")), {})
        self.assertEqual(self.closed(), [])


class QuoteStillKept(SortBase):
    """原話核對（GUARDS.md sort_quote）只擋「不是那個人說的」；很像但該記的照記。"""

    def test_close_enough_is_kept(self):
        for said, quote in (("我下個月要搬去台中，超累", "我下個月要搬去台中"),   # 只抄一段
                            ("我下個月要搬去台中 ！", "我下個月要搬去台中!"),      # 標點、空格不同
                            ("ＯＫ 那我約你禮拜六看電影", "OK那我約你禮拜六看電影")):  # 全形半形
            self.assertEqual(self.sort(said, "好", row("他約我", "x", quote), channel="discord"), {"他約我": 1}, said)
        self.assertEqual(self.events, [])

    def test_his_own_words_next_to_a_forward(self):
        got = self.sort("> 禮拜六一起吃飯嗎\n他約我欸，那我們改禮拜天看電影好不好", "好", row("別人的話", "朋友約他", "禮拜六一起吃飯嗎"),
                        row("他約我", "看電影", "那我們改禮拜天看電影好不好"), channel="discord")
        self.assertEqual(got.get("他約我"), 1)


class WhileTalking(SortBase):
    """她回話時用工具記他的事：也要附他的原話（真的 mylog_mcp、真的檔案庫）。"""

    def setUp(self):
        super().setUp()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.file = Path(self.folder.name) / "line.sqlite3"
        self.db = xl_sqlite.connect(str(self.file))
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        xl_bond.init(self.db)
        self.db.commit()

    def tool(self, name, **args):
        got = mylog_mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, str(self.file))
        return got["result"]["isError"], got["result"]["content"][0]["text"]

    def test_her_shiba_is_not_his(self):
        xl_want.speaking(self.db, "r1", "哈哈")
        failed, said = self.tool("bond_note", zone="him", text="他想養柴犬", he_said="我想養柴犬")
        self.assertTrue(failed)
        self.assertIn("沒有記成他的事", said)
        self.assertTrue(self.tool("bond_note", zone="him", text="他想養柴犬")[0])
        self.assertEqual(self.him(), [])
        self.assertEqual([e[1] for e in self.events], ["not_his_words", "no_quote"])

    def test_a_forwarded_line_is_not_his(self):
        xl_want.speaking(self.db, "r1", "> 我下個月要結婚了\n我朋友傳的")
        self.assertTrue(self.tool("bond_note", zone="him", text="他要結婚", he_said="我下個月要結婚了")[0])

    def test_what_he_really_said_goes_in(self):
        xl_want.speaking(self.db, "r1", "我下個月 要搬去台中！")
        self.assertFalse(self.tool("bond_note", zone="him", text="他要搬去台中", he_said="我下個月要搬去台中!")[0])  # 空格、標點
        self.db.execute("CREATE TABLE xl_after (rid TEXT, prompt TEXT, answer TEXT, at REAL)")
        self.db.execute("INSERT INTO xl_after VALUES ('r0', '我不吃香菜', '記住了', ?)", (time.time() - 5000,))
        self.db.commit()
        self.assertFalse(self.tool("bond_note", zone="him", text="他不吃香菜", he_said="不吃香菜")[0])  # 之前聊的
        self.assertTrue(self.tool("bond_note", zone="him", text="他會記住", he_said="記住了")[0])  # 那是她說的
        self.assertEqual(sorted(self.him()), ["他不吃香菜", "他要搬去台中"])

    def test_his_words_are_stored_with_it(self):
        xl_want.speaking(self.db, "r1", "我下個月要搬去台中，不對，是嘉義")
        self.assertFalse(self.tool("bond_note", zone="him", text="他要搬去台中", he_said="我下個月要搬去台中")[0])
        first = xl_bond.rows(self.db, OWNER, "him")[0]["id"]
        self.assertFalse(self.tool("bond_fix", id=first, text="他要搬去嘉義", he_said="不對，是嘉義")[0])
        self.assertEqual([r[0] for r in self.db.execute("SELECT quote FROM xl_bond ORDER BY id")], ["我下個月要搬去台中", "不對，是嘉義"])

    def test_things_that_need_no_quote(self):
        self.assertFalse(self.tool("bond_note", zone="us", text="我們說好週末看電影")[0])
        old = xl_bond.add(self.db, OWNER, "him", "他喜歡喝茶", now=NOW - 9)
        self.assertFalse(self.tool("bond_fix", id=old, kind="喜好")[0])       # 只改分類
        now_id = xl_bond.rows(self.db, OWNER, "him")[0]["id"]
        self.assertTrue(self.tool("bond_fix", id=now_id, text="他喜歡喝咖啡")[0])  # 改內容要有他的話
        self.assertFalse(self.tool("bond_fix", id=now_id, drop=True)[0])     # 收回

    def test_his_words_are_kept_only_while_she_answers(self):
        xl_want.speaking(self.db, "r1", "我下個月要搬去台中")
        xl_want.speaking(self.db)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_now_said").fetchone()[0], 0)


class Care(SortBase):
    """牽掛和放下（以前是 xl_distress 的字詞）：她看得懂「燒退了」，也看得懂「沒事了你去忙」不是在講身體。"""

    def open(self):
        return [r["what"] for r in xl_mind.active(self.db, OWNER, kinds=("care", "worry"), now=NOW + 60)]

    def test_she_lets_go_of_the_one_that_is_better(self):
        for said in ("燒退了", "今天終於睡得著了，頭也不痛了", "感冒差不多了，只剩咳嗽", "我好多了，謝謝你"):
            item = xl_mind.add(self.db, OWNER, "care", "chat", "他感冒還沒好", now=NOW - 86400)
            self.assertEqual(self.sort(said, "那就好", row("放下牽掛", "他好了", said, id=f"m{item}")), {"放下牽掛": 1}, said)
            self.assertIn(f"m{item} ", self.sent)
            self.assertEqual(self.open(), [])

    def test_words_alone_do_not_close_or_open(self):
        xl_mind.add(self.db, OWNER, "care", "chat", "他感冒還沒好", now=NOW - 86400)
        for said in ("沒事了你去忙", "網路恢復了", "bug 沒事了，已經修好", "我同事好多了", "這遊戲好難過關", "累死了哈哈"):
            self.sort(said, "好")
        self.assertEqual(self.open(), ["他感冒還沒好"])

    def test_wrong_number_closes_nothing(self):
        xl_mind.add(self.db, OWNER, "care", "chat", "他感冒還沒好", now=NOW - 86400)
        mine = xl_mind.add(self.db, OWNER, "want", "chat", "學吉他", now=NOW - 86400)
        for item in ("m99", f"m{mine}", "", "b1"):  # 不存在的、不是牽掛的、別張清單的
            self.assertEqual(self.sort("我好多了", "太好了", row("放下牽掛", "他好了", "我好多了", id=item)), {})
        self.assertEqual(len(xl_mind.active(self.db, OWNER, now=NOW)), 2)

    def test_care_has_her_own_day_and_shows_when_it_was_written(self):
        self.sort("我今天值班到半夜好累", "早點睡，明天再問你", row("牽掛", "他值班到半夜很累", "明天再問你", day="12/26 20:00"))
        item = xl_mind.active(self.db, OWNER, kinds=("care",), now=NOW)[0]
        self.assertEqual(time.strftime("%m/%d %H:%M", time.localtime(item["due_at"])), "12/26 20:00")
        self.assertIn("（聊完背景今天記的，還沒動過）", xl_mind.scene_block(self.db, OWNER, now=NOW + 60))
        self.assertIn("（聊完背景 12/25 記的，還沒動過）", xl_mind.scene_block(self.db, OWNER, now=NOW + 5 * 86400))


class Herself(SortBase):
    """她說過的自己和她認的錯：以前她的回覆要出現「我最喜歡」這種字才會整理。"""

    def said(self):
        return [(k, t, s) for _i, k, t, _a, s, _e in line_inner.facts_detail(self.db, OWNER)]

    def test_plain_talk_about_herself_is_kept(self):
        for reply, text, how, kind in (("香菜退散，誰都別想逼我吃", "我討厭香菜", "討厭", "dislike"),
                                       ("鳳梨披薩根本是異端", "我覺得鳳梨披薩是異端", "看法", "view"),
                                       ("我其實還滿怕打雷的", "我怕打雷", "關於我", "fact"),
                                       ("我最喜歡下雨天的聲音", "我喜歡下雨天的聲音", "喜歡", "like")):
            self.assertEqual(self.sort("喔？", reply, row("我自己的", text, reply, how=how)), {"我自己的": 1}, reply)
            self.assertIn((kind, text, "view"), self.said())

    def test_not_what_she_said(self):
        self.assertEqual(self.sort("妳是不是喜歡恐怖片", "哪有", row("我自己的", "我喜歡恐怖片", "我喜歡恐怖片", how="喜歡")), {})
        self.assertEqual(self.said(), [])
        self.assertEqual([e[:2] for e in self.events], [("sort_quote", "not_her_words")])

    def test_changed_mind_replaces_the_numbered_one(self):
        old = line_inner.add_fact(self.db, OWNER, "dislike", "我討厭香菜", now=NOW - 86400)
        self.sort("香菜好吃嗎", "我現在覺得香菜還可以", row("我自己的", "我現在覺得香菜還可以", "我現在覺得香菜還可以", id=f"s{old}", how="看法"))
        self.assertIn(f"s{old} ", self.sent)
        self.assertEqual([t for _k, t, _s in self.said()], ["我現在覺得香菜還可以"])

    def test_owning_up_needs_her_real_words(self):
        reply = "對，我忘了叫你起床，抱歉"
        self.sort("妳今天沒叫我", reply, row("我認的錯", "我沒叫他起床", "我忘了叫你起床"))
        self.assertIn(("fact", "我沒叫他起床", "admit"), self.said())  # 記的句子換了人稱也算數
        self.sort("今天天氣好好", "對啊想出去走走", row("我認的錯", "我上週說錯話了", "上週三跟他吵架時說了重話"))
        self.assertIn(("view", "我上週說錯話了", "view"), self.said())

    def test_switched_off_keeps_nothing(self):
        line_inner.set_switch(self.db, OWNER, "selfmem", "off")
        self.assertEqual(self.sort("喔", "我怕打雷", row("我自己的", "我怕打雷", "我怕打雷", how="關於我")), {})
        self.assertEqual(self.said(), [])


class Promise(SortBase):
    def open(self):
        return [(r["kind"], r["what"], r["state"]) for r in xl_mind.active(self.db, OWNER, now=NOW)]

    def test_with_a_day_it_is_scheduled(self):
        got = self.sort("好啊", "那我下週一幫你查票價", row("我答應的", "查票價", "我下週一幫你查票價", day="12/28"))
        self.assertEqual(got, {"我答應的": 1})
        due = self.db.execute("SELECT due, status FROM life_sched").fetchall()
        self.assertEqual([(time.strftime("%m/%d %H:%M", time.localtime(d)), s) for d, s in due], [("12/28 10:00", "open")])
        self.assertEqual(self.open(), [("promise", "查票價", "later")])

    def test_only_what_she_really_said(self):
        """她把他要做的事寫成自己答應的：原話不在她的回話裡，不記。"""
        self.assertEqual(self.sort("我明天會寄給你", "好喔", row("我答應的", "寄檔案", "我明天會寄給你", day="12/26")), {})
        self.assertEqual(self.open(), [])

    def test_already_written_in_the_reply_turn(self):
        """回話那一輪她已經用工具記過：不會再多一筆，只補上時間。"""
        xl_mind.add(self.db, OWNER, "promise", "chat", "幫他查高鐵票價", now=NOW - 60)
        got = self.sort("幫我查高鐵票價", "好，我明天查高鐵票價跟你說", row("我答應的", "幫他查高鐵票價", "我明天查高鐵票價跟你說", day="12/26"))
        self.assertEqual(got, {})
        self.assertEqual(self.open(), [("promise", "幫他查高鐵票價", "later")])


    def test_no_word_list_guesses_a_promise(self):
        """「等等跟你一樣，我也要睡了」以前會排成答應的事；「我查完再跟你說」會漏。"""
        for reply in ("等等跟你一樣，我也要睡了", "晚點跟你說結果", "明天你再跟你媽說一聲"):
            self.assertEqual(self.sort("好", reply), {})
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='life_sched'").fetchone())
        for reply, what in (("我查完再跟你說", "查完跟他說"), ("改天講給你聽", "講給他聽"), ("明天早上叫你起床", "叫他起床")):
            self.sort("好", reply, row("我答應的", what, reply))
        self.assertEqual([k for k, _w, _s in self.open()], ["promise"] * 3)


class Invite(SortBase):
    """他約她：以前看字，「我跟同事一起去吃火鍋」也算約她。"""

    def got(self):
        xl_idle.init(self.db)
        return [(i["direction"], i["channel"]) for i in xl_idle.invites(self.db)]

    def test_she_recognises_it(self):
        for said in ("今晚開語音？我等你", "禮拜六帶你去海邊"):
            self.assertEqual(self.sort(said, "好呀", row("他約我", "他約我", said), channel="discord"), {"他約我": 1})
        self.assertEqual(self.got(), [("him", "discord")] * 2)

    def test_words_alone_do_nothing(self):
        for said in ("我跟同事一起去吃火鍋", "我媽叫我陪我妹去看牙醫"):
            self.sort(said, "好吃嗎")
        self.sort("在幹嘛", "要不要一起看電影", row("他約我", "他約我看電影", "要不要一起看電影"))  # 是她說的
        self.assertEqual(self.got(), [])


class Shape(unittest.TestCase):
    def test_not_a_table_is_a_failure(self):
        for raw in ("", "好喔", '{"add":[]}', '{"rows":"x"}', '{"rows":[{"k":"想'):
            self.assertIsNone(xl_sort.rows_of(raw), raw)

    def test_odd_rows_are_dropped(self):
        raw = json.dumps({"rows": ["x", {"k": "亂寫的", "t": "a"}, {"k": "牽掛"}, {"k": "牽掛：", "t": "他睡太少"}]}, ensure_ascii=False)
        self.assertEqual([(r["k"], r["t"]) for r in xl_sort.rows_of(raw)], [("牽掛", "他睡太少")])


class Handover(unittest.TestCase):
    """交件匣把這一輪的事實帶到整理那一步；舊表自動補欄位。"""

    def test_tools_and_quote_travel(self):
        db = xl_sqlite.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE xl_after (rid TEXT PRIMARY KEY, channel TEXT NOT NULL, chat TEXT NOT NULL, sender TEXT NOT NULL, "
                   "prompt TEXT NOT NULL, answer TEXT NOT NULL, at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'new', "
                   "steps TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, claimed_at REAL NOT NULL DEFAULT 0, "
                   "done_at REAL, error TEXT NOT NULL DEFAULT '')")
        xl_after.init(db)
        xl_after.init(db)
        self.assertLessEqual({"tools", "quoted"}, {r[1] for r in db.execute("PRAGMA table_info(xl_after)")})
        self.assertEqual(xl_after._tools({"tools_called": ["mcp__xlwork__web_search", "mcp__xlwork__web_search", "", None]}),  # noqa: SLF001
                         "web_search")
        hint = "【現場】\n他這句是用「回覆」指著小明說過的這句：「我要結婚」\n他對你按了讚"
        self.assertEqual(xl_after._quoted({"hint": hint}), "他這句是用「回覆」指著小明說過的這句：「我要結婚」")  # noqa: SLF001


if __name__ == "__main__":
    unittest.main()

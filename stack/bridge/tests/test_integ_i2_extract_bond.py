"""

暫存 DB＋固定時鐘＋假 ask_fn／假大腦，不打 API、不碰線上資料。
"""
import asyncio
import collections
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from test_integ_i2_bond import OWNER, STANDBY, Base  # noqa: E402
import her_name  # noqa: E402
import sort_rows  # noqa: E402

import line_context  # noqa: E402
import line_deliver  # noqa: E402
import line_spend  # noqa: E402
import xl_bond  # noqa: E402
import xl_host  # noqa: E402
import xl_idle  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_quick  # noqa: E402
import xl_rotate  # noqa: E402
import xl_selfchange  # noqa: E402
import xl_turn  # noqa: E402
import xl_sort  # noqa: E402
import xl_sqlite  # noqa: E402

NOW = datetime.datetime(2026, 12, 14, 15, 0).timestamp()
DAY = 86400.0


def said(user, who):
    """收到的整理訊息裡，「他這句」「她剛剛回的話」後面那一段。"""
    text = user.split(who + "：", 1)[1]
    return text.split("\n我剛剛回的話：")[0]


def asker(*replies):
    """假的她：照順序回那張表（sort_rows.from_items）；記下每次收到的 user 訊息。項目沒寫 quote 就補上他整句（我們的事再補她整句），
    照現在的格式回；要測原話對不上的，自己寫 quote。"""
    calls = []
    queue = list(replies)

    async def ask(_system, user):
        calls.append(user)
        data = queue.pop(0) if queue else {}
        for item in data.get("bond") or []:
            if isinstance(item, dict):
                item.setdefault("quote", said(user, "他這句"))
                if item.get("zone") == "us":
                    item.setdefault("her_quote", said(user, "我剛剛回的話"))
        return sort_rows.from_items(data)
    return ask, calls


def bond(zone, text, **kw):
    return {"bond": [{"zone": zone, "text": text, **kw}]}


def run(db, prompt, reply, ask, **kw):
    return asyncio.run(xl_mind.extract_after_turn(db, None, OWNER, prompt, reply, now=kw.pop("now", NOW),
                                                  ask_fn=ask, **kw))


class ExtractEveryTurn(Base):
    def test_cue_regex_is_gone(self):
        self.assertFalse(hasattr(xl_mind, "EXTRACT_CUE"))

    def test_plain_greeting_still_runs_once(self):
        ask, calls = asker()
        out = run(self.db, "早安", "早安呀", ask)
        self.assertTrue(out["ran"])
        self.assertEqual(len(calls), 1)

    def test_no_daily_count_limit(self):
        ask, calls = asker()
        for i in range(40):
            run(self.db, f"第{i}句", "嗯嗯", ask, now=NOW + i)
        self.assertEqual(len(calls), 40)

    def test_no_answer_is_not_done(self):
        """模型沒回應、回的不是 JSON：丟錯（交件匣重做），什麼都還沒寫進去；空的整理結果算做完。"""
        async def down(_system, _user):
            raise TimeoutError
        for ask in (down, mock.AsyncMock(return_value=""), mock.AsyncMock(return_value="好的，我整理如下"),
                    mock.AsyncMock(return_value='{"rows":[{"k":"想做的","t":"看'), mock.AsyncMock(return_value='{"add":[]}')):
            with self.assertRaises(xl_mind.ExtractFailed):
                run(self.db, "我明天要簡報", "加油", ask)
        self.assertEqual(xl_mind.active(self.db, OWNER, now=NOW), [])
        self.assertEqual(xl_bond.rows(self.db, OWNER), [])
        self.assertTrue(run(self.db, "早安", "早", mock.AsyncMock(return_value='{"rows":[]}'))["ran"])
        self.assertEqual([r[0] for r in self.db.execute("SELECT outcome FROM xl_mind_runs ORDER BY id")], ["failed"] * 5 + ["ok"])

    def test_standby_mode_never_calls(self):
        STANDBY.add(OWNER)
        ask, calls = asker(bond("him", "他要簡報"))
        out = run(self.db, "我明天要簡報", "加油", ask)
        self.assertFalse(out["ran"])
        self.assertEqual(calls, [])
        self.assertEqual(xl_bond.rows(self.db, OWNER), [])

    def test_one_question_covers_every_kind(self):
        """一次問完全部種類：每一類都在同一張表裡，而且每一類真的有人收（別人的話是用來排除的）。"""
        for name, what in xl_sort.FORM:
            self.assertIn(f"{name}：{what}", xl_sort.SYSTEM)
        ask, calls = asker()
        run(self.db, "早安", "早安呀", ask)
        self.assertEqual(len(calls), 1)

    def test_her_own_items_still_go_to_mind(self):
        ask, _ = asker({"add": [{"kind": "care", "what": "他最近睡太少"}]})
        out = run(self.db, "我昨天又熬夜到四點", "欸你這樣身體會壞掉", ask)
        self.assertEqual(out["added"], 1)
        self.assertEqual(xl_mind.active(self.db, OWNER, now=NOW)[0]["kind"], "care")


class HimZone(Base):
    def test_him_written_with_turn_refs(self):
        ask, _ = asker(bond("him", "他下週三要交季報", kind="計畫", stance="affirmed", subject="self"))
        out = run(self.db, "我下週三要交季報好煩", "加油啦", ask, refs=["req:r1"])
        self.assertEqual(out["bond"], 1)
        row = xl_bond.rows(self.db, OWNER, "him")[0]
        self.assertEqual(row["text"], "他下週三要交季報")
        self.assertEqual(row["source_refs"], ["req:r1"])
        self.assertEqual(row["src"], "extract")
        self.assertFalse(row["mutual"])  # 他區沒有「兩人確認」

    def test_refs_fall_back_to_inbox_then_time(self):
        ask, _ = asker(bond("him", "他喜歡吃辣"))
        run(self.db, "我超愛吃辣", "我記住了", ask)
        self.assertEqual(xl_bond.rows(self.db, OWNER, "him")[0]["source_refs"], [f"at:{int(NOW)}"])
        self.db.execute("CREATE TABLE xl_inbox (request_id TEXT, sender TEXT, at REAL)")
        self.db.execute("INSERT INTO xl_inbox VALUES ('rid-9', ?, ?)", (OWNER, NOW))
        ask, _ = asker(bond("him", "他養一隻橘貓"))
        run(self.db, "我家橘貓又在叫", "好可愛", ask)
        self.assertEqual(xl_bond.rows(self.db, OWNER, "him")[0]["source_refs"], ["req:rid-9"])

    def test_listing_shows_existing_ids_for_fix_of(self):
        old = xl_bond.add(self.db, OWNER, "him", "他在高雄上班", now=NOW - DAY)
        ask, calls = asker()
        run(self.db, "嗨", "嗨", ask)
        self.assertIn(f"b{old} 他在高雄上班", calls[0])

    def test_correction_marks_old_invalid_and_adds_new(self):
        old = xl_bond.add(self.db, OWNER, "him", "他在高雄上班", now=NOW - DAY)
        ask, _ = asker(bond("him", "他在嘉義上班", fix_of=old, stance="affirmed", subject="self"))
        out = run(self.db, "我不是在高雄上班啦，是嘉義", "啊抱歉我記錯了", ask, refs=["req:r2"])
        self.assertEqual(out["bond"], 1)
        live = xl_bond.rows(self.db, OWNER, "him")
        self.assertEqual([r["text"] for r in live], ["他在嘉義上班"])
        old_row = xl_bond.get(self.db, old)
        self.assertIsNotNone(old_row["invalid_at"])
        self.assertEqual(old_row["superseded_by"], live[0]["id"])
        scene = xl_bond.scene_block(self.db, OWNER, now=NOW)
        self.assertRegex(scene, r"他在嘉義上班（\d\d/\d\d 記的是：他在高雄上班）")
        self.assertNotIn("・#%d" % old, scene)

    def test_same_thing_twice_not_duplicated(self):
        xl_bond.add(self.db, OWNER, "him", "他下週三要交季報", now=NOW - DAY)
        for again in ("他下週三要交季報喔", "他下週三要交季報。", "他下週三 要交季報"):
            ask, _ = asker(bond("him", again))
            self.assertEqual(run(self.db, "下週三交季報啦", "記得", ask)["bond"], 0)
        self.assertEqual(len(xl_bond.rows(self.db, OWNER, "him")), 1)


class SheDecides(Base):
    """否定、假設、取消、講的是誰，都是她寫的時候自己判斷，程式照她寫的字存，不再拿字詞否決。
    她會不會寫錯，用真模型考（evals/mem_write_eval.py 的 bond 題，舊的擋法擋過的那幾句都在裡面）。"""

    def _kept(self, prompt, text, **kw):
        ask, _ = asker(bond("him", text, **kw))
        self.assertEqual(run(self.db, prompt, "嗯嗯", ask)["bond"], 1, prompt)
        self.assertEqual(self.events, [])
        return xl_bond.rows(self.db, OWNER, "him")[0]["text"]

    def test_words_that_used_to_be_blocked_are_kept(self):
        """以前的字詞表擋錯的句子：現在都記得進去，而且一字不改。"""
        for said, text in (
                ("我最受不了的就是吵", "他最受不了吵"), ("香菜我真的沒辦法", "他不喜歡香菜"),
                ("如果沒意外我下週搬家", "他預計下週搬家"), ("我這輩子沒吃過比這更好吃的拉麵", "他吃到這輩子最好吃的拉麵"),
                ("我不是不喜歡海鮮，是對蝦子過敏", "他對蝦子過敏"), ("我弟在當兵", "他弟弟在當兵"), ("那個簡報取消了", "他的簡報取消了"),
                ("我報告完了", "他報告完了"), ("不是不想去啦", "他想去"), ("我不吃香菜", "他不吃香菜"),
                ("我朋友要簡報", "他朋友要簡報"), ("如果有錢我要去日本", "他說有錢的話想去日本")):
            self.assertEqual(self._kept(said, text), text)

    def test_other_peoples_things_name_them(self):
        """別人的事：她填了是誰（who），內容忘了寫，就把那個人寫在前面，不會看起來像他的。"""
        self.assertEqual(self._kept("我朋友對花生過敏", "他對花生過敏", who="他朋友"), "他朋友：他對花生過敏")
        self.assertEqual(self._kept("我朋友對蝦子過敏", "他朋友對蝦子過敏", who="他朋友"), "他朋友對蝦子過敏")
        self.assertEqual(self._kept("我弟在當兵", "他弟在當兵", who="他弟弟"), "他弟在當兵")
        self.assertEqual(self._kept("小明要結婚了", "小明要結婚了", who="小明"), "他說小明要結婚了")

    def test_her_own_thing_is_not_put_in_his(self):
        ask, _ = asker(bond("him", "想養柴犬", who="我", quote="哈哈"))
        self.assertEqual(run(self.db, "哈哈", "我想養柴犬欸", ask)["bond"], 0)
        self.assertIn(("sort_quote", "hers", "block", "xl_sort.store"), self.events)

    def test_change_of_mind_replaces_the_old_and_keeps_it(self):
        """「不喝咖啡了」：換掉舊的，舊版本查得到；她沒說要換就兩筆並存，不會因為字很像就不記。"""
        old = xl_bond.add(self.db, OWNER, "him", "他每天喝咖啡", now=NOW - DAY)
        self._kept("我不喝咖啡了", "他不喝咖啡了", fix_of=old)
        self.assertEqual([r["text"] for r in xl_bond.rows(self.db, OWNER, "him")], ["他不喝咖啡了"])
        self.assertEqual(xl_bond.get(self.db, old)["text"], "他每天喝咖啡")
        self.assertIn("他每天喝咖啡", [r["text"] for r in xl_bond.rows(self.db, OWNER, "him", include_invalid=True)])
        xl_bond.add(self.db, OWNER, "him", "他吃辣", now=NOW - DAY)
        self._kept("我不吃辣了", "他不吃辣")
        self.assertEqual({"他吃辣", "他不吃辣"} - {r["text"] for r in xl_bond.rows(self.db, OWNER, "him")}, set())

    def test_correction_with_bu_shi_is_recorded(self):  # 改口「不是A，是B」
        old = xl_bond.add(self.db, OWNER, "him", "他在高雄上班", now=NOW - DAY)
        self._kept("我不是在高雄上班啦，是嘉義", "他在嘉義上班", fix_of=old)

    def test_us_zone_not_memchecked(self):
        ask, _ = asker(bond("us", "週六一起看電影", mutual=True, kind="約定"))
        out = run(self.db, "好啊那週六一起看", "那說好囉！", ask)
        self.assertEqual(out["bond"], 1)


class UsZone(Base):
    def test_mutual_promise_lands_in_us(self):  # 寫入那半
        ask, _ = asker(bond("us", "我答應幫他把履歷看完、週五前給意見", mutual=True, kind="答應"))
        run(self.db, "那你週五前幫我看履歷好不好", "好啊，我週五前一定看完給你意見", ask, refs=["req:r3"])
        row = xl_bond.rows(self.db, OWNER, "us")[0]
        self.assertTrue(row["mutual"])
        self.assertEqual(row["kind"], "約定")
        scene = xl_bond.scene_block(self.db, OWNER, now=NOW + 3 * DAY)
        self.assertIn("【我們】", scene)
        self.assertIn("兩人確認過", scene)
        self.assertIn("3 天沒動靜", scene)

    def test_one_sided_is_not_ours(self):  # 只有一方說的不是「我們說好的」，記在他那邊
        ask, _ = asker(bond("us", "他說下次要帶我去看海", her_quote=""))
        run(self.db, "下次帶你去看海", "真的嗎", ask)
        self.assertEqual(xl_bond.rows(self.db, OWNER, "us"), [])
        self.assertIn(("bond_quote", "not_her_words", "block", "xl_mind.extract"), self.events)
        ask, _ = asker(bond("him", "他說下次要帶我去看海"))
        run(self.db, "下次帶你去看海", "真的嗎", ask)
        self.assertEqual(xl_bond.rows(self.db, OWNER, "him")[0]["text"], "他說下次要帶我去看海")

    def test_bad_items_ignored(self):
        ask, _ = asker({"bond": [{"zone": "them", "text": "x"}, {"zone": "him", "text": ""}, "壞掉", None]})
        out = run(self.db, "嗨", "嗨", ask)
        self.assertEqual(out["bond"], 0)

    def test_all_she_wrote_is_kept(self):  # 一輪講了八件就記八件，由她決定，不砍到四筆
        things = ["他養橘貓", "他住嘉義", "他喜歡爬山", "他不吃香菜", "他在學吉他", "他週末釣魚", "他怕打雷", "他愛喝拿鐵"]
        many = {"bond": [{"zone": "him", "text": t} for t in things]}
        ask, _ = asker(many)
        out = run(self.db, "我養橘貓、住嘉義、喜歡爬山、不吃香菜、在學吉他、週末釣魚、怕打雷、愛喝拿鐵", "哇", ask)
        self.assertEqual(out["bond"], 8)


class QuoteFromHim(Base):
    """每筆「他的事」要附他這句的原話；只有她說過、他沒聽到也沒說的字，不記成他說的。
    他是答應還是否認、數字和條件是誰加的，由寫的她判斷（真模型考在 evals/mem_write_eval.py）。"""

    def _try(self, prompt, text, reply="嗯嗯", before="", zone="him", **kw):
        ask, calls = asker(bond(zone, text, **kw))
        out = run(self.db, prompt, reply, ask, before=before)
        self.sent = calls[0] if calls else ""
        return out["bond"]

    def _blocked(self, kind):
        self.assertIn(("bond_quote", kind, "block", "xl_mind.extract"), self.events)
        for event in self.events:
            self.assertTrue(set("".join(event)) <= set("abcdefghijklmnopqrstuvwxyz_."), event)  # 只有規則名和類型

    def test_no_quote_is_not_written(self):
        self.assertEqual(self._try("早安", "他習慣早起", quote=""), 0)
        self._blocked("no_quote")

    def test_quote_that_he_never_said(self):
        self.assertEqual(self._try("早安", "他昨天熬夜趕報告", reply="你昨天是不是又熬夜趕報告", quote="昨天熬夜趕報告"), 0)
        self._blocked("not_his_words")

    def test_her_guess_with_his_greeting_as_quote(self):  # 他只打招呼的那種，作息是她在回話裡猜的
        self.assertEqual(self._try("早安", "他昨天熬夜趕報告", reply="你昨天是不是又熬夜趕報告", quote="早安"), 0)
        self._blocked("her_words")

    def test_asked_must_be_in_her_line(self):
        self.assertEqual(self._try("對啊", "他養了一隻狗", before="你今天要值班嗎", asked="你養了一隻狗"), 0)
        self._blocked("not_her_words")

    # ---- 很像、但要照記 ----
    def test_short_yes_to_what_she_asked(self):  # 反例 1：「對啊」同意她講的事實
        self.assertEqual(self._try("對啊", "他今天要值班", before="欸你今天要值班對吧？", asked="你今天要值班對吧"), 1)
        self.assertIn("欸你今天要值班對吧", self.sent)
        self.assertEqual(self.events, [])

    def test_short_no_recorded_as_no(self):  # 反例 2：「沒有啦」→ 記成沒有
        self.assertEqual(self._try("沒有啦", "他今天沒有要值班", before="你今天要值班嗎", asked="你今天要值班嗎"), 1)

    def test_he_changed_his_mind(self):  # 反例 3：改口
        old = xl_bond.add(self.db, OWNER, "him", "他在高雄上班", now=NOW - DAY)
        self.assertEqual(self._try("我不是在高雄上班啦，是嘉義", "他在嘉義上班", fix_of=old, quote="是嘉義"), 1)
        self.assertEqual(self.events, [])

    def test_he_told_about_a_friend(self):  # 反例 4：轉述朋友
        self.assertEqual(self._try("我朋友下個月要結婚", "朋友下個月要結婚", subject="other"), 1)
        self.assertEqual(xl_bond.rows(self.db, OWNER, "him")[0]["text"], "他朋友下個月要結婚")

    def test_she_repeats_what_he_said(self):  # 反例 5：她回話時複述他的話，不是她說的
        self.assertEqual(self._try("我下週三要交季報", "他下週三要交季報", reply="下週三要交季報喔，加油"), 1)

    def test_answer_to_her_question(self):  # 反例 6：她問、他只答一半
        self.assertEqual(self._try("三點多吧", "他昨天三點多才睡", before="你昨天幾點睡", quote="三點多吧"), 1)

    def test_same_number_in_other_writing(self):  # 反例 7：他說十二點，她寫 12 點
        self.assertEqual(self._try("我十二點要開會", "他 12 點要開會", reply="12 點喔好"), 1)

    def test_you_know_i(self):  # 反例 8：「你知道」開頭，講的是他自己
        self.assertEqual(self._try("你知道我升職了嗎", "他升職了"), 1)

    def test_two_pieces_and_punctuation(self):  # 反例 9：原話挑兩段、標點不同
        self.assertEqual(self._try("我家橘貓，今天又吐了！好煩", "他家橘貓今天又吐了", quote="我家橘貓…今天又吐了"), 1)

    def test_long_message_is_checked_whole(self):  # 反例 10：原話在 400 字之後
        self.assertEqual(self._try("哈" * 500 + "我養了一隻貓", "他養了一隻貓", quote="我養了一隻貓"), 1)

    def test_asked_is_ignored_when_he_said_it_himself(self):  # 反例 11：他自己講清楚了，asked 亂填也照記
        self.assertEqual(self._try("我不打算再游了在岸邊", "他不打算再游，正在岸邊", before="你那邊游完了沒",
                                   asked="你那邊游完了沒"), 1)
        self.assertEqual(self._try("我養了一隻橘貓", "他養了一隻橘貓", before="你吃飯了嗎", asked="她上一句"), 1)
        self.assertEqual(self.events, [])

    def test_simplified_or_variant_characters(self):  # 反例 12：同一個字的簡體、異體
        self.assertEqual(self._try("對啊而且我剛滿三十", "他剛滿三十", quote="对啊而且我刚满三十"), 1)
        self.assertEqual(self._try("別一直借用我的熒光貼紙", "他不要小星借用他的螢光貼紙", reply="好，螢光貼紙不借了",
                                   stance="negated"), 1)

    def test_her_wording_is_not_rewritten(self):
        """程式不拿掉小句、不換主詞：她寫什麼就存什麼。"""
        for said, text, reply in (
                ("這是我們大樓的盆栽票選榜", "他拿到大樓的盆栽票選榜，自己排第三", "哇你排第三耶"),
                ("你的kitchen廚房計畫已經排好前三格了", f"{her_name.HER}的 kitchen 廚房計畫已經排好前三格", "對啊"),
                ("你的鬧鐘音量開關我沒有動過", "他沒有動過小星的鬧鐘音量開關", "好"),
                ("你這陣子講話慢好多", "他覺得小星這陣子講話慢好多", "真的嗎"),
                ("我分不清我是餓了還是只想吃甜的", "他不確定自己是餓了，還是只想吃甜的", "嗯嗯")):
            self.assertEqual(self._try(said, text, reply=reply), 1)
            kept = xl_bond.rows(self.db, OWNER, "him")[0]["text"]
            self.assertEqual(kept, text if "他" in text else "他說" + text)
        self.assertEqual(self.events, [])

    def test_same_number_written_differently(self):  # 他打 10、12/3，整理的人寫十點、12/03
        self.assertEqual(self._try("我是9.的課14.剪頭髮", "他九點上課、下午兩點剪頭髮", reply="九點上課、下午兩點剪頭髮，你起得來嗎"), 1)
        self.assertEqual(self._try("8/6以後的食譜都傳", "他要小星傳 08/06 以後的食譜", reply="08/06 以後的我傳完了"), 1)

    def test_no_in_another_clause(self):  # 「不曉得耶」否定的不是後面那件事
        self.assertEqual(self._try("不曉得耶，我的包裹週三才會到", "他的包裹週三才會到", quote="我的包裹週三才會到"), 1)

    def test_he_agrees_to_her_offer(self):  # 反例：她先提、他說好，她提的那段算講好的
        self.assertEqual(self._try("好啊沒問題", "週六晚上一起看電影", before="週六晚上一起看電影好不好", zone="us", mutual=True,
                                   quote="好啊沒問題", her_quote="週六晚上一起看電影"), 1)

    def test_several_no_in_one_sentence(self):  # 一句好幾個「不」
        said = "不曉得是這本太厚還是你唸得像廣播，沒什麼想繼續聽的感覺"
        self.assertEqual(self._try(said, "他覺得小星唸得像廣播，沒什麼想繼續聽的感覺"), 1)

    def test_what_he_does_now_before_an_if(self):  # 「如果」在後面，前面那句是真的
        said = "我在廚房揉麵，空檔回你的，如果每次都要重新發麵會有兩個麻煩"
        self.assertEqual(self._try(said, "他在廚房揉麵", quote="我在廚房揉麵"), 1)

    def test_picture_he_sent(self):  # 他傳的圖她看得到：圖裡的東西不是他打的字，照記
        self.assertEqual(self._try("離譜分數 [附件：a.jpg]", "他傳了保齡球分數截圖，打了 2 百分多",
                                   reply="這張保齡球分數截圖你打了 2 百分多", quote="離譜分數"), 1)

    def test_yes_in_her_own_reading(self):
        """她問、他用自己的話回，都由她判斷是什麼意思；她附了自己問的那句就算查得到。"""
        ticket = "你演唱會要去嗎"
        self.assertEqual(self._try("我哪有可能不去，票都買了", "他會去演唱會", before=ticket, asked=ticket), 1)
        star = "那我猜你是巨蟹座"
        self.assertEqual(self._try("嗯嗯", "他是巨蟹座", before=star, asked=star), 1)
        herb = "你是不是很討厭香菜"
        self.assertEqual(self._try("我覺得還好", "他對香菜覺得還好", before=herb, asked=herb), 1)
        self.assertEqual(self.events, [])

    # ---- 主詞 ----
    def test_missing_subject_is_filled(self):
        for text, who, want in (("喜歡喝拿鐵", "他", "他喜歡喝拿鐵"), ("我喜歡喝拿鐵", "他", "他喜歡喝拿鐵"), ("他喜歡喝拿鐵", "", "他喜歡喝拿鐵"),
                                ("其他人都不喝拿鐵", "其他人", "他說其他人都不喝拿鐵"), ("小明要結婚", "小明", "他說小明要結婚"),
                                ("朋友下個月要結婚", "他朋友", "他朋友下個月要結婚"), ("她在醫院上班", "他媽媽", "他媽媽：她在醫院上班"),
                                ("他和小星都喜歡貓", "我們", "他和小星都喜歡貓")):
            self.assertEqual(xl_mind._with_him(text, who), want)  # noqa: SLF001

    # ---- 我們的事 ----
    def test_ours_needs_both_sides_words(self):
        """說好的要兩邊的原話都真的在；他是不是真的答應，由她判斷。"""
        self.assertEqual(self._try("嗯嗯", "期待下次一起看展", reply="好期待下次一起看展", zone="us", mutual=True, her_quote=""), 0)
        self._blocked("not_her_words")

    def test_agreed_both_ways(self):
        self.assertEqual(self._try("好啊", "週六一起看電影", before="週六要不要一起看電影", zone="us", mutual=True,
                                   her_quote="週六要不要一起看電影"), 1)

    def test_her_words_must_match_too(self):
        self.assertEqual(self._try("好啊", "週六一起看電影", before="你吃飯了嗎", zone="us", mutual=True,
                                   her_quote="週六要不要一起看電影"), 0)
        self._blocked("not_her_words")

    # ---- 原話留在本機，不外流 ----
    def test_quote_kept_on_the_row_only(self):
        self._try("我家橘貓今天又吐了好煩喔", "他家橘貓今天又吐了", quote="橘貓今天又吐了好煩喔")
        self.assertEqual(self.db.execute("SELECT quote FROM xl_bond").fetchone()[0], "橘貓今天又吐了好煩喔")
        log = self.db.execute("SELECT * FROM self_change_log").fetchall()
        self.assertNotIn("好煩喔", str(log))

    def test_old_table_gets_the_column(self):
        self.db.execute("CREATE TABLE xl_bond (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, zone TEXT NOT NULL,"
                        " text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', mutual INTEGER NOT NULL DEFAULT 0, source_refs"
                        " TEXT NOT NULL DEFAULT '[]', at REAL NOT NULL, invalid_at REAL, superseded_by INTEGER,"
                        " src TEXT NOT NULL DEFAULT '')")
        self.assertEqual(self._try("我養了一隻貓", "他養了一隻貓"), 1)

    def test_what_she_writes_herself_is_untouched(self):
        self.assertTrue(xl_bond.add(self.db, OWNER, "him", "我覺得他最近很累"))
        self.assertTrue(xl_bond.add(self.db, OWNER, "us", "期待下次一起看展"))


class TellHer(Base):
    """原話查不到就不寫成他說的，但下一次整理時告訴她一次，不默默丟掉。"""
    CLAIM = "上次整理時我寫了、但沒存進去的"

    def _turn(self, prompt, reply, data, n=0):
        ask, calls = asker(data)
        out = run(self.db, prompt, reply, ask, now=NOW + n)
        return out["bond"], calls[0]

    def _him(self):
        return [r["text"] for r in xl_bond.rows(self.db, OWNER, "him")]

    def test_told_once_and_the_right_words_put_it_in(self):
        said = "我下禮拜開始要去健身房，每週三次"
        self.assertEqual(self._turn(said, "哇好勤勞", bond("him", "他下週開始每週上健身房三次", quote="我要開始健身了"))[0], 0)
        self.assertEqual(self._him(), [])
        n, sent = self._turn("今天好冷", "多穿點", bond("him", "他下週開始每週上健身房三次", quote="下禮拜開始要去健身房，每週三次"), 1)
        self.assertIn(self.CLAIM, sent)
        self.assertIn("找不到他說過這句：「我要開始健身了」", sent)
        self.assertIn(said, sent)  # 他那時真的說的，她照這個補
        self.assertEqual((n, self._him()), (1, ["他下週開始每週上健身房三次"]))
        self.assertNotIn(self.CLAIM, self._turn("早安", "早", {}, 2)[1])

    def test_same_note_wrong_again_is_not_repeated(self):
        for n in range(3):
            got, sent = self._turn("早安", "你昨天又熬夜趕報告", bond("him", "他昨天熬夜趕報告", quote="昨天熬夜趕報告"), n)
            self.assertEqual(got, 0)
            self.assertEqual(self.CLAIM in sent, n == 1, n)
        self.assertEqual(self._him(), [])

    def test_her_words_still_do_not_become_his(self):
        """寵物那題：提醒過以後，她附「哈哈」和自己那句再寫一次，一樣不會變成他的。"""
        self._turn("哈哈", "我想養柴犬欸", bond("him", "他想養柴犬", quote="哈哈"))
        got, sent = self._turn("你在幹嘛", "滑手機", bond("him", "他想養柴犬", quote="哈哈", asked="我想養柴犬欸"), 1)
        self.assertIn("他那時還沒聽到", sent)
        self.assertEqual((got, self._him()), (0, []))

    def test_a_failed_sort_does_not_use_up_the_reminder(self):
        self._turn("早安", "早", bond("him", "他習慣早起", quote="我都很早起"))
        with self.assertRaises(xl_mind.ExtractFailed):
            run(self.db, "嗨", "嗨", mock.AsyncMock(return_value="壞掉"), now=NOW + 1)
        self.assertIn(self.CLAIM, self._turn("嗨", "嗨", {}, 2)[1])

    def test_three_at_a_time_and_the_words_are_not_kept_after(self):
        many = {"bond": [{"zone": "him", "text": f"他的第{i}件事", "quote": f"沒說過{i}"} for i in range(5)]}
        self._turn("早安", "早", many)
        self.assertEqual(self._turn("嗨", "嗨", {}, 1)[1].count("找不到他說過這句"), 3)
        self.assertEqual(self._turn("嗨", "嗨", {}, 2)[1].count("找不到他說過這句"), 2)
        self.assertEqual(self.db.execute("SELECT DISTINCT said, mine, before FROM xl_unsaved").fetchall(), [("", "", "")])

    def test_nothing_missing_nothing_said(self):  # 反例：存得進去、本來就有、只管當下的，都不用提
        self._turn("我養了一隻貓", "好可愛", bond("him", "他養了一隻貓"))
        self._turn("我養了一隻貓啦", "知道啦", bond("him", "他養了一隻貓"), 1)
        ask, _ = asker()
        run(self.db, "嗨", "嗨", mock.AsyncMock(return_value=json.dumps({"rows": [sort_rows.row("他離開", "他出門", "我出門了")]})), now=NOW + 2)
        self.assertNotIn(self.CLAIM, self._turn("嗨", "嗨", {}, 3)[1])

    def test_standby_turn_leaves_nothing(self):
        STANDBY.add(OWNER)
        ask, _ = asker(bond("him", "他要簡報", quote="沒說過"))
        run(self.db, "早安", "早", ask)
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='xl_unsaved'").fetchone())


class AppInnerStepPassesRefs(unittest.TestCase):
    def test_inner_step_passes_her_line_before(self):
        import app
        import xl_after
        ids = xl_after.message_ids("r9")
        turns = [{"id": "a", "role": "assistant", "content": "你今天要值班嗎"},
                 {"id": ids["user"], "role": "user", "content": "對啊"},
                 {"id": ids["answer"], "role": "assistant", "content": "辛苦了"}]
        context = mock.Mock(recent_turns=lambda *_a: turns)
        self.assertEqual(app.lines_before(context, "c", "r9"), {"before": "你今天要值班嗎", "earlier": ""})
        turns[:0] = [{"id": "x", "role": "user", "content": "〔桌寵〕報告快寫完了"}]
        self.assertEqual(app.lines_before(context, "c", "r9")["earlier"], "他：報告快寫完了")
        nothing = {"before": "", "earlier": ""}
        self.assertEqual(app.lines_before(mock.Mock(recent_turns=lambda *_a: turns[2:]), "c", "r9"), nothing)
        self.assertEqual(app.lines_before(None, "c", "r9"), nothing)
        src = (BRIDGE / "app.py").read_text(encoding="utf-8")
        self.assertIn("**lines_before(", src[src.index("    async def mind(row):"):src.index("    def shared(row):")])

    def test_inner_step_passes_turn_ref(self):
        src = (BRIDGE / "app.py").read_text(encoding="utf-8")
        start = src.index("    async def mind(row):")
        body = src[start:src.index("    def shared(row):")]
        self.assertIn("refs=[f\"req:{row['rid']}\"]", body)


# ---------- 接線 ----------
class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class HostWiring(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = xl_sqlite.connect(str(Path(self.tmp.name) / "line.sqlite3"))
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        xl_life.set_option(self.db, OWNER, "life_on", "off")
        p = mock.patch.object(line_deliver, "STANDBY_ON", lambda s: s in STANDBY)
        p.start()
        self.addCleanup(p.stop)
        STANDBY.clear()

    def host(self, reply="嗯嗯"):
        seen = []
        brain = xl_host.EchoBrain(fn=lambda turn: seen.append(turn["prompt"]) or reply)
        host = xl_host.Host(brain, db=self.db, owner_ids=[OWNER], clock=Clock(NOW + 10))
        host.life_owner = OWNER
        host.archive = Path(self.tmp.name) / "line_archive.sqlite3"
        host.busy_delay = 0.01
        self.addCleanup(host.stop)
        return host, seen

    def say(self, host, text, mid="m1"):
        host.receive({"channel": "discord", "chat": "r1", "sender": OWNER, "message_id": mid, "text": text})
        self.assertTrue(host.process_one())
        return "".join(b["text"] for b in host.take("discord"))

    def test_bond_block_between_self_and_reach(self):
        xl_bond.add(self.db, OWNER, "us", "週六一起看電影", mutual=True, now=NOW)
        xl_bond.add(self.db, OWNER, "him", "他在嘉義上班", now=NOW)
        xl_mind.add(self.db, OWNER, "promise", "work", "幫他整理桌面報表", now=NOW)
        host, seen = self.host()
        with mock.patch.object(xl_host, "_reach_lead", lambda *a, **k: ("【剛說過】我早上傳過早安", NOW)):
            self.say(host, "在幹嘛")
        prompt = seen[0]
        self.assertIn("【我們】", prompt)
        self.assertIn("【他】", prompt)
        self.assertIn("他在嘉義上班", prompt)
        # reach 最後才放到最前面。她的心事開場的核心層已經講過，不再列一次
        self.assertLess(prompt.index("【剛說過】"), prompt.index("【我們】"))
        self.assertEqual(prompt.count("[答應過・想做] 幫他整理桌面報表"), 1)

    def test_no_bond_rows_no_block_and_standby_hides(self):
        host, seen = self.host()
        self.say(host, "在幹嘛")
        self.assertNotIn("【我們】", seen[0])
        xl_bond.add(self.db, OWNER, "him", "他在嘉義上班", now=NOW)
        STANDBY.add(OWNER)
        self.say(host, "還在嗎", mid="m2")
        self.assertNotIn("他在嘉義上班", seen[1])

    def test_turn_evidence_has_bond_and_self(self):
        xl_bond.add(self.db, OWNER, "him", "他在嘉義上班", now=NOW)
        host, _ = self.host()
        self.say(host, "在幹嘛")
        (rid, evidence), = host._turn_evidence.items()  # noqa: SLF001 - 一輪一筆
        self.assertEqual(host.turn_evidence(rid), evidence)
        self.assertTrue(any("他在嘉義上班" in x for x in evidence))

    def test_core_and_recall_evidence_persist_in_session(self):  # 只帶一次的核心，後面幾輪照樣算證據
        host, _ = self.host()
        host._keep_evidence(("r1",), "s1", core="【我記得的他】他在嘉義上班", recall="【想起】上週他說要搬家")  # noqa: SLF001
        host._keep_evidence(("r2",), "s1", parts=("【我們】週六看電影",))  # noqa: SLF001
        ev = host.turn_evidence("r2")
        self.assertIn("【我記得的他】他在嘉義上班", ev)
        self.assertIn("【想起】上週他說要搬家", ev)
        self.assertIn("【我們】週六看電影", ev)
        self.assertEqual(host.turn_evidence("r3"), ())
        for i in range(xl_host.EVIDENCE_TURNS + 5):
            host._keep_evidence((f"x{i}",), "s1")  # noqa: SLF001
        self.assertEqual(host.turn_evidence("r1"), ())  # 有上限，舊的丟掉

    def test_rotation_history_keeps_sent_text(self):
        host, _ = self.host(reply="好的我等一下弄 [LATER 15]")
        sent = self.say(host, "開始囉")
        self.assertEqual(sent, "好的我等一下弄")
        history = list(host.rotation.history[xl_host.MAIN_SESSION])
        self.assertEqual(history[-1], ("assistant", "好的我等一下弄"))
        self.assertNotIn("[LATER 15]", json.dumps(history, ensure_ascii=False))


class DeliveredUnit(unittest.TestCase):
    def rot(self):
        r = xl_rotate.Rotation.__new__(xl_rotate.Rotation)
        import threading
        r._lock = threading.RLock()  # noqa: SLF001
        r.history = collections.defaultdict(lambda: collections.deque(maxlen=40))
        r.work = collections.defaultdict(lambda: collections.deque(maxlen=8))
        return r

    def test_replaces_last_raw_with_sent(self):
        r = self.rot()
        r.history["main"].extend([("user", "a"), ("assistant", "原文A"), ("user", "b"), ("assistant", "原文B")])
        r.work["main"].append(("b", [], "原文B"))
        self.assertTrue(r.delivered("main", "原文B", "送出B"))
        self.assertEqual(list(r.history["main"])[-1], ("assistant", "送出B"))
        self.assertEqual(r.work["main"][-1][2], "送出B")
        self.assertFalse(r.delivered("main", "原文A", "x"))  # 不往上一輪找

    def test_empty_sent_removes(self):
        r = self.rot()
        r.history["main"].extend([("user", "a"), ("assistant", "原文")])
        self.assertTrue(r.delivered("main", "原文", ""))
        self.assertEqual(list(r.history["main"]), [("user", "a")])


class FinishEvidence(unittest.TestCase):
    def flow(self, captured):
        def fake_finish(body, **kw):
            captured.update(kw)
            return {"text": body}
        return xl_turn.TurnFlow(finish=fake_finish)

    def item(self, author="owner"):
        return {"request_id": "r1", "channel": "discord", "chat": "c", "sender": OWNER, "author": author,
                "text": "還記得我在哪上班嗎"}

    def test_owner_turn_gets_recall_core_evidence(self):
        captured = {}
        host = mock.Mock(sender=OWNER)
        host.turn_evidence = lambda rid: ("【我記得的他】他在嘉義上班", "【想起】他上週搬家")
        out = self.flow(captured).finish(host, self.item(), {"ok": True}, "你在嘉義上班啊")
        self.assertEqual(out, "你在嘉義上班啊")
        self.assertIn("【我記得的他】他在嘉義上班", captured["evidence"])
        self.assertIn("【想起】他上週搬家", captured["evidence"])

    def test_guest_turn_and_host_without_evidence(self):
        captured = {}
        host = mock.Mock(sender=OWNER)
        host.turn_evidence = lambda rid: ("x",)
        self.flow(captured).finish(host, self.item("guest"), {"ok": True}, "嗨")
        self.assertNotIn("evidence", captured)
        captured.clear()
        bare = type("Bare", (), {"sender": OWNER})()
        self.flow(captured).finish(bare, self.item(), {"ok": True}, "嗨")
        self.assertNotIn("evidence", captured)


class IdleWakeFacts(Base):
    def test_wake_facts_include_bond(self):
        xl_bond.add(self.db, OWNER, "us", "我答應幫他看履歷", mutual=True, now=NOW - 3 * DAY)
        text = xl_idle.more_facts(self.db, OWNER, now=NOW)
        self.assertIn("【我們說好的、他的事】", text)
        self.assertIn("我答應幫他看履歷", text)
        self.assertIn("3 天沒動靜", text)

    def test_wake_facts_standby_no_bond(self):
        xl_bond.add(self.db, OWNER, "him", "他在嘉義上班", now=NOW)
        STANDBY.add(OWNER)
        self.assertNotIn("他在嘉義上班", xl_idle.more_facts(self.db, OWNER, now=NOW))

    def test_change_lines_do_not_carry_hidden_rows_into_standby(self):
        """改變帳那一格現在直接寫出她記的那句話，所以她標成先不說的那些，這一格也不能露出來。"""
        hidden = ("him", "us", "mind", "selfmem", "cabinet", "links", "interest", "diary", "mood")
        xl_selfchange.init(self.db)
        for i, system in enumerate(hidden):
            self.row(system, f"x#{i}", {"text": f"平常的事{system}", "what": f"平常的事{system}"})
        shown = "".join(xl_idle._change_lines(self.db, 20, owner=OWNER))  # noqa: SLF001
        self.assertIn("平常的事him", shown)
        STANDBY.add(OWNER)
        for text in (xl_idle.more_facts(self.db, OWNER, now=NOW), xl_idle.chat_facts(self.db, OWNER, NOW)):
            self.assertNotIn("平常的事", text)

    def test_what_she_wants_from_him_is_hidden_in_standby(self):
        import xl_want
        with mock.patch.object(xl_want, "wants", return_value=[{"state": "asked", "id": 1}]), \
                mock.patch.object(xl_want, "line", return_value="想跟他借相機"):
            self.assertIn("想跟他借相機", xl_idle.chat_facts(self.db, OWNER, NOW))
            STANDBY.add(OWNER)
            self.assertNotIn("想跟他借相機", xl_idle.chat_facts(self.db, OWNER, NOW))

    def test_standby_still_shows_her_own_changes(self):
        """被藏掉的不佔名額。"""
        xl_selfchange.init(self.db)
        for system, item in (("persona", "persona_self:作息"), ("setting", "style"), ("rotation", "topic")):
            self.row(system, item, {"text": f"我的{system}"})
        for i in range(12):
            self.row("him", f"xl_bond#{i}", {"text": f"平常的事{i}"})
        STANDBY.add(OWNER)
        lines = xl_idle._change_lines(self.db, 3, owner=OWNER)  # noqa: SLF001
        self.assertEqual(len(lines), 3, lines)
        for label in ("人設", "設定", "輪替"):
            self.assertTrue(any(f"改了{label}" in line for line in lines), lines)

    def row(self, system, item, after):
        import json
        with self.db:
            self.db.execute("INSERT INTO self_change_log (at, system, item, diff, after, session, actor) "
                            "VALUES (?,?,?,?,?,'','her')",
                            (NOW - 60, system, item, "改了", json.dumps(after, ensure_ascii=False)))


class SpendCap(Base):
    """拿掉每日次數上限之後，擋花費的是本月上限：到了就不叫模型、那一輪不算整理完。"""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        context = line_context.LineContext(os.path.join(folder.name, "archive.sqlite3"))  # 真的花費帳（和主資料庫分開的那個庫）
        self.addCleanup(context.db.close)
        self.web = types.SimpleNamespace(context=context)
        self.spend = context.db

    def used(self, model):
        """這個月用掉一點（遠低於預設上限、高於 0.01）。"""
        self.web.context.record_usage(model, {"prompt_tokens": 400_000, "completion_tokens": 20_000}, purpose="chat")

    def go(self, model="claude-haiku-5-5"):
        """(叫了幾次模型, 結果或沒整理成的原因)"""
        ask = mock.AsyncMock(return_value={"message": {"content": '{"rows":[]}'}})
        with mock.patch.object(xl_quick, "housekeeping_model", return_value=model), mock.patch.object(xl_quick, "ask_quick", ask):
            try:
                out = asyncio.run(xl_mind.extract_after_turn(self.db, self.web, OWNER, "早安", "早", now=NOW))
            except xl_mind.ExtractFailed as exc:
                out = str(exc)
        return ask.await_count, out

    def test_over_the_month_cap_stops(self):
        self.used("claude-haiku-5-5")
        line_spend._set(self.spend, "spend_cap_claude", "0.01")  # noqa: SLF001
        self.assertEqual(self.go(), (0, "spend_cap"))
        self.assertEqual(line_spend.skips(self.spend), {"mind": 1})

    def test_these_still_run(self):
        """很像但該放行：花了但還沒到、別的帳戶到了、他按過這個月放行、上限設 0（不設）。"""
        self.used("claude-haiku-5-5")
        self.used("deepseek-flash")
        release = f"spend_release:{line_spend.month_key()}:claude"
        for name, settings in (("花了但還沒到", {}), ("別的帳戶到了", {"spend_cap_deepseek": "0.0001"}),
                               ("按過放行", {"spend_cap_claude": "0.01", release: "1"}),
                               ("不設上限", {"spend_cap_claude": "0", release: ""})):
            for key, value in settings.items():
                line_spend._set(self.spend, key, value)  # noqa: SLF001
            calls, out = self.go()
            self.assertEqual((calls, out["ran"]), (1, True), name)


if __name__ == "__main__":
    unittest.main()

"""醒來事實（5 項）和聊天開頭（3 項）帶他區／擔心／興趣；
邀約帳記「他當時在做什麼」接 xl_bond 他區；他說的日子只放事實（她自己決定問不問）；7–30 天前的事進醒來事實。

多天劇本用固定時鐘＋直接寫 xl_bond 的假資料；不叫模型。

"""
import datetime
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_dsh_service  # noqa: E402,F401  # deepseek_harness 替身
import guard_events  # noqa: E402
import line_cooldown  # noqa: E402
import line_topics  # noqa: E402
import xl_bond  # noqa: E402
import xl_idle  # noqa: E402
import xl_mind  # noqa: E402
import xl_sort  # noqa: E402
import line_idle  # noqa: E402
from test_integ_i1a_idle import OWNER, FakeHost, Sched, memdb, quiet_world, run  # noqa: E402

D = datetime.datetime
RULE_WORDS = ("記得問", "要問", "應該問", "提醒他", "要關心", "你應該", "必須", "查勤", "欠我", "還沒做到")


def ts(*args):
    return D(*args).timestamp()


class Base(unittest.TestCase):
    def setUp(self):
        self.db = memdb()
        xl_bond.init(self.db)
        self.patches = quiet_world()
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])
        self.guard = []
        real = guard_events.note

        def spy(rule, kind, action="log", where="", count=1, now=None):
            self.guard.append((rule, kind, action, where))
            return {"rule": rule}
        p = mock.patch.object(guard_events, "note", spy)
        p.start()
        self.addCleanup(p.stop)
        self._real_note = real

    def him(self, text, at, **kw):
        return xl_bond.add(self.db, OWNER, "him", text, now=at, check_standby=False, **kw)

    def us(self, text, at, **kw):
        return xl_bond.add(self.db, OWNER, "us", text, now=at, check_standby=False, **kw)

    def care(self, day, limit=xl_idle.CARE_WAKE):
        return xl_idle.care_lines(self.db, OWNER, day, limit)

    def section(self, facts, title):
        lines, inside = [], False
        for line in facts.splitlines():
            if line.startswith("【"):
                inside = line.startswith(f"【{title}】")
                continue
            if inside and line.startswith("- "):
                lines.append(line[2:])
        return lines

    def no_rules(self, lines):
        for line in lines:
            for word in RULE_WORDS:
                self.assertNotIn(word, line, line)


class HisDay(Base):
    """哪一天由她填（xl_bond.day／yearly），程式不從句子裡猜；沒填就照原文放著，不排最前。"""

    def near(self, row_id, now):
        item = next(x for x in xl_idle.care_items(self.db, OWNER, now, 50) if x["ref"] == f"bond:{row_id}")
        return item["day"], item["rank"]

    def test_the_day_she_filled_is_used_whatever_the_words(self):
        now = ts(2026, 12, 24, 9)
        for text in ("他要回診", "他的展覽票到一月底（12/23 他說的，要我記住）", "修手錶那件事改了", "12/20 說的那個簡報"):
            with self.subTest(text):
                got = self.near(self.him(text, ts(2026, 12, 23, 4), day="2026-12-25"), now)
                self.assertEqual(got, (datetime.date(2026, 12, 25), 0))

    def test_no_day_filled_means_no_day(self):
        """以前會從這些句子猜出日子：說話那天、店名、口頭禪都被當成行程。"""
        now = ts(2026, 12, 24, 9)
        for text in ("圖書館催還書（他和同事一起借的，12/23 他自己說的）", "他常去 7 號倉庫那家書店", "他說明天再說的個性改不掉",
                     "他最討厭星期四的例會", "他想換窗簾（12月23日他跟我說的）"):
            with self.subTest(text):
                day, rank = self.near(self.him(text, ts(2026, 12, 23, 4)), now)
                self.assertIsNone(day)
                self.assertNotEqual(rank, 0)

    def test_yearly_uses_the_nearest_one(self):
        row = xl_bond.get(self.db, self.him("他的生日", ts(2026, 3, 1), day="1998-01-02", yearly=True))
        self.assertEqual(xl_bond.his_day(row, datetime.date(2026, 12, 30)), datetime.date(2027, 1, 2))
        self.assertEqual(xl_bond.his_day(row, datetime.date(2027, 1, 5)), datetime.date(2027, 1, 2))
        leap = {"day": "2024-02-29", "yearly": 1}
        self.assertEqual(xl_bond.his_day(leap, datetime.date(2027, 3, 1)), datetime.date(2027, 2, 28))

    def test_rescheduled_without_a_new_day_does_not_keep_the_old_one(self):
        old = self.him("他 12/28 要簡報", ts(2026, 12, 23), day="2026-12-28")
        moved = xl_bond.fix(self.db, OWNER, old, "他的簡報延期了，還沒說哪天", now=ts(2026, 12, 24), check_standby=False)
        self.assertIsNone(xl_bond.get(self.db, moved)["day"])
        self.assertEqual(xl_bond.get(self.db, old)["day"], "2026-12-28")  # 舊的那一筆留著
        birthday = self.him("他生日 3/15", ts(2026, 12, 1), day="2026-03-15", yearly=True)
        kept = xl_bond.get(self.db, xl_bond.fix(self.db, OWNER, birthday, "他生日 3/15，想要新鍵盤", now=ts(2026, 12, 24), check_standby=False))
        self.assertEqual((kept["day"], kept["yearly"]), ("2026-03-15", 1))

    def test_table_from_before_still_works(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE xl_bond (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, zone TEXT NOT NULL, "
                   "text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', mutual INTEGER NOT NULL DEFAULT 0, "
                   "source_refs TEXT NOT NULL DEFAULT '[]', at REAL NOT NULL, invalid_at REAL, superseded_by INTEGER, "
                   "src TEXT NOT NULL DEFAULT '', reason TEXT, quote TEXT)")
        db.execute("INSERT INTO xl_bond (owner, zone, text, at) VALUES (?, 'him', '他生日 3/15', 1)", (OWNER,))
        self.assertEqual([(r["text"], r["day"]) for r in xl_bond.rows(db, OWNER)], [("他生日 3/15", None)])  # 只讀也看得到
        xl_bond.init(db)
        self.assertEqual([(r["text"], r["day"], r["yearly"]) for r in xl_bond.rows(db, OWNER)], [("他生日 3/15", None, 0)])


class SheFillsTheDay(Base):
    """聊完整理那張表：日子、每年 → xl_bond；字一樣但這次才講到日子，就補上去。"""

    def sort(self, prompt, *rows, now):
        turn = xl_sort.Turn(self.db, OWNER, prompt, "嗯嗯", now=now)
        base = {"k": "他的事-長期", "me": "", "who": "他", "id": "", "day": "", "how": ""}
        xl_sort.store(turn, [{**base, **row} for row in rows])
        return xl_bond.rows(self.db, OWNER, "him")

    def test_birthday(self):
        now = ts(2026, 12, 24, 9)
        self.sort("我生日是三月十五啦", {"t": "他生日是三月十五", "q": "我生日是三月十五啦"}, now=now)
        got = self.sort("我生日三月十五", {"t": "他生日是三月十五", "q": "我生日三月十五", "day": "03/15", "how": "每年"}, now=now + 60)
        self.assertEqual([(r["text"], r["day"][5:], r["yearly"]) for r in got], [("他生日是三月十五", "03-15", 1)])

    def test_plain_day_and_unreadable_day(self):
        now = ts(2026, 12, 24, 9)
        got = self.sort("下週二回診", {"k": "他的事-暫時", "t": "他要回診", "q": "下週二回診", "day": "12/29 10:00"}, now=now)
        self.assertEqual((got[0]["day"], got[0]["yearly"]), ("2026-12-29", 0))
        got = self.sort("改天去剪頭髮", {"k": "他的事-暫時", "t": "他要去剪頭髮", "q": "改天去剪頭髮", "day": "改天"}, now=now + 60)
        self.assertIsNone(got[0]["day"])  # 看不懂就不猜，內容照存


class ScenarioS3Exam(Base):
    """12/08 他說 10 號展覽 → 每天醒來的事實裡日子怎麼標；11 號看得到「昨天」，問不問她決定。"""

    def setUp(self):
        super().setUp()
        self.id = self.him("10 號要辦攝影展，最近都在修照片", ts(2026, 12, 8, 21, 0), day="2026-12-10")
        # 雜訊：其他他區、比較舊的
        self.him("他喜歡吃拉麵", ts(2026, 12, 9, 12, 0))
        self.him("他在研究新的鍵盤", ts(2026, 12, 9, 13, 0))

    def exam(self, day):
        facts = xl_idle.more_facts(self.db, OWNER, ts(*day))
        lines = self.section(facts, "我在意的事")
        return facts, lines, [x for x in lines if "攝影展" in x]

    def test_each_day(self):
        expect = {(2026, 12, 8, 22, 0): "12/10＝後天", (2026, 12, 9, 15, 0): "12/10＝明天",
                  (2026, 12, 10, 15, 0): "12/10＝今天", (2026, 12, 11, 10, 0): "12/10＝昨天",
                  (2026, 12, 13, 10, 0): "12/10＝3 天前"}
        for day, mark in expect.items():
            facts, lines, hit = self.exam(day)
            self.assertEqual(len(hit), 1, (day, facts))
            self.assertIn(mark, hit[0])
            self.assertEqual(lines[0], hit[0], "日子近的排最前面")
            self.no_rules(lines)
        facts, lines, hit = self.exam((2026, 12, 11, 10, 0))
        self.assertIn("12/08 記的，3 天前", hit[0])

    def test_wake_has_it_the_day_before_the_day_and_the_day_after(self):
        """醒來的事實只帶前一天、當天、隔天（到期的）；其他日子在 my_log 的 life。"""
        for day, mark in {9: "明天", 10: "今天", 11: "昨天", 13: ""}.items():
            facts = xl_idle.wake_facts(self.db, OWNER, ts(2026, 12, day, 10, 0))
            hit = [x for x in self.section(facts, "他在等的和到期的") if "攝影展" in x]
            self.assertEqual([mark in x for x in hit], [True] if mark else [], facts)
        self.assertIn("現在 2026/12/13（日）早上 10 點（10:00）", facts)  # 今天日期在事實最上面

    def test_fake_brain_wake_on_the_11th_gets_the_fact(self):
        """走 line_idle.run_once（假大腦）：11 號醒來，她收到的事實裡有「12/10＝昨天」，沒有叫她問的字句。"""
        day = D(2026, 12, 11, 10, 0)
        host = FakeHost()
        xl_idle.state_set(self.db, "next_at", day.timestamp() - 1)
        with mock.patch.object(xl_idle, "spend_check", lambda *a, **k: (True, "")):
            got = run(line_idle.run_once(Sched(self.db, host=host), day))
        self.assertTrue(got.startswith("woke"), got)
        body = host.calls[0] if isinstance(host.calls[0], str) else str(host.calls[0])
        self.assertIn("攝影展", body)
        self.assertIn("12/10＝昨天", body)
        self.no_rules([body])

    def test_after_near_window_still_listed_as_recent_not_first(self):
        _, lines, hit = self.exam((2026, 12, 14, 10, 0))  # 日子過了 4 天：不再排第一，但 7 天內記的照帶
        self.assertEqual(len(hit), 1)
        self.assertIn("12/10＝4 天前", hit[0])

    def test_chat_start_has_it_within_budget(self):
        text = xl_idle.chat_facts(self.db, OWNER, ts(2026, 12, 11, 10, 0))
        self.assertIn("攝影展", text)
        self.assertIn("12/10＝昨天", text)
        self.assertLessEqual(len(text), xl_idle.CHAT_BUDGET)
        self.assertLessEqual(len(self.section(text, "我在意的事")), xl_idle.CARE_CHAT)

    def test_he_said_done_is_a_fact_not_a_block(self):
        line_topics.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO topic_state VALUES (?, ?, ?, ?, ?, ?)",
                            (line_topics.CHANNEL, OWNER, "攝影展", "done", ts(2026, 12, 10, 18), line_topics.FOREVER))
        _, _, hit = self.exam((2026, 12, 11, 10, 0))
        self.assertEqual(len(hit), 1)
        self.assertIn("已經結束", hit[0])
        self.assertEqual([g for g in self.guard if g[0] == "CARE_HUSHED"], [])


class ScenarioDG2Throwback(Base):
    """7–30 天前的他區每次醒來帶一筆，依日子輪替；超過 30 天的不帶；7 天內的照常帶。"""

    def setUp(self):
        super().setUp()
        self.old = [self.him(f"他說想學{x}", ts(2026, 11, d, 20)) for x, d in (("衝浪", 15), ("吉他", 22), ("日文", 28))]
        self.him("他說小時候住花蓮", ts(2026, 10, 1, 20))  # 超過 30 天

    def test_one_throwback_rotates_by_day(self):
        seen = set()
        for day in range(8, 14):
            lines = self.section(xl_idle.more_facts(self.db, OWNER, ts(2026, 12, day, 15)), "我在意的事")
            back = [x for x in lines if "比較久以前的" in x]
            self.assertEqual(len(back), 1, lines)
            self.assertNotIn("花蓮", "".join(lines))
            seen.add(back[0].split("（")[0])
        self.assertEqual(len(seen), 3, "三筆輪流出現，不固定同一筆")

    def test_same_day_is_stable(self):
        a = self.care(ts(2026, 12, 12, 9))
        b = self.care(ts(2026, 12, 12, 21))
        self.assertEqual(a, b)

    def test_recent_ones_come_before_throwback(self):
        self.him("他這週在趕海報", ts(2026, 12, 11, 22))
        lines = self.care(ts(2026, 12, 12, 15))
        self.assertIn("趕海報", lines[0])
        self.assertIn("比較久以前的", lines[-1])


class ScenarioS13Friends(Base):
    """他和朋友出去 → 記得朋友名字；邀約帳記他當時在做什麼（接他區）；字句只有事實。"""

    def setUp(self):
        super().setUp()
        self.id = self.him("週六要跟阿凱、小美去墾丁玩", ts(2026, 12, 10, 23), day="2026-12-12")

    def test_friend_names_in_wake_and_chat(self):
        sat = ts(2026, 12, 12, 15, 30)
        lines = self.section(xl_idle.wake_facts(self.db, OWNER, sat), "他在等的和到期的")
        self.assertIn("阿凱", lines[0])
        self.assertIn("12/12＝今天", lines[0])
        self.assertIn("阿凱、小美", xl_idle.chat_facts(self.db, OWNER, sat))
        self.no_rules(lines)

    def test_invite_ledger_records_his_doing_from_bond(self):
        sat = ts(2026, 12, 12, 15, 30)
        his, ref = xl_idle.his_now(self.db, OWNER, sat)
        self.assertIn("阿凱", his)
        self.assertEqual(ref, f"bond:{self.id}")
        xl_idle.record_invite(self.db, "her", "discord", at=sat, his=his, ref=ref)
        row = self.db.execute("SELECT his_doing, ref FROM xl_invites").fetchone()
        self.assertIn("阿凱", row[0])
        self.assertEqual(row[1], f"bond:{self.id}")
        line = xl_idle.invite_line(xl_idle.invites(self.db, 1)[0], sat + 60)
        self.assertIn("他那時：我記得他說「週六要跟阿凱", line)

    def test_his_now_combines_seen_fact_and_bond(self):
        with mock.patch.object(xl_idle, "gaming", lambda: True):
            his, _ = xl_idle.his_now(self.db, OWNER, ts(2026, 12, 12, 15))
        self.assertTrue(his.startswith("在玩遊戲；我記得他說"), his)

    def test_his_now_ignores_unrelated_old_rows(self):
        his, ref = xl_idle.his_now(self.db, OWNER, ts(2026, 12, 14, 15))  # 墾丁那天已過、也不是剛記的
        self.assertEqual((his, ref), ("", ""))

    def test_his_invite_attaches_bond(self):
        turn = xl_sort.Turn(self.db, OWNER, "晚上要不要一起看電影", "好啊", now=ts(2026, 12, 12, 9), channel="line")
        xl_sort.store(turn, [{"k": "他約我", "t": "他約我看電影", "q": "晚上要不要一起看電影", "me": "", "who": "他", "id": "", "day": "", "how": ""}])
        row = self.db.execute("SELECT direction, his_doing, ref FROM xl_invites").fetchone()
        self.assertEqual(row[0], "him")
        self.assertIn("阿凱", row[1])
        self.assertEqual(row[2], f"bond:{self.id}")


class ScenarioS16Promise(Base):
    """他答應的事，3 天後「我們」區記得；只寫事實（哪天記的、兩人確認過），沒有討債字眼。"""

    def test_promise_three_days_later(self):
        self.us("他答應這個週末陪我看《沙丘》", ts(2026, 12, 9, 22), kind="約定", mutual=True)
        for i in range(6):  # 很多他區雜訊，約定仍排在前面
            self.him(f"他最近在忙第 {i} 件事", ts(2026, 12, 11, 10 + i))
        lines = self.section(xl_idle.more_facts(self.db, OWNER, ts(2026, 12, 12, 15)), "我在意的事")
        hit = [x for x in lines if "沙丘" in x]
        self.assertEqual(len(hit), 1, lines)
        self.assertIn("我們（兩人確認過）", hit[0])
        self.assertIn("12/09 記的，3 天前", hit[0])
        self.no_rules(lines)

    def test_one_sided_is_marked(self):
        self.us("我覺得他答應過要帶我去看海", ts(2026, 12, 9, 22), kind="約定")
        self.assertIn("我們（我單方面）", self.care(ts(2026, 12, 12, 15))[0])


class ScenarioS1Mention(Base):
    """他提一件事就下線 → 她閒時醒來看得到這件事（去不去查、要不要分享，她決定）。"""

    def test_mention_then_offline(self):
        self.him("他在研究手沖咖啡的悶蒸，說卡在流速", ts(2026, 12, 12, 10, 5))
        xl_mind.add(self.db, OWNER, "worry", "chat", "他最近好像睡很少", now=ts(2026, 12, 11, 2), check_standby=False)
        self.assertIn("手沖", "".join(self.section(  # 上次醒來之後他才說的：醒來就看得到
            xl_idle.wake_facts(self.db, OWNER, ts(2026, 12, 12, 15, 30)), "上次之後的新事")))
        lines = self.section(xl_idle.more_facts(self.db, OWNER, ts(2026, 12, 12, 15, 30)), "我在意的事")
        his, mine = sorted(lines)  # 誰先誰後輪流
        self.assertTrue(mine.startswith("擔心：他最近好像睡很少"), lines)
        self.assertTrue(his.startswith("他在研究手沖"), "「他：他在…」不重複")
        self.assertIn("今天記的", his)

    def test_wake_caps_at_five_chat_at_three(self):
        for i in range(9):
            self.him(f"他說第 {i} 件小事", ts(2026, 12, 11, 9 + i))
        self.assertEqual(len(self.care(ts(2026, 12, 12, 15))), 5)
        text = xl_idle.chat_facts(self.db, OWNER, ts(2026, 12, 12, 15))
        self.assertEqual(len(self.section(text, "我在意的事")), 3)

    def test_a_topic_seen_often_is_not_something_she_cares_about(self):
        """看得多是數字，在不在意由她自己說；篇數在 more_facts 和聊天的短索引裡。"""
        with mock.patch("xl_interest.stages", lambda db, owner: [{"topic": "押花", "stage": "like"}]):
            self.assertEqual(self.care(ts(2026, 12, 12, 15)), [])


class HushFilter(Base):
    """他說過別提的事照樣列給她看，附上「他說過先別提」，提不提由她決定；以前是整條拿掉。"""

    def setUp(self):
        super().setUp()
        self.him("10 號要辦攝影展", ts(2026, 12, 8, 21), day="2026-12-10")
        self.him("週六要跟阿凱去墾丁", ts(2026, 12, 10, 21), day="2026-12-12")
        line_topics.init(self.db)

    def topic(self, name, state, until=None):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO topic_state VALUES (?, ?, ?, ?, ?, ?)",
                            (line_topics.CHANNEL, OWNER, name, state, ts(2026, 12, 9), until or line_topics.FOREVER))

    def test_hushed_topic_is_annotated_not_dropped(self):
        self.topic("攝影展", "hush")
        hit = [x for x in self.care(ts(2026, 12, 11, 10)) if "攝影展" in x]
        self.assertEqual(len(hit), 1)
        self.assertIn("他說過「攝影展」先別提", hit[0])
        self.assertEqual([g for g in self.guard if g[0] == "CARE_HUSHED"], [])

    def test_counter_other_topic_still_listed(self):
        self.topic("攝影展", "hush")
        self.assertTrue(any("墾丁" in x and "別提" not in x for x in self.care(ts(2026, 12, 11, 10))))

    def test_counter_partial_word_not_hushed(self):
        self.topic("展覽", "hush")  # 「攝影展」不含「展覽」整個詞
        self.assertTrue(any("攝影展" in x for x in self.care(ts(2026, 12, 11, 10))))
        self.assertEqual([g for g in self.guard if g[0] == "CARE_HUSHED"], [])

    def test_counter_parked_is_annotated_not_dropped(self):
        self.topic("攝影展", "parked")
        hit = [x for x in self.care(ts(2026, 12, 11, 10)) if "攝影展" in x]
        self.assertEqual(len(hit), 1)
        self.assertIn("先放著", hit[0])

    def test_counter_expired_cooldown_not_hushed(self):
        line_cooldown.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO hush_topics VALUES (?, ?, ?, ?, ?)",
                            (line_cooldown.CHANNEL, OWNER, "墾丁", ts(2026, 12, 1), ts(2026, 12, 5)))
        self.assertTrue(any("墾丁" in x and "別提" not in x for x in self.care(ts(2026, 12, 11, 10))))

    def test_active_cooldown_is_hushed(self):
        line_cooldown.init(self.db)
        with self.db:
            self.db.execute("INSERT INTO hush_topics VALUES (?, ?, ?, ?, ?)",
                            (line_cooldown.CHANNEL, OWNER, "墾丁", ts(2026, 12, 10), ts(2026, 12, 20)))
        self.assertTrue(any("墾丁" in x and "先別提" in x for x in self.care(ts(2026, 12, 11, 10))))


class NoBondTable(unittest.TestCase):
    def test_empty_db_is_fine(self):
        db = sqlite3.connect(":memory:")
        xl_idle.init(db)
        with mock.patch("line_deliver.standby_on", lambda owner: False), \
                mock.patch.object(xl_idle, "gaming", lambda: False):
            self.assertEqual(xl_idle.care_lines(db, OWNER, ts(2026, 12, 12)), [])
            self.assertEqual(xl_idle.his_now(db, OWNER, ts(2026, 12, 12)), ("", ""))


class WakeNoDuplicateWithBond(Base):
    """整合：「我在意的事」已列全文的他區事，【我們說好的、他的事】那格不再重列；沒列到的照列；資料不動。"""

    def test_once_in_wake(self):
        at = ts(2026, 12, 8, 21, 0)
        self.him("10 號要辦攝影展", at, day="2026-12-10")
        self.him("他在研究新的鍵盤", at)
        long_text = "他說" + "很長的一件事" * 20
        self.him(long_text, at)
        facts = xl_idle.more_facts(self.db, OWNER, ts(2026, 12, 9, 10, 0))
        self.assertEqual(facts.count("10 號要辦攝影展"), 1, facts)
        self.assertEqual(facts.count("他在研究新的鍵盤"), 1, facts)
        self.assertIn(long_text, facts)  # 被截短的那筆，全文仍在【他】那格
        self.assertEqual(len(xl_bond.rows(self.db, OWNER, "him")), 3)

    def test_empty_zone_header_dropped(self):
        at = ts(2026, 12, 8, 21, 0)
        self.him("10 號要辦攝影展", at, day="2026-12-10")
        facts = xl_idle.more_facts(self.db, OWNER, ts(2026, 12, 9, 10, 0))
        self.assertNotIn("【他】", facts)
        self.assertIn("10 號要辦攝影展", facts)


if __name__ == "__main__":
    unittest.main()

"""記憶寫入端（否定／主詞檢查、outbox 對帳、直接寫入帶出處、改口詞、
晚到寫入不復活、台／臺、相對時間轉日期）。不連模型，假的 Open WebUI＋暫存 sqlite。"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_slots  # noqa: E402
import xl_unsaved  # noqa: E402

NOW = int(time.mktime((2026, 11, 20, 20, 0, 0, 0, 0, -1)))  # 週五


def context(path):
    ctx = LC.LineContext(path)
    ctx.start_sync = lambda webui: None
    return ctx


class Web:
    def __init__(self, ctx, reply=None):
        self.context, self.reply, self.items, self.next, self.posts = ctx, reply, {}, 1, 0
        self.lose_reply = 0  # 接下來幾次寫入：遠端寫成了，但回應掉了

    async def call(self, method, path, json=None, **_):
        if path == "/api/chat/completions":
            import json as js
            return {"choices": [{"message": {"content": js.dumps(self.reply, ensure_ascii=False)}}]}
        if path == "/api/v1/memories/add":
            self.posts += 1
            ident = f"m{self.next}"
            self.next += 1
            self.items[ident] = {"id": ident, **json, "created_at": int(time.time()), "updated_at": int(time.time())}
            if self.lose_reply:
                self.lose_reply -= 1
                raise httpx.ReadTimeout("lost")
            return dict(self.items[ident])
        if path.endswith("/update"):
            self.posts += 1
            ident = path.split("/")[-2]
            self.items[ident] = {**self.items.get(ident, {"id": ident}), **json}
            if self.lose_reply:
                self.lose_reply -= 1
                raise httpx.ReadTimeout("lost")
            return dict(self.items[ident])
        raise AssertionError(path)


def batch(*lines):
    return [{"id": f"u{i}", "role": "user", "content": text, "timestamp": NOW + i} for i, text in enumerate(lines)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "archive.sqlite3")
        self.ctx = context(self.path)
        self.addCleanup(lambda: self.ctx.db.close())

    def run_review(self, lines, memories, existing=()):
        web = Web(self.ctx, {"memories": memories, "corrections": []})
        for memory in existing:
            web.items[memory["id"]] = dict(memory)
        _, proposed = asyncio.run(line_memory.review(web, "deepseek-flash", batch(*lines), "", list(existing),
                                                     summarise=False))
        asyncio.run(line_memory.save_memories(web, proposed, list(web.items.values())))
        return web


class WriteCheckTests(Base):
    """只檢查證據是不是原話子字串不夠。"""

    def test_what_she_wrote_is_kept_and_nothing_is_vetoed_by_words(self):
        """以前這些句子被「沒、不、我室友」這類字詞擋掉。現在她怎麼寫就怎麼存。"""
        cases = [("我對花生不過敏，是我室友會過敏", "對花生不過敏", "我對花生不過敏", {}),
                 ("我早上沒咖啡活不下去", "早上一定要喝咖啡", "我早上沒咖啡活不下去", {}),
                 ("我不是不喜歡貓，是家裡不能養", "喜歡貓，但家裡不能養", "我不是不喜歡貓，是家裡不能養", {}),
                 ("新工作還不錯", "覺得新工作很好", "新工作還不錯", {}),
                 ("我差點沒趕上高鐵", "驚險趕上高鐵", "我差點沒趕上高鐵", {}),
                 ("我妹跟我說我太晚睡", "妹妹覺得他太晚睡", "我妹跟我說我太晚睡", {}),
                 ("我算了一下 房租一個月一萬二", "房租一個月一萬二", "房租一個月一萬二", {}),
                 ("我把取消鍵弄壞了 滑鼠要送修", "滑鼠要送修", "滑鼠要送修", {}),
                 ("票價有含取消保險 他們說可以退", "票價含取消保險", "票價有含取消保險", {}),
                 ("算了 我還是喜歡黑咖啡", "喜歡黑咖啡", "我還是喜歡黑咖啡", {}),
                 ("如果下個月有空我想去大阪", "有空的話想去大阪", "如果下個月有空我想去大阪", {"stance": "hypothetical"})]
        for said, content, quote, extra in cases:
            with self.subTest(said):
                web = self.run_review([said], [{"type": "user", "content": content, "evidence": quote, **extra}])
                self.assertEqual([m["content"] for m in web.items.values()], [content])
        self.assertEqual(line_facts.held(self.ctx.db), [])

    def test_a_friends_allergy_stays_the_friends(self):
        """她標明是別人的事：照她寫的存（主詞是朋友），不放進「他的偏好」那格。"""
        for said, content in (("我朋友對花生過敏", "他朋友對花生過敏"), ("我室友超愛榴槤", "室友超愛榴槤")):
            web = self.run_review([said], [{"type": "user", "content": content, "evidence": said, "subject": "other"}])
            self.assertEqual([(m["content"], m["type"], m["path"]) for m in web.items.values()],
                             [(content, "context", "line/agreements")])
        self.assertEqual(line_facts.held(self.ctx.db), [])

    def test_negated_preference_and_explicit_third_person_are_kept(self):
        web = self.run_review(["我不吃香菜", "我媽下週三要看牙"], [
            {"type": "user", "content": "不吃香菜", "evidence": "我不吃香菜", "stance": "negated", "subject": "self"},
            {"type": "context", "content": "媽媽下週三要看牙", "evidence": "我媽下週三要看牙",
             "stance": "reported", "subject": "other"}])
        contents = sorted(m["content"] for m in web.items.values())
        self.assertEqual(contents, ["不吃香菜", "媽媽11/25要看牙"])
        self.assertEqual(line_facts.held(self.ctx.db), [])

    def test_hypothetical_never_becomes_a_scheduled_event(self):
        """還沒決定的事：照她寫的存，但不當成排定的行程（不進近期生活、過了也不會問結果）；取消的標成取消。"""
        web = self.run_review(["如果下週三有空就去大阪", "週六京都的行程取消了"], [
            {"type": "context", "content": "下週三有空的話想去大阪", "evidence": "如果下週三有空就去大阪",
             "stance": "hypothetical", "fact_kind": "scheduled", "event_date": "2026-11-25"},
            {"type": "context", "content": "原本 11/21 要去京都的行程取消了", "evidence": "週六京都的行程取消了", "stance": "cancelled",
             "event_date": "2026-11-21"}])
        by = {m["content"][:2]: mid for mid, m in web.items.items()}
        self.assertEqual(len(by), 2)
        osaka = next(mid for mid, m in web.items.items() if "大阪" in m["content"])
        kyoto = next(mid for mid, m in web.items.items() if "京都" in m["content"])
        meta, status = line_facts.meta(self.ctx.db), line_slots.statuses(self.ctx.db)
        self.assertIsNone((meta.get(osaka) or {}).get("event_date"))
        self.assertNotIn(osaka, status)
        self.assertEqual(status[kyoto]["status"], "cancelled")


class UnsavedTests(Base):
    """查不到原話的不寫成他說的，但下一次整理告訴她一次；補了對的原話就寫得進去。"""

    def setUp(self):
        super().setUp()
        self.bodies = []

    def review(self, lines, memories, web=None):
        web = web or Web(self.ctx)
        web.reply = {"memories": memories, "corrections": []}
        real = web.call

        async def call(method, path, json=None, **kw):
            if path == "/api/chat/completions":
                self.bodies.append(json["messages"])
            return await real(method, path, json=json, **kw)
        web.call = call
        try:
            _, proposed = asyncio.run(line_memory.review(web, "m", batch(*lines), "", list(web.items.values()), summarise=False))
            asyncio.run(line_memory.save_memories(web, proposed, list(web.items.values())))
        finally:
            web.call = real
        return web

    def seen(self, n):
        import json as js
        return js.loads(self.bodies[n][1]["content"]).get("unsaved_last_time", "")

    def test_told_once_then_the_right_quote_gets_it_in(self):
        web = self.review(["我現在每天早上都喝豆漿"], [
            {"type": "user", "content": "每天早上喝豆漿", "evidence": "我每天早上都會喝豆漿"}])
        self.assertEqual(web.items, {})  # 他沒有這樣說過：不寫成他說的
        self.review(["今天好累"], [
            {"type": "user", "content": "每天早上喝豆漿", "evidence": "我現在每天早上都喝豆漿"}], web)
        self.assertIn("每天早上喝豆漿", self.seen(1))
        self.assertIn("我現在每天早上都喝豆漿", self.seen(1))  # 他那時真的說的
        self.assertEqual([m["content"] for m in web.items.values()], ["每天早上喝豆漿"])
        self.review(["晚安"], [], web)
        self.assertEqual(self.seen(2), "")  # 只提一次
        self.assertEqual(len(self.bodies), 3)  # 沒有為了提醒多叫模型

    def test_letting_it_go_is_fine_and_it_is_not_repeated(self):
        web = self.review(["今天吃拉麵"], [{"type": "user", "content": "最喜歡吃拉麵", "evidence": "我最喜歡拉麵"}])
        self.review(["晚安"], [], web)
        self.assertIn("最喜歡吃拉麵", self.seen(1))
        self.review(["早"], [{"type": "user", "content": "最喜歡吃拉麵", "evidence": "我最愛拉麵"}], web)
        self.review(["午安"], [], web)
        self.assertEqual((self.seen(2), self.seen(3)), ("", ""))  # 同一件事不再提
        self.assertEqual(web.items, {})

    def test_what_only_she_said_is_not_his(self):
        """他只回「嗯嗯」，內容的字全是夥伴說的：不寫成他的事，下次讓她知道。"""
        web = Web(self.ctx)
        web.reply = {"memories": [{"type": "user", "content": "想去晨光咖啡喝手沖", "evidence": "嗯嗯好像不錯", "speaker": "user"}],
                     "corrections": []}
        talk = [{"id": "a1", "role": "assistant", "content": "推薦你晨光咖啡，他們的手沖很棒", "timestamp": NOW - 5},
                {"id": "u1", "role": "user", "content": "嗯嗯好像不錯", "timestamp": NOW}]
        _, proposed = asyncio.run(line_memory.review(web, "m", talk, "", [], summarise=False))
        self.assertEqual(proposed, [])
        self.assertEqual([r["why"] for r in xl_unsaved.waiting(self.ctx.db, "review")], ["only_mine"])


class OutboxTests(Base):
    """先記 op_id，遠端成功但回應掉了、重啟後重試，都不能重複寫或漏記出處。"""

    def entry(self, content, said_at=NOW):
        return {"content": content, "type": "user", "path": "line/preferences",
                "source": {"evidence": content, "said_at": said_at, "speaker": "user", "channel": "line"}}

    def test_lost_reply_is_adopted_not_written_twice(self):
        web = Web(self.ctx)
        web.lose_reply = 1
        remaining, written = asyncio.run(line_memory.save_memories(web, [self.entry("喜歡無糖綠茶")], []))
        self.assertEqual((len(remaining), written), (1, 0))
        self.assertEqual(line_facts.outbox_counts(self.ctx.db), {"pending": 1})
        # 下一輪：重試同一條（prepare_history 會把 remaining 帶回來）
        remaining, written = asyncio.run(line_memory.save_memories(web, remaining, list(web.items.values())))
        self.assertEqual(len(web.items), 1)
        self.assertEqual(web.posts, 1)  # 沒有再送一次
        self.assertEqual(line_facts.outbox_counts(self.ctx.db), {"committed": 1})
        self.assertEqual(line_facts.source_levels(self.ctx.db), {"m1": 2})
        self.assertEqual(line_facts.evidence_of(self.ctx.db, "m1"), "喜歡無糖綠茶")

    def test_same_content_twice_is_a_conflict_not_a_guess(self):
        web = Web(self.ctx)
        web.lose_reply = 1
        asyncio.run(line_memory.save_memories(web, [self.entry("喜歡無糖綠茶")], []))
        web.items["x9"] = {"id": "x9", "content": "喜歡無糖綠茶", "type": "user", "path": "line/preferences",
                           "created_at": int(time.time())}  # 同內容、另一條（例如他自己在網頁上也加了一次）
        asyncio.run(line_memory.save_memories(web, [], list(web.items.values())))
        self.assertEqual(line_facts.outbox_counts(self.ctx.db), {"conflict": 1})
        self.assertEqual(web.posts, 1)
        self.assertEqual(line_facts.source_levels(self.ctx.db), {})

    def test_never_written_is_resent_once(self):
        class Down(Web):
            async def call(self, method, path, json=None, **kw):
                if path == "/api/v1/memories/add" and self.down:
                    self.down = False
                    raise httpx.ConnectError("down")
                return await super().call(method, path, json=json, **kw)
        web = Down(self.ctx)
        web.down = True
        asyncio.run(line_memory.save_memories(web, [self.entry("喜歡無糖綠茶")], []))
        self.assertEqual(web.items, {})
        asyncio.run(line_memory.save_memories(web, [], []))  # 這輪沒有新的：對帳把上次沒寫成的重送
        self.assertEqual([m["content"] for m in web.items.values()], ["喜歡無糖綠茶"])
        self.assertEqual(line_facts.outbox_counts(self.ctx.db), {"retried": 1, "committed": 1})

    def test_restart_after_remote_write_before_source_finishes_it(self):
        web = Web(self.ctx)
        ctx = self.ctx
        original = ctx.log_memory_event

        def crash(*args, **kwargs):
            raise RuntimeError("bridge stopped here")
        ctx.log_memory_event = crash
        asyncio.run(line_memory.save_memories(web, [self.entry("喜歡無糖綠茶")], []))
        self.assertEqual(line_facts.outbox_counts(ctx.db), {"sent": 1})
        ctx.log_memory_event = original
        ctx.db.close()
        self.ctx = context(self.path)  # 重啟
        web.context = self.ctx
        asyncio.run(line_memory.save_memories(web, [], list(web.items.values())))
        self.assertEqual(line_facts.outbox_counts(self.ctx.db), {"committed": 1})
        self.assertEqual(line_facts.evidence_of(self.ctx.db, "m1"), "喜歡無糖綠茶")
        self.assertEqual(web.posts, 1)


class DirectWriteTests(Base):
    """「記住：」、按鈕、設定頁直接寫也要帶出處。"""

    def test_remember_keeps_his_words_and_channel(self):
        web = Web(self.ctx)
        saved = asyncio.run(line_memory.remember(web, "我週三晚上固定去游泳", memory_type="user",
                                                 path="line/preferences", channel="panel"))
        hist = line_facts.history(self.ctx.db, saved["id"])
        self.assertEqual(hist[0]["sources"][0]["evidence"], "我週三晚上固定去游泳")
        self.assertEqual(hist[0]["sources"][0]["channel"], "panel")
        self.assertEqual(hist[0]["sources"][0]["speaker"], "user")
        self.assertEqual(line_facts.source_levels(self.ctx.db), {saved["id"]: 2})
        self.assertEqual(self.ctx.memory_events(1)[0]["source"], "manual")

    def test_remember_failure_raises_for_the_panel_message(self):
        class Fail(Web):
            async def call(self, method, path, json=None, **kw):
                raise httpx.ConnectError("down")
        with self.assertRaises(httpx.HTTPError):
            asyncio.run(line_memory.remember(Fail(self.ctx), "我週三晚上固定去游泳", memory_type="user",
                                             path="line/preferences"))


class CorrectionTests(Base):
    """改口詞認得出他在更正；晚到的舊說法不能讓失效的事實復活。"""

    def test_a_change_of_mind_replaces_and_the_old_one_can_be_found(self):
        """不用改口詞也認得：她標了「變了」就換新版本，舊的留著查得到；她沒說要換就兩筆並存。"""
        for said, new, extra, want in (
                ("我不喝咖啡了", "不喝咖啡了", {"change_kind": "new_current_value"}, ["不喝咖啡了"]),
                ("咖啡先戒一陣子看看", "咖啡先戒一陣子", {"relation": "STALE"}, ["咖啡先戒一陣子"]),
                ("今天那杯拿鐵好好喝", "覺得那家拿鐵很好喝", {}, ["每天早上喝一杯美式", "覺得那家拿鐵很好喝"])):
            with self.subTest(said):
                ctx = context(os.path.join(self.tmp.name, f"{len(said)}.sqlite3"))
                self.addCleanup(ctx.db.close)
                web = Web(ctx, {"memories": [{"type": "user", "content": new, "evidence": said, "replace_id": "m7", **extra}],
                                "corrections": []})
                web.next = 8
                web.items["m7"] = {"id": "m7", "content": "每天早上喝一杯美式", "type": "user", "path": "line/preferences"}
                ctx.log_memory_event("add", "m7", None, "每天早上喝一杯美式", "user", "line/preferences", "review", now=NOW - 86400,
                                     evidence={"evidence": "我每天早上喝一杯美式", "said_at": NOW - 86400, "speaker": "user"})
                _, proposed = asyncio.run(line_memory.review(web, "m", batch(said), "", list(web.items.values()), summarise=False))
                asyncio.run(line_memory.save_memories(web, proposed, list(web.items.values())))
                self.assertEqual(sorted(m["content"] for m in web.items.values()), sorted(want))
                kept = [r[0] for r in ctx.db.execute("SELECT content FROM memory_validity WHERE memory_id='m7' ORDER BY version")]
                self.assertEqual(kept[0], "每天早上喝一杯美式")

    def test_late_old_statement_does_not_resurrect(self):
        web = Web(self.ctx)
        line_memory_entry = {"content": "下個月要跟小婷去大阪", "type": "context", "path": "line/agreements",
                             "source": {"evidence": "下個月要跟小婷去大阪", "said_at": NOW - 600, "speaker": "user"}}
        asyncio.run(line_memory.save_memories(web, [dict(line_memory_entry)], []))
        update = {"content": "跟小婷改去京都", "type": "context", "path": "line/agreements", "replace_id": "m1",
                  "previous": "下個月要跟小婷去大阪",
                  "source": {"evidence": "改去京都", "said_at": NOW - 60, "speaker": "user"}}
        asyncio.run(line_memory.save_memories(web, [update], list(web.items.values())))
        self.assertEqual(web.items["m1"]["content"], "跟小婷改去京都")
        # 舊的那批（改口前說的）晚到了：不能再新增一條「去大阪」
        asyncio.run(line_memory.save_memories(web, [dict(line_memory_entry)], list(web.items.values())))
        self.assertEqual([m["content"] for m in web.items.values()], ["跟小婷改去京都"])

    def test_older_quote_cannot_overwrite_newer_edit(self):
        web = Web(self.ctx)
        web.items["m7"] = {"id": "m7", "content": "一天喝一杯咖啡", "type": "user", "path": "line/preferences"}
        self.ctx.log_memory_event("add", "m7", None, "一天喝一杯咖啡", "user", "line/preferences", "panel",
                                  now=NOW, evidence={"evidence": "一天一杯", "speaker": "user", "channel": "panel"})
        stale = {"content": "一天喝三杯咖啡", "type": "user", "path": "line/preferences", "replace_id": "m7",
                 "previous": "一天喝一杯咖啡",
                 "source": {"evidence": "一天三杯", "said_at": NOW - 3600, "speaker": "user"}}
        asyncio.run(line_memory.save_memories(web, [stale], list(web.items.values())))
        self.assertEqual(web.items["m7"]["content"], "一天喝一杯咖啡")


class AliasAndDateTests(Base):
    """台／臺；相對時間轉成說話當下的具體日期。"""

    def test_search_finds_both_spellings(self):
        with self.ctx.db:
            self.ctx.db.execute("INSERT INTO archive VALUES ('a1', 'c', 'user', '我搬到臺北市了', ?)", (NOW,))
            self.ctx.db.execute("INSERT INTO archive VALUES ('a2', 'c', 'user', '台中好熱', ?)", (NOW + 1,))
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "台北市")], ["a1"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "臺中")], ["a2"])
        self.assertEqual([r["msg_id"] for r in line_facts.search(self.ctx.db, "台北")], ["a1"])

    def test_relative_days_become_dates(self):
        out, when = line_memcheck.absolutize("明天要去看牙醫，下週三開會，今天好累", NOW)
        self.assertEqual(out, "11/21要去看牙醫，11/25開會，11/20好累")
        self.assertEqual(when, "2026-11-21")
        self.assertEqual(line_memcheck.absolutize("這週日去爬山", NOW)[0], "11/22去爬山")
        self.assertEqual(line_memcheck.absolutize("下個月去京都", NOW)[0], "2026年12月去京都")
        self.assertEqual(line_memcheck.absolutize("沒有相對時間", NOW), ("沒有相對時間", None))

    def test_scheduled_fact_keeps_event_date(self):
        self.run_review(["我下週三要考證照"], [
            {"type": "context", "content": "下週三要考證照", "evidence": "我下週三要考證照"}])
        meta = line_facts.meta(self.ctx.db)
        self.assertEqual(list(meta.values()), [{"fact_kind": "scheduled", "event_date": "2026-11-25"}])


if __name__ == "__main__":
    unittest.main()

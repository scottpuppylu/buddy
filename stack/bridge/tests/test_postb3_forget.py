"""改「他的長期記憶」。只用假資料與暫存庫，不碰 runtime、不叫模型。

- 他說「忘掉 X」是聊天，由她用 memory_change；他打 /memory 刪除走同一套。有把握的唯一一條才收（封存、找得回），其他列出來選。
- 收掉和改內容同一套把握度；一條裡有好幾件事只動講到的那段；剛收掉的不從更早的話又記回來。
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import httpx  # noqa: E402

import app  # noqa: E402
import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_memory  # noqa: E402
import line_memory_live  # noqa: E402
import line_xl_store  # noqa: E402
import mylog_mcp  # noqa: E402
import need  # noqa: E402
import xl_bond  # noqa: E402
import xl_forget as F  # noqa: E402
import xl_mind  # noqa: E402
import xl_sqlite  # noqa: E402
import xl_work  # noqa: E402

OWNER = "U-owner"


class Web:
    """和 xl_base.WebUI 一樣的記憶入口（真的 XlStore，暫存檔）。down＝記憶庫掛了；refuse＝寫入被拒。"""

    def __init__(self, folder):
        self.context = LC.LineContext(os.path.join(folder, "line_archive.sqlite3"))
        self.context.start_sync = lambda webui: None
        self.store = line_xl_store.XlStore(Path(folder) / "mem.sqlite3")
        self.down = self.refuse = False

    async def call(self, method, path, **kw):
        if self.down:
            raise httpx.ConnectError("down")
        if self.refuse and method != "GET":
            return None
        if path == "/api/v1/memories/" and method == "GET":
            return self.store.all()
        return await self._xl_call(method, path, kw.get("json"))

    async def _xl_call(self, method, path, body):
        return self.store.call(method, path, body)

    async def memories(self):
        return await self.call("GET", "/api/v1/memories/")

    def texts(self):
        return [m["content"] for m in self.store.all()]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xl_forget_")
        self.path = Path(self.tmp) / "line.sqlite3"
        self.db = xl_sqlite.connect(str(self.path))
        self.db.execute("CREATE TABLE owners (sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES (?)", (OWNER,))
        self.db.commit()
        self.web = Web(self.tmp)
        self.standby = set()
        for p in (mock.patch.object(xl_mind, "_is_standby", lambda o: o in self.standby),
                  mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": "off"})):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        line_memory_live.detach()
        self.web.store.close()
        self.web.context.db.close()
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def seed(self, *texts, path="line/preferences"):
        return [self.web.store.add(t, "user", path)["id"] for t in texts]

    def said(self, text):
        return asyncio.run(F.forget(self.db, self.web, OWNER, text))

    def archived(self, ident):
        return self.web.store.store.get(ident, [line_xl_store.USER], include_archived=True)


class HeSaysForget(Base):
    """他打 /memory 刪除 X（和她的工具同一套比對）。"""

    def test_the_only_one_is_archived_not_deleted(self):
        a, _b = self.seed("他學過吉他", "他現在住高雄，喜歡海邊")
        self.assertIn("收起來了", self.said("我學過吉他"))
        self.assertEqual(self.web.texts(), ["他現在住高雄，喜歡海邊"])
        self.assertTrue(self.archived(a)["archived_at"])  # 封存，不是硬刪
        self.assertTrue(self.web.store.store.restore(a, [line_xl_store.USER]))
        self.assertIn("他學過吉他", self.web.texts())

    def test_says_more_than_he_said_then_number_takes_it(self):
        a = self.seed("他以前學過吉他三年")[0]
        note = self.said("我學過吉他")
        self.assertIn("還沒動", note)
        self.assertIn("/memory 刪除 編號", note)
        self.assertIn("收起來了", self.said(a))
        self.assertEqual(self.web.texts(), [])

    def test_many_moves_nothing_and_lists_them(self):
        self.seed("他學過吉他三年", "他小時候跟外婆學吉他", "他養貓")
        note = self.said("我學過吉他")
        self.assertEqual(len(self.web.texts()), 3)
        self.assertIn("還沒動", note)
        self.assertIn("他學過吉他三年", note)
        self.assertIn("他小時候跟外婆學吉他", note)

    def test_none_says_nothing_changed_and_shows_the_nearest(self):
        self.seed("他在吉他行工作", "他養貓")
        note = self.said("我學過吉他")
        self.assertEqual(len(self.web.texts()), 2)  # 只有一條沾到「吉他」也不能拿來頂
        self.assertIn("還沒動", note)
        self.assertIn("他在吉他行工作", note)

    def test_opposite_fact_is_not_the_target(self):
        self.seed("他沒學過吉他，只去玩過")
        self.said("我學過吉他")
        self.assertEqual(len(self.web.texts()), 1)

    def test_not_sure_it_is_the_same_thing_asks_first(self):
        """正常反例：像但不一定是同一件的，不能替他收掉。"""
        for about, kept in (("我學過吉他", "他妹妹學過吉他三年"), ("我前公司", "他前公司叫青禾"), ("工作", "他在吉他行工作"),
                            ("我去過日本", "他想去日本玩"), ("我生日", "他媽媽生日是 5/3"), ("我對花生過敏", "小美對花生過敏"),
                            ("我去過日本", "他 2024 年去過日本"), ("我 2024 年去過日本", "他 2019 年去過日本")):
            self.seed(kept)
            note = self.said(about)
            self.assertIn(kept, self.web.texts(), about)
            self.assertIn("還沒動", note, about)
            for memory in self.web.store.all():
                self.web.store.delete(memory["id"], "deleted:panel")
        self.seed("他怕蛇")
        self.said("我怕蛇")  # 整句就是那一條：一個詞也算有把握
        self.assertEqual(self.web.texts(), [])

    def test_a_row_with_other_facts_is_not_thrown_away_whole(self):
        ident = self.seed("他學過吉他。他對花生過敏，不能吃。")[0]
        note = self.said("我學過吉他")
        self.assertEqual(len(self.web.texts()), 1)
        self.assertIn("別的事", note)
        self.assertIn(ident[:12], note)

    def test_failure_is_told_as_failure(self):
        self.seed("他學過吉他")
        self.web.refuse = True
        self.assertIn("沒改成", self.said("我學過吉他"))
        self.web.refuse, self.web.down = False, True
        self.assertIn("沒改成", self.said("我學過吉他"))
        self.web.down = False
        self.assertEqual(self.web.texts(), ["他學過吉他"])

    def test_her_own_diary_like_memories_and_day_records_stay(self):
        self.seed("我陪他聊學過吉他的事", path="line/self/tastes")
        self.seed("那天聊到他學過吉他，後來去吃飯", path="line/shared/episodes")
        self.seed("他學過吉他")
        note = self.said("我學過吉他")
        self.assertEqual(len(self.web.texts()), 2)
        self.assertIn("那天的紀錄", note)  # 照實講：還有地方提到

    def test_bond_him_zone_goes_with_it(self):
        xl_bond.add(self.db, OWNER, "him", "他學過吉他", refs=[])
        self.seed("他學過吉他")
        self.said("我學過吉他")
        self.assertEqual(xl_bond.rows(self.db, OWNER, "him"), [])
        self.assertEqual(len(xl_bond.rows(self.db, OWNER, "him", include_invalid=True)), 1)

    def test_just_dropped_is_not_learned_again_from_earlier_words(self):
        """收掉之前說的話不能又把它記回來；別的事、比那條多講了什麼的、收掉之後他又說的，照常記。"""
        now = int(time.time())
        self.seed("他學過吉他三年")
        self.said(self.web.store.all()[0]["id"])

        def learn(*pairs):
            async def model(webui, model, system, payload, *_a, **_k):
                return {"summary": "x", "corrections": [], "memories": [
                    {"type": "user", "content": c, "evidence": e, "importance": 2} for c, e, _ in pairs]}
            batch = [{"id": f"u{n}", "role": "user", "content": e, "timestamp": now + dt} for n, (_, e, dt) in enumerate(pairs)]
            with mock.patch.object(line_memory.xl_quick, "ask_json", model):
                return [m["content"] for m in asyncio.run(line_memory.review(self.web, "m", batch, "", [], summarise=False))[1]]
        self.assertEqual(learn(("他學過吉他", "忘掉我學過吉他", -5), ("他對花生過敏", "我對花生過敏", -4),
                               ("他想去台中玩", "我想去台中玩", -3), ("他沒學過吉他", "我沒學過吉他啦", -2)),
                         ["他對花生過敏", "他想去台中玩", "他沒學過吉他"])
        self.assertEqual(learn(("他學過吉他", "其實我真的學過吉他", 60)), ["他學過吉他"])

    def test_memory_command_takes_the_same_road(self):
        a = self.seed("他學過吉他")[0]
        out = asyncio.run(app.memory_panel(self.web, "刪除 我學過吉他", card=False))
        self.assertIn("收起來了", str(out))
        self.assertTrue(self.archived(a)["archived_at"])
        self.assertIn("要忘掉哪", str(asyncio.run(app.memory_panel(self.web, "forget", card=False))))

    def test_memory_command_works_when_the_owner_cannot_be_read(self):
        a = self.seed("他學過吉他")[0]
        closed = xl_sqlite.connect(":memory:")
        closed.close()
        with mock.patch.dict(app.DISCORD, {"db": closed}):
            out = asyncio.run(app.memory_panel(self.web, "刪除 我學過吉他", card=False))
        self.assertIn("收起來了", str(out))
        self.assertTrue(self.archived(a)["archived_at"])


class HerTool(Base):
    def setUp(self):
        super().setUp()
        F.init(self.db)
        F.WAIT, self._wait = 3.0, F.WAIT
        self.addCleanup(setattr, F, "WAIT", self._wait)

    def call(self, _served=True, **args):
        """工具在另一條執行緒（像獨立行程）等，這邊跑 bridge 的服務迴圈。"""
        box = {}
        msg = {"id": 1, "method": "tools/call", "params": {"name": "memory_change", "arguments": args}}
        t = threading.Thread(target=lambda: box.update(r=mylog_mcp.handle(msg, str(self.path))["result"]))
        t.start()

        async def serve():
            while t.is_alive():
                if _served:
                    await F.serve_once(self.db, self.web)
                await asyncio.sleep(0.02)
        asyncio.run(serve())
        t.join()
        return box["r"]["content"][0]["text"], box["r"]["isError"]

    def test_registered_as_memory_tool_with_strict_schema(self):
        tool = next(t for t in mylog_mcp.TOOLS if t["name"] == "memory_change")
        self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertTrue(xl_work.is_memory_tool("mcp__mylog__memory_change"))
        self.assertNotIn("memory_change", xl_work.LOOK_TOOL_NAMES)  # 會留下後果，同一件事不要做兩次

    def test_find_then_fix_keeps_the_version_chain(self):
        ident = self.seed("他養的貓叫小白")[0]
        text, err = self.call(action="find", about="貓")
        self.assertFalse(err)
        self.assertIn(ident, text)
        text, err = self.call(action="fix", id=ident, text="他養的貓叫小黑", change_kind="correction_of_error")
        self.assertFalse(err, text)
        self.assertEqual(self.web.texts(), ["他養的貓叫小黑"])
        versions = [v["memory"] for v in self.web.store.store.versions(ident, [line_xl_store.USER])]
        self.assertEqual(versions, ["他養的貓叫小白", "他養的貓叫小黑"])
        event = self.web.context.memory_events(1)[0]
        self.assertEqual((event["op"], event["before"], event["after"], event["source"]),
                         ("update", "他養的貓叫小白", "他養的貓叫小黑", "her"))
        self.assertEqual(line_facts.history(self.web.context.db, ident)[0]["reason"], "mistake")

    @need.dictionary
    def test_really_changed_is_not_marked_as_mistake(self):
        ident = self.seed("他住在嘉義")[0]
        _text, err = self.call(action="fix", about="住嘉義", text="他住在台中", change_kind="new_current_value")
        self.assertFalse(err)
        self.assertNotEqual(line_facts.history(self.web.context.db, ident)[0]["reason"], "mistake")

    def test_forget_by_words_and_by_id(self):
        a, b = self.seed("他養過鸚鵡", "他怕高")
        self.assertFalse(self.call(action="forget", about="養過鸚鵡")[1])
        self.assertFalse(self.call(action="forget", id=b[:12])[1])
        self.assertEqual(self.web.texts(), [])
        self.assertTrue(self.archived(a)["archived_at"] and self.archived(b)["archived_at"])

    def test_fix_is_as_careful_as_forget(self):
        """以前 fix 只看對到一條就整條覆寫：媽媽的生日被蓋掉、過敏不見。"""
        ident = self.seed("他媽媽生日是 5/3，對花生過敏")[0]
        text, err = self.call(action="fix", about="生日", text="他生日是 5/8")
        self.assertTrue(err)
        self.assertIn(ident, text)
        text, err = self.call(action="fix", id=ident, text="他媽媽生日是 5/8")  # 整條換掉會弄丟過敏
        self.assertTrue(err)
        self.assertIn("別的事", text)
        self.assertTrue(self.call(action="fix", id=ident, old="生日是 6/1", text="生日是 5/8")[1])  # 沒照抄
        self.assertEqual(self.web.texts(), ["他媽媽生日是 5/3，對花生過敏"])
        text, err = self.call(action="fix", id=ident, old="生日是 5/3", text="生日是 5/8")
        self.assertFalse(err, text)
        self.assertEqual(self.web.texts(), ["他媽媽生日是 5/8，對花生過敏"])

    def test_forget_only_the_part_he_means(self):
        ident = self.seed("他學過吉他三年。他對花生過敏，不能吃。")[0]
        self.assertTrue(self.call(action="forget", id=ident)[1])
        text, err = self.call(action="forget", id=ident, old="他學過吉他三年")
        self.assertFalse(err, text)
        self.assertEqual(self.web.texts(), ["他對花生過敏，不能吃。"])
        self.assertIn("還留著", text)
        self.assertFalse(self.call(action="forget", id=ident, old="他對花生過敏，不能吃。")[1])  # 整條
        self.assertEqual(self.web.texts(), [])
        self.assertTrue(self.archived(ident)["archived_at"])

    def test_fix_with_the_rest_written_out_does_not_double_it(self):
        ident = self.seed("他學過吉他三年。他對花生過敏，不能吃。")[0]
        self.assertFalse(self.call(action="fix", id=ident, old="他學過吉他三年。", text="他對花生過敏，不能吃。")[1])
        self.assertEqual(self.web.texts(), ["他對花生過敏，不能吃。"])

    def test_her_tool_takes_the_note_in_his_zone_too(self):
        xl_bond.add(self.db, OWNER, "him", "他養過鸚鵡", refs=[])
        self.seed("他養過鸚鵡")
        self.assertFalse(self.call(action="forget", about="養過鸚鵡")[1])
        self.assertEqual(xl_bond.rows(self.db, OWNER, "him"), [])

    def test_long_list_is_bounded(self):
        self.seed(*[f"他養過鸚鵡第{n}隻" + "很長" * 400 for n in range(20)])
        text, err = self.call(action="forget", about="養過鸚鵡")
        self.assertTrue(err)
        self.assertIn("還有 8 條", text)
        self.assertLess(len(text), F.SHOWN * (F.ROW_CHARS + 60))

    def test_ambiguous_changes_nothing(self):
        self.seed("他養過鸚鵡", "他小時候養過鸚鵡和狗")
        text, err = self.call(action="forget", about="養過鸚鵡")
        self.assertTrue(err)
        self.assertIn("還沒動", text)
        self.assertEqual(len(self.web.texts()), 2)

    def test_failed_write_is_reported_as_not_changed(self):
        self.seed("他養過鸚鵡")
        self.web.refuse = True
        text, err = self.call(action="forget", about="養過鸚鵡")
        self.assertTrue(err)
        self.assertIn("沒改成", text)

    def test_nobody_serving_means_not_changed_and_never_runs_later(self):
        self.seed("他養過鸚鵡")
        F.WAIT = 0.2
        text, err = self.call(_served=False, action="forget", about="養過鸚鵡")
        self.assertTrue(err)
        self.assertIn("沒改成", text)
        asyncio.run(F.serve_once(self.db, self.web))
        self.assertEqual(len(self.web.texts()), 1)

    def test_queue_does_not_keep_old_rows(self):
        self.seed("他養過鸚鵡")
        self.call(action="find", about="鸚鵡")
        self.db.execute("UPDATE xl_mem_ask SET at=at-?", (F.KEEP + 10,))
        self.db.commit()
        asyncio.run(F.serve_once(self.db, self.web))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM xl_mem_ask").fetchone()[0], 0)


class Wired(unittest.TestCase):
    """接上去：他說「忘掉 X」原樣到她那裡，前面沒有程式先動手。"""

    def test_the_sentence_reaches_her_untouched(self):
        from tests import test_g3_b1_xl_channel as G

        class T(G.Base):
            def runTest(self):
                pass
        case = T()
        case.setUp()
        try:
            got = {}
            case.brain.fn = lambda turn: got.update(p=json.dumps(turn, default=str, ensure_ascii=False)) or "好"
            case.say("今天好累\n忘掉我學過吉他\n晚餐吃什麼")
            self.assertIn("忘掉我學過吉他", got["p"])
            self.assertNotIn("他剛剛要我忘掉", got["p"])
        finally:
            case.tearDown()
            case.doCleanups()

    def test_startup_serves_her_tool(self):
        self.assertIn("xl_forget.loop(db, host)", (BRIDGE / "app.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

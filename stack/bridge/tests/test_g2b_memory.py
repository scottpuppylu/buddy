"""記憶後半。全部假資料、暫存資料庫，不打 API、不開模型。

- 本機記憶庫（line_xl_store）：形狀跟 Open WebUI 一樣、WebUI.call 的記憶都走這裡。
- 情節層（line_episodes）：卡至少兩個出處、只在有回憶詞而且對得上時帶、出處全刪就不帶、夜裡內容沒變不重問。
- 稱呼候選（line_aliases）：叫法要真的出現在記憶裡；勾了才進對照表；按「不是」之後不再列。
- 版本標新舊：候選配對要夠像、隔一天以上；整併計畫的 changes／ends 讓舊的標「較早」、新的標「較新」。
- 不模擬遺忘：她的事、他的事都不因為久了就降權、變模糊或藏起來；相關的設定都拿掉了。
- 整理用模型 max_tokens 下限、向量向 xl-host 要（不自己開模型）。
"""
import array
import asyncio
import importlib.util
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_aliases as AL  # noqa: E402
import line_consolidate as CS  # noqa: E402
import line_context as LC  # noqa: E402
import line_embed  # noqa: E402
import line_embed_remote  # noqa: E402
import line_episodes as EP  # noqa: E402
import line_inner  # noqa: E402
import line_memory  # noqa: E402
import xl_quick  # noqa: E402
import line_memreuse as MR  # noqa: E402
import line_xl_store as XS  # noqa: E402
import xl_base as W  # noqa: E402

DAY = 86400
NOW = int(time.mktime((2026, 11, 20, 20, 0, 0, 0, 0, -1)))


def reset_memreuse():
    MR._on.clear()
    MR._on.update({k: d for k, (_, d) in MR.SWITCHES.items()})
    MR._numbers.clear()
    MR._numbers.update({k: d for k, (_, d, _lo, _hi) in MR.NUMBERS.items()})
    MR._aliases[:] = []


class Base(unittest.TestCase):
    def setUp(self):
        reset_memreuse()
        self.addCleanup(reset_memreuse)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def make_ctx(self):
        ctx = LC.LineContext(os.path.join(self.tmp, "archive.sqlite3"))
        ctx.start_sync = lambda webui: None
        self.addCleanup(ctx.db.close)
        return ctx


def mem(mid, content, days_ago=1, path="line/episodes", **extra):
    return {"id": mid, "content": content, "path": path, "created_at": NOW - days_ago * DAY,
            "updated_at": NOW - days_ago * DAY, **extra}


def old_card(db, day, text, sources, state="active"):
    """以前夜間整理留下的一張卡。"""
    EP.ensure(db)
    with db:
        db.execute("INSERT INTO episodes (day, title, card, text, sources, digest, built_at, state) "
                   "VALUES (?, '', '{}', ?, ?, 'd', ?, ?)", (day, text, json.dumps(sources), NOW, state))


# ---- 設定 -----------------------------------------------------------------------------
class Settings(Base):
    def test_new_switches_default_on(self):
        for name in ("version_mark", "episodes", "alias_suggest"):
            self.assertTrue(MR.on(name), name)

    def test_panel_lists_aliases_and_episodes(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        state = MR.panel_state(db, "u1", self.make_ctx())
        self.assertEqual(state["alias_suggest"], {"on": True, "items": []})  # 預設開
        self.assertEqual(state["episodes"], {"on": True, "cards": []})

    def test_answer_budget_floor_only_for_thinking_models(self):
        web = type("Web", (), {"model": "x"})()
        with mock.patch.object(xl_quick.ob_brain, "model", return_value="deepseek-flash"):
            self.assertEqual(CS.answer_budget(web, 500), 500)
        with mock.patch.object(xl_quick.ob_brain, "model", return_value="claude-haiku"):
            self.assertEqual(CS.answer_budget(web, 500), xl_quick.THINK_FLOOR)
            self.assertEqual(CS.answer_budget(web, 9000), 18000)  # 會想的模型：答案量的兩倍


class Embedder(Base):
    def test_sent_in_small_batches_and_all_or_nothing(self):
        # 250 條一次送，CPU 忙時超過逾時 → 10 分鐘只剩關鍵字；分批送、每批各自逾時
        sizes = []

        def fake(texts):
            sizes.append(len(texts))
            return [[float(len(t))] for t in texts]
        emb = line_embed.Embedder()
        with mock.patch.object(emb, "_part", fake):
            self.assertEqual(len(emb.embed([str(n) for n in range(70)])), 70)
        self.assertEqual(sizes, [line_embed.CHUNK, line_embed.CHUNK, 70 - 2 * line_embed.CHUNK])
        with mock.patch.object(emb, "_part", lambda _t: None):
            self.assertIsNone(emb.embed(["a"] * 40))  # 一批壞了整個回 None（呼叫端退回關鍵字）

    def test_line_context_true_asks_the_shared_model(self):
        ctx = LC.LineContext(os.path.join(self.tmp, "a.sqlite3"), embedder=True)
        self.addCleanup(ctx.db.close)
        self.assertIsInstance(ctx.embedder, line_embed_remote.RemoteEmbedder)


# ---- 本機記憶庫 -------------------------------------------------------------------------
class XlStore(Base):
    def store(self):
        store = XS.XlStore(os.path.join(self.tmp, "xl.sqlite3"))
        self.addCleanup(store.close)
        return store

    def test_owui_shape_round_trip(self):
        s = self.store()
        added = s.call("POST", "/api/v1/memories/add", {"content": "他養了一隻貓叫麻糬", "type": "user",
                                                         "path": "line/preferences"})
        self.assertEqual(added["content"], "他養了一隻貓叫麻糬")
        self.assertEqual((added["type"], added["path"]), ("user", "line/preferences"))
        self.assertIsInstance(added["created_at"], int)
        listed = s.call("GET", "/api/v1/memories/", None)
        self.assertEqual([m["id"] for m in listed], [added["id"]])
        s.call("POST", f"/api/v1/memories/{added['id']}/update", {"content": "他養了兩隻貓"})
        self.assertEqual(s.all()[0]["content"], "他養了兩隻貓")
        self.assertEqual(s.all()[0]["path"], "line/preferences")  # 沒給的欄位不動
        self.assertTrue(s.call("DELETE", f"/api/v1/memories/{added['id']}", None))
        self.assertEqual(s.all(), [])

    def test_missing_is_404_like_open_webui(self):
        s = self.store()
        with self.assertRaises(httpx.HTTPStatusError) as caught:
            s.call("DELETE", "/api/v1/memories/nope", None)
        self.assertEqual(caught.exception.response.status_code, 404)
        with self.assertRaises(httpx.HTTPStatusError):
            s.call("POST", "/api/v1/memories/nope/update", {"content": "x"})

    def test_there_is_no_search_here_and_writing_asks_for_no_vector(self):
        """每輪找記憶不走這裡，查詢入口拆了；記一條、改一條都不再多算一次用不到的向量，以前存的留著。"""
        s = self.store()
        self.assertFalse(hasattr(s, "search") or hasattr(W.Host, "search_memories"))
        with self.assertRaises(PermissionError):
            s.call("POST", "/api/v1/memories/search", {"query": "拉麵"})
        asked = []
        embedder = type("E", (), {"embed": lambda _s, texts, kind="passage": asked.append(texts), "available": lambda _s: True})()
        web = W.Host(None, model="m")
        web.context = type("Ctx", (), {"folder": self.tmp, "embedder": embedder})()

        async def go():
            kept = await web.add_memory("他喜歡拉麵")
            await web.update_memory(kept["id"], content="他喜歡豚骨拉麵")
            with web._xl.store.db as db:
                db.execute("UPDATE memories SET vec=x'01' WHERE id=?", (kept["id"],))  # 以前存的
            await web.update_memory(kept["id"], content="他喜歡醬油拉麵")
            rows = [tuple(r) for r in web._xl.store.db.execute("SELECT memory, vec FROM memories ORDER BY rowid")]
            await web.close()
            return rows

        with mock.patch.dict(os.environ, {"XL_MEM_DB": os.path.join(self.tmp, "xl.sqlite3")}):
            rows = asyncio.run(go())
        self.assertEqual(asked, [])
        self.assertEqual(dict(rows), {"他喜歡醬油拉麵": None, "他喜歡拉麵": None, "他喜歡豚骨拉麵": b"\x01"})

    def test_webui_call_always_uses_the_local_store(self):
        class Http:
            async def request(self, method, url, headers=None, **kwargs):
                raise AssertionError(f"no HTTP for memories: {method} {url}")

        web = W.Host(Http(), model="m")
        web.context = type("Ctx", (), {"folder": self.tmp, "embedder": None})()
        with mock.patch.dict(os.environ, {"XL_MEM_DB": os.path.join(self.tmp, "xl.sqlite3")}):
            self.assertEqual(asyncio.run(web.memories()), [])  # 空的庫就是空的，不順手搬舊資料
            asyncio.run(web.add_memory("他搬到嘉義"))
            got = asyncio.run(web.memories())
        web._xl.close()
        self.assertEqual([m["content"] for m in got], ["他搬到嘉義"])


# ---- 情節層 ---------------------------------------------------------------------------
class Episodes(Base):
    def seed(self, ctx):
        old_card(ctx.db, "2026-11-15", "- 2026-11-15（下午，象山）：爬象山【你沒參與，是他後來跟你說的】——他去爬象山看夕陽，腳很痠（他的心情：累但開心）",
                 ["m1", "m2"])

    def test_only_with_cue_and_overlap(self):
        ctx = self.make_ctx()
        self.seed(ctx)
        MR._on["episodes"] = False  # 預設改開，這題要測關著的情形
        self.assertEqual(EP.relevant(ctx, "還記得那天爬象山嗎"), [])  # 關著
        MR._on["episodes"] = True
        hit = EP.relevant(ctx, "還記得那天爬象山嗎")
        self.assertEqual(len(hit), 1)
        self.assertIn("象山", hit[0])
        self.assertEqual(EP.relevant(ctx, "今天好熱喔"), [])  # 閒聊不帶
        self.assertEqual(EP.relevant(ctx, "象山"), [])  # 沒有回憶詞、字面也不夠多
        self.assertTrue(EP.relevant(ctx, "11/15 那天你還記得嗎"))  # 問日期
        self.assertTrue(EP.block(ctx, "還記得那天爬象山嗎").startswith(EP.HEADER))

    def test_sources_deleted_card_dropped(self):
        ctx = self.make_ctx()
        self.seed(ctx)
        MR._on["episodes"] = True
        self.assertEqual(EP.relevant(ctx, "還記得那天爬象山嗎", live_ids=["other"]), [])
        self.assertTrue(EP.relevant(ctx, "還記得那天爬象山嗎", live_ids=["m2"]))

    def test_old_rows_of_every_state_are_read_safely(self):
        """以前留下的失敗、換掉、空白列都還在表裡：不帶、不報錯，也不動它們。"""
        ctx = self.make_ctx()
        self.assertEqual(EP.panel_state(ctx), {"on": True, "cards": []})  # 還沒有這張表
        self.seed(ctx)
        for state in ("replaced", "none", "failed", "recovered"):
            old_card(ctx.db, "2026-11-14", "爬象山" if state == "replaced" else "", ["m1"], state)
        old_card(ctx.db, "2026-11-13", "", [])  # 更早的版本：失敗也寫一列空白 active
        self.assertEqual([c["day"] for c in EP.panel_state(ctx)["cards"]], ["2026-11-15"])
        self.assertEqual(len(EP.relevant(ctx, "還記得那天爬象山嗎")), 1)
        self.assertEqual(ctx.db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0], 6)

    def test_nobody_writes_cards_for_her(self):
        """寫卡的程式和設定都沒了；設定表裡還存著舊值也不會出錯。"""
        for name in ("nightly", "build_day", "store", "PROMPT"):
            self.assertFalse(hasattr(EP, name), name)
        self.assertNotIn("episode_min", MR.NUMBERS)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        line_inner.set_setting(db, "u", "mr_n_episode_min", "2")
        MR.apply(db, "u")
        self.assertNotIn("episode_min", MR._numbers)
        self.assertTrue(MR.on("episodes"))


# ---- 稱呼候選 -------------------------------------------------------------------------
class Aliases(Base):
    def test_clean_keeps_only_names_in_memories(self):
        texts = ["他家的貓叫麻糬", "那隻橘貓今天吐了"]
        got = AL.clean([{"names": ["麻糬", "那隻橘貓", "小黑"], "why": "同一隻"},
                        {"names": ["麻糬"]}, "junk"], texts)
        self.assertEqual(got, [(["麻糬", "那隻橘貓"], "同一隻")])

    def test_accept_adds_alias_reject_never_again(self):
        ctx = self.make_ctx()
        settings = sqlite3.connect(":memory:")
        self.addCleanup(settings.close)
        memories = [mem("a", "他家的貓叫麻糬", path="line/preferences"),
                    mem("b", "那隻橘貓今天吐了", path="line/preferences"),
                    mem("c", "他同事叫阿凱", path="line/preferences"),
                    mem("d", "凱哥請他喝咖啡", path="line/preferences")]

        async def fake_ask(*a, **kw):
            return {"groups": [{"names": ["麻糬", "那隻橘貓"]}, {"names": ["阿凱", "凱哥"]}]}

        MR._on["alias_suggest"] = False  # 預設改開，這題要測關著的情形
        self.assertEqual(asyncio.run(AL.nightly(ctx, object(), memories, NOW)), "skipped:off")
        MR._on["alias_suggest"] = True
        with mock.patch.object(xl_quick, "ask_json", fake_ask), \
                mock.patch.object(CS, "answer_budget", lambda web, need, task=None: need):
            self.assertEqual(asyncio.run(AL.nightly(ctx, object(), memories, NOW))["new"], 2)
            items = AL.open_items(ctx.db)
            self.assertEqual(MR.aliases(), [])  # 列出來不會自己生效
            cat = next(x for x in items if "麻糬" in x["names"])
            other = next(x for x in items if "阿凱" in x["names"])
            self.assertIn("加進", AL.decide(ctx.db, settings, "u1", cat["id"], True))
            self.assertIn(["麻糬", "那隻橘貓"], [sorted(g, key=["麻糬", "那隻橘貓"].index) for g in MR.aliases()])
            self.assertIn("不會再列", AL.decide(ctx.db, settings, "u1", other["id"], False))
            self.assertIn("處理過", AL.decide(ctx.db, settings, "u1", other["id"], True))
            self.assertEqual(asyncio.run(AL.nightly(ctx, object(), memories, NOW))["new"], 0)
        self.assertEqual(AL.open_items(ctx.db), [])


# ---- 版本標新舊 -------------------------------------------------------------------------
class Versions(Base):
    def test_pairs_need_similarity_and_time_gap(self):
        memories = [mem("old", "他住台中", 30), mem("new", "他搬到嘉義", 2), mem("same", "他住在台中市", 30),
                    mem("far", "他喜歡藍色", 10)]
        vectors = {"old": [1.0, 0.0], "new": [0.8, 0.6], "same": [0.99, 0.141], "far": [0.0, 1.0]}
        pairs = CS.version_pairs(None, memories, vectors=vectors, top=3, floor=700)
        got = {(a, b) for _cos, a, b in pairs}
        self.assertIn(("new", "old"), got)
        self.assertIn(("new", "same"), got)
        self.assertNotIn(("old", "same"), got)  # 同一天記的不算前後說法
        self.assertFalse(any("far" in p for p in got))

    def test_the_big_sum_is_done_outside_this_process(self):
        """有 numpy：另開行程算，主程式不載入；算出來和自己慢慢算的一樣；那個行程壞了就自己算。"""
        pick = random.Random(73)
        vecs = [[pick.gauss(0, 1) for _ in range(8)] for _ in range(12)]
        vecs = [[x / sum(y * y for y in v) ** .5 for x in v] for v in vecs]
        with mock.patch.object(importlib.util, "find_spec", return_value=None), mock.patch.object(subprocess, "run") as run:
            slow = CS._near(vecs, 3)
            run.assert_not_called()                                              # 沒有 numpy：就在這裡算
        self.assertEqual([len(row) for row in slow], [3] * 12)
        done = mock.Mock(stdout=json.dumps(slow).encode())
        with mock.patch.object(importlib.util, "find_spec", return_value=object()), mock.patch.object(subprocess, "run", return_value=done) as run:
            self.assertEqual([[tuple(one) for one in row] for row in CS._near(vecs, 3)], slow)
            self.assertEqual(run.call_args.kwargs["input"], b"".join(array.array("f", v).tobytes() for v in vecs))
            for broken in (OSError("x"), subprocess.CalledProcessError(1, "x"), subprocess.TimeoutExpired("x", 1)):
                run.side_effect = broken
                with self.assertLogs(CS.LOG, "WARNING"):
                    self.assertEqual(CS._near(vecs, 3), slow)
        if importlib.util.find_spec("numpy") is None:
            self.skipTest("這個環境沒有 numpy，真的那個行程沒有跑到")
        had = "numpy" in sys.modules
        fast = CS._near(vecs, 3)
        self.assertEqual("numpy" in sys.modules, had, "主程式不能載入 numpy")
        self.assertEqual([[j for _cos, j in row] for row in fast], [[j for _cos, j in row] for row in slow])
        self.assertTrue(all(abs(a[0] - b[0]) < 1e-5 for x, y in zip(fast, slow) for a, b in zip(x, y)))

    def test_vtags_from_consolidate_plan(self):
        ctx = self.make_ctx()
        CS.ensure(ctx.db)
        with ctx.db:
            for old, new, action, state in (("a", "b", "changes", "planned"), ("b", "c", "ends", "applied"),
                                            ("x", "y", "duplicate", "planned"), ("p", "q", "changes", "reverted")):
                ctx.db.execute("INSERT INTO consolidate_plan (ts, night, old_id, new_id, action, state) "
                               "VALUES (?, '2026-11-19', ?, ?, ?, ?)", (NOW, old, new, action, state))
        MR._on["version_mark"] = False  # 預設改開，這題要測關著的情形
        self.assertEqual(ctx.refresh_versions(), {})  # 關著
        MR._on["version_mark"] = True
        tags = ctx.refresh_versions()
        self.assertEqual(tags, {"a": "old", "b": "old", "c": "new"})
        self.assertEqual(ctx.vtag({"id": "c"}), LC.VTAGS["new"])
        self.assertEqual(ctx.vtag({"id": "q"}), "")


# ---- 不模擬遺忘 --------------------------------------
class NoForgetting(Base):
    def test_no_time_based_forgetting_settings_left(self):
        for name in ("life_decay", "decay_by_kind"):
            self.assertNotIn(name, MR.SWITCHES)
        for name in MR.NUMBERS:
            self.assertFalse(name.startswith(("life_", "decay_")), name)
        self.assertFalse(hasattr(MR, "long_ago_days"))
        self.assertFalse(hasattr(LC, "LONG_AGO_DAYS"))
        for name in ("life_weight", "freshness", "HALF_LIFE_DAYS"):
            self.assertFalse(hasattr(line_inner, name), name)
        import line_style
        self.assertNotIn("long_ago", line_style.SETTINGS)
        with self.assertRaises(ImportError):
            __import__("line_life_fade")

    def test_her_old_life_facts_rank_like_new_ones(self):
        rows = [(1, "fact", "我那天去海邊看夕陽", NOW - 3650 * DAY), (2, "fact", "我那天去海邊看夕陽", NOW - DAY)]
        got = line_inner.rank(rows, line_inner._bigrams("海邊夕陽"), {}, NOW, 5)
        self.assertEqual(len(got), 2)  # 十年前的照樣帶到，分數一樣（同分才看時間）
        old_only = line_inner.rank(rows[:1], line_inner._bigrams("海邊夕陽"), {}, NOW, 5)
        self.assertEqual(old_only, [("fact", "我那天去海邊看夕陽")])

    def test_old_memory_with_sources_is_not_marked_vague(self):
        ctx = self.make_ctx()
        ctx._levels = {"m": 2, "s": 1}
        old = mem("m", "他對花生過敏", days_ago=3650, path=None)
        self.assertEqual(ctx.certainty(old, "preference", now=NOW), "sure")
        self.assertEqual(ctx.certainty(mem("x", "他喜歡跑步", days_ago=3650, path=None) | {"id": "m"}, "episode", now=NOW),
                         "sure")
        self.assertEqual(ctx.certainty(mem("s", "只剩摘要的一條", days_ago=1, path=None), "episode", now=NOW), "vague")

    def test_old_superseded_versions_never_pushed_out(self):
        # 失效很久、後面又有幾百條新的失效版本：問到以前的事一樣撈得到（以前只看最新 200 條）
        import line_facts
        ctx = self.make_ctx()
        with ctx.db:
            ctx.db.execute("INSERT INTO memory_validity (memory_id, content, valid_from, invalid_at, superseded_by, "
                           "reason) VALUES ('old', '他小時候住在花蓮海邊', ?, ?, 1, 'updated')",
                           (NOW - 4000 * DAY, NOW - 3650 * DAY))
            for i in range(300):
                ctx.db.execute("INSERT INTO memory_validity (memory_id, content, valid_from, invalid_at, "
                               "superseded_by, reason) VALUES (?, ?, ?, ?, 1, 'updated')",
                               (f"n{i}", f"第{i}號雜項舊說法", NOW - 10 * DAY, NOW - DAY))
        self.assertIn("他小時候住在花蓮海邊", [r[0] for r in line_facts.past_versions(ctx.db)])
        self.assertIn("他小時候住在花蓮海邊", line_facts.invalid_facts(ctx.db))
        self.assertIn("花蓮海邊", ctx.past_block("他以前住在花蓮哪裡"))


if __name__ == "__main__":
    unittest.main()

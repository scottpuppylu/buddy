"""找記憶換成 embeddinggemma-2，全部的路共用 xl-host 開著的那一份。

- 向量的鍵帶模型名、維度、執行環境：舊模型算好的不會混進來。
- 模型沒開、太慢、壞掉：照樣回話；拿不到向量就聽她給的分，兩邊都沒有只帶字面特別突出的那條，都留紀錄。
- 只有一份：很多條路同時要、當掉的同時要，都不會開出第二份；當掉自動重開。
- 帶不帶：她覺得沒用的不帶、最多 3 條；他說過別提的排最後但不藏；久了不降權。
- 端點：沒有通行碼一律不給。
全部假資料、假模型（recall_fake、fake_llama 只是形狀一樣的小程式），不叫任何真模型。
"""
import array
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(HERE), str(HERE.parent)) if p not in sys.path]

import line_casual_corpus  # noqa: E402
import line_context  # noqa: E402
import line_embed  # noqa: E402
import line_embed_remote  # noqa: E402
import recall_fake  # noqa: E402
import xl_host  # noqa: E402
import xl_rotate
import xl_recall_find as find  # noqa: E402
import xl_recall_rank as rank  # noqa: E402
import xl_recall_sem  # noqa: E402
import xl_recall_think as think  # noqa: E402
from test_self_mem import Base, write_live  # noqa: E402

HIS_CAT = {"id": "h-cat", "path": "line/preferences", "content": "使用者養了一隻橘貓叫小橘", "updated_at": 1}  # 很舊
HER_CAT = {"id": "s-cat", "path": "line/self", "content": "【我自己的事】2026-12-02 我幫他查了貓咪嘔吐要不要看獸醫", "updated_at": 9}
SEA = {"id": "x-sea", "path": "line/shared", "content": "使用者上週去海邊烤肉", "updated_at": 7}
POTTERY = {"id": "h-him", "path": "line/preferences", "content": "使用者最喜歡的工坊是青瓷坊", "updated_at": 5}
POOL = [HIS_CAT, HER_CAT, SEA, POTTERY]
QUERY = "我家毛孩今天又吐了"  # 和貓那兩條沒有共同的詞


def ready(embedder=None, pool=POOL):
    sem = xl_recall_sem.Semantic(embedder or recall_fake.FakeEmbedder())
    sem.warm(pool)
    return sem


def ids(memories):
    return [m["id"] for m in memories]


class Shipped(unittest.TestCase):
    """跟著程式走的權重檔。"""

    def test_weights_match_the_model(self):
        data = rank.weights()
        self.assertEqual(data["model"], line_embed.SPACE)  # 換模型要重調權重
        for name, count in (("plain", 4), ("marks", 5)):
            part = data[name]
            self.assertEqual(len(part["intent"]), line_embed.DIM + 1)
            self.assertEqual((len(part["weights"]), len(part["mean"]), len(part["sd"])), (count + 1, count, count))
            self.assertTrue(0 < part["tau"] < 1)

    def test_chance_goes_up_with_a_clear_winner(self):
        vec = [0.0] * line_embed.DIM
        low = rank.chance(vec, [0.5, 0.4, 0.3], [0.0], 0.0)[0]
        high = rank.chance(vec, [6.0, 0.4, 0.3], [4.0], 95.0)[0]
        self.assertLess(low, 0.2)
        self.assertGreater(high, 0.8)


class Keys(unittest.TestCase):
    """舊模型算好的向量不混用。"""

    def archive(self, pool, digest):
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE mem_vec (digest TEXT PRIMARY KEY, vec BLOB NOT NULL)")
        conn.executemany("INSERT INTO mem_vec VALUES (?, ?)", [(digest(m["content"]), array.array("f", recall_fake.vector(m["content"])).tobytes()) for m in pool])
        return conn

    def test_name_has_model_size_and_runtime(self):
        self.assertIn("embeddinggemma-2", line_embed.SPACE)
        self.assertIn(str(line_embed.DIM), line_embed.SPACE)
        self.assertIn(line_embed.SERVER.parent.name.split("-")[1], line_embed.SPACE)  # llama-b13759-cpu
        now = line_embed.digest("x"), line_embed.named("y")
        with mock.patch.object(line_embed, "SPACE", "other-model"):
            self.assertFalse(set(now) & {line_embed.digest("x"), line_embed.named("y")})

    def test_vectors_of_the_old_model_are_not_borrowed(self):
        old = self.archive(POOL, lambda text: hashlib.sha256(f"passage:{text}".encode()).hexdigest())
        emb = recall_fake.FakeEmbedder()
        self.assertEqual(xl_recall_sem.Semantic(emb).warm(POOL, old), len(POOL))  # 一條都借不到，全部重算
        self.assertTrue(emb.calls)

    def test_same_model_borrows_everything(self):
        emb = recall_fake.FakeEmbedder()
        sem = xl_recall_sem.Semantic(emb)
        self.assertEqual(sem.warm(POOL, self.archive(POOL, line_embed.digest)), 0)
        self.assertFalse({t for _kind, texts in emb.calls for t in texts} & {m["content"] for m in POOL})  # xl-host 重開不用再算一次

    def test_fixed_sentences_ship_ready(self):
        """剛開起來就有背景可以比：不用先算四十幾秒，模型還沒起來也拿得到。"""
        import line_embed_remote  # noqa: PLC0415
        anchors, casual = list(line_context.NULL_ANCHORS), list(line_casual_corpus.SENTENCES)
        for emb in (line_embed.Embedder(), line_embed_remote.RemoteEmbedder(token_path=Path("Z:/no/token"))):
            got = emb.embed(anchors, "passage") + emb.embed(casual, "query")
            self.assertEqual(len(got), len(anchors) + len(casual))
            self.assertLess(max(abs(line_embed.cosine(v, v) - 1) for v in got), 2e-3)
        self.assertIsNone(line_embed.prepared([anchors[0], "這句不在裡面"], "passage"))
        self.assertIsNone(line_embed.prepared(anchors, "query"))  # 開頭不一樣，向量也不一樣
        with mock.patch.object(line_embed, "SPACE", "other-model"):
            self.assertIsNone(line_embed.prepared(anchors, "passage"))  # 換模型就不能用

    def test_different_size_never_compared(self):
        self.assertEqual(line_embed.cosine([1.0] * 384, [1.0] * line_embed.DIM), 0.0)

    def test_broken_archive_ignored(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        sem = xl_recall_sem.Semantic(recall_fake.FakeEmbedder())
        self.assertEqual(sem.warm(POOL, conn), len(POOL))
        self.assertEqual(sem.warm(POOL, "Z:/no/such/archive.sqlite3"), 0)


class Find(unittest.TestCase):
    def setUp(self):
        gate = recall_fake.plain_gate()
        gate.start()
        self.addCleanup(gate.stop)

    def test_meaning_finds_what_words_miss(self):
        trace = {}
        got = find.find(POOL, QUERY, ready(), trace=trace)
        self.assertEqual(set(ids(got)[:2]), {"h-cat", "s-cat"})  # 她的、他的都有；h-cat 很舊照樣排得上
        self.assertTrue(trace["vector"])
        self.assertFalse(trace["thought"])

    def test_plain_day_brings_nothing(self):
        self.assertEqual(find.find(POOL, "嗯嗯", ready()), [])

    def test_her_judgement_drops_what_she_finds_useless(self):
        def her(_talk, memories):
            return {"score": [(i, 95 if "橘貓" in m else 10) for i, m in enumerate(memories)]}
        self.assertEqual(ids(find.find(POOL, QUERY, ready(), her)), ["h-cat"])

    def test_her_word_is_enough(self):
        """程式的分數線不想帶，她說不想起來會漏掉很重要的事，就帶。"""
        trip = {"id": "trip", "path": "line/shared", "content": "使用者說下個月要去旅行，機票還沒買"}

        def her(_talk, memories):
            return {"score": [(i, 90) for i, m in enumerate(memories) if "機票" in m]}
        with recall_fake.plain_gate(99):
            self.assertEqual(ids(find.find([*POOL, trip], "欸那個我還沒弄", ready(pool=[*POOL, trip]), her)), ["trip"])

    def test_never_more_than_three(self):
        many = [dict(HIS_CAT, id=f"c{i}", content=f"使用者的貓第{i}次看獸醫") for i in range(8)]
        self.assertEqual(len(find.find(many, QUERY, ready(pool=many))), 3)

    def test_hushed_goes_last_but_is_not_hidden(self):
        pool = [HIS_CAT, HER_CAT]
        self.assertEqual(ids(find.find(pool, QUERY, ready(pool=pool), hush=["橘貓"]))[-1], "h-cat")
        self.assertEqual(set(ids(find.find(pool, QUERY, ready(pool=pool), hush=["橘貓"]))), {"h-cat", "s-cat"})

    def test_old_saying_not_brought_after_she_changed_her_mind(self):
        old = {"id": "a", "path": "line/self", "content": "我喜歡貓勝過狗"}
        new = {"id": "b", "path": "line/self", "content": "我以前我喜歡貓勝過狗（後來改口了，現在是都喜歡）"}
        self.assertEqual(ids(find.candidates([old, new])), ["b"])

    def test_candidates_shown_to_her_are_bounded(self):
        seen = []
        pool = ([dict(HIS_CAT, id=f"h{i}", content=f"使用者第{i}件事") for i in range(60)]
                + [dict(HER_CAT, id=f"s{i}", content=f"【我自己的事】第{i}件") for i in range(60)])

        def her(_talk, memories):
            seen.extend(memories)
            return None
        find.find(pool, QUERY, ready(pool=pool), her)
        mine = [m for m in seen if m.startswith("【我自己的事】")]
        self.assertEqual((len(seen) - len(mine), len(mine)), (think.HIS, think.HERS))

    def test_talk_keeps_recent_lines_only(self):
        rows = [mock.Mock(text=f"第{i}句", at=1000.0 + i) for i in range(6)] + [mock.Mock(text="很久以前", at=-9999.0)]
        self.assertEqual(find.talk("那個呢", rows[:6], now=1010.0), "第2句\n第3句\n第4句\n第5句\n那個呢")
        self.assertEqual(find.talk("那個呢", rows[6:], now=1010.0), "那個呢")

    def test_talk_reads_what_the_host_really_keeps(self):
        """xl-host 給的是 xl_rotate.Said（一種 tuple）：只拿內容。以前整個印成 ('user', '…') 拿去找，也這樣給她看。"""
        rows = [xl_rotate.Said("user", "牠又吐了", "r1", 1000.0), xl_rotate.Said("assistant", "要不要帶去看", "r1", 1001.0)]
        self.assertEqual(find.talk("好", rows, now=1010.0), "牠又吐了\n要不要帶去看\n好")


class Without(unittest.TestCase):
    """模型沒開、壞掉、太慢：照樣回話。"""

    def test_no_vector_listens_to_her(self):
        trace = {}
        sem = ready(recall_fake.FakeEmbedder(fail=True))
        with self.assertLogs("line.xl_recall_sem", "WARNING") as logs:
            got = find.find(POOL, "青瓷坊今天會開窯嗎", sem, recall_fake.remembers, trace=trace)
        self.assertEqual(ids(got), ["h-him"])
        self.assertFalse(trace["vector"])
        self.assertNotIn("青瓷坊", "".join(logs.output))  # 紀錄裡沒有內容

    def test_neither_uses_only_a_standout_word_match(self):
        pool = [dict(SEA, id=f"m{i}", content=f"使用者第{i}次說今天很累") for i in range(40)] + [POTTERY]
        self.assertEqual(ids(find.find(pool, "我最喜歡的工坊是不是青瓷坊")), ["h-him"])
        self.assertEqual(find.find(pool, "今天好累喔"), [])

    def test_slow_model_does_not_hold_the_reply(self):
        sem = ready()
        sem.embedder.delay = 0.5
        with mock.patch.object(xl_recall_sem, "WAIT", 0.05), self.assertLogs("line.xl_recall_sem", "WARNING"):
            start = time.perf_counter()
            self.assertIsNone(sem.scores(POOL, QUERY))
            self.assertLess(time.perf_counter() - start, 0.4)

    def test_unreadable_answer_uses_the_ranking(self):
        for text in ("", "好喔我想一下", "{壞掉", "[1,2]"):
            self.assertIsNone(think.parse(text, ["他說過要去日本"]), text)
        self.assertEqual(think.parse('嗯\n{"now": "他問旅行", "score": [[1, "要去日本", 90], [9, "沒有這條", 80], ["x", 1]]}', ["他說過要去日本"]),
                         {"score": [(0, 90.0)]})

    def test_asker_gives_up_quietly(self):
        asker = think.Asker("t", "http://127.0.0.1:9")  # 沒有人在聽
        with self.assertLogs("line.xl_recall_think", "WARNING") as logs:
            self.assertIsNone(asker("秘密的話", ["秘密的記憶"]))
        self.assertNotIn("秘密", "".join(logs.output))


class Door(unittest.IsolatedAsyncioTestCase):
    """bridge 那個入口：通行碼對才用她的模型想；內容不進紀錄。"""

    async def call(self, key, body=None):
        import app  # noqa: PLC0415
        body = {"talk": "他：牠又吐了", "memories": ["使用者養了一隻橘貓叫小橘"]} if body is None else body

        async def receive():
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
        request = app.Request({"type": "http", "method": "POST", "path": think.PATH, "query_string": b"",
                               "headers": [(b"authorization", f"Bearer {key}".encode())],
                               "app": types.SimpleNamespace(state=types.SimpleNamespace(host=None))}, receive)
        asked = mock.AsyncMock(return_value=json.dumps(['{"now": "", "score": [[1, "橘貓叫小橘", 90]]}'] * 2))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token.txt"
            path.write_text("right", encoding="utf-8")
            with mock.patch.object(xl_host, "TOKEN_PATH", path), mock.patch.object(think, "ask", asked), \
                    mock.patch.object(app.guard_events, "note") as note:
                try:
                    return await app.recall_think(request), asked, note
                except app.HTTPException as exc:
                    return exc.status_code, asked, note

    async def test_right_pass_goes_through(self):
        got, asked, note = await self.call("right")
        self.assertEqual(think.together(got["text"], ["使用者養了一隻橘貓叫小橘"]), {"score": [(0, 90.0)], "asked": 2})
        asked.assert_awaited_once()
        note.assert_not_called()

    async def test_wrong_pass_costs_nothing(self):
        for key in ("", "wrong"):
            got, asked, note = await self.call(key)
            self.assertEqual(got, 403)
            asked.assert_not_awaited()
            self.assertEqual(note.call_args.args, ("recall_think_pass", "token", "block", "recall.think"))

    async def test_broken_request(self):
        self.assertEqual((await self.call("right", {"talk": 1}))[0], 400)


class HostTurn(Base):
    """xl-host 一輪：找到的放進【現場】，她的、他的分開；哪邊壞了都照樣回。"""

    def setUp(self):
        super().setUp()
        gate = recall_fake.plain_gate()
        gate.start()
        self.addCleanup(gate.stop)
        write_live(self.archive, POOL)

    def test_found_by_meaning_in_prompt(self):
        self.host.recall_sem = ready()
        self.host.recall_think = lambda _talk, memories: {"score": [(i, 90) for i, m in enumerate(memories) if "貓" in m]}
        prompt = self.say(QUERY)
        me, him = prompt.index(xl_host.RECALL_ME), prompt.index(xl_host.RECALL_HIM)
        self.assertTrue(me < prompt.index("貓咪嘔吐要不要看獸醫") < him < prompt.index("使用者養了一隻橘貓叫小橘"))
        self.assertNotIn("海邊烤肉", prompt[me:])  # 只看想起來的那段；他的事整份在開頭

    def test_everything_down_still_replies(self):
        self.host.recall_sem = ready(recall_fake.FakeEmbedder(fail="raise"))
        self.host.recall_think = mock.Mock(side_effect=RuntimeError("x"))
        prompt = self.say(QUERY)
        self.assertTrue(prompt.rstrip().endswith(QUERY))

    def test_new_memory_counts_right_away(self):
        self.host.recall_sem, self.host.recall_think = ready(), None
        new = {"id": "h-new", "path": "line/shared", "content": "使用者說寵物美容很貴", "updated_at": 10}
        write_live(self.archive, [*POOL, new])
        self.assertIn("h-new", xl_host._recall_lead(self.host, QUERY)[1])

    def test_stop_closes_the_model(self):
        self.host.recall_sem = ready()
        self.host.stop()
        self.assertTrue(self.host.recall_sem.embedder.closed)


class Server(line_embed.Embedder):
    """真的 Embedder，只是開的是 fake_llama。"""

    def __init__(self):
        super().__init__(sys.executable, "fake_llama")

    def available(self):
        return time.time() >= self.down_until


class OneServer(unittest.TestCase):
    """真的開、真的砍行程（fake_llama）：只有一份、當掉重開、通行碼。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="recall20_")
        self.addCleanup(tmp.cleanup)
        self.log, self.token = Path(tmp.name) / "starts.txt", Path(tmp.name) / "token.txt"
        self.token.write_text("t" * 40, encoding="utf-8")
        env = mock.patch.dict(os.environ, {"FAKE_LLAMA_LOG": str(self.log), "PYTHONPATH": os.pathsep.join((str(HERE), str(HERE.parent)))})
        env.start()
        self.addCleanup(env.stop)
        self.emb = Server()
        self.addCleanup(self.emb.close)
        self.sem = xl_recall_sem.Semantic(self.emb)
        saved = dict(line_embed.TROUBLE)
        line_embed.TROUBLE.clear()
        self.addCleanup(lambda: (line_embed.TROUBLE.clear(), line_embed.TROUBLE.update(saved)))

    def starts(self):
        return len(self.log.read_text(encoding="utf-8").split()) if self.log.is_file() else 0

    def together(self, count, call):
        out = [None] * count

        def run(i):
            out[i] = call(i)
        threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        return out

    def serve(self):
        server = xl_host.make_server(mock.Mock(recall_sem=self.sem), "t" * 40, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return lambda: line_embed_remote.RemoteEmbedder(port=server.server_address[1], token_path=self.token)

    def test_two_paths_at_once_share_one_server(self):
        """她在聊天（xl-host 自己）和別的行程（/embed）同時要：都拿得到，只開一份。"""
        client = self.serve()
        out = self.together(6, lambda i: self.sem.vectors(["貓"], "query") if i % 2 else client().embed(["貓"], "query"))
        self.assertTrue(all(v and len(v[0]) == line_embed.DIM for v in out))
        self.assertEqual(self.starts(), 1)

    def test_what_this_side_already_has_is_given_not_done_again(self):
        """重開後夜間整理來要同一批記憶：算過的直接給，只算沒有的，順序不亂。"""
        words = [f"第 {n} 件事" for n in range(20)]
        for text in words[:15]:
            self.sem._keep(xl_recall_sem.digest(text), [0.5] * line_embed.DIM)
        with mock.patch.object(self.emb, "embed", wraps=self.emb.embed) as asked:
            out = self.serve()().embed(words)
            self.assertEqual([t for call in asked.call_args_list for t in call.args[0]], words[15:])
        self.assertEqual([v[0] == 0.5 and v[1] == 0.5 for v in out], [True] * 15 + [False] * 5)
        self.assertEqual(out[15:], self.emb.embed(words[15:]))

    def test_killed_then_asked_by_two_paths(self):
        """當掉的同時兩邊一起叫：當場重開、都拿得到、不會開出第二份。"""
        client = self.serve()
        self.assertTrue(self.sem.vectors(["貓"], "query"))
        self.emb.proc.kill()
        self.emb.proc.wait(5)
        out = self.together(4, lambda i: self.sem.vectors(["貓"], "query") if i % 2 else client().embed(["貓"], "query"))
        self.assertTrue(all(out))
        self.assertEqual(self.starts(), 2)
        self.assertTrue(self.emb.running())

    def test_dies_in_the_middle_of_an_answer(self):
        self.assertTrue(self.emb.embed(["貓"]))
        real, broke = self.emb._http, []

        def once(method, path, body, timeout):
            if path == "/v1/embeddings" and not broke:
                broke.append(1)
                self.emb.proc.kill()
                raise ConnectionResetError
            return real(method, path, body, timeout)
        with mock.patch.object(self.emb, "_http", once), self.assertLogs("line_embed", "WARNING"):
            self.assertTrue(self.emb.embed(["貓"]))
        self.assertEqual(self.starts(), 2)

    def test_dead_server_restarted_even_when_nobody_asks(self):
        self.assertTrue(self.emb.embed(["貓"]))
        self.assertFalse(self.sem.tend())  # 好好的：不動
        self.emb.proc.kill()
        self.emb.proc.wait(5)
        with self.assertLogs("line.xl_recall_sem", "WARNING"):
            self.assertTrue(self.sem.tend())
        self.sem._warm.join(60)
        self.assertTrue(self.emb.running())

    def test_pass_code(self):
        self.assertTrue(self.emb.embed(["貓"]))
        self.emb._key, key = "wrong", self.emb._key
        self.assertEqual(self.emb._http("POST", "/v1/embeddings", {"input": ["貓"]}, 5)[0], 401)
        self.emb._key = key
        self.assertNotIn(key, " ".join(self.emb.proc.args))  # 命令列看不到

    def test_closed_stays_closed(self):
        self.assertTrue(self.emb.embed(["貓"]))
        proc = self.emb.proc
        self.emb.close()
        self.assertIsNotNone(proc.poll())
        self.assertIsNone(self.emb.embed(["貓"]))
        self.assertEqual(self.starts(), 1)

    def test_cannot_start_backs_off_and_says_so(self):
        broken = Server()
        broken.server = Path("Z:/no/such/llama-server.exe")
        with self.assertLogs("line_embed", "WARNING") as logs:
            self.assertIsNone(broken.embed(["秘密的話"]))
        self.assertNotIn("秘密", "".join(logs.output))
        self.assertIn(line_embed.SPACE, line_embed.health())
        self.assertFalse(broken.available())

    def test_remote_waits_for_a_restarting_host(self):
        """xl-host 正在重開：當場等它回來，不直接放棄。"""
        client = self.serve()()
        real, tries = client._ask, []

        def flaky(texts, kind):
            tries.append(1)
            if len(tries) < 3:
                raise ConnectionRefusedError
            return real(texts, kind)
        client._ask, client.sleep = flaky, lambda _s: None
        self.assertTrue(client.embed(["貓"], "query"))


class Setup(unittest.TestCase):
    def test_server_is_cpu_only_local_and_always_on(self):
        args = " ".join(line_embed.ARGS)
        self.assertIn("-ngl 0", args)
        self.assertIn("--device none", args)
        self.assertNotIn("sleep-idle", args)
        self.assertIn("--log-disable", args)
        self.assertTrue(all(p >= 15000 and p not in range(15950, 15956) for p in line_embed.PORTS))

    def test_no_switch_back(self):
        import line_memreuse  # noqa: PLC0415
        self.assertFalse(hasattr(line_memreuse, "CHOICES"))
        self.assertFalse((HERE.parent / "line_embed_onnx.py").exists())


if __name__ == "__main__":
    unittest.main()

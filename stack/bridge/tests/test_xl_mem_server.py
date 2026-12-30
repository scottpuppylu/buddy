"""xl-memory 後端雛形（xl_mem_server.py）的測試。
全部用假抽取器；伺服器只綁 127.0.0.1、埠由系統給；資料庫放系統暫存區、測完刪。"""
import json
import re
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_mem_server as X  # noqa: E402

NOW = 1_800_000_000.0
GENERAL, OTHER = "line-general", "line-other"
G_KEY, P_KEY, OTHER_KEY = "g-key-test", "p-key-test", "o-key-test"


def call(url, method, path, body=None, key=G_KEY, header="x-api-key"):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if key:
        if header == "x-api-key":
            request.add_header("x-api-key", key)
        else:
            request.add_header("Authorization", f"{header} {key}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="xlmem-test-"))
        self.clock = [NOW]
        self.replies = []
        self.store = X.Store(self.dir / "general.db", extractor=self._extract,
                             now=lambda: self.clock[0])
        self.server = X.MemoryServer(self.store, {G_KEY: [GENERAL], OTHER_KEY: ["someone-else"]})
        self.url = self.server.start()
        self.other_store = X.Store(self.dir / "other.db", now=lambda: self.clock[0])
        self.other = X.MemoryServer(self.other_store, {P_KEY: [OTHER]})
        self.other_url = self.other.start()

    def tearDown(self):
        self.server.stop()
        self.other.stop()
        self.store.close()
        self.other_store.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _extract(self, system, user):
        self.seen = (system, user)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def add(self, text, user=GENERAL, key=G_KEY, **extra):
        return call(self.url, "POST", "/memories", {"messages": [{"role": "user", "content": text}], "user_id": user,
                                                    "agent_id": "dsh", "metadata": {"source": "dsh"}, "infer": False,
                                                    **extra}, key=key)


class EndpointTest(ServerCase):
    def test_six_endpoints_round_trip(self):
        status, body = self.add("他養了一隻柯基叫阿福")
        self.assertEqual(status, 200)
        row = body["results"][0]
        self.assertEqual((row["event"], row["memory"]), ("ADD", "他養了一隻柯基叫阿福"))
        self.assertRegex(row["id"], X.ID_RE)
        mid = row["id"]
        status, got = call(self.url, "GET", f"/memories/{mid}")
        self.assertEqual(status, 200)
        self.assertNotIn("results", got)  # 單筆不包 results
        self.assertEqual((got["user_id"], got["metadata"]), (GENERAL, {"source": "dsh"}))
        self.assertRegex(got["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        status, found = call(self.url, "POST", "/search", {"query": "阿福", "filters": {"user_id": GENERAL}, "top_k": 5})
        self.assertEqual(status, 200)
        self.assertEqual(found["results"][0]["id"], mid)
        self.assertTrue(0 <= found["results"][0]["score"] <= 1)
        self.clock[0] += 60
        self.assertEqual(call(self.url, "PUT", f"/memories/{mid}", {"text": "他養了一隻柯基叫阿福，三歲"}),
                         (200, {"message": "Memory updated successfully!"}))
        self.assertEqual(call(self.url, "GET", f"/memories/{mid}")[1]["memory"], "他養了一隻柯基叫阿福，三歲")
        self.assertEqual(call(self.url, "DELETE", f"/memories/{mid}"), (200, {"message": "Memory deleted successfully!"}))
        status, missing = call(self.url, "GET", f"/memories/{mid}")
        self.assertEqual(status, 404)
        self.assertIn("detail", missing)
        events = [h["event"] for h in self.store.history(GENERAL)]
        self.assertEqual(events, ["ADD", "UPDATE", "ARCHIVE"])  # 看得到、刪得掉都有紀錄（HTTP 刪除＝封存）

    def test_no_v1_prefix_and_unknown_paths(self):
        self.assertEqual(call(self.url, "POST", "/v1/memories/search/", {"query": "x"})[0], 404)
        self.assertEqual(call(self.url, "POST", "/v3/memories/add/", {})[0], 404)

    def test_list_newest_first_and_top_k(self):
        for n, text in enumerate(("他喜歡綠茶", "他住在板橋", "他在學水彩")):
            self.clock[0] = NOW + n * 100
            self.add(text)
        status, body = call(self.url, "GET", f"/memories?user_id={GENERAL}&top_k=2")
        self.assertEqual(status, 200)
        self.assertEqual([r["memory"] for r in body["results"]], ["他在學水彩", "他住在板橋"])
        self.assertEqual(len(call(self.url, "GET", f"/memories?user_id={GENERAL}&top_k=1")[1]["results"]), 1)

    def test_bearer_and_token_headers(self):
        self.add("他喜歡綠茶")
        for scheme in ("Bearer", "Token"):
            status, _ = call(self.url, "GET", f"/memories?user_id={GENERAL}&top_k=1", header=scheme)
            self.assertEqual(status, 200)

    def test_infer_false_is_verbatim_and_dedupes_exact_text(self):
        first = self.add("他對花生過敏，吃到會起疹子")[1]["results"][0]
        again = self.add("他對花生過敏，吃到會起疹子")[1]["results"][0]
        self.assertEqual((again["id"], again["event"]), (first["id"], "NONE"))
        self.assertEqual(len(self.store.list(GENERAL)), 1)


class IsolationTest(ServerCase):
    def test_user_id_required(self):
        self.assertEqual(call(self.url, "POST", "/search", {"query": "阿福", "filters": {}})[0], 400)
        self.assertEqual(call(self.url, "POST", "/search", {"query": "阿福"})[0], 400)
        self.assertEqual(call(self.url, "GET", "/memories?top_k=5")[0], 400)
        self.assertEqual(call(self.url, "POST", "/memories", {"messages": [{"role": "user", "content": "x"}]})[0], 400)

    def test_key_bound_to_its_users(self):
        mid = self.add("他養了一隻柯基叫阿福")[1]["results"][0]["id"]
        # 別的金鑰：拿不到、改不到、刪不掉，也查不到這個 user
        self.assertEqual(call(self.url, "GET", f"/memories/{mid}", key=OTHER_KEY)[0], 404)
        self.assertEqual(call(self.url, "PUT", f"/memories/{mid}", {"text": "改掉"}, key=OTHER_KEY)[0], 404)
        self.assertEqual(call(self.url, "DELETE", f"/memories/{mid}", key=OTHER_KEY)[0], 404)
        self.assertEqual(call(self.url, "POST", "/search", {"query": "阿福", "filters": {"user_id": GENERAL}},
                              key=OTHER_KEY)[0], 404)
        self.assertEqual(call(self.url, "GET", f"/memories?user_id={GENERAL}", key=OTHER_KEY)[0], 404)
        self.assertEqual(self.add("寫到別人那裡", key=OTHER_KEY)[0], 404)
        self.assertEqual(self.store.get(mid, [GENERAL])["memory"], "他養了一隻柯基叫阿福")
        # 沒有金鑰、錯的金鑰
        self.assertEqual(call(self.url, "GET", f"/memories/{mid}", key="")[0], 401)
        self.assertEqual(call(self.url, "GET", f"/memories/{mid}", key="wrong")[0], 401)

    def test_bind_local_only_and_port_rule(self):
        with self.assertRaises(ValueError):
            X.MemoryServer(self.store, {G_KEY: [GENERAL]}, host="0.0.0.0")
        with self.assertRaises(ValueError):
            X.MemoryServer(self.store, {G_KEY: [GENERAL]}, port=8888)
        with self.assertRaises(ValueError):
            X.MemoryServer(self.store, {G_KEY: []})

    def test_never_talks_to_mem0_cloud(self):
        source = (BRIDGE / "xl_mem_server.py").read_text(encoding="utf-8")
        self.assertNotIn("api.mem0.ai", source)
        self.assertNotRegex(source, r"https?://(?!127\.0\.0\.1|localhost)[a-z]")


class SearchTest(ServerCase):
    def test_sorted_scores_in_range_and_threshold(self):
        for text in ("他養了一隻柯基叫阿福", "他住在青嵐石橋", "他每天早上喝美式咖啡", "他對花生過敏，吃到會起疹子"):
            self.add(text)
        rows = call(self.url, "POST", "/search", {"query": "你還記得阿福嗎", "filters": {"user_id": GENERAL}})[1]["results"]
        scores = [r["score"] for r in rows]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertTrue(all(0 <= s <= 1 for s in scores))
        self.assertEqual(rows[0]["memory"], "他養了一隻柯基叫阿福")
        high = call(self.url, "POST", "/search", {"query": "你還記得阿福嗎", "filters": {"user_id": GENERAL},
                                                  "threshold": rows[0]["score"]})[1]["results"]
        self.assertEqual([r["memory"] for r in high], ["他養了一隻柯基叫阿福"])
        self.assertEqual(len(call(self.url, "POST", "/search", {"query": "阿福", "filters": {"user_id": GENERAL},
                                                                "top_k": 2})[1]["results"]), 2)

    def test_simplified_query_finds_traditional_memory(self):
        self.add("他對花生過敏，吃到會起疹子")
        self.add("他住在青嵐石橋")
        store = X.Store(self.dir / "lex.db")  # 折疊後的二字詞
        store.insert(GENERAL, "他對花生過敏，吃到會起疹子")
        store.insert(GENERAL, "他住在青嵐石橋")
        rows = store.search(GENERAL, "他对什么过敏")
        self.assertEqual(rows[0]["memory"], "他對花生過敏，吃到會起疹子")
        self.assertGreater(rows[0]["score"], rows[1]["score"])
        store.close()

    def test_rare_words_outweigh_common_words(self):
        store = X.Store(self.dir / "idf.db")
        for text in ("他今天工作很累", "他工作是設計師", "他的工作很忙", "他國中死黨小傑現在是消防員"):
            store.insert(GENERAL, text)
        rows = store.search(GENERAL, "今天工作好累，傑哥小傑約我吃飯")
        self.assertIn(rows[0]["memory"], ("他國中死黨小傑現在是消防員", "他今天工作很累"))
        self.assertGreater(X.lexical_score(X.tokens("小傑"), X.tokens("他國中死黨小傑現在是消防員"),
                                           X.idf([X.tokens(t) for t in ("他今天工作很累", "他國中死黨小傑現在是消防員")])), 0.9)
        store.close()

    def test_floor_is_off_by_default_like_the_plugin(self):
        self.add("他住在青嵐石橋")
        rows = call(self.url, "POST", "/search", {"query": "今天天氣不錯", "filters": {"user_id": GENERAL}})[1]["results"]
        self.assertEqual(len(rows), 1)  # 跟外掛／mem0 一樣：不設門檻就照樣回最接近的


class SecretTest(ServerCase):
    def test_traditional_password_is_filtered(self):
        row = self.add("他的 wifi 密碼是 abc12345，記一下")[1]["results"][0]
        self.assertNotIn("abc12345", row["memory"])
        self.assertIn("[REDACTED]", self.store.get(row["id"], [GENERAL])["memory"])
        self.assertEqual(X.redact("密碼是什麼？"), "密碼是什麼？")  # 問句不動
        # 金鑰長度門檻統一成 xl_redact 的 sk- 後 16 碼（真金鑰都 40 碼以上）
        self.assertNotIn("sk-abcdefgh12345678", X.redact("key sk-abcdefgh12345678 給你"))
        self.assertNotIn("hunter22", X.redact("password=hunter22"))
        self.assertNotIn("Zx9", X.redact("密码：Zx9pass"))


class InferTest(ServerCase):
    def infer(self, text, key=G_KEY):
        return call(self.url, "POST", "/memories", {"messages": [{"role": "user", "content": text},
                                                                 {"role": "assistant", "content": "好喔"}],
                                                    "user_id": GENERAL, "agent_id": "dsh", "infer": True,
                                                    "metadata": {"source": "dsh", "channel": "dsh", "session_id": "s1"}},
                    key=key)

    def test_add_update_delete_none_events(self):
        old = self.add("他住在台中")[1]["results"][0]["id"]
        gone = self.add("他在學水彩")[1]["results"][0]["id"]
        same = self.add("他喜歡綠茶")[1]["results"][0]["id"]
        # 編號照抽取器看到的順序：先找出既有記憶的編號再回
        status, body = self._infer_with(lambda numbered: json.dumps({"memory": [
            {"event": "UPDATE", "id": numbered["他住在台中"], "text": "他搬到嘉義了"},
            {"event": "DELETE", "id": numbered["他在學水彩"]},
            {"event": "NONE", "id": numbered["他喜歡綠茶"]},
            {"event": "ADD", "text": "他換成 iPhone 了"},
            {"event": "UPDATE", "id": "99", "text": "編號不存在：略過"},
        ]}, ensure_ascii=False), "我搬到嘉義了，水彩也不上了，還是愛喝綠茶，手機換 iPhone")
        self.assertEqual(status, 200)
        events = {r["event"]: r for r in body["results"]}
        self.assertEqual(set(events), {"UPDATE", "DELETE", "NONE", "ADD"})
        self.assertEqual((events["UPDATE"]["id"], events["UPDATE"]["previous_memory"]), (old, "他住在台中"))
        self.assertEqual(events["DELETE"]["id"], gone)
        self.assertEqual(events["NONE"]["id"], same)
        self.assertEqual(self.store.get(old, [GENERAL])["memory"], "他搬到嘉義了")
        self.assertIsNone(self.store.get(gone, [GENERAL]))
        added = self.store.get(events["ADD"]["id"], [GENERAL])
        self.assertEqual(added["metadata"], {"source": "dsh", "channel": "dsh", "session_id": "s1"})
        self.assertIn("assistant: 好喔", self.seen[1])  # 對話整段給抽取器看

    def _infer_with(self, make_reply, text):
        def extractor(system, user):
            numbered = {m.group(2): m.group(1) for m in re.finditer(r"^\[(\d+)\] (.+)$", user, re.M)}
            self.seen = (system, user)
            return make_reply(numbered)
        self.store.extractor = extractor
        return self.infer(text)

    def test_extract_failure_is_attributed(self):
        for reply, reason in (("", "empty"), ("我覺得可以記住", "not_json"), ('{"memory": [', "truncated"),
                              (X.ExtractError("truncated", "cut"), "truncated"), (RuntimeError("boom"), "llm_error")):
            self.replies.append(reply)
            status, body = self.infer("我搬到嘉義了")
            self.assertEqual(status, 422, reply)
            self.assertEqual((body["code"], body["extractReason"], body["component"], body["step"]),
                             ("LLM_EXTRACT_FAILED", reason, "llm", "llm_extract"))
            self.assertIn("detail", body)
        self.assertEqual(self.store.list(GENERAL), [])

    def test_empty_extraction_writes_nothing(self):
        self.replies.append('{"memory": []}')
        self.assertEqual(self.infer("哈哈好啦"), (200, {"results": []}))

    def test_rejected_request_keeps_connection_usable(self):
        """錯金鑰回 401 前也要把本文讀完，同一條 keep-alive 連線的下一個請求才不會壞。"""
        import http.client
        self.add("他養了一隻柯基叫布丁")
        host, port = self.url.split("//")[1].split(":")
        conn = http.client.HTTPConnection(host, int(port), timeout=10)
        try:
            body = json.dumps({"query": "柯基", "filters": {"user_id": GENERAL}})
            conn.request("POST", "/search", body, {"Content-Type": "application/json", "x-api-key": "wrong"})
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 401)
            conn.request("POST", "/search", body, {"Content-Type": "application/json", "x-api-key": G_KEY})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("柯基", response.read().decode("utf-8"))
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()

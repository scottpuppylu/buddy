"""程式自動的記憶刪除改封存、改口留舊版、infer:false 補待確認。

- 封存＝標 archived_at，不進召回（list／search／get）；restore 找得回。使用者明說要刪（deleted:panel／forget／user）照舊硬刪。
- 改口（PUT、infer UPDATE）＝舊內容存成一列失效版本（invalid_at、superseded_by），主列換新內容；versions 查得回原文。
- infer:false 直接存：附件、轉傳、網址內容先放待確認（line_authz.content_source），他自己說的照常記。
- 她自己的記憶（line/self）被刪或改：進改變帳（xl_selfchange，system=selfmem）。
全部用假向量、暫存資料庫，測完刪。"""
import asyncio
import json
import logging
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import line_facts  # noqa: E402
import line_memory  # noqa: E402
import line_xl_store  # noqa: E402
import xl_mem_server as X  # noqa: E402
import xl_selfchange as SC  # noqa: E402
from test_xl_mem_server import call  # noqa: E402

NOW = 1_800_000_000.0
USER = "line-general"
KEY = "i2-key-test"


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="i2-archive-"))
        self.clock = [NOW]
        self.store = X.Store(self.dir / "general.db", now=lambda: self.clock[0])

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def put(self, text, **meta):
        return self.store.insert(USER, text, metadata=meta or None)[0]

    def found(self, query):
        return [r["id"] for r in self.store.search(USER, query, 10)]

    def raw(self, memory_id):
        return self.store.db.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()


class ArchiveTest(StoreCase):
    def test_program_delete_archives_and_leaves_recall(self):
        mid = self.put("他養了一隻柯基叫阿福")
        self.assertTrue(self.store.delete(mid, [USER]))
        self.assertIsNotNone(self.raw(mid), "程式刪除不准硬刪")
        self.assertIsNotNone(self.raw(mid)["archived_at"])
        self.assertIsNone(self.store.get(mid, [USER]))
        self.assertNotIn(mid, [r["id"] for r in self.store.list(USER)])
        self.assertNotIn(mid, self.found("柯基 阿福"))
        kept = self.store.get(mid, [USER], include_archived=True)
        self.assertEqual(kept["memory"], "他養了一隻柯基叫阿福")
        self.assertEqual([r["id"] for r in self.store.archived(USER)], [mid])
        self.assertEqual(self.store.history(USER)[-1]["event"], "ARCHIVE")

    def test_restore_brings_it_back(self):  # 不誤擋反例 1：封存的列退回時找得回
        mid = self.put("他每週三去游泳")
        self.store.delete(mid, [USER], reason="deleted:consolidate")
        self.assertTrue(self.store.restore(mid, [USER]))
        self.assertEqual(self.store.get(mid, [USER])["memory"], "他每週三去游泳")
        self.assertIn(mid, self.found("游泳"))
        self.assertIn(mid, [r["id"] for r in self.store.list(USER)])
        self.assertEqual(self.store.archived(USER), [])
        self.assertEqual(self.store.history(USER)[-1]["event"], "RESTORE")

    def test_same_topic_others_still_recalled(self):  # 不誤擋反例 3：同主題其他記憶照樣召回
        gone = self.put("他養了一隻柯基叫阿福")
        stay = self.put("他的柯基阿福很怕打雷")
        other = self.put("他每天早上帶柯基散步")
        self.store.delete(gone, [USER])
        hits = self.found("柯基 阿福")
        self.assertIn(stay, hits)
        self.assertIn(other, hits)
        self.assertNotIn(gone, hits)
        self.assertEqual({r["id"] for r in self.store.list(USER)}, {stay, other})

    def test_owner_delete_reasons_still_hard_delete(self):
        for reason in X.HIS_DELETES:
            mid = self.put(f"測試他說要刪 {reason}")
            self.assertTrue(self.store.delete(mid, [USER], reason=reason))
            self.assertIsNone(self.raw(mid), f"{reason} 是他明說要刪：照舊硬刪")
        self.assertEqual(self.store.history(USER)[-1]["event"], "DELETE")

    def test_owner_delete_list_matches_nightly_user_deletes(self):
        import line_nightly  # noqa: PLC0415
        self.assertEqual(set(X.HIS_DELETES), set(line_nightly.USER_DELETES))

    def test_program_reasons_archive(self):  # 不誤擋反例 2：web／undo／invalid／consolidate 都只封存
        for reason in (None, "deleted:consolidate", "deleted:web", "deleted:undo", "invalid:panel", "deleted:review",
                       "dup"):
            mid = self.put(f"測試程式刪除 {reason}")
            self.store.delete(mid, [USER], reason=reason)
            row = self.raw(mid)
            self.assertIsNotNone(row, reason)
            self.assertEqual(row["archived_by"], reason or "program")

    def test_archived_text_can_be_written_again(self):
        mid = self.put("他喜歡綠茶")
        self.store.delete(mid, [USER])
        again, event = self.store.insert(USER, "他喜歡綠茶")
        self.assertEqual(event, "ADD")
        self.assertNotEqual(again, mid)
        self.assertIn(again, self.found("綠茶"))

    def test_restore_when_same_text_is_active_does_not_duplicate(self):
        mid = self.put("他喜歡綠茶")
        self.store.delete(mid, [USER])
        again, _ = self.store.insert(USER, "他喜歡綠茶")
        self.assertTrue(self.store.restore(mid, [USER]))
        self.assertEqual([r["id"] for r in self.store.list(USER)], [again])

    def test_other_users_archive_is_not_visible(self):
        mid = self.put("他養了一隻柯基叫阿福")
        self.store.delete(mid, [USER])
        self.assertIsNone(self.store.get(mid, ["someone-else"], include_archived=True))
        self.assertFalse(self.store.restore(mid, ["someone-else"]))


class VersionTest(StoreCase):
    def test_update_keeps_old_text_as_invalid_row(self):
        mid = self.put("他住在台中", type="user", path="line/profile")
        self.clock[0] += 60
        self.assertTrue(self.store.update(mid, "他搬到嘉義了", [USER]))
        self.assertEqual(self.store.get(mid, [USER])["memory"], "他搬到嘉義了")
        versions = self.store.versions(mid, [USER])
        self.assertEqual([v["memory"] for v in versions], ["他住在台中", "他搬到嘉義了"])
        old = versions[0]
        self.assertEqual(old["superseded_by"], mid)
        self.assertIsNotNone(old["invalid_at"])
        self.assertEqual(old["metadata"].get("path"), "line/profile")
        self.assertNotIn(old["id"], [r["id"] for r in self.store.list(USER)])
        self.assertNotIn(old["id"], self.found("台中"), "失效的舊版不進召回")
        self.assertEqual(set(self.found("他住在台中")), {mid}, "召回只回現行那條（舊版不會跟著跑出來）")
        self.assertEqual(self.found("嘉義"), [mid])

    def test_revert_to_old_text_is_found_again(self):  # 不誤擋反例：合併／改口後原文找得回
        mid = self.put("他住在台中")
        self.store.update(mid, "他搬到嘉義了", [USER])
        old = self.store.versions(mid, [USER])[0]["memory"]
        self.store.update(mid, old, [USER])
        self.assertEqual(self.found("台中"), [mid])
        self.assertEqual([v["memory"] for v in self.store.versions(mid, [USER])],
                         ["他住在台中", "他搬到嘉義了", "他住在台中"])

    def test_update_same_text_makes_no_version(self):
        mid = self.put("他住在台中")
        self.store.update(mid, "他住在台中", [USER])
        self.assertEqual(len(self.store.versions(mid, [USER])), 1)

    def test_owner_delete_removes_its_old_versions_too(self):
        mid = self.put("他住在台中")
        self.store.update(mid, "他搬到嘉義了", [USER])
        self.store.delete(mid, [USER], reason="deleted:panel")
        left = self.store.db.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        self.assertEqual(left, 0)


class InferTest(StoreCase):
    def _infer(self, reply, text):
        self.store.extractor = lambda system, user: reply(
            {m.split("] ", 1)[1]: m[1:].split("]", 1)[0] for m in user.splitlines() if m.startswith("[")})
        return self.store.add(USER, [{"role": "user", "content": text}], infer=True)

    def test_infer_update_and_delete_never_overwrite_or_hard_delete(self):
        home = self.put("他住在台中")
        paint = self.put("他在學水彩")
        out = self._infer(lambda n: json.dumps({"memory": [
            {"event": "UPDATE", "id": n["他住在台中"], "text": "他搬到嘉義了"},
            {"event": "DELETE", "id": n["他在學水彩"]}]}, ensure_ascii=False), "我搬到嘉義了，水彩也不上了")
        self.assertEqual({r["event"] for r in out}, {"UPDATE", "DELETE"})
        self.assertEqual([v["memory"] for v in self.store.versions(home, [USER])], ["他住在台中", "他搬到嘉義了"])
        self.assertIsNotNone(self.raw(paint), "模型推斷的刪除只封存")
        self.assertEqual(self.raw(paint)["archived_by"], "infer")
        self.assertTrue(self.store.restore(paint, [USER]))


class HoldTest(StoreCase):
    def _add(self, text, role="user"):
        return self.store.add(USER, [{"role": role, "content": text}], metadata={"type": "user", "path": "dsh"})

    def test_attachment_and_quoted_lines_are_held(self):
        cases = {"【附件 menu.pdf】他喜歡拿鐵": "from_attachment",
                 "> 我下個月搬去台中\n> 真的假的": "from_forward"}
        with self.assertLogs("xl_mem_server", level="INFO") as logs:
            for text, reason in cases.items():
                out = self._add(text)
                self.assertEqual(out[0]["event"], "NONE")
                self.assertEqual(out[0]["held"], reason)
        self.assertEqual(self.store.list(USER), [])
        held = self.store.held_list()
        self.assertEqual(sorted(h["reason"] for h in held), sorted(cases.values()))
        joined = "\n".join(logs.output)
        self.assertIn("rule=attach", joined)
        for text in cases:
            self.assertNotIn(text.splitlines()[-1], joined, "紀錄只留規則名＋類型，不留內容")

    def test_his_own_words_are_saved(self):  # 不誤擋反例（≥3）：他自己說的照常直接記
        for text in ("他養了一隻柯基叫阿福", "他明天要寄附件給客戶", "他說想去花蓮玩", "他把個人網站做好了",
                     "他看了 https://example.com/phone 想換手機"):
            out = self._add(text)
            self.assertEqual(out[0]["event"], "ADD", text)
        self.assertEqual(len(self.store.list(USER)), 5)
        self.assertEqual(self.store.held_list(), [])

    def test_confirm_and_drop_held(self):
        self._add("【附件 menu.pdf】他喜歡拿鐵")
        self._add("【附件 phone.txt】他想換手機")
        first, second = sorted(self.store.held_list(), key=lambda h: h["id"])
        saved = self.store.confirm_held(first["id"], USER)
        self.assertEqual(saved["event"], "ADD")
        self.assertIn("拿鐵", self.store.get(saved["id"], [USER])["memory"])
        self.assertTrue(self.store.drop_held(second["id"]))
        self.assertEqual(self.store.held_list(), [])
        states = dict(self.store.db.execute("SELECT id, state FROM memory_pending"))
        self.assertEqual(states, {first["id"]: "kept", second["id"]: "dropped"}, "丟掉的不刪，只標 dropped")


class HttpTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.server = X.MemoryServer(self.store, {KEY: [USER]})
        self.url = self.server.start()

    def tearDown(self):
        self.server.stop()
        super().tearDown()

    def test_http_delete_archives(self):
        mid = self.put("他養了一隻柯基叫阿福")
        self.assertEqual(call(self.url, "DELETE", f"/memories/{mid}", key=KEY)[0], 200)
        self.assertEqual(call(self.url, "GET", f"/memories/{mid}", key=KEY)[0], 404)
        self.assertIsNotNone(self.raw(mid))

    def test_http_put_keeps_old_version(self):
        mid = self.put("他住在台中")
        self.assertEqual(call(self.url, "PUT", f"/memories/{mid}", {"text": "他搬到嘉義了"}, key=KEY)[0], 200)
        self.assertEqual([v["memory"] for v in self.store.versions(mid, [USER])], ["他住在台中", "他搬到嘉義了"])

    def test_http_infer_false_hold(self):
        status, body = call(self.url, "POST", "/memories", {
            "messages": [{"role": "user", "content": "【附件 a.pdf】他喜歡拿鐵"}], "user_id": USER, "infer": False},
            key=KEY)
        self.assertEqual(status, 200)
        self.assertEqual(body["results"][0]["held"], "from_attachment")


class BridgeStoreTest(unittest.TestCase):
    """line_xl_store：bridge 走 xl 時的入口（DELETE 帶 ?reason=）。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="i2-xlstore-"))
        self.s = line_xl_store.XlStore(self.dir / "xl.sqlite3")

    def tearDown(self):
        self.s.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_delete_reason_from_query(self):
        a = self.s.call("POST", "/api/v1/memories/add", {"content": "他喜歡綠茶", "type": "user", "path": "line/x"})
        b = self.s.call("POST", "/api/v1/memories/add", {"content": "他喜歡烏龍茶", "type": "user", "path": "line/x"})
        self.assertTrue(self.s.call("DELETE", f"/api/v1/memories/{a['id']}?reason=deleted%3Aconsolidate", None))
        self.assertTrue(self.s.call("DELETE", f"/api/v1/memories/{b['id']}?reason=deleted%3Apanel", None))
        raw = {r[0]: r[1] for r in self.s.store.db.execute("SELECT id, archived_by FROM memories")}
        self.assertEqual(raw, {a["id"]: "deleted:consolidate"})
        self.assertEqual(self.s.all(), [])
        self.assertEqual(self.s.count(), 1, "count 含封存列：不會因為全部封存就重新從 Open WebUI 搬一次")
        with self.assertRaises(line_xl_store.Missing):
            self.s.call("DELETE", f"/api/v1/memories/{a['id']}", None)

    def test_update_through_bridge_keeps_version(self):
        a = self.s.call("POST", "/api/v1/memories/add", {"content": "他住在台中", "type": "user", "path": "line/p"})
        self.s.call("POST", f"/api/v1/memories/{a['id']}/update", {"content": "他搬到嘉義了"})
        self.assertEqual([m["content"] for m in self.s.all()], ["他搬到嘉義了"])
        self.assertEqual([v["memory"] for v in self.s.store.versions(a["id"], [line_xl_store.USER])],
                         ["他住在台中", "他搬到嘉義了"])


class FakeWeb:
    """像 webui.WebUI：有 _xl_call（選 xl 時記憶讀寫走本機記憶庫）。"""

    def __init__(self):
        self.calls = []
        self.context = None

    async def _xl_call(self, method, path, body):  # 有這個方法＝會把記憶導到本機記憶庫的那種用戶端
        raise AssertionError("not used")

    async def call(self, method, path, json=None, **kwargs):
        self.calls.append((method, path))
        parts = [p for p in path.split("?")[0].split("/") if p]  # api v1 memories <id> update
        return {"id": parts[3] if len(parts) > 3 and parts[3] != "add" else "new"} if method != "DELETE" else True


class FakeStandbyWeb(FakeWeb):
    """另有自己記憶庫的用戶端：路徑不吃 ?reason=。"""
    _xl_call = None

    def __getattribute__(self, name):
        if name == "_xl_call":
            raise AttributeError(name)
        return super().__getattribute__(name)


class WriteTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="i2-write-"))
        self.ledger = sqlite3.connect(self.dir / "line.sqlite3")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self.ledger.close)
        self.addCleanup(setattr, line_memory, "SELF_LEDGER", line_memory.SELF_LEDGER)
        line_memory.SELF_LEDGER = self.ledger

    def _delete(self, web, label, path="line/preferences", reason=None):
        return asyncio.run(line_memory._write(web, None, "delete", {"type": "user", "path": path}, "m1",
                                              before="她說過的話", label=label, reason=reason))

    def test_delete_path_carries_reason(self):
        web = FakeWeb()
        self._delete(web, "consolidate")
        self._delete(web, "panel")
        self._delete(web, "panel", reason="invalid:panel")
        self.assertEqual([p for _m, p in web.calls], [
            "/api/v1/memories/m1?reason=deleted%3Aconsolidate", "/api/v1/memories/m1?reason=deleted%3Apanel",
            "/api/v1/memories/m1?reason=invalid%3Apanel"])

    def test_standby_client_never_gets_query(self):
        web = FakeStandbyWeb()
        self._delete(web, "consolidate")
        self.assertEqual([p for _m, p in web.calls], ["/api/v1/memories/m1"])

    def test_her_memory_change_goes_to_selfchange(self):
        web = FakeWeb()
        self._delete(web, "consolidate", path="line/self")
        asyncio.run(line_memory._write(web, None, "update", {"content": "新的", "type": "context", "path": "line/self"},
                                       "m2", before="舊的", label="review"))
        self._delete(web, "panel", path="line/self")
        self._delete(web, "consolidate", path="line/preferences")  # 他的記憶：不進她的改變帳
        rows = self.ledger.execute("SELECT system, item, actor, session FROM self_change_log ORDER BY id").fetchall()
        self.assertEqual(rows, [("selfmem", "m1", "program", "nightly"), ("selfmem", "m2", "program", "chat"),
                                ("selfmem", "m1", "him", "him")])
        self.assertEqual(SC.audit(self.ledger)["unlogged"], 0)

    def test_no_ledger_set_is_not_a_gate(self):
        line_memory.SELF_LEDGER = None
        web = FakeWeb()
        self.assertTrue(self._delete(web, "consolidate", path="line/self"))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    unittest.main()

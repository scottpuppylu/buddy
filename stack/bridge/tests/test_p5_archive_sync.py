"""Open WebUI 封存同步要把釘選、資料夾裡的對話都列進來，分頁要翻到底。

假 Open WebUI 照 v0.13.3 原始碼的行為（routers/chats.py get_session_user_chat_list ＋
models/chats.py get_chat_title_id_list_by_user_id）：
- /api/v1/chats/list 預設不列釘選（pinned）和資料夾裡（folder_id 不是空）的對話，
  要帶 include_pinned=true、include_folders=true 才會列；
- 有帶 page 時每頁固定 60 筆，skip=(page-1)*60，依 updated_at 新到舊、再依 id 排。
不連真的 Open WebUI，也不用真實對話。"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402

PAGE = 60  # v0.13.3：有帶 page 時 limit 固定 60
BASE = 1_780_000_000


def _flag(query, name):
    return (query.get(name) or ["false"])[0].lower() in ("true", "1", "yes")


class FakeOWUI:
    def __init__(self, chats, ignore_page=False):
        self.chats = {c["id"]: c for c in chats}
        self.ignore_page = ignore_page
        self.list_calls = []
        self.chat_calls = []
        self.fail = set()

    def add(self, cid, updated_at, pinned=False, folder_id=None, text=None):
        self.chats[cid] = {"id": cid, "updated_at": updated_at, "pinned": pinned, "folder_id": folder_id,
                           "text": text or f"假對話{cid}"}

    async def call(self, method, path, **_):
        assert method == "GET", (method, path)  # 封存同步只能讀，不能寫
        parts = urlsplit(path)
        if parts.path == "/api/v1/chats/list":
            query = parse_qs(parts.query)
            self.list_calls.append(path)
            rows = list(self.chats.values())
            if not _flag(query, "include_folders"):
                rows = [c for c in rows if c["folder_id"] is None]
            if not _flag(query, "include_pinned"):
                rows = [c for c in rows if not c["pinned"]]
            rows.sort(key=lambda c: (-c["updated_at"], c["id"]))
            if "page" in query and not self.ignore_page:
                page = int(query["page"][0])
                rows = rows[(page - 1) * PAGE:page * PAGE]
            elif self.ignore_page:
                rows = rows[:PAGE]
            return [{"id": c["id"], "title": c["id"], "updated_at": c["updated_at"],
                     "created_at": c["updated_at"]} for c in rows]
        if parts.path.startswith("/api/v1/chats/"):
            cid = parts.path.rsplit("/", 1)[1]
            self.chat_calls.append(cid)
            if cid in self.fail:
                raise httpx.ConnectError("假的連線失敗")
            c = self.chats[cid]
            return {"id": cid, "chat": {"history": {"messages": {
                f"{cid}-u": {"id": f"{cid}-u", "role": "user", "content": c["text"], "timestamp": c["updated_at"]},
                f"{cid}-a": {"id": f"{cid}-a", "role": "assistant", "content": "嗯嗯", "timestamp": c["updated_at"] + 1},
            }}}}
        raise AssertionError(path)


def chats(n, start=0):
    return [{"id": f"c{i:04d}", "updated_at": BASE - i, "pinned": False, "folder_id": None,
             "text": f"假對話c{i:04d}"} for i in range(start, start + n)]


class ArchiveSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)

    def sync(self, web):
        self.ctx._synced_at = 0
        asyncio.run(self.ctx._sync(web))

    def synced(self):
        return {row[0] for row in self.ctx.db.execute("SELECT chat_id FROM synced")}

    def archived_chats(self):
        return {row[0] for row in self.ctx.db.execute("SELECT DISTINCT chat_id FROM archive")}

    def test_pinned_chat_is_synced(self):
        web = FakeOWUI(chats(3))
        web.add("pin", BASE + 10, pinned=True, text="我把這段對話釘選了")
        self.sync(web)
        self.assertIn("pin", self.synced())
        self.assertIn("pin", self.archived_chats())
        self.assertEqual(len(self.ctx.search_archive("這段對話釘選")), 1)

    def test_folder_chat_is_synced(self):
        web = FakeOWUI(chats(3))
        web.add("fold", BASE - 100, folder_id="folder-1", text="我把這段對話收進資料夾")
        web.add("both", BASE - 200, pinned=True, folder_id="folder-2", text="又釘選又在資料夾")
        self.sync(web)
        self.assertTrue({"fold", "both"} <= self.synced())
        self.assertEqual(len(self.ctx.search_archive("收進資料夾")), 1)

    def test_list_request_asks_for_pinned_and_folders(self):
        web = FakeOWUI(chats(2))
        self.sync(web)
        query = parse_qs(urlsplit(web.list_calls[0]).query)
        self.assertTrue(_flag(query, "include_pinned"))
        self.assertTrue(_flag(query, "include_folders"))
        self.assertEqual(query["page"], ["1"])

    def test_exactly_one_full_page(self):
        web = FakeOWUI(chats(PAGE))
        self.sync(web)
        self.assertEqual(len(self.synced()), PAGE)
        # 第 1 頁剛好滿 60 筆，要再問第 2 頁（空的）才能確定沒有了；空頁就停，不再往下問
        pages = [parse_qs(urlsplit(p).query)["page"][0] for p in web.list_calls]
        self.assertEqual(pages, ["1", "2"])

    def test_multiple_pages_all_synced(self):
        web = FakeOWUI(chats(PAGE * 2 + 7))
        self.sync(web)
        self.assertEqual(len(self.synced()), PAGE * 2 + 7)

    def test_more_than_old_ten_page_cap(self):
        """舊版最多翻 10 頁（600 筆）；超過的舊對話以後也永遠補不到。"""
        web = FakeOWUI(chats(PAGE * 11 + 5))
        self.sync(web)
        self.assertEqual(len(self.synced()), PAGE * 11 + 5)

    def test_old_unsynced_chat_after_synced_page_is_found(self):
        """第 1 頁都同步過、第 2 頁有一筆以前沒同步到：舊版看到第 1 頁有舊資料就停，永遠補不到。"""
        web = FakeOWUI(chats(PAGE + 5))
        web.fail.add("c0062")
        self.sync(web)
        self.assertNotIn("c0062", self.synced())
        web.fail.clear()
        web.add("new", BASE + 50)  # 新對話：第 1 頁有新有舊
        self.sync(web)
        self.assertIn("c0062", self.synced())
        self.assertIn("new", self.synced())

    def test_unchanged_chats_not_refetched(self):
        web = FakeOWUI(chats(PAGE + 3))
        self.sync(web)
        web.chat_calls.clear()
        web.add("new", BASE + 50)
        self.sync(web)
        self.assertEqual(web.chat_calls, ["new"])

    def test_empty_list(self):
        web = FakeOWUI([])
        self.sync(web)
        self.assertEqual(self.synced(), set())
        self.assertEqual(len(web.list_calls), 1)
        self.assertEqual(web.chat_calls, [])
        self.assertIsNotNone(self.ctx._units)

    def test_server_ignoring_page_does_not_loop(self):
        """伺服器不理 page、每頁都回一樣的清單：不能一直翻下去。"""
        web = FakeOWUI(chats(PAGE), ignore_page=True)
        self.sync(web)
        self.assertEqual(len(self.synced()), PAGE)
        self.assertLessEqual(len(web.list_calls), 2)


if __name__ == "__main__":
    unittest.main()

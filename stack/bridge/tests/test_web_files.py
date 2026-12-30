"""電腦上的聊天頁傳圖和檔案：檔名和內容都當資料、跑不出該放的資料夾、不在瀏覽器裡打開；正常的檔都收。
真的收檔流程（app.discord_xl_media）、檔案倉、聊天頁；大腦是假的，全部在暫存裡。"""
import os
import sys
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app
import app_store
import first_setup
import guard_events
import line_chart
import line_ownlife
import transport
import web_chat
import web_pages
from test_app2b2_ours import png
from test_web_chat import HERE, Case, hers

PNG = png(40, 30)
HTML = b"<!doctype html><script>alert(document.domain)</script>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'


class Files(Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.root = Path(self.folder)
        old = dict(app.DISCORD)
        self.addCleanup(app.DISCORD.update, old)
        app.DISCORD.update(db=self.db, webui=None)
        app.PENDING_MEDIA.clear()
        self.addCleanup(app.PENDING_MEDIA.clear)
        for patch in (mock.patch.object(line_ownlife, "SHOT_DIR", str(self.root / "shots")), mock.patch.object(line_ownlife, "OWNER", lambda: self.owner)):
            patch.start()
            self.addCleanup(patch.stop)

    async def put(self, ident, name, data, mime="", headers=None):
        got = await self.http.post("/talk/put", content=data, headers=headers or {"x-panel-key": self.key, "origin": HERE, "x-id": ident, "x-type": mime,
                                                                                 "x-name": urllib.parse.quote(name)})
        return got.status_code, got.json()

    async def get(self, ident, **headers):
        return await self.http.post(f"/talk/file/{ident}", headers=headers or {"x-panel-key": self.key, "origin": HERE})

    def outside(self):
        """暫存資料夾裡，檔案倉和收件匣以外的檔（資料庫和鑰匙不算）。"""
        keep = {(self.root / name).resolve() for name in ("app-files", "inbox", "media", "shots", "outbox")}
        return [str(path) for path in self.root.rglob("*") if path.is_file() and not keep & set(path.resolve().parents) and "sqlite3" not in path.name]

    async def test_five_normal_files_get_to_her(self):
        """正常的檔：圖、帶空白和括號的中文檔名、程式碼、壓縮檔、副檔名大寫的 PDF。"""
        five = [("貓.png", PNG, "image/png"), ("報告 (最終版) v2.docx", b"PK\x03\x04" + b"d" * 500, ""), ("run.py", "print('嗨')\n".encode(), "text/x-python"),
                ("照片.zip", b"PK\x03\x04" + b"z" * 90, "application/zip"), ("帳單.PDF", b"%PDF-1.7 x", "application/pdf")]
        made = []
        for n, (name, data, mime) in enumerate(five):
            status, one = await self.put(f"ffff-000{n}", name, data, mime)
            self.assertEqual((status, one.get("name"), one.get("size")), (200, name, len(data)))
            made.append(one)
        self.assertEqual([one["kind"] for one in made], ["image", "file", "file", "file", "file"])
        self.assertEqual((made[0]["w"], made[0]["h"]), (40, 30))
        self.assertEqual((await self.ask("/talk/api/send", id="aaaa-1111", text="幫我看這些", files=[one["id"] for one in made])), (200, {"ok": True}))
        rows = await self.until(lambda rows: "好喔" in hers(rows))
        self.assertEqual((rows[0]["text"], [one["name"] for one in rows[0]["files"]]), ("幫我看這些", [name for name, _, _ in five]))
        call = self.brain.calls[0]
        self.assertIn("幫我看這些", str(call["prompt"]))
        given = [path for path in (self.root / "inbox").rglob("*") if path.is_file()]
        self.assertEqual(sorted(path.name for path in given), sorted(name for name, _, _ in five))
        self.assertEqual({path.name: path.read_bytes() for path in given}, {name: data for name, data, _ in five})
        for (name, data, _), one in zip(five, made):
            self.assertEqual((await self.get(one["id"])).content, data, name)
        self.assertEqual(self.outside(), [])

    async def test_bad_names_stay_inside(self):
        for n, name in enumerate(("../../../evil.exe", "..\\..\\Windows\\evil.dll", "C:\\Windows\\evil.bat", "/etc/passwd", "a\x00b\n.txt", "CON", "x" * 400 + ".txt",
                                  "<img src=x onerror=alert(1)>.png", "..", "")):
            status, one = await self.put(f"bbbb-00{n:02d}", name, b"data", "text/plain")
            self.assertEqual(status, 200, name)
            self.assertFalse(set('/\\:<>"|?*\n\x00') & set(one["name"]), one["name"])
            self.assertLessEqual(len(one["name"]), 200)
            self.assertEqual((await self.ask("/talk/api/send", id=f"cccc-00{n:02d}", text="看一下", files=[one["id"]]))[0], 200)
        await self.until(lambda rows: len(self.brain.calls) and not self.flying())
        self.assertEqual(self.outside(), [])
        for ident in ("..%2f..%2fline.sqlite3", "../line.sqlite3", "%2e%2e", "f_nothing", "line.sqlite3"):
            self.assertIn((await self.get(ident)).status_code, (404, 405), ident)
        self.assertEqual((await self.ask("/talk/api/send", id="dddd-1111", text="偷看", files=["../line.sqlite3"]))[0], 400)

    def flying(self):
        return self.db.execute("SELECT count(*) FROM jobs WHERE status='xl'").fetchone()[0]

    async def test_a_lying_type_is_never_opened_as_a_page(self):
        """說自己是圖的網頁、會跑程式的 SVG：當一般檔案存下來，不顯示、不打開。"""
        for n, (name, data, mime) in enumerate((("cat.png", HTML, "image/png"), ("a.svg", SVG, "image/svg+xml"), ("page.html", HTML, "text/html"),
                                                ("b.jpg", b"\xff\xd8" + HTML, "image/jpeg"))):
            _, one = await self.put(f"eeee-000{n}", name, data, mime)
            self.assertEqual(one["kind"], "file", name)
            got = await self.get(one["id"])
            self.assertEqual((got.content, got.headers["content-type"], got.headers["content-disposition"], got.headers["x-content-type-options"]),
                             (data, "application/octet-stream", "attachment", "nosniff"), name)
        _, one = await self.put("eeee-0009", "其實是圖.txt", PNG, "text/plain")       # 反過來：內容真的是圖就當圖
        self.assertEqual((one["kind"], (await self.get(one["id"])).headers["content-type"]), ("image", "image/png"))

    async def test_too_big_and_too_many(self):
        seen = []
        with mock.patch.object(guard_events, "note", lambda *a, **k: seen.append(a[0])), mock.patch.object(web_chat, "FILE_MAX", 1000):
            status, got = await self.put("aaaa-0001", "大.bin", b"x" * 1001)
            self.assertEqual((status, "太大了" in got["say"], seen), (400, True, ["app_too_large"]))
            self.assertEqual((await self.put("aaaa-0002", "剛好.bin", b"x" * 1000))[0], 200)
        self.assertEqual(web_chat.FILE_MAX, 20 * 1024 * 1024)
        self.assertEqual((await self.put("aaaa-0003", "空.txt", b""))[0], 400)
        ids = [(await self.put(f"aaab-000{n}", f"{n}.txt", b"%d" % n))[1]["id"] for n in range(9)]
        self.assertEqual((await self.ask("/talk/api/send", id="dddd-0001", text="", files=ids))[0], 400)
        self.assertEqual((await self.ask("/talk/api/send", id="dddd-0002", text="", files=ids[:8]))[0], 200)
        rows = await self.until(hers)
        self.assertIn("8 個", hers(rows)[0])                                          # 只傳檔沒說要做什麼：和手機 App 同一句
        self.assertEqual(self.brain.calls, [])

    async def test_same_doors_as_the_rest(self):
        good = {"x-panel-key": self.key, "origin": HERE, "x-id": "aaaa-0001", "x-name": "a.txt"}
        for headers, status in (({**good, "x-panel-key": "0" * 48}, 403), ({**good, "origin": "https://evil.example"}, 403), ({**good, "cf-ray": "1"}, 404)):
            self.assertEqual(await self.put("", "", b"x", headers=headers), (status, {}))
        self.assertEqual(self.db.execute("SELECT count(*) FROM app_blobs").fetchone()[0], 0)
        _, one = await self.put("aaaa-0001", "a.txt", b"x")
        self.assertEqual((await self.get(one["id"], origin=HERE)).status_code, 403)
        self.assertEqual((await self.http.get(f"/talk/file/{one['id']}")).status_code, 405)      # 貼網址打不開
        self.assertEqual((await self.put("aaaa-0001", "a.txt", b"x"))[1]["id"], one["id"])       # 斷線重傳還是同一個

    async def test_hers_are_shown_and_kept_after_restart(self):
        live = web_chat.RUN["live"]
        path = self.root / "outbox" / "圖.png"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(PNG)
        await live.show({"key": "k1", "rid": "r1"}, "畫好了", files=[str(path), {"name": "筆記.md", "mime": "text/markdown", "data": b"# hi"}])
        path.unlink()
        await self.live_off()
        self.live_on()
        rows = await self.rows()
        self.assertEqual([row["text"] for row in rows], ["畫好了", ""])
        self.assertEqual([(one["name"], one["kind"]) for one in rows[1]["files"]], [("圖.png", "image"), ("筆記.md", "file")])
        self.assertEqual((await self.get(rows[1]["files"][0]["id"])).content, PNG)

    async def test_what_she_brings_when_she_speaks_first(self):
        live = web_chat.RUN["live"]
        await live.tell(self.owner, "給你看", "reachout", "p1", (transport.Attachment("file", "", name="card.png", mime="image/png", data=PNG),))
        await live.tell(self.owner, "給你看", "reachout", "p1", (transport.Attachment("file", "", name="card.png", mime="image/png", data=PNG),))
        rows = await self.rows()
        self.assertEqual([(row["text"], len(row["files"])) for row in rows], [("給你看", 0), ("", 1)])
        self.assertEqual(rows[1]["files"][0]["kind"], "image")
        await live.tell(self.owner, "看這張 [[圖片：沒有.png]]", "reachout", "p2")
        last = (await self.rows())[-2:]
        self.assertEqual([row["text"] for row in last], ["看這張", "有 1 個檔案沒附上。"])

    async def test_a_file_from_her_folder_reaches_the_page(self):
        """她在回話時放進回傳資料夾的檔。"""
        def answer(turn):
            for folder in (self.root / "outbox").glob("*"):
                (folder / "計畫.md").write_text("# 計畫\n", encoding="utf-8")
            return "寫好了"
        self.answer = answer
        await self.send("aaaa-1111", "幫我寫計畫")
        rows = await self.until(lambda rows: any(row["files"] for row in rows if row["role"] == "her"))
        self.assertEqual([one["name"] for row in rows if row["role"] == "her" for one in row["files"]], ["計畫.md"])
        self.assertIn("寫好了", hers(rows))

    async def test_code_block_is_not_cut(self):
        text = "這樣寫：\n```python\nclass A:\n    def f(self):\n        return 1\n\n\nprint(A().f())\n```\n試試看"
        self.answer = lambda turn: text
        await self.send("aaaa-1111", "怎麼寫")
        rows = await self.until(lambda rows: any("試試看" in each for each in hers(rows)))
        block = [each for each in hers(rows) if "```" in each]
        self.assertEqual(len(block), 1)                                                # 整段在同一則裡，縮排一個空格都沒少
        self.assertIn("```python\nclass A:\n    def f(self):\n        return 1\n", block[0])
        code = "```\ndef f():\n    if True:\n\n        return 1\n```"                    # 這一頁本身：給什麼就存什麼
        await web_chat.RUN["live"].show({"key": "k1", "rid": "r1"}, code)
        self.assertEqual((await self.rows())[-1]["text"], code)

    async def test_old_files_are_cleaned_up(self):
        _, one = await self.put("aaaa-0001", "a.txt", b"x")
        store = web_chat.RUN["live"].store
        self.assertTrue(store.file(one["id"]))
        with self.db:
            self.db.execute("UPDATE app_blobs SET at=? WHERE id=?", (time.time() - 40 * 86400, one["id"]))
        store.purge()
        self.assertIsNone(store.file(one["id"]))
        self.assertEqual((await self.get(one["id"])).status_code, 404)

    async def test_page_only_shows_files_from_here(self):
        got = await self.http.get("/talk")
        policy = got.headers["content-security-policy"]
        self.assertIn("img-src blob:; media-src blob:;", policy)
        self.assertNotIn("http", policy)
        self.assertNotIn("img-src", (await self.http.get("/first")).headers["content-security-policy"])
        for bad in ("Notification", "new Audio", "window.open", "data:"):              # 不跳視窗、不播聲音、不要通知權限
            self.assertNotIn(bad, web_pages.TALK)


if __name__ == "__main__":
    unittest.main()

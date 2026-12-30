"""給手機端測試用的假伺服器。只聽 127.0.0.1，不連任何東西，資料放暫存資料夾、關掉就沒了。

門口、收件匣、配對、加密都是真的（app_gateway、app_inbox、app_crypto、xl_app），只有腦是假的。
用法見 APP1_PROTOCOL.md「假伺服器」。
"""
import argparse
import asyncio
import contextlib
import io
import json
import logging
import os
import secrets
import struct
import sys
import tempfile
import time
import wave
import zlib
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import app_crypto  # noqa: E402
import app_cards  # noqa: E402
import app_gateway  # noqa: E402
import app_home  # noqa: E402
import app_inbox  # noqa: E402
import app_store  # noqa: E402
import discord_media  # noqa: E402
import line_authz  # noqa: E402
import line_feedback  # noqa: E402
import line_menu  # noqa: E402
import line_panels  # noqa: E402
import line_schedule  # noqa: E402
import transport  # noqa: E402
import ui_discord  # noqa: E402
import xl_app  # noqa: E402
import xl_sqlite  # noqa: E402
from tests.app1_fake_pages import Pages  # noqa: E402
from tests.app1_fake_room import CAPS, STEPS, Room  # noqa: E402
from tests.app1_fake_work import CAPS as WORK_CAPS, Work  # noqa: E402

OWNER = "owner-for-test"
HER = ({"state": "idle", "mood": "有點想睡", "doing": "", "text": "有點想睡", "face": "sleepy"},
       {"state": "thinking", "mood": "有點想睡", "doing": "", "text": "正在想怎麼回你", "face": "calm"},
       {"state": "working", "mood": "專心", "doing": "在整理資料", "text": "在整理資料", "face": "calm"},
       {"state": "out", "mood": "開心", "doing": "在滑脆", "text": "在滑脆", "face": "happy"},
       {"state": "asleep", "mood": "", "doing": "", "text": "睡著了", "face": ""})


def flex(title, lines=(), buttons=()):
    """假卡片，和正式的一樣是 LINE 卡片的樣子（由 app_cards 轉）。"""
    return {"type": "flex", "altText": title, "contents": {
        "type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": [
            {"type": "text", "text": title, "weight": "bold"}, *({"type": "text", "text": line} for line in lines)]},
        "footer": {"type": "box", "layout": "vertical", "contents": [
            {"type": "button", "action": action} for action in buttons]}}}


def every_button():
    """各種按鈕各一顆，加一顆手機不認得的（要略過，其他照樣顯示）。還沒有代號，照 app_cards 的樣子。"""
    return {"title": "各種按鈕", "footer": "最下面的小字", "sections": [
        {"title": "會說一句話", "lines": ["按了等於他自己說這句"], "actions": [
            {"type": "say", "label": "再說一次", "do": "再說一次"}, {"type": "choice", "label": "選這個", "do": "選這個"}]},
        {"title": "會做一件事", "lines": ["第二顆會先問一次", "第四顆現在不能按"], "actions": [
            {"type": "command", "label": "顯示一句結果", "do": "/fake note"},
            {"type": "command", "label": "取消", "style": "danger", "confirm": "要取消嗎？", "do": "/fake note"},
            {"type": "command", "label": "換一張卡", "do": "/ui remind"},
            {"type": "command", "label": "不能按", "state": "off", "do": "/fake note"},
            {"type": "command", "label": "可以一直按", "again": True, "do": "/fake count"}]},
        {"title": "要填或要選", "lines": [], "actions": [
            {"type": "input", "label": "寫一句", "title": "寫一句", "hint": "最多 20 字", "max": 20, "multiline": False, "do": "/fake echo "},
            {"type": "select", "label": "選一個", "options": [
                {"label": "甲", "do": "/fake echo 甲"}, {"label": "乙", "do": "/fake echo 乙", "chosen": True}]}]},
        {"title": "會去別的地方", "lines": [], "actions": [
            {"type": "link", "label": "開網頁", "url": "https://example.com/"},
            {"type": "open", "label": "控制台", "view": "console"},
            {"type": "from_the_future", "label": "手機不認得這顆", "do": "/fake note"}]}]}


def fake_apk(folder):
    """1.3 MB 的假安裝檔（三塊），只用來試下載和核對。"""
    path = Path(folder) / "fake.apk"
    path.write_bytes(os.urandom(1024) * 1300)
    return path


def png(wide=640, high=480):
    """一塊一塊顏色的圖。"""
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    rows = [b"\0" + b"".join(bytes((x // 80 * 30 % 256, y // 60 * 30 % 256, 160)) for x in range(wide)) for y in range(high)]
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", wide, high, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


def beep(seconds=2, rate=8000):
    """一聲嗶（wav：假伺服器不帶轉檔工具，正式的是 m4a）。"""
    out = io.BytesIO()
    with wave.open(out, "wb") as sound:
        sound.setparams((1, 2, rate, 0, "NONE", ""))
        sound.writeframes(b"".join(struct.pack("<h", 6000 if n // 10 % 2 else -6000) for n in range(rate * seconds)))
    return out.getvalue()


class FakeBrain:
    """說什麼就回兩則；幾個關鍵字會觸發不同情況。"""

    def __init__(self, db, delay=1.0, apk=None, folder=None):
        """folder：放他傳的、她送的檔；沒給就不能傳檔（和還沒接好的電腦一樣）。db 要是 xl_sqlite.connect 開的才能給。"""
        db.row_factory = xl_sqlite.sqlite3.Row
        line_schedule.init(db)
        self.db, self.mood, self.old, self.gateway = db, 0, False, None
        self.seen, self.said, self.working, self.delay = set(), [], 0, delay
        self.standby = self.work_on = False
        self.home = app_home.Home(db, {"owner": lambda: OWNER})
        self.tasks = set()
        self.inbox = app_inbox.Inbox(db)
        self.xl = xl_app.XlApp(self.inbox, lambda: OWNER, self.submit, typing=lambda: self.working > 0,
                               status=lambda: {"brain": "ok", "queue": self.working, "version": "fake"},
                               standby_on=lambda _sender: self.standby, view=self.view, direct=self.direct,
                               react=self.reacted, touch=self.touched, facts=self.told, her=lambda: HER[self.mood], apk=lambda: apk,
                               store=app_store.Store(db, folder) if folder else None,
                               extras=(*(("voice", "link_preview", "map") if folder else ()), *CAPS, *WORK_CAPS))
        self.pages, self.count, files = Pages(self.inbox), 0, self.xl.blob_get
        self.room = Room(self.inbox, self.xl.widget)
        self.work = Work(self.pages._photo, self.submit)
        self.xl.asks = {**self.pages.asks, **self.room.asks, **self.work.asks}
        if folder:  # 正式的電腦還沒做小圖；這裡聊天的圖都帶一張，讓手機先試
            plain = self.xl.store.shown

            def shown(row):
                file = plain(row)
                small = file["w"] and png(max(1, file["w"] // 4), max(1, file["h"] // 4))
                return {**file, **(self.pages.thumb(small) if small else {})}
            self.xl.store.shown = shown

        async def blob_get(body):  # 月曆的假照片；其他照舊
            return self.pages.blob(body.get("id")) or await files(body)
        self.xl.blob_get = blob_get
        self.shaky, self.puts, put = False, 0, self.xl.blob_put

        async def blob_put(body):  # 傳「傳到一半斷掉」以後，兩次有一次不收
            self.puts += self.shaky
            return xl_app.fail("busy") if self.shaky and self.puts % 2 else await put(body)
        self.xl.blob_put = blob_put
        self.notes = []  # 她會知道的事實（表情、摸、打開 App），測試看這裡

    def submit(self, event_id, text, _at_ms):
        if event_id in self.seen:
            return "ok"
        if text == "忙":
            return "busy"
        if text.startswith(discord_media.MEDIA_PREFIX):
            media = json.loads(text[len(discord_media.MEDIA_PREFIX):])
            text = "/fake files " + json.dumps([media["items"], media["caption"]], ensure_ascii=False)
        if text.startswith("\x01") and not text.startswith(line_authz.APPROVE_PREFIX):
            kind, words = ui_discord.parse_modal_job(text)
            text = f"/fake modal {kind} {words}"
        self.seen.add(event_id)
        self.said.append(text)
        self.working += 1
        self.later(self.answer(event_id, text))
        return "ok"

    def later(self, work):
        task = asyncio.get_running_loop().create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # --- 電腦端直接組的 ---
    def view(self, name):
        if name == "console":
            card = app_cards.console("現在：小星可以用")
            if self.inbox.all_can("page"):  # 手機說它開得了 App 自己的畫面才放
                card["sections"].append({"title": "更多", "lines": [], "actions": [
                    {"type": "open", "label": label, "view": "page:" + page} for label, page in (
                        ("設定頁", "panel"), ("記憶設定", "panel/mem"), ("她的小日記", "diary"), ("我們的月曆", "calendar"))]})
            return card
        if name == "menu":
            return app_cards.menu(line_menu.main_menu_card())
        if name == "status":
            now = HER[self.mood]
            return app_cards.status(ui_discord.status_embed({
                "mood": {"emoji": "🙂", "headline": now["mood"] or "平常", "level_text": "一點點", "since": "10 分鐘前開始"},
                "lights": [{"name": "大腦", "text": "正常", "level": "ok"}], "facts": [("現在", now["text"])], "checked": "12:00"}))
        if name == "computer":
            return {"title": "電腦和桌寵", "footer": "", "sections": [{"title": "", "lines": ["桌寵開著"], "actions": [
                {"type": "command", "label": "關掉桌寵", "do": "con:pet-off"}]}]}
        return None  # 其他的走指令

    async def direct(self, do):
        await asyncio.sleep(self.delay)
        if do.startswith(app_cards.REMIND):  # 「改」用真的那一支，改的是假的提醒
            return await self.home.direct(do)
        return f"好，{'顯卡讓出來了' if do == 'con:gpu-game' else '切好了'}。"

    def reacted(self, key, found, emoji, on):
        self.notes.append(("react", found["role"], emoji, on))

    def touched(self, part, kind, n, at, what=""):
        self.notes.append(("touch", part, kind, n, *([what] if what else [])))
        return self.room.say(part, kind, what)

    def told(self, items):
        self.notes.append(("facts", [item["kind"] for item in items]))
        self.notes += [("quiet", item["until"]) for item in items if item["kind"] == "quiet"]

    async def command(self, event_id, text):
        """指令層：回 LINE 卡片或字，和正式的一樣交給 XlApp.answer。"""
        head, _, rest = text.partition(" ")
        if head == line_menu.MENU_PANEL:
            body = line_menu.main_menu_card()
        elif head == line_menu.UI_PANEL:
            if not self.db.execute("SELECT count(*) FROM reminders").fetchone()[0]:
                for n, what in enumerate(("倒垃圾", "繳電話費")):
                    now = line_schedule.now_taipei()
                    line_schedule.store(self.db, "app", OWNER, what, now + timedelta(hours=n + 1), "none", now)
            body = await line_panels.handle(self.db, None, "app", OWNER, text)
        elif head == line_menu.MEMORY_PANEL:
            body = line_menu.memory_card(3, 1, 1, 1, ["他喜歡貓", "他在學做麵包"])
        elif head == line_menu.DSH_PANEL:
            self.work_on = {"on": True, "off": False}.get(rest, self.work_on)
            body = line_menu.dsh_card(True, self.work_on, None, "假的")
        elif head == line_menu.NEW_CHAT:
            body = "好，開新對話了。"
        elif head == line_feedback.COMMAND:
            said, actions = line_feedback.handle(self.db, OWNER, text)
            body = {"type": "text", "text": said, "quickReply": {"items": [{"action": action} for action in actions]}}
        elif text.startswith("/fake echo "):
            body = f"收到「{text[11:]}」。"
        elif text.startswith("/fake modal "):
            kind, _, said = text[12:].partition(" ")
            if kind == "remind":  # 每填一次多一個
                now = line_schedule.now_taipei()
                line_schedule.store(self.db, "app", OWNER, said, now + timedelta(hours=3), "none", now)
            body = f"記好了：{said}"
        elif text.startswith("/fake files "):
            items, caption = json.loads(text[12:])
            lost = [item["name"] for item in items if not self.xl.store.file(item["file"])]
            body = f"收到 {len(items)} 個檔案：" + "、".join(f"{item['name']}（{item['size']:,} 位元組）" for item in items)
            body += f"。你說「{caption}」" if caption else "。"
            body += f"但是 {'、'.join(lost)} 打不開。" if lost else ""
        elif text == "/fake count":
            self.count += 1
            body = f"第 {self.count} 次。"
        else:
            body = "做好了。" if head == "/fake" else flex("假的卡", [f"正式的電腦這裡會是「{text}」的卡。"],
                                                      [line_menu.postback("回主選單", line_menu.MENU_PANEL)])
        said = body if isinstance(body, str) else transport.card_parts(body)[0]
        await self.xl.answer({"event_id": event_id, "key": "cmd:" + event_id}, body, said)

    async def special(self, event_id, text):
        """手機設定頁、歷史那幾頁的關鍵字。做了回 True。"""
        job, mine = {"event_id": event_id, "key": event_id + ":0"}, "self:" + event_id.removeprefix(xl_app.TAP)
        if text == "選項":
            await self.xl.send(job, "晚餐你想吃哪個？", actions=[
                {"type": "choice", "label": word, "do": word} for word in ("拉麵", "咖哩", "你決定")])
        elif text == "建議":
            feedback = line_feedback.record(self.db, OWNER, text, "這樣可以嗎")
            await self.xl.send(job, "這樣可以嗎？", actions=[
                {"type": "say", "label": "講詳細一點", "do": "講詳細一點"}, {"type": "say", "label": "重查一次", "do": "重查一次"},
                *line_feedback.buttons(feedback)])
        elif text == "卡片":
            card = every_button()
            await self.xl.send(job, app_cards.text_of(card), card=card)
        elif text == "處理":
            first = await self.xl.send(job, "我想一下…")
            await asyncio.sleep(self.delay * 3)
            await self.xl.send({**job, "key": event_id + ":1"}, "想好了，答案是 42。", edit=first.last)
        elif text == "收回":
            first = await self.xl.send(job, "啊這句我說錯了")
            await asyncio.sleep(self.delay * 3)
            self.xl.retract(first.last)
        elif text == "表情":
            self.xl.her_react(mine, "😂")
        elif text == "引用":
            await self.xl.send(job, "你說這句喔", quote=mine)
        elif text == "系統":
            self.xl.proactive("sys:" + event_id, "備份做好了。", "notice", room="system")
        elif text == "日常":
            self.xl.proactive("day:" + event_id, "今天看到一隻很胖的貓，拍不到。", room="daily")
        elif text == "狀態":
            self.mood = (self.mood + 1) % len(HER)
            self.xl.presence()
        elif text == "舊電腦":
            self.old = not self.old
            if self.gateway:
                self.gateway.new_ops = not self.old
            await self.xl.send(job, "現在是舊電腦。" if self.old else "換回新電腦了。")
        elif text in ("圖片", "圖表"):
            await self.xl.send(job, "你看這個", files=[{"name": "貓.png" if text == "圖片" else "chart.png", "mime": "image/png",
                                                    "data": png(), "kind": "chart" if text == "圖表" else None}])
        elif text == "檔案":
            await self.xl.send(job, "整理好了，在這裡。", files=[
                {"name": "報告.pdf", "mime": "application/pdf", "data": os.urandom(1200 * 1024)}, self.note_file()])
        elif text == "少一個檔":
            await self.xl.send(job, "", files=[self.note_file(), None])
        elif text == "語音":
            await self.xl.send(job, "那我用說的。")
            await asyncio.sleep(self.delay)
            await self.xl.send({**job, "key": event_id + ":voice"}, "", files=[
                {"name": "voice.wav", "mime": "audio/wav", "data": beep(), "kind": "voice", "secs": 2}])
        elif text == "長答案":
            for part, line in enumerate(("這件事分兩邊看。", "先說結論：可以。", "完整的我放在檔案裡。")):
                await self.xl.send({**job, "key": f"{event_id}:{part}", "part": part, "total": 3}, line)
            await self.xl.send({**job, "key": event_id + ":doc"}, "", files=[
                {"name": "answer.md", "mime": "text/markdown", "data": ("# 完整的答案\n\n" + "很長的一段。" * 800).encode()}])
        elif text in ("網址", "網址沒圖", "網址抓不到"):
            sent = await self.xl.send(job, "你看這篇 https://example.com/cat 好好笑")
            await asyncio.sleep(self.delay)
            if text != "網址抓不到":
                image = (await self.xl.keep(event_id + ":thumb", [{"name": "cover.png", "mime": "image/png", "data": png()}])
                         if text == "網址" else [])
                self.xl.link_card(sent.last, "https://example.com/cat", "一隻貓坐在鋼琴上", "新聞網",
                                  "牠不肯下來。" if image else "", image[0]["id"] if image else None)
        elif text == "地圖":
            await self.xl.send(job, "那家在巷子裡，不太好找", place={"q": "台北市中正區重慶南路一段122號", "label": "總統府旁邊那家"})
        elif text == "檔案過期":
            sent = await self.xl.keep(event_id + ":0", [self.note_file()])
            os.remove(self.xl.store.path(sent[0]["id"]))
            self.inbox.put(event_id + ":files", "", files=sent, request_id=event_id)
        elif text == "動作":
            await self.xl.send({**job, "act": self.room.act()}, "好，做給你看。")
        elif text == "舊動作":
            self.inbox.put(event_id + ":0", "這句是一小時前說的。", at=self.xl.clock() - 3600, request_id=event_id, act=self.room.act())
        elif text == "做事":
            await self.xl.send({**job, "total": 2}, "好，我看一下。")
            await asyncio.sleep(self.delay)
            await self.xl.send({**job, "key": event_id + ":1", "part": 1, "total": 2, "steps": STEPS}, "改好了，你開來看看。")
        elif text == "派幫手":
            self.work.start(event_id, "幫我比較三台除濕機")
            await self.xl.send({**job, "total": 2}, "好，我找兩個幫手一起查。")
            await asyncio.sleep(self.delay * 20)
            self.work.finish(event_id)
            await self.xl.send({**job, "key": event_id + ":1", "part": 1, "total": 2, "steps": ["上網查", "整理"]}, "查好了。")
        elif text in ("明信片", "明信片沒圖"):
            card = self.work.write("路上看到這個，想給你看。", "滑脆看到的", (90, 180, 140) if text == "明信片" else None)
            self.xl.proactive("postcard:" + card["id"], card["text"], files=[card["image"]] if card["image"] else [],
                              extra={"postcard": {"id": card["id"], "about": card["about"]}})
        elif text == "先不要記":  # 真的要按設定頁或電腦聊天頁那一顆；這裡打字代替
            self.standby = not self.standby
            await self.xl.send(job, "好，從現在開始這段先不記。" if self.standby else "關掉了，接下來照常記。")
        elif text == "傳到一半斷掉":
            self.shaky = not self.shaky
            await self.xl.send(job, "現在傳檔會斷斷續續。" if self.shaky else "好了，恢復正常。")
        else:
            return False
        return True

    @staticmethod
    def note_file():
        return {"name": "筆記.txt", "mime": "text/plain", "data": "這是筆記。\n".encode()}

    async def answer(self, event_id, text):
        try:
            await asyncio.sleep(self.delay if not event_id.startswith(xl_app.VIEW) else 0)
            if text.startswith("/"):
                return await self.command(event_id, text)
            if await self.special(event_id, text):
                return None
            actions = ()
            if text.startswith(line_authz.APPROVE_PREFIX):
                done = line_authz.take_approval(OWNER, text)
                parts = ["好，做完了。"] if done else [line_authz.APPROVAL_GONE]
            elif text == "按鈕":
                parts, actions = ["我要動這個檔，可以嗎？"], (self.offer(),)
            elif text == "長文":
                parts = ["這是一段很長的話。" * 600]
            elif text == "主動":
                parts = ["等一下找你。"]
                self.later(self.reach_out(event_id))
            elif text == "換網址":
                now = self.inbox.address() or {"url": "http://127.0.0.1:1"}
                other = now["url"].replace("127.0.0.1", "10.0.2.2") if "127.0.0.1" in now["url"] else \
                    now["url"].replace("10.0.2.2", "127.0.0.1")
                self.inbox.set_address(other)
                parts = ["換好了。"]
            else:
                parts = [f"你說「{text[:50]}」", "我聽到了。"]
            for part, line in enumerate(parts):
                last = part == len(parts) - 1
                await self.xl.send({"event_id": event_id, "key": f"{event_id}:{part}", "part": part,
                                    "total": len(parts)}, line, actions=actions if last else ())
                await asyncio.sleep(self.delay)
        finally:
            self.working -= 1

    async def reach_out(self, event_id):
        await asyncio.sleep(self.delay * 5)
        self.xl.proactive("out:" + event_id, "剛剛看到一隻很胖的貓")

    @staticmethod
    def offer(minutes=10):
        token = secrets.token_hex(4)
        items = [("改檔案", "test.txt")]
        line_authz.PENDING[OWNER] = {"token": token, "items": items, "turn": None, "expires": time.time() + minutes * 60}
        return line_authz.button(token, items)


async def run(args):
    with tempfile.TemporaryDirectory(prefix="app1-fake-") as folder, \
            contextlib.closing(xl_sqlite.connect(Path(folder) / "fake.sqlite3")) as db:
        apk = args.apk or fake_apk(folder)
        brain = FakeBrain(db, apk=apk, folder=Path(folder) / "files")
        if not args.apk:
            brain.xl.files.version = lambda _path: ("9.9.9", 9999)
        whole = brain.xl.status

        async def status():
            now = await whole()
            return {name: now[name] for name in ("brain", "queue", "version")} if brain.old else now
        brain.xl.status = status
        brain.inbox.set_address(f"http://127.0.0.1:{args.port}")
        devices = app_crypto.Devices(Path(folder) / "devices.json", wrap=lambda key: key, unwrap=lambda key: key)
        gateway = app_gateway.Gateway(devices, brain.inbox, brain.xl)
        gateway.apk_path, gateway.allow_http, brain.gateway = args.apk, True, gateway
        server = asyncio.create_task(app_gateway.serve(gateway, args.port, args.port + 1))
        print(f"門口 http://127.0.0.1:{args.port}　配對頁 http://127.0.0.1:{args.port + 1}/", flush=True)
        phones, renew = 0, 0
        while not server.done():
            if len(devices.ids()) != phones:
                phones, renew = len(devices.ids()), time.time() + 15  # 用掉了；留 15 秒給手機重送配對
            if args.pair_file and time.time() >= renew:
                link, until = devices.start_pairing([f"http://127.0.0.1:{args.port}"])
                args.pair_file.write_text(link, encoding="utf-8")
                renew = until - 5
            await asyncio.sleep(1)
        await server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=15964)
    parser.add_argument("--pair-file", type=Path, help="把還能用的配對連結寫到這個檔（測試用的假金鑰）")
    parser.add_argument("--apk", help="安裝檔：配對頁的下載 QR 和 App 內更新用（不給就用假檔試下載）")
    os.environ.setdefault("GUARD_EVENTS_LOG", "off")
    logging.basicConfig(level=logging.INFO)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()

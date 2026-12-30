"""Discord 接到大腦 xl-host 的薄轉接層（通道半邊）。

Discord 的一般訊息不給舊 worker 回，一律交給 xl-host（127.0.0.1:15950）：
  收：Gateway.accept → app.enqueue(route=…) 照樣過所有收件關卡，
      存成 jobs.status='xl'（舊 worker 不撿；last_heard／reachout 看 received_at，所以一樣算他剛說過話）→
      forward()：附件先照舊路徑下載（語音轉文字、message.txt 讀回文字），檔案搬到 runtime\\xl-host\\inbox\\<id>\\，
      再 POST /receive。xl-host 排滿回 429 → 直接回「我手上排太多了，等一下再傳」。
      xl-host 沒開（連不上）→ 先像真人回一句「等我一下」（一次斷線只說一次），這則排著（jobs.status='xlhold'），
      大腦回來後照他傳的順序一則一則交過去。

      - 擬人節奏開著（discord_rp_timing）：同一個頻道一則一則來，先等他講完、看他在打字多等（reply_pacing.gather，
        和舊路徑同一份；status='xl' 那幾則併成一則），第一則照「讀完＋打完」的時間才送（transport.Humane.turn）。
      - 每輪附一段【現場】附註給大腦（xl-host 放在他的話前面）：這輪從 Discord 來（xl_scene.channel_line）、
        上一輪被打斷沒講完的話（reply_pacing.turn_note）、回傳檔資料夾（discord_media.outbox_note）。
      - #設定 打的一般的話也交給大腦回（指令照舊留在舊路徑），回覆照短回覆清掉。
  送：pump() 長輪詢 GET /outbox?channel=discord，一次一個泡泡：送出、回報 ack（只有真的送到才算 ok）。
      等太久先送「處理中…」（dc_interim_after 秒），第一個泡泡直接改進那一則；👍👎 只掛在最後一個泡泡；
      xl-host 給幾個泡泡就送幾個（BUBBLE_FUSE 保險）、unknown 的那一則不重送，後面還沒送的交給重試。
      泡泡之間打「輸入中」照字數等一下（discord_pace*，transport.pace_gap）；他在送到一半又傳了、
      「被打斷」開著 → 剩下的不送，留到下一輪讓她自然帶上（ack result="carried"，reply_pacing.carry_put）；
      引用他那則（quote_reply）、最後一則不留「輸入中」（discord_rp_typing_clean）照設定；
      她放進回傳檔資料夾的檔案附在最後一個泡泡（discord_media.collect_outbox）。
      確定沒送出去的（not_sent）交給 discord_outbox 重試（不另開一套重試）。
  /outbox 的 closed：結束了但沒有泡泡的（不說話、被併進別則）→ 停「輸入中…」、刪掉「處理中…」。

抄誰：
- 長輪詢＋ack 的形狀：dsh-wechat-bridge-enhanced（MIT，jidesann）host.js 的 /outbox?wait、/outbox/ack（已抄）。
- 送失敗才交給重試佇列、unknown 那一則不重送：discord_outbox（自己的）。
- 「處理中…」先送再改：舊路徑 app.discord_interim（自己的）。

"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import shutil
import sqlite3
import time
import types
from pathlib import Path

import httpx

import discord_media
import discord_outbox
import discord_routes
import line_authz  # 改動閘門（授權碼、〔待確認動作〕、「✅ 照這樣做」）和舊路徑同一套
import line_deliver
import line_feedback
import pet_ask as pet_ask_rules  # 〔選項：…〕、泡泡上的按鈕
import reply_pacing
import transport
import ui_discord
import xl_host
import xl_voice
import xl_work

LOG = logging.getLogger("line.xl_channel")
CHANNEL = "discord"  # 沒指定通道時的預設；App 用同一個類別、channel="app"
MEDIA_PREFIX = "\x01media "
INBOX = xl_host.ROOT / "runtime" / "xl-host" / "inbox"
INBOX_KEEP = 86400        # 附件留一天（她之後的回合還可能想再看一次）
OPEN_CAP = 300            # 一則交出去最多 5 分鐘還算「在回」（續打「輸入中…」用）
POLL_WAIT = 20
IDLE = 5.0                # 還沒有主人、沒有在回的：每 5 秒看一次
BACKOFF = 10.0            # xl-host 連不上：10 秒後再試（不刷 log）
WATCH_EVERY = 1.0
WAITS_KEEP = 50           # 等他講完的時間記幾則（正常一交出去就拿走）
EARLY_LEAD = 3.5          # 還剩這麼多秒就等完時，先請 xl-host 找記憶（平常找一次 2.3 秒、慢的 3.2 秒；太早開始，他再補一句就白找）
TITLE = "私人助理・Discord"
HOLD_LINE = "等我一下下，晚點回你～"  # 大腦連不上時像真人說一聲（不提技術），這則排著
HOLD_STATUS = "xlhold"   # 排著等大腦回來的（bridge 重開時 app.mark_interrupted 補「剛剛電腦重開」那句）
# 交辦、深查也交大腦（按鈕的輸入框／按鈕後的下一句、/dsh <工作>、深查句子）
INTENTS = ("task", "deep")
ONE_BRAIN_COMMANDS = ("dsh_work", "deep_question")  # xl_commands 表裡交大腦的兩條（其他指令照舊留舊路徑）
TASK_NOTE = ("【交辦】他把這件事當成工作交給你（「交辦工作」按鈕或 /dsh）：用你的電腦工具實際做完，"
             "再用你自己的話照實說做了什麼、結果怎樣；做不到或卡住就說卡在哪，不要說成做完了。")
DEEP_NOTES = {  # 深查照舊在背景跑（報告直接傳到這個頻道）；這一輪她用自己的話說現在的狀況
    "started": "【深查】他要深入研究：「{question}」。深查已經在背景開始了（另一組研究流程，通常 10 到 20 分鐘），"
               "報告做完會直接傳到這個頻道，這一輪你不用自己查。用你自己的話跟他說一聲就好。",
    "busy": "【深查】他要深入研究：「{question}」。但上一份深查還在跑，這題這次沒有開始；跟他說等那份好了再問一次。",
    "stopped": "【深查】他要深入研究：「{question}」。這個月的花費到上限了，深查先不開始，"
               "這題沒有開始；照實跟他說。",
    "off": "【深查】他要深入研究：「{question}」。深度研究目前是關的（很耗 token），這題沒有開始；"
           "跟他說要用的話傳 /deep on 開啟。",
    "failed": "【深查】他要深入研究：「{question}」。深查這次沒能開始；照實跟他說，晚點可以再問一次。",
}
DEEP_LINE_NOTE = "（系統原本那句，參考就好，不用照念：{line}）"


def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def rid_of(event_id, channel=CHANNEL) -> str:
    return f"{xl_host.REQUEST_PREFIX}{channel}-{xl_host.safe_id(event_id, 90)}"


class HostDown(Exception):
    """xl-host 連不上（沒開、正在重開）。"""


def host_down(exc) -> bool:
    """這個錯誤是不是「大腦暫時不在」（連不上、連線斷、5xx）：是就排著等它回來；其他（4xx、程式錯）就回一句失敗。"""
    if isinstance(exc, (HostDown, httpx.TransportError, OSError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response is None or exc.response.status_code >= 500
    return False


# ---------- 怎麼連 xl-host ----------
class HttpHost:
    """正式用：HTTP 到 127.0.0.1:15950，帶 host-token（只讀檔，不印、不建）。"""

    def __init__(self, http=None, *, url=None, token_path=None):
        self.http = http
        self.url = (url or f"http://127.0.0.1:{xl_host.DEFAULT_PORT}").rstrip("/")
        self.token_path = Path(token_path) if token_path else xl_host.TOKEN_PATH
        self._paced = {}  # 泡泡的鍵 → 送它之前刻意等了幾秒（跟著回報一起帶去計時）

    def _headers(self):
        try:
            token = self.token_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise HostDown("no_token") from exc
        return {"Authorization": f"Bearer {token}"}

    async def _call(self, method, path, *, body=None, params=None, timeout=10.0):
        client = self.http or httpx.AsyncClient()
        try:
            response = await client.request(method, self.url + path, json=body, params=params,
                                            headers=self._headers(), timeout=timeout)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise HostDown(type(exc).__name__) from exc
        finally:
            if self.http is None:
                await client.aclose()
        if response.status_code == 429:
            raise xl_host.QueueFull("queue_full")
        response.raise_for_status()
        return response.json()

    async def receive(self, event):
        return await self._call("POST", "/receive", body=event)

    async def early(self, body):
        """還在等他講完，請 xl-host 先找記憶。"""
        return await self._call("POST", "/early", body=body, timeout=3.0)

    async def take(self, wait):
        data = await self._call("GET", "/outbox", params={"channel": CHANNEL, "wait": wait}, timeout=wait + 10)
        return data.get("items") or [], data.get("closed") or []

    async def ack(self, key, ok, result=None, ids=None):
        body = {"key": key, "ok": ok, "result": result}
        if ids:
            body["ids"] = list(ids)  # Discord 回的訊息 id（交辦工作拿到 id 才算 done）
        waited = self._paced.pop(key, None)
        if waited:
            body["paced"] = waited
        data = await self._call("POST", "/outbox/ack", body=body)
        return (data.get("results") or [{}])[0]

    def paced(self, key, seconds):
        self._paced[key] = round(seconds, 3)

    async def rotate(self, base=xl_host.MAIN_SESSION):
        return await self._call("POST", "/rotate", body={"base": base})

    async def wake(self, body, timeout=2400.0):
        """等得比一輪醒來（1800 秒）加排隊（xl_host.WAKE_QUEUE_WAIT）久。閒時醒來大腦可能跑好幾分鐘；和聊天同一段、要排在他的訊息後面，逾時再放寬。"""
        return await self._call("POST", "/wake", body=body, timeout=timeout)

    async def tasks(self):
        """他交代的事，正在做和排著的。"""
        return (await self._call("POST", "/tasks", body={}))["items"]

    async def stop_task(self, rid, helper=""):
        return (await self._call("POST", "/tasks", body={"stop": rid, "helper": helper}))["was"]

    async def take_channel(self, channel, wait):
        """拿某個入口（桌寵 "pet"）的泡泡；回 (items, closed)，和 take 一樣。"""
        data = await self._call("GET", "/outbox", params={"channel": channel, "wait": wait}, timeout=wait + 10)
        return data.get("items") or [], data.get("closed") or []


class LocalHost:
    """測試（和同一個行程裡起 Host 時）用：直接叫 xl_host.Host，放到執行緒去跑（它會等）。"""

    def __init__(self, host):
        self.host, self._paced = host, {}

    def paced(self, key, seconds):
        self._paced[key] = round(seconds, 3)

    async def receive(self, event):
        return await asyncio.to_thread(self.host.receive, event)

    async def early(self, body):
        return await asyncio.to_thread(self.host.look_early, body)

    async def take(self, wait):
        items = await asyncio.to_thread(self.host.take, CHANNEL, wait)
        return items, self.host.take_closed(CHANNEL)

    async def ack(self, key, ok, result=None, ids=None):
        waited = self._paced.pop(key, None)
        return await asyncio.to_thread(self.host.ack, key, ok, result, ids, **({"paced": waited} if waited else {}))

    async def rotate(self, base=xl_host.MAIN_SESSION):
        return self.host.rotate(base)

    async def wake(self, body, timeout=2400.0):
        return await asyncio.to_thread(self.host.wake, body)

    async def tasks(self):
        return await asyncio.to_thread(self.host.tasks.list)

    async def stop_task(self, rid, helper=""):
        return await asyncio.to_thread(self.host.tasks.stop, rid, helper)

    async def take_channel(self, channel, wait):
        items = await asyncio.to_thread(self.host.take, channel, wait)
        return items, self.host.take_closed(channel)


# ---------- 薄轉接層 ----------
class XlChannel:
    """hooks（app 給）：send(job, text, actions=, files=, edit=[, humane=]) 送一個泡泡（回 Delivered／False／raise）；
    media(job, prompt) 收附件（回 {"text","files"} 或 {"reply"}）；pending(sender) 拿走暫存的附件；
    hold(db, channel, sender, text) 存暫存區；
    fast(prompt) 快速道判斷；owner() 主人 principal；delete(address, message_id) 刪「處理中…」；
    gap(address, text, pace, budget, since, state) 泡泡之間的「輸入中＋等一下」；
    outbox：回傳檔資料夾的根目錄（None＝不開資料夾）；scene：每輪附【現場】附註（測試可關）。
    deep(job, question) 開深查；notice(job, text) #設定 通知。
    act_note(sender)：他在電腦前時給她的桌寵動作附註（不能動就回空）；perform(sender, act)：照她選的動（背景做）；
    pet_ask(sender, text, items, code, link)：要他核准的事同時放上桌寵泡泡，回有沒有真的放上去（放上去這則就不出聲）；
    voice(job, text)：把這一輪的話念成一則語音訊息送出，回有沒有送到；
    shots(rid, files)：這一輪附了檔案時叫一次（app 把圖留一份，回完話記成她的筆記）。"""

    def __init__(self, db, host, *, send, media=None, hold=None, fast=None, owner=None, delete=None,
                 pending=None, clock=time.time, monotonic=time.monotonic, inbox=None, sleep=asyncio.sleep,
                 gap=None, outbox=None, scene=True, deep=None, notice=None, react=None, shots=None,
                 act_note=None, perform=None, pet_ask=None, voice=None, channel=CHANNEL):
        self.channel = channel  # jobs 表、/outbox、note_out、「他在等的下一句」都照這個通道分開
        self.shots, self.act_note, self.perform = shots, act_note, perform
        self.pet_ask, self.voice = pet_ask, voice
        self._voice_lost = {}  # {主人: True}：上次語音沒送成，下一則告訴她一次
        self.speaking = set()  # 正在合成、還沒送的語音（背景工作）
        self.looking = set()   # 正在請 xl-host 先找記憶的（背景工作）
        self.waits = {}        # event_id → 等他講完那一段的時間（_gather 記，交給 xl-host 計時）
        self.db, self.host = db, host
        self.deep, self.notice, self.react = deep, notice, react
        self.send, self.media, self.hold, self.fast, self.pending = send, media, hold, fast, pending
        self.owner, self.delete, self.gap = owner, delete, gap
        self.clock, self.monotonic, self.sleep = clock, monotonic, sleep
        self.inbox = Path(inbox) if inbox is not None else INBOX
        self.outbox = outbox or None  # 資料夾，或回資料夾的函式（每輪問一次：工作資料夾在設定頁改得動）
        self.scene = scene
        self.jobs = {}        # request_id → 這一輪（event_id、sender、reply、text、interim、texts、lock…）
        self.stats = {"forwarded": 0, "held": 0, "replayed": 0, "merged": 0, "carried": 0, "files": 0,
                      "queue_full": 0, "sent": 0, "not_sent": 0, "unknown": 0, "interim": 0, "closed": 0,
                      "deep_started": 0, "deep_busy": 0, "deep_stopped": 0, "deep_off": 0, "deep_failed": 0,
                      "task_notice": 0, "voice_sent": 0, "voice_failed": 0}
        self._swept = 0.0
        self._last = None     # 上一次 send 的回傳（Delivered：「處理中…」要拿訊息 ID）
        self._lanes = {}      # 頻道 ID → asyncio.Lock：同一個頻道一則一則交（等他講完、排隊重送都照順序）
        self.gathered = set()  # 等他講完時併成一則的那一則 event_id（輪到它時不再等一次）
        self.held = []        # 大腦連不上時排著的（照順序）
        self._said = set()    # 這次斷線已經說過「等我一下」的頻道
        self._next_try = 0.0  # 排著的下次什麼時候再試（monotonic）
        self._listed = {}     # 她最近一張待確認清單那個泡泡的字（sender → 文字；他「回覆」別則說好就不算）
        self._intents = {}    # 交辦／深查那則被併進後面那則時，意圖跟著交給後面那則（event_id → 意圖）

    # --- 收 ---
    def route(self, sender, prompt, reply="") -> bool:
        """app.enqueue 問：這則要不要交給收發站。指令、內部標記（附件除外）、快速道都不要。

        交辦（「交辦工作」輸入框、按鈕後的下一句、/dsh <工作>）和深查（「深度研究」輸入框、
        按鈕後的下一句、「幫我深查 …」、/deep <問題>）也交大腦；其他輸入框（記住、提醒…）照舊。
        留在舊 worker 的只剩指令層（存一筆、設提醒…確定性的動作）；指令層沒接住的話
        （例如到價查不到代號、認不得的斜線句子），舊 worker 不自己聊，交回這裡（app.discord_handoff → forward）。"""
        text = str(prompt or "")
        if text.startswith(MEDIA_PREFIX):
            return True
        if text.startswith(ui_discord.MODAL_JOB):
            return ui_discord.parse_modal_job(text)[0] in INTENTS
        if line_authz.is_approval(text):  # 「✅ 照這樣做」交給大腦做（她自己知道做了什麼）
            return True
        if text.startswith("\x01"):  # 其他內部標記
            return False
        if self.fast is not None and self.fast(text):
            return False
        if line_feedback.is_command(text):
            return False
        return self._ours(sender, text, self.channel)

    @staticmethod
    def _ours(sender, text, channel=CHANNEL) -> bool:
        """指令表（C1～）認得的句子（不是斜線開頭的也算：「記住：…」「我的提醒」「取消提醒 2」）、
        或按了記住／提醒…按鈕正在等下一句時，都留在舊路徑——那邊有執行器。查不出來也留舊路徑。
        在等下一句的是交辦或深查 → 交大腦（取消字、改打斜線指令照舊）；
        /dsh <工作>、深查句子 → 交大腦（她自己有電腦工具；深查照舊在背景跑）。"""
        try:
            import line_menu  # noqa: PLC0415
            import xl_commands  # noqa: PLC0415
            text = text.strip()
            action = line_menu.peek_pending(channel, sender)
            if action:
                if text in line_menu.CANCEL_WORDS or text.startswith("/"):
                    return False
                return action in INTENTS
            command = xl_commands.match(text)
            if command is not None and command.id in ONE_BRAIN_COMMANDS:
                return True
            if not line_deliver.plain_text(text):
                return False
            return command is None or command.kind == xl_commands.BRAIN
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_channel command check failed (%s); keep old path", type(exc).__name__)
            return False

    def is_open(self, event_id) -> bool:
        """Gateway 續打「輸入中…」用：這則交給收發站了、還沒回完（最多 OPEN_CAP 秒）。"""
        job = self.jobs.get(rid_of(event_id, self.channel))
        return job is not None and not job.get("held") and self.monotonic() - job["opened"] < OPEN_CAP

    def _move_files(self, event_id, files):
        """附件從舊路徑的暫存區搬到 runtime\\xl-host\\inbox\\<id>\\（她用檔案工具讀；檔名過濾過）。"""
        folder = self.inbox / xl_host.safe_id(event_id, 60)
        out = []
        for index, item in enumerate(files or ()):
            source = str((item or {}).get("path") or "")
            if not source or not os.path.isfile(source):
                continue
            name = discord_media.safe_name(item.get("name") or f"file-{index + 1}")  # 中文檔名和副檔名都留著：她的工具靠副檔名認檔
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / name
            if target.exists():
                target = folder / f"{index + 1}-{name}"
            try:
                shutil.move(source, target)
            except OSError as exc:
                LOG.warning("xl_channel attachment move failed (%s)", type(exc).__name__)
                continue
            out.append({"name": str(item.get("name") or name)[:120], "mime": str(item.get("mime") or "")[:80],
                        "path": str(target)})
        return out

    async def forward(self, job):
        """job：{event_id, sender, prompt, reply, received_at}（剛存成 status='xl' 的那列）。"""
        rid = rid_of(job["event_id"], self.channel)
        state = {**job, "rid": rid, "opened": self.monotonic(), "interim": None, "first": False, "texts": [],
                 "text": "", "lock": asyncio.Lock(), "submitted": False}
        self.jobs[rid] = state
        lane = self._lanes.setdefault(str(job.get("reply") or ""), asyncio.Lock())
        async with lane:  # 同一個頻道一則一則交（asyncio.Lock 先來先拿），順序不亂
            return await self._forward(state)

    async def _forward(self, state):
        job = state
        text, files, extra = str(job["prompt"] or ""), [], ""
        typed, pasted = self._typed(state), ""  # 丟檔案要他自己打的字：按選項、帶附件的不算
        grant = None  # (他自己說的原文, 來源, 按了照這樣做的清單)
        try:
            if self._status(job["event_id"]) == "merged":  # 前一則等他講完時，這則已經併進去了
                return self._absorbed(state)
            intent = self._intents.pop(str(job["event_id"]), None)
            if line_authz.is_approval(text):  # 「✅ 照這樣做」：同一個人、碼對、沒過期才算，用過就作廢
                items = line_authz.take_approval(job["sender"], text, db=self.db)
                if not items:
                    await self._direct(state, line_authz.APPROVAL_GONE)
                    return "reply"
                topic, items = line_authz.split_deep(items)
                if topic:  # 他按了她列的深查：這裡開始，她這一輪只跟他說一聲
                    intent, state["topic"] = "deep", topic
                    xl_work.settled(self.db, job["sender"], [(line_authz.DEEP, topic)])
                text = line_authz.approved_task(items) if items else f"我按了「✅ 照這樣做」：深查「{topic}」"
                grant = (text, "approve", items) if items else ("", "text", None)
            elif text.startswith(ui_discord.MODAL_JOB):  # 「交辦工作」「深度研究」輸入框填的字
                intent, text = ui_discord.parse_modal_job(text)
                typed = True  # 輸入框裡的字是他打的
                if intent not in INTENTS:
                    await self._fail(state)
                    return "error"
            elif text.startswith(MEDIA_PREFIX):
                got = await self.media(job, text) if self.media else {"reply": "這個附件我現在收不了，請再傳一次。"}
                if "reply" in got:  # 下載失敗、附件太大…：照舊路徑那句直接回，不叫大腦
                    await self._direct(state, got["reply"])
                    return "reply"
                text = got.get("text") or ""
                state["spoken"] = got.get("source") == "voice"  # 他傳語音來：預設也用語音回
                extra = str(got.get("note") or "")  # 只給她這一輪看的事實（例如語音沒聽清楚），不進封存
                grant = (str(text if got.get("raw") is None else got["raw"]), str(got.get("source") or "text"), None)
                pasted, rest = line_deliver.paste_file_text(got.get("files") or ())
                if pasted:  # 保險：舊路徑那邊已經讀回文字了，這裡只是不讓 message.txt 當成檔案
                    text = f"{text}\n\n{pasted}" if text else pasted
                files = self._move_files(job["event_id"], rest)
            else:
                intent = intent or self._take_pending(job["sender"], text, self.channel)  # 按了交辦／深查在等這句
                row = await self._gather(state)
                if row is not None:
                    if str(row["event_id"]) != str(job["event_id"]):
                        if intent:  # 交辦的第一行併進後面那則：意圖跟著過去
                            self._intents[str(row["event_id"])] = intent
                        return self._absorbed(state)  # 這則併進後面那則了（由那則交給大腦）
                    text = str(row["prompt"] or text)
                if self.pending is not None:  # 之前只傳附件（暫存著），這句就是指示 → 一起交給大腦
                    files = self._move_files(job["event_id"], self.pending(job["sender"]))
            if grant is None:
                grant = (text, "text", None)
            assent = None if intent or files or grant[2] else self._assent(state)
            state["said"] = {"typed": typed, "files": bool(files or pasted)}
            text, note = await self._intent(state, intent, text)
            state["text"] = text
            state["quote"] = self._quote(state, text)
            event = {"channel": self.channel, "chat": str(job["reply"]), "sender": str(job["sender"]),
                     "message_id": str(job["event_id"]), "text": text, "attachments": files}
            hint = self._hint(state, text, "\n".join(x for x in (extra, note, *self._voice_facts(state)) if x))
            if hint:
                event["hint"] = hint
            authz = self._authz(state, *grant, assent=assent)
            if authz:
                event["authz"] = authz
            now = self.clock()
            event["times"] = self.waits.pop(str(state["event_id"]), None) or {
                "received": self._since(state) or now, "last_in": self._since(state) or now, "gathered": now, "held": 0.0, "parts": 1}
            state["event"] = event
            if files and self.shots is not None:  # 他傳的圖：留一份，回完話她讀圖記成自己的筆記（xl_after shared）
                try:
                    self.shots(state["rid"], files)
                except Exception as exc:  # noqa: BLE001 - 只是加分，不能擋回話
                    LOG.warning("xl_channel shots skipped (%s)", type(exc).__name__)
            if self.held:  # 前面還有排著等大腦回來的：照順序排在後面
                return await self._hold(state)
            return await self._submit(state)
        except Exception as exc:  # noqa: BLE001 - 這一則不能卡住整個 Gateway
            LOG.warning("xl_channel forward failed (%s)", type(exc).__name__)
            await self._fail(state)
            return "error"

    def _typed(self, state) -> bool:
        """這則是他自己打的字（Discord 訊息的 event_id 是 m＋訊息 ID），不是按鈕、輸入框或系統事件。"""
        return str(state.get("event_id") or "").startswith("m")

    def _mark(self, address):
        """這個頻道收到第幾則了。"""
        return transport.DISCORD_COUNT.get(address)

    def _assent(self, state):
        """這則要是整則同意（「好」），對的是哪裡的哪張清單。她寫的選項按鈕、他用「回覆」指著別則的不算。"""
        if not self._typed(state) or self._points_elsewhere(state):
            return None
        address = str(state["reply"])
        return {"where": f"{self.channel}:{address}", "mark": self._mark(address),
                "at": self._since(state) or None}

    def _points_elsewhere(self, state) -> bool:
        """他這則用「回覆」指著清單以外的訊息（discord_human.HumanChannel 知道引用）。"""
        return False

    def _authz(self, state, raw, source, approved, assent=None):
        """state["said"]：這一則是不是他打的、有沒有帶附件（丟檔案用，line_authz.his_words）。
        大腦每輪都有電腦工具，所以每輪都照舊路徑 answer_dsh_files 那一套
        開一個授權碼：只看他這一則自己說的原文（A 級＝動作和目標都講清楚；其他＝B 級／無，只能讀）。
        回 {"block", "tail"} 交給 xl-host 包在這一輪最前面和最後面；閘門關著回 None（和舊路徑一樣）。"""
        authz, state["authz_level"] = line_authz.turn_grant(self.db, state["sender"], raw, source, approved,
                                                            assent=assent, channel=self.channel, **state.get("said") or {})
        return authz

    async def _submit(self, state):
        """交給 xl-host。連不上就排著（說一聲「等我一下」）；排滿回那一句。"""
        try:
            result = await self.host.receive(state["event"])
        except xl_host.QueueFull:
            self.stats["queue_full"] += 1
            await self._direct(state, xl_host.QUEUE_FULL_LINE)  #
            return "queue_full"
        except Exception as exc:  # noqa: BLE001
            if not host_down(exc):
                LOG.warning("xl-host refused the message (%s)", type(exc).__name__)
                await self._fail(state)
                return "error"
            LOG.warning("xl-host unreachable (%s); holding this message until it is back", type(exc).__name__)
            return await self._hold(state)
        if state.get("held"):
            state["held"], state["opened"] = False, self.monotonic()
            self._set_status(state, "xl", HOLD_STATUS)
            self.stats["replayed"] += 1
        state["submitted"] = True
        if result.get("duplicate"):
            if result.get("closed"):  # xl-host 說這一輪早就回完了 → 這邊也收尾（job 標 done、停輸入中）
                await self.close(state["rid"])
            return "duplicate"
        self.stats["forwarded"] += 1
        return "forwarded"

    async def _hold(self, state):
        """這次斷線每個頻道只說一次「等我一下」。
        大腦回來後 flush_held 照順序一則一則交過去。"""
        if not state.get("held"):
            state["held"] = True
            state["interim_tried"] = True  # 排著的不送「處理中…」
            self.held.append(state)
            self.stats["held"] += 1
            self._set_status(state, HOLD_STATUS, "xl")
            transport.typing_stop(state["event_id"])
            if not self._next_try:
                self._next_try = self.monotonic() + BACKOFF
        address = str(state["reply"])
        if address not in self._said:
            self._said.add(address)
            job = {"reply": state["reply"], "sender": state["sender"], "received_at": state.get("received_at"),
                   "event_id": state["event_id"]}
            try:
                await self.send(job, HOLD_LINE)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("xl_channel hold line failed (%s)", type(exc).__name__)
        return "held"

    async def flush_held(self, force=False):
        """排著的照順序交給大腦；第一則還是連不上就停（BACKOFF 秒後再試）。回交出去幾則。"""
        if not self.held or (not force and self.monotonic() < self._next_try):
            return 0
        done = 0
        while self.held:
            state = self.held[0]
            if state["rid"] not in self.jobs:  # 已經結束（例如 bridge 這邊收掉了）
                self.held.pop(0)
                continue
            lane = self._lanes.setdefault(str(state.get("reply") or ""), asyncio.Lock())
            async with lane:
                outcome = await self._submit(state)
            if outcome == "held":  # 還是不在
                self._next_try = self.monotonic() + BACKOFF
                return done
            self.held.pop(0)
            done += 1
        self._next_try = 0.0
        self._said.clear()  # 回來了：下次再斷線再說一次
        return done

    async def _fail(self, state):
        """不是連不上、是這則本身交不出去（xl-host 拒收、程式錯）：回一句失敗的話，這一輪結束（不掉單）。"""
        kind = "media" if str(state.get("prompt") or "").startswith(MEDIA_PREFIX) else "write"
        await self._direct(state, line_deliver.failure_text(kind, retry_hint=False))

    def _absorbed(self, state):
        self.stats["merged"] += 1
        self.jobs.pop(state["rid"], None)
        transport.typing_stop(state["event_id"])
        return "merged"

    def _status(self, event_id):
        try:
            row = self.db.execute("SELECT status FROM jobs WHERE channel=? AND event_id=?",
                                  (self.channel, str(event_id))).fetchone()
        except (sqlite3.Error, AttributeError):
            return None
        return row[0] if row else None

    def _row(self, event_id):
        try:
            return self.db.execute("SELECT rowid AS rid, * FROM jobs WHERE channel=? AND event_id=?",
                                   (self.channel, str(event_id))).fetchone()
        except (sqlite3.Error, AttributeError):
            return None

    def _set_status(self, state, status, was):
        try:
            with self.db:
                self.db.execute("UPDATE jobs SET status=? WHERE channel=? AND event_id=? AND status=?",
                                (status, self.channel, str(state["event_id"]), was))
        except (sqlite3.Error, AttributeError) as exc:
            LOG.warning("xl_channel status mark failed (%s)", type(exc).__name__)

    def _settings_room(self, state) -> bool:
        try:
            settings = discord_routes.channel_of(self.db, state["sender"], "settings")
        except Exception:  # noqa: BLE001
            return False
        return bool(settings) and str(state.get("reply") or "") == str(settings)

    def _chat(self, state, text) -> bool:
        """舊路徑 humane_plan 的同一套條件：一般聊天的純文字（不是按鈕、不是 #設定、不是快速道）才照擬人節奏。"""
        if not self._typed(state) or not line_deliver.plain_text(text):
            return False
        if self.fast is not None and self.fast(text):
            return False
        if self._settings_room(state):
            return False
        return True

    async def _gather(self, state):
        """擬人節奏開著（discord_rp_timing）：等他講完，接著傳的幾則併成一則（reply_pacing.gather，舊路徑同一份）。
        回要交給大腦的那一列（可能是後面那則）；沒開、不適用回 None。"""
        event_id = str(state["event_id"])
        if event_id in self.gathered:  # 前一則等完、併進這則了：直接用併好的文字
            self.gathered.discard(event_id)
            return self._row(event_id)
        if self.held or not self._chat(state, state.get("prompt")):
            return None
        plan = reply_pacing.plan(self.db, self.channel, state["sender"])
        row = self._row(event_id) if plan is not None else None
        if row is None or row["status"] != "xl":
            return None
        state["gathering"] = True
        began, seen = self.clock(), []
        look = self._look_early(state)

        def watch(rows, left):
            seen[:] = rows
            if look is not None:
                look(rows, left)
        try:
            final = await reply_pacing.gather(self.db, row, self.fast or (lambda _text: False), plan,
                                              sleep=self.sleep, clock=self.clock, status="xl",
                                              watch=watch)
        finally:
            state["gathering"] = False
        now = self.clock()
        self.waits[str(final["event_id"])] = {"received": float(row["received_at"]), "last_in": float(final["received_at"]),
                                              "gathered": now, "held": round(now - began, 3), "parts": max(1, len(seen))}
        while len(self.waits) > WAITS_KEEP:
            self.waits.pop(next(iter(self.waits)))
        if str(final["event_id"]) != event_id:
            self.gathered.add(str(final["event_id"]))
        return final

    def _look_early(self, state):
        """等他講完的時候先請 xl-host 找記憶：現在收到哪幾則、快等完了才開口；他補一句就用全部的話再說一次。
        在背景說，說不到就算了：等完照平常那樣找。她還在回上一則（busy）就下一次再問。"""
        early = getattr(self.host, "early", None)
        if early is None:
            return None
        told = {"ids": None}

        async def tell(ids, text):
            try:
                got = await early({"channel": self.channel, "chat": str(state["reply"]), "sender": str(state["sender"]),
                                 "message_id": ids[-1], "text": text, "turn": ids[0]})
            except Exception as exc:  # noqa: BLE001 - 只是先跑
                LOG.info("xl_channel early look skipped (%s)", type(exc).__name__)
                return
            if isinstance(got, dict) and got.get("state") == "busy" and told["ids"] == ids:
                told["ids"] = None

        def watch(rows, left):
            ids = tuple(str(row["event_id"]) for row in rows)
            text = reply_pacing.joined(rows)
            if left > EARLY_LEAD or ids == told["ids"] or not text.strip():
                return
            told["ids"] = ids
            task = asyncio.get_running_loop().create_task(tell(ids, text))
            self.looking.add(task)
            task.add_done_callback(self.looking.discard)
        return watch

    def _quote(self, state, text) -> str:
        """引用他那一則（quote_reply 開著才擲，MaiBot 的公式；舊路徑 humane_for 同一套）。"""
        event_id = str(state.get("event_id") or "")
        if not event_id[1:].isdecimal() or not self._chat(state, text):
            return ""
        row = self._row(event_id)
        if row is None:
            return ""
        return event_id[1:] if reply_pacing.should_quote(self.db, row) else ""

    @staticmethod
    def _take_pending(sender, text, channel=CHANNEL):
        """按了「交辦工作」／「深度研究」、正在等下一句 → 拿走（舊路徑 process_turn 的 pop_pending），
        回 "task"／"deep"。別的按鈕在等的不動（那些句子 route 已經留在舊路徑）；取消字、斜線指令也不動。"""
        try:
            import line_menu  # noqa: PLC0415
            text = str(text or "").strip()
            if text in line_menu.CANCEL_WORDS or text.startswith("/"):
                return None
            if line_menu.peek_pending(channel, sender) not in INTENTS:
                return None
            action = line_menu.pop_pending(channel, sender)
            return action if action in INTENTS else None
        except Exception as exc:  # noqa: BLE001
            LOG.info("xl_channel pending check skipped (%s)", type(exc).__name__)
            return None

    async def _intent(self, state, intent, text):
        """這一輪是交辦還是深查。回 (交給大腦的文字, 給大腦的【交辦】／【深查】附註)。
        intent：按鈕來的（輸入框、按鈕後的下一句、他按了她列的深查）；None 就看是不是指令（/dsh <工作>、/deep <問題>）。
        交辦：她自己用電腦工具做（一個大腦），做完照實說；檔案放回傳檔資料夾（附回）；做完 #設定 補一則。
        深查：照舊路徑開背景深查（報告直接送這個頻道），她只用自己的話說現在的狀況。
        他用講的（「幫我查一下除濕機哪種省電」）由她聽懂：先問他一次，他按了才開始。"""
        import research  # noqa: PLC0415
        import xl_commands  # noqa: PLC0415
        stripped = str(text or "").strip()
        question = state.pop("topic", None) or stripped
        if intent is None:
            command = xl_commands.match(stripped)
            if command is not None and command.id == "dsh_work":
                intent, text = "task", xl_commands.strip_work_prefix(stripped)
            elif command is not None and command.id == "deep_question":
                question = research.parse_trigger(stripped)
                if question:
                    intent = "deep"
        if intent == "task":
            state["intent"] = "task"
            return text, TASK_NOTE
        if intent != "deep":
            return text, ""
        job = {"event_id": state["event_id"], "sender": state["sender"], "reply": state["reply"],
               "received_at": state.get("received_at")}
        try:
            result = await self.deep(job, question) if self.deep is not None else {"status": "failed"}
        except Exception as exc:  # noqa: BLE001 - 開不了：照實讓她說
            LOG.warning("xl_channel deep start failed (%s)", type(exc).__name__)
            result = {"status": "failed"}
        status = str((result or {}).get("status") or "failed")
        status = status if status in DEEP_NOTES else "failed"
        state["intent"] = "deep"
        state["deep"] = status
        self.stats["deep_" + status] += 1
        note = DEEP_NOTES[status].format(question=_clip(question, 200))
        line = str((result or {}).get("line") or "").strip()
        if line and status != "started":
            note += DEEP_LINE_NOTE.format(line=_clip(line, 300))
        return text, note

    def _voice_facts(self, state):
        """他傳語音來、這則會念出來 → 先讓她知道；上次語音沒送成 → 告訴她一次。"""
        sender = str(state["sender"])
        try:
            if self._voice_lost.pop(sender, None):
                yield xl_voice.NOT_MADE
            if (state.get("spoken") and self.voice is not None and xl_voice.allowed(self.db, sender)
                    and xl_voice.room_left(self.db, sender)):
                yield xl_voice.WILL_SPEAK
        except Exception as exc:  # noqa: BLE001 - 少帶事實也要照常回話
            LOG.warning("xl_channel voice facts skipped (%s)", type(exc).__name__)

    def _hint(self, state, text, note="") -> str:
        """【現場】附註（xl-host 放在他的話前面，不進換代便條）：這輪從 Discord 來、被打斷沒講完的話、回傳檔資料夾。
"""
        if not self.scene:
            return note
        parts = []
        try:
            import xl_scene  # noqa: PLC0415
            parts.append(xl_scene.channel_line(self.channel, "owner"))
        except Exception as exc:  # noqa: BLE001
            LOG.info("xl_channel channel line skipped (%s)", type(exc).__name__)
        try:  # 被打斷沒講完的（carry）、偶爾只回一兩個字：和舊路徑 chat_reply 同一個 turn_note
            turn = reply_pacing.turn_note(self.channel, state["sender"])
            if turn:
                parts.append(turn)
        except Exception as exc:  # noqa: BLE001
            LOG.info("xl_channel turn note skipped (%s)", type(exc).__name__)
        if self.outbox is not None:
            try:
                folder = discord_media.new_outbox(self.outbox() if callable(self.outbox) else self.outbox)
                state["outbox"] = folder
                parts.append(discord_media.outbox_note(folder))
            except OSError as exc:
                LOG.warning("xl_channel outbox not created (%s)", type(exc).__name__)
        parts.append(note)
        return "\n".join(part for part in parts if part)


    async def _task_done(self, state, work=None):
        """交辦的工作回完了 → #設定 補一則「她回你了，結果在原本的頻道」（舊路徑 work_one 的 DSH_DONE）。
做一半／沒做成／還沒定論就照實說，不說做完了。
        每一輪只發一次；通知失敗不影響答案。"""
        if self.notice is None or state.get("noticed"):
            return
        state["noticed"] = True
        text = xl_work.notice_text(work) or discord_routes.DSH_DONE
        try:
            await self.notice({"reply": state["reply"], "sender": state["sender"], "event_id": state["event_id"],
                               "received_at": state.get("received_at")}, text)
            self.stats["task_notice"] += 1
        except Exception as exc:  # noqa: BLE001
            LOG.info("xl_channel task notice skipped (%s)", type(exc).__name__)

    def _done(self, state):
        self.jobs.pop(state["rid"], None)
        transport.typing_stop(state["event_id"])
        folder = state.pop("outbox", None)
        if folder is not None:  # 沒用到的回傳檔資料夾：整個刪掉，裡面的不送
            discord_media.drop_outbox(folder)
        try:
            with self.db:
                self.db.execute("UPDATE jobs SET status='done', prompt=NULL, reply=NULL "
                                "WHERE channel=? AND event_id=? AND status IN ('xl', ?)",
                                (self.channel, str(state["event_id"]), HOLD_STATUS))
        except sqlite3.Error as exc:
            LOG.warning("xl_channel done mark failed (%s)", type(exc).__name__)

    async def _direct(self, state, text):
        """不經過大腦的一句（下載失敗、排滿）：直接送，這一輪結束。"""
        transport.typing_stop(state["event_id"])
        job = {"reply": state["reply"], "sender": state["sender"], "received_at": state.get("received_at"),
               "event_id": state["event_id"]}
        try:
            await self.send(job, text)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_channel direct reply failed (%s)", type(exc).__name__)
        self._done(state)

    # --- 送 ---
    def _job_extra(self, item, state):
        """交給 send 的 job 還要多帶什麼（Discord 不用）。"""
        return {}

    async def deliver(self, item):
        """一個泡泡：送出 → 回報。回傳 ack 的狀態。"""
        state = self.jobs.get(item["request_id"])
        job = {"reply": item["target"], "sender": item.get("sender") or (state or {}).get("sender"),
               "received_at": item.get("received_at") or self.clock(),
               "event_id": (state or {}).get("event_id", ""), **self._job_extra(item, state)}
        last = item["seq"] >= item["total"] - 1
        actions, edit, humane = (), None, None
        text, choices, approve = item["text"], (), ()
        files = list(item.get("files") or ())
        # 她做事做到一半說的一句：這一輪還沒完，「輸入中…」不停；「處理中…」那則改成這句，不然最後的答案會跑到它上面
        work = None if state else self.jobs.get(item["request_id"].partition("~m")[0])
        lock = (state or work or {"lock": asyncio.Lock()})["lock"]
        slow = 0.0  # 送這一則之前刻意等了幾秒（泡泡之間的打字、第一則的讀和打字）
        async with lock:
            if work is not None and not work["first"]:
                edit, work["interim"], work["interim_tried"] = work["interim"], None, True
            if state is not None:
                if item["seq"] > 0 and state["first"]:
                    if await self._interrupted(state, item):  # 他又傳了，剩下的留到下一輪
                        carried = await self._carry(state, item, job)
                        if carried is not None:
                            return carried
                    began = self.monotonic()
                    await self._pace(state, item)  # 泡泡之間「輸入中」等一下
                    slow = self.monotonic() - began
                first = not state["first"]
                if first:
                    state["first"] = True
                    transport.typing_stop(state["event_id"])
                    edit = state["interim"]
                    if edit and item.get("since"):  # 中間停下來先回過他：改那則的話，這句會跑到剛剛那些話上面
                        await self._drop_interim(state["reply"], edit)
                        edit = None
                if item.get("author") == "owner":
                    text, choices = self._choices(text, job["sender"])
                    actions = choices
                state["texts"].append(text)
                if last and item.get("author") == "owner":
                    approve = self._approve(item, job["sender"])
                    actions = approve + choices + tuple(self._feedback(state, job["sender"]))
                if last:  # 她放進回傳檔資料夾的檔案附在最後一個泡泡
                    files += [*self._whole(item), *await self._outbox_files(state)]
                humane = self._humane(state, first=first, last=last, edit=edit)
                if approve and await self._on_pet(job, text, item, approve[0]):
                    humane = dataclasses.replace(humane or transport.Humane(), silent=True)
            ok, result = await self._send(job, text, actions=actions, files=files, edit=edit,
                                          humane=humane)
            delivered = self._last
        slow += reply_pacing.took(job["event_id"])
        if slow > 0.05 and hasattr(self.host, "paced"):
            self.host.paced(item["key"], slow)
        self.stats[result if not ok else "sent"] += 1
        if ok and approve:  # 清單真的送到了，他回「好」才算數
            address = str(job["reply"])
            self._listed[job["sender"]] = text
            line_authz.shown(job["sender"], line_authz.action_token(approve[0]), f"{self.channel}:{address}",
                             mark=self._mark(address), at=self.clock())
        if ok and item.get("act") and self.perform is not None:  # 桌寵照她這句話的動作動
            try:
                self.perform(job["sender"], item["act"])
            except Exception as exc:  # noqa: BLE001 - 只是加分
                LOG.info("xl_channel act skipped (%s)", type(exc).__name__)
        if ok and state is not None and self._settings_room(state):
            self._record_short(state, delivered)  # #設定 裡的聊天：照短回覆清掉（舊路徑 deliver_discord 同一套）
        if ok and last:  # 她最後一次回的時間（引用回覆、聊得熱不熱）；舊路徑 deliver 送完也記這個
            try:
                reply_pacing.note_out(self.channel, job["reply"])
            except Exception as exc:  # noqa: BLE001 - 只是節奏參考
                LOG.info("xl_channel note_out skipped (%s)", type(exc).__name__)
            if state is not None:
                await self._maybe_react(state, job["reply"])
                self._speak(state, item, job)
        ids = [str(i) for i in (getattr(delivered, "ids", None) or ()) if i] if ok else []
        try:
            if ids:  # 送到的訊息 id 一起回報（xl_work：Discord 拿到 id 才算做完）
                answer = await self.host.ack(item["key"], ok, None, ids=ids)
            else:
                answer = await self.host.ack(item["key"], ok, None if ok else result)
        except Exception as exc:  # noqa: BLE001 - 回報不到：xl-host 逾時會自己記成 unknown（不重送）
            LOG.warning("xl_channel ack failed (%s)", type(exc).__name__)
            answer = {}
        texts = answer.get("texts") if isinstance(answer, dict) else None
        if texts:
            self._retry(answer.get("sender") or job["sender"], texts,
                        answer.get("request_id") or item.get("request_id") or "")
        if ok and last and state is not None and state.get("intent") == "task":
            # 等 ack 回來，照這件交辦實際的狀態說（沒做成不說做完了）
            await self._task_done(state, answer.get("work") if isinstance(answer, dict) else None)
        if state is not None and (last or not ok):
            self._done(state)
        return "sent" if ok else result

    def _since(self, state):
        try:
            return float(state.get("received_at") or 0)
        except (TypeError, ValueError):
            return 0.0

    async def _interrupted(self, state, item) -> bool:
        """他在這一輪之後又傳了東西、「被打斷時沒講完的留到下一輪」開著、這個泡泡和回傳檔都沒有附件。"""
        if item.get("files") or item.get("pending") or not transport.interrupted(
                state["reply"], item.get("since") or self._since(state)):
            return False
        try:
            if discord_routes.setting(self.db, state["sender"], "discord_rp_carry") != "開":
                return False
        except Exception:  # noqa: BLE001 - 設定讀不到：照常送
            return False
        folder = state.get("outbox")
        if folder is not None:
            try:
                if any(Path(folder).iterdir()):
                    return False  # 她放了要回傳的檔：附件不能丟，照常送完
            except OSError:
                pass
        return True

    async def _carry(self, state, item, job):
        """（舊路徑是 transport carry＋app carry_put）這個泡泡和後面的不送，跟 xl-host 說「留到下一輪」，
        文字交給 reply_pacing.carry_put；下一輪的【現場】附註（turn_note）會讓她自然帶上或放掉。
        xl-host 不讓留（後面有圖表）就回 None，照常送。"""
        try:
            answer = await self.host.ack(item["key"], False, xl_host.CARRIED)
        except Exception as exc:  # noqa: BLE001
            LOG.info("xl_channel carry ack failed (%s); sending normally", type(exc).__name__)
            return None
        carried = answer.get("carried") if isinstance(answer, dict) else None
        if not carried:
            return None
        reply_pacing.carry_put(self.channel, state["sender"], carried)
        self.stats["carried"] += 1
        LOG.info("xl_channel reply interrupted; %d bubble(s) carried to the next turn", len(carried))
        try:
            reply_pacing.note_out(self.channel, job["reply"])  # 前面那幾則送到了：她最後一次回的時間
        except Exception:  # noqa: BLE001
            pass
        self._done(state)
        return "carried"

    async def _pace(self, state, item):
        """「聊天分段慢慢送」開著（discord_pace，線上預設開）→ 下一個泡泡前打「輸入中」、照字數等一下；
        他又傳了、或一輪的總預算用完就不等（transport.pace_gap 同一份）。"""
        if self.gap is None:
            return
        try:
            pace = discord_routes.pacing(self.db, state["sender"])
        except Exception:  # noqa: BLE001 - 設定讀不到：照舊連發
            return
        if pace is None:
            return
        budget = state.setdefault("budget", float(pace.total_s))
        try:
            used = await self.gap(str(state["reply"]), item["text"], pace, budget, self._since(state),
                                  state.setdefault("pace_state", {"typing": True}))
        except Exception as exc:  # noqa: BLE001 - 只是節奏，不擋訊息
            LOG.info("xl_channel pace skipped (%s)", type(exc).__name__)
            return
        state["budget"] = budget - float(used or 0)

    def _humane(self, state, *, first, last, edit):
        """transport.Humane（舊路徑 humane_for 同一組）：第一則讀完＋打完才送（擬人節奏開著時，gather 記的 Turn）、
        引用他那則（第一則、沒有改「處理中…」時）、最後一則不留「輸入中」。全部沒有回 None（照舊）。"""
        turn = reply_pacing.take_turn(self.channel, state["event_id"]) if first else None
        quote = state.get("quote", "") if first and not edit else ""
        clean = False
        if last:
            try:
                clean = discord_routes.setting(self.db, state["sender"], "discord_rp_typing_clean") == "開"
            except Exception:  # noqa: BLE001
                clean = False
        if turn is None and not quote and not clean:
            return None
        return transport.Humane(quote=quote, turn=turn, clean_typing=clean)

    def _whole(self, item):
        """很長的一段拆成好幾則時，最後一則要不要多附整段的檔（Discord 不附；App 附）。"""
        return []

    async def _outbox_files(self, state):
        """回傳檔資料夾裡的檔（白名單副檔名、20 MB、最多 8 個、文字檔遮金鑰；讀完整個刪掉）。"""
        folder = state.pop("outbox", None)
        if folder is None:
            return []
        try:
            import line_guard  # noqa: PLC0415
            got = await asyncio.to_thread(discord_media.collect_outbox, folder, line_guard.redact_outgoing)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_channel outbox collect failed (%s)", type(exc).__name__)
            discord_media.drop_outbox(folder)
            return []
        self.stats["files"] += len(got)
        return got

    def _record_short(self, state, delivered):
        try:
            settings = discord_routes.channel_of(self.db, state["sender"], "settings")
            for message_id in getattr(delivered, "ids", ()) or ():
                if message_id:
                    discord_routes.record(self.db, settings, message_id, "short")
        except Exception as exc:  # noqa: BLE001 - 只是清理記錄
            LOG.info("xl_channel short record skipped (%s)", type(exc).__name__)

    def _speak(self, state, item, job):
        """文字都送到了：她選了用語音，或他傳語音來而她沒說不要 → 背景念成一則語音訊息。文字不等它，失敗只記一筆。"""
        want = item.get("voice")
        if self.voice is None or item.get("author") != "owner" or not (state.get("spoken") if want is None else want):
            return
        if not xl_voice.allowed(self.db, job["sender"]):
            return
        task = asyncio.get_running_loop().create_task(self._say_aloud(state, job, "\n".join(state["texts"])))
        self.speaking.add(task)
        task.add_done_callback(self.speaking.discard)

    async def _say_aloud(self, state, job, text):
        unsure = False
        try:
            sent = await self.voice(job, text)
        except Exception as exc:  # noqa: BLE001 - 字已經送到了
            LOG.warning("xl_channel voice failed (%s)", type(exc).__name__)
            sent, unsure = False, isinstance(exc, httpx.ReadTimeout)  # 送出後沒等到回應：可能其實到了，不跟她說沒有
        self.stats["voice_sent" if sent else "voice_failed"] += 1
        if not sent and not unsure:
            self._voice_lost[str(job["sender"])] = True
        if sent and self._settings_room(state):
            self._record_short(state, sent)

    async def _maybe_react(self, state, reply_ch):
        """送完最後一個泡泡：把她選的表情按上去（discord_human.HumanChannel）。"""

    async def _send(self, job, text, *, actions=(), files=(), edit=None, humane=None):
        """送一個泡泡。回 (ok, 失敗時是 not_sent 還是 unknown)。
        確定沒送出去：transport 回 False（沒 token、頻道不對）、Discord 回錯誤碼、連不上。
        不知道：讀回應逾時、連線中途斷了、其他例外（可能其實送到了 → 不重送）。"""
        self._last = None
        extra = {"humane": humane} if humane is not None else {}
        try:
            delivered = await self.send(job, text, actions=actions, files=files, edit=edit, **extra)
        except httpx.HTTPStatusError:
            return False, "not_sent"
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return False, "not_sent"
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_channel send unknown (%s)", type(exc).__name__)
            return False, "unknown"
        if not delivered:
            return False, "not_sent"
        self._last = delivered
        return True, "sent"

    def _approve(self, item, sender):
        """她這輪列了〔待確認動作〕（xl-host 從大腦原文解析好，放在最後一個泡泡的 pending）→
        記下來（一次性、只限他、幾分鐘內有效，line_authz.offer 同一套），放「✅ 照這樣做」在最前面。"""
        pending = item.get("pending")
        if not pending or not isinstance(pending, list):
            return ()
        try:
            items = [tuple(p) for p in pending if isinstance(p, (list, tuple)) and len(p) == 2]
            action = line_authz.offer_items(self.db, sender, items)
        except Exception as exc:  # noqa: BLE001 - 按鈕放不上：不做任何改動（她沒拿到授權），照常送
            LOG.warning("xl_channel approval button skipped (%s)", type(exc).__name__)
            return ()
        return (action,) if action else ()

    async def _on_pet(self, job, text, item, action):
        """他在電腦前就把要核准的事也放上桌寵泡泡。真的放上去了才回 True（Discord 那則不出聲，
        抄 DSH Go ResultSilence）；沒放上去、壞掉都回 False，照常通知他。兩邊是同一張一次性清單，按了一邊另一邊作廢。"""
        if self.pet_ask is None or line_authz.split_deep(item["pending"])[0]:  # 深查要從這裡開始，桌寵那邊按不了
            return False
        try:
            items = [tuple(p) for p in item["pending"] if isinstance(p, (list, tuple)) and len(p) == 2]
            link = discord_routes.channel_link(self.db, job["sender"], job["reply"])
            return bool(await self.pet_ask(job["sender"], text, items, line_authz.action_token(action), link))
        except Exception as exc:  # noqa: BLE001 - 泡泡只是多一個入口
            LOG.warning("xl_channel pet ask skipped (%s)", type(exc).__name__)
            return False

    def _choices(self, text, sender):
        """她自願寫的〔選項：A｜B〕換成按鈕（按下去＝他說了那句；不算直接授權）。"""
        text, choices = pet_ask_rules.parse_choices(text)
        if not choices:
            return text, ()
        line_authz.remember_suggestions(sender, choices)
        return text or "／".join(choices), tuple({"type": "message", "label": c, "text": c} for c in choices)

    def _feedback(self, state, sender):
        """👍👎：只掛在最後一個泡泡（和舊路徑一樣看 feedback 設定）。"""
        prompt = state.get("text") or ""
        try:
            if not line_feedback.wanted(self.db, sender, prompt) or line_deliver.standby_on(sender):  # 評分會存這一句和回覆
                return ()
            reply = "\n".join(state["texts"])
            return line_feedback.buttons(line_feedback.record(self.db, sender, prompt, reply, "xl-host"))
        except Exception as exc:  # noqa: BLE001 - 按鈕只是加分
            LOG.info("xl_channel feedback skipped (%s)", type(exc).__name__)
            return ()

    def _retry(self, sender, texts, request_id=""):
        """確定沒送出去的交給 discord_outbox（重試佇列；重試完還不行就存暫存區等他來）。
        kind 帶 xlwork:<request_id>，重試送到／存起來時 discord_outbox 更新交辦狀態（xl_work.on_retry；
        不是交辦工作的那一列找不到就不動）。沒辦法重送（沒有暫存區、放不進佇列）記 lost。"""
        text = "\n\n".join(t for t in texts if t)
        if not text:
            return
        kind = xl_work.kind_for(request_id) if request_id else ""
        if self.hold is None:
            xl_work.on_retry(self.db, kind, lost=True)
            return
        try:
            discord_outbox.queue(types.SimpleNamespace(db=self.db, hold=self.hold), sender, "chat", text, kind)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_channel retry queue failed (%s)", type(exc).__name__)
            xl_work.on_retry(self.db, kind, lost=True)

    async def close(self, rid):
        """這一輪結束但沒有泡泡（不說話、被併進下一則）：停「輸入中…」、刪「處理中…」。"""
        state = self.jobs.get(rid)
        if state is None:
            return
        self.stats["closed"] += 1
        async with state["lock"]:
            interim = state["interim"]
            state["first"] = True
        if interim:
            await self._drop_interim(state["reply"], interim)
        self._done(state)

    async def _drop_interim(self, reply, interim):
        if self.delete is None:
            return
        try:
            await self.delete(reply, interim)
        except Exception as exc:  # noqa: BLE001
            LOG.info("xl_channel interim delete skipped (%s)", type(exc).__name__)

    async def interim_due(self, now=None):
        """等超過 dc_interim_after 秒還沒有第一個泡泡 → 先送「處理中…」，之後第一個泡泡改進這一則。"""
        now = self.clock() if now is None else now
        sent = 0
        for state in list(self.jobs.values()):
            if state["first"] or state["interim"] or state.get("interim_tried"):
                continue
            if not state.get("submitted") or state.get("held"):
                continue  # 還在等他講完、排著等大腦的，不送「處理中…」
            try:
                after = int(xl_host.setting(self.db, state["sender"], "dc_interim_after"))
            except Exception:  # noqa: BLE001
                after = 12
            if now - float(state.get("received_at") or now) < after:
                continue
            async with state["lock"]:
                if state["first"] or state["rid"] not in self.jobs:
                    continue
                state["interim_tried"] = True
                job = {"reply": state["reply"], "sender": state["sender"], "received_at": state.get("received_at"),
                       "event_id": state["event_id"]}
                ok, _ = await self._send(job, discord_routes.INTERIM)
                if ok:
                    state["interim"] = getattr(self._last, "last", "") or None
                    self.stats["interim"] += 1
                    sent += 1
        return sent

    async def pump_once(self, wait=POLL_WAIT):
        items, closed = await (self.host.take(wait) if self.channel == CHANNEL
                               else self.host.take_channel(self.channel, wait))
        for rid in closed:
            await self.close(rid)
        if items:  # 不同頻道的泡泡一起送（一輪在等節奏時不擋別的頻道）；同一組 xl-host 一次只放一則
            await asyncio.gather(*(self.deliver(item) for item in items))
        return len(items) + len(closed)

    def active(self) -> bool:
        owner = self.owner() if self.owner else None
        return bool(self.jobs) or bool(owner)

    async def pump(self):
        """長輪詢迴圈（Gateway 連著時跑）。還沒有主人又沒有在回的就閒著；xl-host 連不上就等一下再試。"""
        while True:
            try:
                self.sweep_inbox()
                if not self.active():
                    await self.sleep(IDLE)
                    continue
                await self.pump_once(POLL_WAIT)
            except asyncio.CancelledError:
                raise
            except HostDown:
                await self.sleep(BACKOFF)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("xl_channel pump step failed (%s)", type(exc).__name__)
                await self.sleep(BACKOFF)

    async def watch(self):
        while True:
            try:
                await self.interim_due()
                await self.flush_held()  # 排著的等大腦回來照順序交（BACKOFF 秒試一次）
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                LOG.info("xl_channel interim step failed (%s)", type(exc).__name__)
            await self.sleep(WATCH_EVERY)

    def sweep_inbox(self, now=None):
        """一小時一次：刪掉放超過一天的附件資料夾（只動 inbox 底下）。"""
        now = time.time() if now is None else now
        if now - self._swept < 3600:
            return 0
        self._swept = now
        removed = 0
        if not self.inbox.is_dir():
            return 0
        for folder in self.inbox.iterdir():
            try:
                if folder.is_dir() and not folder.is_symlink() and now - folder.stat().st_mtime > INBOX_KEEP:
                    shutil.rmtree(folder)
                    removed += 1
            except OSError:
                continue
        return removed

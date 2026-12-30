"""Discord 收訊：Gateway 進來的訊息、按鈕轉成和 LINE 一樣的事件，交給 app.enqueue()。

- 只有 DISCORD_ENABLED=1 時 app 才 import 這個模組；`import discord` 再包在 load() 裡：沒裝 discord.py 時
  STATUS 記 unavailable、tasks() 回空清單，lifespan 什麼都不起，LINE 完全不受影響。
- 事件形狀和 app.incoming() 的 LINE 事件一樣：(event_id, sender, prompt, reply, timestamp 毫秒)。
  sender 換成 principal（transports 表對到的主人身分，＝LINE 主人 ID）；reply 放 Discord 頻道 ID，
  DiscordTransport.send 就回到同一個頻道。
- 白名單：transports 表裡 channel='discord' 的 address（Discord 使用者 ID）。不在表裡的一律忽略，不回任何東西。
- 登記：Discord 自己的配對碼（discord_pair.py --new 印出的那行 `/pair …`，不借 LINE_PAIR）。
  還沒有任何 Discord 身分、LINE 主人已經配對過時，在 Discord（伺服器頻道或私訊 bot）傳一模一樣的那行，
  就把這個 Discord 使用者 ID 對到 LINE 主人（transports 表 discord 列），回一句中性的「配對完成。」。
  碼不對、陌生人、已經登記過之後再傳：一律不回應、不排隊、不顯示輸入中（和 LINE 一樣，不洩漏任何資訊）。
  配對那則訊息本身不會進 enqueue；登記成功之後的一般訊息才會。
- 按鈕 interaction：主人按的才處理，3 秒內先 defer（元件互動的 defer＝更新原訊息，聊天室不多一則），再排隊。
  custom_id 用 DiscordTransport.resolve_custom_id 換回指令：postback 白名單和 LINE 同一份，偽造的擋掉。
- Discord 標了年齡限制的頻道一律不收。
- 附件：只收 Discord CDN 網址，一則最多 8 個，和文字說明包成一筆 media job（discord_media）；
  下載、轉文字在 app.receive_discord_media。
  這裡不實際連線，測試用假的 message／interaction。
- 顯卡開關：#設定 控制台「🎮 我在玩遊戲」「🖥️ 顯卡可以用」「📌 顯卡強制可用」直接切 line_gpu_flag 的旗標檔、ephemeral 回目前狀態；
  bot 狀態欄（CustomActivity）顯示 line_gpu_flag.label()：連上時設一次、切完立刻更新、每 30 秒對一次旗標檔。
  client 還沒就緒或 change_presence 失敗就跳過，不影響其他功能。
"""
import asyncio
import dataclasses
import hmac
import json
import logging
import sqlite3
import time

import discord_confirm
import discord_human  # 他回覆哪一句、表情
import discord_media
import discord_routes
import line_gpu_flag
import ui_discord
import transport
import reply_pacing
import discord_pair  # Discord 自己的配對碼
import line_menu

LOG = logging.getLogger("buddy.discord")
STATUS = {"state": "off", "error": ""}  # off／no_token／unavailable／no_owner／starting／connected／disconnected／stopped
MESSAGE_TYPES = (0, 19)       # 一般訊息、回覆
COMPONENT_INTERACTION = 3     # InteractionType.component
MODAL_SUBMIT = 5              # InteractionType.modal_submit（Modal 送出）
BUTTON_COMPONENT = 2          # ComponentType.button
SELECT_COMPONENT = 3          # ComponentType.string_select（模型清單）
CALLBACK_TIMEOUT = 2.5        # interaction 一定要 3 秒內回
PANEL_WAIT = 1.0              # 設定頁的連線多久還沒開好，就先回「正在開」
PAIR_MIN = 24                 # 和 LINE 一樣：配對碼太短（沒設定）就不能配對
PAIRED = "配對完成。"           # 配對成功的回覆：中性、不帶任何身分資訊
TITLE = "私人助理・Discord"
FIRST_CLEAN = 60              # 連上後大約 1 分鐘跑第一次 #設定 清理，之後每小時一次
GPU_WATCH = 30                # 每 30 秒看一次旗標檔
CURRENT = {"gateway": None}   # 跑著的 Gateway（設定頁切顯卡時 app 用它立刻更新狀態欄）；停了就清掉


def load():
    """import discord；沒裝（或壞掉）回 None。只在 tasks() 裡呼叫，import 這個模組本身不碰 discord。"""
    try:
        import discord  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 - 沒裝就是 unavailable
        LOG.info("discord.py unavailable (%s)", type(exc).__name__)
        return None
    return discord


def _value(item):
    return getattr(item, "value", item)  # discord.py 的 enum 有 .value；假物件直接放數字


def _id(item):
    value = getattr(item, "id", None)
    return str(value) if value is not None else ""


def age_restricted(channel):
    """頻道有沒有標年齡限制（TextChannel.nsfw／is_nsfw()）；DM、看不出來的都當沒有。"""
    flag = getattr(channel, "nsfw", None)
    if isinstance(flag, bool):
        return flag
    check = getattr(channel, "is_nsfw", None)
    if callable(check):
        try:
            return bool(check())
        except Exception:  # noqa: BLE001
            return False
    return False


def _millis(created_at):
    try:
        return created_at.timestamp() * 1000
    except Exception:  # noqa: BLE001 - 沒有時間就用現在（enqueue 還會再擋過期的）
        return time.time() * 1000


def message_event(message, bot_id=None):
    """discord.Message → (event_id, 作者 ID, 文字, 頻道 ID, 毫秒) 或 None（不收的訊息）。"""
    author = getattr(message, "author", None)
    author_id = _id(author)
    if not author_id or getattr(author, "bot", False) or (bot_id and author_id == str(bot_id)):
        return None
    if getattr(message, "webhook_id", None):
        return None
    if _value(getattr(message, "type", 0)) not in MESSAGE_TYPES:
        return None
    channel = getattr(message, "channel", None)
    channel_id = _id(channel)
    if not channel_id or age_restricted(channel):
        return None
    text = getattr(message, "content", "") or ""
    if not isinstance(text, str):
        text = ""
    if text.lstrip().startswith("\x01"):
        return None  # 和 LINE 一樣：\x01 開頭是橋接內部指令，文字訊息不能假冒
    items, skipped, voice = discord_media.attachment_items(message)
    when = _millis(getattr(message, "created_at", None))
    if items:  # 附件（最多 8 個）和這則的文字（當作指示）包成一筆 media job
        dropped = max(0, len(items) - discord_media.MAX_ITEMS)
        items = items[:discord_media.MAX_ITEMS]
        meta = {"src": discord_media.SOURCE, "items": items, "caption": text.strip(), "dropped": dropped,
                "skipped": skipped, "type": "audio" if discord_media.spoken(items, voice) else "file"}
        prompt = discord_media.MEDIA_PREFIX + json.dumps(meta, ensure_ascii=False)
        return (f"m{_id(message)}", author_id, prompt, channel_id, when)
    if not text.strip():
        return None  # 沒有文字、也沒有收得下的附件（貼圖、不是 Discord CDN 的附件）
    return (f"m{_id(message)}", author_id, text, channel_id, when)


def interaction_event(interaction):
    """按鈕的 discord.Interaction → (event_id, 使用者 ID, prompt, 頻道 ID, 毫秒) 或 None。"""
    if _value(getattr(interaction, "type", None)) != COMPONENT_INTERACTION:
        return None
    data = getattr(interaction, "data", None) or {}
    kind = _value(data.get("component_type", BUTTON_COMPONENT))
    custom_id = data.get("custom_id")
    if kind == SELECT_COMPONENT and str(custom_id or "").startswith(ui_discord.SELECT_PREFIX):
        values = data.get("values") or ()
        custom_id = values[0] if len(values) == 1 else None  # 選項的 value 和按鈕的 custom_id 同一套（白名單照樣擋）
    elif kind != BUTTON_COMPONENT:
        return None
    user_id = _id(getattr(interaction, "user", None))
    channel_id = str(getattr(interaction, "channel_id", "") or "")
    if not user_id or not channel_id or age_restricted(getattr(interaction, "channel", None)):
        return None
    prompt = transport.DiscordTransport.resolve_custom_id(custom_id)
    if prompt is None:
        return None
    return (f"i{_id(interaction)}", user_id, prompt, channel_id, _millis(getattr(interaction, "created_at", None)))


def whitelisted(db):
    """transports 表裡有沒有 Discord 身分（沒有就不必連線）。"""
    try:
        return bool(db.execute("SELECT 1 FROM transports WHERE channel='discord' LIMIT 1").fetchone())
    except sqlite3.Error:
        return False


def line_principal(db, channels):
    """要對過去的主人：LINE 主人（LINE_OWNER 設定值，沒有就 owners 表）。LINE 還沒配對就沒有，Discord 也不能配對。"""
    line = (channels or {}).get("line")
    if line is not None and getattr(line, "owner", ""):
        return line.owner
    try:
        row = db.execute("SELECT sender FROM owners WHERE channel='line'").fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row and row[0] else None


def pair_code(channels=None):
    """Discord 自己的配對碼；太短或沒有回空字串。
    不再借 LINE_PAIR（channels 參數留著只為了不改呼叫的地方）。"""
    code = discord_pair.code()
    return code if len(code) >= PAIR_MIN else ""


def pairable(db, channels):
    """現在能不能配對：有配對碼、LINE 主人在、而且還沒有任何 Discord 身分（登記過就關掉，和 LINE 一樣）。"""
    return bool(pair_code(channels)) and not whitelisted(db) and bool(line_principal(db, channels))


class Gateway:
    """把 Gateway 事件交給 enqueue。discord.Client 的 on_message／on_interaction 只轉呼叫這裡（方便用假物件測）。"""

    def __init__(self, db, channels, enqueue, http=None, *, clock=time.time, hooks=None):
        self.db, self.channels, self.enqueue, self.http, self.clock = db, channels, enqueue, http, clock
        self.hooks = hooks or {}  # app 給的：pins（狀態欄＋設定卡＋控制台重畫）、panel_url、status（心情和狀態卡）
        self.bot_id = None
        self.background = set()
        self.monotonic = time.monotonic  # 續打計時（測試換成假的）
        self.keepers = set()             # 續打中的「輸入中…」（supervise 收尾時一起取消）
        self.typing_floor = 1.0          # 續打間隔最少幾秒（設定頁只給 5～9；測試調小）
        self.client = None               # build_client 填：discord.Client（狀態欄 change_presence 用）
        self.discord = None              # build_client 填：discord 模組（CustomActivity）
        self.presence_shown = None       # 狀態欄上次成功顯示的那句（line_gpu_flag.label()）；None＝還沒設過
        transport.bind_say_cache(db)     # 太長的按鈕 key 存進 sqlite，重啟後照樣能按
        self.xl = self._xl_channel()     # 收發站（app 給了 xl_send 才有）

    def _xl_channel(self):
        send, media = self.hooks.get("xl_send"), self.hooks.get("xl_media")
        if send is None:
            return None
        import xl_channel  # noqa: PLC0415

        async def send_one(job, text, **kwargs):
            # 沒回應時先查頻道有沒有那一則（discord_confirm）
            return await send(discord_confirm.wrap(self.http), self.channels.get("discord"), job, text, **kwargs)

        async def media_one(job, prompt):
            return await media(self.http, self.channels.get("discord"), job, prompt)

        async def delete_one(address, message_id):
            tp = self.tp()
            if tp is not None and self.http is not None:
                await discord_routes.delete_now(tp, self.http, address, message_id)

        async def gap_one(address, text, pace, budget, since, state):
            tp = self.tp()
            if tp is None or self.http is None:
                return 0.0
            return await tp.pace_gap(self.http, address, text, pace, budget, since, state)

        deep, notice = self.hooks.get("xl_deep"), self.hooks.get("xl_notice")

        async def deep_one(job, question):
            # 深查照舊路徑在背景跑（報告直接送原頻道），這一輪的話交給大腦
            return await deep(self.http, self.channels.get("discord"), job, question)

        async def notice_one(job, text):
            # 交辦的工作做完了，#設定 補一則（舊路徑 DSH_DONE 同一個 discord_notice）
            return await notice(self.http, self.channels.get("discord"), job, text)

        async def react_one(address, message_id, emoji):
            tp = self.tp()
            if tp is None or not getattr(tp, "enabled", False) or self.http is None:
                return False
            return await tp.add_reaction(self.http, address, message_id, emoji)

        voice = self.hooks.get("xl_voice")

        async def voice_one(job, text):
            # 她這次用說的回
            return await voice(self.http, self.channels.get("discord"), job, text)

        host = self.hooks.get("xl_host") or xl_channel.HttpHost(self.http)
        return discord_human.HumanChannel(
                                    self.db, host, send=send_one, media=media_one if media else None,
                                    hold=self.hooks.get("hold"), fast=self.hooks.get("fast"), owner=self.owner,
                                    delete=delete_one, pending=self.hooks.get("xl_pending"), clock=self.clock,
                                    shots=self.hooks.get("xl_shots"),
                                    act_note=self.hooks.get("pet_note"), perform=self.hooks.get("pet_perform"),
                                    pet_ask=self.hooks.get("pet_ask"),
                                    gap=gap_one, outbox=self.hooks.get("xl_outbox"),
                                    deep=deep_one if deep else None, notice=notice_one if notice else None,
                                    react=react_one, voice=voice_one if voice else None)

    def spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    def tp(self):
        channel = self.channels.get("discord")
        return transport.DiscordTransport(channel) if channel is not None else None

    def owner(self):
        """#設定 是誰的：已登記的 Discord 主人，或還沒登記時的 LINE 主人（兩個是同一個 principal）。"""
        return line_principal(self.db, self.channels)

    def settings_channel(self, principal=None):
        principal = principal or self.owner()
        return discord_routes.channel_of(self.db, principal, "settings") if principal else ""

    async def refresh_pins(self, *, reset=False):
        """狀態欄＋設定卡（app 的 discord_refresh_pins）；沒登記 #設定、沒有 http 就不做。失敗只記型別。"""
        hook, tp, principal = self.hooks.get("pins"), self.tp(), self.owner()
        if hook is None or tp is None or not tp.enabled or self.http is None or not principal:
            return
        try:
            await hook(self.db, self.http, tp, principal, reset=reset)
        except Exception as exc:  # noqa: BLE001
            LOG.info("discord pins refresh skipped (%s)", type(exc).__name__)

    async def clean(self, now=None):
        """每小時一次：#設定 到期的短回覆、通知刪掉（只刪 DB 記錄過的、不碰釘選），順便更新狀態欄。"""
        tp = self.tp()
        if tp is None or not tp.enabled or self.http is None:
            return 0
        removed = 0
        for principal in discord_routes.principals(self.db):
            try:
                removed += await discord_routes.cleanup(self.db, self.http, tp, principal, now)
            except Exception as exc:  # noqa: BLE001 - 清不掉下一輪再試
                LOG.info("discord cleanup failed (%s)", type(exc).__name__)
        await self.refresh_pins()
        return removed

    def principal(self, user_id):
        """白名單：transports 表 channel='discord' 的 address → principal；不在表裡回 None。"""
        user_id = str(user_id or "")
        if not user_id.isdecimal():
            return None
        try:
            row = self.db.execute("SELECT principal FROM transports WHERE channel='discord' AND address=?",
                                  (user_id,)).fetchone()
        except sqlite3.Error:  # 還沒 migrate：一律不收
            return None
        return row[0] if row and row[0] else None

    def channel_for(self, principal):
        """Discord 通道的 owner 設成這個 principal（enqueue 和 worker 都用 channel.owner 比對主人）。"""
        channel = self.channels.get("discord")
        if channel is None or not channel.ready:
            return None
        if channel.owner != principal:
            channel = dataclasses.replace(channel, owner=principal)
            self.channels["discord"] = channel
        return channel

    def accept(self, event):
        """白名單內的事件換成 principal 交給 enqueue；回傳有沒有交出去。"""
        event_id, user_id, prompt, reply, timestamp = event
        principal = self.principal(user_id)
        if not principal:
            return False
        channel = self.channel_for(principal)
        if channel is None:
            return False
        now = self.clock()
        extra = {"route": self.xl.route} if self.xl is not None else {}
        try:
            routed = self.enqueue(self.db, channel, [(event_id, principal, prompt, reply, timestamp)], now, **extra)
        except Exception as exc:  # noqa: BLE001 - 例如排隊滿了（503）；只記型別，不記內容
            LOG.warning("discord enqueue failed (%s)", type(exc).__name__)
            return False
        if self.xl is not None:
            if event_id in (routed or ()):  # 交給大腦（附件先照舊路徑收好）
                self.spawn(self.xl.forward({"event_id": event_id, "sender": principal, "prompt": prompt,
                                            "reply": reply, "received_at": now}))
            elif prompt.strip() == line_menu.NEW_CHAT:
                self.spawn(self._xl_rotate())  # /new 舊路徑照樣處理，大腦的主會話也換新的
        # 主人又傳了東西：這個頻道正在分段送的舊回覆不再等，剩下的直接送完（和這則的 received_at 同一個時間）
        transport.note_incoming(reply, now)
        self.typing(channel, reply, event_id)
        return True

    async def _xl_rotate(self):
        try:
            await self.xl.host.rotate()
        except Exception as exc:  # noqa: BLE001 - xl-host 沒開：下次開了第一句照規則判斷
            LOG.info("xl-host rotate skipped (%s)", type(exc).__name__)

    def typing_plan(self, principal):
        return discord_routes.typing_plan(self.db, principal)

    def job_open(self, event_id):
        """這筆還在排隊或在跑嗎（做完、失敗、略過、根本沒進表就不再續打）。DB 讀不到當還在（最多到上限）。"""
        try:
            row = self.db.execute("SELECT status FROM jobs WHERE channel='discord' AND event_id=?",
                                  (str(event_id),)).fetchone()
        except sqlite3.Error:
            return True
        if row is not None and row[0] == "xlhold":  # 排著等大腦回來，不打「輸入中」
            return False
        if row is not None and row[0] == "xl":  # 交給收發站的，問它回完了沒
            return self.xl is not None and self.xl.is_open(event_id)
        return row is not None and row[0] in ("queued", "running")

    def typing(self, channel, address, event_id=""):
        """「輸入中…」每隔 every 秒續打，直到答案送出（typing_stop）、這筆結束或失敗、或到 longest 秒為止。
        任何路徑結束都會解除登記（finally），不留孤兒 task；supervise 收尾時也會一起取消。"""
        if self.http is None:
            return None
        stop = transport.typing_watch(event_id)
        try:
            every, longest = self.typing_plan(channel.owner)
        except Exception:  # noqa: BLE001 - 讀不到設定：用預設
            every, longest = 8.0, 900.0
        every = max(self.typing_floor, float(every))

        tp = transport.DiscordTransport(channel)
        started = self.monotonic()

        async def first():
            handed = False
            try:
                if stop.is_set():
                    # 目的只有一個——這一筆的答案已經送出（typing_stop 比這一下先跑，例如不經大腦直接回的
                    # APPROVAL_GONE），就不再打「輸入中」，免得 Discord 在回完之後多顯示約 10 秒。別筆、還沒回的照打。
                    LOG.info("discord typing skipped (already answered)")
                    return
                try:
                    await tp.typing(self.http, address)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 只是外觀
                    LOG.info("discord typing skipped (%s)", type(exc).__name__)
                if longest > 0 and not stop.is_set():
                    self.keep(keeper())  # 續打另外放：background 只管第一下（舊的測試、清理照舊）
                    handed = True
            finally:
                if not handed:
                    transport.typing_release(event_id, stop)

        async def keeper():
            try:
                while not stop.is_set():
                    left = longest - (self.monotonic() - started)
                    if left <= 0:
                        break
                    last = left <= every  # 最後一段：等完就到上限，不再送（Windows 時鐘 15ms 一格，不能靠再算一次）
                    try:
                        await asyncio.wait_for(stop.wait(), min(every, left))
                        break  # 答案送出了
                    except asyncio.TimeoutError:
                        pass
                    if last or stop.is_set() or not self.job_open(event_id) or self.monotonic() - started >= longest:
                        break
                    if not await tp.typing_pulse(self.http, address, 5):
                        break  # 401／403／429：這筆不再續打
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 只是外觀
                LOG.info("discord typing skipped (%s)", type(exc).__name__)
            finally:
                transport.typing_release(event_id, stop)

        return self.spawn(first())

    def keep(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self.keepers.add(task)
        task.add_done_callback(self.keepers.discard)
        return task

    async def pair(self, event):
        """不在白名單的人傳的訊息：剛好是 `/pair <Discord 配對碼>`（discord_pair） 而且還能配對，就登記並回「配對完成。」。
        其他情況回 False，呼叫的人什麼都不做（不回應、不排隊）。"""
        _event_id, user_id, text, reply, _timestamp = event
        code = pair_code(self.channels)
        if not code or not str(user_id).isdecimal():
            return False
        if not hmac.compare_digest(text.strip().encode(), f"/pair {code}".encode()):
            return False
        if whitelisted(self.db):
            return False  # 已經登記過：配對關閉（要換帳號得先清掉舊的那列）
        principal = line_principal(self.db, self.channels)
        if not principal:
            return False
        channel = self.channel_for(principal)
        if channel is None:
            return False
        try:
            transport.link(self.db, principal, "discord", str(user_id))
        except sqlite3.Error as exc:
            LOG.warning("discord pairing not saved (%s)", type(exc).__name__)
            return False
        discord_pair.burn()  # 一次性，用過就作廢
        LOG.info("discord owner paired")  # 不記 ID、不記碼
        if self.http is not None:
            job = {"reply": reply, "sender": principal, "received_at": self.clock(), "sent_at": self.clock()}
            try:
                await transport.DiscordTransport(channel).send(self.http, job, PAIRED, TITLE)
            except Exception as exc:  # noqa: BLE001 - 確認訊息沒送到不影響登記
                LOG.info("discord pairing reply skipped (%s)", type(exc).__name__)
        return True

    async def on_message(self, message):
        event = message_event(message, self.bot_id)
        if event is None:
            return
        principal = self.principal(event[1])
        settings = self.settings_channel(principal)
        in_settings = bool(settings) and event[3] == settings
        if in_settings:
            discord_routes.learn_guild(self.db, principal or self.owner(), settings,
                                       _id(getattr(message, "guild", None)))
        if principal:
            if in_settings:  # 在 #設定 打的字也照短回覆清掉（10 分鐘）
                discord_routes.record(self.db, settings, event[0][1:], "short")
            await self.note_quote(message, event, principal)
            self.accept(event)
        else:
            await self.pair(event)
        if in_settings and event[2].lstrip()[:5].lower() == "/pair":
            # 配對碼那則：處理完馬上刪（成不成功都刪；刪不掉只記 log、不重試）
            tp = self.tp()
            if tp is not None and self.http is not None:
                await discord_routes.delete_now(tp, self.http, settings, event[0][1:])

    def off_limits(self, channel_id, channel=None):
        """標了年齡限制的頻道一律不收，指到那裡的引用也不抓。只看頻道的標記，不看文字。"""
        if channel is None and self.client is not None:
            try:
                channel = self.client.get_channel(int(channel_id))
            except Exception:  # noqa: BLE001 - 查不到頻道就只看登記的 ID
                channel = None
        return channel is not None and age_restricted(channel)

    async def note_quote(self, message, event, principal):
        """他用「回覆」指著哪一句 → 先記下來，這一輪交給大腦時帶上。
        標了年齡限制的頻道不收。"""
        event_id, _user, _text, channel_id, _ms = event
        if self.xl is None or getattr(message, "reference", None) is None or self.off_limits(channel_id):
            return
        quote = await discord_human.read_quote(message, bot_id=self.bot_id, skip=self.off_limits,
                                               is_owner=lambda uid: self.principal(uid) == principal)
        if quote is not None:
            discord_human.save_quote(self.db, event_id, channel_id, principal, quote, self.clock())

    async def on_reaction(self, payload, added):
        """他對她的話按了／拿掉表情 → 記成事實，下一輪和閒時醒來各帶一次；不叫大腦。
        只收主人按的；標了年齡限制的頻道不收。"""
        principal = self.principal(payload.user_id)
        if self.xl is None or not principal or self.off_limits(str(payload.channel_id)):
            return
        await discord_human.note_reaction(self.db, payload, added, client=self.client, bot_id=self.bot_id,
                                          sender=principal, now=self.clock())

    def on_typing(self, channel, user):
        """
        只記時間（不記內容）；不是主人、是 bot 都不理。節奏關著時記了也沒人看。"""
        if getattr(user, "bot", False) or not self.principal(_id(user)):
            return
        reply_pacing.note_typing(_id(channel))

    async def defer(self, interaction):
        """3 秒內一定要回應：元件互動的 defer（type 6）＝更新原訊息，聊天室不多一則、也不顯示任何字。"""
        try:
            response = interaction.response
            if not response.is_done():
                await response.defer()
        except Exception as exc:  # noqa: BLE001 - defer 失敗（逾時、網路）也照樣往下
            LOG.info("discord defer failed (%s)", type(exc).__name__)

    async def on_interaction(self, interaction):
        kind = _value(getattr(interaction, "type", None))
        if kind == MODAL_SUBMIT:
            await self.modal_submit(interaction)
            return
        if kind != COMPONENT_INTERACTION:
            return  # slash command 等：不用（能用按鈕就用按鈕），不回應
        data = getattr(interaction, "data", None) or {}
        custom_id = str(data.get("custom_id") or "")
        if custom_id.startswith(ui_discord.MODAL_PREFIX) or custom_id in ui_discord.CONSOLE_DIRECT:
            await self.direct(interaction, custom_id)  # 3 秒內直接回（Modal、ephemeral），不排隊
            return
        await self.defer(interaction)  # 不管是誰按的都先 ack（陌生人：靜靜 ack，不回任何東西、不排隊）
        if custom_id.startswith(discord_routes.PAIR_PREFIX):
            await self.pair_button(interaction, custom_id)
            return
        event = interaction_event(interaction)
        if event is None or not self.principal(event[1]):
            return  # 不是主人按的、或不認得的按鈕
        message_id = _id(getattr(interaction, "message", None))
        tp = self.tp()
        if message_id and tp is not None and self.http is not None:  # 按了哪顆標綠，聊天訊息的其他按鈕停用
            self.spawn(self.mark(tp, event[3], message_id, custom_id))
        self.accept(event)

    async def callback(self, interaction, payload):
        """interaction callback（原始 REST）：Modal（type 9）、ephemeral 回覆（type 4＋flags 64）。不重試、不記 token。"""
        tp = self.tp()
        token = str(getattr(interaction, "token", "") or "")
        if tp is None or self.http is None or not token or not _id(interaction):
            return False
        url = f"{transport.DISCORD_API}/interactions/{_id(interaction)}/{token}/callback"
        try:
            response = await asyncio.wait_for(
                self.http.request("POST", url, headers=tp.headers(), json=payload, timeout=CALLBACK_TIMEOUT),
                CALLBACK_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - 逾時、網路：這次按了沒反應，再按一次就好
            LOG.info("discord interaction reply failed (%s)", type(exc).__name__)
            return False
        if response.status_code >= 300:
            LOG.info("discord interaction reply rejected (%s)", response.status_code)
            return False
        return True

    async def ephemeral(self, interaction, text, components=()):
        data = {"content": text, "flags": ui_discord.EPHEMERAL, "allowed_mentions": {"parse": []}}
        if components:
            data["components"] = list(components)
        return await self.callback(interaction, {"type": 4, "data": data})

    async def direct(self, interaction, custom_id):
        """不用排隊的按鈕：「等下一句」類 → 跳 Modal；設定頁 → 只有按的人看得到的連結；心情和狀態 → 卡片貼到 #設定。
        不是主人、不收的頻道：靜靜 ack。"""
        principal = self.principal(_id(getattr(interaction, "user", None)))
        if not principal or age_restricted(getattr(interaction, "channel", None)):
            await self.defer(interaction)
            return
        action = ui_discord.modal_action(custom_id)
        if action:
            if not await self.callback(interaction, ui_discord.modal_payload(action)):
                await self.defer(interaction)
            return
        if custom_id == "con:panel":
            await self.panel_link(interaction, principal)
        elif custom_id == "con:mood":
            await self.status_card(interaction, principal)
        elif custom_id in ui_discord.GPU_MODES:
            await self.gpu_switch(interaction, custom_id)
        else:
            await self.defer(interaction)

    async def gpu_switch(self, interaction, custom_id):
        """「🎮 我在玩遊戲」讓出、「🖥️ 顯卡可以用」回到平常、「📌 顯卡強制可用」；
        只有按的人看得到目前狀態（ephemeral）。之後在背景更新 bot 狀態欄；狀態欄失敗不影響開關本身。"""
        result = line_gpu_flag.set_mode(ui_discord.GPU_MODES[custom_id], source="discord")
        LOG.info("discord gpu switch %s (%s)", result["mode"], "ok" if result["ok"] else result["error"])
        if not await self.ephemeral(interaction, line_gpu_flag.said(result)):
            await self.defer(interaction)
        self.spawn(self.gpu_changed())

    async def gpu_changed(self):
        """顯卡開關切了（Discord 按鈕、設定頁、或旗標檔被別人改）：bot 狀態欄立刻跟上。"""
        return await self.sync_presence(force=True)

    async def sync_presence(self, *, force=False):
        """bot 狀態欄顯示 presence_line()：顯卡不是一般就顯示 line_gpu_flag.label()（遊戲中（讓出）／偵測到在玩／強制可用），否則她在做什麼。
        client 還沒就緒、沒裝 discord、送不出去：跳過，回 False。
        force=False 時和上次顯示的一樣就不送（每 30 秒的檢查不會一直打 Gateway）。"""
        client, discord = self.client, self.discord
        if client is None or discord is None:
            return False
        try:
            ready = client.is_ready()
        except Exception:  # noqa: BLE001
            ready = False
        if not ready:
            return False
        text = presence_line(getattr(self, "db", None))
        if not force and text == self.presence_shown:
            return False
        try:
            maker = getattr(discord, "CustomActivity", None)
            activity = maker(name=text) if maker is not None else discord.Game(name=text)
            await client.change_presence(activity=activity)
        except Exception as exc:  # noqa: BLE001 - 狀態欄只是外觀，失敗不影響其他功能
            LOG.info("discord presence skipped (%s)", type(exc).__name__)
            return False
        self.presence_shown = text
        return True

    async def panel_link(self, interaction, principal):
        """設定頁網址只給按的人看（ephemeral，不放置頂、不放公開訊息）。
        hooks["panel_url"](db, principal)：對外連線沒開就先開一條，回網址或 None（panel_tunnel）。
        一秒內好了就直接給；要等的先回「正在開」（Discord 三秒內一定要有回應），好了改同一則。"""
        hook = self.hooks.get("panel_url")

        async def open_link():
            try:
                return await hook(self.db, principal) if hook is not None else None
            except Exception as exc:  # noqa: BLE001
                LOG.info("discord panel url unavailable (%s)", type(exc).__name__)
                return None

        opening = self.spawn(open_link())
        done, _ = await asyncio.wait({opening}, timeout=PANEL_WAIT)
        if not done and not await self.ephemeral(interaction, ui_discord.PANEL_OPENING):
            LOG.info("discord panel link has nowhere to go")  # 連線照開；他會再按一次
            return
        url = await opening
        text, rows = ui_discord.PANEL_NONE, []
        if url:
            text = ui_discord.PANEL_LINK.format(minutes=discord_routes.setting(self.db, principal, "discord_panel_idle"))
            rows = [{"type": 1, "components": [{"type": 2, "style": 5, "label": "⚙️ 打開設定頁", "url": str(url)}]}]
        if done:
            await self.ephemeral(interaction, text, rows)
        else:
            await self.edit_reply(interaction, text, rows)

    async def edit_reply(self, interaction, text, components=()):
        """改掉剛才那則 ephemeral 回覆。網址裡有這次按鈕的 token，不記。"""
        tp = self.tp()
        app_id, token = str(getattr(interaction, "application_id", None) or ""), str(getattr(interaction, "token", "") or "")
        if tp is None or self.http is None or not app_id or not token:
            return False
        url = f"{transport.DISCORD_API}/webhooks/{app_id}/{token}/messages/@original"
        for _try in range(2):
            try:
                response = await self.http.request("PATCH", url, headers=tp.headers(), timeout=10, json={
                    "content": text, "components": list(components), "allowed_mentions": {"parse": []}})
                if response.status_code < 300:
                    return True
                LOG.info("discord reply edit rejected (%s)", response.status_code)
            except Exception as exc:  # noqa: BLE001
                LOG.info("discord reply edit failed (%s)", type(exc).__name__)
        return False

    async def status_card(self, interaction, principal):
        """心情和狀態卡一律貼在 #設定（只放白名單欄位，內心文字、主動訊息原句都不放）；
        在別的頻道按的，只回 ephemeral 一行「已放到 #設定」。"""
        settings = self.settings_channel(principal)
        here = str(getattr(interaction, "channel_id", "") or "")
        if not settings:
            await self.ephemeral(interaction, ui_discord.STATUS_NO_ROOM)
            return
        if here == settings:
            await self.defer(interaction)
        else:
            await self.ephemeral(interaction, ui_discord.STATUS_MOVED)
        tp, hook = self.tp(), self.hooks.get("status")
        if tp is None or self.http is None:
            return
        try:
            view = hook(self.db, principal) if hook is not None else None
            if asyncio.iscoroutine(view):
                view = await view
            payload = {"embeds": [ui_discord.status_embed(view)], "allowed_mentions": {"parse": []}}
        except Exception as exc:  # noqa: BLE001 - 拿不到狀態：貼一句說明
            LOG.info("discord status card unavailable (%s)", type(exc).__name__)
            payload = {"content": ui_discord.STATUS_FAILED, "allowed_mentions": {"parse": []}}
        try:  # 再按一次是原地更新同一張（記下的訊息 ID 去 PATCH），被刪了才重發；被拒會記 warning、掛警示
            message_id, _new = await discord_routes.upsert_card(self.db, self.http, tp, principal, "mood", settings, payload)
            if message_id:
                discord_routes.record(self.db, settings, message_id, "notice")
        except Exception as exc:  # noqa: BLE001
            LOG.warning("discord status card not posted (%s)", type(exc).__name__)

    async def modal_submit(self, interaction):
        """Modal 送出（type 5）：先 ack（type 6，不多一則），主人填的字照「等下一句」的流程排隊。"""
        await self.defer(interaction)
        data = getattr(interaction, "data", None) or {}
        action = ui_discord.modal_action(data.get("custom_id"))
        user_id = _id(getattr(interaction, "user", None))
        channel_id = str(getattr(interaction, "channel_id", "") or "")
        if not action or not channel_id or not self.principal(user_id):
            return
        if age_restricted(getattr(interaction, "channel", None)):
            return
        text = str(ui_discord.modal_text(data) or "").strip()
        if not text:
            return
        self.accept((f"i{_id(interaction)}", user_id, ui_discord.modal_job(action, text), channel_id,
                     _millis(getattr(interaction, "created_at", None))))

    async def mark(self, tp, address, message_id, custom_id):
        try:
            await tp.mark_pressed(self.http, address, message_id, custom_id)
        except Exception as exc:  # noqa: BLE001 - 只是外觀
            LOG.info("discord mark skipped (%s)", type(exc).__name__)

    async def guild_owner(self, guild_id):
        """GET /guilds/{id} 的 owner_id；讀不到回空字串（呼叫的人當「不是擁有者」）。"""
        tp = self.tp()
        if tp is None or self.http is None or not str(guild_id or "").isdecimal():
            return ""
        try:
            response = await tp.request(self.http, "GET", f"{transport.DISCORD_API}/guilds/{guild_id}", timeout=15)
            if response.status_code >= 300:
                LOG.info("discord guild owner unknown (%s)", response.status_code)
                return ""
            return str((response.json() or {}).get("owner_id") or "")
        except Exception as exc:  # noqa: BLE001
            LOG.info("discord guild owner unknown (%s)", type(exc).__name__)
            return ""

    async def pair_button(self, interaction, custom_id):
        """#設定 的「確認配對」：nonce 對、在登記的 #設定 和同一個伺服器、5 分鐘內、第一次按 → 按的人成為主人。
        過期、按過、已經有主人：卡片原地改成「已失效」。nonce 不對、頻道或伺服器不對：不回應。"""
        user = getattr(interaction, "user", None)
        user_id = _id(user)
        message_id = _id(getattr(interaction, "message", None))
        channel_id = str(getattr(interaction, "channel_id", "") or "")
        guild_id = str(getattr(interaction, "guild_id", "") or "")
        if not user_id.isdecimal() or getattr(user, "bot", False) or not message_id:
            return
        registered = whitelisted(self.db)
        nonce = custom_id[len(discord_routes.PAIR_PREFIX):]
        result, principal = discord_routes.claim_offer(self.db, message_id, nonce, channel_id, guild_id, self.clock(),
                                                       consume=False)
        if result in ("wrong", "none"):
            return
        if result == "ok":
            # 不是擁有者就靜靜 ack、不配對、卡片照樣有效
            if await self.guild_owner(guild_id) != user_id:
                LOG.info("discord pair press ignored (not the server owner)")  # 不記 ID
                return
            result, principal = discord_routes.claim_offer(self.db, message_id, nonce, channel_id, guild_id,
                                                           self.clock())
            if result in ("wrong", "none"):
                return
        text = discord_routes.PAIR_EXPIRED
        if result == "ok" and not registered:
            try:
                transport.link(self.db, principal, "discord", user_id)
            except sqlite3.Error as exc:
                LOG.warning("discord pairing not saved (%s)", type(exc).__name__)
                return
            self.channel_for(principal)
            LOG.info("discord owner paired by button")  # 不記 ID
            text = discord_routes.PAIR_DONE
        tp = self.tp()
        if tp is not None and self.http is not None:
            try:
                await tp.patch_message(self.http, channel_id, message_id,
                                       {"content": text, "components": [], "allowed_mentions": {"parse": []}})
            except Exception as exc:  # noqa: BLE001
                LOG.info("discord pair card edit skipped (%s)", type(exc).__name__)
        if text == discord_routes.PAIR_DONE:
            await self.refresh_pins(reset=True)


def build_client(discord, gateway):
    """照 discord.py 2.7.1：只開需要的 intents（伺服器、伺服器訊息、DM、訊息內容），事件轉給 gateway。"""
    intents = discord.Intents.none()
    intents.guilds = True
    intents.guild_messages = True
    intents.dm_messages = True
    intents.message_content = True  # 私人伺服器要讀文字內容（未驗證 bot 在 Developer Portal 勾選即可）
    intents.guild_reactions = True  # 他對她的話按了什麼表情（非特權 intent）
    intents.dm_reactions = True
    intents.typing = True  # 主人在打字的事件（非特權 intent；要能看到頻道）
    client = discord.Client(intents=intents)
    gateway.client, gateway.discord = client, discord
    library_hook = getattr(client, "before_identify_hook", None)

    async def before_identify_hook(shard_id, *, initial=False):
        """每次 IDENTIFY 前先看 Discord 的每日計數（identify_guard），再照 discord.py 原本的（非第一次等 5 秒）。"""
        await identify_guard(client)
        if library_hook is not None:
            await library_hook(shard_id, initial=initial)
    client.before_identify_hook = before_identify_hook

    @client.event
    async def on_ready():
        gateway.bot_id = discord_confirm.ME = getattr(client.user, "id", None)
        STATUS.update(state="connected", error="")
        transport.forget_sent()  # 重連前記的按鈕訊息不再管（只管這次連線送出的）
        gateway.spawn(gateway.refresh_pins(reset=True))  # 連上就重畫 #設定 的狀態欄、設定卡
        gateway.spawn(gateway.sync_presence(force=True))  # 連上就依旗標設一次狀態欄

    @client.event
    async def on_disconnect():
        if STATUS.get("state") == "connected":  # 斷線（discord.py 會自己重連）：設定頁、/health 看得到
            STATUS.update(state="disconnected", error="")

    @client.event
    async def on_resumed():
        STATUS.update(state="connected", error="")

    @client.event
    async def on_message(message):
        await gateway.on_message(message)

    @client.event
    async def on_interaction(interaction):
        await gateway.on_interaction(interaction)

    @client.event
    async def on_typing(channel, user, when):
        gateway.on_typing(channel, user)

    @client.event
    async def on_raw_reaction_add(payload):
        await gateway.on_reaction(payload, True)

    @client.event
    async def on_raw_reaction_remove(payload):
        await gateway.on_reaction(payload, False)

    return client


IDENTIFY_RESERVE = 2      # Discord 說今天只剩這麼多次 session start（含）以下才等
IDENTIFY_WAIT_MAX = 86400.0  # 最多等一天（reset_after 異常大時）


async def identify_guard(client, *, sleep=asyncio.sleep):
    """做法照 hikari／@discordjs/ws：
    IDENTIFY 前問 /gateway/bot 的 session_start_limit（Discord 自己的計數，bridge 重開幾次都準）。
    只在 remaining <= IDENTIFY_RESERVE 時等到 reset_after（留 warning、狀態欄寫 identify_limit）；
    還夠、問不到、回傳怪都照常 IDENTIFY（不誤擋）。Resume 不算次數、不經過這裡。回傳等了幾秒。"""
    try:
        _shards, _url, limit = await client.http.get_bot_gateway()
        remaining = int(limit["remaining"])
        reset_s = float(limit["reset_after"]) / 1000.0
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - 問不到就照舊連（discord.py 自己的退避還在）
        LOG.info("discord session start limit unknown (%s); identifying as usual", type(exc).__name__)
        return 0.0
    if remaining > IDENTIFY_RESERVE:
        return 0.0
    wait = min(max(reset_s, 0.0), IDENTIFY_WAIT_MAX)
    LOG.warning("discord identify paused: %s session starts left in this 24h window; waiting %.0fs", remaining, wait)
    STATUS.update(state="disconnected", error="identify_limit")
    await sleep(wait)
    return wait


async def run(client, token):
    """連線並一直跑（discord.py 自己會重連、resume）；停了只記型別，不記 token。"""
    try:
        await client.start(token)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - 例如 LoginFailure（token 錯）
        STATUS.update(state="stopped", error=type(exc).__name__)
        LOG.warning("discord gateway stopped (%s)", type(exc).__name__)
    finally:
        try:
            await asyncio.wait_for(client.close(), 5)
        except BaseException:  # noqa: BLE001 - 收尾失敗不影響其他工作
            pass


async def cleaner(gateway, *, first=FIRST_CLEAN, every=discord_routes.CLEAN_EVERY, sleep=asyncio.sleep):
    """#設定 清理：連上後約 1 分鐘第一次，之後每小時一次。只在 Gateway 跑著時存在（旗標關著根本不會起）。"""
    await sleep(first)
    while True:
        if STATUS.get("state") == "connected":
            try:
                await gateway.clean()
            except Exception as exc:  # noqa: BLE001 - 這一輪失敗，下一輪再來
                LOG.info("discord cleaner round failed (%s)", type(exc).__name__)
        await sleep(every)


PRESENCE_MAX = 128  # Discord 自訂狀態最多 128 字


def presence_line(db):
    """bot 狀態欄那一行，依優先序不輪播：顯卡不是「一般」（遊戲中讓出、偵測到在玩、強制可用）
    就顯示顯卡那句；其他時間顯示她最近做的那件（xl_idle.doing_line，和聊天同一份；心事的名字不放，同伺服器的人都看得到）。
    沒在做什麼（或讀不到）就是顯卡那句（和以前一樣）。"""
    gpu = line_gpu_flag.label()
    if gpu != line_gpu_flag.LABEL_FREE or db is None:
        return gpu
    try:
        import xl_idle  # noqa: PLC0415
        doing = xl_idle.doing_line(db, limit=PRESENCE_MAX, public=True)
    except Exception:  # noqa: BLE001 - 狀態欄只是外觀
        doing = ""
    return doing or gpu


async def gpu_watch(gateway, *, every=GPU_WATCH, sleep=asyncio.sleep):
    """旗標檔被別的地方改了也跟上：和狀態欄顯示的不一樣才更新。
    自動讓路切換（偵測到在玩／玩完）也靠這裡跟上（最慢 30 秒）。
    她在做什麼換了也靠這裡跟上（最慢 30 秒）。"""
    while True:
        await sleep(every)
        if STATUS.get("state") != "connected":
            continue
        try:
            if gateway.presence_shown is None:  # on_ready 那次沒設成功：再試一次
                await gateway.sync_presence(force=True)
            elif presence_line(getattr(gateway, "db", None)) != gateway.presence_shown:
                await gateway.gpu_changed()
        except Exception as exc:  # noqa: BLE001 - 這一輪失敗，下一輪再來
            LOG.info("discord gpu watch round failed (%s)", type(exc).__name__)


async def supervise(client, token, gateway):
    """Gateway 連線＋清理工作綁在一起：連線停了（或被取消）清理也跟著停。顯卡旗標的檢查也一樣。"""
    loop = asyncio.get_running_loop()
    clean = loop.create_task(cleaner(gateway))
    watch = loop.create_task(gpu_watch(gateway))
    xl = getattr(gateway, "xl", None)  # 收發站的送件迴圈（沒有在回的就閒著）
    xl_tasks = [loop.create_task(xl.pump()), loop.create_task(xl.watch())] if xl is not None else []
    CURRENT["gateway"] = gateway
    try:
        await run(client, token)
    finally:
        if CURRENT.get("gateway") is gateway:
            CURRENT["gateway"] = None
        for task in xl_tasks:
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001
                pass
        watch.cancel()
        clean.cancel()
        try:
            await watch
        except BaseException:  # noqa: BLE001
            pass
        pending = list(gateway.background) + list(gateway.keepers)
        for task in pending:  # 續打的「輸入中…」等背景工作一起收掉，不留孤兒 task
            task.cancel()
        try:
            await clean
        except BaseException:  # noqa: BLE001
            pass
        for task in pending:
            try:
                await task
            except BaseException:  # noqa: BLE001
                pass


def can_pair_by_button(db, channels):
    """LINE 主人在、#設定 已經登記：設定頁的「配對 Discord」按鈕能用，Gateway 要先連著等人按。"""
    principal = line_principal(db, channels)
    return bool(principal) and bool(discord_routes.channel_of(db, principal, "settings"))


def tasks(db, http, channels, enqueue, *, loader=None, hooks=None):
    """條件都齊（有 token、裝了 discord.py、白名單不是空的或還能配對）才起 Gateway；否則記原因、回 []。
    還能配對＝有 Discord 配對碼（discord_pair.py --new 印的 /pair 那行），或 #設定 已登記（設定頁的「配對 Discord」按鈕）。"""
    channel = channels.get("discord")
    if channel is None or not getattr(channel, "token", ""):
        STATUS.update(state="no_token", error="")
        LOG.info("Discord enabled but no bot token; staying off")
        return []
    discord = (loader or load)()
    if discord is None:
        STATUS.update(state="unavailable", error="")
        LOG.warning("discord.py is not installed; Discord stays off")
        return []
    if not whitelisted(db) and not pairable(db, channels) and not can_pair_by_button(db, channels):
        STATUS.update(state="no_owner", error="")
        LOG.warning("no Discord identity in the transports table and pairing is not possible; Discord stays off")
        return []
    gateway = Gateway(db, channels, enqueue, http, hooks=hooks)
    client = build_client(discord, gateway)
    STATUS.update(state="starting", error="")
    return [asyncio.get_running_loop().create_task(supervise(client, channel.token, gateway))]

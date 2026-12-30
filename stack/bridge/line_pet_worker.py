"""桌寵背景工作：連 dsh-pet、判斷他在不在、選單、泡泡、心情動畫、桌面對話。

- bridge 開一個永不結束的工作（app.py lifespan），裡面兩個迴圈：
  1. tick：每 poll 秒一次。總開關、自動啟動、連線體檢、註冊選單、讀桌面狀態（本機，0 次模型呼叫）、
     不在就睡、回來叫醒、心情換動作。他剛回來、忙完一段只記成事實（xl_idle.note_pet_event，不叫模型）；
     要不要冒泡泡由閒時醒來的她決定，經 show_bubble 放上來。
  2. 選單長輪詢：右鍵「跟夥伴說話」開輸入框；「勿擾」等手動狀態；開始／結束用電腦等右鍵項目。
- 任何錯誤都吞掉、記次數、繼續；dsh-pet 沒開時什麼都不做，聊天不受影響。
- 程式名稱、視窗標題、對話原文不寫 log、不進資料庫；log 只記次數和原因代碼。
"""
import asyncio
import collections
import contextlib
import logging
import math
import os
import random
import secrets
import subprocess
import sys
import time
from pathlib import Path

import guard_events
from her_name import HER
import his_acts
import line_authz
import line_inner
import line_pet
import line_pet_act
import line_pet_n1conf
import line_pet_presence as presence
import pet_ask
import pet_lines
import pet_touch
import xl_app_run
import xl_idle
import xl_petstate

LOG = logging.getLogger("line_pet")
TALK, AUTO = f"跟{HER}說話", "恢復自動判斷"
HOLD_WHY = ("dnd", "game")  # show_bubble 只在勿擾、玩遊戲（全螢幕）時先收著（安全底線：不打斷遊戲）
DND = {"勿擾 1 小時": 1, "勿擾 2 小時": 2, "勿擾 4 小時": 4}
# 「我在用電腦／我離開一下」拿掉了：跟右鍵最上層「開始／結束用電腦」重複。
# 聊天時說「我離開一下」、設定頁的手動狀態照舊。
MENU = (TALK, *DND, AUTO)
# 右鍵原本的內建項目（本機修改 menu.js 後改送到這個 owner；target=web 所以桌面不會多長一份）
BALANCE, WEATHER, TODO, MURMUR, SLEEP, WAKE = "查看餘額", "查詢天氣", "待辦事項", "碎碎念", "睡覺", "起來"
START, STOP = "開始用電腦", "結束用電腦"  # 電腦沒在用就不要一直記錄
# 右鍵最上面原本是 dsh-pet 的「打開 AI 設定」（開 dsh-pet 自己的設定網頁）；改成打開夥伴的設定窗口
PANEL = "桌寵設定"
# 記憶面板 7 個按鈕（刪除、修改、失效、還原、待確認記下／丟掉、記住）在桌寵也點得到：
# 打開設定窗口的「🧠 記憶」頁（同一份 line_control_page／line_web_panel.act，不另寫一套）。不叫醒她、不叫模型。
MEMORY_TAB = "記憶管理"
TOOLS = (BALANCE, WEATHER, TODO, MURMUR, SLEEP, WAKE, START, STOP, PANEL, MEMORY_TAB, line_pet.TOUCH,
         line_pet.ANSWER)
N1_EVERY, N1_SETTLE, N1_RETRY = 2, 3, 30  # 秒：多久看一次設定、改完停多久才寫回 dsh-pet、失敗多久再試
EDGE = (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
MENU_WAIT_MS = 10000
ASKED = {BALANCE: "要{me}看還剩多少額度", WEATHER: "問{me}天氣", TODO: "要{me}看待辦", MURMUR: "要{me}說幾句話", SLEEP: "叫{me}去睡",
         WAKE: "叫{me}起來", START: "跟{me}說他開始用電腦了", STOP: "跟{me}說他不用電腦了"}  # his_acts：他按了選單的哪一項
SITUATIONS = {  # 每一句都講清楚是哪個互動
    MURMUR: "他在桌寵的右鍵選單點了「碎碎念」，想聽你說說話。",
    SLEEP: "他在桌寵的右鍵選單點了「睡覺」，要你在桌面上睡一下。",
    WAKE: "他在桌寵上把你叫醒了（右鍵「起來」或點你一下）。",
    STOP: "他在桌寵的右鍵選單點了「結束用電腦」：他要離開電腦了，接下來你不會看他在電腦上做什麼，桌寵會去睡。",
    START: "他在桌寵的右鍵選單點了「開始用電腦」：他回到電腦前開始用了，你又會知道他在電腦上做什麼。",
    WEATHER: "他在桌寵的右鍵選單點了「查詢天氣」。以下是查到的資料：\n",
}
ASK_BACK = "你回來了？"
# standby 開著時桌寵不參與：看起來就是在睡覺，不叫模型、不截圖、不讀螢幕、不存。
SLEEP_TALK = f"（呼……呼……{HER}睡得好熟）"
THINK_HINT = "嗯……我想一下喔。"  # 桌面對話她想比較久時先冒的泡泡
THINK_AFTER = 3.0  # 秒
PET_HINT_MS = 60000  # 泡泡最多掛 60 秒（dsh-pet 對話整體逾時也是 60 秒）
REACT_LIMIT, REACT_WINDOW = 3, 600  # 聊完當下的反應 10 分鐘最多做 3 次，聊很密時不要一直跳
MURMUR_EMPTY = "（嗯……一時想不到要說什麼）"
PHONE_ORIGINS = ("line", "discord", "app", "web")  # LINE／Discord／App 回話時跟著動：同一個 self_line 開關、他在電腦前才做
STATUS_POLL = 2.0  # 秒：多久看一次她是不是在想、在做事（只讀一列，不叫模型）
STATUS_HOLD = 15  # 秒：狀態動作演完之前，心情動作先別蓋過去
# 他在泡泡上按了「先不要」→ 用他的一句話告訴她（她要自己知道，不是只有程式知道）
DECLINED = "先不要，剛剛列的那幾件不用做（我在桌寵上按了「先不要」）"
ASK_GONE = "這個泡泡已經過期了，沒有送出任何東西。要的話再跟我說一次。"
TOUCH_MS = 8000  # 碰她時回的那一句掛幾毫秒
LINES_EVERY = 600  # 秒：多久看一次人設有沒有變（只比對指紋，有變才叫一次模型）
ACT_HOLD = 90  # 秒：她自己選了動作後，心情動作和聊完的反應先別蓋過去
INPUT_SCRIPT = Path(__file__).with_name("line_pet_input.py")
BRIDGE_URL = "http://127.0.0.1:18791"


CURRENT = {"runtime": None}  # 正在跑的 PetRuntime（run() 進出時設；Discord 那邊讀「他在電腦上做什麼」）


def open_window(url):
    """用 Edge 的 app 模式開一個自己的窗口（沒有網址列、分頁）；沒有 Edge 就用預設瀏覽器。"""
    if os.name != "nt":
        return False
    for path in EDGE:
        if os.path.exists(path):
            try:
                subprocess.Popen([path, f"--app={url}", "--window-size=1180,860"], close_fds=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=line_pet.CREATE_NO_WINDOW)
                return True
            except OSError as exc:
                LOG.warning("pet settings window failed (%s)", type(exc).__name__)
    try:
        os.startfile(url)  # noqa: S606  # 本機網址
        return True
    except OSError as exc:
        LOG.warning("pet settings window failed (%s)", type(exc).__name__)
        return False


def open_link(url):
    """泡泡上按「打開看完整」：用預設瀏覽器開 Discord 那個頻道。只開 Discord 的頻道連結。"""
    if os.name != "nt" or not str(url or "").startswith("https://discord.com/channels/"):
        return False
    try:
        os.startfile(url)  # noqa: S606  # 上面限定過網址
        return True
    except OSError as exc:
        LOG.warning("pet link failed (%s)", type(exc).__name__)
        return False


def _pythonw():
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    return str(quiet if quiet.exists() else exe)


def desk_fact(sender):
    """他現在在電腦上做什麼，一行事實。
    檢查和 app.desk_activity 同一套。"""
    runtime = CURRENT["runtime"]
    try:
        if runtime is None or not sender or sender != runtime.owner() or runtime.tracker.state != "active":
            return ""
        cfg = runtime.cfg()
        if cfg["line_activity"] != "on" or cfg["using"] == "off" or runtime.hushed(sender):
            return ""
        line = runtime.context_line(cfg)
    except Exception as exc:  # noqa: BLE001 - 少一行背景，照常回話
        LOG.info("desk fact skipped (%s)", type(exc).__name__)
        return ""
    return f"他現在在電腦前。{line}" if line else ""


class PetRuntime:
    """記憶體裡的桌寵狀態。外部依賴都可以注入（測試用假 dsh-pet、假模型、假桌面）。"""

    def __init__(self, db, owner, *, client=None, probe=None, last_line=None, write=None, answer=None,
                 mood=None, usage=None, starter=None, opener=None, tools=None, standby=None, said=None,
                 panel_opener=None, clock=time.time, presence_log=None, persona=None, write_lines=None):
        self.db, self.owner = db, owner
        self.standby = standby or (lambda sender: False)  # (sender) -> standby 開著嗎
        self.hush = False
        self.client = client or line_pet.Pet()
        self.probe = probe or presence.probe
        self.last_line = last_line or (lambda sender: None)
        self.write = write  # async (sender, situation) -> 泡泡文字
        self.answer = answer  # async (sender, text, cfg, line) -> 回覆文字
        self.mood = mood  # (sender) -> line_mood.pet_view 結果
        self.persona = persona  # () -> 她現在的人設文字（碰她的話照這份寫）
        self.write_lines = write_lines  # async (system, request) -> 她寫的那份 JSON 文字
        self.touch_last = ""  # 上一句碰她時回的話（不連講兩次一樣的）
        self.bubble_up = {"src": "", "until": 0.0}  # 現在掛著的泡泡（碰她的話不蓋掉她正在說的）
        self.usage = usage  # () -> {purpose: (次數, 輸入, 輸出)}（今天）
        self.starter = starter or line_pet.start
        self.opener = opener or self._open_input
        self.panel_opener = panel_opener or open_window  # (url) -> 有沒有打開
        self.link_opener = open_link
        self.asking = None  # 泡泡上正在等他按的那件事（見 _put_ask）
        self.ask_jobs = set()  # 他按了以後在背景做的事
        self.replies = 0  # 桌寵對話回了幾句：等著換成按鈕的時候又有新回覆，舊的就不放了
        self.bubble_lock = asyncio.Lock()  # 一次放一個泡泡：放上去和記下來要連在一起（見 _bubble_turn）
        self.n1 = {"imported": False, "pushed": None, "seen": None, "since": 0.0, "retry": 0.0, "saves": 0}
        self.tools = tools or {}  # {"balance"|"todo"|"weather": async (sender) -> 文字}
        self.said = said  # async (sender, text)：泡泡記進對話
        self.clock = clock
        self.tracker = presence.Tracker(presence_log)  # None＝正式紀錄檔（測試時不記）；給路徑＝記到那裡
        self.lock = asyncio.Lock()
        self.on = self.connected = self.menu_ok = self.tools_ok = self.ai_ok = self.moves_ok = self.tried_start = False
        self.stats = {"day": None, "count": 0, "last": None, "texts": []}
        self.counts = {"reads": 0, "bubbles": 0, "chats": 0, "errors": 0, "menu": 0}
        self.seen = None  # 最近一次桌面狀態（只在記憶體）
        self.chat_token = secrets.token_urlsafe(24)
        self.anim = {"category": None, "at": 0.0}
        self.status = {"state": "", "since": 0.0, "played": 0.0}  # 正在演哪個狀態
        self.reacts = collections.deque(maxlen=REACT_LIMIT)  # 最近幾次反應動作的時間
        self.desk = None  # line_desk_voice.Desk（語音＋看螢幕；app.py 接上）
        # 自己動：回話時選動作／位置、閒著時照「小日常」做事；每小時有上限
        self.act_budget = line_pet_act.Budget()
        self.hold_until = 0.0
        self.next_idle = None
        self.recent_acts = collections.deque(maxlen=4)
        self.rng = random  # 閒著挑動作（測試換成固定的）
        self.said_recent = collections.deque(maxlen=presence.SAID_KEEP)  # 最近冒過的泡泡（跨天，不重複講）
        # 勿擾／玩遊戲時她想說的話先收著（只在記憶體；結束後補最新一句，抄 MerZlin 的 QuietState hold，見 NOTICES.md）
        self.held = {"items": collections.deque(maxlen=5), "reason": None, "ended": None}

    # ---------- 設定與狀態 ----------
    def cfg(self):
        return presence.settings(self.db, self.owner())

    def health(self):
        """給 /health：純記憶體，不碰 dsh-pet、不碰資料庫。"""
        try:  # 她現在在做什麼（current_doing；桌寵狀態／設定頁顯示）
            doing = xl_idle.presence_text(self.db) if self.db is not None else ""
        except Exception:  # noqa: BLE001
            doing = ""
        return {"on": self.on, "reachable": self.connected, "version": self.client.status.get("version"),
                "state": self.tracker.state, "reason": self.tracker.reason,
                "manual": self.tracker.manual_view(self.clock()),  # 結束用電腦時 reason＝off
                "doing": doing}

    def hushed(self, sender=None):
        """standby 開著：桌寵睡覺、什麼都不做。判斷不了就當開著（最保守）。"""
        sender = sender or self.owner()
        if not sender:
            return False
        try:
            return bool(self.standby(sender))
        except Exception:  # noqa: BLE001
            return True

    # ---------- 泡泡／開視窗紀錄 ----------
    def note_bubble(self, src, ok=True):
        """記一筆「冒泡泡」：來源（proactive／ask_back／auto／menu／hint／reply／desk／relay）、當下狀態、全螢幕旗標。
        不記文字。記失敗不影響泡泡。"""
        try:
            self.tracker.note("bubble", self.clock(), src=str(src), ok=bool(ok))
        except Exception:  # noqa: BLE001
            pass

    def note_show(self, what, ok=True):
        """記一筆「開視窗」：start（啟動桌寵）／input（輸入框）／panel（設定頁）。"""
        try:
            self.tracker.note("show", self.clock(), what=str(what), ok=bool(ok))
        except Exception:  # noqa: BLE001
            pass

    def _bubble_turn(self):
        """一次只放（或收）一個泡泡，記下來的才會和畫面上的一致。替身物件沒有鎖就不鎖。"""
        return getattr(self, "bubble_lock", None) or contextlib.nullcontext()

    async def say(self, text, ms, src):
        """放一個普通泡泡；例外照樣往外丟（呼叫端原本怎麼處理就怎麼處理）。"""
        async with PetRuntime._bubble_turn(self):  # 用類別呼叫：app.pet_answer 會拿替身物件呼叫 hint_thinking
            return await PetRuntime._broadcast(self, text, ms, src)

    async def _broadcast(self, text, ms, src, ask=None):
        """放泡泡（dsh-pet /broadcast）並記一筆 bubble；要先拿到 _bubble_turn。
        ask：泡泡上的按鈕（_put_ask 用）；沒帶的泡泡蓋上去，原本等他按的那個就不在畫面上了。"""
        result = None
        try:
            result = await asyncio.to_thread(self.client.broadcast, text, ms, *((ask,) if ask else ()))
            if result is not None:
                self.asking = None
                if src not in ("reply", "hint", "ask"):  # 她主動說了別的：接著的「好」不一定是在回那張清單
                    line_authz.talked_over(self.owner(), "pet")
                self.bubble_up = {"src": src, "until": getattr(self, "clock", time.time)() + ms / 1000}
            return result
        finally:
            PetRuntime.note_bubble(self, src, result is not None)

    def today(self, now):
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if self.stats["day"] != day:
            self.stats = {"day": day, "count": 0, "last": self.stats.get("last"), "texts": []}
        return self.stats

    def tokens_today(self):
        try:
            summary = self.usage() if self.usage else {}
        except Exception:  # noqa: BLE001 - 讀不到用量就當 0，但不冒泡泡更保險：回很大
            return 10 ** 9
        count, prompt, completion = summary.get("pet", (0, 0, 0))
        return int(prompt) + int(completion)

    # ---------- tick ----------
    async def tick(self):
        async with self.lock:
            return await self._tick()

    async def _tick(self):
        sender = self.owner()
        cfg = presence.settings(self.db, sender)
        self.on = cfg["pet_on"] == "on"
        if not self.on:
            self.connected = self.menu_ok = self.tools_ok = self.ai_ok = self.moves_ok = False
            self.n1["pushed"] = None
            return []
        if cfg["autostart"] == "on" and not self.tried_start:
            self.tried_start = True  # 每次 bridge 開機只試一次；他從系統匣退出就不硬開回來
            started = await asyncio.to_thread(self.starter)
            self.note_show("start", isinstance(started, str) and started.startswith("桌寵開了"))  # 已經開著＝沒有新視窗
        if self.client.info is None:
            self.connected = await asyncio.to_thread(self.client.check)
        if not self.connected or self.client.info is None:
            self.connected = self.menu_ok = self.tools_ok = self.ai_ok = self.moves_ok = False
            self.n1["pushed"] = None  # 重新連上後再對一次 dsh-pet 的設定（只有不一樣才寫）
            return []
        if not self.menu_ok:
            result = await asyncio.to_thread(self.client.menu, MENU)
            self.menu_ok = bool(isinstance(result, dict) and result.get("ok"))
        if not self.tools_ok:
            result = await asyncio.to_thread(self.client.menu, TOOLS, line_pet.TOOLS_OWNER, "web")
            self.tools_ok = bool(isinstance(result, dict) and result.get("ok"))
        if not self.ai_ok:  # dsh-pet 內建「對話」框改接夥伴（權杖每次 bridge 開機重產，所以每次連上都重寫）
            result = await asyncio.to_thread(self.client.ai_settings, f"{BRIDGE_URL}/pet/v1", self.chat_token)
            self.ai_ok = bool(isinstance(result, dict) and result.get("model") == line_pet.AI_MODEL)
        if not self.moves_ok:  # 桌寵多了我們沒列過的動作 → 自動取名存起來給她用
            main = await asyncio.to_thread(self.client.config)
            if isinstance(main, dict) and "animations" in main:
                line_pet_act.save_moves(self.db, line_pet_act.own_moves(main))
                self.moves_ok = True
        if self.hushed(sender):  # standby 開著：睡覺，連鍵鼠閒置都不讀、不冒泡泡、不換心情動作
            self.seen = None
            if not self.hush:
                self.hush = True
                await asyncio.to_thread(self.client.sleep)
                LOG.info("pet asleep")
            return []
        if self.hush:  # standby 關了：醒來（他不在電腦前就繼續睡，讓下面的狀態機照常判斷）
            self.hush = False
            self.tracker.last_tick = None
            self.anim = {"category": None, "at": 0.0}
            if self.tracker.state != "away":
                await self.wake_up()
            LOG.info("pet awake")
        now = self.clock()
        seen = None  # 結束用電腦：什麼都不讀（連鍵鼠閒置都不看），直到他按「開始用電腦」
        if cfg["using"] != "off":
            seen = await asyncio.to_thread(self.probe, cfg["titles"] == "on" and cfg["apps"] == "on")
            self.counts["reads"] += 1
        self.seen = seen
        events = self.tracker.update(cfg, seen, now, self.last_line(sender))
        for name, data in events:
            await self.on_event(cfg, sender, name, data, now)
        try:
            await self.hold_tick(cfg, sender, now)
        except Exception as exc:  # noqa: BLE001
            self.counts["errors"] += 1
            LOG.warning("pet hold tick failed (%s)", type(exc).__name__)
        await self.mood_tick(cfg, sender, now)
        await self.idle_tick(cfg, sender, now)
        return events

    async def wake_up(self):
        """叫醒桌寵，接著伸個懶腰。她正在想、在做事、等他核准時不蓋掉那個狀態。"""
        await asyncio.to_thread(self.client.wake)
        now = self.clock()
        if xl_petstate.read(self.db, now)[0] not in xl_petstate.BUSY + ("approve",):
            xl_petstate.put(self.db, "waking", "", now, until=now + xl_petstate.WAKING_SHOW)

    async def on_event(self, cfg, sender, name, data, now):
        if name == "sleep":
            await asyncio.to_thread(self.client.sleep)
        elif name == "wake":
            await self.wake_up()
        elif name == "ask_back" and self.asking_now():
            LOG.info("pet ask-back skipped (asking)")  # 正在等他按的泡泡還在，不蓋掉
        elif name == "ask_back":
            await self.say(ASK_BACK, int(cfg["bubble_dismiss"]) * 60000, "ask_back")
        elif name == "back":
            line = self.context_line(cfg)
            await self.bubble(cfg, sender, now, f"他離開電腦大約 {max(1, data // 60)} 分鐘，剛回來。{line}")
        elif name == "segment":
            previous, minutes, app = data
            seen = self.seen or {}
            line = presence.prompt_line(cfg, app, seen.get("title"), minutes, previous)
            await self.bubble(cfg, sender, now, line or "他剛忙完一段，換去做別的事。")

    def context_line(self, cfg):
        seen = self.seen or {}
        if self.tracker.state != "active":
            return ""
        line = presence.prompt_line(cfg, seen.get("app"), seen.get("title"))
        return " ".join(part for part in (line, self.desk_line(cfg)) if part)

    def desk_line(self, cfg):
        """定時本機讀字整理的那一行；沒開、太舊、讀不到回空字串。"""
        try:
            return self.desk.activity_text(cfg) if self.desk else ""
        except Exception:  # noqa: BLE001
            return ""

    async def bubble(self, cfg, sender, now, situation):
        """桌寵看到的事（他剛回來、忙完一段）只記成事實，不叫模型、不冒泡泡。
        下一次閒時醒來她看得到，要不要說、說什麼她自己決定，經 show_bubble 放上來。standby 開著時不記。"""
        if self.hushed(sender) or not situation:
            return None
        try:
            xl_idle.note_pet_event(self.db, situation, now)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("pet event note failed (%s)", type(exc).__name__)
            return None
        LOG.info("pet event noted")
        return situation

    async def show_bubble(self, sender, text):
        """她（閒時會話／排程）決定在桌寵上說一句：回 "shown"／"held"／"off"。不叫模型。

        - held：勿擾或玩遊戲（全螢幕）：安全底線，不打斷；他不在電腦前（away）：沒人看得到。
          設定「先記著」開著就收著，結束、他回到電腦前補最新一句。
          他正在打字（他自己開的「停手一下才冒」）：一定收著，停手幾秒後補講（只是晚幾秒，不丟）。
        - 其他情況一律放。"""
        text = str(text or "").strip()
        sender = sender or self.owner()
        if not text or not sender:
            return "off"
        cfg = presence.settings(self.db, sender)
        if cfg.get("pet_on") != "on" or cfg.get("bubble", "on") != "on" or self.hushed(sender):
            return "off"  # 他自己的開關（不是系統閘門）
        if self.reachout_off(cfg, sender):
            LOG.info("pet show skipped (reachout-off)")
            return "off"
        if not self.connected or self.client.info is None:
            LOG.info("pet show skipped (n1-off)")
            return "off"
        why = presence.quiet_reason(self.tracker, cfg)
        if why not in HOLD_WHY and self.tracker.state == "away":
            why = "away"  # 他不在電腦前（鎖螢幕、睡眠、離開很久）：放了也沒人看到，先收著等他回來
        if why is None and self.asking_now():
            why = "asking"  # 泡泡上有事在等他按：先不蓋掉，他按完再講
        if why in HOLD_WHY + ("away", "typing", "asking"):
            self.hold(cfg, why, text)
            LOG.info("pet show held (%s)", why)
            return "held"
        return "shown" if await self._show(cfg, sender, text) else "off"

    async def _show(self, cfg, sender, text):
        now, ms = self.clock(), int(cfg["bubble_dismiss"]) * 60000
        said, choices = pet_ask.parse_choices(text)
        text = pet_ask.with_choices(said, choices)
        try:
            result = (choices and await self._put_ask(sender, "question", said, ms, "proactive", choices=choices)
                      or await self.say(text[:400], ms, "proactive"))
        except Exception as exc:  # noqa: BLE001
            self.counts["errors"] += 1
            LOG.warning("pet show failed (%s)", type(exc).__name__)
            return False
        if result is None:
            return False
        stats = self.today(now)
        stats["count"] += 1
        stats["last"] = now
        stats["texts"].append(text)
        self.said_recent.append(text)
        self.counts["bubbles"] += 1
        LOG.info("pet bubble shown; today=%d", stats["count"])
        try:
            import line_deliver  # noqa: PLC0415
            line_deliver.record_proactive(self.db, sender, "pet", now, channel=line_deliver.PET_CHANNEL)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("pet bubble quota record failed (%s)", type(exc).__name__)
        try:
            import line_reachout  # noqa: PLC0415 - 桌寵上說的話：大腦下一輪帶進會話
            line_reachout.said(self.db, sender, text, "pet")
        except Exception as exc:  # noqa: BLE001
            LOG.warning("pet bubble said record failed (%s)", type(exc).__name__)
        await self.remember_said(cfg, sender, text)
        return True

    def reachout_off(self, cfg, sender):
        """他關了「主動找你」、而且設定「主動找你關掉時，桌寵泡泡也一起停」開著（他自己的選擇）。讀不到就不擋。"""
        if cfg.get("bubble_reachout", "on") != "on":
            return False
        try:
            import line_reachout  # noqa: PLC0415
            return str(line_reachout.setting(self.db, sender, "reachout")) == "off"
        except Exception:  # noqa: BLE001
            return False

    def hold(self, cfg, why, text):
        """勿擾、玩遊戲、他不在時她想說的話先收著（設定「勿擾／玩遊戲時想說的話先記著」）；
        打字中、泡泡上有事在等他按時一律收著（等一下就講，不受那個設定影響）。log 只記原因代碼。"""
        if why not in ("typing", "asking") and cfg.get("bubble_hold", "on") != "on":
            return False
        limit = max(1, int(cfg.get("hold_max") or 5))
        if self.held["items"].maxlen != limit:
            self.held["items"] = collections.deque(self.held["items"], maxlen=limit)
        self.held["items"].append(text)
        self.held["reason"], self.held["ended"] = why, None
        return True

    async def hold_tick(self, cfg, sender, now):
        """勿擾／玩遊戲結束、他回到電腦前，補最新那一句（其他的是同一段時間的舊話，丟掉）。
        結束超過 HOLD_TTL 還沒講出來就丟掉；設定關了就清掉。"""
        items = self.held["items"]
        if not items:
            return None
        if self.held["reason"] not in ("typing", "asking") and cfg.get("bubble_hold", "on") != "on":
            items.clear()
            return None
        why = presence.quiet_reason(self.tracker, cfg)
        if why in HOLD_WHY + ("typing",) or self.asking_now():
            self.held["ended"] = None
            return None
        if self.held["ended"] is None:
            self.held["ended"] = now
        if now - self.held["ended"] > presence.HOLD_TTL:
            LOG.info("pet held bubble dropped (too old)")
            items.clear()
            return None
        if self.tracker.state != "active" or self.hushed(sender):
            return None
        text = items[-1]
        if await self._show(cfg, sender, text):
            items.clear()
            return text
        return None

    async def remember_said(self, cfg, sender, text):
        """她自己冒的泡泡記進對話，之後聊天時知道自己說過什麼。"""
        if not self.said or self.hushed(sender):  # 一律記
            return False
        try:
            await self.said(sender, text)
            return True
        except Exception as exc:  # noqa: BLE001
            LOG.warning("pet bubble record failed (%s)", type(exc).__name__)
            return False

    # ---------- 心情動畫 ----------
    async def mood_tick(self, cfg, sender, now):
        """心情有開、讀得到才換動作；讀不到或沒開只留待機。同一個心情至少停 mood_stay 分鐘才換。"""
        if cfg["mood_anim"] != "on" or not self.mood or self.tracker.state == "away" \
                or self.tracker.reason == "fullscreen":
            return None
        try:
            view = self.mood(sender) or {}
        except Exception:  # noqa: BLE001
            return None
        if now < self.hold_until:  # 她剛自己選了動作：先讓它做完；這段時間冒出來的反應不補做
            if view.get("reaction_at"):
                self.anim["reaction_at"] = view.get("reaction_at")
            return None
        reaction = view.get("reaction") if view.get("on") else None
        if reaction and cfg.get("mood_react", "on") == "on":
            # 聊完當下的反應：馬上做一次，不等 mood_stay；反應還新鮮（line_mood.REACTION_TTL）
            # 就先停在反應，過了才回到心情的動作。
            if view.get("reaction_at") == self.anim.get("reaction_at"):
                if self.anim.get("reacting"):
                    return None
            else:
                self.anim["reaction_at"] = view.get("reaction_at")  # 同一個反應只做一次（不管有沒有被限次擋下）
                name = presence.mood_anim(cfg, reaction)
                if len(self.reacts) >= REACT_LIMIT and now - self.reacts[0] < REACT_WINDOW:
                    name = None
                if name:
                    self.reacts.append(now)
                    self.anim.update(category=None, reacting=True)
                    await asyncio.to_thread(self.client.anim, name)
                    return name
        self.anim["reacting"] = False
        category = view.get("category") if view.get("on") else None
        if not category and self.anim["category"] is not None:  # 她現在沒寫表情：不補動作，下次寫了再做
            self.anim.update(category=None, at=0.0)
        if not category or category == self.anim["category"]:
            return None
        if self.anim["category"] is not None and now - self.anim["at"] < int(cfg["mood_stay"]) * 60:
            return None
        name = presence.mood_anim(cfg, category)
        # 平靜或沒有對應動作（只留待機）不開始計時，心情一變馬上換，不會被空動作鎖住 mood_stay 分鐘
        held = now if name and category != "平靜" else 0.0
        self.anim = {"category": category, "at": held, "reaction_at": self.anim.get("reaction_at"), "reacting": False}
        if name:
            await asyncio.to_thread(self.client.anim, name)
        return name

    # ---------- 在想、在做事、等他核准、出錯 ----------
    async def status_tick(self, now=None):
        """照 xl_petstate 換動作；回做了哪個動作或 None。不扣「自己動」的每小時名額；閘門和自己動同一套。"""
        now = self.clock() if now is None else now
        state, at = xl_petstate.read(self.db, now)
        if not state:
            return None
        cfg = self.cfg()
        if cfg.get("status_anim", "on") != "on" or self.act_block(cfg, "status"):
            return None
        name, every = xl_petstate.ANIMS[state]
        again = state == self.status["state"] and (at == self.status["since"] or state in xl_petstate.BUSY)
        if again and (not every or now - self.status["played"] < every):
            return None  # 同一個狀態：隔 every 秒才再做一次；接著又想下一輪也不從頭再來
        self.status = {"state": state, "since": at, "played": now}
        self.hold_until = max(self.hold_until, now + STATUS_HOLD)
        await asyncio.to_thread(self.client.anim, name)
        return name

    async def status_loop(self):
        while True:
            try:
                await self.status_tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 只是加分，不能拖垮桌寵
                self.counts["errors"] += 1
                LOG.warning("pet status error (%s)", type(exc).__name__)
            await asyncio.sleep(STATUS_POLL)

    # ---------- 自己動 ----------
    def act_block(self, cfg, origin):
        """她自己動之前的硬性閘門。回原因或 None。"""
        if not self.on or not self.connected:
            return "off"
        if self.hush or self.hushed():
            return "standby"
        if cfg["using"] == "off":
            return "not-using"
        if self.tracker.state == "away":
            return "away"
        if self.tracker.reason in ("fullscreen", "dnd"):
            return self.tracker.reason
        if origin in PHONE_ORIGINS and (cfg["self_line"] != "on" or self.tracker.state != "active"):
            return "line-off"
        if origin == "idle" and cfg["self_idle"] != "on":
            return "idle-off"
        return None

    def act_plan(self, cfg, origin="chat", now=None):
        """回話前：這一則要不要讓她順便選動作／位置。回 {"note", "picked"}（回完 picked 由 app 填）或 None。"""
        act, move = cfg["self_act"] == "on", cfg["self_move"] == "on"
        if not (act or move) or self.act_block(cfg, origin):
            return None
        now = self.clock() if now is None else now
        if not self.act_budget.room(now, int(cfg["self_hourly"])):
            return None
        extra = line_pet_act.saved_moves(self.db)
        if origin != "chat":  # 從 Discord 聊，桌寵只是跟著動：用它自己那一份
            return {"note": line_pet_act.note(now, act, move, extra), "picked": None}
        note = line_pet_act.ways(now, act, move, extra)
        if act:
            note = line_pet_act.body(self.recent_acts[-1] if self.recent_acts else None, extra) + "\n" + note
        return {"note": note, "picked": None} if note else None

    async def perform(self, picked, cfg=None, origin="chat"):
        """真的去做她選的動作／位置。過閘門、扣每小時名額；回做了什麼 {"anim", "spot"} 或 None。"""
        cfg = cfg or presence.settings(self.db, self.owner())
        picked = picked or {}
        anim = picked.get("anim") if origin == "idle" or cfg["self_act"] == "on" else None
        spot = picked.get("spot") if origin != "idle" and cfg["self_move"] == "on" else None
        if spot and (self.desk is None or self.desk.corner is not None):
            spot = None
        if not (anim or spot):
            return None
        why = self.act_block(cfg, origin)
        if why:
            LOG.info("pet self act skipped (%s)", why)
            return None
        now = self.clock()
        if not self.act_budget.take(now, int(cfg["self_hourly"])):
            LOG.info("pet self act skipped (hourly cap)")
            return None
        done = {}
        try:
            if anim:
                await asyncio.to_thread(self.client.anim, anim)
                self.recent_acts.append(anim)
                done["anim"] = anim
            if spot and await self.desk.move_to(spot):
                done["spot"] = spot
        except Exception as exc:  # noqa: BLE001 - 只是加分
            LOG.warning("pet self act failed (%s)", type(exc).__name__)
        if done:
            self.hold_until = now + ACT_HOLD
            LOG.info("pet self act (%s): %s", origin, " ".join(sorted(done)))
        return done or None

    async def idle_tick(self, cfg, sender, now):
        """閒著時大約每 self_every 分鐘（前後抖一點）照她自己寫的「小日常」做一件事；不叫模型。"""
        if cfg["self_idle"] != "on":
            self.next_idle = None
            return None
        every = int(cfg["self_every"]) * 60
        if self.next_idle is None:
            self.next_idle = now + random.uniform(0.6, 1.4) * every
            return None
        if now < self.next_idle:
            return None
        self.next_idle = now + random.uniform(0.6, 1.4) * every
        if now < self.hold_until or self.anim.get("reacting"):
            return None
        try:
            routine = presence.pool(self.db, sender).get("routine") or []
        except Exception:  # noqa: BLE001
            routine = []
        weighted = cfg.get("idle_weights", "on") == "on"
        mood = None
        if cfg.get("mood_idle", "on") == "on" and self.mood:
            try:
                view = self.mood(sender) or {}
            except Exception:  # noqa: BLE001
                view = {}
            mood = view.get("category") if view.get("on") else None
        if mood and self.rng.random() >= line_pet_act.move_chance(mood):  # 沒精神時一半機會這次不動
            LOG.info("pet idle skipped (mood)")
            return None
        anim = line_pet_act.pick_idle(routine, now, self.recent_acts, rng=self.rng, weighted=weighted, mood=mood)
        return await self.perform({"anim": anim}, cfg, "idle") if anim else None

    # ---------- 選單 ----------
    async def menu_loop(self, owner=line_pet.OWNER):
        """長輪詢一個 owner 的點擊。夥伴自己的選單、改接過來的內建項目各一條。"""
        flag = "menu_ok" if owner == line_pet.OWNER else "tools_ok"
        handle = self.on_menu if owner == line_pet.OWNER else self.on_tool
        while True:
            try:
                if not (self.on and self.connected and getattr(self, flag)):
                    await asyncio.sleep(3)
                    continue
                labels = await asyncio.to_thread(self.client.menu_events, MENU_WAIT_MS, owner)
                if labels is None:  # dsh-pet 重開過或連不上：下一輪 tick 重新註冊（AI 設定也重寫）
                    setattr(self, flag, False)
                    self.ai_ok = False
                    await asyncio.sleep(2)
                    continue
                for label in labels:
                    await handle(label)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 這個迴圈不能停
                self.counts["errors"] += 1
                LOG.warning("pet menu loop error (%s)", type(exc).__name__)
                await asyncio.sleep(5)

    async def on_menu(self, label):
        self.counts["menu"] += 1
        now = self.clock()
        if label == TALK:
            opened = await asyncio.to_thread(self.opener)
            self.note_show("input", opened)
            return "talk"
        if label in DND:
            self.tracker.set_manual("dnd", now, DND[label])
        elif label == AUTO:
            self.tracker.set_manual("auto", now)
        else:
            return None
        await self.tick()  # 馬上套用（睡覺／叫醒）
        return self.tracker.manual["mode"]

    async def on_tool(self, label):
        """右鍵內建項目（餘額、天氣、待辦、碎碎念、睡覺、起來）都經過夥伴。結果放泡泡。"""
        name, _, rest = label.partition("#")
        if name == line_pet.TOUCH:  # 他碰了她 → 記一件事實、回一句她先寫好的話，不叫模型
            count, _, how = rest.partition("#")
            await self.touched(int(count) if count.isdecimal() else 1, how or "tap")
            return name
        if name == line_pet.ANSWER:
            code, _, what = rest.partition("#")
            await self.answered(code, what)
            return name
        if label not in TOOLS:
            return None
        self.counts["menu"] += 1
        sender = self.owner()
        if label in (PANEL, MEMORY_TAB):  # 只是打開設定窗口，不叫醒她、不叫模型
            url = self.panel_url(sender, "mem" if label == MEMORY_TAB else "pet")
            if url:
                opened = await asyncio.to_thread(self.panel_opener, url)
                self.note_show("panel", opened)
            return label
        cfg = presence.settings(self.db, sender)
        now = self.clock()
        text = ""
        if self.hushed(sender):  # standby 開著：右鍵什麼都叫不醒，也不查東西、不叫模型
            await self.say(SLEEP_TALK, 60000, "menu")
            return label
        if label in ASKED:
            his_acts.note(self.db, sender, f"在桌面上{ASKED[label]}", now, tell=label in (SLEEP, WAKE, STOP, START))
        try:
            if label == SLEEP:
                text = await self.murmur(SITUATIONS[SLEEP])
                self.tracker.set_manual("away", now)
                await self.tick()
            elif label == WAKE:
                self.tracker.set_manual("auto", now)
                await self.tick()
                text = await self.murmur(SITUATIONS[WAKE])
            elif label == STOP:
                text = await self.murmur(SITUATIONS[STOP])
                presence.set_option(self.db, sender, "using", "off")
                self.tracker.set_manual("auto", now)
                await self.tick()
            elif label == START:
                presence.set_option(self.db, sender, "using", "on")
                self.tracker.set_manual("auto", now)
                self.tracker.away_since = now  # 他自己說回來了：不要再多冒一句「你離開了多久」
                self.tracker.last_tick = None  # 關著的時候電腦睡過也沒關係，他人就在這裡
                await self.tick()
                text = await self.murmur(SITUATIONS[START])
            elif label == MURMUR:
                text = await self.murmur(SITUATIONS[MURMUR]) or MURMUR_EMPTY
            elif label == BALANCE and self.tools.get("balance"):
                text = await self.tools["balance"](sender)
            elif label == TODO and self.tools.get("todo"):
                text = await self.tools["todo"](sender)
            elif label == WEATHER and self.tools.get("weather"):
                facts = await self.tools["weather"](sender)
                if facts:
                    said = await self.murmur(SITUATIONS[WEATHER] + facts, limit=False)
                    text = said or facts
                else:
                    text = "天氣查不到耶，等一下再試？"
        except Exception as exc:  # noqa: BLE001 - 選單一個項目壞掉不影響其他
            self.counts["errors"] += 1
            LOG.warning("pet tool failed (%s)", type(exc).__name__)
            text = "這個我現在查不到，等一下再試？"
        if text:
            await self.say(text[:400], max(60000, int(cfg["bubble_dismiss"]) * 60000), "menu")
        return label

    async def touched(self, n=1, how="tap", place="", dev="desk"):
        """他碰了她（電腦桌寵、手機都走這裡，同一份紀錄）。回她當下說的那句（她沒寫就空字串）。
        電腦上的放泡泡；手機的只回文字給手機顯示。她正在說別的時不蓋掉，只記事實。"""
        sender = self.owner()
        if not sender or self.hushed(sender):
            return ""
        now, line = self.clock(), ""
        if presence.setting(self.db, sender, "touch_say") == "on":
            line = pet_lines.pick(pet_lines.load(self.db), how, place, n, last=self.touch_last, rng=self.rng)
        if line and dev == "desk":
            if self.bubble_up["src"] != "touch" and now < self.bubble_up["until"]:
                line = ""
            else:
                try:
                    line = line if await self.say(line, TOUCH_MS, "touch") is not None else ""
                except Exception as exc:  # noqa: BLE001 - 泡泡放不上去：事實照記
                    LOG.warning("pet touch line failed (%s)", type(exc).__name__)
                    line = ""
        self.touch_last = line or self.touch_last
        pet_touch.note(self.db, sender, n, now, how=how, place=place, dev=dev, said=line)
        return line

    # ---------- 泡泡上直接回答和核准（規則在 pet_ask，核准的帳在 line_authz） ----------
    def asking_now(self):
        """泡泡上還有事在等他按嗎。"""
        return bool(self.asking) and self.clock() < self.asking["until"]

    def can_ask(self, sender):
        cfg = presence.settings(self.db, sender)
        return (cfg.get("pet_on") == "on" and self.connected and self.client.info is not None
                and self.tracker.state == "active" and presence.quiet_reason(self.tracker, cfg) not in HOLD_WHY
                and not self.hushed(sender))

    async def ask_approval(self, sender, said, items, code, link=""):
        """她列了要他同意的事 → 泡泡。回有沒有真的放上去（看得到、有按鈕）。
        code 是 line_authz 那張一次性清單的碼，只留在這裡，不交給桌寵。link：在哪裡看得到完整的。"""
        if not items or not code or not self.can_ask(sender):
            return False
        text, whole = pet_ask.approval_text(said, items)
        if not whole:  # 泡泡裝不下、或清單被截過：不給核准鈕（目的：不讓他核准沒看到的東西）
            guard_events.note("PET_BUBBLE_CUT", "pet", "log", "pet")
        ms = int(line_authz.setting(self.db, sender, "authz_minutes")) * 60000
        return await self._put_ask(sender, "approval", text, ms, "ask", approvable=whole, code=code, link=link)

    async def ask_choice(self, sender, text, choices):
        """她問他一件事、附了選項。放不上按鈕就把選項的字一起放出來，不會不見。"""
        ms = max(60000, int(presence.settings(self.db, sender)["bubble_dismiss"]) * 60000)
        if self.can_ask(sender) and await self._put_ask(sender, "question", text, ms, "ask", choices=choices):
            return True
        await self.say(pet_ask.with_choices(text, choices)[:400], ms, "reply")
        return False

    async def _put_ask(self, sender, kind, text, ms, src, *, approvable=False, choices=(), code="", link="",
                       pages=()):
        """放一個有按鈕的泡泡。桌寵要回 ask＝true（套過 pet_bubble_patch）才算有放上去；沒有就收掉、回 False。
        kind：approval／question／more（一次裝不下，按一下看下一段）。"""
        number = secrets.token_hex(4)  # 泡泡自己的號碼：按鈕帶這個回來，不是核准的碼
        shown = kind if len(text) <= pet_ask.MAX_TEXT else "more"
        payload = {"id": number, "kind": shown, "approvable": bool(approvable), "choices": list(choices),
                   "next": shown == "more" and not link}  # 後面還有、又沒有頻道可開：按鈕寫「看下一段」
        async with self._bubble_turn():
            result = await self._broadcast(text[:pet_ask.MAX_TEXT], ms, src, payload)
            if not (isinstance(result, dict) and result.get("ask") is True):
                if result is not None:
                    await self._clear()
                return False
            self.asking = {"id": number, "sender": sender, "text": text, "code": code, "choices": tuple(choices),
                           "approvable": bool(approvable), "link": link, "pages": list(pages), "ms": ms, "kind": kind,
                           "until": self.clock() + ms / 1000}
            if approvable and code:
                line_authz.shown(sender, code, "pet")
            elif kind == "question":
                line_authz.talked_over(sender, "pet")
            return True

    async def answered(self, number, what):
        """他按了泡泡上的按鈕。號碼不是現在這個泡泡的不收；核准只走 line_authz.take_approval（一次性、會過期）。"""
        ask = self.asking
        if self.hushed(ask["sender"] if ask else None):
            return None
        if not ask or number != ask["id"]:  # 例如重開過，畫面上留的是舊泡泡：跟他說一聲（不蓋掉正在等他按的）
            if what != "close" and not self.asking_now():
                await self.say(line_authz.APPROVAL_GONE if what in ("allow", "reject") else ASK_GONE, 60000, "ask")
            return None
        if what == "open":
            return await self._open_ask(ask)
        if what == "close":  # 他把泡泡戳掉：只是收起來，不算同意也不算拒絕
            self.asking, self.bubble_up = None, {"src": "", "until": 0.0}
            his_acts.note(self.db, ask["sender"], f"把桌面上{his_acts.ME}要他選的泡泡收起來，沒有選", self.clock(), tell=True)
            return what
        sender = ask["sender"]
        if what == "allow" and ask["approvable"] and ask["code"]:
            self.asking = None
            items = line_authz.take_approval(sender, line_authz.APPROVE_PREFIX + ask["code"], db=self.db)
            if not items:
                await self.say(line_authz.APPROVAL_GONE, 60000, "ask")
                return None
            self._later(self.chat(line_authz.approved_task(items), approved=items))
        elif what == "reject" and ask["code"]:
            self.asking = None
            if not line_authz.decline(sender, ask["code"], self.db):
                await self.say(line_authz.APPROVAL_GONE, 60000, "ask")
                return None
            self._later(self.chat(DECLINED))
        elif what.startswith("choose:") and what[7:].isdecimal() and int(what[7:]) < len(ask["choices"]):
            self.asking = None
            choice = ask["choices"][int(what[7:])]
            line_authz.remember_suggestions(sender, [choice])  # 選項是她寫的字：和建議按鈕一樣不算直接授權
            self._later(self.chat(choice))
        else:
            return None
        return what

    async def _open_ask(self, ask):
        """「打開看完整」：Discord 來的開那個頻道；桌寵對話來的一段一段放給他看，看完也不給核准鈕。"""
        if ask["link"] and await asyncio.to_thread(self.link_opener, ask["link"]):
            return "open"
        pages = ask["pages"] or pet_ask.pages(ask["text"])
        page, rest = pages[0], pages[1:]
        if rest:
            await self._put_ask(ask["sender"], "more", page, ask["ms"], "ask", choices=ask["choices"], pages=rest)
        elif ask["choices"]:
            await self._put_ask(ask["sender"], "question", page, ask["ms"], "ask", choices=ask["choices"])
        else:
            await self.say(page, ask["ms"], "ask")
        return "open"

    def _later(self, coro):
        task = asyncio.create_task(coro)
        self.ask_jobs.add(task)
        task.add_done_callback(self.ask_jobs.discard)
        return task

    def ask_after(self, text):
        """回覆先照常出現，過幾秒才換成有按鈕的泡泡；text：換過去就看不到的那段話，留時間給他讀完。"""
        return min(20.0, 1.0 + len(text) / 8)

    async def _ask_from_reply(self, sender, text, pending, choices):
        """桌寵對話裡她列了要他同意的事、或附了選項：回覆先照常出現，接著換成有按鈕的泡泡。
        等的時候又有新回覆、或那張清單已經用掉／被新的取代：不放，免得舊的蓋掉新的。"""
        mine = self.replies
        pending = line_authz.split_deep(pending)[1]  # 深查要在 Discord 或 App 按才開得了
        try:
            if pending:
                action = line_authz.offer_items(self.db, sender, [tuple(p) for p in pending])
                code = line_authz.action_token(action)
                if not code:  # 核准這道關沒開：沒有要他按的東西
                    return
                together = text in pet_ask.approval_text(text, pending)[0]
                await asyncio.sleep(self.ask_after("" if together else text))
                if mine != self.replies or not line_authz.token_button(sender, code):
                    return
                if not await self.ask_approval(sender, text, [tuple(p) for p in pending], code) \
                        and not self.hushed(sender):  # 按鈕放不上去：她說的話和清單照樣留給他看
                    ms = max(60000, int(presence.settings(self.db, sender)["bubble_dismiss"]) * 60000)
                    said = pet_ask.plain_text(text, pending)
                    whole = pet_ask.approval_text("", [tuple(p) for p in pending])[0] in said  # 截掉的不算他看過
                    if await self.say(said, ms, "reply") is not None and whole:
                        line_authz.shown(sender, code, "pet")
            elif choices:
                await asyncio.sleep(self.ask_after(""))
                if mine == self.replies:
                    await self.ask_choice(sender, text, choices)
        except Exception as exc:  # noqa: BLE001 - 泡泡放不上去：沒有授權，什麼都不會動
            self.counts["errors"] += 1
            LOG.warning("pet ask failed (%s)", type(exc).__name__)

    async def lines_tick(self):
        """人設有變（或還沒寫過）→ 請她把碰她時要說的話寫一份存著。回有沒有寫好。"""
        sender = self.owner()
        touchable = self.on and self.connected or xl_app_run.RUN["live"] is not None  # 桌寵沒開，手機 App 也碰得到她
        if not (touchable and sender and self.persona and self.write_lines) or self.hushed(sender) \
                or presence.setting(self.db, sender, "touch_say") != "on":
            return False
        now, persona = self.clock(), self.persona()
        if not pet_lines.due(self.db, persona, now):
            return False
        pet_lines.tried(self.db, now)
        try:
            lines = pet_lines.parse(await self.write_lines(pet_lines.SYSTEM, pet_lines.request(persona)))
        except Exception as exc:  # noqa: BLE001 - 舊的先用著，隔天再試
            LOG.warning("pet lines not written (%s)", type(exc).__name__)
            return False
        if not lines:
            return False
        pet_lines.save(self.db, persona, lines, now)
        LOG.info("pet lines written (%d moments)", len(lines))
        return True

    async def lines_loop(self):
        while True:
            await asyncio.sleep(LINES_EVERY)
            try:
                await self.lines_tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 只是加分，不能拖垮桌寵
                self.counts["errors"] += 1
                LOG.warning("pet lines error (%s)", type(exc).__name__)

    async def murmur(self, situation, limit=True):
        """他在右鍵選單點了一項：夥伴用自己的口氣說一句（app 接到大腦 xl_pet.ask）；寫不出來回空字串。
        limit=False＝可以說兩三句。dsh-pet 自己到時間發的碎碎念／夢話（他沒點）不再叫模型。"""
        sender = self.owner()
        if not self.write or not sender or self.hushed(sender):
            return ""
        text = await self.write(sender, situation, long=not limit)
        return str(text or "").strip()[:300 if limit else 400]

    def heard(self, sender, text):
        """整句命令「勿擾 N 小時」（程式比對、不叫模型）。只看主人。"""
        if not sender or sender != self.owner():
            return None
        try:
            match = presence.match_phrase(text)
        except Exception:  # noqa: BLE001
            return None
        if not match:
            return None
        now = self.clock()
        self.tracker.set_manual("dnd", now, match[1])
        LOG.info("pet manual state from LINE (%s)", match[0])
        return match

    def him(self, how, hours=None):
        """她聽懂他要離開、回來了，或要安靜一陣子（工具 desk、聊完整理 xl_sort）。回現在記成什麼。"""
        mode = {"離開": "away", "回來": "here", "別吵": "dnd"}[how]
        hours = min(12, max(1, math.ceil(float(hours or 1)))) if mode == "dnd" else None
        self.tracker.set_manual(mode, self.clock(), hours)
        LOG.info("pet manual state from her (%s)", mode)
        return {"away": "記成他不在電腦前", "here": "記成他在電腦前", "dnd": f"接下來 {hours} 小時桌面上不吵他"}[mode]

    async def asked(self, args):
        """工具 desk：(照實的結果, 有沒有做成)。"""
        out, ok = [], True
        if args.get("him"):
            out.append(self.him(args["him"], args.get("hours")))
        spot = args.get("move_to")
        if spot:
            why = ("桌寵沒開" if not self.on or self.desk is None else "桌寵沒連上" if not self.connected
                   else "他在玩遊戲，我先躲在角落" if self.desk.corner is not None else "")
            moved = False
            if not why:
                try:
                    moved = await self.desk.move_to(spot)
                except line_pet_act.OneScreen:
                    why = "只有一個螢幕"
                except Exception as exc:  # noqa: BLE001 - 照實說沒動
                    LOG.warning("pet move failed (%s)", type(exc).__name__)
            ok = ok and bool(moved)
            out.append(f"移到{spot}了" if moved else f"沒有移動：{why or '桌寵沒有回應'}")
        return "；".join(out) + "。", ok

    def set_manual(self, mode, hours=None):
        self.tracker.set_manual(mode, self.clock(), hours)
        return self.tracker.manual_view(self.clock())

    # ---------- 桌面對話 ----------
    def _open_input(self):
        if not INPUT_SCRIPT.exists() or os.name != "nt":
            return False
        env = {**os.environ, "BUDDY_PET_URL": BRIDGE_URL, "BUDDY_PET_TOKEN": self.chat_token}
        try:
            subprocess.Popen([_pythonw(), "-I", "-X", "utf8", str(INPUT_SCRIPT)], env=env, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=line_pet.CREATE_NO_WINDOW)
        except OSError as exc:
            LOG.warning("pet input box failed (%s)", type(exc).__name__)
            return False
        return True

    def panel_url(self, sender, tab="pet"):
        """夥伴控制面板、直接到「桌寵和電腦」那頁；tab="mem"＝「🧠 記憶」頁（本機網址；鑰匙不寫 log）。"""
        if not sender:
            return None
        import line_web_panel  # noqa: PLC0415 - 設定頁模組很大，用到才載入
        line_web_panel.init(self.db)
        return f"{BRIDGE_URL}/panel#k={line_web_panel.key_for(self.db, sender)}&tab={tab}"

    # ---------- 原本 dsh-pet「桌寵設置」頁的外觀／手感（存在夥伴這邊，寫回 dsh-pet） ----------
    def n1_wanted(self, sender):
        """他在設定頁選過的 n1_* 項目（沒選過的不算，免得拿預設值蓋掉 dsh-pet 原本的值）。"""
        out = {}
        for name in line_pet_n1conf.FIELDS:
            value = line_inner.setting(self.db, sender, "pet_" + name)
            if value is not None and str(value) in presence.SETTINGS[name][1]:
                out[name] = str(value)
        return out

    async def n1_sync(self):
        if not (self.on and self.connected):
            return None
        sender = self.owner()
        if not sender:
            return None
        now, state = self.clock(), self.n1
        if not state["imported"]:  # 第一次：把 dsh-pet 現在的值抄進設定頁（剛好是選項之一才抄）
            main = await asyncio.to_thread(self.client.config)
            if main is None:
                return None
            options = {name: presence.SETTINGS[name][1] for name in line_pet_n1conf.FIELDS}
            have = self.n1_wanted(sender)
            for name, option in line_pet_n1conf.current(main, options).items():
                if option is not None and name not in have:
                    presence.set_option(self.db, sender, name, option)
            state["imported"] = True
        wanted = self.n1_wanted(sender)
        key = tuple(sorted(wanted.items()))
        if key == state["pushed"]:
            return None
        if key != state["seen"]:  # 剛改：等他改完（連按好幾個只寫一次，dsh-pet 每次存都會重開桌面程式）
            state["seen"], state["since"] = key, now
            return None
        if now - state["since"] < N1_SETTLE or now < state["retry"]:
            return None
        main = await asyncio.to_thread(self.client.config)
        if main is None:
            state["retry"] = now + N1_RETRY
            return None
        diff = line_pet_n1conf.changes(main, wanted)
        if diff:
            if not await asyncio.to_thread(self.client.save_config, line_pet_n1conf.body(main, wanted)):
                state["retry"] = now + N1_RETRY
                LOG.info("pet config save failed; retry later")
                return None
            state["saves"] += 1
            LOG.info("pet config saved (%d fields)", len(diff))
        state["pushed"] = key
        return diff

    async def n1_loop(self):
        while True:
            try:
                await self.n1_sync()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 這個迴圈不能停
                self.counts["errors"] += 1
                LOG.warning("pet config sync error (%s)", type(exc).__name__)
            await asyncio.sleep(N1_EVERY)

    async def reply(self, text, images=None, note="", voice=False, approved=None):
        """他在桌面打的字或用說的（dsh-pet「對話」框、夥伴自己的輸入框、快捷鍵）：交給夥伴的回話流程，和 LINE
        同一條（固定讀記憶、併進聊天、保存）。只回文字，不放泡泡。對話原文不進 log。
        images：data URL 清單（快捷鍵截圖、dsh-pet 對話框貼的圖），給預設回話模型看。
        voice：他是用說的、回覆會念出來（B）：換語音用的說話附註。
        approved：他剛在泡泡上按了「照這樣做」的那張清單（這一輪只授權清單上的）。"""
        sender = self.owner()
        if not self.answer or not sender:
            return ""
        if self.hushed(sender):  # standby 開著：不叫模型、不看圖、不存
            return SLEEP_TALK
        cfg = presence.settings(self.db, sender)
        self.counts["chats"] += 1
        acts = None
        try:
            line = " ".join(part for part in (self.context_line(cfg), note) if part)
            extra = {"images": list(images)} if images else {}
            if images and not voice:  # dsh-pet 對話框貼的圖＝他傳給她的（快捷鍵說話附的是程式截的畫面，不算）
                extra["sent"] = True
            if approved:
                extra["approved"] = approved
            if voice:
                extra["voice"] = True
            elif not images and self.desk is not None:  # 打字對話每一句附截圖（設定頁可關）
                shots, shot_note = await self.desk.chat_shots(cfg)
                if shots:
                    extra["images"] = shots
                    line = " ".join(part for part in (line, shot_note) if part)
            acts = self.act_plan(cfg, "chat")
            if acts:
                extra["acts"] = acts
            reply = await self.answer(sender, text, cfg, line, **extra)
        except Exception as exc:  # noqa: BLE001
            self.counts["errors"] += 1
            LOG.warning("pet chat failed (%s)", type(exc).__name__)
            reply = ""
        LOG.info("pet chat answered; chats=%d", self.counts["chats"])
        if acts and acts.get("picked"):
            await self.perform(acts["picked"], cfg, "chat")
        pending, choices = getattr(reply, "pending", None), getattr(reply, "choices", ())
        reply = str(reply or "").strip()
        self.replies += 1
        if pending or choices:
            self._later(self._ask_from_reply(sender, reply, pending, choices))
        return reply or "（我剛剛恍神了，再說一次？）"

    async def hint_thinking(self, job, after=THINK_AFTER):
        """dsh-pet 對話框：她想超過 after 秒還沒好，先冒泡泡說她在想（不說的話看起來像沒反應）。
        回傳有沒有冒；冒不出來（dsh-pet 沒開、設定關）就當沒冒。"""
        done, _ = await asyncio.wait({job}, timeout=after)
        sender = self.owner()
        if done or not sender or presence.setting(self.db, sender, "chat_hint") != "on":
            return False
        try:
            await PetRuntime.say(self, THINK_HINT, PET_HINT_MS, "hint")  # self 可能是 app.pet_answer 的替身物件
        except Exception as exc:  # noqa: BLE001 - 只是提示
            LOG.warning("pet thinking hint failed (%s)", type(exc).__name__)
            return False
        return True

    async def clear_hint(self):
        """答案已經回到 dsh-pet 對話框：收起「我想一下」那個泡泡。"""
        async with PetRuntime._bubble_turn(self):
            await PetRuntime._clear(self)

    async def _clear(self):
        try:
            await asyncio.to_thread(self.client.clear)
            self.bubble_up = {"src": "", "until": 0.0}
        except Exception as exc:  # noqa: BLE001
            LOG.warning("pet thinking hint clear failed (%s)", type(exc).__name__)

    async def show_later(self, job):
        """dsh-pet 對話框等不到（它整體 60 秒逾時）：答案好了再用泡泡補上。"""
        try:
            text = await job
        except Exception:  # noqa: BLE001
            return None
        if text:
            cfg = presence.settings(self.db, self.owner())
            await self.say(text[:300], max(60000, int(cfg["bubble_dismiss"]) * 60000), "reply")
        return text

    async def chat(self, text, approved=None):
        """夥伴自己的輸入框：先放「……」，回覆放泡泡。"""
        if not self.answer or not self.owner():
            return ""
        cfg = presence.settings(self.db, self.owner())
        await self.say("……", 60000, "reply")
        reply = await self.reply(text, approved=approved)
        await self.say(reply[:300], max(60000, int(cfg["bubble_dismiss"]) * 60000), "reply")
        return reply

    # ---------- 主迴圈 ----------
    async def run(self):
        CURRENT["runtime"] = self
        menu = asyncio.create_task(self.menu_loop())
        tools = asyncio.create_task(self.menu_loop(line_pet.TOOLS_OWNER))
        n1 = asyncio.create_task(self.n1_loop())
        status = asyncio.create_task(self.status_loop())
        lines = asyncio.create_task(self.lines_loop())
        try:
            while True:
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 這個工作不能結束（/health 會 503）
                    self.counts["errors"] += 1
                    LOG.warning("pet tick error (%s)", type(exc).__name__)
                try:
                    poll = int(self.cfg()["poll"])
                except Exception:  # noqa: BLE001
                    poll = 30
                await asyncio.sleep(poll)
        finally:
            if CURRENT["runtime"] is self:
                CURRENT["runtime"] = None
            menu.cancel()
            tools.cancel()
            n1.cancel()
            status.cancel()
            lines.cancel()


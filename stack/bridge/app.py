import asyncio
import contextvars
import hmac
import secrets
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse

import guard_events
from her_name import HER
from her_word import say
import proc_priority

proc_priority.apply()  # 要在下面這一大串匯入之前，滿載時啟動才不會慢
import app_inbox
import app_links
import app_past
import discord_dryrun
import line_authz
import line_care
import line_topics
import line_usage
import line_chart
import line_context
import line_memcheck
import line_memory
import line_memory_backup
import xl_quick
import line_menu
import ob_brain  # 她的大腦、工作模式用哪個模型
import line_panels
import build_info  # /health 的 commit、外掛警告
import line_embed  # /health 顯示向量壞掉、只剩關鍵字

import line_gpu_flag
import line_gpu_guard
import line_guard
import line_web_panel
import panel_tunnel
import pause_notes
import line_control_page
import line_control_status
import line_pet
import line_pet_act
import line_pet_history
import line_schedule
import schedule_host
import line_style
import line_text
import line_deliver
import line_feedback
import line_inner
import line_mood
import line_sqlite
import xl_sqlite
import line_reachout
import line_ownlife
import social_dm
import social_feed
import line_spend
import line_pet_worker
import xl_selfchange
import line_pet_presence
import line_desk_voice
import line_fish
import line_voice
import deep_dsh
import her_log  # 她自己的一本帳
import her_log_old  # 舊資料補進帳、每天對帳
import xl_mirror  # 照鏡子：/health 的 mirror 欄
import research
import web_boost
import first_setup  # 有 stack/personas 才開
import transport
import reply_pacing  # 等多久才回、引用回覆、被打斷留到下一輪、偶爾只回一兩個字（預設全關）
import discord_media  # Discord 收發檔案；這個模組不 import discord
import discord_routes  # Discord 頻道分工、#設定 清理；這個模組不 import discord
import ui_discord  # Discord 控制台、Modal、embed、select；這個模組不 import discord
import xl_guard  # /health 的備援狀態
import xl_host  # 收發站的設定（dc_interim_after 等）；這個模組不叫大腦、不開埠（只有 main 會）
import xl_after  # 大腦回完之後的事（共用 DB 交件匣，這裡補做）
import claude_search  # 她的 search 工具：代送 Claude 官方搜尋（金鑰只在 bridge）
import xl_forget  # 改「他的長期記憶」：她的 memory_change、/memory 刪除
import xl_recall_think  # 她開口前先想一下可能記得什麼
import xl_sort  # 她聊完靜下來整理的那張表
import xl_app_run  # 手機 App 這條通道（門口套件開著才載入）
import xl_app_say  # 系統通知在 App 多一份
import xl_channel  # 桌寵接大腦（HttpHost）
import pet_ask
import pet_lines
import xl_persona  # 一週改動的觀察線（/health）
import xl_voice  # Discord 用語音回
import notify_route  # speak_local：本機語音檔
import xl_pet  # 桌寵上說的話走 xl-host channel="pet"
import last_heard  # 他最後一次用 LINE／Discord 傳（桌寵判斷「他在用手機」）
from transport import (  # noqa: F401  # 舊名字照舊從 app 拿得到（測試、line_* 都用）
    URL_SPAN, DeepAnswer, SenderName, _fit, _outside_url, _size, _split_point, card_text, message_parts,
    sender_label, split_parts)
import dsh as dsh_client
from dsh import Dsh, DshError
from line_context import LineContext
from xl_base import Host, Suggested

LOG = logging.getLogger("buddy")


class DropConnectionReset(logging.Filter):
    """Windows 的 Proactor 在對方先斷線時會印 WinError 10054 整段堆疊，無害，濾掉。"""

    def filter(self, record):
        exc = record.exc_info[1] if record.exc_info else None
        if isinstance(exc, ConnectionResetError):
            return False
        return "10054" not in record.getMessage()


class RedactSecrets(logging.Filter):
    """寫 log 前把金鑰、token 遮掉：環境變數裡的祕密原文和 sk-／Bearer／JWT 這類樣式。
    祕密清單一分鐘重讀一次，不用每一行都讀檔。"""

    def __init__(self):
        super().__init__()
        self._secrets, self._at = [], 0.0

    def filter(self, record):
        if time.time() - self._at > 60:
            self._secrets, self._at = line_guard.known_secrets(), time.time()
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - 格式不對就照原樣交給 logging 處理
            return True
        clean, hits = line_guard.redact(message, self._secrets)
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        exc_clean, exc_hits = line_guard.redact(record.exc_text or "", self._secrets)
        if hits:
            record.msg, record.args = clean, None
        if exc_hits:
            record.exc_text = exc_clean
        return True


def setup_logging(directory):
    """寫一份跨重啟保留的日誌（line-app.log，2 MB×3 份輪替）；line-error.log 每次重啟會被覆蓋。"""
    from logging.handlers import RotatingFileHandler
    logging.getLogger("asyncio").addFilter(DropConnectionReset())
    if any(getattr(h, "_line_app", False) for h in LOG.handlers):
        return
    try:
        os.makedirs(directory, exist_ok=True)
        handler = RotatingFileHandler(os.path.join(directory, "line-app.log"),
                                      maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    except OSError:
        return
    handler._line_app = True
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    redact = RedactSecrets()
    handler.addFilter(redact)
    for other in logging.getLogger().handlers:  # 啟動腳本導到 line-error.log 的那一份也遮
        other.addFilter(redact)
    wire_loggers(handler)
    wire_late_loggers(handler)


LOG_ROOTS = ("buddy", "asyncio", "webread", "web_boost", "claude_search", "open_copy", "page_notes", "research", "guard_events", "her_log",
             "his_acts", "first_setup", "web_chat")


def bridge_logger(name):
    """橋接自己的 logger：buddy.*、line_*／line.*、deep_*、xl_*、查證和讀網頁；
    第三方套件（httpx、uvicorn）不算。"""
    first = name.split(".")[0]
    return first in LOG_ROOTS or first.startswith(("line", "deep_", "xl_"))


def wire_loggers(handler, names=None):
    """把 line-app.log 接到每個橋接 logger（原本只接 4 個，其餘模組的警告都只在 line-error.log、重啟就沒了）。
    上一層已經接好的子 logger 靠往上傳就會寫進去，不重複接。"""
    names = sorted(set(names if names is not None else logging.root.manager.loggerDict) | set(LOG_ROOTS[:2]))
    wired = []
    for name in names:
        if not bridge_logger(name):
            continue
        logger = logging.getLogger(name)
        if logger.level == logging.NOTSET or logger.level > logging.INFO:
            logger.setLevel(logging.INFO)
        if any(name.startswith(parent + ".") for parent in wired) and logger.propagate:
            continue
        if handler not in logger.handlers:
            logger.addHandler(handler)
        wired.append(name)
    return wired


def wire_late_loggers(handler):
    """啟動之後才載入的模組（她醒來的流程等，用到才 import）：建立 logger 的當下就接上，不用等下次重啟。
    走 logging 官方的 Manager.setLoggerClass：之後每個新的 logger 都由這個類別建立。"""
    manager = logging.Logger.manager
    base = manager.loggerClass or logging.getLoggerClass()

    class Late(base):
        def __init__(self, name, level=logging.NOTSET):
            super().__init__(name, level)
            if not bridge_logger(name):
                return
            self.setLevel(logging.INFO)
            top = name.split(".")[0]
            if top == name:
                self.addHandler(handler)
            elif bridge_logger(top) and handler not in logging.getLogger(top).handlers:
                wire_loggers(handler, [top])  # 接在最上層，下面的往上傳，同一行不會寫兩次

    manager.setLoggerClass(Late)


def describe(exc):
    """錯誤摘要：型別＋前 300 字訊息（HTTP 錯誤加狀態碼），不含使用者內容。"""
    text = " ".join(str(exc).split())[:300]
    if isinstance(exc, httpx.HTTPStatusError):
        text = f"HTTP {exc.response.status_code} {exc.request.url.path}"
        if not (exc.request.url.host or "").endswith("line.me"):  # LINE 的錯誤內容不進 log，只記狀態碼
            text += f": {exc.response.text[:200]}"
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__
DAY = 24 * 60 * 60
MAX_BODY = 256 * 1024
# 快速道：卡片／開關類指令（不會啟動長時間生成），在 DSH 或深度研究跑的時候也能立刻回。
CONTROL_CHANNELS = tuple(name for name, caps in transport.CAPS.items() if caps.controls)  # 有卡片、開關快速道的通道
FAST_JOB = "channel IN (%s) AND line_fast(prompt)" % ", ".join(f"'{name}'" for name in CONTROL_CHANNELS)
FAST_EXACT = frozenset(line_menu.CONTROL_COMMANDS) | {
    line_menu.MENU_PANEL, line_menu.MORE_PANEL, line_menu.HELP_PANEL, line_menu.NEW_CHAT,
    f"{line_menu.DSH_PANEL} new",
}
FAST_HEADS = frozenset({
    line_menu.MODELS_PANEL, line_menu.MODEL_PANEL, line_menu.REASONING_PANEL, line_menu.MEMORY_PANEL,
    line_menu.TASK_PANEL, *line_menu.DSH_SWITCH_PANELS, "/pc", "/pc-control", line_menu.UI_PANEL,
    line_menu.FEEDBACK, line_menu.VOICE_COMMAND,
})
MEDIA_PREFIX = "\x01media "  # internal job marker; real text starting with \x01 is dropped
MEDIA_MAX_BYTES = 20 * 1024 * 1024  # same cap as dsh_service.MAX_FILE_BYTES
MEDIA_MAX_FILES = 8
MEDIA_TTL = 10 * 60
RESULT_LABEL = "看結果"  # 有人直接打字而不是點按鈕
VOICE_LABEL = "🔊 聽語音"
VOICE_PENDING = {}  # sender -> {"task": 背景合成中的語音, "at": 開始時間}；只留最新一則
PENDING_MEDIA = {}  # sender -> (received_at, [{"name", "mime", "path"}]); bytes live on disk only
PC_GUIDANCE = say("要她用電腦做事：先開啟「工作模式」，再直接跟她說，或按「交辦工作」。")
LINE_PART = transport.LINE_LIMITS.part  # 4900 UTF-16 units per text bubble (LINE caps at 5000)
LINE_PARTS = transport.LINE_LIMITS.parts  # 4 bubbles per reply (LINE allows 5; one left for safety)
MORE_NOTE = "\n\n（還有後續內容，點「看結果」繼續看。）"
STILL_BUSY = "還在查，請稍等一下再點「看結果」。"
HELD_SEP = "\n\n——\n"
DEEP_JOB = {"task": None}  # at most one deep research job at a time, outside the main worker
PET = {"runtime": None, "chats": set()}  # 桌寵背景工作（lifespan 建好後放進來）；chats 留住對話 task 的參照
DEEP_BUSY = "上一個深度研究還在跑，完成後點「看結果」取回，再問下一題。"
DEEP_STARTED = ("深度研究開始了，通常要 10 到 20 分鐘。\n期間可以照常聊天；完成後點「看結果」"
                "（或隨便傳一句話）就會送給你，不會用到推播額度。")


HOME = transport.HOME  # 主人那一份設定、對話的名下（不是「LINE 這個平台」；平台分支才寫 channel.name == "line"）


def home(channel):
    """設定、模式、對話存在哪個通道名下：Discord 對到 LINE 主人那一份；LINE、IG 就是自己。"""
    return transport.home_name(channel)


def has_controls(channel):
    """這個通道有沒有卡片、開關、快速道（LINE、Discord）；IG 沒有。"""
    return transport.caps(channel).controls


def is_fast(prompt):
    """卡片／開關／查詢類指令走快速道；會啟動長時間生成的（/dsh <工作>、/deep <問題>、聊天）不算。"""
    if not isinstance(prompt, str):
        return False
    text = prompt.strip()
    if text in FAST_EXACT:
        return True
    head = text.partition(" ")[0]
    if head in FAST_HEADS:
        return True
    if head.lower() in research.COMMANDS:
        return (text.lower() in research.COMMANDS or research.parse_switch(text) is not None
                or text.lower() == f"{line_menu.DEEP_PANEL} ask")
    return False


@dataclass(frozen=True)
class Channel:
    name: str
    secret: str
    token: str
    owner: str
    pairing: str
    account: str = ""
    version: str = ""
    verify: str = ""

    @property
    def ready(self):
        if self.name == "discord":  # Gateway 不用 webhook 簽章：有 bot token 就算設定好（DISCORD_ENABLED 才會有這個通道）
            return bool(self.token)
        if self.name in ("app", "web"):  # 從自己的門口收（app_gateway、聊天頁），開著才有這個通道
            return True
        if not (self.secret and self.token):
            return False
        if self.name == "ig":
            return bool(self.account.isdecimal() and re.fullmatch(r"v\d+\.\d+", self.version) and self.verify)
        return True


def channel_settings(db=None):
    env = os.getenv
    channels = {
        # LINE 整個關掉了：這一列只剩主人的代號和 Discord 配對用的配對碼，沒有金鑰、不收不送
        "line": Channel("line", "", "", env("LINE_OWNER", ""), env("LINE_PAIR", "")),
        "ig": Channel("ig", env("IG_APP_SECRET", ""), env("IG_TOKEN", ""),
                      env("IG_OWNER", ""), env("IG_PAIR", ""), env("IG_ACCOUNT_ID", ""),
                      env("IG_GRAPH_VERSION", ""), env("IG_VERIFY_TOKEN", "")),
    }
    if transport.discord_enabled(db):  # Discord 預設關（設定頁開關／環境變數覆寫），關著時通道清單和以前完全一樣
        channels["discord"] = discord_channel()
    return channels


def discord_channel():
    """token 由 Line.ps1 從 line.clixml 的 DiscordToken 帶進來；owner 由 discord_gateway 收到白名單訊息時填 principal。
    pairing 留空：Discord 的配對在 discord_gateway 用 LINE 的配對碼做，enqueue 的 owners 配對路線永遠走不到。"""
    return Channel("discord", "", os.getenv("DISCORD_TOKEN", ""), "", "")


def verified(channel, supplied, body):
    digest = hmac.digest(channel.secret.encode(), body, "sha256")
    return hmac.compare_digest(f"sha256={digest.hex()}".encode(), supplied.encode())


def incoming(name, payload, account):
    if payload.get("object") == "instagram":
        for entry in payload.get("entry", []):
            if str(entry.get("id")) != account:
                continue
            for event in entry.get("messaging", []):
                message = event.get("message", {})
                sender = event.get("sender", {}).get("id")
                recipient = event.get("recipient", {}).get("id")
                if message.get("is_echo") or message.get("is_self") or str(sender) == account or str(recipient) != account:
                    continue
                yield message.get("mid"), sender, message.get("text"), None, event.get("timestamp")


def open_db():
    db = line_sqlite.connect(os.getenv("DB_PATH", "bridge.sqlite3"))
    db.execute(f"PRAGMA journal_size_limit={xl_sqlite.WAL_KEEP}")  # -wal 檔長大過後會縮回來
    db.row_factory = sqlite3.Row
    db.create_function("line_fast", 1, lambda prompt: int(is_fast(prompt)), deterministic=True)
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS owners (channel TEXT PRIMARY KEY, sender TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS chats (channel TEXT NOT NULL, sender TEXT NOT NULL,
            chat_id TEXT NOT NULL, PRIMARY KEY(channel, sender));
        CREATE TABLE IF NOT EXISTS model_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL,
            model TEXT NOT NULL, PRIMARY KEY(channel, sender));
        CREATE TABLE IF NOT EXISTS reasoning_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL,
            model TEXT NOT NULL, effort TEXT NOT NULL, PRIMARY KEY(channel, sender, model));
        CREATE TABLE IF NOT EXISTS jobs (channel TEXT NOT NULL, event_id TEXT NOT NULL,
            sender TEXT NOT NULL, prompt TEXT, reply TEXT, sent_at REAL NOT NULL,
            received_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
            PRIMARY KEY(channel, event_id));
        CREATE TABLE IF NOT EXISTS work_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL,
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)), changed_at REAL NOT NULL,
            PRIMARY KEY(channel, sender));
        CREATE TABLE IF NOT EXISTS dsh_sessions (channel TEXT NOT NULL, sender TEXT NOT NULL,
            session_id TEXT NOT NULL, PRIMARY KEY(channel, sender));
        CREATE TABLE IF NOT EXISTS research_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL,
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)), PRIMARY KEY(channel, sender));
        CREATE TABLE IF NOT EXISTS held_parts (id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT NOT NULL, sender TEXT NOT NULL, text TEXT NOT NULL,
            created_at REAL NOT NULL, seq REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS held_parts_owner ON held_parts (channel, sender, seq);
        CREATE TABLE IF NOT EXISTS deep_jobs (channel TEXT NOT NULL, sender TEXT NOT NULL,
            question TEXT NOT NULL, started_at REAL NOT NULL, status TEXT NOT NULL,
            PRIMARY KEY(channel, sender));
    """)
    with db:
        held_cols = {row[1] for row in db.execute("PRAGMA table_info(held_parts)")}
        if "claimed" not in held_cols:
            db.execute("ALTER TABLE held_parts ADD COLUMN claimed REAL")  # 正在送的答案（送成功才刪）
        # 舊版 held_answers（每人一列、串接）搬進 held_parts（每個答案各一列）後刪表；
        # line_pc_access 是已移除的「電腦控制」開關，一併刪掉。
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='held_answers'").fetchone():
            db.execute("""INSERT INTO held_parts (channel, sender, text, created_at, seq)
                          SELECT channel, sender, text, created_at, created_at FROM held_answers""")
            db.execute("DROP TABLE held_answers")
        db.execute("DROP TABLE IF EXISTS line_pc_access")
    line_schedule.init(db)
    line_care.init(db)
    line_voice.init(db)
    line_fish.init(db)
    line_inner.init(db)
    line_feedback.init(db)
    line_reachout.init(db)
    line_web_panel.init(db)
    # 她的改變帳啟動就建好，已存在的被看管表（人設、念頭、心情、設定）一起掛上
    # shadow trigger；表晚建的，第一次 begin 會補掛。建不起來只記一行，不擋 bridge 啟動（帳是紀錄、不是閘門）。
    try:
        with db:  # 第一次建帳的那一列當場 commit，不握著寫鎖
            xl_selfchange.init(db)
    except sqlite3.Error as exc:
        LOG.warning("self_change ledger init skipped (%s)", type(exc).__name__)
    return db


def work_is_enabled(db, channel, sender):
    row = db.execute(
        "SELECT enabled FROM work_preferences WHERE channel=? AND sender=?", (channel, sender),
    ).fetchone()
    return bool(row and row["enabled"])


def research_is_enabled(db, channel, sender):
    row = db.execute(
        "SELECT enabled FROM research_preferences WHERE channel=? AND sender=?", (channel, sender),
    ).fetchone()
    return bool(row and row["enabled"])  # 預設關閉：深度研究很耗 token，要用才開


def set_research(db, channel, sender, state):
    with db:
        db.execute(
            """INSERT INTO research_preferences VALUES (?, ?, ?) ON CONFLICT(channel, sender)
               DO UPDATE SET enabled=excluded.enabled""",
            (channel, sender, 1 if state == research.SWITCH_ON else 0),
        )


def apply_work_switch(db, sender, prompt, sent_at):
    if prompt not in (line_menu.DSH_ON, line_menu.DSH_OFF):
        return
    enabled = 1 if prompt == line_menu.DSH_ON else 0
    current = db.execute("SELECT enabled, changed_at FROM work_preferences WHERE channel=? AND sender=?",
                         (HOME, sender)).fetchone()
    if current is not None:
        if sent_at < current["changed_at"]:
            return  # 晚到的舊事件不能蓋過比較新的設定
        if sent_at == current["changed_at"] and enabled >= current["enabled"]:
            return  # 同一時間開和關都有：取「關」（保險開關）
    db.execute(
        """INSERT INTO work_preferences VALUES (?, ?, ?, ?) ON CONFLICT(channel, sender) DO UPDATE SET
           enabled=excluded.enabled, changed_at=excluded.changed_at""",
        (HOME, sender, enabled, sent_at),
    )


def dsh_session(db, channel, sender):
    row = db.execute(
        "SELECT session_id FROM dsh_sessions WHERE channel=? AND sender=?", (channel, sender),
    ).fetchone()
    return row["session_id"] if row else None


def hold_answer(db, channel, sender, text, *, front=False):
    """LINE 的 reply token 約 60 秒失效；過期後不用 push（計費），把答案暫存等使用者來取。
    每個答案各存一列；front=True 用於「這次送不完的後半段」，排在其他暫存答案前面。"""
    text = text if isinstance(text, str) and text.strip() else "（這次沒有產生內容。）"
    now = time.time()
    with db:
        if front:
            first = db.execute("SELECT min(seq) FROM held_parts WHERE channel=? AND sender=?",
                               (channel, sender)).fetchone()[0]
            seq = (first - 1) if first is not None else now
        else:
            seq = now
        db.execute("INSERT INTO held_parts (channel, sender, text, created_at, seq) VALUES (?, ?, ?, ?, ?)",
                   (channel, sender, text, now, seq))


CLAIM_STALE = 300  # 標成「正在送」超過 5 分鐘還沒結果（流程中途壞掉）就當沒人在送


class HeldText(str):
    """從暫存區讀出來、正在送的答案；ids 是那幾列，送成功才刪（drop_held），送失敗放回（release_held）。"""
    ids = ()


def _free(now=None):
    """還沒有人在送的暫存答案。"""
    return f"(claimed IS NULL OR claimed<{(now or time.time()) - CLAIM_STALE!r})"


def has_held(db, channel, sender):
    return bool(db.execute(f"SELECT 1 FROM held_parts WHERE channel=? AND sender=? AND {_free()} LIMIT 1",
                           (channel, sender)).fetchone())


def claim_held(db, channel, sender, budget=None):
    """讀出最早的暫存答案（不刪，只標成正在送）；多個答案在一次回覆的容量內就串起來，
    放不下的留著等下一次「看結果」。送成功呼叫 drop_held，送失敗 release_held。"""
    budget = LINE_PART * LINE_PARTS if budget is None else budget
    taken, ids, used = [], [], 0
    now = time.time()
    with db:
        rows = db.execute(f"SELECT id, text FROM held_parts WHERE channel=? AND sender=? AND {_free(now)} "
                          "ORDER BY seq, id", (channel, sender)).fetchall()
        for row in rows:
            size = _size(row["text"], "utf16") + (_size(HELD_SEP, "utf16") if taken else 0)
            if taken and used + size > budget:
                break
            taken.append(row["text"])
            ids.append(row["id"])
            used += size
        for ident in ids:
            db.execute("UPDATE held_parts SET claimed=? WHERE id=?", (now, ident))
    if not taken:
        return None
    out = HeldText(HELD_SEP.join(taken))
    out.ids = tuple(ids)
    return out


def release_held(db, ids):
    if ids:
        with db:
            db.executemany("UPDATE held_parts SET claimed=NULL WHERE id=?", [(i,) for i in ids])


MAYBE_SENT = "（剛剛可能已送過）\n"
# 請求已送到、回應沒回來：LINE 可能已經收下，下次再送會重複。連不上、逾時在連線階段的不算。
MAYBE_SENT_ERRORS = (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError)


def mark_maybe_sent(db, ids):
    """暫存答案前面註明「剛剛可能已送過」，下次「看結果」再送時他看得懂為什麼重複；已註明的不重複加。"""
    if ids:
        with db:
            db.executemany("UPDATE held_parts SET text=? || text WHERE id=? AND substr(text, 1, ?) != ?",
                           [(MAYBE_SENT, i, len(MAYBE_SENT), MAYBE_SENT) for i in ids])


def drop_held(db, ids):
    if ids:
        with db:
            db.executemany("DELETE FROM held_parts WHERE id=?", [(i,) for i in ids])


def take_held(db, channel, sender, budget=None):
    """讀出並直接刪掉（只給不需要送的地方用；要送的走 claim_held → 送成功 drop_held）。"""
    held = claim_held(db, channel, sender, budget)
    if held:
        drop_held(db, held.ids)
    return str(held) if held else None


# standby：「這段先不要記」。開關是 pause_notes.Store，lifespan 一開就放進來；設定頁最上面和聊天頁各有一顆按鈕會打開它。
# 開著時她照常回話，但不記、不看螢幕、不主動說，關掉以後照舊。
# 別的行程（聊天服務、她的工具）看 her_log 公布的那一份；其他檔講到 standby 都是問這一個。
STANDBY = {"store": None}


def standby_store():
    return STANDBY.get("store")


def standby_active(sender):
    store = standby_store()
    return bool(store is not None and sender and store.active(sender))


line_deliver.STANDBY_ON = standby_active  # 停著的時候不送主動訊息


her_log.SWITCH = standby_active


def result_waiting(db, channel, sender):
    """他有東西可以「看結果」：暫存區有答案、還有一則在排隊或在做、或深查在跑。
    都沒有的「看結果」照舊當一般聊天。"""
    if db.execute("SELECT 1 FROM held_parts WHERE channel=? AND sender=? LIMIT 1", (channel, sender)).fetchone():
        return True
    if deep_running():
        return True
    return bool(db.execute("SELECT 1 FROM jobs WHERE channel=? AND sender=? AND status IN ('queued','running') "
                           "AND prompt IS NOT NULL AND prompt<>? LIMIT 1",
                           (channel, sender, line_menu.RESULT_COMMAND)).fetchone())


def enqueue(db, channel, events, now, *, route=None):
    """route：route(sender, prompt, reply) 回 True 的一般訊息
    照樣過所有收件關卡（太舊、太長、不是主人、重送），但存成 status='xl'（舊 worker 不撿），
    交給大腦 xl-host 回；回傳這些 event_id。last_heard／reachout 看 jobs 的 received_at，不看狀態，
    所以收發站的話一樣算「他剛說過話」。快速道指令仍走舊路徑。"""
    overloaded = False
    routed = []
    with db:
        db.execute("DELETE FROM jobs WHERE received_at < ?", (now - 3 * DAY,))
        db.execute("DELETE FROM held_parts WHERE created_at < ?", (now - 3 * DAY,))
        owner_row = db.execute("SELECT sender FROM owners WHERE channel=?", (channel.name,)).fetchone()
        owner = channel.owner or (owner_row["sender"] if owner_row else "")
        pending = db.execute(
            f"SELECT count(*) FROM jobs WHERE status IN ('queued','running') AND NOT ({FAST_JOB})",
        ).fetchone()[0]
        for event_id, sender, prompt, reply, timestamp in events:
            if not all(isinstance(value, str) and value for value in (event_id, sender, prompt)):
                continue
            if not isinstance(timestamp, (int, float)) or not now - DAY < timestamp / 1000 <= now + 300:
                continue
            prompt = prompt.strip()
            if not prompt:
                continue
            if len(prompt) > 20000:  # LINE caps a text message at 10,000 chars; this is a safety net
                LOG.warning("%s message dropped: %d chars", channel.name, len(prompt))
                continue
            if not owner:
                # Pairing is possible only through an authenticated, fresh webhook.
                if len(channel.pairing) < 24 or not hmac.compare_digest(
                    prompt.encode(), f"/pair {channel.pairing}".encode()
                ):
                    continue
                db.execute("INSERT INTO owners VALUES (?, ?)", (channel.name, sender))
                owner = sender
                LOG.info("%s owner paired", channel.name)
                if channel.name != "line":
                    continue
                prompt = "/models"
            if sender != owner or prompt.startswith("/pair "):
                continue
            if db.execute(
                "SELECT 1 FROM jobs WHERE channel=? AND event_id=?", (channel.name, event_id)
            ).fetchone():
                continue
            if has_controls(channel) and prompt.strip() == RESULT_LABEL and result_waiting(db, channel.name, sender):
                prompt = line_menu.RESULT_COMMAND  # 打字「看結果」跟點按鈕一樣走快速道，不排在長任務後面
            control = has_controls(channel) and is_fast(prompt)
            xl = route is not None and not control and bool(route(sender, prompt, reply))
            if pending >= 10 and not control and not xl:  # 收發站有自己的排隊上限（xl-host 回 429）
                overloaded = True
                continue
            sent_at = timestamp / 1000
            db.execute(
                "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (channel.name, event_id, sender, prompt, reply, sent_at, now, "xl" if xl else "queued"),
            )
            if xl:
                routed.append(event_id)
                pet_heard(sender, prompt)  # 直接交大腦的不經過 process_turn，固定說法在這裡聽
                continue
            if control and prompt in (line_menu.DSH_ON, line_menu.DSH_OFF):
                apply_work_switch(db, sender, prompt, sent_at)
            if not control:  # 控制指令走自己的快速道，不吃一般訊息的容量
                pending += 1
    if overloaded:
        raise HTTPException(503, "Queue full")
    return routed


def pet_heard(sender, prompt):
    """桌寵：整句命令「勿擾 N 小時」；不叫模型，回話照常。他用講的由她聽懂（工具 desk）。
    LINE 和留在舊 worker 的在 process_turn 聽；Discord 直接交大腦的在 enqueue 聽。"""
    runtime = PET["runtime"]
    if runtime is None or not prompt or prompt.startswith(MEDIA_PREFIX):
        return
    try:
        runtime.heard(sender, prompt)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("pet phrase skipped (%s)", type(exc).__name__)


def line_chunk(text):
    """一次 LINE 回覆放得下的段落，和要留到下一次「看結果」的剩餘文字。"""
    return split_parts(text, LINE_PART, "utf16", LINE_PARTS, reserve=_size(MORE_NOTE, "utf16"))


async def send(http, channel, job, text, title, *, more=False, suggestions=(), voice=None, images=(),
               actions=(), names=(), actions_last=False, edit=None, files=(), humane=None):
    """files：Discord 才有的檔案附件（transport.Attachment kind="file"，DSH 回傳的檔）；LINE 不理。
    edit：Discord 先送的「處理中…」訊息 ID，答案直接改進那一則。
    humane：transport.Humane：引用、第一則什麼時候送、被打斷、打字殘影、原生語音；None＝照舊。
    text：字串、已切好的段落 list（LINE），或卡片 dict。more=True 時置頂「看結果」快捷鈕。
    names：每一則泡泡顯示的說話者名字（空字串＝照帳號名稱）。
    這裡只組和平台無關的東西（按鈕清單、附件），怎麼送交給 transport（Discord）。"""
    text = line_guard.redact_outgoing(text)  # 金鑰、token 一律不准送出去
    tp = transport.for_channel(channel)
    if not tp.limits.buttons:  # IG：只送文字
        return await tp.send(http, job, text, title)
    if suggestions:  # 點了跟他打字長得一樣：記下來，改動閘門才分得出「建議按鈕」（B 級）
        line_authz.remember_suggestions(job["sender"], [q[:300] for q in suggestions])
    # 模型附的建議追問：點一下就把那句話當成使用者的下一則訊息送出。
    asked = [transport.Button.say(question) for question in suggestions or ()]
    # 「🔊 聽語音」這類 postback 按鈕放最前面；actions_last放在建議按鈕後面、⚙️ 前面
    tapped = [transport.Button.from_line(action) for action in actions or ()]
    buttons = asked + tapped if actions_last else tapped + asked
    pin = transport.Button.command("看結果", line_menu.RESULT_COMMAND) if more else None
    attachments = [transport.Attachment("image", url) for url in images or ()]
    if voice:
        attachments.append(transport.Attachment("audio", voice[0], voice[1]))
    attachments.extend(item for item in files or () if isinstance(item, transport.Attachment))
    return await tp.send(http, job, text, title, buttons=buttons, pin=pin, attachments=attachments, names=names,
                         **({"edit": edit} if edit else {}),
                         **({"humane": humane} if humane else {}))


async def brain_keys(dsh):
    """哪些帳戶有存金鑰（只有有沒有）。讀不到回 None：不當成沒有金鑰，不擋他選。"""
    try:
        return await dsh.keys() if dsh else None
    except Exception as exc:  # noqa: BLE001
        LOG.info("key state unreadable (%s)", type(exc).__name__)
        return None


async def set_brain(db, dsh, *, model=None, effort=None):
    """換她的模型、思考程度（只有一組，她做的每件事都跟著）。三個設定介面都走這裡。
    寫進 options.json，dsh_service 下一輪開始前自己換，這裡不碰正在回的那一輪。"""
    before = ob_brain.picked()
    said = ob_brain.choose(model, effort, keys=await brain_keys(dsh))
    if ob_brain.picked() != before:
        xl_guard.note_main_ok(db)  # 他剛換了大腦：之前記著的「先用備援」不算了，下一則就用新選的
    return said


async def brain_card(db, dsh, *, model=None, effort=None):
    """Discord／LINE 的模型卡。帶 model／effort 就先換再畫。"""
    said = await set_brain(db, dsh, model=model, effort=effort) if (model or effort) else None
    return line_menu.brain_card(ob_brain.panel_state(await brain_keys(dsh)), said)


async def dsh_panel(db, dsh, job, prompt):
    key = (HOME, job["sender"])
    if prompt == f"{line_menu.DSH_PANEL} new":
        return "工作階段會自動延續，不需要開新的；長期記憶不受影響。"
    if prompt == line_menu.DSH_RELOAD:
        if not dsh:
            return "DSH 工作引擎尚未設定。請在電腦端啟動橋接。"
        try:
            await dsh.reload()
        except DshError as exc:
            return f"DSH 重新載入失敗：{exc}"
        return "已重新載入 DSH 設定。人格、權限與模型的變更會從下一個工作開始生效。"
    panel, _, choice = prompt.partition(" ")
    if panel in line_menu.DSH_SWITCH_PANELS:
        return await brain_card(db, dsh, **{
            "model" if panel == line_menu.DSH_MODEL_PANEL else "effort": choice.strip() or None})
    health = await dsh.health() if dsh else None
    online = bool(health and health.get("ready"))
    return line_menu.dsh_card(online, work_is_enabled(db, *key),
                              bool(dsh_session(db, *key)), ob_brain.line(),
                              error=(health or {}).get("error"))


VOICE_NOTE = "（這是語音訊息轉成的文字，可能有同音錯字，照意思理解；不用提到轉文字這件事）"
VOICE_FIX = ("你是語音辨識校對。把使用者給的辨識結果改成繁體中文（台灣用語），只修正明顯的同音錯字"
             "（例如「搅电话飞」→「繳電話費」、「發點」→「八點」），不要增刪內容、不要回答它，只輸出改好的那一句。")


CN_NUMERALS = set("零〇一二三四五六七八九十廿百千萬億兩")
SIMPLIFIED_NUMERALS = str.maketrans({"万": "萬", "亿": "億", "两": "兩"})


def keeps_numbers(original, fixed):
    """校對不能動日期和數字：原文的每一串阿拉伯數字都要還在，原文用到的中文數字字也都要還在。
    可以多（「發點」→「八點」是修同音字），不能少或換掉（「8日八點」→「9日九點」不行）。"""
    a, b = original.translate(SIMPLIFIED_NUMERALS), fixed.translate(SIMPLIFIED_NUMERALS)
    runs = re.findall(r"\d+(?:[.:：／/]\d+)*", b)
    for run in re.findall(r"\d+(?:[.:：／/]\d+)*", a):
        if run not in runs:
            return False
        runs.remove(run)
    return {c for c in a if c in CN_NUMERALS} <= {c for c in b if c in CN_NUMERALS}


@line_usage.tagged("voice")
async def polish_transcript(webui, text):
    """轉繁體並修同音錯字（DeepSeek 不推理，約 1 秒）；失敗或改得太多就用原文。"""
    try:
        fixed = await xl_quick.ask_text(webui, webui.model, VOICE_FIX, text, 400, timeout=20)
    except Exception as exc:  # noqa: BLE001 - 校對只是加分
        LOG.info("voice polish skipped (%s)", type(exc).__name__)
        return text
    fixed = fixed.strip().strip("「」\"")
    if fixed and not keeps_numbers(text, fixed):
        LOG.info("voice polish dropped: numbers or dates changed")
        return text
    return fixed if fixed and len(fixed) <= len(text) * 1.5 + 10 else text


class VoiceText(str):
    """語音訊息轉好的文字：process 會把它當成使用者打的字繼續處理。"""


class VoiceUnheard(str):
    """語音收到了，但轉不出文字。LINE 舊入口直接回這一句；Discord 交給她用自己的話說（discord_xl_media）。"""


VOICE_UNHEARD = VoiceUnheard("這段語音我沒聽清楚 😢 可以再錄一次，或直接打字給我嗎？")
VOICE_UNHEARD_TEXT = "（傳了一段語音訊息，沒有轉出文字）"
VOICE_UNHEARD_NOTE = ("【語音】他剛傳了一段語音，這次沒轉成文字，所以你不知道他說了什麼。"
                      "用你自己的話跟他說你沒聽清楚，請他再說一次或直接打字；不要猜內容。")

# 本機轉文字的接口：async (路徑, mime) → 文字（空字串＝聽不出來）。預設沒有；Fish 不能用才輪到它。
# 之後要裝（例如 faster-whisper）只要把這裡換成那個函式，下載模型要他先同意。
LOCAL_ASR = None


async def transcribe(webui, path, mime):
    """語音訊息轉文字：設定頁「聽寫用 Fish」開著用 Fish（轉繁體、去標記），Fish 出錯再試一次；
    還是不行就用本機的（LOCAL_ASR，預設沒有）。都沒有回空字串。"""
    try:
        with open(path, "rb") as audio:
            data = audio.read()
    except OSError as exc:
        LOG.warning("voice transcription failed (%s)", type(exc).__name__)
        return ""
    fish, model = FISH["client"], fish_asr_model()
    if fish and model and fish.ready():
        for _ in range(2):  # None＝Fish 出錯（連不上、逾時、5xx）：再試一次；聽得到但沒有字就不重複付費
            heard = await fish.asr(data, model=model, filename="voice.m4a", mime=mime or "audio/m4a", purpose="line")
            if heard is not None:
                break
        if heard and heard.get("text"):
            return heard["text"]
    if LOCAL_ASR is not None:
        try:
            return str(await LOCAL_ASR(path, mime) or "").strip()
        except Exception as exc:  # noqa: BLE001 - 本機的也壞了就照「沒聽清楚」
            LOG.warning("local transcription failed (%s)", type(exc).__name__)
    LOG.warning("voice transcription not available (no working speech-to-text)")
    return ""


class MediaCaption(str):
    """Discord 附件帶的文字說明：附件已經暫存好，這段文字就是對附件的指示（和 LINE 先傳檔再打字一樣）。
    raw 是他打的原文（改動閘門只看這個），str 本身可能多帶一行沒收到的附件說明。"""
    raw = ""


DISCORD_DOWNLOAD_FAILED = "下載附件失敗（Discord 的連結可能已過期），請重新傳送一次。"
APP_FILE_GONE = "檔案不在電腦上了，請重新傳送一次。"


def _discord_media_reason(kind, name, single, size=None):
    """一個附件沒收成的原因；只有一個附件時用和 LINE 一樣的句子。"""
    limit = MEDIA_MAX_BYTES // (1024 * 1024)
    if kind == "big":
        if single:
            if isinstance(size, int):
                return f"這個檔案有 {size // (1024 * 1024)} MB，超過上限 {limit} MB，請壓縮或分開傳。"
            return f"這個檔案超過上限 {limit} MB，請壓縮或分開傳。"
        return f"「{name}」超過上限 {limit} MB，沒收。"
    if kind == "empty":
        return "收到的附件是空的，請重新傳送一次。" if single else f"「{name}」是空的，沒收。"
    if kind == "host":
        return "這個附件不是 Discord 上傳的檔案，沒收。" if single else f"「{name}」不是 Discord 上傳的檔案，沒收。"
    return DISCORD_DOWNLOAD_FAILED if single else f"「{name}」下載失敗（連結可能已過期），沒收。"


async def receive_discord_media(http, channel, job, prompt, webui=None, local=None):
    """Discord 附件：一則訊息的附件（最多 8 個）一起收進 PENDING_MEDIA（和 LINE 同一份，跟著主人）。
    只下載 Discord CDN、不帶 token、不跟轉址、邊下邊算大小（宣告的大小先擋一次）。
    語音訊息（或只有一個帶長度的音訊檔）有 webui 就轉文字：ffmpeg 轉 m4a → transcribe，回 VoiceText。
    附件帶了文字說明 → MediaCaption（process_turn 當成對附件的指示）；沒有說明 → 照 LINE 回「已收到」。
    local：手機 App 傳的檔已經在這台電腦的檔案倉，local(編號) 回 (路徑, 大小, …) 或 None；
    只有「從哪裡拿」不同，其他每一步都一樣。"""
    try:
        meta = json.loads(prompt[len(MEDIA_PREFIX):])
        items = [item for item in meta["items"] if isinstance(item, dict)]
        if not items:
            raise ValueError("no items")
    except (ValueError, KeyError, TypeError, AttributeError):
        return "這個附件的資料不完整，請重新傳送一次。"
    caption = str(meta.get("caption") or "").strip()
    voice = meta.get("type") == "audio" and webui is not None and len(items) == 1
    notes = []
    dropped = meta.get("dropped") if isinstance(meta.get("dropped"), int) else 0
    skipped = meta.get("skipped") if isinstance(meta.get("skipped"), int) else 0
    if skipped > 0:
        notes.append(f"有 {skipped} 個附件不是 Discord 上傳的檔案，沒收。")
    held = PENDING_MEDIA.get(job["sender"])
    current = list(held[1]) if held and time.time() - held[0] < MEDIA_TTL else []
    if not current and held:
        clear_media(job["sender"])  # 過期的舊附件順手刪掉
    room = MEDIA_MAX_FILES if voice else MEDIA_MAX_FILES - len(current)
    if room <= 0:
        return f"一次最多收 {MEDIA_MAX_FILES} 個附件，請先告訴我要怎麼處理這些。"
    if len(items) > room:
        dropped += len(items) - room
        items = items[:room]
    if dropped > 0:
        notes.append(f"一次最多收 {MEDIA_MAX_FILES} 個附件，後面 {dropped} 個沒收。")
    single = len(items) == 1 and not dropped
    folder = media_dir()
    os.makedirs(folder, exist_ok=True)
    got, reasons = [], []
    for index, item in enumerate(items):
        name = discord_media.safe_name(item.get("name"), f"discord-{index + 1}")
        url, size = item.get("url"), item.get("size")
        if local is None and not discord_media.cdn_url(url):
            reasons.append(_discord_media_reason("host", name, single))
            continue
        if isinstance(size, int) and not isinstance(size, bool) and size > MEDIA_MAX_BYTES:
            reasons.append(_discord_media_reason("big", name, single, size))
            continue
        path = os.path.join(folder, os.urandom(12).hex() + ".part")
        try:
            if local is None:
                mime, length = await discord_media.download(http, url, path, MEDIA_MAX_BYTES)
            else:
                mime, length = "", await asyncio.to_thread(_copy_local, local, item.get("file"), path)
        except discord_media.TooBig:
            _remove(path)
            reasons.append(_discord_media_reason("big", name, single))
            continue
        except (discord_media.Expired, httpx.HTTPError, ValueError, OSError) as exc:
            _remove(path)
            LOG.warning("%s media download failed (%s)", channel.name, type(exc).__name__)
            reasons.append(_discord_media_reason("failed", name, single) if local is None
                           else APP_FILE_GONE if single else f"「{name}」不在電腦上了，沒收。")
            continue
        if not length:
            _remove(path)
            reasons.append(_discord_media_reason("empty", name, single))
            continue
        declared = discord_media.clean_mime(item.get("mime"))
        if not mime or (mime == "application/octet-stream" and declared):
            mime = declared or "application/octet-stream"
        got.append({"name": name, "mime": mime, "path": path})
    if not got:
        return "\n".join(reasons + notes) or DISCORD_DOWNLOAD_FAILED
    notes = reasons + notes
    if voice:
        source = got[0]["path"]
        target = source[:-len(".part")] + ".m4a"
        converted = await asyncio.to_thread(line_voice.file_to_m4a, source, target)
        _remove(source)
        text = await transcribe(webui, target, "audio/mp4") if converted else ""
        _remove(target)
        if not text:
            out = VoiceUnheard(VOICE_UNHEARD)
            out.caption = caption
            return out
        return VoiceText(f"{caption}\n{text}" if caption else text)
    # Discord 會把太長的貼上自動變成 message.txt。他貼的是字，不是檔案：讀回文字當成他說的話
    pasted, kept = line_deliver.paste_file_text(got)
    if pasted:
        for item in got:
            if item not in kept:
                _remove(item["path"])
        got = kept
        caption = f"{caption}\n\n{pasted}" if caption else pasted
        if not got:  # 只貼了長文：當一般文字（之前暫存的附件照舊跟著，等於「先傳檔再打字」）
            out = MediaCaption(caption + ("\n[附件備註：" + " ".join(notes) + "]" if notes else ""))
            out.raw = caption
            return out
    files = current + got
    PENDING_MEDIA[job["sender"]] = (time.time(), files)
    if caption:
        out = MediaCaption(caption + ("\n[附件備註：" + " ".join(notes) + "]" if notes else ""))
        out.raw = caption
        return out
    names = "、".join(item["name"] for item in files)
    text = f"已收到 {len(files)} 個附件：{names}\n請接著告訴我要怎麼處理（例如「這張圖是什麼」「幫我整理這份檔案」）。"
    return text + ("\n" + "\n".join(notes) if notes else "")


def _copy_local(local, ident, path):
    """檔案倉裡的那一份另存一份到附件暫存區（原本的留著，手機還要看）。回大小；不在了丟 FileNotFoundError。"""
    found = local(ident)
    if not found:
        raise FileNotFoundError(ident)
    shutil.copyfile(found[0], path)
    return os.path.getsize(path)


def media_dir():
    """附件暫存資料夾：預設在 DB 旁邊（正式環境是 runtime/phone/media-pending）。"""
    return os.getenv("LINE_MEDIA_DIR") or os.path.join(
        os.path.dirname(os.path.abspath(os.getenv("DB_PATH", "bridge.sqlite3"))), "media-pending")


def _remove(path):
    with suppress(OSError):
        os.remove(path)


def clear_media(sender):
    held = PENDING_MEDIA.pop(sender, None)
    for item in (held[1] if held else []):
        _remove(item.get("path") or "")


def purge_media(*, everything=False):
    """刪掉過期附件（everything=True：啟動時清空整個暫存資料夾）。"""
    now = time.time()
    for sender, held in list(PENDING_MEDIA.items()):
        if everything or now - held[0] >= MEDIA_TTL:
            clear_media(sender)
    if everything:
        folder = media_dir()
        with suppress(OSError):
            for name in os.listdir(folder):
                _remove(os.path.join(folder, name))


def has_media(sender):
    held = PENDING_MEDIA.get(sender)
    if held and time.time() - held[0] >= MEDIA_TTL:
        clear_media(sender)
        return False
    return bool(held)


def pet_act_note(sender, origin="discord"):
    """他在電腦前、從別的頻道聊天：這一則可以讓桌寵跟著動的附註；不能動回空字串。和桌寵對話同一個判斷（PetRuntime.act_plan）。"""
    runtime = PET["runtime"]
    if not runtime or not sender or sender != runtime.owner():
        return ""
    plan = runtime.act_plan(runtime.cfg(), origin)
    return plan["note"] if plan else ""


def pet_perform(sender, picked, origin="discord"):
    """她那句話送出去了：桌寵照她選的動（背景做，不卡送出；能不能動由 PetRuntime.perform 再看一次）。"""
    runtime = PET["runtime"]
    if not runtime or not picked or not sender or sender != runtime.owner():
        return None
    task = asyncio.create_task(runtime.perform(picked, None, origin))
    PET["chats"].add(task)
    task.add_done_callback(PET["chats"].discard)
    return task


async def pet_ask_owner(sender, text, items, code, link):
    """Discord 上她列了要他同意的事：他在電腦前就同時放上桌寵泡泡。回有沒有真的放上去。
    他關了「主動冒泡泡」就不放（照他的開關），Discord 那則照常通知。"""
    runtime = PET["runtime"]
    if not runtime or not sender or sender != runtime.owner() or runtime.cfg().get("bubble", "on") != "on":
        return False
    return await runtime.ask_approval(sender, text, items, code, link)


MEMORY_USAGE = (
    "記憶功能：\n"
    "按「記憶」看最近記憶；按「搜尋記憶／記住內容」後直接輸入內容即可，不用打指令。\n"
    "備用指令：/memory、/memory <關鍵字>、/memory remember <內容>\n"
    f"完整記憶可以在{HER}設定頁的「記憶」分頁查看與編輯。"
)


def memory_brief(memory, limit):
    return line_context.clip(memory.get("content") or "", limit)


def memory_item(memory, limit=160):
    ident = str(memory.get("id") or "")[:8]
    return f"[{ident}] {memory_brief(memory, limit)}"


def memory_counts(memories):
    kinds = [line_context.kind(memory) for memory in memories]
    technical = kinds.count("technical")
    return len(memories), len(memories) - technical, technical, kinds.count("episode")


def memory_recent(memories, limit):
    ordered = sorted(memories, key=lambda m: (m.get("updated_at") or m.get("created_at") or 0,
                                              str(m.get("id") or "")), reverse=True)
    return ordered[:limit]


def memory_search(memories, query, limit=6):
    needle = query.casefold().strip()
    if not needle:
        return []
    needle_key = line_context.key_text(needle)
    grams = line_context.bigrams(needle)
    scored = []
    for memory in memories:
        content = memory.get("content") or ""
        path = memory.get("path") or ""
        text = line_context.key_text(content) + line_context.key_text(path)
        exact = ((needle_key and needle_key in text)
                 or needle in content.casefold() or needle in path.casefold())
        matched = sum(1 for gram in grams if gram in text)
        coverage = matched / len(grams) if grams else 0.0
        if exact:
            score = 1.0 + coverage
        elif grams and matched >= 2 and coverage >= 0.6:
            score = coverage
        elif not grams and needle_key:
            # one-character query: too short for bigrams, so require the character itself
            if needle_key not in text:
                continue
            score = 1.0
        else:
            continue
        scored.append((score, memory.get("updated_at") or memory.get("created_at") or 0, memory))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [memory for _, _, memory in scored[:limit]]


async def discord_memory(db, webui, sender, argument):
    """Discord 設定頻道的記憶管理。和網頁設定頁、桌寵設定窗口同一組動作，真的做走
    line_web_panel.act（同一份 hooks），卡片和確認步驟在 discord_routes。不是管理動作回 None。不叫模型。"""
    step = discord_routes.memory_step(argument)
    if step is None:
        return None
    if not webui:
        return MEMORY_OFF
    import line_memview  # noqa: PLC0415
    hooks = panel_hooks(db, webui)
    view = await line_memview.state(webui) or {}
    events = await hooks["memory_events"]() or []
    plan = discord_routes.memory_plan(step, {"items": view.get("items") or [], "events": events,
                                             "held": (view.get("held") or []) + (view.get("held_expired") or [])})
    if plan[0] == "show":
        return plan[1]
    result = await line_web_panel.act(db, webui, sender, {"op": plan[1], "value": plan[2]}, hooks)
    return discord_routes.memory_done(result)


MEMORY_OFF = "記憶現在讀不到，稍後再試。"


async def memory_panel(webui, argument, *, card, channel="line"):
    if not webui:
        return MEMORY_OFF
    command, _, rest = argument.partition(" ")
    command = command.casefold()
    rest = rest.strip()
    try:
        memories = await webui.memories() or []
    except httpx.HTTPError as exc:
        LOG.warning("memory list failed (%s)", type(exc).__name__)
        return "現在讀不到記憶，稍後再試；記憶都還在。"

    if command in ("help", "說明", "?"):
        return MEMORY_USAGE
    if command in ("remember", "記住", "記得"):
        text = " ".join(rest.split())
        if len(text) < 4:
            return "要記住的內容太短。請再按「記住內容」輸入一次要記住的事（不用打指令）。"
        if line_deliver.standby_on(HOME):   # 他自己按「記住內容」也一樣，和按鈕旁邊說的同一句
            return pause_notes.HOLD
        text = text[:400]
        key = line_context.key_text(text)
        for memory in memories:
            if line_context.key_text(memory.get("content") or "") == key:
                ident = str(memory.get("id") or "")[:8]
                return f"記憶裡已經有這一條：[{ident}] {memory_brief(memory, 120)}"
        technical = line_context.is_technical({"content": text, "path": ""})
        try:
            saved = await line_memory.remember(  # 帶出處、走 outbox
                webui, text, memory_type="context" if technical else "user",
                path="line/technical" if technical else "line/preferences", channel=channel)
        except httpx.HTTPError as exc:
            LOG.warning("memory add failed (%s)", type(exc).__name__)
            return "記憶沒有寫入成功，稍後再試。"
        if not isinstance(saved, dict) or not saved.get("id"):
            return "記憶沒有寫入成功，稍後再試。"
        ident = str(saved.get("id") or "")[:8]
        suffix = f"（ID：{ident}）" if ident else ""
        return (f"已記住：{memory_brief({'content': text}, 160)}{suffix}\n"
                "之後相關的對話會想起來。")
    if command in ("forget", "忘記", "刪除"):
        if not rest:
            return "要忘掉哪一件事？例如：/memory 刪除 我學過吉他"
        db, owner = DISCORD.get("db"), None
        try:
            owner = (db.execute("SELECT sender FROM owners").fetchone() or [None])[0] if db is not None else None
        except Exception as exc:  # noqa: BLE001 - 讀不到主人：長期記憶照收，只略過【他】區那一份
            LOG.warning("memory forget: owner unknown (%s)", type(exc).__name__)
            db = None
        return await xl_forget.forget(db, webui, owner, rest)
    if command in ("list", "列表", "最近"):
        recent = memory_recent(memories, 10)
        if card:
            return line_menu.memory_card(*memory_counts(memories), [memory_item(m, 90) for m in recent])
        return (MEMORY_USAGE if not recent else
                "最近的記憶：\n" + "\n".join(memory_item(memory, 120) for memory in recent))

    if command in ("search", "搜尋"):
        query = rest
        if not query:
            return "請輸入要搜尋的關鍵字，不用打指令。"
    else:
        query = argument.strip()
    if query:
        found = memory_search(memories, query)
        if not found:
            return (f"找不到跟「{line_context.clip(query, 40)}」相關的記憶。\n"
                    "可以換個關鍵字，或按「記憶」看最近的記憶。")
        return "\n".join(
            [f"找到 {len(found)} 條跟「{line_context.clip(query, 40)}」相關的記憶："]
            + [memory_item(memory, 180) for memory in found])

    total, core, technical, episodes = memory_counts(memories)
    recent = memory_recent(memories, 6)
    if card:
        return line_menu.memory_card(total, core, technical, episodes,
                                     [memory_item(memory, 90) for memory in recent])
    lines = [f"{HER}的記憶：共 {total} 條（核心 {core}、技術 {technical}、情節 {episodes}）",
             "最近更新："]
    lines.extend(memory_item(memory, 140) for memory in recent)
    lines.append(MEMORY_USAGE)
    return "\n".join(lines)


VOICE = {"engine": None}
FISH = {"client": None, "plan": None}  # Fish Audio（lifespan 建好後放進來）；plan()＝主人的語音設定


def fish_settings():
    try:
        return FISH["plan"]() if FISH["plan"] else {}
    except Exception:  # noqa: BLE001 - 設定讀不到就用預設
        return {}


def fish_asr_model():
    """Fish 聽寫模型；設定頁關掉回 None（LINE 改用本機）。"""
    cfg = fish_settings()
    if cfg.get("asr_on", "on") != "on":
        return None
    return cfg.get("asr_model") or line_fish.ASR_MODELS[0]


def voice_plan(db, channel):
    """LINE「🔊 聽語音」用哪家、哪個模型和聲音、今天還能不能念（設定頁「語音＋看螢幕」）。"""
    sender = home_owner(db, {"line": channel})
    cfg = line_pet_presence.settings(db, sender) if sender else {}
    limit = int(cfg.get("voice_daily") or 0)
    allowed = not limit or line_fish.today(db)["tts"]["count"] < limit
    voice = (line_pet_presence.setting(db, sender, "voice_id").strip() if sender else "") or line_fish.VOICE_ID
    return {"model": cfg.get("tts_model", line_fish.TTS_MODELS[0]),
            "voice": voice, "allowed": allowed, "asr_on": cfg.get("asr_on", "on"),
            "asr_model": cfg.get("asr_model", line_fish.ASR_MODELS[0]),
            # Fish 用戶端每次呼叫讀這幾個（桌寵和 LINE 共用；設定頁「語音＋看螢幕」）
            "tts_latency": cfg.get("tts_latency", line_fish.TTS_LATENCY),
            "tts_speed": cfg.get("tts_speed", str(line_fish.TTS_SPEED)),
            "tts_timeout": cfg.get("tts_timeout", str(line_fish.TTS_TIMEOUT)),
            "asr_timeout": cfg.get("asr_timeout", str(line_fish.ASR_TIMEOUT)),
            "speak_chars": cfg.get("line_speak_max", str(line_voice.SPEAK_CHARS))}  # LINE 語音最多念幾個字


def voice_wanted(db, channel, job):
    """這一則要不要準備語音。LINE 和 Discord（設定共用 LINE 那份）；IG 不做。"""
    if not has_controls(channel) or not VOICE["engine"]:
        return False
    setting = line_voice.mode(db, home(channel), job["sender"])
    prompt = job["prompt"] or ""
    if prompt.startswith(MEDIA_PREFIX):
        try:
            spoken = json.loads(prompt[len(MEDIA_PREFIX):]).get("type") == "audio"
        except (ValueError, AttributeError):
            spoken = False
        return spoken and setting != "off"
    return setting == "on" and not prompt.startswith("/") and prompt not in line_menu.CONTROL_COMMANDS


def offer_voice(sender, answer, text):
    """語音合成比 LINE 回覆時限還慢（熱機念 100 字約 40 秒），不能讓文字等語音：
    文字先回，語音在背景做，回覆下面放「🔊 聽語音」，點了再用那次的回覆額度送音檔（不用推播）。
    按鈕帶這則的編號，舊按鈕不會播到新回覆。"""
    if not text or not VOICE["engine"] or not line_voice.speakable(text):
        return answer
    old = VOICE_PENDING.pop(sender, None)
    if old and not old["task"].done():
        old["task"].cancel()
    task = asyncio.create_task(VOICE["engine"].speak(text))
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    token = f"n-{os.urandom(4).hex()}"
    VOICE_PENDING[sender] = {"task": task, "at": time.time(), "id": token}
    answer.actions = (line_menu.postback(VOICE_LABEL, line_menu.voice_command(token)),) + tuple(
        getattr(answer, "actions", ()))  # 「🔊 聽語音」放最前面，👍👎 留著
    return answer


VOICE_WAIT = 8  # 點了還沒做好最多等幾秒，等不到就先回「還在準備」


async def fetch_voice(channel, job):
    """「🔊 聽語音」：做好了就回音檔；還沒好等幾秒，等不到就回「還在準備」請他再點。"""
    sender = job["sender"]
    for key, item in list(VOICE_PENDING.items()):
        if time.time() - item["at"] > line_voice.KEEP:
            VOICE_PENDING.pop(key, None)
    token = line_menu.voice_token(job["prompt"])
    pending = VOICE_PENDING.get(sender)
    if not pending:
        return "這則的語音已經過期了，下一則再點 🔊 聽～"
    if token != pending.get("id"):
        return "這是前面那則的語音按鈕，已經換成新的了～點最新那則下面的 🔊。"
    task = pending["task"]
    if not task.done():
        await asyncio.wait({task}, timeout=VOICE_WAIT)
    if not task.done():
        retry = Suggested("還在準備語音，再等一下下，等等再點一次 🔊。")
        retry.actions = (line_menu.postback(VOICE_LABEL, line_menu.voice_command(token)),)
        return retry
    voice = None if task.cancelled() or task.exception() else task.result()
    if not voice:
        why = line_fish.last_error() or "語音服務暫時不能用"
        return f"這則語音沒做出來（{why}），先看文字～"
    token = str(voice[0]).rsplit("/", 1)[-1].removesuffix(".m4a")
    if line_voice.TOKEN_RE.fullmatch(token) and not line_voice.file_for(token):
        return "這則語音放太久過期了，下一則再點 🔊 聽～"
    out = Suggested("🔊")
    out.voice = voice
    return out


async def process(db, http, webui, dsh, channel, job, title):
    wanted = voice_wanted(db, channel, job)
    with line_memcheck.scope(db, job["sender"]):  # 這一輪的記憶寫入檢查用他自己的詞表和數字
        answer = await process_turn(db, http, webui, dsh, channel, job, title)
    if type(answer) not in (str, Suggested) or not answer.strip() or not wanted:
        return answer
    voiced = Suggested(answer)
    voiced.suggestions = getattr(answer, "suggestions", ())
    voiced.charts = getattr(answer, "charts", ())
    voiced.actions = tuple(getattr(answer, "actions", ()))
    voiced.bubbles = getattr(answer, "bubbles", False)
    return offer_voice(job["sender"], voiced, answer)


async def process_turn(db, http, webui, dsh, channel, job, title):
    home_name, ctl = home(channel), has_controls(channel)  # Discord 和 LINE 一樣有卡片、開關，設定存 LINE 那一份
    key = (home_name, job["sender"])
    prompt = job["prompt"]
    line_schedule.ORIGIN.set(channel.name)  # 在 Discord 設的提醒記住來源，到點在 Discord 響
    if ctl:
        pet_heard(job["sender"], prompt)
    if prompt and prompt.strip() == RESULT_LABEL and has_held(db, channel.name, job["sender"]):
        prompt = line_menu.RESULT_COMMAND  # 直接打「看結果」跟點按鈕一樣
    if prompt and prompt.partition(" ")[0] == line_menu.VOICE_COMMAND:
        return await fetch_voice(channel, job)
    if ctl and line_feedback.is_command(prompt):
        # 回覆下面的 👍👎
        text, buttons = line_feedback.handle(db, job["sender"], prompt)
        reply = Suggested(text)
        reply.actions = buttons
        return reply
    if line_authz.is_approval(prompt):  # 他按了「✅ 照這樣做」
        if transport.caps(channel).brain:
            # 已經排進舊 worker 的
            # （重開前排著的、競態）也交大腦（xl_channel._forward 認得、只做清單上的、用過作廢），
            # 不在舊 worker 先把授權用掉再交舊 DSH。
            return XL_HANDOFF
        return LINE_CHAT_OFF
    if prompt.startswith(MEDIA_PREFIX):
        if not transport.caps(channel).routes:
            return LINE_CHAT_OFF
        received = await receive_discord_media(http, channel, job, prompt, webui=webui)  # 一則訊息的附件一起收
        if isinstance(received, MediaCaption):
            prompt = str(received)  # 附件的說明就是指示
        elif not isinstance(received, VoiceText):
            return received
        else:
            heard = await polish_transcript(webui, str(received))
            if line_care.is_care_command(heard) or line_schedule.is_schedule_command(heard):
                prompt = heard  # 「取消提醒 3」這種固定指令照原文判斷
            else:
                prompt = f"{heard}\n{VOICE_NOTE}"
    if prompt == line_menu.RESULT_COMMAND:
        held = claim_held(db, channel.name, job["sender"])  # 送成功才刪（deliver 處理）
        if held:
            action = line_authz.live_button(job["sender"])
            if action:  # 暫存的答案存不了按鈕：還有效的「✅ 照這樣做」在這裡補上
                held.actions = (action,)
            return held
        if not deep_running():
            interrupted = deep_interrupted(db, channel.name, job["sender"])
            if interrupted:
                return interrupted
        busy = deep_running() or db.execute(
            "SELECT 1 FROM jobs WHERE channel=? AND sender=? AND status IN ('queued','running') "
            "AND event_id<>? AND prompt IS NOT NULL AND prompt<>?",
            (channel.name, job["sender"], job["event_id"], line_menu.RESULT_COMMAND)).fetchone()
        if not busy:
            return "目前沒有待取的答案。"
        if not ctl:
            return STILL_BUSY
        # 還沒好就再給一顆「看結果」：按過一次的那顆已經用掉了，不然他沒東西可以按（不用 push 額度）
        return {"type": "text", "text": STILL_BUSY,
                "pinnedQuickReply": {"type": "action",
                                     "action": line_menu.postback("看結果", line_menu.RESULT_COMMAND)}}
    if ctl and prompt.strip().lower() in research.COMMANDS:
        return line_menu.deep_card(research_is_enabled(db, home_name, job["sender"]))
    if prompt.strip().lower() == f"{line_menu.DEEP_PANEL} ask":
        if not research_is_enabled(db, home_name, job["sender"]):
            return research.disabled_notice()
        line_menu.set_pending(channel.name, job["sender"], "deep")
        return line_menu.pending_prompt("deep")
    switch = research.parse_switch(prompt)
    if switch:
        set_research(db, home_name, job["sender"], switch)
        return research.switch_notice(switch)
    if prompt.startswith("/"):
        # 使用者改打 slash：視為放棄剛才按鈕的 pending，照 slash 原流程走。
        line_menu.clear_pending(channel.name, job["sender"])
    else:
        pending = line_menu.pop_pending(channel.name, job["sender"])
        if pending and prompt.strip() in line_menu.CANCEL_WORDS:
            return "好，不用了 👌"
        if pending in ("remind", "alert", "watch", "city") and webui:
            return await line_panels.finish_input(db, webui, home_name, job["sender"], pending, prompt)
        if pending == "deep":
            prompt = f"{line_menu.DEEP_PANEL} {prompt}"
        if pending in ("remember", "search"):
            return await memory_panel(webui, f"{pending} {prompt}", card=ctl)
        if pending not in ("task", "deep") and has_media(job["sender"]) and not transport.caps(channel).brain:
            # 先傳了圖片/檔案、再傳文字：這則文字就是對附件的指示。LINE 這邊的聊天已經停了。
            # Discord 不走這裡——一般的話 route 已經交大腦（附件一起帶走）；
            # 會走到舊 worker 的只剩指令（「記住：…」、提醒…），照指令做，附件留著等下一句一般的話。
            return LINE_CHAT_OFF
        if pending == "task":
            # 交辦工作：下一個自由文字就是要她做的事、只生效一次。
            if transport.caps(channel).brain:  # 交大腦（xl_channel._take_pending 會再拿到「交辦」）
                line_menu.set_pending(channel.name, job["sender"], "task")
                return XL_HANDOFF
            return LINE_CHAT_OFF
    if ctl and webui and prompt.startswith(("記住：", "記住:")):
        return await memory_panel(webui, "remember " + prompt[3:].strip(), card=False)
    if ctl and line_panels.is_command(prompt):
        return await line_panels.handle(db, webui, home_name, job["sender"], prompt)
    if ctl and line_voice.is_command(prompt):
        return line_voice.command(db, home_name, job["sender"], prompt)
    if ctl and webui and line_care.is_care_command(prompt):
        # 固定指令：/通知、我的到價、取消到價 N。用講的由她用 reminder 工具設
        reply = await line_care.handle(db, webui, home_name, job["sender"], prompt)
        if reply:
            return reply
    if ctl and webui and line_schedule.is_schedule_command(prompt):
        reply = await line_schedule.handle(db, webui, home_name, job["sender"], prompt)
        if reply:
            return reply
    if prompt.partition(" ")[0] in ("/pc", "/pc-control"):
        return PC_GUIDANCE
    if prompt == line_menu.NEW_CHAT:
        with db:
            db.execute("DELETE FROM chats WHERE channel=? AND sender=?", key)
            db.execute("DELETE FROM dsh_sessions WHERE channel=? AND sender=?", key)
        clear_media(job["sender"])
        return say("已開啟新對話，DSH 工作階段也一併重置。舊對話和長期記憶都還在，她要的時候查得到。")
    if prompt in (line_menu.MENU_PANEL, line_menu.MORE_PANEL, line_menu.HELP_PANEL):
        if channel.name == "discord" and prompt == line_menu.HELP_PANEL:
            return discord_routes.help_text()
        if channel.name == "app" and prompt == line_menu.HELP_PANEL:
            return xl_app_run.help_text(db)
        if channel.name == "web" and prompt == line_menu.HELP_PANEL:
            import web_chat  # noqa: PLC0415 - 開了聊天頁才載入
            return web_chat.help_text()
        if not ctl:
            return line_menu.help_text()
        if prompt in (line_menu.MENU_PANEL, line_menu.MORE_PANEL):
            return line_menu.main_menu_card()
        return line_menu.help_text()
    if ctl and (prompt in line_menu.DSH_COMMANDS
                                   or prompt == f"{line_menu.DSH_PANEL} new"):
        return await dsh_panel(db, dsh, job, prompt)
    if ctl and prompt.partition(" ")[0] in line_menu.DSH_SWITCH_PANELS:
        # 帶參數的 /dsh-model <id>、/dsh-effort <level> 走切換流程；
        # /dsh <工作> 的第一個字是 /dsh，不會被這裡攔到。
        return await dsh_panel(db, dsh, job, prompt)
    command, _, argument = prompt.partition(" ")
    argument = argument.strip()
    if command == line_menu.TASK_PANEL:
        if not transport.caps(channel).brain:
            return LINE_CHAT_OFF
        line_menu.set_pending(channel.name, job["sender"], "task")
        return line_menu.pending_prompt("task")
    if command == line_menu.MEMORY_PANEL:
        sub, _, rest = argument.partition(" ")
        action = line_menu.pending_action(sub) if not rest.strip() else None
        if action:
            line_menu.set_pending(channel.name, job["sender"], action)
            return line_menu.pending_prompt(action)
        if channel.name in ("discord", "app", "web"):  # 設定頻道的記憶管理（刪除、修改、失效、還原、待確認）
            managed = await discord_memory(db, webui, job["sender"], argument)
            if managed is not None:
                return managed
            answer = await memory_panel(webui, argument, card=ctl)
            return discord_routes.memory_entry(answer) if isinstance(answer, dict) else answer
        return await memory_panel(webui, argument, card=ctl)
    if command == line_menu.DSH_PANEL and argument:
        if transport.caps(channel).brain:  # /dsh <工作> 交大腦（xl_channel._intent 認得這個句型）
            return XL_HANDOFF
        return LINE_CHAT_OFF
    if transport.caps(channel).brain and not prompt.startswith("/"):
        # 指令層（上面那些執行器）沒接住的一般的話，一律交大腦，不在指令那邊聊天或交 DSH
        return XL_HANDOFF
    if command in (line_menu.MODELS_PANEL, line_menu.MODEL_PANEL, line_menu.REASONING_PANEL):
        # 她的大腦。/model <模型>、/reasoning <程度> 換；/model - 回預設；/models 看卡片。
        first = argument.split()[0] if argument else None
        if command == line_menu.MODEL_PANEL and first == "-":
            pick = dict(zip(("model", "effort"), ob_brain.DEFAULT))
        else:
            pick = {line_menu.MODEL_PANEL: {"model": first}, line_menu.REASONING_PANEL: {"effort": first}}.get(command, {})
        return await brain_card(db, dsh, **pick)
    model = ob_brain.model()
    question = research.parse_trigger(prompt)
    if question is not None and not research_is_enabled(db, *key):
        return research.disabled_notice() if question else research.usage(False)
    if question is not None:
        if not question:
            return research.usage(True)
        return launch_deep(db, http, webui, channel, job, title, question, model)
    if transport.caps(channel).brain:
        return XL_HANDOFF  # 認不得的斜線句子也交大腦
    return LINE_CHAT_OFF


# 她的聊天在 Discord、手機 App 和桌寵；別的通道就說去哪裡找她。
LINE_CHAT_OFF = f"這裡現在沒有連上😣\n到 Discord 的 #{HER} 找我，我在那邊～"


async def brain_profile(dsh):
    """她聊天真正用的模型和思考程度：DSH main profile 現在的 model、effort（跟著他選的）。讀不到回 (None, None)。
    #設定 的狀態欄、設定頁的「現在用的」都讀這一份，bridge 不另外寫死。"""
    try:
        spec = await dsh.profile("main") if dsh else None
    except Exception as exc:  # noqa: BLE001 - 讀不到就照實說讀不到
        LOG.info("main profile unreadable (%s)", type(exc).__name__)
        spec = None
    spec = spec if isinstance(spec, dict) else {}
    return (str(spec["model"]) if spec.get("model") else None), (str(spec["effort"]) if spec.get("effort") else None)


def brain_model_line(model, effort=None):
    """「她現在用的模型：…（思考程度…）」：#設定 狀態欄、設定頁同一個說法。"""
    if not model:
        return say("她現在用的模型：讀不到（工作引擎沒開？）")
    name = ob_brain.MODELS.get(model, {}).get("name") or model
    return say("她現在用的模型：") + name + (f"（思考程度{ob_brain.EFFORT_LABELS.get(effort, effort)}）" if effort else "")


def launch_deep(db, http, webui, channel, job, title, question, model):
    """開深查（背景跑，同時最多一個）：本月花費到上限先停；否則 start_deep。回要跟他說的那句
    （DEEP_STARTED／DEEP_BUSY／DEEP_STOPPED）。process_turn 和收發站共用。"""
    spend_db = getattr(getattr(webui, "context", None), "db", None)
    if line_spend.stopped(spend_db, model, line_schedule.now_taipei()):  # 本月花費到上限：深度研究先停
        line_spend.note_skip(spend_db, "research", line_schedule.now_taipei())
        return line_spend.DEEP_STOPPED
    return start_deep(db, http, channel, job, title,
                      answer_research(webui, model, question, has_controls(channel), deep_dsh.settings(db)),
                      question=question)


def xl_after_steps(db, webui):
    """大腦回完之後的事（xl_after 交件匣的每一步）。順序和每一步做什麼見 xl_after.STEPS／STEP_LABELS。"""
    def key_of(row):
        return home(row["channel"]), row["sender"]

    def archive(row):  # 對話只存封存庫這一份（不再寫 Open WebUI）；寫不進去就讓交件匣晚點重做
        context = getattr(webui, "context", None)
        if context is None or not hasattr(context, "record_turn"):
            return
        ids = xl_after.message_ids(row["rid"])  # 固定的 id：重做時同一列覆寫
        mark = line_reachout.PET_MARK if row["channel"] == "pet" else ""  # 設定頁的桌寵紀錄靠這個標記挑
        if not context.record_turn(xl_after.chat_of(db, *key_of(row), create=True), ids["user"],
                                   mark + (row["prompt"] or ""), ids["answer"], row["answer"] or "",
                                   ts=row["at"]):
            raise RuntimeError("archive not written")
        try:
            app_past.note(db, row["rid"], row["channel"])  # 手機的舊對話要標「從哪裡說的」；只記編號
        except sqlite3.Error as exc:  # 少這個標記不影響封存，不用重做
            LOG.warning("app past place not saved (%s)", type(exc).__name__)

    async def memory(row):  # 以前在 webui.record_exchange 裡：每 5 輪從封存讀最近幾輪抽記憶（她每輪回完就在記他的事，不用聽到「記住」才趕著整理）
        context, chat_id = getattr(webui, "context", None), xl_after.chat_of(db, *key_of(row))
        if context is None or not hasattr(context, "recent_turns") or not chat_id:
            return
        turns, every = context.user_turns(chat_id), line_memory.REVIEW_EVERY
        gap = xl_after.review_gap(db, chat_id, turns, every)
        if gap < every:
            return
        recent = context.recent_turns(chat_id, 2 * min(max(gap, every), 4 * every))
        await asyncio.wait_for(webui._review_memory(ob_brain.model(), recent), 180)
        xl_after.reviewed(db, chat_id, turns)

    def inner(row):  # 她這句主動提到哪件還沒收尾的事；不叫模型
        line_inner.after_turn(db, row["sender"], xl_after.spoken(row), row["answer"] or "")

    async def mind(row):  # 她心裡掛著的事、他的事、我們說好的事；沒整理成就丟錯，讓交件匣重做這一步
        import xl_mind  # noqa: PLC0415
        return await xl_mind.extract_after_turn(
            db, webui, row["sender"], xl_after.spoken(row), row["answer"] or "", refs=[f"req:{row['rid']}"] if row["rid"] else None,
            rid=row["rid"] or "", channel=row["channel"], tools=[t for t in (row.get("tools") or "").split(",") if t],
            quoted=row.get("quoted") or "", now=row["at"],
            **lines_before(getattr(webui, "context", None), xl_after.chat_of(db, *key_of(row)), row["rid"]))

    def shared(row):  # 不叫模型：把他傳的圖和她那輪自己寫的筆記對起來
        line_ownlife.after_shared(db, rid=row["rid"], chat_id=xl_after.chat_of(db, *key_of(row)))
    return {"archive": archive, "memory": memory,
            "inner": inner, "shared": shared, "mind": mind}


def lines_before(context, chat_id, rid):
    """這一輪他那句之前的話（封存讀的）：before＝她說的最後一句（他只回「對啊」時才知道他同意什麼）；
    earlier＝再往前兩句，每句標是誰說的（「搞定了」才知道是哪件事）。讀不到就都是空的。"""
    if context is None or not hasattr(context, "recent_turns") or not chat_id or not rid:
        return {"before": "", "earlier": ""}
    turns, mine = context.recent_turns(chat_id, 12), xl_after.message_ids(rid)["user"]
    turns = turns[:next((i for i, turn in enumerate(turns) if turn["id"] == mine), 0)]
    last = next((i for i in range(len(turns) - 1, -1, -1) if turns[i]["role"] == "assistant"), None)
    if last is None:
        return {"before": "", "earlier": ""}
    earlier = [f"{'他' if t['role'] == 'user' else '我'}：{line_topics.strip_markers(str(t['content'] or ''))[:200]}"
               for t in turns[max(0, last - 2):last]]
    return {"before": str(turns[last]["content"] or ""), "earlier": "\n".join(earlier)}


def said_owner(db, sender, text, where):
    """她在別的地方對主人說的話記成「她說過」；一律記在主人身分底下（大腦照主人身分讀），壞了不影響送出。"""
    try:
        owner = schedule_host.owner(db, None) or sender
        return line_reachout.said(db, owner, text, where)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("said log skipped %s (%s)", where, type(exc).__name__)
        return False


def said_deep(db, sender, question, answer):
    """深查報告送出時記一筆她說過的（題目＋開頭一段）。"""
    body = " ".join(str(getattr(answer, "text", answer) or "").split())
    topic = " ".join(str(question or "").split())[:60]
    if body:
        return said_owner(db, sender, f"我把「{topic}」查完整理成報告傳給他了，開頭是：{body[:200]}", "said:deep")
    return False


async def answer_research(webui, model, question, line, deep_cfg=None):
    """深度研究（/deep、/深查，或他按了她列的深查）：受限的 DSH 研究員去查（唯讀，不動電腦），橋接逐條核對引文。"""
    if not question:
        return research.usage(True)
    cfg = deep_cfg or deep_dsh.DEFAULTS
    failure = "DSH 深查研究員目前沒開或正在忙"
    if await deep_dsh.available(webui.http):
        try:
            report, stats = await deep_dsh.run(webui, webui.http, model, question, max_seconds=cfg["seconds"],
                                               max_tools=cfg["tools"], min_ratio=cfg["ratio"] / 100,
                                               recheck=cfg.get("recheck", True))
            text = report.rstrip() + "\n" + deep_dsh.footnote(stats)
            return DeepAnswer((line_text.for_line(text, limit=14000) or text) if line else text)
        except Exception as exc:  # noqa: BLE001 - 照實回報
            LOG.warning("deep dsh failed (%s)", type(exc).__name__)
            failure = ("DSH 深查研究員這次沒找到能核對的來源" if "no-verified" in str(exc)
                       else "DSH 深查研究員這次沒有完成")
    return failure + "。可以晚點再試。"


def deep_running():
    task = DEEP_JOB["task"]
    return bool(task and not task.done())


def deep_mark(db, channel, sender, status, question=None):
    """深查狀態寫進資料庫：重啟後知道上次深查做到一半（lifespan 把 running 改成 interrupted）。"""
    with db:
        if question is not None:
            db.execute("INSERT OR REPLACE INTO deep_jobs VALUES (?, ?, ?, ?, ?)",
                       (channel, sender, question[:2000], time.time(), status))
        else:
            db.execute("UPDATE deep_jobs SET status=? WHERE channel=? AND sender=?", (status, channel, sender))


DEEP_INTERRUPTED = "剛剛電腦重開，那份深查沒做完😣\n點下面「重查一次」我就從頭查～"


def deep_interrupted(db, channel, sender):
    """上次深查被重啟打斷、還沒跟他說：用她的口吻說明，附「重查一次」按鈕；說過就不再說。"""
    row = db.execute("SELECT question FROM deep_jobs WHERE channel=? AND sender=? AND status='interrupted'",
                     (channel, sender)).fetchone()
    if not row:
        return None
    deep_mark(db, channel, sender, "notified")
    out = Suggested(DEEP_INTERRUPTED)
    if row["question"]:
        out.actions = ({"type": "message", "label": "重查一次",
                        "text": f"{research.COMMANDS[0]} {row['question']}"[:300]},)
    return out


def start_deep(db, http, channel, job, title, work, question=""):
    """深度研究在主 worker 之外跑（同時最多一個），完成後走暫存／看結果（LINE）或直接送（IG）。
    狀態存在 deep_jobs：答案本來就進暫存區（重啟後照樣看得到）；做到一半重啟，下次「看結果」說明並給重查按鈕。"""
    if deep_running():
        work.close()
        return DEEP_BUSY
    sender = job["sender"]
    snapshot = dict(job)
    deep_mark(db, channel.name, sender, "running", question or "")

    async def run():
        try:
            answer = await work
            status = "done"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - report instead of losing the job
            LOG.warning("deep research failed (%s)", type(exc).__name__)
            answer = line_deliver.failure_text("deep", retry_hint=False)
            status = "failed"
        if channel.name == "line":
            hold_answer(db, channel.name, sender, answer)
            deep_mark(db, channel.name, sender, status)
            return
        deep_mark(db, channel.name, sender, status)
        if status == "done":  # 她查完傳給他的報告，大腦下一輪用【剛說過】記得（不然只知道「開始查了」）
            said_deep(db, sender, question, answer)
        try:
            if not await send(http, channel, snapshot, answer, title):
                LOG.warning("deep research answer expired for %s", channel.name)
        except httpx.HTTPError as exc:
            LOG.warning("deep research delivery failed (%s)", type(exc).__name__)
        if transport.caps(channel).routes:  # Discord：#設定 補一則「做完了」（3 天後自動刪）
            await discord_notice(db, http, channel, snapshot, discord_routes.DEEP_DONE if status == "done"
                                 else discord_routes.DEEP_FAILED, dedupe="" if status == "done" else "deep_failed")

    DEEP_JOB["task"] = asyncio.create_task(run())
    if channel.name != "line":
        return DEEP_STARTED.replace("點「看結果」（或隨便傳一句話）就會送給你，不會用到推播額度。", "會直接傳給你。")
    return {"type": "text", "text": DEEP_STARTED,
            "pinnedQuickReply": {"type": "action",
                                 "action": line_menu.postback("看結果", line_menu.RESULT_COMMAND)}}


def with_buttons(text, actions):
    """要暫存的答案存不了按鈕：「重查一次」「再試一次」這種會送出一句話的按鈕，把那句話寫在文字後面，
    他照著打也做得到。postback 按鈕（聽語音等）不抄。"""
    lines = [f"（要「{item.get('label', '')}」就傳：{item['text']}）" for item in actions or ()
             if isinstance(item, dict) and item.get("type") == "message" and item.get("text")]
    return f"{text}\n\n" + "\n".join(lines) if lines else text


def humane_for(db, channel, job, answer, claimed=()):
    """這一則回覆的擬人選項（transport.Humane）；全部關著（預設）回 None＝跟以前一樣。
    節奏（Turn）、引用、被打斷只套在聊天回覆（不是卡片、不是看結果拿出來的暫存答案）；
    Discord 的打字殘影、原生語音照設定頁，所有回覆都套。"""
    name = getattr(channel, "name", channel)
    turn = reply_pacing.take_turn(name, job["event_id"])
    chat = (isinstance(answer, str) and not claimed
            and not isinstance(answer, DeepAnswer) and line_deliver.plain_text(job["prompt"])
            and not is_fast(job["prompt"]))
    quote = ""
    if chat and reply_pacing.should_quote(db, job):
        event_id = str(job["event_id"] or "")
        if name == "discord" and event_id.startswith("m") and event_id[1:].isdecimal():
            quote = event_id[1:]
    extra = {}
    if name == "discord":
        try:
            on = lambda key: discord_routes.setting(db, job["sender"], key) == "開"  # noqa: E731
            extra = {"carry": chat and on("discord_rp_carry"), "clean_typing": on("discord_rp_typing_clean"),
                     "voice_native": on("discord_rp_voice")}
        except Exception as exc:  # noqa: BLE001 - 設定讀不到就照舊
            LOG.info("humane settings skipped (%s)", type(exc).__name__)
    if not chat:
        turn = None
    if turn is None and not quote and not any(extra.values()):
        return None
    return transport.Humane(quote=quote, turn=turn, **extra)


async def deliver(db, http, channel, job, answer, title, interim, status):
    """送出答案；送不出去（reply token 過期／已用在「看結果」提示）就暫存，LINE 不用 push。
    回傳 job 的最終狀態。"""
    if transport.caps(channel).routes:  # Discord：頻道分工、改「處理中…」、泡泡分則，LINE 那段完全不走
        transport.typing_stop(job["event_id"])  # 答案要送了，續打的「輸入中…」停掉
        return await deliver_discord(db, http, channel, job, answer, title, interim, status)
    if channel.name in ("app", "web"):  # 指令層的答案寫進收件匣（聊天由 xl_app_run 送）；寫不進去才算沒送到
        charts = getattr(answer, "charts", ())
        return status if await send(http, channel, job, answer, title, suggestions=getattr(answer, "suggestions", ()),
                                    actions=getattr(answer, "actions", ()), images=charts,
                                    voice=getattr(answer, "voice", None)) else "delivery_failed"  # 「🔊 聽語音」
    line = channel.name == "line"
    holdable = line
    cap = transport.for_channel(channel).limits.max_messages  # 一次回覆最多幾則（LINE 5；Discord從 limits 讀）
    sender = job["sender"]
    suggestions = getattr(answer, "suggestions", ())  # 先記下來：下面接上暫存答案會變回一般字串
    actions = getattr(answer, "actions", ())
    actions_last = bool(getattr(answer, "actions_last", False))
    voice = getattr(answer, "voice", None)
    charts = getattr(answer, "charts", ())
    if line and not charts and isinstance(answer, str) and ("```" in answer or "[[" in answer):
        # 工作模式（DSH）等沒經過 webui 的回覆：圖表區塊在這裡畫成圖片
        try:
            answer, charts = await asyncio.to_thread(line_chart.take, answer)  # 畫圖可能叫外部 Python，不卡事件迴圈
        except Exception as exc:  # noqa: BLE001  # 畫不出圖就照原文送，答案不能因此不見
            LOG.warning("chart prep failed (%s); sending text", type(exc).__name__)
            charts = ()
    # 先存後送：暫存區讀出來的答案只標成「正在送」，送成功才刪；送失敗（過期或例外）
    # 舊的放回原位、這輪新做的答案也存進去，下次「看結果」一起送。
    claimed = list(getattr(answer, "ids", ()))
    fresh = None if claimed else (with_buttons(answer, actions) if isinstance(answer, str) else card_text(answer))
    if holdable and interim:
        release_held(db, claimed)
        if fresh is not None:
            hold_answer(db, channel.name, sender, fresh)
        return "held"
    if holdable and isinstance(answer, str) and not claimed and job["prompt"] != line_menu.RESULT_COMMAND:
        leftover = claim_held(db, channel.name, sender)
        if leftover:
            claimed += leftover.ids
            answer = f"（先前完成的答案）\n{leftover}{HELD_SEP}{answer}"
    payload, rest, more, names = answer, "", False, []
    if line and isinstance(answer, str):
        payload, rest = line_chunk(answer)
        payload = payload or ["（這次沒有產生內容。）"]
        more = bool(rest) or has_held(db, channel.name, sender)
        if more:
            payload[-1] += MORE_NOTE
        elif getattr(answer, "bubbles", False) and len(payload) == 1:
            parts = int(line_deliver.setting(db, sender, "chat_parts"))
            if line_deliver.setting(db, sender, "chat_split_mode") == "self":
                # 她自己用空行分的泡泡；加上語音、圖表要在 LINE 一次 5 則以內，放不下的接回最後一則
                room = cap - (1 if voice else 0) - len(charts)
                payload = line_deliver.self_bubbles(payload[0], min(parts, room))
            else:
                # 照句子切；加上語音、圖表要在 LINE 一次 5 則以內，放不下就照舊一則
                bubbles = line_deliver.chat_bubbles(payload[0], parts)
                if len(bubbles) + (1 if voice else 0) + len(charts) <= cap:
                    payload = bubbles
    humane = humane_for(db, channel, job, answer, claimed) if line else None
    try:
        sent = await send(http, channel, job, payload, title, more=more, suggestions=suggestions, voice=voice,
                          images=charts, actions=actions, names=names,
                          **({"actions_last": True} if actions_last else {}),
                          **({"humane": humane} if humane else {}))
    except BaseException as exc:
        maybe = isinstance(exc, MAYBE_SENT_ERRORS)
        if maybe:
            mark_maybe_sent(db, claimed)
        release_held(db, claimed)
        if holdable and fresh is not None:
            hold_answer(db, channel.name, sender, (MAYBE_SENT + fresh) if maybe else fresh)
        raise
    if sent:
        drop_held(db, claimed)
        if line:
            reply_pacing.note_out("line", sender)  # 引用回覆、聊得熱不熱用（她最後一次回的時間）
        if rest:  # 一次回覆放不下的後半段，排在最前面等下一次「看結果」
            hold_answer(db, channel.name, sender, rest, front=True)
        return status
    release_held(db, claimed)
    if holdable:
        if fresh is not None:
            hold_answer(db, channel.name, sender, fresh)
        return "held"
    return "expired"


DISCORD_INTERIM_AFTER = 12  # Discord：超過這麼多秒還沒好，先送「處理中…」，做完直接改成答案


def discord_interim_after(sender):
    """等多久先送「處理中…」改成設定頁可調（dc_interim_after，預設 12）；讀不到用常數。"""
    db = DISCORD.get("db")
    if db is None:
        return DISCORD_INTERIM_AFTER
    try:
        return int(xl_host.setting(db, sender, "dc_interim_after"))
    except Exception:  # noqa: BLE001
        return DISCORD_INTERIM_AFTER


async def discord_interim(http, channel, job, title, task):
    """Discord 沒有 reply token，等太久就先送一則「處理中…」，回傳 Delivered（答案送出時改進這一則）。"""
    wait = job["received_at"] + discord_interim_after(job["sender"]) - time.time()
    if wait > 0:
        await asyncio.wait({task}, timeout=wait)
    if task.done():
        return False
    try:
        return await transport.for_channel(channel).send(http, job, discord_routes.INTERIM, title) or False
    except httpx.HTTPError as exc:
        LOG.warning("discord interim failed (%s)", type(exc).__name__)
        return False


class XlHandoff:
    """process_turn 回這個＝這一則 Discord 的話指令層沒接住，交大腦（xl_channel）回，不在舊 worker 回。"""

    def __repr__(self):
        return "XL_HANDOFF"


XL_HANDOFF = XlHandoff()


def discord_xl():
    """Gateway 跑著時的 (gateway, XlChannel)；沒開 Discord、沒有收發站回 (None, None)。"""
    gateway = getattr(sys.modules.get("discord_gateway"), "CURRENT", {}).get("gateway")
    return gateway, getattr(gateway, "xl", None)


async def discord_handoff(db, http, channel, job, interim=None):
    """把舊 worker 拿到、指令層沒接住的那一列交給大腦——列改回 status='xl'（prompt 留著，
    xl_channel._gather／_forward 照這列走，last_heard 照 received_at），再在 Gateway 的背景跑 XlChannel.forward。
    已經先送的「處理中…」刪掉（大腦自己會送她的）。交不出去（Gateway／收發站不在）回 False，由 work_one 回失敗那句。"""
    if channel.name == "app":  # 同一套，走 App 自己的 XlChannel
        return xl_app_run.handoff(db, job)
    if channel.name == "web":
        import web_chat  # noqa: PLC0415 - 開了聊天頁才載入
        return web_chat.handoff(db, job)
    gateway, xl = discord_xl()
    if gateway is None or xl is None:
        LOG.warning("discord hand-off skipped: no new-brain channel")
        return False
    key = (job["channel"], job["event_id"])
    with db:
        moved = db.execute("UPDATE jobs SET status='xl' WHERE channel=? AND event_id=? AND status='running'",
                           key).rowcount
    if not moved:
        return False
    if interim and getattr(interim, "last", ""):
        tp = transport.for_channel(channel)
        await discord_routes.delete_now(tp, http, getattr(interim, "address", job["reply"]), interim.last)
    gateway.spawn(xl.forward({"event_id": job["event_id"], "sender": job["sender"], "prompt": job["prompt"],
                              "reply": job["reply"], "received_at": job["received_at"]}))
    return True


def _read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


async def discord_xl_send(http, channel, job, text, *, actions=(), files=(), edit=None, humane=None):
    """收發站（xl_channel）送一個泡泡到 Discord，走和舊路徑同一個 send（金鑰遮罩、按鈕、附件、改訊息）。
    files：xl-host 在本機畫好的圖表 PNG 路徑，讀成附件上傳。
    humane：transport.Humane，None＝照舊。
    回傳 transport.send 的結果（Delivered／False／raise）。"""
    attachments = []
    for path in files or ():
        if isinstance(path, dict):  # DSH 回傳檔（已讀進記憶體、文字檔已遮金鑰）
            attachments.append(transport.Attachment("file", "", name=str(path.get("name") or "file"),
                                                    mime=str(path.get("mime") or "application/octet-stream"),
                                                    data=bytes(path.get("data") or b"")))
            continue
        try:
            data = await asyncio.to_thread(_read_bytes, path)
        except (OSError, TypeError):
            continue
        attachments.append(transport.Attachment("file", "", name=os.path.basename(path), mime="image/png", data=data))
    return await send(http, channel, job, text, DISCORD_XL_TITLE, actions=actions,
                      actions_last=True, files=attachments, edit=edit, humane=humane)


async def xl_said_aloud(text):
    """她已經送出的字 → 一段語音（transport.Attachment）；做不出來回 None。Discord 和手機 App 同一支。"""
    return await asyncio.wait_for(notify_route.speak_local(VOICE["engine"], line_guard.redact_outgoing(text)), xl_voice.WAIT)


async def discord_xl_voice(http, channel, job, text):
    """把她這一輪已經送出的字念成一則 Discord 語音訊息。做不出來回 False（字已經送到了）。
    每日則數、念幾個字、哪個聲音都照 line_voice 現有的設定；先遮金鑰再念。"""
    made = await xl_said_aloud(text)
    if made is None:
        return False
    native = discord_routes.setting(DISCORD["db"], job["sender"], "discord_rp_voice") == "開"
    return await transport.DiscordTransport(channel).send_voice(http, job, made, native=native)


async def discord_xl_media(http, channel, job, prompt, local=None):
    """收發站收 Discord 附件，下載、語音轉文字、message.txt 讀回文字都照舊路徑同一套
    （receive_discord_media）。回 {"text", "files", "note"?}（交給 xl-host；note 只給這一輪看）或 {"reply"}（直接回他的一句，例如下載失敗）。"""
    received = await receive_discord_media(http, channel, job, prompt, webui=DISCORD.get("webui"),
                                           **({"local": local} if local else {}))
    if isinstance(received, VoiceText):
        heard = await polish_transcript(DISCORD.get("webui"), str(received))
        # raw／source：改動閘門只看他自己說的原文；語音預設不算直接交代（和 process_turn 一樣）
        return {"text": f"{heard}\n{VOICE_NOTE}", "files": discord_xl_pending(job["sender"]),
                "raw": heard, "source": "voice"}
    if isinstance(received, VoiceUnheard):  # 聽不清楚：交給她用自己的話說；raw 只有他打的字（沒有就是空的，不算交代）
        caption = getattr(received, "caption", "")
        return {"text": f"{caption}\n{VOICE_UNHEARD_TEXT}".strip(), "note": VOICE_UNHEARD_NOTE,
                "files": discord_xl_pending(job["sender"]), "raw": caption, "source": "voice"}
    if isinstance(received, MediaCaption):  # 有說明（或貼了長文）：說明就是指示，暫存的檔案跟著這一輪走
        return {"text": str(received), "files": discord_xl_pending(job["sender"]),
                "raw": received.raw or str(received), "source": "text"}
    # 只傳附件沒說明、下載失敗、太大…：照舊路徑那句直接回；附件留在暫存區，等他下一句一起交給大腦
    return {"reply": str(received)}


def discord_xl_pending(sender):
    """他之前只傳了附件（暫存著）、現在打了下一句 → 檔案交給收發站這一輪（從暫存區拿走）。"""
    if not has_media(sender):
        return []
    held = PENDING_MEDIA.pop(sender, None)
    return list(held[1]) if held else []


def discord_xl_shots(rid, files):
    """他傳的圖交給大腦這一輪：留一份，回完話她讀圖記成自己的筆記（設定頁 shot_on 可關；standby 開著時不存）。"""
    return line_ownlife.hold_shots(DISCORD["db"], rid, files)


DISCORD_XL_TITLE = "私人助理・Discord"


async def discord_xl_deep(http, channel, job, question):
    """收發站的深查（「深度研究」按鈕的輸入框、按鈕後的下一句、/deep …、他按了她列的深查）。
    開不開、怎麼開都照舊路徑 process_turn 那一套（research_is_enabled、本月花費上限、同時一個、背景跑、
    報告直接送原頻道、#設定 發 DEEP_DONE／DEEP_FAILED）；這一輪要跟他說的話交給大腦用自己的話講，
    所以這裡只回 {"status", "line"}：status＝started／busy／stopped／off／failed，line＝舊路徑原本那一句。
    off：深查關著（跟他說是關的）。"""
    db, webui = DISCORD.get("db"), DISCORD.get("webui")
    sender = job["sender"]
    if db is None or not research_is_enabled(db, home(channel), sender):
        return {"status": "off", "line": research.disabled_notice()}
    if not webui:
        return {"status": "failed", "line": line_deliver.failure_text("deep", retry_hint=False)}
    row = {"channel": channel.name, "event_id": str(job.get("event_id") or ""), "sender": sender,
           "prompt": None, "reply": str(job.get("reply") or ""), "sent_at": job.get("received_at"),
           "received_at": job.get("received_at") or time.time(), "status": "xl"}
    try:
        model = ob_brain.model()
        line = launch_deep(db, http, webui, channel, row, DISCORD_XL_TITLE, question, model)
    except Exception as exc:  # noqa: BLE001 - 開不了：照實讓她說，不吞掉這一則
        LOG.warning("discord xl deep not started (%s)", type(exc).__name__)
        return {"status": "failed", "line": line_deliver.failure_text("deep", retry_hint=False)}
    line = line if isinstance(line, str) else str((line or {}).get("text") or "")  # LINE 版是卡片；Discord 是字
    status = {DEEP_BUSY: "busy", line_spend.DEEP_STOPPED: "stopped"}.get(line, "started")
    return {"status": status, "line": line}


async def discord_xl_notice(http, channel, job, text):
    """收發站交辦的工作做完了 → #設定 補一則（舊路徑 work_one 的 DSH_DONE 同一個 discord_notice）。"""
    db = DISCORD.get("db")
    if db is None:
        return False
    return await discord_notice(db, http, channel, job, text)


def discord_job(job, reply):
    """同一筆 job 改送到另一個頻道（#設定）。"""
    return {**{key: job[key] for key in job.keys()}, "reply": reply}


def discord_is_menu(answer):
    try:
        return answer == line_menu.main_menu_card()
    except Exception:  # noqa: BLE001
        return False


async def deliver_discord(db, http, channel, job, answer, title, interim, status):
    """Discord 的送出：
    - 卡片（設定類）→ #設定 那張釘選的設定卡原地改（不另發）；在 #夥伴 打的，#夥伴 只回一行「已放到 #設定」。
    - 設定類的短回覆 → #設定（10 分鐘後自動刪）；在 #夥伴 按聊天訊息上的按鈕（👍、🔊 這類）就回在原頻道。
    - 聊天 → 原頻道；「處理中…」那則直接改成答案；泡泡一段一則；文案拿掉 LINE 字眼。
    - #設定 沒登記：全部照舊回原頻道，附一行「（#設定 還沒設定，先放這裡）」。"""
    tp = transport.for_channel(channel)
    principal, origin = job["sender"], str(job["reply"] or "")
    prompt = job["prompt"] or ""
    card = isinstance(answer, dict)
    settings_kind = prompt != line_menu.RESULT_COMMAND and (card or is_fast(prompt))
    if not settings_kind:
        return await discord_chat(db, http, channel, job, answer, title, status, interim)
    target, fallback = discord_routes.route_for(db, principal, "settings", origin)
    typed = str(job["event_id"] or "").startswith("m")
    # 等太久時原頻道有一則「處理中…」：答案回原頻道就改成答案；答案放到 #設定 就改成「已放到 #設定」
    waiting = (getattr(interim, "last", "") or None) if getattr(interim, "address", "") == origin else None
    if card:
        selects = transport.card_select(answer)
        # 有 select 時說明文字不再把同一批模型列一次（列只出現在下拉選單）
        text, buttons = transport.card_parts(ui_discord.without_select_rows(answer) if selects else answer)
        text, buttons = discord_routes.copy(text), list(buttons or ())
        look = {"embed": True, "selects": selects}  # embed＋模型清單 select
        if not discord_is_menu(answer) and not any(b.kind == "command" and b.value == line_menu.MENU_PANEL
                                                   for b in buttons):
            buttons.append(transport.Button.command("↩ 主選單", line_menu.MENU_PANEL))
        if fallback:
            sent = await tp.send(http, job, line_guard.redact_outgoing(text + "\n" + discord_routes.FALLBACK_NOTE),
                                 title, buttons=buttons, edit=waiting, **look)
            return status if sent else "expired"
        message_id = await discord_routes.upsert_pin(db, http, tp, principal, "settings", target,
                                                     line_guard.redact_outgoing(text), title, buttons=buttons, **look)
        if not message_id:  # #設定 送不進去（權限、頻道被刪）：回原頻道，不讓答案不見
            sent = await tp.send(http, job, line_guard.redact_outgoing(text), title, buttons=buttons, edit=waiting,
                                 **look)
            return status if sent else "expired"
        if origin != target or waiting:
            await discord_moved(db, http, tp, principal, origin, target, message_id, edit=waiting)
        await discord_refresh_status(db, http, tp, principal)
        return status
    text = discord_routes.copy(answer if isinstance(answer, str) else str(answer or ""))
    suggestions, actions = getattr(answer, "suggestions", ()), getattr(answer, "actions", ())
    if fallback or (origin != target and not typed):
        # 沒有 #設定、或在 #夥伴 按了聊天訊息上的按鈕：回在原頻道
        if fallback:
            text = f"{text}\n{discord_routes.FALLBACK_NOTE}"
        humane = humane_for(db, channel, job, None)  # 只會帶打字殘影、原生語音（不是聊天回覆）
        sent = await send(http, channel, job, text, title, suggestions=suggestions, actions=actions, edit=waiting,
                          voice=getattr(answer, "voice", None),  # 「🔊 聽語音」：m4a 直接上傳
                          **({"humane": humane} if humane else {}))
        return status if sent else "expired"
    sent = await send(http, channel, discord_job(job, target), text, title, suggestions=suggestions, actions=actions,
                      edit=waiting if origin == target else None, voice=getattr(answer, "voice", None))  # 在 #設定 裡打的：「處理中…」直接改成答案
    if not sent:
        return "expired"
    for message_id in getattr(sent, "ids", ()):
        discord_routes.record(db, target, message_id, "short")
    if origin != target:
        await discord_moved(db, http, tp, principal, origin, target, getattr(sent, "last", ""), edit=waiting)
    await discord_refresh_status(db, http, tp, principal)
    return status


async def discord_moved(db, http, tp, principal, origin, target, message_id, edit=None):
    """在 #夥伴 打設定指令：那邊只回一行「已放到 #設定」，知道伺服器就附跳轉連結。
    原頻道有「處理中…」（edit）就把那則改成這一行、不另發；改不了才另發（在 #設定 裡打的就不補）。失敗只記型別。"""
    link = discord_routes.jump_link(db, principal, target, message_id)
    payload = {"content": discord_routes.MOVED + (f" {link}" if link else ""), "allowed_mentions": {"parse": []}}
    try:
        if edit:
            response = await tp.patch_message(http, origin, edit, {**payload, "components": []})
            if response.status_code < 300:
                if origin == discord_routes.channel_of(db, principal, "settings"):
                    discord_routes.record(db, origin, edit, "short")  # #設定 裡的這一行照短回覆清掉
                return
            if origin == target:
                return  # 在 #設定 裡打的：答案已經在釘選卡上，不另補一行
        await tp.post_message(http, origin, payload)
    except httpx.HTTPError as exc:
        LOG.info("discord moved note skipped (%s)", type(exc).__name__)


async def discord_chat(db, http, channel, job, answer, title, status, interim):
    """Discord 回覆（舊 worker 的指令層、看結果、深查報告…）：原頻道；「處理中…」改成答案；看結果取出的暫存照樣清掉。
    聊天都交大腦（泡泡、節奏在 xl_channel），這裡不再切泡泡、不再慢慢送。"""
    sender = job["sender"]
    suggestions = getattr(answer, "suggestions", ())
    actions = getattr(answer, "actions", ())
    actions_last = bool(getattr(answer, "actions_last", False))
    voice = getattr(answer, "voice", None)
    charts = getattr(answer, "charts", ())
    claimed = list(getattr(answer, "ids", ()))
    if not charts and isinstance(answer, str) and ("```" in answer or "[[" in answer):
        try:
            answer, charts = await asyncio.to_thread(line_chart.take, answer)
        except Exception as exc:  # noqa: BLE001 - 畫不出圖就照原文送
            LOG.warning("chart prep failed (%s); sending text", type(exc).__name__)
            charts = ()
    if isinstance(answer, str):
        payload = answer or "（這次沒有產生內容。）"  # 模型、DSH 的答案原樣送（不套 copy()：路徑、程式碼不能被改）
    else:
        payload = answer
    edit = getattr(interim, "last", "") or None
    humane = humane_for(db, channel, job, answer, claimed)
    if humane is not None and humane.quote and edit:
        humane = transport.Humane(**{**humane.__dict__, "quote": ""})  # 第一則是改「處理中…」：改的訊息不能加引用
    try:
        sent = await send(http, channel, job, payload, title, suggestions=suggestions, voice=voice, images=charts,
                          actions=actions, edit=edit,
                          **({"actions_last": True} if actions_last else {}),
                          **({"humane": humane} if humane else {}))
    except BaseException as exc:
        if isinstance(exc, MAYBE_SENT_ERRORS):
            mark_maybe_sent(db, claimed)
        release_held(db, claimed)
        raise
    if not sent:
        release_held(db, claimed)
        return "expired"
    drop_held(db, claimed)
    reply_pacing.note_out("discord", job["reply"])
    if getattr(sent, "unsent", None):  # 被打斷沒送出的泡泡，下一輪讓她自然帶上或放掉
        reply_pacing.carry_put("discord", sender, sent.unsent)
    settings = discord_routes.channel_of(db, sender, "settings")
    if settings and str(job["reply"] or "") == settings:  # 在 #設定 聊天：照短回覆清掉
        for message_id in getattr(sent, "ids", ()):
            discord_routes.record(db, settings, message_id, "short")
    return status


async def discord_notice(db, http, channel, job, text, dedupe=""):
    """系統通知（工作完成、出錯）送 #設定（3 天後自動刪）；同一種錯誤 1 小時內再發生就改原本那則。
    #設定 沒登記就放原頻道（附一行說明、不進清理表）。絕不 raise：通知失敗不影響答案。"""
    try:
        tp = transport.for_channel(channel)
        if not getattr(tp, "enabled", False):
            return False
        principal = job["sender"]
        target, fallback = discord_routes.route_for(db, principal, "notice", job["reply"])
        if not str(target or "").isdecimal():
            return False
        now = time.time()
        mention = {"parse": []}
        # App 的「系統」多一份；同一種錯誤一小時一則
        xl_app_say.system(db, principal, text, f"{dedupe}:{int(now // 3600)}" if dedupe else "")
        if not fallback:
            prior = discord_routes.recent_notice(db, target, dedupe, now)
            if prior:
                message_id, count, body = prior
                response = await tp.patch_message(http, target, message_id, {
                    "content": discord_routes.merged_text(body, count + 1, now), "allowed_mentions": mention})
                if response.status_code < 300:
                    discord_routes.bump(db, target, message_id, now)
                    return True
                if response.status_code == 404:
                    discord_routes.forget(db, target, message_id)
        body = text if not fallback else f"{text}\n{discord_routes.FALLBACK_NOTE}"
        response = await tp.post_message(http, target, {"content": body, "allowed_mentions": mention})
        if response.status_code >= 300:
            LOG.info("discord notice rejected (%s)", response.status_code)
            return False
        if not fallback:
            discord_routes.record(db, target, tp.message_id(response), "notice", now, dedupe=dedupe, body=body)
        return True
    except Exception as exc:  # noqa: BLE001
        LOG.info("discord notice skipped (%s)", type(exc).__name__)
        return False


def discord_principal(db):
    """Discord 對到的主人（Discord 的 sender 就是這個 principal）。"""
    try:
        return home_owner(db, DISCORD["channels"])
    except sqlite3.Error:
        return None


VOICE_LABELS = line_voice.LABELS


def discord_status_text(db, principal, brain=(None, None)):
    """#設定 釘選的狀態欄：連線、工作模式、深度研究、語音、模型、更新時間。不含任何 ID、金鑰。
    brain：brain_profile 讀到的 (model, effort)，她聊天真正用的那一個。"""
    gateway = sys.modules.get("discord_gateway")
    state = str((getattr(gateway, "STATUS", None) or {}).get("state") or "off")
    try:
        voice = VOICE_LABELS.get(str(line_voice.mode(db, HOME, principal)), str(line_voice.mode(db, HOME, principal)))
    except Exception:  # noqa: BLE001
        voice = "—"
    lines = [
        f"📌 {HER}狀態",
        f"連線：{DISCORD_STATES.get(state, state)}",
        f"工作模式：{'開' if work_is_enabled(db, HOME, principal) else '關'}"
        f"・深度研究：{'開' if research_is_enabled(db, HOME, principal) else '關'}・語音：{voice}",
        brain_model_line(*brain).replace(say("她現在用的模型"), "模型", 1),
        f"更新：{line_schedule.now_taipei().strftime('%m/%d %H:%M')}",
    ]
    return "\n".join(lines)


async def discord_refresh_status(db, http, tp, principal):
    """改完設定順手更新 #設定 的狀態欄（原地編輯；不見了就重發、重新釘選）。失敗只記型別。"""
    settings = discord_routes.channel_of(db, principal, "settings")
    if not settings:
        return ""
    try:
        # 狀態欄也要有網頁設定頁。連線是按了才開，所以放按鈕、不放網址，和控制台那顆做同一件事
        buttons = [transport.Button("console", "⚙️ 網頁設定頁", "con:panel")]
        return await discord_routes.upsert_pin(db, http, tp, principal, "status", settings,
                                               discord_status_text(db, principal,
                                                                   await brain_profile(getattr(app.state, "dsh", None))),
                                               discord_routes.TITLE,
                                               buttons=buttons, embed=True)  # 和另兩張釘選卡一樣是 embed
    except Exception as exc:  # noqa: BLE001
        LOG.info("discord status refresh skipped (%s)", type(exc).__name__)
        return ""


DISCORD_CARD_IDLE = 10 * 60  # 設定卡停在別頁超過 10 分鐘，每小時整理時換回主選單


async def discord_refresh_pins(db, http, tp, principal, *, reset=False, now=None):
    """狀態欄＋設定卡：連上時（reset）兩個都重畫；每小時整理時更新狀態欄，設定卡閒置夠久才換回主選單。
    兩則都是原地編輯；被刪掉了就重發、重新釘選、更新 DB。"""
    settings = discord_routes.channel_of(db, principal, "settings")
    if not settings:
        return
    await discord_refresh_status(db, http, tp, principal)
    now = time.time() if now is None else now
    pin = discord_routes.pin_of(db, principal, "settings")
    idle = discord_routes.pin_age(db, principal, "settings", now)
    if reset or not pin or pin[0] != settings or idle is None or idle > DISCORD_CARD_IDLE:
        text, buttons = transport.card_parts(line_menu.main_menu_card())
        try:
            await discord_routes.upsert_pin(db, http, tp, principal, "settings", settings,
                                            discord_routes.copy(text), discord_routes.TITLE, buttons=buttons, now=now,
                                            embed=True)
        except Exception as exc:  # noqa: BLE001
            LOG.info("discord card refresh skipped (%s)", type(exc).__name__)
    console = discord_routes.pin_of(db, principal, "console")
    if reset or not console or console[0] != settings:  # 置頂控制台；平常不動它（按鈕是固定的）
        try:
            await discord_routes.upsert_pin(db, http, tp, principal, "console", settings, ui_discord.CONSOLE_TEXT,
                                            discord_routes.TITLE, buttons=discord_console_buttons(), now=now,
                                            embed=True)
        except Exception as exc:  # noqa: BLE001
            LOG.info("discord console refresh skipped (%s)", type(exc).__name__)


def discord_console_buttons():
    """控制台的白名單按鈕：「提醒我」「記住」是 command（自動變成 Modal），其他是 con: 固定 ID。"""
    return [transport.Button.command(label, value) if kind == "command" else transport.Button("console", label, value)
            for label, kind, value in ui_discord.CONSOLE_BUTTONS]


async def discord_status_view(db, principal):
    """控制台「🙂 心情和狀態」：和設定頁同一份資料（照 control_hooks 組 src 給 collect），卡片只放白名單欄位。"""
    state = getattr(DISCORD.get("app"), "state", None)
    webui = getattr(state, "webui", None)
    src = {"workers": getattr(state, "workers", None), "scheduler": getattr(state, "scheduler", None),
           "dsh": getattr(state, "dsh", None), "pet": PET["runtime"], "pet_running": line_pet.running,
           "deep_job": DEEP_JOB, "voice_pending": VOICE_PENDING, "voice_engine": VOICE.get("engine"),
           "tunneled": False, "panel_tunnel": panel_tunnel.state(), "http": getattr(webui, "http", None)}
    return await line_control_status.collect(db, webui, principal, src)


RETRY_CHARS = 300  # LINE 訊息按鈕的 text 上限


def failure_answer(channel, sender, prompt):
    """做到一半失敗：用她的口吻說卡在哪一步、怎麼接著做；短的純文字附「再試一次」。"""
    stage_key = line_deliver.stage(sender)
    retry = (channel in CONTROL_CHANNELS and line_deliver.plain_text(prompt) and len(prompt) <= RETRY_CHARS
             and stage_key not in line_deliver.RESUME)
    out = Suggested(line_deliver.failure_text(stage_key, retry_hint=retry))
    if retry:
        out.actions = ({"type": "message", "label": "再試一次", "text": prompt},)
    return out


worker_pause = 1.0  # 一輪出錯後先停一下再接著跑，壞掉的步驟不會變成空轉


async def worker(db, http, channels, webui, dsh, *, controls=False):
    """一條 lane 的主迴圈。單筆以外的步驟出錯也不能讓迴圈結束：
    task 一結束 /health 就一直 503，但 bridge 還占著埠，看門狗的 AutoStart 救不回來。"""
    while True:
        current = {}
        try:
            if not await work_one(db, http, channels, webui, dsh, controls, current):
                await asyncio.sleep(0.3)
        except Exception as exc:  # noqa: BLE001 - 只記型別：訊息可能夾帶原文
            LOG.warning("%s worker step failed (%s)", "controls" if controls else "main", type(exc).__name__)
            key = current.get("key")
            if key:
                try:
                    with db:  # 這一筆標成失敗、清掉原文，不會每秒重撿同一筆
                        db.execute("UPDATE jobs SET status='failed', prompt=NULL, reply=NULL "
                                   "WHERE channel=? AND event_id=? AND status IN ('queued', 'running')", key)
                except Exception as inner:  # noqa: BLE001 - DB 本身壞了：下一輪再試
                    LOG.warning("worker could not mark the job failed (%s)", type(inner).__name__)
            await asyncio.sleep(worker_pause)


def humane_plan(db, channel, job):
    """這一則（LINE）要不要照擬人節奏先等他講完。開著而且是聊天的純文字才回 Plan。"""
    prompt = job["prompt"]
    if not line_deliver.plain_text(prompt) or is_fast(prompt):
        return None
    # Discord 的聊天都交大腦（xl_channel._gather 用同一個 reply_pacing），這裡只剩 LINE
    try:
        return reply_pacing.plan(db, channel.name, job["sender"])
    except Exception as exc:  # noqa: BLE001 - 設定壞了：照舊
        LOG.info("pacing plan skipped (%s)", type(exc).__name__)
        return None


async def work_one(db, http, channels, webui, dsh, controls, current):
    """處理排在最前面的一筆；沒有可做的回 False。current["key"] 記下正在處理哪一筆，出錯時給 worker 標失敗。"""
    # App、聊天頁剛重開、還沒接上時，排著的指令先留著：現在做，答案沒有地方送，那一則就不見了
    closed = [name for name, sink in (("app", transport.APP_SINK), ("web", transport.WEB_SINK)) if not sink["send"]]
    job = db.execute(
        f"SELECT rowid AS rid, * FROM jobs WHERE status='queued' AND ({FAST_JOB})=? AND channel NOT IN ({','.join('?' * len(closed))}) "
        "ORDER BY rowid LIMIT 1", (int(controls), *closed),
    ).fetchone()
    if not job:
        return False
    current["key"] = (job["channel"], job["event_id"])
    resolved = ui_discord.unwrap_job(job)  # Modal 送出的字換回「等下一句」流程
    if resolved is None:  # 壞掉的 Modal 送出
        with db:
            db.execute("UPDATE jobs SET status='skipped', prompt=NULL, reply=NULL WHERE channel=? AND event_id=?",
                       (job["channel"], job["event_id"]))
        return True
    job = resolved
    channel = channels[job["channel"]]
    owner = db.execute("SELECT sender FROM owners WHERE channel=?", (channel.name,)).fetchone()
    allowed = channel.owner or (owner["sender"] if owner else None)
    if channel.name == "line" and not controls and job["sender"] == allowed:
        if line_deliver.should_wait(db, job["sender"], job["prompt"]):
            # 分段貼上：長訊息先等幾秒，他接著貼的幾則合成一則再回
            job = await line_deliver.gather_paste(db, job, is_fast,
                                                  wait=line_deliver.paste_wait(db, job["sender"]))
        elif pacing_plan := humane_plan(db, channel, job):
            # 關著就每則各自回
            job = await reply_pacing.gather(db, job, is_fast, pacing_plan)
    key = current["key"] = (job["channel"], job["event_id"])
    with db:
        db.execute("UPDATE jobs SET status='running' WHERE channel=? AND event_id=?", key)
    status = "skipped"
    if channel.ready and job["sender"] == allowed and time.time() < job["sent_at"] + DAY - 60:
        title = {"line": "私人助理", "discord": "私人助理・Discord", "app": "私人助理・App", "web": "私人助理・聊天頁"}.get(channel.name, "私人助理・Instagram")
        fast = has_controls(channel) and is_fast(job["prompt"])
        interim = False
        sender, asked = job["sender"], job["prompt"]
        if has_controls(channel):
            line_deliver.set_stage(sender, "media" if str(asked or "").startswith(MEDIA_PREFIX) else "write")
        task = asyncio.create_task(process(db, http, webui, dsh, channel, job, title))
        try:
            if transport.caps(channel).edit and job["reply"] and not fast:
                interim = await discord_interim(http, channel, job, title, task)
            answer = await task
            status = "done"
        except Exception as exc:
            LOG.warning("%s generation failed (%s)", channel.name, describe(exc))
            answer = failure_answer(channel.name, sender, asked)
            if (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 400
                    and "Model not found" in exc.response.text):
                answer = say("她現在用的模型暫時無法使用，晚點再試。")
            status = "failed"
            if transport.caps(channel).routes:  # Discord：#設定 發出錯提醒
                await discord_notice(db, http, channel, job, discord_routes.FAILED,
                                     dedupe="failed:" + type(exc).__name__)
        finally:
            line_deliver.clear_stage(sender)
        if answer is XL_HANDOFF:  # 指令層沒接住的 Discord 一般的話 → 交大腦，這一列由 xl_channel 收尾
            if await discord_handoff(db, http, channel, job, interim):
                return True
            answer, status = failure_answer(channel.name, sender, asked), "failed"
        try:
            status = await deliver(db, http, channel, job, answer, title, interim, status)
        except Exception as exc:  # noqa: BLE001 - 答案已在 deliver 裡存回暫存區，這裡只記狀態
            code = (exc.response.status_code if isinstance(exc, httpx.HTTPStatusError)
                    else "network" if isinstance(exc, httpx.HTTPError) else type(exc).__name__)
            LOG.warning("%s delivery failed (%s)", channel.name, code)
            status = "delivery_failed"
    with db:
        db.execute("UPDATE jobs SET status=?, prompt=NULL, reply=NULL WHERE channel=? AND event_id=?",
                   (status, *key))
    return True


RESTART_NOTE = "剛剛電腦重開，上一則沒回成😣 再傳一次給我就好～"


def mark_interrupted(db, channels):
    """重啟時還在做的 job 改成 interrupted、清掉原文。LINE 主人的一般 job 放一則不含內容的固定說明進暫存，
    下一次回覆或「看結果」就會帶出，不會整則默默不見。
    正在取「看結果」的不用說明（暫存答案下面會放回去，下次照樣拿得到）。"""
    rows = db.execute("SELECT channel, sender, prompt, reply FROM jobs WHERE status='running' "
                      "AND event_id NOT LIKE 'view:%'").fetchall()  # view:＝App 打開一張卡，沒拿到就再開一次
    with db:
        db.execute("UPDATE jobs SET status='interrupted', prompt=NULL, reply=NULL WHERE status='running'")
    owner = schedule_host.owner(db, channels.get("line"))  # 先 Discord 主人、再 LINE 主人
    noted = set()
    for row in rows:
        prompt = str(row["prompt"] or "")
        name = row["channel"]
        if (name in ("line", "discord", "app", "web") and name not in noted and owner and row["sender"] == owner
                and prompt != line_menu.RESULT_COMMAND):
            if name != "line" and xl_restart_covered(db, owner, name):
                continue  # 收發站那邊（xl-host 重開補的那句）已經會說，不說兩次
            if name == "app":  # App 的收件匣寫得進去就是送了，不用暫存
                xl_app_run.restart_note(db, RESTART_NOTE)
                noted.add(name)
                continue
            if name == "web":  # 聊天頁也是寫進那一頁就是送了
                import web_chat  # noqa: PLC0415 - 開了聊天頁才載入
                web_chat.restart_note(db, RESTART_NOTE)
                noted.add(name)
                continue
            hold_answer(db, name, owner, RESTART_NOTE)  # Discord 的暫存答案下次他說話時一起帶出（discord_outbox.carry）
            noted.add(name)  # 同一個通道兩條道都被打斷也只說一次
    # 大腦連不上時排著的（status='xlhold'）只排在 bridge 記憶體裡，重開就沒了 →
    # Discord 那邊照樣補一句「剛剛電腦重開」（他下次說話時帶出），不默默不見。
    waiting = lambda name: owner and db.execute(  # noqa: E731
        "SELECT 1 FROM jobs WHERE channel=? AND status='xlhold' AND sender=? AND received_at > ? LIMIT 1",
        (name, owner, time.time() - 3600)).fetchone()
    held = waiting("discord")
    if "app" not in noted and waiting("app") and not xl_restart_covered(db, owner, "app"):
        xl_app_run.restart_note(db, RESTART_NOTE)
    if held and "discord" not in noted and not xl_restart_covered(db, owner):
        hold_answer(db, "discord", owner, RESTART_NOTE)
    with db:  # 交給收發站的原文 xl-host 那邊有；bridge 重開後這邊不再需要，清掉（received_at 留著給 last_heard）
        db.execute("UPDATE jobs SET status='done', prompt=NULL, reply=NULL WHERE status IN ('xl', 'xlhold')")


def xl_restart_covered(db, sender, channel="discord"):
    """他在 Discord（或 App）有一則交給收發站、還沒回完的（jobs status='xl'，一小時內）→ xl-host 重開時
    自己會補「剛剛電腦重開…」那句（xl_inbox），舊路徑這邊不另外說。"""
    try:
        return bool(db.execute("SELECT 1 FROM jobs WHERE channel=? AND sender=? AND status='xl' "
                               "AND received_at > ? LIMIT 1", (channel, sender, time.time() - 3600)).fetchone())
    except sqlite3.Error:
        return False


async def undo_cleaner(db, owner_of, every=3600):
    """DSH 改檔前的備份（runtime\\dsh-undo\\<時間戳>）放超過設定天數就清掉：啟動時一次，之後每天最多一次。
    只動那個資料夾底下名字是時間戳的資料夾，不跟進連結。這個迴圈不能結束（health 會當成掛了）。
    owner_of() 給主人（schedule_host.owner，和通道無關）；舊的呼叫法傳 LINE 通道物件也照樣可以。"""
    while True:
        try:
            # 設定在事件迴圈這邊讀（sqlite 連線不跨執行緒）
            owner = owner_of() if callable(owner_of) else schedule_host.owner(db, owner_of)
            days = int(line_authz.setting(db, owner, "dsh_undo_days")) if owner else 3
            removed = await asyncio.to_thread(line_authz.clean_undo_daily, days)
            if removed:
                LOG.info("dsh-undo: %d old backup folder(s) removed", removed)
        except Exception as exc:  # noqa: BLE001 - 清不掉下次再清
            LOG.warning("dsh-undo cleanup skipped (%s)", type(exc).__name__)
        await asyncio.sleep(every)


def schedule_host_tasks(app, db, http, channels, webui, dsh_url):
    """排程宿主：提醒、主動訊息、到價、生日、健康警示、備份…都在這一個排程裡，不看 LINE token
    （LINE 拿掉、只剩 Discord 也照樣跑；只建一個，LINE 和 Discord 都在也不會重複推）。
    送哪邊照設定頁「主動訊息和通知送哪邊」；每次送之前才拿 Discord 通道（設定頁開關 Discord 不用重建排程）。"""
    return schedule_host.start(app, db, http, channels, webui, dsh_url, hold=hold_answer,
                               discord=lambda: (DISCORD["channels"] or channels).get("discord"),
                               voice=lambda: VOICE["engine"], fullscreen=pet_fullscreen)


def pet_fullscreen():
    """桌寵的在不在偵測看到前景是全螢幕（玩遊戲）嗎；桌寵沒開就是 False。"""
    tracker = getattr(PET["runtime"], "tracker", None)
    return getattr(tracker, "reason", None) == "fullscreen"


# Discord Gateway 的開關：lifespan 記下 db／http／channels，設定頁切換時不必重啟就能起、停。
# Gateway 的 task 不放進 app.state.workers：Discord 斷線、token 錯、被關掉都不會讓 /health 回 503、
# 也不會讓看門狗重啟 bridge（別的聊天入口不受影響）；lifespan 收尾時一起取消。
DISCORD = {"task": None, "db": None, "http": None, "channels": None, "app": None, "webui": None}


def discord_running():
    task = DISCORD["task"]
    return bool(task and not task.done())


def discord_start():
    """起 Gateway（已經在跑就不重起）；回傳有沒有在跑。沒有 lifespan（測試、還沒開機）時什麼都不做。
    這裡才 import discord_gateway；沒裝 discord.py、沒 token、沒人能登記時 discord_gateway 記原因、不起任何工作。"""
    db, channels = DISCORD["db"], DISCORD["channels"]
    if db is None or channels is None:
        return False
    if discord_running():
        return True
    if "discord" not in channels:
        channels["discord"] = discord_channel()
    import discord_gateway  # noqa: PLC0415 - 只有打開 Discord 才載入
    if DISCORD["app"] is not None:
        DISCORD["app"].state.discord = discord_gateway.STATUS
    started = discord_gateway.tasks(db, DISCORD["http"], channels, enqueue,
                                    hooks={"pins": discord_refresh_pins, "panel_url": line_web_panel.url_for,
                                           "status": discord_status_view,  # 設定頻道的狀態欄、設定卡
                                           # 收發站送、收附件、存暫存區、快速道判斷
                                           "xl_send": discord_xl_send, "xl_media": discord_xl_media,
                                           "xl_voice": discord_xl_voice,
                                           "xl_pending": discord_xl_pending, "xl_shots": discord_xl_shots,
                                           "pet_note": pet_act_note, "pet_perform": pet_perform,
                                           "pet_ask": pet_ask_owner,
                                           # 她交 DSH 做好的檔案放這裡，送最後一個泡泡時附回 Discord
                                           "xl_outbox": discord_media.outbox_root,
                                           # 交辦、深查也交大腦；深查照舊在背景跑，交辦做完 #設定 補一則
                                           "xl_deep": discord_xl_deep, "xl_notice": discord_xl_notice,
                                           "hold": hold_answer, "fast": is_fast})
    DISCORD["task"] = started[0] if started else None
    return bool(started)


def gpu_guard_task(db, channels, webui):
    """顯卡讓路的背景工作。設定讀主人名下（設定頁「🎮 顯卡」）。
    大量重算（舊對話補向量、她說過的話全部重算）遊戲中延後。切換 log 放在資料庫旁邊的 gpu_guard.log（只有 PID 和數字）。"""
    context = getattr(webui, "context", None)
    if context is not None:
        context.defer_batch = line_gpu_flag.defer_batch
    line_inner.DEFER_BATCH = line_gpu_flag.defer_batch
    log_path = os.path.join(os.path.dirname(os.path.abspath(os.getenv("DB_PATH", "bridge.sqlite3"))), "gpu_guard.log")
    return line_gpu_guard.loop(
        lambda: line_gpu_guard.settings(db, schedule_host.owner(db, channels.get("line"))), log_path=log_path)


async def discord_gpu_changed():
    """設定頁切了顯卡開關，Discord 跑著就立刻更新 bot 狀態欄；沒開 Discord、還沒連上、失敗都跳過。"""
    gateway = getattr(sys.modules.get("discord_gateway"), "CURRENT", {}).get("gateway")
    if gateway is None:
        return False
    try:
        return await gateway.gpu_changed()
    except Exception as exc:  # noqa: BLE001 - 狀態欄只是外觀
        LOG.info("discord presence after panel switch skipped (%s)", type(exc).__name__)
        return False


async def discord_stop():
    """停 Gateway（設定頁關掉時）：取消 task，discord_gateway.run 收尾會 close 連線。已經排進 jobs 的照常回完。"""
    task, DISCORD["task"] = DISCORD["task"], None
    if task and not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, 10)
    gateway = sys.modules.get("discord_gateway")
    if gateway is not None:
        gateway.STATUS.update(state="off", error="")


def discord_channel_tasks(app, db, http, channels, webui, dsh_url):
    """Discord Gateway：關著（預設）什麼都不起、也不 import discord_gateway。
    開著時才延後 import（discord_start）；Gateway 的 task 自己管，不回給 workers（見 DISCORD 的說明）。"""
    DISCORD.update(db=db, http=http, channels=channels, app=app, task=None, webui=webui)
    if not transport.discord_enabled(db):
        return transport.discord_tasks()
    discord_start()
    return []


def discord_registered(db):
    """transports 表裡有沒有 Discord 身分（登記過了沒）；還沒建表當沒有。"""
    try:
        return bool(db.execute("SELECT 1 FROM transports WHERE channel='discord' LIMIT 1").fetchone())
    except Exception:  # noqa: BLE001
        return False


DISCORD_ERRORS = ("no_token", "unavailable", "no_owner", "stopped", "disconnected")


DISCORD_STATES = {"off": "關著", "no_token": "沒有 bot token", "unavailable": "沒裝 discord.py",
                  "no_owner": "資料庫裡還沒有主人，Discord 不能登記", "starting": "連線中", "connected": "已連線",
                  "stopped": "連線停了", "disconnected": "斷線了（自動重連中）"}


def discord_panel_state(db):
    """設定頁「💬 Discord」：開關（存的值、這次實際開了沒、環境變數鎖住沒）、連線狀態、登記了沒。不含 token、ID。"""
    gateway = sys.modules.get("discord_gateway")
    state = str((getattr(gateway, "STATUS", None) or {}).get("state") or "off")
    on = transport.discord_enabled(db)
    if not on:
        state = "off"
    elif not discord_running() and state in ("starting", "connected"):
        state = "stopped"
    return {"on": on, "saved": transport.discord_setting(db), "locked": transport.discord_locked(),
            "env": transport.DISCORD_ENV if transport.discord_locked() else "",
            "state": state, "state_label": DISCORD_STATES.get(state, state),
            "connected": discord_running() and state == "connected", "registered": discord_registered(db),
            "live": DISCORD["db"] is not None}


async def discord_switch(db, on):
    """設定頁切 Discord：存進 care_marks，再當場起或停 Gateway（不必重啟 bridge）。回給頁面顯示的一句話。"""
    if transport.discord_locked():
        return ("環境變數 DISCORD_ENABLED=" + transport.DISCORD_ENV + " 鎖住了這個開關，設定頁改不動；"
                "要用設定頁控制，請拿掉這個環境變數再重啟 bridge。")
    line_care.mark(db, transport.DISCORD_MARK, "1" if on else "0")
    if not on:
        await discord_stop()
        return "Discord 關了：不再收 Discord 的訊息。"
    if DISCORD["db"] is None:
        return "Discord 開了，下次 bridge 重啟才會生效。"
    if discord_start():
        return ("Discord 開了，正在連線（不用重啟）。" + (
            "" if discord_registered(db) else
            "還沒登記：連上後按設定頁的「配對 Discord」，或在 #設定 貼上 /pair 那行配對碼。"))
    state = str(getattr(sys.modules.get("discord_gateway"), "STATUS", {}).get("state") or "")
    reason = {"no_token": "這次啟動沒有 bot token：先用 Line.ps1 -Action DiscordKey 存好，bridge 重啟後才會連線。",
              "unavailable": "這台電腦的 bridge 環境沒裝 discord.py，所以沒有連線。",
              "no_owner": "資料庫裡還沒有主人（或沒有配對碼），Discord 沒辦法登記，所以先不連線。"}.get(
        state, "沒有連上，詳情看「系統和花費」的 Discord 狀態。")
    return "Discord 開關已打開，但" + reason


async def discord_async(fn, *args):
    return fn(*args)


def discord_tp():
    channel = (DISCORD["channels"] or {}).get("discord")
    return transport.DiscordTransport(channel) if channel is not None else None


async def ownlife_discord_post(channel_id, text):
    """「夥伴的日常」貼文：不跳通知（SUPPRESS_NOTIFICATIONS）、不 @ 任何人。沒連線回 False。"""
    tp, http = discord_tp(), DISCORD["http"]
    if tp is None or not tp.enabled or http is None or not discord_running():
        return False
    response = await tp.post_message(http, channel_id, {"content": text, "allowed_mentions": {"parse": []},
                                                        "flags": 4096})
    if response.status_code >= 300:
        LOG.info("ownlife daily post rejected (%s)", response.status_code)
        return False
    return True


line_ownlife.POSTER = ownlife_discord_post


async def discord_pair_offer(db):
    """設定頁「配對 Discord」：bot 在 #設定 放一張「確認配對」卡（5 分鐘、只能按一次），按下的人成為主人。
    custom_id 帶隨機 nonce（gateway 用 compare_digest 比）；卡片照短回覆 10 分鐘後刪。"""
    if not transport.discord_enabled(db) or not discord_running():
        return "Discord 還沒連線：先打開上面的開關，等狀態變成「已連線」再按。"
    if discord_registered(db):
        return "已經登記過了：要換帳號，先按「取消登記 Discord」。"
    principal = discord_principal(db)
    if not principal:
        return "資料庫裡還沒有主人，Discord 沒辦法登記。"
    settings = discord_routes.channel_of(db, principal, "settings")
    tp, http = discord_tp(), DISCORD["http"]
    if not settings:
        return "先在上面填好 #設定 的頻道 ID。"
    if tp is None or not tp.enabled or http is None:
        return "Discord 還沒連線，等一下再按。"
    try:
        response = await tp.request(http, "GET", f"{transport.DISCORD_API}/channels/{settings}", timeout=15)
        guild = discord_routes.snowflake(response.json().get("guild_id")) if response.status_code < 300 else ""
    except Exception as exc:  # noqa: BLE001
        LOG.info("discord pair channel lookup failed (%s)", type(exc).__name__)
        guild = ""
    if not guild:
        return "讀不到 #設定 所在的伺服器：頻道 ID 對嗎？bot 看得到這個頻道嗎？"
    nonce = secrets.token_urlsafe(18)
    discord_routes.save_offer(db, nonce, principal, settings, guild)
    payload = {"content": discord_routes.PAIR_CARD, "allowed_mentions": {"parse": []},
               "components": [{"type": 1, "components": [{
                   "type": 2, "style": 3, "label": discord_routes.PAIR_BUTTON,
                   "custom_id": discord_routes.PAIR_PREFIX + nonce}]}]}
    try:
        response = await tp.post_message(http, settings, payload)
        message_id = tp.message_id(response) if response.status_code < 300 else ""
    except Exception as exc:  # noqa: BLE001
        LOG.info("discord pair card failed (%s)", type(exc).__name__)
        message_id = ""
    if not message_id:
        discord_routes.clear_offers(db)
        return "配對卡沒送出去：bot 在 #設定 能發訊息嗎？"
    discord_routes.offer_message(db, nonce, message_id)
    discord_routes.record(db, settings, message_id, "short")
    discord_routes.learn_guild(db, principal, settings, guild)
    return "配對卡放到 #設定 了：5 分鐘內到 Discord 按「確認配對」，按的那個帳號就是主人。"


def discord_unregister(db):
    """設定頁「取消登記 Discord」：刪掉 transports 的 discord 列（白名單清空），配對重新開放。"""
    with db:
        db.execute("DELETE FROM transports WHERE channel='discord'")
    discord_routes.clear_offers(db)
    return "已取消登記 Discord：可以再按「配對 Discord」重新配對。"


def discord_routes_state(db):
    """設定頁 Discord 卡的頻道分工、保留設定、配對按鈕狀態。Discord 關著回 None（頁面不顯示這段）。"""
    if not transport.discord_enabled(db):
        return None
    principal = discord_principal(db)
    table = discord_routes.routes(db, principal) if principal else {}
    registered = discord_registered(db)
    return {
        "chat": (table.get("chat") or {}).get("channel_id", ""),
        "settings": (table.get("settings") or {}).get("channel_id", ""),
        "registered": registered, "owner": bool(principal),
        "can_pair": bool(principal) and not registered and bool((table.get("settings") or {}).get("channel_id"))
        and discord_running(),
        "pair_open": bool(discord_routes.open_offer(db)),
        "labels": {name: spec[0] for name, spec in discord_routes.SETTINGS.items()},
        **(discord_routes.panel_settings(db, principal) if principal else
           {name: spec[2] for name, spec in discord_routes.SETTINGS.items()}
           | {"choices": {name: list(spec[1]) for name, spec in discord_routes.SETTINGS.items()}}),
    }


async def discord_op(db, op, value):
    """設定頁 Discord 卡的動作：頻道 ID、保留時間、配對、取消登記。回給頁面顯示的一句話。
    Discord 旗標關著時一律不收（不寫 DB、不建表）。"""
    if not transport.discord_enabled(db):
        return "Discord 沒有打開，先在上面打開 Discord。"
    principal = discord_principal(db)
    text = str(value if value is not None else "").strip().strip('"').strip()
    if op == "discord_pair":
        return await discord_pair_offer(db)
    if op == "discord_unregister":
        return discord_unregister(db)
    if not principal:
        return "資料庫裡還沒有主人，這些還不能設定。"
    if op in ("discord_route_chat", "discord_route_settings"):
        role = op.removeprefix("discord_route_")
        name = f"#{HER}" if role == "chat" else "#設定"
        if not text:
            discord_routes.remove_route(db, principal, role)
            return f"{name} 的頻道清掉了。"
        error = discord_routes.set_route(db, principal, role, text)
        if error:
            return error
        tp, http = discord_tp(), DISCORD["http"]
        if role == "settings" and transport.discord_enabled(db) and not discord_running():
            discord_start()  # 還沒人登記時 Gateway 沒起：#設定 填好就能用「配對 Discord」按鈕，連上會自己畫釘選卡
        elif role == "settings" and discord_running() and tp is not None and http is not None:
            await discord_refresh_pins(db, http, tp, principal, reset=True)
        return f"{name} 登記好了。"
    if op in discord_routes.SETTINGS:
        return discord_routes.set_setting(db, principal, op, text)
    return "不認得這個 Discord 設定。"


def discord_health(db):
    """/health 的 Discord 欄位：關著回 None（/health 完全不變）；開著只給 enabled／connected／registered／last_error。
    last_error 只是狀態代號或例外型別（不含 token、訊息內容），再遮一次金鑰、截到 120 字。"""
    if not transport.discord_enabled(db):
        return None
    gateway = sys.modules.get("discord_gateway")
    status = getattr(gateway, "STATUS", None) or {}
    state, error = str(status.get("state") or ""), str(status.get("error") or "")
    last = error or (state if state in DISCORD_ERRORS else "")
    if not last and not discord_running():
        last = "not_running"
    out = {"enabled": True, "connected": discord_running() and state == "connected",
           "registered": discord_registered(db),
           "last_error": line_guard.redact_outgoing(last)[:120] if last else ""}
    if discord_routes.alerts():  # 卡片／釘選被拒（403）這類要人處理的事；沒有就不出現這個欄位
        out["alert"] = discord_routes.alerts()
    return out


async def app_post(db, text, mentions=()):
    """在 Discord 的 #設定 一字不差地說一則（沒登記就聊天頻道）。回 (頻道, Discord 的回應)；沒地方送回 ("", None)。
    不走 notify_route.send_discord：那裡會換字、遮長串、3 天後刪掉。"""
    channel, http = (DISCORD["channels"] or {}).get("discord"), DISCORD["http"]
    owner = schedule_host.owner(db, (DISCORD["channels"] or {}).get("line"))
    target = http and (notify_route.discord_target(db, owner, "settings", channel)
                       or notify_route.discord_target(db, owner, "chat", channel))
    if not target:
        return "", None
    return target, await discord_tp().post_message(http, target, {
        "content": text, "allowed_mentions": {"parse": [], **({"users": list(mentions)} if mentions else {})}})


async def app_notify(db, text):
    """不 @ 他的一則（她的 IG 要他知道的事）。送不出去回 False。"""
    _target, response = await app_post(db, text)
    return response is not None and response.status_code < 300


async def app_new_address(db, text):
    """手機 App 換了網址的那則（app_tunnel 排時間）。@ 他一下，頻道設成「只有提及才通知」也會跳；@ 放最後，不擠掉連結。
    新的貼好才刪上一則，不洗版；刪不掉的留著下次再刪。送不出去回 False。"""
    owner = schedule_host.owner(db, (DISCORD["channels"] or {}).get("line"))
    him = [address for name, address, _ in transport.addresses(db, owner) if name == "discord" and str(address).isdecimal()][:1]
    target, response = await app_post(db, text + "".join(f"\n<@{each}>" for each in him), him)
    if response is None or response.status_code >= 300:
        return False
    try:
        new = [[target, str(response.json()["id"])]]
    except (ValueError, KeyError, TypeError):
        LOG.info("address message has no id")
        new = []
    inbox, left = app_inbox.Inbox(db), []
    old = inbox.told_messages()
    inbox.told_messages(old + new)  # 先記下來：刪到一半被關掉，下次還找得到
    for channel_id, message_id in old:
        try:
            code = await discord_routes.delete_message(discord_tp(), DISCORD["http"], channel_id, message_id)
        except Exception as exc:  # noqa: BLE001 - 舊的刪不掉不影響新的
            LOG.info("old address message not deleted (%s)", type(exc).__name__)
            code = 0
        if code >= 300 and code not in (403, 404) or not code:
            left.append([channel_id, message_id])
    inbox.told_messages(left + new)
    return True


def ig_hooks(db, http, channels):
    """她的 IG 私訊用的：同一個收件關卡、同一個大腦；要他按的按鈕放在 Discord。"""
    async def approve(text, action):
        """她在 IG 講到要他同意的事：IG 沒有按鈕，這一則送到 Discord 聊天頻道讓他按。"""
        owner = schedule_host.owner(db, channels.get("line"))
        target = notify_route.discord_target(db, owner, "chat", channels.get("discord"))
        if not target:
            return False
        job = {"reply": target, "sender": owner, "event_id": "", "received_at": time.time()}
        return bool(await send(http, channels["discord"], job, f"（在 IG 聊到的，要你同意才做）\n{text}", DISCORD_XL_TITLE,
                               actions=[action], actions_last=True))
    return {"enqueue": enqueue, "channel": lambda owner: Channel("ig", "", "", owner, ""),
            "owner": lambda: schedule_host.owner(db, channels.get("line")), "host": xl_channel.HttpHost(http),
            "tell": lambda text: app_notify(db, text), "approve": approve}


def app_panel(app, db):
    """手機 App 的設定頁（app_pages.Pages）：和網頁設定頁同一套動作、同一份狀態；手機上不給動的那幾個不接。"""
    import settings_doc  # noqa: PLC0415
    import xl_diary  # noqa: PLC0415

    def owner():
        return schedule_host.owner(db, app.state.channels.get("line"))

    def hooks():
        state = app.state
        webui, dsh = getattr(state, "webui", None), getattr(state, "dsh", None)
        src = {"workers": getattr(state, "workers", None), "scheduler": getattr(state, "scheduler", None), "dsh": dsh,
               "pet": PET["runtime"], "pet_running": line_pet.running, "deep_job": DEEP_JOB, "voice_pending": VOICE_PENDING,
               "voice_engine": VOICE.get("engine"), "tunneled": False, "panel_tunnel": panel_tunnel.state(), "http": getattr(webui, "http", None)}
        return webui, {**panel_hooks(db, webui, dsh), "status": lambda sender: line_control_status.collect(db, webui, sender, src)}

    async def state():
        webui, use = hooks()
        return await line_web_panel.state(db, webui, owner(), use, False)

    async def status():
        return await hooks()[1]["status"](owner())

    async def act(op, value):
        webui, use = hooks()
        notice = line_control_status.cost_act(db, op, value)
        return await line_web_panel.act(db, webui, owner(), {"op": op, "value": value}, use) if notice is None else notice

    def pet_chats(limit, bubbles):
        context = app.state.webui.context
        chat_id = xl_after.chat_of(db, home("pet"), owner())
        messages = context.recent_turns(chat_id, line_pet_history.SCAN) if chat_id else []
        return {"items": line_pet_history.items(messages, limit, bubbles), "counts": line_pet_history.counts(messages),
                "ok": True}

    return {"state": state, "status": status, "act": act, "pet_chats": pet_chats,
            "diary": lambda day, version: {"ok": True, **xl_diary.panel_view(db, day or None, version)},
            "known": lambda op: op in ("memreuse_alias_yes", "memreuse_alias_no") or settings_doc.known(op)}


def app_hooks(db, http, channels, app=None):
    """手機 App 開著時用的（xl_app_live.Live）：同一個收件關卡、同一個大腦、同一隻桌寵。app 有給才有歷史、搜尋、設定頁。"""
    more = {
            "archive": lambda: getattr(getattr(app.state, "webui", None), "context", None) and app.state.webui.context.db,
            "panel": app_panel(app, db)} if app else {}
    return {"owner": lambda: schedule_host.owner(db, channels.get("line")), "channels": channels,
            "channel": lambda owner: Channel("app", "", "", owner, ""), "enqueue": enqueue, "fast": is_fast,
            "media": discord_xl_media, "pending": discord_xl_pending, "shots": discord_xl_shots,
            "voice": xl_said_aloud if VOICE["engine"] else None, "link_preview": app_links.look,
            "outbox": discord_media.outbox_root, "deep": discord_xl_deep, "act_note": pet_act_note, "perform": pet_perform, "pet_ask": pet_ask_owner,
            "notify": lambda text: app_new_address(db, text), "status_view": lambda owner: discord_status_view(db, owner),
            "pet": lambda: PET["runtime"], "gpu_changed": discord_gpu_changed,
            "working": lambda: bool(DEEP_JOB["task"] and not DEEP_JOB["task"].done()), **more}


def web_hooks(db, http, channels, app):
    """電腦上的聊天頁用的（web_chat.Live）：同一個收件關卡、同一個大腦、同一份封存。"""
    def channel(owner):  # 指令由收件的 worker 做，它從 channels 找得到這一頁
        channels["web"] = Channel("web", "", "", owner, "")
        return channels["web"]

    def owner():
        return schedule_host.owner(db, channels.get("line"))

    channel(owner() or "")
    return {"enqueue": enqueue, "channel": channel, "owner": owner, "host": xl_channel.HttpHost(http), "fast": is_fast,
            "deep": lambda job, question: discord_xl_deep(http, channels["web"], job, question),
            "act_note": lambda sender: pet_act_note(sender, "web"), "perform": lambda sender, act: pet_perform(sender, act, "web"),
            "voice": xl_said_aloud if VOICE["engine"] else None, "pause": standby_store,
            "archive": lambda: getattr(getattr(app.state, "webui", None), "context", None) and app.state.webui.context.db}


CHANNEL_TASKS = {"discord": discord_channel_tasks}


@asynccontextmanager
async def lifespan(app):
    setup_logging(os.path.dirname(os.path.abspath(os.getenv("DB_PATH", "bridge.sqlite3"))))
    await asyncio.to_thread(build_info.read_commit)  # 跑的是哪一版：啟動時讀一次
    db = open_db()
    first_setup.prepare(db, {name: bool(key) for name, key in xl_quick._KEYS.items()})  # noqa: SLF001 - 只看有沒有金鑰
    channels = channel_settings(db)
    app.state.db, app.state.channels = db, channels
    transport.migrate(db, channels)  # 身分對應表（Discord）：只新增、可重跑；既有資料都對到 LINE 主人
    STANDBY["store"] = pause_notes.Store(db, lambda: schedule_host.owner(db, channels.get("line")))  # 上次開著就還是開著
    mark_interrupted(db, channels)
    with db:
        db.execute("UPDATE held_parts SET claimed=NULL WHERE claimed IS NOT NULL")  # 上次送到一半的放回去
        db.execute("UPDATE deep_jobs SET status='interrupted' WHERE status='running'")
    purge_media(everything=True)  # 重啟後記憶體裡的對照已不在，磁碟上的暫存附件一律清掉
    boot_settings(db, channels)
    # DISCORD_DRY_RUN=1 時 discord.com 的 REST 送出只記事件、不真的送（預設關＝mounts 是空的）
    async with httpx.AsyncClient(timeout=25, trust_env=False, mounts=discord_dryrun.mounts()) as http:
        # 金鑰只從環境變數 FISH_AUDIO_KEY 讀（Line.ps1 帶進來）；逾時／latency／語速每次從設定頁讀
        FISH["client"] = line_fish.Fish(http, db, tuning=fish_settings)
        FISH["plan"] = lambda: voice_plan(db, channels["line"])
        # host＝功能宿主（xl_base.Host）：模型呼叫走 xl_quick 直連，記憶走本機記憶庫 line_xl_store，對話封存走 LineContext。
        archive = os.path.join(os.path.dirname(os.path.abspath(os.getenv("DB_PATH", "bridge.sqlite3"))),
                               "line_archive.sqlite3")
        context = LineContext(archive, embedder=os.getenv("LINE_SEMANTIC", "1") != "0")
        host = Host(http, context=context, quick=xl_quick.Direct(http))
        app.state.host = host
        line_memory.SELF_LEDGER = db  # 她的記憶被封存／改口時寫進改變帳（xl_selfchange）
        # LINE／Discord 一般聊天都走這個 context，帶她最近的生活（設定頁可關；standby 開著時不帶）
        context.ownlife = lambda query="": line_ownlife.chat_block(
            db, schedule_host.owner(db, channels.get("line")), query=query)
        line_ownlife.OWNER = lambda: schedule_host.owner(db, channels.get("line"))  # 先 Discord 再 LINE
        if os.getenv("WEB_BOOST", "1") != "0":
            host.booster = web_boost.WebBoost(http, finder=lambda q: claude_search.rows(host, q))
            host.booster.embedder = context.embedder  # 搜尋結果用同一個本機向量模型重排
            web_boost.apply_settings(db)  # 設定頁「查資料」存的重查／過時天數／地域錨點
        if os.getenv("LINE_VOICE", "1") != "0":
            VOICE["engine"] = line_voice.Voice(FISH["client"], lambda: voice_plan(db, channels["line"]))
        dsh_url = os.getenv("DSH_URL")
        dsh = Dsh(http, dsh_url) if dsh_url else None
        app.state.dsh = dsh
        # DSH 每次 /task 回來的用量記進封存（工作模式回覆、深查、圖表、桌寵都走這裡）
        dsh_client.set_usage_sink(context.record_usage)
        tasks = [
            asyncio.create_task(worker(db, http, channels, host, dsh)),
            asyncio.create_task(worker(db, http, channels, host, dsh, controls=True)),
        ]
        # 每個通道自己的背景工作（Discord）
        for start in CHANNEL_TASKS.values():
            tasks.extend(start(app, db, http, channels, host, dsh_url))
        tasks.extend(schedule_host_tasks(app, db, http, channels, host, dsh_url))  # 排程宿主只有一個、和通道無關
        # 設定頁開關打開才起門口和通道；自己看管，不放進 workers（掛掉不能讓 /health 503）
        social_dm.HOOKS.update(ig_hooks(db, http, channels))  # 她的 IG 私訊；設定頁開著、認得他的帳號才會看
        phone = asyncio.create_task(xl_app_run.run(db, http, app_hooks(db, http, channels, app)))
        if first_setup.ON:  # 電腦上的聊天頁；一樣不放進 workers
            import web_chat  # noqa: PLC0415
            web_chat.start(db, web_hooks(db, http, channels, app))
        # 手機設定頁的臨時連線：這裡只負責沒人用就關、接手上次那條；一樣不放進 workers
        panel_door = panel_tunnel.start(lambda: int(discord_routes.setting(
            db, schedule_host.owner(db, channels.get("line")) or "", "discord_panel_idle")))
        scheduler = getattr(app.state, "scheduler", None)
        if scheduler is not None:  # 閒時會話要在桌寵上說話走 show_bubble（沒開桌寵回 "off"）
            scheduler.pet_say = pet_say
        app.state.webui = host  # 設定頁、端點拿到的也是同一個功能宿主（屬性名沿用舊的）
        if os.getenv("LINE_PET", "1") != "0":  # 桌寵：dsh-pet 沒開時什麼都不做
            runtime = pet_runtime(db, host, channels["line"], host=xl_channel.HttpHost(http))
            app.state.pet_runtime = PET["runtime"] = runtime
            xl_forget.OTHERS["desk"] = runtime.asked  # 她的工具 desk（在另一個行程）送過來的
            xl_sort.HIM = runtime.him  # 她回話時沒用工具、聊完才認出來的
            tasks.append(asyncio.create_task(runtime.run()))
            if os.getenv("LINE_DESK", "1") != "0" and os.name == "nt":  # 語音＋看螢幕（快捷鍵、念出來、定時讀字）
                runtime.desk = desk_runtime(db, host, runtime)
                tasks.append(asyncio.create_task(runtime.desk.run()))
        tasks.append(asyncio.create_task(undo_cleaner(db, lambda: schedule_host.owner(db, channels.get("line")))))
        if os.name == "nt" and os.getenv("LINE_GPU_GUARD", "1") != "0":
            # 顯卡讓路（自動讓路預設關；手動「強制讓出」時的善後照做）
            tasks.append(asyncio.create_task(gpu_guard_task(db, channels, host)))
        # 大腦召回讀的即時記憶表（每 3 分鐘對帳；寫入後 line_memory 立刻補）
        import line_memory_live  # noqa: PLC0415
        tasks.append(asyncio.create_task(line_memory_live.loop(
            host, os.path.join(context.folder, "line_archive.sqlite3"))))
        # 大腦回完之後的事（沒有要做的時候只是每幾秒看一下）
        tasks.append(asyncio.create_task(xl_after.drain_loop(db, xl_after_steps(db, host))))
        # 她用 memory_change 改「他的長期記憶」（工具在另一個行程，這裡代寫）
        tasks.append(asyncio.create_task(xl_forget.loop(db, host)))
        # 她用 search 工具上網搜尋（工具在另一個行程、沒有金鑰，這裡代送、記帳、守每月上限）
        tasks.append(asyncio.create_task(claude_search.loop(db, host)))
        tasks.append(asyncio.create_task(STANDBY["store"].loop()))  # 「這段先不要記」關掉以後的收尾
        # standby 開著沒，公布給她的工具和 xl-host（讀不到就不寫帳）
        tasks.append(asyncio.create_task(her_log.publish_loop(
            db, lambda: schedule_host.owner(db, channels.get("line")))))
        # 她的帳：舊資料補進去、每天和舊表比一次筆數和編號（結果在 /health 的 her_log）
        tasks.append(asyncio.create_task(her_log_old.loop(db, lambda: schedule_host.owner(db, channels.get("line")))))
        app.state.workers = tasks
        try:
            yield
        finally:
            if DEEP_JOB["task"]:
                tasks.append(DEEP_JOB["task"])
                DEEP_JOB["task"] = None
            if DISCORD["task"]:  # Discord Gateway 不在 workers 裡，收尾時一起取消
                tasks.append(DISCORD["task"])
                DISCORD["task"] = None
            tasks.append(phone)
            if first_setup.ON:
                tasks.extend(web_chat.stop())
            if panel_door:
                tasks.append(panel_door)
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            with suppress(Exception):
                await host.close()
            with suppress(Exception):  # 封存庫一定會開：關服務時一起放掉，不留檔案鎖
                context.db.close()
            if line_memory.SELF_LEDGER is db:  # 關掉的庫不留著給人用
                line_memory.SELF_LEDGER = None
            STANDBY["store"] = None
            db.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
if first_setup.ON:
    app.router.routes.extend(first_setup.routes())
# PUBLIC_ONLY 目的：從外面（手機的臨時連線）只進得了設定頁，資料和動作還要有鑰匙（panel_sender）；其餘一律 404、只給本機。
# 對標 Cloudflare Quick Tunnels 文件：quick tunnel 只適合測試，網址公開，縮小暴露面。
PUBLIC_PATH = "/panel"


def public_path(path):
    return path == PUBLIC_PATH or path.startswith(PUBLIC_PATH + "/")


def tunneled(request):
    return bool(request.headers.get("cf-ray") or request.headers.get("cf-connecting-ip"))


# 只給本機的路（/health、/pet/* …）再檢查 Host，擋 DNS rebinding（壞網頁把自己的網域指到 127.0.0.1
# 來讀）。dsh-pet、watchdog 都用 127.0.0.1；testserver 是程式內測試用的名字，瀏覽器不會送。
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]", "testserver")


def local_host(request):
    host = (request.headers.get("host") or "").strip().lower()
    if host.startswith("["):  # [::1]:18791
        name = host[:host.find("]") + 1]
    else:
        name = host.split(":", 1)[0]
    return name in LOCAL_HOSTS


@app.middleware("http")
async def public_paths_only(request: Request, call_next):
    if not public_path(request.url.path) and (tunneled(request) or not local_host(request)):
        guard_events.note("PUBLIC_PATH", "outside" if tunneled(request) else "host", "block", "bridge")
        return Response(status_code=404)
    return await call_next(request)


@app.get("/health")
async def health(request: Request):
    running_age = None
    try:  # 最老那一則 running 從收件到現在幾秒（含排隊）：給看門狗看卡住沒有，不因此回 503
        oldest = request.app.state.db.execute("SELECT min(received_at) FROM jobs WHERE status='running'").fetchone()[0]
        running_age = int(time.time() - oldest) if oldest is not None else None
    except Exception as exc:  # noqa: BLE001 - /health 不能因為查表壞掉
        LOG.warning("health job age skipped (%s)", type(exc).__name__)
    if any(task.done() for task in request.app.state.workers):
        # 503 也帶「她是不是正在回話」和設定頁的等待上限，看門狗（Line.ps1 Repair-Bridge）
        # 看到正在回話、還沒超過上限就這一輪先不重啟。只有數字，不含內容。
        wait = line_deliver.RESTART_WAIT_DEFAULT
        try:
            db = request.app.state.db
            wait = line_deliver.restart_wait_seconds(db, home_owner(db, request.app.state.channels))
        except Exception as exc:  # noqa: BLE001 - /health 不能因為設定壞掉
            LOG.warning("health restart wait skipped (%s)", type(exc).__name__)
        return JSONResponse({"detail": "Worker stopped", "restart_wait_s": wait,
                             **({"running_job_age_s": running_age} if running_age is not None else {})},
                            status_code=503)
    trouble = {name: reason for name, (at, reason) in claude_search.TROUBLE.items() if time.time() - at < 3600}
    embed_down = {}
    try:  # 向量壞了、只剩關鍵字檢索時看得到（只有模型名、錯誤類別、次數、幾秒後重試）
        embed_down = line_embed.health()
    except Exception as exc:  # noqa: BLE001 - /health 不能因為這個壞掉
        LOG.warning("health embed skipped (%s)", type(exc).__name__)
    mood = None
    try:  # 心情只給還沒收尾的事件數和最後動靜時間（不含內容）
        db = request.app.state.db
        mood = line_mood.health(db, home_owner(db, request.app.state.channels))
    except Exception as exc:  # noqa: BLE001 - /health 不能因為心情壞掉
        LOG.warning("health mood skipped (%s)", type(exc).__name__)
    discord = None
    try:  # Discord 只給開關、連線、登記了沒、最後錯誤代號（關著時沒有這個欄位，/health 和以前一模一樣）
        discord = discord_health(request.app.state.db)
    except Exception as exc:  # noqa: BLE001 - /health 不能因為 Discord 壞掉
        LOG.warning("health discord skipped (%s)", type(exc).__name__)
    phone = None
    try:  # 手機 App 只給門口、通道、幾支手機、最後錯誤代號（關著時沒有這個欄位）
        phone = xl_app_run.health()
    except Exception as exc:  # noqa: BLE001 - /health 不能因為 App 壞掉
        LOG.warning("health app skipped (%s)", type(exc).__name__)
    pet = None
    try:  # 桌寵只給開關、連線、在不在（純記憶體，不含程式名稱、標題）
        runtime = PET["runtime"]
        pet = runtime.health() if runtime else None
    except Exception as exc:  # noqa: BLE001 - /health 不能因為桌寵壞掉
        LOG.warning("health pet skipped (%s)", type(exc).__name__)
    social = None
    try:  # 登入滑 IG／Threads 只給開關、狀態、要不要他處理（從沒登入過又沒開時沒有這個欄位）
        db = request.app.state.db
        social = social_feed.health(db, schedule_host.owner(db, request.app.state.channels.get("line")))
    except Exception as exc:  # noqa: BLE001 - /health 不能因為登入滑壞掉
        LOG.warning("health social skipped (%s)", type(exc).__name__)
    persona = None
    try:
        db = request.app.state.db
        persona = xl_persona.health(db, schedule_host.owner(db, request.app.state.channels.get("line")))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("health persona skipped (%s)", type(exc).__name__)
    backup_brain = None
    try:  # 主腦出錯、現在用 DeepSeek 備援：原因、從什麼時候（平常沒有這個欄位）
        backup_brain = xl_guard.health(request.app.state.db)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("health backup skipped (%s)", type(exc).__name__)
    backup = None
    try:  # 每種備份最近成功是幾小時前；超過 30 小時有 alert
        backup = line_memory_backup.health(request.app.state.db)
    except Exception as exc:  # noqa: BLE001 - 讀不到也要看得到
        LOG.warning("health backup files failed (%s)", type(exc).__name__)
        backup = {"unreadable": type(exc).__name__}
    ledger = None
    try:  # 她的帳：幾列、和舊表連續幾天一致、24 小時內寫失敗幾次（只有數字和錯誤代號）
        ledger = her_log.health(request.app.state.db)
    except Exception as exc:  # noqa: BLE001 - 讀不到也要看得到，不能只是少一欄
        LOG.warning("health her_log failed (%s)", type(exc).__name__)
        ledger = {"unreadable": type(exc).__name__}
    mirror = None
    try:  # 24 小時內程式害她沒做成的（種類、次數、時間）、答應他的事一直沒動的件數；平常沒有這個欄位
        mirror = xl_mirror.health(request.app.state.db,
                                  schedule_host.owner(request.app.state.db, request.app.state.channels.get("line")))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("health mirror failed (%s)", type(exc).__name__)
        mirror = {"unreadable": type(exc).__name__}
    return {"status": "ok", "service": "bridge", **build_info.fields(),
            "dsh": bool(getattr(request.app.state, "dsh", None)),
            **({"plugins_alert": build_info.PLUGINS["alert"]} if build_info.PLUGINS["alert"] else {}),
            **({"backup_brain": backup_brain} if backup_brain else {}),
            **({"mood": mood} if mood else {}),
            **({"backup": backup} if backup else {}),
            **({"her_log": ledger} if ledger else {}),
            **({"mirror": mirror} if mirror else {}),
            **({"persona": persona} if persona else {}),
            **({"social": social} if social else {}),
            **({"pet": pet} if pet else {}),
            **({"discord": discord} if discord else {}),
            **({"app": phone} if phone else {}),
            **({"running_job_age_s": running_age} if running_age is not None else {}),
            **({"search_engines_down": trouble} if trouble else {}),
            **({"embed_down": embed_down} if embed_down else {})}


@app.get("/pet/mood")
async def pet_mood(request: Request):
    """給桌寵（只限本機；不在 PUBLIC_PATH 底下，經 tunnel 進來一律 404）。
    只有她自己的心情：她自己記的桌寵表情和時間，不含事件內容；standby 開或關回的都一樣。"""
    db = request.app.state.db
    return line_mood.pet_view(db, home_owner(db, request.app.state.channels))


PANEL_BODY_MAX = 1024 * 1024  # 設定頁送來的 JSON
PET_CHAT_MAX = 64 * 1024  # 桌寵輸入框一句話
PET_COMPLETIONS_MAX = 16 * 1024 * 1024  # dsh-pet 對話框（可能帶最多 4 張 data URL 圖）


async def read_body(request, limit):
    """有上限地讀 body：Content-Length 先擋，串流讀時再擋一次；超過就 413，不整包讀進記憶體。"""
    declared = request.headers.get("content-length")
    if declared and declared.strip().isdigit() and int(declared) > limit:
        raise HTTPException(413)
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > limit:
            raise HTTPException(413)
        body.extend(part)
    return bytes(body)


async def read_json(request, limit):
    """read_body 之後再解 JSON；格式不對丟 ValueError（呼叫端照原本的方式處理）。"""
    body = await read_body(request, limit)
    try:
        return json.loads(body) if body else None
    except UnicodeDecodeError as exc:
        raise ValueError("body is not utf-8") from exc


@app.post("/pet/chat")
async def pet_chat(request: Request):
    """桌寵輸入框送來的一句話（只限本機，要帶 bridge 啟動時產生的權杖）。回覆非同步放到泡泡。"""
    runtime = PET["runtime"]
    token = request.headers.get("x-pet-token", "")
    if not runtime or not hmac.compare_digest(token.encode(), runtime.chat_token.encode()):
        raise HTTPException(403)
    try:
        body = await read_json(request, PET_CHAT_MAX)
    except ValueError:
        body = {}
    text = " ".join(str((body or {}).get("text") or "").split())[:500] if isinstance(body, dict) else ""
    if not text:
        return {"ok": False}
    task = asyncio.create_task(runtime.chat(text))
    PET["chats"].add(task)
    task.add_done_callback(PET["chats"].discard)
    return {"ok": True}


# ---- dsh-pet 內建「對話」框改接夥伴：dsh-pet 把 AI 設成 OpenAI 相容、網址指到這裡 ----
PET_SUFFIXES = ("\n\n[配图]", "\n\n[动作]")  # dsh-pet 自己加在使用者那句後面的指示，不是他說的
PET_AUTO = ("随便说一句日常碎碎念", "你正在睡觉")  # dsh-pet 自己到時間發的碎碎念／夢話（他沒點）的開頭
PET_WAIT = 50  # 秒：dsh-pet 對話整體 60 秒逾時，來不及就先回一句、答案好了用泡泡補
PET_LATER = "我想一下喔，等等用泡泡跟你說。"


def pet_bearer(request):
    runtime = PET["runtime"]
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    if not runtime or not token or not hmac.compare_digest(token.encode(), runtime.chat_token.encode()):
        raise HTTPException(401)
    return runtime


def pet_last_text(body):
    """OpenAI 格式 messages 裡最後一則 user 的文字（去掉 dsh-pet 自己加的配圖／動作指示）。"""
    messages = body.get("messages") if isinstance(body, dict) else None
    for message in reversed(messages if isinstance(messages, list) else []):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(str(part.get("text") or "") for part in content
                              if isinstance(part, dict) and part.get("type") == "text")
        text = str(content or "")
        for suffix in PET_SUFFIXES:
            text = text.split(suffix, 1)[0]
        return text.strip()[:2000]
    return ""


def pet_last_images(body):
    """最後一則 user 附的圖（dsh-pet 對話框貼圖）：只收 data:image/ 的 data URL，最多 4 張。"""
    messages = body.get("messages") if isinstance(body, dict) else None
    for message in reversed(messages if isinstance(messages, list) else []):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        found = []
        for part in content if isinstance(content, list) else []:
            if isinstance(part, dict) and part.get("type") == "image_url":
                url = part.get("image_url")
                url = url.get("url") if isinstance(url, dict) else url
                if isinstance(url, str) and url.startswith("data:image/"):  # 不收網址，不替人去抓外部圖
                    found.append(url)
        return found[:4]
    return []


def pet_hushed(runtime):
    """standby 開著、桌寵在睡覺。"""
    check = getattr(runtime, "hushed", None)
    return bool(callable(check) and check() is True)


async def pet_answer(runtime, text, images=()):
    """回 dsh-pet 的那句。他說的話走大腦（xl-host channel="pet"）。
    dsh-pet 自己到時間發的碎碎念／夢話（他沒點）：回空字串，dsh-pet 什麼都不顯示，不叫模型。"""
    auto = any(text.startswith(key) for key in PET_AUTO)
    if auto and not images:
        return ""
    if pet_hushed(runtime):  # standby 開著：桌寵睡著，不叫模型
        return line_pet_worker.SLEEP_TALK
    job = asyncio.create_task(runtime.reply(text, images=list(images)) if images else runtime.reply(text))
    PET["chats"].add(job)
    job.add_done_callback(PET["chats"].discard)
    hint_fn = getattr(runtime, "hint_thinking", None)  # 想超過 3 秒先冒泡泡（不說的話看起來像沒反應）
    hint = asyncio.create_task(hint_fn(job)) if callable(hint_fn) else None
    try:
        reply = await asyncio.wait_for(asyncio.shield(job), PET_WAIT)
        if hint is not None and await hint:
            await runtime.clear_hint()
        return reply
    except asyncio.TimeoutError:
        later = asyncio.create_task(runtime.show_later(job))
        PET["chats"].add(later)
        later.add_done_callback(PET["chats"].discard)
        return PET_LATER


def pet_chunk(ident, delta, finish=None):
    data = {"id": ident, "object": "chat.completion.chunk", "created": int(time.time()), "model": "buddy",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"


@app.get("/pet/v1/models")
async def pet_models(request: Request):
    pet_bearer(request)
    return {"object": "list", "data": [{"id": "buddy", "object": "model", "owned_by": "buddy"}]}


@app.post("/pet/v1/chat/completions")
async def pet_completions(request: Request):
    """只限本機（不在 PUBLIC_PATH 底下）、要帶 bridge 這次開機產生的權杖。對話原文不進 log。"""
    runtime = pet_bearer(request)
    try:
        body = await read_json(request, PET_COMPLETIONS_MAX)
    except ValueError:
        body = {}
    text, images = pet_last_text(body), pet_last_images(body)
    if images and not text:
        text = "（他傳了一張圖給你）"
    if not text:
        raise HTTPException(400)
    ident = "chatcmpl-pet-" + secrets.token_hex(6)
    if not (isinstance(body, dict) and body.get("stream")):
        reply = await pet_answer(runtime, text, images)
        return {"id": ident, "object": "chat.completion", "created": int(time.time()), "model": "buddy",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": reply},
                             "finish_reason": "stop"}]}

    async def stream():
        yield pet_chunk(ident, {"role": "assistant"})  # 先回標頭和第一段，dsh-pet 才不會以為卡住
        reply = await pet_answer(runtime, text, images)
        yield pet_chunk(ident, {"content": reply})
        yield pet_chunk(ident, {}, "stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"cache-control": "no-store"})


RECALL_THINK_MAX = 64 * 1024


@app.post("/xl/recall/think")
async def recall_think(request: Request):
    """她開口前先想一下可能記得什麼（xl_recall_think）：xl-host 把前幾句和候選記憶送來，用她現在的模型問一次。
    只限本機（不在 PUBLIC_PATH 底下）、要帶 xl-host 的通行碼。不記內容。"""
    try:
        key = xl_host.TOKEN_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    supplied = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not key or not hmac.compare_digest(supplied.encode(), key.encode()):
        # 目的：只有 xl-host 能叫她的模型想事情（花他的錢）
        guard_events.note("recall_think_pass", "token", "block", "recall.think")
        raise HTTPException(403)
    try:
        body = await read_json(request, RECALL_THINK_MAX)
        talk, memories = body["talk"], body["memories"]
        if not isinstance(talk, str) or not isinstance(memories, list) or not all(isinstance(m, str) for m in memories):
            raise ValueError("talk and memories are required")
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400) from None
    try:
        return {"text": await xl_recall_think.ask(request.app.state.host, talk, memories)}
    except Exception as exc:  # noqa: BLE001 - xl-host 會用不叫模型的替補；這裡只記類型
        LOG.warning("recall think failed (%s)", type(exc).__name__)
        raise HTTPException(503) from None


PET_ASR_MAX = 10 * 1024 * 1024


@app.post("/pet/v1/asr")
async def pet_asr(request: Request):
    """dsh-pet 對話框的麥克風（要先把 dsh-pet 的麥克風指到這裡）：multipart 欄位 file（或 audio）→ {"text"}。
    只限本機、要帶 bridge 這次開機的權杖；錄音只在記憶體，不存檔、不進 log。"""
    runtime = pet_bearer(request)
    if pet_hushed(runtime):  # standby 開著：桌寵睡著，錄音不送出去聽寫
        return {"text": ""}
    body = await read_body(request, PET_ASR_MAX)
    if not body:
        raise HTTPException(400)
    parts = line_fish.parse_multipart(body, request.headers.get("content-type", ""))
    name, mime, audio = parts.get("file") or parts.get("audio") or ("", "", b"")
    fish, model = FISH["client"], fish_asr_model()
    if not audio:
        raise HTTPException(400)
    if not (fish and model and fish.ready()):
        raise HTTPException(503)
    db = getattr(getattr(request.scope.get("app"), "state", None), "db", None)
    owner = runtime.owner() if db is not None and callable(getattr(runtime, "owner", None)) else None
    limit = line_pet_presence.setting(db, owner, "voice_daily") if owner else "0"
    if not line_desk_voice.QUOTA.take(db, limit):  # 桌寵聽寫也算一則，先佔名額
        raise HTTPException(429)
    try:
        heard = await fish.asr(audio, model=model, filename=name or "speech.webm", mime=mime or "audio/webm",
                               purpose="pet")
    finally:
        line_desk_voice.QUOTA.release()
    if not heard:
        raise HTTPException(502)
    return {"text": heard["text"]}


def desk_runtime(db, webui, runtime):
    """語音＋看螢幕：每天那一筆寫進長期記憶（情節記憶）；standby 開著時不記。
    附件、轉傳、網頁整理出來的記憶要先放待確認；這筆是她自己整理他的一天，直接記。"""
    async def remember(text, said=None):
        # 出處：有他說的原話就用原話（speaker＝user）；看螢幕的每日一筆用原始觀察紀錄（observation）；
        # 兩個都沒有才退回這段文字本身（system）。
        if webui and not standby():
            content = str(text)
            said = said or getattr(text, "said", "")
            observed = getattr(text, "observed", "")
            evidence, speaker = ((said, "user") if said else (observed, "observation") if observed
                                 else (content, "system"))
            await line_memory.remember(
                webui, content, memory_type="context", path=line_memory.MEMORY_PATHS["episode"],
                channel="desk", label="desk", speaker=speaker, evidence=evidence)

    def standby():
        store = STANDBY["store"]
        sender = runtime.owner()
        try:
            return bool(store and sender and store.active(sender))
        except Exception:  # noqa: BLE001 - 判斷不了就先不記
            return True

    return line_desk_voice.Desk(runtime, FISH["client"], db, remember=remember, standby=standby)


def pet_runtime(db, webui, channel, host=None):
    """組桌寵背景工作：桌面對話和右鍵選單走大腦，偵測不叫模型。
    host：xl_channel.HttpHost（測試給假的）。泡泡由閒時醒來的她決定（PetRuntime.show_bubble），這裡不寫泡泡。"""
    owner = lambda: home_owner(db, {"line": channel})  # noqa: E731

    async def write(sender, situation, **how):  # 右鍵選單（他點的）：how＝long（天氣可以說兩三句）
        text = await xl_pet.ask(host, sender, situation, menu=True, long=bool(how.get("long")), standby=standby)
        return line_reachout.clean_chat(text)

    async def answer(sender, text, cfg, line, images=(), voice=False, acts=None, sent=False, approved=None):
        return await pet_reply(db, host, sender, text, line, images=images, voice=voice, acts=acts,
                               standby=standby, sent=sent, approved=approved)

    def usage():
        context = getattr(webui, "context", None)
        return context.purpose_summary(time.time(), 1) if context is not None else {}

    async def balance(sender):  # 右鍵「查看餘額」：DeepSeek＋Fish 餘額＋這個月 Fish 用量
        booster = getattr(webui, "booster", None)
        found = await line_care.deepseek_balance(webui, booster.http) if webui and booster else ""
        lines = [f"DeepSeek 餘額：{found}" if found else "DeepSeek 餘額查不到耶（金鑰或網路有問題？）"]
        fish = FISH["client"]
        if fish and fish.ready():
            credit = await fish.credit()
            lines.append(f"Fish 餘額：US${credit:.2f}" if credit is not None else "Fish 餘額查不到")
        lines.append(line_fish.usage_text(db))
        return "\n".join(lines)

    async def todo(sender):  # 右鍵「待辦事項」：夥伴的 LINE 提醒
        return line_schedule.list_reminders(db, HOME, sender)

    async def weather(sender):  # 右鍵「查詢天氣」：早報設定的城市（預設台北）
        booster = getattr(webui, "booster", None)
        if not booster:
            return ""
        city = line_schedule.morning_row(db, HOME, sender).get("city") or "台北"
        lines = await booster.weather_facts(city, line_schedule.now_taipei())
        return "\n".join(lines)

    def standby(sender):  # standby 開著：桌寵睡覺
        store = STANDBY["store"]
        return bool(store and store.active(sender))

    async def said(sender, text):  # 她自己冒的泡泡記進對話
        return await pet_said(db, webui, sender, text, standby)

    async def write_lines(system, request):  # 碰她時的話，她照自己的人設先寫好（人設有變才叫）
        return await line_inner.ask_flash(webui, [{"role": "system", "content": system},
                                                  {"role": "user", "content": request}],
                                          pet_lines.MAX_TOKENS, purpose="pet")

    return line_pet_worker.PetRuntime(
        db, owner, persona=lambda: xl_persona.working_text(db), write_lines=write_lines if webui else None, write=write, answer=answer, usage=usage, standby=standby, said=said,
        tools={"balance": balance, "todo": todo, "weather": weather},
        mood=lambda sender: line_mood.pet_view(db, sender),
        last_line=lambda sender: last_heard.from_jobs(db, sender))  # 他剛用手機（LINE／Discord）傳：看收件紀錄


PET_SAID = f"【系統：下面這句是{HER}在桌寵上自己冒出來的泡泡，他沒有傳訊息】"


async def pet_said(db, webui, sender, text, standby):
    """桌寵泡泡存進封存庫（只記錄、不叫模型，不經 Open WebUI）。
    standby 開著、判斷不了都不寫。
    一律寫進 LINE 那段對話（桌寵就是夥伴本體，不分兩段）。"""
    if not webui or not sender or not str(text or "").strip():
        return False
    try:
        if standby(sender):
            return False
    except Exception:  # noqa: BLE001  # 判斷不了就當開著
        return False
    return xl_after.record_said(db, getattr(webui, "context", None), home("pet"), sender,
                                line_reachout.PET_MARK + PET_SAID, text)


async def pet_reply(db, host, sender, text, line="", images=(), voice=False, *, acts=None, standby=None, sent=False,
                    approved=None):
    """桌面對話：走大腦 xl-host 的 channel="pet"，和 Discord 同一個會話（主會話），
    記憶、人設、用電腦、改動閘門都在大腦裡，這裡只做轉接（xl_pet.ask）。
    line：他現在畫面上的那一行；images：data URL（存成檔案當附件）；voice：他用說的、回覆會念出來。
    sent：圖是他自己貼給她的（不是程式每句附的畫面）→ 留一份，回完話她讀圖記成筆記（和 Discord 同一套）。
    acts：自己動（她回話最後寫〔動作：…〕〔移動：…〕；xl-host 拿掉、跟著泡泡交回來，記在 acts["picked"] 由桌寵去做）。
    授權：和 Discord 同一套（line_authz）：每輪帶授權碼；approved＝他在泡泡上按了「照這樣做」的那張清單。
    她列的〔待確認動作〕和〔選項〕跟著回覆帶回去（pet_ask.Said），由桌寵放成泡泡上的按鈕。
    standby 開著：不送大腦，回夢話。
    用電腦、要他同意的事都在大腦裡做。"""
    if host is None or not sender:
        return ""
    note = acts.get("note") if acts else ""
    assent = None if images and sent or line_authz.was_suggested(sender, text) else {"where": "pet"}  # 整則「好」
    authz, _level = line_authz.turn_grant(db, sender, text, "voice" if voice else "text", approved, channel="pet",
                                          assent=assent, files=bool(images and sent))
    asks = {}
    answer = await xl_pet.ask(host, sender, text, images=images, voice=voice, hint=line, extra=note,
                              standby=standby, acts=acts, authz=authz, asks=asks,
                              shots=(lambda rid, files: line_ownlife.hold_shots(db, rid, files)) if sent else None)
    said, choices = pet_ask.parse_choices(line_pet_act.split(answer)[0])
    return pet_ask.Said(line_reachout.clean_chat(said), asks.get("pending"), choices)


async def pet_say(sender, text):
    """閒時會話／排程要在桌寵上說一句（scheduler.pet_say）：回 "shown"／"held"／"off"（見 PetRuntime.show_bubble）。
    桌寵沒開（沒有 runtime）回 "off"。"""
    runtime = PET["runtime"]
    if runtime is None or not callable(getattr(runtime, "show_bubble", None)):
        return "off"
    try:
        return await runtime.show_bubble(sender, text)
    except Exception as exc:  # noqa: BLE001 - 桌寵出錯不影響排程
        LOG.warning("pet say failed (%s)", type(exc).__name__)
        return "off"


@app.get("/webhooks/ig")
async def ig_verify(request: Request):
    channel = request.app.state.channels["ig"]
    if not channel.ready:
        raise HTTPException(404)
    query = request.query_params
    token = query.get("hub.verify_token", "")
    challenge = query.get("hub.challenge", "")
    if query.get("hub.mode") != "subscribe" or not challenge.isdecimal() or not hmac.compare_digest(
        channel.verify.encode(), token.encode()
    ):
        raise HTTPException(403)
    return PlainTextResponse(challenge)


def boot_settings(db, channels):
    """開機就套主人在設定頁存的值：不然到第一則訊息之前（例如夜間整理）都在用程式預設。"""
    owner = home_owner(db, channels)
    if not owner:
        return
    try:
        line_style.apply_guards(db, owner)
    except Exception as exc:  # noqa: BLE001 - 套不上就等第一則訊息再套，不擋開機
        LOG.warning("boot settings skipped (%s)", type(exc).__name__)


def line_owner(db, channel):
    if channel.owner:
        return channel.owner
    row = db.execute("SELECT sender FROM owners WHERE channel=?", (HOME,)).fetchone()
    return row["sender"] if row else None


def home_owner(db, channels):
    """設定、心情、桌寵、設定頁用的主人身分：LINE 主人那一列（現有資料），沒有就用排程那套（只有 Discord 主人也找得到）。
    LINE 平台自己的事（收訊放行、圖文選單）才用 line_owner。"""
    channel = (channels or {}).get("line")
    return (line_owner(db, channel) if channel is not None else None) or schedule_host.owner(db, channel)


def panel_hooks(db, webui, dsh=None):
    """設定頁會用到的 app.py 功能（避免 line_web_panel 反過來 import app）。"""
    async def brain(sender):
        """line＝她現在真的用的。"""
        state = ob_brain.panel_state(await brain_keys(dsh))
        try:  # 每個模型估一個月花多少，用最近真的用量算
            import brain_cost  # noqa: PLC0415
            target = getattr(webui, "context", None)
            cap = line_ownlife.life_cap(db, sender, target, line_schedule.now_taipei())[0]
            info = brain_cost.estimate(target, [m["id"] for m in state["models"]], cap_day=cap)
            for model in state["models"]:
                one = info.get(model["id"])
                model["month"] = brain_cost.line(one)
                state["month_basis"] = (one or {}).get("basis", "")
                if one:  # 設定頁畫長條用的同一組數字：[[每天幾則, 美元], …]
                    model["month_usd"] = sorted(one["month"].items())
                    model["capped"] = one["life_day"] > one["life_day_capped"] * 1.01
        except Exception as exc:  # noqa: BLE001 - 估不出來就不顯示，選單照用
            LOG.warning("model cost estimate skipped (%s)", type(exc).__name__)
        return {"line": brain_model_line(*await brain_profile(dsh)), **state}

    async def pick_brain(op, value):
        """op：model／effort。"""
        return await set_brain(db, dsh, **{op: value})

    def set_work(sender, on):
        with db:
            apply_work_switch(db, sender, line_menu.DSH_ON if on else line_menu.DSH_OFF, time.time())

    async def dsh_state():
        if not dsh:
            return None
        state = await dsh.config() or dict(await dsh.health() or {})
        return {"online": bool(state.get("ready")), "busy": bool(state.get("busy"))}

    async def memories():
        if not webui:
            return None
        try:
            items = await webui.memories() or []
        except httpx.HTTPError:
            return None
        return [{"id": str(item.get("id") or ""), "text": memory_brief(item, 300)}
                for item in memory_recent(items, 1000) if item.get("id")]

    async def forget(ident):
        try:
            items = await webui.memories() or [] if webui else []
        except httpx.HTTPError:
            items = []
        target = next((item for item in items if str(item.get("id") or "") == ident), None)
        if not ident or not target:
            return "找不到這條記憶，可能已經刪掉了。"
        context = getattr(webui, "context", None)
        try:
            if context is not None:
                saved = await line_memory._write(
                    webui, context.db, "delete",
                    {"type": target.get("type"), "path": target.get("path")},
                    ident, before=target.get("content"), label="panel", context=context, raise_errors=True)
                if saved is None or saved is False:
                    return "刪除沒有成功，稍後再試。"
            else:
                await webui.delete_memory(ident)
        except httpx.HTTPError:
            return "刪除沒有成功，稍後再試。"
        return "這條記憶刪掉了。"

    OPS = {"add": "新增", "update": "修改", "delete": "刪除"}
    SOURCES = {"review": "對話中記下", "consolidate": "自動整理", "panel": "設定頁", "undo": "還原",
               "manual": "手動記住", "restore": "備份還原", "external": "外部編輯", "desk": "桌寵／語音整理",
               "web": "網頁上刪除", "asked": say("他要她忘掉", True), "her": say("她自己改")}

    async def memory_events():
        context = getattr(webui, "context", None) if webui else None
        if not context:
            return None
        out = []
        for event in context.memory_events(20):
            text = event["after"] if event["op"] != "delete" else event["before"]
            if event["op"] == "update" and event["before"]:
                text = f"{event['before'][:120]} → {event['after'] or ''}"
            out.append({"id": event["id"], "when": time.strftime("%m/%d %H:%M", time.localtime(event["ts"])),
                        "label": OPS.get(event["op"], event["op"]) + "・" + SOURCES.get(event["source"], event["source"]),
                        "text": (text or "")[:300], "undo": not event["undone"] and event["source"] != "undo"})
        return out

    async def undo_memory(event_id):
        context = getattr(webui, "context", None) if webui else None
        if not context:
            return "記憶系統沒有連上。"
        try:
            return await context.undo_memory_event(webui, event_id)
        except httpx.HTTPError:
            return "還原沒有成功，稍後再試。"

    async def remember(text):
        return await memory_panel(webui, "remember " + text, card=False, channel="panel")

    async def usage():
        context = getattr(webui, "context", None) if webui else None
        if not context:
            return None
        return {"today": context.usage_summary(days=1), "week": context.usage_summary(days=7),
                "purpose": context.purpose_summary(days=1)}

    return {
        "brain": brain, "set_brain": pick_brain, "set_work": set_work, "dsh_state": dsh_state,
        "memories": memories, "forget": forget, "usage": usage,
        "memory_events": memory_events, "undo_memory": undo_memory,
        "remember": remember,
        "research_on": lambda sender: research_is_enabled(db, HOME, sender),
        "work_on": lambda sender: work_is_enabled(db, HOME, sender), "pause": standby_store,
        "set_research": lambda sender, on: set_research(
            db, HOME, sender, research.SWITCH_ON if on else research.SWITCH_OFF),
        "discord_state": lambda: discord_async(discord_panel_state, db),  # 設定頁「💬 Discord」
        "discord_switch": lambda on: discord_switch(db, on),
        "discord_routes_state": lambda: discord_async(discord_routes_state, db),  # 頻道分工、保留、配對
        "discord_op": lambda op, value: discord_op(db, op, value),
        "gpu_changed": discord_gpu_changed,  # 設定頁切顯卡後更新 Discord 狀態欄
        "pet": lambda: PET["runtime"],  # 桌寵背景工作（沒開 LINE_PET 時是 None）
        "desk": lambda: getattr(PET["runtime"], "desk", None),  # 語音＋看螢幕
    }


def panel_sender(request):
    db = request.app.state.db
    sender = line_web_panel.sender_for(db, request.headers.get("x-panel-key"))
    if not sender or sender != home_owner(db, request.app.state.channels):
        raise HTTPException(403)
    if tunneled(request) and request.url.path != "/panel/api/status":  # 首頁每 30 秒自己更新的不算有人在用
        panel_tunnel.touch()
    return sender


NO_STORE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"}


@app.get("/panel")
async def panel_page():
    return HTMLResponse(line_control_page.PAGE, headers=NO_STORE)


def control_hooks(request, db, webui):
    """panel_hooks 加上控制面板首頁的 status（燈號、花費、最近發生的事）。"""
    state = request.app.state
    src = {"workers": getattr(state, "workers", None), "scheduler": getattr(state, "scheduler", None),
           "dsh": getattr(state, "dsh", None), "pet": PET["runtime"], "pet_running": line_pet.running,
           "deep_job": DEEP_JOB, "voice_pending": VOICE_PENDING, "voice_engine": VOICE.get("engine"),
           "tunneled": tunneled(request), "panel_tunnel": panel_tunnel.state(), "http": getattr(webui, "http", None)}

    async def status(sender):
        return await line_control_status.collect(db, webui, sender, src)
    return {**panel_hooks(db, webui, getattr(state, "dsh", None)), "status": status}


def panel_reveal(request, response):
    response.headers.update(NO_STORE)  # 設定頁的 JSON 也帶他的內容，同樣不留快取
    return False


@app.get("/panel/api/state")
async def panel_state(request: Request, response: Response):
    sender = panel_sender(request)
    reveal = panel_reveal(request, response)
    db, webui = request.app.state.db, request.app.state.webui
    return await line_web_panel.state(db, webui, sender, control_hooks(request, db, webui), reveal)


@app.get("/panel/api/status")
async def panel_status(request: Request, response: Response):
    sender = panel_sender(request)
    response.headers.update(NO_STORE)
    db, webui = request.app.state.db, request.app.state.webui
    return await control_hooks(request, db, webui)["status"](sender)


@app.get("/panel/diary")
async def panel_diary_page():
    """她的小日記的網頁連結：只是殼，內容要帶 #k= 打 /panel/api/diary 才拿得到。"""
    return HTMLResponse(line_control_page.DIARY_PAGE, headers=NO_STORE)


@app.post("/panel/api/diary")
async def panel_diary(request: Request, response: Response):
    """設定頁「📔 她的小日記」和網頁連結（只讀）。body：{"day": "YYYY-MM-DD"（可省）, "version": 版本 id（可省）}。
    程式不推日記（DIARY_PUSH）：他想看就從這裡看，或在聊天裡跟她要。"""
    panel_sender(request)  # 只有主人的設定頁 key 看得到
    response.headers.update(NO_STORE)
    import xl_diary  # noqa: PLC0415
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    return {"ok": True, **xl_diary.panel_view(request.app.state.db, body.get("day"), body.get("version"))}


@app.post("/panel/api/pet_chats")
async def panel_pet_chats(request: Request, response: Response):
    """設定頁「💬 桌寵聊天紀錄」：從 LINE／桌寵共用那段對話的封存挑出桌寵的部分（讀封存，不問 Open WebUI；只讀、原文不進 log）。
    body：{"n": 幾筆, "bubbles": 要不要含她自己冒的泡泡}。"""
    sender = panel_sender(request)
    response.headers.update(NO_STORE)
    db, webui = request.app.state.db, request.app.state.webui
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    try:
        limit = int(body.get("n") or 50)
    except (TypeError, ValueError):
        limit = 50
    bubbles = bool(body.get("bubbles"))
    context = getattr(webui, "context", None)
    if context is None:
        return {"items": [], "counts": {"chats": 0, "bubbles": 0}, "ok": False}
    try:
        chat_id = xl_after.chat_of(db, home("pet"), sender)
        messages = context.recent_turns(chat_id, line_pet_history.SCAN) if chat_id else []
    except Exception as exc:  # 封存讀不到：頁面顯示讀不到，不要整頁壞掉
        LOG.warning("pet chats read failed: %s", type(exc).__name__)
        return {"items": [], "counts": {"chats": 0, "bubbles": 0}, "ok": False}
    return {"items": line_pet_history.items(messages, limit, bubbles), "counts": line_pet_history.counts(messages),
            "ok": True}


@app.post("/panel/api/act")
async def panel_act(request: Request, response: Response):
    sender = panel_sender(request)
    reveal = panel_reveal(request, response)
    try:
        body = await read_json(request, PANEL_BODY_MAX)
    except ValueError:
        raise HTTPException(400) from None
    if not isinstance(body, dict):
        raise HTTPException(400)
    db, webui = request.app.state.db, request.app.state.webui
    hooks = control_hooks(request, db, webui)
    try:
        notice = line_control_status.cost_act(db, str(body.get("op") or ""), body.get("value"))
        if notice is None:
            notice = await line_web_panel.act(db, webui, sender, body, hooks)
    except (ValueError, TypeError):
        raise HTTPException(400)
    result = {"state": await line_web_panel.state(db, webui, sender, hooks, reveal)}
    result["preview" if body.get("op") == "morning_now" else "notice"] = notice
    return result


@app.post("/webhooks/{name}")
async def webhook(name: str, request: Request):
    channel = request.app.state.channels.get(name)
    if not channel or not channel.ready or name != "ig":  # 其他通道從自己的門口收，沒有 webhook
        raise HTTPException(404)
    signature = request.headers.get("x-hub-signature-256", "")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > MAX_BODY:
            raise HTTPException(413)
        body.extend(part)
    if not verified(channel, signature, body):
        raise HTTPException(401)
    try:
        payload = json.loads(body)
        events = list(incoming(name, payload, channel.account))
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(400) from None
    enqueue(request.app.state.db, channel, events, time.time())
    return {"ok": True}
